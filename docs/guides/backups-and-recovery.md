# Backups and recovery

Run these commands at the local Atlas prompt. Backups save workspace files and
user environments to project artifact storage. They do not capture process memory
or changes to the image's system directories.

## Check and save

```text
backup status
backup save
backup list
```

`backup save` waits for its own acknowledged result. A partial or failed capture
cannot replace a complete recovery point. Use `--no-wait` to request a save
without waiting. Older running hosts may need explicit replacement to support
the current acknowledgement protocol.

Save or flush application checkpoints first. A live filesystem capture is not an
application transaction, and RAM buffers cannot be recovered from it.

## Configure retention

```text
backup configure --save-interval 300 --versions 4 --interval 86400 --log-days 30
backup configure --no-auto-save
backup cleanup --keep 4
```

Intervals are seconds. Defaults are a five-minute save interval, a daily archive
threshold, four complete recovery points and 30 days of sync logs. The four points
are the latest complete save and up to three historical saves.

Archive checks happen during saves; there is no idle scheduler when the host is
stopped. Disabling auto-save disables new historical points, while the latest
complete backup continues to update. Cleanup protects live references; it is not
secure erasure or proof that storage-provider copies have disappeared.

Sync records retain start/end times, duration, uploaded files/bytes, outcome and
error type. They do not contain file contents or credentials. `backup status`
shows the last save duration and complete-backup age.

## Restart on a surviving volume

```text
host start
```

An existing matching volume remains authoritative. Startup reuses live files and
does not overwrite them with an older S3 snapshot. If storage is unavailable or
its state is uncertain, inspect `host status` and `doctor` before recovery.

## Recover onto replacement storage

Stop the old host and jobs first. Then list checkpoints again: the final shutdown
save may have superseded the previous latest ID.

```text
host stop
host status
backup list
host recover --checkpoint CHECKPOINT_ID
```

Interactive recovery without `--checkpoint` asks you to choose a stored point.
Noninteractive recovery requires the ID. Only complete checkpoints are listed by
default; `--include-partial` exposes partial/legacy salvage points explicitly.

Recovery requires confirmed termination of the old host, the previous volume
owner and jobs using the workspace. `--stop-jobs` requests cancellation of your
jobs and waits for confirmation. Other users' jobs and unknown backend states
block recovery. An unreachable volume with a running owner is not assumed lost.

The recorded image is reused. If it is unavailable, choose an explicit compatible
image revision. Files are restored and hash-checked in staging before the new
workspace becomes usable. Retried requests reuse acknowledged provisioning;
uncertain provisioning is not duplicated.

SSH targets are refreshed. Workloads are not resubmitted automatically: launch
them again after checking the restored files. Changes since the last complete
backup may be lost after abrupt storage failure.

## Stop and release storage

```text
host stop
host status
host release-volume
```

Normal stop drains jobs and waits for a complete final save. Release requires a
stopped host, stopped jobs, no active/uncertain file operation and a complete
backup where applicable. It ends the owning workflow and may delete its claim.
See [storage lifetime](../reference/shared-storage.md) and
[security](../reference/security.md).
