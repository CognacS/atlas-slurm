"""Interactive lifecycle, endpoint binding and SSH access stay allocation-scoped."""

import io
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import slurm_atlas.cli.app as cli
from slurm_atlas.common.bundle import runtime_archive
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.interactive import (
    MAX_SECONDS,
    limited,
    owned_job,
    install_alias,
    run_allocation,
    instructions,
    wait_ready,
)
from slurm_atlas.ssh.endpoints import verify_endpoint
from slurm_atlas.ssh.jump import forwarding_config, refresh
from slurm_atlas.ssh.server import environment_file
from slurm_atlas.ssh.keys import valid_public_key
from slurm_atlas.jobs.script import Request
from test_remote_sessions import PUBLIC

KEY = "b" * 32
HOST = "c" * 32
OWNER = "alice@fbk.eu"


def job():
    return {
        "id": KEY,
        "owner": OWNER,
        "state": "RUNNING",
        "native_id": "native",
        "started": 100,
        "request": Request(cpus=2, gpus=1, seconds=300).to_dict(),
        "interactive": {
            "jump_host": HOST,
            "endpoint": {
                "address": "10.0.0.2",
                "port": 2222,
                "user": "atlas",
                "host_key": PUBLIC,
            },
        },
    }


def core():
    result = Mock()
    result.get.return_value = {
        "status": {
            "state": "RUNNING",
            "k8s": {"pods": [{"status": {"podIP": "10.0.0.2", "hostIP": "10.0.0.1"}}]},
        }
    }
    return result


class LimitsAndCommands(unittest.TestCase):
    def test_interactive_default_and_shorter_requested_limit(self):
        self.assertEqual(limited(Request()).seconds, MAX_SECONDS)
        self.assertEqual(limited(Request(seconds=60)).seconds, 60)
        with self.assertRaisesRegex(AtlasError, "maximum time"):
            limited(Request(seconds=MAX_SECONDS + 60))
        self.assertEqual(Request().seconds, 0)  # Ordinary jobs keep their policy.

    def test_only_standard_interactive_entry_points(self):
        p = cli.parser()
        self.assertTrue(p.parse_args(["srun", "--pty", "bash"]).pty)
        self.assertTrue(p.parse_args(["salloc", "--no-shell"]).no_shell)
        self.assertEqual(p.parse_args(["salloc"]).workload, [])
        with (
            patch("sys.stderr", new_callable=io.StringIO),
            self.assertRaises(SystemExit),
        ):
            p.parse_args(["sbatch", "--pty", "script.sh"])
        self.assertEqual(p.parse_args(["job", "connect", KEY, "--ssh-config"]).id, KEY)

    def test_host_exposes_interactive_connection_commands(self):
        with patch("slurm_atlas.common.config.remote_interface", return_value=True):
            p = cli.parser()
        self.assertIn("salloc", p.atlas_commands)
        self.assertIn("job", p.atlas_commands)
        self.assertNotIn("file", p.atlas_commands)

    def test_instructions_match_agreed_interface(self):
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            instructions(KEY, 3600)
        self.assertIn(
            "Connect with:\n  ATLAS:    atlas job connect " + KEY + " --ssh-config",
            out.getvalue(),
        )
        self.assertIn("SSH:      ssh atlas-job-" + KEY, out.getvalue())
        self.assertIn("01:00:00", out.getvalue())

    def test_waiting_message_is_printed_once_across_repeated_polls(self):
        service = Mock()
        service.config = {"project": "test"}
        queued = {**job(), "state": "PENDING", "interactive": {}}
        starting = {**job(), "execution_started": True, "interactive": {}}
        ready = job()
        with (
            patch(
                "slurm_atlas.jobs.interactive.owned_job",
                side_effect=[queued, queued, queued, starting, ready],
            ),
            patch("slurm_atlas.jobs.interactive.verify_endpoint") as verify,
            patch("slurm_atlas.jobs.interactive.time.sleep") as sleep,
            patch("sys.stderr", new_callable=io.StringIO) as error,
        ):
            self.assertIs(wait_ready(service, KEY), ready)
        self.assertEqual(error.getvalue().count("queued / preparing allocation"), 1)
        self.assertEqual(sleep.call_count, 4)
        verify.assert_called_once_with(service.core, "test", ready)
        service.cancel.assert_not_called()

    def test_transport_disconnect_retains_deadline_and_allocation(self):
        service = Mock()
        args = SimpleNamespace(command="srun", workload=["bash"])
        with (
            patch.dict("os.environ", {"ATLAS_ALLOCATION_ID": ""}),
            patch("slurm_atlas.jobs.interactive.start", return_value=KEY),
            patch("slurm_atlas.jobs.interactive.wait_ready", return_value=job()),
            patch("slurm_atlas.jobs.interactive.instructions"),
            patch("slurm_atlas.jobs.interactive.attach", return_value=255),
        ):
            self.assertEqual(run_allocation(args, service, Request()), 255)
        service.cancel.assert_not_called()

    def test_normal_pty_exit_reports_completion_without_cancellation(self):
        service = Mock()
        args = SimpleNamespace(command="srun", workload=["bash"])
        with (
            patch.dict("os.environ", {"ATLAS_ALLOCATION_ID": ""}),
            patch("slurm_atlas.jobs.interactive.start", return_value=KEY),
            patch("slurm_atlas.jobs.interactive.wait_ready", return_value=job()),
            patch("slurm_atlas.jobs.interactive.instructions"),
            patch("slurm_atlas.jobs.interactive.attach", return_value=0),
            patch("slurm_atlas.jobs.interactive.finish") as finish,
        ):
            self.assertEqual(run_allocation(args, service, Request()), 0)
        finish.assert_called_once_with(service, KEY, 0)
        service.cancel.assert_not_called()

    def test_no_shell_allocation_remains_available(self):
        service = Mock()
        args = SimpleNamespace(command="salloc", workload=[], no_shell=True)
        with (
            patch("slurm_atlas.jobs.interactive.start", return_value=KEY),
            patch("slurm_atlas.jobs.interactive.wait_ready", return_value=job()),
            patch("slurm_atlas.jobs.interactive.instructions"),
        ):
            self.assertEqual(run_allocation(args, service, Request()), 0)
        service.cancel.assert_not_called()

    def test_srun_reuses_active_allocation_without_submission(self):
        service = Mock()
        service.config = {"project": "test"}
        args = SimpleNamespace(
            command="srun", workload=["python", "train.py"], pty=False
        )
        with (
            patch.dict(
                "os.environ",
                {"ATLAS_ALLOCATION_ID": KEY, "ATLAS_ALLOCATION_PROJECT": "test"},
            ),
            patch("slurm_atlas.jobs.interactive.owned_job", return_value=job()),
            patch("slurm_atlas.jobs.interactive.start") as start,
            patch("slurm_atlas.jobs.interactive.attach", return_value=0) as attach,
        ):
            run_allocation(args, service, Request())
        start.assert_not_called()
        attach.assert_called_once_with(service, KEY, args.workload, False)


class OwnershipAndRoutes(unittest.TestCase):
    def test_only_owned_active_interactive_jobs_can_be_connected(self):
        service = Mock()
        service.job.return_value = job()
        with patch(
            "slurm_atlas.jobs.interactive.authenticated_username", return_value=OWNER
        ):
            self.assertEqual(owned_job(service, KEY)["id"], KEY)
            for change in (
                {"owner": "other"},
                {"cancel": True},
                {"state": "COMPLETED"},
                {"interactive": None},
            ):
                service.job.return_value = {**job(), **change}
                with self.assertRaises(AtlasError):
                    owned_job(service, KEY)
            with self.assertRaises(AtlasError):
                owned_job(service, "../invalid")

    def test_endpoint_must_match_exact_native_pod(self):
        native = core()
        record = job()
        self.assertEqual(
            verify_endpoint(native, "project", record)["address"], "10.0.0.2"
        )
        for change in (
            {"address": "10.0.0.1"},
            {"address": "127.0.0.1"},
            {"port": 22},
            {"user": "root"},
            {"host_key": "ssh-ed25519 invalid"},
        ):
            record = job()
            record["interactive"]["endpoint"].update(change)
            with self.assertRaises(AtlasError):
                verify_endpoint(native, "project", record)
        native.get.return_value["status"]["state"] = "STOPPED"
        with self.assertRaises(AtlasError):
            verify_endpoint(native, "project", job())

    def test_forwarding_never_widens_to_arbitrary_hosts(self):
        text = forwarding_config(
            "Port 2222\nPermitOpen *:*\nAllowTcpForwarding local\n",
            [{"address": "10.0.0.2"}, {"address": "2001:db8::1"}],
        )
        self.assertNotIn("PermitOpen *:*", text)
        self.assertIn("127.0.0.1:* localhost:*", text)
        self.assertIn("10.0.0.2:2222", text)
        self.assertIn("[2001:db8::1]:2222", text)
        self.assertIn("AllowTcpForwarding local", text)

    def test_jump_monitor_omits_foreign_expired_and_unverified_jobs(self):
        native = core()
        catalogue = Mock()
        jobs = {KEY: job()}
        for index, change in enumerate(
            (
                {"owner": "other"},
                {"cancel": True},
                {"started": 0, "state": "COMPLETED"},
                {"started": 1, "request": {"seconds": 1}},
            )
        ):
            jobs[str(index)] = {**job(), **change}
        stale = job()
        stale["interactive"]["endpoint"]["address"] = "10.0.0.99"
        jobs["stale"] = stale
        catalogue.read.return_value = {
            "hosts": {HOST: {"owner": OWNER, "state": "READY"}},
            "jobs": jobs,
        }
        with (
            patch(
                "slurm_atlas.backend.core.authenticated_username", return_value=OWNER
            ),
            patch("slurm_atlas.ssh.jump.time.time", return_value=200),
            patch("slurm_atlas.ssh.jump.update_sshd") as update,
            patch("slurm_atlas.ssh.jump.atomic_text"),
        ):
            self.assertTrue(
                refresh(native, catalogue, "project", HOST, Path("/private-host"))
            )
        self.assertEqual(len(update.call_args.args[1]), 1)
        self.assertEqual(update.call_args.args[1][0]["address"], "10.0.0.2")

    def test_public_keys_cannot_inject_authorized_keys_options(self):
        self.assertTrue(valid_public_key(PUBLIC).startswith("ssh-ed25519 "))
        for value in (
            'command="steal" ' + PUBLIC,
            "ssh-ed25519 invalid",
            PUBLIC + "\n" + PUBLIC,
        ):
            with self.assertRaises(AtlasError):
                valid_public_key(value)


class MonitorMigration(unittest.TestCase):
    def test_recognizes_old_and_current_monitor_only_for_exact_host(self):
        from slurm_atlas.ssh.jump import _monitor_command

        for module in ("interactive_jump", "ssh.jump"):
            bootstrap = (
                "import sys; sys.path.insert(0,'/private/bundle.zip'); "
                f"from slurm_atlas.{module} import serve; "
                "serve(sys.argv[1],sys.argv[2])"
            )
            command = b"\0".join(
                arg.encode()
                for arg in ("python", "-I", "-c", bootstrap, "project", HOST, "")
            )
            self.assertTrue(_monitor_command(command, "project", HOST))
            self.assertFalse(_monitor_command(command, "other-project", HOST))
            self.assertFalse(_monitor_command(command, "project", KEY))
            self.assertFalse(
                _monitor_command(command.replace(b"-c", b"script.py"), "project", HOST)
            )
        self.assertFalse(_monitor_command(b"sshd\0-D\0", "project", HOST))
        self.assertFalse(_monitor_command(b"python\0train.py\0", "project", HOST))


class PrivateState(unittest.TestCase):
    def test_ssh_environment_retains_activation_without_multiline_injection(self):
        text = environment_file(
            {
                "PATH": "/env/bin",
                "VIRTUAL_ENV": "/work/training",
                "BAD": "x\nPermitRootLogin yes",
                "BASH_FUNC_x%%": "value",
            }
        )
        self.assertIn("VIRTUAL_ENV=/work/training\n", text)
        self.assertNotIn("BAD=", text)
        self.assertNotIn("BASH_FUNC", text)

    def test_managed_ssh_alias_preserves_user_configuration(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch(
                "slurm_atlas.jobs.interactive.Path.home", return_value=Path(temporary)
            ),
        ):
            ssh = Path(temporary) / ".ssh"
            ssh.mkdir()
            original = "Host personal\n  HostName example.org\n"
            (ssh / "config").write_text(original)
            text = "Host atlas-job-" + KEY + "\n  HostName 10.0.0.2\n"
            path = install_alias("job-" + KEY + ".conf", text)
            install_alias("job-" + KEY + ".conf", text)
            self.assertEqual(Path(path).read_text(), text)
            self.assertTrue((ssh / "config").read_text().endswith(original))
            self.assertEqual((ssh / "config").read_text().count("Include "), 1)
            self.assertEqual((ssh / "config.atlas-backup").read_text(), original)

    def test_runtime_bundle_can_import_service_without_cli_or_build(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "runtime.zip"
            archive.write_bytes(runtime_archive())
            done = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-c",
                    "import sys; sys.path.insert(0,sys.argv[1]); import slurm_atlas.ssh.server; import slurm_atlas.ssh.jump",
                    str(archive),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(done.returncode, 0, done.stderr)


class GPUDefaults(unittest.TestCase):
    def test_cpu_allocations_do_not_require_nvidia_tools(self):
        from slurm_atlas.ssh.server import check_gpu_tools

        with patch("slurm_atlas.ssh.server.shutil.which") as which:
            check_gpu_tools({"gpus": 0})
        which.assert_not_called()

    def test_gpu_allocation_requires_working_nvidia_smi(self):
        from slurm_atlas.ssh.server import check_gpu_tools

        with patch("slurm_atlas.ssh.server.shutil.which", return_value=None):
            with self.assertRaisesRegex(AtlasError, "missing nvidia-smi"):
                check_gpu_tools({"gpus": 1})
        with (
            patch(
                "slurm_atlas.ssh.server.shutil.which",
                return_value="/usr/bin/nvidia-smi",
            ),
            patch(
                "slurm_atlas.ssh.server.subprocess.run",
                return_value=SimpleNamespace(returncode=1, stdout=b""),
            ),
        ):
            with self.assertRaisesRegex(AtlasError, "cannot query"):
                check_gpu_tools({"gpus": 1})
        with (
            patch(
                "slurm_atlas.ssh.server.shutil.which",
                return_value="/usr/bin/nvidia-smi",
            ),
            patch(
                "slurm_atlas.ssh.server.subprocess.run",
                return_value=SimpleNamespace(returncode=0, stdout=b"GPU\n"),
            ),
        ):
            check_gpu_tools({"gpus": 1})

    def test_managed_image_enables_compute_and_utility(self):
        from slurm_atlas.hosts.environment import inputs

        dockerfile, _, _ = inputs()
        self.assertIn("ENV NVIDIA_DRIVER_CAPABILITIES=compute,utility", dockerfile)


class HostMetadataOperations(unittest.TestCase):
    def setUp(self):
        self.state = {
            "hosts": {HOST: {"owner": OWNER, "state": "READY", "workspace": "ws"}},
            "jobs": {KEY: job()},
            "workspaces": {"ws": {"storage": {"root": "/workspace/work"}}},
        }
        self.service = Mock()
        self.service.catalogue.read.side_effect = lambda: self.state
        self.service.catalogue.change.side_effect = lambda operation: operation(
            self.state
        )
        self.service.selected_workspace.return_value = "ws"
        self.service.job.side_effect = lambda key: self.state["jobs"].get(key)
        self.settings = {
            "choices": {"project": "project"},
            "host": HOST,
            "action": "authorize",
            "payload": {"key": KEY, "client": "client", "public": PUBLIC},
        }
        for name, value in (
            ("slurm_atlas.jobs.service.Service", self.service),
            ("slurm_atlas.backend.core.Core", self.service.core),
        ):
            helper = patch(name, return_value=value)
            helper.start()
            self.addCleanup(helper.stop)
        helper = patch(
            "slurm_atlas.backend.core.authenticated_username", return_value=OWNER
        )
        helper.start()
        self.addCleanup(helper.stop)

    def test_authorizes_public_key_only_on_owned_running_allocation(self):
        from slurm_atlas.hosts.interactive_control import execute

        self.assertEqual(execute(self.settings), {"value": True})
        self.assertEqual(
            self.state["jobs"][KEY]["interactive"]["clients"]["client"],
            valid_public_key(PUBLIC),
        )
        self.state["jobs"][KEY]["owner"] = "other"
        self.assertIn("error", execute(self.settings))

    def test_foreign_cpu_host_cannot_authorize_or_submit(self):
        from slurm_atlas.hosts.interactive_control import execute

        self.state["hosts"][HOST]["owner"] = "other"
        self.assertIn("error", execute(self.settings))
        self.service.catalogue.change.assert_not_called()
        self.service.submit.assert_not_called()

    def test_completion_preserves_exit_code_and_deadline(self):
        from slurm_atlas.hosts.interactive_control import execute

        self.settings.update(action="complete", payload={"key": KEY, "exit_code": 7})
        self.assertEqual(execute(self.settings), {"value": True})
        self.assertEqual(self.state["jobs"][KEY]["interactive"]["completion"], 7)
        self.assertEqual(self.state["jobs"][KEY]["started"], 100)
        self.assertEqual(self.state["jobs"][KEY]["request"]["seconds"], 300)
        self.service.cancel.assert_not_called()
        self.settings["payload"]["exit_code"] = -1
        self.assertIn("error", execute(self.settings))

    def test_cancel_routes_only_to_owned_interactive_allocation(self):
        from slurm_atlas.hosts.interactive_control import execute

        self.settings.update(action="cancel", payload={"key": KEY, "force": False})
        self.service.cancel.return_value = True
        self.assertEqual(execute(self.settings), {"value": True})
        self.service.cancel.assert_called_once_with(KEY, force=False)
        self.state["jobs"][KEY]["owner"] = "other"
        self.assertIn("error", execute(self.settings))

    def test_unknown_operation_cannot_execute_an_arbitrary_action(self):
        from slurm_atlas.hosts.interactive_control import execute

        self.settings["action"] = "arbitrary-command"
        self.assertIn("error", execute(self.settings))
        self.service.submit.assert_not_called()

    def test_host_client_keys_use_native_home_not_shared_home(self):
        from slurm_atlas.hosts.sessions import private_directory

        with (
            tempfile.TemporaryDirectory() as temporary,
            patch("slurm_atlas.common.config.remote_interface", return_value=True),
            patch("pwd.getpwuid", return_value=SimpleNamespace(pw_dir=temporary)),
            patch.dict(
                "os.environ",
                {"HOME": "/shared/home", "XDG_STATE_HOME": "/shared/state"},
            ),
        ):
            path = private_directory(KEY)
            self.assertTrue(path.is_relative_to(Path(temporary)))
            self.assertNotIn("/shared/", str(path))


class SubmissionRetryTests(unittest.TestCase):
    def test_immutable_manifest_is_not_refetched_on_cas_retry(self):
        import copy
        import test_commands

        fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        service = fixture.s
        original = service.catalogue.change

        def retry(operation):
            if operation.__name__ == "intent":
                operation(copy.deepcopy(service.catalogue.read()))
            return original(operation)

        with (
            patch.object(service.catalogue, "change", side_effect=retry),
            patch.object(
                service.catalogue, "manifest", wraps=service.catalogue.manifest
            ) as manifest,
        ):
            service.submit(Request(), argv=["true"])
        self.assertEqual(manifest.call_count, 1)
