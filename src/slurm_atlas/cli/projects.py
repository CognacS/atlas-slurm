"""Project selection without resetting an existing workspace selection."""

from pathlib import Path
import sys

from slurm_atlas.common import config
from slurm_atlas.common.errors import AtlasError


def initialize(args, core):
    try:
        previous = config.read()
        location = config.locate()
    except AtlasError:
        previous = None
        location = Path.cwd() / ".atlas/config.json"
    current = previous.get("project") if previous else None
    name = args.name
    names = None
    if not name and sys.stdin.isatty() and not args.json:
        names = sorted({project.metadata.name for project in core.projects()})
        print("Select a project:")
        for number, project in enumerate(names, 1):
            print(
                f"  {number}. {project}" + ("  (current)" if project == current else "")
            )
        print("Enter a number or project name; a new name creates a project.")
        answer = input("Project" + (f" [{current}]" if current else "") + ": ").strip()
        name = answer or current
        if answer not in names and answer.isdigit():
            if not 1 <= int(answer) <= len(names):
                raise AtlasError(
                    "Choose a listed project number or enter a project name"
                )
            name = names[int(answer) - 1]
    elif not name:
        # Automation must never block on a chooser. Existing initialization is
        # safe to reuse; a new directory requires an explicit project argument.
        name = current
    if not name:
        raise AtlasError("Specify a project name for non-interactive init")
    if name == current:
        return {
            "project": current,
            "image": previous.get("image"),
            "workspace": previous.get("workspace", "main"),
            "configuration": str(location),
            "status": "Already initialized",
        }
    if names is None:
        names = [project.metadata.name for project in core.projects()]
    core.project(name, create=name not in names or args.create)
    core.objects(name, create=True)
    config.write({"project": name, "workspace": "main"}, location)
    return {"project": name, "configuration": str(location)}
