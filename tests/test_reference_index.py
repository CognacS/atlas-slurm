"""Recent job references stay correct without repeatedly fetching all history."""

import copy
import hashlib
import io
import time
import unittest
import zipfile
from unittest.mock import patch

import test_commands
from slurm_atlas.common.bundle import runtime_archive, control_archive
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.ids import last_submitted, service_id
from slurm_atlas.storage.store import encoded

A, B, C = "a" * 32, "b" * 32, "c" * 32


class ReferenceIndexTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.service = self.fixture.s
        self.jobs = {
            A: {
                "owner": "alice@fbk.eu",
                "created": 100,
                "interactive": {"endpoint": {}},
                "state": "TIMEOUT",
                "native_id": "1" * 32,
            },
            B: {
                "owner": "alice@fbk.eu",
                "created": 200,
                "state": "COMPLETED",
                "native_id": "2" * 32,
            },
            C: {
                "owner": "bob@fbk.eu",
                "created": 300,
                "interactive": {"endpoint": {}},
                "state": "RUNNING",
            },
        }
        self.service.catalogue.change(
            lambda s: s["jobs"].update(copy.deepcopy(self.jobs))
        )

    def test_lastint_is_latest_owned_interactive_even_after_timeout(self):
        self.assertEqual(last_submitted(self.service), B)
        self.assertEqual(last_submitted(self.service, interactive=True), A)
        self.assertEqual(service_id(self.service, "@lastint"), A)

    def test_no_interactive_never_falls_back_to_batch_or_other_owner(self):
        self.service.catalogue.change(lambda s: s["jobs"].pop(A))
        with self.assertRaisesRegex(AtlasError, "No recorded interactive job"):
            service_id(self.service, "@lastint")

    def test_archives_are_migrated_once_and_legacy_additions_are_discovered(self):
        objects = self.service.objects
        objects.put("jobs/" + A + ".json", encoded(self.jobs[A]))
        self.service.catalogue.change(lambda s: s["jobs"].pop(A))
        self.assertEqual(service_id(self.service, "@lastint"), A)
        self.service._reference_snapshot = None
        original = objects.get
        reads = []

        def get(key):
            reads.append(key)
            return original(key)

        with patch.object(objects, "get", side_effect=get):
            self.assertEqual(service_id(self.service, "@lastint"), A)
        self.assertNotIn("jobs/" + A + ".json", reads)
        newer = {**self.jobs[A], "created": 400}
        objects.put("jobs/" + B + ".json", encoded(newer))
        self.service.catalogue.change(lambda s: s["jobs"].pop(B))
        self.service._reference_snapshot = None
        self.assertEqual(service_id(self.service, "@lastint"), B)

    def test_stale_live_intent_does_not_erase_archived_native_id_or_force_reloads(self):
        objects = self.service.objects
        objects.put("jobs/" + A + ".json", encoded(self.jobs[A]))
        self.service.catalogue.change(
            lambda state: state["jobs"][A].update(native_id=None)
        )
        self.assertEqual(service_id(self.service, "11111"), A)
        self.service._reference_snapshot = None
        original = objects.get
        reads = []

        def get(key):
            reads.append(key)
            return original(key)

        with patch.object(objects, "get", side_effect=get):
            self.assertEqual(service_id(self.service, "11111"), A)
        self.assertNotIn("jobs/" + A + ".json", reads)

    def test_uid_alias_prefixes_use_the_same_index(self):
        self.assertEqual(service_id(self.service, "11111"), A)


class DeterministicBundleTests(unittest.TestCase):
    def test_runtime_bytes_do_not_depend_on_wall_clock(self):
        versions = []
        for seconds in (0, 2):
            with patch(
                "zipfile.time.localtime",
                return_value=time.struct_time(
                    (2026, 12, 10, 12, 0, seconds, 3, 344, 0)
                ),
            ):
                versions.append(runtime_archive())
        self.assertEqual(versions[0], versions[1])
        self.assertEqual(
            hashlib.sha256(versions[0]).hexdigest(),
            hashlib.sha256(versions[1]).hexdigest(),
        )

    def test_control_package_includes_build_tools_but_not_runtime_only_bundle(self):
        with zipfile.ZipFile(io.BytesIO(control_archive())) as full:
            self.assertIn("slurm_atlas/backend/build.py", full.namelist())
            self.assertIn("slurm_atlas/templates/Dockerfile.host", full.namelist())
            self.assertIn(
                "slurm_atlas/templates/Dockerfile.host-legacy", full.namelist()
            )
            self.assertIn(
                "slurm_atlas/templates/install-host-tools-legacy.sh", full.namelist()
            )
        with zipfile.ZipFile(io.BytesIO(runtime_archive())) as runtime:
            self.assertNotIn("slurm_atlas/backend/build.py", runtime.namelist())
