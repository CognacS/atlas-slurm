"""User-level startup, account isolation and stable SSH behavior."""

import copy
import shlex
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_remote_sessions as remote
import slurm_atlas.common.config as config
from slurm_atlas.cli.app import parser
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.ssh.access import register, slot
from slurm_atlas.hosts.environment import inputs, prepare as environment
from slurm_atlas.hosts.sessions import host_command, lookup
from slurm_atlas.hosts.user_home import location, prepare


class SimpleHostTests(unittest.TestCase):
    def setUp(self):
        self.fixture = remote.RemoteSessionTests(
            "test_host_uses_reserved_cpu_and_existing_shared_claim"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.core, self.service = self.fixture.core, self.fixture.service

    def test_second_user_can_use_same_host_name_in_a_separate_workspace(self):
        first = self.fixture.start()
        with patch.object(self.core, "get", return_value={"username": "bob"}):
            choices = {**config.read(), "workspace": "bob-workspace"}
            second = host_command(
                parser().parse_args(
                    [
                        "host",
                        "start",
                        "login",
                        "--claim",
                        "workspace",
                        "--server-image",
                        "login",
                    ]
                ),
                self.core,
                choices,
            )
            _, key, record = lookup(SimpleNamespace(name="login"), self.core, choices)
            self.assertEqual(key, second["id"])
            self.assertEqual(record["owner"], "bob")
            with self.assertRaises(AtlasError):
                lookup(SimpleNamespace(name=first["id"]), self.core, choices)
        self.assertNotEqual(first["id"], second["id"])

    def test_short_start_is_idempotent_and_uses_personal_workspace(self):
        from slurm_atlas.hosts.sessions import start

        requested_sizes = []

        def provision(core, project, key, size, record):
            requested_sizes.append(size)
            record(volume_pipeline="owner")
            return "session-rwx", "owner"

        def ready(args, core, choices):
            result = start(args, core, choices)
            self.service.catalogue.change(
                lambda s: s["hosts"][result["id"]].update(
                    state="READY", host_key=remote.PUBLIC
                )
            )
            return result

        original_get = self.core.get

        def native_get(path, **params):
            if path == "/api/auth":
                return original_get(path, **params)
            return {"status": {"state": "RUNNING"}}

        with (
            patch.object(self.core, "get", side_effect=native_get),
            patch(
                "slurm_atlas.hosts.environment.prepare", return_value=("login", "v1")
            ) as build,
            patch("slurm_atlas.storage.session.create_volume", side_effect=provision),
            patch("slurm_atlas.hosts.sessions.start", side_effect=ready),
            patch(
                "slurm_atlas.ssh.access.register",
                return_value={"ssh_alias": "atlas-test", "connect": "ssh atlas-test"},
            ) as ssh,
            patch(
                "slurm_atlas.ssh.latest.register",
                return_value={"alias": "atlas-test-lastint"},
            ) as latest,
        ):
            first = host_command(
                parser().parse_args(["host", "start"]), self.core, config.read()
            )
            second = host_command(
                parser().parse_args(["host", "start"]), self.core, config.read()
            )
        self.assertEqual(first, second)
        self.assertEqual(requested_sizes, [100 * 1024**3])
        self.assertEqual(build.call_count, 1)
        self.assertEqual(ssh.call_count, 2)
        self.assertEqual(latest.call_count, 2)
        self.assertEqual(first["interactive_ssh_alias"], "atlas-test-lastint")
        state = self.service.catalogue.read()
        personal = [
            w for w in state["workspaces"].values() if w["name"].startswith("user-")
        ]
        self.assertEqual(len(personal), 1)
        self.assertTrue(personal[0]["storage"]["persistent_home"])
        host = next(iter(state["hosts"].values()))
        self.assertFalse(host["vscode"])
        self.assertEqual(config.read()["revision"], "v1")

    def test_invalid_requests_do_not_build_or_create_hosts(self):
        for arguments in (
            ["--wait-timeout", "nan"],
            ["--session-volume", "0"],
            ["--claim", "claim", "--session-volume", "1G"],
        ):
            with (
                self.subTest(arguments=arguments),
                patch("slurm_atlas.hosts.environment.prepare") as build,
                self.assertRaises(AtlasError),
            ):
                host_command(
                    parser().parse_args(["host", "start", *arguments]),
                    self.core,
                    config.read(),
                )
            build.assert_not_called()

    def test_ssh_registration_is_stable_preserves_existing_config_and_avoids_other_accounts(
        self,
    ):
        first = self.fixture.start()
        self.service.catalogue.change(
            lambda s: s["hosts"][first["id"]].update(
                state="READY", host_key=remote.PUBLIC
            )
        )
        record = self.service.catalogue.read()["hosts"][first["id"]]
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch("slurm_atlas.ssh.access.Path.home", return_value=Path(temporary)),
        ):
            path = Path(temporary) / ".ssh/config"
            path.parent.mkdir()
            original = "ServerAliveInterval 23\nHost personal\n  HostName example.org\n"
            path.write_text(original)
            a = register(self.core, "test", first["id"], record)
            b = register(self.core, "test", first["id"], record)
            self.assertEqual(a, b)
            self.assertEqual(a["ssh_alias"], "atlas-test")
            self.assertEqual(path.read_text().count(a["include"]), 1)
            self.assertTrue(path.read_text().endswith(original))
            import subprocess

            parsed = subprocess.run(
                ["ssh", "-F", str(path), "-G", "personal"],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("serveraliveinterval 23", parsed.stdout)
            self.assertEqual(
                path.with_name("config.atlas-backup").read_text(), original
            )
            text = Path(a["ssh_config"]).read_text()
            self.assertIn("--host login", text)
            self.assertIn("--owner", text)
            self.assertNotIn(first["id"] + " --host", text)
            bob = {**record, "owner": "bob"}
            with patch.object(self.core, "get", return_value={"username": "bob"}):
                other = register(self.core, "test", first["id"], bob)
            self.assertNotEqual(other["ssh_alias"], a["ssh_alias"])
            self.assertNotEqual(other["ssh_config"], a["ssh_config"])

    def test_user_alias_is_not_overwritten(self):
        receipt = self.fixture.start()
        self.service.catalogue.change(
            lambda s: s["hosts"][receipt["id"]].update(
                state="READY", host_key=remote.PUBLIC
            )
        )
        record = self.service.catalogue.read()["hosts"][receipt["id"]]
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch("slurm_atlas.ssh.access.Path.home", return_value=Path(temporary)),
        ):
            path = Path(temporary) / ".ssh/config"
            path.parent.mkdir()
            path.write_text("Host atlas-test\n HostName existing\n")
            result = register(self.core, "test", receipt["id"], record)
            self.assertNotEqual(result["ssh_alias"], "atlas-test")
            self.assertIn("HostName existing", path.read_text())


class EnvironmentTests(unittest.TestCase):
    def test_recorded_host_capable_revision_is_not_rebuilt_by_a_new_recipe(self):
        from slurm_atlas.hosts.environment import prepare
        import test_commands

        fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        fixture.s.catalogue.change(
            lambda state: state["images"]["cpu"]["revisions"]["v1"].update(
                host_fingerprint="recorded-recipe"
            )
        )
        choices = {"project": "test", "image": "cpu", "revision": "v1"}
        with patch(
            "slurm_atlas.hosts.environment.inputs",
            side_effect=AssertionError("must reuse the exact pin"),
        ):
            self.assertEqual(prepare(fixture.core, choices), ("cpu", "v1"))

    def test_default_context_is_reproducible_and_pins_base(self):
        first = inputs()
        second = inputs()
        self.assertEqual(first, second)
        self.assertIn("FROM nvidia/cuda@sha256:", first[0])
        self.assertIn("openssh-server", first[0])
        self.assertIn("slurm_atlas.cli.app:main", first[1])
        for bad in ("image\nRUN injected", "image;echo bad", "image with spaces"):
            with self.assertRaises(AtlasError):
                inputs(bad)

    def test_host_recipe_validates_and_miniforge_pin_invalidates_cache(self):
        from slurm_atlas.backend.build import validate

        text, _, fingerprint = inputs()
        validate(text)
        validate(inputs("registry/custom@sha256:abc")[0])
        self.assertNotIn("host-legacy", text)
        self.assertNotIn("install-host-tools-legacy.sh", text)
        # Changing the copied image must invalidate the cached host, even when
        # the CUDA base and the Atlas Python dependencies remain unchanged.
        with tempfile.TemporaryDirectory() as temporary:
            package = Path(temporary)
            templates = package / "templates"
            templates.mkdir()
            source = Path(__file__).parents[1] / "src/slurm_atlas/templates"
            host = (source / "Dockerfile.host").read_text()
            self.assertIn("COPY --from=quay.io/condaforge/miniforge3@sha256:", host)
            changed = host.replace("miniforge3@sha256:", "miniforge3-updated@sha256:")
            (templates / "Dockerfile.host").write_text(changed)
            (templates / "Dockerfile.host-base").write_text(
                (source / "Dockerfile.host-base").read_text()
            )
            with patch("slurm_atlas.hosts.environment.files", return_value=package):
                self.assertNotEqual(inputs()[2], fingerprint)

    def test_stale_editable_metadata_fails_before_building_an_incomplete_image(self):
        with (
            patch(
                "slurm_atlas.hosts.environment.metadata.requires",
                return_value=["digitalhub==0.16.0"],
            ),
            self.assertRaisesRegex(AtlasError, "metadata is stale"),
        ):
            inputs()

    def test_cache_is_specific_to_revision_and_does_not_rebuild(self):
        service = Mock()
        state = {"images": {}}
        service.catalogue.read.side_effect = lambda: copy.deepcopy(state)
        service.catalogue.change.side_effect = lambda fn: fn(state)

        def build(root, dockerfile, name):
            self.assertTrue((Path(root) / "src/slurm_atlas/cli/app.py").is_file())
            state["images"][name] = {
                "current": "revision",
                "revisions": {"revision": {"image": "registry@sha256:example"}},
            }
            return "revision", "registry@sha256:example"

        service.build.side_effect = build
        with patch("slurm_atlas.hosts.environment.Service", return_value=service):
            choices = {"project": "test"}
            a = environment(Mock(), choices)
            b = environment(Mock(), choices)
        self.assertEqual(a, b)
        self.assertEqual(service.build.call_count, 1)
        self.assertEqual(choices["image"], "atlas-default")
        self.assertEqual(choices["revision"], "revision")

    def test_custom_environment_is_used_as_host_base_without_changing_compute_image(
        self,
    ):
        service = Mock()
        state = {
            "images": {
                "training": {
                    "current": "v1",
                    "revisions": {"v1": {"image": "registry/training@sha256:abc"}},
                }
            }
        }
        service.catalogue.read.side_effect = lambda: copy.deepcopy(state)
        service.catalogue.change.side_effect = lambda fn: fn(state)

        def build(root, dockerfile, name):
            self.assertIn(
                "FROM registry/training@sha256:abc", Path(dockerfile).read_text()
            )
            state["images"][name] = {
                "current": "host-v1",
                "revisions": {"host-v1": {"image": "host-image"}},
            }
            return "host-v1", "host-image"

        service.build.side_effect = build
        with patch("slurm_atlas.hosts.environment.Service", return_value=service):
            choices = {"project": "test", "image": "training"}
            name, revision = environment(Mock(), choices)
        self.assertTrue(name.startswith("atlas-host-"))
        self.assertEqual(revision, "host-v1")
        self.assertEqual(choices["image"], "training")
        self.assertEqual(choices["revision"], "v1")

    def test_custom_default_name_keeps_its_compute_revision(self):
        service = Mock()
        state = {
            "images": {
                "atlas-default": {
                    "current": "custom",
                    "revisions": {"custom": {"image": "registry/custom@sha256:abc"}},
                }
            }
        }
        service.catalogue.read.side_effect = lambda: copy.deepcopy(state)
        service.catalogue.change.side_effect = lambda fn: fn(state)

        def build(root, dockerfile, name):
            self.assertNotEqual(name, "atlas-default")
            self.assertIn(
                "FROM registry/custom@sha256:abc", Path(dockerfile).read_text()
            )
            state["images"][name] = {
                "current": "host",
                "revisions": {"host": {"image": "host-image"}},
            }
            return "host", "host-image"

        service.build.side_effect = build
        choices = {"project": "test", "image": "atlas-default"}
        with patch("slurm_atlas.hosts.environment.Service", return_value=service):
            environment(Mock(), choices)
        self.assertEqual(choices["image"], "atlas-default")
        self.assertEqual(choices["revision"], "custom")


class UserHomeTests(unittest.TestCase):
    def test_home_is_owner_specific_and_reuses_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            alice = prepare(temporary, location(temporary, "alice"))
            (alice / ".gitconfig").write_text("user config")
            self.assertEqual(prepare(temporary, location(temporary, "alice")), alice)
            self.assertEqual((alice / ".gitconfig").read_text(), "user config")
            self.assertNotEqual(
                location(temporary, "alice"), location(temporary, "bob")
            )
            with self.assertRaises(AtlasError):
                prepare(temporary, str(Path(temporary) / "../escape"))

    def test_different_servers_have_distinct_local_identity_slots(self):
        one = Mock()
        one.dh.get_credentials_and_config.return_value = {
            "DHCORE_ENDPOINT": "https://one"
        }
        two = Mock()
        two.dh.get_credentials_and_config.return_value = {
            "DHCORE_ENDPOINT": "https://two"
        }
        self.assertNotEqual(
            slot("project", "alice", core=one), slot("project", "alice", core=two)
        )


class SharedHomeExecutionTests(unittest.TestCase):
    def test_compute_processes_share_home_without_saving_sdk_credentials_there(self):
        import sys
        from test_core import MemoryObjects
        from slurm_atlas.storage.catalogue import Catalogue
        from slurm_atlas.jobs.runner import run
        from slurm_atlas.jobs.script import Request
        from slurm_atlas.storage.shared import prepare as prepare_workspace

        objects = MemoryObjects()
        catalogue = Catalogue(objects)
        catalogue.change(
            lambda state: state["images"].update({"environment": {"current": "v1"}})
        )
        workspace = catalogue.workspace("main", "environment", True)
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch("pathlib.Path.is_mount", return_value=True),
        ):
            root = Path(temporary) / "data"
            root.mkdir()
            storage = {
                "kind": "shared",
                "claim": "claim",
                "mount": temporary,
                "root": str(root),
                "verified": True,
            }
            prepare_workspace(storage, workspace, initialize=True)
            home = location(root, "alice")
            for key, program in (
                (
                    "one",
                    "from pathlib import Path; import os; h=Path.home(); assert str(h)==os.environ['HOME']; assert not Path(os.environ['DH_CONFIG']).is_relative_to(h); (h/'user-config').write_text('kept')",
                ),
                (
                    "two",
                    "from pathlib import Path; assert (Path.home()/'user-config').read_text()=='kept'",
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
                    patch("slurm_atlas.jobs.runner.emit"),
                ):
                    result = run(
                        {
                            "id": key,
                            "workspace": workspace,
                            "root": str(root),
                            "cwd": str(root),
                            "home": home,
                            "storage": storage,
                            "project": "test",
                            "request": Request().to_dict(),
                            "argv": [sys.executable, "-c", program],
                        }
                    )
                self.assertEqual(result, 0)
            self.assertEqual((Path(home) / "user-config").read_text(), "kept")
            self.assertFalse((Path(home) / ".dhcore.ini").exists())


class ShellIntegrationTests(unittest.TestCase):
    def test_fresh_vscode_shell_finds_commands_and_keeps_user_configuration(self):
        import subprocess
        from slurm_atlas.hosts.user_home import install_shell

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            private = root / "private host"
            shared = root / "workspace"
            home = shared / "home"
            home.mkdir(parents=True)
            binary = private / ".local/bin"
            binary.mkdir(parents=True)
            for name in ("atlas", "sbatch", "srun"):
                executable = binary / name
                executable.write_text("#!/bin/sh\nprintf '%s\\n' " + name + "\n")
                executable.chmod(0o700)
            original = "export USER_SETTING=preserved\n"
            (home / ".bashrc").write_text(original)
            install_shell(private, home, shared)
            install_shell(private, home, shared)
            contents = (home / ".bashrc").read_text()
            self.assertTrue(contents.endswith(original))
            self.assertEqual(contents.count("# Atlas host shell integration"), 1)
            self.assertEqual((home / ".bashrc.atlas-backup").read_text(), original)
            command = (
                'atlas; sbatch; srun; test "$USER_SETTING" = preserved; test "$DH_CONFIG" = '
                + shlex.quote(str(private / ".dhcore.ini"))
            )
            result = subprocess.run(
                ["/bin/bash", "--noprofile", "-ic", command],
                env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), ["atlas", "sbatch", "srun"])
            self.assertNotIn(
                "TOKEN", (private / ".config/slurm-atlas/shell.sh").read_text()
            )

    def test_shell_hook_survives_noninteractive_bashrc_early_return(self):
        import subprocess
        from slurm_atlas.hosts.user_home import install_shell

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home = root / "home"
            home.mkdir()
            (home / ".bashrc").write_text("case $- in *i*) ;; *) return ;; esac\n")
            install_shell(root / "private", home, root)
            result = subprocess.run(
                [
                    "/bin/bash",
                    "-c",
                    '. "$HOME/.bashrc"; test "$ATLAS_CONFIG_FILE" = '
                    + shlex.quote(
                        str(root / "private/.config/slurm-atlas/session.json")
                    ),
                ],
                env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
            )
            self.assertEqual(result.returncode, 0)

    def test_shell_configuration_symlinks_are_not_overwritten(self):
        from slurm_atlas.hosts.user_home import install_shell

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home = root / "home"
            home.mkdir()
            original = root / "custom"
            original.write_text("keep")
            (home / ".bashrc").symlink_to(original)
            with self.assertRaises(AtlasError):
                install_shell(root / "private", home, root)
            self.assertEqual(original.read_text(), "keep")
