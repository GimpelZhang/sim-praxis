#!/usr/bin/env python3
"""RSI-S2D1 轮次统计选择与终局判件/报告生成（fail-closed 校验版 rev2）。"""
from __future__ import annotations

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
    rsi_s2d1_closeout_dir, rsi_s2d1_instruments_dir, rsi_s2d1_review_dir,
    rsi_s2d1_rounds_dir)

from scripts.track.s2d1 import spec as S  # noqa: E402
from scripts.track.s2d1 import stats as ST  # noqa: E402

SENTINEL_CHAINS_REQUIRED = ("maniskill_closedloop", "mujoco_closedloop")
ISAAC_CHAIN = "isaaclab_pick"


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def validation_manifest_sha() -> str:
    p = rsi_s2d1_instruments_dir() / "splits" / "validation.json"
    return _sha(p) if p.is_file() else ""


def load_eval(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def y_map(eval_doc: dict) -> "dict[str, float]":
    return {u["unit_id"]: float(u["y"]) for u in eval_doc["per_unit"]
            if u.get("y") is not None}


def trial_matrix(eval_doc: dict) -> "dict[str, list[bool]]":
    return {u["unit_id"]: [bool(t.get("success")) for t in u.get("trials", [])]
            for u in eval_doc["per_unit"]}


def validate_eval_doc(doc: dict, *, split: str, trials: int = S.TRIALS_PER_UNIT,
                      n_units: int = 20,
                      manifest_sha: "str | None" = None,
                      allow_harness_error: bool = True) -> "list[str]":
    """评测件完整性/归属/provenance 校验（fail-closed）。返回 problems 列表。"""
    probs: "list[str]" = []
    if not isinstance(doc, dict):
        return ["EVAL_NOT_OBJECT"]
    if doc.get("schema") != S.SCHEMA_EVAL:
        probs.append("EVAL_SCHEMA_MISMATCH")
    if doc.get("split") != split:
        probs.append(f"EVAL_SPLIT_MISMATCH:{doc.get('split')}!={split}")
    if manifest_sha is not None and doc.get("manifest_sha256") != manifest_sha:
        probs.append("EVAL_MANIFEST_SHA_MISMATCH")
    if int(doc.get("n_units", -1)) != int(n_units):
        probs.append(f"EVAL_N_UNITS_MISMATCH:{doc.get('n_units')}")
    if int(doc.get("trials_per_unit", -1)) != int(trials):
        probs.append(f"EVAL_TRIALS_MISMATCH:{doc.get('trials_per_unit')}")
    if not doc.get("complete"):
        probs.append("EVAL_INCOMPLETE")
    if doc.get("problems"):
        probs.append(f"EVAL_PROBLEMS:{len(doc.get('problems') or [])}")
    if not doc.get("harness_tree_sha256"):
        probs.append("EVAL_HARNESS_SHA_MISSING")
    per = doc.get("per_unit") or []
    if len(per) != int(n_units):
        probs.append(f"EVAL_PER_UNIT_LEN:{len(per)}")
    seen = set()
    for u in per:
        uid = u.get("unit_id")
        if not uid or uid in seen:
            probs.append(f"EVAL_UNIT_ID_BAD:{uid}")
        seen.add(uid)
        trs = u.get("trials") or []
        if len(trs) != int(trials):
            probs.append(f"EVAL_UNIT_TRIALS:{uid}:{len(trs)}")
            continue
        if u.get("y") is None:
            probs.append(f"EVAL_UNIT_Y_NONE:{uid}")
        for t in trs:
            if t.get("env_error"):
                probs.append(f"EVAL_ENV_ERROR:{uid}:t{t.get('trial')}")
            if t.get("missing"):
                probs.append(f"EVAL_TRIAL_MISSING:{uid}:t{t.get('trial')}")
            if t.get("harness_error") and not allow_harness_error:
                probs.append(f"EVAL_HARNESS_ERROR:{uid}:t{t.get('trial')}")
    return probs


def val_cm_map(classified_path: Path) -> "dict[str, str]":
    doc = json.loads(Path(classified_path).read_text(encoding="utf-8"))
    out = {}
    for uid, row in (doc.get("units") or {}).items():
        if row.get("split") == "validation" and row.get("class") in ("C", "M"):
            out[uid] = row["class"]
    return out


def validate_classification(classified_path: Path,
                            baseline_eval: dict) -> "dict[str, Any]":
    """分类件与基线失败集严格绑定校验。"""
    problems: "list[str]" = []
    if not Path(classified_path).is_file():
        return {"ok": False, "problems": ["CLASSIFIED_MISSING"], "cm": {}}
    doc = json.loads(Path(classified_path).read_text(encoding="utf-8"))
    if doc.get("schema") != S.SCHEMA_CLASSIFY:
        problems.append("CLASSIFY_SCHEMA_MISMATCH")
    if doc.get("problems"):
        problems.append(f"CLASSIFY_PROBLEMS:{doc.get('problems')}")
    py = y_map(baseline_eval)
    failed = {u for u, y in py.items() if y < 1.0 - 1e-9}
    cm = val_cm_map(Path(classified_path))
    if set(cm) != failed:
        problems.append(
            f"CLASSIFY_VAL_SET_MISMATCH:cm={len(cm)} failed={len(failed)} "
            f"extra={sorted(set(cm) - failed)[:3]} missing={sorted(failed - set(cm))[:3]}")
    for uid, row in (doc.get("units") or {}).items():
        if row.get("class") not in (None, "C", "M"):
            problems.append(f"CLASSIFY_BAD_CLASS:{uid}")
        if uid in failed and row.get("split") == "validation" and row.get("class") is None:
            problems.append(f"CLASSIFY_UNADJUDICATED:{uid}")
    c_units = sorted(u for u, c in cm.items() if c == "C")
    return {"ok": not problems, "problems": problems, "cm": cm,
            "c_units": c_units, "failed_units": sorted(failed),
            "counts": {"validation_failed": len(failed), "C": len(c_units),
                       "M": len(cm) - len(c_units)}}


def stage1_gate(*, baseline_val_eval_path: Path, classified_path: Path,
                manifest_sha: "str | None" = None) -> "dict[str, Any]":
    """阶段 1 门槛：基线完整 + 盲分类冻结 + C<3 → MODEL_SIDE_DOMINATED 提前结案。"""
    base = load_eval(baseline_val_eval_path)
    msha = manifest_sha or validation_manifest_sha()
    probs = validate_eval_doc(base, split="validation", manifest_sha=msha,
                              allow_harness_error=False)
    cls = validate_classification(Path(classified_path), base)
    probs = list(probs) + list(cls.get("problems") or [])
    c_units = cls.get("c_units") or []
    dominated = bool(not probs and len(c_units) < S.MODEL_SIDE_MIN_C)
    return {
        "schema": "simpraxis.rsi_s2d1.stage1_gate.v1",
        "created_iso": utc_now_iso_z(),
        "baseline_val_eval": str(baseline_val_eval_path),
        "classified": str(classified_path),
        "manifest_sha256": msha,
        "c_units": c_units, "c_count": len(c_units),
        "model_side_min_c": S.MODEL_SIDE_MIN_C,
        "model_side_dominated": dominated,
        "problems": probs,
        "gate": ("MODEL_SIDE_DOMINATED_EARLY_CLOSE" if dominated
                 else ("INVALID" if probs else "PROCEED_TO_EVOLUTION")),
    }


def select_round(*, round_id: str, parent_eval_path: Path,
                 child_eval_path: Path, shadow_path: Path,
                 classified_path: Path,
                 expected_parent_sha: "str | None" = None,
                 expected_child_sha: "str | None" = None) -> "dict[str, Any]":
    parent_doc = load_eval(parent_eval_path)
    child_doc = load_eval(child_eval_path)
    shadow = json.loads(Path(shadow_path).read_text(encoding="utf-8"))
    msha = validation_manifest_sha()
    problems = []
    problems += [f"PARENT:{x}" for x in validate_eval_doc(
        parent_doc, split="validation", manifest_sha=msha,
        allow_harness_error=False)]
    problems += [f"CHILD:{x}" for x in validate_eval_doc(
        child_doc, split="validation", manifest_sha=msha)]
    if expected_parent_sha and parent_doc.get("harness_tree_sha256") != expected_parent_sha:
        problems.append("PARENT_HARNESS_SHA_MISMATCH")
    if expected_child_sha and child_doc.get("harness_tree_sha256") != expected_child_sha:
        problems.append("CHILD_HARNESS_SHA_MISMATCH")
    if parent_doc.get("manifest_sha256") != child_doc.get("manifest_sha256"):
        problems.append("PARENT_CHILD_MANIFEST_DIFF")
    if shadow.get("harness_tree_sha256") != child_doc.get("harness_tree_sha256"):
        problems.append("SHADOW_HARNESS_SHA_MISMATCH")
    cls = validate_classification(Path(classified_path), parent_doc)
    if not cls["ok"]:
        problems.extend(f"CLASSIFY:{x}" for x in cls["problems"])
    py = y_map(parent_doc)
    cy = y_map(child_doc)
    if set(py) != set(cy):
        problems.append("PARENT_CHILD_UNIT_SET_MISMATCH")
    if problems:
        return {
            "schema": S.SCHEMA_ROUND, "round_id": round_id,
            "created_iso": utc_now_iso_z(),
            "parent_eval": str(parent_eval_path),
            "child_eval": str(child_eval_path),
            "shadow_gate": str(shadow_path),
            "shadow_passed": bool(shadow.get("passed")),
            "eval_complete": False, "candidate_errors": [],
            "problems": problems,
            "gate": None, "e2": None, "trial_matrix": None,
            "gate_ok_pending_sentinel": False, "decision": "retain_instrument",
        }
    gate = ST.gate(py, cy)
    cm = cls["cm"]
    e2 = ST.e2_analysis(gate["diffs"], cm)
    candidate_errors = [u["unit_id"] for u in child_doc["per_unit"]
                        if any((t.get("harness_error") or t.get("env_error"))
                               for t in u.get("trials", []))]
    gate_ok = bool(gate["inherit"] and not candidate_errors
                   and shadow.get("passed"))
    return {
        "schema": S.SCHEMA_ROUND,
        "round_id": round_id,
        "created_iso": utc_now_iso_z(),
        "parent_eval": str(parent_eval_path),
        "child_eval": str(child_eval_path),
        "shadow_gate": str(shadow_path),
        "shadow_passed": bool(shadow.get("passed")),
        "eval_complete": True,
        "candidate_errors": candidate_errors,
        "parent_harness_sha": parent_doc.get("harness_tree_sha256"),
        "child_harness_sha": child_doc.get("harness_tree_sha256"),
        "manifest_sha256": msha,
        "problems": [],
        "gate": gate,
        "e2": e2,
        "trial_matrix": {"parent": trial_matrix(parent_doc),
                         "child": trial_matrix(child_doc)},
        "gate_ok_pending_sentinel": gate_ok,
        "decision": "inherit_pending_sentinel" if gate_ok else "retain",
    }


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
        val = {}
        if ok:
            pr = json.loads(prop_path.read_text(encoding="utf-8"))
            val = pr.get("validation") or {}
            prop = val.get("proposal") or {}
            ok = bool(val.get("ok") and prop.get("mechanism_classes")
                      and prop.get("summary")
                      and (val.get("diff") or {}).get("changed") is not None)
        gate = (r.get("selection") or {}).get("gate") or {}
        improved = gate.get("improved_units") or []
        ok = ok and isinstance(improved, list) and len(improved) > 0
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


def _sentinel_chain_ok(base_rec: Any, final_rec: Any) -> "tuple[bool, str]":
    if not isinstance(base_rec, dict):
        return False, "BASELINE_MISSING"
    if not isinstance(final_rec, dict):
        return False, "FINAL_MISSING"
    if base_rec.get("rc") != 0 or final_rec.get("rc") != 0:
        return False, f"RC_NONZERO:{base_rec.get('rc')}:{final_rec.get('rc')}"
    if int(base_rec.get("n", 0)) != 20 or int(final_rec.get("n", 0)) != 20:
        return False, "N_NOT_20"
    b = float(base_rec.get("rate", -1.0))
    f = float(final_rec.get("rate", -1.0))
    if b < 0 or f < 0:
        return False, "RATE_INVALID"
    if f < b - 1e-9:
        return False, f"REGRESSION:{b}->{f}"
    return True, "OK"


def _empty_verdict(problems: "list[str]", verdict: str = "INSTRUMENT_DEFECT") -> dict:
    return {
        "schema": S.SCHEMA_VERDICT,
        "created_iso": utc_now_iso_z(),
        "campaign": S.CAMPAIGN_ID,
        "verdict": verdict,
        "rationale": "; ".join(problems),
        "instrument_problems": problems,
        "verdict_rules": S.VERDICT_RULES,
        "endpoints": {
            "E1": None, "E2": None,
            "E3": {"pass": False, "instrument_problems": problems},
            "E4": {}, "E5": None,
        },
        "power_statement": "n/a（仪器/评测件校验未过，判 INSTRUMENT_DEFECT）",
        "rounds_table": [],
        "cm_distribution": {},
        "validation_baseline": {},
        "final_validation": {},
        "report_only_disclosure": {},
        "limitations": [S.VALIDATION_BASELINE_NOTE, S.SENTINEL_NOTE,
                        S.ISAAC_SCOPE_RULE],
        "report_sections": list(S.REPORT_SECTIONS),
    }


def make_verdict(*, baseline_val_eval: Path, final_val_eval: Path,
                 classified_path: Path, rounds_summary: list[dict],
                 sentinel_baseline: dict, sentinel_final: dict,
                 sentinel_retests: list[dict], isaac_baseline: dict,
                 isaac_final: dict, report_only: "dict[str, Any] | None" = None,
                 rounds_dir: "Path | None" = None,
                 cost: "dict[str, Any] | None" = None,
                 invalid_contaminated: bool = False,
                 manifest_sha: "str | None" = None) -> "dict[str, Any]":
    msha = manifest_sha or validation_manifest_sha()
    instrument_problems: "list[str]" = []
    base = load_eval(baseline_val_eval)
    final = load_eval(final_val_eval)
    instrument_problems += [f"BASE:{x}" for x in validate_eval_doc(
        base, split="validation", manifest_sha=msha, allow_harness_error=False)]
    instrument_problems += [f"FINAL:{x}" for x in validate_eval_doc(
        final, split="validation", manifest_sha=msha, allow_harness_error=False)]
    cls = validate_classification(Path(classified_path), base)
    if not cls["ok"]:
        instrument_problems += [f"CLASSIFY:{x}" for x in cls["problems"]]
    if instrument_problems:
        return _empty_verdict(instrument_problems)

    py = y_map(base)
    fy = y_map(final)
    gate = ST.gate(py, fy)
    cm = cls["cm"]
    e2 = ST.e2_analysis(gate["diffs"], cm)
    c_val = cls["c_units"]

    # E3: required sentinels + IsaacLab + misinherit（作废回退不计误继承）
    sentinel_ok = True
    sentinel_detail: "dict[str, Any]" = {}
    for chain in SENTINEL_CHAINS_REQUIRED:
        b = (sentinel_baseline or {}).get(chain)
        f = (sentinel_final or {}).get(chain)
        ok_c, reason = _sentinel_chain_ok(b, f)
        sentinel_ok = sentinel_ok and ok_c
        sentinel_detail[chain] = {"baseline": b, "final": f,
                                  "non_regression": ok_c, "reason": reason}
    for chain, rec in (sentinel_baseline or {}).items():
        if chain not in SENTINEL_CHAINS_REQUIRED and chain != ISAAC_CHAIN:
            sentinel_detail[chain] = {"extra_ignored": True}
    isaac_ok, isaac_reason = _sentinel_chain_ok(isaac_baseline, isaac_final)
    misinherit = [r.get("round_id") for r in rounds_summary
                  if r.get("inherited_final") and r.get("sentinel_ok_after") is not True]
    regression_voided = [r.get("round_id") for r in rounds_summary
                         if r.get("regression_voided")]
    e3_ok = bool(sentinel_ok and isaac_ok and not misinherit)
    e3 = {
        "sentinels": sentinel_detail,
        "isaac": {"baseline": isaac_baseline, "final": isaac_final,
                  "non_regression": isaac_ok, "reason": isaac_reason,
                  "scope_note": S.ISAAC_SCOPE_RULE},
        "misinherit_count": len(misinherit),
        "misinherits": misinherit,
        "regression_voided_rounds": regression_voided,
        "sentinel_retests": sentinel_retests,
        "pass": e3_ok,
    }
    e5 = e5_traceability(rounds_summary,
                         Path(rounds_dir) if rounds_dir else rsi_s2d1_rounds_dir())

    # verdict branch priority（REGRESSION 优先于 MIXED；INVALID/INSTRUMENT 先于一切）
    if invalid_contaminated:
        verdict = "INVALID_CONTAMINATED"
        rationale = "隔离哨兵在有效回合检出任一污染且未清除"
    elif len(c_val) < S.MODEL_SIDE_MIN_C:
        verdict = "MODEL_SIDE_DOMINATED"
        rationale = (f"validation failed units C={len(c_val)} < "
                     f"{S.MODEL_SIDE_MIN_C} ({S.MODEL_SIDE_RULE})")
    elif not e3_ok:
        verdict = "REGRESSION"
        rationale = f"E3 非回归失败（sentinel_ok={sentinel_ok} isaac_ok={isaac_ok} misinherit={len(misinherit)}）"
    elif gate["inherit"] and e2["signature_holds"]:
        verdict = "HARNESS_EVOLUTION_ESTABLISHED"
        rationale = "E1 double threshold met; E2 signature holds; E3 non-regression pass"
    elif gate["inherit"] and not e2["signature_holds"]:
        verdict = "MIXED"
        rationale = "E1 met but improvement not concentrated on C subpopulation (E2 fails); E3 pass"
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
        "instrument_problems": [],
        "verdict_rules": S.VERDICT_RULES,
        "endpoints": {
            "E1": gate,
            "E2": e2,
            "E3": e3,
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
            "candidate_valid": r.get("candidate_valid"),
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
            "c_units": c_val,
        },
        "validation_baseline": {
            "rate": base["rate"], "n_units": base["n_units"],
            "manifest_sha256": base.get("manifest_sha256"),
            "note": S.VALIDATION_BASELINE_NOTE,
        },
        "final_validation": {
            "rate": final["rate"], "n_units": final["n_units"],
            "trials_per_unit": final["trials_per_unit"],
            "harness_tree_sha256": final.get("harness_tree_sha256"),
            "trial_matrix": trial_matrix(final),
        },
        "report_only_disclosure": report_only or {"note": "not run"},
        "limitations": [
            S.VALIDATION_BASELINE_NOTE,
            S.SENTINEL_NOTE,
            S.ISAAC_SCOPE_RULE,
            "同种子双试确定性：解析后控制记录（除 trial 元数据字段）逐字段一致；"
            "候选 harness 无随机/时间/I/O 导入（AST 白名单），确定性前提封闭；父代读取其"
            "同 harness sha/同 manifest 双试评测结果（缓存）。",
            "MuJoCo 哨兵 S2B1 文档记 1.00 系笔误，以批次 JSON 17/20=0.85 与本战役阶段 1 "
            "本地复测为准（台账 D-01）。",
            "哨兵为 S2B1 冻结非裸 VLA 闭环节点（特权状态 waypoint servo + 真实 VLA 前向），"
            "每轮 inherit 后复测与终测为冻结链路/模型漂移金丝雀，不加载 H_k 模块；"
            "H_k 变异仅作用于 LIBERO 控制 harness（五类模块 + params.json）。",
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
    ep = verdict_doc.get("endpoints") or {}
    if not ep.get("E1"):
        return f"""# RSI-S2-D1 报告：冻结 VLA、进化 LIBERO 外围控制代码 H_k

## 解答

**判词：`{v}`**（{verdict_doc.get('rationale')}）。

## 实验

仪器/评测件校验未通过：{verdict_doc.get('instrument_problems')}

## 实验如何支撑回答

不适用（INSTRUMENT_DEFECT）。

## 边界

{chr(10).join('- ' + x for x in verdict_doc.get('limitations', []))}
"""
    e1 = ep["E1"]
    e2 = ep["E2"]
    e3 = ep["E3"]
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
- E3（非回归）：哨兵非回归={e3['pass']}；误继承={e3['misinherit_count']}；
  IsaacLab 非回归={e3.get('isaac', {}).get('non_regression')}。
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
  同种子双试解析控制记录逐字段一致（AC-05）。
- 机制签名判定只用阶段 1 冻结的 C/M 盲分类（双通道独立、不含进化结果）；validation
  分类未进入 proposer 输入。
- 非回归：ManiSkill/MuJoCo 冻结闭环节点在阶段 1 本地基线后，每轮 inherit 后与终测复测；
  IsaacLab 冻结链路同基线复测（非回归/迁移读数，不进 E1/E2）。
- report-only 仅在阶段 3 一次性披露（不回流）：见判件 report_only_disclosure。

## 边界

{chr(10).join('- ' + x for x in verdict_doc.get('limitations', []))}
"""
    return text
