"""Track 2 问答闭环 R0–R4（拆解 → 选最小可验证主张 → 研究闭环 → 报告；回调注入）。

对应 S2e Plan §2.2：

    R0 [actor] 拆解题面 → 子问清单 + 关键主张 + 方案骨架
    R1 选最小可验证主张（宿主核对每个主张对应一个可登记指标）
    R2 每个主张走既有流程：G-DESIGN → K0 登记冻结 → K2–K8 → 独立复跑
    R3 [actor] 写答案报告（子问覆盖表 + 实证引用 + 边界）
    R4 审查 + Gate2 真人

约束：
* 本模块不 import 网关、不含模型 ID；研究闭环（R2）以 ``research_fn`` 注入
  （生产上是 S2d 的 driver/回调链；单测用 fake）。
* 主张的判词必须来自 host（``verdict_source == "host"``）——actor 自报一律不算证据。
* 主张不可登记（没有可登记指标）不是失败，而是被 R1 剔除并如实写进边界。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol

from orchestrator.track import acceptance as A
from orchestrator.track.acceptance import Verdict, accept_question
from orchestrator.track.engineering_loop import (STATE_BLOCKED, STATE_DONE,
                                                 STATE_FAILED, TrackTask)

TOUCHPOINTS = ("decompose_question", "write_answer")


class TouchpointFn(Protocol):
    def __call__(self, name: str, request: Mapping[str, Any]) -> Mapping[str, Any]:
        ...


@dataclass
class QuestionResult:
    task_id: str
    state: str
    events: "list[dict[str, Any]]" = field(default_factory=list)
    first_failure: "str | None" = None
    sessions: int = 0
    repairs: int = 0
    assisted: bool = False
    claims: "list[dict[str, Any]]" = field(default_factory=list)
    acceptance: "dict[str, Any] | None" = None

    def to_dict(self) -> "dict[str, Any]":
        return {"task_id": self.task_id, "state": self.state,
                "events": list(self.events), "first_failure": self.first_failure,
                "sessions": self.sessions, "repairs": self.repairs,
                "assisted": self.assisted, "claims": list(self.claims),
                "acceptance": self.acceptance}


class QuestionLoop:
    """R0–R4 调度器。

    * ``touchpoint(name, request)``：``decompose_question`` / ``write_answer``；
    * ``claim_registrable_fn(claim)`` → ``(ok, metric_id|"")``：宿主可登记性核对；
    * ``research_fn(claim)`` → dict，须含 host 判定的 ``verdict`` 与
      ``evidence{report_sha256, independent_rerun{ok,n_diffs}}``；
    * ``accept_fn(evidence)``：默认 ``acceptance.accept_question``。
    """

    def __init__(self, task: TrackTask, *, touchpoint: TouchpointFn,
                 claim_registrable_fn: Callable[[Mapping[str, Any]], "tuple[bool, str]"],
                 research_fn: Callable[[Mapping[str, Any]], Mapping[str, Any]],
                 evidence_fn: Callable[[Mapping[str, Any]], Mapping[str, Any]],
                 accept_fn: Callable[..., Verdict] = accept_question,
                 clock: Callable[[], float] = time.time,
                 max_repairs: int = 2) -> None:
        self.task = task
        self.touchpoint = touchpoint
        self.claim_registrable_fn = claim_registrable_fn
        self.research_fn = research_fn
        self.evidence_fn = evidence_fn
        self.accept_fn = accept_fn
        self.clock = clock
        self.max_repairs = max_repairs

    def _event(self, res: QuestionResult, kind: str, **kw: Any) -> None:
        res.events.append({"ts": round(self.clock(), 3), "kind": kind, **kw})

    def _call(self, res: QuestionResult, name: str, request: Mapping[str, Any]
              ) -> Mapping[str, Any]:
        assert name in TOUCHPOINTS, name
        res.sessions += 1
        if res.sessions > self.task.budget_sessions:
            raise RuntimeError(f"{self.task.task_id}: 会话帽 {self.task.budget_sessions} 越界")
        resp = self.touchpoint(name, request)
        self._event(res, "touchpoint", name=name,
                    ok=bool((resp or {}).get("ok")), sessions=res.sessions)
        return resp or {}

    def run(self) -> QuestionResult:
        res = QuestionResult(task_id=self.task.task_id, state=STATE_BLOCKED)
        self._event(res, "R0_decompose_request", task=self.task.to_dict())
        try:
            raw = self._call(res, "decompose_question",
                             {"task": self.task.to_dict(), "phase": "decompose"})
            plan = dict(raw.get("response") or raw)   # 执行器返回壳 → 取 response 本体
        except Exception as exc:                                # noqa: BLE001
            self._event(res, "R0_decompose", ok=False, error=str(exc))
            res.first_failure = "DECOMPOSE_FAILED"
            res.state = STATE_FAILED
            return res
        subquestions = [s for s in (plan.get("subquestions") or []) if isinstance(s, Mapping)]
        claims = [c for c in (plan.get("claims") or []) if isinstance(c, Mapping)]
        self._event(res, "R0_decompose", subquestions=len(subquestions),
                    claims=len(claims))
        if not subquestions or not claims:
            res.first_failure = "DECOMPOSE_INCOMPLETE"
            res.state = STATE_FAILED
            return res

        # R1 可登记性核对（宿主）
        registrable: "list[dict[str, Any]]" = []
        rejected_claims: "list[dict[str, Any]]" = []
        for claim in claims:
            ok, metric = self.claim_registrable_fn(claim)
            row = {"id": str(claim.get("id")), "claim": dict(claim),
                   "registrable": bool(ok), "metric": metric}
            (registrable if ok else rejected_claims).append(row)
        self._event(res, "R1_registrability", registrable=len(registrable),
                    rejected=len(rejected_claims))
        if not registrable:
            res.first_failure = "NO_OPERATIONAL_CLAIM"
            res.state = STATE_FAILED
            return res

        # R2 逐主张研究闭环（host 判词）
        researched: "list[dict[str, Any]]" = []
        for row in registrable:
            out = dict(self.research_fn(row["claim"]) or {})
            item = {"id": row["id"], "metric": row["metric"],
                    "verdict": out.get("verdict"),
                    "verdict_source": out.get("verdict_source"),
                    "evidence": dict(out.get("evidence") or {}),
                    "research_ok": bool(out.get("ok"))}
            researched.append(item)
            self._event(res, "R2_research", claim=row["id"], ok=item["research_ok"],
                        verdict=item["verdict"])
        res.claims = researched
        if not any(c["research_ok"] for c in researched):
            res.first_failure = "RESEARCH_FAILED"
            res.state = STATE_FAILED
            return res

        # R3 写答案报告 + R4 宿主验收（最多 max_repairs 次）
        attempt = 0
        verdict = None
        while True:
            attempt += 1
            hypothesis = {
                "task": self.task.to_dict(),
                "subquestions": subquestions,
                "claims": researched,
                "rejected_claims": [{"id": r["id"], "reason": "not_registrable"}
                                    for r in rejected_claims],
            }
            try:
                self._call(res, "write_answer", hypothesis)
            except Exception as exc:                            # noqa: BLE001
                self._event(res, "R3_write_answer", ok=False, error=str(exc))
                res.first_failure = res.first_failure or "WRITE_ANSWER_FAILED"
                res.state = STATE_FAILED
                return res
            evidence = dict(self.evidence_fn(hypothesis))
            verdict = self.accept_fn(evidence)
            self._event(res, "R4_accept", ok=verdict.accepted, reasons=list(verdict.reasons))
            if verdict.accepted:
                res.acceptance = verdict.to_dict()
                break
            if res.first_failure is None:
                res.first_failure = verdict.reasons[0] if verdict.reasons else "ACCEPT_REJECT"
            # 宿主侧拒因（主张未审计/自报/无实证）actor 改写报告也修不了 →
            # 不再烧会话重写答案（仪器/证据面问题，如实结案）。
            host_side = {A.Q_SELF_REPORTED, A.Q_CLAIM_UNAUDITED, A.Q_NO_EMPIRICAL_CLAIM,
                         A.Q_NO_NC, A.Q_MISSING_REQUIRED_ROLE}
            if any(str(r).startswith(A.Q_MISSING_REQUIRED_ROLE + ":")
                   for r in verdict.reasons):
                res.state = STATE_FAILED
                res.acceptance = verdict.to_dict()
                return res
            if set(verdict.reasons) <= host_side:
                res.state = STATE_FAILED
                res.acceptance = verdict.to_dict()
                return res
            if attempt > self.max_repairs:
                res.state = STATE_FAILED
                res.acceptance = verdict.to_dict()
                return res
            res.repairs += 1
            res.assisted = True
        res.state = STATE_DONE
        self._event(res, "DONE", sessions=res.sessions, repairs=res.repairs)
        return res
