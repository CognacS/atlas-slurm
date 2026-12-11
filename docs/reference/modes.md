# Local CLI and login-host interface

Install `slurm-atlas` normally for the complete local CLI. Login hosts are
optional: local users can build images, manage workspaces, submit and inspect jobs,
transfer files, and start/connect to hosts.

A provisioned login host automatically exposes the Slurm interface. Its terminal
provides `sbatch`, `srun`, `squeue`, `sinfo`, `sacct`, `sstat`, `scontrol` and
`scancel` directly, without an `atlas` prefix. `atlas COMMAND` also accepts those
commands. Bare `atlas` opens a Slurm-only prompt with matching help and completion.
The prompt shows its project/image/workspace, without the local file navigator.

Host users use ordinary Linux tools (`cd`, `ls`, Git, editors) on the shared files.
Atlas setup, build, image, workspace, storage, host and file-utility commands are
available from the local CLI. Authentication controls (`atlas login`,
`atlas login --status`, `atlas logout`) remain visible on the host. This interface
does not supply missing Grafana credentials; Core and monitoring authentication
remain separate. Run `atlas login` locally to connect local monitoring and the selected workspace's
ready host, or use `--host NAME` explicitly. The host retains its separate in-memory session; see [authentication](../guides/authentication.md).

There is one package and no mode-selection prompt, mode-switch command or public
mode flag. The private configuration written during host provisioning identifies
the host interface. This is a presentation choice, not a security boundary.
Compatible CLI source updates are cached privately on the next host interaction.
Environment/dependency changes require explicit host replacement.

Inside a compute allocation, the allocation's `srun` shim still runs a step in
that allocation. On a login host, `srun` submits an independent job. The interface
selection does not change this distinction.

## Local access to shared files

`atlas file` supports both artifact-backed workspaces and verified live shared
volumes. It never silently substitutes an older S3 checkpoint for live files.

For shared workspaces, file requests reuse an owned READY host over its existing
key-authenticated SSH route when this machine has its SSH identity. Otherwise a
bounded temporary CPU helper mounts the same claim and runs the same filesystem
implementation. The helper does not become a second persistent service. It can
also access a retained volume after its host stops, while the owning workflow
continues running and the volume remains verified.

Metadata operations scan names and attributes, without downloading file contents.
Transfers move only selected contents through pinned S3 objects. A live host
handles periodic checkpoints; a helper making changes without a running host
attempts a complete checkpoint before reporting success. Changed file contents
reuse the existing content-addressed upload/deduplication logic.

Active or uncertain file requests block volume release and graceful host shutdown.
Mutations with lost acknowledgement are not automatically retried. The next local
file command recovers abandoned requests with a saved result or confirmed native
termination. If a host-side request has no result and its process cannot be proven
finished, keep the volume and inspect the host; an expired client wait is not proof
that writing stopped. Changes without a complete checkpoint also block release.

`tail -f` follows a matching managed job log; arbitrary live files can be read with
`tail` without `-f`. Snapshot list/configuration/cleanup refer to S3 checkpoints.
Restoring a checkpoint over a live volume remains guarded; it does not overwrite
files behind running jobs. Live concurrent writes use filesystem semantics and
have no artifact merge-conflict variants.

## Preferred terminal and transfer interface

Use `atlas host connect` for a native Linux terminal; file utility commands and
local prompt aliases are deprecated. `atlas host upload` and `atlas host download`
use direct SSH with `-r` and explicit `--force`, and require a ready host. Existing
`atlas file` transfers retain the artifact/helper fallback for compatibility.
Use `atlas backup` for checkpoint metadata, saving and retention. See the
[host guide](../guides/remote-host.md) for examples and recovery constraints.
