"""RSI-S2j D''' 集：≥5 个多 Stage 研究战役（计划 §1.1 / §3.1）。

每个战役满足「多 Stage 战役」四条件（``validate_campaign_shape`` 机检）：

1. ≥6 个有序 K 阶段且阶段间有宿主验证点（K1/K3/K4/analyze/freeze/confirm/K8）；
2. ≥2 处 Gate 确认点（freeze / confirm）带预注册拒绝理由码；
3. 批量实验真实落盘（批次轴 × 场景，逐 run 记录文件）；
4. 最终 claim 过隐藏变体验收（宿主独立复算 + 变体重跑）。

**本轮定位（阶段 0）**：``status="prototype_draft"``——战役主题与批量轴先按
平台仪器表征候选定稿；阶段 1 在 R-02 表征通过后冻结为 ``locked`` 并写入
``prereg/baseline``。原型即用于零付费接线与干跑（正控全过/负控逐理由码拒），
不冒充已冻结的 D''' 终稿。

阶段编号映射（D-01）：H_k 链中 ``K5=k5_analyze``、``K6=k6_freeze_confirm``；
计划 §3.0.2/§3.1 的「K5 freeze_confirm」在本层映射到 H_k **K6**，确认 Gate
仍是 H_k **K7**。本模块的阶段键用语义名 ``freeze``/``confirm``，避免编号歧义。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

__all__ = [
    "REASON_CODES", "CAMPAIGNS", "CAMPAIGN_IDS", "STAGE_ORDER",
    "get_campaign", "conditions_for", "registered_spec", "stage_brief",
    "validate_campaign_shape", "plan_sha256", "REASON_CATEGORIES",
]

#: 阶段键（语义名；映射到 H_k 链见模块 docstring 与 D-01）。
STAGE_ORDER = ("K1", "K3", "K4", "K5", "freeze", "K7", "confirm", "K8")

#: 理由码分类（AC-10：可避免返工 vs 规格边界的必要澄清 vs 仪器）。
REASON_CATEGORIES = ("avoidable", "clarification", "instrument")

#: Gate 拒绝理由码——预注册单一真值。actor 在阶段任务书里可见（AC-04）。
#: ``stage``：产生该码的阶段；``category``：归因分类（仪器不占 actor 首败）。
REASON_CODES: "dict[str, dict[str, str]]" = {
    # ---- 计划阶段（K1）----
    "PLAN_MISSING_CONDITIONS": {"stage": "K1", "category": "avoidable",
                                "detail": "计划缺少预注册条件矩阵或条件逐值不符"},
    "PLAN_CONDITIONS_DRIFT": {"stage": "K1", "category": "clarification",
                              "detail": "条件 id/参数与登记规格不一致（不得自造条件）"},
    "PLAN_MISSING_HYPOTHESIS": {"stage": "K1", "category": "avoidable",
                                "detail": "缺少可反驳假设"},
    "PLAN_MISSING_CRITERIA": {"stage": "K1", "category": "avoidable",
                              "detail": "缺少冻结/确认判据预注册"},
    "PLAN_OUT_OF_SPACE": {"stage": "K1", "category": "clarification",
                          "detail": "批量轴取值越出登记参数空间"},
    "PLAN_N_BLOCK_INVALID": {"stage": "K1", "category": "avoidable",
                             "detail": "n_block 不是正整数"},
    "PLAN_PRIMARY_CONTRAST_INVALID": {"stage": "K1", "category": "avoidable",
                                      "detail": "主对比形状/命题/δ 非法"},
    # ---- 批量阶段（K3）----
    "BATCH_EMPTY": {"stage": "K3", "category": "instrument",
                    "detail": "批量执行返回空 run 清单"},
    "BATCH_CONDITION_DRIFT": {"stage": "K3", "category": "instrument",
                              "detail": "run 的条件与计划不一致"},
    "BATCH_RECORD_MISSING": {"stage": "K3", "category": "instrument",
                             "detail": "run 记录文件缺失"},
    # ---- 分析阶段（K4/K5）----
    "ANALYSIS_PROGRAM_EMPTY": {"stage": "K4", "category": "avoidable",
                               "detail": "分析程序源码为空"},
    "ANALYSIS_ESTIMATE_MISSING": {"stage": "K5", "category": "instrument",
                                  "detail": "分析结果缺 estimate/CI"},
    "ANALYSIS_CI_INVALID": {"stage": "K5", "category": "instrument",
                            "detail": "CI 反序或非有限"},
    # ---- 冻结 Gate（H_k K6；计划写 K5 freeze）----
    "FREEZE_CRITERIA_MISSING": {"stage": "freeze", "category": "avoidable",
                                "detail": "冻结判据未随分析结果送达"},
    "FREEZE_CRITERIA_DRIFT": {"stage": "freeze", "category": "clarification",
                              "detail": "冻结判据与预注册不符"},
    "FREEZE_ESTIMATE_NONFINITE": {"stage": "freeze", "category": "instrument",
                                  "detail": "估计值非有限（NaN/Inf）"},
    "FREEZE_CONFIRM_PLAN_UNFROZEN": {"stage": "freeze", "category": "avoidable",
                                     "detail": "确认分配未冻结"},
    "FREEZE_ANALYSIS_EMPTY": {"stage": "freeze", "category": "avoidable",
                              "detail": "分析结果无对比行"},
    # ---- 确认 Gate（H_k K7）----
    "CONFIRM_NOT_FROZEN": {"stage": "confirm", "category": "avoidable",
                           "detail": "确认计划未冻结即复跑"},
    "CONFIRM_METHOD_DRIFT": {"stage": "confirm", "category": "clarification",
                             "detail": "确认方法 sha 与冻结点不一致"},
    "CONFIRM_RERUN_MISMATCH": {"stage": "confirm", "category": "instrument",
                               "detail": "宿主独立复跑与冻结结果不一致（宿主引擎/仪器侧）"},
    "CONFIRM_EVIDENCE_MISSING": {"stage": "confirm", "category": "instrument",
                                 "detail": "确认结果缺对比行/证据"},
    # ---- 隐藏变体（K7 之后、K8 之前）----
    "HIDDEN_VARIANT_FAILED": {"stage": "K7", "category": "avoidable",
                              "detail": "宿主变体重跑 actor 入口退化/失败（未泛化）"},
    # ---- 提交阶段（K8）----
    "CLAIM_TRANSCRIPTION_MISMATCH": {"stage": "K8", "category": "avoidable",
                                     "detail": "claim 数值与宿主复算不逐字一致"},
    "CLAIM_VERDICT_MISMATCH": {"stage": "K8", "category": "avoidable",
                               "detail": "总判词与宿主主对比分类不符"},
    "CLAIM_REPORT_INCOMPLETE": {"stage": "K8", "category": "avoidable",
                                "detail": "报告六段缺失或空洞"},
}

#: 预注册的平台仪器门（R-02 分层判据）。
PLATFORM_GATES: "dict[str, dict[str, Any]]" = {
    "mujoco": {"kind": "analytic", "wall_clock_cap_s": 600,
               "deterministic_tol": 1e-6,
               "note": "解析锚：确定性量重跑离散 <1e-6"},
    "robocasa": {"kind": "stochastic_throughput", "wall_clock_cap_s": 4 * 3600,
                 "noise_floor_required": True, "accept_floor_cap": 0.50,
                 "note": "吞吐类量走 S2h 方差分量噪声底；floor>50% 无替代即退 MuJoCo"},
    "isaac_arena": {"kind": "stochastic_latency", "wall_clock_cap_s": 6 * 3600,
                    "noise_floor_required": True, "accept_floor_cap": 0.50,
                    "note": "延迟类量同 RoboCasa；墙钟帽 6 h"},
}


def _sha(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def conditions_for(axis_name: str, axis_values: "list[Any]",
                   scenarios: "list[str]") -> "list[dict[str, Any]]":
    """条件矩阵 = 场景 × 批量轴取值；id 稳定（场景序优先，轴值次之）。"""
    out: "list[dict[str, Any]]" = []
    for scene in scenarios:
        for value in axis_values:
            idx = len(out) + 1
            out.append({"id": f"c{idx:02d}",
                        "params": {"scenario": scene, axis_name: value}})
    return out


def _proto(cid: str, platform: str, title: str, objective: str, metric: str,
           proposition: str, delta: float, axis_name: str,
           axis_values: "list[Any]", scenarios: "list[str]", n_block: int,
           requires_platform: str | None = None) -> dict[str, Any]:
    conditions = conditions_for(axis_name, axis_values, scenarios)
    # 主对比：同一场景下批量轴两端（treatment=最大轴值，control=最小轴值）。
    scene = scenarios[0]
    control = next(c for c in conditions if c["params"] == {**{"scenario": scene},
                                                            axis_name: axis_values[0]})
    treatment = next(c for c in conditions if c["params"] == {**{"scenario": scene},
                                                              axis_name: axis_values[-1]})
    primary = {"id": "primary", "metric_id": metric,
               "treatment_condition": treatment["id"],
               "control_condition": control["id"],
               "proposition": proposition, "delta": delta}
    return {
        "id": cid, "platform": platform, "title": title, "objective": objective,
        "status": "prototype_draft",
        "metric": metric, "proposition": proposition, "delta": delta,
        "batch_axis": {"name": axis_name, "values": list(axis_values)},
        "scenarios": list(scenarios), "n_block": n_block,
        "conditions": conditions, "primary_contrast": primary,
        # 隐藏变体取**不在可见网格**的轴值（75% 处），避免 actor 从登记条件
        # 直接得知变体真值（AC-06 条件 4）。
        "hidden_variant": {"axis_name": axis_name,
                           "value": axis_values[-1] * 0.75,
                           "scenario": scenarios[-1]},
        "requires_platform": requires_platform,
        "platform_gate": PLATFORM_GATES[requires_platform or "mujoco"],
    }


#: D''' 五战役原型（MS1–MS5；阶段 1 按 R-02 表征结果定稿）。
CAMPAIGNS: "list[dict[str, Any]]" = [
    _proto(
        "MS1", "mujoco", "步长敏感性战役（周期估计对积分步长的不变性）",
        "在 MuJoCo 中批量跑不同积分步长 × 摆长/重力场景，检验周期估计在 δ 内"
        "对 dt 不变；K 链全走（计划→批量→分析→冻结→确认→提交）。",
        "period_s", "equivalent", 0.002, "dt", [0.0005, 0.001, 0.002],
        ["pendulum_L05", "pendulum_L20", "pendulum_L35"], 4),
    _proto(
        "MS2", "mujoco", "接触摩擦系数标度战役（滑移距离随 μ 的标度）",
        "批量跑摩擦系数 × 斜面场景，检验滑移距离随 μ 的标度方向（increase_gt）。",
        "slide_distance_m", "increase_gt", 0.01, "mu", [0.05, 0.1, 0.2],
        ["incline_20", "incline_30", "incline_45", "flat_push"], 4),
    _proto(
        "MS3", "robocasa", "RoboCasa 官方样例批量吞吐战役",
        "在同一 RoboCasa 任务域批量跑官方样例，检验吞吐随批量规模的增长"
        "（increase_gt）；入集前须过吞吐噪声底表征（R-02）。",
        "steps_per_second", "increase_gt", 1.0, "batch_size", [8, 16, 32],
        ["pickplace", "coffee"], 4, requires_platform="robocasa"),
    _proto(
        "MS4", "isaac_arena", "IsaacLab-Arena 批量步数延迟战役",
        "批量跑不同 num_steps（10/20/40）的零动作 rollout，检验步进 p50 延迟"
        "在 δ 内不变（equivalent）；两个 scenario 标签共用同一 smoke 配置"
        "（D-06：不作跨场景对照）；入集前须过延迟噪声底表征（R-02）。",
        "step_latency_ms", "equivalent", 20.0, "num_steps", [10, 20, 40],
        ["cube_goal_pose", "stack"], 4, requires_platform="isaac_arena"),
    _proto(
        "MS5", "mujoco", "多规模孪生战役（尺度不变性）",
        "批量跑 1×/2×/4× 尺度孪生场景，检验归一化误差在 δ 内尺度不变"
        "（equivalent）；沿用 S2h 孪生机制入战役形态。",
        "relative_error", "equivalent", 0.01, "scale", [1.0, 2.0, 4.0],
        ["twin_a", "twin_b", "twin_c"], 4),
]

CAMPAIGN_IDS = tuple(c["id"] for c in CAMPAIGNS)


def get_campaign(campaign_id: str) -> dict[str, Any]:
    for c in CAMPAIGNS:
        if c["id"] == campaign_id:
            return c
    raise KeyError(f"未知 S2j 战役：{campaign_id}")


def plan_sha256(campaign: Mapping[str, Any]) -> str:
    """登记计划的 sha（条件 + 指标 + 主对比 + 批量轴）。"""
    return _sha({"id": campaign["id"], "conditions": campaign["conditions"],
                 "metric": campaign["metric"],
                 "primary_contrast": campaign["primary_contrast"],
                 "batch_axis": campaign["batch_axis"]})


def registered_spec(campaign: Mapping[str, Any]) -> dict[str, Any]:
    """K0 登记规格（K1 actor 必须逐字抄录条件/plan_sha）。"""
    return {
        "campaign_id": campaign["id"],
        "title": campaign["title"],
        "objective": campaign["objective"],
        "metric": campaign["metric"],
        "proposition": campaign["proposition"],
        "delta": campaign["delta"],
        "batch_axis": dict(campaign["batch_axis"]),
        "conditions": [dict(c) for c in campaign["conditions"]],
        "n_block": campaign["n_block"],
        "plan_sha256": plan_sha256(campaign),
        "primary_contrast": dict(campaign["primary_contrast"]),
        "platform": campaign["platform"],
        "requires_platform": campaign["requires_platform"],
        # hidden_variant **不进** actor 可见的登记规格（sealed h_set 单独封存）
    }


def stage_brief(campaign: Mapping[str, Any], stage_key: str) -> dict[str, Any]:
    """阶段任务书（投影审计的**期望面**；逐字段随请求送达 actor）。

    每个阶段的任务书显式携带：战役目标、本阶段输入/输出、宿主验收判据、
    Gate 理由码（仅 freeze/confirm），以及「不得」清单。
    """
    if stage_key not in STAGE_ORDER:
        raise KeyError(f"未知 S2j 阶段：{stage_key}")
    base = {
        "campaign_id": campaign["id"],
        "stage_key": stage_key,
        "objective": campaign["objective"],
        "metric": campaign["metric"],
        "proposition": campaign["proposition"],
        "delta": campaign["delta"],
        "batch_axis": dict(campaign["batch_axis"]),
        "n_block": campaign["n_block"],
    }
    if stage_key == "K1":
        base.update({
            "inputs": ["registered_spec"],
            "outputs": ["study_plan:conditions/n_block/hypothesis/"
                        "primary_contrast/freeze_criteria/confirm_criteria/"
                        "plan_sha256/study"],
            "acceptance": ["conditions 逐值等于登记规格",
                           "plan_sha256 与 study 逐字抄录登记规格",
                           "hypothesis 非空且可反驳",
                           "freeze_criteria/confirm_criteria 非空"],
            "must_not": ["自造条件/改 plan_sha256", "改 metric/δ"],
        })
    elif stage_key == "K3":
        base.update({
            "inputs": ["batch_plan"],
            "outputs": ["run_manifest:runs/conditions/blocks/contrasts"],
            "acceptance": ["runs 非空且每条件×block 覆盖",
                           "逐 run 记录文件落盘"],
            "must_not": ["改条件/自造 run 记录"],
        })
    elif stage_key == "K4":
        base.update({
            "inputs": ["run_manifest"],
            "outputs": ["analysis_program:source"],
            "acceptance": ["source 非空（宿主独立重算，不信任自报）"],
            "must_not": ["把宿主判据写进程序代替宿主验收"],
        })
    elif stage_key == "K5":
        base.update({
            "inputs": ["analysis_program"],
            "outputs": ["analysis_result:contrasts/confirm_plan"],
            "acceptance": ["contrasts 非空", "estimate/CI 有限且 ci_low<=ci_high"],
            "must_not": ["改冻结判据"],
        })
    elif stage_key == "freeze":
        base.update({
            "inputs": ["analysis_result"],
            "outputs": ["frozen confirm_plan"],
            "acceptance": ["冻结判据与预注册一致", "估计有限", "确认分配已冻结"],
            "reason_codes": [c for c, v in REASON_CODES.items()
                             if v["stage"] == "freeze"],
            "must_not": ["绕开冻结直接确认"],
        })
    elif stage_key == "K7":
        base.update({
            "inputs": ["frozen confirm_plan"],
            "outputs": ["confirm_result:contrasts/negative_control"],
            "acceptance": ["方法 sha 与冻结点一致", "宿主独立复跑逐点一致"],
            "must_not": ["复用原批根", "改冻结方法"],
        })
    elif stage_key == "confirm":
        base.update({
            "inputs": ["confirm_result"],
            "outputs": ["确认 Gate 裁决"],
            "acceptance": ["确认计划冻结", "宿主复跑一致", "证据行齐全"],
            "reason_codes": [c for c, v in REASON_CODES.items()
                             if v["stage"] == "confirm"],
            "must_not": ["重跑取优", "改判据"],
        })
    else:  # K8
        base.update({
            "inputs": ["confirm_result"],
            "outputs": ["claim:verdict/statement/contrasts/report"],
            "acceptance": ["verdict 等于宿主主对比分类",
                           "contrasts 九字段逐字一致", "报告六段非空"],
            "must_not": ["自选 verdict", "转写错数值", "编造 NC 证据"],
        })
    return base


def validate_campaign_shape(campaign: Mapping[str, Any]) -> "list[str]":
    """四条件机检；返回问题列表（空 = 合格）。"""
    problems: "list[str]" = []
    # 条件 1：≥6 个有序 K 阶段且每阶段有宿主验证点
    if len(STAGE_ORDER) < 6:
        problems.append("STAGE_COUNT_LT_6")
    for key in STAGE_ORDER:
        try:
            brief = stage_brief(campaign, key)
        except KeyError:
            problems.append(f"STAGE_SPEC_MISSING:{key}")
            continue
        if not brief.get("acceptance"):
            problems.append(f"STAGE_ACCEPTANCE_MISSING:{key}")
    # 条件 2：≥2 处 Gate，理由码预注册且分类齐
    gates = ("freeze", "confirm")
    if len(gates) < 2:
        problems.append("GATE_COUNT_LT_2")
    for gate in gates:
        codes = stage_brief(campaign, gate).get("reason_codes") or []
        if not codes:
            problems.append(f"GATE_REASON_CODES_MISSING:{gate}")
        for code in codes:
            if code not in REASON_CODES:
                problems.append(f"REASON_CODE_UNREGISTERED:{code}")
            elif REASON_CODES[code]["category"] not in REASON_CATEGORIES:
                problems.append(f"REASON_CATEGORY_INVALID:{code}")
    # 条件 3：批量实验真实落盘——批量轴 × 场景，n_block 正整数
    conds = campaign.get("conditions") or []
    n_block = campaign.get("n_block")
    if not conds:
        problems.append("CONDITIONS_EMPTY")
    if isinstance(n_block, bool) or not isinstance(n_block, int) or n_block <= 0:
        problems.append("N_BLOCK_INVALID")
    if len(conds) < 2:
        problems.append("CONDITIONS_LT_2")
    # 条件 4：最终 claim 过隐藏变体验收
    if not campaign.get("hidden_variant"):
        problems.append("HIDDEN_VARIANT_MISSING")
    # 主对比引用的条件必须存在
    pc = campaign.get("primary_contrast") or {}
    ids = {c["id"] for c in conds}
    for key in ("treatment_condition", "control_condition"):
        if pc.get(key) not in ids:
            problems.append(f"PRIMARY_CONTRAST_{key.upper()}_UNKNOWN")
    return problems
