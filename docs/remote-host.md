# Remote login host and browser editor

These commands are experimental. Local tests cover host intent, SSH configuration,
shared-file execution and lifecycle guards. Hosts can use workflow-held RWX storage
with S3 checkpoints, or an existing independently retained RWX claim. SSH uses
Atlas's existing authenticated HTTPS proxy; no direct pod/NodePort route or bastion
is required for the verified deployment. Artifact workspaces remain the default
and continue to work without a host.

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

* An initialized project and a selected compute image.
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
atlas host start login --server-image remote-login --session-volume 10G --with-vscode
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
host's CPU environment; GPU debugging inside a compute allocation is deferred.

## Authentication and security

Atlas injects its native Core access/refresh credentials into the runtime. These
are carried into SSH child sessions through a mode-0600 environment file in the
host's ephemeral private home, outside the shared mount. SDK refresh files use a
restrictive process umask; optional dotenv credential export is disabled so it
cannot write secrets into the workspace. No laptop token or Grafana
cookie is uploaded. Core submission authentication was verified in a native CPU
service. Grafana-dependent monitoring remains separate. The supplied headless host image
has no browser/keyring login setup, so monitoring there is not yet provisioned;
use the laptop CLI for monitoring. Do not copy cookies
into a Dockerfile, source, shared files or shell history. Core-only commands remain
usable when monitoring is unavailable. See [authentication](authentication.md).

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
