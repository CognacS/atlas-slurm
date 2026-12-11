# Roadmap

These are deferred capabilities and validation work, not delivery commitments.
Current usage is documented in [Getting started](../getting-started.md).

## Next work

- Finish Linux/WSL installation and IDE UI validation alongside macOS checks.
- Add CI for package builds, command behavior, documentation links and releases.
- Add a supported resume/finalize path for builds that continue after the client
  wait expires, retaining the normal probe and digest checks.
- Improve onboarding and recovery diagnostics without adding unnecessary prompts.

## Hosts, storage and distribution

- Publish a complete prebuilt default host image per release, possibly through
  GHCR, after verifying Atlas pulls without extra user credentials. Keep custom
  Dockerfiles available. The current recipe already reuses prebuilt Miniforge.
- Validate abrupt host/storage loss and longer retention periods across deployed
  infrastructure; broaden recovery coverage without automatically resubmitting jobs.
- Support volume expansion when Core and the storage class expose a safe API.
- Evaluate simultaneous backup-owning hosts in one workspace.
- Consider PyPI publication, native Windows SSH integration and broader release
  automation. GitHub-tag and wheel installation are available now.

## Slurm coverage

- Multi-node/distributed execution, job arrays, dependencies and parallel steps.
- Explicit scheduling partition selection; capacity rows already group queue and
  GPU model. Profiles remain an internal implementation detail.
- Custom execution directories (`--chdir`, low priority), general environment
  export (`--export`) and configurable log opening (`--open-mode`). Shared venv/
  Conda inheritance is already supported for host submissions.
- Additional filename tokens, custom table formats, stdin forwarding, optional
  batch convenience flags and arbitrary cancellation signals.
- Accounting date windows, durable step history and per-step live statistics.
- Optional live table refresh and arbitrary live-file `tail -f`/path completion.

## Candidates requiring design or backend support

Reattach/wait commands; usage reports; recurring jobs and events; scheduler
priority/fair-share views; requeue and other mutable job controls; multi-node file
distribution; external command plugins; optional bare commands on local laptops;
and per-build arguments, targets or cache controls.

Administrative Slurm tools, a separate GUI, OCI integration and HDF5 profiling
utilities remain low priority. Supported interactive SSH and ordinary IDE use do
not require a separate Atlas editor command.
