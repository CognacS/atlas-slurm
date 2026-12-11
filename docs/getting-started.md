# Getting started

Complete steps 1–4 on your laptop, then choose host development or GPU
development. Both use the same remote files.

## 1. Install

On your laptop, install [uv](https://docs.astral.sh/uv/getting-started/installation/)
and Git, then run:

```sh
uv tool install --managed-python --python 3.11 'git+https://github.com/CognacS/atlas-slurm.git@v0.1.0'
atlas --version
```

You need access to the private GitHub repository. If `atlas` is missing from
PATH, run `uv tool update-shell` and reopen the terminal. Use WSL on Windows.

[Installation, platform requirements, updates and removal →](guides/installation.md)

## 2. Set up your project and host

Connect to the FBK network/VPN and configure your DigitalHub Core/S3 profile
as described in the [connection setup](guides/installation.md#connect-after-installation).
On your laptop:

```sh
mkdir -p atlas-project
cd atlas-project
atlas
```

Run the following at the local Atlas prompt. Every command also works from a
normal local terminal as `atlas <command>`, such as `atlas login`. Type `exit`
to leave the Atlas prompt. Remote SSH terminals run shell and Slurm commands
directly.

### Log in

```text
login
```

Checks your Core connection and signs you into Grafana for GPU/resource
monitoring. Complete browser sign-in when asked; Chromium downloads if needed.
Login saves the Grafana session in the OS credential store and reuses valid
sessions on later commands.

### Select a project

```text
init
```

Choose an existing Atlas project or enter a name to create one. `init` saves
the project selection and local image/workspace choices in `.atlas/` in your
current folder.

### Start the host

```text
host start
```

Starts or reuses your CPU login host, prepares its environment and shared
workspace, and registers SSH targets. Keep the printed targets for terminal
or IDE connections. A cold startup builds the image and can take tens of
minutes while downloading tools; step 5 opens the host terminal.
See [first-build troubleshooting](reference/limitations.md#a-first-image-build-takes-too-long)
if the client stops waiting while Atlas is still building.

Prebuilt host images are planned to avoid this build during startup. They are
not available yet; see the [backlog](development/roadmap.md#hosts-storage-and-distribution).

The `atlas` prompt shows `PROJECT/IMAGE/WORKSPACE`. The image supplies the base
environment (`atlas-default` by default); the workspace holds your files.

The host and all `srun`, `sbatch` and `salloc` jobs launched in this workspace
mount the same storage. A repository cloned in the host's workspace or home is
also present in GPU jobs, at the same path. Saved file changes are shared directly;
no upload or separate clone is needed. Jobs using another workspace have their
own storage.

[Login and saved sessions →](guides/authentication.md) ·
[Host setup →](guides/remote-host.md#start-and-connect) ·
[Prompt components →](guides/interactive-shell.md#workspace-browsing)

## 3. Upload and download files

Save a file named `input.txt` in your local `atlas-project` folder. At the
local Atlas prompt:

```text
host upload input.txt input.txt
host download input.txt input-copy.txt
```

For directories, add `-r`: `host upload -r ./data data` or
`host download -r data ./data-copy`. Replacing a destination requires
`--force`. Remote paths start at the workspace root shown by `host status`;
SSH starts in your home inside that workspace.

[Transfer paths, overwrite rules and failure handling →](guides/file-transfers.md)

## 4. Check jobs and GPU capacity

At the local Atlas prompt:

```text
squeue
sinfo
```

`squeue` lists accessible jobs; an empty queue prints only the header. `sinfo`
shows GPU capacity and your queue quotas. Reserved/shared rows overlap the same
hardware. The same commands run directly in a remote SSH terminal.

[Job visibility and filters →](reference/commands/squeue.md) · [GPU columns and quotas →](reference/commands/sinfo.md)

## 5. Develop on the host

At the local Atlas prompt:

```text
host connect
```

In the host's SSH terminal, replace `REPOSITORY_URL` with your code repository:

```sh
git clone REPOSITORY_URL my-project
cd my-project
srun -c 1 --mem=1G -t 2 python3 -c 'print("Hello from Atlas")'
```

Run these commands directly in SSH; opening an Atlas prompt remotely is
unnecessary. `srun` prints the CPU job's output here. Submit your repository's
batch scripts with `sbatch train.slurm`. Jobs inherit the remote directory and
share the host's files, including this clone. Type `exit` to return to your local
Atlas prompt.

For VS Code, choose **Remote-SSH: Connect to Host…**, select the printed host
target, and open `my-project` in your remote home. Other SSH IDEs use the same target.

[Host files, Python environments and jobs →](guides/remote-host.md#run-work-from-the-host) ·
[Foreground execution →](reference/commands/srun.md)

## 6. Develop in a GPU allocation

At the local Atlas prompt, request a GPU allocation and connect:

```text
salloc --gpus=1 -c 2 --mem=4G -t 01:00:00 --no-shell
job connect @lastint
```

The `@lastint` tag will automatically select the last interactive job. The CLI
waits for the allocation, then connects through SSH. The jump through
the host is automatic; you do not need a host terminal session first.
The repository cloned on the host in step 5 is already available here. If you
skipped that step, run `git clone REPOSITORY_URL my-project` in the GPU terminal
before entering the directory below. Run commands directly in this SSH terminal:

```sh
nvidia-smi
cd ~/my-project
```

Files created or edited here are also visible from the host and other jobs in
this workspace. Install your project's Python packages; PyTorch is not preinstalled.

For native SSH from a normal local terminal, or VS Code, use the printed
interactive target, usually
`atlas-PROJECT-lastint` (`PROJECT` is your project name). It follows your latest
interactive allocation. In VS Code, select it through **Remote-SSH: Connect to Host…**.

[Interactive SSH, IDEs, notebooks and time limits →](guides/interactive-jobs.md)

## 7. Finish

Run `exit` to leave SSH and return to your local Atlas prompt. Closing SSH or
your IDE leaves a `--no-shell` allocation running. If you requested one, cancel
it at the local Atlas prompt:

```text
scancel @lastint
```

To cancel a specific job, use its JOBID from `squeue` instead of `@lastint`:

```text
scancel JOBID
```

After your compute jobs finish, stop the login host from the local Atlas prompt:

```text
host stop
host status
```

Normal stop drains work, saves a final backup and retains the workspace volume.
Check `host status` until stopped; `host start` reopens the workspace later.

[Stopping, retained storage and cleanup →](guides/remote-host.md#stop-and-release) ·
[Backups and recovery →](guides/backups-and-recovery.md)
