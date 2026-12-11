#!/bin/sh
# Install Atlas as an isolated uv tool; never install into the active Python.
set -eu

usage() {
    cat <<'HELP'
Usage: sh install.sh [install|update|uninstall] [OPTIONS]

  --source SOURCE  Checkout directory, wheel path/HTTPS URL, or tagged Git URL
                   (default: the checkout containing this script)
  --python VERSION Python version to use (default: 3.11)
  --skip-browser   Skip Chromium download (e.g. on a headless client)
  --no-path        Do not update shell profiles
  -h, --help       Show this help

Run the same installer with 'update' to refresh a checkout or release wheel.
The installer supports macOS, Linux and Windows through WSL.
HELP
}

fail() { printf 'atlas installer: %s\n' "$*" >&2; exit 1; }
script_root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
action=install
source_spec=$script_root
python_version=3.11
browser=yes
update_path=yes
case "${1:-}" in install|update|uninstall) action=$1; shift ;; esac
while [ "$#" -gt 0 ]; do
    case "$1" in
        --source|--python)
            [ "$#" -ge 2 ] || fail "$1 needs a value"
            case "$1" in --source) source_spec=$2 ;; --python) python_version=$2 ;; esac
            shift 2 ;;
        --skip-browser) browser=no; shift ;;
        --no-path) update_path=no; shift ;;
        -h|--help) usage; exit 0 ;;
        *) fail "Unknown argument: $1 (use --help)" ;;
    esac
done
case "$(uname -s)" in Darwin|Linux) ;; *) fail 'Use Linux, macOS, or WSL; native Windows SSH integration is not yet supported.' ;; esac
[ "$(id -u)" -ne 0 ] || fail 'Run as your own user, without sudo.'
case "$source_spec" in -*) fail 'The source must not start with a dash.' ;; esac

uv_command=$(command -v uv || true)
if [ -z "$uv_command" ]; then
    [ "$action" != uninstall ] || fail 'uv is not installed; no uv-managed Atlas installation was removed.'
    printf 'Installing uv for your user account...\n'
    temporary=$(mktemp -d)
    trap 'rm -rf "$temporary"' EXIT
    trap 'exit 1' HUP INT TERM
    # Use the official, versioned installer. Do not pipe partial downloads to sh.
    url=https://astral.sh/uv/0.13.7/install.sh
    if command -v curl >/dev/null 2>&1; then
        curl --proto '=https' --proto-redir '=https' -fsSL "$url" -o "$temporary/uv.sh"
    elif command -v wget >/dev/null 2>&1; then
        wget -q "$url" -O "$temporary/uv.sh"
    else
        fail 'Install curl or wget, then rerun the installer.'
    fi
    uv_bin=${UV_INSTALL_DIR:-${XDG_BIN_HOME:-$HOME/.local/bin}}
    UV_INSTALL_DIR=$uv_bin UV_NO_MODIFY_PATH=1 sh "$temporary/uv.sh"
    uv_command=$uv_bin/uv
fi

if [ "$action" = uninstall ]; then
    "$uv_command" tool uninstall slurm-atlas
    printf 'Atlas removed. Remote jobs, workspaces, credentials and SSH entries were kept.\n'
    exit 0
fi
printf 'Installing Atlas in an isolated Python %s tool environment...\n' "$python_version"
# Reinstall only this package so updates also work before the version changes.
# No --force: an unrelated atlas executable must never be silently overwritten.
"$uv_command" tool install --managed-python --python "$python_version" --reinstall-package slurm-atlas "$source_spec"
tool_root=$("$uv_command" tool dir)
tool_bin=$("$uv_command" tool dir --bin)
tool_python=$tool_root/slurm-atlas/bin/python
[ -x "$tool_python" ] || fail 'The source did not install the slurm-atlas tool environment.'
if [ "$browser" = yes ]; then
    printf 'Installing Chromium for browser login...\n'
    "$tool_python" -m playwright install --no-shell chromium || fail 'Chromium installation failed. Rerun this installer; on Linux, see the browser-library instructions in docs/guides/installation.md.'
fi
"$tool_bin/atlas" --version
if [ "$update_path" = yes ]; then
    "$uv_command" tool update-shell
fi
printf '\nInstalled command: %s/atlas\n' "$tool_bin"
printf 'Open a new terminal if atlas is not on PATH. No Python environment activation is needed.\n'
printf 'Next: connect to the Atlas network/VPN, configure your DigitalHub profile, and run atlas login.\n'
