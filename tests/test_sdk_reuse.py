"""Behavioral checks at the reused SDK pagination and transfer boundaries."""

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from slurm_atlas.backend.core import Core
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.inspection import accessible_runs
from slurm_atlas.storage.store import S3Objects
from slurm_atlas.storage.catalogue import Catalogue
from test_core import MemoryObjects


class SDKPaginationTests(unittest.TestCase):
    def core(self, responses):
        requests = []
        responses = iter(responses)

        def execute(request):
            requests.append(request)
            response = next(responses)
            if isinstance(response, Exception):
                raise response
            return response

        core = Core.__new__(Core)
        core.http = SimpleNamespace(execute_request=execute)
        return core, requests

    def test_all_pages_keep_native_fields_sort_and_authentication(self):
        rows = [
            {"id": "one", "status": {"k8s": {"vendor_field": "kept"}}},
            {"id": "two", "spec": {"unknown_runtime_option": True}},
        ]
        core, requests = self.core(
            [{"content": [row], "totalPages": 2} for row in rows]
        )
        self.assertEqual(list(core.runs("project")), rows)
        self.assertEqual([r.params["page"] for r in requests], [0, 1])
        for request in requests:
            self.assertEqual(request.api, "/api/v1/-/project/runs")
            self.assertEqual(request.params["sort"], "created,desc")
            self.assertEqual(request.params["size"], 100)
            self.assertTrue(request.authenticate)
            self.assertEqual(request.timeout, 30)

    def test_later_denial_preserves_results_and_does_not_cache_project(self):
        from digitalhub.utils.exceptions import ForbiddenError

        core, requests = self.core(
            [
                {"content": [{"id": "readable"}], "totalPages": 2},
                ForbiddenError("later page denied"),
            ]
        )
        cache_calls = []
        cache = SimpleNamespace(
            forget=lambda name: cache_calls.append(("forget", name)),
            remember=lambda name: cache_calls.append(("remember", name)),
        )
        self.assertEqual(
            list(accessible_runs(core, "project", cache, quiet=True)),
            [{"id": "readable"}],
        )
        self.assertEqual(len(requests), 2)
        self.assertNotIn(("remember", "project"), cache_calls)

    def test_empty_page_stops_without_an_extra_request(self):
        core, requests = self.core([{"content": [], "totalPages": 20}])
        self.assertEqual(list(core.runs("project")), [])
        self.assertEqual(len(requests), 1)

    def test_network_failure_is_not_an_empty_queue(self):
        core, _ = self.core([OSError("connection lost")])
        with self.assertRaises(OSError):
            list(accessible_runs(core, "project", quiet=True))


class ManagedBlobTests(unittest.TestCase):
    def setUp(self):
        import boto3
        from botocore.stub import Stubber
        from botocore.config import Config

        self.client = boto3.client(
            "s3",
            aws_access_key_id="testing",
            aws_secret_access_key="testing",
            region_name="us-east-1",
            endpoint_url="https://storage.invalid",
            config=Config(request_checksum_calculation="when_required"),
        )
        self.stub = Stubber(self.client)
        self.stub.activate()
        self.addCleanup(self.stub.deactivate)
        self.store = S3Objects(self.client, "bucket", "prefix")

    def test_multipart_upload_finishes_before_returning(self):
        from boto3.s3.transfer import TransferConfig
        from botocore.stub import ANY

        # Real managed transfer, tiny local fixture, and stubbed S3 responses.
        # Single-threaded execution keeps protocol ordering deterministic.
        config = TransferConfig(
            multipart_threshold=5 * 1024**2,
            multipart_chunksize=5 * 1024**2,
            use_threads=False,
        )
        upload = self.client.upload_file
        expected = {"Bucket": "bucket", "Key": "prefix/objects/new"}
        self.stub.add_response(
            "create_multipart_upload", {"UploadId": "upload"}, expected
        )
        for number in (1, 2):
            self.stub.add_response(
                "upload_part",
                {"ETag": str(number)},
                {**expected, "UploadId": "upload", "PartNumber": number, "Body": ANY},
            )
        self.stub.add_response(
            "complete_multipart_upload",
            {"ETag": "completed"},
            {
                **expected,
                "UploadId": "upload",
                "MultipartUpload": {
                    "Parts": [
                        {"PartNumber": 1, "ETag": "1"},
                        {"PartNumber": 2, "ETag": "2"},
                    ]
                },
            },
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "checkpoint"
            with path.open("wb") as stream:
                stream.truncate(6 * 1024**2)
            with patch.object(
                self.client,
                "upload_file",
                side_effect=lambda *args: upload(*args, Config=config),
            ):
                self.store.upload_blob("objects/new", path)
        self.stub.assert_no_pending_responses()

    def test_failed_multipart_upload_aborts_and_sanitizes_error(self):
        from boto3.s3.transfer import TransferConfig
        from botocore.stub import ANY

        config = TransferConfig(multipart_threshold=1, use_threads=False)
        upload = self.client.upload_file
        expected = {"Bucket": "bucket", "Key": "prefix/objects/new"}
        self.stub.add_response(
            "create_multipart_upload", {"UploadId": "upload"}, expected
        )
        self.stub.add_client_error(
            "upload_part",
            "AccessDenied",
            service_message="private backend diagnostic",
            http_status_code=403,
            expected_params={
                **expected,
                "UploadId": "upload",
                "PartNumber": 1,
                "Body": ANY,
            },
        )
        self.stub.add_response(
            "abort_multipart_upload", {}, {**expected, "UploadId": "upload"}
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "checkpoint"
            path.write_bytes(b"data")
            with patch.object(
                self.client,
                "upload_file",
                side_effect=lambda *args: upload(*args, Config=config),
            ):
                with self.assertRaises(AtlasError) as caught:
                    self.store.upload_blob("objects/new", path)
        self.assertNotIn("private backend", str(caught.exception))
        self.stub.assert_no_pending_responses()

    def test_general_file_creation_remains_conditional(self):
        from botocore.stub import ANY
        from slurm_atlas.common.errors import ConcurrentUpdate

        self.stub.add_client_error(
            "put_object",
            "PreconditionFailed",
            http_status_code=412,
            expected_params={
                "Bucket": "bucket",
                "Key": "prefix/existing",
                "Body": ANY,
                "IfNoneMatch": "*",
            },
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "file"
            path.write_bytes(b"replacement")
            with self.assertRaises(ConcurrentUpdate):
                self.store.put_file("existing", path)


class BlobPublicationTests(unittest.TestCase):
    def test_upload_is_pinned_before_transfer_and_published_only_after_success(self):
        objects = MemoryObjects()
        catalogue = Catalogue(objects)
        catalogue.change(
            lambda s: s["images"].update({"image": {"current": "v1", "revisions": {}}})
        )
        workspace = catalogue.workspace("main", "image", True)
        writer, head = catalogue.begin(workspace)
        attempts = []

        def upload(key, path):
            state = catalogue.read()
            self.assertIn(key, state["writers"][writer]["candidates"])
            self.assertNotIn("digest", state["blobs"])
            self.assertEqual(state["workspaces"][workspace]["head"], head)
            attempts.append(key)
            if len(attempts) == 1:
                raise AtlasError("transfer failed")
            objects.put(key, path.read_bytes())

        objects.upload_blob = upload
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "content"
            path.write_bytes(b"checkpoint")
            with self.assertRaises(AtlasError):
                catalogue.blob(writer, "digest", path)
            self.assertNotIn("digest", catalogue.read()["blobs"])
            key = catalogue.blob(writer, "digest", path)
            self.assertEqual(catalogue.blob(writer, "digest", path), key)
        self.assertNotEqual(*attempts)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(catalogue.read()["blobs"]["digest"], key)
        self.assertEqual(objects.get(key)[0], b"checkpoint")
