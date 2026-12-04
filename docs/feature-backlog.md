# Feature backlog

This is the queue of ideas to revisit after the first version. It is not the Atlas job queue. Deferred entries are design ideas, not delivery commitments. Implemented follow-ups are marked separately below.

Agreed first-version scope lives in [design-discussion.md](../README.md). The initial `srun` supports foreground commands only.

## Implemented follow-ups

| ID | Feature | Status and behavior |
| --- | --- | --- |
| F-015 | Cache permission-denied projects for queue inspection | Implemented. `squeue` remembers complete run-list denials for one hour per account/profile/Core endpoint and skips those projects before catalogue or run-list API requests. `--refresh-access` forces rechecking. Network/authentication failures are not cached; partially readable projects are not hidden by a later-page denial. |

## High-priority next feature

**F-008 — Select profiles using verified free GPU availability.** The [sinfo display](sinfo.md) now reports queried quotas and cluster-wide unallocated GPU resource units; automatic free-capacity-aware profile selection remains pending. The user explicitly prioritizes this immediately after the initial deterministic selector. Discover a supported source of schedulable free GPUs by type/profile, with scope and freshness; incorporate it as a selection criterion among profiles satisfying the requested resources and configured preferences. Aggregate utilization and configured GPU limits are not free inventory, and an availability sample cannot guarantee allocation. Verify permissions, shared/dedicated semantics and stale/missing-data fallback before enabling selection. Reuse the initial resolver rather than add another scheduling service. The 2026-12-03 investigation verified the dashboard’s exact per-node GPU expression and separate reserved/shared Kueue metrics. Standalone authenticated Grafana access, shared numeric results and scheduling eligibility remain to be verified; see the saved query payloads. Keep cluster-wide slots separate from nominal quota, borrowing limits, reservations and usage.

## Agreed deferrals

**F-016 — Internet package distribution.** Explicitly deferred on 2026-12-03. Support downloading/installing releases without a pre-existing checkout. Options are tagged Git installation, GitHub Release wheels and eventual PyPI publication; see [installation options](installation.md#internet-distribution--deferred). Decide public/private access, package-name ownership and release automation when this feature is promoted. Local editable and regular package installation are available now.

Except for the explicitly high-priority F-008 above, the order below is a proposed discussion order, not an agreed implementation priority.

| ID | Feature | Intended experience | Dependencies and unresolved questions |
| --- | --- | --- | --- |
| F-001 | VS Code access inside a job | Edit, debug, and use terminals against the job's actual files and resources | Verify a supported connection route on Atlas, such as Remote Tunnels or a platform-supported service; define authentication, resource lifetime, reconnect behavior, and preservation of edits. A foreground server process may suffice; a PTY is not inherently required. |
| F-002 | Remote interactive terminal | `atlas srun --pty bash` opens a shell inside the allocated job environment | PTY/input transport, terminal resizing, signals, disconnect/reconnect behavior, and allocation cleanup. |
| F-003 | Coordinated multi-node execution | A single distributed job spans several nodes, using Slurm-style node/task/GPU requests | Verify an Atlas distributed backend; coordinate worker placement, startup, networking, ranks, failure handling, and workspace publication. Multiple independent jobs are already within initial scope. |
| F-004 | Job arrays | Use `--array` and array task IDs for parameter sweeps, including concurrency limits | Durable scheduling/throttling, per-element identity and cancellation, and workspace isolation/publication policy. |
| F-005 | Job dependencies | Use dependency expressions such as `afterok` to sequence jobs | Durable coordination independent of the local CLI, terminal-state interpretation, and workspace revision selection. Initially, preparation and training may share a script, or users can submit separate scripts manually. |
| F-006 | Parallel steps and multi-process task launching | Launch concurrent steps or multiple Slurm tasks within one allocation | Task ranks, resource accounting, signals, output multiplexing, and failure handling. Sequential single-task batch steps are in initial scope. |
| F-007 | Automated workspace backups (historical deferral, superseded) | Recover earlier workspace contents | The later artifact fallback brings job-driven retained snapshots and restore into initial scope. No durable live volume has been provisioned; unattended idle backups remain unselected. See [current status](../README.md). |
| F-009 | Logical partitions | Named resource pools with distinct scheduling policies through standard `--partition` syntax | Deferred by the user. Define useful pool semantics and verify backend support; never use partition names as exposed Atlas profile names. |
| F-010 | Custom execution directory (`--chdir`) — low priority | Run a script from a selected directory while retaining a distinct persistent workspace root | Explicitly deferred at low priority. Define path validation and relative output behavior without expanding persistence beyond the workspace. Initial execution uses the configured workspace directory. |
| F-011 | Submission-environment export (`--export`) | Support the selected Slurm environment export semantics | Deferred by the user. Initially use the image/runtime environment and script-defined variables. Define precedence and platform-injected variables before importing the submitter environment. |
| F-012 | Configurable log opening (`--open-mode`) | Choose append/truncate through a Slurm directive | User declined initial support. Use one documented fixed opening default initially; no implicit concurrent append merging. |
| F-013 | Additional Slurm convenience options | Extra filename tokens, sbatch --wait/--wrap/--test-only, custom --format, stdin forwarding/--input and arbitrary scancel --signal | Deferred through accepted O-01/O-03/O-04/O-05/O-07/O-11/O-13. See option-scope-review.md; native scheduling prediction and arbitrary signal delivery require verified support. |
| F-014 | Advanced Docker build controls | Per-build --build-arg/--target/--no-cache | Core/SDK0.16 exposes no supported task fields. Needs another build integration or backend capability; do not substitute envs or administrator args. |

## Candidates to revisit

These were discussed or proposed, but have not been accepted as future commitments. Their relative priority is open.

| ID | Idea | Why it may be useful | Prerequisite |
| --- | --- | --- | --- |
| C-001 | Persistent interactive allocations (`salloc`) | Run several commands using one allocation | Allocation lifecycle and interactive transport |
| C-002 | Reattach to job input/output (`sattach`) | Resume interaction after disconnecting | Durable session and job-step model |
| C-003 | Explicit waiting commands (`swait` or an Atlas job-level equivalent) | Coordinate jobs from scripts | Define job versus step semantics |
| C-004 | Historical usage reports (`sreport`) | Compare resource use over time | Reliable accounting data and retention |
| C-005 | Recurring jobs (`scrontab`) and event actions (`strigger`) | Automate scheduled or event-driven work | Durable server-side scheduling/event handling |
| C-006 | Scheduler priority and fair-share views (`sprio`, `sshare`) | Explain why work waits | Verified backend policy and visibility |
| C-007 | Multi-node file distribution (`sbcast`) | Stage files on distributed allocations | Multi-node execution model |
| C-008 | Additional `scontrol` operations | Change eligible job properties or request requeue | Backend support and explicit state/persistence semantics |
| C-009 | External command plugins | Let other developers add commands without changing the core package | Stable extension contract; internal command extensibility belongs in the initial design |
| C-010 | Optional bare-command shell integration | Type Slurm command names in the normal shell while targeting Atlas | Explicit activation and clear Atlas targeting |
| C-011 | Accounting date windows and job-step history | Narrow sacct by time and inspect individual steps | Define Slurm time-window/state-at-time semantics, supported timestamp inputs and durable step outcomes. Current sacct shows all available history and current/final states. |
| C-012 | Per-step live statistics | Inspect isolated CPU/memory/GPU usage for individual srun steps | Parent Atlas containers currently combine sequential steps and wrapper work; define reliable step attribution before enabling sstat --allsteps or job.step IDs. |
| C-013 | Configurable table sorting and defaults | Order queue/resource tables with Slurm-compatible options where available | Implemented for squeue/sinfo with supported codes, named Atlas columns, unknowns last and Slurm environment defaults. sacct/sstat extensions remain deferred. See [sorting](table-sorting.md). |
| C-014 | Virtual working directory for file commands | Navigate workspace files with `file cd`, `file pwd` and relative paths | Implemented with per-workspace local choices, root-bounded paths, aliases and metadata completion. Job working directories remain independent. See [file navigation](file-navigation.md). |

Administrative commands (`sacctmgr`, `sdiag`), a GUI (`sview`), OCI runtime integration (`scrun`), and HDF5 profiling utilities (`sh5util`) remain low-relevance candidates in the [command catalogue](command-candidates.md).

## Still in the current design discussion

The initial directive subset, artifact workspace fallback, metadata browsing and resource visibility are implemented; see the README. Automatic verified GPU-model mapping and free-GPU-aware selection remain follow-up work. Broader Slurm coverage requires an explicit scope decision.

## Maintaining this queue

Record new deferred ideas here when they arise. Give each a stable ID, describe the user benefit, and capture prerequisites. When promoting an item into an implementation phase, update the agreed scope and link its design decision. Preserve completed or rejected entries with their outcome so the reasoning remains available.
