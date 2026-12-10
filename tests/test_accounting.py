"""Accounting is scoped to authenticated owners, with honest historical outcomes."""

import copy
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

import test_commands
import slurm_atlas.cli.app as cli
from slurm_atlas.jobs.accounting import container_outcome, exit_status
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.script import Request
from slurm_atlas.storage.store import encoded


PROFILES = [{"id": "2xa40-shared", "resources": {"limits": {"nvidia.com/gpu": "2"}}}]


def native(key="native", owner="alice@fbk.eu", state="COMPLETED", code=0):
    return {
        "id": key,
        "metadata": {
            "name": "native-name",
            "created_by": owner,
            "created": "1970-01-01T00:15:00Z",
        },
        "spec": {"profile": "2xa40-shared"},
        "status": {
            "state": state,
            "k8s": {
                "job": {
                    "spec": {
                        "activeDeadlineSeconds": 3600,
                        "template": {
                            "spec": {
                                "containers": [
                                    {
                                        "name": "main",
                                        "resources": {
                                            "requests": {"nvidia.com/gpu": "2"}
                                        },
                                    }
                                ]
                            }
                        },
                    }
                },
                "pods": [
                    {
                        "spec": {"nodeName": "test-node"},
                        "status": {
                            "containerStatuses": [
                                {
                                    "name": "main",
                                    "state": {
                                        "terminated": {
                                            "exitCode": code,
                                            "signal": 0,
                                            "startedAt": "1970-01-01T00:16:40Z",
                                            "finishedAt": "1970-01-01T00:18:40Z",
                                        }
                                    },
                                }
                            ]
                        },
                    }
                ],
            },
        },
    }


def saved(native_id="native", owner="alice@fbk.eu", **changes):
    return {
        "id": "cli-id",
        "native_id": native_id,
        "owner": owner,
        "state": "COMPLETED",
        "created": 900,
        "started": 1005,
        "finished": 1125,
        "profile": "2xa40-shared",
        "request": {"name": "training", "gpus": 2, "seconds": 60},
        "exit_code": 0,
        "script_exit": 0,
        "persistence": "SAVED",
        **changes,
    }


class AccountingTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.core = self.fixture.core
        self.core.profiles = Mock(return_value=copy.deepcopy(PROFILES))
        self.core.runs = Mock(return_value=[native(), native("other", "bob@fbk.eu")])
        self.clock = patch(
            "slurm_atlas.jobs.accounting.time", Mock(time=Mock(return_value=2000))
        )
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def command(self, *args):
        return self.fixture.command("sacct", *args)

    def archive(self, key="cli-id", **changes):
        self.core.storage.put("jobs/" + key + ".json", encoded(saved(**changes)))

    def invoke(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with (
            patch("slurm_atlas.backend.core.Core", return_value=self.core),
            patch("sys.stdout", out),
            patch("sys.stderr", err),
        ):
            status = cli.main(argv)
        return status, out.getvalue(), err.getvalue()

    def test_default_is_exact_authenticated_owner_across_shared_projects(self):
        self.core.runs.return_value.append(native("colliding-display", "a.lice@fbk.eu"))
        rows = self.command()["jobs"]
        self.assertEqual([r["id"] for r in rows], ["native"])
        self.assertEqual(rows[0]["owner"], "alice@fbk.eu")

    def test_allusers_and_explicit_user_include_accessible_colleagues(self):
        self.assertEqual(len(self.command("-a")["jobs"]), 2)
        for value in ("bob", "bob@fbk.eu"):
            self.assertEqual(
                [r["id"] for r in self.command("-u", value)["jobs"]], ["other"]
            )
        self.assertEqual(len(self.command("-u", "alice,bob")["jobs"]), 2)

    def test_core_and_history_union_uses_one_cli_id_and_separate_limits(self):
        self.archive()
        rows = self.command()["jobs"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["id"], "cli-id")
        self.assertEqual(row["native_id"], "native")
        self.assertEqual(row["name"], "training")
        self.assertEqual(row["partition"], "shared-a40")
        self.assertEqual(row["elapsed"], "00:02:00")
        self.assertEqual(row["elapsed_source"], "container")
        self.assertEqual(row["time_limit"], "00:01:00")
        self.assertEqual(row["native_limit_seconds"], 3600)
        self.assertEqual(row["state"], "COMPLETED")
        self.assertEqual(row["exitcode"], "0:0")
        self.assertEqual(row["gpus"], 2)
        self.assertEqual(row["sources"], ["core", "history"])

    def test_retained_record_survives_native_removal_without_reassigning_owner(self):
        self.archive(native_id="removed")
        self.core.runs.return_value = []
        row = self.command()["jobs"][0]
        self.assertEqual(row["id"], "cli-id")
        self.assertEqual(row["elapsed"], "00:02:00")
        self.assertEqual(row["elapsed_source"], "runner")
        self.assertEqual(row["sources"], ["history"])
        self.assertEqual(row["owner"], "alice@fbk.eu")

    def test_legacy_unknown_owner_is_excluded_and_reported(self):
        self.archive(native_id="removed", owner=None)
        self.core.runs.return_value = []
        report = self.command()
        self.assertEqual(report["jobs"], [])
        self.assertTrue(report["warnings"])
        rows = self.command("--allusers")["jobs"]
        self.assertIsNone(rows[0]["owner"])
        self.assertIsNone(rows[0]["user"])

    def test_native_owner_recovers_legacy_record_without_guessing(self):
        self.archive(owner=None)
        self.assertEqual(self.command()["jobs"][0]["owner"], "alice@fbk.eu")

    def test_save_failure_does_not_replace_successful_script_exit(self):
        self.archive(state="ERROR", exit_code=1, script_exit=0, persistence="FAILED")
        row = self.command()["jobs"][0]
        self.assertEqual(row["state"], "FAILED")
        self.assertEqual(row["exitcode"], "1:0")
        self.assertEqual(row["script_exitcode"], "0:0")
        self.assertEqual(row["persistence"], "FAILED")
        self.assertEqual(row["container_exit_code"], 0)

    def test_reconciled_fallback_exit_is_not_reported_as_observed(self):
        self.archive(reconciled=True, script_exit=None, exit_code=1)
        self.assertEqual(self.command()["jobs"][0]["exitcode"], "0:0")
        self.core.runs.return_value = []
        self.assertIsNone(self.command()["jobs"][0]["exitcode"])

    def test_native_failure_is_not_hidden_by_saved_cli_success(self):
        self.archive()
        self.core.runs.return_value[0]["status"]["state"] = "ERROR"
        self.core.runs.return_value[0]["status"]["k8s"]["pods"][0]["status"][
            "containerStatuses"
        ][0]["state"]["terminated"]["exitCode"] = 1
        row = self.command()["jobs"][0]
        self.assertEqual(row["state"], "FAILED")
        self.assertEqual(row["exitcode"], "1:0")
        self.assertEqual(row["wrapper_exit_code"], 0)
        self.assertEqual(row["exit_source"], "container")

    def test_timeout_remains_distinct_from_generic_native_error(self):
        self.archive(state="TIMEOUT", exit_code=124, script_exit=-15, script_signal=15)
        self.core.runs.return_value[0]["status"]["state"] = "ERROR"
        row = self.command()["jobs"][0]
        self.assertEqual(row["state"], "TIMEOUT")
        self.assertEqual(row["exitcode"], "124:0")
        self.assertEqual(row["script_exitcode"], "0:15")

    def test_historical_gpu_count_comes_from_snapshot_not_current_profile(self):
        self.core.profiles.return_value[0]["resources"]["limits"]["nvidia.com/gpu"] = (
            "8"
        )
        row = self.command()["jobs"][0]
        self.assertEqual(row["gpus"], 2)

    def test_deployed_java_gpu_quantities_are_counted(self):
        resources = self.core.runs.return_value[0]["status"]["k8s"]["job"]["spec"][
            "template"
        ]["spec"]["containers"][0]["resources"]
        resources["requests"]["nvidia.com/gpu"] = {"number": 2, "format": "DECIMAL_SI"}
        self.assertEqual(self.command()["jobs"][0]["gpus"], 2)

    def test_native_only_project_needs_no_cli_history_warning(self):
        from slurm_atlas.common.errors import ProjectStateMissing

        with patch.object(
            self.core, "objects", side_effect=ProjectStateMissing("not initialized")
        ):
            report = self.command()
        self.assertEqual([r["id"] for r in report["jobs"]], ["native"])
        self.assertEqual(report["warnings"], [])

    def test_unavailable_cli_history_is_distinct_from_absent_history(self):
        with patch.object(
            self.core, "objects", side_effect=AtlasError("transport-private")
        ):
            report = self.command()
        self.assertEqual([r["id"] for r in report["jobs"]], ["native"])
        self.assertTrue(report["warnings"])
        self.assertNotIn("transport-private", str(report))

    def test_missing_execution_times_are_unknown_not_creation_based(self):
        run = self.core.runs.return_value[0]
        run["status"]["k8s"]["pods"] = []
        row = self.command()["jobs"][0]
        self.assertIsNone(row["elapsed"])
        self.assertIsNone(row["exitcode"])

    def test_running_retry_does_not_show_previous_attempt_exit_as_final(self):
        self.core.runs.return_value[0]["status"]["state"] = "RUNNING"
        row = self.command()["jobs"][0]
        self.assertEqual(row["state"], "RUNNING")
        self.assertEqual(row["elapsed"], "00:16:40")
        self.assertIsNone(row["exitcode"])

    def test_filters_use_native_or_cli_id_and_full_or_short_state(self):
        self.archive()
        for argv in (
            ("-j", "native"),
            ("-j", "cli-id"),
            ("-s", "CD"),
            ("--state", "completed"),
            ("--name", "training"),
            ("-r", "shared-a40"),
            ("--project", "test"),
        ):
            with self.subTest(argv=argv):
                self.assertEqual(
                    [r["id"] for r in self.command(*argv)["jobs"]], ["cli-id"]
                )
        self.assertEqual(self.command("-s", "R")["jobs"], [])
        self.assertEqual(self.command("--name", "other-name")["jobs"], [])

    def test_explicit_project_avoids_other_project_reads(self):
        self.core.projects = lambda: [
            SimpleNamespace(metadata=SimpleNamespace(name=n)) for n in ("test", "other")
        ]
        self.command("--project", "test")
        self.core.runs.assert_called_once_with("test")
        self.core.runs.reset_mock()
        self.fixture.command("--project", "test", "sacct")
        self.core.runs.assert_called_once_with("test")

    def test_invalid_state_fails_before_backend_queries(self):
        with self.assertRaises(AtlasError):
            self.command("-s", "TYPO")
        self.core.profiles.assert_not_called()
        self.core.runs.assert_not_called()

    def test_no_reconciliation_logs_monitoring_or_remote_writes(self):
        self.archive()
        with (
            patch(
                "slurm_atlas.jobs.service.Service.reconcile",
                side_effect=AssertionError("reconcile"),
            ),
            patch(
                "slurm_atlas.jobs.queue_monitoring.observe_queue",
                side_effect=AssertionError("monitoring"),
            ),
            patch.object(
                self.core.storage, "put", side_effect=AssertionError("remote write")
            ),
        ):
            self.assertEqual(len(self.command()["jobs"]), 1)
        self.core.runs.assert_called_once_with("test")

    def test_empty_header_noheader_and_json_before_or_after_command(self):
        self.core.runs.return_value = []
        status, out, err = self.invoke(["sacct"])
        self.assertEqual(status, 0)
        self.assertEqual(len(out.splitlines()), 1)
        self.assertIn("JOBNAME", out)
        self.assertIn("EXITCODE", out)
        self.assertEqual(err, "")
        for argv in (["sacct", "-n"], ["sacct", "--noheader"]):
            self.assertEqual(self.invoke(argv), (0, "", ""))
        for argv in (["sacct", "--json"], ["--json", "sacct"]):
            status, out, err = self.invoke(argv)
            self.assertEqual(status, 0)
            self.assertEqual(json.loads(out)["jobs"], [])
            self.assertEqual(err, "")

    def test_missing_values_are_na_in_table_and_null_in_json(self):
        self.core.runs.return_value[0]["status"]["k8s"]["pods"] = []
        status, out, err = self.invoke(["sacct"])
        self.assertEqual(status, 0)
        self.assertIn("N/A", out)
        self.assertNotIn("None", out)
        self.assertEqual(err, "")
        report = json.loads(self.invoke(["sacct", "--json"])[1])
        self.assertIsNone(report["jobs"][0]["exitcode"])

    def test_denied_projects_are_explicit_partial_visibility_diagnostics(self):
        from digitalhub.utils.exceptions import ForbiddenError

        self.core.runs.side_effect = ForbiddenError("backend-private-text")
        report = self.command()
        self.assertEqual(report["jobs"], [])
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["denied_projects"], ["test"])
        self.assertNotIn("backend-private-text", str(report))

    def test_corrupt_history_keeps_readable_core_results(self):
        self.core.storage.put("jobs/bad.json", b"not JSON")
        report = self.command()
        self.assertEqual([r["id"] for r in report["jobs"]], ["native"])
        self.assertTrue(report["warnings"])

    def test_submission_retains_verified_owner_for_later_history(self):
        self.core.profiles.return_value = [
            {"id": "cpu", "resources": {"limits": {}, "requests": {}}}
        ]
        key = self.fixture.s.submit(Request(), argv=["true"])
        self.assertEqual(self.fixture.s.job(key)["owner"], "alice@fbk.eu")

    def test_unverified_submission_owner_is_not_guessed(self):
        self.core.profiles.return_value = [
            {"id": "cpu", "resources": {"limits": {}, "requests": {}}}
        ]
        self.core.get = Mock(return_value={})
        with self.assertRaises(AtlasError):
            self.fixture.s.submit(Request(), argv=["true"])
        self.assertFalse(self.core.submissions)
        self.assertEqual(self.fixture.s.catalogue.read()["jobs"], {})


class ProjectStateTests(unittest.TestCase):
    def test_missing_state_is_distinct_from_transport_failure_and_never_created(self):
        from slurm_atlas.backend.core import Core
        from slurm_atlas.common.errors import ProjectStateMissing

        core = Core.__new__(Core)
        core.dh = Mock()
        core.dh.get_artifact.side_effect = RuntimeError("No object found.")
        with self.assertRaises(ProjectStateMissing):
            core.objects("test")
        core.dh.get_or_create_project.assert_not_called()
        core.dh.get_artifact.side_effect = RuntimeError("connection lost")
        with self.assertRaises(AtlasError) as error:
            core.objects("test")
        self.assertNotIsInstance(error.exception, ProjectStateMissing)


class NativeOutcomeTests(unittest.TestCase):
    def test_exit_signal_is_explicit_not_inferred_from_shell_convention(self):
        self.assertEqual(exit_status(0), "0:0")
        self.assertEqual(exit_status(137), "137:0")
        self.assertEqual(exit_status(137, 9), "0:9")
        self.assertEqual(exit_status(-15), "0:15")
        self.assertIsNone(exit_status(None))

    def test_sidecar_exit_is_not_substituted_for_primary_container(self):
        run = native()
        sidecar = {"name": "sidecar", "state": {"terminated": {"exitCode": 99}}}
        run["status"]["k8s"]["pods"][0]["status"]["containerStatuses"].append(sidecar)
        self.assertEqual(container_outcome(run)["exit_code"], 0)
        del run["status"]["k8s"]["job"]["spec"]["template"]
        self.assertIsNone(container_outcome(run)["exit_code"])

    def test_last_attempt_exit_is_selected_by_finish_time(self):
        run = native(code=1)
        pod = copy.deepcopy(run["status"]["k8s"]["pods"][0])
        pod["status"]["containerStatuses"][0]["state"]["terminated"].update(
            exitCode=0, finishedAt="1970-01-01T00:20:00Z"
        )
        run["status"]["k8s"]["pods"].append(pod)
        result = container_outcome(run)
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["started"], 1000)
        self.assertEqual(result["finished"], 1200)
