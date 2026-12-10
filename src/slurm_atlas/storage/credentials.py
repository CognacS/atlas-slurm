"""Renew native S3 credentials through the pinned DigitalHub SDK's STS support.

Atlas supplies both temporary static keys and a renewable web-identity token
file. The SDK prefers static keys when both exist; keeping those keys for a
long-lived host eventually fails. This adapter selects the SDK's renewable role
flow without changing SDK profiles, environment variables or credential files.
"""

from pathlib import Path
import threading


class RenewableClient:
    def __init__(self, store, configuration):
        self.store = store
        self.configuration = configuration
        self.lock = threading.Lock()
        self.current = None
        self.identity = None

    def __getattr__(self, name):
        import boto3

        with self.lock:
            # DigitalHub 0.16 exposes STS renewal on its store configurator. Its
            # public get_s3_client instead prioritizes injected static keys. Keep
            # this version-specific access here; do not reimplement token/STS logic.
            renewer = self.store._configurator
            fresh = renewer._get_web_identity_credentials(self.configuration)
            parameters = renewer.get_client_config()
            parameters.update(
                aws_access_key_id=fresh["AWS_ACCESS_KEY_ID"],
                aws_secret_access_key=fresh["AWS_SECRET_ACCESS_KEY"],
                aws_session_token=fresh["AWS_SESSION_TOKEN"],
            )
            identity = (
                parameters["aws_access_key_id"],
                parameters["aws_secret_access_key"],
                parameters["aws_session_token"],
            )
            if identity != self.identity:
                self.current = boto3.client("s3", **parameters)
                self.identity = identity
            client = self.current
        # Do not close a replaced client's pool: an upload already using it may
        # still be in flight on another thread. At most a few rotations occur
        # within an allocation's capped lifetime.
        return getattr(client, name)


def sdk_client(renew_role=False):
    from digitalhub.stores.client.factory import get_client
    from digitalhub.stores.data.api import get_store

    store = get_store("s3://")
    if not renew_role:
        return store.get_s3_client()
    configuration = dict(get_client().get_credentials_and_config())
    token = configuration.get("AWS_WEB_IDENTITY_TOKEN_FILE")
    if (
        renew_role
        and configuration.get("AWS_ROLE_ARN")
        and token
        and Path(token).is_file()
    ):
        return RenewableClient(store, configuration)
    return store.get_s3_client()
