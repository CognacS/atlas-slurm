# Slurm Atlas

Run Slurm-style batch scripts on Atlas, with durable named workspaces stored in the project's artifact storage. Start `atlas` for an interactive shell, or use `atlas COMMAND` from your terminal. Commands target Atlas; they do not replace your system's Slurm executables.

The interactive shell supports arrow-key editing, Up/Down command recall and persistent local history. Prefix a command with a space to exclude it from history. Restart an already running shell after updating. See [interactive shell](docs/interactive-shell.md) for keys, storage and clearing history.

## Source organization

Implementation modules are grouped into `cli`, `jobs`, `hosts`, `ssh`, `storage`,
`monitoring`, `backend` and `common`. See [the package layout](docs/package-layout.md).

## Remote login host

```console
atlas login
atlas init
atlas host start
ssh atlas-PROJECT
```

Use the actual alias printed by startup. It is also available in VS Code Remote
SSH. A default CUDA/Python/Git environment and shared workspace/user home are
prepared for new hosts. Use any SSH-compatible editor. In the host terminal,
clone/edit files and use bare
`sbatch`, `srun`, `squeue`, and the other supported Slurm names. Independent jobs
mount the same live files; periodic S3 backups provide recovery.

To customize the environment, build/select a compatible Dockerfile with
`atlas build`, or use `atlas host start --dockerfile Dockerfile`. No separate
server-image choice is needed. Startup is idempotent and managed SSH aliases are
stable across replacement hosts. Each user gets an owner-scoped host and personal
workspace by default; shared explicit workspaces retain the single-host guard.

Reserved CPU Jobs have a verified seven-day deadline. The host Deployment and
suspended volume owner have no observed active deadline, which does not guarantee
permanent retention. Existing `--server-image` and `--claim` options remain
available for advanced setups. See [setup, persistence and security](docs/remote-host.md).

GPU submission now prefers compatible profiles with sufficient observed capacity,
then greater quota-aware GPU headroom. Unknown monitoring data falls back to
configured profile order; requests are never enlarged and admission is not
promised. See [resource information](docs/sinfo.md).

## Security

Read [security considerations](docs/security.md) for authentication/session theft, untrusted builds and jobs, shared-project access, file/log disclosure, destructive operations, snapshot retention and supply-chain risks. See [authentication](docs/authentication.md) for unified login, OS credential stores, session expiry and local logout. The standalone isolated handoff passed a user-run live test; saved-session reuse and account matching were also verified against Atlas; deployed expiry/rotation timing remains unverified.

## Install and connect

Use a dedicated Python environment so dependencies do not go into Conda base or system Python. A Python 3.11 environment is already installed at `.venv` for this checkout. From this repository's root:

```sh
. .venv/bin/activate
atlas --help
atlas login
atlas
```

For a **new checkout**, create and activate an environment before installing:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[monitoring]'
python -m playwright install --no-shell chromium
atlas --help
```

Use a supported interpreter for `python3`: Python 3.11 is tested and recommended; dependencies declare Python 3.10–3.14 compatibility. Check `python -c "import sys; print(sys.prefix)"` after activation: it should point to this checkout's `.venv`, not Conda base.

Installation resolves all runtime dependencies automatically. The editable install picks up Python source changes; restart a running interactive shell after editing code and reinstall after dependency/metadata changes. For development tools and the full authentication test suite, run `python -m pip install -e '.[dev,monitoring]'` **after activating the environment**. The prepared `.venv` already includes them.

A regular installation uses `python -m pip install '.[monitoring]'` inside the chosen dedicated environment. No `PYTHONPATH` setting is needed. See [installation and requirements](docs/installation.md) for updates, uninstalling, wheel installation and deferred internet-distribution options.

Configure the DigitalHub SDK for your Atlas installation using your existing authenticated SDK profile. This package uses DigitalHub/Core 0.16.0 and the SDK's existing Core and S3 credentials; it does not store credentials in `.atlas`. `atlas login` checks Core and saves a separate Grafana session in an OS credential store; see [authentication setup](docs/authentication.md). For the FBK deployment, connect to the FBK network/VPN with internal DNS before contacting Core. Your account needs project access, container builds, job submission and artifact/S3 read/write access. `atlas sinfo` is a useful connection check.

For a first SDK setup, follow the [DigitalHub 0.16 credentials guide](https://scc-digitalhub.github.io/sdk-docs/0.16/reference/configuration/credentials/overview/). It uses `~/.dhcore.ini`; `[DEFAULT] current_environment` selects the named authentication profile. Configure both Core and S3 access for your deployment. This authentication profile is separate from the internal resource profiles selected by job requests. You can inspect or select an existing authentication profile with:

```sh
python -c "import digitalhub as dh; print(dh.get_current_profile())"
python -c "import digitalhub as dh; dh.set_current_profile('YOUR_PROFILE')"
```

Run **`atlas login` before using Atlas commands**. It is the initial connection step after SDK configuration and network/VPN setup; valid sessions are reused, so it is not required before every invocation. `--help`, `login` and `logout` remain accessible without a session. See [login and status messages](docs/authentication.md#terminal-output).

## Run from source without installing the CLI

With the declared Python dependencies available in your chosen Python environment, run from this directory:

```sh
PYTHONPATH="$PWD/src" python -m slurm_atlas login
PYTHONPATH="$PWD/src" python -m slurm_atlas
PYTHONPATH="$PWD/src" python -m slurm_atlas squeue
```

This avoids installing the CLI package itself, but its dependencies must still be installed in the selected Python environment. Editable installation above is the recommended development workflow.

## First job

Use a new local project folder, then select an existing Atlas project or enter a new name:

```sh
atlas init
atlas build --template python -t experiments .
atlas srun python3 -c 'from pathlib import Path; Path("hello.txt").write_text("hello")'
atlas file cat hello.txt
atlas srun python3 -c 'from pathlib import Path; print(Path("hello.txt").read_text())'
```

`init` also accepts `atlas init PROJECT` for scripts. Successful builds select the image locally. The first job creates workspace `main` automatically. Add `.atlas/` to your `.gitignore`: it contains local selections and build defaults; project state and file content live remotely under the reserved `slurm-atlas-state` artifact. Preserve that artifact while using the project. Read-only queue/resource commands work before `init`.

For a GPU job:

```sh
atlas build --template cuda -t training .
atlas sbatch /path/to/slurm-atlas/examples/gpu.sbatch
atlas squeue
atlas file tree
atlas file tail -f gpu-JOB_ID.out
```

Replace `JOB_ID` with the returned ID. The CUDA image includes Python, CUDA 12.4 and PyTorch 2.5.1. It does not allocate a GPU by itself. That stack may need updating for newer GPU architectures; use a compatible custom Dockerfile. Both templates passed Atlas startup probes. A live NVIDIA L40S writer job and a separate CPU reader verified GPU access and workspace persistence; see the CLI persistence test.

A standard batch script looks like:

```bash
#!/bin/bash
#SBATCH --job-name=train
#SBATCH --cpus-per-task=2
#SBATCH --mem=8G
#SBATCH --gres=gpu:1
#SBATCH --time=00:10:00
#SBATCH --output=train-%j.out
set -eu
# Application code can be installed in the image outside /workspace,
# or cloned/downloaded here by the job.
srun python3 /opt/app/train.py
```

Workload commands run in the selected workspace. There is no implicit upload of your local application code. Include code in the Docker image or fetch it from the job. A build explicitly uploads its filtered build context.

## Jobs and resources

| Command | Behavior |
| --- | --- |
| `atlas sbatch [OPTIONS] SCRIPT [ARGS...]` | Submit and return a job ID; `--parsable` prints only the ID. |
| `atlas srun [OPTIONS] COMMAND [ARGS...]` | Queue an allocation, show progress on stderr, stream output and return the result. See [srun](docs/srun.md); no PTY or stdin forwarding. |
| `srun COMMAND` inside a batch script | Run a sequential single-task step in the same allocation. `atlas srun` also works there. |
| `atlas squeue` | Active jobs from readable Core projects plus your unit's monitoring, merged by native run ID. Includes GPUS and explicit UNK allocation rows; see [squeue](docs/squeue.md). |
| `atlas sacct` | Your job history by default, combining native Core records and retained CLI outcomes. `-a` includes accessible colleagues; see [sacct](docs/sacct.md). |
| `atlas sstat -j ID[,ID...]` | Measured CPU, memory and summed GPU usage for your running jobs. See [sstat](docs/sstat.md). |
| `atlas sinfo [--type gpu\|cpu\|MODEL]` | Live partition table with committed tenant quotas and cluster-wide GPU inventory. See [sinfo](docs/sinfo.md); `--capabilities` preserves the previous SDK view. |
| `atlas scontrol show job ID` | Readable Key=Value details from Core/history and partial unit monitoring, including accessible colleagues. See [scontrol](docs/scontrol.md). |
| `atlas scancel ID [ID …]` | Cancel your explicitly selected jobs; managed jobs stop cooperatively and save. Quiet success; see [scancel](docs/scancel.md). |
| `atlas scancel ID --force` | Request native stop for a managed job without waiting for its save; unsaved files may be lost. |

`atlas sbatch job.sbatch` confirms success with `Submitted batch job ID`. Use `--parsable` for only the ID, or `atlas sbatch --json job.sbatch` for a JSON receipt. JSON and parsable modes are mutually exclusive. Options after the script filename are passed to the script, so CLI output options must come before it.

`squeue` and `sinfo` support `-S/--sort` with Slurm codes or readable column names, plus `SQUEUE_SORT` / `SINFO_SORT` defaults. Examples: `atlas squeue --sort=-GPUS,P` and `atlas sinfo --sort=-AVAILABLE,P`. See [table sorting](docs/table-sorting.md).

An empty `squeue` prints its column header and no rows, as Slurm does. `atlas squeue -h` or `--noheader` suppresses the header, so an empty result prints nothing. Use `atlas squeue --help` for command help. JSON mode returns an object with `jobs: []`, warnings and visibility details for an empty queue. Routine permission skips and cache hits print no extra messages. Monitoring failures produce an explicit partial-visibility warning; Core authentication/run-list failures remain errors. See [squeue](docs/squeue.md) for columns, filters and pending-job limitations.

`squeue` remembers run-list permission denials for one hour, separately for each Atlas endpoint, authentication profile and account. Later invocations skip those projects before catalogue or run-list requests. Use `atlas squeue --refresh-access` to recheck immediately when permissions change. This best-effort cache lives under `$XDG_CACHE_HOME/slurm-atlas/permissions` (normally `~/.cache/slurm-atlas/permissions`); it contains project names and timestamps under hashed account scopes, with no stored credentials. Corrupt/unavailable caches are treated as misses, and network/authentication errors are never cached as project denials. See [permission caching](docs/permission-cache.md) for verification and scope. Explicit job lookup/cancellation and accounting commands still check current server permissions.

`atlas sacct` shows your own jobs by default. Use `-a/--allusers` for all accessible owners or `-u/--user` to choose owners, `-s/--state` for full/short states, `-r/--partition`, and `-n/--noheader`. It shows elapsed execution time, requested/native time limits, overall exit status and historical GPU reservations. Script and workspace-save outcomes remain separate in JSON. The first version shows all retained history; date-window and step accounting are future candidates. See [sacct](docs/sacct.md) for scope and examples.

`atlas sstat -j ID` shows CPU usage in cores, memory working set, GPU reservations, summed GPU utilization, GPU memory and sample age. GPU-UTIL can exceed 100%: two GPUs at 80% and 40% display 120%. It requires a selected job owned by your authenticated account; missing/stale readings are N/A. Use `-n` for no header or `--json` for per-device readings and diagnostics. See [sstat](docs/sstat.md).

`atlas scontrol show job ID` shows identity, state, timing, requests/limits, placement and source visibility. Managed records add pinned image/workspace, output paths and separate wrapper/script/save outcomes. Both CLI/native IDs and explicit `--project` are supported; `--json` returns selected structured fields. Missing values are N/A, and inspection is read-only. See [scontrol](docs/scontrol.md).

squeue and sacct support `-j/--jobs ID[,ID...]`, `--state STATE[,STATE...]`, `--name NAME`, and `--json`. Global `--json`, `--project`, `--image`, `--workspace` precede the command. JSON is this CLI's schema, not Slurm's JSON schema. IDs are UUID strings rather than Slurm integers. The interactive shell accepts the same commands without the `atlas` prefix; `help`, `exit` and `quit` are available.

Supported resource/script options: `-J/--job-name`, `-c/--cpus-per-task`, `--mem`, `--gres=gpu[:TYPE]:COUNT`, `--gpus=[TYPE:]COUNT`, `-t/--time`, `-o/--output`, `-e/--error`, `-N/--nodes=1`, `-n/--ntasks=1`. Command-line options override script directives. Unknown directives fail explicitly. Defaults: 1 CPU, 4 GiB, no GPU. Bare memory values mean MiB; suffixes K/M/G/T/P/E are binary. Time uses Slurm formats and rounds seconds up to minutes; omitted time or zero adds no CLI timer. Queue waiting is excluded. The wrapper timer includes restore/setup; on expiry it stops user processes, grants up to 30 seconds, then attempts a final save. A native deadline can still terminate the container. Inspection shows the requested limit, otherwise the observed native limit, and exposes the native cap separately.

Profiles are selected internally to preserve explicit reservations. GPU selection uses verified live model mappings and quota-aware headroom; configured `gpu_types` mappings remain a fallback. Explicit GPU model requests fail without a verified mapping rather than guessing from names. When monitoring is unavailable, compatible profiles use configured order. Profile limits can exceed requested reservations. Automatic model selection does not establish CUDA/application compatibility; request a verified model explicitly when your image needs one. See [selection details](docs/sinfo.md#automatic-submission-selection).

Batch output defaults to combined `slurm-%j.out`. `%j` and `%%` are supported; paths must stay inside the workspace. Output truncates at job startup. Standalone `srun` streams to the client unless redirected by output/error options. Unredirected streams also have recovery files `.atlas-stdout-JOB_ID.log` and `.atlas-stderr-JOB_ID.log` in the workspace; the client replays missed final bytes if Core has already removed container logs. Live output is bounded and may report a gap; saved log files remain the recovery source. Losing connectivity cannot guarantee delivery of cancellation; inspect the job after reconnecting. No automatic native force is applied to an unacknowledged cooperative cancellation. Ctrl+C while waiting for an allocation cancels the queued job; running jobs use the status/double-interrupt sequence.

## Images and workspaces

```sh
atlas build -f Dockerfile -t training .
atlas image                         # list
atlas image training                # revisions and metadata
atlas image use training            # current revision
atlas image use training --revision REVISION
atlas image candidates              # builds awaiting validation or rejected
atlas image cleanup training        # old, unreferenced revisions
atlas image delete training         # requires no workspaces/active jobs

atlas workspace create experiment
atlas workspace use experiment
atlas workspace experiment
atlas workspace copy experiment copy --to-image training
atlas workspace move copy moved --to-image other-image
atlas --image other-image workspace delete moved
```

A project has named images; each image has named workspaces. Copying produces an independent workspace from the latest published state. Moving/deleting and in-place restoration require an idle workspace. A queued job keeps its recorded immutable image revision and restores the latest clean workspace generation at startup. Rebuilding retains existing workspaces and changes the image used by future submissions.

The image provides installed software; the workspace provides mutable files. This release reserves an **empty `/workspace` directory** in the image and mounts a temporary writable directory there. Install immutable application files elsewhere, such as `/opt/app`. It does not implement a union filesystem over image files. A validation probe rejects images containing files in the reserved directory before publication. Custom images must include `/bin/bash`, `/opt/atlas-runtime/bin/python`, the pinned SDK/container-runtime/S3 dependencies, and numeric non-root UID/GID 1000 as shown in the templates.

Builds support context, `-f`, logical `-t` and `--template python|cuda`. Repeating a build reuses local defaults. Dockerfile instructions are validated against a documented subset: FROM, RUN, CMD, LABEL, EXPOSE, ENV, ADD, COPY, ENTRYPOINT, VOLUME, USER, WORKDIR, ARG, HEALTHCHECK, SHELL. Keep each instruction on one physical line. Parser directives, continuations and heredocs are rejected. Context filtering supports rooted `.dockerignore` patterns, `**` and negations; a Dockerfile-specific ignore file takes precedence. `.atlas` is always excluded; included context symlinks are rejected. Advanced Docker build flags and full BuildKit/cache parity are deferred. Image deletion requests registry cleanup through Core; Core 0.16 performs it best-effort, so physical layer reclamation is not guaranteed.

See [workspace navigation](docs/file-navigation.md) for cd/pwd, terminal-style aliases, Tab completion, find/du and readable file output. The virtual directory is local to your project configuration and does not change submitted job working directories. Explicit --json remains available for scripts.

## Files, conflicts and history

```sh
atlas file ls
atlas file tree
atlas file stat checkpoints/model.pt
atlas file cat run.log
atlas file tail -f run.log           # newest generated matching managed log
atlas file tail -f run.log --job ID  # pin a particular job
atlas file mkdir datasets
atlas file upload local.txt remote.txt
atlas file download remote.txt local-copy.txt
atlas file cp remote.txt copy.txt
atlas file mv copy.txt renamed.txt
atlas file rm renamed.txt
```

Directory transfers/removal require `--recursive` (`-r`); overwriting requires `--force`. Existing destination parents must exist. `ls/tree/stat` read metadata without downloading all content. `cat/download` fetch selected content only. Browsing shows published state, so changes still being made inside a running job may appear only at its next save. Ordinary regular files, directories and symlinks are supported; symlinks are saved without following targets. Jobs currently use a 100 GiB temporary workspace allocation; artifact storage provides durability across runs. Modes and modification times are retained; ownership, ACLs and privileged permission bits are not preserved. This is a project file interface, not a complete POSIX filesystem.

Each job restores its own directory. Every five minutes, and on completion, it saves stable changes relative to its previous local capture. Unchanged bytes are reused. Independent or identical concurrent changes merge; incompatible changes preserve alternatives and mark conflicts. Jobs already running can continue saving. New jobs refuse to execute in a conflicted workspace until you resolve it:

```sh
atlas file conflicts list
atlas file conflicts show PATH
atlas file conflicts resolve PATH --variant SOURCE
atlas file conflicts resolve PATH --delete
atlas file conflicts resolve PATH --keep-both
atlas file conflicts resolve PATH --upload replacement.txt
```

Choose one resolution. A replacement uploads your chosen local regular file at that path. `--keep-both` gives variants separate source-suffixed names. `--force` never bypasses conflicts. A durable save containing conflicts is still a successful save; failed persistence is recorded separately from the workload's exit code and makes an otherwise successful job fail.

A snapshot is a reference to an immutable saved file tree, similar to a commit, with shared content rather than duplicate complete uploads. The current head changes as jobs publish. Job-driven checks archive a head after an elapsed threshold (default 24 hours); there is no idle scheduler. The default retains four versions total: current plus three archives. Final-save retries default to ten minutes, subject to the native job lifetime.

```sh
atlas file snapshots list
atlas file snapshots configure --versions 4 --interval 86400
atlas file snapshots configure --save-interval 300 --final-retry 600
atlas file snapshots configure --disable
atlas file snapshots configure --enable
atlas file snapshots restore SNAPSHOT --name recovered
atlas file snapshots restore SNAPSHOT --in-place
atlas file snapshots cleanup --keep 1
```

Intervals are seconds. Restore creates a new workspace by default and restores files without changing the image. Cleanup keeps the newest requested number of archives and reclaims unreferenced content while protecting active writers, current/history states and conflict alternatives. Immutable manifest metadata and job accounting currently remain retained.

## Development and limits

From this directory, install the development checks and run:

```sh
python -m pip install -e '.[dev,monitoring]'
python -m unittest discover -s tests -q
ruff check src
ruff format --check src tests
```

The implementation separates command parsing, application operations, pure tree merging, runner execution and SDK/S3 boundaries. Add command syntax in `cli.parser` and a handler in `COMMAND_HANDLERS`; add behavioral checks for its user-visible contract. Do not add a service/database merely to extend the command set.

Workspace file content uses boto3's managed uploads through the SDK-provided S3 client, including multipart uploads for large files. Mutable catalogue updates retain conditional writes to protect concurrent saves. Run inspection reuses SDK pagination while preserving readable results if a later page is denied.

See [runner lifecycle](docs/runner-lifecycle.md), [saved workspace behavior](docs/workspaces.md), [security](docs/security.md) and the [feature queue](docs/feature-backlog.md). Multi-node/MPI, arrays, dependencies, compute-allocation PTYs, GPU editor/debugging, arbitrary signals, environment import and advanced build options remain deferred. The optional CPU login host is described above. Browser-editor commands are deprecated. The displayed Atlas queue/GPU partitions are implemented; explicit scheduling partition selection is not.

Local installations provide the complete CLI; provisioned login hosts provide
bare Slurm terminal commands and a Slurm-only `atlas` prompt. Local file commands
can reuse the host or a temporary CPU helper to access the same live workspace
volume. See [local and host interfaces](docs/modes.md) for the execution routes,
checkpoint safeguards and limitations.

Interactive compute allocations support SSH and VS Code through the CPU login
host. See [interactive jobs](docs/interactive-jobs.md) for `salloc`, `srun --pty`,
notebook kernels, connection setup and the 12-hour interactive limit.

`atlas status` reports login-host and volume-keeper health. These managed
infrastructure runs are excluded from `squeue` and protected from `scancel`;
manage their lifecycle with `atlas host` commands.

`squeue` displays unique job prefixes starting at five characters. Use
`atlas squeue --full-ids` for full UIDs; JSON retains full IDs. Job commands accept
unambiguous prefixes. See [job references](docs/job-references.md).
