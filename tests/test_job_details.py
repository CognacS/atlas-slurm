"""Job details combine readable facts without raw payloads or mutations."""

import copy
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

import test_commands
import test_accounting
import slurm_atlas.cli.app as cli
from slurm_atlas.common.errors import AtlasError, ProjectStateMissing
from slurm_atlas.jobs.details import native_resources
from slurm_atlas.jobs.queue_monitoring import resource_details
from slurm_atlas.storage.store import encoded


PROFILES = [{"id": "2xa40-shared", "resources": {"limits": {"nvidia.com/gpu": "2"}}}]


def native(state="COMPLETED", owner="alice@fbk.eu"):
    run = test_accounting.native(owner=owner, state=state)
    resources = run["status"]["k8s"]["job"]["spec"]["template"]["spec"]["containers"][
        0
    ]["resources"]
    resources["requests"].update(
        cpu={"number": 1.5, "format": "DECIMAL_SI"},
        memory={"number": 256 * 1024**2, "format": "DECIMAL_SI"},
    )
    resources["limits"] = {
        "cpu": {"number": 4, "format": "DECIMAL_SI"},
        "memory": {"number": 295279008, "format": "DECIMAL_SI"},
        "nvidia.com/gpu": "2",
    }
    return run


def monitored():
    return {
        "id": "foreign",
        "native_id": "foreign",
        "project": "test",
        "project_label": "test",
        "owner_label": "bobfbkeu",
        "user": "bob",
        "state": "R",
        "pod_phase": "Running",
        "partition": "shared-a40",
        "profile": "2xa40-shared",
        "gpus": 2,
        "nodes": 1,
        "nodelist_reason": "observed-node",
        "sources": ["monitoring"],
        "resource_requests": {"cpu": 3.5, "memory": 16 * 1024**3, "gpu": 2},
        "resource_limits": {"cpu": 8, "memory": 20 * 1024**3, "gpu": 2},
    }


class JobDetailTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.core = self.fixture.core
        self.core.runs = Mock(return_value=[native()])
        self.core.profiles = Mock(return_value=copy.deepcopy(PROFILES))
        self.fixture.monitoring.stop()
        self.monitoring = patch(
            "slurm_atlas.jobs.queue_monitoring.observe_queue",
            return_value={"jobs": [], "unidentified": [], "warnings": []},
        )
        self.observe = self.monitoring.start()
        self.addCleanup(self.monitoring.stop)

    def archive(self, **changes):
        record = test_accounting.saved(
            image="training",
            image_ref="registry/image@sha256:OLD",
            revision="pinned",
            workspace="deleted-workspace",
            root="/workspace",
            output_paths={"stdout": "train.out", "stderr": "train.err"},
            **changes,
        )
        previous = self.core.storage.get("jobs/cli-id.json")
        self.core.storage.put(
            "jobs/cli-id.json",
            encoded(record),
            previous=previous[1] if previous else None,
        )
        return record

    def command(self, job_id="native", *args):
        return self.fixture.command("scontrol", "show", "job", job_id, *args)

    def invoke(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with (
            patch("slurm_atlas.backend.core.Core", return_value=self.core),
            patch("sys.stdout", out),
            patch("sys.stderr", err),
        ):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_native_and_cli_ids_join_same_job_with_requested_and_native_limits(self):
        self.archive()
        for key in ("native", "cli-id"):
            row = self.command(key)["job"]
            self.assertEqual(row["id"], "cli-id")
            self.assertEqual(row["native_id"], "native")
            self.assertEqual(row["name"], "training")
            self.assertEqual(row["time_limit"], "00:01:00")
            self.assertEqual(row["native_limit_seconds"], 3600)
            self.assertEqual(row["elapsed"], "00:02:00")
            self.assertEqual(row["visibility"], "core+history")

    def test_fractional_cpu_and_native_memory_limit_are_not_profile_defaults(self):
        self.archive()
        row = self.command()["job"]
        self.assertEqual(row["resource_requests"]["cpu"], 1.5)
        self.assertEqual(row["resource_requests"]["memory"], 256 * 1024**2)
        self.assertEqual(row["resource_limits"]["memory"], 295279008)
        self.assertEqual(row["resource_limits"]["cpu"], 4)

    def test_readable_colleague_job_is_allowed_without_ownership_filter(self):
        self.core.runs.return_value = [native(owner="bob@fbk.eu")]
        row = self.command()["job"]
        self.assertEqual(row["owner"], "bob@fbk.eu")
        self.assertEqual(row["user"], "bob")
        self.assertEqual(row["visibility"], "core")

    def test_deleted_workspace_keeps_id_and_job_pinned_image(self):
        self.archive()
        row = self.command()["job"]
        self.assertEqual(row["workspace_id"], "deleted-workspace")
        self.assertIsNone(row["workspace"])
        self.assertEqual(row["workspace_status"], "missing")
        self.assertEqual(row["image_ref"], "registry/image@sha256:OLD")
        self.assertEqual(row["revision"], "pinned")

    def test_existing_workspace_resolves_label_by_id_not_local_selection(self):
        self.archive()
        self.fixture.s.catalogue.change(
            lambda s: s["workspaces"].update(
                {"deleted-workspace": {"name": "actual-workspace"}}
            )
        )
        row = self.command()["job"]
        self.assertEqual(row["workspace"], "actual-workspace")
        self.assertEqual(row["workspace_status"], "present")

    def test_retained_terminal_record_works_without_native_run(self):
        self.archive()
        self.core.runs.return_value = []
        row = self.command("native")["job"]
        self.assertEqual(row["state"], "COMPLETED")
        self.assertEqual(row["visibility"], "history")
        self.assertEqual(row["elapsed_source"], "runner")
        self.observe.assert_not_called()

    def test_stale_running_history_is_not_verified_execution(self):
        self.archive(state="RUNNING", finished=None)
        self.core.runs.return_value = []
        result = self.command("cli-id")
        self.assertEqual(result["job"]["state"], "UNKNOWN")
        self.assertEqual(result["job"]["recorded_state"], "RUNNING")
        self.assertIsNone(result["job"]["elapsed"])
        self.assertTrue(result["warnings"])

    def test_json_is_projected_not_raw_transport_or_script_data(self):
        self.archive()
        run = self.core.runs.return_value[0]
        run["spec"].update(env={"TOKEN": "RAW_SECRET"}, args=["RAW_SECRET"])
        run["status"]["k8s"]["secret"] = {"data": {"TOKEN": "RAW_SECRET"}}
        run["status"]["k8s"]["configMap"] = {"data": {"script": "RAW_SECRET"}}
        self.core.storage.put(
            "jobs/cli-id.json",
            encoded(
                {
                    **self.archive(),
                    "script": "RAW_SECRET",
                    "credentials": {"key": "RAW_SECRET"},
                }
            ),
            previous=self.core.storage.get("jobs/cli-id.json")[1],
        )
        result = self.command()
        serialized = json.dumps(result)
        self.assertNotIn("RAW_SECRET", serialized)
        self.assertNotIn("configMap", serialized)
        self.assertNotIn('"env"', serialized)

    def test_default_is_readable_key_values_and_json_works_in_all_positions(self):
        self.archive()
        code, out, err = self.invoke(["scontrol", "show", "job", "native"])
        self.assertEqual(code, 0)
        for text in (
            "JobId=cli-id",
            "JobName=training",
            "NumCPUs=1.5",
            "ReqMem=256.0MiB",
            "MemLimit=281.6MiB",
            "Workspace=N/A",
            "Visibility=core+history",
        ):
            self.assertIn(text, out)
        self.assertFalse(out.startswith("{"))
        self.assertEqual(err, "")
        for argv in (
            ["--json", "scontrol", "show", "job", "native"],
            ["scontrol", "--json", "show", "job", "native"],
            ["scontrol", "show", "job", "native", "--json"],
        ):
            code, out, err = self.invoke(argv)
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["job"]["native_id"], "native")
            self.assertEqual(err, "")

    def test_foreground_destinations_and_saved_recovery_paths_are_separate(self):
        self.archive(foreground_paths={"stdout": ".atlas-stdout.log"})
        row = self.command()["job"]
        self.assertEqual(row["stdout"], "client")
        self.assertEqual(row["saved_stdout"], ".atlas-stdout.log")
        self.assertEqual(row["stderr"], "train.err")

    def test_text_quotes_newlines_spaces_and_terminal_control_characters(self):
        record = self.archive()
        record["request"]["name"] = "train space\n\x1b[31m"
        self.core.storage.put(
            "jobs/cli-id.json",
            encoded(record),
            previous=self.core.storage.get("jobs/cli-id.json")[1],
        )
        code, out, err = self.invoke(["scontrol", "show", "job", "native"])
        self.assertEqual(code, 0)
        self.assertIn('JobName="train space\\n\\u001b[31m"', out)
        self.assertNotIn("\x1b", out)
        self.assertEqual(err, "")

    def test_lookup_does_not_reconcile_download_logs_or_write_state(self):
        self.archive()
        with (
            patch(
                "slurm_atlas.jobs.service.Service.reconcile",
                side_effect=AssertionError("reconcile"),
            ),
            patch.object(self.core.storage, "put", side_effect=AssertionError("write")),
        ):
            self.assertEqual(self.command()["job"]["id"], "cli-id")
        self.core.runs.assert_called_once_with("test")

    def test_project_scope_before_or_after_command_prevents_other_reads(self):
        self.core.projects = lambda: [
            SimpleNamespace(metadata=SimpleNamespace(name=n)) for n in ("other", "test")
        ]
        for argv in (
            ["--project", "test", "scontrol", "show", "job", "native"],
            ["scontrol", "show", "job", "native", "--project", "test"],
        ):
            self.core.runs.reset_mock()
            self.assertEqual(self.invoke(argv)[0], 0)
            self.core.runs.assert_called_once_with("test")

    def test_native_only_project_does_not_need_cli_history_or_monitoring(self):
        with patch.object(
            self.core, "objects", side_effect=ProjectStateMissing("not initialized")
        ):
            result = self.command()
        self.assertEqual(result["job"]["visibility"], "core")
        self.assertEqual(result["warnings"], [])
        self.observe.assert_not_called()

    def test_core_function_recovers_cli_alias_when_history_is_unavailable(self):
        self.core.runs.return_value[0]["spec"]["function"] = (
            "container://test/atlas-job-cli-id:version"
        )
        with patch.object(
            self.core, "objects", side_effect=AtlasError("storage unavailable")
        ):
            result = self.command("cli-id")
        self.assertEqual(result["job"]["id"], "cli-id")
        self.assertEqual(result["job"]["native_id"], "native")
        self.assertEqual(result["job"]["visibility"], "core")

    def test_running_cpu_job_with_complete_core_data_needs_no_monitoring(self):
        run = self.core.runs.return_value[0]
        run["status"]["state"] = "RUNNING"
        run["spec"]["profile"] = "cpu"
        resources = run["status"]["k8s"]["job"]["spec"]["template"]["spec"][
            "containers"
        ][0]["resources"]
        resources["requests"].pop("nvidia.com/gpu")
        resources["limits"].pop("nvidia.com/gpu")
        result = self.command()
        self.assertEqual(result["job"]["resource_requests"]["gpu"], 0)
        self.observe.assert_not_called()

    def test_monitoring_only_details_have_unknown_times_and_no_raw_payload(self):
        self.core.runs.return_value = []
        metric = monitored()
        metric["secret"] = "RAW_SECRET"
        self.observe.return_value = {
            "jobs": [metric],
            "unidentified": [],
            "warnings": [],
            "sample_age_seconds": 10,
        }
        result = self.command("foreign")
        row = result["job"]
        self.assertEqual(row["visibility"], "monitoring-only")
        self.assertEqual(row["state"], "RUNNING")
        self.assertEqual(row["user"], "bob")
        self.assertEqual(row["resource_requests"]["cpu"], 3.5)
        self.assertIsNone(row.get("time_limit"))
        self.assertIsNone(row.get("started"))
        self.assertEqual(row["monitoring_sample_age_seconds"], 10)
        self.assertNotIn("RAW_SECRET", json.dumps(result))
        self.assertTrue(self.observe.call_args.kwargs["details"])

    def test_monitoring_supplements_core_but_does_not_replace_core_state(self):
        self.core.runs.return_value[0]["status"]["state"] = "PENDING"
        self.core.runs.return_value[0]["status"]["k8s"]["pods"] = []
        metric = monitored()
        metric.update(id="native", native_id="native")
        self.observe.return_value = {"jobs": [metric], "warnings": []}
        row = self.command()["job"]
        self.assertEqual(row["state"], "PENDING")
        self.assertEqual(row["nodelist"], "observed-node")
        self.assertEqual(row["visibility"], "core+monitoring")

    def test_monitoring_can_fill_missing_limits_without_replacing_requests(self):
        run = self.core.runs.return_value[0]
        run["status"]["state"] = "RUNNING"
        del run["status"]["k8s"]["job"]["spec"]["template"]["spec"]["containers"][0][
            "resources"
        ]["limits"]["cpu"]
        metric = monitored()
        metric.update(id="native", native_id="native")
        self.observe.return_value = {"jobs": [metric], "warnings": []}
        row = self.command()["job"]
        self.assertEqual(row["resource_limits"]["cpu"], 8)
        self.assertEqual(row["resource_requests"]["cpu"], 1.5)

    def test_monitoring_failure_retains_core_details(self):
        self.core.runs.return_value[0]["status"]["state"] = "RUNNING"
        self.core.runs.return_value[0]["status"]["k8s"]["pods"] = []
        self.observe.return_value = {"jobs": [], "warnings": ["Monitoring unavailable"]}
        result = self.command()
        self.assertEqual(result["job"]["native_id"], "native")
        self.assertEqual(result["warnings"], ["Monitoring unavailable"])

    def test_monitoring_cannot_override_explicit_project_scope(self):
        self.core.runs.return_value = []
        metric = monitored()
        metric["project_label"] = "other"
        self.observe.return_value = {"jobs": [metric], "warnings": []}
        with self.assertRaises(AtlasError):
            self.command("foreign", "--project", "test")

    def test_missing_and_invalid_ids_fail_clearly(self):
        self.core.runs.return_value = []
        with self.assertRaises(AtlasError):
            self.command("missing")
        for invalid in ("../state", "native.batch", "a,b"):
            self.core.profiles.reset_mock()
            with self.assertRaises(AtlasError):
                self.command(invalid)
            self.core.profiles.assert_not_called()


class ResourceDetailTests(unittest.TestCase):
    def resources(self, resource="cpu", value="0.5", node="node", unit="core"):
        return {
            "metric": {
                "namespace": "unit",
                "pod": "pod",
                "container": "main",
                "resource": resource,
                "unit": unit,
                "node": node,
            },
            "value": [1000, value],
        }

    def test_monitoring_fractional_quantities_and_replicas(self):
        row = self.resources()
        result, nodes = resource_details([row, copy.deepcopy(row)], ["pod"], "unit")
        self.assertEqual(result["cpu"], 0.5)
        self.assertEqual(nodes, ["node"])

    def test_conflicting_replicas_or_nodes_are_unknown(self):
        for second in (self.resources(value="1"), self.resources(node="other-node")):
            result, _ = resource_details([self.resources(), second], ["pod"], "unit")
            self.assertIsNone(result["cpu"])

    def test_wrong_namespace_units_and_missing_containers_are_not_guessed(self):
        row = self.resources(unit="wrong")
        result, _ = resource_details([row], ["pod"], "unit")
        self.assertIsNone(result["cpu"])
        result, _ = resource_details([self.resources()], ["pod"], "other-unit")
        self.assertIsNone(result["cpu"])

    def test_fractional_gpu_quantities_are_not_declared_as_gpu_counts(self):
        result, _ = resource_details(
            [self.resources(resource="nvidia_com_gpu", value="0.5", unit="integer")],
            ["pod"],
            "unit",
        )
        self.assertIsNone(result["gpu"])

    def test_monitoring_details_preserve_families_and_keep_requests_when_limits_stale(
        self,
    ):
        from contextlib import contextmanager
        import test_queue
        from slurm_atlas.jobs.queue_monitoring import observe_queue

        @contextmanager
        def session(_):
            yield Mock(), {"tenant": "unit"}

        families = test_queue.metrics()
        rows = []
        for family, name in zip(
            families,
            (
                "kube_pod_labels",
                "kube_pod_status_phase",
                "kube_pod_container_resource_requests",
            ),
        ):
            for row in family:
                row["metric"]["__name__"] = name
                rows.append(row)
        for kind in ("requests", "limits"):
            for resource, value, unit in (
                ("cpu", "0.5", "core"),
                ("memory", "1024", "byte"),
            ):
                row = self.resources(resource=resource, value=value, unit=unit)
                row["metric"]["__name__"] = "kube_pod_container_resource_" + kind
                rows.append(row)

        def execute(limit_age):
            with (
                patch("slurm_atlas.jobs.queue_monitoring.monitoring_session", session),
                patch(
                    "slurm_atlas.jobs.queue_monitoring.discover_sources",
                    return_value=("tenant", "global"),
                ),
                patch(
                    "slurm_atlas.monitoring.capacity.instant_vector",
                    side_effect=[
                        rows,
                        [test_queue.sample({}, 5)],
                        [test_queue.sample({}, limit_age)],
                    ],
                ) as query,
            ):
                result = observe_queue(
                    Mock(), test_queue.PROFILES, when=1000, details=True
                )
            self.assertEqual(query.call_count, 3)
            self.assertIn('"atlas_family"', query.call_args_list[0].args[2])
            self.assertNotIn(
                "kube_pod_container_resource_limits|", query.call_args_list[1].args[2]
            )
            self.assertIn(
                "timestamp(kube_pod_container_resource_limits{",
                query.call_args_list[2].args[2],
            )
            return result

        result = execute(10)
        self.assertEqual(result["jobs"][0]["resource_requests"]["cpu"], 0.5)
        self.assertEqual(result["jobs"][0]["resource_limits"]["cpu"], 0.5)
        result = execute(500)
        self.assertEqual(result["jobs"][0]["resource_requests"]["cpu"], 0.5)
        self.assertIsNone(result["jobs"][0]["resource_limits"]["cpu"])
        self.assertTrue(result["warnings"])

    def test_native_resource_requests_and_limits_keep_cpu_and_memory_units(self):
        run = native()
        self.assertEqual(native_resources(run, "requests")["cpu"], 1.5)
        self.assertEqual(native_resources(run, "limits")["memory"], 295279008)
