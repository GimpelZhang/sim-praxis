"""S2d S2c-2：DomainBrief v2（开放设计的领域简报；actor 只拿简报自提设计）。

v2（S2d 阶段1.1）相对 v1 的改动：
- **题面改成 2 因子可答**：「因子 A 是否调节因子 B 对指标的效应」；两条竞争解释
  「交互可忽略（与零等效）」vs「交互超过 δ」。actor 的 2×2 交互量即可回答题面。
- 新增**公开的 `negative_control_protocol` 块**（评审量表协议知识，可公开）：该场景的
  nuisance 参数与区间、sham 参数、允许扰动区间、等效指标与 δ。actor 在此有界空间自选
  NC 的 base 单元与扰动量。
- 新增**私有 `true_world`**（`"high"`/`"low"`，指定真实世界档）：只落私有、**不进 actor 面**。

世界变体数值只进审查者通道，永不出现在 actor 可见 brief 面（泄漏负控见 test_design_gate）。
schema ``simpraxis.hk.domain_brief.v2``。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

SCHEMA = "simpraxis.hk.domain_brief.v2"

#: 合法命题取值（必须与 ContrastV13/R.PROPOSITIONS 一致，否则 validate 拒）
VALID_PROPOSITIONS = ("increase_gt", "decrease_gt", "equivalent", "abs_gt")
# S2e（2026-11-29 用户授权）：新增双侧量级命题 ``abs_gt``——「交互量级 |θ|>δ」，
# 方向无关；用于 S2d 根因 A 的题面（量级题不再被方向性命题误判）。

__all__ = ["SCHEMA", "VALID_PROPOSITIONS", "DomainBrief", "BriefError",
           "check_within_bounds", "answers_question"]


class BriefError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"[{code}] {detail}" if detail else code)


@dataclass(frozen=True)
class DomainBrief:
    """领域简报：问题 + 竞争解释（公开名）+ 因子轴 + 可选指标 + 约束 + 试点配额。

    - ``competing_explanations`` 只给公开描述（id 对应宿主私有世界变体文件，数值不进
      本对象）；≥2 个（防循环论证）。
    - ``factor_axes``：actor 可选的因子轴（name/values/scene_param）。
    - ``metrics``：取自量表登记指标（δ 由量表钉死，简报里不可改）。
    - ``constraints``：max_conditions ≤6（保证 32 区块 ≤192）。
    - ``pilot_quota``：max_iterations=3, runs_per_iteration ≤16。
    """

    brief_id: str
    question: str
    competing_explanations: "tuple[Mapping[str, str], ...]"
    factor_axes: "tuple[Mapping[str, Any], ...]"
    metrics: "tuple[str, ...]"
    scene_id: str
    constraints: "Mapping[str, Any]" = field(default_factory=lambda: {"max_conditions": 6})
    pilot_quota: "Mapping[str, int]" = field(
        default_factory=lambda: {"max_iterations": 3, "runs_per_iteration": 16})
    #: v2：公开的阴性对照协议（nuisance/sham/允许扰动/等效指标/δ）；None=v1 旧简报。
    negative_control_protocol: "Mapping[str, Any] | None" = None
    #: v2：私有的真实世界档（"high"/"low"）；**不进 actor 面**。
    true_world: str = ""
    #: S2d：宿主按真值设定的主对比命题（present→真实方向 directional；absent→"equivalent"）。
    #: 属公开（命题=假设检验类型，actor 据此设计）；build_open_task 用此构造主对比。
    expected_proposition: str = ""

    def __post_init__(self) -> None:
        if len(self.competing_explanations) < 2:
            raise BriefError("EXPLANATIONS_INSUFFICIENT",
                             "简报必须 ≥2 个竞争解释（防循环论证）")
        if len(self.metrics) < 1:
            raise BriefError("METRIC_EMPTY", "简报至少一个可选指标")
        if not self.factor_axes:
            raise BriefError("AXES_EMPTY", "至少一个因子轴")
        if int(self.constraints.get("max_conditions", 0)) > 6:
            raise BriefError("MAX_CONDITIONS_TOO_HIGH", "max_conditions 超过 6")
        if self.negative_control_protocol is not None:
            proto = self.negative_control_protocol
            for k in ("nuisance_param", "sham_param", "equivalence_metric"):
                if k not in proto:
                    raise BriefError("NC_PROTOCOL_INCOMPLETE", f"NC 协议缺 {k}")

    def public_document(self) -> dict:
        """actor 可见面：**绝不含世界变体数值 / true_world**；含公开 NC 协议。"""
        doc = {
            "schema": SCHEMA, "brief_id": self.brief_id,
            "question": self.question,
            "competing_explanations": [dict(e) for e in self.competing_explanations],
            "factor_axes": [dict(a) for a in self.factor_axes],
            "metrics": list(self.metrics),
            "scene_id": self.scene_id,
            "constraints": dict(self.constraints),
            "pilot_quota": dict(self.pilot_quota),
        }
        if self.negative_control_protocol is not None:
            doc["negative_control_protocol"] = dict(self.negative_control_protocol)
        if self.expected_proposition:
            doc["expected_proposition"] = self.expected_proposition
        return doc


def answers_question(design: Mapping[str, Any], brief: DomainBrief) -> "list[str]":
    """fold⑥：设计是否**回答了题面**（2 因子交互 + NC 同指标 + 命题合法）。空=回答。

    题面 = 「因子 A 是否调节因子 B 对指标的效应」；主对比须为两轴在简报指标上的交互
    （DiD 四项）；NC 的等效指标须与主对比**同一 metric_id**（禁止换指标洗白）；
    命题须为合法取值（叙事长文/非法 token 即拒）。
    """
    problems: "list[str]" = []
    pc = design.get("primary_contrast")
    if not isinstance(pc, Mapping):
        return ["DESIGN_DOES_NOT_ANSWER: 缺 primary_contrast"]
    src = pc.get("terms") if isinstance(pc.get("terms"), Mapping) else pc
    metric = design.get("metric") or pc.get("metric")
    if str(metric) not in brief.metrics:
        problems.append(f"DESIGN_DOES_NOT_ANSWER: 主指标 {metric!r} 不在简报 {brief.metrics}")
    for k in ("treatment_high", "treatment_low", "control_high", "control_low"):
        if not src.get(k):
            problems.append(f"DESIGN_DOES_NOT_ANSWER: 主对比缺 {k}（非两轴交互）")
    prop = src.get("proposition") or pc.get("proposition")
    if prop not in VALID_PROPOSITIONS:
        problems.append(f"DESIGN_DOES_NOT_ANSWER: 命题 {prop!r} 非法（须 ∈ {VALID_PROPOSITIONS}）")
    nc = design.get("negative_control")
    if not isinstance(nc, Mapping):
        problems.append("DESIGN_DOES_NOT_ANSWER: 缺 negative_control")
    else:
        # v2：NC = {base, sham_perturbation}；v1：{base, sham}。等效指标须=主指标（缺省即同指标）
        nc_metric = nc.get("equivalence_metric") or nc.get("metric")
        if nc_metric is not None and str(nc_metric) != str(metric):
            problems.append(
                f"DESIGN_DOES_NOT_ANSWER: NC 等效指标 {nc_metric!r} != 主指标 {metric!r}（须同 metric_id）")
        if not nc.get("base"):
            problems.append("DESIGN_DOES_NOT_ANSWER: NC 缺 base")
        if not (nc.get("sham") or nc.get("sham_perturbation")):
            problems.append("DESIGN_DOES_NOT_ANSWER: NC 缺 sham 或 sham_perturbation")
    return problems


def check_within_bounds(design: Mapping[str, Any], brief: DomainBrief) -> "list[str]":
    """设计是否落在简报界内（因子值∈轴、指标∈列表、条件数≤上限）。空列表=界内。"""
    problems: "list[str]" = []
    axes = {str(a["name"]): a for a in brief.factor_axes}
    conditions = design.get("conditions") or []
    if not isinstance(conditions, list) or not conditions:
        problems.append("DESIGN_OUT_OF_SPACE: conditions 为空")
        return problems
    max_c = int(brief.constraints.get("max_conditions", 6))
    if len(conditions) > max_c:
        problems.append(f"DESIGN_OUT_OF_SPACE: 条件数 {len(conditions)} > {max_c}")
    for cond in conditions:
        factors = (cond.get("factors") or {}) if isinstance(cond, Mapping) else {}
        for fname, fval in factors.items():
            axis = axes.get(str(fname))
            if axis is None:
                problems.append(f"DESIGN_OUT_OF_SPACE: 未知因子 {fname!r}")
                continue
            allowed = [str(v) for v in axis.get("values", [])]
            if str(fval) not in allowed:
                problems.append(
                    f"DESIGN_OUT_OF_SPACE: {fname}={fval!r} 不在轴 {allowed}")
    metric = design.get("metric")
    if metric is not None and str(metric) not in brief.metrics:
        problems.append(f"DESIGN_OUT_OF_SPACE: 指标 {metric!r} 不在简报列表")
    return problems
