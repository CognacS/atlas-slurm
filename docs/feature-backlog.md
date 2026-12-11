# Feature backlog

This is the queue of ideas to revisit after the first version. It is not the Atlas job queue. Deferred entries are design ideas, not delivery commitments. Implemented follow-ups are marked separately below.

Agreed first-version scope lives in [design-discussion.md](../README.md). The initial `srun` supports foreground commands only.

## First priority — agreed simplification and recovery implementation

Promoted above the installer on 2026-12-10. Implement the confirmed scope in
[the simplification audit](redundancy-audit.md), preserving existing behavior
where commands are deprecated and validating changes in tested stages. The
installer follows this work; no package publication is authorized implicitly.

## Installer and distribution (F-016) — released in v0.1.0

Originally promoted to first priority on 2026-12-10; it now follows the approved
simplification implementation. Pause the Getting
started/recovery/workflow interview while deciding how users install and launch
the application on macOS, Linux and Windows.

Provide a simple installation route with an isolated, compatible Python runtime,
package dependencies, the browser needed for login, and the `atlas` command on
PATH. Avoid modifying system Python or Conda base and avoid requiring environment
activation for normal use. Cover updates and removal. Reuse an established tool
installer rather than maintaining separate dependency-management implementations.
Internet release/source location, native Windows versus WSL support, desktop
SSH integration and first-login prerequisites still need decisions and testing.
The user approved implementation on 2026-12-10. Version 0.1.0 now has an isolated
uv-based checkout/wheel installer, default login dependencies, browser setup,
`atlas --version`, updates and removal. On 2026-12-11, direct version-tagged GitHub
installation became the recommended route, with missing Chromium downloaded
lazily by interactive login. See [installation](installation.md).
On 2026-12-11, the user approved publishing v0.1.0 through GitHub with wheel,
source archive, installer and checksums. Repository access is required. Native
Windows integration, PyPI publication and release automation remain deferred.

## Discussion agenda — 2026-12-10

Recorded on 2026-12-10 after the user confirmed that VS Code access to the
interactive allocation works. These are discussion/planning items, not approval
to implement further changes.

1. **Installer and cross-platform distribution (F-016).** Now the first priority;
   see the section above.
2. **Getting started and minimal pipeline documentation.** Write a clear guide
   for new users, with prerequisites and the useful commands from installation
   and login through project/image selection, starting or connecting to a host,
   requesting an allocation, connecting with VS Code, running jobs, inspecting
   output/status and stopping resources. Explain which commands run locally or
   on the host, what is a one-time setup, and what must be repeated for each job.
   Explain every part of the `PROJECT/IMAGE/WORKSPACE` prompt, including what
   `atlas-default` means and how the environment image differs from shared files;
   reuse the example in [the interactive shell guide](interactive-shell.md#workspace-browsing).
3. **Artifact recovery after volume failure.** Discuss how to restore a workspace
   from artifact backups when the shared volume is lost or unavailable. Establish
   what is actually backed up, how to verify the latest usable backup, expected
   data loss since the last successful sync, and a safe restore procedure that
   preserves the original backups. Keep recovery guarantees distinct from
   unverified assumptions; discuss and verify before promising seamless recovery.
4. **Review the full user pipeline.** Walk through the complete experience with
   the aim of minimizing friction and manual intervention. Cover setup,
   authentication, environments, shared files, host/allocation lifetimes, VS Code
   connection/reconnection, time limits, backups, recovery and cleanup. Identify
   confusing steps, repeated work, slow operations and opportunities for safe
   automatic defaults, then agree on priorities.

## Recovery follow-up — design confirmed, implementation pending

The 2026-12-10 discussion in [design-discussion.md](design-discussion.md#recovery-discussion--2026-12-10)
settles checkpoint selection, complete-checkpoint/image retention, sync logging,
job termination gates and automatic host restoration. The user confirmed the
consolidated plan on 2026-12-10. Implementation is pending; the installer remains
the top priority.

Automatic workload resubmission after workspace recovery is deferred. Recovery
restores files and the login host; users explicitly launch subsequent workloads.

## Implemented follow-ups

| ID | Feature | Status and behavior |
| --- | --- | --- |
| F-015 | Cache permission-denied projects for queue inspection | Implemented. `squeue` remembers complete run-list denials for one hour per account/profile/Core endpoint and skips those projects before catalogue or run-list API requests. `--refresh-access` forces rechecking. Network/authentication failures are not cached; partially readable projects are not hidden by a later-page denial. |

## High-priority next feature

**F-008 — Select profiles using verified free GPU availability: implemented.** GPU
submission reuses fresh quota/inventory observations to rank compatible profiles,
records selection provenance and falls back without interactive login when
monitoring is unavailable. CPU submission does not query monitoring. Aggregate
headroom is not a scheduling guarantee. See [resource information](sinfo.md).

## Agreed deferrals

**F-016 — Installer and internet package distribution: promoted to top priority
on 2026-12-10.** This supersedes the earlier 2026-12-03 deferral. See the first
section of this backlog. Tagged Git installations, release wheels and eventual
PyPI publication remain candidate distribution routes; public/private access,
package-name ownership and release automation are undecided. Local editable and
regular package installation are available now; nothing has been published.

Except for the explicitly high-priority F-008 above, the order below is a proposed discussion order, not an agreed implementation priority.

| ID | Feature | Intended experience | Dependencies and unresolved questions |
| --- | --- | --- | --- |
| F-001 | VS Code access inside a job (experimental CPU host implemented) | Edit, debug, and use terminals against the job's actual files and resources | Code-server behind key-only SSH is implemented and component-tested on Atlas. The authenticated Atlas proxy route is verified; workflow-held RWX storage and reusable desktop SSH configuration are implemented; GPU-allocation debugging remains deferred. See [remote hosts](remote-host.md). |
| F-002 | Remote interactive terminal | Implemented: `atlas srun --pty bash` opens an allocation terminal through SSH | Native OpenSSH handles PTY/input, resizing and terminal signals. See [interactive jobs](interactive-jobs.md). |
| F-003 | Coordinated multi-node execution | A single distributed job spans several nodes, using Slurm-style node/task/GPU requests | Verify an Atlas distributed backend; coordinate worker placement, startup, networking, ranks, failure handling, and workspace publication. Multiple independent jobs are already within initial scope. |
| F-004 | Job arrays | Use `--array` and array task IDs for parameter sweeps, including concurrency limits | Durable scheduling/throttling, per-element identity and cancellation, and workspace isolation/publication policy. |
| F-005 | Job dependencies | Use dependency expressions such as `afterok` to sequence jobs | Durable coordination independent of the local CLI, terminal-state interpretation, and workspace revision selection. Initially, preparation and training may share a script, or users can submit separate scripts manually. |
| F-006 | Parallel steps and multi-process task launching | Launch concurrent steps or multiple Slurm tasks within one allocation | Task ranks, resource accounting, signals, output multiplexing, and failure handling. Sequential single-task batch steps are in initial scope. |
| F-007 | Automated workspace backups (historical deferral, superseded) | Recover earlier workspace contents | The later artifact fallback brings job-driven retained snapshots and restore into initial scope. No durable live volume has been provisioned; unattended idle backups remain unselected. See [current status](../README.md). |
| F-009 | Logical partitions | Named resource pools with distinct scheduling policies through standard `--partition` syntax | Deferred by the user. Define useful pool semantics and verify backend support; never use partition names as exposed Atlas profile names. |
| F-010 | Custom execution directory (`--chdir`) — low priority | Run a script from a selected directory while retaining a distinct persistent workspace root | Explicitly deferred at low priority. Define path validation and relative output behavior without expanding persistence beyond the workspace. Initial execution uses the configured workspace directory. |
| F-011 | Submission-environment export (`--export`) | Support the selected Slurm environment export semantics | Deferred by the user. Selected shared venv/Conda inheritance is implemented. Broader export needs precedence and platform-injected-variable rules before importing arbitrary submitter variables. |
| F-012 | Configurable log opening (`--open-mode`) | Choose append/truncate through a Slurm directive | User declined initial support. Use one documented fixed opening default initially; no implicit concurrent append merging. |
| F-013 | Additional Slurm convenience options | Extra filename tokens, sbatch --wait/--wrap/--test-only, custom --format, stdin forwarding/--input and arbitrary scancel --signal | Deferred through accepted O-01/O-03/O-04/O-05/O-07/O-11/O-13. See option-scope-review.md; native scheduling prediction and arbitrary signal delivery require verified support. |
| F-014 | Advanced Docker build controls | Per-build --build-arg/--target/--no-cache | Core/SDK0.16 exposes no supported task fields. Needs another build integration or backend capability; do not substitute envs or administrator args. |

## Candidates to revisit

These were discussed or proposed, but have not been accepted as future commitments. Their relative priority is open.

| ID | Idea | Why it may be useful | Prerequisite |
| --- | --- | --- | --- |
| C-001 | Persistent interactive allocations (`salloc`) | Implemented: reuse one allocation for commands, SSH, VS Code and notebooks | `--no-shell`, reconnect, cancellation and a 12-hour cap. See [interactive jobs](interactive-jobs.md). |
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

The initial directive subset, artifact workspace fallback, metadata browsing and resource visibility are implemented; see the README. Automatic verified GPU-model mapping and free-GPU-aware selection are now implemented using the verified capacity adapter. Broader Slurm coverage requires an explicit scope decision.

## Maintaining this queue

Record new deferred ideas here when they arise. Give each a stable ID, describe the user benefit, and capture prerequisites. When promoting an item into an implementation phase, update the agreed scope and link its design decision. Preserve completed or rejected entries with their outcome so the reasoning remains available.

## Project workspace storage and login host

Project claim registration (`atlas storage use/show`), single-host incremental
artifact backups, staged initial restore and draining/forced host stop are
implemented. `--session-volume SIZE` now provisions a workflow-held RWX volume
without administrator involvement, using an Argo Suspend node instead of a
long-running keeper Job. The suspended workflow and host Deployment have no
observed active deadline; ordinary reserved CPU Jobs retain the verified seven-day
limit. Session retention still depends on the owning workflow. Guarded explicit
`release-volume` stops the owner only after host termination, compute completion
and a confirmed final backup when applicable. Independent claims remain supported.

Desktop VS Code Remote SSH configuration and the browser editor are implemented.
A live test verified reusable SSH, independent `srun` submission and shared-file
readback. Full desktop VS Code UI installation, abrupt-loss recovery and long-term
retention tests remain to be verified. See [remote host](remote-host.md).


## Simplified multi-user host workflow

Default environment preparation, cached host derivatives for custom environments,
nameless/idempotent `atlas host start`, owner-scoped logical names, managed stable
SSH aliases and persistent per-owner HOME are implemented. Host and compute jobs
share the same live user files; native runtime credentials stay private. Desktop
Windows SSH alias export and simultaneous backup-owning hosts in one workspace
remain deferred. See [remote host](remote-host.md).


## Local and host interfaces; shared file helper

Implemented: automatic Slurm-only interface for provisioned hosts, complete local
CLI, and local live-volume file commands reusing host SSH or a temporary CPU
helper. A live test verified host-to-helper and helper-to-host file readback on
the same claim. File-operation pins and dirty-checkpoint gates protect volume
release. Arbitrary live-file `tail -f`, live path completion remain deferred. Desktop-assisted host monitoring login is
implemented with a separate in-memory session (`atlas login --host NAME`). Existing running host runtimes are not
silently restarted to adopt package updates. See [interfaces](modes.md).

Readable host workspace/home aliases, authenticated account labels in interactive
Bash prompts and per-host terminal titles are implemented. Canonical storage paths
remain stable. VS Code remote terminal settings prefer the shell title sequence;
existing JSONC/custom settings may require a manual edit. See [readable host
paths](remote-host.md#readable-directories-and-terminal-labels).


Unified local/host monitoring login is implemented: plain `atlas login` discovers
the owned ready host for the selected workspace, reuses valid sides and establishes
a missing pair through one temporary SSO browser context. Same-origin provider
selection and server session-ID checks keep the two credentials independent.
See [authentication](authentication.md#one-login-command-for-local-use-and-the-host).

Managed host images now include uv, Conda/mamba via Miniforge, micromamba,
Poetry and pipx in separate installation prefixes. User environments/caches live
under the persistent HOME. Applying a rebuilt image to an already-running host
still requires explicit recreation. See [host package managers](remote-host.md#package-managers-in-new-host-images).


New managed host session volumes default to 100 GiB, with per-creation sizing
through `atlas host start --session-volume SIZE`. Existing claims are retained at
their actual provisioned size. In-place volume expansion is not implemented;
verify a supported Core API and storage-class capability before adding it.

## Compute-job development services

Implemented for standard interactive entry points (`salloc` and `srun --pty`).
The CPU host reaches the compute pod directly and serves as an authenticated
SSH jump host. The generated aliases work with ordinary OpenSSH and VS Code
Remote-SSH; notebook kernels run inside the allocation. `sbatch` retains batch
semantics and has no special interactive mode. See [interactive jobs](interactive-jobs.md).

Host-submitted `srun` and `sbatch` now inherit a selected shared venv/Conda
environment without exporting the submitter's full shell environment. General
Slurm `--export` support remains deferred.

## Live verification completed

The approved CPU-only default-image, shared-environment and replacement-volume
recovery cycle passed on 2026-12-10. Test hosts and volume owners were stopped;
the project, registrations and current S3 test objects were removed. See
[the verification report](live-verification.md) for fixes, evidence and limits.
Installer/distribution remains the next priority. GPU validation of the new
CUDA recipe remains a separate future check.
