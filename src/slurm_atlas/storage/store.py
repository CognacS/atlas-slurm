"""Object storage boundary; compare-and-swap is mandatory for mutable state."""

from __future__ import annotations

import json
from typing import Protocol

from slurm_atlas.common.errors import AtlasError, ConcurrentUpdate


def encoded(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


class Objects(Protocol):
    def get(self, key: str) -> tuple[bytes, str] | None: ...
    def put(self, key: str, data: bytes, previous: str | None = None) -> str: ...
    def delete(self, key: str) -> None: ...


class S3Objects:
    """Atlas endpoint uses unquoted ETags for IfMatch (verified deployment quirk)."""

    def __init__(self, client, bucket, prefix):
        self.client, self.bucket, self.prefix = client, bucket, prefix.strip("/")

    def key(self, key):
        return f"{self.prefix}/{key}" if self.prefix else key

    def get(self, key):
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self.client.get_object(Bucket=self.bucket, Key=self.key(key))
        except (ClientError, BotoCoreError) as exc:
            if getattr(exc, "response", {}).get("Error", {}).get("Code") in (
                "NoSuchKey",
                "404",
                "NotFound",
            ):
                return None
            raise AtlasError(
                "Cannot read Atlas storage; check profile/network/permissions"
            ) from exc
        body = response["Body"]
        try:
            return body.read(), response["ETag"].strip('"')
        except BotoCoreError as exc:
            raise AtlasError("Cannot read saved content stream") from exc
        finally:
            body.close()

    def put(self, key, data, previous=None):
        from botocore.exceptions import BotoCoreError, ClientError

        condition = (
            {"IfMatch": previous} if previous is not None else {"IfNoneMatch": "*"}
        )
        try:
            response = self.client.put_object(
                Bucket=self.bucket, Key=self.key(key), Body=data, **condition
            )
        except (ClientError, BotoCoreError) as exc:
            if getattr(exc, "response", {}).get("ResponseMetadata", {}).get(
                "HTTPStatusCode"
            ) in (
                409,
                412,
            ):
                raise ConcurrentUpdate("Remote state changed") from exc
            raise AtlasError(
                "Cannot save Atlas storage; check profile/network/permissions"
            ) from exc
        return response["ETag"].strip('"')

    def delete(self, key):
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            self.client.delete_object(Bucket=self.bucket, Key=self.key(key))
        except (ClientError, BotoCoreError) as exc:
            raise AtlasError("Cannot remove stored content") from exc

    def put_file(self, key, path):
        from botocore.exceptions import BotoCoreError, ClientError

        with path.open("rb") as stream:
            try:
                return self.client.put_object(
                    Bucket=self.bucket, Key=self.key(key), Body=stream, IfNoneMatch="*"
                )["ETag"].strip('"')
            except (ClientError, BotoCoreError) as exc:
                if getattr(exc, "response", {}).get("ResponseMetadata", {}).get(
                    "HTTPStatusCode"
                ) in (
                    409,
                    412,
                ):
                    raise ConcurrentUpdate("Object exists") from exc
                raise AtlasError("Cannot upload workspace content") from exc

    def upload_blob(self, key, path):
        """Upload a newly generated, writer-pinned blob with managed transfers.

        Only Catalogue.blob may supply these unique keys. Mutable metadata and
        general create-only writes must continue using put/put_file instead.
        """
        from boto3.exceptions import S3UploadFailedError
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            # Same multipart-capable boto3 operation used by the SDK S3 store,
            # using the client/credentials the SDK already provided to us.
            self.client.upload_file(str(path), self.bucket, self.key(key))
        except (S3UploadFailedError, BotoCoreError, ClientError, OSError) as exc:
            raise AtlasError("Cannot upload workspace content") from exc

    def download(self, key, stream):
        import shutil
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            body = self.client.get_object(Bucket=self.bucket, Key=self.key(key))["Body"]
            try:
                shutil.copyfileobj(body, stream, 1024 * 1024)
            finally:
                body.close()
        except (ClientError, BotoCoreError) as exc:
            raise AtlasError(
                "Cannot download saved content; object missing or storage unavailable"
            ) from exc

    def list(self, prefix):
        from botocore.exceptions import BotoCoreError, ClientError

        offset = len(self.prefix) + 1 if self.prefix else 0
        try:
            for page in self.client.get_paginator("list_objects_v2").paginate(
                Bucket=self.bucket, Prefix=self.key(prefix)
            ):
                for item in page.get("Contents", []):
                    yield item["Key"][offset:]
        except (ClientError, BotoCoreError) as exc:
            raise AtlasError("Cannot list saved content") from exc
