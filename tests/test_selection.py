"""Capacity is a ranking hint, never a resource change or admission guarantee."""

import unittest
from unittest.mock import Mock, patch

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.resources import resolve
from slurm_atlas.jobs.script import Request
from slurm_atlas.jobs.selection import select


def gpu(name, count=1):
    return {"id": name, "resources": {"limits": {"nvidia.com/gpu": str(count)}}}


class SelectionTests(unittest.TestCase):
    def test_sufficient_capacity_then_headroom_then_preferences(self):
        profiles = [gpu("one"), gpu("two"), gpu("unknown")]
        request = Request(gpus=1)
        self.assertEqual(
            resolve(request, profiles, ["one"], availability={"one": 1, "two": 4})[
                "profile"
            ],
            "two",
        )
        self.assertEqual(
            resolve(request, profiles, ["one"], availability={"one": 0, "two": 1})[
                "profile"
            ],
            "two",
        )
        self.assertEqual(
            resolve(request, profiles, ["one"], availability={"one": 2, "two": 2})[
                "profile"
            ],
            "one",
        )

    def test_unknown_does_not_invent_zero_capacity(self):
        self.assertEqual(
            resolve(
                Request(gpus=1),
                [gpu("known"), gpu("unknown")],
                ["unknown"],
                availability={"known": 0},
            )["profile"],
            "known",
        )

    def test_never_changes_requested_gpu_count_or_type(self):
        profiles = [gpu("a"), gpu("b", 2)]
        result = resolve(Request(gpus=1), profiles, availability={"b": 100, "a": 0})
        self.assertEqual(result["profile"], "a")
        self.assertEqual(result["resources"]["gpu"], "1")
        with self.assertRaises(AtlasError):
            resolve(Request(gpus=1, gpu_type="A40"), profiles, availability={"a": 8})

    @patch("slurm_atlas.jobs.selection.partition_info")
    def test_cpu_submission_does_not_query_monitoring(self, monitoring):
        core = Mock()
        core.profiles.return_value = [{"id": "cpu"}]
        self.assertEqual(select(Request(), core, {})["profile"], "cpu")
        monitoring.assert_not_called()

    @patch("slurm_atlas.jobs.selection.partition_info")
    def test_live_verified_mapping_reuses_profiles_and_records_provenance(
        self, monitoring
    ):
        core = Mock()
        core.profiles.return_value = [gpu("one"), gpu("two")]
        monitoring.return_value = {
            "observed_at": "now",
            "partitions": [
                {"profiles": ["one"], "gpu_type": "A40", "available": 0},
                {"profiles": ["two"], "gpu_type": "A40", "available": 2},
            ],
        }
        result = select(Request(gpus=1, gpu_type="A40"), core, {})
        self.assertEqual(result["profile"], "two")
        self.assertEqual(result["selection"]["available"], 2)
        self.assertFalse(result["selection"]["admission_guaranteed"])
        core.profiles.assert_called_once()
        self.assertIsNone(monitoring.call_args.args[0].type)
        self.assertEqual(
            monitoring.call_args.kwargs["profiles"], core.profiles.return_value
        )

    @patch(
        "slurm_atlas.jobs.selection.partition_info",
        side_effect=OSError("secret backend detail"),
    )
    def test_monitoring_failure_falls_back_without_leaking_details(self, monitoring):
        import contextlib
        import io

        core = Mock()
        core.profiles.return_value = [gpu("one"), gpu("two")]
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            result = select(Request(gpus=1), core, {"preferences": ["two"]})
        self.assertEqual(result["profile"], "two")
        self.assertIsNone(result["selection"]["available"])
        self.assertNotIn("secret backend detail", output.getvalue())

    @patch("slurm_atlas.jobs.selection.partition_info")
    def test_unknown_live_headroom_does_not_become_a_number(self, monitoring):
        core = Mock()
        core.profiles.return_value = [gpu("one")]
        monitoring.return_value = {
            "partitions": [{"profiles": ["one"], "gpu_type": "A40", "available": None}]
        }
        result = select(Request(gpus=1), core, {})
        self.assertIsNone(result["selection"]["available"])
        self.assertEqual(result["selection"]["basis"], "configured profile order")
