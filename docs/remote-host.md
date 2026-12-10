# Remote login host

The host is optional. The local CLI still supports submission and inspection of
jobs, images and workspaces. A host adds a Linux terminal with shared user files
and bare Slurm commands.

## Start and connect

After installing the package in an isolated environment:

```console
atlas login
atlas init PROJECT
atlas host start
atlas host connect
```

Replace `PROJECT` with an existing Atlas project name, or choose/create one by
running `atlas init` without an argument. In an interactive terminal, it always
shows the project chooser and marks the current project. Press Enter to keep its
image and workspace, or choose another project to switch the local selection.

`host start` starts or reuses the host and returns when it is ready. `host connect`
opens a real SSH terminal in the selected workspace’s persistent home (`~`).
Without an explicit host name, it connects to the ready host for that workspace.
Alternatively, use the SSH alias printed at startup:

```console
ssh atlas-PROJECT
```

Startup installs managed SSH entries while preserving your existing SSH config.
You can select the same alias in any SSH-compatible IDE. No editor-specific
command or recurring SSH config edit is required. Automatic SSH integration
currently supports Linux, macOS and WSL. Native Windows integration is deferred.
`--no-ssh-config` generates the managed entry without adding its Include.

A fixed `atlas-PROJECT-lastint` target is also registered. It selects the latest
interactive job submitted by the signed-in user in that project. It does not
fall back to an older running job when the latest one has ended. The existing
`@last` reference selects the latest submission of any type; both references work
where job IDs are accepted.

## Run work from the host

```console
git clone REPOSITORY_URL
cd REPOSITORY
squeue
sinfo
srun -c 1 --mem=1G -t 2 python3 -c 'print("Hello from Atlas")'
sbatch train.slurm
```

Host commands submit independent compute allocations. They run against the same
live workspace and user home, without uploading a copy of the code for each job.
Normal filesystem rules apply: flush/save a file before another process reads it,
and coordinate concurrent writes in your application.

An interactive allocation can be started locally or from the host:

```console
salloc --gpus=1 -c 1 --mem=2G -t 02:00:00 --no-shell
```

On the laptop, prefix `salloc` with `atlas`. Select the fixed `-lastint` SSH target
in your editor once the allocation is ready. `atlas job connect @lastint
--ssh-config` can also register that target. Configuration discovery stays offline;
the actual SSH connection verifies account, allocation endpoint and host key.

## Files and Python environments

Startup prints readable workspace and home paths. Internally, workspace IDs keep
storage stable across renames. Project names remain the actual Atlas project names.

Use native `cd`, `ls`, Git, editors and other Linux commands in the SSH terminal.
`atlas file` and its local prompt aliases remain available for compatibility but
are deprecated. They still support workspaces without a login host.

New workspaces receive a shared default Python virtual environment. Host terminals
activate it, and jobs use it by default. Ordinary `pip install` therefore writes
into shared storage and is available to subsequent jobs. Explicit shared venv or
Conda selections take precedence. Existing workspaces and environments are not
silently changed. The private Atlas SDK environment is separate from user packages.

Shared user files, user tools and environments are covered by workspace backups.
Changes to `/etc`, `/usr` and other image directories require a Dockerfile; they
are not propagated from a running host to other jobs.

## Upload and download

```console
atlas host upload local.txt remote.txt
atlas host download remote.txt local-copy.txt
atlas host upload -r local-directory remote-directory
atlas host download -r remote-directory local-directory
```

Remote paths are workspace-relative. A leading `/` refers to the workspace root,
not the container root. Select files or subdirectories; the identity root itself
cannot be replaced or transferred as one entry. Use `--host NAME` for a named host.

These commands require a usable running host and never start a helper implicitly.
They transfer a staged archive directly over encrypted SSH, avoiding the S3 content
relay. Both endpoints need free staging space. Existing destinations are rejected
unless `--force` is supplied. Directory transfers/replacement require `-r`.
Replacing a directory replaces that entry rather than merging its children.

Data is checked in staging before installation. Interrupted directory installation
can leave a partial destination; when replacing an entry, the original is retained
under a reported backup name if installation fails. An uncertain remote write is
not replayed. Its activity pin blocks volume release until a completion receipt
or confirmed termination resolves it.

## Environment image and updates

The new default host recipe uses CUDA 13.2.1 on Ubuntu 24.04, matching the Coder
workspace inspected on 2026-12-10. It includes Python, Git, SSH and package managers,
without preinstalling ML libraries. The NVIDIA base image is pinned to an official
linux/amd64 digest. See [NVIDIA's image listing](https://hub.docker.com/r/nvidia/cuda/tags?name=13.2.1-devel-ubuntu24.04&page=1).
The recipe passed a live CPU build/startup, shared-environment and replacement-volume
recovery test on 2026-12-10; see [verification results](live-verification.md).
GPU execution was not part of that test. A source update does not install this
image into an existing running host.

Build/select your own image or provide a Dockerfile when starting a replacement:

```console
atlas host start --dockerfile Dockerfile
```

Stop the current host before changing its environment. Running hosts and queued
jobs retain their recorded immutable images. Compatible CLI source updates refresh
through a private cached control package, without rebuilding an image or restarting
workloads. Dependency/OS/CUDA changes require explicit environment replacement.
User environments must match the new image's Python and system libraries.

The default image does not bundle a browser editor. Legacy `atlas vscode`,
`atlas host editor` and `--with-vscode` remain deprecated compatibility interfaces
for suitable custom/older images. Existing managed editor helpers are migrated
when SSH entries are refreshed; unrelated editor settings are not changed.

## Storage lifetime, backups and recovery

The default workflow-held RWX volume requests 100 GiB. Choose another initial size:

```console
atlas host start --session-volume 250G
```

This is a storage request, not a discovered cluster quota. Existing volumes are
not resized. The volume's owning workflow outlives the login host and compute
jobs, but it does not provide permanent-storage guarantees. Keep artifact backups.
An independently retained RWX claim remains available for accounts that have one.

```console
atlas status
atlas host status
atlas backup status
atlas backup save
atlas backup list
atlas backup configure --save-interval 300 --versions 4 --interval 86400 --log-days 30
atlas backup configure --no-auto-save
atlas backup cleanup --keep 4
```

The overview shows authentication, the Atlas lifecycle states of the host and
volume keeper, and recorded backups. A `Running` state means Atlas reports the
service running; it does not assert SSH connectivity or filesystem health.
`status` does not open SSH connections or probe mounts. `host status`
provides host detail; `atlas doctor` performs read-only diagnostics and also works
before project initialization. Diagnostics do not provision resources.

The host saves changed contents every five minutes by default. Four complete
recovery points are retained: the latest complete save and up to three historical
points archived when the daily threshold is reached during a save. No scheduler
runs when the host is stopped. `--no-auto-save` disables new historical points;
the latest complete backup still updates. Intervals and retention are configurable.

`backup save` waits for its own acknowledged result. A partial/failed attempt is
reported explicitly and cannot replace a complete recovery point. Use `--no-wait`
to request a save without claiming completion. `host backup` is a compatibility
alias. Waiting saves require a host with the current backup protocol; an older
running host must be explicitly replaced to adopt that runtime behavior.

Sync records in the project's `sync-logs/WORKSPACE_ID/` artifact namespace retain
start/end time, duration, uploaded files/bytes, outcome and error type for 30 days
by default. They contain no file contents or credentials. `backup status` shows
the last duration and complete-save age. Live-tree saves are not application-level
transactions: save/flush checkpoints before requesting a recovery point.

Starting a host on a surviving volume preserves live data and does not restore an
older artifact snapshot over it. Recovery into replacement storage is explicit:

```console
atlas backup list
atlas host recover --checkpoint CHECKPOINT_ID
```

Shutdown performs a final save, which can supersede the previous latest checkpoint
ID. List/select checkpoints after stopping the host when preparing recovery.

An interactive recovery without `--checkpoint` requires choosing from the list.
Noninteractive use requires the ID. Complete checkpoints are shown by default;
`--include-partial` explicitly exposes incomplete/legacy salvage points.

Recovery requires confirmed termination of the old host and jobs using its
workspace. `--stop-jobs` requests cancellation of this user's jobs and proceeds
only after termination is confirmed. Other users' jobs and unknown backend states
block recovery. The old volume owner must also be confirmed stopped: a running
owner with inaccessible storage is not treated as proof of permanent loss.

The original recorded image is reused. If it is unavailable, an explicit image
and revision are required. The selected tree is restored and hash-checked in
staging before becoming usable. Retried requests reuse acknowledged provisioning;
uncertain provisioning is not duplicated. SSH targets are refreshed, but stopped
workloads are never resubmitted automatically.

## Stop and release

```console
atlas host stop
atlas host status
atlas host release-volume
```

Normal stop drains active work and waits for a complete final backup. Stopping a
host retains its volume. Release requires a confirmed stopped host, stopped jobs,
no active/uncertain file operation and a complete backup. Release ends the owning
workflow and may delete its claim; artifacts remain subject to retention policy.

Reserved CPU Jobs have a verified seven-day deadline. The login host Deployment
and suspended volume workflow have not exposed that same Job deadline; this is
not a guarantee that either can never be interrupted or expire.

## Authentication and security

Run `atlas login` locally first. It reuses valid Core/monitoring sessions and
completes only missing parts. A host created later is checked at startup. A missing
or failed monitoring login leaves Core-backed SSH, submission and files usable.
Noninteractive startup never launches a browser.

Local and host Grafana sessions remain independent; the rotating cookie is not
shared between clients. The host session stays in its private in-memory agent.
Core credentials, SSH private keys and control state stay outside shared user
storage and backups. Shared storage provides convenience, not isolation from other
authorized project users. See [security details](security.md).
