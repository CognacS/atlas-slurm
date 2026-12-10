"""Infrastructure stays visible in status and protected from workload cancellation."""

import copy
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_commands
import slurm_atlas.cli.app as cli
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.hosts.infrastructure import records
from slurm_atlas.hosts.status import status_info


def native(key, name="cyber-hawk"):
    return {
        "id": key,
        "metadata": {"name": name, "created_by": "alice@fbk.eu"},
        "status": {"state": "RUNNING"},
        "spec": {},
    }


class InfrastructureTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.service = self.fixture.s
        self.core = self.fixture.core
        self.host = {
            "name": "login",
            "native_id": "host-native",
            "owner_run": "keeper",
            "workspace": self.fixture.ws,
            "owner": "alice@fbk.eu",
            "state": "READY",
        }

        def setup(state):
            state["hosts"] = {"host-key": copy.deepcopy(self.host)}
            state["workspaces"][self.fixture.ws]["storage"] = {
                "kind": "shared",
                "owner_run": "keeper",
                "claim": "claim",
            }

        self.service.catalogue.change(setup)
        self.core.runs = Mock(
            return_value=[native("host-native"), native("keeper"), native("ordinary")]
        )
        self.core.stop = Mock()

    def test_queue_hides_only_recorded_infrastructure_not_similar_cpu_names(self):
        rows = self.fixture.command("squeue")["jobs"]
        self.assertEqual([row["id"] for row in rows], ["ordinary"])
        self.assertEqual(rows[0]["name"], "cyber-hawk")
        self.assertEqual(
            self.fixture.command("squeue", "-j", "host-native")["jobs"], []
        )

    def test_monitoring_union_cannot_reintroduce_hidden_host(self):
        observed = {
            "jobs": [
                {
                    "id": "host-native",
                    "native_id": "host-native",
                    "state": "R",
                    "sources": ["monitoring"],
                    "gpus": 0,
                }
            ],
            "unidentified": [],
            "warnings": [],
        }
        with patch(
            "slurm_atlas.jobs.queue_monitoring.observe_queue", return_value=observed
        ):
            self.assertEqual(
                [r["id"] for r in self.fixture.command("squeue")["jobs"]], ["ordinary"]
            )

    def test_interactive_allocations_remain_workloads(self):
        self.service.catalogue.change(
            lambda s: s["jobs"].update(
                {
                    "allocation": {
                        "native_id": "ordinary",
                        "state": "RUNNING",
                        "interactive": {"jump_host": "host-key"},
                    }
                }
            )
        )
        self.assertEqual(
            [r["id"] for r in self.fixture.command("squeue")["jobs"]], ["allocation"]
        )

    def test_scancel_rejects_host_and_keeper_even_force_and_quiet(self):
        before = self.service.catalogue.read()
        for key in ("host-key", "host-native", "keeper"):
            with self.subTest(key=key):
                result = self.fixture.command("scancel", key, "--force", "--quiet")
                self.assertFalse(result["jobs"][0]["ok"])
                self.assertIn("host", result["jobs"][0]["error"])
        self.core.stop.assert_not_called()
        self.assertEqual(self.service.catalogue.read(), before)

    def test_infrastructure_rejection_does_not_download_job_history(self):
        with (
            patch("slurm_atlas.jobs.cancellation.Service", return_value=self.service),
            patch.object(
                self.service,
                "jobs",
                side_effect=AssertionError("History should not be loaded"),
            ),
        ):
            result = self.fixture.command("scancel", "host-native", "keeper")
        self.assertTrue(
            all(
                not row["ok"] and "cannot be cancelled" in row["error"]
                for row in result["jobs"]
            )
        )
        self.core.stop.assert_not_called()

    def test_direct_service_cancel_also_rejects_infrastructure(self):
        for key in ("host-key", "host-native", "keeper"):
            with self.assertRaisesRegex(AtlasError, "cannot be cancelled"):
                self.service.cancel(key, force=True)
        self.core.stop.assert_not_called()

    def test_ordinary_native_cpu_job_still_cancels(self):
        self.assertTrue(self.fixture.command("scancel", "ordinary")["jobs"][0]["ok"])
        self.core.stop.assert_called_once_with("test", "ordinary")

    def test_failed_inventory_read_never_falls_back_to_native_stop(self):
        with (
            patch("slurm_atlas.jobs.cancellation.Service", return_value=self.service),
            patch.object(
                self.service.catalogue, "read", side_effect=AtlasError("Unavailable")
            ),
        ):
            result = self.fixture.command("scancel", "host-native", "--force")
        self.assertFalse(result["jobs"][0]["ok"])
        self.assertIn("Cannot verify", result["jobs"][0]["error"])
        self.core.stop.assert_not_called()

    def test_keeper_remains_protected_after_host_records_are_removed(self):
        snapshot = self.service.catalogue.read()
        snapshot["hosts"] = {}
        self.assertEqual(records(snapshot)["keeper"]["kind"], "volume")

    def status(self, keeper="RUNNING", host="RUNNING"):
        def raw(core, project, native):
            return keeper if native == "keeper" else host

        with (
            patch(
                "slurm_atlas.hosts.status.lookup",
                return_value=(self.service, "host-key", self.host),
            ),
            patch("slurm_atlas.hosts.status.native_state", side_effect=raw),
            patch("subprocess.run", side_effect=AssertionError("No SSH probe")),
            patch(
                "socket.create_connection", side_effect=AssertionError("No mount probe")
            ),
        ):
            result = status_info(
                SimpleNamespace(name=None), self.core, {"project": "test"}
            )
        return result

    def test_status_reports_native_states_without_probes_or_mutation(self):
        before = self.service.catalogue.read()
        result = self.status()
        self.assertEqual(
            [row["status"] for row in result["components"]], ["Running", "Running"]
        )
        self.assertEqual(result["workspace"], "cpu/main")
        self.assertEqual(self.service.catalogue.read(), before)
        self.assertEqual(self.core.submissions, [])
        self.core.stop.assert_not_called()

    def test_status_reports_stopped_native_services(self):
        result = self.status(keeper="STOPPED", host="STOPPED")
        self.assertEqual(
            [row["status"] for row in result["components"]], ["Stopped", "Stopped"]
        )

    def test_status_reports_pending_host(self):
        result = self.status(host="PENDING")
        self.assertEqual(result["components"][0]["status"], "Pending")

    def test_unknown_host_state_does_not_hide_running_keeper(self):
        result = self.status(host=None)
        self.assertEqual(
            [row["status"] for row in result["components"]], ["Unknown", "Running"]
        )

    def test_status_has_human_table_and_explicit_json(self):
        result = self.status()
        with (
            patch("slurm_atlas.backend.core.Core"),
            patch("slurm_atlas.cli.app.dispatch", return_value=result),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            self.assertEqual(cli.main(["status"]), 0)
        self.assertIn("COMPONENT", output.getvalue())
        self.assertNotIn('"components"', output.getvalue())
        with (
            patch("slurm_atlas.backend.core.Core"),
            patch("slurm_atlas.cli.app.dispatch", return_value=result),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            self.assertEqual(cli.main(["status", "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue()), result)
        with patch("slurm_atlas.common.config.remote_interface", return_value=True):
            self.assertIn("status", cli.parser().atlas_commands)
