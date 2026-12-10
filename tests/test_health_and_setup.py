"""Health and setup remain usable without a host or configured SDK."""

import io
import unittest
from unittest.mock import patch

import test_commands
from slurm_atlas.cli.app import main, parser
from slurm_atlas.monitoring.host_login import after_start


class HealthTests(unittest.TestCase):
    def test_doctor_before_sdk_configuration_shows_actionable_output(self):
        with (
            patch(
                "slurm_atlas.backend.core.Core",
                side_effect=RuntimeError("sensitive backend details"),
            ),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            self.assertEqual(main(["doctor"]), 0)
        self.assertIn("Not configured", output.getvalue())
        self.assertNotIn("sensitive backend details", output.getvalue())

    def test_host_monitoring_failure_is_reported_without_invalidating_ready_host(self):
        with (
            patch(
                "slurm_atlas.monitoring.host_login.login",
                side_effect=RuntimeError("sensitive"),
            ),
            patch("sys.stdin.isatty", return_value=False),
            patch("sys.stderr", new_callable=io.StringIO) as error,
        ):
            self.assertEqual(
                after_start(object(), {"project": "test"}, "login"), "unavailable"
            )
        self.assertIn("Host is ready", error.getvalue())
        self.assertNotIn("sensitive", error.getvalue())

    def test_noninteractive_host_start_never_requests_browser_login(self):
        with (
            patch(
                "slurm_atlas.monitoring.host_login.login",
                return_value={"host_monitoring": "login_required"},
            ) as login,
            patch("sys.stdin.isatty", return_value=False),
        ):
            self.assertEqual(
                after_start(object(), {"project": "test"}, "login"), "login_required"
            )
        arguments = login.call_args.args[0]
        self.assertTrue(arguments.status)
        self.assertEqual(arguments.project, "test")

    def test_action_specific_parser_rejects_unrelated_flags(self):
        with patch("sys.stderr", new_callable=io.StringIO):
            for argv in (
                ["host", "status", "--cpus", "3"],
                ["host", "connect", "--session-volume", "3G"],
            ):
                with self.subTest(argv=argv), self.assertRaises(SystemExit):
                    parser().parse_args(argv)


class ProjectHealthTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)

    def test_status_without_host_is_human_readable_and_does_not_require_one(self):
        with (
            patch("slurm_atlas.backend.core.Core", return_value=self.fixture.core),
            patch(
                "slurm_atlas.monitoring.auth.login_command",
                return_value={"monitoring": "authenticated"},
            ),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            self.assertEqual(main(["status"]), 0)
        self.assertIn("Workspace:", output.getvalue())
        self.assertIn("Not configured", output.getvalue())
        self.assertIn("Grafana session available", output.getvalue())
        self.assertNotIn("Use atlas login", output.getvalue())
        self.assertIn("No complete checkpoint recorded", output.getvalue())

    def test_repeated_init_preserves_choices_without_listing_projects(self):
        with patch.object(
            self.fixture.core,
            "projects",
            side_effect=AssertionError("unnecessary remote request"),
        ):
            result = self.fixture.command("init")
        self.assertEqual(result["status"], "Already initialized")
        self.assertEqual(result["image"], "cpu")

    def test_interactive_init_always_lists_projects_and_preserves_current_choices(self):
        from slurm_atlas.common import config

        before = config.locate().read_bytes()
        with (
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", return_value=""),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            result = self.fixture.command("init")
        self.assertIn("test  (current)", output.getvalue())
        self.assertEqual(result["image"], "cpu")
        self.assertEqual(config.locate().read_bytes(), before)

    def test_interactive_init_can_switch_by_number(self):
        from types import SimpleNamespace
        from slurm_atlas.common import config

        projects = [
            SimpleNamespace(metadata=SimpleNamespace(name=name))
            for name in ("other", "test")
        ]
        with (
            patch.object(self.fixture.core, "projects", return_value=projects),
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", return_value="1"),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            result = self.fixture.command("init")
        self.assertEqual(result["project"], "other")
        self.assertEqual(config.read(), {"project": "other", "workspace": "main"})

    def test_explicit_same_project_does_not_prompt(self):
        with (
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input") as ask,
        ):
            result = self.fixture.command("init", "test")
        ask.assert_not_called()
        self.assertEqual(result["image"], "cpu")

    def test_invalid_menu_number_does_not_create_project(self):
        from slurm_atlas.common.errors import AtlasError

        with (
            patch.object(self.fixture.core, "project") as create,
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", return_value="999"),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            with self.assertRaises(AtlasError):
                self.fixture.command("init")
        create.assert_not_called()

    def test_default_connection_follows_selected_workspace_not_login_name(self):
        from slurm_atlas.hosts.sessions import connection_for_workspace

        service = self.fixture.s
        other = service.catalogue.workspace("other", "cpu", True)
        service.catalogue.change(
            lambda state: state.setdefault("hosts", {}).update(
                {
                    "stale-login": {
                        "name": "login",
                        "workspace": other,
                        "owner": "alice@fbk.eu",
                        "state": "READY",
                    },
                    "selected-host": {
                        "name": "training",
                        "workspace": self.fixture.ws,
                        "owner": "alice@fbk.eu",
                        "state": "READY",
                    },
                }
            )
        )
        self.assertEqual(
            connection_for_workspace(self.fixture.core, service.config), "selected-host"
        )

    def test_missing_selected_host_does_not_fall_back_to_another_workspace(self):
        from slurm_atlas.hosts.sessions import connection_for_workspace
        from slurm_atlas.common.errors import AtlasError

        service = self.fixture.s
        other = service.catalogue.workspace("other", "cpu", True)
        service.catalogue.change(
            lambda state: state.setdefault("hosts", {}).update(
                {
                    "stale-login": {
                        "name": "login",
                        "workspace": other,
                        "owner": "alice@fbk.eu",
                        "state": "READY",
                    },
                }
            )
        )
        with self.assertRaisesRegex(AtlasError, "this workspace"):
            connection_for_workspace(self.fixture.core, service.config)

    def test_backup_metadata_configuration_needs_no_host(self):
        result = self.fixture.command(
            "backup", "configure", "--no-auto-save", "--versions", "2"
        )
        self.assertFalse(result["policy"]["archive_enabled"])
        self.assertEqual(result["policy"]["versions"], 2)
        self.assertEqual(self.fixture.command("backup", "list"), [])
