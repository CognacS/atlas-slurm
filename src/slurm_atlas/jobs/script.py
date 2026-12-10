"""Validate the supported Slurm subset without rewriting shell programs."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from pathlib import PurePosixPath
import re
import shlex

from slurm_atlas.common.errors import AtlasError


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise AtlasError(message)


@dataclass(frozen=True)
class Request:
    name: str = "job"
    cpus: int = 1
    memory: int = 4 * 1024**3
    gpus: int = 0
    gpu_type: str | None = None
    seconds: int = 0
    output: str | None = None
    error: str | None = None
    nodes: int = 1
    tasks: int = 1

    def to_dict(self):
        return asdict(self)


def quantity(text: str) -> int:
    """Slurm memory units: a bare integer is MiB, suffixes are binary."""
    match = re.fullmatch(r"(\d+)([KMGTPE]?)", str(text), re.I)
    if not match:
        raise AtlasError(f"Invalid memory quantity: {text}")
    n, unit = match.groups()
    return int(n) * 1024 ** ("KMGTPE".index(unit.upper()) + 1 if unit else 2)


def duration(text: str) -> int:
    """Slurm time formats, rounded up to whole minutes as upstream specifies."""
    if not re.fullmatch(r"\d+(?:-\d+)?(?::\d+){0,2}", str(text)):
        raise AtlasError(f"Invalid time limit: {text}")
    days = 0
    clock = text
    if "-" in text:
        day, clock = text.split("-")
        days = int(day)
    parts = [int(x) for x in clock.split(":")]
    if "-" in text:
        hours, minutes, seconds = (parts + [0, 0])[:3]
    elif len(parts) == 1:
        hours, minutes, seconds = 0, parts[0], 0
    elif len(parts) == 2:
        hours, minutes, seconds = 0, parts[0], parts[1]
    else:
        hours, minutes, seconds = parts
    if seconds >= 60 or (len(parts) == 3 and minutes >= 60) or (days and hours >= 24):
        raise AtlasError(f"Invalid time fields: {text}")
    total = days * 86400 + hours * 3600 + minutes * 60 + seconds
    return ((total + 59) // 60) * 60


def option_parser():
    p = Parser(add_help=False, allow_abbrev=False, argument_default=argparse.SUPPRESS)
    p.add_argument("-J", "--job-name", dest="name")
    p.add_argument("-c", "--cpus-per-task", type=int, dest="cpus")
    p.add_argument("--mem", type=quantity, dest="memory")
    p.add_argument("--gres")
    p.add_argument("--gpus")
    p.add_argument("-t", "--time", type=duration, dest="seconds")
    p.add_argument("-o", "--output")
    p.add_argument("-e", "--error")
    p.add_argument("-N", "--nodes", type=int)
    p.add_argument("-n", "--ntasks", type=int, dest="tasks")
    return p


def directives(script: str) -> list[str]:
    if "\r" in script:
        raise AtlasError("Use Unix line endings in Slurm scripts")
    if not script.startswith("#!"):
        raise AtlasError(
            "Batch scripts require an interpreter shebang, for example #!/bin/bash"
        )
    result = []
    for number, line in enumerate(script.splitlines()[1:], 2):
        line = line.lstrip()
        if line.startswith("#SBATCH"):
            if len(line) > 7 and not line[7].isspace():
                continue
            try:
                result.extend(shlex.split(line[7:], comments=True))
            except ValueError as exc:
                raise AtlasError(
                    f"Invalid #SBATCH directive on line {number}: {exc}"
                ) from exc
        elif line.strip() and not line.lstrip().startswith("#"):
            break  # Slurm stops directive processing at the first shell command.
    return result


def parse_request(script: str | None, overrides=(), name="job") -> Request:
    p = option_parser()
    data = {"name": name}
    if script is not None:
        data.update(vars(p.parse_args(directives(script))))
    data.update(vars(p.parse_args(list(overrides))))
    gres = data.pop("gres", None)
    gpus = data.pop("gpus", None)
    if gres is not None and gpus is not None:
        raise AtlasError("Use either --gres or --gpus, not both")
    value = gres if gres is not None else gpus
    if value is not None:
        pattern = (
            r"gpu(?::([A-Za-z0-9_-]+))?:(\d+)"
            if gres is not None
            else r"(?:([A-Za-z0-9_-]+):)?(\d+)"
        )
        match = re.fullmatch(pattern, value)
        if not match:
            raise AtlasError(
                "GPU syntax: --gres=gpu[:TYPE]:COUNT or --gpus=[TYPE:]COUNT"
            )
        data["gpu_type"], count = match.groups()
        data["gpus"] = int(count)
    request = Request(**data)
    if request.cpus < 1 or request.memory < 1 or request.gpus < 0:
        raise AtlasError(
            "CPU and memory must be positive; GPU count must not be negative"
        )
    if request.nodes != 1 or request.tasks != 1:
        raise AtlasError("This version supports exactly one node and one task")
    return request


def output_path(pattern: str, job_id: str, root="/workspace") -> str:
    """Expand only %j/%%, and return a contained workspace-relative path."""
    if re.search(r"%(?![%j])", pattern) or pattern.endswith("%"):
        raise AtlasError("Only %j and %% are supported in output filenames")
    # A single pass means %%j remains literal %j.
    expanded = re.sub(r"%([%j])", lambda m: "%" if m[1] == "%" else job_id, pattern)
    path = PurePosixPath(expanded)
    if path.is_absolute():
        try:
            path = path.relative_to(PurePosixPath(root))
        except ValueError as exc:
            raise AtlasError("Output must be inside the workspace") from exc
    if ".." in path.parts or not path.parts or str(path) == ".":
        raise AtlasError("Invalid output path")
    return str(path)


def destinations(request, job_id, root, batch, cwd="."):
    """Keep relative output paths relative to execution cwd within the workspace."""

    def resolve(pattern):
        path = output_path(pattern, job_id, root)
        if cwd != "." and not PurePosixPath(pattern).is_absolute():
            path = str(PurePosixPath(cwd) / path)
        return path

    if batch:
        out = resolve(request.get("output") or "slurm-%j.out")
        return {
            "stdout": out,
            "stderr": resolve(request["error"]) if request.get("error") else out,
        }
    return {
        stream: resolve(request[option])
        for stream, option in [("stdout", "output"), ("stderr", "error")]
        if request.get(option)
    }
