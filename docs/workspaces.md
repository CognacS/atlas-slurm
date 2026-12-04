# Images, saved workspaces and snapshots

An Atlas project contains named images. Each image has named workspaces. Select them with `atlas image use NAME` and `atlas workspace use NAME`; see the README for initialization/build examples. Application code belongs in the image outside the workspace or is installed/cloned by a job. Submission does not automatically upload local application files.

## Persistence and visibility

The current implementation uses artifact-backed workspaces. Each job restores the latest clean published workspace into its own working directory, runs, periodically publishes changed files, and attempts a final save. All saved workspace files, including hidden files/directories, participate. Unchanged content is reused. Files outside the workspace are not persisted by this mechanism.

Running jobs do not share a live filesystem: publication does not update another running job's local files. Browsing shows published state. A persistent CPU login host with genuinely shared live storage is under investigation and is not implemented. Generated per-job volumes must not be treated as durable storage; saved artifacts are the current persistence mechanism.

A queued job retains its immutable image revision. The workspace generation is selected at runner startup, so changes published while the job waits can be included. New submissions use the selected current image revision. Current images/workspaces and active reader/writer references protect content from normal cleanup.

## Concurrent changes and conflicts

Changes to different files can merge. Incompatible changes to the same entry or conflicting directory/subtree changes preserve alternatives and mark the affected paths. New execution is blocked when the workspace has unresolved conflicts. Already running jobs can finish and attempt to publish safe changes. Publication conflicts and script exit status are separate outcomes.

```sh
atlas file conflicts list
atlas file conflicts show PATH
atlas file conflicts resolve PATH --variant VARIANT
atlas file conflicts resolve PATH --keep-both
atlas file conflicts resolve PATH --delete
atlas file conflicts resolve PATH --upload ./replacement.txt
```

Choose one resolution per command. Inspect variants before selecting or deleting them. Copy/restore preserves saved conflict information; neither automatically resolves conflicts.

## Snapshots and retention

The current workspace is the latest published tree. Archived snapshots are immutable references to earlier published states. Default policy keeps four total versions (current plus up to three archives), uses a 24-hour archive threshold, publishes running-job changes about every five minutes and allows a ten-minute final-save retry budget. These are configurable client policies, not cluster quantities.

Archive checks happen during jobs, not on an idle background scheduler. An interval is a threshold, not a guarantee of a snapshot every wall-clock day. Unchanged state does not create another archive. Final persistence can fail independently of the workload; a backend deadline or forced termination can interrupt saving.

```sh
atlas file snapshots list
atlas file snapshots configure --versions 4 --interval 86400 --save-interval 300
atlas file snapshots configure --disable
atlas file snapshots configure --enable
atlas file snapshots restore SNAPSHOT_ID --name recovered
atlas file snapshots cleanup --keep 2
```

Restore creates a new workspace by default; `--in-place` requires the existing workspace to be idle. Explicit cleanup limits retained archives and reclaims eligible unreferenced content while protecting live references. It does not promise secure erasure, removal of external backups or immediate registry layer reclamation.

## Images and cleanup

Rebuilding publishes a new immutable image revision while retaining workspaces. The initial image contract requires an empty workspace directory; this is not a union-overlay filesystem. Builders can push a candidate before final validation, so a failed/rejected build can temporarily occupy registry storage. Candidate/image cleanup is best-effort, and deleting a tag does not prove registry layers were physically reclaimed.

Moving/deleting a workspace and in-place restoration require idle state. Copying produces an independent workspace identity from published state. Concurrent jobs may still hold references, and a network/permission failure is not proof that they stopped. See [file navigation](file-navigation.md), [runner lifecycle](runner-lifecycle.md) and [security](security.md).
