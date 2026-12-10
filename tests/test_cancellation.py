"""Cancellation checks ownership before mutation and isolates per-ID failures."""

import copy
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from digitalhub.utils.exceptions import ForbiddenError

import test_commands
import slurm_atlas.cli.app as cli
from slurm_atlas.jobs.cancellation import cancel_jobs
from slurm_atlas.common.errors import ProjectStateMissing
from slurm_atlas.jobs.script import Request


def native(key="native", owner="alice@fbk.eu", state="RUNNING", function=""):
    return {
        "id": key,
        "metadata": {"created_by": owner},
        "status": {"state": state},
        "spec": {"function": function},
    }


class CancellationTests(unittest.TestCase):
    def setUp(self):
        self.core = Mock()
        self.core.get.return_value = {"username": "alice@fbk.eu"}
        self.core.projects.return_value = [
            SimpleNamespace(metadata=SimpleNamespace(name=p)) for p in ("one", "two")
        ]
        self.runs = {"one": [native()], "two": []}
        self.core.runs.side_effect = lambda project: self.runs[project]
        self.services = {}
        self.jobs = {"one": {}, "two": {}}
        for project in self.jobs:
            service = Mock()
            service.catalogue.read.return_value = {"hosts": {}, "workspaces": {}}
            service.jobs.side_effect = lambda project=project, **kw: copy.deepcopy(
                self.jobs[project]
            )
            self.services[project] = service
        self.factory = patch(
            "slurm_atlas.jobs.cancellation.Service",
            side_effect=lambda core, choices: self.services[choices["project"]],
        )
        self.factory.start()
        self.addCleanup(self.factory.stop)

    def command(self, *args):
        return cancel_jobs(cli.parser().parse_args(["scancel", *args]), self.core, {})

    def managed(self, **updates):
        self.jobs["one"]["cli-id"] = {
            "owner": "alice@fbk.eu",
            "native_id": "native",
            "state": "RUNNING",
            **updates,
        }

    def test_external_job_does_not_require_force(self):
        result = self.command("native")
        self.assertTrue(result["jobs"][0]["ok"])
        self.core.stop.assert_called_once_with("one", "native")
        self.services["one"].cancel.assert_not_called()

    def test_cli_and_native_ids_cancel_managed_job_once(self):
        self.managed()
        result = self.command("cli-id", "native", "cli-id")
        self.assertEqual(len(result["jobs"]), 2)
        self.assertTrue(all(j["ok"] for j in result["jobs"]))
        self.services["one"].cancel.assert_called_once_with("cli-id", False)
        self.core.stop.assert_not_called()
        self.services["one"].jobs.assert_called_once_with(history=True, reconcile=False)
        self.core.runs.assert_called_once_with("one")

    def test_force_uses_managed_cancel_protocol(self):
        self.managed()
        self.command("native", "--force")
        self.services["one"].cancel.assert_called_once_with("cli-id", True)

    def test_legacy_owner_can_be_verified_from_core(self):
        self.managed(owner=None)
        self.assertTrue(self.command("cli-id")["jobs"][0]["ok"])

    def test_unknown_owner_is_rejected_before_mutation(self):
        self.managed(owner=None, native_id=None)
        self.runs["one"] = []
        result = self.command("cli-id")
        self.assertFalse(result["jobs"][0]["ok"])
        self.services["one"].cancel.assert_not_called()

    def test_foreign_or_conflicting_owner_is_rejected_even_with_force(self):
        for owner in ("bob@fbk.eu", "alicefbkeu", "alice"):
            with self.subTest(owner=owner):
                self.runs["one"] = [native(owner=owner)]
                self.managed()
                self.assertFalse(self.command("native", "--force")["jobs"][0]["ok"])
        self.core.stop.assert_not_called()
        self.services["one"].cancel.assert_not_called()

    def test_foreign_external_job_rejected(self):
        self.runs["one"] = [native(owner="bob@fbk.eu")]
        self.assertFalse(self.command("native")["jobs"][0]["ok"])
        self.core.stop.assert_not_called()

    def test_multiple_ids_continue_after_failure(self):
        self.runs["one"].append(native("second"))

        def stop(project, key):
            if key == "native":
                raise ForbiddenError("sensitive backend details")

        self.core.stop.side_effect = stop
        result = self.command("missing", "native", "second")
        self.assertEqual([j["ok"] for j in result["jobs"]], [False, False, True])
        self.assertEqual(result["jobs"][1]["error"], "Permission denied by Atlas")
        self.assertEqual(self.core.stop.call_count, 2)
        self.assertEqual(self.core.runs.call_count, 2)

    def test_explicit_project_is_a_restriction(self):
        result = self.command("native", "--project", "two")
        self.assertFalse(result["jobs"][0]["ok"])
        self.core.projects.assert_not_called()
        self.core.runs.assert_called_once_with("two")
        self.core.stop.assert_not_called()

    def test_default_search_finds_another_project(self):
        self.runs["two"] = self.runs["one"]
        self.runs["one"] = []
        self.assertTrue(self.command("native")["jobs"][0]["ok"])
        self.core.stop.assert_called_once_with("two", "native")

    def test_permission_denial_does_not_prevent_searching_another_project(self):
        def runs(project):
            if project == "one":
                raise ForbiddenError("denied")
            return [native()]

        self.core.runs.side_effect = runs
        self.assertTrue(self.command("native")["jobs"][0]["ok"])
        self.services["one"].jobs.assert_not_called()
        self.core.permission_cache.assert_not_called()

    def test_incomplete_lookup_is_not_reported_as_proven_absence(self):
        self.core.runs.side_effect = OSError("secret endpoint")
        result = self.command("missing")
        self.assertIn("could not be searched", result["jobs"][0]["error"])
        self.assertNotIn("secret endpoint", json.dumps(result))

    def test_already_finished_default_errors_quiet_succeeds(self):
        self.runs["one"] = [native(state="COMPLETED")]
        self.assertFalse(self.command("native")["jobs"][0]["ok"])
        self.assertTrue(self.command("native", "-Q")["jobs"][0]["ok"])
        self.core.stop.assert_not_called()

    def test_quiet_does_not_hide_unknown_id_or_foreign_owner(self):
        self.runs["one"] = [native(owner="bob@fbk.eu", state="COMPLETED")]
        self.assertFalse(self.command("missing", "-Q")["jobs"][0]["ok"])
        self.assertFalse(self.command("native", "-Q")["jobs"][0]["ok"])

    def test_archived_cli_and_native_ids(self):
        self.managed(state="COMPLETED")
        self.runs["one"] = []
        result = self.command("cli-id", "native", "--quiet")
        self.assertTrue(all(j["ok"] for j in result["jobs"]))
        self.services["one"].cancel.assert_not_called()

    def test_core_history_disagreement_does_not_claim_success(self):
        self.managed(state="COMPLETED")
        self.assertFalse(self.command("cli-id")["jobs"][0]["ok"])
        self.services["one"].cancel.assert_not_called()

    def test_uncertain_acknowledgement_resolves_either_id(self):
        self.managed(native_id=None)
        self.runs["one"] = [native(function="store://one/functions/atlas-job-cli-id:1")]
        for key in ("cli-id", "native"):
            with self.subTest(key=key):
                result = self.command(key)
                self.assertTrue(result["jobs"][0]["ok"])
                self.assertEqual(result["jobs"][0]["job"], "cli-id")

    def test_missing_managed_history_does_not_fall_back_to_native_stop(self):
        self.runs["one"] = [native(function="store://one/functions/atlas-job-cli-id:1")]
        self.services["one"].jobs.side_effect = ProjectStateMissing("missing")
        for key in ("cli-id", "native"):
            self.assertFalse(self.command(key, "--force")["jobs"][0]["ok"])
        self.core.stop.assert_not_called()

    def test_external_job_works_without_cli_state(self):
        self.services["one"].jobs.side_effect = ProjectStateMissing("missing")
        self.assertTrue(self.command("native")["jobs"][0]["ok"])

    def test_cli_human_and_json_exit_behavior(self):
        results = {"jobs": [{"requested_id": "one", "ok": True}]}
        for argv in (
            ["scancel", "one"],
            ["scancel", "one", "--json"],
            ["--json", "scancel", "one"],
        ):
            stdout, stderr = io.StringIO(), io.StringIO()
            with (
                patch("slurm_atlas.backend.core.Core"),
                patch.object(cli, "dispatch", return_value=results),
                patch("sys.stdout", stdout),
                patch("sys.stderr", stderr),
            ):
                self.assertEqual(cli.main(argv), 0)
            if "--json" in argv:
                self.assertEqual(json.loads(stdout.getvalue()), results)
            else:
                self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(stderr.getvalue(), "")
        results["jobs"].append(
            {"requested_id": "bad\x1b[31m", "ok": False, "error": "No match"}
        )
        with (
            patch("slurm_atlas.backend.core.Core"),
            patch.object(cli, "dispatch", return_value=results),
            patch("sys.stdout", io.StringIO()) as stdout,
            patch("sys.stderr", io.StringIO()) as stderr,
        ):
            self.assertEqual(cli.main(["scancel", "one"]), 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("No match", stderr.getvalue())
        self.assertNotIn("\x1b", stderr.getvalue())

    def test_job_finishing_during_cancellation_is_not_reported_as_requested(self):
        self.managed()
        self.services["one"].cancel.return_value = False
        self.assertFalse(self.command("cli-id")["jobs"][0]["ok"])
        result = self.command("cli-id", "--quiet")["jobs"][0]
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "already finished")

    def test_parser_requires_explicit_id_and_does_not_alias_slurm_full_flag(self):
        for args in (["scancel"], ["scancel", "one", "-f"]):
            with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                cli.parser().parse_args(args)
        args = cli.parser().parse_args(["--project", "one", "scancel", "id"])
        self.assertEqual(args.project, "one")


class ManagedCancellationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_cancel_keeps_writer_until_native_termination"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.s = self.fixture.s
        self.core = self.fixture.core

    def test_foreign_owner_cannot_modify_catalogue(self):
        key = self.s.submit(Request(), argv=["true"])
        self.s.catalogue.change(lambda s: s["jobs"][key].update(owner="bob@fbk.eu"))
        before = self.s.catalogue.read()
        with patch.object(self.core, "stop", create=True) as stop:
            result = self.fixture.command("scancel", key)
        self.assertFalse(result["jobs"][0]["ok"])
        self.assertEqual(self.s.catalogue.read(), before)
        stop.assert_not_called()

    def test_running_cooperative_cancel_retains_writer_and_does_not_stop_core(self):
        key = self.s.submit(Request(), argv=["true"])
        self.s.catalogue.begin(self.fixture.ws, key)
        self.s.catalogue.change(lambda s: s["jobs"][key].update(execution_started=True))
        with patch.object(self.core, "stop", create=True) as stop:
            result = self.fixture.command("scancel", key)
        self.assertTrue(result["jobs"][0]["ok"])
        self.assertTrue(self.s.job(key)["cancel"])
        self.assertIn(key, self.s.catalogue.read()["writers"])
        stop.assert_not_called()

    def test_queued_cancel_fences_and_retires_only_after_acknowledged_delete(self):
        key = self.s.submit(Request(), argv=["true"])
        with patch.object(
            self.core, "stop", return_value={"deleted": True}, create=True
        ):
            result = self.fixture.command("scancel", key)
        self.assertTrue(result["jobs"][0]["ok"])
        self.assertEqual(self.s.job(key)["state"], "CANCELLED")
        self.assertEqual(self.s.job(key)["persistence"], "NOT_STARTED")

    def test_cancel_reconciliation_does_not_touch_unrelated_jobs(self):
        first = self.s.submit(Request(), argv=["true"])
        second = self.s.submit(Request(), argv=["true"])
        self.s.catalogue.change(
            lambda s: s["jobs"][second].update(native_id=None, created=0)
        )
        before = self.s.job(second)
        with patch.object(
            self.core, "stop", return_value={"deleted": False}, create=True
        ):
            self.fixture.command("scancel", first)
        self.assertEqual(self.s.job(second), before)
