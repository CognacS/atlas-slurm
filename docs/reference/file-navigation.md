# Deprecated file utilities

For normal work, use `host connect` and native Linux file tools, or
[host upload/download](../guides/file-transfers.md). The `file` commands and local
prompt aliases below are retained for compatibility.


Run `atlas login` first and select a project, image and workspace. For artifact-only workspaces, `file ...` operates on the latest published files. For verified shared workspaces, it accesses the live volume through a ready host or a temporary helper. It does not browse the host filesystem or the image's entire container filesystem. In the artifact-only backend, a running job's changes become visible after publication; those listings are not a live container mount. `tail -f` can follow the selected workspace's active job logs before publication.

## Navigation

At the local Atlas prompt:

```text
file pwd
file mkdir -r data/checkpoints
file cd data
file ls
file ls -l
file tree
file cd ..
file cd /
```

`cd` is quiet on success; `pwd` prints the virtual path. Without an argument, `file cd` selects the workspace root. `/` means the root of the selected workspace, not the host or container root. Relative paths start at the selected directory; `.` stays there, and `..` stops at the workspace root. Existing saved directories can be selected; symlinks are not followed. Unresolved directory conflicts must be resolved before entering that directory, but a conflict in a descendant does not block browsing its parent.

Directory choices are saved in local `.atlas/config.json`, scoped by project, image and workspace ID. Different workspaces retain separate choices. This never changes the host process directory or the working directory of sbatch/srun jobs. Rebuilding an image retains its workspace choice. A copied/recreated workspace has a different identity and starts at root. A deleted/moved current directory is not silently replaced with root for relative operations; use `cd /` or an explicit absolute workspace path to recover. File operations validate the selected saved directory; the main prompt shows project/image/workspace only.

## Interactive aliases and completion

Inside `atlas`, the following aliases mean their `file` equivalents:

```text
cd  pwd  ls  tree  stat  cat  tail  find  du  mkdir  cp  mv  rm
```

For example:

```text
cd /data
ls -l
find . --name '*.pt'
du -s
pwd
```

Aliases apply inside the interactive shell, not as standalone `atlas ls` commands. Use `atlas file ls` outside. With global project/image/workspace options, use the explicit file form. `help ls` and `help file ls` show the corresponding help. A dash in the selection prompt means that selection is unset.

Tab completes command names, file subcommands and supported remote path operands. Path completion is requested explicitly, not on every keystroke. It runs in a background editor task and reads saved metadata only. It follows the virtual directory, quotes spaces and limits `cd` suggestions to directories. Incomplete quoted tokens and option values are left for manual editing. Host upload sources/download destinations are not treated as remote paths. When credentials/network/metadata are unavailable, completion offers no remote candidates; the shell remains usable and a normal file command can show the error. No login browser is opened merely to complete a path.

## Listings, searching and sizes

- `ls` prints one path per line, directories with `/`, and symlinks with their target. An empty directory prints nothing. `ls -l` adds mode, logical size and UTC modification time.
- `tree` prints an indented hierarchy. `[CONFLICT]` marks conflicting entries in listings, trees and find results; stat reports a conflict flag.
- `stat PATH` prints readable file metadata. It does not invent an owner/group or physical block allocation not present in the saved manifest.
- `find [PATH] --name PATTERN [--type f|d|l]` searches saved names with a case-sensitive glob. Quote wildcards in your host shell. `-name` and `-type` are also accepted.
- `du [PATH]` reports logical regular-file bytes by directory. `du -s [PATH]` reports one total. These are metadata sums, not physical disk usage, deduplicated S3 storage consumption or account quota. Symlink targets are not traversed or counted.

These commands read manifest metadata without downloading dataset/checkpoint contents. Listing paths are relative to the selected virtual directory, including `../...` when inspecting another branch. No globs, pipes or host shell programs are evaluated by the Atlas shell itself.

## Reading, transfers and mutations

`cat PATH` prints file bytes; `tail PATH -n 20` prints saved final lines. `tail -f PATH [--job JOB_ID]` follows a matching active job only in this workspace. It uses read-only job lookup and does not reconcile unrelated jobs. Ctrl+C stops following without cancelling training.

```text
file upload ./local.txt /data/note.txt
file cd /data
file cp note.txt copy.txt
file mv copy.txt checkpoints/copied.txt
file download checkpoints/copied.txt ./downloaded.txt
file rm checkpoints/copied.txt
```

Upload source and download destination remain host paths, relative to the host working directory. cp/mv operands, upload destinations and download sources are workspace paths. Specify the full destination path; these existing operations do not implement every host cp/mv directory-target convention. Existing overwrite, recursive-operation and conflict protections remain. Directory cp/mv/rm and transfers require `--recursive`/`-r` where previously required; `mv` therefore differs from host mv for directories. Missing destructive operands are errors, never an implicit current-directory removal. The workspace root cannot be removed/replaced through these commands.

Simple successful cd/mkdir/cp/mv/rm operations are quiet. Transfers print a readable result. Conflict lists/resolutions and snapshots have readable output, including UTC snapshot dates. Explicit JSON is preserved for automation: for example `atlas file ls --json`, `atlas file pwd --json`, `atlas image list --json`, or a global `atlas --json ...`. cat/tail and srun remain byte-stream commands rather than JSON tables. Default non-streaming dictionary results, including build/image/workspace details, use labeled human-readable fields.

See [security](security.md) and [interactive shell](../guides/interactive-shell.md).

## Live shared workspaces

The commands above also work locally against verified shared-volume workspaces.
An available owned login host handles requests over SSH; otherwise Atlas starts a
temporary CPU helper on the same volume. No extra persistent host is required.
Listings and reads reflect current live files, including changes not yet backed
up to S3. Tab completion remains a saved-metadata hint and may lag live changes;
pressing Tab never starts a helper. See [CLI interfaces](modes.md) for lifecycle
and checkpoint behavior.

Symlink entries can be listed, copied and removed, but their targets are never
traversed. The workspace identity marker and `.atlas-transfer-` staging names are
reserved. File uploads/copies are verified in private staging before installation.
Regular files use atomic no-clobber publication. Directory copies use exclusive
directory creation because the deployed filesystem does not support the exclusive
rename operation used by some local filesystems. An interrupted directory transfer
can leave a partial destination. If a forced replacement fails, its original is
retained in a named `.atlas-backup-...` sibling; inspect that backup before retrying.
Recovery backups remain visible and are included in subsequent checkpoints.

A temporary helper has a ten-minute operation/startup safety bound and is stopped
after use. This is a tool timeout, not a cluster capacity or quota. Very large
transfers may need ordinary host-side tools instead. On a running host, successful
file changes request a backup but do not wait for the periodic checkpoint to finish.
