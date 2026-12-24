"""生产后台工作进程（Core B）：单活动槽、代次 fencing、接管审查与 worker-prod 循环。

* 领取、单槽、代次、健康/存活性探针、过期租约接管与补发布统一在 ``ProductionWorker``；
* ``worker-prod`` 单一入口：先 reconcile，再做不占槽的非阻塞值班（Gate1 卡/签收/通知），
  最后 FIFO 最多领取执行一单；单任务执行委托 ``LiveProductionService``；
* 兼容门/能力阻塞/文档见 ``cli.py`` 与 README §6；本模块不新建第三套调度或任务库。
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.execution_health import assess_takeover_decision
from orchestrator.product.gate1 import can_start
from orchestrator.product.modes import (
    assert_production_config, assert_production_task, claim_root_mode,
    is_toy_task)
from orchestrator.product.task_store import TaskStore


def _now_ms() -> int:
    return int(time.time() * 1000)


class ProductionWorker:
    """生产后台工作进程：全局单活动槽 + 代次 fencing + 过期接管审查 + worker-prod 领取循环。"""

    def __init__(self, config: ProductConfig, *,
                 owner: str | None = None, lease_ttl_s: float | None = None,
                 probe_fn: "Callable[[Mapping[str, Any]], Mapping[str, Any]] | None" = None,
                 store: TaskStore | None = None,
                 provisioning_hooks: "Mapping[str, Any] | None" = None):
        assert_production_config(config)
        self.config = config
        claim_root_mode(config.root, "production")
        self.store = store or TaskStore(config.root)
        self.owner = owner or f"prod-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        if lease_ttl_s is None:
            extra = dict(getattr(config, "extra", {}) or {})
            val = extra.get("lease_ttl_s", 120)
            lease_ttl_s = val if isinstance(val, (int, float)) and \
                not isinstance(val, bool) and val > 0 else 120
        self.lease_ttl_s = lease_ttl_s
        self.probe_fn = probe_fn
        if provisioning_hooks is None:
            from orchestrator.product import provisioning as PR
            provisioning_hooks = PR.default_provisioning_hooks()
        self.provisioning_hooks = dict(provisioning_hooks)

    @staticmethod
    def _owner_process_alive(owner: Any) -> "bool | None":
        """返回 None 表示 owner 类型/格式未知（不得按进程已死处理）。"""
        if not owner or not isinstance(owner, str) or \
                not owner.startswith("prod-"):
            return None
        parts = owner.split("-")
        if len(parts) < 3:
            return None
        try:
            pid = int(parts[1])
        except ValueError:
            return None
        if pid <= 0:
            return None
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return None
        return True

    def _container_running(self, task_id: str) -> "bool | None":
        """返回 None 表示 docker 探针失败（状态未知，不得按未运行处理）。"""
        short = task_id.replace("pt-", "")[-8:]
        prefix = f"simpraxis-b-{short}-"
        try:
            r = subprocess.run(
                ["docker", "ps", "--format", "{{.Names}}"],
                capture_output=True, text=True, timeout=5)
        except Exception:  # noqa: BLE001
            return None
        if r.returncode != 0:
            return None
        return any(line.startswith(prefix) for line in r.stdout.splitlines())

    def _default_probe(self, task: Mapping[str, Any]) -> dict[str, Any]:
        tid = str(task["task_id"])
        alive = self._owner_process_alive(task.get("lease_owner"))
        if alive is True:
            container: "bool | None" = False
            trusted = True
        elif alive is False:
            container = self._container_running(tid)
            trusted = container is not None
        else:
            container = None
            trusted = False
        return {
            "process_alive": False if alive is None else bool(alive),
            "process_alive_known": alive is not None,
            "container_running": container,
            "probe_trusted": trusted,
            "result_ready": self.store.task_path(
                tid, "state", "pending_result.json").is_file(),
            "result_published": self.store.task_path(
                tid, "result", "result.json").is_file(),
        }

    def _probe(self, task: Mapping[str, Any]) -> dict[str, Any]:
        if self.probe_fn is not None:
            tid = str(task["task_id"])
            base = {
                "process_alive": False, "container_running": False,
                "result_ready": self.store.task_path(
                    tid, "state", "pending_result.json").is_file(),
                "result_published": self.store.task_path(
                    tid, "result", "result.json").is_file()}
            base.update(dict(self.probe_fn(task) or {}))
            return base
        return self._default_probe(task)

    def reconcile_task(self, task_id: str, *, now_ms: int | None = None,
                       publish_fn: "Callable[..., Any] | None" = None
                       ) -> dict[str, Any]:
        """单任务租约过期接管审查；接管只经 assess_takeover_decision。"""
        now = now_ms if now_ms is not None else _now_ms()
        task = self.store.get_task(task_id)
        if task["state"] in ("delivered", "cancelled", "blocked"):
            return {"task_id": task_id, "action": "none",
                    "state": task["state"]}
        holding = None
        for h in self.store.expired_holdings(now_ms=now):
            if h["task_id"] == task_id:
                holding = h
                break
        if holding is None:
            return {"task_id": task_id, "action": "lease_active",
                    "state": task["state"]}
        unresolved = [e for e in self.store.unresolved_effects(task_id)
                      if e["state"] in ("reserved", "unknown")]
        probe = self._probe(task)
        probe.setdefault("result_ready", self.store.task_path(
            task_id, "state", "pending_result.json").is_file())
        probe.setdefault("result_published", self.store.task_path(
            task_id, "result", "result.json").is_file())
        decision = assess_takeover_decision(
            holding=holding, probe=probe,
            unresolved_effects=unresolved, now_ms=now)
        action = decision["action"]
        if action == "wait_alive":
            self._event(task_id, "takeover_wait_alive",
                        {"owner": self.owner, **decision}, now)
            return {"task_id": task_id, "action": "wait_alive",
                    "decision": decision}
        if action == "needs_reconciliation":
            self._event(task_id, "reconciliation_required",
                        {"owner": self.owner, **decision}, now)
            return {"task_id": task_id, "action": "needs_reconciliation",
                    "decision": decision,
                    "effects": decision.get("effects", [])}
        leased = self.store.acquire_execution_slot(
            task_id, self.owner, self.lease_ttl_s, takeover=True, now_ms=now)
        if leased is None:
            return {"task_id": task_id, "action": "takeover_failed"}
        gen = int(leased["lease_generation"])
        if action == "take_over_no_new_session":
            pending = self.store.task_path(task_id, "state",
                                           "pending_result.json")
            if pending.is_file():
                try:
                    bundle = json.loads(pending.read_text(encoding="utf-8"))
                    if isinstance(bundle, Mapping) and bundle.get("schema") == \
                            "simpraxis.product.pending_result.v1":
                        doc = dict(bundle.get("doc") or {})
                        status = str(bundle.get("result_status")
                                     or "external_blocked")
                        detail = dict(bundle.get("detail") or {})
                    else:
                        doc = dict(bundle)
                        status = str(doc.get("result_status_override") or (
                            "success" if doc.get("verdict") == "success"
                            else "negative" if doc.get("verdict") == "negative"
                            else "partial"))
                        detail = {}
                    detail = {**detail, "recovered_publish": True,
                              "generation": gen}
                    if publish_fn is not None:
                        res = publish_fn(task_id, self.owner, gen, doc,
                                         status, detail)
                    else:
                        self.store.fenced_publish(
                            task_id, self.owner, gen, doc, status,
                            detail=detail, now_ms=now)
                        res = {"published": True, "state": "delivered",
                               "result_status": status}
                    self._event(task_id, "takeover_published_pending_result",
                                {"generation": gen}, now)
                    return {"task_id": task_id, "action": action,
                            "generation": gen, "published": res}
                except ProductError as exc:
                    self._event(task_id, "takeover_publish_failed",
                                {"code": exc.code, "detail": exc.detail}, now)
        self.store.release_execution(task_id, self.owner, gen, requeue=True,
                                     now_ms=now)
        self._event(task_id, "takeover_requeued",
                    {"generation": gen, "reason": decision["reason"]}, now)
        return {"task_id": task_id, "action": "take_over_requeue",
                "generation": gen, "reason": decision["reason"]}

    def reconcile_stale(self, *, now_ms: int | None = None
                        ) -> list[dict[str, Any]]:
        """租约过期先查原进程/容器/未决副作用再决定（不盲起第二会话）。"""
        now = now_ms if now_ms is not None else _now_ms()
        out: list[dict[str, Any]] = []
        # P0：先受代次保护地回收终态任务遗留的过期槽/租约（发布后崩溃恢复）
        try:
            for rec in self.store.reclaim_expired_terminal_slots(now_ms=now):
                out.append({"task_id": rec["task_id"],
                            "action": "terminal_slot_reclaimed",
                            "reclaimed": rec})
        except Exception as exc:  # noqa: BLE001
            out.append({"action": "terminal_slot_reclaim_error",
                        "error": f"{type(exc).__name__}: {exc}"})
        seen: set[str] = set()
        for holding in self.store.expired_holdings(now_ms=now):
            tid = holding["task_id"]
            if tid in seen:
                continue
            seen.add(tid)
            try:
                self.store.get_task(tid)
            except ProductError:
                continue
            res = self.reconcile_task(tid, now_ms=now)
            if res.get("action") not in ("none", "lease_active"):
                out.append(res)
        return out

    def _event(self, task_id: str, kind: str, detail: Mapping[str, Any],
               now_ms: int) -> None:
        with self.store._tx() as conn:  # noqa: SLF001
            self.store._event(conn, task_id, kind, detail, now_ms)  # noqa: SLF001

    # -- worker-prod：单一领取入口（循环/--once 复用同一 tick） --------------
    def _channel_dir(self) -> Path:
        """进程内共享回调通道根（feishu_state 只建一次）；任务记录走各自 evidence。"""
        p = Path(self.config.root) / "evidence"
        p.mkdir(parents=True, exist_ok=True, mode=0o700)
        return p

    def _live_service_for_task(self, task: Mapping[str, Any]):
        from orchestrator.product import contract_form as CF
        from orchestrator.product.live_service import LiveProductionService
        contract = CF.verify_task_contract(
            self.store, self.config, str(task["task_id"]))
        return LiveProductionService(
            self.config, contract=contract,
            evidence_root=self._channel_dir(), owner=self.owner,
            probe_fn=self.probe_fn,
            provisioning_hooks=self.provisioning_hooks)

    def service_housekeeping(self, *, now_ms: int | None = None
                             ) -> dict[str, Any]:
        """非阻塞轮询：Gate1 确认/卡/回调、发布后签收 pending；不占主槽。

        选取顺序：本函数不消耗“一单”执行配额，只做无槽状态推进，因此不会
        让后面的已批准 queued 任务饿死。
        """
        from orchestrator.product import contract_form as CF
        from orchestrator.product import live_cards as LC
        now = now_ms if now_ms is not None else _now_ms()
        out: dict[str, Any] = {"gate1": [], "notify": [], "signoff": []}
        ev = self._channel_dir()
        seen_gate1: set[str] = set()
        for tstate in ("awaiting_confirmation", "awaiting_authorization"):
            for task in self.store.list_tasks(state=tstate):
                tid = task["task_id"]
                if tid in seen_gate1 or task.get("paused"):
                    continue
                seen_gate1.add(tid)
                try:
                    if tstate == "awaiting_confirmation":
                        self.store.confirm_task(tid, now_ms=now)
                    cres = CF.write_task_contract(self.store, self.config, tid)
                    if cres["status"] != "ok":
                        out["gate1"].append({
                            "task_id": tid, "status": "needs_clarification",
                            "clarifications": cres.get("clarifications", [])})
                        continue
                    contract = cres["contract"]
                    task_ev = self.store.task_path(tid, "evidence")
                    task_ev.mkdir(parents=True, exist_ok=True, mode=0o700)
                    res = LC.send_gate1_and_wait(
                        cfg=self.config, store=self.store, task_id=tid,
                        checklist=list(contract.get("checklist") or []),
                        contract=contract, evidence_dir=task_ev,
                        timeout_s=0.0, channel_dir=ev)
                    out["gate1"].append({"task_id": tid,
                                         "status": res.get("status")})
                except ProductError as exc:
                    out["gate1"].append({"task_id": tid, "status": "error",
                                         "code": exc.code, "detail": exc.detail})
                except Exception as exc:  # noqa: BLE001
                    out["gate1"].append({
                        "task_id": tid, "status": "error",
                        "error": f"{type(exc).__name__}: {exc}"})
        for tstate in ("delivered", "blocked"):
            for task in self.store.list_tasks(state=tstate):
                tid = task["task_id"]
                fence = None
                gen = None
                try:
                    # W5：housekeeping 终结写入必须先取得持久化 fresh delivery
                    # generation；取不到（其它持有者/非终态）则阻塞，不改状态/KB。
                    leased = self.store.acquire_delivery_fence(
                        tid, self.owner,
                        int(max(1, int(self.lease_ttl_s))), now_ms=now)
                    if leased is None:
                        out["notify"].append({
                            "task_id": tid, "status": "fenced_out",
                            "reason": "delivery_fence_busy_or_not_terminal"})
                        continue
                    gen = int(leased["lease_generation"])
                    fence = ("delivery", self.owner, gen)
                    doc = self.store.read_result(tid)
                    if not isinstance(doc, Mapping):
                        doc = self._ensure_terminal_result(
                            task, owner=self.owner, generation=gen,
                            fence_kind="delivery", now_ms=now)
                    svc = self._live_service_for_task(task)
                    # F2：任何终态都必须调用 notify_result（幂等；旧结果沿用旧摘要/不重发）
                    nres = svc.notify_result(tid, fence=fence)
                    if not nres.get("skipped"):
                        out["notify"].append({"task_id": tid,
                                              "status": nres.get("status")})
                    if (doc.get("signoff") or {}).get("required"):
                        pres = svc.poll_signoff(tid, timeout_s=0.0,
                                                fence=fence)
                        out["signoff"].append({"task_id": tid,
                                               "status": pres.get("status")})
                except ProductError as exc:
                    out["notify"].append({"task_id": tid, "status": "error",
                                          "code": exc.code, "detail": exc.detail})
                except Exception as exc:  # noqa: BLE001
                    out["notify"].append({
                        "task_id": tid, "status": "error",
                        "error": f"{type(exc).__name__}: {exc}"})
                finally:
                    if fence is not None and gen is not None:
                        self.store.release_delivery_fence(
                            tid, self.owner, gen, now_ms=now)
        return out

    def _ensure_terminal_result(self, task: Mapping[str, Any], *,
                                owner: str | None = None,
                                generation: int | None = None,
                                fence_kind: str = "delivery",
                                now_ms: int | None = None) -> dict[str, Any]:
        """F2：终态任务缺 result.json 时补写最小结案结果（不覆盖既有结果）。"""
        tid = str(task["task_id"])
        rp = self.store.task_path(tid, "result", "result.json")
        if rp.is_file():
            doc = self.store.read_result(tid)
            if isinstance(doc, Mapping):
                return dict(doc)
        live = {}
        lsp = self.store.task_path(tid, "state", "live_service_state.json")
        if lsp.is_file():
            try:
                live = json.loads(lsp.read_text(encoding="utf-8"))
            except Exception:
                live = {}
        code = "TERMINAL_BLOCKED" if task.get("state") == "blocked" else "TERMINAL_NO_RESULT"
        detail = str(task.get("result_status") or task.get("state") or "")
        for ev in reversed(self.store.events(tid)):
            d = ev.get("detail") or {}
            if isinstance(d, Mapping) and d.get("code"):
                code = str(d.get("code"))
                detail = str(d.get("detail") or d.get("reason") or detail)
                break
        doc = {
            "schema": "simpraxis.product.live_result.v1",
            "task_id": tid,
            "engine_version": str(live.get("engine_version") or ""),
            "status": "blocked" if task.get("state") == "blocked"
            else str(task.get("result_status") or task.get("state") or "failed"),
            "result_status": task.get("result_status"),
            "error_code": code,
            "detail": detail,
            "sessions": list(live.get("sessions") or []),
            "active_seconds": float(live.get("active_seconds", 0) or 0),
            "repairs_used": int(live.get("repairs_used", 0) or 0),
            "solve_attempts": int(live.get("solve_attempts", 0) or 0),
            "finalized_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        text = json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        if owner is not None and generation is not None:
            self.store.write_task_file_fenced(
                tid, owner, int(generation), "result", "result.json", text,
                fence_kind=fence_kind, now_ms=now_ms)
        else:
            self.store.write_task_file(tid, "result", "result.json", text)
        return doc

    def run_prod_tick(self, *, now_ms: int | None = None) -> dict[str, Any]:
        """一个 worker-prod tick：先 reconcile，再非阻塞值班，再最多执行一单。"""
        now = now_ms if now_ms is not None else _now_ms()
        reconciled = self.reconcile_stale(now_ms=now)
        house = self.service_housekeeping(now_ms=now)
        results: list[dict[str, Any]] = []
        started = 0
        for task in self.store.list_tasks(state="queued"):
            tid = task["task_id"]
            if task.get("paused"):
                continue
            toy, why = is_toy_task(task)
            if toy:
                self._event(tid, "production_blocked",
                            {"code": "PRODUCTION_REJECTS_TOY",
                             "reason": why, "owner": self.owner}, now)
                results.append({"task_id": tid, "started": False,
                                "reason": "PRODUCTION_REJECTS_TOY",
                                "detail": why})
                continue
            try:
                assert_production_task(task)
            except ProductError as exc:
                results.append({"task_id": tid, "started": False,
                                "reason": exc.code, "detail": exc.detail})
                continue
            ok, reason = can_start(self.store, tid, config=self.config,
                                   now_ms=now)
            if not ok:
                results.append({"task_id": tid, "started": False,
                                "reason": reason})
                continue
            try:
                from orchestrator.product import contract_form as CF
                CF.verify_task_contract(self.store, self.config, tid)
            except ProductError as exc:
                results.append({"task_id": tid, "started": False,
                                "reason": exc.code, "detail": exc.detail})
                continue
            leased = self.store.acquire_execution_slot(
                tid, self.owner, self.lease_ttl_s, now_ms=now)
            if leased is None:
                results.append({"task_id": tid, "started": False,
                                "reason": "global_slot_busy_or_lease"})
                break
            gen = int(leased["lease_generation"])
            try:
                svc = self._live_service_for_task(self.store.get_task(tid))
                outcome = svc.run(
                    tid, preclaimed_owner=self.owner,
                    preclaimed_generation=gen)
                results.append({"task_id": tid, "started": True,
                                "generation": gen, "outcome": outcome})
                started = 1
            except ProductError as exc:
                self._event(tid, "worker_error",
                            {"owner": self.owner, "generation": gen,
                             "error": f"{exc.code}: {exc.detail}"}, now)
                if exc.code != "FENCED_OUT":
                    self.store.release_execution(
                        tid, self.owner, gen, requeue=False, now_ms=now)
                results.append({"task_id": tid, "started": True,
                                "generation": gen, "error": exc.code,
                                "detail": exc.detail})
                started = 1
            except Exception as exc:  # noqa: BLE001
                self._event(tid, "worker_error",
                            {"owner": self.owner, "generation": gen,
                             "error": f"{type(exc).__name__}: {exc}"}, now)
                self.store.release_execution(
                    tid, self.owner, gen, requeue=False, now_ms=now)
                results.append({"task_id": tid, "started": True,
                                "generation": gen,
                                "error": f"{type(exc).__name__}: {exc}"})
                started = 1
            break
        return {"owner": self.owner, "reconciled": reconciled,
                "housekeeping": house, "started": started,
                "results": results}

    def run_prod_loop(self, *, stop_event: Any | None = None,
                      max_ticks: int | None = None,
                      poll_s: float | None = None) -> dict[str, Any]:
        extra = dict(getattr(self.config, "extra", {}) or {})
        if poll_s is None:
            poll_s = extra.get("worker_poll_s", 2.0)
        poll_s = max(0.05, float(poll_s))
        ticks = 0
        last: dict[str, Any] | None = None
        while max_ticks is None or ticks < max_ticks:
            if stop_event is not None and stop_event.is_set():
                break
            last = self.run_prod_tick()
            ticks += 1
            if max_ticks is not None and ticks >= max_ticks:
                break
            if stop_event is not None:
                if stop_event.wait(poll_s):
                    break
            else:
                time.sleep(poll_s)
        return {"owner": self.owner, "ticks": ticks, "last": last}
