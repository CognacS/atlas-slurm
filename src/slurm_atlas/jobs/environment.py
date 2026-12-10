"""Inherit a shared Python environment without exporting the host's credentials.

The job records a workspace-relative prefix and environment kind. Activation is
applied only to the workload subprocess, never the Atlas runner's interpreter.
"""

import os
from pathlib import Path
import re
import shutil
import subprocess

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.storage.catalogue import path_name


def venv_version(prefix):
    with (prefix / "pyvenv.cfg").open() as stream:
        text = stream.read(65536)
    found = re.search(r"(?m)^\s*(?:version|version_info)\s*=\s*(\d+)\.(\d+)", text)
    return ".".join(found.groups()) if found else None


def validate(root, record):
    """Recheck queued jobs against the live tree; aliases may not escape it."""
    relative = path_name(record["path"])
    root = Path(root).resolve()
    prefix = (root / relative).resolve()
    if not prefix.is_relative_to(root) or not prefix.is_dir():
        raise AtlasError(
            "The selected environment is missing or outside this shared workspace"
        )
    for name in ("bin", "pyvenv.cfg", "conda-meta"):
        candidate = prefix / name
        if candidate.exists() and not candidate.resolve().is_relative_to(root):
            raise AtlasError("The environment points outside shared storage")
    if record["kind"] == "venv":
        if (
            not (prefix / "pyvenv.cfg").is_file()
            or not (prefix / "bin/python").is_file()
        ):
            raise AtlasError(
                "The selected virtual environment is incomplete; recreate it in shared storage"
            )
        if not (prefix / "bin").resolve().is_relative_to(root):
            raise AtlasError("The environment bin directory escapes shared storage")
    elif record["kind"] == "conda":
        if not (prefix / "conda-meta").is_dir():
            raise AtlasError(
                "The selected Conda environment is incomplete; recreate it in shared storage"
            )
    else:
        raise AtlasError("Unsupported workload environment kind")
    return prefix


def capture(root, variables=None):
    """Called only for host submissions; never forward a laptop environment."""
    variables = os.environ if variables is None else variables
    selected = variables.get("VIRTUAL_ENV") or variables.get("CONDA_PREFIX")
    if not selected:
        return None
    root, prefix = Path(root).resolve(), Path(selected).resolve()
    if not prefix.is_relative_to(root) or prefix == root:
        raise AtlasError(
            "The active environment must live inside the job's shared workspace. "
            "Create it under HOME, or deactivate it to use the image environment."
        )
    record = {
        "kind": "venv" if variables.get("VIRTUAL_ENV") else "conda",
        "path": prefix.relative_to(root).as_posix(),
    }
    validate(root, record)
    if record["kind"] == "venv":
        version = venv_version(prefix)
        if version:
            record["python_version"] = version
    else:
        # A manager installed in shared storage is also usable by compute jobs.
        # Image-local manager paths and all other shell variables stay local.
        for name in ("CONDA_EXE", "MAMBA_EXE"):
            value = variables.get(name)
            if value:
                manager = Path(value).resolve()
                if manager.is_relative_to(root) and manager.is_file():
                    record["manager"] = manager.relative_to(root).as_posix()
                    break
    return record


def apply(root, record, environment, command):
    """Return a workload-only environment and argv, preserving allocation shims."""
    if not record:
        return environment, command
    prefix = validate(root, record)
    environment = dict(environment)
    if record["kind"] == "venv":
        environment["VIRTUAL_ENV"] = str(prefix)
        environment.pop("PYTHONHOME", None)
        shim = environment["ATLAS_RUNTIME_DIR"]
        paths = [shim, str(prefix / "bin")]
        paths.extend(
            p for p in environment.get("PATH", "").split(os.pathsep) if p not in paths
        )
        environment["PATH"] = os.pathsep.join(paths)
        try:
            check = subprocess.run(
                [
                    str(prefix / "bin/python"),
                    "-I",
                    "-S",
                    "-c",
                    "import sys; print('%d.%d' % sys.version_info[:2])",
                ],
                env=environment,
                capture_output=True,
                text=True,
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise AtlasError(
                "The selected virtual environment cannot run in this image; use a compatible compute image or recreate the environment"
            ) from None
        if check.returncode or (
            record.get("python_version")
            and check.stdout.strip() != record["python_version"]
        ):
            raise AtlasError(
                "The virtual environment's Python is incompatible with this compute image; recreate it with the image's Python"
            )
        return environment, command
    manager = None
    if record.get("manager"):
        candidate = (Path(root).resolve() / path_name(record["manager"])).resolve()
        if (
            not candidate.is_relative_to(Path(root).resolve())
            or not candidate.is_file()
        ):
            raise AtlasError(
                "The shared Conda manager is missing or escapes the workspace"
            )
        manager = str(candidate)
    else:
        for name in ("conda", "micromamba"):
            manager = shutil.which(name, path=environment.get("PATH", ""))
            if manager:
                break
    if not manager:
        raise AtlasError(
            "This compute image has no Conda or micromamba manager to activate the shared environment; include one in the image"
        )
    standalone = Path(manager).name in ("micromamba", "mamba")
    if standalone:
        # Standalone micromamba otherwise expects a separate root installation
        # in HOME. Running an existing prefix needs no additional installation.
        environment["MAMBA_ROOT_PREFIX"] = str(prefix)
    # Vendor activation runs activate.d hooks and environment-specific variables.
    # Re-prepend our step shims afterward so nested srun stays in its allocation.
    workload = [
        "/bin/bash",
        "--noprofile",
        "--norc",
        "-c",
        'export PATH="$ATLAS_RUNTIME_DIR:$PATH"; exec "$@"',
        "atlas-workload",
        *command,
    ]
    # Micromamba attaches streams by default; the Conda-only capture flag would
    # instead be interpreted as its workload executable.
    return environment, [
        manager,
        "run",
        *([] if standalone else ["--no-capture-output"]),
        "--prefix",
        str(prefix),
        *workload,
    ]


def ensure_default(catalogue, workspace, root, home):
    """Seed new workspaces once; preserve all existing user environments."""
    import sys

    saved = catalogue.read()["workspaces"][workspace]
    if (
        saved.get("default_environment")
        or saved.get("environment_policy") != "shared-default"
    ):
        return saved.get("default_environment")
    prefix = (Path(home) / "venvs/default").resolve()
    if not prefix.resolve().is_relative_to(Path(root).resolve()):
        raise AtlasError("The default environment must live in shared storage")
    if not prefix.exists():
        prefix.parent.mkdir(parents=True, exist_ok=True)
        # Use the image interpreter, never the private Atlas SDK environment.
        subprocess.run(
            [sys._base_executable, "-m", "venv", str(prefix)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    record = capture(root, {"VIRTUAL_ENV": str(prefix)})

    def remember(state):
        state["workspaces"][workspace].setdefault("default_environment", record)

    catalogue.change(remember)
    return record


def shell_activation(root, record):
    """Activate only for interactive shells without an explicit user choice."""
    import shlex

    if not record:
        return ""
    prefix = validate(root, record)
    return (
        "case $- in *i*)\n"
        '  if [ -z "${VIRTUAL_ENV-}${CONDA_PREFIX-}" ]; then\n'
        "    . " + shlex.quote(str(prefix / "bin/activate")) + "\n"
        "  fi ;;\nesac\n"
    )
