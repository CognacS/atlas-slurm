"""Reuse verified identity inside one operation, never across CLI invocations."""

import copy


class RequestContext:
    def __init__(self, core):
        self.core = core
        self.identity = None

    def get(self, path, **params):
        if path != "/api/auth" or params:
            return self.core.get(path, **params)
        if self.identity is None:
            self.identity = self.core.get(path)
        return copy.deepcopy(self.identity)

    def __getattr__(self, name):
        return getattr(self.core, name)


def scoped(core):
    return core if isinstance(core, RequestContext) else RequestContext(core)
