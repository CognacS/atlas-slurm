"""Foreground UX, interrupt timing and byte-accurate output recovery."""

import base64
import io
import signal
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from slurm_atlas.cli.app import parser, request
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.io import LiveOutput, follow
from slurm_atlas.jobs.runner import step


class Capture(io.StringIO):
    def __init__(self):
        super().__init__()
        self.buffer = io.BytesIO()


def event(seq, offset, data, stream="stdout", **extra):
    return {
        "seq": seq,
        "offset": offset,
        "data": base64.b64encode(data).decode(),
        "stream": stream,
        **extra,
    }


def service_for(job, files=None):
    service = SimpleNamespace(
        job=Mock(return_value=job),
        core=Mock(),
        catalogue=Mock(),
        config={"project": "test"},
        signal=Mock(),
        cancel=Mock(),
        reconcile=Mock(),
    )
    service.core.run.return_value.status.state = "RUNNING"
    service.catalogue.begin.return_value = ("pin", "head")
    files = files or {}
    service.catalogue.manifest.return_value = {
        "files": {p: {"type": "file", "blob": p} for p in files}
    }
    service.objects = SimpleNamespace(get=lambda key: (files[key], "etag"))
    return service


class ForegroundTests(unittest.TestCase):
    def setUp(self):
        self.stdout, self.stderr = Capture(), Capture()
        for name, stream in (("stdout", self.stdout), ("stderr", self.stderr)):
            patcher = patch("sys." + name, stream)
            patcher.start()
            self.addCleanup(patcher.stop)

    def terminal(self, **extra):
        return {
            "state": "COMPLETED",
            "execution_started": True,
            "native_id": "native",
            "exit_code": 0,
            "workspace": "workspace",
            "foreground_paths": {"stdout": "log"},
            **extra,
        }

    def test_middle_gap_is_recovered_in_order_without_duplicates(self):
        service = service_for(self.terminal(), {"log": b"AABBCC"})
        with patch(
            "slurm_atlas.jobs.io.decode_events",
            return_value=[event(1, 0, b"AA"), event(3, 4, b"CC")],
        ):
            self.assertEqual(follow(service, "job"), 0)
        self.assertEqual(self.stdout.buffer.getvalue(), b"AABBCC")
        self.assertIn("gap", self.stderr.getvalue())

    def test_overlapping_offsets_and_repeated_sequences_are_not_duplicated(self):
        output = LiveOutput("job", None)
        for item in [event(1, 0, b"AB"), event(1, 0, b"AB"), event(2, 1, b"BC")]:
            output.feed(item)
        self.assertEqual(self.stdout.buffer.getvalue(), b"ABC")

    def test_gap_is_per_stream_and_stderr_continues(self):
        output = LiveOutput("job", None)
        for item in [
            event(1, 0, b"AA"),
            event(3, 4, b"CC"),
            event(4, 0, b"error", "stderr"),
        ]:
            output.feed(item)
        self.assertEqual(self.stdout.buffer.getvalue(), b"AA")
        self.assertEqual(self.stderr.buffer.getvalue(), b"error")

    def test_other_job_and_redirected_events_are_ignored(self):
        output = LiveOutput("job", None)
        output.feed(event(1, 0, b"foreign", job="other"))
        output.feed(event(1, 0, b"redirected", path="file"))
        output.feed(event(2, 0, b"visible"))
        self.assertEqual(self.stdout.buffer.getvalue(), b"visible")

    def test_legacy_sequence_gap_waits_for_saved_recovery(self):
        first, later = event(1, 0, b"AA"), event(3, 4, b"CC")
        first.pop("offset")
        later.pop("offset")
        service = service_for(self.terminal(), {"log": b"AABBCC"})
        with patch("slurm_atlas.jobs.io.decode_events", return_value=[first, later]):
            follow(service, "job")
        self.assertEqual(self.stdout.buffer.getvalue(), b"AABBCC")

    def test_combined_file_tail_uses_one_contiguous_offset(self):
        job = self.terminal(foreground_paths={})
        service = service_for(job, {"combined": b"outERR"})
        events = [
            event(1, 0, b"out", saved_path="combined"),
            event(3, 3, b"ERR", "stderr", saved_path="combined"),
        ]
        with patch("slurm_atlas.jobs.io.decode_events", return_value=events):
            follow(service, "job", "combined")
        self.assertEqual(self.stdout.buffer.getvalue(), b"outERR")
        self.assertEqual(self.stderr.buffer.getvalue(), b"")

    def test_script_failure_code_is_preserved(self):
        service = service_for(
            self.terminal(exit_code=7, foreground_paths={}, native_id=None)
        )
        self.assertEqual(follow(service, "job"), 7)
        self.assertIn("exit status 7", self.stderr.getvalue())

    def test_final_save_failure_remains_nonzero(self):
        service = service_for(
            self.terminal(
                exit_code=74, persistence="FAILED", foreground_paths={}, native_id=None
            )
        )
        self.assertEqual(follow(service, "job"), 74)
        self.assertIn("Final workspace save failed", self.stderr.getvalue())

    def test_one_native_read_per_iteration_and_targeted_reconciliation(self):
        active = self.terminal(state="RUNNING", foreground_paths={})
        finished = self.terminal(foreground_paths={})
        service = service_for(active)
        service.core.run.return_value.status.state = "COMPLETED"
        service.job.side_effect = [active, finished]
        with patch("slurm_atlas.jobs.io.decode_events", return_value=[]):
            follow(service, "job")
        service.core.run.assert_called_once_with("test", "native")
        service.reconcile.assert_called_once_with(only="job")

    def interrupt_case(self, times, queued=False, third=False):
        job = self.terminal(
            state="PENDING" if queued else "RUNNING",
            native_id=None,
            foreground_paths={},
            execution_started=not queued,
        )
        service = service_for(job)
        presses = iter(times)

        def sleep(_):
            try:
                next(presses)
            except StopIteration:
                job["state"] = "COMPLETED"
                return
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)

        with (
            patch("slurm_atlas.jobs.io.time.sleep", side_effect=sleep),
            patch("slurm_atlas.jobs.io.time.monotonic", side_effect=times),
        ):
            if queued or third:
                with self.assertRaises(KeyboardInterrupt):
                    follow(service, "job")
            else:
                self.assertEqual(follow(service, "job"), 0)
        return service

    def test_separated_interrupts_only_show_status(self):
        service = self.interrupt_case([0, 2, 4])
        service.signal.assert_not_called()
        self.assertEqual(self.stderr.getvalue().count("interrupt again"), 3)

    def test_double_interrupt_requests_termination_then_waits(self):
        service = self.interrupt_case([0, 0.5])
        service.signal.assert_called_once_with("job", "INT")
        self.assertIn("waiting for completion", self.stderr.getvalue())

    def test_third_interrupt_during_termination_exits(self):
        service = self.interrupt_case([0, 0.5, 0.6], third=True)
        service.signal.assert_called_once_with("job", "INT")
        self.assertIn("remote completion is not confirmed", self.stderr.getvalue())

    def test_queued_interrupt_requests_cancel(self):
        service = self.interrupt_case([0], queued=True)
        service.cancel.assert_called_once_with("job")
        service.signal.assert_not_called()

    def test_signal_arrival_times_are_preserved_while_backend_is_busy(self):
        job = self.terminal(state="RUNNING", native_id=None, foreground_paths={})
        service = service_for(job)

        sent = []

        def sleep(_):
            if sent:
                return
            sent.append(True)
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
            service.job.side_effect = [job, {**job, "state": "COMPLETED"}]

        with (
            patch("slurm_atlas.jobs.io.time.sleep", side_effect=sleep),
            patch("slurm_atlas.jobs.io.time.monotonic", side_effect=[0, 2]),
        ):
            follow(service, "job")
        service.signal.assert_not_called()

    def test_tail_interrupt_does_not_cancel_training(self):
        service = service_for(self.terminal(state="RUNNING", native_id=None))
        with patch(
            "slurm_atlas.jobs.io.time.sleep",
            side_effect=lambda _: signal.getsignal(signal.SIGINT)(signal.SIGINT, None),
        ):
            with self.assertRaises(KeyboardInterrupt):
                follow(service, "job", "log")
        service.cancel.assert_not_called()
        service.signal.assert_not_called()

    def test_catalogue_failure_has_recovery_hint_without_raw_error(self):
        service = service_for({})
        service.job.side_effect = OSError("private request credentials")
        with self.assertRaises(AtlasError) as raised:
            follow(service, "job")
        self.assertIn(
            "atlas scontrol show job job --project test", str(raised.exception)
        )
        self.assertIn("may still be running", str(raised.exception))
        self.assertNotIn("credentials", str(raised.exception))

    def test_progress_changes_are_not_repeated_or_written_to_stdout(self):
        jobs = [
            self.terminal(
                state=s,
                execution_started=s != "PENDING",
                native_id=None,
                foreground_paths={},
            )
            for s in ("PENDING", "PENDING", "RUNNING", "COMPLETING", "COMPLETED")
        ]
        service = service_for({})
        service.job.side_effect = jobs
        with patch("slurm_atlas.jobs.io.time.sleep"):
            follow(service, "job")
        self.assertEqual(self.stderr.getvalue().count("queued / preparing"), 1)
        self.assertEqual(self.stderr.getvalue().count(": running"), 1)
        self.assertEqual(self.stderr.getvalue().count("saving workspace"), 1)
        self.assertEqual(self.stdout.buffer.getvalue(), b"")

    def test_job_name_defaults_to_executable_basename(self):
        self.assertEqual(
            request(
                parser().parse_args(["srun", "/usr/bin/python3", "-c", "pass"])
            ).name,
            "python3",
        )
        self.assertEqual(
            request(parser().parse_args(["srun", "-J", "custom", "python3"])).name,
            "custom",
        )

    def test_step_validation_errors_are_readable(self):
        with patch(
            "slurm_atlas.jobs.runner.run_step",
            side_effect=AtlasError("Parallel steps are deferred"),
        ):
            self.assertEqual(step(["true"]), 2)
        self.assertIn("Parallel steps are deferred", self.stderr.getvalue())
        self.assertNotIn("Traceback", self.stderr.getvalue())

    def test_missing_step_executable_returns_127(self):
        with patch("slurm_atlas.jobs.runner.run_step", side_effect=FileNotFoundError()):
            self.assertEqual(step(["missing"]), 127)
