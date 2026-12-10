# Command candidates

This document distinguishes agreed commands from candidates; none are implemented yet. Every exposed operation will target Atlas: use `atlas COMMAND` in the terminal or `COMMAND` inside `atlas>`. Deferred features are tracked in the [feature backlog](feature-backlog.md).

## Agreed first command set

The user selected these eight commands. The initial boundaries below are proposals pending agreement. By default, `squeue` should list every job the account can access across accessible projects.

| Command | Purpose | Proposed initial boundary |
| --- | --- | --- |
| `sbatch` | Submit a batch script | Supported Slurm directives, explicit validation |
| `srun` | Launch a command and wait | Foreground only; wait through queueing and execution, display output, return command exit status; detailed transport and interruption semantics remain open |
| `squeue` | Inspect active jobs | Accessible jobs with explicit visibility scope |
| `sinfo` | Inspect resources | Profiles and verified usage with source/scope/time; free capacity remains unknown without an appropriate source. See live evidence. |
| `scancel` | Cancel a job | Backend cancellation; preservation behavior must be documented |
| `sacct` | Inspect job history | Available states, times, resources, and exit information |
| `sstat` | Inspect running resource usage | Backend metrics where enabled |
| `scontrol show job` | Inspect job details | Read-only details initially |

The agreed initial scope also includes Atlas-specific `init` (select/create a Core project) and `build` (build its configured execution environment). Atlas configuration remains outside portable Slurm scripts. Sequential, single-task `srun` invocations inside a batch script reuse the existing allocation.

## Other commands to consider

| Command | Purpose | Main design dependency |
| --- | --- | --- |
| `salloc` | Reserve resources for subsequent commands | Implemented; see [interactive jobs](interactive-jobs.md) |
| `sattach` | Reattach job-step I/O | Session transport and reconnect semantics |
| `swait` | Wait for job steps | Step model; a job-level `atlas wait` could be an extension |
| `sprio` | Explain scheduling priority | Real scheduler priority data |
| `sshare` | Inspect fair-share allocations | Real fair-share policy and data |
| `sreport` | Summarize historical accounting | Historical backend data and retention |
| `scrontab` | Schedule recurring jobs | Durable server-side scheduling |
| `sbcast` | Distribute files across allocated nodes | Multi-node allocations; distinct from workspace sync |
| `strigger` | Register event actions | Durable event handling |
| `sacctmgr` | Manage accounting and associations | Administrative permissions and actual backend equivalents |
| `sdiag` | Diagnose the scheduler | Scheduler internals |
| `sview` | View/manage through a GUI | Separate graphical application |
| `scrun` | Integrate OCI container execution | Container-runtime integration |
| `sh5util` | Process HDF5 profiling data | Slurm profiling format |

Arrays, dependencies, GPU requests, and multi-node execution are features/options rather than separate commands. Command selection does not imply support for every Slurm option.

## Proposed extension structure

Commands share one application service layer across interactive and one-shot invocation. Each command supplies its arguments, handler, help, and examples through a registry. Atlas API operations, job metadata, and workspace storage stay outside command handlers. Begin with internal extensions; deciding whether third-party plugins are needed can wait.

## Sources

- [Slurm command index](https://slurm.schedmd.com/man_index.html)
- [Slurm quick start](https://slurm.schedmd.com/quickstart.html)
- [srun semantics](https://slurm.schedmd.com/srun.html)
