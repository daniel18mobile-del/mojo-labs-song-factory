import shutil
from pathlib import Path
from uuid import uuid4

from library import ROOT, directory, probe
from sources import watch_url

LOCAL_DOWNLOADER = ROOT / "Tools" / "yt-dlp.exe"
DOWNLOADER = (LOCAL_DOWNLOADER if LOCAL_DOWNLOADER.is_file()
              else Path(shutil.which("yt-dlp") or LOCAL_DOWNLOADER))

def download_job(song):
    url = watch_url(song["url"])
    if not song.get("download_approved") or song.get("native_download_url") != url:
        raise ValueError("Approve automated downloading for this exact recording first.")
    folder = directory("Downloads", song) / f"Direct_{uuid4().hex[:12]}"
    folder.mkdir()
    return folder, download_arguments(folder, url)

def download_arguments(folder, url):
    return [
        "--ignore-config", "--no-playlist", "--no-progress", "--no-cache-dir",
        "--js-runtimes", "node", "--socket-timeout", "20",
        "--retries", "2", "--fragment-retries", "2",
        "--format", "bestaudio[protocol=https]/bestaudio[protocol=http]",
        "--output", str(folder / "%(id)s.%(ext)s"), "--", url,
    ]

def completed_audio(folder):
    files = [p for p in Path(folder).iterdir() if p.is_file()
             and p.suffix.lower() in (".aac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav", ".webm")]
    if len(files) != 1:
        raise ValueError("The downloader did not produce one complete audio file.")
    probe(files[0])
    return files[0]
