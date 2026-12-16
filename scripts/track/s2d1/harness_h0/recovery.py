"""H0 recovery: no local recovery actions (placeholder module)."""
from __future__ import annotations


class Recovery:
    def __init__(self, params: dict):
        self.params = dict(params)

    def propose(self, obs, guard_result, history):
        return None
