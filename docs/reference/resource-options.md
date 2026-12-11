# Resource and script options

At the local Atlas prompt, or directly in a remote SSH terminal:

```text
srun -c 2 --mem=4G --gpus=a40:1 -t 00:10:00 python3 train.py
```

Choose a GPU model from `sinfo`. Omit the model (`--gpus=1`) to select it
automatically. CPU and memory requests are preserved; Atlas profiles are selected
internally. Available capacity is an observation, not guaranteed admission.

| Option | Meaning |
| --- | --- |
| `-J`, `--job-name` | Job name |
| `-c`, `--cpus-per-task` | CPU request |
| `--mem` | Memory request; bare values are MiB, K/M/G/T/P/E suffixes are binary |
| `--gres=gpu[:TYPE]:COUNT` | GPU count and optional model |
| `--gpus=[TYPE:]COUNT` | Alternative GPU request form |
| `-t`, `--time` | Requested time limit in Slurm format |
| `-o`, `--output`; `-e`, `--error` | Workspace-contained output/error paths |
| `-N`, `--nodes=1`; `-n`, `--ntasks=1` | Supported single-node, single-task limits |

Use one GPU request form. Command-line options override `#SBATCH` directives.
Unknown/unsupported directives fail explicitly. Defaults are one CPU, 4 GiB and
no GPU. Ordinary omitted/zero time adds no CLI timer; native limits can still
apply. Interactive allocations have their own 12-hour cap.

Global `--project`, `--image`, `--workspace` and `--json` precede the command.
For example, `--project PROJECT squeue` at the Atlas prompt, or
`atlas --project PROJECT squeue` in a normal laptop terminal.

See [time limits](time-limits.md), [GPU selection](commands/sinfo.md#automatic-submission-selection)
and [sbatch](commands/sbatch.md).
