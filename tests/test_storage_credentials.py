"""Native role renewal reuses the SDK without mutating static laptop profiles."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from slurm_atlas.storage_credentials import RenewableClient, sdk_client


class StorageCredentialTests(unittest.TestCase):
    def test_static_client_path_is_unchanged(self):
        store = Mock()
        with (
            patch("digitalhub.stores.data.api.get_store", return_value=store),
            patch("digitalhub.stores.client.factory.get_client") as get_client,
        ):
            self.assertIs(sdk_client(), store.get_s3_client.return_value)
        get_client.assert_not_called()

    def test_role_requires_an_existing_identity_file(self):
        store = Mock()
        client = Mock()
        client.get_credentials_and_config.return_value = {
            "AWS_ROLE_ARN": "role",
            "AWS_WEB_IDENTITY_TOKEN_FILE": "/missing/identity",
        }
        with (
            patch("digitalhub.stores.data.api.get_store", return_value=store),
            patch("digitalhub.stores.client.factory.get_client", return_value=client),
        ):
            self.assertIs(sdk_client(renew_role=True), store.get_s3_client.return_value)
        with tempfile.TemporaryDirectory() as temporary:
            token = Path(temporary) / "identity"
            token.touch()
            client.get_credentials_and_config.return_value[
                "AWS_WEB_IDENTITY_TOKEN_FILE"
            ] = str(token)
            with (
                patch("digitalhub.stores.data.api.get_store", return_value=store),
                patch(
                    "digitalhub.stores.client.factory.get_client", return_value=client
                ),
            ):
                self.assertIsInstance(sdk_client(renew_role=True), RenewableClient)

    def test_sdk_rotation_replaces_client_without_changing_configuration(self):
        store = Mock()
        old = {
            "AWS_ACCESS_KEY_ID": "old",
            "AWS_SECRET_ACCESS_KEY": "old-secret",
            "AWS_SESSION_TOKEN": "old-session",
        }
        fresh = {
            "AWS_ACCESS_KEY_ID": "new",
            "AWS_SECRET_ACCESS_KEY": "new-secret",
            "AWS_SESSION_TOKEN": "new-session",
        }
        store._configurator._get_web_identity_credentials.side_effect = [
            old,
            old,
            fresh,
        ]
        parameters = {
            "endpoint_url": "https://storage.example",
            "aws_access_key_id": "expired",
            "aws_secret_access_key": "expired",
            "aws_session_token": "expired",
        }
        store._configurator.get_client_config.side_effect = lambda: dict(parameters)
        configuration = {"AWS_ROLE_ARN": "role"}
        adapter = RenewableClient(store, configuration)
        first, second = Mock(), Mock()
        with patch("boto3.client", side_effect=[first, second]) as factory:
            adapter.get_object(Key="one")
            adapter.put_object(Key="two", Body=b"bytes", IfMatch="etag")
            adapter.get_object(Key="three")
        self.assertEqual(factory.call_count, 2)
        self.assertEqual(factory.call_args.kwargs["aws_access_key_id"], "new")
        first.put_object.assert_called_once_with(
            Key="two", Body=b"bytes", IfMatch="etag"
        )
        second.get_object.assert_called_once_with(Key="three")
        self.assertEqual(configuration, {"AWS_ROLE_ARN": "role"})
        self.assertEqual(parameters["aws_access_key_id"], "expired")
        first.close.assert_not_called()  # In-flight requests must remain valid.

    def test_failed_renewal_does_not_fall_back_to_stale_keys(self):
        store = Mock()
        store._configurator._get_web_identity_credentials.side_effect = RuntimeError(
            "renewal unavailable"
        )
        adapter = RenewableClient(store, {})
        with patch("boto3.client") as factory:
            with self.assertRaises(RuntimeError):
                adapter.get_object(Key="catalogue")
        factory.assert_not_called()
