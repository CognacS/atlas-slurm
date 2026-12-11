# Upload and download files

Run these commands at the local Atlas prompt after starting a host.


```text
host upload local.txt remote.txt
host download remote.txt local-copy.txt
host upload -r local-directory remote-directory
host download -r remote-directory local-directory
```

Remote paths are workspace-relative. A leading `/` refers to the workspace root,
not the container root. Select files or subdirectories; the identity root itself
cannot be replaced or transferred as one entry. Use `--host NAME` for a named host.

The managed home alias also works, for example:

```text
host upload local.txt home/USERNAME/my-project/local.txt
host download home/USERNAME/my-project/local.txt local-copy.txt
```

Use the home path printed by `host start`, relative to its workspace, in place
of `home/USERNAME`. Only that host's recorded home alias is resolved. Other
symlink parents are not traversed; symlinks inside copied trees remain links.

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

See [host setup](remote-host.md) and [security](../reference/security.md).
