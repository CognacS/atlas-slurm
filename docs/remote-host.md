# Remote login host and browser editor

These commands are experimental. Local tests cover host intent, SSH configuration,
shared-file execution and lifecycle guards. Hosts can use workflow-held RWX storage
with S3 checkpoints, or an existing independently retained RWX claim. SSH uses
Atlas's existing authenticated HTTPS proxy; no direct pod/NodePort route or bastion
is required for the verified deployment. Artifact workspaces remain the default
and continue to work without a host.

## Start from scratch

Install the package in an isolated Python environment, then:

```console
atlas login
atlas init
atlas host start
ssh atlas-PROJECT
```

Use the actual SSH alias printed by `start` in place of `atlas-PROJECT`. Start
prepares a default Python/Git environment, an RWX session volume (100 GiB requested
by default), and a browser editor. Initial image preparation can take several
minutes; later starts reuse cached images. `--session-volume SIZE` changes the
initial storage request; it is not a discovered cluster capacity or quota.

Choose a different size when creating a volume, for example:

```console
atlas host start --session-volume 250G
```

`G` uses binary units here, so `100G` requests 100 GiB. The default applies only to
new workflow-held volumes. Reconnecting to an existing host or reusing its claim
retains that claim's actual size; `--session-volume` is not a resize command.
Existing independently registered claims likewise retain their provisioned size.


The host name defaults to `login`. Startup waits for READY and installs one
managed Include in your local SSH config, preserving existing entries and a
one-time `config.atlas-backup`. Individual aliases live under `~/.ssh/atlas/`.
The alias survives replacement of the host. Running `atlas host start` again
reuses your existing host rather than submitting another. Different accounts or
clusters on the same laptop receive distinct managed entries; colliding alias
names get a stable suffix. The SDK must be signed in as the alias's owner.

Desktop VS Code: run **Remote-SSH: Connect to Host**, select the printed alias,
and open the shared workspace path printed at startup. No recurring manual SSH
config changes are needed. Browser editor: use `atlas host editor` and open its
loopback URL while the tunnel is running. Linux/macOS clients support automatic
SSH registration; Windows clients can use the browser editor. `--no-ssh-config`
generates the entry without installing the Include for managed dotfile setups.

Inside the connected host, use a normal shell:

```console
git clone REPOSITORY_URL
cd repository
sbatch train.slurm
srun -c 1 python3 train.py
squeue
```

Bash startup files load the private Atlas command setup, including in VS Code
integrated terminals. Existing user shell configuration is preserved, with a
one-time `.atlas-backup` beside each updated startup file. If an already-open
terminal predates an update, open a new terminal or run `source ~/.bashrc`.

Bare Slurm names are installed on the host. They launch independent allocations,
using exactly the same live workspace and user home. They do not execute training
on the login CPU. A running process still needs to save/flush data before another
process reads it. Concurrent edits use normal shared-filesystem semantics.

## Customize the environment

The default is Python without CUDA/PyTorch. Build/select the supplied CUDA template
or your compatible Dockerfile to use another environment:

```console
atlas build --template cuda -t training .
atlas host start
```

Or, before starting a host:

```console
atlas host start --dockerfile Dockerfile --context .
```

Custom images follow the existing build contract: Linux amd64, a numeric non-root
user and the Atlas runtime at `/opt/atlas-runtime/bin/python`. Start prepares and
caches a Debian/Ubuntu-compatible host derivative with SSH, Git and the editor on
top of the selected image. You do not select a separate server image. Compute jobs
use the selected base environment; the host has the same base plus login tools.
The host pins that compute revision for its session. Stop/restart to adopt a rebuilt
environment. GPU allocations remain explicit in `sbatch`/`srun` resource requests.

## Persistent user files and account ownership

By default, each authenticated user gets a separate workspace in the project.
Explicit `--workspace NAME` selects another workspace. Logical host names are scoped
to the authenticated owner, so another project member's `login` does not collide
with yours and cannot be stopped through your own name lookup. There is still
one active backup-owning host per workspace: concurrent hosts on the same explicit
workspace are refused. Project collaborators with storage access remain trusted;
this is not a per-user filesystem security boundary.

The host and jobs share an owner-specific HOME inside the workspace. Repositories,
user configuration, virtual environments and data written there are retained and
backed up. Native SSH server keys, Atlas session configuration and SDK credential
refresh files stay in the host's private ephemeral directory. The SDK uses its
supported `DH_CONFIG` setting to keep credentials outside the shared HOME. Do not
manually store tokens/keys in the shared HOME; other trusted project members may
have storage access. Code-server's private user data and the desktop VS Code
server installation also stay ephemeral; browser editor extensions can persist.

The volume does not persist the entire container root. OS-package changes and
files elsewhere in the image require a Dockerfile. For a virtual environment on
shared storage, activate it before submitting from the host. Both `srun` and
`sbatch` automatically select that environment for their workload. You may also
activate explicitly inside the script or invoke its Python executable directly.

## Why a host

A reserved CPU service acts as a login machine. SSH opens its normal Linux shell;
`sbatch`, `srun`, `squeue` and the other supported command names invoke this package.
Submission files, source, checkpoints and outputs live together in the selected
shared workspace. Host `srun` submits an independent allocation. It does not execute
training on the login CPU. `srun` inside a batch allocation retains its existing
single-allocation step behavior.

The host uses a dedicated server image. Compute jobs use the workspace's selected
compute image, pinned at submission. Changing the server image does not replace the
training environment. Files outside the shared working directory belong to each
container's own image/ephemeral layer and are not shared or retained.

## Prerequisites

* An initialized project. A default compute environment is prepared automatically
  by the short startup path; an existing image can be selected explicitly.
* For the self-service route, request workflow-held storage with
  `--session-volume SIZE`. Atlas creates a project-authorized RWX filesystem; an
  Argo suspend node holds its owning workflow open without a compute keeper. The
  size is a user resource request, not a discovered cluster quota.
* Alternatively, use an existing **Bound ReadWriteMany PVC** with verified project
  access and independent retention through `--claim NAME`. No provisioning or
  administrator action is performed by that option.
* A reachable, trusted HTTPS `DHCORE_PROXY` configured by the SDK, plus valid
  Core authentication. The deployed Atlas proxy was verified for HTTP and binary
  WebSockets. Internal service URLs need not resolve from your laptop. Direct
  pod/NodePort connections failed, but are no longer the default transport.
* An OpenSSH client (`ssh` and `ssh-keygen`). The client can run on Linux, macOS or
  Windows with OpenSSH. The supplied server image targets Linux amd64.

The runtime verifies the raw Core claim record, RWX access, Bound phase and absence
of Kubernetes disposable owner references before enabling compute submissions.
For session volumes it additionally checks that the recorded workflow owner is
running, both at host startup and before submitting jobs. The host checks owner
health periodically. Kubernetes owner references alone do not prove retention. A
missing mount fails instead of creating a misleading temporary workspace.

## Self-service host with shared files

After building the server image and selecting your compute image:

```console
atlas host start login --server-image remote-login --session-volume 100G --with-vscode
atlas host status login
atlas host ssh-config login
```

Wait for READY. In desktop VS Code, install Microsoft's Remote - SSH extension,
set `remote.SSH.configFile` to the private path printed by `ssh-config`, then run
**Remote-SSH: Connect to Host** and select the printed `atlas-...` alias. Open the
printed `/workspace/workspaces/...` folder. This is the live shared working
folder: edit code and Slurm scripts there, then submit jobs from VS Code's remote
terminal using `sbatch` or `srun`. Each allocation mounts those same files. No
application-source upload occurs at submission. Save edits and flush outputs
before another process reads them; a running Python process does not automatically
reload source just because a file was edited.

The SSH configuration uses a fresh authenticated proxy connection per SSH
process, so VS Code can reconnect and open multiple connections. It pins the
server host key and does not modify your normal SSH configuration or expose
credentials in it. Keep this CLI's local Python environment installed at its
current path. Linux/macOS desktop clients are supported by this configuration
export; Windows clients can use the browser editor for now. VS Code may download
its own remote server into the host's private, ephemeral home.

For browser VS Code, use `atlas host editor login` instead. Both editors run on
the login CPU. `srun` from their terminal submits an independent compute job using
the selected training image, including a GPU when requested.

Session-volume retention is tied to the owning workflow, not just the SSH
connection. Closing VS Code leaves the host service and suspended workflow alive.
The deployed suspend workflow and host Deployment have no observed active
deadline; this avoids the 604800-second (seven-day) deadline verified on reserved
CPU Jobs. It does not guarantee permanent retention or survival of infrastructure
failures. If the workflow ends or infrastructure deletes the claim, recover from
the last successful S3 backup; changes since that backup can be lost. Periodic
saves use the workspace save interval (default five minutes).
Do not treat snapshots as a guarantee against abrupt volume loss.

Normal shutdown:

```console
atlas host stop login
atlas host status login
# Once STOPPED and the final backup was confirmed:
atlas host release-volume login
```

Stop drains jobs and completes a backup. The suspended workflow/volume stay alive
until
`release-volume`, allowing recovery or replacement of a stopped host. Release
refuses active/uncertain jobs, a replacement host, or a started host without a
confirmed final backup after storage initialization. Release ends the owning workflow and can delete its
volume; S3 backups remain. Force-stopping a host retains the suspended workflow
and volume;
start a recovery host on the existing workspace before releasing that storage.
Starting a replacement without `--session-volume` reuses its recorded claim.
After releasing a volume, explicitly request a new session volume to restore the
last saved head. Concurrent writers follow ordinary filesystem semantics; choose
separate output files or application locks.

## Build and start

From the repository root, build the server image with its restricted build context:

```console
atlas build -f examples/Dockerfile.remote -t remote-login .
```

Select your training image again with `atlas image use NAME` if the build
selected the server image. Register the independent project claim with
`atlas storage use ACTUAL_CLAIM_NAME`. Initializing a new volume workspace restores
its saved artifact head; reconnecting an existing workspace preserves live files.
See [storage and recovery](shared-storage.md).

```console
atlas host doctor
atlas host start login --server-image remote-login
atlas host status login
atlas host connect login
```

`start` requests the verified reserved `cpu` profile, with one CPU and 2 GiB by
default; change these through `--cpus` and `--mem`. READY means the SSH/editor
processes started and storage passed the runtime checks. It does not guarantee
that authentication stays valid indefinitely. New hosts use this connection path:

```text
OpenSSH client → private local TCP port → authenticated WSS/TLS Atlas proxy
              → fixed SSH gateway → key-authenticated sshd
```

The gateway is an HTTP/WebSocket service on port 8081. Its only destination is
this container's SSH server on loopback port 2222; it cannot forward arbitrary
hosts/ports. Core tokens are refreshed by the existing SDK and sent only as an
HTTPS handshake header. They never enter SSH arguments, known-hosts files or
project metadata. TLS verification stays enabled, and OpenSSH independently
checks the public host key and client key.

`--print-only` prints a reusable Atlas command that opens a fresh tunnel when run.
The local port is chosen automatically and is closed after SSH exits. Private SSH
configuration and known-hosts files stay separate from your normal SSH configuration.
If you explicitly need an approved direct route, legacy address/jump overrides remain:

```console
atlas host connect login --address APPROVED_HOST --ssh-port APPROVED_PORT --jump USER@BASTION
```

Inside the connected host, use ordinary terminal commands:

```console
mkdir -p experiments
cd experiments
printf '#!/bin/bash\n#SBATCH --cpus-per-task=1\npython3 -c "print(123)"\n' > hello.slurm
sbatch hello.slurm
srun -c 1 --mem 256M python3 -c 'print("Hello from the compute job")'
squeue
```

Submission from a subdirectory preserves that working directory and relative log
paths. Changes saved by the host or a job are immediately visible through the same
mount. Each process can still buffer data; save/flush files before another process
reads them. Concurrent writes obey ordinary shared-filesystem semantics: there is
no artifact conflict merge or snapshot transaction. Use separate output paths or
application locks when multiple jobs modify the same file.

## Browser VS Code

```console
atlas vscode start editor --server-image remote-login --claim YOUR_DURABLE_CLAIM
atlas vscode status editor
atlas vscode connect editor
```

Alternatively add `--with-vscode` when starting a host, then use
`atlas host editor login`. Open the printed `http://127.0.0.1:8080` address while the
SSH tunnel is running. `--port` changes the local port. SSH routing options are the
same as for host access. Ctrl+C closes the tunnel; it does not stop the host or jobs.

The implementation uses the open-source code-server browser editor, with its
version and download checksum pinned in the Dockerfile. It is not Microsoft's
Remote Tunnels service. It requires no additional Microsoft/GitHub account.
The editor binds loopback inside the host; only SSH is exposed by the service.
Editor authentication is provided by the SSH tunnel. Do not expose port 8080 or
forward the local listener onto a public interface. Any process/account on your
client that can access its loopback port can use the forwarded editor while the
tunnel is open; use a trusted client machine. The browser editor uses the
host's CPU environment. For GPU debugging and notebook kernels inside an allocation,
use [interactive jobs](interactive-jobs.md) with desktop VS Code Remote-SSH.

## Authentication and security

Atlas injects its native Core access/refresh credentials into the runtime. These
are carried into SSH child sessions through a mode-0600 environment file in the
host's ephemeral private home, outside the shared mount. SDK refresh files use a
restrictive process umask; optional dotenv credential export is disabled so it
cannot write secrets into the workspace. No laptop Core token or existing laptop Grafana
session is copied into shared storage. Core SDK refresh configuration remains
private to the host service. For monitoring, run `atlas login --host login` on
your laptop: it creates a separate Grafana session in host memory, with no
browser or keyring dependency on the host. SDK-backed job commands also work
when monitoring is unavailable. See [authentication](authentication.md).

A generated client private key is unencrypted and kept in the user's private
application-state directory (mode 0700 on Unix; key/config files mode 0600).
Protect the OS account and its Windows ACLs. You may instead supply an existing
OpenSSH identity with `--identity PATH` and its matching `.pub` file. Only the public
key is sent to Atlas. The host generates its own ephemeral private host key and
publishes its public key through authenticated project metadata. Project members
with write access can alter that metadata; this trust model assumes the project's
members are trusted collaborators. Private client keys are needed again to reconnect
from the originating machine and are not automatically copied to other devices.

Remote shell/editor code runs with the host's runtime identity and can exercise
its project permissions. Treat installed extensions, terminals and repository code
as trusted code. Shared storage provides no per-file isolation between trusted
project members. Do not store credentials in the shared workspace. The editor has
no public password endpoint and SSH agent forwarding is disabled.

## Stop and limitations

```console
atlas host list
atlas host stop login
atlas host status login
```

Normal stop drains compute jobs and completes a backup before terminating the
host. `--force` stops the host without cancelling independent jobs. Both retain
shared files while their backing storage remains alive; a replacement host can
use the same workspace while jobs continue. Session volumes also need their suspended owner workflow. The status
command reconciles a terminal native run before a replacement host may reuse its
name/workspace. An unacknowledged submission stays uncertain and blocks automatic
retry: inspect the recorded unique function/native run before retrying. Do not
manually erase an uncertain record while a service might still exist.

Shared storage is a distinct workspace backend. Live `atlas file` operations and
workspace copy/move/delete are unavailable; use the host's normal file tools.
Snapshot metadata list/configure/cleanup are available for the host's artifact
backups; they do not represent instantaneous live file contents. See
[storage and recovery](shared-storage.md). The existing artifact
backend and its changed-content-only uploads remain available for other workspaces.
Compute jobs retain the immutable image recorded when submitted; later rebuilds
do not replace an already queued or running job's environment.

## Live SSH transport verification

A disposable reserved CPU service was reached from the client through the deployed
proxy, with temporary test keys/configuration only. Verification covers real SSH
commands, interactive PTY allocation, local SSH port forwarding, binary output,
SFTP readback, mismatched host-key refusal and unauthorized proxy refusal. This proves network transport independently of the remaining durable
volume requirement; it does not prove indefinite proxy session lifetime.

The routing convention reuses the [official CLI implementation](https://github.com/scc-digitalhub/digitalhub-cli/blob/main/handlers/proxy/port-forward.go):
SDK access token in Authorization and the Core-returned service in X-Proxy-Host.
The [WebSocket library](https://websockets.readthedocs.io/en/15.0.1/reference/sync/client.html)
provides framing/TLS; OpenSSH provides the actual shell protocol and key checks.
Disconnect active SSH/editor sessions to end access. Local logout does not revoke
an already established SSH connection. Stop the host to remove its ephemeral
server and authorized-key state.


## Verification and deadline distinction

A live reserved CPU Job and the former keeper Job both exposed
`activeDeadlineSeconds=604800`. The implementation now uses a standard Hera/Argo
Suspend template for ownership instead. A deployed test retained a Suspend node
with no workflow active deadline and successfully served a separate host plus
an independent `srun` job on the same live filesystem. The job read a host file,
wrote another file, and the host read it back through SSH. All disposable test
workloads were stopped. This is a short functional test, not a seven-day or
failure-survival soak test.

Argo's [suspend template](https://argoproj.github.io/argo-workflows/walk-through/suspending/)
is a supported waiting node. It allocates no compute pod while waiting. The
reserved CPU resources belong to the separate host service; training jobs remain
independent allocations subject to their native deadlines and quotas.


If provisioning loses an API acknowledgement, do not start another owner or erase
its catalogue intent. Inspect the host's recorded volume build/pipeline IDs and
Core runs for that workflow before cleanup. An ambiguous timeout is not proof
that storage was never created. The CLI retains the intent rather than deleting
an uncertain volume automatically.

## Shared host and file helper

Local `atlas file` requests reuse an owned READY host over SSH when the client's
SSH identity is available. Without that route, a temporary CPU helper mounts the
same verified workspace claim. There is one filesystem implementation for both
routes, and no separate persistent file-service allocation. Shared files can be
accessed while a stopped host's retained volume owner is still running.

New host builds automatically provide the [Slurm-only interface](modes.md).
Normal local installations retain all commands. Already running host processes
keep their original runtime until replacement: in particular, newly introduced
backup/lifecycle bookkeeping is fully adopted by the next updated host runtime.
No automatic restart interrupts an existing SSH or VS Code session.


## Monitoring from the host

After starting or replacing a host, run `atlas login` on your local computer.
It automatically selects your ready host in the current workspace and connects
only missing monitoring sessions. `atlas login --host login` is an explicit choice.
When both sides need login, one browser workflow creates independent sessions. Host `squeue` then combines
Core-accessible jobs with current unit-scoped monitoring observations, just like
the local CLI. This does not grant visibility into other units or additional Core
projects. Host `sinfo` and supported monitoring-backed job inspection also reuse
the in-memory session. Check with `atlas login --host login --status` locally or
`atlas login --status` inside the host. See [authentication](authentication.md).

## Readable directories and terminal labels

Hosts expose the existing shared files through readable aliases:

```text
/workspace/<image>/<workspace>
/workspace/<image>/<workspace>/home/<username>
```

For example, `/workspace/atlas-default/work/home/scognolato` is the persistent
user HOME. Automatically selected personal workspaces use the account name in the
alias; their historical catalogue names stay unchanged. `atlas host start` and
host status expose the preferred paths when available.

These are relative symlinks to the original UUID-backed workspace and hashed
home. Files are not moved or duplicated, old paths keep working, and both host
and new compute jobs use the same contents. Tools requesting a physical path
(`pwd -P`, `realpath`, or Python's `Path.resolve()`) can still show internal paths.
Existing queued jobs retain their recorded canonical paths. Name collisions use
a stable suffix instead of replacing existing files or another user's alias.

An interactive host Bash prompt uses `username@host:directory$`, for example
`scognolato@login:~/repository$`. This is the authenticated Atlas display name;
the underlying SSH/Linux account and access rights are unchanged. The shell asks
terminals to display `Atlas · PROJECT · HOST` as the tab/window title. No title
escape sequences are written by noninteractive commands or on `TERM=dumb`.
Custom shell settings loaded afterward can override these defaults.

The host's VS Code Remote SSH and browser-editor settings use
`"terminal.integrated.tabs.title": "${sequence}"`, following the
[official VS Code terminal-title guidance](https://code.visualstudio.com/docs/terminal/appearance).
Other settings are preserved, with a one-time backup when changed. Existing JSONC
settings with comments are retained for manual editing rather than reformatted;
`terminal_settings_manual` in host status identifies any skipped paths. Settings
whose parent points outside the private host directory are also left unchanged.

For an already-open terminal, open a fresh terminal or run `source ~/.bashrc`.
In VS Code, open the readable workspace path when selecting a folder; previously
opened folders can retain their old physical path in the Explorer. Shared-volume
`atlas file` paths remain relative to the workspace root and retain their existing
symlink-traversal restrictions; ordinary host shell tools can follow the aliases.

## Package managers in new host images

The managed host image includes Python/pip/venv plus **uv, Conda, mamba,
micromamba, Poetry and pipx**. Conda and mamba come from the pinned
[Miniforge distribution](https://conda-forge.org/download/). Manager installation
prefixes are separate from `/opt/atlas-runtime`, so installing training packages
does not change the CLI/SDK environment. Conda base is not automatically activated,
and the image's existing `python3` remains the default interpreter.

New interactive Bash shells define `conda activate`. Environments and package
caches use the persistent user HOME, with conda-forge as the configured channel.
For example:

```console
conda create -n training python=3.11
conda activate training
python -m pip install PACKAGE
```

Or use a venv at an explicit persistent path:

```console
uv venv ~/venvs/training --python python3
uv pip install --python ~/venvs/training/bin/python PACKAGE
source ~/venvs/training/bin/activate
srun -c 1 python train.py
sbatch train.sbatch
```

Host submissions record the active venv (`VIRTUAL_ENV`) or Conda environment
(`CONDA_PREFIX`) as a path inside the shared workspace. Both `srun` and `sbatch`
apply it to the workload, including commands in batch scripts. Conda activation
uses the vendor's `run` command so environment activation hooks are honored.
The Atlas runner and SDK keep their own interpreter. A nested venv takes precedence
over an outer Conda environment. No active environment means the image default.
Laptop environments and arbitrary host shell variables are never copied.

The environment must exist in the shared workspace when the job starts. Keep it
unchanged until queued/running jobs finish; this selects a live directory, not an
immutable package snapshot. A venv's base Python must also be present and have a
compatible major/minor version in the compute image. Native libraries still need
compatible OS/ABI versions. Conda environments need a Conda or micromamba manager
in the compute image, or a manager installed in shared storage. Failures produce
an environment error rather than silently selecting the image's Python.
This does not implement Slurm's general `--export` option.

Micromamba users can explicitly initialize its shell hook with
`eval "$(micromamba shell hook --shell bash)"` when needed.

Poetry and pipx use their normal user-specific environment/cache locations under
HOME. Their CLI executables and uv are installed in `/opt/atlas-tools`, not the
SDK runtime. Installer versions and standalone-download checksums are recorded in
`templates/install-host-tools.sh`; updating them changes the managed image's cache
fingerprint. The template retains non-root operation and does not add sudo.

An image rebuild does not replace a running container. Existing hosts retain their
pinned environment until they are explicitly stopped and recreated; subsequent
managed hosts use the rebuilt image. This avoids interrupting SSH/VS Code sessions
or changing an environment beneath a running job.

## Infrastructure health and lifecycle

Run `atlas status` to see the login host and its volume keeper together. Use
`atlas status NAME` to select another owned host, or `atlas status --json` for
structured output including native IDs. The human view checks the native host
state, SSH reachability and shared-workspace mount, plus the keeper's native
state. It starts no helper jobs and does not change remote resource state.
Unreachable or unverifiable checks are reported explicitly. A suspended keeper
workflow can be healthy without running a compute container.

Managed login hosts and volume keepers are infrastructure and do not appear in
`squeue`. Ordinary CPU/GPU jobs and interactive allocations remain visible.
Identification uses recorded native/CLI identities, never generated display
names. `scancel` rejects infrastructure IDs, including with `--force` or
`--quiet`. Use the local CLI's lifecycle commands instead:

```bash
atlas host status login
atlas host stop login
```

Stopping the host retains the independently held workspace volume. Only use
`atlas host release-volume login` when intentionally ending the volume's
lifetime, after satisfying its existing stopped-host, job and backup checks.
This protection belongs to this CLI; it does not change permissions in the
official Atlas dashboard or SDK.

Image validation pins the content actually run by the candidate's validation
container. Container runtimes can report an older repository alias for identical
contents; that alias alone does not mean the wrong image ran. The CLI verifies
the requested probe container and pins its manifest digest under the requested
repository. It does not publish an unverified mutable tag. After a CLI code
update, start a new `atlas` command (or exit/reopen an existing `atlas` prompt);
SSH and VS Code connections do not need to be restarted.
