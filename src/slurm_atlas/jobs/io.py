"""Foreground output/control and versioned Core log-event decoding."""

import signal
import shutil
import tempfile
import sys
import time
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.events import decode
from slurm_atlas.jobs.service import TERMINAL


def decode_events(run):
    return decode(run.logs())


class LiveOutput:
    """Only emit contiguous bytes; a gap waits for durable log recovery.

    Skipping ahead would make it impossible to insert missing bytes later without
    reordering or duplicating output. Each stream has its own recovery cursor.
    """

    def __init__(self, key, path):
        self.key, self.path = key, path
        self.seen = 0
        self.delivered = {}
        self.blocked = set()
        self.warned = False

    def gap(self, output=None):
        if output is not None:
            self.blocked.add(output)
        if not self.warned:
            print("Live output gap; waiting for saved log recovery.", file=sys.stderr)
            self.warned = True

    def feed(self, event):
        import base64

        if event.get("job", self.key) != self.key:
            return
        seq = event.get("seq", 0)
        if not isinstance(seq, int) or seq <= self.seen:
            return
        sequence_gap = seq != self.seen + 1
        self.seen = seq
        if (
            self.path is not None
            and event.get("saved_path", event.get("path")) != self.path
        ):
            return
        if self.path is None and event.get("path") is not None:
            return
        kind = event.get("stream")
        if kind not in ("stdout", "stderr", "combined") or not event.get("data"):
            return
        output = self.path or kind
        data = base64.b64decode(event["data"], validate=True)
        cursor = self.delivered.get(output, 0)
        offset = event.get("offset")
        if offset is None:
            # Older runners have no byte offsets; after a missing event we
            # cannot prove either stream is contiguous.
            if sequence_gap:
                self.blocked.update(("stdout", "stderr", "combined", self.path))
            offset = cursor
        if not isinstance(offset, int) or offset < 0:
            raise ValueError("Invalid output byte offset")
        if offset > cursor or output in self.blocked:
            self.gap(output)
            return
        data = data[max(0, cursor - offset) :]
        if data:
            stream = (
                sys.stderr if self.path is None and kind == "stderr" else sys.stdout
            )
            stream.buffer.write(data)
            stream.flush()
            self.delivered[output] = cursor + len(data)


def recovery_hint(service, key):
    import shlex

    project = getattr(service, "config", {}).get("project")
    command = "atlas scontrol show job " + shlex.quote(key)
    if project:
        command += " --project " + shlex.quote(project)
    return "Inspect with: " + command


def follow(service, key, path=None):
    from collections import deque

    output = LiveOutput(key, path)
    pending = deque()
    terminating = False
    last_interrupt = None
    last_phase = None
    output_unavailable = False

    def interrupted(sig, frame):
        # Never perform network/storage I/O from a signal handler. A further
        # interrupt during termination exits without waiting for remote cleanup.
        if path is not None or (terminating and sig == signal.SIGINT):
            raise KeyboardInterrupt
        pending.append((sig, time.monotonic()))

    handlers = {
        sig: signal.signal(sig, interrupted)
        for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM)
    }
    try:
        while True:
            job = service.job(key)
            if not job:
                raise AtlasError("Job state is unavailable")
            while pending:
                sig, now = pending.popleft()
                if job["state"] in TERMINAL:
                    continue
                if not job.get("execution_started"):
                    service.cancel(key)
                    print(
                        f"srun: job {key}: queued cancellation requested",
                        file=sys.stderr,
                    )
                    raise KeyboardInterrupt
                if sig in (signal.SIGHUP, signal.SIGTERM):
                    service.signal(key, "KILL")
                    print(f"srun: job {key}: task kill requested", file=sys.stderr)
                    raise KeyboardInterrupt
                if terminating:
                    raise KeyboardInterrupt
                if last_interrupt is not None and now - last_interrupt <= 1:
                    service.signal(key, "INT")
                    terminating = True
                    print(
                        f"srun: job {key}: termination requested; waiting for completion and saving",
                        file=sys.stderr,
                    )
                else:
                    print(
                        f"srun: job {key}: {job['state']}; interrupt again within one second to terminate tasks",
                        file=sys.stderr,
                    )
                last_interrupt = now
            native = None
            if job.get("native_id"):
                try:
                    native = service.core.run(
                        service.config["project"], job["native_id"]
                    )
                    if native.status.state in TERMINAL and job["state"] not in TERMINAL:
                        service.reconcile(only=key)
                        job = service.job(key) or job
                except Exception:
                    pass  # The catalogue may still deliver final state/output.
            if path is None and job["state"] not in TERMINAL:
                if job["state"] == "COMPLETING":
                    phase = "saving workspace"
                elif job.get("execution_started"):
                    phase = "running"
                else:
                    phase = "queued / preparing allocation"
                if phase != last_phase:
                    print(f"srun: job {key}: {phase}", file=sys.stderr)
                    last_phase = phase
            if native is not None:
                try:
                    for event in decode_events(native):
                        output.feed(event)
                    if output_unavailable:
                        print(
                            f"srun: job {key}: output access restored", file=sys.stderr
                        )
                    output_unavailable = False
                except (KeyboardInterrupt, BrokenPipeError):
                    raise
                except Exception:
                    if job["state"] not in TERMINAL and not output_unavailable:
                        print(
                            f"srun: job {key}: output temporarily unavailable; retrying",
                            file=sys.stderr,
                        )
                    output_unavailable = True
            elif (
                job.get("native_id")
                and job["state"] not in TERMINAL
                and not output_unavailable
            ):
                print(
                    f"srun: job {key}: Core temporarily unavailable; following stored job state",
                    file=sys.stderr,
                )
                output_unavailable = True
            if job["state"] in TERMINAL:
                replay_saved(service, job, path, output.delivered)
                if job.get("conflicts"):
                    print("Workspace conflicts require resolution.", file=sys.stderr)
                if job.get("exit_code", 1) and job.get("message"):
                    print(job["state"] + ": " + job["message"], file=sys.stderr)
                if job.get("persistence") == "FAILED":
                    print(
                        "Final workspace save failed; last successful generation: "
                        + str(job.get("generation")),
                        file=sys.stderr,
                    )
                code = job.get("exit_code", 1)
                if path is None and code:
                    print(
                        f"srun: job {key}: {job['state']}, exit status {code}",
                        file=sys.stderr,
                    )
                return code
            time.sleep(2)
    except KeyboardInterrupt:
        print(
            f"srun: client stopped following job {key}; remote completion is not confirmed. "
            + recovery_hint(service, key),
            file=sys.stderr,
        )
        raise
    except Exception as exc:
        # Do not expose SDK request details, which may contain credentials.
        raise AtlasError(
            f"Stopped following job {key} ({type(exc).__name__}); the job may still be running. "
            + recovery_hint(service, key)
        ) from None
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


def replay_saved(service, job, path, delivered):
    """Recover a short job's final output after its native container logs vanish."""
    outputs = {path: path} if path else job.get("foreground_paths", {})
    if not outputs:
        return
    if (job.get("storage") or {}).get("kind") == "shared":
        from slurm_atlas.storage.shared import prepare
        from slurm_atlas.storage.filesystem import open_destination
        import os

        try:
            root = prepare(job["storage"], job["workspace"])
            for stream, saved_path in outputs.items():
                destination = (
                    sys.stderr if path is None and stream == "stderr" else sys.stdout
                )
                descriptor = open_destination(root, saved_path, os.O_RDONLY)
                with os.fdopen(descriptor, "rb") as content:
                    content.seek(delivered.get(stream, 0))
                    shutil.copyfileobj(content, destination.buffer, 1024 * 1024)
                    destination.flush()
            return
        except (AtlasError, OSError):
            print(
                "Shared output recovery requires access to the mounted workspace; inspect logs on the host.",
                file=sys.stderr,
            )
            return
    writer = None
    try:
        writer, head = service.catalogue.begin(job["workspace"])
        files = service.catalogue.manifest(head)["files"]
        for stream, saved_path in outputs.items():
            entry = files.get(saved_path)
            if not entry or entry["type"] != "file":
                raise AtlasError("Saved output content is missing")
            destination = (
                sys.stderr if path is None and stream == "stderr" else sys.stdout
            )
            with tempfile.TemporaryFile() as content:
                if hasattr(service.objects, "download"):
                    service.objects.download(entry["blob"], content)
                else:
                    item = service.objects.get(entry["blob"])
                    if not item:
                        raise AtlasError("Saved output content is missing")
                    content.write(item[0])
                end = content.seek(0, 2)
                if end < delivered.get(stream, 0):
                    raise AtlasError("Saved output is shorter than streamed output")
                content.seek(delivered.get(stream, 0))
                shutil.copyfileobj(content, destination.buffer, 1024 * 1024)
                destination.flush()
                delivered[stream] = end
    except Exception:
        print(
            "Saved output is unavailable; inspect the workspace's retained logs.",
            file=sys.stderr,
        )
    finally:
        if writer:
            try:
                service.catalogue.finish(writer)
            except Exception:
                print(
                    "Unable to release the saved-output read pin; it will expire.",
                    file=sys.stderr,
                )
