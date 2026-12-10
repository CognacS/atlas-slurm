"""Queue commitments, global GPU accounting and honest unknown-data behavior."""

from contextlib import contextmanager
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import slurm_atlas.monitoring.capacity as capacity
import slurm_atlas.cli.app as cli
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.monitoring.client import LoginRequired


def sample(metric_value, **labels):
    return {"metric": labels, "value": [1700000000, str(metric_value)]}


def quota(queue, flavor, nominal, borrowing, reserved, admitted):
    return [
        sample(
            value,
            __name__=capacity.QUOTA_PREFIX + name,
            namespace="tenant",
            cluster_queue=queue,
            flavor=flavor,
            resource="nvidia.com/gpu",
            replica_role="leader",
        )
        for name, value in {
            "nominal_quota": nominal,
            "borrowing_limit": borrowing,
            "resource_reservation": reserved,
            "resource_usage": admitted,
        }.items()
    ]


def profile(name, gpus):
    return {"id": name, "resources": {"limits": {"nvidia.com/gpu": str(gpus)}}}


class CapacityTests(unittest.TestCase):
    def setUp(self):
        self.core = Mock()
        self.core.profiles.return_value = [
            profile("1xa40", 1),
            profile("1xa40-shared", 1),
            profile("3xa40-shared", 3),
            profile("1xl40s-shared", 1),
            profile("cpu", 0),
        ]
        self.quotas = (
            quota("cluster-unit", "a40", 3, 0, 2, 1)
            + quota("cluster-unit-shared", "a40", 0, 4, 1, 1)
            + quota("cluster-unit-shared", "l40s", 0, 7, 5, 4)
        )
        self.inventory = [
            sample(4, node="a", resource="nvidia_com_gpu"),
            sample(6, node="b", resource="nvidia_com_gpu"),
            sample(5, node="c", resource="nvidia_com_gpu"),
        ]
        self.models = [
            sample(1, node=n, key="nvidia.com/gpu.model", value=f)
            for n, f in (("a", "a40"), ("b", "a40"), ("c", "l40s"))
        ]
        self.allocations = [
            sample(1, node="a"),
            sample(2, node="b"),
            sample(1, node="c"),
        ]
        self.families = [sample(1, __name__=name) for name in capacity.GLOBAL_FAMILIES]
        self.age = 10
        self.fail = None
        self.args = SimpleNamespace(type=None, max_age=120)

    def query(self, client, source, expression, when):
        if self.fail and self.fail in expression:
            raise AtlasError("Unavailable")
        if "timestamp(" in expression:
            if 'timestamp({__name__=~"kueue_' in expression:
                raise AtlasError("Prometheus label collision across quota families")
            return [sample(self.age)]
        if expression.startswith("count by(__name__)"):
            return self.families
        if expression.startswith("{__name__=~"):
            return self.quotas
        if expression.startswith("kube_node_status_allocatable"):
            return self.inventory
        if expression.startswith("kube_node_spec_taint"):
            return self.models
        if expression.startswith("sum by(node)"):
            return self.allocations
        raise AssertionError(expression)

    def run_info(self):
        @contextmanager
        def session(core):
            yield Mock(), {"tenant": "tenant"}

        with (
            patch.object(capacity, "monitoring_session", side_effect=session),
            patch.object(
                capacity,
                "discover_sources",
                return_value=("tenant-source", "global-source"),
            ),
            patch.object(capacity, "instant_vector", side_effect=self.query),
            patch.object(capacity.time, "time", return_value=1700000000),
        ):
            return capacity.partition_info(self.args, self.core, {})

    def test_one_row_per_policy_model_uses_commitments_and_dynamic_counts(self):
        report = self.run_info()
        rows = {r["partition"]: r for r in report["partitions"]}
        self.assertEqual(len(rows), 3)
        reserved, shared = rows["reserved-a40"], rows["shared-a40"]
        self.assertEqual(reserved["quota"], "2/3")  # Admitted usage is only 1.
        self.assertEqual(reserved["available"], 1)
        self.assertEqual(shared["quota"], "1/4")
        self.assertEqual(shared["available"], 3)
        self.assertEqual(shared["gpu_total"], 10)
        self.assertEqual(shared["gpu_idle"], 7)
        self.assertEqual(reserved["gpu_total"], shared["gpu_total"])
        self.assertEqual(len(shared["profiles"]), 2)
        self.assertEqual(shared["avail"], "up")
        self.assertIsNone(shared["timelimit"])
        self.assertFalse(report["warnings"])

    def test_zero_free_capacity_still_reports_monitoring_up(self):
        self.allocations = [
            sample(4, node="a"),
            sample(6, node="b"),
            sample(5, node="c"),
        ]
        row = self.run_info()["partitions"][0]
        self.assertEqual(row["gpu_idle"], 0)
        self.assertEqual(row["available"], 0)
        self.assertEqual(row["avail"], "up")

    def test_cross_tenant_and_follower_quota_samples_are_not_added(self):
        for original in list(self.quotas):
            other = json.loads(json.dumps(original))
            other["metric"]["namespace"] = "other-tenant"
            other["value"][1] = "999"
            self.quotas.append(other)
            follower = json.loads(json.dumps(original))
            follower["metric"]["replica_role"] = "follower"
            follower["value"][1] = "999"
            self.quotas.append(follower)
        self.assertEqual(self.run_info()["partitions"][0]["quota"], "2/3")

    def test_identical_replicas_do_not_double_inventory_or_quota(self):
        self.inventory *= 2
        self.models *= 2
        self.allocations *= 2
        self.quotas *= 2
        rows = self.run_info()["partitions"]
        self.assertEqual(rows[0]["gpu_total"], 10)
        self.assertEqual(rows[0]["quota"], "2/3")

    def test_conflicting_inventory_is_unknown_instead_of_plausible_count(self):
        self.inventory.append(sample(99, node="a"))
        report = self.run_info()
        self.assertIsNone(report["partitions"][0]["gpu_total"])
        self.assertIsNone(report["partitions"][0]["available"])
        self.assertEqual(report["partitions"][0]["quota"], "2/3")
        self.assertTrue(report["warnings"])

    def test_missing_allocation_family_does_not_imply_all_gpus_idle(self):
        self.families = [
            r
            for r in self.families
            if r["metric"]["__name__"] != "kube_pod_container_resource_requests"
        ]
        self.allocations = []
        self.assertIsNone(self.run_info()["partitions"][0]["gpu_idle"])

    def test_empty_allocations_with_fresh_complete_families_means_zero_allocated(self):
        self.allocations = []
        self.assertEqual(self.run_info()["partitions"][0]["gpu_idle"], 10)

    def test_stale_data_keeps_rows_but_returns_unknown_numbers(self):
        self.age = 121
        report = self.run_info()
        self.assertEqual(len(report["partitions"]), 3)
        self.assertTrue(
            all(
                r["quota"] is None and r["gpu_idle"] is None and r["available"] is None
                for r in report["partitions"]
            )
        )
        self.assertTrue(report["warnings"])

    def test_overcommitted_or_unbounded_quota_never_becomes_negative_or_zero(self):
        for kind, value in (
            ("resource_reservation", "999"),
            ("borrowing_limit", "+Inf"),
        ):
            original = json.loads(json.dumps(self.quotas))
            for row in self.quotas:
                if row["metric"]["__name__"] == capacity.QUOTA_PREFIX + kind:
                    row["value"][1] = value
            row = self.run_info()["partitions"][0]
            self.assertIsNone(row["quota"])
            self.assertIsNone(row["available"])
            self.quotas = original

    def test_global_failure_preserves_quota_without_inventing_gpu_capacity(self):
        self.fail = "kube_node_status_allocatable"
        report = self.run_info()
        self.assertEqual(report["partitions"][0]["quota"], "2/3")
        self.assertIsNone(report["partitions"][0]["available"])

    def test_missing_model_mapping_cannot_silently_undercount_hardware(self):
        self.models.pop()
        self.assertIsNone(self.run_info()["partitions"][0]["gpu_total"])

    def test_model_filter_and_invalid_sample_age(self):
        self.args.type = "l40s"
        self.assertEqual(
            [r["partition"] for r in self.run_info()["partitions"]], ["shared-l40s"]
        )
        self.args.max_age = float("nan")
        with self.assertRaises(AtlasError):
            self.run_info()

    def test_cached_old_response_is_rejected_even_when_its_cached_age_is_small(self):
        self.inventory[0]["value"][0] -= 600
        report = self.run_info()
        self.assertIsNone(report["partitions"][0]["gpu_idle"])
        self.assertTrue(report["warnings"])

    def test_conflicting_quota_replicas_do_not_create_false_headroom(self):
        conflict = json.loads(json.dumps(self.quotas[0]))
        conflict["value"][1] = "99"
        self.quotas.append(conflict)
        row = self.run_info()["partitions"][0]
        self.assertIsNone(row["quota"])
        self.assertIsNone(row["available"])

    def test_legacy_cpu_and_capability_views_do_not_need_monitoring(self):
        from slurm_atlas.jobs.inspection import resource_info

        self.core.get.return_value = {"metrics": []}
        with patch.object(
            capacity,
            "monitoring_session",
            side_effect=AssertionError("Monitoring must not be used"),
        ):
            for cpu, explicit in (("cpu", False), (None, True)):
                report = resource_info(
                    SimpleNamespace(type=cpu, capabilities=explicit), self.core, {}
                )
                self.assertIn("capabilities", report)
                self.assertNotIn("partitions", report)

    def test_authentication_errors_are_not_hidden_as_missing_capacity(self):
        @contextmanager
        def rejected(*args):
            raise LoginRequired("Run atlas login")
            yield

        with patch.object(capacity, "monitoring_session", side_effect=rejected):
            with self.assertRaises(LoginRequired):
                capacity.partition_info(self.args, self.core, {})

    def test_cli_table_and_json_use_same_rows(self):
        report = self.run_info()
        for json_mode in (False, True):
            output = io.StringIO()
            with (
                patch("slurm_atlas.backend.core.Core", return_value=self.core),
                patch.object(cli, "dispatch", return_value=report),
                patch("sys.stdout", output),
            ):
                self.assertEqual(
                    cli.main(["sinfo", *(["--json"] if json_mode else [])]), 0
                )
            if json_mode:
                self.assertEqual(
                    json.loads(output.getvalue())["partitions"], report["partitions"]
                )
            else:
                self.assertEqual(
                    output.getvalue().splitlines()[0].split(),
                    list(cli.SINFO_COLUMNS.values()),
                )
                self.assertIn("N/A", output.getvalue())
                self.assertNotIn("None", output.getvalue())
