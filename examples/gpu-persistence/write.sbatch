#!/bin/bash
#SBATCH --job-name=gpu-info-write
#SBATCH --cpus-per-task=1
#SBATCH --mem=4G
#SBATCH --gres=gpu:1
# To select a GPU model, replace the GPU directive above with:
#   #SBATCH --gres=gpu:a40:1
# Choose a model shown by sinfo; a40 is an example, not a required default.
#SBATCH --time=00:03:00
#SBATCH --output=gpu-write-%j.out
set -eu

# This file is created inside the workspace, so the Atlas runner saves it.
srun python3 - <<'PY'
import hashlib
import json
import os
from pathlib import Path
import subprocess
import torch

assert torch.cuda.is_available(), "This job requires an allocated CUDA GPU"
# Allocate on the device as well as asking the driver for its properties.
probe = torch.empty(1, device="cuda")
torch.cuda.synchronize()
devices = []
for index in range(torch.cuda.device_count()):
    properties = torch.cuda.get_device_properties(index)
    devices.append({
        "index": index,
        "name": properties.name,
        "total_memory_bytes": properties.total_memory,
        "compute_capability": [properties.major, properties.minor],
    })
info = {
    "writer_job": os.environ["SLURM_JOB_ID"],
    "torch_version": torch.__version__,
    "cuda_version": torch.version.cuda,
    "devices": devices,
    "nvidia_smi": subprocess.check_output([
        "nvidia-smi",
        "--query-gpu=name,uuid,memory.total,driver_version",
        "--format=csv,noheader,nounits",
    ], text=True).strip(),
}
path = Path("gpu-info.json")
path.write_text(json.dumps(info, indent=2) + "\n")
print(path.read_text(), end="")
print("WROTE gpu-info.json sha256=" + hashlib.sha256(path.read_bytes()).hexdigest())
PY
