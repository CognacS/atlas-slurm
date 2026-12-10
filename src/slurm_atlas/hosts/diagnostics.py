"""Read-only connection diagnostics, including before project initialization."""

import slurm_atlas.common.config as config
from slurm_atlas.backend.core import authenticated_username
from slurm_atlas.common.errors import AtlasError


def doctor(core):
    rows = []
    try:
        choices = config.read()
        rows.append(
            {
                "component": "Project selection",
                "status": "Ready",
                "details": choices.get("project", "Not selected"),
            }
        )
    except AtlasError:
        choices = {}
        rows.append(
            {
                "component": "Project selection",
                "status": "Not initialized",
                "details": "Run atlas init PROJECT",
            }
        )
    if core is None:
        rows.append(
            {
                "component": "Core authentication",
                "status": "Not configured",
                "details": "Configure the Atlas SDK endpoint/profile, then run atlas login",
            }
        )
        return rows
    try:
        owner = authenticated_username(core)
        rows.append(
            {
                "component": "Core authentication",
                "status": "Connected",
                "details": owner,
            }
        )
    except Exception as exc:
        rows.append(
            {
                "component": "Core authentication",
                "status": "Unavailable",
                "details": type(exc).__name__
                + "; check network/VPN, SDK profile and atlas login",
            }
        )
        return rows
    if choices.get("project"):
        try:
            objects = core.objects(choices["project"])
            catalogue = objects.get("catalogue.json")
            rows.append(
                {
                    "component": "Artifact storage",
                    "status": "Readable" if catalogue else "Not initialized",
                    "details": "Storage can be reached; no test writes were made",
                }
            )
        except Exception as exc:
            rows.append(
                {
                    "component": "Artifact storage",
                    "status": "Unavailable",
                    "details": type(exc).__name__,
                }
            )
        try:
            from slurm_atlas.hosts.status import status_info
            from types import SimpleNamespace

            status = status_info(SimpleNamespace(name=None), core, choices)
            rows.extend(status.get("components", []))
        except Exception as exc:
            rows.append(
                {
                    "component": "Host",
                    "status": "Not verified",
                    "details": type(exc).__name__ + "; inspect atlas host status",
                }
            )
    return rows
