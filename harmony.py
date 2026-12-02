import numpy as np
import librosa
import re
from collections import Counter

from separation import torch_device

NOTES = "C C# D Eb E F F# G Ab A Bb B".split()
QUALITIES = {
    "": (0, 4, 7), "m": (0, 3, 7), "7": (0, 4, 7, 10),
    "maj7": (0, 4, 7, 11), "m7": (0, 3, 7, 10), "sus2": (0, 2, 7),
    "sus4": (0, 5, 7), "dim": (0, 3, 6), "5": (0, 7),
    "6": (0, 4, 7, 9), "m6": (0, 3, 7, 9), "9": (0, 4, 7, 10, 14),
    "m9": (0, 3, 7, 10, 14), "add9": (0, 4, 7, 14),
    "7sus4": (0, 5, 7, 10), "dim7": (0, 3, 6, 9),
}
QUALITY_PENALTY = {
    "": 0, "m": 0, "7": .10, "maj7": .13, "m7": .10, "sus2": .09,
    "sus4": .09, "dim": .10, "5": .09, "6": .12, "m6": .12,
    "9": .13, "m9": .13, "add9": .12, "7sus4": .11, "dim7": .10,
}
ENHARMONIC = {"Db": "C#", "D#": "Eb", "Gb": "F#", "G#": "Ab", "A#": "Bb"}


def manual_key(value):
    if not value:
        return None
    match = re.fullmatch(r"\s*([A-G][#b]?)\s*(m|min|minor|maj|major)?\s*", str(value), re.I)
    if not match:
        return None
    root = ENHARMONIC.get(match.group(1).title(), match.group(1).title())
    if root not in NOTES:
        return None
    mode = "minor" if (match.group(2) or "").lower() in ("m", "min", "minor") else "major"
    return NOTES.index(root), mode

def tempo(beats, downbeats, duration, entrance, method):
    beats = sorted(set(round(float(t), 4) for t in beats if 0 <= t < duration))
    if len(beats) < 4:
        raise ValueError("Fewer than four beats were found. Review the source audio.")
    times = np.array(beats)
    indices = sorted(set(int(np.argmin(abs(times - t))) for t in downbeats))
    bar_counts = Counter(np.diff(indices).tolist())
    bar, repeats = bar_counts.most_common(1)[0] if bar_counts else (0, 0)
    meter = bar if 2 <= bar <= 12 and repeats >= max(2, len(indices) * .6) else 0
    intervals = np.diff(times)
    period = float(np.median(intervals))
    slope, offset = np.polyfit(np.arange(len(times)), times, 1)
    error = np.abs(times - (np.arange(len(times)) * slope + offset))
    variation = float(np.percentile(np.abs(intervals - period), 90))
    steady = bool(np.percentile(error, 95) <= .045 and variation <= .035)
    return dict(beats=beats, downbeats=[beats[i] for i in indices], bpm=round(60 / period, 2),
                meter=meter, signature=f"{meter}/4 (inferred)" if meter else "Uncertain",
                steady=steady, interval_variation=round(variation, 4),
                grid_error_p95=round(float(np.percentile(error, 95)), 4),
                entrance=round(entrance, 4), duration=duration, method=method)

def beat_analysis(working, song):
    import torch
    from beat_this.inference import File2Beats

    y, sr = librosa.load(working, sr=22050)
    duration = len(y) / sr
    energy = librosa.feature.rms(y=y, frame_length=1024, hop_length=128)[0]
    audible = np.flatnonzero(energy > max(float(energy.max()) * .035, .0008))
    entrance = float(audible[0] * 128 / sr) if audible.size else 0.0
    method = "Beat This! final0"
    try:
        device = torch_device(song.get("device"), 2)
        try:
            beats, downs = File2Beats(device=device)(str(working))
        except RuntimeError:
            if device != "cuda":
                raise
            torch.cuda.empty_cache()
            beats, downs = File2Beats(device="cpu")(str(working))
        if len(beats) < 4:
            raise ValueError("Beat This! returned too few beats.")
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"Beat This! unavailable: {exc}", flush=True)
        method = "librosa onset/tempo fallback (downbeats unavailable)"
        _, beats = librosa.beat.beat_track(y=y, sr=sr, units="time", trim=False)
        downs = []
    return tempo(beats, downs, duration, entrance, method)

def chroma(y, sr, hop, low=False, tuning=0.0):
    c = np.abs(librosa.cqt(y, sr=sr, hop_length=hop,
                          fmin=librosa.note_to_hz("C1" if low else "C2"),
                          n_bins=36 if low else 60, tuning=tuning))
    c = np.maximum(c - .48 * (np.roll(c, 1, axis=0) + np.roll(c, -1, axis=0)), 0)
    octaves = c.reshape(-1, 12, c.shape[-1])
    if low:
        octaves = octaves * np.array([1.0, .85, .30])[:, None, None]
    folded = (octaves ** 1.35).sum(axis=0)
    return folded / np.maximum(folded.sum(axis=0, keepdims=True), 1e-8)

def basic_chords(chart, grid):
    """Reduce the draft to basic chord names and suppress weak passing changes."""
    import re

    period = 60 / (grid.get("bpm") or 120)
    merged = []
    for change in chart["changes"]:
        match = re.fullmatch(r"([A-G][#b]?)(.*)", change["name"].split("/")[0])
        name = change["name"]
        if match:
            root, suffix = match.groups()
            if suffix.startswith("m") and not suffix.startswith("maj"):
                quality = "m"
            elif suffix in ("dim", "dim7"):
                quality = "dim"
            elif suffix in ("7", "7sus4"):
                quality = "7"
            else:
                quality = ""
            name = root + quality
        if merged and merged[-1]["name"] == name:
            merged[-1]["confidence"] = max(merged[-1]["confidence"], change["confidence"])
        else:
            merged.append({**change, "name": name})
    simplified = []
    for i, change in enumerate(merged):
        following = merged[i+1] if i+1 < len(merged) else None
        if simplified and following and change["time"] > 0 and change["name"] != "N":
            span = following["time"] - change["time"]
            passing = simplified[-1]["name"] == following["name"]
            if span < 1.35 * period and change["confidence"] < (.7 if passing else .35):
                continue
        if simplified and simplified[-1]["name"] == change["name"]:
            continue
        simplified.append(change)
    return {**chart, "changes": simplified, "method": chart["method"] + " (basic chart)"}


def chord_analysis(working, stems, grid, key_override=None):
    import soundfile as sf

    sr, hop = 22050, 256
    harmonic = []
    for name in ("piano", "guitar", "other", "bass"):
        if name in stems:
            component, _ = librosa.load(stems[name], sr=sr)
            harmonic.append(component * (.5 if name == "bass" else 1))
    original, _ = librosa.load(working, sr=sr)
    original_harmony = librosa.effects.harmonic(original, margin=2)
    filtered = librosa.effects.harmonic(np.sum(harmonic, axis=0), margin=2) if harmonic else original_harmony
    tuning = librosa.estimate_tuning(y=filtered, sr=sr)
    harmony = chroma(filtered, sr, hop, tuning=tuning)
    reference = chroma(original_harmony, sr, hop, tuning=tuning) if harmonic else harmony
    bass_audio, _ = librosa.load(stems.get("bass", working), sr=sr)
    bass = chroma(bass_audio, sr, hop, low=True, tuning=tuning)
    duration = sf.info(working).duration
    times = sorted(set([0.0] + [t for t in grid["beats"] if .12 < t < duration - .12]))
    windows = list(zip(times, times[1:] + [duration]))
    total = np.mean(harmony, axis=1)
    key_profiles = ([6.35,2.23,3.48,2.33,4.38,4.09,2.52,5.19,2.39,3.66,2.29,2.88],
                    [6.33,2.68,3.52,5.38,2.60,3.53,2.54,4.75,3.98,2.69,3.34,3.17])
    selected = manual_key(key_override)
    if selected:
        key_root, mode = selected
        key = NOTES[key_root] + ("m" if mode == "minor" else "")
        key_margin = 1.0
        key_strength = 1.0
        key_source = "manual"
    else:
        key_matches = sorted(((float(np.corrcoef(total, np.roll(profile, root))[0, 1]), NOTES[root] + suffix)
                              for profile, suffix in zip(key_profiles, ("", "m")) for root in range(12)), reverse=True)
        key = key_matches[0][1] if np.isfinite(key_matches[0][0]) else ""
        key_root = NOTES.index(key[:-1] if key.endswith("m") else key) if key else 0
        mode = "minor" if key.endswith("m") else "major"
        key_margin = round(key_matches[0][0] - key_matches[1][0], 3) if key else 0
        key_strength = min(1.0, max(0.0, (key_margin - .01) / .03)) if key else 0.0
        key_source = "auto"

    labels, templates, roots, suffixes = [], [], [], []
    for root in range(12):
        for suffix, intervals in QUALITIES.items():
            pitches = np.zeros(12)
            for interval in intervals:
                pitches[(root + interval) % 12] = {0: 1.0, 7: .78}.get(interval, .84)
            labels.append(NOTES[root] + suffix)
            templates.append(pitches / np.linalg.norm(pitches))
            roots.append(root)
            suffixes.append(suffix)
    templates = np.asarray(templates)
    if mode == "major":
        expected = {
            0: {"", "maj7", "7", "6", "9", "add9", "sus2", "sus4"},
            2: {"m", "m7", "m9", "m6"},
            4: {"m", "m7", "m9", "m6"},
            5: {"", "maj7", "7", "6", "9", "add9", "sus2", "sus4"},
            7: {"", "7", "maj7", "6", "9", "add9", "sus2", "sus4", "7sus4"},
            9: {"m", "m7", "m9", "m6"},
            11: {"dim", "dim7"},
        }
    else:
        expected = {
            0: {"m", "m7", "m9", "m6"},
            2: {"dim", "dim7"},
            3: {"", "maj7", "7", "6", "9", "add9", "sus2", "sus4"},
            5: {"m", "m7", "m9", "m6"},
            7: {"m", "m7", "m9", "m6", "", "7", "sus4", "7sus4"},
            8: {"", "maj7", "6", "9", "add9", "sus2", "sus4"},
            10: {"", "7", "maj7", "sus2", "sus4"},
            11: {"dim", "dim7"},
        }
    bonuses = []
    for root, suffix in zip(roots, suffixes):
        if not key or not key_strength:
            bonuses.append(0.0)
            continue
        degree = (root - key_root) % 12
        allowed = expected.get(degree)
        if allowed is None:
            bonuses.append(-.06 * key_strength)
        elif suffix in allowed:
            bonuses.append(.10 * key_strength)
        elif suffix in ("sus2", "sus4", "5"):
            bonuses.append(.04 * key_strength)
        else:
            bonuses.append(.03 * key_strength)
    key_bonus = np.asarray(bonuses)
    quality_penalty = np.asarray([QUALITY_PENALTY.get(suffix, .10) for suffix in suffixes])

    scores, bass_profiles, energies = [], [], []
    for start, end in windows:
        i, j = int(start * sr / hop), int(end * sr / hop)
        j = max(i + 1, j)
        harmonic_profile = harmony[:, i:j].mean(axis=1)
        low = bass[:, i:j].mean(axis=1)
        original_profile = reference[:, i:j].mean(axis=1)
        frame = filtered[int(start * sr):int(end * sr)]
        energies.append(float(np.sqrt(np.mean(frame**2))) if frame.size else 0.0)
        stem_scores = templates @ (harmonic_profile / max(np.linalg.norm(harmonic_profile), 1e-8))
        mix_scores = templates @ (original_profile / max(np.linalg.norm(original_profile), 1e-8))
        score = .72 * stem_scores + .28 * mix_scores + .25 * low[roots]
        score -= quality_penalty
        score += key_bonus
        scores.append(score)
        bass_profiles.append(low)
    scores = np.array(scores)
    quiet = np.array(energies) < max(.0003, np.percentile(energies, 80) * .045)
    scores = np.column_stack([scores, np.where(quiet, 1.2, .35)])
    labels.append("N")

    diatonic = set(expected) if key else set(range(12))
    base = -.09
    same_root = -.05 * key_strength + base * (1 - key_strength)
    diatonic_change = -.08 * key_strength + base * (1 - key_strength)
    other_change = -.12 * key_strength + base * (1 - key_strength)
    transitions = np.full((len(labels), len(labels)), other_change)
    for i, root_i in enumerate(roots):
        for j, root_j in enumerate(roots):
            if i == j:
                transitions[i, j] = 0
            elif root_i == root_j:
                transitions[i, j] = same_root
            elif (root_i - key_root) % 12 in diatonic and (root_j - key_root) % 12 in diatonic:
                transitions[i, j] = diatonic_change
        transitions[i, -1] = -.06
        transitions[-1, i] = -.06
    transitions[-1, -1] = 0

    path = []
    previous = scores[0]
    for emission in scores[1:]:
        alternatives = previous[:, None] + transitions
        path.append(alternatives.argmax(axis=0))
        previous = alternatives.max(axis=0) + emission
    states = [int(previous.argmax())]
    for frame in reversed(path):
        states.append(int(frame[states[-1]]))
    changes = []
    for index, (t, state, score) in enumerate(zip(times, reversed(states), scores)):
        name = labels[state]
        others = np.delete(score, state)
        certainty = float(np.clip((score[state] - others.max()) / .13, 0, 1))
        if name != "N" and index + 1 < len(bass_profiles):
            current, following = bass_profiles[index:index + 2]
            bass_note = int(np.argmax(current))
            root = roots[state]
            # Emit an inversion only when a strong non-root bass pitch persists.
            if (bass_note != root and int(np.argmax(following)) == bass_note and
                current[bass_note] > .48 and following[bass_note] > .48 and
                current[root] < .17 and certainty > .5):
                name += "/" + NOTES[bass_note]
        if not changes or changes[-1]["name"] != name:
            changes.append(dict(time=t, name=name, confidence=round(certainty, 2)))
    return dict(changes=changes, key=key,
                method="Tuned key-aware harmonic CQT from stems and original mix + bass confirmation + Viterbi",
                key_margin=key_margin, key_strength=round(key_strength, 3), key_source=key_source)
