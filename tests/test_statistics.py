"""Running statistics must preserve attribution, freshness and physical units."""

import copy
import io
import json
from contextlib import contextmanager
import unittest
from unittest.mock import Mock, patch

import test_commands
import test_accounting
import slurm_atlas.cli.app as cli
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.statistics import identity_row
from slurm_atlas.jobs.statistics_metrics import (
    CPU,
    MEMORY,
    GPU,
    GPU_MEMORY,
    project_samples,
    query_expression,
    observe_statistics,
)

NOW = 1000


def native(state="RUNNING", owner="alice@fbk.eu", run_id="native"):
    run = test_accounting.native(run_id, owner, state)
    pod = run["status"]["k8s"]["pods"][0]
    pod["metadata"] = {"name": "pod", "uid": "pod-uid"}
    pod["status"]["phase"] = "Running"
    container = pod["status"]["containerStatuses"][0]
    container["containerID"] = "containerd://abc"
    container["state"] = {"running": {"startedAt": "1970-01-01T00:15:00Z"}}
    return run


def job(gpus=2):
    row = identity_row("cli-id", "test", {}, native(), "alice@fbk.eu")
    row["gpus"] = gpus
    return row


def sample(labels, value):
    return {"metric": labels, "value": [NOW, str(value)]}


def reading(family, value, age=10, device=None, replica="first", **labels):
    m = {
        "namespace": "unit",
        "dhcore_framework": "k8sjob",
        "dhcore_run": "native",
        "pod": "pod",
        "container": "main",
        "uid": "pod-uid",
        "instance": replica,
        "atlas_metric": family,
        "id": "/cri-containerd-abc.scope",
    }
    if family == CPU:
        m["cpu"] = "total"
    if device:
        m.update(UUID=device, pod_uid="pod-uid")
        del m["id"]
    m.update(labels)
    return [
        sample({**m, "atlas_stat": "rate" if family == CPU else "value"}, value),
        sample({**m, "atlas_stat": "age"}, age),
    ]


def running(pod="pod", namespace="unit", timestamp=995):
    return sample(
        {"namespace": namespace, "pod": pod, "atlas_stat": "running"}, timestamp
    )


def assignment(device, run_id="native", pod="pod"):
    return sample(
        {
            "namespace": "unit",
            "pod": pod,
            "UUID": device,
            "dhcore_run": run_id,
            "atlas_stat": "assignment",
        },
        995,
    )


def measurements():
    return [
        running(),
        assignment("gpu-0"),
        assignment("gpu-1"),
        *reading(CPU, 1.5, 12),
        *reading(MEMORY, 1024**3, 10),
        *reading(GPU, 80, 15, "gpu-0"),
        *reading(GPU, 40, 20, "gpu-1"),
        *reading(GPU_MEMORY, 100, 15, "gpu-0"),
        *reading(GPU_MEMORY, 200, 20, "gpu-1"),
    ]


def project(rows=None, gpus=2):
    return project_samples(
        measurements() if rows is None else rows, [job(gpus)], "unit", NOW
    )["native"]


class MeasurementTests(unittest.TestCase):
    def test_gpu_util_is_sum_and_memory_uses_mib_not_decimal_mb(self):
        result = project()
        self.assertEqual(result["gpu_util_percent"], 120)
        self.assertEqual(result["gpu_memory_bytes"], 300 * 1024**2)
        self.assertEqual(result["cpu_cores"], 1.5)
        self.assertEqual(result["memory_bytes"], 1024**3)
        self.assertEqual(result["sample_age_seconds"], 20)
        self.assertEqual(result["availability"], "available")
        self.assertEqual(len(result["devices"]), 2)

    def test_duplicate_scrape_replicas_do_not_double_usage(self):
        rows = measurements()
        for row in copy.deepcopy(rows):
            row["metric"]["instance"] = "second"
            rows.append(row)
        self.assertEqual(project(rows)["gpu_util_percent"], 120)
        self.assertEqual(project(rows)["cpu_cores"], 1.5)
        self.assertEqual(project(rows)["memory_bytes"], 1024**3)

    def test_freshest_replica_wins_without_averaging_old_values(self):
        rows = measurements() + reading(CPU, 99, 30, replica="old")
        self.assertEqual(project(rows)["cpu_cores"], 1.5)

    def test_tied_conflicting_replicas_are_unknown(self):
        rows = measurements() + reading(CPU, 99, 12, replica="conflict")
        result = project(rows)
        self.assertNotIn("cpu_cores", result)
        self.assertEqual(result["availability"], "partial")

    def test_stale_field_does_not_hide_other_fresh_measurements(self):
        rows = measurements()
        for row in rows:
            if (
                row["metric"].get("atlas_metric") == MEMORY
                and row["metric"].get("atlas_stat") == "age"
            ):
                row["value"][1] = "121"
        result = project(rows)
        self.assertNotIn("memory_bytes", result)
        self.assertEqual(result["cpu_cores"], 1.5)
        self.assertEqual(result["availability"], "partial")

    def test_future_or_missing_scrape_age_never_becomes_fresh(self):
        rows = measurements()
        for row in rows:
            if row["metric"].get("atlas_stat") == "age":
                row["value"][1] = "-1"
        self.assertEqual(project(rows)["availability"], "unavailable")
        rows = [r for r in measurements() if r["metric"].get("atlas_stat") != "age"]
        self.assertEqual(project(rows)["availability"], "unavailable")

    def test_partial_gpu_coverage_does_not_claim_a_complete_total(self):
        rows = [r for r in measurements() if r["metric"].get("UUID") != "gpu-1"]
        result = project(rows)
        self.assertNotIn("gpu_util_percent", result)
        self.assertNotIn("gpu_memory_bytes", result)
        self.assertEqual(result["availability"], "partial")

    def test_gpu_memory_can_be_missing_while_utilization_is_complete(self):
        rows = [
            r
            for r in measurements()
            if not (
                r["metric"].get("UUID") == "gpu-1"
                and r["metric"].get("atlas_metric") == GPU_MEMORY
            )
        ]
        result = project(rows)
        self.assertEqual(result["gpu_util_percent"], 120)
        self.assertNotIn("gpu_memory_bytes", result)

    def test_shared_device_with_another_live_unit_run_is_ambiguous(self):
        rows = measurements() + [
            running("other-pod"),
            assignment("gpu-0", "other-run", "other-pod"),
        ]
        result = project(rows)
        self.assertNotIn("gpu_util_percent", result)
        self.assertEqual(result["cpu_cores"], 1.5)

    def test_namespace_container_uid_and_container_instance_are_enforced(self):
        for field, value in (
            ("namespace", "other-unit"),
            ("uid", "wrong-pod"),
            ("id", "/old-container.scope"),
        ):
            rows = measurements()
            for row in rows:
                if row["metric"].get("atlas_metric") == CPU:
                    row["metric"][field] = value
            self.assertNotIn("cpu_cores", project(rows), (field, value))

    def test_terminated_pod_samples_are_not_live_usage(self):
        rows = [r for r in measurements() if r["metric"].get("atlas_stat") != "running"]
        self.assertEqual(project(rows)["availability"], "unavailable")

    def test_empty_response_is_unavailable_not_a_nonempty_envelope(self):
        self.assertEqual(project([])["availability"], "unavailable")
        self.assertIsNone(project([])["sample_age_seconds"])

    def test_invalid_gauges_do_not_become_totals(self):
        for value in ("NaN", "Inf", "-1", "101"):
            rows = measurements()
            for row in rows:
                if (
                    row["metric"].get("atlas_metric") == GPU
                    and row["metric"].get("atlas_stat") == "value"
                ):
                    row["value"][1] = value
            self.assertNotIn("gpu_util_percent", project(rows), value)

    def test_overflowing_gpu_memory_conversion_is_unavailable_not_infinity(self):
        rows = measurements()
        for row in rows:
            if (
                row["metric"].get("atlas_metric") == GPU_MEMORY
                and row["metric"].get("atlas_stat") == "value"
            ):
                row["value"][1] = "1e308"
        result = project(rows)
        self.assertNotIn("gpu_memory_bytes", result)
        self.assertTrue(
            all(device["memory_bytes"] is None for device in result["devices"])
        )

    def test_cpu_only_job_has_no_invented_gpu_readings(self):
        rows = [running(), *reading(CPU, 0), *reading(MEMORY, 0)]
        result = project(rows, gpus=0)
        self.assertEqual(result["availability"], "available")
        self.assertEqual(result["cpu_cores"], 0)
        self.assertEqual(result["memory_bytes"], 0)
        self.assertNotIn("gpu_util_percent", result)

    def test_query_preserves_namespace_and_escapes_run_id_regex(self):
        expression = query_expression("unit", ["a|b", 'quoted"id'])
        self.assertIn('namespace="unit"', expression)
        self.assertIn("[120s]", expression)
        self.assertNotIn('dhcore_run=~"a|b', expression)

    def test_freshness_queries_timestamp_original_selectors_not_relabelled_expressions(
        self,
    ):
        expression = query_expression("unit", ["native"])
        self.assertNotIn("timestamp(label_replace", expression)
        for family in (CPU, MEMORY, GPU, GPU_MEMORY):
            self.assertIn("timestamp(" + family + "{", expression)
        self.assertIn("timestamp(kube_pod_status_phase{", expression)

    def test_metric_queries_are_batched_and_never_open_a_browser(self):
        @contextmanager
        def session(_):
            yield Mock(), {"tenant": "unit"}

        jobs = [{**job(), "native_id": "run-" + str(i)} for i in range(9)]
        with (
            patch("slurm_atlas.jobs.statistics_metrics.monitoring_session", session),
            patch(
                "slurm_atlas.jobs.statistics_metrics.time",
                Mock(time=Mock(return_value=NOW)),
            ),
            patch(
                "slurm_atlas.jobs.statistics_metrics.discover_sources",
                return_value=("tenant", "global"),
            ),
            patch(
                "slurm_atlas.monitoring.capacity.instant_vector", return_value=[]
            ) as query,
        ):
            result = observe_statistics(Mock(), jobs)
        self.assertEqual(query.call_count, 3)
        self.assertEqual(len(result["jobs"]), 9)
        self.assertTrue(
            all('namespace="unit"' in call.args[2] for call in query.call_args_list)
        )

    def test_auth_failure_has_safe_diagnostic_not_server_or_cookie_text(self):
        with patch(
            "slurm_atlas.jobs.statistics_metrics.monitoring_session",
            side_effect=AtlasError("secret-text"),
        ):
            result = observe_statistics(Mock(), [job()])
        self.assertEqual(result["jobs"], {})
        self.assertIn("atlas login --status", result["warnings"][0])
        self.assertNotIn("secret-text", str(result))


class StatisticsCommandTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.core = self.fixture.core
        self.core.runs = Mock(return_value=[native()])
        self.measurement = patch(
            "slurm_atlas.jobs.statistics_metrics.observe_statistics",
            return_value={
                "jobs": {"native": project()},
                "warnings": [],
                "observed_at": "test-time",
            },
        )
        self.observe = self.measurement.start()
        self.addCleanup(self.measurement.stop)

    def command(self, *args):
        return self.fixture.command("sstat", "-j", "native", *args)

    def invoke(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with (
            patch("slurm_atlas.backend.core.Core", return_value=self.core),
            patch("sys.stdout", out),
            patch("sys.stderr", err),
        ):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_readable_table_has_summed_gpu_util_and_explicit_units(self):
        code, output, errors = self.invoke(["sstat", "-j", "native"])
        self.assertEqual(code, 0)
        for text in ("CPU(CORES)", "1.50", "1.0GiB", "120.0%", "300.0MiB", "20s"):
            self.assertIn(text, output)
        self.assertNotIn("AVERSS", output)
        self.assertNotIn("MAXRSS", output)
        self.assertEqual(errors, "")

    def test_json_before_and_after_command_keeps_device_readings(self):
        for argv in (
            ["--json", "sstat", "-j", "native"],
            ["sstat", "-j", "native", "--json"],
        ):
            code, out, err = self.invoke(argv)
            result = json.loads(out)
            self.assertEqual(code, 0)
            self.assertEqual(result["jobs"][0]["gpu_util_percent"], 120)
            self.assertEqual(len(result["jobs"][0]["devices"]), 2)
            self.assertEqual(err, "")

    def test_missing_jobs_is_rejected_before_backend_initialization(self):
        with (
            patch("slurm_atlas.backend.core.Core") as core,
            patch("sys.stderr", io.StringIO()),
        ):
            self.assertEqual(cli.main(["sstat"]), 2)
            core.assert_not_called()

    def test_empty_or_step_job_ids_are_explicit_errors(self):
        for value in ("", "native,", "native.batch"):
            with self.assertRaises(AtlasError):
                self.fixture.command("sstat", "-j", value)
        self.core.runs.assert_not_called()

    def test_shortened_owner_collision_does_not_grant_statistics_access(self):
        self.core.runs.return_value = [native(owner="a.lice@fbk.eu")]
        with self.assertRaises(AtlasError):
            self.command()
        self.observe.assert_not_called()

    def test_noheader_and_project_before_or_after_subcommand(self):
        for argv in (
            ["sstat", "-j", "native", "-n"],
            ["sstat", "-j", "native", "--noheader"],
            ["--project", "test", "sstat", "-j", "native", "-n"],
            ["sstat", "-j", "native", "--project", "test", "-n"],
        ):
            code, out, err = self.invoke(argv)
            self.assertEqual(code, 0)
            self.assertEqual(len(out.splitlines()), 1)
            self.assertNotIn("JOBID", out)
            self.assertEqual(err, "")

    def test_pending_and_terminal_jobs_never_query_live_metrics(self):
        for state in ("PENDING", "COMPLETED"):
            self.core.runs.return_value = [native(state=state)]
            self.observe.reset_mock()
            result = self.command()
            row = result["jobs"][0]
            self.assertEqual(row["availability"], "not_running")
            self.assertIsNone(row["cpu_cores"])
            self.assertIn(state, row["reason"])
            self.assertTrue(result["warnings"])
            self.observe.assert_not_called()

    def test_archived_running_state_without_core_is_not_proof_of_live_execution(self):
        from slurm_atlas.storage.store import encoded

        self.core.runs.return_value = []
        self.core.storage.put(
            "jobs/stale.json",
            encoded(
                {"owner": "alice@fbk.eu", "native_id": "removed", "state": "RUNNING"}
            ),
        )
        result = self.fixture.command("sstat", "-j", "stale")
        self.assertEqual(result["jobs"][0]["availability"], "unavailable")
        self.assertIn("cannot be verified", result["jobs"][0]["reason"])
        self.observe.assert_not_called()

    def test_cli_and_native_aliases_are_deduplicated(self):
        self.fixture.s.catalogue.change(
            lambda s: s["jobs"].update(
                {
                    "cli-id": {
                        "native_id": "native",
                        "owner": "alice@fbk.eu",
                        "request": {"name": "training", "gpus": 2},
                    }
                }
            )
        )
        result = self.fixture.command("sstat", "-j", "cli-id,native")
        self.assertEqual(len(result["jobs"]), 1)
        self.assertEqual(result["jobs"][0]["id"], "cli-id")
        self.assertEqual(result["jobs"][0]["name"], "training")

    def test_missing_alias_does_not_discard_owned_results_or_reveal_others(self):
        result = self.fixture.command("sstat", "-j", "native,missing")
        self.assertEqual(len(result["jobs"]), 1)
        self.assertIn("missing", result["warnings"][0])
        self.assertNotIn("bob", str(result))

    def test_read_only_and_no_per_job_reconciliation_or_history_enumeration(self):
        with (
            patch(
                "slurm_atlas.jobs.service.Service.reconcile",
                side_effect=AssertionError("reconcile"),
            ),
            patch.object(self.core.storage, "put", side_effect=AssertionError("write")),
            patch.object(
                self.core.storage, "list", side_effect=AssertionError("history listing")
            ),
        ):
            self.assertEqual(len(self.command()["jobs"]), 1)
        self.core.runs.assert_called_once_with("test")

    def test_unavailable_metrics_have_na_and_stable_numeric_nulls(self):
        self.observe.return_value = {
            "jobs": {},
            "warnings": ["monitoring unavailable"],
            "observed_at": None,
        }
        code, out, err = self.invoke(["sstat", "-j", "native"])
        self.assertEqual(code, 0)
        self.assertIn("N/A", out)
        self.assertNotIn("None", out)
        self.assertIn("monitoring unavailable", err)
        row = self.command()["jobs"][0]
        self.assertIsNone(row["gpu_util_percent"])
        self.assertEqual(row["availability"], "unavailable")
