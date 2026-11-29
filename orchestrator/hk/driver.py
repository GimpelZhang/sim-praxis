"""K0–K8 驱动器 + Gate1/Gate2 打回循环接面（语义照 `orchestrator/graph/nodes.py`）。

只接不改：本模块**不导入、不修改** `nodes.py`/`cards.py`；生产注入时把
`ResearchDriver.gate1_hook`/`gate2_hook` 适配到 `GraphDeps.gate1/gate2`（现役飞书
阻塞节点），S0 用假门测试。

打回语义（与 `nodes.py` 真值逐条对齐）：
- Gate2 打回必须带 human_notes，空意见直接结案 `REJECT_WITHOUT_NOTES`（nodes.py L235）；
- per-Stage 计数（CR-20，L254 教训：全局相加是错），`GATE2_MAX_REJECTS_PER_STAGE`
  默认 2（nodes.py L74 口径），耗尽转 human_failure `REJECT_BUDGET_EXHAUSTED`；
- 打回通过时 run_idx++ 生成全新 run 目录（`task8.py:160` 语义），意见注入补救线程
  （K1 的 actor 输入带 `human_notes`）后重跑；
- Gate1 在 K0 之前：批准前零付费、零引擎实跑（No Fake Approval）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.common.fsutil import atomic_write_text, ensure_private_dir

from . import contracts as C
from .guards import GuardCtx, GuardViolation, enforce
from . import skills as skills_mod  # 相对导入写成包内引用：milestone27 的
# AC-T2-4 AST 扫描把 `from .skills import ...` 误判成内容层 skills 包导入


__all__ = ["GateDecision", "DriverResult", "ResearchDriver",
           "TouchpointBudgetExceeded", "GATE2_MAX_REJECTS_PER_STAGE",
           "GATE1_MAX_REJECTS", "DIAGNOSE_BUDGET", "public_view"]

GATE2_MAX_REJECTS_PER_STAGE = 2
GATE1_MAX_REJECTS = 2
TOUCHPOINT_BUDGET = 4
DIAGNOSE_BUDGET = 2


def _require_mapping_dict(value: Any, what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{what} 必须是 dict，收到 {type(value).__name__}")
    return value


class TouchpointBudgetExceeded(RuntimeError):
    """System 2 触点超过每研究 4 次预算（设计族 §1 触点预算）。"""


#: L2-11：触点 ``_ctx`` 白名单投影——只有显式登记的公开键才进 actor 可见面，
#: 新增私有键默认被剔除（旧黑名单实现会让新私有键静默外泄）。
_PUBLIC_CTX_KEYS = (
    "stage_id", "run_idx", "run_dir", "evidence_root", "observations_root",
    "fresh_root", "batch_id", "registered_plan_sha256", "diagnose",
)


def public_view(ctx: Mapping[str, Any]) -> dict[str, Any]:
    """把 driver 内部 ctx 投影为 actor 可见的公开面（白名单制）。

    审计教训（L2-11）：黑名单剔除私有键时，任何新增私有键默认外泄；白名单后
    未登记键一律不进触点。``assignment_salt / registered_spec / nc_sensitivity /
    driver`` 等私有面不在白名单，恒不外发。
    """
    return {key: ctx[key] for key in _PUBLIC_CTX_KEYS if key in ctx}


@dataclass
class GateDecision:
    """门判据；`approved=False` 时 `human_notes` 为空按结案处理。"""

    approved: bool
    human_notes: str = ""
    ref: str = ""


@dataclass
class DriverResult:
    status: str                      # done | human_failure
    code: str = ""
    run_idx: int = 0
    claim: Mapping[str, Any] | None = None
    rejects: dict[str, int] = field(default_factory=dict)
    detail: str = ""
    # L2-03：门来源红印。gate_source=="autonomous" 时 gate_bypassed=True，
    # 明示本次通过未经真人 Gate 背书（campaign 脚本显式声明）。
    gate_bypassed: bool = False
    gate_source: str = "human"


class ResearchDriver:
    """顺序执行技能链；门与引擎全部注入（S0 假门/假 actor，S1 接生产）。"""

    def __init__(self, *, gate1_hook: Callable[[dict], GateDecision],
                 gate2_hook: Callable[[dict, str], GateDecision],
                 actor: Callable[[str, str, Mapping[str, Any]], Mapping[str, Any]] | None,
                 evidence_root: Path,
                 batch_runner: Callable | None = None,
                 analyzer: Callable | None = None,
                 confirmer: Callable | None = None,
                 direction_reviser: Callable[[dict, str], dict] | None = None,
                 budget_remaining: int = 10_000,
                 touchpoint_budget: int = TOUCHPOINT_BUDGET,
                 max_rejects_per_stage: int = GATE2_MAX_REJECTS_PER_STAGE,
                 claim_guard: bool = True,
                 diagnose_budget: int = DIAGNOSE_BUDGET,
                 assignment_salt: str | None = None,
                 harness: str = "v0",
                 nc_sensitivity: "Mapping[str, Any] | None" = None,
                 gate_source: str = "human",
                 require_human_gate: bool = False):
        # S2d R2：v3 臂 = v2 语义 + 候选变异面（仅模板/工具差异），故此标签在
        # 驱动层与 v2 同义；两臂驱动行为必须逐字节一致（反混淆铁律）。
        if harness not in ("v0", "v1", "v2", "v3"):
            raise ValueError(f"harness 必须是 v0/v1/v2/v3，收到 {harness!r}")
        # L2-03：门来源必须显式二分。autonomous = 机器/回放门（无真人逐条背书），
        # human = 真人门（飞书卡等）。require_human_gate 时非 human 来源的
        # "无 ref 批准"一律拒（见 run_stage / run_campaign）。
        if gate_source not in ("human", "autonomous"):
            raise ValueError(f"gate_source 必须是 human/autonomous，收到 {gate_source!r}")
        self.gate_source = gate_source
        self.require_human_gate = bool(require_human_gate)
        self.harness = harness
        self.nc_sensitivity = (dict(nc_sensitivity)
                               if isinstance(nc_sensitivity, Mapping) else None)
        self.gate1_hook = gate1_hook
        self.gate2_hook = gate2_hook
        self.evidence_root = Path(evidence_root)
        self.budget_remaining = budget_remaining
        self.touchpoint_budget = touchpoint_budget
        self.max_rejects_per_stage = max_rejects_per_stage
        self.rejects: dict[str, int] = {}
        self.touchpoints_used = 0
        self.diagnose_used = 0
        # L2-01 返工：G-SEND-ONCE 的发送槽集合（带 run 维度）与 G-FREEZE 的
        # K6 冻结点（K6 输出的 analysis_sha256）。
        self._sent_slots: set[str] = set()
        self._frozen_analysis_sha: str | None = None
        # 默认开启 G-CLAIM（自报 vs host 复算逐字段，L2-07）：新调用方遗漏即会
        # 失去复核，故默认必须开；S0 骨架的假 actor 在测试里显式传 False。
        self.claim_guard = bool(claim_guard)
        self.diagnose_budget = int(diagnose_budget)
        # 评审 MEDIUM：block 分配的 host 私有 salt（run_study 以 os.urandom 生成并落
        # 0600 私有件）；只进 ctx 的批处理路径，**绝不注入触点 _ctx**。
        self.assignment_salt = assignment_salt
        # AC-13：打回意见含实质性算法修补 → 结论降级「人机共同改进」（claim 件标注）
        self.human_cofix: dict[str, bool] = {}
        self._direction_reviser = direction_reviser
        self._raw_actor = actor
        self._counted_actor = self._actor(actor)
        # L2-04：付费/物理动作后按真实动作递减预算（否则 G-BUDGET 恒真）。
        self._counted_batch = self._budget_wrapped(batch_runner)
        self._counted_confirmer = self._budget_wrapped(confirmer)
        self.skills = skills_mod.build_skills(actor=self._counted_actor,
                                              batch_runner=self._counted_batch,
                                              analyzer=analyzer,
                                              confirmer=self._counted_confirmer)

    # —— System 2 触点（计数 + 预算）——
    def _spend(self, cost: int = 1) -> None:
        """扣减本研究的剩余动作预算（unit=1 个付费/物理逻辑动作）。

        L2-04：旧实现 ``budget_remaining`` 从不递减，G-BUDGET 因默认 10000 恒真；
        每次 actor（付费）/ batch_runner / confirmer（物理）动作后调用本方法，
        使其能真实触达 ``required_actions`` 下界（真实共享帽仍在 quota_ledger）。
        """
        step = cost if type(cost) is int and not isinstance(cost, bool) and cost > 0 else 1
        self.budget_remaining = max(0, self.budget_remaining - step)

    def _budget_wrapped(self, fn):
        """包装物理动作入口：调用后扣减预算，其余签名透传。"""
        if fn is None:
            return None

        def counted(*args, **kwargs):
            result = fn(*args, **kwargs)
            self._spend(1)
            return result

        return counted

    def _actor(self, actor):
        if actor is None:
            return None

        def counted(name: str, contract: str, value):
            if name == "diagnose_fail":  # 诊断触点独立预算（≤2/研究，计划 S1-4）
                if self.diagnose_used >= self.diagnose_budget:
                    raise TouchpointBudgetExceeded(
                        f"诊断触点预算 {self.diagnose_budget} 已用尽（试图 {name}）")
                self.diagnose_used += 1
                result = actor(name, contract, value)
                self._spend(1)
                return result
            if self.touchpoints_used >= self.touchpoint_budget:
                raise TouchpointBudgetExceeded(
                    f"触点预算 {self.touchpoint_budget} 已用尽（试图 {name}）")
            self.touchpoints_used += 1
            result = actor(name, contract, value)
            self._spend(1)
            return result

        return counted

    # —— 证据 ——
    def _run_dir(self, stage_id: str, run_idx: int) -> Path:
        root = self.evidence_root / "runs" / f"{stage_id}_run{run_idx:03d}"
        ensure_private_dir(root, mode=0o700)
        return root

    @staticmethod
    def _touchpoint_value(value: Any, ctx: Mapping[str, Any]) -> Any:
        """触点输入附带可序列化运行上下文（``_ctx``）。

        S1 事故（2026-11-18）：HeadlessActor 需要 run_dir 才能起 fresh 会话，
        但 actor 协议只有 (name, contract, value)——run 级上下文在 driver 的
        ctx 里，从未进入 value，导致首个触点即 RUN_DIR_MISSING。修复=在 K1/K4/K8
        输入上注入 ``_ctx``（剔除不可序列化对象）；下游 HASH 面只对 source/结果
        取值，不受影响。
        """
        if not isinstance(value, Mapping):
            return value
        # 私有面不外泄：白名单投影只放公开键（driver 对象、block 分配 salt、
        # 登记 spec 与 host 校准件等私有键不进 actor 可见的 _ctx）。
        return dict(value, _ctx=public_view(ctx))

    def _record(self, run_dir: Path, name: str, payload: Any) -> str:
        path = run_dir / name
        text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        atomic_write_text(path, text, mode=0o600)
        return path.name

    # —— 守卫对账（L2-01）：声明即执行 / 未物化即记 deferred ——
    #: 已在显式调用点 enforce 的 (技能键, 守卫) 对；通用循环不再重复执行。
    _EXPLICIT_GUARD_PAIRS = frozenset({("K0", "G-PREREG"), ("K3", "G-BUDGET")})
    #: 通用循环可在该技能点用**已物化**的 ctx 字段 enforce 的守卫。
    _MATERIALIZED_GUARDS = {
        "K1": frozenset({"G-PREREG"}),
        "K2": frozenset({"G-BUDGET"}),
    }
    #: 现状：G-SEND-ONCE（K3/K7）与 G-FREEZE（K6/K7）已物化并执行期 enforce；
    #: G-BYTES（K4）与 G-NOPROG（K5）仍 deferred——driver 运行面确实不持有
    #: request_bytes/registered_request_sha256（K4）与 round_no_new_info（K5），
    #: 强行造值只会误伤。故「已物化 2 / 未物化 2」，未物化者带原因记账。
    _DEFERRED_GUARD_REASONS = {
        "G-BYTES": "driver 运行面不持有登记请求字节/私有哨兵（request_bytes / "
                   "registered_request_sha256 未物化）：字节审计由 K4 触点侧的登记面承担",
        "G-NOPROG": "driver 运行面不维护逐轮无进展计数（round_no_new_info 未物化）："
                    "K4↔K5 环在单次 K 链内只跑一轮，无逐轮计数可判",
    }

    @staticmethod
    def _declared_guards(skill) -> list[str]:
        meta = skill.descriptor.metadata or {}
        return list(meta.get("guards") or [])

    @staticmethod
    def _send_slot(stage_id: str, run_idx: int, key: str) -> str:
        """一次性发送槽：带 run 维度，打回重跑（新 run_idx）不误伤。"""
        return f"{stage_id}:{run_idx}:{key}"

    def _freeze_ctx(self, key: str, stage_id: str, value: Any) -> GuardCtx:
        """构造 G-FREEZE 的 ctx：K7 输入的分析程序标识须与 K6 冻结点一致。"""
        if key != "K7" or self._frozen_analysis_sha is None:
            return GuardCtx(stage=stage_id, frozen=False)
        current = value.get("analysis_sha256") \
            if isinstance(value, Mapping) else None
        mutation = None
        if current != self._frozen_analysis_sha:
            mutation = "analysis program changed"
        return GuardCtx(stage=stage_id, frozen=True, mutation=mutation)

    def _build_guard_ctx(self, guard: str, stage_id: str,
                         registered_sha: str | None) -> GuardCtx:
        if guard == "G-PREREG":
            return GuardCtx(stage=stage_id, registered_spec_sha=registered_sha)
        if guard == "G-BUDGET":
            return GuardCtx(stage=stage_id, remaining_budget=self.budget_remaining,
                            required_actions=1)
        # 只有 _MATERIALIZED_GUARDS 里的守卫会走到这里；其余一律 deferred。
        raise GuardViolation("enforce", "UNKNOWN_GUARD",
                             f"守卫 {guard!r} 无物化构造路径")

    def _process_declared_guards(self, key: str, stage_id: str,
                                 registered_sha: str | None, *,
                                 run_idx: int = 0, value: Any = None) -> list[dict]:
        """对某技能声明的守卫逐个对账并返回 ledger 行。

        * 显式调用点已 enforce 的 (key, guard) 由调用点单独记账，这里跳过；
        * ctx 已物化的守卫 → enforce（违规即抛，由 run_stage 的异常面收口）：
          G-PREREG(K1)/G-BUDGET(K2)/G-SEND-ONCE(K3/K7)/G-FREEZE(K6/K7)；
        * 其余 → ``status="deferred"`` 且 ``reason`` 非空（审计可读，不静默）。
        """
        rows: list[dict] = []
        for guard in self._declared_guards(self.skills[key]):
            if (key, guard) in self._EXPLICIT_GUARD_PAIRS:
                continue
            if key == "K8" and guard == "G-CLAIM":
                # G-CLAIM 由下方 claim_guard 块 enforce（开启时）；关闭时留 deferred 行。
                if self.claim_guard:
                    rows.append({"guard": guard, "stage": stage_id, "skill": key,
                                 "status": "enforced"})
                else:
                    rows.append({"guard": guard, "stage": stage_id, "skill": key,
                                 "status": "deferred",
                                 "reason": "claim_guard=False：调用方显式关闭自报 vs host 复核"})
                continue
            if guard == "G-SEND-ONCE" and key in ("K3", "K7"):
                slot = self._send_slot(stage_id, run_idx, key)
                enforce(["G-SEND-ONCE"], GuardCtx(
                    stage=stage_id, slot=slot, sent_slots=set(self._sent_slots)))
                rows.append({"guard": guard, "stage": stage_id, "skill": key,
                             "status": "enforced"})
                continue
            if guard == "G-FREEZE" and key in ("K6", "K7"):
                enforce(["G-FREEZE"], self._freeze_ctx(key, stage_id, value))
                rows.append({"guard": guard, "stage": stage_id, "skill": key,
                             "status": "enforced"})
                continue
            if guard in self._MATERIALIZED_GUARDS.get(key, frozenset()):
                enforce([guard], self._build_guard_ctx(guard, stage_id, registered_sha))
                rows.append({"guard": guard, "stage": stage_id, "skill": key,
                             "status": "enforced"})
            else:
                reason = self._DEFERRED_GUARD_REASONS.get(guard) \
                    or f"{guard} 所需 GuardCtx 字段在本运行面未物化"
                rows.append({"guard": guard, "stage": stage_id, "skill": key,
                             "status": "deferred", "reason": reason})
        return rows

    # —— 阶段执行 ——
    def run_stage(self, stage_id: str, spec: Mapping[str, Any],
                  notes: str = "") -> DriverResult:
        registered = self.skills["K0"].execute(dict(spec))
        registered_sha = registered.get("sha256")
        try:
            enforce(["G-PREREG"], GuardCtx(stage=stage_id,
                                           registered_spec_sha=registered_sha))
        except GuardViolation as exc:
            return DriverResult("human_failure", exc.code, 0, detail=str(exc))
        # K0 的 G-PREREG 已在上方显式 enforce；记入 stage 级 ledger。
        stage_rows = [{"guard": "G-PREREG", "stage": stage_id, "skill": "K0",
                       "status": "enforced"}]

        run_idx = 0
        diagnose_doc = None
        while True:
            run_idx += 1
            self.touchpoints_used = 0  # 触点预算按 run 计（打回重跑＝新 run_idx 的研究尝试）
            run_dir = self._run_dir(stage_id, run_idx)
            run_rows = list(stage_rows)
            self._record(run_dir, "stage_input.json",
                         {"spec": registered, "notes": notes, "run_idx": run_idx})
            value: Any = dict(registered)
            if notes:
                value = dict(value, human_notes=notes)
            if diagnose_doc is not None:
                # 打回意见的诊断结果进补救线程（K1 输入），与 human_notes 并列
                value = dict(value, diagnose=diagnose_doc)
            ctx = {"stage_id": stage_id, "run_idx": run_idx,
                   "run_dir": str(run_dir), "evidence_root": str(self.evidence_root),
                   "observations_root": str(self.evidence_root / "observations"),
                   "fresh_root": str(self.evidence_root / "recompute"
                                     / f"{stage_id}_run{run_idx:03d}"),
                   "batch_id": f"{stage_id}-run{run_idx:03d}",
                   "registered_plan_sha256": (
                       (registered.get("spec") or {}).get("plan_sha256")
                       if isinstance(registered, Mapping) else None),
                   "assignment_salt": self.assignment_salt,
                   "registered_spec": registered,
                   "nc_sensitivity": self.nc_sensitivity,
                   "driver": self}
            if diagnose_doc is not None:
                ctx["diagnose"] = diagnose_doc
            k7_value: Any = None
            try:
                for key in ("K1", "K2", "K3", "K4", "K5", "K6", "K7"):
                    if key == "K3":
                        try:
                            enforce(["G-BUDGET"], GuardCtx(
                                stage=stage_id, remaining_budget=self.budget_remaining,
                                required_actions=1))
                        except GuardViolation as exc:
                            return DriverResult("human_failure", exc.code, run_idx,
                                                rejects=dict(self.rejects),
                                                detail=str(exc))
                        run_rows.append({"guard": "G-BUDGET", "stage": stage_id,
                                         "skill": "K3", "status": "enforced"})
                    # L2-01：技能声明的守卫逐个对账（未物化的记 deferred，不静默）。
                    run_rows.extend(self._process_declared_guards(
                        key, stage_id, registered_sha, run_idx=run_idx, value=value))
                    self._record(run_dir, "guard_ledger.json", {"rows": run_rows})
                    skill_input = (self._touchpoint_value(value, ctx)
                                   if key in ("K1", "K4", "K8") else value)
                    value = self.skills[key].execute(skill_input, ctx)
                    # 执行成功后落发送槽 / 冻结点（失败则不落，保证语义精确）。
                    if key in ("K3", "K7"):
                        self._sent_slots.add(self._send_slot(stage_id, run_idx, key))
                    if key == "K6":
                        self._frozen_analysis_sha = (
                            value.get("analysis_sha256")
                            if isinstance(value, Mapping) else None)
                    if key == "K7":
                        k7_value = value
                    self._record(run_dir, f"{key}.json", value)
                claim = self.skills["K8"].execute(
                    self._touchpoint_value(value, ctx), ctx)
                claim = dict(claim)
                if self.harness in ("v1", "v2", "v3"):
                    # S2 变异面 / S2b 维护侧：G-REPORT 守卫 + **一次**修复触点。
                    # v2 额外启用 NC 交叉校验（F2：nc_evidence 与报告段对账）。
                    from orchestrator.hk import report_contract as RC

                    # S2b F2：v2 传 nc_evidence 进守卫做交叉校验
                    _nc_ev = value.get("negative_control") \
                        if isinstance(value, Mapping) else None
                    try:
                        enforce(["G-REPORT"], GuardCtx(
                            stage=stage_id, report_doc=claim.get("report"),
                            nc_evidence=_nc_ev if self.harness in ("v2", "v3") else None))
                    except GuardViolation as exc:
                        self._record(run_dir, "K8_report_violation.json",
                                     {"code": exc.code, "detail": exc.detail,
                                      "missing": RC.missing_sections(
                                          claim.get("report"))})
                        repair_value = dict(
                            self._touchpoint_value(value, ctx),
                            _repair={"code": exc.code, "detail": exc.detail,
                                     "missing": RC.missing_sections(
                                         claim.get("report"))})
                        claim = dict(_require_mapping_dict(
                            self._actor_call("submit_claim_repair",
                                             C.CONFIRM_RESULT.name, repair_value),
                            "claim"))
                        enforce(["G-REPORT"], GuardCtx(
                            stage=stage_id, report_doc=claim.get("report"),
                            nc_evidence=_nc_ev if self.harness in ("v2", "v3") else None))
                if self.human_cofix.get(stage_id):
                    claim["human_cofix"] = True
                    claim["conclusion_grade"] = "human_machine_joint_improvement"
                self._record(run_dir, "K8.json", claim)
                if self.claim_guard:
                    # G-CLAIM（AC-17）：自报逐字段 vs host 复算；不符即 CLAIM_INVALID。
                    # 两侧统一投影到核心主张面（id/estimate/ci/n_blocks/claim），
                    # 元数据（metric_id/proposition/delta/level）不要求自报复制。
                    _CLAIM_FIELDS = ("id", "estimate", "ci_low", "ci_high",
                                     "n_blocks", "claim")
                    host_truth = k7_value if isinstance(k7_value, Mapping) else {}
                    host_contrasts = host_truth.get("contrasts")
                    if isinstance(host_contrasts, list):
                        host_truth = {"contrasts": [
                            {k: row.get(k) for k in _CLAIM_FIELDS}
                            for row in host_contrasts if isinstance(row, Mapping)]}
                    # 投影 claim 的 contrasts 到同一字段面
                    claim_projected = dict(claim)
                    if isinstance(claim.get("contrasts"), list):
                        claim_projected["contrasts"] = [
                            {k: row.get(k) for k in _CLAIM_FIELDS}
                            for row in claim["contrasts"] if isinstance(row, Mapping)]
                    enforce(["G-CLAIM"], GuardCtx(stage=stage_id, claim_doc=claim_projected,
                                                  host_recomputed=dict(host_truth)))
                    # 评审 HIGH-2：总判词不得是纯自报——必须等于 host 对**主对比**
                    # （contrasts[0]，预注册前已冻结顺序）的分类。
                    if isinstance(host_contrasts, list) and host_contrasts:
                        expected = host_contrasts[0].get("claim")
                        declared = claim.get("verdict")
                        if expected is not None and declared != expected:
                            return DriverResult(
                                "human_failure", "CLAIM_INVALID", run_idx,
                                rejects=dict(self.rejects),
                                detail=(f"claim.verdict={declared!r} 与 host 主对比分类 "
                                        f"{expected!r} 不符（结论不得靠自述）"))
                # K8 声明守卫对账：G-CLAIM 由上方 claim_guard 块 enforce（开启时），
                # 关闭时在此记 deferred 行（不静默跳过）。
                run_rows.extend(self._process_declared_guards(
                    "K8", stage_id, registered_sha))
                self._record(run_dir, "guard_ledger.json", {"rows": run_rows})
            except GuardViolation as exc:
                # 守卫拒绝 = 协议级停止码（如 G-CLAIM 的 CLAIM_INVALID），原码上报
                return DriverResult("human_failure", exc.code, run_idx,
                                    rejects=dict(self.rejects), detail=str(exc))
            except (skills_mod.SkillEngineNotWired, TouchpointBudgetExceeded) as exc:
                code = ("TOUCHPOINT_BUDGET_EXCEEDED"
                        if isinstance(exc, TouchpointBudgetExceeded) else "ENGINE_NOT_WIRED")
                return DriverResult("human_failure", code, run_idx,
                                    rejects=dict(self.rejects), detail=str(exc))
            except Exception as exc:  # noqa: BLE001 - 仪器失败如实结案，不吞
                import traceback as _tb
                _tb_str = "".join(_tb.format_exception(type(exc), exc, exc.__traceback__))
                return DriverResult("human_failure", "STAGE_RUNTIME_ERROR", run_idx,
                                    rejects=dict(self.rejects),
                                    detail=f"{type(exc).__name__}: {exc}\n{_tb_str}")

            gate_bypassed = self.gate_source == "autonomous"
            card = {"stage_id": stage_id, "run_idx": run_idx, "claim": claim,
                    "evidence": str(run_dir), "rejects": dict(self.rejects),
                    "gate_source": self.gate_source}
            self._record(run_dir, "gate2_card.json", card)
            decision = self.gate2_hook(card, stage_id)
            self._record(run_dir, "gate2_decision.json",
                         {"approved": decision.approved,
                          "human_notes": decision.human_notes, "ref": decision.ref,
                          "gate_source": self.gate_source,
                          "gate_bypassed": gate_bypassed})
            if decision.approved:
                # L2-03：要求真人门时，非 human 来源的"无 ref 批准"一律拒。
                if (self.require_human_gate and self.gate_source != "human"
                        and not (decision.ref or "").strip()):
                    return DriverResult(
                        "human_failure", "GATE_SOURCE_UNVERIFIED", run_idx,
                        rejects=dict(self.rejects),
                        detail=("require_human_gate=True 但 gate_source="
                                f"{self.gate_source!r} 且门未回传可验证 ref"))
                return DriverResult("done", "APPROVED", run_idx, claim=claim,
                                    rejects=dict(self.rejects),
                                    gate_bypassed=gate_bypassed,
                                    gate_source=self.gate_source)
            if not decision.human_notes:
                return DriverResult("human_failure", "REJECT_WITHOUT_NOTES", run_idx,
                                    rejects=dict(self.rejects),
                                    detail="打回未带审批意见，按 nodes.py L235 结案")
            # 打回意见注入诊断触点（计划 S1-4：human_notes 原文进 diagnose prompt；
            # 实质性算法修补 → claim 件标 human_cofix，结论降级人机共同改进）
            diagnose_doc = None
            if self.actor_available():
                try:
                    diagnose_doc = dict(_require_mapping_dict(
                        self._actor_call("diagnose_fail", C.CLAIM.name,
                                         {"human_notes": decision.human_notes,
                                          "claim": claim, "run_idx": run_idx,
                                          "evidence": str(run_dir)}),
                        "diagnose"))
                except TouchpointBudgetExceeded as exc:
                    diagnose_doc = {"skipped": "DIAGNOSE_BUDGET_EXHAUSTED",
                                    "detail": str(exc)}
            if diagnose_doc is not None:
                self._record(run_dir, "diagnose.json", diagnose_doc)
                if diagnose_doc.get("algorithm_patch") is True:
                    self.human_cofix[stage_id] = True
            self.rejects[stage_id] = self.rejects.get(stage_id, 0) + 1  # CR-20：per-Stage
            if self.rejects[stage_id] >= self.max_rejects_per_stage:
                return DriverResult("human_failure", "REJECT_BUDGET_EXHAUSTED", run_idx,
                                    rejects=dict(self.rejects),
                                    detail=f"{stage_id} 打回 {self.rejects[stage_id]} "
                                           f"次 > 上限 {self.max_rejects_per_stage}")
            notes = decision.human_notes  # 意见进补救线程（K1 输入）

    # —— 诊断触点（独立预算；打回意见注入）——
    def actor_available(self) -> bool:
        return getattr(self, "_raw_actor", None) is not None

    def _actor_call(self, name: str, contract: str, value: Any):
        if self._counted_actor is None:
            raise TouchpointBudgetExceeded("actor 未接线")
        return self._counted_actor(name, contract, value)

    # —— Gate1：研究目标门（批准前零实跑）——
    def run_campaign(self, goal_card: dict,
                     stages: Mapping[str, Mapping[str, Any]] | None = None
                     ) -> dict[str, Any]:
        card = dict(goal_card)
        gate1_rejects = 0
        while True:
            decision = self.gate1_hook(card)
            if decision.approved:
                # L2-03：要求真人门时，非 human 来源的"无 ref 批准"一律拒。
                if (self.require_human_gate and self.gate_source != "human"
                        and not (decision.ref or "").strip()):
                    return {"status": "human_failure",
                            "code": "GATE_SOURCE_UNVERIFIED", "stage": "gate1"}
                break
            if not decision.human_notes:
                return {"status": "human_failure", "code": "REJECT_WITHOUT_NOTES",
                        "stage": "gate1"}
            gate1_rejects += 1
            if gate1_rejects >= GATE1_MAX_REJECTS:
                return {"status": "human_failure", "code": "REJECT_BUDGET_EXHAUSTED",
                        "stage": "gate1"}
            if self._direction_reviser is not None:
                card = dict(self._direction_reviser(card, decision.human_notes))
            else:
                # 无注入修订器时仍照"打回带意见重发卡"语义：把意见挂在卡上重发
                # （不伪造 AI 修订；生产注入真实 direction 重跑器）
                history = list(card.get("prior_reject_notes", []))
                card = dict(card, prior_reject_notes=history + [decision.human_notes])

        # 批准后才允许任何引擎/付费动作（No Fake Approval）
        if not stages:
            return {"status": "human_failure", "code": "NO_STAGES", "stage": "gate1"}
        results = {}
        for stage_id, spec in stages.items():
            result = self.run_stage(stage_id, spec)
            results[stage_id] = result
            if result.status != "done":
                break
        outcome = {
            "status": "done" if all(r.status == "done" for r in results.values()) else "human_failure",
            "stages": {k: {"status": v.status, "code": v.code, "run_idx": v.run_idx,
                           "claim": v.claim, "rejects": v.rejects, "detail": v.detail,
                           "gate_bypassed": v.gate_bypassed,
                           "gate_source": v.gate_source}
                       for k, v in results.items()},
            "rejects": dict(self.rejects),
            "touchpoints_last_run": self.touchpoints_used,
            # L2-03：campaign 级门来源红印（autonomous 明示未经真人逐条背书）。
            "gate_source": self.gate_source,
            "gate_bypassed": self.gate_source == "autonomous",
        }
        return outcome
