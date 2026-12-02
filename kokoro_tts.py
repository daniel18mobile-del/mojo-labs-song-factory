import hashlib
import json
import os
import subprocess
from pathlib import Path
from urllib.request import Request, urlopen

from library import ROOT

CONFIG = ROOT / "Projects" / "kokoro.json"
CACHE = ROOT / "Models" / "kokoro_cache"
DEFAULT_URL = "http://localhost:8880"
DEFAULT_VOICE = "am_michael"
DEFAULT_CONTAINER = "kokoro"
_KEY = None


def config():
    data = {}
    if CONFIG.is_file():
        try:
            data = json.loads(CONFIG.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    return {
        "url": os.environ.get("KOKORO_URL") or data.get("url") or DEFAULT_URL,
        "voice": os.environ.get("KOKORO_VOICE") or data.get("voice") or DEFAULT_VOICE,
        "container": os.environ.get("KOKORO_CONTAINER") or data.get("container") or DEFAULT_CONTAINER,
    }


def save_voice(voice):
    data = config()
    data["voice"] = voice
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(data, indent=2), encoding="utf-8")


def api_key():
    global _KEY
    if _KEY:
        return _KEY
    value = os.environ.get("KOKORO_API_KEY", "").strip()
    if value:
        _KEY = value
        return value
    container = config()["container"]
    try:
        result = subprocess.run(
            ["docker", "exec", container, "sh", "-lc", "cat /var/lib/kokoro/.api_key"],
            capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode == 0 and result.stdout.strip():
            _KEY = result.stdout.strip()
            return _KEY
    except (OSError, subprocess.SubprocessError):
        pass
    raise ValueError("Kokoro API key unavailable. Start the kokoro container or set KOKORO_API_KEY.")


def request(path, body=None, timeout=60):
    headers = {"Authorization": "Bearer " + api_key()}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = Request(config()["url"] + path, data=data, headers=headers)
    with urlopen(req, timeout=timeout) as response:
        return response.read()


def list_voices():
    data = json.loads(request("/v1/voices").decode("utf-8"))
    return data.get("voices", [])


def synthesize(text, target, voice=None, speed=1.0):
    body = {
        "model": "tts-1",
        "input": text,
        "voice": voice or config()["voice"],
        "response_format": "wav",
        "speed": float(speed),
    }
    audio = request("/v1/audio/speech", body)
    if not audio:
        raise ValueError("Kokoro returned empty audio.")
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(audio)
    return target


def synthesize_cached(text, voice=None, speed=1.0):
    voice = voice or config()["voice"]
    key = hashlib.sha1(f"{voice}|{speed:.2f}|{text}".encode("utf-8")).hexdigest()[:16]
    target = CACHE / f"{voice}_{speed:.2f}_{key}.wav"
    if target.is_file() and target.stat().st_size:
        return target
    CACHE.mkdir(parents=True, exist_ok=True)
    return synthesize(text, target, voice=voice, speed=speed)
