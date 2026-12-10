"""Consistent account display names for tables, paths and shell prompts."""

import re


def sanitize(value):
    """Match Core's label conversion; this cannot recover the original name."""
    return re.sub(r"[^a-z0-9-]+", "", str(value).lower())


def owner_display(owner):
    if not owner:
        return None
    return sanitize(owner).removesuffix("fbkeu") or None
