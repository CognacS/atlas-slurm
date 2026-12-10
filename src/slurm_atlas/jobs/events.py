"""Versioned runner events carried as text through Core container logs."""

import json
import threading

PREFIX = "ATLAS_EVENT "
_EMIT_LOCK = threading.Lock()


def emit(event):
    with _EMIT_LOCK:
        print(PREFIX + json.dumps(event, separators=(",", ":")), flush=True)


def decode(chunks):
    """Read events from complete SDK log records or split text chunks.

    Core can prefix lines with timestamps. JSON decoding identifies the event
    boundary without assuming one event per record or a trailing newline.
    """
    pending = ""
    decoder = json.JSONDecoder()
    for chunk in chunks:
        pending += chunk or ""
        while pending:
            position = pending.find(PREFIX)
            if position < 0:
                # Preserve a possible prefix split across two records.
                pending = pending[-(len(PREFIX) - 1) :]
                break
            payload = pending[position + len(PREFIX) :]
            try:
                event, end = decoder.raw_decode(payload)
            except ValueError:
                following = payload.find(PREFIX)
                if following >= 0:
                    pending = payload[following:]
                    continue
                # A truncated/malformed record must not grow memory forever.
                pending = PREFIX + payload if len(payload) < 1024 * 1024 else ""
                break
            pending = payload[end:]
            if isinstance(event, dict):
                yield event
