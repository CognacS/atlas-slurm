"""Remote sessions fail closed on storage, identity and transport prerequisites."""

import base64
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import test_commands
import slurm_atlas.cli.app as cli
import slurm_atlas.common.config as config
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.hosts.runtime import ssh_configuration, ssh_environment, private_text
from slurm_atlas.hosts.sessions import connection_files, host_command
from slurm_atlas.storage.shared import (
    storage_config,
    verify_claim,
    prepare,
    execution_directory,
)
from slurm_atlas.jobs.script import Request, destinations
from slurm_atlas.jobs.runner import run
from slurm_atlas.storage.catalogue import Catalogue
from test_core import MemoryObjects

KEY = "a" * 32
PUBLIC = (
    "ssh-ed25519 "
    + base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0 " + b"x" * 32).decode()
)


def claim(modes=None, owners=None, phase="Bound"):
    return {
        "status": {
            "k8s": {
                "sharedPvs": [
                    {
                        "metadata": {"name": "workspace", "ownerReferences": owners},
                        "spec": {"accessModes": modes or ["ReadWriteMany"]},
                        "status": {"phase": phase},
                    }
                ]
            }
        }
    }


class SharedStorageTests(unittest.TestCase):
    def test_requires_existing_bound_independent_rwx_claim(self):
        self.assertTrue(verify_claim(claim(), "workspace"))
        for raw in (
            {},
            claim(["ReadWriteOnce"]),
            claim(owners=[{"kind": "Workflow"}]),
            claim(phase="Pending"),
        ):
            with self.subTest(raw=raw), self.assertRaises(AtlasError):
                verify_claim(raw, "workspace")

    def test_deployed_shared_claim_map_is_supported(self):
        raw = claim()
        record = raw["status"]["k8s"]["sharedPvs"][0]
        raw["status"]["k8s"]["sharedPvs"] = {"workspace": record}
        self.assertTrue(verify_claim(raw, "workspace"))

    def test_deployed_shared_claim_wrapper_is_supported(self):
        raw = claim()
        raw["status"]["k8s"]["sharedPvs"] = {
            "sharedPvs": raw["status"]["k8s"]["sharedPvs"]
        }
        self.assertTrue(verify_claim(raw, "workspace"))

    def test_raw_block_claim_is_not_a_shared_filesystem(self):
        raw = claim()
        raw["status"]["k8s"]["sharedPvs"][0]["spec"]["volumeMode"] = "Block"
        with self.assertRaises(AtlasError):
            verify_claim(raw, "workspace")

    def test_storage_names_and_identity_are_validated(self):
        self.assertEqual(
            storage_config("workspace", KEY)["root"], "/workspace/workspaces/" + KEY
        )
        for name in ("", "../claim", "Claim", "claim\nother"):
            with self.assertRaises(AtlasError):
                storage_config(name, KEY)

    def test_ephemeral_substitute_is_never_created(self):
        with tempfile.TemporaryDirectory() as temporary:
            storage = {
                "kind": "shared",
                "claim": "workspace",
                "mount": temporary,
                "root": temporary + "/data",
            }
            with (
                patch("pathlib.Path.is_mount", return_value=False),
                self.assertRaises(AtlasError),
            ):
                prepare(storage, KEY, initialize=True)
            self.assertFalse(Path(storage["root"]).exists())

    def test_marker_and_existing_mount_required_for_compute_job(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch("pathlib.Path.is_mount", return_value=True),
        ):
            storage = {
                "kind": "shared",
                "claim": "workspace",
                "mount": temporary,
                "root": temporary + "/data",
            }
            with self.assertRaises(AtlasError):
                prepare(storage, KEY)
            prepare(storage, KEY, initialize=True)
            self.assertEqual(prepare(storage, KEY), Path(storage["root"]))
            with self.assertRaises(AtlasError):
                prepare(storage, "b" * 32)

    def test_cwd_must_stay_inside_shared_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            Path(temporary, "sub").mkdir()
            self.assertEqual(execution_directory(temporary, "sub"), temporary + "/sub")
            with self.assertRaises(AtlasError):
                execution_directory(temporary, "..")

    def test_relative_output_is_anchored_once_to_execution_directory(self):
        result = destinations({}, "job", "/workspace/workspaces/id", True, "experiment")
        self.assertEqual(
            result,
            {
                "stdout": "experiment/slurm-job.out",
                "stderr": "experiment/slurm-job.out",
            },
        )

    def test_two_runs_use_same_files_without_artifact_restore_or_capture(self):
        objects = MemoryObjects()
        catalogue = Catalogue(objects)
        catalogue.change(
            lambda state: state["images"].update({"image": {"current": "v1"}})
        )
        workspace = catalogue.workspace("main", "image", True)
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch("pathlib.Path.is_mount", return_value=True),
        ):
            root = Path(temporary) / "data"
            root.mkdir()
            (root / "sub").mkdir()
            storage = {
                "kind": "shared",
                "claim": "workspace",
                "mount": temporary,
                "root": str(root),
                "verified": True,
            }
            prepare(storage, workspace, initialize=True)
            (root / "sub/input").write_text("host edit")
            for key, program in (
                (
                    "one",
                    "from pathlib import Path; Path('checkpoint').write_text(Path('input').read_text())",
                ),
                (
                    "two",
                    "from pathlib import Path; assert Path('checkpoint').read_text()=='new host edit'",
                ),
            ):
                catalogue.change(
                    lambda state: state["jobs"].update(
                        {
                            key: {
                                "id": key,
                                "workspace": workspace,
                                "signals": [],
                                "storage": storage,
                            }
                        }
                    )
                )
                with (
                    patch("slurm_atlas.jobs.runner.object_store", return_value=objects),
                    patch(
                        "slurm_atlas.jobs.runner.restore",
                        side_effect=AssertionError("must not restore"),
                    ),
                    patch(
                        "slurm_atlas.jobs.runner.capture",
                        side_effect=AssertionError("must not capture"),
                    ),
                    patch("slurm_atlas.jobs.runner.emit"),
                ):
                    code = run(
                        {
                            "id": key,
                            "workspace": workspace,
                            "root": str(root),
                            "cwd": str(root / "sub"),
                            "storage": storage,
                            "project": "test",
                            "request": Request().to_dict(),
                            "argv": [os.sys.executable, "-c", program],
                        }
                    )
                self.assertEqual(code, 0)
                result = json.loads(objects.get("jobs/" + key + ".json")[0])
                self.assertEqual(result["persistence"], "SHARED")
                self.assertIsNone(catalogue.read()["workspaces"][workspace]["head"])
                (root / "sub/checkpoint").write_text("new host edit")


class RemoteSessionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.core, self.service = self.fixture.core, self.fixture.s
        image = self.service.catalogue.read()["images"]["cpu"]
        self.service.catalogue.change(
            lambda state: state["images"].update({"login": copy.deepcopy(image)})
        )
        self.local = Path(self.fixture.temp.name) / "ssh-state"
        self.local.mkdir()
        p = patch(
            "slurm_atlas.hosts.sessions.private_directory", return_value=self.local
        )
        p.start()
        self.addCleanup(p.stop)
        p = patch(
            "slurm_atlas.hosts.sessions.create_identity",
            return_value=(str(self.local / "identity"), PUBLIC),
        )
        p.start()
        self.addCleanup(p.stop)
        self.function = Mock()
        self.function.run.return_value = Mock(id="native-host")
        self.project = Mock()
        self.project.new_function.return_value = self.function
        p = patch.object(self.core, "project", return_value=self.project)
        p.start()
        self.addCleanup(p.stop)

    def args(self, *values):
        return cli.parser().parse_args(["host", *values])

    def call(self, *values):
        return host_command(self.args(*values), self.core, config.read())

    def start(self):
        return self.call(
            "start", "login", "--claim", "workspace", "--server-image", "login"
        )

    def test_missing_claim_does_not_change_catalogue_or_create_key(self):
        before = self.service.catalogue.read()
        with self.assertRaises(AtlasError):
            self.call("start", "login", "--server-image", "login")
        self.assertEqual(self.service.catalogue.read(), before)
        self.project.new_function.assert_not_called()

    def test_session_volume_is_recorded_before_host_submission(self):
        requested_sizes = []

        def provision(core, project, key, size, record):
            requested_sizes.append(size)
            record(volume_pipeline="owner")
            return "generated-rwx", "owner"

        with patch("slurm_atlas.storage.session.create_volume", side_effect=provision):
            receipt = self.call(
                "start", "login", "--session-volume", "250G", "--server-image", "login"
            )
        self.assertEqual(requested_sizes, [250 * 1024**3])
        state = self.service.catalogue.read()
        storage = state["workspaces"][self.fixture.ws]["storage"]
        self.assertEqual(storage["claim"], "generated-rwx")
        self.assertEqual(storage["owner_run"], "owner")
        self.assertFalse(storage["verified"])
        self.assertEqual(state["hosts"][receipt["id"]]["volume_pipeline"], "owner")
        self.assertEqual(
            self.function.run.call_args.kwargs["volumes"][0]["name"], "generated-rwx"
        )

    def test_claim_and_session_volume_are_exclusive(self):
        with self.assertRaises(AtlasError):
            self.call(
                "start",
                "login",
                "--claim",
                "workspace",
                "--session-volume",
                "64M",
                "--server-image",
                "login",
            )
        self.project.new_function.assert_not_called()

    def test_desktop_ssh_configuration_uses_reusable_proxycommand(self):
        receipt = self.start()
        self.service.catalogue.change(
            lambda s: s["hosts"][receipt["id"]].update(state="READY", host_key=PUBLIC)
        )
        result = self.call("ssh-config", receipt["id"])
        text = Path(result["ssh_config"]).read_text()
        self.assertEqual(Path(result["ssh_config"]).name, "ssh_config_vscode")
        self.assertIn("ProxyCommand", text)
        self.assertIn("slurm_atlas.ssh.transport", text)
        self.assertIn("StrictHostKeyChecking yes", text)
        self.assertNotIn("Bearer", text)
        self.assertEqual(
            result["workspace"], "/workspace/workspaces/" + self.fixture.ws
        )

    def test_volume_release_requires_final_backup_after_started_host(self):
        receipt = self.start()
        self.service.catalogue.change(
            lambda s: s["hosts"][receipt["id"]].update(
                state="STOPPED", owner_run="owner", started=1, native_deleted=True
            )
        )
        with patch("slurm_atlas.storage.session.stop_volume") as stop:
            with self.assertRaises(AtlasError):
                self.call("release-volume", receipt["id"])
            stop.assert_not_called()
            self.service.catalogue.change(
                lambda s: s["hosts"][receipt["id"]].update(backup_complete=True)
            )

            def admission_is_closed(*unused):
                state = self.service.catalogue.read()
                self.assertFalse(
                    state["workspaces"][self.fixture.ws]["storage"]["verified"]
                )
                with self.assertRaises(AtlasError):
                    self.service.submit(Request(), argv=["true"])

            stop.side_effect = admission_is_closed
            self.call("release-volume", receipt["id"])
            stop.assert_called_once_with(self.core, "test", "owner")
        state = self.service.catalogue.read()
        self.assertTrue(state["hosts"][receipt["id"]]["volume_released"])
        self.assertFalse(state["workspaces"][self.fixture.ws]["storage"]["verified"])

    def test_released_volume_cannot_be_reused_during_owner_shutdown(self):
        receipt = self.start()

        def released(s):
            s["hosts"][receipt["id"]].update(
                state="STOPPED", owner_run="owner", volume_released=True
            )
            s["workspaces"][self.fixture.ws]["storage"]["owner_run"] = "owner"

        self.service.catalogue.change(released)
        with self.assertRaisesRegex(AtlasError, "being released"):
            self.call("start", "replacement", "--server-image", "login")

    def test_initialized_host_cannot_release_before_final_backup_even_if_ssh_never_started(
        self,
    ):
        receipt = self.start()
        self.service.catalogue.change(
            lambda s: s["hosts"][receipt["id"]].update(
                state="STOPPED",
                owner_run="owner",
                storage_initialized=True,
                native_deleted=True,
            )
        )
        with (
            patch("slurm_atlas.storage.session.stop_volume") as stop,
            self.assertRaises(AtlasError),
        ):
            self.call("release-volume", receipt["id"])
        stop.assert_not_called()

    def test_old_host_cannot_release_replacement_hosts_volume(self):
        receipt = self.start()

        def replace(s):
            s["hosts"][receipt["id"]].update(
                state="STOPPED", owner_run="owner", native_deleted=True
            )
            s["workspaces"][self.fixture.ws]["active_host"] = "replacement"

        self.service.catalogue.change(replace)
        with (
            patch("slurm_atlas.storage.session.stop_volume") as stop,
            self.assertRaises(AtlasError),
        ):
            self.call("release-volume", receipt["id"])
        stop.assert_not_called()

    def test_host_uses_reserved_cpu_and_existing_shared_claim(self):
        receipt = self.start()
        self.assertEqual(receipt["state"], "STARTING")
        args = self.function.run.call_args.kwargs
        self.assertEqual(args["profile"], "cpu")
        self.assertEqual(args["service_ports"], [{"port": 8081, "target_port": 8081}])
        self.assertEqual(
            args["volumes"],
            [
                {
                    "volume_type": "shared_volume",
                    "name": "workspace",
                    "mount_path": "/workspace",
                }
            ],
        )
        self.assertNotIn("secrets", args)
        self.assertNotIn("private_key", json.dumps(self.service.catalogue.read()))

    def test_compute_submission_waits_for_storage_verification(self):
        self.start()
        with self.assertRaises(AtlasError):
            self.service.submit(Request(), argv=["true"])
        self.assertFalse(self.core.submissions)

    def test_host_submission_uses_same_claim_and_current_directory(self):
        from types import SimpleNamespace

        receipt = self.start()
        root = self.local / "workspace"
        (root / "experiments").mkdir(parents=True)
        self.service.catalogue.change(
            lambda state: state["workspaces"][self.fixture.ws]["storage"].update(
                verified=True, root=str(root)
            )
        )
        self.service.config["remote_host"] = receipt["id"]
        old = Path.cwd()
        try:
            os.chdir(root / "experiments")
            # Model a host shell with no activated workload environment; the
            # test runner's laptop venv is unrelated to the shared test volume.
            with (
                patch.dict(os.environ, VIRTUAL_ENV="", CONDA_PREFIX=""),
                patch.object(
                    self.core,
                    "submit",
                    return_value=(
                        SimpleNamespace(id="compute-run"),
                        "compute-function",
                    ),
                ) as submit,
            ):
                key = self.service.submit(Request(), script="#!/bin/bash\npwd\n")
            self.assertEqual(submit.call_args.kwargs["shared_claim"], "workspace")
            self.assertEqual(submit.call_args.args[7], str(root))
            record = self.service.catalogue.read()["jobs"][key]
            self.assertEqual(record["cwd"], str((root / "experiments").resolve()))
            self.assertEqual(
                record["output_paths"]["stdout"], "experiments/slurm-" + key + ".out"
            )
        finally:
            os.chdir(old)

    def test_existing_artifact_head_is_preserved_for_shared_initial_restore(self):
        self.fixture.command("file", "mkdir", "data")
        head = self.service.catalogue.read()["workspaces"][self.fixture.ws]["head"]
        self.start()
        saved = self.service.catalogue.read()["workspaces"][self.fixture.ws]
        self.assertEqual(saved["head"], head)
        self.assertIn("data", self.service.catalogue.manifest(head)["files"])
        self.assertFalse(saved["storage"]["verified"])

    def test_duplicate_host_intent_prevents_duplicate_native_service(self):
        self.start()
        with self.assertRaises(AtlasError):
            self.start()
        self.assertEqual(self.function.run.call_count, 1)

    def test_uncertain_acknowledgement_is_retained_and_not_resubmitted(self):
        self.function.run.side_effect = OSError("connection lost")
        with self.assertRaises(AtlasError):
            self.start()
        records = self.service.catalogue.read()["hosts"]
        self.assertEqual(next(iter(records.values()))["state"], "SUBMISSION_AMBIGUOUS")
        with self.assertRaises(AtlasError):
            self.start()
        self.assertEqual(self.function.run.call_count, 1)

    def test_status_recovers_unique_lost_ack_without_duplicate_submission(self):
        self.function.run.side_effect = OSError("lost reply")
        with self.assertRaises(AtlasError):
            self.start()
        record = next(iter(self.service.catalogue.read()["hosts"].values()))
        native = {
            "id": "recovered",
            "spec": {
                "function": "container://test/" + record["function_name"] + ":latest"
            },
        }
        with (
            patch.object(self.core, "runs", return_value=[native]),
            patch.object(
                self.core,
                "get",
                side_effect=lambda path: {"username": "alice@fbk.eu"}
                if path == "/api/auth"
                else {"status": {"state": "RUNNING"}},
            ),
        ):
            result = self.call("status", "login")
        self.assertEqual(result["native_id"], "recovered")
        self.assertEqual(self.function.run.call_count, 1)

    def test_queued_stop_acknowledges_deletion_and_can_be_inspected(self):
        self.start()
        with (
            patch.object(
                self.core,
                "get",
                side_effect=lambda path: {"username": "alice@fbk.eu"}
                if path == "/api/auth"
                else {"status": {"state": "PENDING"}},
            ),
            patch.object(
                self.core, "stop", return_value={"deleted": True}, create=True
            ),
        ):
            self.call("stop", "login")
        # A confirmed deletion must not be followed by a GET of the absent run.
        result = self.call("status", "login")
        self.assertEqual(result["state"], "STOPPED")

    def test_native_terminal_status_releases_dead_host_writer(self):
        receipt = self.start()
        self.service.catalogue.begin(self.fixture.ws, "host-" + receipt["id"])
        with patch.object(
            self.core,
            "get",
            side_effect=lambda path: {"username": "alice@fbk.eu"}
            if path == "/api/auth"
            else {"status": {"state": "STOPPED"}},
        ):
            result = self.call("status", "login")
        self.assertEqual(result["state"], "STOPPED")
        self.assertNotIn(
            "host-" + receipt["id"], self.service.catalogue.read()["writers"]
        )

    def test_reusing_name_selects_latest_session_and_preserves_old_id(self):
        first = self.start()
        self.service.catalogue.change(
            lambda state: state["hosts"][first["id"]].update(
                state="STOPPED", native_deleted=True
            )
        )
        second = self.start()
        with patch.object(
            self.core,
            "get",
            side_effect=lambda path: {"username": "alice@fbk.eu"}
            if path == "/api/auth"
            else {"status": {"state": "RUNNING"}},
        ):
            self.assertEqual(self.call("status", "login")["id"], second["id"])
        self.assertEqual(self.call("status", first["id"])["id"], first["id"])

    def test_replacement_shared_host_can_start_while_compute_job_keeps_running(self):
        first = self.start()

        def running(state):
            state["hosts"][first["id"]].update(state="STOPPED", native_deleted=True)
            state["jobs"]["independent"] = {
                "workspace": self.fixture.ws,
                "state": "RUNNING",
            }

        self.service.catalogue.change(running)
        second = self.start()
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(
            self.service.catalogue.read()["jobs"]["independent"]["state"], "RUNNING"
        )

    def test_connect_automatically_uses_proxy_without_exposing_credentials_in_argv(
        self,
    ):
        receipt = self.start()
        self.service.catalogue.change(
            lambda state: state["hosts"][receipt["id"]].update(
                state="READY", host_key=PUBLIC
            )
        )
        with (
            patch("slurm_atlas.ssh.transport.proxy_tunnel") as tunnel,
            patch("slurm_atlas.hosts.control.ensure_current") as refresh,
            patch(
                "slurm_atlas.hosts.sessions.connection_files",
                return_value=(["ssh", "-F", "private"], "alias"),
            ) as files,
            patch(
                "slurm_atlas.hosts.sessions.subprocess.call", return_value=0
            ) as execute,
        ):
            tunnel.return_value.__enter__.return_value = 45678
            self.assertEqual(self.call("connect", "login"), 0)
        tunnel.assert_called_once_with(self.core, "test", receipt["native_id"])
        self.assertEqual(refresh.call_args.args[2], receipt["id"])
        self.assertEqual(files.call_args.args[4:6], ("127.0.0.1", 45678))
        self.assertEqual(execute.call_args.args[0], ["ssh", "-F", "private", "alias"])

    def test_print_only_proxy_command_can_be_reused_after_context_exits(self):
        receipt = self.start()
        self.service.catalogue.change(
            lambda state: state["hosts"][receipt["id"]].update(
                state="READY", host_key=PUBLIC
            )
        )
        with patch("slurm_atlas.ssh.transport.proxy_tunnel") as tunnel:
            result = self.call("connect", "login", "--print-only")
        tunnel.assert_not_called()
        self.assertIn("slurm_atlas --project test host connect", result["command"])
        self.assertNotIn("127.0.0.1", result["command"])

    def test_normal_stop_drains_without_deleting_host_or_volume_early(self):
        receipt = self.start()
        with (
            patch.object(
                self.core,
                "get",
                side_effect=lambda path: {"username": "alice@fbk.eu"}
                if path == "/api/auth"
                else {"status": {"state": "RUNNING"}},
            ),
            patch.object(self.core, "stop", create=True) as stop,
        ):
            result = self.call("stop", "login")
        stop.assert_not_called()
        saved = self.service.catalogue.read()
        self.assertEqual(saved["hosts"][receipt["id"]]["state"], "DRAINING")
        self.assertEqual(
            saved["workspaces"][self.fixture.ws]["storage"]["claim"], "workspace"
        )
        self.assertIn("Draining", result["status"])

    def test_force_stop_keeps_volume_and_independent_compute_jobs(self):
        self.start()
        self.service.catalogue.change(
            lambda state: state["jobs"].update(
                {"compute": {"workspace": self.fixture.ws, "state": "RUNNING"}}
            )
        )
        with (
            patch.object(
                self.core,
                "get",
                side_effect=lambda path: {"username": "alice@fbk.eu"}
                if path == "/api/auth"
                else {"status": {"state": "RUNNING"}},
            ),
            patch.object(
                self.core, "stop", return_value={"deleted": False}, create=True
            ) as stop,
        ):
            self.call("stop", "login", "--force")
        stop.assert_called_once()
        saved = self.service.catalogue.read()
        self.assertEqual(saved["jobs"]["compute"]["state"], "RUNNING")
        self.assertEqual(
            saved["workspaces"][self.fixture.ws]["storage"]["claim"], "workspace"
        )

    def test_host_can_use_project_default_claim_without_local_choices(self):
        self.service.catalogue.change(
            lambda state: state.update(storage={"claim": "project-volume"})
        )
        before = config.read()
        self.call("start", "login", "--server-image", "login")
        self.assertEqual(
            self.function.run.call_args.kwargs["volumes"][0]["name"], "project-volume"
        )
        self.assertEqual(config.read(), before)

    def test_native_error_does_not_claim_failed_service_is_gone(self):
        receipt = self.start()
        self.service.catalogue.begin(self.fixture.ws, "host-" + receipt["id"])
        with patch.object(
            self.core,
            "get",
            side_effect=lambda path: {"username": "alice@fbk.eu"}
            if path == "/api/auth"
            else {"status": {"state": "ERROR"}},
        ):
            result = self.call("status", "login")
        self.assertEqual(result["state"], "ERROR")
        self.assertIn("host-" + receipt["id"], self.service.catalogue.read()["writers"])

    def test_stop_failed_service_removes_native_run_but_retains_shared_claim(self):
        receipt = self.start()
        backend = Mock()
        with (
            patch.object(self.core, "dh", backend, create=True),
            patch.object(
                self.core,
                "get",
                side_effect=lambda path: {"username": "alice@fbk.eu"}
                if path == "/api/auth"
                else {"status": {"state": "ERROR"}},
            ),
        ):
            self.call("stop", "login")
        backend.delete_run.assert_called_once_with(receipt["native_id"], project="test")
        saved = self.service.catalogue.read()
        self.assertEqual(saved["hosts"][receipt["id"]]["state"], "STOPPED")
        self.assertEqual(
            saved["workspaces"][self.fixture.ws]["storage"]["claim"], "workspace"
        )

    def test_stopped_metadata_does_not_override_a_native_error_service(self):
        receipt = self.start()
        self.service.catalogue.change(
            lambda state: state["hosts"][receipt["id"]].update(state="STOPPED")
        )
        with (
            patch.object(
                self.core,
                "get",
                side_effect=lambda path: {"username": "alice@fbk.eu"}
                if path == "/api/auth"
                else {"status": {"state": "ERROR"}},
            ),
            self.assertRaises(AtlasError),
        ):
            self.start()
        self.assertEqual(self.function.run.call_count, 1)

    def test_invalid_host_resources_do_not_mutate_catalogue(self):
        before = self.service.catalogue.read()
        for options in (("--cpus", "0"), ("--mem", "0")):
            with self.assertRaises(AtlasError):
                self.call(
                    "start",
                    "login",
                    "--claim",
                    "workspace",
                    "--server-image",
                    "login",
                    *options,
                )
        self.assertEqual(self.service.catalogue.read(), before)

    def test_foreign_owner_cannot_stop_or_connect(self):
        receipt = self.start()
        self.service.catalogue.change(
            lambda state: state["hosts"][receipt["id"]].update(owner="bob@fbk.eu")
        )
        for action in ("stop", "connect"):
            with self.assertRaises(AtlasError):
                self.call(action, "login")

    def test_ssh_configuration_requires_verified_public_host_key(self):
        (self.local / "identity.json").write_text(
            json.dumps({"identity": str(self.local / "identity")})
        )
        record = {
            "owner": "alice@fbk.eu",
            "state": "READY",
            "host_key": PUBLIC,
            "user": "atlas",
        }
        command, alias = connection_files(
            record, KEY, self.core, "test", address="example.test", port=2222
        )
        data = (self.local / "ssh_config").read_text()
        self.assertIn("StrictHostKeyChecking yes", data)
        self.assertIn("ForwardAgent no", data)
        self.assertNotIn("StrictHostKeyChecking no", data)
        self.assertEqual(command[:2], ["ssh", "-F"])
        for bad in ("bad\nProxyCommand x", "https://example.test"):
            with self.assertRaises(AtlasError):
                connection_files(record, KEY, self.core, "test", address=bad)

    def test_malformed_host_key_rejected(self):
        record = {
            "owner": "alice@fbk.eu",
            "state": "READY",
            "host_key": "ssh-ed25519 eA==",
            "user": "atlas",
        }
        with self.assertRaises(AtlasError):
            connection_files(record, KEY, self.core, "test", address="example.test")

    def test_server_credentials_stay_in_private_ephemeral_home(self):
        env = ssh_environment(
            {
                "DHCORE_ACCESS_TOKEN": "test-token",
                "UNRELATED_SECRET": "never",
                "DB_PASSWORD": "database-secret",
                "DOTENV_WRITE": "true",
                "DHCORE_REFRESH_TOKEN": "bad\nvalue",
            }
        )
        self.assertIn("DHCORE_ACCESS_TOKEN=test-token", env)
        self.assertNotIn("UNRELATED_SECRET", env)
        self.assertNotIn("DB_PASSWORD", env)
        self.assertNotIn("DOTENV_WRITE", env)
        self.assertNotIn("DHCORE_REFRESH_TOKEN", env)
        settings = ssh_configuration("/home/atlas", "atlas")
        self.assertIn("PasswordAuthentication no", settings)
        self.assertIn("PermitRootLogin no", settings)
        self.assertIn("GatewayPorts no", settings)

    def test_private_files_are_restricted(self):
        path = self.local / "secret"
        path.write_text("old")
        path.chmod(0o644)
        private_text(path, "replacement")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_public_session_metadata_cannot_inject_ssh_configuration(self):
        record = {
            "owner": "alice@fbk.eu",
            "state": "READY",
            "host_key": PUBLIC,
            "user": "atlas\nProxyCommand touch /tmp/unwanted",
        }
        with self.assertRaises(AtlasError):
            connection_files(record, KEY, self.core, "test", address="approved.example")
        self.assertFalse((self.local / "ssh_config").exists())

    def test_private_configuration_rejects_symbolic_links(self):
        target = self.local / "target"
        target.write_text("keep")
        link = self.local / "link"
        link.symlink_to(target)
        with self.assertRaises(AtlasError):
            private_text(link, "replace")
        self.assertEqual(target.read_text(), "keep")

    def test_remote_config_override_does_not_write_shared_directory(self):
        path = self.local / "configuration.json"
        config.write({"project": "remote"}, path)
        with patch.dict(os.environ, {"ATLAS_CONFIG_FILE": str(path)}):
            self.assertEqual(config.read()["project"], "remote")
            config.select_image("compute")
        self.assertEqual(json.loads(path.read_text())["image"], "compute")

    def test_host_runtime_keeps_credentials_private_and_installs_submission_wrappers(
        self,
    ):
        from slurm_atlas.hosts.runtime import serve

        receipt = self.start()
        home = self.local / "home"
        root = self.local / "shared"
        home.mkdir()
        root.mkdir()
        (home / ".ssh").mkdir(mode=0o700)
        (home / ".ssh/host_ed25519").write_text("dummy private host key")
        (home / ".ssh/host_ed25519.pub").write_text(PUBLIC)
        saved = self.service.catalogue.read()["workspaces"][self.fixture.ws]
        settings = {
            "id": receipt["id"],
            "workspace": self.fixture.ws,
            "workspace_name": "main",
            "project": "test",
            "image": "cpu",
            "storage": saved["storage"],
            "public_key": PUBLIC,
            "user": "atlas",
            "vscode": True,
            "transport": "websocket",
        }
        child = Mock()
        child.poll.return_value = None

        def clock_tick(unused):
            self.service.catalogue.change(
                lambda state: state["hosts"][receipt["id"]].update(cancel=True)
            )

        with (
            patch("slurm_atlas.hosts.runtime.Core", return_value=self.core),
            patch(
                "slurm_atlas.hosts.runtime.object_store",
                return_value=self.core.storage,
            ),
            patch("slurm_atlas.hosts.runtime.verify_claim"),
            patch("slurm_atlas.hosts.runtime.initialize", return_value=root),
            patch("slurm_atlas.hosts.runtime.SharedBackup"),
            patch.object(self.core, "stop", create=True),
            patch("slurm_atlas.hosts.runtime.Path.home", return_value=home),
            patch("slurm_atlas.hosts.runtime.signal.signal"),
            patch("slurm_atlas.hosts.runtime.os.umask"),
            patch("slurm_atlas.hosts.runtime.time.sleep", side_effect=clock_tick),
            patch(
                "slurm_atlas.hosts.runtime.subprocess.Popen", return_value=child
            ) as launch,
            patch.object(self.core, "get", return_value=claim()),
            patch.dict(
                os.environ,
                {
                    "DHCORE_ACCESS_TOKEN": "fake-runtime-token",
                    "UNRELATED_SECRET": "do-not-forward",
                },
                clear=True,
            ),
        ):
            self.assertEqual(serve(settings), 0)
        state = self.service.catalogue.read()
        self.assertEqual(state["hosts"][receipt["id"]]["state"], "STOPPED")
        self.assertTrue(state["workspaces"][self.fixture.ws]["storage"]["verified"])
        self.assertNotIn("fake-runtime-token", json.dumps(state))
        self.assertEqual(list(root.iterdir()), [])
        environment = (home / ".ssh/environment").read_text()
        self.assertIn("DHCORE_ACCESS_TOKEN=fake-runtime-token", environment)
        self.assertNotIn("UNRELATED_SECRET", environment)
        self.assertEqual((home / ".ssh/environment").stat().st_mode & 0o777, 0o600)
        wrapper = (home / ".local/bin/srun").read_text()
        self.assertIn("-m slurm_atlas srun", wrapper)
        self.assertNotIn("--atlas-step", wrapper)
        editor = launch.call_args_list[0]
        self.assertIn("127.0.0.1:8080", editor.args[0])
        self.assertIn("slurm_atlas.ssh.transport", launch.call_args_list[1].args[0])
        self.assertEqual(
            editor.kwargs["env"]["ATLAS_CONFIG_FILE"],
            str(home / ".config/slurm-atlas/session.json"),
        )
        self.assertNotIn("host-" + receipt["id"], state["writers"])
        child.terminate.assert_called()

    def test_vscode_uses_editor_enabled_service_without_open_http_port(self):
        args = cli.parser().parse_args(
            [
                "vscode",
                "start",
                "editor",
                "--claim",
                "workspace",
                "--server-image",
                "login",
            ]
        )
        receipt = host_command(args, self.core, config.read())
        record = self.service.catalogue.read()["hosts"][receipt["id"]]
        self.assertTrue(record["vscode"])
        self.assertEqual(
            self.function.run.call_args.kwargs["service_ports"],
            [{"port": 8081, "target_port": 8081}],
        )


class NativeSharedMountTests(unittest.TestCase):
    def test_sdk_receives_existing_claim_without_provisioning_a_run_volume(self):
        from slurm_atlas.backend.core import Core

        core = Core.__new__(Core)
        project = Mock()
        function = project.new_function.return_value
        core.project = Mock(return_value=project)
        core.submit(
            "project",
            "function",
            "image@sha256:digest",
            "print(123)",
            [],
            "cpu",
            {"cpu": "1", "mem": "256Mi"},
            "/workspace/workspaces/" + KEY,
            shared_claim="durable",
        )
        volumes = function.run.call_args.kwargs["volumes"]
        self.assertEqual(
            volumes,
            [
                {
                    "volume_type": "shared_volume",
                    "name": "durable",
                    "mount_path": "/workspace",
                }
            ],
        )


class ClientPortabilityTests(unittest.TestCase):
    def test_remote_client_does_not_import_posix_only_container_runner(self):
        import subprocess

        result = subprocess.run(
            [
                os.sys.executable,
                "-c",
                "import sys; sys.modules['fcntl'] = None; import slurm_atlas.hosts.sessions",
            ],
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
