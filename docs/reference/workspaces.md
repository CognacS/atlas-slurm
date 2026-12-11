# Workspaces

A project contains named images, and each image contains named workspaces. The
image supplies software; the workspace holds mutable files and user environments.
Submission does not automatically upload local application files.

At the local Atlas prompt:

```text
image use training
workspace create experiment
workspace use experiment
workspace experiment
```

## Shared workspaces

A login host and its compute jobs mount the same files. Changes are visible after
normal application writes/flushes. Use ordinary filesystem coordination for
concurrent writers. One host checkpoints the tree to S3.

The normal host workflow creates a personal workspace when needed. The prompt
shows `PROJECT/IMAGE/WORKSPACE`; it is a selection, not a local filesystem path.
See [host setup](../guides/remote-host.md) and [shared storage](shared-storage.md).

## Artifact-only workspaces

Without a shared host, each job restores the latest clean published tree at
startup. It periodically saves changed files, records deletions and reuses
unchanged content. Running jobs have separate restored trees; publication does
not change another running job's local files.

Independent or identical changes merge. Incompatible file/directory changes keep
alternatives and block new execution until resolved:

```text
file conflicts list
file conflicts show PATH
file conflicts resolve PATH --variant VARIANT
file conflicts resolve PATH --keep-both
file conflicts resolve PATH --delete
file conflicts resolve PATH --upload ./replacement.txt
```

Choose one resolution per command. A replacement is the chosen local regular file.
Conflict resolution does not apply to ordinary concurrent writes on a shared
volume. See [legacy file utilities](file-navigation.md).

## Saved versions and cleanup

Saved generations describe file trees; retained checkpoints refer to complete
saved versions. The latest complete save and historical points are distinct.
See [backups and recovery](../guides/backups-and-recovery.md) for retention,
explicit cleanup and recovery commands.

Artifact snapshot restore creates a new workspace by default; `--in-place`
requires an idle artifact workspace. Artifact copy creates an independent
identity. Move/delete and in-place restore require idle state. These lifecycle
operations are disabled for live shared workspaces.

Queued jobs retain their recorded image revision. Artifact jobs choose their
workspace generation at runner startup; shared jobs mount the recorded live
workspace. A rebuild preserves workspace data and changes the image used by
future submissions. See [images](images.md).
