"""Running-job statistics with Core ownership and measured resource usage."""

import json
import math
import re
from datetime import datetime, timezone

from digitalhub.utils.exceptions import ForbiddenError

from slurm_atlas.jobs.accounting import recorded_gpu_count
from slurm_atlas.monitoring.capacity import DEFAULT_MAX_AGE
from slurm_atlas.backend.core import authenticated_username
from slurm_atlas.common.errors import AtlasError, ProjectStateMissing
from slurm_atlas.jobs.inspection import accessible_runs
from slurm_atlas.jobs.queue import owner_display, state_code
from slurm_atlas.jobs.resources import memory_size
from slurm_atlas.jobs.service import Service


def selected_ids(value):
    ids = list(dict.fromkeys(item.strip() for item in value.split(",")))
    if not ids or any(not item for item in ids):
        raise AtlasError("sstat requires a nonempty -j ID[,ID...] list")
    if any("." in item or "/" in item or "\\" in item for item in ids):
        raise AtlasError(
            "sstat supports parent job IDs; per-step identifiers are deferred"
        )
    return ids


def running_containers(run):
    """Retain only application containers that Core observes running now."""
    result = []
    pods = ((run.get("status") or {}).get("k8s") or {}).get("pods") or []
    for pod in pods:
        metadata = pod.get("metadata") or {}
        status = pod.get("status") or pod
        if status.get("phase") != "Running":
            continue
        for container in status.get("containerStatuses") or pod.get("containers") or []:
            state = container.get("state") or {}
            running = isinstance(state, dict) and "running" in state
            running = running or (
                isinstance(state, str) and state.startswith("running since ")
            )
            if (
                running
                and container.get("name")
                and (metadata.get("name") or pod.get("name"))
            ):
                result.append(
                    {
                        "pod": metadata.get("name") or pod["name"],
                        "container": container["name"],
                        "uid": metadata.get("uid"),
                        "container_id": container.get("containerID"),
                    }
                )
    return result


def identity_row(key, project, job, run, current_user):
    owner = (run.get("metadata") or {}).get("created_by") or job.get("owner")
    if owner != current_user:
        return None  # Display labels never establish the caller's ownership.
    raw_state = (run.get("status") or {}).get("state") or job.get("state") or "UNKNOWN"
    if raw_state == "RUNNING" and job.get("state") == "COMPLETING":
        raw_state = "COMPLETING"
    return {
        "id": key,
        "native_id": run.get("id") or job.get("native_id"),
        "project": project,
        "owner": owner,
        "user": owner_display(owner),
        "name": (job.get("request") or {}).get("name")
        or (run.get("metadata") or {}).get("name"),
        "state": raw_state,
        "native_observed": bool(run),
        "gpus": recorded_gpu_count(job, run),
        "containers": running_containers(run),
    }


def resolve_jobs(args, core, choices, ids, warnings):
    """Read each project's run list/catalogue once; inspect only requested archives."""
    current_user = authenticated_username(core)
    rows = []
    denied = []
    for project in core.projects():
        name = project.metadata.name
        if args.project and args.project != name:
            continue
        denials = []
        runs = list(accessible_runs(core, name, quiet=True, warnings=denials))
        if denials and not runs:
            denied.append(name)
            continue
        warnings.extend(denials)
        managed = {}
        try:
            service = Service(core, {**choices, "project": name})
            from slurm_atlas.jobs.ids import is_prefix

            managed = service.jobs(
                history=any(is_prefix(key) for key in ids), reconcile=False
            )
            for key in ids:
                if key not in managed:
                    item = service.objects.get("jobs/" + key + ".json")
                    if item:
                        managed[key] = json.loads(item[0])
        except ProjectStateMissing:
            pass
        except (AtlasError, ForbiddenError, ValueError, TypeError, KeyError):
            warnings.append(
                f"CLI job metadata unavailable for project {name}; readable native records are used"
            )
        by_native = {
            j["native_id"]: key for key, j in managed.items() if j.get("native_id")
        }
        seen = set()
        for run in runs:
            key = by_native.get(run["id"]) or next(
                (
                    k
                    for k in managed
                    if "/atlas-job-" + k + ":"
                    in (run.get("spec") or {}).get("function", "")
                ),
                run["id"],
            )
            from slurm_atlas.jobs.ids import matches, is_prefix

            if (
                any(is_prefix(reference) for reference in ids)
                and run["id"] not in by_native
            ):
                alias = re.search(
                    r"/atlas-job-([^/:]+):", (run.get("spec") or {}).get("function", "")
                )
                if alias:
                    key = alias[1]
            if not any(matches(reference, key, run["id"]) for reference in ids):
                continue
            seen.add(key)
            row = identity_row(key, name, managed.get(key, {}), run, current_user)
            if row:
                rows.append(row)
        for key, job in managed.items():
            from slurm_atlas.jobs.ids import matches

            if key not in seen and any(
                matches(reference, key, job.get("native_id")) for reference in ids
            ):
                row = identity_row(key, name, job, {}, current_user)
                if row:
                    rows.append(row)
    return rows, denied


def statistics_info(args, core, choices):
    ids = selected_ids(args.jobs)
    warnings = []
    rows, denied = resolve_jobs(args, core, choices, ids, warnings)
    from slurm_atlas.jobs.ids import filter_rows, matches

    rows = filter_rows(ids, rows)
    missing = [
        key
        for key in ids
        if not any(matches(key, row["id"], row.get("native_id")) for row in rows)
    ]
    if not rows:
        raise AtlasError(
            "No owned accessible job matches the requested IDs; use atlas sacct for retained history"
        )
    for key in missing:
        warnings.append("No owned accessible job matches ID " + key)
    active = [
        row
        for row in rows
        if row["native_observed"] and state_code(row["state"]) in ("R", "CG")
    ]
    active_ids = {row["native_id"] for row in active}
    from slurm_atlas.jobs.statistics_metrics import (
        CPU_WINDOW_SECONDS,
        observe_statistics,
    )

    observation = (
        observe_statistics(core, active)
        if active
        else {"jobs": {}, "warnings": [], "observed_at": None}
    )
    warnings.extend(observation["warnings"])
    for row in rows:
        row.update(observation["jobs"].get(row["native_id"], {}))
        if not row["native_observed"] and state_code(row["state"]) in ("R", "CG"):
            row.update(
                availability="unavailable",
                reason="Native run unavailable; live execution state cannot be verified",
            )
            warnings.append(row["id"] + ": " + row["reason"])
        elif row["native_id"] not in active_ids:
            row.update(
                availability="not_running",
                reason="Job is " + row["state"] + "; use atlas sacct for accounting",
            )
            warnings.append(row["id"] + ": " + row["reason"])
        elif "availability" not in row:
            row.update(
                availability="unavailable", reason="Live measurements unavailable"
            )
        row.setdefault("devices", [])
        row.setdefault("field_age_seconds", {})
        row["cpu"] = (
            f"{row['cpu_cores']:.2f}" if row.get("cpu_cores") is not None else None
        )
        row["memory"] = memory_size(row.get("memory_bytes"))
        row["gpu_util"] = (
            f"{row['gpu_util_percent']:.1f}%"
            if row.get("gpu_util_percent") is not None
            else None
        )
        row["gpu_memory"] = memory_size(row.get("gpu_memory_bytes"))
        row["age"] = (
            str(math.ceil(row["sample_age_seconds"])) + "s"
            if row.get("sample_age_seconds") is not None
            else None
        )
        # Keep a stable machine-readable schema even when no metric was returned.
        for field in (
            "cpu_cores",
            "memory_bytes",
            "gpu_util_percent",
            "gpu_memory_bytes",
            "sample_age_seconds",
        ):
            row.setdefault(field, None)
    rows.sort(
        key=lambda row: min(
            (ids.index(key) for key in (row["id"], row["native_id"]) if key in ids),
            default=len(ids),
        )
    )
    return {
        "jobs": rows,
        "warnings": sorted(set(warnings)),
        "denied_projects": denied,
        "scope": "requested jobs owned by the authenticated Core account",
        "observed_at": observation["observed_at"]
        or datetime.now(timezone.utc).isoformat(),
        "measurement_source": "unit monitoring with Core-verified ownership and container identities",
        "cpu_window_seconds": CPU_WINDOW_SECONDS,
        "max_sample_age_seconds": DEFAULT_MAX_AGE,
        "limitations": [
            "Parent allocation/container metrics; isolated step accounting is deferred.",
            "CPU is a two-minute usage rate; memory is working set, not RSS.",
            "GPU-UTIL sums latest device percentages and can exceed 100%.",
        ],
    }
