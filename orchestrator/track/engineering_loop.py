"""Track 1 工程闭环 E0–E5（状态机 + 触点调度；回调注入，零模型字面量）。

对应 S2e Plan §2.1：

    E0 登记条目 → E1 环境指纹（宿主，benchmark.runtime_fingerprint）→
    E2 [actor] 规划安装并安装 → E3 [actor] 跑官方入门样例 →
    E4 宿主验收（birth 分级 + 隐藏变体 + 指纹比对）→ E5 [actor] 写复现包 → Gate2 真人

设计约束（与计划逐条对应）：
* 一切 LLM 触点经 ``touchpoint(name, request)`` 回调；本模块不 import 网关、不含模型 ID。
* 安装/样例/修复都发生在**任务容器内**（由 runner 决定），本模块只调度与计数。
* 验收不过 → ``diagnose_repair`` 触点，最多 ``max_repairs`` 次；仍不过即诚实结案
  （``FAILED``，记首个失败码与首失败点）。
* 每次修复如实计 ``assisted=True``（不计入「无辅助完成」）。
* 会话数、轮数、墙钟由调用方传入的计数（``session_tick``）维护；本模块只累加。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol

from orchestrator.track.acceptance import Verdict, accept_engineering

TOUCHPOINTS = ("plan_install", "work_session", "diagnose_repair", "write_pack")

STATE_DONE = "DONE"
STATE_FAILED = "FAILED"
STATE_BLOCKED = "BLOCKED"


class TouchpointFn(Protocol):
    def __call__(self, name: str, request: Mapping[str, Any]) -> Mapping[str, Any]:
        ...


@dataclass
class TrackTask:
    """一个 Track 条目（登记信息；不读盘）。"""

    task_id: str          # "T1-3"
    slug: str             # "gazebo"
    track: int            # 1 | 2
    title: str
    official_sample: str
    hidden_variant: str
    budget_sessions: int = 20
    max_repairs: int = 3
    evidence_contract: "Mapping[str, Any] | None" = None

    def to_dict(self) -> "dict[str, Any]":
        return {"task_id": self.task_id, "slug": self.slug, "track": self.track,
                "title": self.title, "official_sample": self.official_sample,
                "hidden_variant": self.hidden_variant,
                "budget_sessions": self.budget_sessions,
                "max_repairs": self.max_repairs,
                **({"evidence_contract": dict(self.evidence_contract)}
                   if self.evidence_contract else {})}


@dataclass
class LoopResult:
    task_id: str
    state: str
    events: "list[dict[str, Any]]" = field(default_factory=list)
    first_failure: "str | None" = None
    sessions: int = 0
    repairs: int = 0
    assisted: bool = False
    acceptance: "dict[str, Any] | None" = None

    def to_dict(self) -> "dict[str, Any]":
        return {"task_id": self.task_id, "state": self.state,
                "events": list(self.events), "first_failure": self.first_failure,
                "sessions": self.sessions, "repairs": self.repairs,
                "assisted": self.assisted, "acceptance": self.acceptance}


class EngineeringLoop:
    """E0–E5 调度器。宿主侧回调：

    * ``touchpoint(name, request)``：``plan_install`` / ``work_session`` /
      ``diagnose_repair`` / ``write_pack``（生产上各对应一次 headless 会话）；
    * ``fingerprint_fn(task)``：E1 环境指纹（返回 dict；失败即 BLOCKED）；
    * ``evidence_fn(task, *, phase)``：宿主侧从容器/产物目录取验收证据
      （``phase`` ∈ {"official_sample", "hidden_variant", "independent_rerun"}）；
      ``work_session`` 触点的 return 只作 actor 自述，不进证据；
    * ``fingerprint_mismatches_fn(task)``：可选，返回不匹配码列表（版本冒充负控）；
    * ``accept_fn(evidence, mismatches)``：默认 ``acceptance.accept_engineering``。
    """

    def __init__(self, task: TrackTask, *, touchpoint: TouchpointFn,
                 fingerprint_fn: Callable[[TrackTask], Mapping[str, Any]],
                 evidence_fn: Callable[..., Mapping[str, Any]],
                 accept_fn: Callable[..., Verdict] = accept_engineering,
                 fingerprint_mismatches_fn: "Callable[[TrackTask], list[str]] | None" = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.task = task
        self.touchpoint = touchpoint
        self.fingerprint_fn = fingerprint_fn
        self.evidence_fn = evidence_fn
        self.accept_fn = accept_fn
        self.mismatches_fn = fingerprint_mismatches_fn or (lambda _t: [])
        self.clock = clock

    # -- 记录 -------------------------------------------------------------
    def _event(self, res: LoopResult, kind: str, **kw: Any) -> None:
        res.events.append({"ts": round(self.clock(), 3), "kind": kind, **kw})

    def _call(self, res: LoopResult, name: str, request: Mapping[str, Any]
              ) -> Mapping[str, Any]:
        assert name in TOUCHPOINTS, name
        res.sessions += 1
        if res.sessions > self.task.budget_sessions:
            raise RuntimeError(f"{self.task.task_id}: 会话帽 {self.task.budget_sessions} 越界")
        resp = self.touchpoint(name, request)
        self._event(res, "touchpoint", name=name,
                    ok=bool((resp or {}).get("ok")), sessions=res.sessions)
        return resp or {}

    # -- 主流程 -----------------------------------------------------------
    def run(self) -> LoopResult:
        res = LoopResult(task_id=self.task.task_id, state=STATE_BLOCKED)
        self._event(res, "E0_register", task=self.task.to_dict())

        # E1 环境指纹（宿主）
        try:
            fp = dict(self.fingerprint_fn(self.task) or {})
        except Exception as exc:                                # noqa: BLE001
            self._event(res, "E1_fingerprint", ok=False, error=f"{type(exc).__name__}: {exc}")
            res.first_failure = "FINGERPRINT_UNAVAILABLE"
            return res
        self._event(res, "E1_fingerprint", ok=bool(fp), sha=fp.get("sha256"))
        if not fp:
            res.first_failure = "FINGERPRINT_UNAVAILABLE"
            return res

        # E2 安装
        try:
            self._call(res, "plan_install",
                       {"task": self.task.to_dict(), "phase": "install"})
        except Exception as exc:                                # noqa: BLE001
            self._event(res, "E2_install", ok=False, error=str(exc))
            res.first_failure = res.first_failure or "INSTALL_FAILED"
            res.state = STATE_FAILED
            return res

        # E3 + E4 + 修复环
        attempt = 0
        while True:
            attempt += 1
            req = {"task": self.task.to_dict(), "phase": "official_sample",
                   "attempt": attempt}
            if self.task.evidence_contract:
                req["evidence_contract"] = dict(self.task.evidence_contract)
            resp = self._call(res, "work_session", req)
            evidence = self.evidence_fn(self.task, phase="official_sample")
            hidden = self.evidence_fn(self.task, phase="hidden_variant")
            rerun = self.evidence_fn(self.task, phase="independent_rerun")
            merged = dict(evidence)
            merged.setdefault("schema", "simpraxis.track.engineering_evidence.v1")
            merged["hidden_variant"] = dict(hidden)
            merged["independent_rerun"] = dict(rerun)
            verdict = self.accept_fn(merged, fingerprint_mismatches=self.mismatches_fn(self.task),
                                    check_pack=False)   # README/manifest 在 E5 由打包器验收
            self._event(res, "E4_accept", ok=verdict.accepted, level=verdict.level,
                        reasons=list(verdict.reasons), actor_said_ok=bool(resp.get("ok")))
            if verdict.accepted:
                res.acceptance = verdict.to_dict()
                break
            if res.first_failure is None:
                res.first_failure = verdict.reasons[0] if verdict.reasons else "ACCEPT_REJECT"
            if attempt > self.task.max_repairs:
                self._event(res, "E4_exhausted", repairs=res.repairs)
                res.state = STATE_FAILED
                res.acceptance = verdict.to_dict()
                return res
            res.repairs += 1
            res.assisted = True
            self._call(res, "diagnose_repair",
                       {"task": self.task.to_dict(), "attempt": attempt,
                        "reasons": list(verdict.reasons),
                        "detail": verdict.detail})

        # E5 写复现包
        try:
            self._call(res, "write_pack",
                       {"task": self.task.to_dict(), "phase": "write_pack"})
        except Exception as exc:                                # noqa: BLE001
            self._event(res, "E5_write_pack", ok=False, error=str(exc))
            res.state = STATE_FAILED
            return res
        res.state = STATE_DONE
        self._event(res, "DONE", sessions=res.sessions, repairs=res.repairs)
        return res
