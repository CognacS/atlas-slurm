# Limits and troubleshooting

## A command cannot reach Atlas

Connect to the FBK network/VPN with internal DNS. At the local Atlas prompt:

```text
login --status
doctor
```

Configure the Core/S3 SDK profile before login. Monitoring needs a valid Grafana
session; it is separate from Core. See [authentication](../guides/authentication.md).

## A first image build takes too long

Downloads and shared builder caches affect startup time. The client can stop
waiting after 30 minutes while Atlas continues the build. Do not blindly repeat
`host start` and create another build:

```text
squeue --full-ids
image candidates
```

Inspect the recorded native build before further action. A supported automatic
resume/finalize path for this timeout remains on the [roadmap](../development/roadmap.md).
A completed candidate must still pass normal validation before publication.

## A file or package is missing from a job

Use the same project/image/workspace as the host. Save edits and install packages
in its shared user environment. Changes to image directories such as `/usr` do
not propagate from a running host. Local application files are not uploaded by
submission. See [workspaces](workspaces.md) and [images](images.md).

## SSH or the latest-job target fails

Check `squeue` and `scontrol show job @lastint`. The target selects your latest
interactive submission, even when it has ended; it does not choose an older job.
The CPU jump host must be available. Reconnect after updating an already-open
client. See [interactive jobs](../guides/interactive-jobs.md).

## A volume or host disappears

Live storage is retained only while its owner and the storage system retain it.
Check the last complete backup before releasing storage. Changes since that save
can be lost after abrupt failure. Recovery cannot restore process memory.
See [backups and recovery](../guides/backups-and-recovery.md).

## Capacity shows N/A

Missing or stale monitoring is not zero capacity. `sinfo` reports what is known;
TIMELIMIT remains N/A without a verified partition policy. Availability does not
guarantee placement or non-preemption. See [sinfo](commands/sinfo.md).

## Compatibility boundaries

Single-node, single-task jobs are supported. Arrays, dependencies, multi-node/MPI,
general environment export, arbitrary signal delivery and advanced build controls
remain deferred. Interactive allocations use `salloc` or `srun --pty`; `sbatch`
does not create a managed interactive service.

The client workflow targets macOS, Linux and Windows through WSL. Live client
installation was checked on macOS; Linux/WSL and complete IDE UI validation remain
open. Secrets, logs, file transfers and retained backups have additional risks
covered in [security](security.md).
