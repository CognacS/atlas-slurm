"""Session storage requires an acknowledged owner and never claims independence."""

import unittest
from unittest.mock import Mock, patch

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.storage.session import create_volume, require_volume


class SessionVolumeTests(unittest.TestCase):
    def core(self):
        core = Mock()
        core.http.execute_request.side_effect = [
            {"id": "workflow"},
            {"id": "pipeline-task"},
            {"id": "owner-run"},
        ]
        core.project.return_value.new_function.return_value.key = "keeper"
        return core

    def claim(self, mode="ReadWriteMany", project="project", owner="owner-run"):
        return {
            "status": {
                "state": "RUNNING",
                "k8s": {
                    "pvc": {
                        "workspace": {
                            "metadata": {
                                "name": "session-claim",
                                "labels": {
                                    "dhcore/run": owner,
                                    "dhcore/project": project,
                                },
                            },
                            "spec": {"volumeMode": "Filesystem", "accessModes": [mode]},
                        }
                    }
                },
            }
        }

    def test_records_owner_before_returning_claim(self):
        core = self.core()
        core.get.side_effect = [self.claim()]
        record = Mock()
        result = create_volume(core, "project", "a" * 32, 64000000, record)
        self.assertEqual(result, ("session-claim", "owner-run"))
        self.assertEqual(
            record.call_args_list[-2].kwargs, {"volume_pipeline": "owner-run"}
        )
        self.assertEqual(record.call_args_list[-1].kwargs, {"claim": "session-claim"})
        self.assertEqual(
            core.get.call_args_list[-1].args, ("/api/v1/-/project/runs/owner-run",)
        )

    def test_rejects_wrong_project_owner_and_nonshared_claims(self):
        for claim in (
            self.claim(mode="ReadWriteOnce"),
            self.claim(project="other"),
            self.claim(owner="other"),
        ):
            core = self.core()
            core.get.side_effect = [
                claim,
                {"status": {"state": "ERROR"}},
            ]
            record = Mock()
            with (
                patch("slurm_atlas.storage.session.time.sleep"),
                self.assertRaises(AtlasError),
            ):
                create_volume(core, "project", "a" * 32, 64, record)
            self.assertFalse(
                any("claim" in call.kwargs for call in record.call_args_list)
            )

    def test_owner_uses_suspend_without_a_compute_keeper_or_deadline(self):
        import base64

        core = self.core()
        core.get.side_effect = [self.claim()]
        create_volume(core, "project", "a" * 32, 64, Mock())
        request = core.http.execute_request.call_args_list[0].args[0]
        source = base64.b64decode(
            request.options["json"]["spec"]["source"]["base64"]
        ).decode()
        import json

        compiled = json.loads(
            base64.b64decode(request.options["json"]["spec"]["build"]["base64"])
        )
        self.assertEqual(
            compiled,
            {"entrypoint": "hold", "templates": [{"name": "hold", "suspend": {}}]},
        )
        self.assertEqual(core.http.execute_request.call_count, 3)
        self.assertIn('Suspend(name="hold")', source)
        self.assertNotIn("active_deadline_seconds", source)
        core.project.assert_not_called()

    def test_stops_workflow_without_local_hera_entity_loader(self):
        from slurm_atlas.storage.session import stop_volume

        core = Mock()
        core.get.return_value = {"status": {"state": "RUNNING"}}
        stop_volume(core, "project", "owner")
        core.http.execute_request.assert_called_once()
        core.stop.assert_not_called()
        core.get.return_value = {"status": {"state": "STOPPED"}}
        core.http.execute_request.reset_mock()
        stop_volume(core, "project", "owner")
        core.http.execute_request.assert_not_called()

    def test_failed_pipeline_is_not_retried(self):
        core = self.core()
        core.get.return_value = {"status": {"state": "ERROR"}}
        with self.assertRaises(AtlasError):
            create_volume(core, "project", "a" * 32, 64, Mock())
        self.assertEqual(core.http.execute_request.call_count, 3)

    def test_independent_storage_needs_no_owner_health_request(self):
        core = Mock()
        require_volume(core, "p", {"claim": "durable"})
        core.get.assert_not_called()

    def test_session_owner_must_be_running(self):
        core = Mock()
        for state in ("CREATED", "PENDING", "COMPLETED", "ERROR", "STOPPED", None):
            core.get.return_value = {"status": {"state": state}}
            with self.subTest(state=state), self.assertRaises(AtlasError):
                require_volume(core, "p", {"owner_run": "owner"})
        core.get.return_value = {"status": {"state": "RUNNING"}}
        require_volume(core, "p", {"owner_run": "owner"})
