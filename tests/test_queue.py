"""Queue union, uncertainty and GPU accounting, independent of live identities."""

from contextlib import contextmanager
import io
import json
import unittest
from unittest.mock import patch, Mock

import test_commands
import slurm_atlas.cli.app as cli
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.queue import core_row, merge_rows, owner_display, timestamp
from slurm_atlas.jobs.queue_monitoring import (
    pod_observations,
    queue_rows,
    observe_queue,
)


PROFILES = [
    {"id": "1xa40", "resources": {"limits": {"nvidia.com/gpu": "1"}}},
    {"id": "2xa40-shared", "resources": {"limits": {"nvidia.com/gpu": "2"}}},
]


def sample(metric, value=1):
    return {"metric": metric, "value": [1000, str(value)]}


def metrics(
    pod="pod",
    run="native",
    owner="alicefbkeu",
    profile="1xa40",
    phase="Running",
    gpus=1,
    framework="k8sjob",
    node="node",
):
    labels = {
        "namespace": "unit",
        "pod": pod,
        "dhcore_user": owner,
        "dhcore_project": "test",
        "dhcore_template": profile,
        "dhcore_framework": framework,
        "kueue_x_k8s_io_queue_name": "unit-shared"
        if profile.endswith("-shared")
        else "unit",
    }
    if run:
        labels["dhcore_run"] = run
    return (
        [sample(labels)],
        [sample({"namespace": "unit", "pod": pod, "phase": phase})],
        [
            sample(
                {
                    "namespace": "unit",
                    "pod": pod,
                    "container": "main",
                    "node": node,
                    "resource": "nvidia_com_gpu",
                },
                gpus,
            )
        ],
    )


def pods(*sets):
    families = [[], [], []]
    for items in sets:
        for target, family in zip(families, items):
            target.extend(family)
    return pod_observations(*families, PROFILES, "unit")


class MonitoringQueueTests(unittest.TestCase):
    def test_replica_dedup_and_same_run_replacement_pods(self):
        first = metrics()
        jobs, unknown = queue_rows(pods(first, first, metrics(pod="replacement")))
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["gpus"], 2)
        self.assertEqual(len(jobs[0]["pods"]), 2)
        self.assertEqual(unknown, [])

    def test_residual_is_per_owner_partition_and_never_pending(self):
        known = metrics()
        unknown = metrics(pod="unidentified", run=None, gpus=2)
        shared = metrics(pod="shared", run=None, profile="2xa40-shared", gpus=2)
        other = metrics(pod="other", run=None, owner="bobfbkeu", gpus=1)
        jobs, unknown = queue_rows(pods(known, unknown, shared, other))
        self.assertEqual(len(jobs), 1)
        self.assertEqual(
            {(r["user"], r["partition"], r["gpus"]) for r in unknown},
            {
                ("alice", "reserved-a40", 2),
                ("alice", "shared-a40", 2),
                ("bob", "reserved-a40", 1),
            },
        )
        self.assertTrue(
            all(
                r["id"] is None and r["synthetic"] and r["state"] == "UNK"
                for r in unknown
            )
        )

    def test_unbound_pending_pod_lists_request_without_claiming_allocation(self):
        jobs, unknown = queue_rows(
            pods(
                metrics(phase="Pending", node=""),
                metrics(pod="other", run=None, phase="Pending", node=""),
            )
        )
        self.assertEqual(jobs[0]["state"], "PD")
        self.assertEqual(jobs[0]["gpus"], 1)
        self.assertEqual(unknown, [])

    def test_cross_unit_and_terminal_pods_are_not_listed(self):
        foreign = metrics()
        for family in foreign:
            for row in family:
                row["metric"]["namespace"] = "other-unit"
        self.assertEqual(
            queue_rows(pods(foreign, metrics(pod="done", phase="Succeeded"))), ([], [])
        )

    def test_conflicting_replicas_do_not_make_up_gpu_counts(self):
        original = metrics()
        conflict = metrics(gpus=3)
        jobs, unknown = queue_rows(pods(original, conflict))
        self.assertIsNone(jobs[0]["gpus"])
        self.assertEqual(unknown, [])

    def test_conflicting_node_assignments_do_not_double_reservations(self):
        jobs, unknown = queue_rows(pods(metrics(node="first"), metrics(node="second")))
        self.assertIsNone(jobs[0]["gpus"])
        self.assertEqual(unknown, [])

    def test_profile_queue_mismatch_is_unknown_not_guessed(self):
        data = metrics()
        data[0][0]["metric"]["kueue_x_k8s_io_queue_name"] = "unit-shared"
        jobs, unknown = queue_rows(pods(data))
        self.assertIsNone(jobs[0]["partition"])
        self.assertEqual(unknown, [])

    def test_session_failure_keeps_safe_diagnostic_without_server_text(self):
        with patch(
            "slurm_atlas.jobs.queue_monitoring.monitoring_session",
            side_effect=AtlasError("secret-server-text"),
        ):
            result = observe_queue(Mock(), PROFILES)
        self.assertEqual(result["jobs"], [])
        self.assertIn("Run atlas login --status", result["warnings"][0])
        self.assertNotIn("secret-server-text", str(result))

    def test_malformed_monitoring_payload_keeps_partial_core_visibility(self):
        @contextmanager
        def session(_):
            yield Mock(), {"tenant": "unit"}

        with (
            patch("slurm_atlas.jobs.queue_monitoring.monitoring_session", session),
            patch(
                "slurm_atlas.jobs.queue_monitoring.discover_sources",
                side_effect=KeyError("internal-detail"),
            ),
        ):
            result = observe_queue(Mock(), PROFILES)
        self.assertEqual(result["jobs"], [])
        self.assertTrue(result["warnings"])
        self.assertNotIn("internal-detail", str(result))

    def test_combined_query_is_unit_scoped_and_stale_data_is_not_listed(self):
        @contextmanager
        def session(_):
            yield Mock(), {"tenant": "unit"}

        families = metrics()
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
        with (
            patch("slurm_atlas.jobs.queue_monitoring.monitoring_session", session),
            patch(
                "slurm_atlas.jobs.queue_monitoring.discover_sources",
                return_value=("tenant", "global"),
            ),
            patch(
                "slurm_atlas.monitoring.capacity.instant_vector",
                side_effect=[rows, [sample({}, 5)]],
            ) as query,
        ):
            result = observe_queue(Mock(), PROFILES, 1000)
        self.assertEqual(len(result["jobs"]), 1)
        self.assertEqual(query.call_count, 2)
        self.assertNotIn(" or ", query.call_args_list[1].args[2])
        self.assertTrue(
            all('namespace="unit"' in call.args[2] for call in query.call_args_list)
        )
        with (
            patch("slurm_atlas.jobs.queue_monitoring.monitoring_session", session),
            patch(
                "slurm_atlas.jobs.queue_monitoring.discover_sources",
                return_value=("tenant", "global"),
            ),
            patch(
                "slurm_atlas.monitoring.capacity.instant_vector",
                side_effect=[rows, [sample({}, 500)]],
            ),
        ):
            result = observe_queue(Mock(), PROFILES, 1000)
        self.assertEqual(result["jobs"], [])
        self.assertTrue(result["warnings"])


class QueueProjectionTests(unittest.TestCase):
    def test_union_keeps_cli_id_core_name_and_adds_monitoring_fields(self):
        core = core_row(
            "cli-id",
            "test",
            {"native_id": "native"},
            {
                "id": "native",
                "metadata": {"name": "training"},
                "status": {"state": "RUNNING"},
            },
            {},
            1000,
        )
        metric = queue_rows(pods(metrics()))[0][0]
        rows = merge_rows([core], [metric])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "cli-id")
        self.assertEqual(rows[0]["name"], "training")
        self.assertEqual(rows[0]["user"], "alice")
        self.assertEqual(rows[0]["gpus"], 1)
        self.assertEqual(rows[0]["sources"], ["core", "monitoring"])
        self.assertIsNone(rows[0]["time"])

    def test_native_state_beats_submitted_catalogue_and_creation_is_not_start(self):
        row = core_row(
            "job",
            "test",
            {"state": "SUBMITTED"},
            {
                "metadata": {"created": 900},
                "status": {
                    "state": "RUNNING",
                    "k8s": {"job": {"status": {"startTime": "1970-01-01T00:15:00Z"}}},
                },
            },
            {},
            1000,
        )
        self.assertEqual(row["state"], "R")
        self.assertIsNone(row["time"])

    def test_requested_and_native_limit_and_actual_elapsed_are_separate(self):
        row = core_row(
            "job",
            "test",
            {"started": 900, "request": {"seconds": 60}, "native_limit": 100},
            {"status": {"state": "RUNNING"}},
            {},
            1000,
        )
        self.assertEqual(row["time"], "00:01:40")
        self.assertEqual(row["time_limit"], "00:01:00")
        self.assertEqual(row["native_limit_seconds"], 100)
        self.assertEqual(timestamp("1970-01-01T01:00:00+01:00"), 0)

    def test_display_suffix_is_only_removed_at_end(self):
        self.assertEqual(owner_display("fziliottofbkeu"), "fziliotto")
        self.assertEqual(owner_display("tcarrarofbkeu"), "tcarraro")
        self.assertEqual(owner_display("fbkeualice"), "fbkeualice")
        self.assertEqual(owner_display("Alice.Smith@fbk.eu"), "alicesmith")


class QueueCommandTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.core = self.fixture.core
        self.core.profiles = lambda: PROFILES
        self.core.runs = Mock(
            return_value=[
                {
                    "id": "native",
                    "metadata": {"name": "training", "created_by": "alice@fbk.eu"},
                    "spec": {"profile": "1xa40"},
                    "status": {"state": "RUNNING"},
                }
            ]
        )
        observed, unknown = queue_rows(
            pods(metrics(), metrics(pod="unknown", run=None))
        )
        self.fixture.monitoring.stop()
        self.observation = patch(
            "slurm_atlas.jobs.queue_monitoring.observe_queue",
            return_value={"jobs": observed, "unidentified": unknown, "warnings": []},
        )
        self.observation.start()
        self.addCleanup(self.observation.stop)

    def test_filters_apply_after_union_and_residual_does_not_change(self):
        command = self.fixture.command
        self.assertEqual(len(command("squeue")["jobs"]), 2)
        for argv in (("-u", "alice"), ("-p", "reserved-a40"), ("--project", "test")):
            self.assertEqual(len(command("squeue", *argv)["jobs"]), 2)
        for argv in (
            ("-t", "R"),
            ("--state", "RUNNING"),
            ("-n", "training"),
            ("-j", "native"),
        ):
            rows = command("squeue", *argv)["jobs"]
            self.assertEqual([r["id"] for r in rows], ["native"])
        rows = command("squeue", "-t", "UNK")["jobs"]
        self.assertEqual(rows[0]["gpus"], 1)
        self.assertEqual(command("squeue", "--project", "other")["jobs"], [])
        self.assertEqual(command("squeue", "-u", "nobody")["jobs"], [])

    def test_invalid_state_rejected_before_backend_reads(self):
        with self.assertRaises(AtlasError):
            self.fixture.command("squeue", "-t", "TYPO")
        self.core.runs.assert_not_called()

    def test_terminal_core_record_is_not_revived_by_monitoring(self):
        self.core.runs.return_value[0]["status"]["state"] = "COMPLETED"
        rows = self.fixture.command("squeue")["jobs"]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["synthetic"])
        self.assertEqual(rows[0]["gpus"], 1)

    def test_listing_avoids_per_job_reconcile_and_keeps_unacknowledged_intents(self):
        self.fixture.s.catalogue.change(
            lambda s: s["jobs"].update(
                {
                    "intent": {
                        "state": "SUBMITTING",
                        "request": {"name": "new-job", "gpus": 0},
                    }
                }
            )
        )
        with patch(
            "slurm_atlas.jobs.service.Service.reconcile",
            side_effect=AssertionError("per-job reconciliation"),
        ):
            rows = self.fixture.command("squeue")["jobs"]
        intent = next(r for r in rows if r["id"] == "intent")
        self.assertEqual(intent["state"], "PD")
        self.assertEqual(self.core.runs.call_count, 1)

    def test_many_submission_intents_still_need_only_one_run_list(self):
        self.fixture.s.catalogue.change(
            lambda s: s["jobs"].update(
                {
                    f"intent-{i}": {
                        "state": "SUBMITTING",
                        "request": {"name": f"new-{i}", "gpus": 0},
                    }
                    for i in range(100)
                }
            )
        )
        with patch(
            "slurm_atlas.jobs.service.Service.reconcile",
            side_effect=AssertionError("per-job reconciliation"),
        ):
            rows = self.fixture.command("squeue")["jobs"]
        self.assertEqual(len(rows), 102)
        self.assertEqual(self.core.runs.call_count, 1)

    def test_core_jobs_remain_when_monitoring_fails_and_json_keeps_warning(self):
        out = io.StringIO()
        with (
            patch(
                "slurm_atlas.jobs.queue_monitoring.observe_queue",
                return_value={
                    "jobs": [],
                    "unidentified": [],
                    "warnings": ["Unit monitoring unavailable"],
                },
            ),
            patch("slurm_atlas.backend.core.Core", return_value=self.core),
            patch("sys.stdout", out),
        ):
            self.assertEqual(cli.main(["--json", "squeue"]), 0)
        result = json.loads(out.getvalue())
        self.assertEqual([r["id"] for r in result["jobs"]], ["native"])
        self.assertEqual(result["warnings"], ["Unit monitoring unavailable"])

    def test_compact_core_pod_summaries_supply_start_and_reason(self):
        row = core_row(
            "job",
            "test",
            {},
            {
                "status": {
                    "state": "RUNNING",
                    "k8s": {
                        "pods": [
                            {
                                "containers": [
                                    {"state": "running since 1970-01-01T00:15:00Z"}
                                ],
                                "conditions": [
                                    {
                                        "type": "PodScheduled",
                                        "status": "False",
                                        "reason": "Unschedulable",
                                    }
                                ],
                            }
                        ]
                    },
                }
            },
            {},
            1000,
        )
        self.assertEqual(row["time"], "00:01:40")
        self.assertEqual(row["nodelist_reason"], "(Unschedulable)")

    def test_table_and_json_explain_unknown_rows(self):
        for json_mode in (False, True):
            out = io.StringIO()
            with (
                patch("slurm_atlas.backend.core.Core", return_value=self.core),
                patch("sys.stdout", out),
            ):
                self.assertEqual(
                    cli.main(["squeue"] + (["--json"] if json_mode else [])), 0
                )
            if json_mode:
                data = json.loads(out.getvalue())
                self.assertIn("warnings", data)
                self.assertEqual(len(data["jobs"]), 2)
                self.assertTrue(any(r["synthetic"] for r in data["jobs"]))
            else:
                self.assertIn("GPUS", out.getvalue())
                self.assertIn("NODELIST(REASON)", out.getvalue())
                self.assertIn("UNK", out.getvalue())
                self.assertIn("N/A", out.getvalue())
                self.assertNotIn("None", out.getvalue())
