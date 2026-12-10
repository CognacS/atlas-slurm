"""A fixed SSH name resolves live jobs without weakening per-job key checks."""

import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import slurm_atlas.ssh.latest as last_ssh
from slurm_atlas.common.errors import AtlasError

KEY = "b" * 32
OWNER = "alice@fbk.eu"


class LatestSshTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        self.settings = self.home / "settings.json"
        self.settings.write_text(json.dumps({"project": "test", "_ssh_owner": OWNER}))
        self.service = Mock()
        self.service.config = {"project": "test"}
        self.service.core = object()
        self.addCleanup(patch.stopall)
        patch(
            "slurm_atlas.ssh.latest.authenticated_username", return_value=OWNER
        ).start()
        patch("slurm_atlas.ssh.latest.slot", return_value="slot").start()
        patch("slurm_atlas.ssh.latest.ssh_home", return_value=self.home).start()
        patch("slurm_atlas.ssh.access.ssh_home", return_value=self.home).start()
        patch.dict(os.environ).start()

    def target(self):
        path = self.home / "job.conf"
        path.write_text(
            f"Host atlas-job-{KEY}\n"
            "  HostName 10.1.2.3\n"
            "  Port 2222\n"
            "  StrictHostKeyChecking yes\n"
            f"  HostKeyAlias atlas-{KEY}\n"
            '  UserKnownHostsFile "/private/per-job-known-hosts"\n'
        )
        return {
            "alias": "atlas-job-" + KEY,
            "config": str(path),
            "ssh": [
                "ssh",
                "-F",
                str(path),
                "-o",
                "ProxyCommand=ssh -F 'jump config' -W '[%h]:%p' jump",
                "atlas-job-" + KEY,
            ],
        }

    def test_prepare_preserves_pins_and_uses_verified_jump_command(self):
        with (
            patch("slurm_atlas.ssh.latest.Core"),
            patch("slurm_atlas.ssh.latest.Service"),
            patch("slurm_atlas.ssh.latest.last_submitted", return_value=KEY) as resolve,
            patch(
                "slurm_atlas.ssh.latest.connect", return_value=self.target()
            ) as connect,
        ):
            last_ssh.prepare(self.settings)
        resolve.assert_called_once()
        self.assertEqual(connect.call_args.args[1], KEY)
        text = (self.home / "target.conf").read_text()
        self.assertTrue(text.startswith("Host atlas-test-last\n"))
        self.assertIn("HostKeyAlias atlas-" + KEY, text)
        self.assertIn("StrictHostKeyChecking yes", text)
        self.assertIn("UserKnownHostsFile", text)
        self.assertIn("ProxyCommand=", str(connect.return_value["ssh"]))
        self.assertIn("  ProxyCommand ssh -F 'jump config'", text)
        self.assertEqual(os.environ["ATLAS_CONFIG_FILE"], str(self.settings))

    def test_direct_host_connection_keeps_pins_without_a_jump(self):
        target = self.target()
        target["ssh"] = target["ssh"][:3] + [target["alias"]]
        with (
            patch("slurm_atlas.ssh.latest.Core"),
            patch("slurm_atlas.ssh.latest.Service"),
            patch("slurm_atlas.ssh.latest.last_submitted", return_value=KEY),
            patch("slurm_atlas.ssh.latest.connect", return_value=target),
        ):
            last_ssh.prepare(self.settings)
        text = (self.home / "target.conf").read_text()
        self.assertIn("  ProxyCommand none", text)
        self.assertIn("HostKeyAlias atlas-" + KEY, text)

    def test_settings_symlink_is_rejected_before_authentication(self):
        link = self.home / "linked.json"
        link.symlink_to(self.settings)
        with (
            patch("slurm_atlas.ssh.latest.Core") as core,
            self.assertRaisesRegex(AtlasError, "symbolic-link"),
        ):
            last_ssh.prepare(link)
        core.assert_not_called()

    def test_another_account_cannot_redirect_the_alias(self):
        with (
            patch("slurm_atlas.ssh.latest.Core"),
            patch("slurm_atlas.ssh.latest.authenticated_username", return_value="bob"),
            patch("slurm_atlas.ssh.latest.connect") as connect,
            self.assertRaisesRegex(AtlasError, "another Atlas account"),
        ):
            last_ssh.prepare(self.settings)
        connect.assert_not_called()
        self.assertFalse((self.home / "target.conf").exists())

    def test_failed_connection_does_not_replace_published_settings(self):
        target = self.home / "target.conf"
        target.write_text("old verified configuration")
        with (
            patch("slurm_atlas.ssh.latest.Core"),
            patch("slurm_atlas.ssh.latest.Service"),
            patch("slurm_atlas.ssh.latest.last_submitted", return_value=KEY),
            patch(
                "slurm_atlas.ssh.latest.connect",
                side_effect=AtlasError("allocation has ended"),
            ),
            self.assertRaisesRegex(AtlasError, "ended"),
        ):
            last_ssh.prepare(self.settings)
        self.assertEqual(target.read_text(), "old verified configuration")

    def test_cli_registration_does_not_require_a_current_job(self):
        import test_commands

        fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        fixture.setUp()
        try:
            with (
                patch(
                    "slurm_atlas.ssh.latest.register",
                    return_value={"alias": "atlas-test-last", "config": "file"},
                ) as register,
                patch("slurm_atlas.ssh.legacy_editor_settings.configure") as configure,
            ):
                with patch("sys.stdout", new_callable=io.StringIO) as output:
                    fixture.command("job", "connect", "@last", "--ssh-config")
            register.assert_called_once()
            configure.assert_not_called()
            self.assertIn("atlas-test-last", output.getvalue())
        finally:
            fixture.tearDown()

    def test_acknowledged_connection_key_does_not_rewrite_authorization(self):
        import hashlib
        from slurm_atlas.jobs.interactive import authorize

        public = "ssh-ed25519 test-key"
        client = hashlib.sha256(public.encode()).hexdigest()
        record = {
            "interactive": {
                "clients": {client: public},
                "authorized_clients": [client],
                "jump_host": "host",
            }
        }
        identity = self.home / "identity.json"
        identity.write_text(json.dumps({"identity": "private-key"}))
        with (
            patch("slurm_atlas.jobs.interactive.owned_job", return_value=record),
            patch(
                "slurm_atlas.hosts.sessions.private_directory", return_value=self.home
            ),
            patch("slurm_atlas.hosts.sessions.public_identity", return_value=public),
            patch("slurm_atlas.hosts.interactive_control.operation") as operation,
        ):
            self.assertEqual(authorize(self.service, KEY), client)
        operation.assert_not_called()
        self.service.catalogue.change.assert_not_called()

    def test_unacknowledged_key_still_requires_authorization(self):
        import hashlib
        from slurm_atlas.jobs.interactive import authorize

        public = "ssh-ed25519 test-key"
        client = hashlib.sha256(public.encode()).hexdigest()
        self.service.config["remote_host"] = "host"
        record = {
            "owner": OWNER,
            "interactive": {"clients": {client: public}, "jump_host": "host"},
        }
        (self.home / "identity.json").write_text(
            json.dumps({"identity": "private-key"})
        )
        with (
            patch("slurm_atlas.jobs.interactive.owned_job", return_value=record),
            patch(
                "slurm_atlas.hosts.sessions.private_directory", return_value=self.home
            ),
            patch("slurm_atlas.hosts.sessions.public_identity", return_value=public),
        ):
            self.assertEqual(authorize(self.service, KEY), client)
        self.service.catalogue.change.assert_called_once()

    def test_helper_errors_are_safe_and_on_stderr(self):
        with (
            patch("slurm_atlas.ssh.latest.prepare", side_effect=RuntimeError("SECRET")),
            patch("sys.stderr", new_callable=io.StringIO) as error,
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            self.assertEqual(last_ssh.main([str(self.settings)]), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("RuntimeError", error.getvalue())
        self.assertNotIn("SECRET", error.getvalue())

    @unittest.skipUnless(shutil.which("ssh"), "OpenSSH is required")
    def test_native_config_discovery_is_offline_and_preserves_strict_pins(self):
        original = self.home / ".ssh/config"
        original.parent.mkdir()
        original.write_text("Host existing\n  HostName example.com\n")
        result = last_ssh.register(self.service, "@lastint")
        self.assertEqual(result["alias"], "atlas-test-lastint")
        with patch(
            "slurm_atlas.ssh.dynamic.proxy",
            side_effect=AssertionError("network during discovery"),
        ):
            completed = subprocess.run(
                ["ssh", "-G", "-F", str(original), result["alias"]],
                capture_output=True,
                text=True,
                timeout=10,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        values = dict(line.split(" ", 1) for line in completed.stdout.splitlines())
        self.assertEqual(values["hostname"], "127.0.0.1")
        self.assertEqual(values["stricthostkeychecking"], "true")
        self.assertEqual(values["controlmaster"], "false")
        self.assertIn("KnownHostsCommand", Path(result["config"]).read_text())
        self.assertNotIn("Match originalhost", Path(result["config"]).read_text())
        self.assertEqual(
            (self.home / ".ssh/config.atlas-backup").read_text(),
            "Host existing\n  HostName example.com\n",
        )
        settings = self.home / ".ssh/atlas-last/slot/settings.json"
        self.assertEqual(json.loads(settings.read_text())["_job_reference"], "@lastint")
