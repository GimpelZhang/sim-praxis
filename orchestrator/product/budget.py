"""试用预算硬帽（T3.1）：会话/修复轮/活动时间/磁盘增量/最低可用空间。

Gate 等待不计活动时间；达到任一上限或可用空间 < 下限即 ``BudgetExceeded``
（由调用方停机并交付 ``resource_exhausted`` / ``external_blocked``）。
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError


class BudgetExceeded(ProductError):
    def __init__(self, code: str, detail: str, *, snapshot: Mapping[str, Any]):
        super().__init__(code, detail)
        self.snapshot = dict(snapshot)


def _dir_bytes(root: Path) -> int:
    total = 0
    if not root.exists():
        return 0
    for p in root.rglob("*"):
        try:
            if p.is_file() and not p.is_symlink():
                total += p.stat().st_size
        except OSError:
            continue
    return total


class BudgetGuard:
    """可注入时钟/磁盘探针的预算守卫（生产默认 time.time/shutil.disk_usage）。"""

    def __init__(self, config: ProductConfig, task_dir: "str | Path", *,
                 clock: Callable[[], float] | None = None,
                 disk_usage: Callable[[Path], Any] | None = None):
        self.config = config
        self.task_dir = Path(task_dir)
        self.clock = clock or time.time
        self.disk_usage = disk_usage or shutil.disk_usage
        self.sessions_used = 0
        self.repair_rounds_used = 0
        self.active_seconds = 0.0
        self.gate_wait_seconds = 0.0
        self._active_started: "float | None" = None
        self.start_bytes = _dir_bytes(self.task_dir)

    def begin_active(self) -> None:
        if self._active_started is None:
            self._active_started = self.clock()

    def end_active(self) -> None:
        if self._active_started is not None:
            self.active_seconds += max(0.0, self.clock() - self._active_started)
            self._active_started = None

    def add_gate_wait(self, seconds: float) -> None:
        self.gate_wait_seconds += max(0.0, float(seconds))

    def free_bytes(self) -> int:
        try:
            return int(self.disk_usage(self.task_dir).free)
        except OSError as exc:
            raise BudgetExceeded(
                "DISK_PROBE_FAILED", f"无法读取磁盘可用空间：{exc}",
                snapshot=self.snapshot()) from None

    def snapshot(self) -> dict[str, Any]:
        delta = max(0, _dir_bytes(self.task_dir) - self.start_bytes)
        active = self.active_seconds
        if self._active_started is not None:
            active += max(0.0, self.clock() - self._active_started)
        return {
            "sessions_used": self.sessions_used,
            "max_sessions": self.config.max_sessions,
            "repair_rounds_used": self.repair_rounds_used,
            "max_repair_rounds": self.config.max_repair_rounds,
            "active_seconds": round(active, 3),
            "max_active_seconds": self.config.max_active_seconds,
            "gate_wait_seconds": round(self.gate_wait_seconds, 3),
            "disk_delta_bytes": delta,
            "max_disk_delta_bytes": self.config.max_disk_delta_bytes,
            "free_bytes": self.free_bytes(),
            "min_free_bytes": self.config.min_free_bytes,
        }

    def check(self, *, include_repair: bool = True) -> None:
        snap = self.snapshot()
        if snap["free_bytes"] < self.config.min_free_bytes:
            raise BudgetExceeded(
                "DISK_LOW", f"可用空间 {snap['free_bytes']} < "
                f"{self.config.min_free_bytes}", snapshot=snap)
        if snap["sessions_used"] >= self.config.max_sessions:
            raise BudgetExceeded(
                "SESSION_CAP", f"会话数 {snap['sessions_used']} >= "
                f"{self.config.max_sessions}", snapshot=snap)
        if include_repair and \
                snap["repair_rounds_used"] >= self.config.max_repair_rounds:
            raise BudgetExceeded(
                "REPAIR_ROUND_CAP", f"修复轮 {snap['repair_rounds_used']} >= "
                f"{self.config.max_repair_rounds}", snapshot=snap)
        if snap["active_seconds"] >= self.config.max_active_seconds:
            raise BudgetExceeded(
                "ACTIVE_TIME_CAP", f"活动时间 {snap['active_seconds']}s >= "
                f"{self.config.max_active_seconds}s", snapshot=snap)
        if snap["disk_delta_bytes"] >= self.config.max_disk_delta_bytes:
            raise BudgetExceeded(
                "DISK_DELTA_CAP", f"增量磁盘 {snap['disk_delta_bytes']} >= "
                f"{self.config.max_disk_delta_bytes}", snapshot=snap)

    def before_session(self, *, include_repair: bool = True) -> None:
        self.check(include_repair=include_repair)

    def note_session_started(self) -> None:
        self.sessions_used += 1

    def note_repair_round(self) -> None:
        self.check()
        if self.repair_rounds_used >= self.config.max_repair_rounds:
            raise BudgetExceeded(
                "REPAIR_ROUND_CAP",
                f"修复轮 {self.repair_rounds_used} >= "
                f"{self.config.max_repair_rounds}",
                snapshot=self.snapshot())
        self.repair_rounds_used += 1
