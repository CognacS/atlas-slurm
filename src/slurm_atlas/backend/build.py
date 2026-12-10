"""Validated Dockerfile subset and client-side context filtering."""

from pathlib import Path
import re
import zipfile

from slurm_atlas.common.errors import AtlasError

ALLOWED = {
    "FROM",
    "RUN",
    "CMD",
    "LABEL",
    "EXPOSE",
    "ENV",
    "ADD",
    "COPY",
    "ENTRYPOINT",
    "VOLUME",
    "USER",
    "WORKDIR",
    "ARG",
    "HEALTHCHECK",
    "SHELL",
}


def validate(text):
    seen_from = False
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            if re.match(r"#\s*(syntax|escape)\s*=", stripped, re.I):
                raise AtlasError(
                    f"Dockerfile line {number}: parser directives unsupported"
                )
            continue
        parts = re.split(r"\s+", stripped, maxsplit=1)
        instruction, value = parts[0], parts[1] if len(parts) == 2 else ""
        if (
            instruction.upper() not in ALLOWED
            or not value.strip()
            or stripped.endswith("\\")
            or "<<" in value
        ):
            raise AtlasError(
                f"Dockerfile line {number}: unsupported instruction/continuation/heredoc"
            )
        if not seen_from and instruction.upper() not in ("ARG", "FROM"):
            raise AtlasError("Dockerfile must begin with FROM (or ARG)")
        seen_from |= instruction.upper() == "FROM"
    if not seen_from:
        raise AtlasError("Dockerfile requires FROM")
    return text


def package(context, dockerfile, destination):
    import pathspec

    root = Path(context).resolve()
    dockerfile = Path(dockerfile).resolve()
    ignore = Path(str(dockerfile) + ".dockerignore")
    if not ignore.exists():
        ignore = root / ".dockerignore"
    patterns = []
    for line in ignore.read_text().splitlines() if ignore.exists() else []:
        line = line.strip()
        if not line or line.startswith("#") or line == ".":
            continue
        negated = line.startswith("!")
        pattern = line[1:] if negated else line
        pattern = pattern.strip("/")
        # Docker patterns are context-rooted; ** explicitly opts into arbitrary depth.
        patterns.append(
            ("!" if negated else "")
            + ("" if pattern.startswith("**") else "/")
            + pattern
        )
    spec = pathspec.GitIgnoreSpec.from_lines(patterns)
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(root.rglob("*")):
            name = path.relative_to(root).as_posix()
            if name == ".atlas" or name.startswith(".atlas/") or spec.match_file(name):
                continue
            if path.is_symlink():
                raise AtlasError(f"Build-context symlinks are unsupported: {name}")
            if path.is_file():
                archive.write(path, name)
