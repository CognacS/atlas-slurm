"""Application operations shared by one-shot commands and the interactive shell."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import time

import slurm_atlas.common.bundle as bundle
from slurm_atlas.backend.build import package, validate
from slurm_atlas.common.errors import AtlasError, ConcurrentUpdate
from slurm_atlas.backend.core import authenticated_username
from slurm_atlas.jobs.resources import resolve
from slurm_atlas.jobs.script import Request, output_path, destinations
from slurm_atlas.storage.store import encoded
from slurm_atlas.storage.catalogue import Catalogue, identity
from slurm_atlas.hosts.user_home import location as user_home_location

TERMINAL = {
    "COMPLETED",
    "ERROR",
    "STOPPED",
    "CANCELLED",
    "TIMEOUT",
    "WORKSPACE_CONFLICT",
    "STARTUP_ERROR",
}


class Service:
    def __init__(self, core, config):
        self.core, self.config = core, config
        self.objects = core.objects(config["project"])
        self.catalogue = Catalogue(self.objects)

    def selected_workspace(self, create=False):
        image = self.config.get("image")
        if not image:
            raise AtlasError("Select/build an image first")
        name = self.config.get("workspace", "main")
        state = self.catalogue.read()
        existing = next(
            (
                key
                for key, w in state["workspaces"].items()
                if w["name"] == name and w["image"] == image
            ),
            None,
        )
        if existing:
            return existing
        if self.config.get("_workspace_override"):
            raise AtlasError("Explicit workspace does not exist; create it first")
        if name != "main":
            self.config["workspace"] = "main"
        return self.catalogue.workspace("main", image, create)

    def job(self, key):
        current = self.catalogue.read()["jobs"].get(key)
        if current:
            return current
        item = self.objects.get("jobs/" + key + ".json")
        return json.loads(item[0]) if item else None

    def jobs(self, history=True, *, reconcile=True):
        if reconcile:
            self.reconcile()
        rows = dict(self.catalogue.read()["jobs"])
        for key in self.objects.list("jobs/") if history else []:
            item = self.objects.get(key)
            if item:
                rows[key.rsplit("/", 1)[1][:-5]] = json.loads(item[0])
        return rows

    def references(self):
        """One compact reference snapshot per service/command invocation."""
        from slurm_atlas.jobs.index import references

        cached = getattr(self, "_reference_snapshot", None)
        if cached is None:
            cached = references(self)
            self._reference_snapshot = cached
        return cached

    def reconcile(self, only=None):
        """Recover acknowledgements and retire only confirmed terminal runs.

        Losing access is not proof that a job stopped. Its baseline stays pinned
        until native termination is observed, protecting late or final saves.
        """
        snapshot = self.catalogue.read()
        for key, job in snapshot["jobs"].items():
            if only is not None and key != only:
                continue
            native = job.get("native_id")
            if not native:
                matches = [
                    r
                    for r in self.core.runs(self.config["project"])
                    if "/atlas-job-" + key + ":"
                    in r.get("spec", {}).get("function", "")
                ]
                if matches:
                    native = matches[0]["id"]
                    self.catalogue.change(
                        lambda s: s["jobs"][key].update(native_id=native)
                        if key in s["jobs"]
                        else None
                    )
                elif time.time() - job.get(
                    "created", time.time()
                ) > 120 and not job.get("execution_started"):

                    def abandon(s):
                        j = s["jobs"].get(key)
                        if j and not j.get("execution_started"):
                            j.update(
                                fenced=True,
                                state="CANCELLED",
                                exit_code=130 if j.get("cancel") else 1,
                                persistence="NOT_STARTED",
                            )
                            return copy.deepcopy(j)

                    retired = self.catalogue.change(abandon)
                    if retired:
                        try:
                            self.objects.put("jobs/" + key + ".json", encoded(retired))
                        except ConcurrentUpdate:
                            pass
                        self.catalogue.change(lambda s: s["jobs"].pop(key, None))
                    continue
                else:
                    continue
            try:
                run = self.core.run(self.config["project"], native)
                run.refresh()
                state = run.status.state
            except Exception:
                continue  # Inaccessibility never proves absence.
            if state not in TERMINAL:
                if (
                    job.get("fenced")
                    and job.get("cancel")
                    and not job.get("execution_started")
                ):
                    receipt = self.core.stop(self.config["project"], native)
                    if receipt and receipt.get("deleted") is True:
                        self.retire_cancelled(key)
                continue
            result = {
                **job,
                "state": "CANCELLED" if job.get("cancel") else state,
                "persistence": "UNKNOWN",
                "exit_code": 130 if job.get("cancel") else 1,
                "reconciled": True,
                "native_id": native,
            }
            try:
                from slurm_atlas.jobs.events import decode

                outcomes = [
                    e["outcome"]
                    for e in decode(run.logs())
                    if e.get("type") == "outcome" and e.get("job") == key
                ]
                if outcomes:
                    result.update(outcomes[-1])
            except Exception:
                pass
            result["native_id"] = native
            try:
                self.objects.put("jobs/" + key + ".json", encoded(result))
            except ConcurrentUpdate:
                pass

            def retire(s):
                current = s["jobs"].get(key)
                if current and current.get("native_id") == native:
                    s["jobs"].pop(key)
                    s["writers"].pop(key, None)

            self.catalogue.change(retire)

    def submit(
        self,
        request,
        script=None,
        argv=None,
        script_args=(),
        interactive=None,
        image_ref=None,
    ):
        """Validate first, then record intent before a potentially ambiguous API call."""
        workspace = self.selected_workspace(create=True)
        key = identity()
        config = self.config
        saved_workspace = self.catalogue.read()["workspaces"][workspace]
        storage = saved_workspace.get("storage")
        if interactive:
            from slurm_atlas.jobs.interactive import limited

            request = limited(request)
            if script is not None or (storage or {}).get("kind") != "shared":
                raise AtlasError(
                    "Interactive allocations require shared storage and cannot use sbatch"
                )
        if storage and storage.get("kind") == "shared" and not storage.get("verified"):
            raise AtlasError(
                "Shared workspace storage must be verified by a connected host before submission"
            )
        if storage and storage.get("owner_run"):
            from slurm_atlas.storage.session import require_volume

            require_volume(self.core, config["project"], storage)
        root = (
            storage["root"]
            if storage and storage.get("kind") == "shared"
            else saved_workspace.get("root", "/workspace")
        )
        cwd = root
        if storage and storage.get("kind") == "shared" and config.get("remote_host"):
            from slurm_atlas.storage.shared import execution_directory

            cwd = execution_directory(root, Path.cwd())
        environment = copy.deepcopy(saved_workspace.get("default_environment"))
        if config.get("remote_host"):
            from slurm_atlas.jobs.environment import capture

            if (storage or {}).get("kind") == "shared":
                environment = capture(root) or environment
            else:
                raise AtlasError(
                    "Host environment inheritance requires a shared workspace"
                )
        from slurm_atlas.jobs.selection import select

        mapping = select(request, self.core, config)
        for pattern in [request.output, request.error]:
            if pattern:
                output_path(pattern, key, root)

        owner = authenticated_username(self.core)
        checked_heads = {}

        def intent(s):
            w = s["workspaces"][workspace]
            if (w.get("storage") or {}).get("kind") == "shared" and not w[
                "storage"
            ].get("verified"):
                raise AtlasError(
                    "Shared workspace admission is closed; reconnect its host before submitting"
                )
            if any(
                host.get("workspace") == workspace
                and (
                    host.get("state") == "DRAINING"
                    or (host.get("cancel") and host.get("state") not in TERMINAL)
                )
                for host in s.get("hosts", {}).values()
            ):
                raise AtlasError(
                    "Workspace host is draining; new jobs are blocked until shutdown completes"
                )
            # Manifests are immutable. Re-reading a large one on every CAS retry
            # can starve submission behind the host's periodic heartbeats.
            head = w["head"]
            if head not in checked_heads:
                checked_heads[head] = self.catalogue.manifest(head)["conflicts"]
            if checked_heads[head]:
                raise AtlasError("WORKSPACE_CONFLICT: resolve before submission")
            image = s["images"][w["image"]]
            revision = config.get("revision") or image["current"]
            record = image["revisions"].get(revision)
            if record is None or record.get("retiring") or image.get("deleting"):
                raise AtlasError("Image revision is unavailable or being removed")
            job = {
                "id": key,
                "owner": owner,
                "workspace": workspace,
                "workspace_name": w["name"],
                "image": w["image"],
                "revision": revision,
                "image_ref": image_ref or record["image"],
                "request": request.to_dict(),
                "state": "SUBMITTING",
                "created": time.time(),
                "native_id": None,
                "cancel": False,
                "signals": [],
                "execution_started": False,
                "root": root,
                "cwd": cwd,
                "workload_environment": environment,
                **({"interactive": interactive} if interactive else {}),
                "storage": storage,
                "home": user_home_location(root, owner)
                if (storage or {}).get("persistent_home")
                else None,
                "profile": mapping["profile"],
                "selection": mapping.get("selection"),
                "output_paths": destinations(
                    request.to_dict(),
                    key,
                    root,
                    script is not None,
                    str(Path(cwd).resolve().relative_to(Path(root).resolve())),
                ),
            }
            s["jobs"][key] = job
            from slurm_atlas.jobs.index import remember

            remember(s, key, job)
            return copy.deepcopy(job)

        job = self.catalogue.change(intent)
        self._reference_snapshot = None
        runtime = {
            **job,
            "project": config["project"],
            "bucket": self.objects.bucket,
            "prefix": self.objects.prefix,
            "root": job.get("root", "/workspace"),
            "script_args": list(script_args),
            **({"script": script} if script is not None else {"argv": argv}),
        }
        try:
            run, function = self.core.submit(
                config["project"],
                "atlas-job-" + key,
                job["image_ref"],
                bundle.source(runtime),
                [],
                mapping["profile"],
                mapping["resources"],
                runtime["root"],
                **(
                    {"shared_claim": storage["claim"]}
                    if storage and storage.get("kind") == "shared"
                    else {}
                ),
            )
        except Exception as exc:
            error_type = type(exc).__name__
            self.catalogue.change(
                lambda s: s["jobs"][key].update(
                    state="SUBMISSION_AMBIGUOUS", error=error_type
                )
            )
            raise AtlasError(
                f"Submission acknowledgement uncertain. Job intent {key}; do not resubmit blindly. Inspect/cancel this intent."
            ) from exc

        def bind(s):
            if key in s["jobs"]:
                j = s["jobs"][key]
                j.update(
                    native_id=run.id,
                    function=function,
                    profile=mapping["profile"],
                    limits=mapping["limits"],
                )
                if j["state"] == "SUBMITTING":
                    j["state"] = "PENDING"
                from slurm_atlas.jobs.index import remember

                remember(s, key, j)

        self.catalogue.change(bind)
        return key

    def cancel(self, key, force=False):
        from slurm_atlas.hosts.infrastructure import records, reject_cancel

        protected = records(self.catalogue.read()).get(key)
        if protected:
            reject_cancel(protected, self.config["project"])
        current = self.job(key)
        jump = (current or {}).get("interactive", {}).get("jump_host")
        if jump and self.config.get("remote_host") != jump:
            host = self.catalogue.read().get("hosts", {}).get(jump)
            if host and host.get("state") == "READY" and not host.get("cancel"):
                from slurm_atlas.hosts.interactive_control import operation

                return operation(
                    self, jump, host, "cancel", {"key": key, "force": force}
                )
        # Correlate an ambiguous acknowledgement before deciding whether native
        # cancellation is available. Never release a live runner's writer pin.
        self.reconcile(only=key)

        def mark(s):
            job = s["jobs"].get(key)
            if job is None:
                return None
            not_started = not job.get("execution_started")
            job.update(cancel=True, state="CANCEL_REQUESTED")
            if not_started:
                job["fenced"] = True
            return copy.deepcopy(job), not_started

        marked = self.catalogue.change(mark)
        if marked is None:
            if self.job(key):
                return False  # Already finished.
            raise AtlasError("No managed active job with this ID")
        job, not_started = marked
        if job.get("native_id") and (force or not_started):
            receipt = self.core.stop(self.config["project"], job["native_id"])
            if not_started and receipt and receipt.get("deleted") is True:
                self.retire_cancelled(key)
        # Runner finalization or terminal native-state reconciliation retires
        # the intent. Delayed binding still sees cancel/fenced and cannot start.
        return True

    def retire_cancelled(self, key):
        """Retire a fenced, unstarted intent after acknowledged native deletion.

        A later GET cannot confirm termination because DELETE removes the Core
        record. Fencing already prevents the wrapper from starting or publishing.
        Running tasks whose stop was merely requested retain their writer pins.
        """
        job = self.catalogue.read()["jobs"].get(key)
        if not job or not job.get("fenced") or job.get("execution_started"):
            return
        result = {
            **job,
            "state": "CANCELLED",
            "exit_code": 130,
            "persistence": "NOT_STARTED",
            "finished": time.time(),
        }
        try:
            self.objects.put("jobs/" + key + ".json", encoded(result))
        except ConcurrentUpdate:
            pass

        def retire(state):
            current = state["jobs"].get(key)
            if (
                current
                and current.get("fenced")
                and not current.get("execution_started")
            ):
                state["jobs"].pop(key)
                state["writers"].pop(key, None)

        self.catalogue.change(retire)

    def signal(self, key, action):
        if action not in ("INT", "KILL"):
            raise AtlasError("Unsupported foreground signal action")

        def op(s):
            j = s["jobs"].get(key)
            if j is None:
                return  # The job completed while a foreground signal was sent.
            seq = max([a["seq"] for a in j["signals"]], default=0) + 1
            j["signals"].append({"seq": seq, "action": action})

        self.catalogue.change(op)

    def build(self, context, dockerfile, name, template=None):
        candidate = identity()
        try:
            return self._build_candidate(context, dockerfile, name, template, candidate)
        except Exception as exc:
            record = self.catalogue.read().get("candidates", {}).get(candidate)
            if record:
                cleanup = {"requested": False}
                if record.get("registry_key"):
                    try:
                        cleanup = self.core.remove_image(self.config["project"], record)
                    except Exception as cleanup_error:
                        cleanup = {
                            "requested": False,
                            "error": type(cleanup_error).__name__,
                        }
                error = type(exc).__name__
                self.catalogue.change(
                    lambda s: s["candidates"][candidate].update(
                        status="rejected", error=error, cleanup=cleanup
                    )
                )
            raise

    def _build_candidate(self, context, dockerfile, name, template, candidate):
        from importlib.resources import files

        text = (
            (
                files("slurm_atlas") / "templates" / ("Dockerfile." + template)
            ).read_text()
            if template
            else Path(dockerfile).read_text()
        )
        validate(text)
        project = self.core.project(self.config["project"])
        self.catalogue.change(
            lambda s: s.setdefault("candidates", {}).update(
                {candidate: {"name": name, "created": time.time()}}
            )
        )
        with tempfile.TemporaryDirectory(prefix="atlas-build-") as tmp:
            archive = Path(tmp) / "context.zip"
            package(context, dockerfile, archive)
            artifact = project.log_artifact(
                name="atlas-context-" + candidate, source=str(archive)
            )
            uri = artifact.spec.path
            f = project.new_function(
                name="atlas-image-" + candidate,
                kind="container",
                code_src=uri if uri.startswith("zip+") else "zip+" + uri,
                code=text,
                lang="dockerfile",
                command="/opt/atlas-runtime/bin/python",
            )
            self.catalogue.change(
                lambda s: s["candidates"][candidate].update(
                    function=f.key, context_key=artifact.key
                )
            )
            r = f.run(
                "build",
                profile=resolve(Request(), self.core.profiles())["profile"],
                resources={"cpu": "1", "mem": "4Gi"},
            )
            self.catalogue.change(
                lambda s: s["candidates"][candidate].update(function=f.key, run_id=r.id)
            )
            self.core.wait(r)
            f.refresh()
            image = f.spec.image
            registry_key = r.to_dict().get("status", {}).get("outputs", {}).get("image")
            self.catalogue.change(
                lambda s: s["candidates"][candidate].update(
                    built_tag=image, registry_key=registry_key
                )
            )
        probe_cfg = {
            "id": candidate,
            "workspace": None,
            "mode": "probe",
            "project": self.config["project"],
            "bucket": self.objects.bucket,
            "prefix": self.objects.prefix,
            "root": self.config.get("root", "/workspace"),
            "request": Request().to_dict(),
        }
        mapping = resolve(Request(), self.core.profiles())
        probe, pf = self.core.submit(
            self.config["project"],
            "atlas-probe-" + candidate,
            image,
            bundle.source(probe_cfg),
            [],
            mapping["profile"],
            mapping["resources"],
            None,
        )
        self.core.wait(probe)
        from slurm_atlas.backend.images import probe_reference

        result = self.objects.get("probes/" + candidate)
        if not result or json.loads(result[0]).get("ok") is not True:
            raise AtlasError(
                f"Candidate {candidate} validation probe did not confirm a usable empty workspace; not published"
            )
        try:
            image_ref = probe_reference(probe.to_dict(), image, probe.id)
        except AtlasError as exc:
            raise AtlasError(
                f"Candidate {candidate} built but its immutable digest could not be verified: {exc}; not published"
            ) from None

        def publish(s):
            if s["images"].get(name, {}).get("deleting"):
                raise AtlasError("Image is being deleted")
            entry = s["images"].setdefault(name, {"current": None, "revisions": {}})
            entry["revisions"][candidate] = {
                "image": image_ref,
                "created": time.time(),
                "function": f.key,
                "dockerfile_sha256": hashlib.sha256(text.encode()).hexdigest(),
                "template": template,
                "workspace_empty": True,
                "registry_key": registry_key,
                "built_tag": image,
                "context_key": artifact.key,
            }
            entry["root"] = self.config.get("root", "/workspace")
            entry["current"] = candidate
            s["candidates"].pop(candidate)

        self.catalogue.change(publish)
        return candidate, image_ref

    def workspace_operation(self, action, name, image=None, destination=None):
        self.reconcile()
        source = self.catalogue.workspace(name, self.config["image"])
        if self.catalogue.read()["workspaces"][source].get("storage"):
            raise AtlasError(
                "Shared workspace lifecycle must be managed with its host; artifact copy/move/delete is disabled"
            )

        def op(s):
            w = s["workspaces"][source]
            if action != "copy":
                self.catalogue.idle(s, source)
            if action == "delete":
                s["workspaces"].pop(source)
                return None
            target_image = image or w["image"]
            target_name = destination or name
            if target_image not in s["images"] or s["images"][target_image].get(
                "deleting"
            ):
                raise AtlasError("Destination image is unavailable")
            if any(
                x["image"] == target_image and x["name"] == target_name
                for x in s["workspaces"].values()
            ):
                raise AtlasError("Destination workspace exists")
            target = identity() if action == "copy" else source
            s["workspaces"][target] = {
                **copy.deepcopy(w),
                "name": target_name,
                "image": target_image,
                "root": s["images"][target_image].get("root", "/workspace"),
            }
            if action == "copy":
                s["workspaces"][target]["history"] = []
            return target

        return self.catalogue.change(op)

    def mutate_files(self, operation):
        """Apply a client file edit through the same merge path as job saves."""
        workspace = self.selected_workspace()
        writer, head = self.catalogue.begin(workspace)
        stop = threading.Event()

        def renew():
            while not stop.wait(60):
                try:
                    self.catalogue.renew(writer)
                except Exception:
                    return

        threading.Thread(target=renew, daemon=True).start()
        try:
            original = self.catalogue.manifest(head)
            files = copy.deepcopy(original["files"])
            operation(files, original["conflicts"], writer)
            return self.catalogue.publish(workspace, writer, original["files"], files)
        finally:
            stop.set()
            self.catalogue.finish(writer)
