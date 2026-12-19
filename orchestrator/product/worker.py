"""后台工作进程（T2.2）：独立于前台终端，租约防重，崩溃恢复。"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from orchestrator.product.config import ProductConfig
from orchestrator.product.gate1 import can_start
from orchestrator.product.task_store import TaskStore


@dataclass
class WorkerContext:
    store: TaskStore
    config: ProductConfig
    task: dict[str, Any]

    def task_dir(self):
        return self.store.task_dir(self.task["task_id"])

    def task_file(self, area: str, rel: str = ""):
        return self.store.task_path(self.task["task_id"], area, rel)


class Worker:
    """单机 worker：一次只处理排队任务；同一时刻至多一个执行者（租约）。"""

    def __init__(self, config: ProductConfig,
                 handler: Callable[[dict[str, Any], WorkerContext], Mapping[str, Any]],
                 *, owner: str | None = None, lease_ttl_s: int = 120):
        self.config = config
        self.store = TaskStore(config.root)
        self.handler = handler
        self.owner = owner or f"worker-{uuid.uuid4().hex[:8]}"
        self.lease_ttl_s = lease_ttl_s

    def run_once(self) -> dict[str, Any]:
        recovered = self.store.recover_expired_leases()
        results: list[dict[str, Any]] = []
        started = 0
        for task in self.store.list_tasks(state="queued"):
            task_id = task["task_id"]
            ok, reason = can_start(self.store, task_id, config=self.config)
            if not ok:
                with self.store._tx() as conn:  # noqa: SLF001
                    self.store._event(conn, task_id, "gate1_start_blocked",  # noqa: SLF001
                                      {"reason": reason})
                results.append({"task_id": task_id, "started": False,
                                "reason": reason})
                continue
            leased = self.store.acquire_lease(
                task_id, self.owner, self.lease_ttl_s)
            if leased is None:
                results.append({"task_id": task_id, "started": False,
                                "reason": "lease_busy_or_paused"})
                continue
            started += 1
            ctx = WorkerContext(store=self.store, config=self.config,
                                task=leased)
            try:
                outcome = dict(self.handler(leased, ctx) or {})
                results.append({"task_id": task_id, "started": True,
                                "outcome": outcome})
            except Exception as exc:  # noqa: BLE001
                with self.store._tx() as conn:  # noqa: SLF001
                    self.store._event(
                        conn, task_id, "worker_error",
                        {"owner": self.owner, "error": f"{type(exc).__name__}: {exc}"})
                self.store.release_lease(task_id, self.owner, requeue=True)
                results.append({"task_id": task_id, "started": True,
                                "error": f"{type(exc).__name__}: {exc}"})
            finally:
                cur = self.store.get_task(task_id)
                if cur["state"] == "running" and cur["lease_owner"] == self.owner:
                    self.store.release_lease(task_id, self.owner, requeue=True)
        return {"owner": self.owner, "recovered": recovered,
                "started": started, "results": results}

    def heartbeat(self, task_id: str) -> bool:
        return self.store.heartbeat_lease(task_id, self.owner,
                                          self.lease_ttl_s)
