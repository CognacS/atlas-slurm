#!/bin/bash
#SBATCH --job-name=pytorch-gpu-example
#SBATCH --cpus-per-task=2
#SBATCH --mem=8G
#SBATCH --gres=gpu:1
# To select a GPU model, replace the GPU directive above with:
#   #SBATCH --gres=gpu:a40:1
# Choose a model shown by sinfo; a40 is an example, not a required default.
#SBATCH --time=00:10:00
#SBATCH --output=gpu-%j.out

# Requires the CUDA/Python/PyTorch image or a compatible environment.
# One GPU is requested; the Atlas CLI selects a compatible backend profile.
set -euo pipefail

srun python3 -c '
import torch

if not torch.cuda.is_available():
    raise SystemExit("PyTorch cannot access a CUDA GPU")

print("PyTorch:", torch.__version__, flush=True)
print("GPU:", torch.cuda.get_device_name(0), flush=True)
x = torch.ones((256, 256), device="cuda")
result = x @ x
print("GPU result:", result[0, 0].item(), flush=True)
'
