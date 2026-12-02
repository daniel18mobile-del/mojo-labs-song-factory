"""Read-only audit of the current song library and exports."""
import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import soundfile as sf

from library import ROOT, read_json, songs


def level(path):
    if not path or not Path(path).is_file():
        return None
    try:
        with sf.SoundFile(path) as handle:
            total = count = 0.0
            for block in handle.blocks(blocksize=65536, dtype="float32", always_2d=True):
                total += float(np.sum(block * block))
                count += block.size
        return round(20 * math.log10(max(math.sqrt(total / count), 1e-12)), 2) if count else None
    except (OSError, RuntimeError, ValueError):
        return None


def audit(song):
    steps = song.get("steps", {})
    separation = steps.get("separation", {}).get("value", {})
    files = separation.get("files", {})
    tuning = steps.get("tuning", {}).get("value", {})
    export = Path(song["export"]) if song.get("export") else None
    meta = report = lyrics = chords = None
    if export and export.is_dir():
        if (export / "Song Metadata.json").is_file():
            meta = read_json(export / "Song Metadata.json")
        if (export / "Quality Control.json").is_file():
            report = read_json(export / "Quality Control.json")
        if (export / "Word Timing.json").is_file():
            lyrics = read_json(export / "Word Timing.json")
        if (export / "Chord Timeline.json").is_file():
            chords = read_json(export / "Chord Timeline.json")
    lyrics = lyrics or song.get("lyric_edits") or steps.get("lyrics", {}).get("value", {})
    chords = chords or song.get("chord_edits") or steps.get("chords", {}).get("value", {})

    issues = []
    flags = {"error": 0, "warning": 0, "info": 0}

    def add(severity, message):
        issues.append((severity, message))
        flags[severity] += 1

    if not song.get("audio"):
        add("warning", "No audio attached")
    elif not Path(song["audio"]).is_file():
        add("error", "Attached audio file is missing")
    if not export or not export.is_dir():
        add("error", "No export package")
    elif report:
        if report.get("errors"):
            add("error", "Quality Control errors: " + "; ".join(report["errors"]))
        if report.get("warnings"):
            add("info", f"{len(report['warnings'])} Quality Control warnings")
    else:
        add("warning", "Export is missing Quality Control.json")

    engine = separation.get("engine") or separation.get("model") or song.get("model")
    if separation.get("fallback"):
        add("info", f"Separation fallback: {separation['fallback'].get('from')} -> {engine}")
    silent = list(separation.get("silent_stems") or [])
    levels = {}
    for stem in ("drums", "bass"):
        value = level(files.get(stem))
        levels[stem] = value
        if value is None:
            add("error", f"Missing {stem} stem")
        elif value < -60:
            add("error", f"{stem} stem is effectively silent ({value} dBFS)")
            if stem not in silent:
                silent.append(stem)

    if not tuning and song.get("tune_cents") is None:
        add("info", "No tuning stage yet; reprocess to detect tuning")
    cents = song.get("tune_cents") if song.get("tune_cents") is not None else tuning.get("cents")
    if cents is not None and abs(float(cents)) >= .5:
        add("info", f"Tuning correction {float(cents):+.1f} cents")

    chord_key = steps.get("chords", {}).get("key") or []
    lyric_key = steps.get("lyrics", {}).get("key") or []
    if chord_key and chord_key[0] != "cqt-v5" and not song.get("chord_edits"):
        add("info", "Chord cache is older than cqt-v5")
    if lyric_key and lyric_key[0] != "whisper-v3" and not song.get("lyric_edits"):
        add("info", "Lyric cache is older than whisper-v3")

    changes = chords.get("changes", []) if chords else []
    low_chords = sum(1 for change in changes if change.get("name") != "N" and change.get("confidence", 1) < .45)
    if low_chords:
        add("warning", f"{low_chords} low-confidence chord changes")
    if chords.get("key_source") != "manual" and chords.get("key_strength", 1) < .5:
        add("warning", f"Weak key confidence ({chords.get('key_strength')})")
    if chords.get("method", "").startswith("Ultimate Guitar"):
        add("info", "Chords imported from Ultimate Guitar")

    words = [word for line in lyrics.get("lines", []) for word in line] if lyrics else []
    low_words = sum(1 for word in words if word.get("confidence", 1) < .5)
    low_lines = sum(1 for line in lyrics.get("lines", []) if line and
                    sum(word.get("confidence", 1) for word in line) / len(line) < .55) if lyrics else 0
    if low_words:
        add("warning", f"{low_words} low-confidence words")
    if low_lines:
        add("warning", f"{low_lines} low-confidence lyric lines")
    if lyrics.get("warning"):
        add("info", lyrics["warning"])
    if lyrics.get("low_confidence_retries"):
        add("info", f"Lyric retries applied: {lyrics['low_confidence_retries']}")

    if song.get("status") not in ("Ready", "Needs review"):
        add("info", f"Status: {song.get('status')}")
    return {
        "title": song.get("title"),
        "artist": song.get("artist"),
        "status": song.get("status"),
        "model": song.get("model"),
        "engine": engine,
        "device": separation.get("device"),
        "export": song.get("export"),
        "export_exists": bool(export and export.is_dir()),
        "tuning_cents": cents,
        "tuning_source": (meta or {}).get("tuning_source") or tuning.get("method"),
        "key": chords.get("key") if chords else None,
        "key_source": chords.get("key_source") if chords else None,
        "key_strength": chords.get("key_strength") if chords else None,
        "chords": len(changes),
        "low_confidence_chords": low_chords,
        "lyrics": len(words),
        "low_confidence_words": low_words,
        "low_confidence_lines": low_lines,
        "stem_rms_dbfs": levels,
        "silent_stems": silent,
        "issues": [{"severity": severity, "message": message} for severity, message in issues],
        "counts": flags,
    }


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", help="Report path; defaults to Logs/setlist_audit_<timestamp>.json")
    args = parser.parse_args()
    entries = [audit(song) for song in songs()]
    counts = {"error": 0, "warning": 0, "info": 0}
    for entry in entries:
        for key in counts:
            counts[key] += entry["counts"][key]
    for entry in entries:
        marker = "ERROR" if entry["counts"]["error"] else "WARN" if entry["counts"]["warning"] else "OK"
        print(f"[{marker}] {entry['title']} — {entry['engine'] or entry['model']} — {entry['status']}")
        print(f"        bass={entry['stem_rms_dbfs'].get('bass')} dBFS drums={entry['stem_rms_dbfs'].get('drums')} dBFS "
              f"key={entry['key']} ({entry['key_source']}, strength {entry['key_strength']}) "
              f"chords={entry['chords']} low={entry['low_confidence_chords']} "
              f"words={entry['lyrics']} low={entry['low_confidence_words']}")
        for issue in entry["issues"]:
            print(f"        {issue['severity'].upper()}: {issue['message']}")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = Path(args.json) if args.json else ROOT / "Logs" / f"setlist_audit_{stamp}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"generated": stamp, "summary": counts, "songs": entries},
                                 indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSummary: {counts['error']} errors, {counts['warning']} warnings, {counts['info']} notes")
    print("Report:", target)


if __name__ == "__main__":
    main()
