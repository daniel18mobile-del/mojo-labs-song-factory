from contextlib import ExitStack

import numpy as np
import soundfile as sf
from PySide6.QtCore import QObject, QTimer, Qt
from PySide6.QtMultimedia import QAudio, QAudioFormat, QAudioSink, QMediaDevices
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSlider

from led_meter import LedMeter
from rendering import gain
from separation import RATE


class MixerPlayback(QObject):
    def __init__(self, layout, parent, original, stems, settings, lead=0, click=None, meters=None,
                 count_in_frames=0, original_lead=None):
        super().__init__(parent)
        self.settings = settings
        self.meters = meters or {}
        self.paths = {None: original, **stems}
        self.source_frames = sf.info(original).frames
        self.lead, self.click = lead, click
        self.count_in_frames = count_in_frames
        self.original_lead = lead if original_lead is None else original_lead
        self.frames = self.source_frames + max(lead, self.original_lead)
        self.click_enabled = click is not None
        self.original = False
        self.files = None
        self.handles = {}
        self.sink = None
        self.output = None
        self.paused = False
        self.anchor = self.cursor = 0
        self.pending = b""
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.setInterval(10)
        self.timer.timeout.connect(self.pump)
        row = QHBoxLayout()
        play = QPushButton("Play / pause")
        play.clicked.connect(self.toggle)
        stop = QPushButton("Stop")
        stop.clicked.connect(self.stop)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, self.frames * 1000 // RATE)
        self.slider.sliderMoved.connect(self.seek)
        self.label = QLabel("00:00.00")
        for widget in (play, stop, self.slider, self.label):
            row.addWidget(widget)
        self.output_meters = (
            LedMeter("Left output (house in split mode)", parent),
            LedMeter("Right output (drummer click in split mode)", parent),
        )
        for label, meter in zip(("L", "R"), self.output_meters):
            row.addWidget(QLabel(label))
            row.addWidget(meter)
        layout.addLayout(row)

    def position(self):
        elapsed = self.sink.processedUSecs() if self.output is not None else 0
        return min(self.frames, self.anchor + elapsed * RATE // 1_000_000)

    def show_position(self, frame):
        ms = frame * 1000 // RATE
        if not self.slider.isSliderDown():
            self.slider.setValue(ms)
        self.label.setText(f"{ms // 60000:02d}:{ms % 60000 / 1000:05.2f}")

    def start(self, frame):
        self.halt()
        self.anchor = self.cursor = frame
        self.show_position(frame)
        try:
            if self.sink is None:
                fmt = QAudioFormat()
                fmt.setSampleRate(RATE)
                fmt.setChannelCount(2)
                fmt.setSampleFormat(QAudioFormat.Int16)
                device = QMediaDevices.defaultAudioOutput()
                if device.isNull() or not device.isFormatSupported(fmt):
                    raise ValueError("The default audio output cannot play 44.1 kHz stereo PCM.")
                with ExitStack() as files:
                    for name, path in self.paths.items():
                        handle = files.enter_context(sf.SoundFile(path))
                        if (handle.frames != self.source_frames or handle.samplerate != RATE
                                or handle.channels not in (1, 2)):
                            raise ValueError(f"Audio does not match the song timeline: {path}")
                        self.handles[name] = handle
                    self.files = files.pop_all()
                self.sink = QAudioSink(device, fmt, self)
                # Keep enough queued audio to ride out brief delays in the window thread.
                self.sink.setBufferSize(RATE * 4 // 3)
                self.sink.setVolume(.55)
            self.output = self.sink.start()
            if self.output is None or self.sink.error() != QAudio.NoError:
                raise OSError("Could not start the default audio output.")
            self.timer.start()
            self.pump()
        except (OSError, RuntimeError, ValueError) as exc:
            self.halt()
            self.label.setText(str(exc))

    def audio_block(self, count):
        out = np.zeros((count, 2), dtype=np.float32)
        settings = self.settings()
        solos = {name for name, spec in settings.items() if spec["solo"]}
        names = (None,) if self.original else (solos or [name for name, spec in settings.items() if not spec["mute"]])
        active_lead = self.original_lead if self.original else self.lead
        silence = min(count, max(0, active_lead - self.cursor))
        source_frame = max(0, self.cursor - active_lead)
        for name in names if silence < count else ():
            handle = self.handles[name]
            if handle.tell() != source_frame:
                handle.seek(source_frame)
            audio = handle.read(count - silence, dtype="float32", always_2d=True)
            spec = settings.get(name, {})
            pan = spec.get("pan", 0) / 100
            signal = audio * gain(spec.get("db", 0)) * np.array([1 - max(0, pan), 1 + min(0, pan)], dtype=np.float32)
            out[silence:] += signal
            if name in self.meters:
                if self.click is not None:
                    signal = signal.mean(axis=1)
                self.meters[name].feed(float(np.max(np.abs(signal))))
        if self.click is not None:
            if self.original:
                end = min(count, max(0, self.count_in_frames - self.cursor))
                if self.click_enabled and end:
                    out[:end, 1] += self.click[self.cursor:self.cursor + end]
            else:
                out[:, 0] = out.mean(axis=1)
                out[:, 1] = self.click[self.cursor:self.cursor + count] if self.click_enabled else 0
        np.nan_to_num(out, copy=False)
        # Preview headroom protects the output without changing the export mix.
        np.clip(out, -.891, .891, out=out)
        for meter, peak in zip(self.output_meters, np.max(np.abs(out), axis=0)):
            meter.feed(float(peak))
        return np.rint(out * 32767).astype("<i2").tobytes()

    def pump(self):
        if self.output is None or self.paused:
            return
        try:
            if self.sink.state() == QAudio.StoppedState:
                raise OSError("Audio output stopped. Press Play to try again.")
            free = max(0, self.sink.bytesFree())
            free -= free % 4
            if not self.pending and free >= 4 and self.cursor < self.frames:
                count = min(free // 4, self.frames - self.cursor)
                self.pending = self.audio_block(count)
                self.cursor += count
            if self.pending and free:
                written = self.output.write(self.pending[:free])
                if written < 0:
                    raise OSError("Could not send audio to the output device.")
                self.pending = self.pending[written:]
            if self.cursor == self.frames and not self.pending and self.sink.state() == QAudio.IdleState:
                self.halt()
                self.anchor = self.frames
            position = self.position()
            if abs(self.slider.value() - position * 1000 // RATE) >= 50 or position == self.frames:
                self.show_position(position)
        except (OSError, RuntimeError, ValueError) as exc:
            self.anchor = self.position()
            self.halt()
            self.label.setText(str(exc))

    def play(self, original=False):
        frame = self.position()
        if self.output is not None and self.original == original:
            if self.paused:
                self.sink.resume()
                self.paused = False
            return
        self.original = original
        self.start(0 if frame >= self.frames else frame)

    def toggle(self):
        if self.output is None or self.paused:
            self.play(self.original)
        else:
            self.sink.suspend()
            self.paused = True

    def seek(self, ms):
        frame = min(self.frames, ms * RATE // 1000)
        playing = self.output is not None and not self.paused
        if playing and frame < self.frames:
            self.start(frame)
        else:
            self.halt()
            self.anchor = frame
            self.show_position(frame)

    def halt(self):
        self.timer.stop()
        for meter in (*self.meters.values(), *self.output_meters):
            meter.clear()
        if self.sink is not None:
            self.sink.reset()
        self.output = None
        self.paused = False
        self.pending = b""

    def stop(self):
        self.halt()
        self.anchor = 0
        self.show_position(0)

    def close(self):
        self.halt()
        if self.files is not None:
            self.files.close()
