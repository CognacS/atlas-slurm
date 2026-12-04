# GPU information persistence test

`write.sbatch` requests one GPU, allocates a small CUDA tensor, and writes device and driver information into `gpu-info.json` in the workspace. `read.sbatch` runs separately with CPU resources, reads the saved file, and writes `readback.json` containing the writer/reader IDs and the file's SHA-256 digest.

Use the same selected image and workspace for both submissions:

```sh
atlas init YOUR_TEST_PROJECT
atlas build --template cuda -t gpu-persistence .
atlas sbatch write.sbatch
# Wait for COMPLETED with persistence SAVED in scontrol/sacct before continuing.
atlas file cat gpu-info.json
atlas sbatch read.sbatch
# Wait for the second job to finish.
atlas file cat readback.json
```

Run from this directory or pass absolute script paths. The two job IDs must differ, and the reader's digest must match the writer's file. The reader needs no GPU. Scripts use standard Slurm directives; `srun` inside each script shares the batch allocation.

The GPU pool may queue the writer. These files are a reproducible test, not a claim that GPU capacity is currently free. Test results are recorded separately under `docs/` when completed.
