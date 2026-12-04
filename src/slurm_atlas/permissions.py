"""Best-effort local hints for project permissions, never an authorization source."""

import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

DENIAL_TTL = 3600


def credential_scope(configuration, profile):
    """Partition cached denials by server and account without saving credentials.

    JWT claims are used only as a stable cache label, not to authenticate anyone.
    Opaque credentials use a digest; changing them safely starts a fresh cache.
    """
    endpoint = configuration.get("DHCORE_ENDPOINT")
    if not endpoint:
        return None
    personal_token = configuration.get("DHCORE_PERSONAL_ACCESS_TOKEN")
    access_token = configuration.get("DHCORE_ACCESS_TOKEN")
    username = configuration.get("DHCORE_USER")
    if personal_token:
        identity = [
            "personal-token",
            hashlib.sha256(personal_token.encode()).hexdigest(),
        ]
    elif access_token:
        try:
            payload = access_token.split(".")[1]
            claims = json.loads(
                base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
            )
            subject = claims.get("sub")
            if not isinstance(subject, str) or not subject:
                raise ValueError("Missing account identity")
            identity = ["jwt", claims.get("iss"), subject]
        except (ValueError, IndexError, TypeError, AttributeError):
            identity = [
                "access-token",
                hashlib.sha256(access_token.encode()).hexdigest(),
            ]
    elif username and configuration.get("DHCORE_PASSWORD"):
        identity = ["basic", username]
    else:
        return None  # An unidentified session must not reuse another account's hints.
    label = [endpoint.rstrip("/"), profile, identity]
    return hashlib.sha256(json.dumps(label, sort_keys=True).encode()).hexdigest()


class DeniedProjects:
    """Small atomic per-project records; concurrent CLI calls need no shared index."""

    def __init__(self, scope, root=None, clock=time.time):
        if root is None:
            location = Path(
                os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache"))
            )
            if not location.is_absolute():
                location = Path.home() / ".cache"
            root = location / "slurm-atlas" / "permissions"
        self.directory = Path(root) / scope
        self.clock = clock

    def path(self, project):
        name = hashlib.sha256(project.encode()).hexdigest()
        return self.directory / (name + ".json")

    def contains(self, project):
        try:
            value = json.loads(self.path(project).read_text())
            denied_at = value["denied_at"]
            return (
                value.get("version") == 1
                and value.get("project") == project
                and type(denied_at) in (int, float)
                and 0 <= self.clock() - denied_at < DENIAL_TTL
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return False  # A broken cache is a miss, never a reason to hide a project.

    def remember(self, project):
        temporary = None
        try:
            self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, temporary = tempfile.mkstemp(dir=self.directory, prefix=".denial-")
            with os.fdopen(fd, "w") as stream:
                json.dump(
                    {"version": 1, "project": project, "denied_at": self.clock()},
                    stream,
                )
            os.replace(temporary, self.path(project))
        except OSError:
            pass  # Cache storage is optional; the live denial is still reported.
        finally:
            if temporary:
                try:
                    Path(temporary).unlink(missing_ok=True)
                except OSError:
                    pass

    def forget(self, project):
        try:
            self.path(project).unlink(missing_ok=True)
        except OSError:
            pass
