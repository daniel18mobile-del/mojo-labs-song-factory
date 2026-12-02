import re
import shutil
import uuid
from tempfile import TemporaryDirectory
from pathlib import Path

import numpy as np
import soundfile as sf
from PySide6.QtCore import QProcess, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPen, QTextCursor, QTextFormat
from PySide6.QtMultimedia import QAudioBufferOutput, QAudioFormat, QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (QAbstractSpinBox, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QGridLayout,
    QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QSlider, QTextEdit, QVBoxLayout, QWidget)

from library import AUDIO, FFMPEG, ROOT, command, directory, patch, read_json
from led_meter import LedMeter
from mixer_playback import MixerPlayback
from review_flags import review_flags
from rendering import click_plan, click_samples, count_in_end, tag
from separation import RATE
from split_layout import MAIN

class Waveform(QWidget):
    seek = Signal(int)
    def __init__(self, path, beats=(), downbeats=(), chords=()):
        super().__init__()
        self.setMinimumHeight(105)
        self.peaks = []
        self.beats, self.downbeats, self.chords = beats, downbeats, chords
        self.position = self.length = 0
        try:
            with sf.SoundFile(path) as f:
                self.length = int(f.frames * 1000 / f.samplerate)
                block = max(1, f.frames // 1100)
                self.peaks = [float(np.max(np.abs(x))) for x in f.blocks(blocksize=block, dtype="float32", always_2d=True)]
        except (OSError, RuntimeError, TypeError):
            pass

    def move_playhead(self, ms):
        self.position = ms
        self.update()

    def mousePressEvent(self, event):
        self.seek.emit(round(self.length * event.position().x() / max(1, self.width())))

    def paintEvent(self, event):
        painter = QPainter(self)
        width, height = self.width(), self.height()
        painter.fillRect(self.rect(), QColor("#192536"))
        if not self.length:
            return
        for times, color in ((self.beats, "#293e57"), (self.downbeats, "#526782"), (self.chords, "#997b42")):
            painter.setPen(QColor(color))
            for time in times:
                x = round(time * 1000 / self.length * width)
                painter.drawLine(x, 0, x, height)
        painter.setPen(QColor("#82aaca"))
        for i, peak in enumerate(self.peaks):
            x = i * width // len(self.peaks)
            size = round(min(1, peak) * height * .48)
            painter.drawLine(x, height // 2 - size, x, height // 2 + size)
        x = round(self.position * width / self.length)
        painter.setPen(QPen(QColor("#ffd17a"), 2))
        painter.drawLine(x, 0, x, height)

class Player(QWidget):
    def __init__(self, layout, parent, initial_play=None, show_meters=False):
        super().__init__(parent)
        self.pending_seek = None
        self.play_after_seek = False
        self.initial_play = initial_play
        self.player = QMediaPlayer(self)
        self.output = QAudioOutput(self)
        self.output.setVolume(.55)
        self.player.setAudioOutput(self.output)
        self.player.errorOccurred.connect(lambda error, message: self.status.setText(message))
        row = QHBoxLayout()
        play = QPushButton("Play / pause")
        play.clicked.connect(self.toggle)
        stop = QPushButton("Stop")
        stop.clicked.connect(self.stop)
        self.seek = QSlider(Qt.Horizontal)
        self.seek.sliderMoved.connect(self.player.setPosition)
        self.player.durationChanged.connect(lambda ms: self.seek.setRange(0, ms))
        self.player.positionChanged.connect(self.update_position)
        self.player.mediaStatusChanged.connect(self.loaded, Qt.QueuedConnection)
        self.player.seekableChanged.connect(self.loaded, Qt.QueuedConnection)
        self.status = QLabel("00:00.00")
        for widget in (play, stop, self.seek, self.status):
            row.addWidget(widget)
        if show_meters:
            self.meters = (LedMeter("Left preview channel", parent), LedMeter("Right preview channel", parent))
            for label, meter in zip(("L", "R"), self.meters):
                row.addWidget(QLabel(label))
                row.addWidget(meter)
            self.audio_buffer = QAudioBufferOutput(self)
            self.player.setAudioBufferOutput(self.audio_buffer)
            self.audio_buffer.audioBufferReceived.connect(self.meter_buffer)
        layout.addLayout(row)

    def meter_buffer(self, buffer):
        if not buffer.isValid() or not buffer.frameCount():
            for meter in self.meters:
                meter.clear()
            return
        if self.player.playbackState() != QMediaPlayer.PlayingState:
            return
        fmt = buffer.format()
        sample = {
            QAudioFormat.UInt8: ("u1", 128),
            QAudioFormat.Int16: ("<i2", 32768),
            QAudioFormat.Int32: ("<i4", 2147483648),
            QAudioFormat.Float: ("<f4", 1),
        }.get(fmt.sampleFormat())
        if sample is None or fmt.channelCount() < 1:
            return
        dtype, full_scale = sample
        data = np.frombuffer(buffer.constData(), dtype=dtype).reshape(-1, fmt.channelCount())
        data = data[:, :2].astype(np.float32)
        if dtype == "u1":
            data -= 128
        peaks = np.max(np.abs(data), axis=0) / full_scale
        self.meters[0].feed(float(peaks[0]))
        self.meters[1].feed(float(peaks[-1]))

    def stop(self):
        self.pending_seek = None
        self.play_after_seek = False
        self.player.stop()

    def toggle(self):
        if self.pending_seek is not None:
            self.play_after_seek = not self.play_after_seek
        elif self.player.source().isEmpty() and self.initial_play:
            self.initial_play()
        elif self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def update_position(self, ms):
        self.seek.setValue(ms)
        self.status.setText(f"{ms // 60000:02d}:{ms % 60000 / 1000:05.2f}")

    def loaded(self, state=None):
        status = self.player.mediaStatus()
        if self.pending_seek is None or status not in (
            QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia, QMediaPlayer.EndOfMedia
        ):
            return
        position = self.pending_seek
        if position and not self.player.isSeekable():
            return
        autoplay = self.play_after_seek
        self.pending_seek = None
        self.play_after_seek = False
        duration = self.player.duration()
        if duration and position >= duration:
            position = 0
        self.player.setPosition(position)
        if autoplay:
            self.player.play()

    def open(self, path, autoplay=False, position=0):
        path = Path(path)
        if not path.is_file():
            self.status.setText("Audio file missing")
            return
        url = QUrl.fromLocalFile(str(path))
        if self.player.source() != url:
            self.stop()
            self.player.setSource(QUrl())
            self.player.setSource(url)
        self.pending_seek = max(0, position)
        self.play_after_seek = autoplay
        QTimer.singleShot(0, self, self.loaded)


def mixer(parent, song):
    dialog = QDialog(parent)
    dialog.setWindowTitle("Stem mixer — " + song["title"])
    dialog.resize(660, 500)
    outer = QVBoxLayout(dialog)
    layout = QGridLayout()
    outer.addLayout(layout)
    stems = {**song["steps"]["separation"]["value"]["files"], **song.get("extra_stems", {})}
    if song.get("auto_harmonies", True):
        roles = song["steps"].get("vocal_roles", {})
        legacy = song["steps"].get("harmonies", {})
        if roles.get("key") == stems.get("vocals"):
            stems.setdefault("harmonies", roles["value"]["backing"])
        elif legacy.get("key") == stems.get("vocals"):
            stems.setdefault("harmonies", legacy["value"])
    controls = {}
    meters = {}
    for i, label in enumerate(("Source", "Level", "Mute", "Solo", "Gain (dB)", "Pan", "Listen", "Save WAV")):
        layout.addWidget(QLabel(label), 0, i)
    for row, (name, path) in enumerate(stems.items(), 1):
        initial = song["mix"].get(name, {})
        mute, solo = QCheckBox(), QCheckBox()
        mute.setChecked(initial.get("mute", name not in ("other", "piano")))
        solo.setChecked(initial.get("solo", False))
        db, pan = QDoubleSpinBox(), QDoubleSpinBox()
        db.setRange(-60, 18)
        db.setValue(initial.get("db", 0))
        db.setButtonSymbols(QAbstractSpinBox.NoButtons)
        db.setAccessibleName(f"{name} gain in decibels")
        gain_control = QWidget()
        gain_row = QHBoxLayout(gain_control)
        gain_row.setContentsMargins(0, 0, 0, 0)
        gain_row.setSpacing(3)
        gain_row.addWidget(db)
        for text, direction, step in (("-", "Decrease", db.stepDown), ("+", "Increase", db.stepUp)):
            button = QPushButton(text)
            button.setAutoDefault(False)
            button.setFixedWidth(32)
            button.setAccessibleName(f"{direction} {name} gain")
            button.setToolTip(f"{direction} gain by 1 dB")
            button.clicked.connect(step)
            gain_row.addWidget(button)
        pan.setRange(-100, 100)
        pan.setValue(initial.get("pan", 0))
        listen, save = QPushButton("Play"), QPushButton("Export")
        def play_alone(checked=False, selected=name):
            for stem, (_, solo_box, _, _) in controls.items():
                solo_box.setChecked(stem == selected)
            player.play()
        listen.setToolTip("Solo and play this stem at the current position")
        listen.clicked.connect(play_alone)
        def save_one(checked=False, path=path, name=name):
            dest, _ = QFileDialog.getSaveFileName(dialog, "Export isolated stem", name + ".wav", "WAV (*.wav)")
            if dest:
                try:
                    if Path(dest).resolve() == Path(path).resolve():
                        raise ValueError("Choose a new destination for the original stem.")
                    shutil.copyfile(path, dest)
                except (ValueError, OSError) as exc:
                    parent.problem(exc)
        save.clicked.connect(save_one)
        meter = meters[name] = LedMeter(f"{name.replace('_', ' ')} level", dialog)
        for i, widget in enumerate((QLabel(name.replace("_", " ")), meter, mute, solo, gain_control, pan, listen, save)):
            layout.addWidget(widget, row, i)
        controls[name] = (mute, solo, db, pan)
        mute.toggled.connect(lambda checked, box=solo: box.setChecked(False) if checked else None)
    def settings():
        return {n: dict(mute=m.isChecked(), solo=s.isChecked(), db=db.value(), pan=p.value())
                for n, (m, s, db, p) in controls.items()}
    original_settings = settings()
    label = QLabel("Mute, solo, gain and pan update the preview at the current position. "
                   "Save uses the current mix, including any active solos.")
    label.setWordWrap(True)
    outer.addWidget(label)
    work = Path(song["steps"]["decode"]["value"])
    try:
        click = None
        lead = count_in_frames = original_lead = 0
        beat_stage = song["steps"].get("beats")
        if beat_stage and song.get("layout", "split") == "split":
            grid = beat_stage["value"]
            if song.get("beat_edits"):
                from harmony import tempo
                edited = song["beat_edits"]
                grid = tempo(edited["beats"], edited["downbeats"], grid["duration"], edited["entrance"], "Reviewed grid")
            frames = sf.info(work).frames
            lead, events = click_plan(grid, song["count"], frames)
            count_in_frames = count_in_end(events)
            original_lead = lead
            click = click_samples(events, frames + max(lead, count_in_frames),
                                  song["click_db"], song.get("click_style"))
        player = MixerPlayback(outer, dialog, work, stems, settings, lead, click, meters,
                               count_in_frames=count_in_frames, original_lead=original_lead)
        if click is not None:
            monitor = QCheckBox("Drummer click (right)")
            monitor.setChecked(True)
            monitor.toggled.connect(lambda enabled: setattr(player, "click_enabled", enabled))
            outer.addWidget(monitor)
    except (OSError, RuntimeError, ValueError) as exc:
        parent.problem(exc)
        return

    def attach_extra():
        label, ok = QInputDialog.getItem(dialog, "Additional isolated stem", "Track",
                                         ["second_guitar", "harmonies"], editable=False)
        if not ok:
            return
        source, _ = QFileDialog.getOpenFileName(dialog, "Choose a stem starting at the source's 0:00", "", AUDIO)
        if not source:
            return
        target = directory("Stems", song) / f"{label}_{uuid.uuid4().hex[:8]}.wav"
        try:
            command(FFMPEG, "-y", "-v", "error", "-xerror", "-i", source, "-ar", RATE, "-ac", 2, "-c:a", "pcm_s24le", target)
            if abs(sf.info(work).frames - sf.info(target).frames) > 64:
                raise ValueError("The isolated stem must start at source time 0 and match the source duration.")
            audio, _ = sf.read(target, dtype="float32", always_2d=True)
            frames = sf.info(work).frames
            audio = np.pad(audio, ((0, max(0, frames - len(audio))), (0, 0)))[:frames]
            sf.write(target, audio, RATE, subtype="PCM_24")
            patch(song["id"], extra_stems={**song.get("extra_stems", {}), label: str(target)},
                  mix={**settings(), label: dict(mute=True)}, status="Needs export")
            dialog.reject()
        except (ValueError, RuntimeError, OSError) as exc:
            target.unlink(missing_ok=True)
            parent.problem(exc)
    row = QHBoxLayout()
    for title, action in (("Preview backing mix", player.play), ("Play original with count-in", lambda: player.play(original=True)),
                          ("Attach second guitar / harmonies", attach_extra)):
        button = QPushButton(title)
        button.clicked.connect(action)
        row.addWidget(button)
    outer.addLayout(row)
    buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
    outer.addWidget(buttons)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    try:
        if dialog.exec() and settings() != original_settings:
            patch(song["id"], mix=settings(), status="Needs export", approved_export=None)
    finally:
        player.close()


def original_with_count_in(source, click, output, lead, cue_end):
    with sf.SoundFile(source) as original, sf.SoundFile(click) as cues, sf.SoundFile(
        output, "w", original.samplerate, 2, subtype="FLOAT"
    ) as preview:
        intro = cues.read(cue_end, dtype="float32")
        frames = original.frames + lead
        for start in range(0, frames, 65536):
            count = min(65536, frames - start)
            block = np.zeros((count, 2), dtype=np.float32)
            silence = min(count, max(0, lead - start))
            if silence < count:
                block[silence:] = original.read(count - silence, dtype="float32", always_2d=True)
            cue_frames = min(count, max(0, len(intro) - start))
            block[:cue_frames, 1] += intro[start:start + cue_frames]
            preview.write(block)


def preview(parent, song):
    folder = Path(song["export"])
    report = read_json(folder / "Quality Control.json")
    meta = read_json(folder / "Song Metadata.json")
    dialog = QDialog(parent)
    dialog.resize(830, 550)
    dialog.setWindowTitle("Playback and quality control — " + song["title"])
    outer = QVBoxLayout(dialog)
    summary = QLabel(f'{meta["key"] or "Key unknown"}   •   {meta["bpm"]} BPM   •   {meta["time_signature"]}   •   {song["status"]}')
    outer.addWidget(summary)
    result = QPlainTextEdit("\n".join([*report["errors"], *report["warnings"]]))
    result.setReadOnly(True)
    result.setMaximumHeight(132)
    outer.addWidget(result)
    lyrics = QPlainTextEdit((folder / "Lyrics and Chords.txt").read_text(encoding="utf-8"))
    lyrics.setReadOnly(True)
    outer.addWidget(lyrics, 3)
    chart = []
    for index, line in enumerate(lyrics.toPlainText().splitlines()):
        match = re.match(r"\[(\d+):(\d+(?:\.\d+)?)\]", line)
        if match:
            content = re.sub(r"\[[^\]]+\]", "", line[match.end():]).strip()
            if not content.strip("| "):
                continue
            is_lyric = bool(content) and not content.startswith("#")
            chart.append((int(match[1]) * 60000 + round(float(match[2]) * 1000), index, is_lyric))
    chart.sort()
    player = Player(outer, dialog, show_meters=True)
    backing = folder / "01 Backing Stereo.wav"
    if not backing.exists():
        backing = folder / "Review Audio" / backing.name
    click = folder / "02 Drummer Click MONO.wav"
    if not click.exists():
        click = folder / "Review Audio" / click.name
    source = Path(song["steps"]["decode"]["value"])
    player.open(backing)
    active_row = None

    def scroll(ms):
        nonlocal active_row
        row = next(((index, is_lyric) for start, index, is_lyric in reversed(chart) if start <= ms), None)
        if row == active_row:
            return
        active_row = row
        if row is None:
            lyrics.setExtraSelections([])
            return
        index, is_lyric = row
        cursor = QTextCursor(lyrics.document().findBlockByNumber(index))
        lyrics.setTextCursor(cursor)
        lyrics.centerCursor()
        if is_lyric:
            highlight = QTextEdit.ExtraSelection()
            cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            highlight.cursor = cursor
            highlight.format.setBackground(QColor("#f9d487"))
            highlight.format.setForeground(QColor("#111722"))
            highlight.format.setProperty(QTextFormat.FullWidthSelection, True)
            lyrics.setExtraSelections([highlight])
        else:
            lyrics.setExtraSelections([])

    player.player.positionChanged.connect(scroll)
    scroll(player.player.position())
    row = QHBoxLayout()
    def switch(path):
        position = player.pending_seek
        player.open(path, True, player.player.position() if position is None else position)

    original_cache = TemporaryDirectory(prefix="SongFactoryPreview-")
    original = Path(original_cache.name) / "Original with count-in.wav"

    def play_original(position=None):
        if not original.is_file():
            try:
                beat_map = read_json(folder / "Beat Map.json")
                lead = round(meta["music_offset_seconds"] * RATE)
                cue_end = count_in_end(beat_map.get("click_events", []))
                if not cue_end:
                    player.open(source, True, player.player.position() if position is None else position)
                    return
                preview_source = source
                cents = song.get("tune_cents")
                if cents is None:
                    cents = song.get("steps", {}).get("tuning", {}).get("value", {}).get("cents", 0)
                if cents is not None and abs(float(cents)) >= .5:
                    from tuning import apply_tuning
                    tuned = Path(original_cache.name) / "tuned-source.wav"
                    if not tuned.is_file():
                        apply_tuning(source, tuned, float(cents))
                    preview_source = tuned
                original_with_count_in(preview_source, click, original, lead, cue_end)
            except (OSError, RuntimeError, ValueError) as exc:
                original.unlink(missing_ok=True)
                parent.problem(str(exc))
                return
        current = player.pending_seek if player.pending_seek is not None else player.player.position()
        player.open(original, True, current if position is None else position)

    def show_review():
        try:
            flags = review_flags(read_json(folder / "Word Timing.json"),
                                 read_json(folder / "Chord Timeline.json"),
                                 read_json(folder / "Beat Map.json"),
                                 song["steps"].get("separation", {}).get("value", {}).get("files", {}).get("vocals"))
        except (OSError, ValueError) as exc:
            parent.problem(str(exc))
            return
        checks.clear()
        shift = meta["music_offset_seconds"]
        for timestamp, category, message in sorted((t, c, msg) for c, values in flags.items() for t, msg in values):
            ms = max(0, round((timestamp + shift) * 1000))
            item = QListWidgetItem(f"{ms // 60000:02d}:{ms % 60000 / 1000:05.2f}  {category}  |  {message}")
            item.setData(Qt.UserRole, ms)
            checks.addItem(item)
        if not checks.count():
            checks.addItem("No spots were flagged by the automated checks.")
        checks.show()

    checks = QListWidget()
    checks.setMaximumHeight(140)
    checks.hide()
    checks.itemClicked.connect(lambda item: play_original(item.data(Qt.UserRole))
                               if item.data(Qt.UserRole) is not None else None)
    outer.insertWidget(2, checks)
    review = QPushButton("Needs review")
    review.clicked.connect(show_review)
    row.addWidget(review)

    if source.exists():
        button = QPushButton("Original with count-in")
        button.clicked.connect(lambda: play_original())
        row.addWidget(button)
        raw = QPushButton("Raw original")
        raw.clicked.connect(lambda: player.open(source, True, 0))
        row.addWidget(raw)
    for label, path in (("Backing only", backing), ("Drummer click", click), ("Main split", folder / MAIN),
                        ("Ending cue", folder / "06 Ending Cue.wav")):
        if path.exists():
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, p=path: switch(p))
            row.addWidget(button)
    def compare_separation():
        stems = song["steps"].get("separation", {}).get("value", {}).get("files", {})
        engine = ROOT / ".separator-test" / "Scripts" / "python.exe"
        from separation import ROFORMER_MODEL_DIR
        models = ROFORMER_MODEL_DIR
        if not engine.is_file() or not {"piano", "other"} <= stems.keys():
            parent.problem("This comparison needs the RoFormer test engine and six Demucs stems.")
            return
        requested = player.pending_seek
        if requested is None:
            requested = player.player.position()
        position = min(max(0, requested / 1000 - meta["music_offset_seconds"]),
                       max(0, meta["duration_seconds"] - meta["music_offset_seconds"] - 20))
        player.player.pause()
        comparison = QDialog(dialog)
        comparison.setWindowTitle("Compare separation")
        body = QVBoxLayout(comparison)
        label = QLabel("Preparing a level-matched comparison. This may take a moment.")
        label.setWordWrap(True)
        body.addWidget(label)
        transport = Player(body, comparison)
        choices = QHBoxLayout()
        job = QProcess(comparison)
        job.setWorkingDirectory(str(ROOT))
        with TemporaryDirectory(prefix="SongFactoryCompare-", ignore_cleanup_errors=True) as tmp:
            buttons = []
            paths = [Path(tmp) / f"{name}.wav" for name in ("Demucs", "RoFormer")]
            for name, path in zip(("Demucs", "RoFormer"), paths):
                button = QPushButton(name)
                button.setEnabled(False)
                button.clicked.connect(lambda checked=False, p=path: transport.open(
                    p, True, transport.player.position()))
                buttons.append(button)
                choices.addWidget(button)
            close = QPushButton("Close")
            close.clicked.connect(comparison.reject)
            choices.addWidget(close)
            body.addLayout(choices)

            def ready(code, status):
                if code == 0 and status == QProcess.NormalExit and all(path.is_file() for path in paths):
                    label.setText("Starting Demucs. Select RoFormer to hear the same passage.")
                    transport.open(paths[0], True)
                    for button in buttons:
                        button.setEnabled(True)
                else:
                    details = bytes(job.readAllStandardError()).decode("utf-8", errors="replace").strip().splitlines()
                    reason = details[-1] if details else "The audio files were unavailable."
                    label.setText(f"Could not prepare comparison. {reason}")

            job.finished.connect(ready)
            job.errorOccurred.connect(lambda _: label.setText("Could not start the separation comparison."))
            job.start(str(engine), [str(ROOT / "compare_separation.py"), str(source), stems["piano"],
                                    stems["other"], tmp, str(models), str(position)])
            comparison.exec()
            if job.state() != QProcess.NotRunning:
                job.kill()
                job.waitForFinished(3000)
            transport.player.setSource(QUrl())

    def set_ending():
        player.player.pause()
        latest = parent.one("export")
        if not latest or latest["id"] != song["id"]:
            return
        existing = latest.get("ending_at")
        if existing is not None:
            choice = QMessageBox.question(dialog, "Restore original ending?",
                "Restore the full performance track so you can choose a different ending?",
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
            if choice != QMessageBox.Yes:
                return
            ending = None
            keep_full = False
        else:
            grid = latest.get("beat_edits") or latest["steps"]["beats"]["value"]
            shift = meta["music_offset_seconds"]
            selected = player.player.position() / 1000 - shift
            candidates = [beat for beat in grid["beats"][5:] if beat > grid["entrance"] + 1]
            if not candidates or selected < candidates[0]:
                parent.problem("Move the playback slider to the beat where you want the band to stop.")
                return
            ending = min(candidates, key=lambda beat: abs(beat - selected))
            shown = tag(ending + shift)[1:-1]
            choice = QMessageBox.question(dialog, "Set definite ending?",
                f"Stop the performance tracks at {shown}? The chart will show the last bar and stop.",
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
            if choice != QMessageBox.Yes:
                return
            keep_full = QMessageBox.question(dialog, "Keep the fade-out?",
                "Keep the full performance track after the stop so the last chord can ring out and fade?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes) == QMessageBox.Yes
        patch(song["id"], ending_at=ending, ending_keep_full=keep_full,
              status="Needs export", approved_export=None)
        dialog.accept()
        parent.preview()

    ending_button = QPushButton("Restore ending" if song.get("ending_at") is not None else "Set ending here")
    ending_button.setToolTip("Move the playback slider to the desired stop, then click to snap to the nearest beat.")
    ending_button.clicked.connect(set_ending)
    row.addWidget(ending_button)

    compare = QPushButton("Compare separation")
    compare.clicked.connect(compare_separation)
    row.addWidget(compare)
    show = QPushButton("Open export folder")
    show.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))))
    row.addWidget(show)
    outer.addLayout(row)
    dialog.exec()
    player.player.stop()
    player.player.setSource(QUrl())
    original_cache.cleanup()
