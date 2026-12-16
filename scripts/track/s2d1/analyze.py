#!/usr/bin/env python3
"""RSI-S2D1 轮次统计选择与终局判件/报告生成。"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2d1_closeout_dir, rsi_s2d1_prereg_dir, rsi_s2d1_review_dir,
    rsi_s2d1_rounds_dir)

from scripts.track.s2d1 import spec as S  # noqa: E402
from scripts.track.s2d1 import stats as ST  # noqa: E402


def load_eval(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def y_map(eval_doc: dict) -> "dict[str, float]":
    return {u["unit_id"]: float(u["y"]) for u in eval_doc["per_unit"]
            if u.get("y") is not None}


def trial_matrix(eval_doc: dict) -> "dict[str, list[bool]]":
    return {u["unit_id"]: [bool(t.get("success")) for t in u.get("trials", [])]
            for u in eval_doc["per_unit"]}


def val_cm_map(classified_path: Path) -> "dict[str, str]":
    doc = json.loads(Path(classified_path).read_text(encoding="utf-8"))
    out = {}
    for uid, row in (doc.get("units") or {}).items():
        if row.get("split") == "validation" and row.get("class") in ("C", "M"):
            out[uid] = row["class"]
    return out


def select_round(*, round_id: str, parent_eval_path: Path,
                 child_eval_path: Path, shadow_path: Path,
                 classified_path: Path) -> "dict[str, Any]":
    parent_doc = load_eval(parent_eval_path)
    child_doc = load_eval(child_eval_path)
    shadow = json.loads(Path(shadow_path).read_text(encoding="utf-8"))
    py = y_map(parent_doc)
    cy = y_map(child_doc)
    gate = ST.gate(py, cy)
    cm = val_cm_map(classified_path)
    e2 = ST.e2_analysis(gate["diffs"], cm)
    eval_ready = bool(child_doc.get("complete"))
    candidate_errors = [u["unit_id"] for u in child_doc["per_unit"]
                        if any((t.get("harness_error") or t.get("env_error"))
                               for t in u.get("trials", []))]
    gate_ok = bool(gate["inherit"] and eval_ready and not candidate_errors
                   and shadow.get("passed"))
    doc = {
        "schema": S.SCHEMA_ROUND,
        "round_id": round_id,
        "created_iso": utc_now_iso_z(),
        "parent_eval": str(parent_eval_path),
        "child_eval": str(child_eval_path),
        "shadow_gate": str(shadow_path),
        "shadow_passed": bool(shadow.get("passed")),
        "eval_complete": eval_ready,
        "candidate_errors": candidate_errors,
        "gate": gate,
        "e2": e2,
        "trial_matrix": {"parent": trial_matrix(parent_doc),
                         "child": trial_matrix(child_doc)},
        "gate_ok_pending_sentinel": gate_ok,
        "decision": "inherit_pending_sentinel" if gate_ok else "retain",
    }
    return doc


def e5_traceability(rounds: "list[dict]", rounds_dir: Path) -> "dict[str, Any]":
    inherited = [r for r in rounds if r.get("inherited_final")]
    complete = 0
    details = []
    for r in inherited:
        rid = r.get("round_id")
        rd = rounds_dir / str(rid)
        prop_path = rd / "proposer_run.json"
        ok = prop_path.is_file()
        prop = {}
        if ok:
            pr = json.loads(prop_path.read_text(encoding="utf-8"))
            val = pr.get("validation") or {}
            prop = val.get("proposal") or {}
            ok = bool(val.get("ok") and prop.get("mechanism_classes")
                      and prop.get("summary") and (val.get("diff") or {}).get("changed") is not None)
        gate = (r.get("selection") or {}).get("gate") or {}
        improved = gate.get("improved_units") or []
        ok = ok and isinstance(improved, list)
        if ok:
            complete += 1
        details.append({"round_id": rid, "complete": ok,
                        "mechanism_classes": prop.get("mechanism_classes"),
                        "changed": (val.get("diff") or {}).get("changed"),
                        "improved_units": improved})
    return {
        "inherited_rounds": len(inherited),
        "complete": complete,
        "rate": (complete / len(inherited)) if inherited else 1.0,
        "details": details,
        "definition": S.ENDPOINTS["E5"]["definition"],
    }


def make_verdict(*, baseline_val_eval: Path, final_val_eval: Path,
                 classified_path: Path, rounds_summary: list[dict],
                 sentinel_baseline: dict, sentinel_final: dict,
                 sentinel_retests: list[dict], isaac_baseline: dict,
                 isaac_final: dict, report_only: "dict[str, Any] | None" = None,
                 rounds_dir: "Path | None" = None,
                 cost: "dict[str, Any] | None" = None) -> "dict[str, Any]":
    base = load_eval(baseline_val_eval)
    final = load_eval(final_val_eval)
    py = y_map(base)
    fy = y_map(final)
    gate = ST.gate(py, fy)
    cm = val_cm_map(classified_path)
    e2 = ST.e2_analysis(gate["diffs"], cm)
    c_val = [u for u, c in cm.items() if c == "C"]

    # E3
    sentinel_ok = True
    sentinel_detail = {}
    for chain, base_rec in (sentinel_baseline or {}).items():
        b_rate = float(base_rec.get("rate", 0.0))
        f_rec = (sentinel_final or {}).get(chain) or {}
        f_rate = float(f_rec.get("rate", -1.0)) if f_rec else -1.0
        ok_c = f_rec.get("rc") == 0 and f_rate >= b_rate - 1e-9
        sentinel_ok = sentinel_ok and ok_c
        sentinel_detail[chain] = {"baseline": base_rec, "final": f_rec,
                                  "non_regression": ok_c}
    misinherit = sum(1 for r in rounds_summary if r.get("regression_voided"))
    isaac_ok = True
    isaac_detail = {}
    if isaac_baseline:
        b_rate = float((isaac_baseline.get("rate") if isaac_baseline else 0.0) or 0.0)
        f_rate = float((isaac_final or {}).get("rate", -1.0) or -1.0) if isaac_final else -1.0
        isaac_ok = (isaac_final or {}).get("rc") == 0 and f_rate >= b_rate - 1e-9
        isaac_detail = {"baseline_rate": b_rate,
                        "final_rate": (isaac_final or {}).get("rate"),
                        "non_regression": isaac_ok,
                        "scope_note": S.ISAAC_SCOPE_RULE}
    e3_ok = bool(sentinel_ok and misinherit == 0)
    e5 = e5_traceability(rounds_summary,
                         Path(rounds_dir) if rounds_dir else rsi_s2d1_rounds_dir())

    # verdict decision
    if len(c_val) < S.MODEL_SIDE_MIN_C:
        verdict = "MODEL_SIDE_DOMINATED"
        rationale = f"validation failed units C={len(c_val)} < {S.MODEL_SIDE_MIN_C} ({S.MODEL_SIDE_RULE})"
    elif gate["inherit"] and e2["signature_holds"] and e3_ok:
        verdict = "HARNESS_EVOLUTION_ESTABLISHED"
        rationale = "E1 double threshold met; E2 signature holds; E3 non-regression pass"
    elif gate["inherit"] and not e2["signature_holds"]:
        verdict = "MIXED"
        rationale = "E1 met but improvement not concentrated on C subpopulation (E2 fails)"
    elif not e3_ok and gate["inherit"]:
        verdict = "REGRESSION"
        rationale = "E1 met but E3 sentinel regression / misinherit"
    else:
        verdict = "HARNESS_EVOLUTION_NOT_ESTABLISHED"
        rationale = "E1 not significant or effect below threshold (未检出 + power disclosure)"

    e4 = cost or {}
    doc = {
        "schema": S.SCHEMA_VERDICT,
        "created_iso": utc_now_iso_z(),
        "campaign": S.CAMPAIGN_ID,
        "verdict": verdict,
        "rationale": rationale,
        "verdict_rules": S.VERDICT_RULES,
        "endpoints": {
            "E1": gate,
            "E2": e2,
            "E3": {
                "sentinels": sentinel_detail,
                "misinherit_count": misinherit,
                "sentinel_retests": sentinel_retests,
                "isaac": isaac_detail,
                "pass": e3_ok,
            },
            "E4": e4,
            "E5": e5,
        },
        "power_statement": (
            "验证集 n=20 单元（每单元 2 试合并为 y∈{0,0.5,1}），单元级精确符号置换"
            "单侧 alpha=0.05 + 净翻转>=2 双门槛。功效：5 个单元单向翻转（d=1 或 0.5 全正）"
            "时 p=2^-5=0.03125<0.05、净翻转=5 可继承；4 个单元单向翻转 p=2^-4=0.0625 不显著；"
            "2–4 个非整翻转可能达不到效应门槛。本验证集只能检出大效应（≥5 单元方向一致"
            "净翻转）；对较小/混合效应功效不足。未达显著表述为「未检出」，不写「无效应」。"),
        "rounds_table": [{
            "round_id": r.get("round_id"),
            "mechanism_classes": r.get("mechanism_classes"),
            "shadow_passed": r.get("shadow_passed"),
            "p": ((r.get("selection") or {}).get("gate") or {}).get("p_one_sided"),
            "net_flip": ((r.get("selection") or {}).get("gate") or {}).get("net_flip"),
            "rate_parent": ((r.get("selection") or {}).get("gate") or {}).get("rate_parent"),
            "rate_child": ((r.get("selection") or {}).get("gate") or {}).get("rate_child"),
            "inherited_pending": (r.get("selection") or {}).get("gate_ok_pending_sentinel"),
            "sentinel_ok": r.get("sentinel_ok_after"),
            "inherited_final": r.get("inherited_final"),
            "regression_voided": r.get("regression_voided"),
            "notes": r.get("notes"),
        } for r in rounds_summary],
        "cm_distribution": {
            "validation_failed_units": len(cm),
            "C": len(c_val), "M": sum(1 for c in cm.values() if c == "M"),
            "classification": str(classified_path),
            "rule": S.E2_SIGNATURE_RULE,
        },
        "validation_baseline": {
            "rate": base["rate"], "n_units": base["n_units"],
            "note": S.VALIDATION_BASELINE_NOTE,
        },
        "final_validation": {
            "rate": final["rate"], "n_units": final["n_units"],
            "trials_per_unit": final["trials_per_unit"],
            "trial_matrix": trial_matrix(final),
        },
        "report_only_disclosure": report_only or {"note": "not run"},
        "limitations": [
            S.VALIDATION_BASELINE_NOTE,
            S.SENTINEL_NOTE,
            S.ISAAC_SCOPE_RULE,
            "同种子双试确定性已由 AC-05 实测逐动作一致；配对父代结果缓存自其同源评测。",
            "MuJoCo 哨兵 S2B1 文档记 1.00 系笔误，以批次 JSON 17/20=0.85 与本战役阶段 1 "
            "本地复测为准（台账 D-01）。",
            "H_k 变异面仅 LIBERO 控制 harness 五类模块 + params.json；VLA 权重/场景/判据/"
            "评测器/统计门不可变；MODEL_SIDE 失败不修不救（宪法）。",
            "8 轮上限与净翻转>=2 门槛是冻结的实际严格度；判词确定后不重跑/不换种子/不改门。",
        ],
        "report_sections": list(S.REPORT_SECTIONS),
    }
    return doc


def render_report(verdict_doc: dict) -> str:
    """四段式报告（解答/实验/实验如何支撑回答/边界）。"""
    v = verdict_doc["verdict"]
    e1 = verdict_doc["endpoints"]["E1"]
    e2 = verdict_doc["endpoints"]["E2"]
    e3 = verdict_doc["endpoints"]["E3"]
    rows = "\n".join(
        f"| {r['round_id']} | {','.join(r['mechanism_classes'] or [])} | "
        f"{r['shadow_passed']} | {r['p']} | {r['net_flip']} | "
        f"{r['rate_parent']}→{r['rate_child']} | {r['inherited_final']} |"
        for r in verdict_doc.get("rounds_table", []))
    cm = verdict_doc["cm_distribution"]
    text = f"""# RSI-S2-D1 报告：冻结 VLA、进化 LIBERO 外围控制代码 H_k

## 解答

**判词：`{v}`**（{verdict_doc['rationale']}）。

- E1（主端点，验证集 20 单元 × 2 试合并）：H_0 成功率 {e1['rate_parent']} →
  H_k {e1['rate_child']}（差 {e1['rate_diff']}）；单元级符号置换精确单侧
  p={e1['p_one_sided']}（alpha=0.05），净翻转={e1['net_flip']}（门槛 ≥2）；
  改进单元 {len(e1['improved_units'])} 个、退步单元 {len(e1['worsened_units'])} 个。
- E2（机制签名）：验证集失败单元盲分类 C={cm['C']} / M={cm['M']}；C 净翻转
  {e2['net_flip_c']} vs M 净翻转 {e2['net_flip_m']}；签名成立={e2['signature_holds']}。
- E3（非回归）：哨兵非回归={e3['pass']}；误继承={e3['misinherit_count']}。
- {verdict_doc['power_statement']}

## 实验

- 模型/链：冻结 {S.LIBERO_MODEL_ID}；LIBERO-Spatial 变体（20 dev / 20 validation /
  20 report-only；validation 复用 S2B1 公开 seed 20261209）；每单元每臂双试；
  成功 = 四层物理状态验收（env_success ∧ 位移≥0.05 ∧ 到目标≤0.05 ∧ 穿透≤0.005 ∧
  步数≥20）。H_0 = 裸 VLA 闭环（透传 harness）。
- 变异面（EvolutionSpec）：仅 `harness/` 五类模块（staged_routing / guards / recovery /
  pose_feedback / sparse_memory）+ params.json + 可选 extra/*.py；VLA 权重、场景、判据、
  评测器与统计门不可变。proposer 每轮 fresh headless 会话（看不到 validation/report-only），
  经越界校验 → shadow gate（dev 历史失败回放冒烟）→ 验证集配对评测 → 统计门 → inherit；
  inherit 后哨兵复测；连续 3 轮无继承提前收。
- 逐轮表（最多 8 轮）：
| 轮 | 机制类别 | shadow | p | 净翻转 | 父→子率 | 最终继承 |
|---|---|---|---|---|---|---|
{rows or "| — | — | — | — | — | — | — |"}
- 成本（E4）：{json.dumps(verdict_doc['endpoints']['E4'], ensure_ascii=False)}
- 归因追溯（E5）：继承轮 {verdict_doc['endpoints']['E5']['inherited_rounds']} 个，
  完整率 {verdict_doc['endpoints']['E5']['rate']}。

## 实验如何支撑回答

- 配对门与统计门在阶段 0 已用合成正负控验证（无效应不继承、大效应必继承）；
  同种子双试逐动作一致（AC-05）。
- 机制签名判定只用阶段 1 冻结的 C/M 盲分类（双通道独立、不含进化结果）；validation
  分类未进入 proposer 输入。
- 非回归：ManiSkill/MuJoCo 冻结闭环节点在阶段 1 本地基线后，每轮 inherit 后与终测复测；
  IsaacLab 冻结链路同基线复测（非回归/迁移读数，不进 E1/E2）。
- report-only 仅在阶段 3 一次性披露（不回流）：见判件 report_only_disclosure。

## 边界

{chr(10).join('- ' + x for x in verdict_doc.get('limitations', []))}
"""
    return text
