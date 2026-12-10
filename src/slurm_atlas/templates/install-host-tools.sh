#!/bin/bash
# Install host tooling in separate prefixes; never modify Atlas's runtime env.
# Linux amd64 is checked by Dockerfile.host before this script runs.
set -euo pipefail

miniforge_version=26.9.4-2
miniforge_sha256=bbaf16b3897da24c4be50315934ba74848f617b4495982841d6a0a60e0edbbdf
micromamba_version=2.10.0-0
micromamba_sha256=701f39c06f8e6a670a0e186c8479b9e5c0502a2f0cda6cef65d83bdd2875e8bd

curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 \
    "https://github.com/conda-forge/miniforge/releases/download/${miniforge_version}/Miniforge3-${miniforge_version}-Linux-x86_64.sh" \
    --output /tmp/miniforge.sh
printf '%s  %s\n' "$miniforge_sha256" /tmp/miniforge.sh | sha256sum --check
bash /tmp/miniforge.sh -b -p /opt/conda
rm /tmp/miniforge.sh
/opt/conda/bin/conda clean --all --yes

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
