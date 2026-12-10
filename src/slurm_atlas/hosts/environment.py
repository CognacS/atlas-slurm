"""Prepare a usable login environment without uploading the user's checkout."""

import hashlib
from importlib import metadata
from importlib.resources import files
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.service import Service

DEFAULT_IMAGE = "atlas-default"
DEFAULT_SIZE = 100 * 1024**3  # User-changeable storage request, not a cluster limit.


def inputs(base=None):
    package = Path(__file__).parents[1]
    template = (files("slurm_atlas") / "templates/Dockerfile.host").read_text()
    if base is None:
        base_template = (
            files("slurm_atlas") / "templates/Dockerfile.host-base"
        ).read_text()
        base_lines = base_template.splitlines()
        base = next(
            line.split(None, 1)[1] for line in base_lines if line.startswith("FROM ")
        )
        # Fold the base's Python bootstrap into the one host Dockerfile so Core
        # needs only one ordinary Docker build and one immutable output image.
        template = template.replace(
            "FROM ATLAS_BASE_IMAGE",
            "FROM ATLAS_BASE_IMAGE\n"
            + "\n".join(line for line in base_lines if line.startswith("RUN ")),
            1,
        )
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./:@_-]+", base):
        raise AtlasError("Invalid environment image reference")
    dockerfile = template.replace("ATLAS_BASE_IMAGE", base)
    requirements = metadata.requires("slurm-atlas") or []
    if not any(
        requirement.lower().startswith("websockets") for requirement in requirements
    ):
        raise AtlasError(
            "Installed CLI package metadata is stale; reinstall this package in its environment before preparing a host"
        )
    project = (
        "\n".join(
            [
                "[build-system]",
                'requires = ["setuptools>=68"]',
                'build-backend = "setuptools.build_meta"',
                "[project]",
                'name = "slurm-atlas"',
                "version = " + json.dumps(metadata.version("slurm-atlas")),
                'requires-python = ">=3.10,<3.15"',
                "dependencies = " + json.dumps(requirements),
                "[project.scripts]",
                'atlas = "slurm_atlas.cli.app:main"',
                "[tool.setuptools.packages.find]",
                'where = ["src"]',
                "[tool.setuptools.package-data]",
                'slurm_atlas = ["templates/*", "templates/.dockerignore"]',
            ]
        )
        + "\n"
    )
    image_requirements = sorted(
        requirement for requirement in requirements if "extra ==" not in requirement
    )
    digest = hashlib.sha256((dockerfile + json.dumps(image_requirements)).encode())
    # OS/tooling/dependency changes invalidate the image; ordinary Python source
    # updates are installed through the versioned private control package.
    tools = package / "templates/install-host-tools.sh"
    digest.update(tools.read_bytes())
    return dockerfile, project, digest.hexdigest()


def prepare(core, choices, dockerfile=None, context="."):
    """Return logical compute image and its cached host-capable environment."""
    service = Service(core, choices)
    if dockerfile:
        name = choices.get("image") or "environment"
        print("Building the selected environment...", file=sys.stderr, flush=True)
        service.build(context, dockerfile, name)
        choices["image"] = name
        choices.pop("revision", None)
    state = service.catalogue.read()
    selected = choices.get("image")
    if selected and selected != DEFAULT_IMAGE and selected not in state["images"]:
        raise AtlasError("Selected image does not exist in this project")
    base = None
    compute_revision = None
    if selected and selected in state["images"]:
        image = state["images"][selected]
        revision = choices.get("revision") or image["current"]
        entry = image["revisions"][revision]
        if choices.get("revision") and entry.get("host_fingerprint"):
            # This exact revision is already a host-capable environment. A newer
            # stock recipe must not override an explicit/recovered image pin.
            return selected, revision
        # A custom rebuild can keep the default logical name and its workspace.
        # Do not silently replace such a user image with the stock recipe.
        if selected != DEFAULT_IMAGE or not entry.get("host_fingerprint"):
            base = entry["image"]
            compute_revision = revision
    text, project, fingerprint = inputs(base)
    name = DEFAULT_IMAGE if base is None else "atlas-host-" + fingerprint[:12]
    image = state["images"].get(name)
    host_revision = image.get("current") if image else None
    cached = (image or {}).get("revisions", {}).get(host_revision, {})
    if cached.get("host_fingerprint") != fingerprint:
        print(
            "Preparing the host environment (cached after first use)...",
            file=sys.stderr,
            flush=True,
        )
        with tempfile.TemporaryDirectory(prefix="atlas-environment-") as temporary:
            root = Path(temporary)
            (root / "Dockerfile").write_text(text)
            (root / "pyproject.toml").write_text(project)
            (root / "LICENSE").write_text(
                (files("slurm_atlas") / "templates/LICENSE").read_text()
            )
            shutil.copytree(
                Path(__file__).parents[1],
                root / "src/slurm_atlas",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            host_revision, _ = service.build(root, root / "Dockerfile", name)
        service.catalogue.change(
            lambda s: s["images"][name]["revisions"][host_revision].update(
                host_fingerprint=fingerprint
            )
        )
    choices["image"] = selected or DEFAULT_IMAGE
    choices["revision"] = compute_revision or host_revision
    return name, host_revision
