import bisect
import math
import re
from pathlib import Path

import numpy as np
import soundfile as sf

from separation import RATE

def gain(db):
    return 10 ** (db / 20)

def mix_audio(stems, settings, frames):
    out = np.zeros((frames, 2), dtype=np.float32)
    solos = {name for name, spec in settings.items() if spec.get("solo")}
    levels = {}
    for name, path in stems.items():
        audio, rate = sf.read(path, dtype="float32", always_2d=True)
        if rate != RATE or len(audio) != frames or audio.shape[1] not in (1, 2):
            raise ValueError(f"{name} differs from the original timeline or sample rate.")
        if not np.isfinite(audio).all():
            raise ValueError(f"{name} contains invalid samples.")
        levels[name] = round(20 * math.log10(max(float(np.sqrt(np.mean(audio**2))), 1e-9)), 1)
        spec = settings.get(name, {})
        muted = spec.get("mute", name not in ("piano", "other"))
        if (solos and name not in solos) or (not solos and muted):
            continue
        pan = float(spec.get("pan", 0)) / 100
        out += audio * gain(float(spec.get("db", 0))) * np.array([1 - max(0, pan), 1 + min(0, pan)], dtype=np.float32)
    peak = float(np.abs(out).max())
    factor = min(1.0, gain(-1) / max(peak, 1e-9))
    return out * factor, dict(peak_dbfs=round(20 * math.log10(max(peak * factor, 1e-9)), 2),
                              attenuation_db=round(20 * math.log10(factor), 2),
                              stem_rms_dbfs=levels)

def original_with_count_in(source, output, lead, clicks, cue_end=None):
    cue_end = lead if cue_end is None else cue_end
    with sf.SoundFile(source) as original, sf.SoundFile(
        output, "w", original.samplerate, original.channels, subtype="PCM_24"
    ) as preview:
        frames = original.frames + lead
        for start in range(0, frames, 65536):
            count = min(65536, frames - start)
            block = np.zeros((count, original.channels), dtype=np.float32)
            silence = min(count, max(0, lead - start))
            if silence < count:
                block[silence:] = original.read(count - silence, dtype="float32", always_2d=True)
            cue_frames = min(count, max(0, cue_end - start))
            if cue_frames:
                block[:cue_frames, -1] += clicks[start:start + cue_frames]
            preview.write(block)


def stop_audio(audio, frames, tail=0):
    if frames == len(audio):
        return np.pad(audio, ((0, tail), (0, 0))) if tail else audio
    audio = audio[:frames]
    edge = min(len(audio), round(.008 * RATE))
    audio[-edge:] *= np.linspace(1, 0, edge, dtype=np.float32)[:, None]
    return np.pad(audio, ((0, tail), (0, 0))) if tail else audio


def click_plan(grid, count, frames):
    beats = np.array(grid["beats"])
    period = float(np.median(np.diff(beats[:9])))
    index = int(np.argmin(np.abs(beats - grid["entrance"])))
    anchor = float(beats[index])
    if anchor - grid["entrance"] > .14:
        anchor -= period * math.ceil((anchor - grid["entrance"] - .14) / period)
    anchor = max(0.0, anchor)
    lead_frames = int(round(max(0.0, count * period - anchor) * RATE)) if count else 0
    offset = lead_frames / RATE
    meter = grid.get("meter") or 4
    events = [(max(0.0, anchor + offset - i * period), (count - i) % meter == 0, "count-in")
              for i in range(count, 0, -1)]
    played = [beat for beat in beats if (not count or beat >= anchor - .09)
              and round(beat * RATE) < frames]
    downbeats = grid["downbeats"]
    if played and downbeats and grid.get("meter"):
        indices = {int(np.argmin(np.abs(np.asarray(played) - down))) for down in downbeats
                   if played[0] - .025 <= down <= played[-1] + .025}
        votes = [sum(index % meter == phase for index in indices) for phase in range(meter)]
        phase = max(range(meter), key=votes.__getitem__) if max(votes) > len(indices) / 2 else 0
    else:
        phase = 0
    events.extend((float(beat) + offset, i % meter == phase, "beat") for i, beat in enumerate(played))
    return lead_frames, sorted(events)

def click_samples(events, frames, db, style=None):
    audio = np.zeros(frames, dtype=np.float32)
    time = np.arange(int(RATE * .037)) / RATE
    assets = Path(__file__).resolve().parent / "Assets"
    custom = [assets / f"rio_click_{name}.wav" for name in ("beat", "accent")]
    if style == "rio" and all(path.is_file() for path in custom):
        hits = [sf.read(path, dtype="float32")[0] for path in custom]
        accent_difference = 6
    else:
        hits = [np.cos(time * 2 * np.pi * frequency) * np.exp(-time * 135)
                for frequency in (1050, 1680)]
        accent_difference = 4
    for position, accent, _ in events:
        start = max(0, int(round(position * RATE)))
        hit = hits[int(accent)]
        size = min(len(hit), frames - start)
        if size > 0:
            audio[start:start + size] += hit[:size] * gain(db - (0 if accent else accent_difference))
    if np.max(np.abs(audio)) > gain(-1):
        audio *= gain(-1) / np.max(np.abs(audio))
    return audio

def write_click(path, events, frames, db, style=None):
    sf.write(path, click_samples(events, frames, db, style), RATE, subtype="PCM_24")

def count_in_end(events):
    if not any(role == "count-in" for _, _, role in events):
        return 0
    return round(next(time for time, _, role in events if role == "beat") * RATE)

def click_checks(path, events):
    beats = [t for t, _, role in events if role == "beat"]
    if not beats:
        raise ValueError("The click has no beats on the song timeline.")
    count_in = [t for t, _, role in events if role == "count-in"]
    checkpoints = [(f"Count-in {i}", t) for i, t in enumerate(count_in, 1)]
    checkpoints += list(zip(("Start", "Middle", "End"), (beats[0], beats[len(beats)//2], beats[-1])))
    checks = []
    with sf.SoundFile(path) as handle:
        for label, t in checkpoints:
            frame = max(0, round(t * RATE))
            handle.seek(frame)
            level = float(np.max(np.abs(handle.read(min(512, handle.frames - frame), dtype="float32"))))
            checks.append(dict(location=label, expected_seconds=round(t, 4), rendered_click_found=level > .001))
    return checks

def tag(seconds):
    ms = max(0, round(seconds * 1000))
    return f"[{ms // 60000:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}]"

CHART_STAMP = re.compile(r"^\[(\d+):([0-5]\d(?:\.\d{1,3})?)\]")


def chart_seconds(line):
    match = CHART_STAMP.match(line)
    return int(match[1]) * 60 + float(match[2]) if match else None


def shift_chart(text, previous_offset, offset):
    if offset == previous_offset:
        return text
    rows = []
    for row in text.splitlines():
        match = CHART_STAMP.match(row)
        if not match:
            rows.append(row)
        elif row[match.end():].strip() == "# Count-in":
            if offset:
                rows.append(tag(0) + "# Count-in")
        else:
            rows.append(tag(chart_seconds(row) + offset - previous_offset) + row[match.end():])
    return "\n".join(rows) + "\n"


def chord_text(name):
    return f"[{name}]" if name and name != "N" else ""

def stage_lyrics(lines, changes, grid, sections, shift, repeat_chords=True):
    rows = []
    chord_times = [x["time"] for x in changes]
    assigned = set()
    for line in lines:
        start = line[0]["start"]
        word_times = [word["start"] for word in line]
        first = bisect.bisect_right(chord_times, start)
        previous = changes[first - 1]["name"] if first else ""
        close = first and start - chord_times[first - 1] < .20
        if repeat_chords or (close and first - 1 not in assigned):
            prefix = {0: [previous]}
        else:
            prefix = {}
        if close:
            assigned.add(first - 1)
        for i in range(first, len(changes)):
            change = changes[i]
            if change["time"] > line[-1]["end"] + .08:
                break
            word_index = min(range(len(line)), key=lambda j: abs(word_times[j] - change["time"]))
            prefix.setdefault(word_index, []).append(change["name"])
            assigned.add(i)
        rendered = []
        for i, word in enumerate(line):
            text = re.sub(r"[\[\]{}\r\n]", "", word["text"])
            names = prefix.get(i, [])
            rendered.append("".join(chord_text(name) for name in names) + text)
        rows.append((start, " ".join(rendered)))
    bar_anchors = [0.0] + grid["downbeats"]
    instrumental = {}
    for i, change in enumerate(changes):
        if i in assigned or change["name"] == "N":
            continue
        t = change["time"]
        if any(line[0]["start"] - .20 <= t <= line[-1]["end"] + .08 for line in lines):
            continue
        bar = bisect.bisect_right(bar_anchors, t) - 1
        instrumental.setdefault(bar, []).append(change)
    for bar, group in instrumental.items():
        rows.append((group[0]["time"], " ".join(chord_text(x["name"]) for x in group)))
    for t, name in sections:
        if name in ("Intro", "Instrumental", "Outro", "End", "Last bar", "Stop"):
            rows.append((t, "# " + name))
    if shift:
        rows.append((-shift, "# Count-in"))
    return "\n".join(tag(time + shift) + text for time, text in sorted(rows, key=lambda x: (x[0], not x[1].startswith("#")))) + "\n"

def metrics(wav, backing, stems, grid, lyrics, chords, audio_frames, shift, click_report):
    from library import probe
    source, out = probe(wav), probe(backing)
    fatal, warnings = [], [
        "Listen for instrument leakage, missing parts and separated vocal artifacts.",
        "Confirm lyric wording, chord placement, meter and click by listening.",
        "Verify the click output on the performance interface before approving the song.",
    ]
    if out["channels"] != 2 or out["sample_rate"] != RATE or sf.info(backing).frames != audio_frames:
        fatal.append("Backing channel count, sample rate or duration is invalid.")
    if any(not x["rendered_click_found"] for x in click_report):
        fatal.append("Click samples are missing at a check point.")
    if len(stems) < 6:
        warnings.append("This model separates fewer than six sources. Guitar may remain in Other.")
    if not lyrics["lines"]:
        warnings.append("Whisper found no words. Verify whether this recording is instrumental.")
    words = [w for line in lyrics["lines"] for w in line]
    if lyrics.get("warning"):
        warnings.append(lyrics["warning"])
    fraction = lyrics.get("match_fraction")
    if fraction is not None and fraction < .75:
        warnings.append(f"Only {fraction:.0%} of the supplied lyric words matched the recording. Check the line timing.")
    low_words = sum(1 for word in words if word["confidence"] < .5)
    if low_words:
        warnings.append(f"{low_words} word estimates have low confidence.")
    low_chords = sum(1 for chord in chords["changes"] if chord["name"] != "N" and chord["confidence"] < .45)
    if low_chords:
        warnings.append(f"{low_chords} chord estimates have low confidence.")
    if chords.get("key_source") != "manual" and chords.get("key_strength", 1) < .5:
        warnings.append("Key confidence is low; chord analysis used a weak key prior.")
    if not grid["meter"]:
        warnings.append("Meter could not be inferred.")
    if not grid["steady"]:
        warnings.append("Detected beat positions deviate from a fixed grid. Audition the rendered click.")
    return dict(source=source, backing=out, pre_roll_seconds=shift, errors=fatal, warnings=warnings,
                click_sample_checks=click_report, low_confidence_words=low_words,
                low_confidence_chords=low_chords)
