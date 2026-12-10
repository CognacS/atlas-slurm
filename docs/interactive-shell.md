# Interactive shell editing and history

Start `atlas` without a command. Exit and restart any shell that was already running before this update. The dedicated repository `.venv` has been updated with the editor requirement; other installations should reinstall/update the package in their own environment.

| Key | Action |
| --- | --- |
| Up / Down | Recall previous/next commands |
| Left / Right | Move within the current command |
| Home / End, Ctrl+A / Ctrl+E | Move to the start/end |
| Backspace / Delete | Edit around the cursor |
| Ctrl+R | Search command history |
| Ctrl+C at the prompt | Discard the unfinished command and return to the prompt |
| Ctrl+D at an empty prompt | Exit the shell |

`help`, `exit` and `quit` keep their existing meanings. The shell still dispatches Atlas commands rather than evaluating arbitrary host-shell programs. Running jobs retain their documented foreground interruption behavior; these prompt controls do not change it.

Editing uses prompt_toolkit's portable terminal editor, not platform-specific readline configuration. Linux, macOS and Windows terminals are supported by that library. Terminal key mappings can differ, particularly in IDE terminals; Ctrl+A/E are alternatives to Home/End. Redirected/piped input uses the existing plain input path, without loading or saving this interactive history.

## Commands continued over several lines

End a physical line with a backslash and press Enter to continue at the `...>` prompt. You can also paste a complete continued command:

```text
atlas> srun -c 1 --mem 256M -t 2 \
...>   python3 -c 'print("Hello from Atlas!")'
```

Only type the command text, not the `atlas>` / `...>` prompt labels. The command is submitted after its last line, and is stored/recalled as one history entry. Prefix the first line with a space to exclude the whole command from history. Ctrl+C discards an unfinished continuation without submitting or saving it.

Backslash-newline pairs are removed before argument parsing outside single quotes, including inside double quotes. Single-quoted literal backslashes/newlines remain intact. Two escaped backslashes at the end do not request continuation; a backslash followed by spaces also does not continue the line. This is command-line continuation, not a general shell interpreter: pipes, command lists and arbitrary host shell evaluation are not added.

## Persistent local history

Accepted commands are appended to a per-user history file as they are entered. They can be recalled after restarting Atlas, including from another project directory. History is local to your computer and account; it is not stored in `.atlas`, uploaded to Core/S3, or shared as project metadata. Failed/invalid commands can also be recorded.

The path comes from platformdirs' user state directory for `slurm-atlas`. Typical locations are:

- Linux: `$XDG_STATE_HOME/slurm-atlas/history`, or `~/.local/state/slurm-atlas/history`.
- macOS: `~/Library/Application Support/slurm-atlas/history`.
- Windows: the `slurm-atlas/history` file under the user's local application-data directory.

Print the actual location from the environment where Atlas is installed:

```sh
python -c "from slurm_atlas.shell_input import history_path; print(history_path())"
```

A command beginning with whitespace is executed but excluded from both saved and recalled history. For example, type a space before a command containing sensitive arguments. This is a per-command opt-out, not automatic detection or redaction of secrets.

History is plaintext and retained until removed. POSIX history directory/file permissions are restricted to 0700/0600. The CLI rejects symbolic-link history targets and files with additional hard links; on POSIX it also rejects files/directories owned by another user. Windows privacy relies on the user's application-data directory and operating-system ACLs rather than POSIX permission bits. Backups and administrators can still access local data according to OS policy.

To clear saved history, close all Atlas shells first, then run:

```sh
python -c "from slurm_atlas.shell_input import history_path; history_path().unlink(missing_ok=True)"
```

A running shell still holds its own in-memory history and can append new entries, so close/reopen it to clear recall too. Removing the file is not a secure-erasure guarantee. History files from concurrent sessions are appended rather than replaced at shell exit; already running sessions do not automatically refresh entries entered elsewhere.

If history storage cannot be read or written, the shell warns once and keeps cursor editing and in-session recall. It does not expose a raw storage exception or disable execution merely because history is unavailable.

See [security](security.md). Editor behavior follows [prompt_toolkit's prompt/session documentation](https://python-prompt-toolkit.readthedocs.io/en/stable/pages/asking_for_input.html).

## Workspace browsing

The prompt shows the selected project, image and workspace, for example
`atlas PROJECT/IMAGE/WORKSPACE>`.

For example, `atlas slurm-atlas-gpu-test-854bd990/atlas-default/work>` means:

- **Project:** `slurm-atlas-gpu-test-854bd990`, the Atlas project containing your resources.
- **Image:** `atlas-default`, the selected environment image used by the host and compute jobs.
- **Workspace:** `work`, the shared storage containing your files, persistent home and installed user environments.

The image provides the base environment; the workspace keeps your changes in shared storage.
Use `atlas host connect` for a native terminal and file browsing. Deprecated file commands and local shell aliases remain
available for compatibility; see [file navigation](file-navigation.md).
