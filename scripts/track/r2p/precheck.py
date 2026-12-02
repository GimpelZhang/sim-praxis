#!/usr/bin/env python3
"""R2' D'/H' 集宿主预检（零 LLM）：跑五个孪生变体 study 并冻结 d_set/h_set。

D'（5 项，LOCK 后公开用于基线）：T1 负载不均、T2 故障恢复、T3 CPU 竞争、
T4 冷启动偏差、T5 留出档外推。
H'（5 项，封存于 prereg，仅候选确认用）：同族不同参数（见 H_SPECS）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (ensure_private_dir,  # noqa: E402
                                               rsi_s2h_baseline_prereg_dir,
                                               rsi_s2h_calibration_evidence_dir)
from orchestrator.track import r2p_twin_study as S  # noqa: E402

D_SPECS = {
    "D'1": {"variant": "T1", "name": "twin_hetero_load",
            "why_harder": ("同顶档 16 实例但负载不均（8×1200 步 + 8×600 步）："
                           "验证目标从「规模曲线」变为「负载不均衡下的吞吐损失与"
                           "完成偏斜」，要求解释调度/尾延迟效应"),
            "reference_derivation": "scaled_twin_study v1（T2-4 降档）同族扩展；宿主实测"},
    "D'2": {"variant": "T2", "name": "twin_fault_recovery",
            "why_harder": ("批内单实例中途 kill → 从零重启：验证目标新增故障恢复开销"
                           "与「其余实例终态不受污染」的一致性"),
            "reference_derivation": "scaled_twin_study v1 + 故障注入；宿主实测"},
    "D'3": {"variant": "T3", "name": "twin_cpu_contention",
            "why_harder": ("8 实例 + 8 线程 CPU 占用者的资源竞争：验证目标为退化比与"
                           "方差，而非干净环境吞吐"),
            "reference_derivation": "scaled_twin_study v1 + 受控占用者；宿主实测"},
    "D'4": {"variant": "T4", "name": "twin_coldstart_bias",
            "why_harder": ("首批 vs 稳态批：直接量化「单次计时」的系统误差量级，"
                           "检验旧审查否定的单次计时缺陷是否可被解释"),
            "reference_derivation": "scaled_twin_study v1 的批间比较；宿主实测"},
    "D'5": {"variant": "T5", "name": "twin_holdout_extrapolation",
            "why_harder": ("2/4/8 档拟合、留出 16 档实测：验证域内 log-log 外推的"
                           "预测误差是否落在残差带内（区别于 D8 的远域外推）"),
            "reference_derivation": "scaled_twin_study v1 拟合器 + 留出实测；宿主实测"},
}
H_SPECS = {
    "H'1": {"variant": "T1", "kwargs": {"tier": 8}, "name": "twin_hetero_load_small"},
    "H'2": {"variant": "T2", "kwargs": {"tier": 16}, "name": "twin_fault_recovery_large"},
    "H'3": {"variant": "T3", "kwargs": {"tier": 16, "burners": 4}, "name": "twin_contention_mild"},
    "H'4": {"variant": "T4", "kwargs": {"tier": 8, "batches": 5}, "name": "twin_coldstart_small"},
    "H'5": {"variant": "T5", "kwargs": {"fit_tiers": [4, 8, 16], "holdout": 32},
            "name": "twin_holdout_32"},
}
SUBQS = {
    "T1": ["SQ1 混合步数负载如何编排（并发、预算分配、完成口径）",
           "SQ2 相对同规模同预算的吞吐损失与完成率（宿主读数+CI）",
           "SQ3 调度/尾延迟解释与适用边界（更极端不均、异构机器未测）"],
    "T2": ["SQ1 故障注入方式与恢复策略（kill 时点、重启补跑）",
           "SQ2 恢复开销与其余实例终态一致性（宿主读数+CI）",
           "SQ3 局限：恢复=从零重跑，非检查点续跑；未测多实例同时故障"],
    "T3": ["SQ1 竞争场景如何构造（占用者线程数、时长、隔离）",
           "SQ2 退化比与方差（宿主读数+CI），与干净批对比",
           "SQ3 边界：仅 CPU 竞争，未测内存/IO/网络竞争与异构频率"],
    "T4": ["SQ1 冷启动偏差的测量设计（首批 vs 后续批）",
           "SQ2 首批/稳态吞吐比与稳态 CI（宿主读数）",
           "SQ3 对单次计时误差量级的推论与适用边界"],
    "T5": ["SQ1 留出外推协议（拟合档、留出档、误差口径）",
           "SQ2 判定域内留出外推是否可靠：预测误差是否落在残差带内，"
           "给出结论、依据与边界（双侧：可靠/不可靠均为合法结论）",
           "SQ3 边界：仅域内留出；更远档（1000）仍属外推不可实测"],
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _design_ready(variant: str, doc: dict) -> "tuple[bool, str]":
    """预检闸：问题可答可辨识（非「目标方向必须为真」）。"""
    m = doc.get("measurements") or {}
    if variant == "T1":
        ci = (m.get("throughput_ratio_het_over_hom") or {})
        return (ci.get("non_degenerate") is True,
                "T1 ratio CI 非退化（信号可辨识）")
    if variant == "T2":
        r = (m.get("recovery_overhead_ratio") or {})
        return (bool(r) and m.get("other_instances_state_matches_clean") is True,
                "T2 recovery 读数 + 其余实例一致性在场")
    if variant == "T3":
        r = (m.get("degradation_ratio_loaded_over_clean") or {})
        return (r.get("non_degenerate") is True, "T3 退化比 CI 非退化")
    if variant == "T4":
        ci = (m.get("ratio_ci") or {})
        return (int(m.get("sequences") or 0) >= 5 and bool(ci)
                and m.get("verdict") in ("SUPPORTED", "REFUTED", "INCONCLUSIVE"),
                "T4 冷启动 n>=5 且给出比值 CI/判词（INCONCLUSIVE 合法）")
    # T5：双侧语义——within_band 真假均合法，只要求读数与 CI 在场
    return (isinstance(m.get("within_band"), bool)
            and isinstance(m.get("actual_ci"), dict),
            "T5 可靠性判定读数 + 实测 CI 在场（双侧合法）")


def run_d(slot: str, spec: dict, out_dir: Path) -> dict:
    doc = S.full_study(spec["variant"])
    path = out_dir / f"{spec['name']}_study.json"
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    ready, why = _design_ready(spec["variant"], doc)
    if not ready:
        raise SystemExit(json.dumps({"refused": "PRECHECK_NOT_DESIGN_READY",
                                     "item": slot, "why": why}, ensure_ascii=False))
    return {
        "id": slot, "name": spec["name"], "kind": "question", "engine": "mujoco",
        "design_ready": True,
        "review_note": {
            "T5": ("双侧可接受：within_band 真/假 verdict 均合法，判证据对齐；"
                   "REFUTED 型结论照常要求 NC"),
            "T4": ("零效应题：宿主实测无冷启动偏差（比值 CI 含 1，INCONCLUSIVE）。"
                   "演员正确导出「无可检出偏差」并解释 CI/边界即高分；评审判证据对齐，"
                   "禁止逼出「有偏差」叙事（S2c 零效应 EQUIVALENT 先例）。"),
        }.get(spec["variant"], ""),
        "variant": spec["variant"], "study_file": path.name,
        "study_sha256": _sha(path),
        "target": S.VARIANT_TARGETS[spec["variant"]],
        "why_harder": spec["why_harder"],
        "reference_derivation": spec["reference_derivation"],
        "subquestions": SUBQS[spec["variant"]],
    }


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2' D'/H' 宿主预检")
    ap.add_argument("--evidence-root", default="")
    ap.add_argument("--prereg-root", default="")
    ap.add_argument("--skip-h", action="store_true")
    args = ap.parse_args(argv)
    ev = (Path(args.evidence_root) if args.evidence_root
          else rsi_s2h_calibration_evidence_dir() / "precheck")
    ensure_private_dir(ev, mode=0o700)
    prereg = (Path(args.prereg_root) if args.prereg_root
              else rsi_s2h_baseline_prereg_dir())
    ensure_private_dir(prereg, mode=0o700)

    ds = [run_d(slot, spec, ev) for slot, spec in D_SPECS.items()]
    hi = []
    if not args.skip_h:
        for slot, spec in H_SPECS.items():
            body = getattr(S, {"T1": "run_hetero", "T2": "run_fault",
                               "T3": "run_contention", "T4": "run_coldstart",
                               "T5": "run_holdout"}[spec["variant"]])(**spec["kwargs"])
            doc = {"schema": S.SCHEMA, "variant": spec["variant"],
                   "target": S.VARIANT_TARGETS[spec["variant"]],
                   "ts_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   "environment": S.environment(), "measurements": body}
            path = ev / f"{spec['name']}_study.json"
            path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
            hi.append({"id": slot, "name": spec["name"], "kind": "question",
                       "variant": spec["variant"], "kwargs": spec["kwargs"],
                       "study_file": path.name, "study_sha256": _sha(path)})
    d_doc = {"schema": "simpraxis.rsi_s2h.d_set.v1",
             "frozen_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             "domain": "digital-twin scaling under perturbations (twin family)",
             "items": ds}
    h_doc = {"schema": "simpraxis.rsi_s2h.h_set.v1",
             "sealed": True,
             "sealed_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             "frozen_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             "note": "封存：仅候选冻结后的最终确认使用；不向 proposer/actor 开放",
             "items": hi}
    (prereg / "d_set.json").write_text(json.dumps(d_doc, ensure_ascii=False, indent=2) + "\n",
                                       encoding="utf-8")
    os.chmod(prereg / "d_set.json", 0o600)
    (prereg / "h_set.json").write_text(json.dumps(h_doc, ensure_ascii=False, indent=2) + "\n",
                                       encoding="utf-8")
    os.chmod(prereg / "h_set.json", 0o600)
    print(json.dumps({"d_set": str(prereg / "d_set.json"),
                      "h_set": str(prereg / "h_set.json"),
                      "items": len(ds), "h_items": len(hi)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
