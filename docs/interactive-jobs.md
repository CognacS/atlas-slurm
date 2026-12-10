# Interactive jobs: SSH, VS Code and notebooks

Interactive allocations reserve compute resources while you work. They use the
same shared workspace and HOME as the CPU login host. Start the host first and
run `atlas login` on your laptop. Your laptop must already be able to connect to
that host with its existing SSH identity.

## Start an allocation

From the CPU host, request an allocation without a controlling shell:

```bash
salloc --gpus=1 -c 4 --mem=16G -t 04:00:00 --no-shell
```

On your laptop, use the same command prefixed with `atlas`:

```bash
atlas salloc --gpus=1 -c 4 --mem=16G -t 04:00:00 --no-shell
```

The first launch prepares and caches an SSH-capable derivative of the selected
image, preserving that image as its base. This does not rebuild or replace your
running CPU host. Setup can take several minutes on the first launch.

Once the allocation is ready, the CLI prints:

```text
Connect with:
  ATLAS:    atlas job connect <jobid> --ssh-config
  SSH:      ssh atlas-job-<jobid>

VS Code: Remote-SSH: Connect to Host… → atlas-job-<jobid>
```

Run the ATLAS command once on each connecting machine. Use the actual job ID in
place of `<jobid>`. The laptop must select the same project, or specify it with
`atlas --project PROJECT job connect JOBID --ssh-config`.

A laptop connection jumps through the CPU host. A connection made on the CPU
host goes directly to the allocation. Each machine has its own private SSH key;
only public keys enter project metadata. SSH agent forwarding is disabled.
Automatic connection setup supports Linux, macOS and WSL.

## A fixed target for the latest job

On your laptop, install one project-specific target:

```bash
atlas job connect @last --ssh-config
ssh atlas-PROJECT-last
```

Replace `PROJECT` with your project name, or use the exact alias printed by the
first command. In VS Code, choose **Remote-SSH: Connect to Host…** and select that
alias. Run registration once on each connecting machine. Registration automatically
configures desktop Remote SSH; no editor settings need to be edited manually.
It also works from the CPU host, using its direct compute-job route.

Each new SSH connection resolves your latest CLI submission in that project,
checks ownership and allocation status, authorizes this machine's private SSH
identity, and loads the job's pinned host key and existing jump transport.
Registration works before you launch an allocation. If the latest submission is
queued, finished, or an ordinary batch/foreground job, connection fails clearly;
it never falls back to an older interactive job. Start a new `salloc --no-shell`
or `srun --pty` allocation first as appropriate.

An existing connection stays on its original job. Reconnect VS Code when you
want to use a newer allocation. Connection multiplexing is disabled for this
alias so it cannot silently reuse a different job's SSH connection. The installed
VS Code SSH launcher keeps configuration queries (`-G`) offline and verifies
`@last` only when opening a connection. A new connection can still take several
seconds for Core/storage authorization. Grafana is not needed for this lookup.

The managed entry uses OpenSSH `Match exec` and a private generated Include.
Refreshing the Include must succeed before OpenSSH uses it; a failed refresh
cannot reuse stale job settings. Strict host-key checking remains enabled with
per-job keys. The local settings file stores only project/account scope and the
optional host-mode selection, with no passwords, tokens or copied cookies.
The helper uses this installation's Python directly; it does not depend on
VS Code activating your virtual environment. Keep that environment installed,
or rerun registration after moving/reinstalling it. Existing unrelated SSH
entries are preserved.

## Shells and steps

For an immediate compute shell:

```bash
# On the CPU host:
srun --pty --gpus=1 -c 2 --mem=8G -t 02:00:00 bash

# On a laptop:
atlas srun --pty --gpus=1 -c 2 --mem=8G -t 02:00:00 bash
```

Without `--no-shell`, `salloc` starts a shell on the submitting machine with
`SLURM_JOB_ID` set. `srun` commands issued from that shell use the existing
allocation. On a laptop, spell them `atlas srun`; on the CPU host, use bare `srun`.
A terminal requested with `--pty` supports normal OpenSSH input, resizing and
terminal signals. Within a compute SSH session, the allocation's existing `srun`
shim executes commands inside that allocation.

Leaving the controlling `salloc` shell or completing the initial `srun --pty`
command releases its allocation. A transport failure (SSH exit 255) leaves the
allocation available for reconnection. With `salloc --no-shell`, closing VS Code
or disconnecting SSH does not cancel the allocation. Use `scancel JOBID` on the
host, or `atlas scancel JOBID` on your laptop, when finished.

## VS Code and notebooks

1. Run the printed `atlas job connect JOBID --ssh-config` on your laptop.
2. In VS Code, choose **Remote-SSH: Connect to Host…** and select the printed alias.
3. Open the shared workspace folder, printed by `atlas host status` or available
   through its readable `/workspace/IMAGE/WORKSPACE` alias.
4. Install/enable the Python and Jupyter extensions in the remote VS Code window.
5. Select the Python environment containing your training packages as the notebook
   kernel. That environment needs `ipykernel`; install it there if necessary:

   ```bash
   python -m pip install ipykernel
   ```

Notebook kernels, terminals and debuggers run inside the compute allocation.
You do not need to start JupyterLab or configure browser port forwarding for this
workflow. GPU allocations provide `nvidia-smi` by default. The managed image enables
NVIDIA compute and utility capabilities, and startup verifies that `nvidia-smi`
can query a GPU before publishing the SSH endpoint. The NVIDIA driver/tooling
comes from Atlas's runtime, not a separately installed container kernel driver.
PyTorch still needs a CUDA-enabled installation in the selected environment.

A host submission captures its activated shared venv/Conda environment, as for
ordinary `srun` and `sbatch`. A laptop submission uses the image environment;
it does not copy the laptop's activation. Select a shared environment explicitly
in VS Code or activate it after connecting. Native SSH identities, SDK credentials
and the VS Code server installation remain in the compute container's private
home, outside the shared HOME. Shared files and environments survive job exit;
private files need to be recreated for a new allocation.

## Time limits and reconnection

Interactive allocations default to **12 hours**, with a maximum of **12 hours**.
A shorter `--time` is respected. An explicit longer request is rejected before
image preparation or submission. A shorter verified native Atlas deadline wins.
The deadline starts with the allocation runtime and does not reset on reconnect.
Connected shell terminals receive best-effort notices five minutes and one minute
before expiry. VS Code connections close when the allocation ends; do not rely on
terminal notices for unsaved editor buffers.

The CPU host must remain available for laptop connections. Its jump monitor
admits only owned, running interactive job endpoints verified against Core, and
removes forwarding admission after cancellation, expiry or native termination.
Saved SSH aliases can remain after a job ends, but cannot revive an allocation.
They are bound to that job's public host key and should not be reused for another
job. An unavailable jump host does not extend the allocation deadline.

`sbatch` remains a batch submission. Running a server in a batch script does not
turn it into a managed interactive allocation. Ordinary foreground `srun` jobs
retain their existing limits and output-following behavior.

Native storage access uses the SDK's renewable role credentials when available,
so a long allocation does not depend on its initial temporary S3 keys remaining
valid. This renews storage credentials only; it does not extend an allocation's
time limit or a Grafana login session.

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
