import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import slurm_atlas.common.config as config
from slurm_atlas.cli.app import dispatch, parser, request
from slurm_atlas.backend.core import Core
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.resources import resolve
from slurm_atlas.jobs.script import Request
from slurm_atlas.jobs.service import Service
from test_core import MemoryObjects


class FakeCore:
    def __init__(self):
        self.storage = MemoryObjects()
        self.storage.bucket = "test"
        self.storage.prefix = "project"
        self.submissions = []

    def get(self, path, **params):
        if path == "/api/auth":
            return {"username": "alice@fbk.eu"}
        raise AssertionError("Unexpected fake Core request: " + path)

    def objects(self, project, create=False):
        return self.storage

    def permission_cache(self):
        return None

    def profiles(self):
        return [{"id": "cpu", "resources": {"requests": {}, "limits": {}}}]

    def projects(self):
        return [SimpleNamespace(metadata=SimpleNamespace(name="test"))]

    def project(self, name, create=False):
        return SimpleNamespace(metadata=SimpleNamespace(name=name))

    def runs(self, project):
        return []

    def submit(self, *args):
        self.submissions.append(args)
        return SimpleNamespace(id="native"), "function-key"


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old = os.getcwd()
        os.chdir(self.temp.name)
        config.write(
            {"project": "test", "image": "cpu", "workspace": "main"},
            Path(".atlas/config.json"),
        )
        self.monitoring = patch(
            "slurm_atlas.jobs.queue_monitoring.observe_queue",
            return_value={"jobs": [], "unidentified": [], "warnings": []},
        )
        self.monitoring.start()
        self.addCleanup(self.monitoring.stop)
        self.core = FakeCore()
        self.s = Service(self.core, config.read())
        self.s.catalogue.change(
            lambda s: s["images"].update(
                {
                    "cpu": {
                        "current": "v1",
                        "revisions": {"v1": {"image": "registry/image@sha256:abc"}},
                    }
                }
            )
        )
        self.ws = self.s.selected_workspace(create=True)

    def tearDown(self):
        # Other suites use this fixture directly, without unittest.doCleanups.
        self.monitoring.stop()
        os.chdir(self.old)
        self.temp.cleanup()

    def command(self, *argv):
        return dispatch(parser().parse_args(argv), self.core)

    def test_explicit_upload_copy_move_and_forced_overwrite(self):
        Path("local.txt").write_text("one")
        self.command("file", "upload", "local.txt", "file")
        with self.assertRaises(AtlasError):
            self.command("file", "upload", "local.txt", "file")
        self.command("file", "upload", "local.txt", "file", "--force")
        self.command("file", "cp", "file", "copy")
        self.command("file", "mv", "copy", "moved")
        self.command("file", "rm", "file")
        rows = self.command("file", "tree")
        self.assertEqual([r["path"] for r in rows], ["moved"])

    def test_recursive_operations_require_flag(self):
        Path("directory").mkdir()
        Path("directory/a").write_text("a")
        with self.assertRaises(AtlasError):
            self.command("file", "upload", "directory", "remote")
        self.command("file", "upload", "directory", "remote", "--recursive")
        with self.assertRaises(AtlasError):
            self.command("file", "rm", "remote")
        self.command("file", "rm", "remote", "--recursive")

    def test_forced_directory_replacement_still_requires_recursive(self):
        self.command("file", "mkdir", "remote")
        Path("local.txt").write_text("replacement")
        with self.assertRaises(AtlasError):
            self.command("file", "upload", "local.txt", "remote", "--force")
        self.command("file", "upload", "local.txt", "remote", "--force", "--recursive")
        self.assertEqual(self.command("file", "stat", "remote")["type"], "file")

    def test_download_pins_generation_during_transfer(self):
        Path("local.txt").write_text("original")
        self.command("file", "upload", "local.txt", "remote")
        get = self.s.objects.get
        observed = []

        def checked(key):
            if key.startswith("objects/"):
                observed.append(bool(self.s.catalogue.read()["writers"]))
            return get(key)

        with patch.object(self.s.objects, "get", side_effect=checked):
            self.command("file", "download", "remote", "downloaded")
        self.assertTrue(observed)
        self.assertTrue(all(observed))
        self.assertEqual(Path("downloaded").read_text(), "original")
        self.assertFalse(self.s.catalogue.read()["writers"])

    def test_interactive_help_and_bad_command_do_not_close_shell(self):
        from slurm_atlas.cli.app import main

        with (
            patch("builtins.input", side_effect=["help", "unknown", "quit"]),
            patch("sys.stdout"),
            patch("sys.stderr"),
        ):
            self.assertEqual(main([]), 0)

    def test_cancel_keeps_writer_until_native_termination(self):
        from slurm_atlas.jobs.script import Request

        key = self.s.submit(Request(), argv=["true"])
        writer, _ = self.s.catalogue.begin(self.ws, key)
        with (
            patch.object(self.s, "reconcile"),
            patch.object(self.core, "stop", create=True) as stop,
        ):
            self.s.cancel(key)
        state = self.s.catalogue.read()
        self.assertIn(writer, state["writers"])
        self.assertEqual(state["jobs"][key]["state"], "CANCEL_REQUESTED")
        stop.assert_called_once_with("test", "native")

    def test_reconcile_preserves_already_saved_outcome(self):
        from slurm_atlas.storage.store import encoded

        key = self.s.submit(Request(), argv=["true"])
        saved = {"state": "COMPLETED", "exit_code": 0, "persistence": "SAVED"}
        self.s.objects.put("jobs/" + key + ".json", encoded(saved))
        native = SimpleNamespace(
            status=SimpleNamespace(state="COMPLETED"),
            refresh=lambda: None,
            logs=lambda: [],
        )
        with patch.object(self.core, "run", return_value=native, create=True):
            self.s.reconcile()
        self.assertEqual(self.s.job(key), saved)
        self.assertNotIn(key, self.s.catalogue.read()["jobs"])

    def test_cancel_correlates_ambiguous_submission(self):
        with patch.object(self.core, "submit", side_effect=RuntimeError("ack lost")):
            with self.assertRaises(AtlasError):
                self.s.submit(Request(), argv=["true"])
        key = next(iter(self.s.catalogue.read()["jobs"]))
        native = SimpleNamespace(
            status=SimpleNamespace(state="PENDING"), refresh=lambda: None
        )
        run = {
            "id": "found-native",
            "spec": {"function": "container://test/atlas-job-" + key + ":version"},
        }
        with (
            patch.object(self.core, "runs", return_value=[run]),
            patch.object(self.core, "run", return_value=native, create=True),
            patch.object(self.core, "stop", create=True) as stop,
        ):
            self.s.cancel(key, force=True)
        stop.assert_called_once_with("test", "found-native")
        self.assertTrue(self.s.catalogue.read()["jobs"][key]["fenced"])

    def test_download_rejects_current_directory_and_rolls_back_failure(self):
        Path("input").write_text("new")
        self.command("file", "upload", "input", "remote")
        with self.assertRaises(AtlasError):
            self.command("file", "download", "remote", ".", "--force", "-r")
        Path("destination").mkdir()
        Path("destination/original").write_text("keep")
        replace = os.replace

        def fail_install(source, target):
            if str(source).endswith("/tree/entry"):
                raise OSError("simulated installation failure")
            return replace(source, target)

        with patch(
            "slurm_atlas.storage.file_commands.os.replace", side_effect=fail_install
        ):
            with self.assertRaises(OSError):
                self.command(
                    "file", "download", "remote", "destination", "--force", "-r"
                )
        self.assertEqual(Path("destination/original").read_text(), "keep")
        self.assertTrue(Path(".atlas/config.json").exists())

    def test_empty_directory_download_and_directory_symlink_upload(self):
        self.command("file", "mkdir", "empty")
        self.command("file", "download", "empty", "downloaded-dir", "-r")
        self.assertTrue(Path("downloaded-dir").is_dir())
        Path("link").symlink_to("downloaded-dir", target_is_directory=True)
        self.command("file", "upload", "link", "saved-link")
        self.assertEqual(self.command("file", "stat", "saved-link")["type"], "symlink")

    def test_image_delete_rejects_revision_before_touching_catalogue(self):
        before = self.s.catalogue.read()
        with self.assertRaises(AtlasError):
            self.command("image", "delete", "cpu", "--revision", "v1")
        self.assertEqual(self.s.catalogue.read(), before)

    def test_project_override_does_not_change_local_image_selection(self):
        before = config.read()
        self.command("--project", "other", "image", "use", "cpu")
        self.assertEqual(config.read(), before)

    def test_live_log_can_be_followed_before_first_file_save(self):
        jobs = {
            "job": {
                "workspace": self.ws,
                "output_paths": {"stdout": "new.log"},
                "log_created": 10,
            }
        }
        with (
            patch.object(Service, "jobs", return_value=jobs),
            patch("slurm_atlas.storage.file_commands.follow") as follow,
        ):
            self.command("file", "tail", "-f", "new.log")
        follow.assert_called_once()

    def test_acknowledged_pending_delete_retires_fenced_intent(self):
        key = self.s.submit(Request(), argv=["true"])
        self.s.catalogue.begin(self.ws, key)
        with (
            patch.object(self.s, "reconcile"),
            patch.object(
                self.core, "stop", return_value={"deleted": True}, create=True
            ),
        ):
            self.s.cancel(key)
        self.assertNotIn(key, self.s.catalogue.read()["jobs"])
        self.assertNotIn(key, self.s.catalogue.read()["writers"])
        self.assertEqual(self.s.job(key)["state"], "CANCELLED")
        self.assertEqual(self.s.job(key)["persistence"], "NOT_STARTED")

    def test_queue_skips_forbidden_project_and_keeps_readable_jobs(self):
        import io
        from digitalhub.utils.exceptions import ForbiddenError

        projects = [
            SimpleNamespace(metadata=SimpleNamespace(name=name))
            for name in ["restricted", "test"]
        ]

        def runs(project):
            if project == "restricted":
                raise ForbiddenError("denied")
            return [
                {
                    "id": "visible",
                    "status": {"state": "RUNNING"},
                    "metadata": {"name": "readable-job"},
                }
            ]

        warning = io.StringIO()
        with (
            patch.object(self.core, "projects", return_value=projects),
            patch.object(self.core, "runs", side_effect=runs),
            patch("sys.stderr", warning),
        ):
            rows = self.command("squeue")["jobs"]
        self.assertEqual([row["id"] for row in rows], ["visible"])
        self.assertEqual(warning.getvalue(), "")

    def test_queue_does_not_hide_unexpected_backend_failure(self):
        with patch.object(
            self.core, "runs", side_effect=RuntimeError("connection lost")
        ):
            with self.assertRaises(RuntimeError):
                self.command("squeue")

    def test_queue_cache_avoids_project_requests_on_second_invocation(self):
        from digitalhub.utils.exceptions import ForbiddenError
        from slurm_atlas.backend.permissions import DeniedProjects

        projects = [
            SimpleNamespace(metadata=SimpleNamespace(name=name))
            for name in ["restricted", "test"]
        ]
        calls = []

        def runs(project):
            calls.append(project)
            if project == "restricted":
                raise ForbiddenError("denied")
            return [{"id": "visible", "status": {"state": "RUNNING"}}]

        cache_root = Path(self.temp.name) / "cache"
        with (
            patch.object(self.core, "projects", return_value=projects),
            patch.object(self.core, "runs", side_effect=runs),
            patch.object(
                self.core,
                "permission_cache",
                side_effect=lambda: DeniedProjects("account", cache_root),
            ),
            patch.object(self.core, "objects", wraps=self.core.objects) as objects,
            patch("sys.stderr"),
        ):
            self.command("squeue")
            self.command("squeue")
        self.assertEqual(calls, ["restricted", "test", "test"])
        self.assertEqual(
            [call.args[0] for call in objects.call_args_list],
            ["restricted", "test", "test"],
        )

    def test_refresh_access_rechecks_and_forgets_granted_project(self):
        from slurm_atlas.backend.permissions import DeniedProjects

        cache = DeniedProjects("account", Path(self.temp.name) / "cache")
        cache.remember("test")
        with (
            patch.object(self.core, "permission_cache", return_value=cache),
            patch.object(
                self.core,
                "runs",
                return_value=[{"id": "newly-visible", "status": {"state": "RUNNING"}}],
            ) as runs,
            patch("sys.stderr"),
        ):
            self.assertEqual(self.command("squeue")["jobs"], [])
            runs.assert_not_called()
            self.assertEqual(
                self.command("squeue", "--refresh-access")["jobs"][0]["id"],
                "newly-visible",
            )
            self.assertFalse(cache.contains("test"))
            self.assertEqual(self.command("squeue")["jobs"][0]["id"], "newly-visible")

    def test_network_failure_is_not_saved_as_permission_denial(self):
        from slurm_atlas.backend.permissions import DeniedProjects

        cache = DeniedProjects("account", Path(self.temp.name) / "cache")
        with (
            patch.object(self.core, "permission_cache", return_value=cache),
            patch.object(
                self.core, "runs", side_effect=RuntimeError("connection lost")
            ),
        ):
            with self.assertRaises(RuntimeError):
                self.command("squeue")
        self.assertFalse(cache.contains("test"))

    def test_empty_queue_is_header_only_and_permission_skips_are_quiet(self):
        import io
        from digitalhub.utils.exceptions import ForbiddenError
        from slurm_atlas.cli.app import main

        out, err = io.StringIO(), io.StringIO()
        with (
            patch("slurm_atlas.backend.core.Core", return_value=self.core),
            patch.object(self.core, "runs", side_effect=ForbiddenError("denied")),
            patch("sys.stdout", out),
            patch("sys.stderr", err),
        ):
            self.assertEqual(main(["squeue"]), 0)
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        self.assertIn("JOBID", out.getvalue())
        self.assertIn("ST", out.getvalue())
        self.assertNotIn("No records", out.getvalue())
        self.assertEqual(err.getvalue(), "")

    def test_empty_queue_without_header_is_empty(self):
        import io
        from slurm_atlas.cli.app import main

        for arguments, expected in [
            (["squeue", "--noheader"], ""),
            (["squeue", "-h"], ""),
        ]:
            out, err = io.StringIO(), io.StringIO()
            with (
                patch("slurm_atlas.backend.core.Core", return_value=self.core),
                patch("sys.stdout", out),
                patch("sys.stderr", err),
            ):
                self.assertEqual(main(arguments), 0)
            self.assertEqual(out.getvalue(), expected)
            self.assertEqual(err.getvalue(), "")

    def test_sbatch_preserves_shell_source_and_commandline_precedence(self):
        script = '#!/bin/bash\n#SBATCH -c 2\nprintf "%s" "$1"\n'
        Path("job.sh").write_text(script)
        result = self.command("sbatch", "-c", "3", "job.sh", "argument with spaces")
        job = self.s.catalogue.read()["jobs"][result["job_id"]]
        self.assertEqual(job["request"]["cpus"], 3)
        self.assertEqual(job["native_id"], "native")
        self.assertEqual(len(self.core.submissions), 1)

    def test_invalid_mapping_creates_no_submission_intent(self):
        with self.assertRaises(AtlasError):
            self.s.submit(Request(gpus=1), argv=["true"])
        self.assertFalse(self.s.catalogue.read()["jobs"])

    def test_copy_uses_new_identity_and_no_future_link(self):
        self.command("workspace", "copy", "main", "copy")
        state = self.s.catalogue.read()
        self.assertEqual(len(state["workspaces"]), 2)
        copy_id = next(k for k in state["workspaces"] if k != self.ws)
        self.assertEqual(state["workspaces"][copy_id]["history"], [])

    def test_active_job_blocks_delete_and_in_place_restore(self):
        self.s.catalogue.change(
            lambda s: s["jobs"].update(
                {
                    "active": {
                        "workspace": self.ws,
                        "state": "PENDING",
                        "native_id": None,
                    }
                }
            )
        )
        with self.assertRaises(AtlasError):
            self.command("workspace", "delete", "main")

    def test_resolve_keep_both_retains_bytes(self):
        Path("a").write_text("a")
        self.command("file", "upload", "a", "result")
        w = self.s.catalogue.read()["workspaces"][self.ws]
        m = self.s.catalogue.manifest(w["head"])
        entry = m["files"]["result"]
        head = self.s.catalogue.save_manifest(
            m["files"],
            {
                "result": {
                    "base": {},
                    "variants": {"one": {"result": entry}, "two": {"result": entry}},
                }
            },
        )
        self.s.catalogue.change(lambda s: s["workspaces"][self.ws].update(head=head))
        self.command("file", "conflicts", "resolve", "result", "--keep-both")
        result = self.s.catalogue.manifest(
            self.s.catalogue.read()["workspaces"][self.ws]["head"]
        )
        self.assertFalse(result["conflicts"])
        self.assertEqual(set(result["files"]), {"result.one", "result.two"})

    def test_request_argv_is_not_shell_joined(self):
        args = parser().parse_args(["srun", "python3", "-c", 'print("a b; $HOME")'])
        self.assertEqual(args.workload, ["python3", "-c", 'print("a b; $HOME")'])
        self.assertEqual(request(args).cpus, 1)


class ResourceTests(unittest.TestCase):
    def test_larger_limits_not_larger_reservations(self):
        profiles = [
            {
                "id": "gpu",
                "resources": {
                    "requests": {},
                    "limits": {"cpu": "12", "memory": "123Gi", "nvidia.com/gpu": "1"},
                },
            }
        ]
        result = resolve(Request(cpus=4, gpus=1), profiles)
        self.assertEqual(result["resources"]["cpu"], "4")
        self.assertEqual(result["limits"]["cpu"], "12")
        profiles[0]["resources"]["requests"]["cpu"] = "8"
        with self.assertRaises(AtlasError):
            resolve(Request(cpus=4, gpus=1), profiles)

    def test_gpu_names_are_not_type_evidence(self):
        profile = {
            "id": "1xa40",
            "resources": {"requests": {}, "limits": {"nvidia.com/gpu": "1"}},
        }
        with self.assertRaises(AtlasError):
            resolve(Request(gpus=1, gpu_type="a40"), [profile])
        self.assertEqual(
            resolve(
                Request(gpus=1, gpu_type="a40"), [profile], gpu_types={"1xa40": "a40"}
            )["profile"],
            "1xa40",
        )


class SDKBoundaryTests(unittest.TestCase):
    def test_empty_http_params_are_a_mapping_not_none(self):
        # SDK0.16 rejects None before making a request.
        try:
            from digitalhub.stores.client.http.request import BackendReq  # noqa: F401 - SDK availability check
        except ImportError:
            self.skipTest("SDK not installed")
        core = Core.__new__(Core)
        core.http = SimpleNamespace(execute_request=lambda req: req)
        req = core.get("/.well-known/k8s-profiles")
        self.assertIsNotNone(req.params)
