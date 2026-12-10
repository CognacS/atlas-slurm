"""Submission output modes must not change the job or submit twice."""

import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_commands
import slurm_atlas.cli.app as cli
import slurm_atlas.common.bundle as bundle


class SubmissionOutputTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_sbatch_preserves_shell_source_and_commandline_precedence"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        Path("job.sbatch").write_text('#!/bin/bash\n#SBATCH -c 2\nprintf "%s" "$1"\n')

    def run_command(self, argv):
        output, errors = io.StringIO(), io.StringIO()
        with (
            patch("slurm_atlas.backend.core.Core", return_value=self.fixture.core),
            patch("sys.stdout", output),
            patch("sys.stderr", errors),
        ):
            code = cli.main(argv)
        return code, output.getvalue(), errors.getvalue()

    def test_default_confirmation_and_single_submission_preserve_script_arguments(self):
        with patch(
            "slurm_atlas.jobs.service.bundle.source", wraps=bundle.source
        ) as build_payload:
            code, output, errors = self.run_command(
                ["sbatch", "job.sbatch", "argument with spaces", "--json"]
            )
        self.assertEqual(code, 0)
        self.assertTrue(output.startswith("Submitted batch job "))
        job_id = output.strip().split()[-1]
        job = self.fixture.s.catalogue.read()["jobs"][job_id]
        self.assertEqual(job["request"]["cpus"], 2)
        self.assertEqual(len(self.fixture.core.submissions), 1)
        self.assertEqual(errors, "")
        # Options after the script belong to the script, including --json.
        payload = build_payload.call_args.args[0]
        self.assertEqual(payload["script_args"], ["argument with spaces", "--json"])

    def test_parsable_receipt_is_only_the_submitted_job_id(self):
        code, output, errors = self.run_command(["sbatch", "--parsable", "job.sbatch"])
        self.assertEqual(code, 0)
        self.assertIn(output.strip(), self.fixture.s.catalogue.read()["jobs"])
        self.assertEqual(output.count("\n"), 1)
        self.assertNotIn(" ", output.strip())
        self.assertEqual(errors, "")

    def test_json_is_supported_before_or_after_subcommand(self):
        for argv in (
            ["--json", "sbatch", "job.sbatch"],
            ["sbatch", "--json", "job.sbatch"],
        ):
            with self.subTest(argv=argv):
                before = len(self.fixture.core.submissions)
                code, output, errors = self.run_command(argv)
                receipt = json.loads(output)
                self.assertEqual(code, 0)
                self.assertEqual(receipt["state"], "SUBMITTED")
                self.assertIn(
                    receipt["job_id"], self.fixture.s.catalogue.read()["jobs"]
                )
                self.assertEqual(len(self.fixture.core.submissions), before + 1)
                self.assertEqual(errors, "")

    def test_failed_validation_never_prints_a_submission_confirmation(self):
        Path("bad.sbatch").write_text("echo missing-shebang\n")
        code, output, errors = self.run_command(["sbatch", "bad.sbatch"])
        self.assertNotEqual(code, 0)
        self.assertEqual(output, "")
        self.assertIn("shebang", errors)
        self.assertFalse(self.fixture.core.submissions)

    def test_conflicting_output_modes_fail_before_any_backend_initialization(self):
        for argv in (
            ["sbatch", "--json", "--parsable", "job.sbatch"],
            ["--json", "sbatch", "--parsable", "job.sbatch"],
        ):
            with (
                self.subTest(argv=argv),
                patch("slurm_atlas.backend.core.Core") as core,
                patch("sys.stderr", new_callable=io.StringIO),
            ):
                self.assertEqual(cli.main(argv), 2)
                core.assert_not_called()
        self.assertFalse(self.fixture.core.submissions)
