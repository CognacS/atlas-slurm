"""Table sorting uses actual quantities and cannot reorder unknowns as zeros."""

import copy
import io
import json
import os
import unittest
from unittest.mock import Mock, patch

import slurm_atlas.cli.app as cli
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.cli.sorting import selected_order, sort_rows


class SortingTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {}, clear=False)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("SQUEUE_SORT", None)
        os.environ.pop("SINFO_SORT", None)

    def order(self, command, value):
        return selected_order(cli.parser().parse_args([command, "--sort=" + value]))

    def test_numeric_gpu_counts_are_not_sorted_lexically(self):
        rows = [{"gpus": n} for n in (10, 2, 1)]
        result = sort_rows(rows, self.order("squeue", "GPUS"))
        self.assertEqual([r["gpus"] for r in result], [1, 2, 10])

    def test_native_node_sort_does_not_treat_pending_reasons_as_node_names(self):
        rows = [{"nodelist_reason": "(Resources)"}, {"nodelist_reason": "node-b"}]
        self.assertEqual(
            sort_rows(rows, self.order("squeue", "N")), list(reversed(rows))
        )

    def test_numeric_duration_not_formatted_time_string(self):
        rows = [
            {"elapsed_seconds": 90000, "time": "1-01:00:00"},
            {"elapsed_seconds": 7200, "time": "02:00:00"},
        ]
        self.assertEqual(
            sort_rows(rows, self.order("squeue", "M"))[0]["elapsed_seconds"], 7200
        )

    def test_requested_limit_precedes_native_fallback(self):
        rows = [
            {"requested_limit_seconds": 10, "native_limit_seconds": 200},
            {"requested_limit_seconds": None, "native_limit_seconds": 20},
        ]
        self.assertEqual(
            sort_rows(rows, self.order("squeue", "-l")), list(reversed(rows))
        )

    def test_unknowns_last_for_both_directions(self):
        rows = [
            {"id": "unknown", "gpus": None},
            {"id": "zero", "gpus": 0},
            {"id": "two", "gpus": 2},
        ]
        for specification, expected in (
            ("GPUS", ["zero", "two", "unknown"]),
            ("-GPUS", ["two", "zero", "unknown"]),
        ):
            self.assertEqual(
                [r["id"] for r in sort_rows(rows, self.order("squeue", specification))],
                expected,
            )

    def test_unknown_value_on_secondary_key_stays_with_primary_group(self):
        rows = [
            {"partition": "b", "gpus": 1},
            {"partition": "a", "gpus": None},
            {"partition": "a", "gpus": 2},
        ]
        result = sort_rows(rows, self.order("squeue", "P,-GPUS"))
        self.assertEqual(
            [(r["partition"], r["gpus"]) for r in result],
            [("a", 2), ("a", None), ("b", 1)],
        )

    def test_explicit_option_overrides_environment(self):
        os.environ["SQUEUE_SORT"] = "-GPUS"
        args = cli.parser().parse_args(["squeue", "-S", "P,i"])
        self.assertEqual(selected_order(args), [("partition", False), ("id", False)])

    def test_environment_defaults_are_command_specific(self):
        os.environ.update(SQUEUE_SORT="-GPUS", SINFO_SORT="-AVAILABLE,P")
        self.assertEqual(
            selected_order(cli.parser().parse_args(["squeue"])), [("gpus", True)]
        )
        self.assertEqual(
            selected_order(cli.parser().parse_args(["sinfo"])),
            [("available", True), ("partition", False)],
        )

    def test_unset_and_empty_environment_preserve_existing_order(self):
        for value in (None, ""):
            if value is not None:
                os.environ["SQUEUE_SORT"] = value
            self.assertEqual(selected_order(cli.parser().parse_args(["squeue"])), [])

    def test_short_codes_case_sensitive_priority_is_not_partition(self):
        self.assertEqual(self.order("squeue", "P"), [("partition", False)])
        for value in ("p", "U", "Q", "#P"):
            with self.subTest(value=value), self.assertRaises(AtlasError):
                self.order("squeue", value)

    def test_column_names_case_insensitive(self):
        self.assertEqual(
            self.order("sinfo", "-gpu-idle,+partition"),
            [("gpu_idle", True), ("partition", False)],
        )

    def test_stable_ties_and_no_input_mutation(self):
        rows = [{"id": "b", "available": 2}, {"id": "a", "available": 2}]
        before = copy.deepcopy(rows)
        self.assertEqual(sort_rows(rows, self.order("sinfo", "-AVAILABLE")), rows)
        self.assertEqual(rows, before)

    def test_idless_monitoring_rows_sort_last_by_job_id(self):
        rows = [{"id": None}, {"id": "b"}, {"id": "a"}]
        self.assertEqual(
            [r["id"] for r in sort_rows(rows, self.order("squeue", "-i"))],
            ["b", "a", None],
        )

    def test_sinfo_quota_sort_uses_utilization_fraction(self):
        rows = [
            {"partition": "a", "quota": "2/10", "quota_used": 2, "quota_total": 10},
            {"partition": "b", "quota": "1/2", "quota_used": 1, "quota_total": 2},
            {"partition": "c", "quota": "0/0", "quota_used": 0, "quota_total": 0},
        ]
        result = sort_rows(rows, self.order("sinfo", "-QUOTA"))
        self.assertEqual([r["partition"] for r in result], ["b", "a", "c"])
        result = sort_rows(rows, self.order("sinfo", "-QUOTA_USED"))
        self.assertEqual([r["partition"] for r in result], ["a", "b", "c"])

    def test_sinfo_gpu_idle_and_total_sort_as_numbers(self):
        rows = [{"gpu_idle": 2, "gpu_total": 10}, {"gpu_idle": 4, "gpu_total": 4}]
        self.assertEqual(
            sort_rows(rows, self.order("sinfo", "-GPU-IDLE")), list(reversed(rows))
        )
        self.assertEqual(sort_rows(rows, self.order("sinfo", "-GPU-TOTAL")), rows)

    def test_invalid_lists_rejected(self):
        for specification in ("", ",", "P,", "--P", "bogus", "P,,i"):
            with (
                self.subTest(specification=specification),
                self.assertRaises(AtlasError),
            ):
                self.order("squeue", specification)

    def test_bad_sort_fails_before_backend_initialization(self):
        with (
            patch("slurm_atlas.backend.core.Core") as core,
            patch("sys.stderr", io.StringIO()) as stderr,
        ):
            self.assertEqual(cli.main(["squeue", "--sort=priority"]), 2)
        core.assert_not_called()
        self.assertIn("Unsupported squeue sort field", stderr.getvalue())

    def test_sinfo_capability_view_does_not_silently_ignore_table_sort(self):
        for option in (["--capabilities"], ["--type", "cpu"]):
            args = cli.parser().parse_args(["sinfo", *option, "--sort=P"])
            with self.assertRaises(AtlasError):
                selected_order(args)

    def test_json_ignores_table_sort_option_and_environment_like_slurm(self):
        os.environ.update(SQUEUE_SORT="unsupported", SINFO_SORT="#P,-t")
        for command in ("squeue", "sinfo"):
            for argv in (
                [command, "--json", "--sort=also-unsupported"],
                ["--json", command],
            ):
                self.assertEqual(selected_order(cli.parser().parse_args(argv)), [])

    def test_dispatch_applies_sort_after_data_collection(self):
        for command, collection, field in (
            ("squeue", "jobs", "gpus"),
            ("sinfo", "partitions", "available"),
        ):
            rows = [{field: 2}, {field: 10}, {field: None}]
            key = "GPUS" if command == "squeue" else "AVAILABLE"
            handler = Mock(return_value={collection: copy.deepcopy(rows)})
            with (
                patch.dict(cli.COMMAND_HANDLERS, {command: handler}),
                patch.object(cli.config, "read", return_value={}),
            ):
                result = cli.dispatch(
                    cli.parser().parse_args([command, "--sort=-" + key]), Mock()
                )
            self.assertEqual([r[field] for r in result[collection]], [10, 2, None])

    def test_human_table_renders_sorted_rows_and_json_keeps_original_order(self):
        for json_mode in (False, True):
            handler = Mock(
                return_value={
                    "jobs": [{"id": "a", "gpus": 2}, {"id": "b", "gpus": 10}],
                    "warnings": [],
                }
            )
            argv = ["squeue", "--sort=-GPUS", *(["--json"] if json_mode else [])]
            with (
                patch.dict(cli.COMMAND_HANDLERS, {"squeue": handler}),
                patch.object(cli.config, "read", return_value={}),
                patch("slurm_atlas.backend.core.Core"),
                patch("sys.stdout", io.StringIO()) as stdout,
            ):
                self.assertEqual(cli.main(argv), 0)
            if json_mode:
                self.assertEqual(
                    [r["id"] for r in json.loads(stdout.getvalue())["jobs"]], ["a", "b"]
                )
            else:
                self.assertEqual(
                    [line.split()[0] for line in stdout.getvalue().splitlines()[1:]],
                    ["b", "a"],
                )
