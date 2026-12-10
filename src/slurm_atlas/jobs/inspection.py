"""Account-wide job inspection and honest configured-resource/usage views."""

import sys

from digitalhub.utils.exceptions import ForbiddenError

from slurm_atlas.common.errors import AtlasError


def accessible_runs(core, project, cache=None, quiet=False, warnings=None):
    """A visible project may still deny permission to enumerate its runs.

    Skip that project explicitly, retaining readable results from other projects.
    Authentication and network failures still propagate rather than masquerading
    as an empty queue.
    """
    received = False
    try:
        for run in core.runs(project):
            if cache and not received:
                cache.forget(project)
            received = True
            yield run
        if cache:
            cache.forget(project)
    except ForbiddenError:
        if cache and not received:
            cache.remember(project)
        if warnings is not None:
            warnings.append(
                f"Run history incomplete for project {project}: permission denied"
            )
        if not quiet:
            print(
                f"atlas: skipping project {project}: run-list permission denied",
                file=sys.stderr,
            )


def inspect_jobs(a, core, choices):
    if a.command == "squeue":
        from slurm_atlas.jobs.queue import queue_info

        return queue_info(a, core, choices)
    if a.command == "sacct":
        from slurm_atlas.jobs.accounting import accounting_info

        return accounting_info(a, core, choices)
    if a.command == "sstat":
        from slurm_atlas.jobs.statistics import statistics_info

        return statistics_info(a, core, choices)
    raise AtlasError("Unsupported job inspection command")


def resource_info(a, core, choices):
    if getattr(a, "capabilities", False) or a.type == "cpu":
        return profile_info(a, core, choices)
    from slurm_atlas.monitoring.capacity import partition_info

    return partition_info(a, core, choices)


def profile_info(a, core, choices):
    capabilities = []
    types = choices.get("gpu_types", {})
    for profile in core.profiles():
        limits = profile.get("resources", {}).get("limits", {})
        count = int(limits.get("nvidia.com/gpu") or 0)
        model = types.get(profile["id"])
        if a.type and not (
            (a.type == "gpu" and count)
            or (a.type == "cpu" and not count)
            or (model and model.lower() == a.type.lower())
        ):
            continue
        row = {
            "gpu_type": model or ("unverified" if count else "none"),
            "gpu_count": count,
            "cpu_limit": limits.get("cpu"),
            "memory_limit": limits.get("memory"),
            "free_gpus": None,
        }
        if row not in capabilities:
            capabilities.append(row)
    try:
        metrics = core.get("/api/v1/resource_metrics")
        usage = metrics.get("metrics", [])
    except Exception:
        usage = None
    return {
        "capabilities": capabilities,
        "observed_usage": usage,
        "usage_scope": "instance",
        "free_capacity": "unknown; observed utilization is not schedulable inventory",
    }


def job_action(a, core, choices):
    if a.command == "scontrol":
        from slurm_atlas.jobs.details import show_job

        return show_job(a, core, choices)
    from slurm_atlas.jobs.cancellation import cancel_jobs

    return cancel_jobs(a, core, choices)
