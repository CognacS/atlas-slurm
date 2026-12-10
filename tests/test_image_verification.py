"""Canonical CRI aliases must not confuse candidate image publication."""

import copy
import unittest

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.backend.images import probe_reference

D = "sha256:" + "a" * 64
E = "sha256:" + "b" * 64
IMAGE = "registry.example:5000/project/new-candidate:build"
RUN = "probe-run"


def snapshot(reported=None):
    return {
        "status": {
            "k8s": {
                "job": {
                    "spec": {
                        "template": {
                            "spec": {
                                "containers": [{"name": "primary", "image": IMAGE}]
                            }
                        }
                    }
                },
                "pods": [
                    {
                        "metadata": {"labels": {"dhcore/run": RUN}},
                        "spec": {"containers": [{"name": "primary", "image": IMAGE}]},
                        "status": {
                            "containerStatuses": [
                                {
                                    "name": "primary",
                                    "image": "registry.example:5000/project/older:tag",
                                    "imageID": reported
                                    or "registry.example:5000/project/older@" + D,
                                }
                            ]
                        },
                    }
                ],
            }
        }
    }


class ImageVerificationTests(unittest.TestCase):
    def test_identical_contents_under_older_alias_bind_to_requested_repository(self):
        self.assertEqual(
            probe_reference(snapshot(), IMAGE, RUN),
            "registry.example:5000/project/new-candidate@" + D,
        )

    def test_same_repository_and_docker_pullable_prefix_are_supported(self):
        value = "docker-pullable://registry.example:5000/project/new-candidate@" + D
        self.assertEqual(
            probe_reference(snapshot(value), IMAGE, RUN),
            "registry.example:5000/project/new-candidate@" + D,
        )

    def test_other_run_or_wrong_requested_pod_image_is_rejected(self):
        for change in ("run", "image", "container"):
            data = snapshot()
            pod = data["status"]["k8s"]["pods"][0]
            if change == "run":
                pod["metadata"]["labels"]["dhcore/run"] = "other"
            if change == "image":
                pod["spec"]["containers"][0]["image"] = "registry.example/other:tag"
            if change == "container":
                pod["status"]["containerStatuses"][0]["name"] = "sidecar"
            with self.assertRaises(AtlasError):
                probe_reference(data, IMAGE, RUN)

    def test_sidecar_digest_does_not_override_primary(self):
        data = snapshot()
        pod = data["status"]["k8s"]["pods"][0]
        pod["status"]["containerStatuses"].append(
            {"name": "sidecar", "imageID": "registry.example/sidecar@" + E}
        )
        self.assertTrue(probe_reference(data, IMAGE, RUN).endswith("@" + D))

    def test_bare_config_hash_and_malformed_digests_are_not_manifest_proof(self):
        for value in (
            D,
            "containerd://" + D,
            "repo@sha256:abc",
            "repo@" + D + " trailing",
        ):
            with self.subTest(value=value), self.assertRaises(AtlasError):
                probe_reference(snapshot(value), IMAGE, RUN)

    def test_conflicting_attempt_digests_are_rejected(self):
        data = snapshot()
        other = copy.deepcopy(data["status"]["k8s"]["pods"][0])
        other["status"]["containerStatuses"][0]["imageID"] = (
            "registry.example/other@" + E
        )
        data["status"]["k8s"]["pods"].append(other)
        with self.assertRaisesRegex(AtlasError, "unambiguous"):
            probe_reference(data, IMAGE, RUN)

    def test_declared_job_image_must_match_requested_candidate(self):
        data = snapshot()
        data["status"]["k8s"]["job"]["spec"]["template"]["spec"]["containers"][0][
            "image"
        ] = "wrong"
        with self.assertRaises(AtlasError):
            probe_reference(data, IMAGE, RUN)

    def test_pinned_input_cannot_change_digest(self):
        requested = "registry.example/project/new-candidate@" + E
        data = snapshot()
        data["status"]["k8s"]["job"]["spec"]["template"]["spec"]["containers"][0][
            "image"
        ] = requested
        data["status"]["k8s"]["pods"][0]["spec"]["containers"][0]["image"] = requested
        with self.assertRaisesRegex(AtlasError, "does not match"):
            probe_reference(data, requested, RUN)


class BuildPublicationTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import Mock
        from slurm_atlas.jobs.service import Service
        from test_core import MemoryObjects

        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.dockerfile = self.root / "Dockerfile"
        self.dockerfile.write_text("FROM example/base\nUSER 1000\n")
        self.objects = MemoryObjects()
        self.objects.bucket, self.objects.prefix = "bucket", "prefix"
        self.core = Mock()
        self.core.objects.return_value = self.objects
        self.core.profiles.return_value = [
            {"id": "cpu", "resources": {"limits": {}, "requests": {}}}
        ]
        artifact = SimpleNamespace(
            spec=SimpleNamespace(path="s3://bucket/context.zip"), key="context"
        )
        self.core.project.return_value.log_artifact.return_value = artifact
        function = self.core.project.return_value.new_function.return_value
        function.key = "function"
        function.spec.image = IMAGE
        build = function.run.return_value
        build.id = "build-run"
        build.to_dict.return_value = {
            "status": {"outputs": {"image": "registry-record"}}
        }
        probe = Mock(id=RUN)
        probe.to_dict.return_value = snapshot()
        self.core.submit.return_value = probe, "probe-function"
        self.core.remove_image.return_value = {"requested": True}
        self.service = Service(self.core, {"project": "test"})
        self.candidate = "c" * 32
        self.marker = True

        def wait(run):
            if run.id == RUN and self.marker:
                self.objects.put("probes/" + self.candidate, b'{"ok":true}')

        self.core.wait.side_effect = wait

    def test_build_publishes_requested_repository_pinned_to_verified_content(self):
        from unittest.mock import patch

        with patch("slurm_atlas.jobs.service.identity", return_value=self.candidate):
            key, reference = self.service.build(self.root, self.dockerfile, "verified")
        self.assertEqual(key, self.candidate)
        self.assertEqual(reference, "registry.example:5000/project/new-candidate@" + D)
        image = self.service.catalogue.read()["images"]["verified"]
        self.assertEqual(image["current"], self.candidate)
        self.assertTrue(image["revisions"][key]["workspace_empty"])
        self.core.remove_image.assert_not_called()

    def test_native_completion_without_validation_marker_is_not_published(self):
        from unittest.mock import patch

        self.marker = False
        with patch("slurm_atlas.jobs.service.identity", return_value=self.candidate):
            with self.assertRaisesRegex(AtlasError, "did not confirm"):
                self.service.build(self.root, self.dockerfile, "verified")
        state = self.service.catalogue.read()
        self.assertNotIn("verified", state["images"])
        self.assertEqual(state["candidates"][self.candidate]["status"], "rejected")
        self.core.remove_image.assert_called_once()
