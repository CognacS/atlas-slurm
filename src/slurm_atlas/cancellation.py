"""Cancel explicitly named jobs without treating monitoring as authorization."""

import re

from digitalhub.utils.exceptions import ForbiddenError, UnauthorizedError

from .core import authenticated_username
from .errors import AtlasError, ProjectStateMissing
from .service import Service, TERMINAL


def error_text(exc):
    """Backend errors can contain credentials/URLs; expose only safe summaries."""
    if isinstance(exc, UnauthorizedError):
        return "Authentication required; run atlas login first"
    if isinstance(exc, ForbiddenError):
        return "Permission denied by Atlas"
    if isinstance(exc, AtlasError):
        return str(exc)
    return f"Backend operation failed ({type(exc).__name__}); check connectivity and SDK profile"


class CancellationLookup:
    """Read each searched project once, sharing lookups across explicit IDs."""

    def __init__(self, core, choices, project):
        self.core, self.choices = core, choices
        self.projects = (
            [project]
            if project
            else [
                p.metadata.name
                for p in sorted(
                    core.projects(),
                    key=lambda p: p.metadata.name != choices.get("project"),
                )
            ]
        )
        self.cache = {}

    def load(self, project):
        if project not in self.cache:
            try:
                # Always check current Core permissions; no squeue denial cache.
                runs = list(self.core.runs(project))
                service, jobs, history_error = None, {}, None
                try:
                    service = Service(self.core, {**self.choices, "project": project})
                    jobs = service.jobs(history=True, reconcile=False)
                except ProjectStateMissing:
                    service = None
                except Exception as exc:
                    history_error = exc
                self.cache[project] = (runs, service, jobs, history_error)
            except Exception as exc:
                self.cache[project] = exc
        result = self.cache[project]
        if isinstance(result, Exception):
            raise result
        return result

    def find(self, wanted):
        failures = []
        for project in self.projects:
            try:
                runs, service, jobs, history_error = self.load(project)
            except Exception as exc:
                failures.append(error_text(exc))
                continue
            for key, job in jobs.items():
                if wanted not in (key, job.get("native_id")):
                    continue
                run = next((r for r in runs if r["id"] == job.get("native_id")), None)
                # A submission with an uncertain acknowledgement may only have
                # its stable CLI ID in the function reference.
                if run is None:
                    run = next(
                        (
                            r
                            for r in runs
                            if "/atlas-job-" + key + ":"
                            in (r.get("spec") or {}).get("function", "")
                        ),
                        None,
                    )
                return project, key, job, run, service
            run = next(
                (
                    r
                    for r in runs
                    if r["id"] == wanted
                    or "/atlas-job-" + wanted + ":"
                    in (r.get("spec") or {}).get("function", "")
                ),
                None,
            )
            if run:
                function = (run.get("spec") or {}).get("function", "")
                alias = re.search(r"/atlas-job-([^/:]+):", function)
                if alias and alias[1] in jobs:
                    return project, alias[1], jobs[alias[1]], run, service
                if alias:
                    # Never silently bypass a managed runner's save protocol
                    # merely because its catalogue is missing or unreadable.
                    raise AtlasError(
                        "Managed job history unavailable; cannot safely cancel this job"
                    )
                return project, wanted, {}, run, None
            if history_error:
                failures.append("CLI job history unavailable")
        suffix = (
            "; some projects could not be searched: "
            + "; ".join(dict.fromkeys(failures))
            if failures
            else ""
        )
        raise AtlasError("No accessible job matches this ID" + suffix)


def cancel_target(core, target, owner, force, quiet):
    project, key, job, run, service = target
    native_owner = ((run or {}).get("metadata") or {}).get("created_by")
    owners = [value for value in (native_owner, job.get("owner")) if value]
    if not owners or any(value != owner for value in owners):
        raise AtlasError(
            "Cancellation requires a verified job owned by your authenticated account"
        )
    native_state = ((run or {}).get("status") or {}).get("state")
    # Core is fresher than retained history whenever it is available.
    state = native_state if run else job.get("state")
    if job.get("state") in TERMINAL and run and state not in TERMINAL:
        raise AtlasError(
            "Core and managed job history disagree; inspect the job before cancelling"
        )
    if state in TERMINAL:
        if not quiet:
            raise AtlasError("Job has already finished (use --quiet to ignore)")
        return {"job": key, "project": project, "status": "already finished"}
    if service:
        accepted = service.cancel(key, force)
        if accepted is False:
            if not quiet:
                raise AtlasError("Job has already finished (use --quiet to ignore)")
            return {"job": key, "project": project, "status": "already finished"}
        status = "cancellation requested"
    else:
        core.stop(project, run["id"])
        status = "native cancellation requested"
    return {"job": key, "project": project, "status": status}


def cancel_jobs(args, core, choices):
    owner = authenticated_username(core)
    lookup = CancellationLookup(core, choices, args.project)
    results = []
    handled = {}
    for wanted in dict.fromkeys(args.ids):
        try:
            target = lookup.find(wanted)
            identity = target[:2]
            # CLI and native IDs can refer to the same job. Do not send twice.
            if identity not in handled:
                handled[identity] = cancel_target(
                    core, target, owner, args.force, args.quiet
                )
            results.append({"requested_id": wanted, **handled[identity], "ok": True})
        except Exception as exc:
            results.append(
                {"requested_id": wanted, "ok": False, "error": error_text(exc)}
            )
    return {"jobs": results}
