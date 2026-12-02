import shutil
from pathlib import Path

import numpy as np
import soundfile as sf

from library import FFMPEG, command
from separation import RATE


def detect_tuning(working):
    import librosa

    y, sr = librosa.load(working, sr=22050, mono=True)
    if not y.size:
        return dict(cents=0.0, detected=0.0, method="No audio")
    harmonic = librosa.effects.harmonic(y, margin=3)
    try:
        tuning = float(librosa.estimate_tuning(y=harmonic, sr=sr))
    except Exception:
        tuning = 0.0
    if not np.isfinite(tuning):
        tuning = 0.0
    return dict(cents=round(-tuning * 100, 1), detected=round(tuning * 100, 1),
                method="librosa estimate_tuning on harmonic content")


def apply_tuning(source, target, cents):
    source, target = Path(source), Path(target)
    cents = float(cents)
    if abs(cents) < .5:
        if source != target:
            shutil.copyfile(source, target)
        return target
    if abs(cents) > 50:
        raise ValueError("Tuning correction must be within 50 cents.")
    factor = 2 ** (cents / 1200)
    before = sf.info(source)
    command(FFMPEG, "-y", "-nostdin", "-v", "error", "-xerror", "-i", source,
            "-af", f"rubberband=pitch={factor:.9f}:formant=preserved:channels=together",
            "-ar", str(RATE), "-ac", "2", "-c:a", "pcm_s24le", target)
    audio, rate = sf.read(target, dtype="float32", always_2d=True)
    if rate != RATE:
        raise ValueError("Tuned audio changed sample rate.")
    if len(audio) < before.frames:
        audio = np.pad(audio, ((0, before.frames - len(audio)), (0, 0)))
    elif len(audio) > before.frames:
        audio = audio[:before.frames]
    if len(audio) != before.frames:
        raise ValueError("Tuned audio changed duration.")
    sf.write(target, audio, RATE, subtype="PCM_24")
    return target
