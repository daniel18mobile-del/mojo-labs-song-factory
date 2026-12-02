"""Render the drummer-only spoken ending on the song beat grid."""
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import soundfile as sf
from scipy.signal import resample

import kokoro_tts
from separation import RATE

WORDS = ("Four", "Three", "Two", "One", "End")
TAIL = round(.65 * RATE)


def windows_words(temporary, rate):
    env = {**os.environ, "SONG_FACTORY_CUE_DIR": temporary}
    script = f"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {{ $voice.SelectVoice('Microsoft David Desktop') }} catch {{}}
$voice.Rate = {rate}
$voice.Volume = 100
$i = 0
foreach ($word in @('Four', 'Three', 'Two', 'One', 'End')) {{
    $voice.SetOutputToWaveFile((Join-Path $env:SONG_FACTORY_CUE_DIR "$i.wav"))
    $voice.Speak($word)
    $voice.SetOutputToNull()
    $i++
}}
$voice.Dispose()
"""
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                   env=env, check=True, capture_output=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return [Path(temporary) / f"{i}.wav" for i in range(len(WORDS))]


def kokoro_words(speed):
    voice = kokoro_tts.config()["voice"]
    return [kokoro_tts.synthesize_cached(word + ".", voice=voice, speed=speed) for word in WORDS]


def render(path, beats, stop, lead, frames):
    anchors = [beat for beat in beats if round(beat * RATE) < stop]
    last_four = anchors[-4:]
    if len(last_four) != 4:
        raise ValueError("The ending countdown needs four beats before the stop.")
    period = last_four[1] - last_four[0]
    rate = 0 if period >= .60 else 1 if period >= .45 else 2
    speed = .95 if period >= .60 else 1.0 if period >= .45 else 1.10
    times = [*last_four, stop / RATE]
    samples = [round(t * RATE) + lead for t in times] + [frames]
    with TemporaryDirectory(prefix="SongFactoryEnding-") as temporary:
        try:
            words = kokoro_words(speed)
            print(f"Ending cue voice: Kokoro {kokoro_tts.config()['voice']}", flush=True)
        except Exception as exc:
            print(f"Kokoro ending cue unavailable ({exc}); using Windows voice.", flush=True)
            words = windows_words(temporary, rate)
        output = np.zeros(frames, dtype=np.float32)
        for i, (start, end) in enumerate(zip(samples, samples[1:])):
            voice, rate_hz = sf.read(words[i], dtype="float32")
            activity = np.flatnonzero(np.abs(voice) > .003)
            if not activity.size:
                raise ValueError(f"The ending cue could not speak {WORDS[i]}.")
            voice = voice[max(0, activity[0] - rate_hz // 200):activity[-1] + rate_hz // 100]
            voice = resample(voice, round(len(voice) * RATE / rate_hz)).astype(np.float32)
            limit = max(0, end - start - RATE // 100)
            if limit <= 0:
                continue
            if len(voice) > limit:
                voice = voice[:limit]
            edge = min(len(voice), RATE // 200)
            if edge:
                voice[:edge] *= np.linspace(0, 1, edge, dtype=np.float32)
                voice[-edge:] *= np.linspace(1, 0, edge, dtype=np.float32)
            peak = float(np.abs(voice).max())
            if peak:
                voice *= .5 / peak
            output[start:start + len(voice)] = voice
        sf.write(path, output, RATE, subtype="PCM_24")
