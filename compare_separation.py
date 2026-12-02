"""Render level-matched backing excerpts for the separation comparison."""
import sys
from pathlib import Path

import numpy as np
import soundfile as sf


def run(source, stems, output, models, start):
    from audio_separator.separator import Separator
    import torch

    if not torch.cuda.is_available():
        raise RuntimeError("RoFormer comparison requires the NVIDIA GPU.")
    output = Path(output)
    drums_removed = ("piano", "other")
    with sf.SoundFile(source) as original:
        rate = original.samplerate
        # Leave some context on both sides of the passage where available.
        first = max(0, min(round(start * rate), original.frames - 1))
        padded_start = max(0, first - 5 * rate)
        original.seek(padded_start)
        audio = original.read(first - padded_start + 25 * rate, dtype="float32", always_2d=True)
    input_file = output / "Passage.wav"
    sf.write(input_file, audio, rate, subtype="FLOAT")
    worker = Separator(model_file_dir=models, output_dir=str(output), output_format="WAV",
                       use_soundfile=True,
                       mdxc_params={"batch_size": 1, "overlap": 4, "segment_size": 256,
                                    "override_model_segment_size": False, "pitch_shift": 0})
    worker.load_model("BS-Roformer-SW.ckpt")
    worker.separate(str(input_file))
    count = min(20 * rate, len(audio) - (first - padded_start))
    baseline = []
    alternative = []
    for name, path in zip(drums_removed, stems):
        original_stem, base_rate = sf.read(path, start=first, frames=count, dtype="float32", always_2d=True)
        new_stem, new_rate = sf.read(output / f"Passage_({name})_BS-Roformer-SW.wav",
                                     start=first-padded_start, frames=count,
                                     dtype="float32", always_2d=True)
        if base_rate != rate or new_rate != rate or original_stem.shape != new_stem.shape:
            raise ValueError("The two backing excerpts have different timelines.")
        baseline.append(original_stem)
        alternative.append(new_stem)
    mixes = [np.sum(parts, axis=0).mean(axis=1) for parts in (baseline, alternative)]
    levels = [float(np.sqrt(np.mean(audio**2))) for audio in mixes]
    if min(levels) < .0001:
        raise ValueError("One backing excerpt is nearly silent. Try a different part of the song.")
    level = min(*levels, *(.891 * rms / np.max(np.abs(audio)) for audio, rms in zip(mixes, levels)))
    for name, audio, rms in zip(("Demucs", "RoFormer"), mixes, levels):
        sf.write(output / f"{name}.wav", audio * (level / rms),
                 rate, subtype="PCM_16")


if __name__ == "__main__":
    source, piano, other, output, models, start = sys.argv[1:]
    run(source, (piano, other), output, models, float(start))
