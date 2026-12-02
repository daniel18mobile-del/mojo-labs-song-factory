import argparse
import json
import os
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("source")
parser.add_argument("target")
parser.add_argument("models")
parser.add_argument("overlap", type=int, default=4)
parser.add_argument("segment_size", type=int, default=256)
args = parser.parse_args()

import torch
try:
    import onnxruntime
    onnxruntime.preload_dlls()
except (ImportError, AttributeError):
    pass
from audio_separator.separator import Separator

target = Path(args.target).resolve()
target.mkdir(parents=True, exist_ok=True)
os.chdir(target)
engine = Separator(
    model_file_dir=str(Path(args.models).resolve()),
    output_dir=str(target),
    output_format="WAV",
    use_soundfile=True,
    mdxc_params={
        "batch_size": 1,
        "overlap": args.overlap,
        "segment_size": args.segment_size,
        "override_model_segment_size": False,
        "pitch_shift": 0,
    },
)
engine.load_model("BS-Roformer-SW.ckpt")
outputs = engine.separate(str(Path(args.source).resolve())) or []
result = {
    "files": [Path(path).name for path in outputs],
    "device": "cuda" if torch.cuda.is_available() else "cpu",
}
(target / "roformer_result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
print(json.dumps(result), flush=True)
