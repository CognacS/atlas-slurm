# SSH and IDE integration

The host target is normally `atlas-PROJECT`; the latest interactive target is
`atlas-PROJECT-lastint`. Use the exact aliases printed by startup. The CLI keeps
per-machine private keys and checks account, allocation state and pinned host keys.
SSH agent forwarding is disabled. Managed registration preserves unrelated targets.

Host startup registers its targets. A new connecting laptop can register an
interactive target from its local Atlas prompt:

```text
job connect @lastint --ssh-config
```

From a normal laptop terminal, connect with `ssh atlas-PROJECT-lastint`. The CPU
jump is automatic. Each new connection resolves the latest interactive submission;
ended jobs do not fall back to older running ones. Existing connections stay on
their original allocation. Configuration queries stay offline.

See [host setup](../guides/remote-host.md),
[interactive jobs](../guides/interactive-jobs.md) and [job references](job-references.md).

## Automatic VS Code configuration


`atlas job connect @last --ssh-config`, explicit job SSH registration, and managed
host SSH registration configure desktop Remote SSH automatically. This uses the
normal user settings locations on macOS, Linux and Windows, or the portable
VS Code data directory. Existing standard Code, Insiders and VSCodium settings
are detected. Host-side registration skips desktop preferences.

Registration installs a private SSH launcher and sets `remote.SSH.path` to it.
It also sets `remote.SSH.configFile` to an automatically refreshed editor-only
view of the user's SSH configuration. That view replaces only the managed
latest-job dynamic entries with offline previews, so VS Code's own configuration
parser cannot run authenticated network setup. The original SSH configuration
remains unchanged; other targets and their Includes are retained. The view is
refreshed at registration and whenever the launcher runs.
The launcher preserves the editor's existing SSH executable for other targets.
For the latest-job alias, configuration queries return promptly without network
access; each actual connection resolves the latest job, checks ownership and
uses its verified SSH options. Failed resolution never reuses a stale target.
SCP fallback uses the same launcher. The normal terminal `ssh` command is not
replaced. The editor's existing `remote.SSH.useLocalServer` choice is preserved.

The target's platform is set to Linux and its server installation parent is
set to `/home/atlas`. Remote SSH appends `.vscode-server` to that parent. This
keeps process IDs, sockets and server state private to the container even though
HOME is shared. A new allocation can require another server installation.

Other SSH targets, settings and JSONC comments are preserved. Changed user
settings are backed up once to `settings.json.atlas-backup`; generated helpers
and settings backups are private files. Repeating registration is safe and
repairs the managed settings after an editor or Python environment moves.
Malformed settings and symbolic-link settings files are rejected without
being overwritten. Custom editor data directories and profile-specific settings
outside the detected standard locations are not automatically discovered.

A connection already in progress uses its original SSH process. Close that
attempt and reconnect once after upgrading this CLI; future registrations and
connections use the automatic setup.

When an allocation reaches its time limit, the runtime closes its SSH sessions
and VS Code disconnects. Check `sacct -j @last`; a `TIMEOUT` allocation cannot be
reconnected. Start a new `salloc` allocation and choose the same fixed latest-job
entry. Re-registering an ended job cannot extend or revive it.
