# Development, testing and package builds

Use a separate development environment from the repository root:

```sh
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pip check
python -m unittest discover -s tests -q
ruff check --no-cache src tests
ruff format --check src tests
```

Check `python -c "import sys; print(sys.prefix)"` before installing: it must point
to this virtual environment. `pyproject.toml` defines dependencies and the version.
Local CUDA, PyTorch, Docker and Kubernetes administrator tools are not needed for
local CLI development. Install Playwright's browser only for a login test:

```sh
python -m playwright install --no-shell chromium
```

## Run from source

With dependencies installed in the selected environment:

```sh
PYTHONPATH="$PWD/src" python -m slurm_atlas
```

Editable installation also provides `atlas`. Add command parsing and handlers
beside their feature, and test the user-visible contract. Preserve CLI/runtime
bundle imports and the SDK/storage boundaries; see [source layout](package-layout.md).

## Build and inspect packages

```sh
uv build
```

The wheel includes runtime and host templates. The source archive includes the
installer, examples and human documentation. Inspect both before publishing;
private agent notes, credentials and live-test artifacts must not enter them.
Release assets include wheel, source archive, installer and SHA-256 checksums.
Publication and replacing a tag are separate release actions.

## Validation coverage

macOS client installation, browser setup, saved login, host SSH, CPU `srun` and
`sbatch`, GPU interactive SSH, managed latest-job targets, shared file read/write,
complete backups and replacement-volume recovery have been exercised on Atlas.
The CUDA/Miniforge-copy image also passed package-manager and actual GPU-kernel
checks. These observations do not establish all GPU-model compatibility or a
startup-time guarantee.

Linux/WSL client installation and complete IDE UI validation remain open. Live
checks must use disposable resources or an explicitly scoped temporary folder,
check native termination, clean up generated files/resources and avoid credentials
in logs. A saved backup must be checked separately from successful workload exit.

For current operational gaps, see [limitations](../reference/limitations.md) and
the [roadmap](roadmap.md).
