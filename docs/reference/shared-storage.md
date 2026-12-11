# Shared storage

The host and compute jobs in one workspace mount the same live filesystem.
Project artifact storage in S3 holds backups; an S3 URL is not a mounted directory
or a volume claim name.

## Default session volume

At the local Atlas prompt:

```text
host start
# Or choose an initial size:
host start --session-volume 250G
```

The default request is 100 GiB. The CLI starts a suspended owning workflow for a
ReadWriteMany filesystem and mounts its claim in the host and compute jobs. This
does not require a separate running CPU keeper job or administrator provisioning.
Existing volumes are not resized.

Stopping the host retains the owner and live volume. Explicit `host release-volume`
ends the owner and may delete the claim. Cluster failure, cleanup policies or loss
of the owner can still remove live storage; keep S3 backups.

The physical workspace has a stable UUID-backed directory. Readable image,
workspace and home aliases do not change that identity. Live concurrent writes
follow filesystem rules, not artifact merge-conflict rules.

## Existing independently managed claim

Use this route only when your project already has an authorized claim:

```text
storage use ACTUAL_CLAIM_NAME
storage show
host start --claim ACTUAL_CLAIM_NAME
```

Registration changes project metadata; it does not create Kubernetes resources.
Existing shared workspaces retain their recorded claim and are not silently
rebound. Runtime checks require a Bound filesystem claim, ReadWriteMany access,
project ownership, compatible UID/GID 1000 access and a verified mount.

For independently retained storage, the claim must have no disposable host/job/
workflow owner. Capacity, storage class, expansion, retention and backup guarantees
must come from the storage operator. The CLI does not infer them from run history.
The [PVC template](../../examples/storage/project-pvc.yaml) and
[PV retention patch](../../examples/storage/pv-retain.patch.yaml) are operator
examples; they are not applied by the CLI.

## Backups and failure

One host owns periodic backup publication for a workspace. Shared compute jobs do
not download private artifact copies or merge their live files after every run.
A replacement host reuses surviving files; it must not overwrite them with an
older backup. Missing or uncertain storage blocks admission until its state is
resolved.

See [backups and recovery](../guides/backups-and-recovery.md) for complete and
partial checkpoints, drain checks and replacement-storage recovery. Shared
workspace copy/move/delete through artifact lifecycle commands remains disabled;
use native file tools on the host for live contents.
