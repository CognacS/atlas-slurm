"""Read-only accounting from Core snapshots and retained CLI job outcomes.

This view needs no monitoring service. Unknown owners are never attributed to the
caller, and a container outcome is kept distinct from the user script outcome.
"""

import time
from datetime import datetime, timezone

from digitalhub.utils.exceptions import ForbiddenError

from slurm_atlas.monitoring.capacity import count
from slurm_atlas.backend.core import authenticated_username
from slurm_atlas.common.errors import AtlasError, ProjectStateMissing
from slurm_atlas.jobs.inspection import accessible_runs
from slurm_atlas.jobs.queue import (
    core_row,
    duration,
    owner_display,
    profile_map,
    state_code,
    state_filter,
    timestamp,
)
from slurm_atlas.jobs.service import Service, TERMINAL

FULL_STATES = {
    "PD": "PENDING",
    "R": "RUNNING",
    "CG": "COMPLETING",
    "CD": "COMPLETED",
    "F": "FAILED",
    "CA": "CANCELLED",
    "TO": "TIMEOUT",
    "UNK": "UNKNOWN",
}


def exit_status(code, signal=None):
    """Use Slurm's exit:signal form, without guessing signals from 128+N."""
    if code is None:
        return None
    if code < 0:
        return "0:" + str(-code)
    if signal:
        return "0:" + str(signal)
    return str(code) + ":0"


def container_outcome(run):
    """Read the primary batch container, not a sidecar or init container.

    Multiple attempts can exist. Their interval runs from the first observed
    primary-container start through its last observed termination.
    """
    k8s = (run.get("status") or {}).get("k8s") or {}
    template = ((k8s.get("job") or {}).get("spec") or {}).get("template") or {}
    declared = (template.get("spec") or {}).get("containers") or []
    primary = declared[0].get("name") if len(declared) == 1 else None
    starts, ends, terminations = [], [], []
    ambiguous = False
    for pod in k8s.get("pods") or []:
        containers = (pod.get("status") or {}).get("containerStatuses") or []
        if primary:
            containers = [c for c in containers if c.get("name") == primary]
        elif len(containers) != 1:
            ambiguous = True
            continue
        for container in containers:
            state = container.get("state") or {}
            terminated = state.get("terminated") or {}
            started = timestamp((state.get("running") or terminated).get("startedAt"))
            finished = timestamp(terminated.get("finishedAt"))
            if started is not None:
                starts.append(started)
            if finished is not None:
                ends.append(finished)
            if terminated.get("exitCode") is not None:
                terminations.append((finished, terminated))
    # A terminal result without attempt ordering cannot select a final exit.
    final = None
    if not ambiguous and terminations:
        if len(terminations) == 1:
            final = terminations[0][1]
        elif all(end is not None for end, _ in terminations):
            latest = max(end for end, _ in terminations)
            candidates = [term for end, term in terminations if end == latest]
            if all(c == candidates[0] for c in candidates):
                final = candidates[0]
    return {
        "started": min(starts) if starts and not ambiguous else None,
        "finished": max(ends) if ends and not ambiguous else None,
        "exit_code": final.get("exitCode") if final else None,
        "signal": final.get("signal") if final else None,
    }


def gpu_quantity(value):
    # Core's Java Kubernetes serializer represents Quantity as number/format;
    # other SDKs return the standard numeric string. Both describe base units.
    return count(value.get("number") if isinstance(value, dict) else value)


def recorded_gpu_count(job, run):
    """Use historical reservations, not today's possibly changed profile size."""
    requested = (job.get("request") or {}).get("gpus")
    if requested is not None:
        return count(requested)
    spec = (((run.get("status") or {}).get("k8s") or {}).get("job") or {}).get(
        "spec"
    ) or {}
    containers = ((spec.get("template") or {}).get("spec") or {}).get(
        "containers"
    ) or []
    if not containers:
        return None
    values = []
    for container in containers:
        resources = container.get("resources") or {}
        requests = resources.get("requests") or {}
        limits = resources.get("limits") or {}
        values.append(
            gpu_quantity(
                requests.get("nvidia.com/gpu", limits.get("nvidia.com/gpu", 0))
            )
        )
    return sum(values) if all(value is not None for value in values) else None


def accounting_row(key, project, job, run, profiles, partitions, now):
    base = core_row(key, project, job, run, profiles, now, partitions)
    native = container_outcome(run)
    raw_state = base["core_state"]
    # A saved outcome explains CLI timeout/cancellation/persistence failures more
    # precisely than a generic native ERROR or COMPLETED container state.
    finalized = job.get("finished") is not None and job.get("state") in TERMINAL
    native_failed = state_code((run.get("status") or {}).get("state")) in {
        "F",
        "CA",
        "TO",
    }
    prefer_native_failure = job.get("state") == "COMPLETED" and native_failed
    if finalized and not prefer_native_failure:
        raw_state = job["state"]
    elif job.get("state") == "COMPLETING" and raw_state == "RUNNING":
        raw_state = "COMPLETING"
    short_state = state_code(raw_state)
    state = FULL_STATES.get(short_state, short_state)
    owner = base["owner"] or job.get("owner")
    started = native["started"]
    finished = native["finished"]
    elapsed_source = "container" if started is not None else None
    if started is None:
        started = timestamp(job.get("started"))
        finished = timestamp(job.get("finished"))
        elapsed_source = "runner" if started is not None else None
    terminal = raw_state in TERMINAL or short_state in {"CD", "F", "CA", "TO"}
    elapsed = None
    if short_state == "PD" and started is None:
        elapsed = 0
    elif started is not None:
        end = finished if terminal else now
        if end is not None and end >= started:
            elapsed = end - started
    # Older reconciliation records used fallback codes when logs were missing.
    # Do not present those guesses as observed exits; prefer Core if available.
    inferred_exit = job.get("reconciled") and job.get("script_exit") is None
    observed_wrapper_exit = (
        finalized and job.get("exit_code") is not None and not inferred_exit
    )
    saved_exit = observed_wrapper_exit and not prefer_native_failure
    wrapper_code = (
        job["exit_code"] if saved_exit else native["exit_code"] if terminal else None
    )
    wrapper_signal = None if saved_exit else native["signal"] if terminal else None
    # Negative script exits are subprocess signal returns, not shell exit codes.
    script_code = job.get("script_exit")
    script_signal = job.get("script_signal")
    return {
        "id": key,
        "native_id": base["native_id"],
        "project": project,
        "name": base["name"],
        "owner": owner,
        "user": owner_display(owner),
        "profile": base["profile"],
        "partition": base["partition"],
        "state": state,
        "core_state": (run.get("status") or {}).get("state"),
        "cli_state": job.get("state"),
        "gpus": recorded_gpu_count(job, run),
        "created": timestamp(job.get("created"))
        or timestamp((run.get("metadata") or {}).get("created")),
        "started": started,
        "finished": finished,
        "elapsed_seconds": elapsed,
        "elapsed": duration(elapsed),
        "elapsed_source": elapsed_source,
        "time_limit": base["time_limit"],
        "time_limit_source": base["time_limit_source"],
        "requested_limit_seconds": base["requested_limit_seconds"],
        "native_limit_seconds": base["native_limit_seconds"],
        "exitcode": exit_status(wrapper_code, wrapper_signal),
        "exit_code": wrapper_code,
        "exit_signal": wrapper_signal,
        "exit_source": "CLI wrapper"
        if saved_exit
        else "container"
        if wrapper_code is not None
        else None,
        "wrapper_exit_code": job.get("exit_code") if observed_wrapper_exit else None,
        "container_exit_code": native["exit_code"],
        "container_exit_signal": native["signal"],
        "script_exit": script_code,
        "script_signal": script_signal,
        "script_exitcode": exit_status(script_code, script_signal),
        "persistence": job.get("persistence"),
        "sources": (["core"] if run else []) + (["history"] if job else []),
    }


def selected(value):
    return {item.strip() for item in value.split(",")} if value else set()


def matches(row, args, current_user, states):
    if not args.allusers and not args.user:
        # Display labels are lossy. Only an exact authenticated owner match
        # establishes the default "my jobs" view.
        if row["owner"] != current_user:
            return False
    if args.user and not selected(args.user).intersection({row["owner"], row["user"]}):
        return False
    if args.jobs and not selected(args.jobs).intersection(
        {row["id"], row["native_id"]}
    ):
        return False
    if args.name and row["name"] not in selected(args.name):
        return False
    if args.partition and row["partition"] not in selected(args.partition):
        return False
    if states and state_code(row["state"]) not in states:
        return False
    return True


def accounting_info(args, core, choices):
    states = state_filter(args.state)
    current_user = authenticated_username(core)
    profiles = {p["id"]: p for p in core.profiles()}
    partitions = profile_map(list(profiles.values()))
    now = time.time()
    rows, warnings, denied_projects = [], [], []
    for project in core.projects():
        name = project.metadata.name
        if args.project and name != args.project:
            continue
        denials = []
        runs = list(accessible_runs(core, name, quiet=True, warnings=denials))
        if denials:
            if not runs:
                denied_projects.append(name)
                continue
            warnings.extend(denials)
        try:
            managed = Service(core, {**choices, "project": name}).jobs(
                history=True, reconcile=False
            )
        except ProjectStateMissing:
            managed = {}  # Native-only projects normally have no CLI archive.
        except (AtlasError, ForbiddenError, ValueError, KeyError, TypeError):
            managed = {}
            warnings.append(
                f"CLI history unavailable for project {name}; readable Core records are included"
            )
        native_to_managed = {
            job["native_id"]: key
            for key, job in managed.items()
            if job.get("native_id")
        }
        seen = set()
        for run in runs:
            key = native_to_managed.get(run["id"]) or next(
                (
                    key
                    for key in managed
                    if "/atlas-job-" + key + ":"
                    in (run.get("spec") or {}).get("function", "")
                ),
                run["id"],
            )
            seen.add(key)
            rows.append(
                accounting_row(
                    key, name, managed.get(key, {}), run, profiles, partitions, now
                )
            )
        for key, job in managed.items():
            if key not in seen:
                rows.append(
                    accounting_row(key, name, job, {}, profiles, partitions, now)
                )
    unknown_owners = sum(row["owner"] is None for row in rows)
    if unknown_owners and not args.allusers and not args.user:
        warnings.append(
            f"{unknown_owners} record(s) have no verifiable owner and are excluded from your default view; --allusers includes accessible unknown-owner records"
        )
    import copy
    from slurm_atlas.jobs.ids import filter_rows

    filtered_args = copy.copy(args)
    filtered_args.jobs = None
    rows = [row for row in rows if matches(row, filtered_args, current_user, states)]
    if args.jobs:
        rows = filter_rows([key.strip() for key in args.jobs.split(",")], rows)
    rows.sort(
        key=lambda row: (
            row["created"] is None,
            -(row["created"] or 0),
            row["project"],
            row["id"],
        )
    )
    return {
        "jobs": rows,
        "warnings": warnings,
        "denied_projects": denied_projects,
        "scope": "all accessible owners"
        if args.allusers
        else "selected owners"
        if args.user
        else "current authenticated owner",
        "observed_at": datetime.fromtimestamp(now, timezone.utc).isoformat(),
        "limitations": [
            "All available retained history is shown; date-window filters and job-step rows are deferred.",
            "Unknown values remain null; historical monitoring is not used.",
            "EXITCODE describes the wrapper/container; script and persistence outcomes are separate fields.",
        ],
    }
