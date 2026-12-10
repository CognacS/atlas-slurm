"""Remote container runner. Only CLI-owned code/config is injected at submission."""

from __future__ import annotations

import argparse
import base64
import fcntl
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.events import emit
from slurm_atlas.storage.filesystem import capture, restore, open_destination
from slurm_atlas.jobs.script import destinations as log_destinations
from slurm_atlas.storage.store import S3Objects, encoded
from slurm_atlas.storage.catalogue import Catalogue


def shell_exit_code(returncode):
    """Convert subprocess signal results to the exit status a shell reports."""
    return 128 - returncode if returncode < 0 else returncode


def step(argv):
    """Present supported in-allocation errors without a Python traceback."""
    try:
        return run_step(argv)
    except FileNotFoundError:
        print("srun: executable or allocation context not found", file=sys.stderr)
        return 127
    except PermissionError:
        print(
            "srun: executable or allocation context is not accessible", file=sys.stderr
        )
        return 126
    except (AtlasError, OSError, ValueError, KeyError) as exc:
        print("srun: " + str(exc), file=sys.stderr)
        return 2


def run_step(argv):
    """Execute a sequential command within its parent job allocation."""
    p = argparse.ArgumentParser(prog="srun", allow_abbrev=False)
    p.add_argument(
        "--pty", action="store_true", help="Use the allocation's existing terminal"
    )
    p.add_argument("-n", "--ntasks", type=int, default=1)
    p.add_argument("-N", "--nodes", type=int, default=1)
    p.add_argument("-c", "--cpus-per-task", type=int)
    p.add_argument("command", nargs=argparse.REMAINDER)
    a = p.parse_args(argv)
    runtime = Path(os.environ["ATLAS_RUNTIME_DIR"])
    context = json.loads((runtime / "context.json").read_text())
    if (
        a.ntasks != 1
        or a.nodes != 1
        or (a.cpus_per_task is not None and not 0 < a.cpus_per_task <= context["cpus"])
    ):
        raise AtlasError("Step exceeds the parent single-task allocation")
    command = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not command:
        raise AtlasError("srun requires a command")
    with (runtime / "step.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise AtlasError("Parallel steps are deferred") from exc
        # All managed steps inherit the parent job group; no nested Atlas request.
        result = subprocess.run(command)
        with (runtime / "steps.jsonl").open("a") as log:
            log.write(
                json.dumps(
                    {
                        "argv": command,
                        "exit_code": shell_exit_code(result.returncode),
                        "signal": -result.returncode if result.returncode < 0 else None,
                        "time": time.time(),
                    }
                )
                + "\n"
            )
        return shell_exit_code(result.returncode)


def object_store(config):
    from slurm_atlas.storage.credentials import sdk_client

    return S3Objects(sdk_client(renew_role=True), config["bucket"], config["prefix"])


def run(config):
    """Restore, execute and save one job; report workload and save results separately."""
    started = time.monotonic()
    request = config["request"]
    root = Path(config.get("root", "/workspace"))
    shared = (config.get("storage") or {}).get("kind") == "shared"
    objects = object_store(config)
    catalogue = Catalogue(objects)
    job_id = config["id"]
    workspace = config["workspace"]
    if config.get("mode") == "probe":
        if root.exists() and any(root.iterdir()):
            raise AtlasError(
                "Image has files in reserved workspace directory; install image code outside "
                + str(root)
            )
        objects.put(
            "probes/" + job_id,
            encoded(
                {"ok": True, "python": sys.version, "bash": Path("/bin/bash").exists()}
            ),
        )
        return 0
    state = catalogue.read()
    policy = state["workspaces"][workspace]["policy"]
    stopping = threading.Event()
    # The workload timer stops at process exit. Final persistence has its own
    # retry budget and must not turn a completed workload into a timeout.
    execution_done = threading.Event()
    cause_lock = threading.Lock()
    shutdown = threading.Event()
    periodic_stop = threading.Event()
    save_lock = threading.Lock()
    log_lock = threading.Lock()
    cause = [None]
    last_local = [{}]
    restored = [False]
    writer = [None]
    process = [None]
    last_save = [None]
    persistence = [None]
    stream_queue = queue.Queue(maxsize=256)
    logs = {}
    foreground_paths = {}
    sequence = [0]
    gap = [False]
    threads = []
    sender = None
    initial_signals = {
        s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    }

    def request_stop(reason):
        with cause_lock:
            if not execution_done.is_set():
                cause[0] = cause[0] or reason
                stopping.set()

    def stop(signum=None, frame=None):
        request_stop("CANCELLED")

    for sig in initial_signals:
        signal.signal(sig, stop)

    def record(fields):
        def op(s):
            if job_id in s["jobs"]:
                s["jobs"][job_id].update(fields)

        catalogue.change(op)

    def control():
        seen = 0
        while not shutdown.is_set():
            if request["seconds"] and time.monotonic() - started >= request["seconds"]:
                request_stop("TIMEOUT")
            try:
                s = catalogue.read()
                job = s["jobs"].get(job_id)
                if job is None or job.get("fenced") or job.get("cancel"):
                    request_stop("CANCELLED")
                if writer[0]:
                    catalogue.renew(writer[0])
                for action in (job or {}).get("signals", []):
                    if (
                        action["seq"] > seen
                        and process[0] is not None
                        and not execution_done.is_set()
                        and process[0].poll() is None
                    ):
                        os.killpg(
                            process[0].pid,
                            signal.SIGINT
                            if action["action"] == "INT"
                            else signal.SIGKILL,
                        )
                        if action["action"] == "INT":
                            # Slurm double-interrupt starts termination even if
                            # user code traps INT; the main loop resumes/TERMs
                            # the group and enforces the existing kill grace.
                            request_stop("CANCELLED")
                        seen = action["seq"]
                        record({"signal_ack": seen})
            except Exception:
                pass  # Timer stays local; transient control/storage failures do not kill training.
            shutdown.wait(5)

    def save(final=False):
        """Compare against our own last capture, never another writer's head."""
        if not restored[0] or shared:
            return
        with save_lock:
            if not final and periodic_stop.is_set():
                return
            files, busy = capture(root, catalogue, writer[0], last_local[0])
            if final and busy:
                raise AtlasError("Final capture has changing files: " + ", ".join(busy))
            key, conflicts = catalogue.publish(
                workspace, writer[0], last_local[0], files
            )
            last_local[0] = files
            last_save[0] = key
            record(
                {
                    "last_save": time.time(),
                    "generation": key,
                    "conflicts": conflicts,
                    "busy_files": busy,
                    "save_error": None,
                }
            )

    def periodic():
        while not periodic_stop.wait(policy["save_interval"]):
            try:
                save()
            except Exception as exc:
                if periodic_stop.is_set():
                    return
                try:
                    record({"save_error": type(exc).__name__})
                except Exception:
                    pass

    def transmit():
        while not shutdown.is_set() or not stream_queue.empty():
            try:
                event = stream_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            emit(event)

    def drain(pipe, kind, destination):
        nonlocal message
        while chunk := os.read(pipe.fileno(), 4096):
            with log_lock:
                offset = None
                if destination:
                    stream = logs[destination]
                    if stream.closed:
                        gap[0] = True
                        continue
                    try:
                        offset = stream.tell()
                        stream.write(chunk)
                        stream.flush()
                    except OSError:
                        # Keep draining until the supervisor stops the workload;
                        # an unwritable log must not deadlock a full stdout pipe.
                        message = "Cannot write workspace output log"
                        gap[0] = True
                        request_stop("ERROR")
                sequence[0] += 1
                event = {
                    "v": 1,
                    "job": job_id,
                    "stream": kind,
                    "path": None if kind in foreground_paths else destination,
                    "saved_path": destination,
                    "offset": offset,
                    "seq": sequence[0],
                    "data": base64.b64encode(chunk).decode(),
                }
            try:
                stream_queue.put_nowait(event)
            except queue.Full:
                gap[0] = True
        pipe.close()

    code = 1
    message = None
    script_code = None
    watchdog = threading.Thread(target=control, daemon=True)
    watchdog.start()
    if request["seconds"]:

        def deadline():
            if not shutdown.wait(
                max(0, request["seconds"] - (time.monotonic() - started))
            ):
                request_stop("TIMEOUT")

        threading.Thread(target=deadline, daemon=True).start()
    try:
        if job_id not in state["jobs"]:
            request_stop("CANCELLED")
            raise AtlasError("Job intent was retired before startup")
        native = state["jobs"][job_id].get("native_limit")
        if native is None and state["jobs"][job_id].get("native_id"):
            try:
                from slurm_atlas.backend.core import Core

                raw = (
                    Core()
                    .run(config["project"], state["jobs"][job_id]["native_id"])
                    .to_dict()
                )
                native = (
                    raw.get("status", {})
                    .get("k8s", {})
                    .get("job", {})
                    .get("spec", {})
                    .get("activeDeadlineSeconds")
                )
                record({"native_limit": native})
            except Exception:
                pass
        if native and request["seconds"] and native < request["seconds"]:
            if config.get("interactive"):
                request["seconds"] = native
                record({"request": request})
            else:
                raise AtlasError("Requested time exceeds verified native job limit")

        def admission(s):
            job = s["jobs"].get(job_id)
            if job is None or job.get("fenced") or job.get("cancel"):
                request_stop("CANCELLED")
                raise AtlasError("Job cancelled before startup")
            head = s["workspaces"][workspace]["head"]
            if catalogue.manifest(head)["conflicts"]:
                raise AtlasError("WORKSPACE_CONFLICT")
            return head

        # Recheck at remote startup: another job may have published conflicts
        # while this job was waiting in the Atlas queue.
        head = catalogue.change(admission)
        writer[0], head = catalogue.begin(workspace, job_id)
        manifest = catalogue.manifest(head)
        if manifest["conflicts"]:
            raise AtlasError("WORKSPACE_CONFLICT")
        if shared:
            from slurm_atlas.storage.shared import prepare

            prepare(config["storage"], workspace)
        else:
            restore(root, manifest, objects, stopping.is_set)
        from slurm_atlas.storage.shared import execution_directory

        cwd = execution_directory(root, config.get("cwd", root))
        last_local[0] = manifest["files"]
        restored[0] = True
        if stopping.is_set():
            raise AtlasError("Job stopped during restoration")
        with tempfile.TemporaryDirectory(prefix="atlas-runtime-") as runtime_name:
            runtime = Path(runtime_name)
            (runtime / "context.json").write_text(json.dumps(request))
            shim = runtime / "srun"
            shim.write_text(
                "#!/bin/bash\nexec "
                + sys.executable
                + ' -I /shared/atlas_bootstrap.py --atlas-step "$@"\n'
            )
            shim.chmod(0o755)
            atlas_shim = runtime / "atlas"
            atlas_shim.write_text(
                '#!/bin/bash\nif [ "$1" != srun ]; then echo "Only atlas srun is available inside an allocation" >&2; exit 2; fi\nshift\nexec '
                + sys.executable
                + ' -I /shared/atlas_bootstrap.py --atlas-step "$@"\n'
            )
            atlas_shim.chmod(0o755)
            script = runtime / "batch.sh"
            if "script" in config:
                script.write_text(config["script"])
                script.chmod(0o700)

            def start_gate(s):
                j = s["jobs"].get(job_id)
                if j is None or j.get("cancel") or j.get("fenced") or stopping.is_set():
                    request_stop("CANCELLED")
                    raise AtlasError("Cancelled before execution")
                j.update(state="RUNNING", started=time.time(), execution_started=True)

            # Close the cancellation race between restoration and user code.
            catalogue.change(start_gate)
            destinations = log_destinations(
                request,
                job_id,
                str(root),
                "script" in config,
                str(Path(cwd).resolve().relative_to(Path(root).resolve())),
            )
            # Keep unredirected foreground output as ordinary workspace logs too.
            # Core may remove finished container logs before a polling client sees
            # a short job; these files let it replay the missing final bytes.
            for kind in ("stdout", "stderr"):
                if kind not in destinations:
                    foreground_paths[kind] = str(
                        Path(cwd).resolve().relative_to(Path(root).resolve())
                        / f".atlas-{kind}-{job_id}.log"
                    )
            destinations.update(foreground_paths)
            if destinations:
                for path in set(destinations.values()):
                    fd = open_destination(
                        root, path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644
                    )
                    logs[path] = os.fdopen(fd, "wb")
                record(
                    {
                        "output_paths": destinations,
                        "foreground_paths": foreground_paths,
                        "log_created": time.time(),
                    }
                )
            combined = bool(
                destinations.get("stdout")
                and destinations.get("stdout") == destinations.get("stderr")
            )
            env = dict(os.environ)
            env.update(
                ATLAS_RUNTIME_DIR=str(runtime),
                ATLAS_JOB_ID=job_id,
                SLURM_JOB_ID=job_id,
                SLURM_CPUS_PER_TASK=str(request["cpus"]),
                SLURM_NTASKS="1",
                SLURM_SUBMIT_DIR=str(cwd),
                SLURM_JOB_NAME=request["name"],
                PATH=str(runtime) + os.pathsep + env.get("PATH", ""),
            )
            if config.get("home"):
                from slurm_atlas.hosts.user_home import prepare
                from digitalhub.stores.client.common.config import get_client_config

                user_home = prepare(root, config["home"])
                if shared and config.get("workspace_name"):
                    from slurm_atlas.hosts.paths import aliases

                    readable_root, user_home = aliases(
                        config["storage"],
                        config["image"],
                        config["workspace_name"],
                        config["owner"],
                    )
                    readable_cwd = readable_root / Path(cwd).resolve().relative_to(
                        root.resolve()
                    )
                    env["PWD"] = str(readable_cwd)
                    env["SLURM_SUBMIT_DIR"] = str(readable_cwd)
                env["DH_CONFIG"] = str(get_client_config().config_ini_path)
                env["DOTENV_WRITE"] = "false"
                env["HOME"] = str(user_home)
                env["PATH"] = (
                    str(runtime)
                    + os.pathsep
                    + str(user_home / ".local/bin")
                    + os.pathsep
                    + os.environ.get("PATH", "")
                )
            command = config.get("argv") or [
                str(script),
                *config.get("script_args", []),
            ]
            if config.get("interactive"):
                command = [
                    sys.executable,
                    "-I",
                    "/shared/atlas_bootstrap.py",
                    "--atlas-interactive",
                ]
            from slurm_atlas.jobs.environment import apply

            env, command = apply(root, config.get("workload_environment"), env, command)
            process[0] = subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT if combined else subprocess.PIPE,
                start_new_session=True,
            )
            pipes = [("combined" if combined else "stdout", process[0].stdout)]
            if not combined:
                pipes.append(("stderr", process[0].stderr))
            if combined:
                destinations["combined"] = destinations["stdout"]
            for kind, pipe in pipes:
                t = threading.Thread(
                    target=drain, args=(pipe, kind, destinations.get(kind)), daemon=True
                )
                t.start()
                threads.append(t)
            sender = threading.Thread(target=transmit, daemon=True)
            sender.start()
            saver = threading.Thread(target=periodic, daemon=True)
            saver.start()
            while process[0].poll() is None:
                if stopping.wait(0.2):
                    try:
                        # Resume stopped processes so they can handle TERM.
                        os.killpg(process[0].pid, signal.SIGCONT)
                        os.killpg(process[0].pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        process[0].wait(timeout=30)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(process[0].pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    break
            script_code = process[0].wait()
            if config.get("interactive"):
                # The SSH service polls cancellation more often than this
                # supervisor. It can exit cleanly before the control thread sees
                # scancel; recheck before committing a successful completion.
                current = catalogue.read()["jobs"].get(job_id)
                if current is None or current.get("cancel") or current.get("fenced"):
                    request_stop("CANCELLED")
            execution_done.set()
            periodic_stop.set()
            # Finish an in-flight periodic save before the final capture. The
            # guard inside save_lock also rejects a saver that woke up late.
            saver.join()
            # End any background descendants left by the completed batch shell.
            try:
                os.killpg(process[0].pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            end = time.monotonic() + 30
            for t in threads:
                t.join(timeout=max(0, end - time.monotonic()))
            if any(t.is_alive() for t in threads):
                try:
                    os.killpg(process[0].pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                for t in threads:
                    t.join(timeout=5)
            with log_lock:
                for stream in logs.values():
                    stream.close()
            try:
                record(
                    {
                        "state": "COMPLETING",
                        "script_exit": script_code,
                        "cause": cause[0],
                        "live_gap": gap[0],
                    }
                )
            except Exception:
                pass  # Status reporting must not bypass final persistence retries.
            # Keep the allocation alive for bounded persistence retries after
            # the workload exits. Native platform deadlines still apply.
            until = time.monotonic() + policy["final_retry"]
            while True:
                try:
                    save(final=True)
                    persistence[0] = "SHARED" if shared else "SAVED"
                    break
                except Exception:
                    persistence[0] = "FAILED"
                    if time.monotonic() >= until:
                        break
                    time.sleep(min(5, max(0, until - time.monotonic())))
            code = (
                script_code
                if script_code
                else (74 if persistence[0] == "FAILED" else 0)
            )
            if cause[0]:
                code = {"TIMEOUT": 124, "CANCELLED": 130}.get(cause[0], 74)
    except Exception as exc:
        message = str(exc)
        cause[0] = cause[0] or (
            "WORKSPACE_CONFLICT"
            if str(exc) == "WORKSPACE_CONFLICT"
            else "STARTUP_ERROR"
        )
        emit({"job": job_id, "stream": "runner", "error": str(exc)})
        code = 124 if cause[0] == "TIMEOUT" else 130 if cause[0] == "CANCELLED" else 1
    finally:
        code = shell_exit_code(code)
        execution_done.set()
        periodic_stop.set()
        shutdown.set()
        with log_lock:
            for stream in logs.values():
                stream.close()
        if sender is not None:
            sender.join(timeout=2)
            if sender.is_alive():
                gap[0] = True
        for sig, handler in initial_signals.items():
            signal.signal(sig, handler)
        if writer[0]:
            try:
                catalogue.finish(writer[0])
            except Exception:
                pass
        try:
            try:
                final = {
                    **state["jobs"].get(job_id, {}),
                    **catalogue.read()["jobs"].get(job_id, {}),
                }
            except Exception:
                final = dict(state["jobs"].get(job_id, {}))
            final.update(
                state=cause[0] or ("COMPLETED" if code == 0 else "ERROR"),
                exit_code=code,
                script_exit=script_code,
                persistence=persistence[0],
                finished=time.time(),
                message=message,
                live_gap=gap[0],
            )
            final["script_signal"] = (
                -script_code if script_code is not None and script_code < 0 else None
            )
            emit({"type": "outcome", "job": job_id, "outcome": final})
            objects.put("jobs/" + job_id + ".json", encoded(final))
            catalogue.change(lambda s: s["jobs"].pop(job_id, None))
        except Exception:
            pass  # Native-state reconciliation is the recovery path.
    return code
