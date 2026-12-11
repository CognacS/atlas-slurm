# Submit batch jobs with sbatch

Local examples use the Atlas prompt; in a normal laptop terminal, prefix them
with `atlas`. Remote Slurm commands run directly in SSH.

At the local Atlas prompt:

```text
sbatch train.slurm
sbatch --parsable train.slurm
```

Local submission reads the local Slurm script, sends its contents to Atlas and
runs it remotely. It does not upload your local application repository or data.
On the host, run the same command directly against a remote script; its working
directory and selected shared Python environment carry into the job.

## Script example

```bash
#!/bin/bash
#SBATCH --job-name=train
#SBATCH --cpus-per-task=2
#SBATCH --mem=8G
#SBATCH --gres=gpu:a40:1
#SBATCH --time=00:10:00
#SBATCH --output=train-%j.out
set -eu
srun python3 train.py
```

Choose a model shown by `sinfo`; `a40` is an example. Use `--gres=gpu:1` for
automatic model selection. Keep the application files in the selected remote
workspace or install them in the image. Sequential single-task `srun` steps use
the batch allocation. Unsupported directives fail explicitly.

Submission returns `Submitted batch job ID`. `--parsable` prints only the ID;
`--json` returns structured output. These output modes are mutually exclusive.
Place CLI options before the script filename; later arguments go to the script.

Output defaults to combined `slurm-%j.out` inside the workspace. `%j` and `%%`
are supported. Paths must stay inside the workspace and existing output files
are truncated when the workload opens them.

See [resource options](../resource-options.md), [images](../images.md) and the
[example scripts](../../../examples/README.md). Local batch submission is an
optional route; the starter workflows use the host or an interactive allocation.
