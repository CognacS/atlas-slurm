# Job time limits

Use standard Slurm syntax with `-t/--time` or `#SBATCH --time`:

```sh
srun -t 00:10:00 python3 train.py
```

For ordinary batch/foreground jobs, omitting the option adds no CLI timer. Interactive allocations default to and are capped at 12 hours; see [interactive jobs](../guides/interactive-jobs.md). This does not imply unlimited execution: Atlas can impose a native job deadline. The CLI uses observed settings when available rather than hardcoding a cluster limit or assuming all run types share one limit. Builds and ordinary execution jobs can have different native deadlines.

When supplied, the runner enforces the requested timer remotely, without depending on the submitting computer staying connected. Timing starts at wrapper startup before restoration/setup, excluding queue waiting and platform initialization before the wrapper. It stops timing the workload once the user process exits; final persistence has a separate retry budget. A shorter verified native limit can reject an incompatible request, and the CLI cannot extend a platform deadline.

On timeout the runner attempts to terminate the process group and save the workspace. Native termination, network/storage failure or an exhausted save budget can prevent successful persistence. Requested time, observed native deadline, overall terminal cause, script exit/signal and persistence outcome are stored separately. A native DeadlineExceeded result must not be presented as proof that the CLI watchdog fired.

Job views show the specified limit when present, otherwise the observed native limit, otherwise N/A. A missing measurement is never presented as unlimited. The sinfo partition TIMELIMIT remains N/A unless a native per-partition limit has been verified; per-run observations do not establish that policy.

See [srun](commands/srun.md), [sacct](commands/sacct.md), [scontrol](commands/scontrol.md) and [runner lifecycle](../development/runner-lifecycle.md).
