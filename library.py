import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FOLDERS = "SongList Sources OriginalAudio Stems BackingTracks Lyrics Chords ClickTracks StageTraxxExports Projects Logs Backups Models Downloads".split()
AUDIO = "Audio (*.wav *.mp3 *.m4a *.aac *.ogg *.flac *.opus *.aiff *.webm *.mp4 *.wma);;All files (*)"
os.environ.setdefault("TORCH_HOME", str(ROOT / "Models"))
FFMPEG = shutil.which("ffmpeg") or r"C:\ffmpeg\bin\ffmpeg.exe"
FFPROBE = shutil.which("ffprobe") or r"C:\ffmpeg\bin\ffprobe.exe"
DOWNLOAD_EXE = Path(r"C:\Program Files\4KDownload\4kvideodownloaderplus\4kvideodownloaderplus.exe")

def default_model():
    return "auto"

def connect():
    for name in FOLDERS:
        (ROOT / name).mkdir(exist_ok=True)
    db = sqlite3.connect(ROOT / "Projects" / "library.sqlite3", timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS songs (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
    return db

def get(song_id):
    with connect() as db:
        row = db.execute("SELECT payload FROM songs WHERE id=?", (song_id,)).fetchone()
    return json.loads(row[0]) if row else None

def songs():
    with connect() as db:
        return [json.loads(row[0]) for row in db.execute("SELECT payload FROM songs ORDER BY rowid")]

def save(song):
    with connect() as db:
        db.execute("INSERT INTO songs VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                   (song["id"], json.dumps(song, ensure_ascii=False)))

def patch(song_id, **values):
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        song = json.loads(db.execute("SELECT payload FROM songs WHERE id=?", (song_id,)).fetchone()[0])
        song.update(values)
        db.execute("UPDATE songs SET payload=? WHERE id=?", (json.dumps(song, ensure_ascii=False), song_id))
    return song

def delete_song(song_id):
    with connect() as db:
        db.execute("DELETE FROM songs WHERE id=?", (song_id,))

def add(title, artist="", version="", url=""):
    if not title.strip():
        raise ValueError("Enter a song title.")
    song = dict(id=uuid.uuid4().hex, title=title.strip(), artist=artist.strip(),
                version=version.strip() or "Studio", url=url.strip(), approved=False,
                status="Pending", model=default_model(), count=4, click_db=-4, click_style="rio" if (ROOT / "Assets" / "rio_click_beat.wav").is_file()
                and (ROOT / "Assets" / "rio_click_accent.wav").is_file() else None,
                steps={}, mix={}, device="auto", tune_cents=None, key_override=None, ending_keep_full=False)
    save(song)
    return song

def directory(category, song):
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", f'{song["artist"]} - {song["title"]}')
    name = (safe.strip(" .-")[:84].rstrip(" .") or "Song") + "_" + song["id"][:12]
    path = ROOT / category / name
    path.mkdir(parents=True, exist_ok=True)
    return path

def write_json(path, value):
    temp = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    os.replace(temp, path)

def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))

def transfer_destination():
    settings = ROOT / "Projects" / "export_settings.json"
    value = read_json(settings).get("destination") if settings.is_file() else None
    if value:
        return Path(value)
    target = ROOT / "iPadExports"
    target.mkdir(exist_ok=True)
    return target


def save_transfer_destination(path):
    target = Path(path)
    if not target.is_absolute() or not target.is_dir():
        raise ValueError("Choose an existing export folder.")
    settings = ROOT / "Projects" / "export_settings.json"
    settings.parent.mkdir(exist_ok=True)
    write_json(settings, {"destination": str(target)})


def command(*args):
    result = subprocess.run([str(x) for x in args], capture_output=True, text=True, encoding="utf-8",
                            errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ValueError(result.stderr.strip()[-2500:] or f"Command failed ({result.returncode}).")
    return result.stdout

def probe(path):
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError("Audio file is missing or empty.")
    raw = json.loads(command(FFPROBE, "-v", "error", "-select_streams", "a:0",
                             "-show_streams", "-show_format", "-of", "json", path))
    if not raw.get("streams"):
        raise ValueError("This file has no audio stream.")
    stream = raw["streams"][0]
    duration = float(stream.get("duration") or raw["format"].get("duration") or 0)
    if not 0.1 <= duration < 6000:
        raise ValueError("Audio duration is missing or outside the supported range.")
    return dict(duration=duration, sample_rate=int(stream["sample_rate"]),
                channels=int(stream["channels"]), codec=stream["codec_name"],
                bitrate=int(stream.get("bit_rate") or raw["format"].get("bit_rate") or 0),
                bytes=path.stat().st_size)

def file_hash(path):
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else _hash(handle)

def _hash(handle):
    digest = hashlib.sha256()
    for block in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()

def nearby_transcript(audio_path):
    lyric_path = audio_path.with_suffix(".lyrics.txt")
    if not lyric_path.is_file():
        return None
    try:
        return lyric_path.read_text(encoding="utf-8-sig").strip() or None
    except (OSError, UnicodeError) as exc:
        print(f"Unable to read lyric guide {lyric_path.name}: {exc}", flush=True)
        return None

def attach(song, path):
    path = Path(path).resolve()
    metadata = probe(path)
    command(FFMPEG, "-nostdin", "-v", "error", "-xerror", "-i", path, "-map", "0:a:0", "-f", "null", "-")
    digest = file_hash(path)
    dest = directory("OriginalAudio", song) / f"{digest[:16]}_{path.name[:90]}{path.suffix if len(path.name)>90 else ''}"
    if not dest.exists() or file_hash(dest) != digest:
        temp = dest.with_name(dest.name + ".partial")
        shutil.copyfile(path, temp)
        os.replace(temp, dest)
    transcript = nearby_transcript(path)
    if digest == song.get("audio_hash"):
        values = dict(audio=str(dest), input_metadata=metadata, approved=True)
        if transcript and not (song.get("transcript") or song.get("lyric_edits") or song.get("stage_text")):
            values.update(transcript=transcript, status="Needs export")
        return patch(song["id"], **values)
    return patch(song["id"], audio=str(dest), input_name=path.name, audio_hash=digest,
                 input_metadata=metadata, approved=True, status="Audio ready", steps={},
                 mix={}, approved_export=None, export=None, error=None, lyric_edits=None,
                 chord_edits=None, beat_edits=None, ending_at=None, stage_text=None, extra_stems={}, transcript=transcript,
                 tune_cents=None, key_override=None, ending_keep_full=False)

def import_rows(path):
    if Path(path).suffix.lower() == ".xlsx":
        from openpyxl import load_workbook
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            yield from book.active.values
        finally:
            book.close()
    else:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            yield from csv.reader(handle, delimiter="\t" if str(path).lower().endswith(".tsv") else ",")

def add_rows(rows):
    rows = iter(rows)
    first = next(rows, ())
    titles = {"title", "song", "song title"}
    labels = [str(x or "").lower().strip() for x in first]
    if any(x in titles for x in labels):
        names = [titles, {"artist"}, {"version"}, {"url", "link", "source", "youtube", "source link", "youtube/source link"}]
        indices = [next((i for i, label in enumerate(labels) if label in group), None) for group in names]
    else:
        from itertools import chain
        rows = chain((first,), rows)
        indices = [0, 1, 2, 3]
    count = 0
    for row in rows:
        values = [str(row[i] or "").strip() if i is not None and i < len(row) else "" for i in indices]
        if values[0]:
            add(*values)
            count += 1
    return count
