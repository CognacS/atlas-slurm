#!/bin/bash
# Install host tooling in separate prefixes; never modify Atlas's runtime env.
# The pinned Miniforge image targets Linux amd64, as does the default CUDA base.
set -euo pipefail

micromamba_version=2.10.0-0
micromamba_sha256=701f39c06f8e6a670a0e186c8479b9e5c0502a2f0cda6cef65d83bdd2875e8bd

# Dockerfile.host supplies /opt/conda from the pinned Miniforge image.
# Fail during the build if its binaries cannot run on the chosen base image.
/opt/conda/bin/conda --version
/opt/conda/bin/mamba --version
/opt/conda/bin/python -c "import ssl, sqlite3, ctypes"

# Expose the manager commands without putting Conda's base Python ahead of the
# image's Python. Interactive shells source conda.sh without activating base.
ln -s /opt/conda/condabin/conda /usr/local/bin/conda
ln -s /opt/conda/bin/mamba /usr/local/bin/mamba

curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 \
    "https://github.com/mamba-org/micromamba-releases/releases/download/${micromamba_version}/micromamba-linux-64" \
    --output /usr/local/bin/micromamba
printf '%s  %s\n' "$micromamba_sha256" /usr/local/bin/micromamba | sha256sum --check
chmod 0755 /usr/local/bin/micromamba

# Tilde expansion happens when each manager reads this configuration as the
# runtime user, whose HOME points into the live workspace. Never write envs or
# caches into the read-only installation prefixes or build-time root home.
mkdir -p /etc/conda
cat > /etc/conda/condarc <<'YAML'
channels:
  - conda-forge
channel_priority: strict
auto_activate_base: false
envs_dirs:
  - ~/.conda/envs
pkgs_dirs:
  - ~/.cache/conda/pkgs
YAML

python3 -m venv /opt/atlas-tools
/opt/atlas-tools/bin/python -m pip install --no-cache-dir uv==0.13.13 poetry==2.5.3 pipx==1.19.4
for tool in uv uvx poetry pipx; do
    ln -s "/opt/atlas-tools/bin/$tool" "/usr/local/bin/$tool"
done
/opt/atlas-tools/bin/python -m pip check
