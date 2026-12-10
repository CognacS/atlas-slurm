import json
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from slurm_atlas.jobs.runner import run
from slurm_atlas.jobs.script import Request
from slurm_atlas.storage.catalogue import Catalogue
from test_core import MemoryObjects


class RunnerTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("slurm_atlas.jobs.runner.emit")
        self.events = patcher.start()
        self.addCleanup(patcher.stop)

    def test_injected_step_bootstrap_preserves_arguments_and_exit_code(self):
        import os
        import subprocess
        from slurm_atlas.common.bundle import source

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "context.json").write_text(json.dumps({"cpus": 2}))
            bootstrap = root / "bootstrap.py"
            bootstrap.write_text(source({}))
            env = {**os.environ, "ATLAS_RUNTIME_DIR": str(root)}
            command = [sys.executable, "-I", str(bootstrap), "--atlas-step"]
            result = subprocess.run(
                command
                + [
                    sys.executable,
                    "-c",
                    "import sys; print(sys.argv[1]); sys.exit(7)",
                    "two words",
                ],
                env=env,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 7)
            self.assertEqual(result.stdout.strip(), b"two words")
            self.assertEqual(
                json.loads((root / "steps.jsonl").read_text())["exit_code"], 7
            )
            invalid = subprocess.run(
                command + ["-c", "0", "true"], env=env, capture_output=True
            )
            self.assertNotEqual(invalid.returncode, 0)

    def test_clean_interactive_exit_after_cancel_is_not_completed(self):
        """The SSH service can see scancel before the supervisor polls it."""
        import subprocess
        import threading
        from unittest.mock import Mock

        objects = MemoryObjects()
        catalogue = Catalogue(objects)
        catalogue.change(
            lambda state: state["images"].update({"image": {"current": "v1"}})
        )
        workspace = catalogue.workspace("main", "image", True)
        catalogue.change(
            lambda state: state["jobs"].update(
                {"job": {"id": "job", "workspace": workspace, "signals": []}}
            )
        )
        original_popen = subprocess.Popen
        original_thread = threading.Thread

        def delayed_control(*args, **kwargs):
            # Simulate the control thread not reaching its next poll in time.
            if getattr(kwargs.get("target"), "__name__", "") == "control":
                return Mock()
            return original_thread(*args, **kwargs)

        def service_exit(command, **kwargs):
            process = original_popen([sys.executable, "-c", "pass"], **kwargs)
            original_wait = process.wait

            def wait(*args, **options):
                code = original_wait(*args, **options)
                catalogue.change(lambda state: state["jobs"]["job"].update(cancel=True))
                return code

            process.wait = wait
            return process

        with (
            tempfile.TemporaryDirectory() as root,
            patch("slurm_atlas.jobs.runner.object_store", return_value=objects),
            patch(
                "slurm_atlas.jobs.runner.threading.Thread", side_effect=delayed_control
            ),
            patch("slurm_atlas.jobs.runner.subprocess.Popen", side_effect=service_exit),
        ):
            code = run(
                {
                    "id": "job",
                    "workspace": workspace,
                    "root": root,
                    "project": "test",
                    "request": Request().to_dict(),
                    "interactive": {"jump_host": "test-host"},
                    "argv": ["unused"],
                }
            )
        saved = json.loads(objects.get("jobs/job.json")[0])
        self.assertEqual(code, 130)
        self.assertEqual(saved["script_exit"], 0)
        self.assertEqual(saved["state"], "CANCELLED")
        self.assertEqual(saved["exit_code"], 130)

    def test_event_decoding_handles_record_and_chunk_boundaries(self):
        from slurm_atlas.jobs.events import decode

        self.assertEqual(
            list(
                decode(["stamp ATLAS_EV", 'ENT {"seq":1}', 'ATLAS_EVENT {"seq":2}\n'])
            ),
            [{"seq": 1}, {"seq": 2}],
        )

    def test_short_foreground_job_replays_saved_output_without_native_logs(self):
        import io
        from types import SimpleNamespace
        from slurm_atlas.jobs.io import follow

        objects = MemoryObjects()
        c = Catalogue(objects)
        c.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = c.workspace("main", "image", True)
        c.change(
            lambda s: s["jobs"].update(
                {"job": {"id": "job", "workspace": ws, "signals": []}}
            )
        )
        with (
            tempfile.TemporaryDirectory() as root,
            patch("slurm_atlas.jobs.runner.object_store", return_value=objects),
        ):
            self.assertEqual(
                run(
                    {
                        "id": "job",
                        "workspace": ws,
                        "root": root,
                        "project": "test",
                        "request": Request().to_dict(),
                        "argv": [sys.executable, "-c", "print('fast-output')"],
                    }
                ),
                0,
            )
        result = json.loads(objects.get("jobs/job.json")[0])
        service = SimpleNamespace(catalogue=c, objects=objects, job=lambda key: result)
        output = io.BytesIO()
        stdout = SimpleNamespace(buffer=output, flush=lambda: None)
        with patch("sys.stdout", stdout):
            self.assertEqual(follow(service, "job"), 0)
        self.assertEqual(output.getvalue(), b"fast-output\n")

    def test_user_signal_has_shell_exit_status_and_separate_signal(self):
        objects = MemoryObjects()
        c = Catalogue(objects)
        c.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = c.workspace("main", "image", True)
        c.change(
            lambda s: s["jobs"].update(
                {"job": {"id": "job", "workspace": ws, "signals": []}}
            )
        )
        with (
            tempfile.TemporaryDirectory() as root,
            patch("slurm_atlas.jobs.runner.object_store", return_value=objects),
        ):
            code = run(
                {
                    "id": "job",
                    "workspace": ws,
                    "root": root,
                    "project": "test",
                    "request": Request().to_dict(),
                    "argv": [
                        sys.executable,
                        "-c",
                        "import os,signal; os.kill(os.getpid(),signal.SIGTERM)",
                    ],
                }
            )
        self.assertEqual(code, 143)
        result = json.loads(objects.get("jobs/job.json")[0])
        self.assertEqual(result["script_signal"], 15)
        self.assertEqual(result["script_exit"], -15)
        self.assertEqual(result["exit_code"], 143)

    def test_interrupting_queued_foreground_job_cancels_allocation(self):
        import signal
        from types import SimpleNamespace
        from unittest.mock import Mock
        from slurm_atlas.jobs.io import follow

        service = SimpleNamespace(
            job=lambda key: {"state": "PENDING", "execution_started": False},
            cancel=Mock(),
        )

        def interrupt(_):
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)

        with patch("slurm_atlas.jobs.io.time.sleep", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                follow(service, "job")
        service.cancel.assert_called_once_with("job")

    def test_status_write_failure_cannot_skip_final_save(self):
        from slurm_atlas.common.errors import AtlasError

        objects = MemoryObjects()
        c = Catalogue(objects)
        c.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = c.workspace("main", "image", True)
        c.change(
            lambda s: s["jobs"].update(
                {"job": {"id": "job", "workspace": ws, "signals": []}}
            )
        )
        put = objects.put
        failed = []

        def fail_completing(key, data, previous=None):
            if (
                key == "catalogue.json"
                and not failed
                and json.loads(data)["jobs"].get("job", {}).get("state") == "COMPLETING"
            ):
                failed.append(True)
                raise AtlasError("transient status failure")
            return put(key, data, previous)

        with (
            tempfile.TemporaryDirectory() as root,
            patch("slurm_atlas.jobs.runner.object_store", return_value=objects),
            patch.object(objects, "put", side_effect=fail_completing),
        ):
            code = run(
                {
                    "id": "job",
                    "workspace": ws,
                    "root": root,
                    "project": "test",
                    "request": Request().to_dict(),
                    "argv": [
                        sys.executable,
                        "-c",
                        "from pathlib import Path; Path('result').write_text('saved')",
                    ],
                }
            )
        self.assertTrue(failed)
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(objects.get("jobs/job.json")[0])["persistence"], "SAVED"
        )
        self.assertIn("result", c.manifest(c.read()["workspaces"][ws]["head"])["files"])

    def test_unwritable_output_log_stops_workload_instead_of_hanging(self):
        import os
        import time

        objects = MemoryObjects()
        c = Catalogue(objects)
        c.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = c.workspace("main", "image", True)
        c.change(lambda s: s["jobs"].update({"job": {"workspace": ws, "signals": []}}))
        fdopen = os.fdopen

        class FullLog:
            def __init__(self, fd):
                self.stream = fdopen(fd, "wb")

            @property
            def closed(self):
                return self.stream.closed

            def tell(self):
                return 0

            def write(self, data):
                raise OSError(28, "disk full")

            def flush(self):
                pass

            def close(self):
                self.stream.close()

        started = time.monotonic()
        with (
            tempfile.TemporaryDirectory() as root,
            patch("slurm_atlas.jobs.runner.object_store", return_value=objects),
            patch(
                "slurm_atlas.jobs.runner.os.fdopen",
                side_effect=lambda fd, mode: FullLog(fd)
                if mode == "wb"
                else fdopen(fd, mode),
            ),
        ):
            code = run(
                {
                    "id": "job",
                    "workspace": ws,
                    "root": root,
                    "project": "test",
                    "request": Request().to_dict(),
                    "argv": [
                        sys.executable,
                        "-c",
                        "import time; print('output',flush=True); time.sleep(20)",
                    ],
                }
            )
        self.assertEqual(code, 74)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(
            json.loads(objects.get("jobs/job.json")[0])["message"],
            "Cannot write workspace output log",
        )

    def test_real_script_capture_restoration_and_accounting(self):
        objects = MemoryObjects()
        catalogue = Catalogue(objects)
        catalogue.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = catalogue.workspace("main", "image", True)
        for job, script in [
            ("first", "printf first > checkpoint; printf hello; printf problem >&2"),
            ("second", 'test "$(cat checkpoint)" = first; printf second > checkpoint'),
        ]:
            request = Request().to_dict()
            catalogue.change(
                lambda s: s["jobs"].update(
                    {
                        job: {
                            "id": job,
                            "workspace": ws,
                            "state": "PENDING",
                            "request": request,
                            "signals": [],
                        }
                    }
                )
            )
            catalogue.change(
                lambda s: s["workspaces"][ws]["policy"].update(final_retry=0)
            )
            with (
                tempfile.TemporaryDirectory() as root,
                patch("slurm_atlas.jobs.runner.object_store", return_value=objects),
            ):
                code = run(
                    {
                        "id": job,
                        "workspace": ws,
                        "root": root,
                        "project": "test",
                        "request": request,
                        "script": "#!/bin/bash\nset -eu\n" + script + "\n",
                    }
                )
            self.assertEqual(code, 0)
            result = json.loads(objects.get("jobs/" + job + ".json")[0])
            self.assertEqual(result["persistence"], "SAVED")
            head = catalogue.manifest(catalogue.read()["workspaces"][ws]["head"])
            blob = head["files"]["checkpoint"]["blob"]
            self.assertEqual(objects.get(blob)[0], job.encode())

    def test_startup_conflict_runs_no_user_code(self):
        objects = MemoryObjects()
        catalogue = Catalogue(objects)
        catalogue.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = catalogue.workspace("main", "image", True)
        head = catalogue.save_manifest(
            {}, {"file": {"base": {}, "variants": {"a": {}, "b": {}}}}
        )
        catalogue.change(lambda s: s["workspaces"][ws].update(head=head))
        catalogue.change(
            lambda s: s["jobs"].update({"job": {"workspace": ws, "signals": []}})
        )
        with (
            tempfile.TemporaryDirectory() as root,
            patch("slurm_atlas.jobs.runner.object_store", return_value=objects),
        ):
            code = run(
                {
                    "id": "job",
                    "workspace": ws,
                    "root": root,
                    "project": "test",
                    "request": Request().to_dict(),
                    "script": "#!/bin/bash\ntouch should-not-exist\n",
                }
            )
            self.assertFalse((Path(root) / "should-not-exist").exists())
        self.assertNotEqual(code, 0)
        self.assertEqual(catalogue.read()["workspaces"][ws]["head"], head)

    def test_successful_script_failed_final_save_returns_persistence_error(self):
        from slurm_atlas.common.errors import AtlasError

        objects = MemoryObjects()
        catalogue = Catalogue(objects)
        catalogue.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = catalogue.workspace("main", "image", True)
        catalogue.change(
            lambda s: s["jobs"].update({"job": {"workspace": ws, "signals": []}})
        )
        catalogue.change(lambda s: s["workspaces"][ws]["policy"].update(final_retry=0))
        with (
            tempfile.TemporaryDirectory() as root,
            patch("slurm_atlas.jobs.runner.object_store", return_value=objects),
            patch(
                "slurm_atlas.storage.catalogue.Catalogue.publish",
                side_effect=AtlasError("offline"),
            ),
        ):
            code = run(
                {
                    "id": "job",
                    "workspace": ws,
                    "root": root,
                    "project": "test",
                    "request": Request().to_dict(),
                    "argv": [sys.executable, "-c", "pass"],
                }
            )
        self.assertEqual(code, 74)
        final = json.loads(objects.get("jobs/job.json")[0])
        self.assertEqual(final["script_exit"], 0)
        self.assertEqual(final["persistence"], "FAILED")

    def test_final_save_after_execution_does_not_become_timeout(self):
        import time

        objects = MemoryObjects()
        catalogue = Catalogue(objects)
        catalogue.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = catalogue.workspace("main", "image", True)
        catalogue.change(
            lambda s: s["jobs"].update({"job": {"workspace": ws, "signals": []}})
        )
        publish = Catalogue.publish

        def slow_save(self, *args, **kwargs):
            time.sleep(1.2)
            return publish(self, *args, **kwargs)

        with (
            tempfile.TemporaryDirectory() as root,
            patch("slurm_atlas.jobs.runner.object_store", return_value=objects),
            patch.object(Catalogue, "publish", slow_save),
        ):
            code = run(
                {
                    "id": "job",
                    "workspace": ws,
                    "root": root,
                    "project": "test",
                    "request": Request(seconds=1).to_dict(),
                    "argv": [sys.executable, "-c", "pass"],
                }
            )
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(objects.get("jobs/job.json")[0])["state"], "COMPLETED"
        )

    def test_cancel_resumes_stopped_workload_and_saves_term_checkpoint(self):
        self.verify_stopped_workload_termination("cancel")

    def test_foreground_interrupt_terminates_int_ignoring_workload_and_saves(self):
        self.verify_stopped_workload_termination("INT")

    def verify_stopped_workload_termination(self, action):
        import threading

        objects = MemoryObjects()
        catalogue = Catalogue(objects)
        catalogue.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        workspace = catalogue.workspace("main", "image", True)
        catalogue.change(
            lambda s: s["jobs"].update(
                {"job": {"id": "job", "workspace": workspace, "signals": []}}
            )
        )
        done = threading.Event()
        with tempfile.TemporaryDirectory() as root:

            def cancel_when_ready():
                while not done.wait(0.01):
                    if (Path(root) / "ready").exists():

                        def mark(s):
                            job = s["jobs"]["job"]
                            if action == "cancel":
                                job["cancel"] = True
                            else:
                                job["signals"].append({"seq": 1, "action": action})

                        catalogue.change(mark)
                        return

            cancellation = threading.Thread(target=cancel_when_ready, daemon=True)
            cancellation.start()
            try:
                with patch(
                    "slurm_atlas.jobs.runner.object_store", return_value=objects
                ):
                    run(
                        {
                            "id": "job",
                            "workspace": workspace,
                            "root": root,
                            "project": "test",
                            "request": Request(seconds=10).to_dict(),
                            "argv": [
                                sys.executable,
                                "-c",
                                (
                                    "import os, signal, sys, time; from pathlib import Path; "
                                    "signal.signal(signal.SIGTERM, lambda *_: "
                                    "(Path('checkpoint').write_text('final'), sys.exit(0))); "
                                    "signal.signal(signal.SIGINT, signal.SIG_IGN); "
                                    "Path('ready').write_text('ready'); "
                                    "os.kill(os.getpid(), signal.SIGSTOP); time.sleep(20)"
                                ),
                            ],
                        }
                    )
            finally:
                done.set()
                cancellation.join(timeout=1)
        result = json.loads(objects.get("jobs/job.json")[0])
        self.assertEqual(result["state"], "CANCELLED")
        self.assertEqual(result["persistence"], "SAVED")
        manifest = catalogue.manifest(catalogue.read()["workspaces"][workspace]["head"])
        self.assertEqual(
            objects.get(manifest["files"]["checkpoint"]["blob"])[0], b"final"
        )

    def test_pre_execution_cancellation_preserves_identity(self):
        objects = MemoryObjects()
        catalogue = Catalogue(objects)
        catalogue.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = catalogue.workspace("main", "image", True)
        catalogue.change(
            lambda s: s["jobs"].update(
                {"job": {"id": "job", "workspace": ws, "cancel": True, "signals": []}}
            )
        )
        with (
            tempfile.TemporaryDirectory() as root,
            patch("slurm_atlas.jobs.runner.object_store", return_value=objects),
        ):
            code = run(
                {
                    "id": "job",
                    "workspace": ws,
                    "root": root,
                    "project": "test",
                    "request": Request().to_dict(),
                    "argv": ["false"],
                }
            )
        self.assertEqual(code, 130)
        self.assertEqual(json.loads(objects.get("jobs/job.json")[0])["workspace"], ws)

    def test_busy_final_capture_never_publishes_partial_generation(self):
        objects = MemoryObjects()
        catalogue = Catalogue(objects)
        catalogue.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = catalogue.workspace("main", "image", True)
        catalogue.change(
            lambda s: s["jobs"].update({"job": {"workspace": ws, "signals": []}})
        )
        catalogue.change(lambda s: s["workspaces"][ws]["policy"].update(final_retry=0))
        with (
            tempfile.TemporaryDirectory() as root,
            patch("slurm_atlas.jobs.runner.object_store", return_value=objects),
            patch("slurm_atlas.jobs.runner.capture", return_value=({}, ["changing"])),
            patch.object(Catalogue, "publish") as publish,
        ):
            code = run(
                {
                    "id": "job",
                    "workspace": ws,
                    "root": root,
                    "project": "test",
                    "request": Request().to_dict(),
                    "argv": [sys.executable, "-c", "pass"],
                }
            )
        self.assertEqual(code, 74)
        publish.assert_not_called()

    def test_timeout_does_not_wait_for_control_storage_poll(self):
        import time

        objects = MemoryObjects()
        catalogue = Catalogue(objects)
        catalogue.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = catalogue.workspace("main", "image", True)
        catalogue.change(
            lambda s: s["jobs"].update({"job": {"workspace": ws, "signals": []}})
        )
        catalogue.change(lambda s: s["workspaces"][ws]["policy"].update(final_retry=0))
        start = time.monotonic()
        with (
            tempfile.TemporaryDirectory() as root,
            patch("slurm_atlas.jobs.runner.object_store", return_value=objects),
        ):
            code = run(
                {
                    "id": "job",
                    "workspace": ws,
                    "root": root,
                    "project": "test",
                    "request": Request(seconds=1).to_dict(),
                    "argv": ["/bin/sleep", "20"],
                }
            )
        self.assertEqual(code, 124)
        self.assertLess(time.monotonic() - start, 4)
