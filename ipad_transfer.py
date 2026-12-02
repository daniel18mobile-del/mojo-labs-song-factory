import re
import shutil
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from export_integrity import verify_export
import soundfile as sf

from library import FFMPEG, command, file_hash, read_json, transfer_destination, write_json

MARKER = "Song Factory Transfer.json"


def stage_for_ipad(song, root=None):
    root = transfer_destination() if root is None else Path(root)
    if not root.is_dir():
        raise OSError(f"The iPad transfer folder is unavailable: {root}")
    source = Path(song["export"])
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", song["title"]).strip(" .")[:100].rstrip(" .")
    if not name or re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", name.split(".")[0], re.I):
        name = f"Song {name}".strip()
    song_folder = root / name
    files, hashes = verify_export(source)
    previous = transfer_marker(song_folder)
    if previous and previous.get("song_id") != song["id"]:
        raise ValueError(f"{song_folder} belongs to a different song.")
    signature = dict(song_id=song["id"], revision=source.name, source_hashes=hashes,
                     format="mp3-320-cbr-stereo")
    current = previous and all(previous.get(key) == value for key, value in signature.items())
    if not current or not matches_files(song_folder, previous.get("files", {})):
        signature["files"] = {}
        publish(song_folder, files, signature, previous)
    archive_legacy(song_folder, song["id"])
    return song_folder


def transfer_marker(folder):
    path = folder / MARKER
    return read_json(path) if path.is_file() else None


def matches_files(folder, hashes):
    try:
        return bool(hashes) and all(file_hash(folder / name) == digest for name, digest in hashes.items())
    except OSError:
        return False


def backup_folder(song_folder, revision):
    backups = song_folder / "Backups"
    backups.mkdir(exist_ok=True)
    label = re.sub(r"[^A-Za-z0-9_. -]", "_", str(revision or "")).strip(" .")[:80]
    target = backups / f"Stage Traxx {label or datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}"
    if target.exists():
        target = target.with_name(f"{target.name} {uuid4().hex[:6]}")
    return target


def encode_mp3(source, target):
    command(FFMPEG, "-nostdin", "-v", "error", "-i", source, "-map", "0:a:0",
            "-map_metadata", "-1", "-codec:a", "libmp3lame", "-b:a", "320k",
            "-joint_stereo", "0", "-write_xing", "1", target)
    before, after = sf.info(source), sf.info(target)
    # LAME can add a few samples of end padding at certain cut points.
    if ((after.samplerate, after.channels) != (before.samplerate, before.channels)
            or not 0 <= after.frames - before.frames <= before.samplerate // 1000):
        raise ValueError(f"MP3 timeline or channel count changed: {target.name}")
    return after.frames


def publish(song_folder, files, signature, previous):
    pending = song_folder.with_name(f".Song Factory Transfer {uuid4().hex}")
    pending.mkdir()
    try:
        decoded_frames = None
        for file in files:
            source_name = file.name
            encode = file.suffix.lower() == ".wav"
            if encode:
                copied = pending / file.with_suffix(".mp3").name
                frames = encode_mp3(file, copied)
                if file.name[:2].isdigit():
                    if decoded_frames not in (None, frames):
                        raise ValueError(f"MP3 performance tracks are misaligned: {copied.name}")
                    decoded_frames = frames
            else:
                copied = pending / source_name
                shutil.copy2(file, copied)
            if file_hash(file) != signature["source_hashes"][source_name]:
                raise OSError(f"The source changed during transfer: {file.name}")
            digest = file_hash(copied)
            if not encode and digest != signature["source_hashes"][source_name]:
                raise OSError(f"The copied file did not match the export: {file.name}")
            signature["files"][copied.name] = digest
        write_json(pending / MARKER, signature)
        if not song_folder.exists():
            pending.rename(song_folder)
            return
        names = set(signature["files"]) | set(signature["source_hashes"]) | {MARKER}
        if previous:
            # Older transfer markers did not list the files they owned.
            names.update(previous.get("files") or (
                file.name for file in song_folder.iterdir()
                if file.is_file() and re.fullmatch(r"\d{2} .+\.(?:wav|mp3)", file.name, re.I)
            ))
        names = {name.casefold() for name in names}
        existing = [file for file in song_folder.iterdir()
                    if file.is_file() and file.name.casefold() in names]
        backup = None
        moved, installed = [], []
        try:
            if existing:
                backup = backup_folder(song_folder, (previous or {}).get("revision"))
                backup.mkdir()
                for file in existing:
                    archived = backup / file.name
                    file.rename(archived)
                    moved.append((archived, file))
            for name in (*signature["files"], MARKER):
                target = song_folder / name
                (pending / name).rename(target)
                installed.append(target)
        except OSError:
            for target in reversed(installed):
                target.rename(pending / target.name)
            for archived, file in reversed(moved):
                archived.rename(file)
            if backup:
                backup.rmdir()
            raise
    finally:
        if pending.exists():
            for file in pending.iterdir():
                file.unlink()
            pending.rmdir()


def archive_legacy(song_folder, song_id):
    for folder in song_folder.glob("Stage Traxx *"):
        if not folder.is_dir():
            continue
        try:
            marker = transfer_marker(folder)
        except ValueError:
            continue
        if marker and marker.get("song_id") == song_id:
            folder.rename(backup_folder(song_folder, marker.get("revision")))
