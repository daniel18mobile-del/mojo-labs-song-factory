from collections import defaultdict
from statistics import median
import re

import numpy as np
import soundfile as sf


def review_flags(lyrics, chords, grid, vocal_path=None):
    flags = defaultdict(list)
    lines = lyrics.get("lines", [])
    words = sorted((word for line in lines for word in line), key=lambda w: w["start"])
    for line in lines:
        if line and sum(w.get("confidence", 1) < .5 for w in line) * 2 >= len(line):
            flags["Lyrics"].append((line[0]["start"], "Uncertain lyric wording"))
    run = []
    previous = None
    for word in words:
        token = re.sub(r"\W", "", word["text"].casefold())
        run = run + [word] if token == previous else [word]
        if len(run) == 8:
            flags["Lyrics"].append((run[0]["start"], "Repeated word — check transcription"))
        previous = token

    if vocal_path:
        for start, _ in vocal_gaps(words, vocal_path):
            flags["Lyrics"].append((start, "Possible missing lyrics - vocal activity in a gap"))

    beats = grid.get("beats", [])
    gaps = [b - a for a, b in zip(beats, beats[1:])]
    for i, gap in enumerate(gaps):
        typical = median(gaps[max(0, i-4):i+5])
        if gap > typical * 1.6:
            flags["Click"].append((beats[i] + typical, "Possible missed beat"))
        elif gap < typical * .6:
            flags["Click"].append((beats[i+1], "Possible extra beat"))

    previous = None
    for chord in chords.get("changes", []):
        if chord.get("confidence", 1) < .45 and chord["name"] not in ("N", previous):
            flags["Chords"].append((chord["time"], f'Check {chord["name"]} chord'))
        previous = chord["name"]
    return flags


def vocal_gaps(words, vocal_path):
    try:
        with sf.SoundFile(vocal_path) as vocal:
            block = vocal.samplerate // 4
            levels = np.array([np.sqrt(np.mean(x**2)) for x in vocal.blocks(blocksize=block, dtype="float32")])
            step = block / vocal.samplerate
    except (OSError, RuntimeError):
        return []
    if not levels.size:
        return []
    active = levels > max(.012, np.percentile(levels, 90) * .3)
    for word in words:
        first = max(0, int((word["start"] - .35) / step))
        last = max(first, int((word["end"] + .35) / step) + 1)
        active[first:last] = False
    edges = np.flatnonzero(np.diff(np.r_[False, active, False]))
    return [(start * step, end * step) for start, end in edges.reshape(-1, 2)
            if (end - start) * step >= 1.25]
