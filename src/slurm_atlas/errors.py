"""Errors safe to present without exposing transport credentials."""


class AtlasError(Exception):
    """An actionable command or workspace error."""


class ConcurrentUpdate(AtlasError):
    """The object changed since it was read; re-evaluate the transaction."""


class ProjectStateMissing(AtlasError):
    """The project has no CLI state artifact; native Core jobs may still exist."""
