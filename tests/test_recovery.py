"""Recovery never substitutes data behind live jobs or provisions twice on retry."""

import copy
from unittest.mock import patch
import unittest

import test_commands
from slurm_atlas.cli.app import parser
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.storage import recovery, backups


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.service = self.fixture.s
        self.workspace = self.fixture.ws
        self.host = "a" * 32
        self.job = "b" * 32

        def setup(state):
            saved = state["workspaces"][self.workspace]
            saved["storage"] = {
                "claim": "old-claim",
                "owner_run": "keeper",
                "verified": False,
            }
            saved["complete_checkpoint"] = {
                "id": "checkpoint",
                "head": saved["head"],
                "time": 100,
                "complete": True,
                "image": "cpu",
                "revision": "v1",
                "image_ref": "registry/image@sha256:abc",
                "host_image": "cpu",
                "host_ref": "registry/image@sha256:abc",
            }
            saved["active_host"] = self.host
            state["hosts"] = {
                self.host: {
                    "name": "login",
                    "owner": "alice@fbk.eu",
                    "state": "STOPPED",
                    "native_id": "old-host",
                    "workspace": self.workspace,
                    "backup_protocol": 2,
                }
            }

        self.service.catalogue.change(setup)
        self.native = {"keeper": "STOPPED", "old-host": "STOPPED", "old-job": "STOPPED"}

        def get(path, **kwargs):
            if path == "/api/auth":
                return {"username": "alice@fbk.eu"}
            return {"status": {"state": self.native[path.rsplit("/", 1)[-1]]}}

        self.get = patch.object(self.fixture.core, "get", side_effect=get)
        self.get.start()
        self.addCleanup(self.get.stop)

    def args(self, *extra):
        return parser().parse_args(
            ["host", "recover", "login", "--checkpoint", "checkpoint", *extra]
        )

    def run_recovery(self, args=None):
        def ready(*arguments):
            def acknowledge(state):
                point = state["workspaces"][self.workspace]["recovery"]
                state["hosts"][self.host].update(
                    state="READY",
                    recovery_id=point["id"],
                    recovered_checkpoint=point["checkpoint"]["id"],
                )

            self.service.catalogue.change(acknowledge)
            return {"state": "READY"}

        with patch(
            "slurm_atlas.hosts.sessions.simple_start", side_effect=ready
        ) as start:
            result = recovery.command(
                args or self.args(), self.fixture.core, self.service.config
            )
        return result, start

    def test_confirmed_terminated_jobs_keep_accounting_and_original_image_is_pinned(
        self,
    ):
        self.service.catalogue.change(
            lambda state: state["jobs"].update(
                {
                    self.job: {
                        "workspace": self.workspace,
                        "owner": "alice@fbk.eu",
                        "state": "RUNNING",
                        "native_id": "old-job",
                    }
                }
            )
        )
        result, start = self.run_recovery()
        state = self.service.catalogue.read()
        self.assertIn(self.job, state["jobs"])
        self.assertEqual(state["jobs"][self.job]["state"], "STOPPED")
        self.assertEqual(
            state["workspaces"][self.workspace]["recovery"]["state"], "COMPLETED"
        )
        self.assertFalse(result["workloads_restarted"])
        choices = start.call_args.args[2]
        self.assertEqual(choices["_recovery_server_image"], "cpu")
        self.assertEqual(choices["_recovery_server_revision"], "v1")

    def test_live_volume_owner_blocks_replacement_even_with_stop_jobs(self):
        self.native["keeper"] = "RUNNING"
        before = self.service.catalogue.read()
        with (
            patch("slurm_atlas.hosts.sessions.simple_start") as start,
            self.assertRaisesRegex(AtlasError, "owner is still running"),
        ):
            recovery.command(
                self.args("--stop-jobs"), self.fixture.core, self.service.config
            )
        start.assert_not_called()
        self.assertEqual(before, self.service.catalogue.read())

    def test_live_job_requires_explicit_stop_and_confirmed_termination(self):
        self.native["old-job"] = "RUNNING"
        self.service.catalogue.change(
            lambda state: state["jobs"].update(
                {
                    self.job: {
                        "workspace": self.workspace,
                        "owner": "alice@fbk.eu",
                        "state": "RUNNING",
                        "native_id": "old-job",
                    }
                }
            )
        )
        with (
            patch("slurm_atlas.hosts.sessions.simple_start") as start,
            self.assertRaisesRegex(AtlasError, "still uses"),
        ):
            recovery.command(self.args(), self.fixture.core, self.service.config)
        start.assert_not_called()
        self.assertNotIn(
            "recovery", self.service.catalogue.read()["workspaces"][self.workspace]
        )

    def test_unknown_native_state_is_not_proof_of_termination(self):
        self.native["keeper"] = "UNKNOWN"
        with self.assertRaisesRegex(AtlasError, "owner is still running"):
            self.run_recovery()

    def test_another_users_job_is_never_cancelled(self):
        self.service.catalogue.change(
            lambda state: state["jobs"].update(
                {
                    self.job: {
                        "workspace": self.workspace,
                        "owner": "bob",
                        "state": "RUNNING",
                        "native_id": "old-job",
                    }
                }
            )
        )
        with (
            patch("slurm_atlas.jobs.service.Service.cancel") as cancel,
            self.assertRaisesRegex(AtlasError, "Another user's"),
        ):
            self.run_recovery(self.args("--stop-jobs"))
        cancel.assert_not_called()

    def test_lost_start_acknowledgement_retains_operation_and_retry_reuses_it(self):
        with patch(
            "slurm_atlas.hosts.sessions.simple_start",
            side_effect=AtlasError("connection lost"),
        ):
            with self.assertRaisesRegex(AtlasError, "connection lost"):
                recovery.command(self.args(), self.fixture.core, self.service.config)
        pending = self.service.catalogue.read()["workspaces"][self.workspace][
            "recovery"
        ]
        self.assertEqual(pending["state"], "RESTORING")
        result, start = self.run_recovery()
        completed = self.service.catalogue.read()["workspaces"][self.workspace][
            "recovery"
        ]
        self.assertEqual(pending["id"], completed["id"])
        self.assertEqual(completed["state"], "COMPLETED")
        start.assert_called_once()
        self.assertEqual(result["recovered_checkpoint"], "checkpoint")

    def pending_recovery(self):
        with patch(
            "slurm_atlas.hosts.sessions.simple_start",
            side_effect=AtlasError("connection lost"),
        ):
            with self.assertRaises(AtlasError):
                recovery.command(
                    self.args("--session-volume", "3G"),
                    self.fixture.core,
                    self.service.config,
                )

    def test_retry_reuses_acknowledged_new_volume_instead_of_provisioning_again(self):
        self.pending_recovery()
        self.service.catalogue.change(
            lambda state: state["workspaces"][self.workspace]["storage"].update(
                claim="replacement", owner_run="new-keeper"
            )
        )
        self.native["new-keeper"] = "RUNNING"
        _, start = self.run_recovery()
        self.assertIsNone(start.call_args.args[0].session_volume)

    def test_retry_preserves_original_requested_volume_size(self):
        self.pending_recovery()
        _, start = self.run_recovery()
        self.assertEqual(start.call_args.args[0].session_volume, 3 * 1024**3)

    def test_explicit_alternative_repairs_failed_image_after_host_is_stopped(self):
        self.pending_recovery()
        self.service.catalogue.change(
            lambda state: state["images"]["cpu"]["revisions"].update(
                v2={"image": "registry/alternative@sha256:def"}
            )
        )
        _, start = self.run_recovery(self.args("--image-revision", "v2"))
        self.assertEqual(start.call_args.args[2]["revision"], "v2")
        saved = self.service.catalogue.read()["workspaces"][self.workspace]
        self.assertEqual(
            saved["recovery"]["target_image_ref"], "registry/alternative@sha256:def"
        )
        self.assertEqual(saved["recovery"]["checkpoint"]["revision"], "v1")

    def test_alternative_does_not_replace_a_running_recovery_host(self):
        self.pending_recovery()
        self.service.catalogue.change(
            lambda state: state["images"]["cpu"]["revisions"].update(
                v2={"image": "registry/alternative@sha256:def"}
            )
        )
        self.native["old-host"] = "RUNNING"
        with self.assertRaisesRegex(AtlasError, "Stop the current recovery host"):
            self.run_recovery(self.args("--image-revision", "v2"))

    def test_missing_original_image_does_not_create_replacement(self):
        self.service.catalogue.change(
            lambda state: state["workspaces"][self.workspace][
                "complete_checkpoint"
            ].update(image_ref="missing")
        )
        before = self.service.catalogue.read()
        with (
            patch("slurm_atlas.hosts.sessions.simple_start") as start,
            self.assertRaisesRegex(
                AtlasError, "original checkpoint image is unavailable"
            ),
        ):
            recovery.command(self.args(), self.fixture.core, self.service.config)
        start.assert_not_called()
        self.assertEqual(before, self.service.catalogue.read())

    def test_noninteractive_recovery_requires_checkpoint_and_partial_is_opt_in(self):
        saved = copy.deepcopy(
            self.service.catalogue.read()["workspaces"][self.workspace]
        )
        saved["partial_backup"] = {
            **saved["complete_checkpoint"],
            "id": "partial",
            "complete": False,
        }
        with (
            patch("sys.stdin.isatty", return_value=False),
            self.assertRaisesRegex(AtlasError, "explicit --checkpoint"),
        ):
            recovery.choose(saved, None)
        with self.assertRaises(AtlasError):
            recovery.choose(saved, "partial")
        self.assertFalse(recovery.choose(saved, "partial", True)["complete"])

    def test_manual_backup_does_not_accept_old_complete_receipt(self):
        self.service.catalogue.change(
            lambda state: (
                state["hosts"][self.host].update(state="READY"),
                state["workspaces"][self.workspace].update(
                    backup={"complete_request": "previous"}
                ),
            )
        )
        with (
            patch("slurm_atlas.storage.backups.identity", return_value="new"),
            patch("slurm_atlas.storage.backups.time.monotonic", side_effect=[0, 1, 3]),
            patch("slurm_atlas.storage.backups.time.sleep"),
        ):
            with self.assertRaisesRegex(AtlasError, "not completed"):
                backups.request_save(self.service, self.workspace, timeout=2)

    def test_manual_backup_reports_partial_without_waiting_for_timeout(self):
        self.service.catalogue.change(
            lambda state: (
                state["hosts"][self.host].update(state="READY"),
                state["workspaces"][self.workspace].update(
                    backup={"attempt_request": "new", "state": "PARTIAL"}
                ),
            )
        )
        with (
            patch("slurm_atlas.storage.backups.identity", return_value="new"),
            self.assertRaisesRegex(AtlasError, "partial"),
        ):
            backups.request_save(self.service, self.workspace, timeout=2)
