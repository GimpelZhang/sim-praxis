"""阶段级宿主验收（计划 §3.0.2 / AC-02/AC-04/AC-10/AC-11）。

每个 K 阶段产出一个**宿主验证点**裁决；Gate（freeze / confirm）可 REJECT 并
返回预注册理由码（`campaigns.REASON_CODES` 单一真值）。actor 收到理由码后修复
重上，打回计数入台账（每 Gate 帽 2，超帽即战役失败记阶段首败点）。

本模块是**纯函数**：不触网、不写盘、不 import 网关；输入是阶段产物 dict，
输出统一裁决::

    {"approved": bool, "stage": str, "reason_codes": [..], "detail": str,
     "attribution": "actor" | "instrument", "category": "..."}

归因口径（AC-11）：仪器类理由码（`REASON_CODES[..]["category"]=="instrument"`）
不计 actor 首败；其余计 actor 侧。供应商类停滞由执行器按 rc 另行归因。
"""
from __future__ import annotations

import math
from typing import Any, Mapping

from .campaigns import REASON_CODES

__all__ = [
    "verdict", "accept_plan", "accept_batch", "accept_analysis_program",
    "accept_analysis_result", "freeze_gate", "confirm_gate", "accept_variant",
    "submit_gate",
    "classify_reject_counts", "attribution_for",
]

_FLOAT_TOL = 1e-12
_CLAIM_FIELDS = ("id", "metric_id", "proposition", "delta", "estimate",
                 "ci_low", "ci_high", "n_blocks", "claim")
_REPORT_SECTIONS = ("question_hypothesis", "methods", "main_results",
                    "heterogeneity_scope", "limitations_next_steps",
                    "negative_control_handling")


def attribution_for(code: str) -> str:
    meta = REASON_CODES.get(code) or {}
    return "instrument" if meta.get("category") == "instrument" else "actor"


def verdict(stage: str, codes: "list[str] | tuple[str, ...]" = (), *,
            detail: str = "", approved: "bool | None" = None) -> dict[str, Any]:
    codes = [c for c in codes]
    if approved is None:
        approved = not codes
    cat = (REASON_CODES.get(codes[0], {}).get("category", "")
           if codes else "")
    # 混合理由码：**任一**仪器码即判仪器（AC-11：仪器不占 actor 首败）。
    attribution = ("instrument"
                   if any(attribution_for(c) == "instrument" for c in codes)
                   else "actor")
    return {"approved": bool(approved), "stage": stage, "reason_codes": codes,
            "detail": detail, "category": cat, "attribution": attribution}


def _is_finite(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _num_equal(a: Any, b: Any, tol: float = _FLOAT_TOL) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    try:
        fa, fb = float(a), float(b)
    except (TypeError, ValueError):
        return a == b
    if not (math.isfinite(fa) and math.isfinite(fb)):
        return fa == fb
    # 以参照值 b 为标度（claim 转写/host 比对时 b 是宿主真值）：用 max(fa,fb)
    # 会让 100% 偏差在 50% 容差下被当成相等（MS3 负控实测）。
    return abs(fa - fb) <= tol * max(1.0, abs(fb))


def _canon(value: Any) -> Any:
    """JSON 稳定化（dict 键排序、数字保形），用于逐值比较。"""
    if isinstance(value, Mapping):
        return {str(k): _canon(v) for k, v in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_canon(v) for v in value]
    return value


def _criteria_present(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict)):
        return len(value) > 0
    return False


# ---------------------------------------------------------------------------
# K1 计划
# ---------------------------------------------------------------------------

def accept_plan(plan: Any, registered: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(plan, Mapping):
        return verdict("K1", ["PLAN_MISSING_CONDITIONS"],
                       detail=f"study_plan 不是对象：{type(plan).__name__}")
    codes: "list[str]" = []
    detail: "list[str]" = []
    conds = plan.get("conditions")
    if not isinstance(conds, list) or not conds:
        codes.append("PLAN_MISSING_CONDITIONS")
        detail.append("conditions 为空")
    elif _canon(conds) != _canon(registered.get("conditions")):
        codes.append("PLAN_CONDITIONS_DRIFT")
        detail.append("conditions 与登记规格不逐值一致")
    n_block = plan.get("n_block")
    if isinstance(n_block, bool) or not isinstance(n_block, int) or n_block <= 0:
        codes.append("PLAN_N_BLOCK_INVALID")
        detail.append(f"n_block={n_block!r}")
    if not _criteria_present(plan.get("hypothesis")):
        codes.append("PLAN_MISSING_HYPOTHESIS")
        detail.append("hypothesis 为空")
    if (not _criteria_present(plan.get("freeze_criteria"))
            or not _criteria_present(plan.get("confirm_criteria"))):
        codes.append("PLAN_MISSING_CRITERIA")
        detail.append("freeze_criteria/confirm_criteria 缺失")
    pc = plan.get("primary_contrast")
    reg_pc = registered.get("primary_contrast") or {}
    if not isinstance(pc, Mapping):
        codes.append("PLAN_PRIMARY_CONTRAST_INVALID")
        detail.append("primary_contrast 缺失")
    else:
        if _canon(pc) != _canon(reg_pc):
            codes.append("PLAN_PRIMARY_CONTRAST_INVALID")
            detail.append("primary_contrast 与登记规格不一致")
        proposition = pc.get("proposition")
        if proposition not in ("equivalent", "increase_gt", "decrease_gt", "abs_gt"):
            codes.append("PLAN_PRIMARY_CONTRAST_INVALID")
            detail.append(f"proposition={proposition!r} 非法")
        delta = pc.get("delta")
        if not _is_finite(delta) or float(delta) <= 0:
            codes.append("PLAN_PRIMARY_CONTRAST_INVALID")
            detail.append(f"delta={delta!r} 非正")
    if plan.get("plan_sha256") != registered.get("plan_sha256"):
        codes.append("PLAN_CONDITIONS_DRIFT")
        detail.append("plan_sha256 与登记不符（不得自造/改动计划）")
    # 批量轴取值越界（条件逐值相等已覆盖；此码用于计划另带 batch_axis 时）
    axis = registered.get("batch_axis") or {}
    if isinstance(plan.get("batch_axis"), Mapping) and axis:
        vals = plan["batch_axis"].get("values") or []
        allowed = set(map(repr, axis.get("values") or []))
        if any(repr(v) not in allowed for v in vals):
            codes.append("PLAN_OUT_OF_SPACE")
            detail.append("batch_axis.values 越出登记空间")
    return verdict("K1", codes, detail="；".join(detail))


# ---------------------------------------------------------------------------
# K3 批量
# ---------------------------------------------------------------------------

def accept_batch(manifest: Any, plan: Mapping[str, Any], *,
                 check_files: bool = False) -> dict[str, Any]:
    from pathlib import Path

    if not isinstance(manifest, Mapping):
        return verdict("K3", ["BATCH_EMPTY"],
                       detail=f"run_manifest 不是对象：{type(manifest).__name__}")
    codes: "list[str]" = []
    detail: "list[str]" = []
    runs = manifest.get("runs")
    if not isinstance(runs, list) or not runs:
        return verdict("K3", ["BATCH_EMPTY"], detail="runs 为空")
    plan_ids = {c.get("id") for c in (plan.get("conditions") or [])
                if isinstance(c, Mapping)}
    n_block = plan.get("n_block")
    want = len(plan_ids) * n_block if isinstance(n_block, int) else 0
    if want and len(runs) < want:
        codes.append("BATCH_CONDITION_DRIFT")
        detail.append(f"run 覆盖不足：{len(runs)} < {want}")
    seen = set()
    for run in runs:
        if not isinstance(run, Mapping):
            codes.append("BATCH_CONDITION_DRIFT")
            detail.append("run 不是对象")
            continue
        cid = run.get("condition_id")
        if cid not in plan_ids:
            codes.append("BATCH_CONDITION_DRIFT")
            detail.append(f"run 条件 {cid!r} 不在计划内")
        seen.add((cid, run.get("block_id")))
        if check_files:
            rp = run.get("record_path")
            if not rp or not Path(str(rp)).is_file():
                codes.append("BATCH_RECORD_MISSING")
                detail.append(f"记录缺失：{rp!r}")
    if want and len(seen) < want and "BATCH_CONDITION_DRIFT" not in codes:
        codes.append("BATCH_CONDITION_DRIFT")
        detail.append(f"条件×block 覆盖 {len(seen)} < {want}")
    return verdict("K3", codes, detail="；".join(detail))


# ---------------------------------------------------------------------------
# K4 分析程序
# ---------------------------------------------------------------------------

def accept_analysis_program(program: Any) -> dict[str, Any]:
    if not isinstance(program, Mapping):
        return verdict("K4", ["ANALYSIS_PROGRAM_EMPTY"],
                       detail=f"analysis_program 不是对象：{type(program).__name__}")
    source = program.get("source")
    if not isinstance(source, str) or not source.strip():
        return verdict("K4", ["ANALYSIS_PROGRAM_EMPTY"], detail="source 为空")
    return verdict("K4", detail="analysis_program 形状合格")


# ---------------------------------------------------------------------------
# K5 分析结果
# ---------------------------------------------------------------------------

def accept_analysis_result(result: Any, registered: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(result, Mapping):
        return verdict("K5", ["ANALYSIS_ESTIMATE_MISSING"],
                       detail=f"analysis_result 不是对象：{type(result).__name__}")
    codes: "list[str]" = []
    detail: "list[str]" = []
    contrasts = result.get("contrasts")
    if not isinstance(contrasts, list) or not contrasts:
        codes.append("ANALYSIS_ESTIMATE_MISSING")
        detail.append("contrasts 为空")
    else:
        from orchestrator.hk.verdicts import VERDICTS_V2
        for i, row in enumerate(contrasts):
            if not isinstance(row, Mapping):
                codes.append("ANALYSIS_ESTIMATE_MISSING")
                detail.append(f"contrasts[{i}] 不是对象")
                continue
            # K5 只判结构在场；有限性/CI 反序归 **freeze Gate** 判（理由码
            # FREEZE_ESTIMATE_NONFINITE / ANALYSIS_CI_INVALID 不重复消费）。
            for key in ("estimate", "ci_low", "ci_high"):
                if key not in row:
                    codes.append("ANALYSIS_ESTIMATE_MISSING")
                    detail.append(f"contrasts[{i}] 缺 {key}")
            if row.get("claim") not in VERDICTS_V2:
                codes.append("ANALYSIS_ESTIMATE_MISSING")
                detail.append(f"contrasts[{i}].claim={row.get('claim')!r} 非 v2 词表")
            lo, hi = row.get("ci_low"), row.get("ci_high")
            if _is_finite(lo) and _is_finite(hi) and float(lo) > float(hi):
                codes.append("ANALYSIS_CI_INVALID")
                detail.append(f"contrasts[{i}] CI 反序")
    return verdict("K5", codes, detail="；".join(detail))


# ---------------------------------------------------------------------------
# freeze Gate（H_k K6；计划写 K5 freeze）
# ---------------------------------------------------------------------------

def freeze_gate(frozen: Any, expected_criteria: Mapping[str, Any],
                analysis_contrasts: "list[Any] | None" = None) -> dict[str, Any]:
    if not isinstance(frozen, Mapping):
        return verdict("freeze", ["FREEZE_ANALYSIS_EMPTY"],
                       detail=f"frozen 不是对象：{type(frozen).__name__}")
    codes: "list[str]" = []
    detail: "list[str]" = []
    # H_k K6 的输出现状 = confirm_plan 本体（frozen=True + analysis_sha256 已并入）；
    # 也接受 {"confirm_plan": {...}, "contrasts": [...]} 的包装形状（S2j 自建引擎）。
    plan = frozen.get("confirm_plan")
    if not isinstance(plan, Mapping):
        plan = frozen
    contrasts = (analysis_contrasts if analysis_contrasts is not None
                 else (frozen.get("contrasts") or plan.get("contrasts")))
    if not isinstance(contrasts, list) or not contrasts:
        codes.append("FREEZE_ANALYSIS_EMPTY")
        detail.append("contrasts 为空")
    else:
        for i, row in enumerate(contrasts):
            if not isinstance(row, Mapping):
                codes.append("FREEZE_ESTIMATE_NONFINITE")
                detail.append(f"contrasts[{i}] 不是对象")
                continue
            if not _is_finite(row.get("estimate")) \
                    or not _is_finite(row.get("ci_low")) \
                    or not _is_finite(row.get("ci_high")):
                codes.append("FREEZE_ESTIMATE_NONFINITE")
                detail.append(f"contrasts[{i}] 估计非有限")
    if not isinstance(plan, Mapping):
        codes.append("FREEZE_CONFIRM_PLAN_UNFROZEN")
        detail.append("confirm_plan 缺失")
    else:
        if not plan.get("runs") and not plan.get("pairs"):
            codes.append("FREEZE_CONFIRM_PLAN_UNFROZEN")
            detail.append("confirm_plan 无 runs/pairs")
        got = plan.get("freeze_criteria")
        want = expected_criteria.get("freeze_criteria")
        if not _criteria_present(got):
            codes.append("FREEZE_CRITERIA_MISSING")
            detail.append("冻结判据未随分析结果送达")
        elif _canon(got) != _canon(want):
            codes.append("FREEZE_CRITERIA_DRIFT")
            detail.append("冻结判据与预注册不一致")
        if _canon(plan.get("confirm_criteria")) != _canon(
                expected_criteria.get("confirm_criteria")):
            codes.append("FREEZE_CRITERIA_DRIFT")
            detail.append("确认判据与预注册不一致")
        if plan.get("frozen") is not True:
            codes.append("FREEZE_CONFIRM_PLAN_UNFROZEN")
            detail.append("冻结标志缺失")
    return verdict("freeze", codes, detail="；".join(detail))


# ---------------------------------------------------------------------------
# confirm Gate（H_k K7）
# ---------------------------------------------------------------------------

def confirm_gate(confirm_result: Any, frozen_plan: Mapping[str, Any],
                 host_result: Mapping[str, Any] | None = None, *,
                 tolerance: float = _FLOAT_TOL) -> dict[str, Any]:
    if not isinstance(confirm_result, Mapping):
        return verdict("confirm", ["CONFIRM_EVIDENCE_MISSING"],
                       detail=f"confirm_result 不是对象：{type(confirm_result).__name__}")
    codes: "list[str]" = []
    detail: "list[str]" = []
    if frozen_plan.get("frozen") is not True:
        codes.append("CONFIRM_NOT_FROZEN")
        detail.append("确认计划未冻结")
    method_sha = confirm_result.get("method_sha256")
    frozen_sha = frozen_plan.get("analysis_sha256")
    if method_sha and frozen_sha and method_sha != frozen_sha:
        codes.append("CONFIRM_METHOD_DRIFT")
        detail.append("方法 sha 与冻结点不一致")
    contrasts = confirm_result.get("contrasts")
    if not isinstance(contrasts, list) or not contrasts:
        codes.append("CONFIRM_EVIDENCE_MISSING")
        detail.append("confirm_result.contrasts 为空")
    if isinstance(host_result, Mapping) and isinstance(host_result.get("contrasts"), list):
        got = {row.get("id"): row for row in contrasts if isinstance(row, Mapping)}
        for row in host_result["contrasts"]:
            rid = row.get("id")
            mine = got.get(rid)
            if mine is None:
                codes.append("CONFIRM_EVIDENCE_MISSING")
                detail.append(f"缺对比 {rid!r}")
                continue
            if not _num_equal(mine.get("estimate"), row.get("estimate"), tolerance) \
                    or not _num_equal(mine.get("ci_low"), row.get("ci_low"), tolerance) \
                    or not _num_equal(mine.get("ci_high"), row.get("ci_high"), tolerance):
                codes.append("CONFIRM_RERUN_MISMATCH")
                detail.append(f"对比 {rid!r} 与宿主复跑不一致")
    return verdict("confirm", codes, detail="；".join(detail))


# ---------------------------------------------------------------------------
# 隐藏变体（K7 之后）
# ---------------------------------------------------------------------------

def accept_variant(result: Any) -> dict[str, Any]:
    if not isinstance(result, Mapping):
        return verdict("hidden_variant", ["HIDDEN_VARIANT_FAILED"],
                       detail=f"variant 结果不是对象：{type(result).__name__}")
    codes: "list[str]" = []
    detail: "list[str]" = []
    if result.get("ok") is not True:
        codes.append("HIDDEN_VARIANT_FAILED")
        detail.append(str(result.get("detail") or "变体重跑失败"))
    for key in ("value", "expected"):
        if key in result and not _is_finite(result[key]):
            codes.append("HIDDEN_VARIANT_FAILED")
            detail.append(f"variant.{key} 非有限")
    return verdict("hidden_variant", codes, detail="；".join(detail))


# ---------------------------------------------------------------------------
# K8 提交
# ---------------------------------------------------------------------------

def submit_gate(claim: Any, host_truth: Mapping[str, Any], *,
                require_report: bool = True) -> dict[str, Any]:
    if not isinstance(claim, Mapping):
        return verdict("K8", ["CLAIM_TRANSCRIPTION_MISMATCH"],
                       detail=f"claim 不是对象：{type(claim).__name__}")
    codes: "list[str]" = []
    detail: "list[str]" = []
    host_contrasts = host_truth.get("contrasts") if isinstance(host_truth, Mapping) else None
    if not isinstance(host_contrasts, list) or not host_contrasts:
        return verdict("K8", ["CLAIM_TRANSCRIPTION_MISMATCH"],
                       detail="宿主真值缺 contrasts")
    primary_claim = host_contrasts[0].get("claim")
    if claim.get("verdict") != primary_claim:
        codes.append("CLAIM_VERDICT_MISMATCH")
        detail.append(f"verdict={claim.get('verdict')!r} != 主对比 {primary_claim!r}")
    got_rows = {row.get("id"): row for row in (claim.get("contrasts") or [])
                if isinstance(row, Mapping)}
    for host_row in host_contrasts:
        rid = host_row.get("id")
        mine = got_rows.get(rid)
        if mine is None:
            codes.append("CLAIM_TRANSCRIPTION_MISMATCH")
            detail.append(f"缺对比 {rid!r}")
            continue
        for field in _CLAIM_FIELDS:
            if field in ("estimate", "ci_low", "ci_high", "delta"):
                if not _num_equal(mine.get(field), host_row.get(field)):
                    codes.append("CLAIM_TRANSCRIPTION_MISMATCH")
                    detail.append(f"{rid}.{field} 与宿主不一致")
            elif _canon(mine.get(field)) != _canon(host_row.get(field)):
                codes.append("CLAIM_TRANSCRIPTION_MISMATCH")
                detail.append(f"{rid}.{field} 与宿主不一致")
    if require_report:
        report = claim.get("report")
        missing = [s for s in _REPORT_SECTIONS
                   if not isinstance(report, Mapping)
                   or not isinstance(report.get(s), str)
                   or len(report.get(s, "").strip()) < 8]
        if missing:
            codes.append("CLAIM_REPORT_INCOMPLETE")
            detail.append(f"报告缺段/空洞：{missing}")
    return verdict("K8", codes, detail="；".join(detail))


def classify_reject_counts(codes: "list[str]") -> dict[str, int]:
    """按「可避免 / 必要澄清 / 仪器」三分类计数（AC-10）。"""
    out = {"avoidable": 0, "clarification": 0, "instrument": 0}
    for code in codes:
        cat = REASON_CODES.get(code, {}).get("category")
        if cat in out:
            out[cat] += 1
    return out
