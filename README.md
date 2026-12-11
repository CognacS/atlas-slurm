# Slurm Atlas

> This repository was designed by Samuel Cognolato and GPT-6.1, and coded by GPT-6.1.

Use familiar Slurm commands to run jobs on Atlas. An optional CPU login host
provides an SSH terminal, shared files and Python environments used by compute
jobs. GPU allocations can be opened through SSH or an SSH-compatible IDE.

Start with [Getting started](docs/getting-started.md). It covers installation,
login, project selection, file transfers, system inspection and the two main
workflows: developing on the CPU host or in an interactive GPU allocation.

## Using the CLI

On your laptop, run `atlas` to open the local prompt. Enter commands such as
`login`, `init`, `host start`, `squeue` and `sinfo` there. Every command also works
as `atlas <command>` in a normal terminal.

Inside a remote SSH terminal, use ordinary Linux tools and bare Slurm commands
such as `sbatch`, `srun` and `salloc`. Host and compute jobs selecting the same
workspace share its live files. The image supplies system software; workspace
files and user environments are backed up to project storage.

## Documentation

- [Documentation index](docs/README.md)
- [Installation and updates](docs/guides/installation.md)
- [Login and saved sessions](docs/guides/authentication.md)
- [CPU login host](docs/guides/remote-host.md)
- [Interactive GPU jobs and SSH](docs/guides/interactive-jobs.md)
- [File transfers](docs/guides/file-transfers.md)
- [Backups and recovery](docs/guides/backups-and-recovery.md)
- [Command reference](docs/reference/commands/README.md)
- [Security](docs/reference/security.md) and [known limitations](docs/reference/limitations.md)
- [Development and testing](docs/development/testing.md) and [roadmap](docs/development/roadmap.md)

## Requirements

Use macOS, Linux or Windows through WSL. Installation needs uv, Git and repository
access. Configure an authorized DigitalHub Core/S3 profile and connect to the FBK
network/VPN before using Atlas. Login downloads Chromium when needed; no local
CUDA, PyTorch or Docker installation is required.

See the [installation guide](docs/guides/installation.md) for platform setup.
