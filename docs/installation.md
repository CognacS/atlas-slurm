# Installation and requirements

Version **0.1.0** installs the `atlas` command. The package is named `slurm-atlas`.
Login and monitoring support are included by default.

## Recommended: install directly from GitHub

Users with uv, Git and repository access can install the `v0.1.0` release
without cloning the repository manually or activating a Python environment:

```sh
uv tool install --managed-python --python 3.11 'git+https://github.com/CognacS/atlas-slurm.git@v0.1.0'
atlas --version
atlas login
atlas init
```

The GitHub repository must be accessible to your Git account. Atlas's package
metadata installs all Python requirements. When a new Grafana login needs a
browser, `atlas login` downloads the compatible Chromium build automatically if
it is missing. Valid saved sessions and `login --status` / `--no-browser` never
trigger browser installation. No personal browser profile is used.

Install uv first using [its official installation instructions](https://docs.astral.sh/uv/getting-started/installation/)
if necessary. uv can supply Python automatically; Git must be installed separately.
If `atlas` is not on PATH, run `uv tool update-shell` and open a new terminal.
This uses the fixed GitHub release tag and does not require PyPI publication.

For an update, install the desired new release tag with the same command.
Use `uv tool uninstall slurm-atlas` to remove the tool.

## Alternative: installer from a checkout

On macOS, Linux, or Windows through WSL, open a terminal in this repository:

```sh
sh install.sh
```

The installer:

1. Reuses `uv`, or downloads its official versioned installer if uv is missing.
2. Uses a uv-managed Python 3.11 in an isolated tool environment.
3. Installs Atlas and its Python dependencies, including browser-login support.
4. Downloads Chromium for login.
5. Adds the tool executable directory to your shell configuration using uv.

Open a new terminal if requested, then check:

```sh
atlas --version
atlas --help
```

No environment activation is needed. The installer does not install into system
Python, Conda base, or a currently active virtual environment. It does not use
sudo. Installation is a regular copy, so source edits require an update.

Python packages and browser binaries are downloaded over the internet. Install
only from a trusted checkout or release. The installer does not log in, change
SDK credentials, start remote resources, or publish a package.

## Platforms and prerequisites

| Platform | Installation and workflow |
| --- | --- |
| macOS | Install from Terminal; SSH and login use the local macOS environment. |
| Linux | Install from a user terminal. Graphical login needs a desktop/browser display and browser system libraries. |
| Windows | Run the installer in WSL for the supported complete workflow. Native Windows SSH integration is not yet supported. WSL GUI login and credential storage depend on the WSL setup. |

A fresh installation needs internet access and either `curl` or `wget` if uv is
not installed. Remote connections require OpenSSH's `ssh` and `ssh-keygen`.
Git is required for a Git-URL source, but not a downloaded wheel.

On Linux, installing Chromium does not install its operating-system libraries.
If Playwright reports missing libraries, inspect its instructions and run the
following from an account allowed to install OS packages:

```sh
"$(uv tool dir)/slurm-atlas/bin/python" -m playwright install-deps chromium
```

That upstream command may request administrator privileges. The Atlas installer
never installs OS packages automatically. A supported, unlocked credential store
is also needed for saved Grafana sessions: Keychain on macOS, or Secret Service /
KWallet on Linux. Headless/WSL setups may need additional configuration; see
[authentication](authentication.md#cross-platform-credential-storage). There is
no automatic plaintext credential fallback.

Use `--skip-browser` to defer Chromium download until a new interactive login needs it.
Use `--no-path` to leave shell profiles untouched. The installer always prints
the installed executable's full path. If an active environment has another
`atlas` command earlier on PATH, deactivate it or use the printed path.

## Install a release wheel

Download a wheel from [the GitHub release](https://github.com/CognacS/atlas-slurm/releases/tag/v0.1.0),
or build one locally, and install it using the same installer:

```sh
sh install.sh --source /path/to/slurm_atlas-0.1.0-py3-none-any.whl
```

`--source` also accepts an HTTPS wheel URL or a tagged Git URL. Use an actual
release URL/tag when available; the installer does not guess a PyPI package or
install an unrelated package with the same name. The installer script must also
be supplied with a shared wheel.

If uv is already installed, the manual equivalent is:

```sh
uv tool install --managed-python --python 3.11 /path/to/slurm_atlas-0.1.0-py3-none-any.whl
uv tool update-shell
atlas login
```

See [uv tool installation](https://docs.astral.sh/uv/guides/tools/) and
[uv's installer options](https://docs.astral.sh/uv/reference/installer/).

## Update

After updating the checkout, rerun:

```sh
sh install.sh update
```

For a new release wheel:

```sh
sh install.sh update --source /path/to/slurm_atlas-NEW_VERSION-py3-none-any.whl
```

The installer reinstalls Atlas even if its version has not yet changed and
ensures Chromium is present. It preserves compatible dependencies through uv.
Restart an already-open `atlas` prompt to use the updated code. Running jobs
continue with their submitted runtime; package updates do not restart jobs or
rebuild host images. Host control-code updates remain subject to the existing
runtime dependency compatibility check.

An existing executable installed by another tool is not forcibly overwritten.
If uv reports a conflict, first identify the other installation and remove it
with the tool that installed it. Do not remove an unrelated `atlas` executable.

## Remove

```sh
sh install.sh uninstall
```

Or, without the checkout:

```sh
uv tool uninstall slurm-atlas
```

This removes the uv-managed application and its tool environment. It keeps SDK
credentials, Grafana sessions, SSH configuration/keys, local project settings,
remote jobs, images, workspaces and backups. It also leaves shared uv/Python and
Playwright caches. Run `atlas logout` before uninstalling if you want to remove
this application's saved local Grafana sessions.

## Connect after installation

Installation supplies the software; your account still needs Atlas access.
Connect to the FBK network/VPN with internal DNS, and configure your DigitalHub
Core and S3 profile using the [official configuration guide](https://scc-digitalhub.github.io/sdk-docs/0.16/reference/configuration/credentials/overview/).
Existing SDK profiles are reused. The optional official `dhcli` executable is
needed for delegated Core browser authentication if you do not already have a
valid SDK session; install it using the [official CLI instructions](https://github.com/scc-digitalhub/digitalhub-cli#quick-start).
Then run:

```sh
atlas login
atlas init
atlas
```

Complete sign-in/MFA yourself; no password is requested by the installer. Read
[authentication](authentication.md) and [security](security.md) for session storage
and expiry. For the host workflow, see [remote login host](remote-host.md).

## Development and package builds

Development remains separate from the user installation. From the repository:

```sh
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
python -m playwright install --no-shell chromium
python -m pip check
python -m unittest discover -s tests -q
ruff check --no-cache src tests
```

Check `python -c "import sys; print(sys.prefix)"` before pip installation: it must
point to the intended virtual environment. The old `[monitoring]` extra remains
accepted for compatibility, but adds nothing: its dependencies are now standard.

`pyproject.toml` is the requirements/version source. DigitalHub and its container
runtime are pinned to 0.16.0. Other dependencies provide S3 transfers, shell
editing, platform paths, WebSockets, browser login, OS credential storage and
session locks. Local CUDA, PyTorch, Docker and Kubernetes administrator tools are
not required for this CLI; compute software belongs in the remote environment.

Build a wheel and source archive without publishing:

```sh
uv build
```

The wheel includes runtime templates. The source archive includes `install.sh`
and the installation/authentication guides. GitHub releases provide versioned
wheels, source archives, the installer and SHA-256 checksums. Release tags are
fixed: code changes require a new version/tag. Documentation-only changes can
be pushed to the default branch without moving an existing release tag. PyPI
publication and automated release workflows remain deferred.
