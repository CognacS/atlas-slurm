"""@last means the caller's latest recorded submission, never the latest row."""

import argparse
import copy
import unittest
from unittest.mock import Mock, patch

import test_commands
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.ids import expand_last, last_submitted, service_id

OLD = "a" * 32
LAST = "b" * 32
OTHER = "c" * 32


class LastJobTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.service = self.fixture.s
        self.core = self.fixture.core
        self.jobs = {
            OLD: {
                "owner": "alice@fbk.eu",
                "created": 100,
                "state": "RUNNING",
                "native_id": OLD,
            },
            LAST: {
                "owner": "alice@fbk.eu",
                "created": 200,
                "state": "COMPLETED",
                "native_id": LAST,
            },
            OTHER: {
                "owner": "bob@fbk.eu",
                "created": 300,
                "state": "RUNNING",
                "native_id": OTHER,
            },
        }
        self.service.catalogue.change(
            lambda state: state["jobs"].update(copy.deepcopy(self.jobs))
        )

    def test_selects_latest_own_submission_even_when_finished(self):
        self.assertEqual(last_submitted(self.service), LAST)
        self.assertEqual(service_id(self.service, "@last"), LAST)

    def test_does_not_consider_newer_infrastructure(self):
        self.service.catalogue.change(
            lambda state: state.update(
                hosts={"host": {"owner": "alice@fbk.eu", "created": 999}}
            )
        )
        self.assertEqual(last_submitted(self.service), LAST)

    def test_tied_latest_timestamps_require_an_explicit_id(self):
        self.service.catalogue.change(
            lambda state: state["jobs"][OLD].update(created=200)
        )
        with self.assertRaisesRegex(AtlasError, "multiple submissions"):
            last_submitted(self.service)

    def test_missing_and_invalid_timestamps_do_not_create_a_pointer(self):
        for value in (None, True, float("nan"), float("inf"), "999"):
            with self.subTest(value=value):
                service = Mock()
                service.core = self.core
                service.jobs.return_value = {
                    LAST: {"owner": "alice@fbk.eu", "created": value}
                }
                with self.assertRaisesRegex(AtlasError, "No recorded job"):
                    last_submitted(service)

    def test_no_owned_submission_does_not_choose_someone_elses_job(self):
        self.service.catalogue.change(
            lambda state: state.update(jobs={OTHER: self.jobs[OTHER]})
        )
        with self.assertRaisesRegex(AtlasError, "No recorded job"):
            last_submitted(self.service)

    def test_csv_and_list_arguments_resolve_once_without_mutating_input(self):
        for command, field, value in (
            ("squeue", "jobs", "@last,abcde"),
            ("scancel", "ids", ["@last", OLD, "@last"]),
            ("file", "job", "@last"),
            ("scontrol", "id", "@last"),
            ("job", "id", "@last"),
        ):
            args = argparse.Namespace(command=command, project=None, **{field: value})
            before = copy.deepcopy(vars(args))
            with patch(
                "slurm_atlas.jobs.ids.last_submitted", return_value=LAST
            ) as resolve:
                result = expand_last(args, self.core, {"project": "test"})
            resolve.assert_called_once()
            self.assertEqual(result.project, "test")
            self.assertNotIn("@last", str(getattr(result, field)))
            self.assertEqual(vars(args), before)

    def test_every_job_reference_argument_accepts_last_in_both_interfaces(self):
        from slurm_atlas.cli.app import parser

        commands = [
            (["squeue", "-j", "@last"], "jobs"),
            (["sacct", "-j", "@last"], "jobs"),
            (["sstat", "-j", "@last"], "jobs"),
            (["scontrol", "show", "job", "@last"], "id"),
            (["scancel", "@last"], "ids"),
            (["job", "connect", "@last"], "id"),
            (["job", "connect", "@last", "--ssh-config"], "id"),
        ]
        files = [
            (["file", command, "output.log", "--job", "@last"], "job")
            for command in ("ls", "tree", "stat", "cat", "tail", "mkdir", "rm")
        ]
        for remote in (False, True):
            with patch(
                "slurm_atlas.common.config.remote_interface", return_value=remote
            ):
                definitions = parser()
                for argv, field in commands + ([] if remote else files):
                    with self.subTest(remote=remote, argv=argv):
                        args = definitions.parse_args(argv)
                        with patch(
                            "slurm_atlas.jobs.ids.last_submitted", return_value=LAST
                        ) as resolve:
                            result = expand_last(args, self.core, {"project": "test"})
                        resolve.assert_called_once()
                        self.assertEqual(
                            getattr(result, field), [LAST] if field == "ids" else LAST
                        )

    def test_job_reference_help_documents_last(self):
        from slurm_atlas.cli.app import parser

        def check(definition):
            for action in definition._actions:
                if isinstance(action, argparse._SubParsersAction):
                    for child in action.choices.values():
                        check(child)
                elif action.dest in ("jobs", "ids", "job") or (
                    action.dest == "id" and "snapshots" not in definition.prog
                ):
                    self.assertIn("@last", action.help or "", definition.prog)

        check(parser())

    def test_project_selection_is_required(self):
        args = argparse.Namespace(command="scancel", ids=["@last"])
        with self.assertRaisesRegex(AtlasError, "Select a project"):
            expand_last(args, self.core, {})

    def test_unrelated_names_paths_and_snapshot_ids_are_not_expanded(self):
        for args in (
            argparse.Namespace(command="host", name="@last"),
            argparse.Namespace(command="file", id="@last", path="@last", job=None),
        ):
            with patch("slurm_atlas.jobs.ids.last_submitted") as resolve:
                self.assertIs(expand_last(args, self.core, {"project": "test"}), args)
            resolve.assert_not_called()

    def test_queue_does_not_fall_back_to_older_running_submission(self):
        self.core.runs = Mock(
            return_value=[
                {
                    "id": key,
                    "metadata": {"created_by": job["owner"]},
                    "status": {"state": job["state"]},
                    "spec": {},
                }
                for key, job in self.jobs.items()
            ]
        )
        self.assertEqual(self.fixture.command("squeue", "-j", "@last")["jobs"], [])
        self.assertEqual(
            [row["id"] for row in self.fixture.command("sacct", "-j", "@last")["jobs"]],
            [LAST],
        )

    def test_scancel_last_finished_job_never_cancels_older_running_job(self):
        self.core.runs = Mock(
            return_value=[
                {
                    "id": key,
                    "metadata": {"created_by": job["owner"]},
                    "status": {"state": job["state"]},
                    "spec": {},
                }
                for key, job in self.jobs.items()
            ]
        )
        self.core.stop = Mock()
        result = self.fixture.command("scancel", "@last")
        self.assertFalse(result["jobs"][0]["ok"])
        self.assertIn("already finished", result["jobs"][0]["error"])
        self.core.stop.assert_not_called()

    def test_selected_project_scope_is_bound_before_dispatch(self):
        with (
            patch(
                "slurm_atlas.cli.app.COMMAND_HANDLERS",
                {"scancel": Mock(return_value=None)},
            ) as handlers,
            patch("slurm_atlas.jobs.ids.last_submitted", return_value=LAST),
        ):
            self.fixture.command("--project", "selected-project", "scancel", "@last")
        args, _, choices = handlers["scancel"].call_args.args
        self.assertEqual(args.ids, [LAST])
        self.assertEqual(args.project, "selected-project")
        self.assertEqual(choices["project"], "selected-project")
