# GPU file persistence example

`write.sbatch` requests one GPU, runs a small CUDA tensor calculation and writes
`gpu-info.json` into the workspace. A separate CPU job, `read.sbatch`, reads it
and writes `readback.json` with the file hash and writer/reader IDs.

Use the same image and workspace for both submissions. From this local directory,
open `atlas`, then run:

```text
init
build --template cuda -t gpu-persistence .
sbatch write.sbatch
```

Wait for completion and a successful save, using `sacct` or `scontrol`. Then:

```text
file cat gpu-info.json
sbatch read.sbatch
```

After the reader finishes, inspect `file cat readback.json`. These `file` reads
are compatibility utilities for artifact-only workspaces; see
[deprecated file utilities](../../docs/reference/file-navigation.md).

The writer and reader IDs must differ, and the saved hash must match. The reader
needs no GPU. In a shared-host workflow, place the scripts on the host, submit
with bare `sbatch`, and inspect the same files using native shell tools.

Scripts use standard Slurm directives. Select a GPU model compatible with the
CUDA/PyTorch image; the pool may queue the writer. `srun` inside each script uses
the existing batch allocation.
