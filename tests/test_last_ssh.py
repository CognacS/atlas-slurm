"""A fixed SSH name resolves live jobs without weakening per-job key checks."""

import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from slurm_atlas import last_ssh
from slurm_atlas.errors import AtlasError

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
        patch("slurm_atlas.last_ssh.authenticated_username", return_value=OWNER).start()
        patch("slurm_atlas.last_ssh.slot", return_value="slot").start()
        patch("slurm_atlas.last_ssh.ssh_home", return_value=self.home).start()
        patch("slurm_atlas.host_access.ssh_home", return_value=self.home).start()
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
            patch("slurm_atlas.last_ssh.Core"),
            patch("slurm_atlas.last_ssh.Service"),
            patch("slurm_atlas.last_ssh.last_submitted", return_value=KEY) as resolve,
            patch(
                "slurm_atlas.last_ssh.connect", return_value=self.target()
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
            patch("slurm_atlas.last_ssh.Core"),
            patch("slurm_atlas.last_ssh.Service"),
            patch("slurm_atlas.last_ssh.last_submitted", return_value=KEY),
            patch("slurm_atlas.last_ssh.connect", return_value=target),
        ):
            last_ssh.prepare(self.settings)
        text = (self.home / "target.conf").read_text()
        self.assertIn("  ProxyCommand none", text)
        self.assertIn("HostKeyAlias atlas-" + KEY, text)

    def test_settings_symlink_is_rejected_before_authentication(self):
        link = self.home / "linked.json"
        link.symlink_to(self.settings)
        with (
            patch("slurm_atlas.last_ssh.Core") as core,
            self.assertRaisesRegex(AtlasError, "symbolic-link"),
        ):
            last_ssh.prepare(link)
        core.assert_not_called()

    def test_another_account_cannot_redirect_the_alias(self):
        with (
            patch("slurm_atlas.last_ssh.Core"),
            patch("slurm_atlas.last_ssh.authenticated_username", return_value="bob"),
            patch("slurm_atlas.last_ssh.connect") as connect,
            self.assertRaisesRegex(AtlasError, "another Atlas account"),
        ):
            last_ssh.prepare(self.settings)
        connect.assert_not_called()
        self.assertFalse((self.home / "target.conf").exists())

    def test_failed_connection_does_not_replace_published_settings(self):
        target = self.home / "target.conf"
        target.write_text("old verified configuration")
        with (
            patch("slurm_atlas.last_ssh.Core"),
            patch("slurm_atlas.last_ssh.Service"),
            patch("slurm_atlas.last_ssh.last_submitted", return_value=KEY),
            patch(
                "slurm_atlas.last_ssh.connect",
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
                    "slurm_atlas.last_ssh.register",
                    return_value={"alias": "atlas-test-last", "config": "file"},
                ) as register,
                patch("slurm_atlas.editor_settings.configure") as configure,
            ):
                with patch("sys.stdout", new_callable=io.StringIO) as output:
                    fixture.command("job", "connect", "@last", "--ssh-config")
            register.assert_called_once()
            configure.assert_called_once_with("atlas-test-last")
            self.assertIn("atlas-test-last", output.getvalue())
        finally:
            fixture.tearDown()

    def test_acknowledged_connection_key_does_not_rewrite_authorization(self):
        import hashlib
        from slurm_atlas.interactive import authorize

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
            patch("slurm_atlas.interactive.owned_job", return_value=record),
            patch(
                "slurm_atlas.remote_sessions.private_directory", return_value=self.home
            ),
            patch("slurm_atlas.remote_sessions.public_identity", return_value=public),
            patch("slurm_atlas.interactive_host.operation") as operation,
        ):
            self.assertEqual(authorize(self.service, KEY), client)
        operation.assert_not_called()
        self.service.catalogue.change.assert_not_called()

    def test_unacknowledged_key_still_requires_authorization(self):
        import hashlib
        from slurm_atlas.interactive import authorize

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
            patch("slurm_atlas.interactive.owned_job", return_value=record),
            patch(
                "slurm_atlas.remote_sessions.private_directory", return_value=self.home
            ),
            patch("slurm_atlas.remote_sessions.public_identity", return_value=public),
        ):
            self.assertEqual(authorize(self.service, KEY), client)
        self.service.catalogue.change.assert_called_once()

    def test_helper_errors_are_safe_and_on_stderr(self):
        with (
            patch("slurm_atlas.last_ssh.prepare", side_effect=RuntimeError("SECRET")),
            patch("sys.stderr", new_callable=io.StringIO) as error,
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            self.assertEqual(last_ssh.main([str(self.settings)]), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("RuntimeError", error.getvalue())
        self.assertNotIn("SECRET", error.getvalue())

    @unittest.skipUnless(shutil.which("ssh"), "OpenSSH is required")
    def test_openssh_refreshes_target_and_fails_closed_with_stale_include(self):
        # Exercise OpenSSH itself: Match exec quoting, Include precedence, a new
        # target, and failure while yesterday's successful include still exists.
        executable = self.home / "fake python with spaces % and ' quote"
        executable.write_text(
            "#!" + sys.executable + "\n"
            "import json, pathlib, sys\n"
            "p = pathlib.Path(sys.argv[-1]).parent\n"
            "mode = (p / 'mode').read_text()\n"
            "with (p / 'calls').open('a') as f: f.write('called\\n')\n"
            "if mode == 'fail': raise SystemExit(1)\n"
            "(p / 'target.conf').write_text('Host atlas-test-last\\n HostName ' + mode + '\\n ProxyCommand none\\n StrictHostKeyChecking yes\\n HostKeyAlias immutable-' + mode + '\\n')\n"
        )
        executable.chmod(0o700)
        original = self.home / ".ssh/config"
        original.parent.mkdir()
        original.write_text("Host existing\n  HostName example.com\n")
        with patch("slurm_atlas.last_ssh.sys.executable", str(executable)):
            result = last_ssh.register(self.service)
        self.assertEqual(result["alias"], "atlas-test-last")
        directory = self.home / ".ssh/atlas-last/slot"
        mode = directory / "mode"

        def options(host="atlas-test-last"):
            completed = subprocess.run(
                ["ssh", "-G", "-F", str(original), host],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            return dict(line.split(" ", 1) for line in completed.stdout.splitlines())

        for address in ("10.1.2.3", "10.4.5.6"):
            mode.write_text(address)
            values = options()
            self.assertEqual(values["hostname"], address)
            self.assertEqual(values["hostkeyalias"], "immutable-" + address)
            self.assertEqual(values["stricthostkeychecking"], "true")
            self.assertEqual(values["controlmaster"], "false")
        mode.write_text("fail")
        self.assertEqual(options()["proxycommand"], "false")
        self.assertEqual(options("existing")["hostname"], "example.com")
        self.assertEqual(len((directory / "calls").read_text().splitlines()), 3)
        self.assertEqual(
            (self.home / ".ssh/config.atlas-backup").read_text(),
            "Host existing\n  HostName example.com\n",
        )
        self.assertEqual((directory / "settings.json").stat().st_mode & 0o777, 0o600)
