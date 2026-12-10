"""Short job references never become ambiguous mutation targets."""

import copy
import io
import json
import unittest
from unittest.mock import Mock, patch

from digitalhub.utils.exceptions import ForbiddenError

import test_commands
import test_cancellation
import slurm_atlas.cli.app as cli
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.ids import (
    display_ids,
    abbreviations,
    filter_rows,
    matches,
    select,
    service_id,
)

A = "abcde" + "0" * 27
B = "abcde" + "1" * 27
C = "fffff" + "0" * 27


def row(key, project="one", native=None):
    return {"id": key, "native_id": native, "project": project}


class PrefixRules(unittest.TestCase):
    def test_minimum_five_and_case_insensitive_prefix(self):
        self.assertTrue(matches("ABCDE", A))
        self.assertTrue(matches(A, A))
        self.assertFalse(matches("fffff", A))
        for value in ("a", "abcd"):
            with self.assertRaisesRegex(AtlasError, "five"):
                select(value, [])

    def test_ambiguity_extends_display_and_rejects_resolution(self):
        short = abbreviations([A, B, C, "legacy-id", A])
        self.assertEqual(short, {A: "abcde0", B: "abcde1", C: "fffff"})
        with self.assertRaisesRegex(AtlasError, "Ambiguous"):
            select("abcde", [row(A), row(B)])
        self.assertEqual(select("abcde0", [row(A), row(B)])["id"], A)

    def test_cli_and_native_aliases_are_one_candidate(self):
        self.assertEqual(select("abcde", [row(A, native=B)])["id"], A)
        self.assertEqual(select("abcde", [row(A), row(A)])["id"], A)

    def test_identical_ids_in_different_projects_require_scope(self):
        with self.assertRaisesRegex(AtlasError, "--project"):
            select("abcde", [row(A, "one"), row(A, "two")])

    def test_filter_does_not_change_full_stored_identifiers(self):
        rows = [row(A), row(C)]
        before = copy.deepcopy(rows)
        self.assertEqual(filter_rows(["abcde"], rows), [rows[0]])
        self.assertEqual(rows, before)
        self.assertEqual(filter_rows(["12345"], rows), [])

    def test_display_considers_other_jobs_native_aliases(self):
        self.assertEqual(display_ids([row(A, native=B)])[A], "abcde")
        self.assertEqual(display_ids([row(A), row(C, native=B)])[A], "abcde0")

    def test_service_prefix_can_select_native_alias_and_archived_job(self):
        service = Mock()
        service.config = {"project": "one"}
        service.jobs.return_value = {A: {"native_id": C}}
        self.assertEqual(service_id(service, "fffff"), A)
        service.jobs.assert_called_once_with(history=True, reconcile=False)
        service.jobs.reset_mock()
        self.assertEqual(service_id(service, A), A)
        service.jobs.assert_not_called()


class QueueAndInspection(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.core = self.fixture.core
        self.core.runs = Mock(
            return_value=[test_cancellation.native(A), test_cancellation.native(C)]
        )

    def test_queue_and_accounting_accept_five_character_references(self):
        for command in ("squeue", "sacct"):
            self.assertEqual(
                [r["id"] for r in self.fixture.command(command, "-j", "abcde")["jobs"]],
                [A],
            )

    def test_queue_rejects_collision_and_too_short_reference(self):
        self.core.runs.return_value = [
            test_cancellation.native(A),
            test_cancellation.native(B),
        ]
        with self.assertRaisesRegex(AtlasError, "Ambiguous"):
            self.fixture.command("squeue", "-j", "abcde")
        with self.assertRaisesRegex(AtlasError, "five"):
            self.fixture.command("squeue", "-j", "abcd")

    def test_scontrol_handles_core_prefix(self):
        result = self.fixture.command("scontrol", "show", "job", "abcde")
        self.assertEqual(result["job"]["id"], A)

    def test_scontrol_handles_monitoring_only_prefix_and_cross_source_collision(self):
        observed = {
            "jobs": [
                {
                    "id": B,
                    "native_id": B,
                    "state": "R",
                    "user": "bob",
                    "project_label": "test",
                }
            ],
            "warnings": [],
        }
        with patch(
            "slurm_atlas.jobs.queue_monitoring.observe_queue", return_value=observed
        ):
            with self.assertRaisesRegex(AtlasError, "Ambiguous"):
                self.fixture.command("scontrol", "show", "job", "abcde")
            self.core.runs.return_value = []
            self.assertEqual(
                self.fixture.command("scontrol", "show", "job", "abcde")["job"][
                    "native_id"
                ],
                B,
            )

    def test_statistics_resolve_owned_prefix_before_metrics(self):
        with patch(
            "slurm_atlas.jobs.statistics_metrics.observe_statistics",
            return_value={"jobs": {}, "warnings": [], "observed_at": None},
        ):
            self.assertEqual(
                [r["id"] for r in self.fixture.command("sstat", "-j", "abcde")["jobs"]],
                [A],
            )
            self.core.runs.return_value.append(test_cancellation.native(B))
            with self.assertRaisesRegex(AtlasError, "Ambiguous"):
                self.fixture.command("sstat", "-j", "abcde")

    def test_squeue_human_short_full_flag_and_json(self):
        result = {"jobs": [row(A), row(B), row(C)], "warnings": []}
        before = copy.deepcopy(result)
        for argv, short in ((["squeue"], True), (["squeue", "--full-ids"], False)):
            with (
                patch("slurm_atlas.backend.core.Core"),
                patch("slurm_atlas.cli.app.dispatch", return_value=result),
                patch("sys.stdout", new_callable=io.StringIO) as output,
            ):
                self.assertEqual(cli.main(argv), 0)
            if short:
                self.assertIn("abcde0", output.getvalue())
                self.assertNotIn(A, output.getvalue())
                self.assertIn("fffff", output.getvalue())
                self.assertNotIn(C, output.getvalue())
            else:
                self.assertIn(A, output.getvalue())
                self.assertIn(C, output.getvalue())
        with (
            patch("slurm_atlas.backend.core.Core"),
            patch("slurm_atlas.cli.app.dispatch", return_value=result),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            self.assertEqual(cli.main(["squeue", "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["jobs"][0]["id"], A)
        self.assertEqual(result, before)


class CancellationPrefixes(unittest.TestCase):
    def setUp(self):
        self.fixture = test_cancellation.CancellationTests(
            "test_external_job_does_not_require_force"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.runs["one"] = [test_cancellation.native(A)]
        self.fixture.core.profiles.return_value = []
        observer = patch(
            "slurm_atlas.jobs.queue_monitoring.observe_queue",
            return_value={"jobs": [], "warnings": []},
        )
        self.observer = observer.start()
        self.addCleanup(observer.stop)

    def test_unique_prefix_cancels_the_full_native_id(self):
        self.assertTrue(self.fixture.command("abcde")["jobs"][0]["ok"])
        self.fixture.core.stop.assert_called_once_with("one", A)

    def test_collision_never_chooses_first_or_owned_job(self):
        self.fixture.runs["two"] = [test_cancellation.native(B, owner="other")]
        result = self.fixture.command("abcde", "--force")
        self.assertFalse(result["jobs"][0]["ok"])
        self.assertIn("Ambiguous", result["jobs"][0]["error"])
        self.fixture.core.stop.assert_not_called()

    def test_cli_native_alias_collision_is_not_ambiguous(self):
        self.fixture.runs["one"] = [test_cancellation.native(B)]
        self.fixture.jobs["one"] = {
            A: {"native_id": B, "owner": "alice@fbk.eu", "state": "RUNNING"}
        }
        self.assertTrue(self.fixture.command("abcde")["jobs"][0]["ok"])
        self.fixture.services["one"].cancel.assert_called_once_with(A, False)
        self.fixture.core.stop.assert_not_called()

    def test_archived_collision_is_not_ignored_in_favor_of_running_job(self):
        self.fixture.jobs["one"] = {
            B: {"native_id": C, "owner": "alice@fbk.eu", "state": "COMPLETED"}
        }
        result = self.fixture.command("abcde")
        self.assertIn("Ambiguous", result["jobs"][0]["error"])
        self.fixture.core.stop.assert_not_called()

    def test_denied_projects_are_outside_scope_but_network_failures_are_not(self):
        def runs(project):
            if project == "two":
                raise ForbiddenError("denied")
            return [test_cancellation.native(A)]

        self.fixture.core.runs.side_effect = runs
        self.assertTrue(self.fixture.command("abcde")["jobs"][0]["ok"])
        self.fixture.core.stop.reset_mock()

        def offline(project):
            if project == "two":
                raise OSError("offline")
            return [test_cancellation.native(A)]

        self.fixture.core.runs.side_effect = offline
        result = self.fixture.command("abcde")
        self.assertFalse(result["jobs"][0]["ok"])
        self.fixture.core.stop.assert_not_called()

    def test_monitoring_only_collision_is_not_ignored(self):
        self.observer.return_value = {
            "jobs": [{"id": B, "native_id": B, "project_label": "other"}],
            "warnings": [],
        }
        result = self.fixture.command("abcde")
        self.assertIn("Ambiguous", result["jobs"][0]["error"])
        self.fixture.core.stop.assert_not_called()
        self.assertTrue(
            self.fixture.command("abcde", "--project", "one")["jobs"][0]["ok"]
        )

    def test_infrastructure_prefix_remains_protected(self):
        self.fixture.services["one"].catalogue.read.return_value = {
            "hosts": {"host": {"native_id": A, "name": "login"}},
            "workspaces": {},
        }
        result = self.fixture.command("abcde", "--force", "--quiet")
        self.assertFalse(result["jobs"][0]["ok"])
        self.assertIn("cannot be cancelled", result["jobs"][0]["error"])
        self.fixture.core.stop.assert_not_called()
