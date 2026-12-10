"""Public SSH key validation shared by client and in-container services."""

import base64
import struct

from slurm_atlas.common.errors import AtlasError


def valid_public_key(value):
    fields = value.split() if isinstance(value, str) else []
    if len(fields) not in (2, 3) or fields[0] != "ssh-ed25519":
        raise AtlasError("Expected an ed25519 SSH public key")
    try:
        data = base64.b64decode(fields[1], validate=True)
        length = struct.unpack(">I", data[:4])[0]
        if data[4 : 4 + length] != b"ssh-ed25519":
            raise ValueError()
        rest = data[4 + length :]
        if len(rest) != 36 or struct.unpack(">I", rest[:4])[0] != 32:
            raise ValueError()
    except (ValueError, struct.error):
        raise AtlasError("Malformed ed25519 SSH public key") from None
    return " ".join(fields[:2])
