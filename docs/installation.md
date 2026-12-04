# Installation and requirements

Run commands from the `atlas-slurm` repository root. Choose the Python environment that should contain the package; installation does not require another package manager or a global install.

## Use the prepared environment

This checkout has a dedicated Python 3.11 environment at `.venv`, with the editable CLI and its runtime/development dependencies installed. Activate it before running Atlas:

```sh
. .venv/bin/activate
python -c "import sys; print(sys.prefix)"
atlas --help
atlas
```

The printed prefix should end in `repos/atlas-slurm/.venv`. Activation applies to the current terminal; repeat it in a new terminal. To run without activation, use `.venv/bin/atlas` from the repository root or its absolute path from elsewhere. Use `deactivate` when finished.

## Set up a new checkout

Create a dedicated environment before installing. Python 3.11 is tested and recommended. Package metadata declares >=3.10,<3.15 to match the pinned SDK; this is dependency compatibility, not a claim that every Python version and operating system has been tested. Local verification uses macOS and remote jobs use Linux containers.

Using a supported `python3` interpreter on macOS/Linux:

```sh
python3 --version
python3 -m venv .venv
. .venv/bin/activate
python -c "import sys; print(sys.prefix)"
python -m pip install -e '.[monitoring]'
python -m playwright install --no-shell chromium
atlas --help
```

Pip installs into the interpreter you invoke. Running the final install command while Conda base is active installs there instead. Confirm the prefix points to the environment you intend to use. If you already have a dedicated environment, activate it and install there; no new environment manager is required.

`pip` reads `pyproject.toml`, resolves all runtime dependencies and creates `atlas` in that environment. The distribution name is `slurm-atlas`, the import name is `slurm_atlas`, and the terminal command is `atlas`. You can use it from any folder while the environment is active.

Editable installation links Python imports to this checkout. Source changes are available to newly started commands; restart a running interactive shell after editing code. Reinstall when requirements, version or entry-point metadata change. Keep the checkout in place; reinstall from its new location if you move it.

## Regular installation for users

Use this when Python source edits should not change an installed copy:

```sh
python -m pip install .
atlas --help
```

To update after changing the checkout:

```sh
python -m pip install --upgrade .
```

To uninstall either installation type:

```sh
python -m pip uninstall slurm-atlas
```

Uninstalling the package does not delete Atlas jobs, workspace artifacts or SDK credentials. Environments retain shared dependency packages unless separately removed.

## Requirements

`pyproject.toml` is the single source of package requirements. A separate hand-maintained requirements list would duplicate it.

| Direct runtime dependency | Requirement | Purpose |
| --- | --- | --- |
| digitalhub | ==0.16.0 | Core entities, credentials, refresh, request handling and storage integration |
| digitalhub-runtime-container | ==0.16.0 | Container functions, builds and job submission |
| boto3 | >=1.35.76,<2 | SDK-backed S3 operations and managed multipart transfers |
| pathspec | >=0.12,<2 | Build-context ignore matching |
| prompt-toolkit | >=3.0.48,<4 | Portable interactive editing, history and completion |
| platformdirs | >=4,<5 | Platform-appropriate user state/configuration paths |

Pip also installs their transitive dependencies automatically, including HTTP, YAML, database, NumPy and Arrow packages required by DigitalHub. The build backend, setuptools>=68, is declared separately and supplied through pip's build isolation. No manual dependency-by-dependency installation is necessary. A fresh install normally needs internet access to a package registry or a suitable local wheel cache.

Local CUDA, PyTorch, Docker and Kubernetes administrator tools are not required to run this CLI. Training software belongs in the remote job image. Jobs that clone repositories need the relevant tools in that image.

Connecting to Atlas requires a separately configured authenticated DigitalHub SDK profile and account access to the intended projects, builds, jobs and artifact/S3 storage. FBK endpoints also require the appropriate network/VPN and internal DNS. Installation itself does not grant those permissions. See the [README connection instructions](../README.md#install-and-connect). `atlas login` is available with the optional monitoring extra; see [authentication](authentication.md).

## Login before using commands

Run `atlas login` before using Atlas commands, after configuring the SDK endpoint/profile and required network access. The recommended monitoring extra supplies browser login and cross-platform credential storage. Login reuses valid sessions; it is not needed before every command. Help, login and local logout remain accessible without a session:

```sh
source .venv/bin/activate
python -m pip install -e '.[monitoring]'
python -m playwright install --no-shell chromium
atlas login
atlas login --status
```

Login uses a supported OS credential store; no plaintext fallback is automatic. It reuses SDK Core authentication and saves only the necessary Grafana session. Read [authentication](authentication.md) and [security considerations](security.md). Browser binaries use Playwright's separate browser cache; Python dependencies remain in the active environment.

## Development checks

```sh
python -m pip install -e '.[dev,monitoring]'
python -m pip check
python -m unittest discover -s tests -q
ruff check --no-cache src
ruff format --no-cache --check src tests
```

The dev extra adds Ruff; the monitoring extra supplies dependencies for the authentication tests. Tests use unittest. No cluster login is needed for these local tests.

## Build and install a wheel locally

```sh
python -m pip wheel --no-deps --wheel-dir .dist .
python -m pip install .dist/slurm_atlas-0.1.0-py3-none-any.whl
```

The version in the filename follows `pyproject.toml`. Here `--no-deps` only prevents building dependency wheels; the wheel still declares every runtime requirement, which the subsequent install resolves normally. Templates and the GPU batch example are included in the wheel.

## Internet distribution — deferred

The user selected local installation first and deferred publishing. No package or release was uploaded.

| Route | User experience | Trade-off |
| --- | --- | --- |
| Git URL | Pip installs directly from a repository tag or commit | Easiest initial sharing; needs Git and repository access; pin a release tag/commit for reproducibility |
| GitHub Releases | Download or install a published wheel URL | Versioned installable artifact; Git is unnecessary for wheel installation |
| PyPI | `python -m pip install slurm-atlas` if that distribution name is available and published by this project | Most familiar long-term route; requires name ownership, release automation and publishing credentials |

Recommendation for later: start with tagged Git releases or release wheels, then adopt PyPI once release policy and package-name availability are verified. A private package index is another option if distribution must be restricted. Public/private access and release automation remain future decisions.

References: [pip local/editable installs](https://pip.pypa.io/en/stable/topics/local-project-installs/), [pip Git support](https://pip.pypa.io/en/stable/topics/vcs-support/), [Python packaging and publication](https://packaging.python.org/en/latest/tutorials/packaging-projects/).

## Verification record

Editable and regular wheel installs with complete dependency resolution were verified in separate fresh Python 3.11 environments; all 88 tests and dependency checks passed. See the installation verification record for scope, artifact hash and limits.
