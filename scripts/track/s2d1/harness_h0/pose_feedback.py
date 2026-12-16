"""H0 pose feedback: identity (returns the policy action unmodified)."""
from __future__ import annotations

import numpy as np


class PoseFeedback:
    def __init__(self, params: dict):
        self.params = dict(params)

    def apply(self, obs, action, history):
        return np.asarray(action, dtype=np.float32)
