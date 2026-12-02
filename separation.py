import json
import os
import shutil
import sys
import uuid
from pathlib import Path

from library import FFMPEG, ROOT, command, directory, probe

RATE = 44100
MODELS = ("auto", "bs_roformer_sw", "htdemucs_6s", "htdemucs_6s_refined", "htdemucs_ft")
MODEL_LABELS = {
    "auto": "Auto (best available)",
    "bs_roformer_sw": "BS-RoFormer-SW 6-stem (best)",
    "htdemucs_6s": "Demucs 6-stem (fast)",
    "htdemucs_6s_refined": "Demucs 6-stem, 2 shifts",
    "htdemucs_ft": "Demucs fine-tuned 4-stem",
}
STANDARD = ("vocals", "drums", "bass", "guitar", "piano", "other")
REQUIRED_STEMS = ("drums", "bass")
SILENT_STEM_DBFS = -60
ROFORMER_MODEL_DIR = ROOT / "Models" / "roformer"
ROFORMER_MODEL = "BS-Roformer-SW.ckpt"
ROFORMER_YAML = "BS-Roformer-SW.yaml"
ROFORMER_OVERLAP = 4
ROFORMER_SEGMENT_SIZE = 256


def roformer_available():
    return ((ROOT / ".separator-test" / "Scripts" / "python.exe").is_file()
            and (ROFORMER_MODEL_DIR / ROFORMER_MODEL).is_file()
            and (ROFORMER_MODEL_DIR / ROFORMER_YAML).is_file())


def resolve_model(model):
    if model in (None, "", "auto"):
        return "bs_roformer_sw" if roformer_available() else "htdemucs_6s_refined"
    return model


def alternate_model(model):
    if model == "bs_roformer_sw":
        return "htdemucs_6s_refined"
    return "bs_roformer_sw" if roformer_available() else None


def separator_python():
    override = os.environ.get("SONG_FACTORY_SEPARATOR_PYTHON")
    candidates = ([Path(override)] if override else []) + [
        ROOT / ".separator-test" / "Scripts" / "python.exe",
        Path(sys.executable),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return Path(sys.executable)


SEPARATOR_PYTHON = separator_python()


def working_audio(song):
    target = directory("OriginalAudio", song) / f'{song["audio_hash"][:16]}_working.wav'
    if target.is_file():
        try:
            info = probe(target)
            if (info["sample_rate"] == RATE and info["channels"] == 2
                    and abs(info["duration"] - song["input_metadata"]["duration"]) <= .25
                    and target.stat().st_size >= round(info["duration"] * RATE) * 6 - 6):
                return target
        except ValueError:
            pass
    temp = target.with_suffix(".partial.wav")
    command(FFMPEG, "-y", "-nostdin", "-v", "error", "-xerror", "-i", song["audio"],
            "-map", "0:a:0", "-ar", RATE, "-ac", 2, "-c:a", "pcm_s24le", temp)
    info = probe(temp)
    if abs(info["duration"] - song["input_metadata"]["duration"]) > max(0.25, info["duration"] * .02):
        raise ValueError("Decoded duration differs from the source metadata.")
    os.replace(temp, target)
    return target


def torch_device(preference, required_gib=3):
    import torch
    if preference == "cpu" or not torch.cuda.is_available():
        return "cpu"
    try:
        free, _ = torch.cuda.mem_get_info()
        return "cuda" if free >= required_gib * 1024**3 else "cpu"
    except RuntimeError:
        return "cpu"


def separation_cache_key(song, digest):
    label = resolve_model(song.get("model", "auto"))
    if label == "bs_roformer_sw":
        model = ROFORMER_MODEL_DIR / ROFORMER_MODEL
        stat = model.stat() if model.is_file() else None
        return [digest, label, ROFORMER_OVERLAP, ROFORMER_SEGMENT_SIZE,
                stat.st_size if stat else 0, stat.st_mtime_ns if stat else 0]
    shifts = 2 if label.endswith("_refined") else 0
    return [digest, label, shifts, .5 if shifts else .25]


def stem_health(files):
    import numpy as np
    import soundfile as sf

    levels = {}
    for stem in REQUIRED_STEMS:
        path = files.get(stem)
        if not path:
            levels[stem] = None
            continue
        try:
            audio, _ = sf.read(path, dtype="float32", always_2d=True)
            levels[stem] = round(20 * np.log10(max(float(np.sqrt(np.mean(audio * audio))), 1e-12)), 2)
        except (OSError, RuntimeError, ValueError):
            levels[stem] = None
    silent = [stem for stem in REQUIRED_STEMS
              if levels.get(stem) is None or levels[stem] < SILENT_STEM_DBFS]
    return levels, silent


def discard_result(result):
    folders = {Path(path).parent for path in result.get("files", {}).values()}
    for folder in folders:
        if folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)


def run_engine(model, song, working):
    if model == "bs_roformer_sw":
        return roformer_separate(song, working)
    return demucs_separate({**song, "model": model}, working)


def decorate(result, requested, fallback=None):
    levels, silent = stem_health(result["files"])
    return {**result, "requested_model": requested, "stem_levels": levels,
            "silent_stems": silent, "fallback": fallback}


def separate(song, working):
    requested = song.get("model", "auto")
    primary = resolve_model(requested)
    try:
        primary_result = run_engine(primary, song, working)
    except (OSError, RuntimeError, ValueError) as exc:
        alternate = alternate_model(primary)
        if requested != "auto" or not alternate:
            raise
        print(f"{primary} failed; trying {alternate}: {exc}", flush=True)
        alternate_result = run_engine(alternate, song, working)
        return decorate(alternate_result, requested,
                        {"from": primary, "reason": f"failed: {exc}"})

    primary_levels, primary_silent = stem_health(primary_result["files"])
    chosen, fallback = primary_result, None
    if primary_silent:
        alternate = alternate_model(primary)
        if alternate:
            print(f"{primary} produced silent {', '.join(primary_silent)}; "
                  f"trying {alternate}", flush=True)
            try:
                alternate_result = run_engine(alternate, song, working)
            except (OSError, RuntimeError, ValueError) as exc:
                print(f"Fallback {alternate} failed: {exc}", flush=True)
            else:
                alternate_levels, alternate_silent = stem_health(alternate_result["files"])
                if len(alternate_silent) < len(primary_silent):
                    discard_result(primary_result)
                    chosen = alternate_result
                    fallback = {"from": primary,
                                "reason": f"silent {', '.join(primary_silent)}"}
                else:
                    discard_result(alternate_result)
        else:
            print(f"{primary} produced silent {', '.join(primary_silent)}; "
                  "no fallback engine available", flush=True)
    return decorate(chosen, requested, fallback)


def demucs_separate(song, working):
    import soundfile as sf
    import torch
    from demucs.apply import apply_model
    from demucs.pretrained import get_model

    torch.set_num_threads(min(8, os.cpu_count() or 2))
    label = song["model"]
    model_name = label.replace("_refined", "")
    model = get_model(model_name).eval()
    audio, rate = sf.read(working, dtype="float32", always_2d=True)
    if rate != model.samplerate:
        raise ValueError("Demucs requires a different input sample rate.")
    mix = torch.from_numpy(audio.T.copy())
    ref = mix.mean(0)
    std = ref.std().clamp_min(1e-8)
    normalized = (mix - ref.mean()) / std
    device = torch_device(song.get("device"))
    print(f"Demucs {label} on {device}", flush=True)
    shifts = 2 if label.endswith("_refined") else 0
    overlap = .5 if shifts else .25
    try:
        separated = apply_model(model, normalized[None], shifts=shifts,
                                overlap=overlap, device=device, progress=True)[0]
        used_device = device
    except RuntimeError as exc:
        if device != "cuda":
            raise
        print(f"CUDA failed; retrying Demucs on CPU: {exc}", flush=True)
        model.cpu()
        torch.cuda.empty_cache()
        separated = apply_model(model, normalized[None], shifts=shifts,
                                overlap=overlap, device="cpu", progress=True)[0]
        used_device = "cpu"
    target = directory("Stems", song) / f'{song["audio_hash"][:16]}_{label}_{uuid.uuid4().hex[:8]}'
    target.mkdir()
    files = {}
    for name, samples in zip(model.sources, separated):
        out = target / f"{name}.wav"
        sf.write(out, (samples.cpu().T * std + ref.mean()).numpy(), RATE, subtype="FLOAT")
        files[name] = str(out)
    return dict(files=files, device=used_device, engine="demucs", model=label,
                settings={"shifts": shifts, "overlap": overlap})


def roformer_separate(song, working):
    model = ROFORMER_MODEL_DIR / ROFORMER_MODEL
    if not model.is_file() or not (ROFORMER_MODEL_DIR / ROFORMER_YAML).is_file():
        raise ValueError(f"BS-RoFormer model files are missing from {ROFORMER_MODEL_DIR}.")
    if SEPARATOR_PYTHON == Path(sys.executable):
        try:
            import audio_separator  # noqa: F401
        except ImportError as exc:
            raise ValueError("BS-RoFormer needs .separator-test or audio-separator in the app environment.") from exc

    target = directory("Stems", song) / f'{song["audio_hash"][:16]}_bs_roformer_sw_{uuid.uuid4().hex[:8]}'
    target.mkdir()
    print(f"BS-RoFormer {ROFORMER_MODEL} on {SEPARATOR_PYTHON}", flush=True)
    command(SEPARATOR_PYTHON, "-I", ROOT / "roformer_split.py",
            working, target, ROFORMER_MODEL_DIR, ROFORMER_OVERLAP, ROFORMER_SEGMENT_SIZE)

    result_path = target / "roformer_result.json"
    if not result_path.is_file():
        raise ValueError("BS-RoFormer did not report its output files.")
    result = json.loads(result_path.read_text(encoding="utf-8"))

    files = {}
    for stem in STANDARD:
        matches = [path for path in target.iterdir()
                   if path.is_file() and path.suffix.lower() == ".wav"
                   and f"({stem})".casefold() in path.name.casefold()]
        if not matches:
            exact = target / f"{stem}.wav"
            matches = [exact] if exact.is_file() else []
        if len(matches) != 1:
            raise ValueError(f"BS-RoFormer did not produce one {stem} stem.")
        destination = target / f"{stem}.wav"
        if matches[0] != destination:
            os.replace(matches[0], destination)
        files[stem] = str(destination)
    result_path.unlink(missing_ok=True)

    gain = normalize_stems(working, files)
    return dict(files=files, device=result.get("device", "cuda"), engine="bs_roformer_sw",
                model="bs_roformer_sw",
                settings={"overlap": ROFORMER_OVERLAP, "segment_size": ROFORMER_SEGMENT_SIZE},
                level_gain=gain)


def normalize_stems(working, files):
    """Apply one gain to every stem so their sum matches the source level."""
    import numpy as np
    import soundfile as sf

    mix, rate = sf.read(working, dtype="float32", always_2d=True)
    if rate != RATE:
        raise ValueError("The separation source has the wrong sample rate.")
    total = np.zeros_like(mix)
    for stem in STANDARD:
        audio, stem_rate = sf.read(files[stem], dtype="float32", always_2d=True)
        if stem_rate != RATE or len(audio) != len(mix):
            raise ValueError(f"The {stem} stem differs from the source timeline.")
        total += audio
    denominator = float(np.sum(total * total, dtype=np.float64))
    gain = float(np.sum(mix * total, dtype=np.float64) / denominator) if denominator else 1.0
    if not np.isfinite(gain) or gain <= 0:
        gain = 1.0
    for stem in STANDARD:
        audio, _ = sf.read(files[stem], dtype="float32", always_2d=True)
        sf.write(files[stem], audio * gain, RATE, subtype="FLOAT")
    return round(gain, 6)
