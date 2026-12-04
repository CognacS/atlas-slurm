#!/bin/bash
#SBATCH --job-name=gpu-info-read
#SBATCH --cpus-per-task=1
#SBATCH --mem=4G
#SBATCH --time=00:03:00
#SBATCH --output=gpu-read-%j.out
set -eu

# No GPU is needed: this job tests restoration into a separate container.
srun python3 - <<'PY'
import hashlib
import json
import os
from pathlib import Path

path = Path("gpu-info.json")
content = path.read_bytes()
info = json.loads(content)
reader_job = os.environ["SLURM_JOB_ID"]
assert info["devices"], "The first job recorded no GPU"
assert info["writer_job"] != reader_job, "This must be a separate job"
verification = {
    "writer_job": info["writer_job"],
    "reader_job": reader_job,
    "sha256": hashlib.sha256(content).hexdigest(),
    "gpu_name": info["devices"][0]["name"],
    "restored": True,
}
Path("readback.json").write_text(json.dumps(verification, indent=2) + "\n")
print(path.read_text(), end="")
print("RESTORE_VERIFIED " + json.dumps(verification))
PY
