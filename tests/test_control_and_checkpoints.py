"""Behavioral checks for cached control, request scope and retained checkpoints."""

import base64
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from slurm_atlas.backend.context import scoped
from slurm_atlas.common.bundle import control_archive
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.hosts import control
from slurm_atlas.storage.checkpoints import record, retained, heads, image_pins


class ContextTests(unittest.TestCase):
    def test_identity_is_reused_only_inside_one_request_and_copies_are_isolated(self):
        core = Mock()
        core.get.return_value = {"username": "alice", "roles": []}
        first = scoped(core)
        first.get("/api/auth")["roles"].append("changed")
        self.assertEqual(first.get("/api/auth")["roles"], [])
        core.get.assert_called_once()
        self.assertIs(scoped(first), first)
        scoped(core).get("/api/auth")
        self.assertEqual(core.get.call_count, 2)
        first.get("/api/v1/-/project/runs/job")
        first.get("/api/v1/-/project/runs/job")
        self.assertEqual(core.get.call_count, 4)


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.state = {
            "workspaces": {"w": {"policy": {"versions": 4, "archive_interval": 10}}}
        }

    def point(self, key, time, complete=True):
        return {
            "id": key,
            "head": "manifest-" + key,
            "time": time,
            "complete": complete,
            "image_ref": "image-" + key,
            "host_ref": "host-" + key,
        }

    def test_partial_save_never_displaces_complete_point_or_its_image_pins(self):
        record(self.state, "w", self.point("first", 0))
        record(self.state, "w", self.point("partial", 20, False))
        saved = self.state["workspaces"]["w"]
        self.assertEqual([p["id"] for p in retained(saved)], ["first"])
        self.assertIn("manifest-first", heads(self.state))
        self.assertIn("image-first", image_pins(self.state))
        self.assertIn("manifest-partial", heads(self.state))
        self.assertEqual(len(retained(saved, True)), 2)

    def test_four_means_latest_complete_plus_three_historical_points(self):
        for number in range(7):
            record(self.state, "w", self.point(str(number), number * 10))
        self.assertEqual(
            [p["id"] for p in retained(self.state["workspaces"]["w"])],
            ["6", "5", "4", "3"],
        )

    def test_daily_threshold_and_disabled_history_still_keep_latest_complete(self):
        record(self.state, "w", self.point("a", 0))
        record(self.state, "w", self.point("b", 9))
        self.assertEqual(len(retained(self.state["workspaces"]["w"])), 1)
        record(self.state, "w", self.point("c", 10))
        saved = self.state["workspaces"]["w"]
        self.assertEqual([p["id"] for p in retained(saved)], ["c", "b"])
        saved["policy"]["archive_enabled"] = False
        record(self.state, "w", self.point("d", 30))
        self.assertEqual([p["id"] for p in retained(saved)], ["d", "b"])

    def test_in_progress_recovery_keeps_selected_head_and_image_alive(self):
        self.state["workspaces"]["w"]["recovery"] = {
            "state": "RESTORING",
            "checkpoint": self.point("old", 0),
        }
        self.assertIn("manifest-old", heads(self.state))
        self.assertIn("image-old", image_pins(self.state))


class ControlTests(unittest.TestCase):
    def test_only_explicit_cache_miss_retries_and_secrets_stay_off_argv(self):
        @contextmanager
        def tunnel(*args):
            yield 12345

        with (
            patch("slurm_atlas.ssh.transport.proxy_tunnel", tunnel),
            patch(
                "slurm_atlas.hosts.sessions.connection_files",
                return_value=(["ssh", "-F", "private"], "host"),
            ),
            patch(
                "slurm_atlas.hosts.control.subprocess.run",
                side_effect=[
                    subprocess.CompletedProcess([], 78, b'{"need_code":true}'),
                    subprocess.CompletedProcess([], 0, b'{"result":{"ok":true}}'),
                ],
            ) as run,
        ):
            self.assertEqual(
                control.call(
                    Mock(),
                    "p",
                    "k",
                    {"native_id": "n"},
                    "monitoring",
                    {"cookie": "secret-test-cookie"},
                ),
                {"ok": True},
            )
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertNotIn("secret-test-cookie", repr(call.args))
            self.assertIn(b"secret-test-cookie", call.kwargs["input"])
        self.assertNotIn("code", json.loads(run.call_args_list[0].kwargs["input"]))
        self.assertIn("code", json.loads(run.call_args_list[1].kwargs["input"]))

    def test_lost_acknowledgement_is_never_replayed(self):
        @contextmanager
        def tunnel(*args):
            yield 12345

        with (
            patch("slurm_atlas.ssh.transport.proxy_tunnel", tunnel),
            patch(
                "slurm_atlas.hosts.sessions.connection_files",
                return_value=(["ssh"], "host"),
            ),
            patch(
                "slurm_atlas.hosts.control.subprocess.run",
                return_value=subprocess.CompletedProcess([], 1, b"not-json"),
            ) as run,
        ):
            with self.assertRaisesRegex(AtlasError, "not acknowledged"):
                control.call(Mock(), "p", "k", {"native_id": "n"}, "update", {})
        run.assert_called_once()

    def test_actual_bootstrap_installs_once_and_reuses_coherent_cached_package(self):
        archive = control_archive()
        digest = hashlib.sha256(archive).hexdigest()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            wrapper = root / ".local/bin/atlas"
            wrapper.parent.mkdir(parents=True)
            wrapper.write_text('#!/bin/sh\nexec python -m slurm_atlas "$@"\n')
            prelude = (
                "import pwd, types; pwd.getpwuid=lambda uid: types.SimpleNamespace(pw_dir="
                + repr(temporary)
                + ")\n"
            )
            payload = {
                "protocol": 1,
                "digest": digest,
                "requirements": sorted(
                    r
                    for r in control.metadata.requires("slurm-atlas") or []
                    if "extra ==" not in r
                ),
                "action": "update",
                "request": {},
            }

            def run():
                return subprocess.run(
                    [sys.executable, "-I", "-c", prelude + control.BOOTSTRAP],
                    input=json.dumps(payload).encode(),
                    capture_output=True,
                    timeout=15,
                )

            miss = run()
            self.assertEqual(miss.returncode, 78, miss.stderr)
            payload["code"] = base64.b64encode(archive).decode()
            installed = run()
            self.assertEqual(installed.returncode, 0, installed.stderr)
            self.assertIn(digest, wrapper.read_text())
            del payload["code"]
            cached = run()
            self.assertEqual(cached.returncode, 0, cached.stderr)
            self.assertEqual(json.loads(cached.stdout), json.loads(installed.stdout))
            # Moving desktop login extras into default dependencies must not
            # require rebuilding an otherwise compatible running host.
            payload["requirements"].extend(
                ["playwright>=1.49,<2", "keyring>=25.6,<26", "filelock>=3.16,<4"]
            )
            self.assertEqual(run().returncode, 0)
            payload["requirements"].append("digitalhub==999.0")
            incompatible = run()
            self.assertNotEqual(incompatible.returncode, 0)
            self.assertIn("Host dependencies differ", incompatible.stdout.decode())
            self.assertEqual(
                len(list((root / ".local/lib/slurm-atlas-control").iterdir())), 1
            )
