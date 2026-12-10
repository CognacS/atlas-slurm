import base64
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from slurm_atlas.backend.permissions import DeniedProjects, credential_scope, DENIAL_TTL


def token(subject, issuer="issuer", expiry=100):
    payload = (
        base64.urlsafe_b64encode(
            json.dumps({"sub": subject, "iss": issuer, "exp": expiry}).encode()
        )
        .decode()
        .rstrip("=")
    )
    return "header." + payload + ".signature"


class PermissionCacheTests(unittest.TestCase):
    def test_denial_persists_but_expires_and_can_be_forgotten(self):
        with tempfile.TemporaryDirectory() as root:
            now = [1000]
            first = DeniedProjects("account", root, lambda: now[0])
            first.remember("project")
            second = DeniedProjects("account", root, lambda: now[0])
            self.assertTrue(second.contains("project"))
            self.assertEqual(second.path("project").stat().st_mode & 0o777, 0o600)
            now[0] += DENIAL_TTL
            self.assertFalse(second.contains("project"))
            second.remember("project")
            second.forget("project")
            self.assertFalse(first.contains("project"))

    def test_corrupt_or_unwritable_cache_does_not_break_inspection(self):
        with tempfile.TemporaryDirectory() as root:
            cache = DeniedProjects("account", root)
            cache.directory.mkdir()
            cache.path("project").write_text("not JSON")
            self.assertFalse(cache.contains("project"))
            with patch(
                "slurm_atlas.backend.permissions.tempfile.mkstemp",
                side_effect=OSError("readonly"),
            ):
                cache.remember("project")
            self.assertFalse(cache.contains("project"))
            cache.path("project").write_text("[]")
            self.assertFalse(cache.contains("project"))

    def test_account_server_and_profile_are_isolated_across_token_refresh(self):
        config = {
            "DHCORE_ENDPOINT": "https://core-a",
            "DHCORE_ACCESS_TOKEN": token("alice"),
        }
        alice = credential_scope(config, "profile")
        refreshed = credential_scope(
            {**config, "DHCORE_ACCESS_TOKEN": token("alice", expiry=200)}, "profile"
        )
        self.assertEqual(alice, refreshed)
        self.assertNotEqual(
            alice,
            credential_scope(
                {**config, "DHCORE_ACCESS_TOKEN": token("bob")}, "profile"
            ),
        )
        self.assertNotEqual(
            alice,
            credential_scope(
                {**config, "DHCORE_ENDPOINT": "https://core-b"}, "profile"
            ),
        )
        self.assertNotEqual(alice, credential_scope(config, "other-profile"))
        with tempfile.TemporaryDirectory() as root:
            DeniedProjects(alice, root).remember("project")
            self.assertFalse(
                DeniedProjects(
                    credential_scope(config, "other-profile"), root
                ).contains("project")
            )
            saved = "".join(p.read_text() for p in Path(root).rglob("*.json"))
            self.assertNotIn(config["DHCORE_ACCESS_TOKEN"], saved)
            self.assertNotIn("alice", saved)

    def test_partial_run_results_are_not_hidden_by_cached_denial(self):
        import io
        from types import SimpleNamespace
        from digitalhub.utils.exceptions import ForbiddenError
        from slurm_atlas.jobs.inspection import accessible_runs

        def partial(_):
            yield {"id": "readable-first-page"}
            raise ForbiddenError("later page denied")

        with tempfile.TemporaryDirectory() as root:
            cache = DeniedProjects("account", root)
            cache.remember("project")
            with patch("sys.stderr", io.StringIO()):
                rows = list(
                    accessible_runs(SimpleNamespace(runs=partial), "project", cache)
                )
            self.assertEqual(rows, [{"id": "readable-first-page"}])
            self.assertFalse(cache.contains("project"))

    def test_unidentified_sessions_do_not_reuse_cache(self):
        self.assertIsNone(credential_scope({"DHCORE_ENDPOINT": "https://core"}, None))
        first = credential_scope(
            {"DHCORE_ENDPOINT": "https://core", "DHCORE_ACCESS_TOKEN": "opaque-a"}, None
        )
        second = credential_scope(
            {"DHCORE_ENDPOINT": "https://core", "DHCORE_ACCESS_TOKEN": "opaque-b"}, None
        )
        self.assertNotEqual(first, second)
