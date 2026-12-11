# Remote login host

Use the host to edit shared files and submit independent compute jobs. It is
optional: the local CLI also supports submission and inspection without a host.

## Start and connect

At the local Atlas prompt, after `login` and `init`:

```text
host start
host connect
```

Startup prepares the environment, creates or reuses the workspace volume and
registers SSH targets. The first image build can take several minutes or longer
when downloads are slow. `host connect` opens a native terminal in your shared
home. Repeating `host start` reuses a ready host.

From a normal laptop terminal, you can also use the printed target:

```sh
ssh atlas-PROJECT
```

Use that same target in any SSH-compatible IDE. Automatic SSH integration
supports macOS, Linux and WSL. `--no-ssh-config` skips adding the managed Include.

## Run work from the host

In the remote SSH terminal:

```sh
git clone REPOSITORY_URL my-project
cd my-project
srun -c 1 --mem=1G -t 2 python3 -c 'print("Hello from Atlas")'
sbatch train.slurm
```

These jobs mount the same workspace and home. Saved edits and cloned repositories
are visible to other jobs in that workspace without another upload. Coordinate
concurrent writes in your application.

For GPU development, follow [Interactive jobs](interactive-jobs.md). The laptop
connects through the host automatically; a host terminal session is not required.

## Files and Python environments

Startup prints the workspace and home paths. SSH starts in the home. Use native
`cd`, `ls`, Git and editors there; use [host transfers](file-transfers.md) from
your laptop.

New workspaces receive a shared default Python virtual environment. Host terminals
activate it, and jobs use it by default. In the remote terminal:

```sh
python -m pip install YOUR_PACKAGE
```

Packages installed in a shared venv are available to subsequent jobs. Activated
shared venv/Conda selections are inherited by host-submitted jobs. A local
laptop's activated environment is not uploaded. Existing environments are not
silently changed.

The shared home and user environments are backed up. Changes to `/etc`, `/usr`
and other image directories require a Dockerfile and do not propagate from a
running host. Native Atlas credentials and control files remain private.

## Environment image and updates

The default image supplies CUDA 13.2.1, Ubuntu 24.04, Python, Git, SSH, pip, uv,
Conda/mamba, micromamba, Poetry and pipx. Install ML libraries such as PyTorch in
your user environment. GPU allocations receive driver access and `nvidia-smi`
from Atlas.

To customize the image, stop the host first, then use:

```text
host start --dockerfile Dockerfile
```

Running jobs retain their recorded image. Compatible CLI source updates refresh
through the private control package without an image rebuild; dependency, OS or
CUDA changes require explicit host replacement. See [images](../reference/images.md).

## Storage and backups

New session volumes request 100 GiB. To choose another size at creation:

```text
host start --session-volume 250G
```

Existing volumes are not resized. The owning workflow outlives the host, but the
volume is not permanent storage. See [shared storage](../reference/shared-storage.md)
and [backups and recovery](backups-and-recovery.md).

## Stop and release

At the local Atlas prompt:

```text
host stop
host status
```

Normal stop drains compute work and saves a complete final backup. It retains the
volume so a later `host start` can reuse the files.

To explicitly end the volume's owning workflow after the host has stopped:

```text
host release-volume
```

Release checks stopped jobs, active file operations and backup state. It may delete
the live volume. Saved artifacts remain subject to retention policy.

## Authentication and security

Run `login` locally before using Atlas. It connects local monitoring and a selected
ready host, reusing valid sessions. A host created later is checked at startup.
Missing monitoring does not disable Core-backed SSH, submission or transfers.

See [authentication](authentication.md), [SSH integration](../reference/ssh.md)
and [security](../reference/security.md).
