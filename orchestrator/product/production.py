"""T1 真实生产执行链（SimPraxis 1.1 A 批，离线演练）。

* 生产/演示物理分根与配置显式（``modes``）：生产队列拒绝 toy/mock 标识任务、
  fixture 批准与 mock 会话；无真实能力即阻塞，绝不回退 ToyHandler。
* 会话运行器协议：``ContainerSessionRunner``（真实能力门控；A 批不实跑）
  与 ``RehearsalSessionRunner``（离线全链演练，显式 rehearsal 标记，只有
  ``allow_rehearsal=True`` 的测试/演练可注入）。
* 全局单活动槽 + 每单租约 + 代次 fencing（``TaskStore``）；心跳独立于模型
  输出；租约过期先查原进程/容器/未决副作用再决定接管。
* 副作用三态（已预留/已确认/结果未知）；新会话先占额度；结果未知停在待
  对账不自动重试。
* 宿主从任务单 + 获准 KB 摘要 + 冻结验收协议自动形成每轮输入（任务受控
  目录生成，无外部工程师提示文件依赖）；每轮查库至多启动一次 + 真实故障后
  一次（T3 ``TwoLookupPolicy``）。
* 做完与送达分离：结果摘要/证据报告先落库并 fenced 终结；通知独立重试，
  失败只补通知不重做实验。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.product.acceptance import (
    AcceptancePlan, TwoLookupPolicy, freeze_instrument_error, plan_acceptance,
    record_quadrants, run_l3_controls, verify_claim)
from orchestrator.product.budget import BudgetExceeded, BudgetGuard
from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.evidence_check import verify_summary
from orchestrator.product.feishu_offline import (
    MockFeishuTransport, NotificationManager, OfflineGateStore,
    build_result_card)
from orchestrator.product.gate1 import can_start
from orchestrator.product.modes import (
    assert_production_config, assert_production_task, claim_root_mode,
    is_toy_task)
from orchestrator.product.report_render import render_all
from orchestrator.product.result_schema import (
    Candidate, EvidenceItem, MediaItem, ResultBody, ResultSummary, TaskSpec,
    compute_candidate_digest, dump_summary, finalize_digest)
from orchestrator.product.retrieval import RetrievalIndex
from orchestrator.product.session_meter import SessionMeter
from orchestrator.product.task_store import TaskStore
from orchestrator.product.execution_health import (
    assess_takeover_decision, classify_health)

PRODUCTION_RESULT_SCHEMA = "simpraxis.product.production_result.v1"


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _now_ms() -> int:
    return int(time.time() * 1000)


def _now_iso(now_ms: int | None = None) -> str:
    t = (now_ms / 1000.0) if now_ms is not None else time.time()
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


@dataclass
class SessionRoundRequest:
    task_id: str
    revision: int
    round_no: int
    goal: str
    statement: str
    kb_summaries: list[dict[str, Any]]
    acceptance_plan: dict[str, Any]
    workspace: str
    input_path: str
    prompt_path: str
    timeout_s: int = 1800
    previous_error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in (
            "task_id", "revision", "round_no", "goal", "statement",
            "kb_summaries", "acceptance_plan", "workspace", "input_path",
            "prompt_path", "timeout_s", "previous_error")}


@dataclass
class SessionRoundResult:
    ok: bool
    session_id: str
    rc: int = 0
    artifacts: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    stdout: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "session_id": self.session_id, "rc": self.rc,
                "artifacts": dict(self.artifacts),
                "usage": dict(self.usage), "error": self.error,
                "stdout": self.stdout[-2000:]}


class SessionRunnerBase:
    kind = "abstract"
    real_capability = False
    session_model = "production-session"

    def run_round(self, request: SessionRoundRequest, *,
                  progress_cb: "Callable[[dict[str, Any]], None] | None" = None,
                  clock: Callable[[], float] | None = None
                  ) -> SessionRoundResult:
        raise NotImplementedError

    def probe(self, task_id: str, task_dir: Path) -> dict[str, Any]:
        return {"process_alive": False, "container_running": False,
                "result_ready": (task_dir / "state" /
                                 "pending_result.json").is_file(),
                "result_published": (task_dir / "result" /
                                     "result.json").is_file()}


class ContainerSessionRunner(SessionRunnerBase):
    """真实容器会话运行器（依赖显式 executor 配置；A 批不实跑）。

    真正启动由宿主服务注入 ``launcher(request, spec) -> SessionRoundResult``；
    未配置 executor 或 launcher 时 ``real_capability=False`` 且显式阻塞，
    绝不回退 toy/mock。argv 构造复用 ``session_launch`` 的零凭据约定。
    """

    kind = "container"

    def __init__(self, config: ProductConfig, *,
                 launcher: "Callable[[SessionRoundRequest, dict[str, Any]], SessionRoundResult] | None" = None):
        executor = dict((config.extra or {}).get("executor") or {})
        self.image = str(executor.get("image", "")).strip()
        self.network = str(executor.get("network", "none"))
        self.launcher = launcher
        self.session_model = str(executor.get("session_model",
                                             "production-session"))
        self.real_capability = bool(
            executor.get("kind") == "container" and self.image
            and launcher is not None)

    def build_spec(self, request: SessionRoundRequest) -> dict[str, Any]:
        """构造零凭据容器启动规格（不启动；供 B 批宿主服务接续）。"""
        if not self.image:
            raise ProductError("NO_REAL_EXECUTION_CAPABILITY",
                               "未配置 executor.image")
        if self.network not in ("none", "internal"):
            raise ProductError("BAD_EXECUTOR_NETWORK", self.network)
        ws = Path(request.workspace)
        return {
            "argv": ["docker", "run", "--rm", "-i", "--name",
                     f"simpraxis-prod-{uuid.uuid4().hex[:10]}",
                     "--network", self.network, "--user", "1000:1000",
                     "--workdir", "/work", "--volume", f"{ws}:/work:rw",
                     self.image],
            "workspace": str(ws),
            "readonly_materials": [request.input_path, request.prompt_path],
            "credential_env_absent": True,
            "model_ref": "stage:production-execute",
        }

    def run_round(self, request: SessionRoundRequest, *,
                  progress_cb=None, clock=None) -> SessionRoundResult:
        if not self.real_capability:
            raise ProductError(
                "NO_REAL_EXECUTION_CAPABILITY",
                "无真实容器会话能力（executor/launcher 未配置）；阻塞不回退")
        spec = self.build_spec(request)
        return self.launcher(request, spec)  # type: ignore[misc]


class RehearsalSessionRunner(SessionRunnerBase):
    """离线全链演练运行器（显式 fake；非生产，``rehearsal=True``）。

    ``script`` 逐轮行为：{"mode": "ok"|"error", "error": "..."}；
    ``artifact_builder(request, round_no, previous_error)`` 返回 artifacts。
    """

    kind = "rehearsal"
    session_model = "rehearsal-session"

    def __init__(self, *, artifact_builder: Callable[
            [SessionRoundRequest, int, str], Mapping[str, Any]],
            script: "list[dict[str, Any]] | None" = None,
            alive_during_run: bool = False,
            progress_steps: int = 2,
            clock: Callable[[], float] | None = None):
        self.artifact_builder = artifact_builder
        self.script = list(script or [])
        self.calls: list[dict[str, Any]] = []
        self.alive_during_run = alive_during_run
        self.progress_steps = max(0, int(progress_steps))
        self.clock = clock or time.time
        self._last_probe = {"process_alive": False,
                            "container_running": False}

    def run_round(self, request: SessionRoundRequest, *,
                  progress_cb=None, clock=None) -> SessionRoundResult:
        clk = clock or self.clock
        self.calls.append({"round_no": request.round_no,
                           "task_id": request.task_id,
                           "workspace": request.workspace})
        step = (self.script[request.round_no - 1]
                if request.round_no - 1 < len(self.script) else {"mode": "ok"})
        if self.alive_during_run:
            self._last_probe = {"process_alive": True,
                                "container_running": True}
        for i in range(self.progress_steps):
            if progress_cb is not None:
                progress_cb({"step": "progress", "index": i + 1,
                             "ts_ms": int(clk() * 1000),
                             "workspace": request.workspace})
        mode = step.get("mode", "ok")
        if mode == "error":
            self._last_probe = {"process_alive": False,
                                "container_running": False}
            err = str(step.get("error", "simulated session failure"))
            return SessionRoundResult(ok=False, session_id=f"{request.task_id}"
                                      f"-r{request.round_no}", rc=1,
                                      error=err)
        if mode == "crash_unknown":
            self._last_probe = {"process_alive": False,
                                "container_running": False}
            raise ProductError("SIMULATED_CRASH", "会话中断（副作用结果未知）")
        artifacts = dict(self.artifact_builder(request, request.round_no,
                                               request.previous_error) or {})
        # 写入本次轮次工作区（任务受控目录）
        ws = Path(request.workspace)
        ws.mkdir(parents=True, exist_ok=True, mode=0o700)
        (ws / "session_receipt.json").write_text(
            json.dumps({"round_no": request.round_no,
                        "input_sha256": _sha_file(Path(request.input_path)),
                        "prompt_sha256": _sha_file(Path(request.prompt_path)),
                        "artifact_keys": sorted(artifacts),
                        "rehearsal": True}, ensure_ascii=False,
                       sort_keys=True) + "\n", encoding="utf-8")
        self._last_probe = {"process_alive": False,
                            "container_running": False}
        return SessionRoundResult(
            ok=True, session_id=f"{request.task_id}-r{request.round_no}",
            rc=0, artifacts=artifacts,
            usage=dict(step.get("usage") or {}))

    def probe(self, task_id: str, task_dir: Path) -> dict[str, Any]:
        return {**self._last_probe,
                "result_ready": (task_dir / "state" /
                                 "pending_result.json").is_file(),
                "result_published": (task_dir / "result" /
                                     "result.json").is_file()}


@dataclass
class ProductionContext:
    store: TaskStore
    config: ProductConfig
    task: dict[str, Any]
    owner: str
    generation: int
    lease_ttl_s: int = 120

    def task_dir(self) -> Path:
        return self.store.task_dir(self.task["task_id"])

    def task_path(self, area: str, rel: str = "") -> Path:
        return self.store.task_path(self.task["task_id"], area, rel)


def _default_l3_controls(case_kind: str, plan: AcceptancePlan) -> dict[str, Any]:
    """L3 仪器正负控（合成，不依赖题目答案）：正控过、假成功/边界错被拒。"""
    if case_kind == "positive_control":
        artifact = {
            "claimed_success": True, "tool_path": "synthetic-tool",
            "claimed_metrics": {"passed_cases": 1, "cases_total": 1},
            "claimed_unit": plan.items[0].unit if plan.items else "",
            "raw_states": [{"control": "positive"}],
            "answered_criteria": [it.id for it in plan.items],
            "criteria_evidence": {it.id: {"v": 1} for it in plan.items},
        }
        evaluator = lambda st, ctx: {"passed": True,  # noqa: E731
                                     "cases_total": 1, "passed_cases": 1}
    elif case_kind == "fake_success":
        artifact = {"claimed_success": True, "video": "fake.mp4",
                    "claimed_unit": plan.items[0].unit if plan.items else ""}
        evaluator = lambda st, ctx: {"passed": True}  # noqa: E731
    else:
        artifact = {
            "claimed_success": True, "tool_path": "synthetic-tool",
            "claimed_unit": plan.items[0].unit if plan.items else "",
            "raw_states": [{"control": "boundary_error"}],
            "answered_criteria": [it.id for it in plan.items],
            "criteria_evidence": {it.id: {"v": 0} for it in plan.items},
        }
        evaluator = lambda st, ctx: {"passed": False}  # noqa: E731
    res = verify_claim(plan=plan, artifact=artifact,
                       host_evaluator=evaluator)
    return {"accepted": res["verdict"] == "success", "codes": res["codes"],
            "verdict": res["verdict"], "case_kind": case_kind}


class ProductionHandler:
    """生产任务处理器：检索 → 冻结验收 → 会话轮次 → 宿主复核 → 报告 → 发布。"""

    def __init__(self, config: ProductConfig, runner: SessionRunnerBase, *,
                 kb_root: "str | Path",
                 host_evaluator: Callable[[Mapping[str, Any], Mapping[str, Any]],
                                          Mapping[str, Any]],
                 instrument_checker: "Callable[[str, AcceptancePlan], Mapping[str, Any]] | None" = None,
                 plan_context: "Mapping[str, Any] | None" = None,
                 notification_transport: Any | None = None,
                 allow_rehearsal: bool = False,
                 clock: Callable[[], float] | None = None,
                 disk_usage: "Callable[[Path], Any] | None" = None,
                 retrieval_factory: "Callable[[str | Path], RetrievalIndex] | None" = None,
                 authorized_link_hosts: "list[str] | None" = None):
        assert_production_config(config)
        self.config = config
        self.runner = runner
        rkind = str(getattr(runner, "kind", type(runner).__name__))
        rmodel = str(getattr(runner, "session_model", "mock-session"))
        if "toy" in rkind.lower() or "mock" in rkind.lower() \
                or "mock" in rmodel.lower():
            raise ProductError("PRODUCTION_REJECTS_TOY_OR_MOCK_RUNNER",
                               f"生产拒绝 toy/mock 运行器：{rkind}")
        if rkind == "rehearsal" and not allow_rehearsal:
            raise ProductError("REHEARSAL_NOT_ALLOWED",
                               "rehearsal 运行器须显式 allow_rehearsal=True")
        if runner.kind == "container" and not runner.real_capability:
            raise ProductError("NO_REAL_EXECUTION_CAPABILITY",
                               "真实执行能力未就绪（阻塞不回退）")
        self.kb_root = Path(kb_root)
        self.host_evaluator = host_evaluator
        self.instrument_checker = instrument_checker or _default_l3_controls
        self.plan_context = dict(plan_context or {})
        self.allow_rehearsal = bool(allow_rehearsal)
        self.clock = clock or time.time
        self.disk_usage = disk_usage
        self.notification_transport = notification_transport
        self.authorized_link_hosts = list(authorized_link_hosts or [])
        self._retrieval_factory = retrieval_factory
        self._retrieval_instances: dict[str, RetrievalIndex] = {}

    # -- 检索（可区分降级/不可达/零命中） -----------------------------------
    def _retrieval(self, kb_root: Path) -> RetrievalIndex:
        key = str(kb_root)
        if key in self._retrieval_instances:
            return self._retrieval_instances[key]
        if self._retrieval_factory is not None:
            idx = self._retrieval_factory(kb_root)
        else:
            sidx = (self.config.extra or {}).get("semantic_index_dir")
            idx = RetrievalIndex(kb_root, semantic_index_dir=sidx or False)
        self._retrieval_instances[key] = idx
        return idx

    def _search(self, store: TaskStore, task_id: str, query: str,
                phase: str, kb_root: Path | None = None) -> dict[str, Any]:
        idx = self._retrieval(kb_root or self.kb_root)
        log_path = store.task_path(task_id, "evidence", "retrieval.jsonl")
        res = idx.search(query, top_k=5, phase=phase, log_path=log_path)
        return {
            "status": res["status"], "mode": res["mode"],
            "semantic_status": res["semantic_status"],
            "fallback_reason": res["fallback_reason"],
            "no_match_branch": res["no_match_branch"],
            "hits": [{"source_id": h["source_id"],
                      "relpath": h["relpath"], "sha256": h["sha256"],
                      "locator": h["locator"], "version": h["version"],
                      "title": h["title"]} for h in res["hits"]],
        }

    # -- 主流程 -------------------------------------------------------------
    def __call__(self, task: dict[str, Any], ctx: ProductionContext
                 ) -> dict[str, Any]:
        store = ctx.store
        tid = task["task_id"]
        owner = ctx.owner
        gen = int(ctx.generation)
        version = int(task.get("version", 1))
        guard = BudgetGuard(self.config, ctx.task_dir(), clock=self.clock,
                            disk_usage=self.disk_usage)
        guard.begin_active()
        rehearsal = self.runner.kind == "rehearsal"
        lookups: list[dict[str, Any]] = []
        fault_lookups: list[dict[str, Any]] = []
        rounds: list[dict[str, Any]] = []
        usage_rows: list[dict[str, Any]] = []
        kb_delivered: list[dict[str, Any]] = []
        session_effects: list[str] = []
        try:
            plan_res = plan_acceptance(
                task["statement"], context=self.plan_context,
                designer=f"designer:auto:{tid}",
                executor=f"executor:{self.runner.kind}:{owner}",
                judge="judge:host")
            if plan_res["status"] == "needs_clarification":
                return self._publish(
                    store, task, ctx, {
                        "schema": PRODUCTION_RESULT_SCHEMA,
                        "task_id": tid, "status": "needs_clarification",
                        "clarifications": plan_res["clarifications"],
                        "verdict": "needs_clarification",
                        "sessions_started": 0, "rehearsal": rehearsal,
                    }, result_status="external_blocked",
                    detail={"code": "NEEDS_CLARIFICATION"})
            plan: AcceptancePlan = plan_res["plan"]
            plan_dict = plan.to_dict()
            store.fenced_write_checkpoint(tid, owner, gen,
                                          "acceptance_plan_frozen", {
                                              "level": plan.level,
                                              "frozen_digest": plan.frozen_digest,
                                              "level_reason": plan.level_reason,
                                              "items": [it.public_dict()
                                                        for it in plan.items],
                                              "public_plan": plan.public_dict(),
                                          })
            # 查库 #1：启动（目标/版本/环境）
            policy = TwoLookupPolicy(
                lambda q, phase: self._search(ctx.store, tid, q, phase))
            start = policy.startup_lookup(
                task["statement"], version=str(task.get("bank_version", "")),
                environment=str(task.get("environment", "")))
            lookups.append(start["lookup"])
            kb_summaries = list(start.get("hits") or [])
            kb_delivered.extend(kb_summaries)
            # L3 正负控先跑；正控失败不得进入正式求解
            if plan.level in ("L2", "L3"):
                ctrl = run_l3_controls(plan, self.instrument_checker)
                store.fenced_write_checkpoint(tid, owner, gen,
                                              "l3_controls", ctrl)
                if not ctrl["passed"]:
                    return self._publish(
                        store, task, ctx, {
                            "schema": PRODUCTION_RESULT_SCHEMA,
                            "task_id": tid, "status": "blocked_by_controls",
                            "verdict": "restricted",
                            "control_report": ctrl, "plan_level": plan.level,
                            "plan_digest": plan.frozen_digest,
                            "sessions_started": 0, "rehearsal": rehearsal,
                            "quadrants": record_quadrants(
                                unattended_completion={"ready": False,
                                                       "blocked": "positive_control"},
                                engineering_scientific={"verdict": "restricted"},
                                knowledge_used=[], notification_signoff={
                                    "status": "not_sent"}),
                        }, result_status="external_blocked",
                        detail={"code": ctrl["code"]})
            if plan.level == "L4":
                return self._publish_l4(store, task, ctx, plan, lookups,
                                        rehearsal)
            last_error = ""
            attempts = 0
            max_rounds = max(0, int(self.config.max_sessions))
            while attempts < max_rounds:
                attempts += 1
                round_no = attempts
                # 第 1 轮走全量前置检查；修复轮已由 note_repair_round 授权
                guard.before_session(include_repair=(attempts == 1))
                ws = ctx.task_path("work", f"round-{round_no}")
                ws.mkdir(parents=True, exist_ok=True, mode=0o700)
                input_path = ws / "input.json"
                prompt_path = ws / "prompt.md"
                input_doc = {
                    "task_id": tid, "round": round_no,
                    "statement": task["statement"],
                    "acceptance_plan": plan.public_dict(),
                    "kb_summaries": kb_summaries,
                    "previous_error": last_error,
                    "workspace": str(ws),
                }
                input_text = json.dumps(input_doc, ensure_ascii=False,
                                        indent=2, sort_keys=True) + "\n"
                input_path.write_text(input_text, encoding="utf-8")
                prompt_text = (
                    "# 任务\n" + str(task["statement"]) + "\n\n"
                    "## 验收协议（冻结）\n" +
                    json.dumps(plan.public_dict(), ensure_ascii=False,
                               indent=2, sort_keys=True) + "\n\n"
                    "## 获准 KB 摘要\n" +
                    "\n".join(f"- {h.get('title', '')} "
                              f"[{h.get('locator', '')}]"
                              for h in kb_summaries) + "\n")
                prompt_path.write_text(prompt_text, encoding="utf-8")
                for p in (input_path, prompt_path):
                    try:
                        p.chmod(0o600)
                    except OSError:
                        pass
                input_digest = _sha_text(input_text + prompt_text)
                eff_key = TaskStore.effect_key(
                    tid, version, f"session-round-{round_no}", input_digest)
                reserve = store.reserve_effect(
                    tid, eff_key, "session_budget",
                    payload={"round": round_no, "input_digest": input_digest,
                             "workspace": str(ws)})
                if reserve["action"] == "skip":
                    return self._publish(
                        store, task, ctx, self._result_doc(
                            task, plan, rounds, lookups, kb_delivered,
                            rehearsal, guard,
                            extra={"status": "effect_already_confirmed",
                                   "verdict": "restricted",
                                   "error": "同轮会话额度已确认，拒绝重放"}),
                        result_status="external_blocked",
                        detail={"code": "EFFECT_ALREADY_CONFIRMED"})
                if reserve["action"] == "reconcile":
                    return self._publish(
                        store, task, ctx, self._result_doc(
                            task, plan, rounds, lookups, kb_delivered,
                            rehearsal, guard,
                            extra={"status": "needs_reconciliation",
                                   "verdict": "restricted",
                                   "effect_state": reserve["state"],
                                   "error": "副作用状态未决，停在待对账不自动重试"}),
                        result_status="external_blocked",
                        detail={"code": "EFFECT_RECONCILIATION_REQUIRED"})
                session_effects.append(eff_key)
                guard.note_session_started()
                meter = SessionMeter(
                    ctx.task_path("state", "sessions.jsonl"),
                    hard_cap_sessions=self.config.max_sessions)
                sid = f"{tid}-r{round_no}"
                meter.start_session(session_id=sid,
                                    touchpoint="production_execute",
                                    model=self.runner.session_model)
                req = SessionRoundRequest(
                    task_id=tid, revision=version, round_no=round_no,
                    goal=task["statement"], statement=task["statement"],
                    kb_summaries=list(kb_summaries),
                    acceptance_plan=plan.public_dict(), workspace=str(ws),
                    input_path=str(input_path), prompt_path=str(prompt_path),
                    previous_error=last_error)
                hb_state = {"lost": False}

                def _progress(rec: Mapping[str, Any]) -> None:
                    ok = store.renew_execution(
                        tid, owner, gen, ctx.lease_ttl_s, progress=True)
                    if not ok:
                        hb_state["lost"] = True
                    try:
                        progress_log = ctx.task_path(
                            "state", "progress.jsonl")
                        with progress_log.open("a", encoding="utf-8") as fh:
                            fh.write(json.dumps({
                                "ts_ms": int(self.clock() * 1000),
                                **dict(rec)}, ensure_ascii=False,
                                sort_keys=True) + "\n")
                    except OSError:
                        pass

                if not store.renew_execution(tid, owner, gen,
                                             ctx.lease_ttl_s):
                    raise ProductError("FENCED_OUT", "心跳续约失败（代次丢失）")
                # 独立心跳线程：与模型输出无关，静默期仍续租约/活动槽
                import threading
                hb_stop = threading.Event()
                hb_interval = max(0.02, min(float(ctx.lease_ttl_s) / 4.0,
                                            30.0))

                def _hb_loop() -> None:
                    while not hb_stop.wait(hb_interval):
                        if not store.renew_execution(
                                tid, owner, gen, ctx.lease_ttl_s):
                            hb_state["lost"] = True
                            return

                hb_thread = threading.Thread(target=_hb_loop, daemon=True,
                                             name=f"hb-{tid}-{round_no}")
                hb_thread.start()
                crashed = False
                try:
                    res = self.runner.run_round(req, progress_cb=_progress,
                                                clock=self.clock)
                    run_error = None
                except Exception as exc:  # noqa: BLE001
                    crashed = True
                    run_error = f"{type(exc).__name__}: {exc}"
                    res = SessionRoundResult(
                        ok=False, session_id=sid, rc=1, error=run_error)
                finally:
                    hb_stop.set()
                    hb_thread.join(timeout=max(1.0, hb_interval * 2))
                meter.finish_session(
                    session_id=sid, usage=(res.usage or None),
                    exit_status="OK" if res.ok else "ERROR")
                if crashed:
                    # 会话中断：外部结果未知 → 不当作已确认，也不自动重试
                    store.mark_effect_unknown(tid, eff_key, detail={
                        "session_id": sid, "error": res.error})
                    rounds.append(res.to_dict())
                    store.fenced_write_checkpoint(
                        tid, owner, gen, f"round_{round_no}_receipt", {
                            "ok": False, "session_id": res.session_id,
                            "crashed": True, "usage_status": "UNKNOWN",
                            "rehearsal": rehearsal,
                        })
                    doc = self._result_doc(
                        task, plan, rounds, lookups, kb_delivered,
                        rehearsal, guard, extra={
                            "status": "session_outcome_unknown",
                            "verdict": "restricted",
                            "error": res.error,
                            "quadrants": record_quadrants(
                                unattended_completion={
                                    "sessions_started": guard.sessions_used},
                                engineering_scientific={
                                    "verdict": "restricted",
                                    "reason": "session_outcome_unknown"},
                                knowledge_used=kb_delivered,
                                notification_signoff={"status": "not_sent"}),
                        })
                    return self._publish(
                        store, task, ctx, doc,
                        result_status="external_blocked",
                        detail={"code": "SESSION_OUTCOME_UNKNOWN"})
                # 会话已占用：失败/异常也算；正常返回后记 confirmed
                store.confirm_effect(tid, eff_key, detail={
                    "ok": res.ok, "session_id": res.session_id,
                    "error": res.error})
                usage_rows.append({"round": round_no, "session_id": sid,
                                   "ok": res.ok, "error": res.error})
                rounds.append(res.to_dict())
                store.fenced_write_checkpoint(
                    tid, owner, gen, f"round_{round_no}_receipt", {
                        "ok": res.ok, "session_id": res.session_id,
                        "usage_status": ("UNKNOWN" if not res.usage
                                         else "recorded"),
                        "rehearsal": rehearsal,
                    })
                if hb_state["lost"]:
                    raise ProductError("FENCED_OUT", "会话期心跳丢失")
                if not res.ok:
                    last_error = res.error or "session failed"
                    # 真实故障后再检索（第二次也是最后一次查库）
                    if attempts >= 2 or self.config.max_repair_rounds < 1:
                        break
                    guard.note_repair_round()
                    try:
                        rel = policy.fault_relookup(
                            last_error, fault_id=f"round-{round_no}",
                            version=str(task.get("bank_version", "")))
                        lookups.append(rel["lookup"])
                        fault_lookups.append(rel["lookup"])
                        kb_delivered.extend(list(rel.get("hits") or []))
                        kb_summaries = list(rel.get("hits") or [])
                    except ProductError as exc:
                        rounds.append({"fault_relookup_error": exc.code,
                                       "detail": exc.detail})
                        break
                    continue
                # 宿主独立复核
                artifact = dict(res.artifacts or {})
                verdict = verify_claim(
                    plan=plan, artifact=artifact,
                    host_evaluator=self.host_evaluator,
                    reserved_inputs=plan.hidden_inputs)
                if verdict["verdict"] == "fail" and any(
                        c in ("HOST_RECOMPUTE_FAILED", "PLAN_TAMPERED")
                        for c in verdict["codes"]):
                    rec = freeze_instrument_error(
                        json.dumps(verdict["codes"], ensure_ascii=False),
                        result_digest=_sha_text(_canon(artifact)),
                        repair_record_path=ctx.task_path(
                            "state", "repair_records.jsonl"))
                    return self._publish(
                        store, task, ctx, self._result_doc(
                            task, plan, rounds, lookups, kb_delivered,
                            rehearsal, guard, extra={
                                "status": "instrument_error_frozen",
                                "verdict": "restricted",
                                "instrument_repair": rec,
                                "verification": verdict}),
                        result_status="external_blocked",
                        detail={"code": "INSTRUMENT_ERROR_FROZEN"})
                doc = self._finalize_result(
                    store, task, ctx, plan, res, artifact, verdict, rounds,
                    lookups, kb_delivered, usage_rows, guard, rehearsal)
                store.fenced_write_checkpoint(tid, owner, gen,
                                              "verification", {
                                                  "verdict": verdict["verdict"],
                                                  "codes": verdict["codes"],
                                                  "evidence_ok": doc[
                                                      "evidence_ok"]})
                return self._publish(store, task, ctx, doc,
                                     result_status=self._status_for(verdict),
                                     detail={"verdict": verdict["verdict"],
                                             "generation": gen})
            # 轮次耗尽 / 会话失败
            doc = self._result_doc(
                task, plan, rounds, lookups, kb_delivered, rehearsal, guard,
                extra={"status": "execution_failed",
                       "verdict": "external_blocked",
                       "error": last_error or "no successful round"})
            return self._publish(store, task, ctx, doc,
                                 result_status="external_blocked",
                                 detail={"code": "EXECUTION_FAILED"})
        except BudgetExceeded as exc:
            row = {"rounds": rounds, "lookups": lookups,
                   "kb_delivered": kb_delivered, "rehearsal": rehearsal,
                   "budget": exc.snapshot, "code": exc.code,
                   "detail": exc.detail, "quadrants": record_quadrants(
                       unattended_completion={"stopped": exc.code},
                       engineering_scientific={"verdict": "resource_exhausted"},
                       knowledge_used=kb_delivered,
                       notification_signoff={"status": "not_sent"})}
            try:
                return self._publish(
                    store, task, ctx, self._simple_doc(task, row),
                    result_status="resource_exhausted",
                    detail={"code": exc.code, "budget": exc.snapshot})
            except ProductError:
                raise
        except ProductError:
            raise
        finally:
            guard.end_active()

    # -- 结果构造/发布 ------------------------------------------------------
    def _simple_doc(self, task: Mapping[str, Any], payload: Mapping[str, Any]
                    ) -> dict[str, Any]:
        return {"schema": PRODUCTION_RESULT_SCHEMA,
                "task_id": task["task_id"], **dict(payload)}

    def _result_doc(self, task, plan, rounds, lookups, kb_delivered,
                    rehearsal, guard, *, extra: Mapping[str, Any] | None = None
                    ) -> dict[str, Any]:
        base = {
            "schema": PRODUCTION_RESULT_SCHEMA,
            "task_id": task["task_id"],
            "revision": int(task.get("version", 1)),
            "plan_level": plan.level,
            "plan_digest": plan.frozen_digest,
            "plan_public": plan.public_dict(),
            "rounds": rounds,
            "lookups": lookups,
            "kb_delivered": kb_delivered,
            "rehearsal": rehearsal,
            "runner_kind": self.runner.kind,
            "budget_snapshot": {
                "sessions_used": guard.sessions_used,
                "max_sessions": self.config.max_sessions,
                "repair_rounds_used": guard.repair_rounds_used,
                "max_repair_rounds": self.config.max_repair_rounds,
            },
            "quadrants": record_quadrants(
                unattended_completion={"sessions_started": guard.sessions_used},
                engineering_scientific={"verdict": (extra or {}).get(
                    "verdict", "restricted")},
                knowledge_used=kb_delivered,
                notification_signoff={"status": "not_sent"}),
        }
        base.update(dict(extra or {}))
        return base

    def _publish_l4(self, store, task, ctx, plan, lookups, rehearsal
                    ) -> dict[str, Any]:
        doc = self._result_doc(
            task, plan, [], lookups, [], rehearsal,
            _NoopGuard(), extra={
                "status": "restricted_missing_prerequisites",
                "verdict": "restricted",
                "doable_part": plan.doable_part,
                "supplement_conditions": plan.supplement_conditions,
                "quadrants": record_quadrants(
                    unattended_completion={"sessions_started": 0},
                    engineering_scientific={
                        "verdict": "restricted",
                        "doable_part": plan.doable_part,
                        "supplement_conditions": plan.supplement_conditions,
                        "full_win_claimed": False},
                    knowledge_used=lookups,
                    notification_signoff={"status": "not_sent"}),
            })
        return self._publish(store, task, ctx, doc,
                             result_status="partial",
                             detail={"code": "L4_RESTRICTED"})

    @staticmethod
    def _status_for(verdict: Mapping[str, Any]) -> str:
        if verdict["verdict"] == "success":
            return "success"
        if verdict["verdict"] == "negative":
            return "negative"
        return "partial"

    def _finalize_result(self, store, task, ctx, plan, res, artifact,
                         verdict, rounds, lookups, kb_delivered, usage_rows,
                         guard, rehearsal) -> dict[str, Any]:
        tid = task["task_id"]
        root = ctx.task_dir()
        ev_dir = ctx.task_path("evidence")
        ev_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        ev_items: list[EvidenceItem] = []
        media_items: list[MediaItem] = []
        today = _now_iso()[:10]

        def _add_file(src: Path, name: str, kind: str, label: str,
                      *, media_caption: str = "",
                      what_shows: str = "", anchor: str = "") -> str:
            dst = ev_dir / name
            dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copyfile(src, dst)
            dst.chmod(0o600)
            rel = str(dst.relative_to(root))
            sha = _sha_file(dst)
            eid = f"ev-{name.replace('/', '-').replace('.', '-')}"
            ev_items.append(EvidenceItem(
                id=eid, label=label, kind=kind, path=rel, sha256=sha,
                source_locator=f"task:{tid}/work", date=today,
                note=f"宿主落盘（{self.runner.kind}）"))
            if kind in ("image", "video") or media_caption:
                media_items.append(MediaItem(
                    id=eid, anchor=anchor or eid, path=rel, sha256=sha,
                    caption=media_caption or label,
                    what_it_shows=what_shows or label,
                    source_locator=f"task:{tid}/work", date=today,
                    kind=kind if kind in ("image", "video") else "image"))
            return rel

        raw_states = artifact.get("raw_states")
        raw_path = None
        if isinstance(raw_states, list) and raw_states:
            p = ctx.task_path("evidence", "raw_states.json")
            p.write_text(json.dumps(raw_states, ensure_ascii=False, indent=2,
                                    sort_keys=True) + "\n", encoding="utf-8")
            p.chmod(0o600)
            rel = str(p.relative_to(root))
            raw_path = rel
            ev_items.append(EvidenceItem(
                id="ev-raw-states", label="原始状态记录（宿主重算输入）",
                kind="record", path=rel, sha256=_sha_file(p),
                source_locator=f"task:{tid}/rounds", date=today,
                note="宿主独立评估器从此重算关键指标"))
        tool_src = artifact.get("tool_path")
        tool_rel = None
        if tool_src and Path(str(tool_src)).is_file():
            tool_rel = _add_file(Path(str(tool_src)), "tool.py", "script",
                                 "候选可复用脚本")
        for name, src in (artifact.get("deliverables") or {}).items():
            if Path(str(src)).is_file():
                _add_file(Path(str(src)), str(name), "artifact",
                          f"交付件 {name}")
        for idx, med in enumerate(artifact.get("media") or []):
            mp = Path(str(med.get("path", "")))
            if mp.is_file():
                kind = str(med.get("kind", "image"))
                _add_file(mp, f"media/{idx}-{mp.name}", kind,
                          str(med.get("caption", mp.name)),
                          media_caption=str(med.get("caption", mp.name)),
                          what_shows=str(med.get("what_it_shows", "")),
                          anchor=f"media-{idx}")
        summary = ResultSummary(
            task=TaskSpec(
                task_id=tid, statement=task["statement"],
                question_bank_version=str(task.get("bank_version", "")),
                track=f"track_{task.get('track')}",
                success_criteria=[it.requirement for it in plan.items],
                required_answers=list(plan.required_answers),
                verification_method=f"{plan.level}: {plan.level_reason}",
                authorized_resources=list(
                    (task.get("environment") or {}).get("authorized_resources",
                                                        [])),
                environment=_canon(task.get("environment") or {}),
                visibility="private",
                gate1_binding_digest=str(task.get("gate1_digest", ""))),
            result=ResultBody(
                task_digest="td-" + _sha_text(_canon(task))[:12],
                experiment_version={
                    "engine": "simpraxis.product",
                    "runner_kind": self.runner.kind,
                    "rehearsal": rehearsal,
                    "plan_digest": plan.frozen_digest},
                environment={"runner": self.runner.kind,
                             "rehearsal": rehearsal},
                evidence=ev_items,
                verdict={
                    "text": (verdict["verdict"] + " " + ",".join(
                        verdict["codes"])).strip(),
                    "scope_qualifier": f"在 {plan.level} 冻结验收范围内",
                    "positive": verdict["verdict"] == "success"},
                boundaries=["受控离线生产演练，非真实外部实验"
                            if rehearsal else "生产受限范围"],
                limitations=sorted(set(verdict["codes"])),
                media=media_items,
                rerun={"entry": "python -m orchestrator.product.cli --config "
                                "<config> report " + tid,
                       "commands": ["宿主独立评估器重算 raw_states.json"],
                       "note": "复跑入口仅读任务结果与原始状态"},
                cost=[{"item": "会话次数", "value": str(guard.sessions_used),
                       "status": "known"},
                      {"item": "美元成本", "value": "UNKNOWN",
                       "status": "unknown"}],
                unknowns=["美元成本 UNKNOWN（不把 0 网关呼量写作 0 总费用）"],
                headline=f"生产任务 {tid} 结果报告（{verdict['verdict']}）",
                scope_statement=f"验收等级 {plan.level}；等级依据："
                                f"{plan.level_reason}",
                checks_statement=f"宿主复核：{verdict['verdict']}"
                                 f"（分母 {verdict['denominator']}）",
                what_done=["按冻结协议运行并宿主独立重算"],
                what_not_done=["未把自报当证据；未自动入库或外发"],
                what_next=["用户查看报告并决定是否逐项签收"],
                history_note=f"引擎 SimPraxis 1.1 A 批离线演练于 {today}",
                improvements=[]),
            candidates=self._build_candidates(artifact, plan))
        finalize_digest(summary)
        summary_path = ctx.task_path("result", "summary.json")
        summary_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        dump_summary(summary, summary_path)
        render_dir = ctx.task_path("result", "render")
        render_res = render_all(summary_path, render_dir, root=root)
        doc = self._result_doc(
            task, plan, rounds, lookups, kb_delivered, rehearsal, guard,
            extra={
                "status": "completed",
                "verdict": verdict["verdict"],
                "verification": verdict,
                "raw_states_path": raw_path,
                "tool_path": tool_rel,
                "result_digest": summary.result_digest,
                "summary_path": str(summary_path.relative_to(root)),
                "render": {k: render_res[k] for k in (
                    "out_dir", "files", "evidence_ok", "downgraded",
                    "missing_ids", "mismatch_ids", "result_digest")},
                "evidence_ok": render_res["evidence_ok"],
                "quadrants": record_quadrants(
                    unattended_completion={
                        "sessions_started": guard.sessions_used,
                        "rehearsal": rehearsal},
                    engineering_scientific={
                        "verdict": verdict["verdict"],
                        "codes": verdict["codes"],
                        "denominator": verdict["denominator"]},
                    knowledge_used=kb_delivered,
                    notification_signoff={"status": "not_sent"}),
            })
        return doc

    @staticmethod
    def _build_candidates(artifact: Mapping[str, Any],
                          plan: AcceptancePlan) -> list[Candidate]:
        raw = artifact.get("candidate")
        if not isinstance(raw, Mapping):
            return []
        cand = Candidate(
            id=str(raw.get("id", "c1")), title=str(raw.get("title", "")),
            problem=str(raw.get("problem", "")),
            approach=str(raw.get("approach", "")),
            applicable_conditions=str(raw.get("applicable_conditions", "")),
            failed_attempts=str(raw.get("failed_attempts", "")),
            limitations=str(raw.get("limitations", "")),
            source_evidence=list(raw.get("source_evidence") or ["ev-raw-states"]),
            scripts=[dict(s) for s in (raw.get("scripts") or [])],
            rights_visibility=dict(raw.get("rights_visibility") or {}))
        cand.candidate_version_digest = compute_candidate_digest(cand)
        return [cand]

    def _publish(self, store, task, ctx, doc, *, result_status: str,
                 detail: Mapping[str, Any] | None = None) -> dict[str, Any]:
        tid = task["task_id"]
        pending = ctx.task_path("state", "pending_result.json")
        pending.write_text(json.dumps(doc, ensure_ascii=False, indent=2,
                                      sort_keys=True) + "\n",
                           encoding="utf-8")
        try:
            pending.chmod(0o600)
        except OSError:
            pass
        out = store.fenced_publish(tid, ctx.owner, int(ctx.generation), doc,
                                   result_status, detail=detail)
        return {"published": True, "result_status": result_status,
                "state": out["state"], "verdict": doc.get("verdict", ""),
                "generation": int(ctx.generation)}

    # -- 通知（独立于实验；失败只补通知） -----------------------------------
    def notify_task(self, task_id: str, *, transport: Any | None = None,
                    transport_mode: str = "ok") -> dict[str, Any]:
        store = TaskStore(self.config.root)
        try:
            task = store.get_task(task_id)
            result_path = store.task_path(task_id, "result", "result.json")
            if not result_path.is_file():
                raise ProductError("RESULT_NOT_READY", "任务尚无结果，不能通知")
            doc = json.loads(result_path.read_text(encoding="utf-8"))
            if isinstance(transport, OfflineGateStore):
                raise ProductError("BAD_TRANSPORT", "transport 传入 Mock/真实传输")
            tr = transport or self.notification_transport or \
                MockFeishuTransport(transport_mode if transport is None
                                    else "ok")
            gpath = store.task_path(task_id, "state",
                                    "notification_gate.sqlite")
            gate_store = OfflineGateStore(gpath)
            try:
                mgr = NotificationManager(gate_store, tr)
                nkey = f"notify:{task_id}:rev{int(task.get('version', 1))}"
                prev_state = mgr.state(nkey)
                if prev_state == "sent":
                    return {"status": "sent", "skipped": True,
                            "experiment_rerun": False}
                if prev_state == "unknown":
                    prev = gate_store.notification(nkey)
                    if prev is not None and not prev["reconciled"]:
                        raise ProductError(
                            "SEND_OUTCOME_UNKNOWN",
                            "上次通知结果不明：先 reconcile 再重试")
                summary_doc = None
                sp = store.task_path(task_id, "result", "summary.json")
                if sp.is_file():
                    summary_doc = json.loads(sp.read_text(encoding="utf-8"))
                pending_path = store.task_path(
                    task_id, "state", "pending_result.json")
                if summary_doc is None and pending_path.is_file():
                    summary_doc = json.loads(
                        pending_path.read_text(encoding="utf-8"))
                res = (summary_doc or {}).get("result") or {}
                verdict = res.get("verdict") or {}
                card = build_result_card(
                    task_id=task_id,
                    card_version=int(task.get("version", 1)),
                    result_summary={
                        "verdict": str(verdict.get("text", doc.get(
                            "verdict", ""))),
                        "scope": str(verdict.get("scope_qualifier", "")),
                        "checks": str(res.get("checks_statement", "")),
                        "limitations": list(res.get("limitations") or []),
                        "rerun_entry": str((res.get("rerun") or {}).get(
                            "entry", "")),
                        "key_values": {"report": str(doc.get("status", ""))},
                    },
                    candidates=list(summary_doc.get("candidates") or []
                                    if summary_doc else []),
                    media=[],
                    report_url=None,
                    video={"available": False, "caption": "无视频（如未留存）"},
                    attachments=[{"name": "report.html"}],
                    authorized_link_hosts=list(self.authorized_link_hosts))
                existing_keys = {
                    e["effect_key"] for e in store.list_effects(task_id)
                    if e["kind"] == "notification"}
                attempt = 1
                while TaskStore.effect_key(
                        task_id, int(task.get("version", 1)),
                        f"notification-attempt-{attempt}",
                        _sha_text(_canon(card))) in existing_keys:
                    attempt += 1
                ekey = TaskStore.effect_key(
                    task_id, int(task.get("version", 1)),
                    f"notification-attempt-{attempt}",
                    _sha_text(_canon(card)))
                eff = store.reserve_effect(task_id, ekey, "notification",
                                           payload={"card_key": nkey})
                if eff["action"] == "reconcile":
                    raise ProductError(
                        "EFFECT_RECONCILIATION_REQUIRED",
                        "通知副作用未决，先核对回执")
                out = mgr.send(
                    task_id=task_id, notification_key=nkey,
                    recipient=self.config.human_approver_id, card=card)
                if out.get("status") == "sent":
                    store.confirm_effect(task_id, ekey,
                                         detail={"send_outcome": "sent",
                                                 "message_id":
                                                 out.get("message_id", "")})
                    return {"status": "sent", "experiment_rerun": False,
                            "notification": out,
                            "card_links": card.get("link_check")}
                if out.get("status") == "unknown":
                    store.mark_effect_unknown(
                        task_id, ekey, detail={"send_outcome": "unknown"})
                    return {"status": "unknown", "experiment_rerun": False,
                            "attempts": out.get("attempts"),
                            "error": out.get("error", ""),
                            "local_report_readable": True,
                            "reconcile_required": True}
                store.confirm_effect(
                    task_id, ekey, detail={"send_outcome": "failed",
                                           "error": out.get("error", "")})
                return {"status": out.get("status", "failed"),
                        "experiment_rerun": False,
                        "attempts": out.get("attempts"),
                        "error": out.get("error", ""),
                        "local_report_readable": True,
                        "reconcile_required": False}
            finally:
                gate_store.close()
        finally:
            store.close()


class _NoopGuard:
    sessions_used = 0
    repair_rounds_used = 0


class ProductionWorker:
    """生产后台工作进程：全局单活动槽 + 代次 fencing + 过期接管审查。"""

    def __init__(self, config: ProductConfig, handler: ProductionHandler, *,
                 owner: str | None = None, lease_ttl_s: int = 120,
                 probe_fn: "Callable[[Mapping[str, Any]], Mapping[str, Any]] | None" = None):
        assert_production_config(config)
        self.config = config
        claim_root_mode(config.root, "production")
        self.store = TaskStore(config.root)
        self.handler = handler
        self.owner = owner or f"prod-{uuid.uuid4().hex[:8]}"
        self.lease_ttl_s = lease_ttl_s
        self.probe_fn = probe_fn

    def _probe(self, task: Mapping[str, Any]) -> dict[str, Any]:
        if self.probe_fn is not None:
            return dict(self.probe_fn(task) or {})
        if hasattr(self.handler, "runner") and hasattr(
                self.handler.runner, "probe"):
            return dict(self.handler.runner.probe(
                task["task_id"],
                self.store.task_dir(task["task_id"])) or {})
        return {"process_alive": False, "container_running": False}

    def reconcile_stale(self, *, now_ms: int | None = None
                        ) -> list[dict[str, Any]]:
        """租约过期先查原进程/容器/未决副作用再决定（不盲起第二会话）。"""
        now = now_ms if now_ms is not None else _now_ms()
        out: list[dict[str, Any]] = []
        for holding in self.store.expired_holdings(now_ms=now):
            tid = holding["task_id"]
            try:
                task = self.store.get_task(tid)
            except ProductError:
                continue
            unresolved = [e for e in self.store.unresolved_effects(tid)
                          if e["state"] in ("reserved", "unknown")]
            probe = self._probe(task)
            pending = self.store.task_path(tid, "state", "pending_result.json")
            probe.setdefault("result_ready", pending.is_file())
            probe.setdefault("result_published",
                             self.store.task_path(
                                 tid, "result", "result.json").is_file())
            decision = assess_takeover_decision(
                holding=holding, probe=probe,
                unresolved_effects=unresolved, now_ms=now)
            if decision["action"] == "wait_alive":
                self._event(tid, "takeover_wait_alive",
                            {"owner": self.owner, **decision}, now)
                out.append({"task_id": tid, "action": "wait_alive"})
                continue
            if decision["action"] == "needs_reconciliation":
                self._event(tid, "reconciliation_required",
                            {"owner": self.owner, **decision}, now)
                out.append({"task_id": tid, "action": "needs_reconciliation",
                            "effects": decision.get("effects", [])})
                continue
            # 接管：递增代次（旧持有者 fencing 失效）
            leased = self.store.acquire_execution_slot(
                tid, self.owner, self.lease_ttl_s, takeover=True, now_ms=now)
            if leased is None:
                out.append({"task_id": tid, "action": "takeover_failed"})
                continue
            gen = int(leased["lease_generation"])
            if decision["action"] == "take_over_no_new_session" and \
                    pending.is_file():
                try:
                    doc = json.loads(pending.read_text(encoding="utf-8"))
                    status = doc.get("result_status_override") or (
                        "success" if doc.get("verdict") == "success"
                        else "negative" if doc.get("verdict") == "negative"
                        else "partial")
                    self.store.fenced_publish(tid, self.owner, gen, doc,
                                              status,
                                              detail={"recovered_publish": True,
                                                      "generation": gen},
                                              now_ms=now)
                    self._event(tid, "takeover_published_pending_result",
                                {"generation": gen}, now)
                    out.append({"task_id": tid,
                                "action": "take_over_no_new_session",
                                "generation": gen})
                    continue
                except ProductError as exc:
                    self._event(tid, "takeover_publish_failed",
                                {"code": exc.code, "detail": exc.detail}, now)
            # 明确中止或回队（回队后由普通扫描重新领取，仍受预算/副作用约束）
            self.store.release_execution(tid, self.owner, gen, requeue=True,
                                         now_ms=now)
            self._event(tid, "takeover_requeued",
                        {"generation": gen, "reason": decision["reason"]},
                        now)
            out.append({"task_id": tid, "action": "take_over_requeue",
                        "generation": gen})
        return out

    def _event(self, task_id: str, kind: str, detail: Mapping[str, Any],
               now_ms: int) -> None:
        with self.store._tx() as conn:  # noqa: SLF001
            self.store._event(conn, task_id, kind, detail, now_ms)  # noqa: SLF001

    def run_once(self, *, now_ms: int | None = None) -> dict[str, Any]:
        now = now_ms if now_ms is not None else _now_ms()
        reconciled = self.reconcile_stale(now_ms=now)
        results: list[dict[str, Any]] = []
        started = 0
        for task in self.store.list_tasks(state="queued"):
            tid = task["task_id"]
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
                self._event(tid, "production_blocked",
                            {"code": exc.code, "detail": exc.detail,
                             "owner": self.owner}, now)
                results.append({"task_id": tid, "started": False,
                                "reason": exc.code, "detail": exc.detail})
                continue
            ok, reason = can_start(self.store, tid, config=self.config,
                                   now_ms=now)
            if not ok:
                self._event(tid, "gate1_start_blocked",
                            {"reason": reason}, now)
                results.append({"task_id": tid, "started": False,
                                "reason": reason})
                continue
            leased = self.store.acquire_execution_slot(
                tid, self.owner, self.lease_ttl_s, now_ms=now)
            if leased is None:
                results.append({"task_id": tid, "started": False,
                                "reason": "global_slot_busy_or_lease"})
                continue
            started += 1
            gen = int(leased["lease_generation"])
            ctx = ProductionContext(store=self.store, config=self.config,
                                    task=leased, owner=self.owner,
                                    generation=gen,
                                    lease_ttl_s=self.lease_ttl_s)
            try:
                outcome = dict(self.handler(leased, ctx) or {})
                results.append({"task_id": tid, "started": True,
                                "generation": gen, "outcome": outcome})
            except ProductError as exc:
                self._event(tid, "worker_error",
                            {"owner": self.owner, "generation": gen,
                             "error": f"{exc.code}: {exc.detail}"}, now)
                if exc.code != "FENCED_OUT":
                    self.store.release_execution(tid, self.owner, gen,
                                                 requeue=False, now_ms=now)
                results.append({"task_id": tid, "started": True,
                                "generation": gen, "error": exc.code,
                                "detail": exc.detail})
            except Exception as exc:  # noqa: BLE001
                self._event(tid, "worker_error",
                            {"owner": self.owner, "generation": gen,
                             "error": f"{type(exc).__name__}: {exc}"}, now)
                self.store.release_execution(tid, self.owner, gen,
                                             requeue=False, now_ms=now)
                results.append({"task_id": tid, "started": True,
                                "generation": gen,
                                "error": f"{type(exc).__name__}: {exc}"})
            finally:
                cur = self.store.get_task(tid)
                if cur["state"] in ("running", "verifying") and \
                        cur["lease_owner"] == self.owner and \
                        int(cur["lease_generation"]) == gen:
                    # 处理器未发布：保留状态待接管审查，不自动重复副作用
                    self.store.release_execution(tid, self.owner, gen,
                                                 requeue=False, now_ms=now)
        return {"owner": self.owner, "reconciled": reconciled,
                "started": started, "results": results}
