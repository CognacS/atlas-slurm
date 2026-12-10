"""Slurm-style queue projection from readable Core records and unit monitoring.

Core remains authoritative for job identity and lifecycle. Monitoring supplements
visibility, never permissions. All filtering happens after merging observations.
"""

from datetime import datetime, timezone
import time

from digitalhub.utils.exceptions import ForbiddenError

from slurm_atlas.monitoring.capacity import count, profiles_by_partition
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.inspection import accessible_runs
from slurm_atlas.jobs.service import Service, TERMINAL
from slurm_atlas.common.user_names import sanitize, owner_display


STATES = {
    "PENDING": "PD",
    "CREATED": "PD",
    "READY": "PD",
    "SUBMITTING": "PD",
    "SUBMITTED": "PD",
    "RUNNING": "R",
    "COMPLETING": "CG",
    "COMPLETED": "CD",
    "ERROR": "F",
    "FAILED": "F",
    "STOPPED": "CA",
    "CANCELLED": "CA",
    "TIMEOUT": "TO",
    "UNKNOWN": "UNK",
    # These are CLI lifecycle states, not proof of a scheduler transition.
    "CANCEL_REQUESTED": "CANCEL_REQUESTED",
    "BUILT": "BUILT",
    "STOP": "STOP",
    "RESUME": "RESUME",
    "DELETING": "DELETING",
    "DELETED": "CA",
    "WORKSPACE_CONFLICT": "F",
    "STARTUP_ERROR": "F",
}


def state_code(value):
    value = str(value).upper()
    return STATES.get(value, value)


def state_filter(value):
    if not value:
        return set()
    result = set()
    for item in value.split(","):
        item = item.strip().upper()
        if item not in STATES and item not in STATES.values():
            raise AtlasError("Unknown job state: " + item)
        result.add(state_code(item))
    return result


def duration(seconds):
    if seconds is None:
        return None
    days, seconds = divmod(max(0, int(seconds)), 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    clock = f"{hours:02}:{minutes:02}:{seconds:02}"
    return f"{days}-{clock}" if days else clock


def timestamp(value):
    try:
        if isinstance(value, (int, float)):
            return float(value)
        return (
            datetime.fromisoformat(value.replace("Z", "+00:00"))
            .astimezone(timezone.utc)
            .timestamp()
            if value
            else None
        )
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None


def profile_map(profiles):
    result = {}
    for (policy, flavor), ids in profiles_by_partition(profiles).items():
        for profile in ids:
            result[profile] = policy + "-" + flavor
    return result


def core_row(key, project, job, run, profiles, now, partitions=None):
    """Use explicit runner/Kubernetes times; creation is not execution start."""
    status = run.get("status") or {}
    spec = run.get("spec") or {}
    metadata = run.get("metadata") or {}
    request = job.get("request") or {}
    k8s = status.get("k8s") or {}
    kjob = k8s.get("job") or {}
    pods = k8s.get("pods") or []
    native = job.get("native_id") or run.get("id")
    native_state = status.get("state")
    # Native admission/lifecycle wins over a stale SUBMITTED catalogue entry.
    raw_state = native_state or job.get("state") or "UNKNOWN"
    if job.get("state") in TERMINAL and native_state not in TERMINAL:
        raw_state = job["state"]
    elif job.get("state") == "CANCEL_REQUESTED" and native_state not in TERMINAL:
        raw_state = "CANCEL_REQUESTED"
    profile = job.get("profile") or spec.get("profile")
    limits = (kjob.get("spec") or {}).get("activeDeadlineSeconds")
    native_limit = job.get("native_limit") or limits
    requested_limit = request.get("seconds") or None
    limit = requested_limit or native_limit
    # Core exposes both raw Kubernetes snapshots and compact pod summaries.
    summary_starts = [
        timestamp(c.get("state", "").removeprefix("running since "))
        for pod in pods
        for c in pod.get("containers", [])
        if isinstance(c.get("state"), str) and c["state"].startswith("running since ")
    ]
    starts = summary_starts + [
        timestamp(c.get("state", {}).get("running", {}).get("startedAt"))
        for pod in pods
        for c in (pod.get("status") or {}).get("containerStatuses", [])
    ]
    starts = [value for value in starts if value is not None]
    started = timestamp(job.get("started")) or (min(starts) if starts else None)
    state = state_code(raw_state)
    # Neither run creation nor Kubernetes Job startTime proves execution began.
    elapsed = max(0, now - started) if started is not None and state == "R" else None
    if state == "PD":
        elapsed = 0
    nodes = sorted({p.get("spec", {}).get("nodeName") for p in pods} - {None, ""})
    reasons = sorted(
        {
            condition.get("reason")
            for pod in pods
            for condition in (
                pod.get("conditions") or (pod.get("status") or {}).get("conditions", [])
            )
            if condition.get("type") == "PodScheduled"
            and condition.get("status") == "False"
        }
        - {None, ""}
    )
    gpu = request.get("gpus")
    if gpu is None and profile in profiles:
        resources = profiles[profile].get("resources") or {}
        gpu = count(
            (resources.get("limits") or {}).get(
                "nvidia.com/gpu",
                (resources.get("requests") or {}).get("nvidia.com/gpu", 0),
            )
        )
    owner = metadata.get("created_by")
    return {
        "id": key,
        "native_id": native,
        "project": project,
        "project_label": sanitize(project),
        "name": request.get("name") or metadata.get("name") or None,
        "owner": owner,
        "owner_label": sanitize(owner) if owner else None,
        "user": owner_display(owner),
        "state": state,
        "core_state": raw_state,
        "profile": profile,
        "partition": (
            partitions
            if partitions is not None
            else profile_map(list(profiles.values()))
        ).get(profile),
        "gpus": gpu,
        "requested_gpus": gpu,
        "elapsed_seconds": elapsed,
        "time": duration(elapsed),
        "time_limit": duration(limit),
        "requested_limit_seconds": requested_limit,
        "native_limit_seconds": native_limit,
        "time_limit_source": "CLI"
        if requested_limit
        else "native"
        if native_limit
        else None,
        "nodes": len(nodes) or (1 if request else None),
        "nodelist_reason": ",".join(nodes)
        or ("(" + ",".join(reasons) + ")" if reasons else None),
        "script_exit": job.get("script_exit"),
        "persistence": job.get("persistence"),
        "sources": ["core"],
        "synthetic": False,
    }


def core_rows(args, core, choices, profiles, now):
    projects = core.projects()  # Authenticate before deriving cache identity.
    cache = core.permission_cache()
    rows = []
    partitions = profile_map(list(profiles.values()))
    for project in projects:
        name = project.metadata.name
        if args.project and name != args.project:
            continue
        if cache and not args.refresh_access and cache.contains(name):
            continue
        try:
            # Queue inspection is read-only. Avoid reconciliation's per-job
            # refresh/log reads; the project run list supplies current states.
            snapshot = Service(core, {**choices, "project": name}).catalogue.read()
            managed = snapshot["jobs"]
            from slurm_atlas.hosts.infrastructure import records

            infrastructure = records(snapshot)
        except (AtlasError, ForbiddenError):
            managed, infrastructure = {}, {}
        native_to_managed = {
            j["native_id"]: key for key, j in managed.items() if j.get("native_id")
        }
        seen = set()
        for run in accessible_runs(core, name, cache, quiet=True):
            key = native_to_managed.get(run["id"]) or next(
                (
                    k
                    for k in managed
                    if "/atlas-job-" + k + ":"
                    in (run.get("spec") or {}).get("function", "")
                ),
                run["id"],
            )
            seen.add(key)
            row = core_row(
                key, name, managed.get(key, {}), run, profiles, now, partitions
            )
            if run["id"] in infrastructure or key in infrastructure:
                row["_infrastructure"] = True
            rows.append(row)
        # Submission intents are visible even before Core acknowledges the run.
        for key, job in managed.items():
            if key not in seen:
                rows.append(core_row(key, name, job, {}, profiles, now, partitions))
    return rows


def merge_rows(rows, observed):
    """Native run identity joins sources; display labels never identify a job."""
    by_native = {r["native_id"]: r for r in rows if r.get("native_id")}
    for metric in observed:
        row = by_native.get(metric.get("native_id"))
        if row is None:
            rows.append(metric.copy())
            continue
        for key, value in metric.items():
            if row.get(key) is None:
                row[key] = value
        if row["state"] == "UNK":
            row["state"] = metric["state"]
        row["sources"] = ["core", "monitoring"]
        row["monitoring"] = metric
        # Preserve the Core reservation separately when current pod requests
        # differ (for example during pod replacement).
        for field in ("gpus", "nodes", "nodelist_reason"):
            if metric.get(field) is not None:
                row[field] = metric[field]
        # Terminal Core records must not reappear because a scrape lags behind.
    return rows


def matches(row, args, states):
    if row.get("_infrastructure"):
        return False

    def selected(value):
        return {s.strip() for s in value.split(",")} if value else set()

    if row.get("core_state") in TERMINAL or row["state"] in {
        "CD",
        "F",
        "CA",
        "TO",
        "DELETED",
    }:
        return False
    if args.project and args.project not in (
        row.get("project"),
        row.get("project_label"),
    ):
        # A monitoring project is a sanitized label. Compare its equivalent,
        # without treating that lossy label as a source of Core permissions.
        if "core" in row["sources"] or sanitize(args.project) != row.get(
            "project_label"
        ):
            return False
    if args.jobs and not selected(args.jobs).intersection(
        {row.get("id"), row.get("native_id")}
    ):
        return False
    if states and row["state"] not in states:
        return False
    if args.name and row.get("name") not in selected(args.name):
        return False
    if args.partition and row.get("partition") not in selected(args.partition):
        return False
    if args.user:
        users = selected(args.user)
        if not users.intersection(
            {row.get("user"), row.get("owner"), row.get("owner_label")}
        ):
            return False
    return True


def queue_info(args, core, choices):
    states = state_filter(args.state)  # Reject bad filters before backend reads.
    profiles = {p["id"]: p for p in core.profiles()}
    now = time.time()
    rows = core_rows(args, core, choices, profiles, now)
    from slurm_atlas.jobs.queue_monitoring import observe_queue

    now = time.time()
    observation = observe_queue(core, list(profiles.values()), now)
    rows = merge_rows(rows, observation["jobs"])
    rows.extend(observation["unidentified"])
    import copy
    from slurm_atlas.jobs.ids import filter_rows

    filtered_args = copy.copy(args)
    filtered_args.jobs = None
    rows = [row for row in rows if matches(row, filtered_args, states)]
    if args.jobs:
        rows = filter_rows([key.strip() for key in args.jobs.split(",")], rows)
    rows.sort(
        key=lambda r: (
            r.get("project") or "",
            r.get("id") or "",
            r.get("user") or "",
            r.get("partition") or "",
        )
    )
    return {
        "jobs": rows,
        "warnings": observation["warnings"],
        "scope": "readable Core projects plus current unit monitoring",
        "observed_at": datetime.fromtimestamp(now, timezone.utc).isoformat(),
        "limitations": [
            "Queued jobs without pods require Core project access.",
            "UNK rows describe unmatched GPU allocation, not verified jobs.",
        ],
    }
