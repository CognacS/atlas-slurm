"""Cancel explicitly named jobs without treating monitoring as authorization."""

import re

from digitalhub.utils.exceptions import ForbiddenError, UnauthorizedError

from slurm_atlas.backend.core import authenticated_username
from slurm_atlas.common.errors import AtlasError, ProjectStateMissing
from slurm_atlas.jobs.service import Service, TERMINAL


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
        self.restricted_project = project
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
        self.infrastructure = {}
        self.inventory_errors = set()

    def load(self, project, wanted=None):
        if project not in self.cache:
            try:
                # Always check current Core permissions; no squeue denial cache.
                runs = list(self.core.runs(project))
                service, history_error = None, None
                try:
                    service = Service(self.core, {**self.choices, "project": project})
                    from slurm_atlas.hosts.infrastructure import records

                    self.infrastructure[project] = records(service.catalogue.read())
                except ProjectStateMissing:
                    service = None
                except Exception as exc:
                    history_error = exc
                    self.inventory_errors.add(project)
                # None means workload history has not been requested yet.
                self.cache[project] = (runs, service, None, history_error)
            except Exception as exc:
                self.cache[project] = exc
        result = self.cache[project]
        if isinstance(result, Exception):
            raise result
        runs, service, jobs, history_error = result
        if wanted in self.infrastructure.get(project, {}):
            # Protection must not wait for every archived job to download.
            return runs, service, {}, history_error
        if jobs is None:
            jobs = {}
            if service is not None and history_error is None:
                try:
                    jobs = service.jobs(history=True, reconcile=False)
                except ProjectStateMissing:
                    service = None
                except Exception as exc:
                    history_error = exc
                    self.inventory_errors.add(project)
            self.cache[project] = (runs, service, jobs, history_error)
        return runs, service, jobs, history_error

    def find_prefix(self, wanted):
        from slurm_atlas.jobs.ids import matches, select

        candidates, targets, failures = [], {}, []
        for project in self.projects:
            try:
                runs, service, jobs, history_error = self.load(project)
            except ForbiddenError:
                continue  # Unreadable projects are outside the actionable scope.
            except Exception as exc:
                failures.append(error_text(exc))
                continue
            by_native = {
                job["native_id"]: key
                for key, job in jobs.items()
                if job.get("native_id")
            }
            for run in runs:
                alias = re.search(
                    r"/atlas-job-([^/:]+):", (run.get("spec") or {}).get("function", "")
                )
                key = by_native.get(run["id"]) or (alias[1] if alias else run["id"])
                if matches(wanted, key, run["id"]):
                    row = {"id": key, "native_id": run["id"], "project": project}
                    candidates.append(row)
                    targets[(project, key)] = (
                        project,
                        key,
                        jobs.get(key, {}),
                        run,
                        service if key in jobs else None,
                    )
            for key, job in jobs.items():
                if (
                    matches(wanted, key, job.get("native_id"))
                    and (project, key) not in targets
                ):
                    candidates.append(
                        {
                            "id": key,
                            "native_id": job.get("native_id"),
                            "project": project,
                        }
                    )
                    targets[(project, key)] = (project, key, job, None, service)
            for key in self.infrastructure.get(project, {}):
                if matches(wanted, key) and (project, key) not in targets:
                    candidates.append({"id": key, "project": project})
                    targets[(project, key)] = None
            if history_error or project in self.inventory_errors:
                failures.append("Project job history unavailable: " + project)
        # Incomplete visibility cannot establish that a destructive prefix is unique.
        if failures:
            raise AtlasError(
                "Cannot establish a unique job prefix; use a full UID. "
                + "; ".join(dict.fromkeys(failures))
            )
        # A visible monitoring-only job must also participate in ambiguity
        # checks. Its visibility never grants cancellation permission.
        from slurm_atlas.jobs.queue_monitoring import observe_queue
        from slurm_atlas.common.user_names import sanitize

        observation = observe_queue(self.core, self.core.profiles())
        for metric in observation["jobs"]:
            if self.restricted_project and metric.get("project_label") != sanitize(
                self.restricted_project
            ):
                continue
            native = metric.get("native_id")
            if not matches(wanted, metric["id"], native):
                continue
            if any(
                target
                and native in ((target[3] or {}).get("id"), target[2].get("native_id"))
                for target in targets.values()
            ):
                continue
            project = metric.get("project") or metric.get("project_label")
            row = {"id": metric["id"], "native_id": native, "project": project}
            candidates.append(row)
            targets[(project, row["id"])] = None
        row = select(wanted, candidates, required=True)
        project, key = row["project"], row["id"]
        target = targets[(project, key)]
        protected = self.infrastructure.get(project, {}).get(key)
        if not protected and target:
            protected = self.infrastructure.get(project, {}).get(
                (target[3] or {}).get("id")
            )
        if protected:
            from slurm_atlas.hosts.infrastructure import reject_cancel

            reject_cancel(protected, project)
        if target is None:
            raise AtlasError(
                "This ID has no accessible Core job; monitoring visibility does not grant cancellation permission"
            )
        if (
            target[4] is None
            and target[3]
            and "/atlas-job-" in (target[3].get("spec") or {}).get("function", "")
        ):
            raise AtlasError(
                "Managed job history unavailable; cannot safely cancel this job"
            )
        return target

    def find(self, wanted):
        from slurm_atlas.jobs.ids import is_prefix, validate

        validate(wanted)
        if is_prefix(wanted):
            return self.find_prefix(wanted)
        failures = []
        for project in self.projects:
            try:
                runs, service, jobs, history_error = self.load(project, wanted)
            except Exception as exc:
                failures.append(error_text(exc))
                continue
            protected = self.infrastructure.get(project, {}).get(wanted)
            if protected:
                from slurm_atlas.hosts.infrastructure import reject_cancel

                reject_cancel(protected, project)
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
                if project in self.inventory_errors:
                    raise AtlasError(
                        "Cannot verify managed infrastructure protection; retry when project state is readable"
                    )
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
