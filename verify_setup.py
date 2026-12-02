"""Verify that this PC has everything Song Factory needs."""
import shutil
import subprocess
import sys
from pathlib import Path

from download_audio import DOWNLOADER
from library import DOWNLOAD_EXE, FFMPEG, FFPROBE, ROOT, transfer_destination
from separation import ROFORMER_MODEL, ROFORMER_MODEL_DIR, ROFORMER_YAML, SEPARATOR_PYTHON

failures = []


def check(label, condition, detail="", optional=False):
    print(f"[{'OK' if condition else 'OPTIONAL' if optional else 'FAIL'}] {label}{(' — ' + detail) if detail else ''}")
    if not condition and not optional:
        failures.append(label)


def command(path, *args):
    try:
        result = subprocess.run([str(path), *args], capture_output=True, text=True,
                                encoding="utf-8", errors="replace",
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=20)
        return result.returncode == 0, (result.stdout + result.stderr).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


def separator_check():
    if not SEPARATOR_PYTHON.is_file():
        return False, "separator Python missing"
    code = ("import torch, onnxruntime, soundfile, audio_separator; "
            "print(torch.__version__, torch.cuda.is_available(), onnxruntime.__version__)")
    return command(SEPARATOR_PYTHON, "-c", code)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    check("App Python", sys.version_info >= (3, 10), sys.version.split()[0])
    for name in ("PySide6", "torch", "torchaudio", "demucs", "soundfile", "librosa", "whisper", "beat_this", "scipy", "numpy"):
        try:
            __import__(name)
            check(f"Import {name}", True)
        except Exception as exc:
            check(f"Import {name}", False, str(exc))
    try:
        import torch
        check("CUDA available", torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU only", optional=True)
    except Exception as exc:
        check("CUDA available", False, str(exc), optional=True)
    check("FFmpeg", Path(FFMPEG).is_file(), str(FFMPEG))
    check("FFprobe", Path(FFPROBE).is_file(), str(FFPROBE))
    ok, _ = command(FFMPEG, "-hide_banner", "-filters")
    check("FFmpeg rubberband", ok and "rubberband" in _, "", optional=True)
    check("yt-dlp", DOWNLOADER.is_file(), str(DOWNLOADER), optional=True)
    check("4K Downloader", DOWNLOAD_EXE.is_file(), str(DOWNLOAD_EXE), optional=True)
    check("Node", shutil.which("node") is not None, shutil.which("node") or "not found", optional=True)
    ok, detail = separator_check()
    check("Separator environment", ok, detail.splitlines()[-1] if detail else "", optional=True)
    check("RoFormer model", (ROFORMER_MODEL_DIR / ROFORMER_MODEL).is_file(), str(ROFORMER_MODEL_DIR / ROFORMER_MODEL), optional=True)
    check("RoFormer YAML", (ROFORMER_MODEL_DIR / ROFORMER_YAML).is_file(), str(ROFORMER_MODEL_DIR / ROFORMER_YAML), optional=True)
    check("UVR karaoke model", (ROOT / "Models" / "UVR" / "UVR_MDXNET_KARA_2.onnx").is_file(), "", optional=True)
    check("Beat This model", (ROOT / "Models" / "hub" / "checkpoints" / "beat_this-final0.ckpt").is_file(), "", optional=True)
    check("Whisper small", (ROOT / "Models" / "whisper" / "small.pt").is_file(), "", optional=True)
    check("Whisper turbo", (ROOT / "Models" / "whisper" / "large-v3-turbo.pt").is_file(), "", optional=True)
    target = transfer_destination()
    check("Stage Traxx export folder", target.is_dir(), str(target))
    for folder in ("Projects", "Logs", "StageTraxxExports", "Stems", "OriginalAudio"):
        target = ROOT / folder
        try:
            target.mkdir(exist_ok=True)
            probe = target / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            check(f"Writable {folder}", True)
        except OSError as exc:
            check(f"Writable {folder}", False, str(exc))
    print(f"\n{len(failures)} missing or failed checks")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
