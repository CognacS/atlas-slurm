"""Active shared environments affect workloads, never the Atlas runner or laptop."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import venv

import test_commands
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.script import Request
from slurm_atlas.storage.shared import storage_config
from slurm_atlas.jobs.environment import capture, apply


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.prefix = self.root / "training"
        venv.EnvBuilder(with_pip=False).create(self.prefix)
        self.runtime = self.root / "runtime"
        self.runtime.mkdir()
        self.base = {
            "PATH": str(self.runtime) + os.pathsep + os.defpath,
            "ATLAS_RUNTIME_DIR": str(self.runtime),
            "KEEP_IMAGE_VAR": "image",
        }

    def test_venv_metadata_contains_no_host_environment_or_secrets(self):
        record = capture(
            self.root,
            {
                "VIRTUAL_ENV": str(self.prefix),
                "AWS_SECRET_ACCESS_KEY": "secret",
                "PATH": "/host-only",
            },
        )
        self.assertEqual(record["path"], "training")
        self.assertEqual(record["kind"], "venv")
        self.assertNotIn("secret", json.dumps(record))
        self.assertNotIn("PATH", record)

    def test_actual_python_command_uses_shared_venv_but_runner_stays_unchanged(self):
        version = f"python{sys.version_info.major}.{sys.version_info.minor}"
        site = self.prefix / "lib" / version / "site-packages"
        (site / "atlas_env_marker.py").write_text("VALUE = 'from-training'\n")
        record = capture(self.root, {"VIRTUAL_ENV": str(self.prefix)})
        before_prefix = sys.prefix
        environment, command = apply(
            self.root,
            record,
            self.base,
            [
                "python3",
                "-c",
                "import atlas_env_marker,os; print(atlas_env_marker.VALUE); print(os.environ['VIRTUAL_ENV'])",
            ],
        )
        result = subprocess.run(
            command, env=environment, capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(), ["from-training", str(self.prefix)]
        )
        self.assertEqual(sys.prefix, before_prefix)
        self.assertNotIn("VIRTUAL_ENV", self.base)
        self.assertEqual(environment["KEEP_IMAGE_VAR"], "image")
        self.assertEqual(environment["PATH"].split(os.pathsep)[0], str(self.runtime))

    def test_batch_script_inherits_environment_without_sourcing_activate(self):
        record = capture(self.root, {"VIRTUAL_ENV": str(self.prefix)})
        script = self.root / "batch.sh"
        script.write_text("#!/bin/bash\npython3 -c 'import sys; print(sys.prefix)'\n")
        script.chmod(0o700)
        environment, command = apply(self.root, record, self.base, [str(script)])
        result = subprocess.run(
            command, env=environment, capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(result.stdout.strip()).resolve(), self.prefix)

    def test_outside_or_deleted_environment_fails_clearly(self):
        with tempfile.TemporaryDirectory() as outside:
            with self.assertRaisesRegex(AtlasError, "shared workspace"):
                capture(self.root, {"VIRTUAL_ENV": outside})
        record = capture(self.root, {"VIRTUAL_ENV": str(self.prefix)})
        self.prefix.rename(self.root / "moved")
        with self.assertRaisesRegex(AtlasError, "missing"):
            apply(self.root, record, self.base, ["python3"])

    def test_incompatible_python_does_not_run_the_workload(self):
        record = capture(self.root, {"VIRTUAL_ENV": str(self.prefix)})
        record["python_version"] = "0.0"
        with self.assertRaisesRegex(AtlasError, "incompatible"):
            apply(
                self.root,
                record,
                self.base,
                ["python3", "-c", "raise AssertionError()"],
            )

    def test_nested_venv_takes_precedence_over_conda(self):
        record = capture(
            self.root, {"VIRTUAL_ENV": str(self.prefix), "CONDA_PREFIX": "/opt/conda"}
        )
        self.assertEqual(record["kind"], "venv")

    def test_conda_uses_vendor_run_and_shared_manager_without_exporting_secrets(self):
        prefix = self.root / "conda-env"
        (prefix / "conda-meta").mkdir(parents=True)
        manager = self.root / "conda/bin/conda"
        manager.parent.mkdir(parents=True)
        manager.write_text("#!/bin/sh\n")
        manager.chmod(0o700)
        record = capture(
            self.root,
            {"CONDA_PREFIX": str(prefix), "CONDA_EXE": str(manager), "TOKEN": "secret"},
        )
        self.assertEqual(record["manager"], "conda/bin/conda")
        environment, command = apply(
            self.root, record, self.base, ["python3", "train.py"]
        )
        self.assertEqual(
            command[:5],
            [str(manager), "run", "--no-capture-output", "--prefix", str(prefix)],
        )
        self.assertEqual(command[-2:], ["python3", "train.py"])
        self.assertNotIn("secret", json.dumps(record))
        self.assertEqual(environment, self.base)

    def test_standalone_micromamba_uses_the_existing_prefix_as_root(self):
        prefix = self.root / "conda-env"
        (prefix / "conda-meta").mkdir(parents=True)
        record = capture(self.root, {"CONDA_PREFIX": str(prefix)})
        with patch(
            "slurm_atlas.jobs.environment.shutil.which",
            side_effect=[None, "/usr/local/bin/micromamba"],
        ):
            environment, command = apply(self.root, record, self.base, ["python3"])
        self.assertEqual(environment["MAMBA_ROOT_PREFIX"], str(prefix))
        self.assertNotIn("MAMBA_ROOT_PREFIX", self.base)
        self.assertEqual(command[0], "/usr/local/bin/micromamba")
        self.assertNotIn("--no-capture-output", command)

    def test_missing_conda_manager_and_escaping_marker_fail(self):
        prefix = self.root / "conda-env"
        (prefix / "conda-meta").mkdir(parents=True)
        record = capture(self.root, {"CONDA_PREFIX": str(prefix)})
        with patch("slurm_atlas.jobs.environment.shutil.which", return_value=None):
            with self.assertRaisesRegex(AtlasError, "no Conda"):
                apply(self.root, record, self.base, ["python3"])
        with tempfile.TemporaryDirectory() as outside:
            (self.prefix / "pyvenv.cfg").unlink()
            (self.prefix / "pyvenv.cfg").symlink_to(Path(outside) / "config")
            (Path(outside) / "config").write_text("version=3.11")
            with self.assertRaisesRegex(AtlasError, "outside shared storage"):
                capture(self.root, {"VIRTUAL_ENV": str(self.prefix)})

    def test_actual_runtime_archive_can_import_the_helper(self):
        from slurm_atlas.common.bundle import runtime_archive

        archive = self.root / "runtime.zip"
        archive.write_bytes(runtime_archive())
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "import sys; sys.path.insert(0,sys.argv[1]); from slurm_atlas.jobs.environment import apply",
                str(archive),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class SubmissionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.service = self.fixture.s
        self.root = Path(self.fixture.temp.name) / "workspace"
        self.root.mkdir()
        self.storage = {
            **storage_config("claim", self.fixture.ws),
            "root": str(self.root),
            "mount": self.fixture.temp.name,
            "verified": True,
        }
        self.service.catalogue.change(
            lambda s: s["workspaces"][self.fixture.ws].update(storage=self.storage)
        )
        self.prefix = self.root / "training"
        venv.EnvBuilder(with_pip=False).create(self.prefix)
        # FakeCore's existing test adapter accepts positional submission fields.
        self.submit = patch.object(
            self.fixture.core,
            "submit",
            return_value=(type("Run", (), {"id": "native"})(), "function"),
        )
        self.submit.start()
        self.addCleanup(self.submit.stop)

    def test_host_records_environment_for_srun_and_sbatch(self):
        self.service.config["remote_host"] = "host"
        with (
            patch.dict(os.environ, {"VIRTUAL_ENV": str(self.prefix)}),
            patch("slurm_atlas.jobs.service.Path.cwd", return_value=self.root),
        ):
            for kwargs in (
                {"argv": ["python3", "train.py"]},
                {"script": "#!/bin/bash\npython3 train.py\n"},
            ):
                key = self.service.submit(Request(), **kwargs)
                self.assertEqual(
                    self.service.job(key)["workload_environment"]["path"], "training"
                )

    def test_local_submissions_use_the_workspace_default_not_laptop_packages(self):
        selected = capture(self.root, {"VIRTUAL_ENV": str(self.prefix)})
        self.service.catalogue.change(
            lambda state: state["workspaces"][self.fixture.ws].update(
                default_environment=selected
            )
        )
        with patch.dict(os.environ, {"VIRTUAL_ENV": "/laptop/environment"}):
            key = self.service.submit(Request(), argv=["python3", "train.py"])
        self.assertEqual(self.service.job(key)["workload_environment"], selected)

    def test_new_default_environment_is_shared_and_existing_packages_are_preserved(
        self,
    ):
        from slurm_atlas.jobs.environment import ensure_default, shell_activation

        home = self.root / "home/alice"
        home.mkdir(parents=True)

        def create(arguments, **kwargs):
            self.assertEqual(arguments[:3], [sys._base_executable, "-m", "venv"])
            venv.EnvBuilder(with_pip=False).create(arguments[3])
            return subprocess.CompletedProcess(arguments, 0)

        with patch(
            "slurm_atlas.jobs.environment.subprocess.run", side_effect=create
        ) as build:
            record = ensure_default(
                self.service.catalogue, self.fixture.ws, self.root, home
            )
            self.assertEqual(record["path"], "home/alice/venvs/default")
            marker = home / "venvs/default/user-package-marker"
            marker.write_text("installed")
            self.assertEqual(
                ensure_default(
                    self.service.catalogue, self.fixture.ws, self.root, home
                ),
                record,
            )
        build.assert_called_once()
        self.assertEqual(marker.read_text(), "installed")
        self.assertIn("VIRTUAL_ENV", shell_activation(self.root, record))

    def test_existing_workspace_without_default_policy_is_unchanged(self):
        from slurm_atlas.jobs.environment import ensure_default

        self.service.catalogue.change(
            lambda state: state["workspaces"][self.fixture.ws].pop("environment_policy")
        )
        with patch("slurm_atlas.jobs.environment.subprocess.run") as build:
            self.assertIsNone(
                ensure_default(
                    self.service.catalogue,
                    self.fixture.ws,
                    self.root,
                    self.root / "home",
                )
            )
        build.assert_not_called()

    def test_laptop_environment_is_not_forwarded(self):
        with patch.dict(os.environ, {"VIRTUAL_ENV": "/laptop/environment"}):
            key = self.service.submit(Request(), argv=["python3", "train.py"])
        self.assertIsNone(self.service.job(key)["workload_environment"])

    def test_invalid_active_host_environment_fails_before_submission(self):
        self.service.config["remote_host"] = "host"
        with (
            patch.dict(os.environ, {"VIRTUAL_ENV": "/ephemeral/environment"}),
            patch("slurm_atlas.jobs.service.Path.cwd", return_value=self.root),
        ):
            with self.assertRaisesRegex(AtlasError, "shared workspace"):
                self.service.submit(Request(), argv=["python3", "train.py"])
        self.fixture.core.submit.assert_not_called()
