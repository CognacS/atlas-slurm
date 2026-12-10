import io
import unittest
from slurm_atlas.common.errors import AtlasError, ConcurrentUpdate
from slurm_atlas.storage.store import S3Objects


class S3BoundaryTests(unittest.TestCase):
    def setUp(self):
        try:
            import boto3
            from botocore.stub import Stubber
        except ImportError:
            self.skipTest("boto3 required")
        self.client = boto3.client(
            "s3",
            aws_access_key_id="testing",
            aws_secret_access_key="testing",
            region_name="us-east-1",
            endpoint_url="https://storage.invalid",
        )
        self.stub = Stubber(self.client)
        self.stub.activate()
        self.addCleanup(self.stub.deactivate)
        self.store = S3Objects(self.client, "bucket", "prefix")

    def test_conditional_headers_and_conflict_translation(self):
        self.stub.add_response(
            "put_object",
            {"ETag": '"new"'},
            {"Bucket": "bucket", "Key": "prefix/head", "Body": b"{}", "IfMatch": "old"},
        )
        self.assertEqual(self.store.put("head", b"{}", "old"), "new")
        self.stub.add_client_error(
            "put_object",
            "PreconditionFailed",
            http_status_code=412,
            expected_params={
                "Bucket": "bucket",
                "Key": "prefix/head",
                "Body": b"{}",
                "IfNoneMatch": "*",
            },
        )
        with self.assertRaises(ConcurrentUpdate):
            self.store.put("head", b"{}")

    def test_missing_and_denied_are_different(self):
        self.stub.add_client_error(
            "get_object",
            "NoSuchKey",
            http_status_code=404,
            expected_params={"Bucket": "bucket", "Key": "prefix/a"},
        )
        self.assertIsNone(self.store.get("a"))
        self.stub.add_client_error(
            "get_object",
            "AccessDenied",
            http_status_code=403,
            expected_params={"Bucket": "bucket", "Key": "prefix/a"},
        )
        with self.assertRaises(AtlasError):
            self.store.get("a")

    def test_download_errors_are_sanitized(self):
        self.stub.add_client_error(
            "get_object",
            "NoSuchKey",
            http_status_code=404,
            expected_params={"Bucket": "bucket", "Key": "prefix/a"},
        )
        with self.assertRaises(AtlasError):
            self.store.download("a", io.BytesIO())

    def test_response_body_closed_and_empty_prefix_supported(self):
        body = io.BytesIO(b"content")
        self.stub.add_response(
            "get_object",
            {"Body": body, "ETag": '"etag"'},
            {"Bucket": "bucket", "Key": "prefix/a"},
        )
        self.assertEqual(self.store.get("a"), (b"content", "etag"))
        self.assertTrue(body.closed)
        store = S3Objects(self.client, "bucket", "/")
        self.assertEqual(store.key("head"), "head")

    def test_list_strips_only_its_prefix(self):
        self.stub.add_response(
            "list_objects_v2",
            {"Contents": [{"Key": "prefix/objects/a"}], "IsTruncated": False},
            {"Bucket": "bucket", "Prefix": "prefix/objects/"},
        )
        self.assertEqual(list(self.store.list("objects/")), ["objects/a"])
