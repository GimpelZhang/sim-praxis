"""H0 guards: no guards (placeholder module in the mutable surface)."""
from __future__ import annotations


class Guards:
    def __init__(self, params: dict):
        self.params = dict(params)

    def check(self, obs, history):
        return {"ok": True, "reasons": []}
