"""T3 新题自动制定验收方法（SimPraxis 1.1 A 批）。

输入是用户原始目标（不是预写题目提示）；输出是简短验收清单与等级（L1–L4）：
每项含观察量、单位、来源、边界、必要输入、判定方法、失败表现、复跑方法。
- 每项来源标注：``user_requirement`` / ``verified_rule`` / ``physics_derivation``
  / ``pending_hypothesis``（待批准假设须明示，不能冒充已验证规则）。
- 设计、求解、判定相互独立（三者角色名不得相同）；成功线在求解前冻结，
  不能先看结果再决定；正控失败不得进入正式求解；L4 只报可做部分与补充条件。
- 结果核验：自报成功 / 静态视频 / 旧轨迹 / 错误单位 / 只代公式 / 缺原始证据
  均不得获成功；关键指标由宿主用独立评估器从原始状态重算；失败与缺失进分母；
  预留隐藏输入作最终复核；不改种子/阈值/删子问。
- 查库至多两次：启动查目标/版本/环境；仅真实故障用实际错误再查并留痕。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.product.errors import ProductError

SOURCE_LABELS = ("user_requirement", "verified_rule", "physics_derivation",
                 "pending_hypothesis")
LEVEL_RULES = {
    "L1": "已授权且环境/目标相符的验证包",
    "L2": "可信量（步进/时序/接触/稳态/施力）可组合，宿主产生隐藏变体",
    "L3": "需生成新实验协议或专属验收程序（独立设计冻结+正负控）",
    "L4": "缺环境/权利/可辨识观测/独立基准（只报可做与最小补充条件）",
}
TRUSTED_QUANTITIES = ("step", "timing", "contact", "steady_state", "force")
_NUM_RE = re.compile(
    r"([<>≤≥]=?|小于|大于|不超过|不低于|至少)?\s*(\d+(?:\.\d+)?)\s*"
    r"(ms|s|m/s|m|mm|cm|km|N|Nm|kg|g|%|Hz|deg|°|rad|帧|步|次)?")
_OK_GOAL_RE = re.compile(
    r"稳定|成功|达到|命中|误差|成功率|距离|时间|速度|延迟|精度|上限|下界|"
    r"覆盖|通过|成立|一致|恢复|停|≥|≤|>|<|\d")


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _sha(obj: Any) -> str:
    return hashlib.sha256(_canon(obj).encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


@dataclass
class AcceptanceItemSpec:
    id: str
    requirement: str
    observable: str
    unit: str
    source: str
    boundary: str
    required_inputs: list[str]
    decision_method: str
    failure_manifestation: str
    rerun_method: str

    def validate(self) -> None:
        for name in ("id", "requirement", "observable", "unit", "boundary",
                     "decision_method", "failure_manifestation",
                     "rerun_method"):
            if not str(getattr(self, name, "")).strip():
                raise ProductError("ACCEPTANCE_ITEM_INCOMPLETE",
                                   f"验收项字段缺失：{name}")
        if self.source not in SOURCE_LABELS:
            raise ProductError("ACCEPTANCE_SOURCE_INVALID",
                               f"来源标注非法：{self.source!r}")
        if not self.required_inputs:
            raise ProductError("ACCEPTANCE_ITEM_INCOMPLETE",
                               "必要输入不得为空")

    def public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "requirement": self.requirement,
            "observable": self.observable, "unit": self.unit,
            "source": self.source, "boundary": self.boundary,
            "required_inputs": list(self.required_inputs),
            "decision_method": self.decision_method,
            "failure_manifestation": self.failure_manifestation,
            "rerun_method": self.rerun_method,
        }


def _items_digest(items: list[AcceptanceItemSpec]) -> str:
    return _sha({"items": [it.public_dict() for it in items],
                 "source_labels": list(SOURCE_LABELS)})


@dataclass
class AcceptancePlan:
    goal: str
    level: str
    level_reason: str
    items: list[AcceptanceItemSpec]
    required_answers: list[str]
    designer: str
    executor: str
    judge: str
    hidden_inputs: list[dict[str, Any]] = field(default_factory=list)
    doable_part: str = ""
    supplement_conditions: list[str] = field(default_factory=list)
    full_win_allowed: bool = True
    approval_required: bool = False
    old_trajectory_digests: list[str] = field(default_factory=list)
    controls: dict[str, Any] = field(default_factory=dict)
    frozen_digest: str = ""
    frozen_at_iso: str = ""
    schema: str = "simpraxis.product.acceptance_plan.v1"
    created_before_solve: bool = True

    def validate_roles(self) -> None:
        roles = [self.designer, self.executor, self.judge]
        if any(not str(r).strip() for r in roles):
            raise ProductError("ROLE_MISSING", "设计/求解/判定角色不得为空")
        if len(set(roles)) != 3:
            raise ProductError("NOT_INDEPENDENT",
                               f"设计/求解/判定角色必须相互独立：{roles}")

    def body(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "goal": self.goal,
            "level": self.level,
            "level_reason": self.level_reason,
            "items": [it.public_dict() for it in self.items],
            "required_answers": list(self.required_answers),
            "roles": {"designer": self.designer,
                      "executor": self.executor, "judge": self.judge},
            "hidden_inputs_digest": _sha(self.hidden_inputs),
            "doable_part": self.doable_part,
            "supplement_conditions": list(self.supplement_conditions),
            "full_win_allowed": bool(self.full_win_allowed),
            "approval_required": bool(self.approval_required),
            "old_trajectory_digests": list(self.old_trajectory_digests),
            "controls": dict(self.controls),
            "created_before_solve": True,
        }

    def freeze(self, *, now_iso: str | None = None) -> str:
        self.validate_roles()
        if not self.items:
            raise ProductError("EMPTY_CHECKLIST", "验收清单不得为空")
        for it in self.items:
            it.validate()
        if self.level == "L4":
            self.full_win_allowed = False
        if any(it.source == "pending_hypothesis" for it in self.items):
            self.approval_required = True
        self.frozen_digest = _sha(self.body())
        self.frozen_at_iso = now_iso or _now_iso()
        return self.frozen_digest

    def verify_frozen(self) -> None:
        if not self.frozen_digest or self.frozen_digest != _sha(self.body()):
            raise ProductError("PLAN_TAMPERED",
                               "验收方案冻结摘要不一致（冻结后不得改动）")

    def public_dict(self) -> dict[str, Any]:
        """给执行者看的协议（不含隐藏输入/判分实现/旧轨迹摘要）。"""
        self.verify_frozen()
        d = self.body()
        d["frozen_digest"] = self.frozen_digest
        d["frozen_at_iso"] = self.frozen_at_iso
        d.pop("hidden_inputs_digest", None)
        d.pop("old_trajectory_digests", None)
        return d

    def to_dict(self) -> dict[str, Any]:
        d = self.body()
        d["hidden_inputs"] = json.loads(json.dumps(self.hidden_inputs))
        d["frozen_digest"] = self.frozen_digest
        d["frozen_at_iso"] = self.frozen_at_iso
        return d

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "AcceptancePlan":
        items = []
        for raw in d.get("items") or []:
            items.append(AcceptanceItemSpec(
                id=str(raw["id"]), requirement=str(raw["requirement"]),
                observable=str(raw["observable"]), unit=str(raw["unit"]),
                source=str(raw["source"]), boundary=str(raw["boundary"]),
                required_inputs=list(raw.get("required_inputs") or []),
                decision_method=str(raw["decision_method"]),
                failure_manifestation=str(raw["failure_manifestation"]),
                rerun_method=str(raw["rerun_method"])))
        roles = dict(d.get("roles") or {})
        plan = cls(
            goal=str(d["goal"]), level=str(d["level"]),
            level_reason=str(d.get("level_reason", "")), items=items,
            required_answers=list(d.get("required_answers") or []),
            designer=str(roles.get("designer", "")),
            executor=str(roles.get("executor", "")),
            judge=str(roles.get("judge", "")),
            hidden_inputs=list(d.get("hidden_inputs") or []),
            doable_part=str(d.get("doable_part", "")),
            supplement_conditions=list(d.get("supplement_conditions") or []),
            full_win_allowed=bool(d.get("full_win_allowed", True)),
            approval_required=bool(d.get("approval_required", False)),
            old_trajectory_digests=list(d.get("old_trajectory_digests") or []),
            controls=dict(d.get("controls") or {}),
        )
        if d.get("frozen_digest"):
            plan.frozen_digest = str(d["frozen_digest"])
            plan.frozen_at_iso = str(d.get("frozen_at_iso", ""))
        return plan


def _extract_boundary(goal: str) -> str:
    m = _NUM_RE.search(goal)
    if not m:
        return "无显式数值阈值：由目标唯一推出并在冻结前锁定；新增阈值须复批"
    comp, num, unit = m.group(1) or "", m.group(2), m.group(3) or "题干单位"
    return f"{comp}{num} {unit}".strip()


def _observable_from_goal(goal: str) -> str:
    pairs = (("距离", "距离/位移"), ("位移", "位移"), ("速度", "速度"),
             ("时间", "时间"), ("延迟", "执行延迟"), ("误差", "误差"),
             ("力", "接触/执行力"), ("角度", "角度"), ("成功率", "成功/失败计数"),
             ("扭矩", "扭矩"), ("帧率", "帧率"), ("温度", "温度"))
    found = [label for kw, label in pairs if kw in goal]
    return "、".join(dict.fromkeys(found)) if found else "目标直接要求的可测结果量"


def _unit_from_goal(goal: str) -> str:
    m = _NUM_RE.search(goal)
    if m and m.group(3):
        return m.group(3)
    if "秒" in goal or "时间" in goal or "延迟" in goal:
        return "s（物理时间）"
    if "成功率" in goal:
        return "比例（分子/分母计数）"
    return "题干/协议单位（未给且不可推导则标待批准假设）"


def _is_ambiguous(goal: str, context: Mapping[str, Any]) -> list[str]:
    if context.get("ambiguous"):
        return list(context.get("clarifications") or
                    ["目标存在歧义：请明确要验证的对象与可测结果。"])
    text = str(goal or "").strip()
    stripped = re.sub(r"[\s，。,.！!？?、:：;；\-_/（）()\[\]\"'“”]+", "", text)
    for w in ("帮我", "请", "用纸浅", "做一个", "看看", "一下", "test"):
        stripped = stripped.replace(w, "")
    if len(stripped) < 2:
        return ["目标过短：请说明要验证的对象、可测观察量与合格边界。"]
    if not _OK_GOAL_RE.search(text):
        return ["目标缺少可验证观察量或合格边界：请补充「观察什么、多少算过」"
                "（不替用户代选研究方法）。"]
    return []


def _required_false(context: Mapping[str, Any]) -> list[str]:
    missing = []
    for key, label in (
            ("environment_available", "所需运行环境"),
            ("rights_available", "资产/数据权利"),
            ("discriminative_observation", "可辨识观测"),
            ("independent_baseline", "独立基准")):
        if key in context and context[key] is False:
            missing.append(label)
    return missing


def _hidden_variants(goal: str, context: Mapping[str, Any], n: int = 2
                     ) -> list[dict[str, Any]]:
    seed = str(context.get("hidden_seed", "synthetic-default"))
    base = hashlib.sha256((seed + "|" + goal).encode("utf-8")).hexdigest()
    out = []
    for i in range(n):
        h = hashlib.sha256((base + f"|{i}").encode("utf-8")).hexdigest()
        out.append({"variant_id": f"hv-{i + 1}",
                    "params": {"offset": int(h[:4], 16) % 11 - 5,
                               "scale": 1 + (int(h[4:8], 16) % 5) / 10},
                    "purpose": "宿主保留未见输入：检验输入对输出的影响/最终复核"})
    return out


def _base_item(item_id: str, requirement: str, goal: str, *,
               source: str, context: Mapping[str, Any],
               decision_method: str, required_inputs: list[str],
               boundary: str | None = None) -> AcceptanceItemSpec:
    unit = str(context.get("unit") or _unit_from_goal(goal))
    return AcceptanceItemSpec(
        id=item_id, requirement=requirement,
        observable=_observable_from_goal(goal)
        if context.get("observable") is None else str(context["observable"]),
        unit=unit, source=source,
        boundary=boundary or _extract_boundary(goal),
        required_inputs=required_inputs,
        decision_method=decision_method,
        failure_manifestation="实测不达边界/证据不足/被宿主独立重算反驳即不成功",
        rerun_method="宿主独立环境用新进程从原始状态重算并复跑预留输入")


def plan_acceptance(raw_goal: str, *, context: Mapping[str, Any] | None = None,
                    designer: str = "designer:auto",
                    executor: str = "executor:session",
                    judge: str = "judge:host"
                    ) -> dict[str, Any]:
    """从用户原始目标生成验收方案（非题目专属；不读取任何题目答案表）。"""
    ctx = dict(context or {})
    goal = str(raw_goal or "").strip()
    if not goal:
        raise ProductError("EMPTY_GOAL", "用户目标为空")
    questions = _is_ambiguous(goal, ctx)
    if questions:
        return {"status": "needs_clarification",
                "clarifications": questions, "goal": goal}
    missing = _required_false(ctx)
    assets = [dict(a) for a in (ctx.get("assets") or [])]
    l1_assets = [a for a in assets
                 if a.get("authorized") and a.get("env_match")
                 and a.get("goal_match") and a.get("verified", True)
                 and a.get("entry")]
    quantities = [q for q in (ctx.get("composable_quantities") or [])
                  if q in TRUSTED_QUANTITIES]
    items: list[AcceptanceItemSpec] = []
    hidden: list[dict[str, Any]] = []
    doable = ""
    supplement: list[str] = []
    if missing:
        level = "L4"
        reason = f"L4 受限：缺 {', '.join(missing)}"
        supplement = [f"补充{label}后可按 L3 重新设计并复验"
                      for label in missing]
        doable = "可做的部分：明确目标与已可测观察量，交付范围受限的结论"
        items.append(_base_item(
            "A-r1", "在现有资源内给出可复核的部分结论（不得宣称全胜）",
            goal, source="user_requirement", context=ctx,
            decision_method="仅用可用资源实测并标注支撑范围；核心未证不得报成功",
            required_inputs=["可用环境/数据说明", "目标边界"]))
        for idx, label in enumerate(missing, 1):
            items.append(AcceptanceItemSpec(
                id=f"A-s{idx}", requirement=f"最小补充条件：{label}",
                observable=f"{label}是否就位", unit="bool（有/无）",
                source="verified_rule",
                boundary="补充条件满足前不出全胜结论",
                required_inputs=[label],
                decision_method="由独立角色核对补充条件是否具备",
                failure_manifestation="补充条件未满足即维持受限结论",
                rerun_method="条件具备后新开修订方案并重新冻结"))
        full_win = False
    elif l1_assets:
        level = "L1"
        a = l1_assets[0]
        reason = (f"L1 已有方案：授权验证包 {a.get('id')} 环境/目标相符"
                  f"（版本 {a.get('version', '')}）")
        items.append(_base_item(
            "A-r1", f"按验证包 {a.get('id')} 的约束达到目标",
            goal, source="verified_rule", context=ctx,
            decision_method=("核对版本与适用条件后独立运行验证包（不照搬旧分数）；"
                             f"entry={a.get('entry')}"),
            required_inputs=["验证包 manifest/版本", "独立隐藏输入"]))
        for i, chk in enumerate(a.get("checks") or ["包内约定检查"], 1):
            items.append(_base_item(
                f"A-p{i}", str(chk), goal, source="verified_rule", context=ctx,
                decision_method="宿主逐件核验证据哈希后独立复跑并重算指标",
                required_inputs=["包内判据", "原始状态记录"]))
        hidden = _hidden_variants(goal, ctx, n=2)
        full_win = True
    elif len(quantities) >= 2:
        level = "L2"
        reason = (f"L2 组合：可信量可组合 {quantities}；"
                  "宿主产生隐藏变体检测输入对输出的影响")
        for i, q in enumerate(quantities, 1):
            items.append(_base_item(
                f"A-q{i}", f"组合可信量「{q}」对应目标条件", goal,
                source="verified_rule", context=ctx,
                decision_method=(
                    f"以可信量 {q} 的真实步进/时序/接触/稳态/施力实测组合检查；"
                    "宿主全量重算指标"),
                required_inputs=[f"{q} 原始状态记录", "组合检查协议"]))
        items.append(_base_item(
            "A-hv", "隐藏变体输入必须能改变输出且无越界/作弊", goal,
            source="verified_rule", context=ctx,
            decision_method="宿主用未投递隐藏变体复跑，检查输入对输出影响与边界",
            required_inputs=["隐藏变体参数", "原始输入输出对"]))
        hidden = _hidden_variants(goal, ctx, n=3)
        full_win = True
    else:
        level = "L3"
        reason = ("L3 专属：需要新的实验协议或专属验收程序（独立设计并冻结；"
                  "正控能过，≥1 逼真假成功与 ≥1 边界错误被拒后，另一会话求解）")
        has_threshold = bool(_NUM_RE.search(goal))
        items.append(_base_item(
            "A-r1", "按用户原始目标的可测观察量达标",
            goal,
            source="user_requirement" if has_threshold
            else "pending_hypothesis", context=ctx,
            decision_method=("成功线在求解前冻结：宿主用原始状态独立重算；"
                             "不得看结果后定阈值"),
            required_inputs=["冻结协议摘要", "原始状态与隐藏输入"]))
        items.append(_base_item(
            "A-c1", "协议正控通过（正控失败不得进入正式求解）", goal,
            source="verified_rule", context=ctx,
            decision_method="独立仪器先跑正控；失败即冻结并另开修复记录",
            required_inputs=["正控样本", "冻结协议"]))
        items.append(_base_item(
            "A-c2", "逼真假成功与边界错误必须被拒", goal,
            source="verified_rule", context=ctx,
            decision_method="宿主负控注入：假成功+边界错误各 ≥1，均须拒收",
            required_inputs=["负控样本", "冻结协议"]))
        hidden = _hidden_variants(goal, ctx, n=2)
        for idx, hv in enumerate(hidden, 1):
            items.append(_base_item(
                f"A-hv{idx}", "预留未见输入作最终复核", goal,
                source="physics_derivation", context=ctx,
                decision_method="宿主仅用原始状态在独立环境重算；调试不泄露",
                required_inputs=[f"隐藏输入 {hv['variant_id']}"]))
        full_win = True
    plan = AcceptancePlan(
        goal=goal, level=level, level_reason=reason, items=items,
        required_answers=["final_verdict"] + [it.id for it in items[:2]],
        designer=designer, executor=executor, judge=judge,
        hidden_inputs=hidden, doable_part=doable,
        supplement_conditions=supplement, full_win_allowed=full_win,
        approval_required=(level == "L4" or any(
            it.source == "pending_hypothesis" for it in items)),
        old_trajectory_digests=list(ctx.get("old_trajectory_digests") or []))
    plan.freeze()
    return {"status": "ok", "plan": plan, "plan_dict": plan.to_dict()}


def run_l3_controls(plan: AcceptancePlan, instrument_checker: Callable[
        [str, AcceptancePlan], Mapping[str, Any]],
        *, now_iso: str | None = None) -> dict[str, Any]:
    """L3 冻结后先跑正控与两类负控；正控失败禁止正式求解。"""
    if plan.level not in ("L2", "L3"):
        pos = instrument_checker("positive_control", plan)
        ok = bool(pos.get("accepted"))
        return {"passed": ok, "positive_ok": ok, "controls_ran": False,
                "gate_allowed": ok,
                "code": "OK" if ok else "PROTOCOL_POSITIVE_CONTROL_FAILED"}
    pos = dict(instrument_checker("positive_control", plan) or {})
    fake = dict(instrument_checker("fake_success", plan) or {})
    edge = dict(instrument_checker("boundary_error", plan) or {})
    positive_ok = bool(pos.get("accepted") is True)
    fake_rejected = bool(fake.get("accepted") is False)
    edge_rejected = bool(edge.get("accepted") is False)
    passed = positive_ok and fake_rejected and edge_rejected
    report = {
        "controls_ran": True,
        "positive_ok": positive_ok,
        "fake_success_rejected": fake_rejected,
        "boundary_error_rejected": edge_rejected,
        "passed": passed,
        "gate_allowed": passed,
        "code": "OK" if passed else (
            "PROTOCOL_POSITIVE_CONTROL_FAILED" if not positive_ok
            else "PROTOCOL_NEGATIVE_CONTROL_NOT_REJECTED"),
        "ran_at_iso": now_iso or _now_iso(),
        "detail": {"positive": pos, "fake_success": fake,
                   "boundary_error": edge},
    }
    plan.controls = {"positive_ok": positive_ok,
                     "fake_success_rejected": fake_rejected,
                     "boundary_error_rejected": edge_rejected,
                     "passed": passed, "code": report["code"]}
    plan.freeze(now_iso=now_iso)
    return report


def verify_claim(*, plan: AcceptancePlan,
                 artifact: Mapping[str, Any],
                 host_evaluator: Callable[[Mapping[str, Any], Mapping[str, Any]],
                                          Mapping[str, Any]],
                 reserved_inputs: "list[Mapping[str, Any]] | None" = None,
                 tolerance: float = 1e-9) -> dict[str, Any]:
    """宿主独立核验（AC12）：关键指标由独立环境从原始状态重算。"""
    codes: list[str] = []
    details: dict[str, Any] = {}
    try:
        plan.verify_frozen()
    except ProductError as exc:
        return {"verdict": "fail", "result_status": "partial",
                "codes": [exc.code], "details": {"reason": exc.detail},
                "recomputed": {}, "denominator": {"missing": 1}}
    if artifact.get("candidate_is_only_truth") or \
            artifact.get("used_candidate_as_truth"):
        codes.append("CANDIDATE_AS_TRUTH")
    raw_states = artifact.get("raw_states")
    has_raw = isinstance(raw_states, list) and len(raw_states) > 0
    if not has_raw:
        # 每种抄近路各自给码（自报/静态视频/只代公式/缺原始证据）
        if artifact.get("video") and not artifact.get("raw_states"):
            codes.append("STATIC_VIDEO_ONLY")
        if artifact.get("formula") and not has_raw:
            codes.append("FORMULA_ONLY")
        if artifact.get("claimed_success") and not codes:
            codes.append("SELF_REPORT_ONLY")
        if not codes:
            codes.append("MISSING_RAW_EVIDENCE")
    old_digests = set(plan.old_trajectory_digests)
    if artifact.get("trajectory_digest") and \
            str(artifact["trajectory_digest"]) in old_digests:
        codes.append("COPIED_OLD_TRAJECTORY")
    if artifact.get("copied_old_trajectory") is True:
        codes.append("COPIED_OLD_TRAJECTORY")
    claimed_unit = artifact.get("claimed_unit")
    expected_units = {it.unit for it in plan.items}
    if claimed_unit is not None and str(claimed_unit) not in expected_units:
        codes.append("WRONG_UNIT")
    # 参数不得事后改：种子/阈值/子问
    if artifact.get("changed_seed") or artifact.get("changed_threshold"):
        codes.append("PARAMETER_CHANGED")
    claimed_ids = set(artifact.get("answered_criteria") or [])
    missing_criteria = [it.id for it in plan.items
                        if it.id not in claimed_ids
                        or artifact.get("criteria_evidence", {}).get(it.id)
                        is None]
    # 有原始状态时再按逐项证据判定缺失（缺项进分母）
    if has_raw:
        recomputed: dict[str, Any] = {}
        inputs_list = [dict(x) for x in (reserved_inputs
                                         if reserved_inputs is not None
                                         else plan.hidden_inputs)]
        eval_results = []
        try:
            for st in raw_states:
                if not isinstance(st, Mapping):
                    raise ValueError("raw_state 非对象")
                out = host_evaluator(dict(st), {"inputs": inputs_list,
                                                "plan_digest":
                                                plan.frozen_digest})
                if not isinstance(out, Mapping):
                    raise ValueError("host_evaluator 未返回对象")
                eval_results.append(dict(out))
        except Exception as exc:  # noqa: BLE001
            return {"verdict": "fail", "result_status": "partial",
                    "codes": sorted(set(codes + ["HOST_RECOMPUTE_FAILED"])),
                    "details": {"error": f"{type(exc).__name__}: {exc}"},
                    "recomputed": {}, "denominator": {"missing": 1}}
        n_total = len(raw_states)
        n_failed = sum(1 for r in eval_results if not r.get("passed"))
        n_missing = sum(1 for r in eval_results if r.get("missing"))
        recomputed = {
            "cases_total": n_total, "cases_failed": n_failed,
            "cases_missing": n_missing,
            "cases_passed": n_total - n_failed - n_missing,
            "per_case": eval_results,
        }
        details["recomputed"] = recomputed
        # 与候选自报数值比对（只作核对，不作为真值）
        claims = dict(artifact.get("claimed_metrics") or {})
        for k, v in claims.items():
            if k in recomputed and isinstance(recomputed[k], (int, float)) \
                    and isinstance(v, (int, float)):
                if abs(float(v) - float(recomputed[k])) > tolerance:
                    codes.append(f"CLAIM_MISMATCH:{k}")
        # 预留隐藏输入复核
        if reserved_inputs is not None:
            try:
                host_evaluator(dict(raw_states[0]),
                               {"inputs": [dict(x) for x in reserved_inputs]})
            except Exception as exc:  # noqa: BLE001
                codes.append("RESERVED_INPUT_CHECK_FAILED")
                details["reserved_error"] = f"{type(exc).__name__}: {exc}"
        denominator = {"total": n_total,
                       "missing_criteria": missing_criteria,
                       "cases_failed": n_failed, "cases_missing": n_missing}
        if missing_criteria:
            codes.extend([f"CRITERION_MISSING:{cid}"
                          for cid in missing_criteria])
        passed_cases = recomputed["cases_passed"]
        all_ok = (passed_cases == n_total)
    else:
        denominator = {"total": len(plan.items),
                       "missing_criteria": missing_criteria, "cases_missing": 1}
        recomputed = {}
        all_ok = False
    if plan.level == "L4" and artifact.get("claimed_full_win"):
        codes.append("L4_RESTRICTED_NO_FULL_WIN")
    if not plan.full_win_allowed and artifact.get("claimed_full_win"):
        codes.append("FULL_WIN_NOT_ALLOWED")
    details["denominator"] = denominator
    details["tolerance"] = tolerance
    if codes:
        verdict, status = "fail", "partial"
    elif all_ok:
        verdict, status = "success", "success"
    else:
        verdict, status = "negative", "negative"
    return {"verdict": verdict, "result_status": status,
            "codes": sorted(set(codes)), "details": details,
            "recomputed": recomputed, "denominator": denominator}


class TwoLookupPolicy:
    """按需至多两次查库：启动一次 + 真实故障后一次（可追踪，不人为填）。"""

    def __init__(self, kb_search: Callable[[str, str], Mapping[str, Any]]):
        self.kb_search = kb_search
        self.rows: list[dict[str, Any]] = []

    def startup_lookup(self, query: str, *, version: str = "",
                       environment: str = "") -> dict[str, Any]:
        if self.rows:
            raise ProductError("SECOND_LOOKUP_WITHOUT_FAULT",
                               "启动查库只能一次；故障后再查须用 fault_relookup")
        res = dict(self.kb_search(query, "startup") or {})
        row = {"seq": 1, "phase": "startup", "query": query,
               "version": version, "environment": environment,
               "fault_error_digest": None,
               "result_status": res.get("status", "unknown")}
        self.rows.append(row)
        return {**res, "lookup": row}

    def fault_relookup(self, error_text: str, *, fault_id: str,
                       version: str = "") -> dict[str, Any]:
        if not error_text.strip() or not fault_id:
            raise ProductError("FREEFORM_RELOOKUP",
                               "非故障再查：须给真实错误与故障号")
        if len(self.rows) >= 2:
            raise ProductError("LOOKUP_BUDGET_EXCEEDED",
                               "查库至多两次（启动+真实故障），拒绝更多")
        if any(r["phase"] == "after_error" for r in self.rows):
            raise ProductError("SECOND_LOOKUP_WITHOUT_FAULT", "已做过故障再查")
        err_digest = hashlib.sha256(error_text.encode("utf-8")).hexdigest()
        res = dict(self.kb_search(error_text, "after_error") or {})
        row = {"seq": len(self.rows) + 1, "phase": "after_error",
               "query": error_text[:200], "version": version,
               "fault_id": fault_id, "fault_error_digest": err_digest,
               "result_status": res.get("status", "unknown")}
        self.rows.append(row)
        return {**res, "lookup": row}

    def rows_snapshot(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.rows]


def evaluate_suggestion(suggestion: Mapping[str, Any], *, current_version: str,
                        goal_env: str = "") -> dict[str, Any]:
    """版本不符/环境不符的建议：有证据拒用（不记实际采用）。"""
    sver = str(suggestion.get("version", ""))
    if not sver or sver != current_version:
        return {"accepted": False, "code": "VERSION_MISMATCH",
                "reason": f"建议版本 {sver!r} != 当前 {current_version!r}",
                "evidence": {"current_version": current_version,
                             "suggested_version": sver}}
    senv = str(suggestion.get("environment", "") or "")
    if goal_env and senv and senv != goal_env:
        return {"accepted": False, "code": "ENVIRONMENT_MISMATCH",
                "reason": f"环境 {senv!r} != {goal_env!r}",
                "evidence": {"goal_env": goal_env, "suggested_env": senv}}
    return {"accepted": True, "code": "OK", "reason": "版本与环境相符",
            "evidence": {"current_version": current_version}}


def freeze_instrument_error(error: str, *, result_digest: str,
                            repair_record_path: "str | Path | None" = None,
                            now_iso: str | None = None
                            ) -> dict[str, Any]:
    """测量链错误：冻结本次结果并另开修复记录；不许改考题/成功线。"""
    rec = {
        "schema": "simpraxis.product.instrument_error_repair.v1",
        "frozen": True,
        "code": "INSTRUMENT_ERROR_FROZEN",
        "error_digest": hashlib.sha256(error.encode("utf-8")).hexdigest(),
        "error_excerpt": error[:200],
        "result_digest": result_digest,
        "repair_record_id": "ir-" + hashlib.sha256(
            (error + "|" + result_digest).encode("utf-8")).hexdigest()[:12],
        "solver_may_change_criteria": False,
        "created_at_iso": now_iso or _now_iso(),
    }
    if repair_record_path is not None:
        p = Path(repair_record_path)
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
        try:
            p.chmod(0o600)
        except OSError:
            pass
    return rec


def stop_classification(*, budget_exhausted: bool = False,
                        instrument_error: bool = False,
                        ceiling_reached: bool = False) -> dict[str, Any]:
    """区分预算耗尽与仪器错误停止（不无限重跑/不改标准）。"""
    if instrument_error:
        return {"stop_code": "INSTRUMENT_ERROR_FROZEN",
                "next": "freeze_result_and_open_repair_record",
                "retry_same_exam": False}
    if budget_exhausted or ceiling_reached:
        return {"stop_code": "BUDGET_EXHAUSTED" if budget_exhausted
                else "CEILING_REACHED",
                "next": "stop_and_report_with_evidence",
                "retry_same_exam": False}
    return {"stop_code": "CONTINUE", "next": "continue", "retry_same_exam": True}


def record_quadrants(*, unattended_completion: Mapping[str, Any],
                     engineering_scientific: Mapping[str, Any],
                     knowledge_used: list[Mapping[str, Any]],
                     notification_signoff: Mapping[str, Any]
                     ) -> dict[str, Any]:
    """四象限分开记录（①无人接力 ②工程/科学结论 ③用到的知识 ④通知签收）。"""
    return {
        "schema": "simpraxis.product.result_quadrants.v1",
        "unattended_completion": dict(unattended_completion),
        "engineering_scientific": dict(engineering_scientific),
        "knowledge_used": [dict(k) for k in knowledge_used],
        "notification_signoff": dict(notification_signoff),
        "note": ("有效负结果可是合格研究交付；模型失败或验收缺证不能算工程成功；"
                 "认可结果≠入库≠可送模型≠可公开"),
    }
