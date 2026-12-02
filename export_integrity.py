import re
from pathlib import Path

import soundfile as sf

from library import file_hash, read_json, write_json
from separation import RATE
from split_layout import MAIN

MANIFEST = "Export Files.json"
ORIGINAL_PREFIX = "Original with Count-in"


ORIGINAL_NAME = ORIGINAL_PREFIX + ".mp3"
LEGACY_ORIGINAL = ORIGINAL_PREFIX + ".wav"

def import_files(folder):
    folder = Path(folder)
    waves = sorted(p for p in folder.glob("*.wav") if p.is_file() and re.match(r"^\d{2} ", p.name))
    text = folder / "Lyrics and Chords.txt"
    if not waves or not text.is_file() or not text.read_text(encoding="utf-8-sig").strip():
        raise ValueError("The Stage Traxx export is missing its WAV tracks or lyric file.")
    return [*waves, text]

def verify_export(folder, create=False):
    folder = Path(folder)
    files = import_files(folder)
    meta = read_json(folder / "Song Metadata.json")
    expected_frames = round(meta["duration_seconds"] * RATE)
    names = {p.name for p in files}
    if meta["layout"] == "House LEFT / Click RIGHT":
        required = {MAIN, "02 Drums.wav", "03 Bass.wav"}
        if meta.get("separation_model", "").startswith("htdemucs_6s") and not (
            "04 Second Guitar.wav" in names or "04 Guitar Group - Second Guitar Review.wav" in names
        ):
            raise ValueError("The split export is missing its guitar track.")
    else:
        required = {"01 Backing Stereo.wav"}
        if meta["click_exported"]:
            required.add("02 Drummer Click MONO.wav")
    if not required <= names:
        raise ValueError("The Stage Traxx export is missing a required audio track.")
    for path in files[:-1]:
        info = sf.info(path)
        channels = 1 if path.name in ("02 Drummer Click MONO.wav", "06 Ending Cue.wav") else None
        if path.name in (MAIN, "01 Backing Stereo.wav"):
            channels = 2
        if (info.samplerate != RATE or info.frames != expected_frames or info.subtype != "PCM_24"
                or info.channels not in (1, 2) or (channels and channels != info.channels)
                or path.stat().st_size < expected_frames * info.channels * 3):
            raise ValueError(f"{path.name} does not match the export timeline or audio format.")
    if original := meta.get("original_file"):
        if original not in (ORIGINAL_NAME, LEGACY_ORIGINAL):
            raise ValueError("The count-in reference has an invalid filename.")
        files.append(folder / original)
    hashes = {p.name: file_hash(p) for p in files}
    manifest = folder / MANIFEST
    if create:
        write_json(manifest, hashes)
    elif manifest.is_file() and read_json(manifest) != hashes:
        raise ValueError("One or more export files differ from the original package.")
    return files, hashes
