"""Project storage registration does not create, own or delete the underlying claim."""

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.service import Service
from slurm_atlas.storage.shared import storage_config


def storage_command(args, core, choices):
    if not choices.get("project"):
        raise AtlasError("Select a project with atlas init first")
    catalogue = Service(core, choices).catalogue
    if args.action == "use":
        storage_config(args.claim, "0" * 32)
        catalogue.change(
            lambda state: state.update(
                storage={"claim": args.claim, "lifetime": "project"}
            )
        )
    saved = catalogue.read().get("storage") or {}
    return {
        "project": choices["project"],
        "claim": saved.get("claim"),
        "lifetime": "Independent of hosts and jobs; never deleted by host stop",
        "verification": "Bound/RWX/non-disposable ownership checked by the host before use",
        "provisioning": "Register an existing project-authorized claim; no Kubernetes claim is created",
        "retention": "Storage/PV retention and backup guarantees require operator confirmation",
    }
