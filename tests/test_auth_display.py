"""CLI output stays readable for people and parseable for automation."""

import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import slurm_atlas.cli.app as cli
from slurm_atlas.cli.auth_display import LoginDisplay


REPORT = {
    "core": "authenticated",
    "monitoring": "authenticated",
    "account_match": "verified usernames",
    "storage": "keyring",
    "session_reused": True,
    "authenticated": True,
    "quota_samples": 42,
    "inventory_samples": 11,
}


class LoginDisplayTests(unittest.TestCase):
    def run_command(self, argv, report):
        output, errors = io.StringIO(), io.StringIO()

        def login(args, core, progress):
            progress("connecting")
            progress("core")
            return report

        with (
            patch("slurm_atlas.backend.core.Core", return_value=SimpleNamespace()),
            patch("slurm_atlas.monitoring.auth.login_command", side_effect=login),
            patch("sys.stdout", output),
            patch("sys.stderr", errors),
        ):
            self.assertEqual(cli.main(argv), 0)
        return output.getvalue(), errors.getvalue()

    def test_status_is_a_table_without_progress_or_diagnostic_counts(self):
        output, errors = self.run_command(["login", "--status"], REPORT)
        self.assertIn("SERVICE    STATUS", output)
        self.assertIn("Grafana    Connected", output)
        self.assertIn("System credential store", output)
        self.assertNotIn("quota_samples", output)
        self.assertNotIn("\033[", output)
        self.assertEqual(errors, "")

    def test_missing_session_has_actionable_guidance_without_browser_prompt(self):
        output, errors = self.run_command(
            ["login", "--status"],
            {"core": "authenticated", "monitoring": "login_required"},
        )
        self.assertIn("Grafana    Login required", output)
        self.assertIn("Run atlas login", output)
        self.assertNotIn("Account    Verified", output)
        self.assertEqual(errors, "")

    def test_missing_core_status_points_to_first_login(self):
        output, errors = self.run_command(
            ["login", "--status"],
            {"core": "login_required", "monitoring": "not_checked"},
        )
        self.assertIn("Core       Login required", output)
        self.assertIn("Grafana    Not checked", output)
        self.assertIn("Run atlas login first", output)
        self.assertEqual(errors, "")

    def test_backend_authentication_failure_points_to_login(self):
        from digitalhub.utils.exceptions import UnauthorizedError

        errors = io.StringIO()
        with (
            patch("slurm_atlas.backend.core.Core", side_effect=UnauthorizedError()),
            patch("sys.stderr", errors),
        ):
            self.assertEqual(cli.main(["squeue"]), 2)
        self.assertIn("Run atlas login first", errors.getvalue())

    def test_json_remains_parseable_and_keeps_structured_metrics(self):
        for argv in (["login", "--json"], ["--json", "login", "--status"]):
            output, errors = self.run_command(argv, REPORT)
            self.assertEqual(json.loads(output), REPORT)
            self.assertEqual(errors, "")

    def test_reuse_does_not_claim_a_new_save_or_duplicate_core_progress(self):
        output, errors = self.run_command(["login"], REPORT)
        self.assertIn("Already logged in.", output)
        self.assertNotIn("Session saved", output)
        self.assertEqual((output + errors).count("Core connected"), 1)

    def test_plaintext_is_identified_and_no_color_is_respected_on_a_tty(self):
        output = io.StringIO()
        output.isatty = lambda: True
        with patch.dict("os.environ", {"NO_COLOR": ""}), patch("sys.stdout", output):
            LoginDisplay().render(
                {**REPORT, "session_reused": False, "storage": "plaintext"}
            )
        self.assertIn("plaintext file (explicitly selected)", output.getvalue())
        self.assertNotIn("\033[", output.getvalue())
