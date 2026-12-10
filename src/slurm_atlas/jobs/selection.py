"""Observe capacity once when selecting a GPU profile; never book resources locally."""

import sys
from types import SimpleNamespace

from slurm_atlas.monitoring.capacity import partition_info
from slurm_atlas.jobs.resources import resolve


def select(request, core, config):
    profiles = core.profiles()
    gpu_types = dict(config.get("gpu_types", {}))
    availability = {}
    observation = None
    if request.gpus:
        try:
            snapshot = partition_info(
                SimpleNamespace(type=None), core, config, profiles=profiles
            )
        except Exception as exc:
            # Monitoring is optional for scheduling. Do not start a browser or
            # print backend diagnostics, which may contain authentication data.
            print(
                "atlas: Live GPU capacity unavailable ("
                + type(exc).__name__
                + "); using compatible profiles in configured order.",
                file=sys.stderr,
            )
        else:
            observation = snapshot.get("observed_at")
            for row in snapshot["partitions"]:
                for name in row["profiles"]:
                    gpu_types[name] = row["gpu_type"]
                    if row.get("available") is not None:
                        availability[name] = row["available"]
    result = resolve(
        request, profiles, config.get("preferences", []), gpu_types, availability
    )
    if request.gpus:
        result["selection"] = {
            "basis": "observed capacity"
            if availability
            else "configured profile order",
            "observed_at": observation,
            "available": availability.get(result["profile"]),
            "gpu_type": gpu_types.get(result["profile"]),
            "admission_guaranteed": False,
        }
    return result
