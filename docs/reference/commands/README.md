# Command reference

Run local examples at the Atlas prompt. In a normal laptop terminal, prefix the
command with `atlas`. On the remote host, use bare Slurm commands directly.

| Task | Command |
| --- | --- |
| Submit a batch script | [sbatch](sbatch.md) |
| Execute and follow a foreground job | [srun](srun.md) |
| Reserve interactive resources | [salloc](salloc.md) |
| List active accessible jobs | [squeue](squeue.md) |
| Inspect GPU capacity and quotas | [sinfo](sinfo.md) |
| Read job history | [sacct](sacct.md) |
| Inspect running-job measurements | [sstat](sstat.md) |
| Show detailed job information | [scontrol](scontrol.md) |
| Cancel owned jobs | [scancel](scancel.md) |

See [resource options](../resource-options.md), [job references](../job-references.md)
and [sorting](../table-sorting.md) for shared syntax.

For other commands, see [host lifecycle](../../guides/remote-host.md),
[transfers](../../guides/file-transfers.md), [backups](../../guides/backups-and-recovery.md),
[images](../images.md), [workspaces](../workspaces.md) and
[legacy file utilities](../file-navigation.md). Use `COMMAND --help` for current
flags; `help` lists the local prompt's functional groups.
