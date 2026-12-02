import argparse
import os
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("source")
parser.add_argument("target")
parser.add_argument("models")
args = parser.parse_args()

import torch
try:
    import onnxruntime
    onnxruntime.preload_dlls()
except (ImportError, AttributeError):
    pass
from audio_separator.separator import Separator

os.chdir(args.target)
engine = Separator(model_file_dir=args.models, output_dir=args.target, output_format="WAV",
                   mdx_params={"hop_length": 1024, "segment_size": 256, "overlap": .25,
                               "batch_size": 1, "enable_denoise": True})
engine.load_model(model_filename="UVR_MDXNET_KARA_2.onnx")
print(engine.separate(args.source), flush=True)
