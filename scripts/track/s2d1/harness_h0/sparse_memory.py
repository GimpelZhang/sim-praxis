"""H0 sparse memory: empty episode-scoped memory (cleared when controller is rebuilt)."""
from __future__ import annotations


class SparseMemory:
    def __init__(self, params: dict, capacity: int = 32):
        self.params = dict(params)
        self.capacity = int(capacity)
        self._items = []

    def record(self, key: str, value) -> None:
        if len(self._items) >= self.capacity:
            self._items.pop(0)
        self._items.append((key, value))

    def recall(self, key: str, default=None):
        for k, v in reversed(self._items):
            if k == key:
                return v
        return default

    def clear(self) -> None:
        self._items.clear()
