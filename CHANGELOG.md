# Changelog

Release notes for Slurm Atlas. Documentation on `master` can be updated
independently of release assets.

## 0.1.0 — 2026-12-11

Initial GitHub release of the Slurm-style Atlas CLI.

- Submit and inspect jobs using `sbatch`, foreground `srun`, interactive
  `salloc`, `squeue`, `sinfo`, `sacct`, `sstat`, `scontrol` and `scancel`.
- Build environment images and select projects, images and workspaces.
- Start an optional SSH login host, share workspace data with compute jobs, and
  connect to interactive allocations through stable SSH targets such as `lastint`.
- Inspect GPU capacity and quotas through authenticated Grafana monitoring.
- Keep workspace backups and retained recovery checkpoints in project storage.
- Install as an isolated uv tool directly from GitHub. Login dependencies are
  standard; a new interactive login installs missing Chromium automatically.
- Provide a checkout/wheel installer, update and removal paths, and
  `atlas --version`.
- Reuse digest-pinned Miniforge in the default CUDA host build. Retain the
  earlier installer-based recipe as inactive legacy code.
- Transfer files and directories through managed readable home aliases while
  retaining overwrite and symlink-traversal protections.
- Provide command-led Getting started, task guides, reference and maintainer
  documentation, with private development notes excluded from distributions.

### Compatibility and verification

Python 3.11 is recommended. DigitalHub SDK and container runtime target 0.16.0.
Installation, browser setup, updates and removal were verified on macOS ARM64;
remote CPU job, shared-storage, SSH and recovery workflows were verified on Atlas
Linux containers. See [testing and compatibility coverage](docs/development/testing.md#validation-coverage)
for supported workflows and outstanding platform checks.

The complete client workflow targets macOS, Linux and Windows through WSL.
Linux/WSL client installation has not been verified live; native Windows SSH
integration is deferred. Users need Atlas access, appropriate network/VPN and a
configured DigitalHub Core/S3 profile. Linux browser libraries, a graphical
session and a supported credential store can require separate setup.

Filesystem sharing is limited to the managed workspace; changes to image/system
paths are not propagated as workspace data. Recovery restores saved data and
requires users to explicitly resubmit workloads. Read the authentication,
shared-storage and security guides before relying on backup or access guarantees.

### Distribution

Install using the `v0.1.0` Git tag or the release wheel. GitHub repository access
is required. Release assets include the wheel, source archive, installer and
SHA256SUMS. No package is published to PyPI.
