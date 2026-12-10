"""Read-only, explicitly projected job details; raw backend payloads stay private."""

from datetime import datetime, timezone
import json
import re
import time

from digitalhub.utils.exceptions import ForbiddenError

from slurm_atlas.jobs.accounting import accounting_row, FULL_STATES
from slurm_atlas.common.errors import AtlasError, ProjectStateMissing
from slurm_atlas.jobs.inspection import accessible_runs
from slurm_atlas.jobs.queue import core_row, duration, profile_map, state_code, sanitize
from slurm_atlas.jobs.resources import memory_size, numeric_quantity
from slurm_atlas.jobs.service import Service
from slurm_atlas.jobs.ids import is_prefix, matches as id_matches, select, validate

RESOURCE_KEYS = {"cpu": "cpu", "memory": "memory", "gpu": "nvidia.com/gpu"}


def native_resources(run, kind):
    spec = (((run.get("status") or {}).get("k8s") or {}).get("job") or {}).get(
        "spec"
    ) or {}
    containers = ((spec.get("template") or {}).get("spec") or {}).get(
        "containers"
    ) or []
    result = {}
    for name, resource in RESOURCE_KEYS.items():
        values = []
        for container in containers:
            resources = container.get("resources") or {}
            declared = resources.get(kind) or {}
            value = declared.get(resource)
            if kind == "requests" and value is None:
                value = (resources.get("limits") or {}).get(resource, 0)
            number = numeric_quantity(value)
            if name == "gpu" and number is not None and not number.is_integer():
                number = None
            values.append(number)
        result[name] = (
            numeric_quantity(str(sum(values)))
            if values and all(v is not None for v in values)
            else None
        )
    return result


def metadata_text(value):
    """Only expected text metadata enters the managed-job projection."""
    return value if isinstance(value, str) else None


def core_details(key, project, job, run, state, profiles, now):
    row = accounting_row(
        key, project, job, run, profiles, profile_map(list(profiles.values())), now
    )
    base = core_row(key, project, job, run, profiles, now)
    applied = native_resources(run, "requests")
    limits = native_resources(run, "limits")
    request = job.get("request") or {}
    requested = {
        name: numeric_quantity(request.get(field))
        for name, field in (("cpu", "cpus"), ("memory", "memory"), ("gpu", "gpus"))
    }
    effective = {
        name: requested[name] if requested[name] is not None else applied[name]
        for name in RESOURCE_KEYS
    }
    if effective["gpu"] is None:
        effective["gpu"] = row["gpus"]
    row.update(
        resource_requests=effective,
        applied_requests=applied,
        resource_limits=limits,
        nodes=base["nodes"],
        nodelist=base["nodelist_reason"]
        if base["nodelist_reason"] and not base["nodelist_reason"].startswith("(")
        else None,
        reason=base["nodelist_reason"][1:-1]
        if base["nodelist_reason"] and base["nodelist_reason"].startswith("(")
        else None,
        visibility="core+history" if run and job else "core" if run else "history",
        native_observed=bool(run),
        project_label=sanitize(project),
        managed=bool(job),
    )
    if not run and state_code(row["state"]) in ("R", "CG"):
        row.update(
            recorded_state=row["state"],
            state="UNKNOWN",
            elapsed=None,
            elapsed_seconds=None,
        )
    if job:
        workspace = (state.get("workspaces") or {}).get(job.get("workspace")) or {}
        outputs = job.get("output_paths") or {}
        foreground = job.get("foreground_paths") or {}
        row.update(
            image=metadata_text(job.get("image")),
            image_ref=metadata_text(job.get("image_ref")),
            revision=metadata_text(job.get("revision")),
            workspace_id=metadata_text(job.get("workspace")),
            workspace=metadata_text(workspace.get("name") or job.get("workspace_name")),
            workspace_status="present"
            if workspace
            else "missing"
            if state
            else "unavailable",
            workdir=metadata_text(job.get("root")),
            stdout="client"
            if "stdout" in foreground
            else metadata_text(outputs.get("stdout")),
            stderr="client"
            if "stderr" in foreground
            else metadata_text(outputs.get("stderr")),
            saved_stdout=metadata_text(foreground.get("stdout")),
            saved_stderr=metadata_text(foreground.get("stderr")),
        )
    return row


def lookup_core(args, core, choices, profiles, warnings):
    """Directly reuse retained-history reads, with no reconciliation or logs."""
    projects = sorted(
        core.projects(), key=lambda p: p.metadata.name != choices.get("project")
    )
    denied = []
    candidates = []
    for project in projects:
        name = project.metadata.name
        if args.project and name != args.project:
            continue
        denials = []
        runs = list(accessible_runs(core, name, quiet=True, warnings=denials))
        if denials and not runs:
            denied.append(name)
            continue
        warnings.extend(denials)
        state, managed = {}, {}
        try:
            service = Service(core, {**choices, "project": name})
            state = service.catalogue.read()
            managed = service.jobs(history=True, reconcile=False)
        except ProjectStateMissing:
            pass
        except (AtlasError, ForbiddenError, ValueError, TypeError, KeyError):
            warnings.append(
                f"CLI history unavailable for project {name}; readable Core records are used"
            )
        by_native = {
            j["native_id"]: key for key, j in managed.items() if j.get("native_id")
        }
        seen = set()
        for run in runs:
            key = by_native.get(run["id"]) or next(
                (
                    key
                    for key in managed
                    if "/atlas-job-" + key + ":"
                    in (run.get("spec") or {}).get("function", "")
                ),
                run["id"],
            )
            if args.id != run["id"] and "/atlas-job-" + args.id + ":" in (
                run.get("spec") or {}
            ).get("function", ""):
                # Core can recover the alias even if history is unavailable.
                key = args.id
            if is_prefix(args.id) and run["id"] not in by_native:
                alias = re.search(
                    r"/atlas-job-([^/:]+):", (run.get("spec") or {}).get("function", "")
                )
                if alias:
                    key = alias[1]
            seen.add(key)
            if id_matches(args.id, key, run["id"]):
                row = core_details(
                    key, name, managed.get(key, {}), run, state, profiles, time.time()
                )
                if not is_prefix(args.id):
                    return row, denied
                candidates.append(row)
        for key, job in managed.items():
            if key not in seen and id_matches(args.id, key, job.get("native_id")):
                row = core_details(key, name, job, {}, state, profiles, time.time())
                if not is_prefix(args.id):
                    return row, denied
                candidates.append(row)
    return select(args.id, candidates), denied


def merge_monitoring(row, metric):
    """Fill gaps by exact native run ID; Core lifecycle and identity still win."""
    if metric is None:
        return row
    mapped = {
        "owner_label": metric.get("owner_label"),
        "user": metric.get("user"),
        "project": metric.get("project"),
        "project_label": metric.get("project_label"),
        "partition": metric.get("partition"),
        "profile": metric.get("profile"),
        "nodes": metric.get("nodes"),
        "nodelist": metric.get("nodelist_reason"),
        "gpus": metric.get("gpus"),
    }
    for key, value in mapped.items():
        if row.get(key) is None:
            row[key] = value
    for field in ("resource_requests", "resource_limits"):
        for key, value in (metric.get(field) or {}).items():
            if row[field].get(key) is None:
                row[field][key] = value
    if row["resource_requests"].get("gpu") is None:
        row["resource_requests"]["gpu"] = metric.get("gpus")
    row["sources"] = list(dict.fromkeys(row["sources"] + ["monitoring"]))
    if row["visibility"] != "monitoring-only":
        row["visibility"] = "+".join(row["sources"])
    if not row.get("native_observed"):
        row["state"] = FULL_STATES.get(metric["state"], metric["state"])
    row["monitoring"] = {
        key: metric.get(key)
        for key in (
            "native_id",
            "project_label",
            "owner_label",
            "pod_phase",
            "profile",
            "partition",
            "nodes",
            "nodelist_reason",
            "resource_requests",
            "resource_limits",
        )
    }
    return row


def show_job(args, core, choices):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.id):
        raise AtlasError("Pass one CLI or native Atlas job ID")
    validate(args.id)
    profiles = {p["id"]: p for p in core.profiles()}
    warnings = []
    row, denied = lookup_core(args, core, choices, profiles, warnings)
    active = row is None or state_code(row["state"]) in ("R", "PD", "CG", "UNK")
    incomplete = (
        row is None
        or not row.get("nodelist")
        or any(v is None for v in row["resource_requests"].values())
        or any(row["resource_limits"].get(key) is None for key in ("cpu", "memory"))
        or (row["resource_requests"].get("gpu") and not row.get("partition"))
    )
    if (active and incomplete) or is_prefix(args.id):
        from slurm_atlas.jobs.queue_monitoring import observe_queue

        observed = observe_queue(core, list(profiles.values()), details=True)
        warnings.extend(observed["warnings"])
        if is_prefix(args.id):
            union = [row] if row else []
            for metric in observed["jobs"]:
                if args.project and metric.get("project_label") != sanitize(
                    args.project
                ):
                    continue
                if row and metric["native_id"] == row.get("native_id"):
                    continue
                if id_matches(args.id, metric["id"], metric.get("native_id")):
                    union.append(metric)
            select(args.id, union)  # Reject a Core/monitoring-only prefix collision.
        native_id = row["native_id"] if row else args.id
        candidates = [
            m
            for m in observed["jobs"]
            if (
                m["native_id"] == native_id
                or (row is None and id_matches(args.id, m["id"], m["native_id"]))
            )
            and (not args.project or m.get("project_label") == sanitize(args.project))
        ]
        if len(candidates) == 1:
            metric = candidates[0]
            if row is None:
                row = {
                    "id": metric["id"],
                    "native_id": metric["native_id"],
                    "name": None,
                    "project": None,
                    "owner": None,
                    "state": FULL_STATES.get(metric["state"], metric["state"]),
                    "sources": [],
                    "resource_requests": {},
                    "resource_limits": {},
                    "visibility": "monitoring-only",
                    "managed": False,
                    "native_observed": False,
                }
            row = merge_monitoring(row, metric)
            row["monitoring_sample_age_seconds"] = observed.get("sample_age_seconds")
    if row is None:
        raise AtlasError(
            "No accessible job matches this ID; monitoring-only jobs require the native ID shown by squeue"
        )
    if row.get("recorded_state") and "monitoring" not in row["sources"]:
        warnings.append(
            "No current Core run is available; retained execution state is unverified"
        )
    return {
        "job": row,
        "warnings": sorted(set(warnings)),
        "denied_projects": denied,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "scope": "readable Core/history records plus authorized unit monitoring",
    }


COMMON_LINES = (
    (("id", "JobId"), ("native_id", "NativeId"), ("name", "JobName")),
    (("user", "UserId"), ("project", "Project"), ("partition", "Partition")),
    (("state", "JobState"), ("reason", "Reason")),
    (
        ("submit_time", "SubmitTime"),
        ("start_time", "StartTime"),
        ("end_time", "EndTime"),
    ),
    (
        ("elapsed", "RunTime"),
        ("time_limit", "TimeLimit"),
        ("native_time_limit", "NativeTimeLimit"),
    ),
    (("nodes", "NumNodes"), ("cpu_request", "NumCPUs"), ("gpu_request", "GPUs")),
    (
        ("memory_request", "ReqMem"),
        ("cpu_limit", "CPULimit"),
        ("memory_limit", "MemLimit"),
    ),
    (("nodelist", "NodeList"), ("visibility", "Visibility")),
)
MANAGED_LINES = (
    (("image", "Image"), ("image_ref", "ImageRef"), ("revision", "ImageRevision")),
    (
        ("workspace", "Workspace"),
        ("workspace_id", "WorkspaceId"),
        ("workspace_status", "WorkspaceStatus"),
        ("workdir", "WorkDir"),
    ),
    (("stdout", "StdOut"), ("stderr", "StdErr")),
    (("saved_stdout", "SavedStdOut"), ("saved_stderr", "SavedStdErr")),
    (
        ("exitcode", "ExitCode"),
        ("script_exitcode", "ScriptExitCode"),
        ("persistence", "Persistence"),
    ),
)


def atom(value):
    if value is None:
        return "N/A"
    if isinstance(value, float):
        return format(value, ".12g")
    value = str(value)
    return (
        json.dumps(value, ensure_ascii=True)
        if any(c.isspace() or not c.isprintable() or c in '=\\"' for c in value)
        else value
    )


def calendar_time(value):
    try:
        return (
            datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds")
            if value is not None
            else None
        )
    except (ValueError, OverflowError, TypeError):
        return None


def render_job(result):
    row = dict(result["job"])
    for source, field in (
        ("created", "submit_time"),
        ("started", "start_time"),
        ("finished", "end_time"),
    ):
        row[field] = calendar_time(row.get(source))
    row["native_time_limit"] = duration(row.get("native_limit_seconds"))
    for kind in ("request", "limit"):
        values = (
            row.get("resource_requests" if kind == "request" else "resource_limits")
            or {}
        )
        row["cpu_" + kind] = values.get("cpu")
        row["memory_" + kind] = memory_size(values.get("memory"))
    row["gpu_request"] = (row.get("resource_requests") or {}).get("gpu")
    lines = (
        COMMON_LINES + MANAGED_LINES
        if row.get("managed")
        else COMMON_LINES + ((("exitcode", "ExitCode"),),)
    )
    for index, fields in enumerate(lines):
        print(
            ("" if index == 0 else "   ")
            + " ".join(label + "=" + atom(row.get(key)) for key, label in fields)
        )
