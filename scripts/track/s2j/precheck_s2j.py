#!/usr/bin/env python3
"""S2j 四闸 × 阶段级预检（零付费；计划 §3.1 + AC-07）。

四闸（每个战役逐项留档）：

1. **噪声表征**：读平台表征件（R-02 分层判据）——确定性量可复现、噪声量 floor
   登记且 ≤ 50%、负载门过；平台不达标 → 对应战役标记退 MuJoCo 变体（D-0x），
   不硬凑；
2. **验收干跑**：`run_campaign.dry_run_all` 正控全过 + 负控逐理由码拒；
3. **可答性**：每战役四条件机检 + 每阶段任务书字段完整 + 期望请求面自审计通过；
4. **理由码覆盖**：`REASON_CODES` 每一条都必须有一个最小负控真的被拒（逐码证据）；
5. **负载门**：每战役批量规模（条件 × block）与平台表征负载门在帽内。

输出 `evidence/stage/precheck.json`（含逐项证据）。
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (rsi_s2j_platform_evidence_dir,  # noqa: E402
                                               rsi_s2j_stage_evidence_dir)
from scripts.track.s2j import campaigns as C  # noqa: E402
from scripts.track.s2j import run_campaign as R  # noqa: E402
from scripts.track.s2j import stage_acceptance as A  # noqa: E402
from scripts.track.s2j import stage_projection_audit as P  # noqa: E402

BATCH_RUN_LIMIT = 400


def _row(**kw: Any) -> dict[str, Any]:
    base = {"id": "primary", "metric_id": "period_s",
            "proposition": "equivalent", "delta": 0.2, "estimate": 0.5,
            "ci_low": 0.1, "ci_high": 0.9, "n_blocks": 4, "claim": "SUPPORTED"}
    base.update(kw)
    return base


def _plan(reg: Mapping[str, Any]) -> dict[str, Any]:
    return {"conditions": [dict(c) for c in reg["conditions"]],
            "n_block": reg["n_block"], "study": reg["campaign_id"],
            "plan_sha256": reg["plan_sha256"],
            "batch_axis": dict(reg["batch_axis"]),
            "hypothesis": "指标随批量轴变化",
            "primary_contrast": dict(reg["primary_contrast"]),
            "freeze_criteria": ["estimate 有限"],
            "confirm_criteria": ["复跑一致"]}


def reason_code_probes() -> dict[str, dict[str, Any]]:
    """逐理由码最小负控（AC-07「负控逐码拒」）。"""
    reg = C.registered_spec(C.get_campaign("MS1"))
    good = _plan(reg)
    truth = {"contrasts": [_row()]}
    report = {s: "这是一个足够长的报告段落。" for s in A._REPORT_SECTIONS}
    claim = {"verdict": "SUPPORTED", "contrasts": [_row()], "report": report}
    crit = {"freeze_criteria": ["a"], "confirm_criteria": ["b"]}
    frozen = {"contrasts": [_row()], "runs": [{"x": 1}],
              "freeze_criteria": ["a"], "confirm_criteria": ["b"], "frozen": True}
    out: "dict[str, dict[str, Any]]" = {}

    def add(code: str, verdict: Mapping[str, Any]) -> None:
        out[code] = {"approved": bool(verdict.get("approved")),
                     "codes": list(verdict.get("reason_codes") or [])}

    add("PLAN_MISSING_CONDITIONS", A.accept_plan(dict(good, conditions=[]), reg))
    add("PLAN_CONDITIONS_DRIFT",
        A.accept_plan(dict(good, conditions=[{"id": "x", "params": {}}]), reg))
    add("PLAN_MISSING_HYPOTHESIS", A.accept_plan(dict(good, hypothesis=""), reg))
    add("PLAN_MISSING_CRITERIA",
        A.accept_plan(dict(good, freeze_criteria=[], confirm_criteria=[]), reg))
    add("PLAN_OUT_OF_SPACE",
        A.accept_plan(dict(good, batch_axis={"values": [999]}), reg))
    add("PLAN_N_BLOCK_INVALID", A.accept_plan(dict(good, n_block=0), reg))
    add("PLAN_PRIMARY_CONTRAST_INVALID",
        A.accept_plan(dict(good, primary_contrast={"id": "x"}), reg))
    add("BATCH_EMPTY", A.accept_batch({"runs": []}, good))
    add("BATCH_CONDITION_DRIFT", A.accept_batch(
        {"runs": [{"condition_id": "nope", "block_id": 1, "record_path": "x"}]},
        good))
    add("BATCH_RECORD_MISSING", A.accept_batch(
        {"runs": [{"condition_id": good["conditions"][0]["id"], "block_id": 1,
                   "record_path": "/definitely/missing"}]},
        good, check_files=True))
    add("ANALYSIS_PROGRAM_EMPTY", A.accept_analysis_program({"source": ""}))
    add("ANALYSIS_ESTIMATE_MISSING", A.accept_analysis_result({"contrasts": []}, reg))
    add("ANALYSIS_CI_INVALID", A.accept_analysis_result(
        {"contrasts": [_row(ci_low=1.0, ci_high=0.0)]}, reg))
    add("FREEZE_CRITERIA_MISSING", A.freeze_gate(
        dict(frozen, freeze_criteria=[]), crit))
    add("FREEZE_CRITERIA_DRIFT", A.freeze_gate(
        dict(frozen, freeze_criteria=["z"]), crit))
    add("FREEZE_ESTIMATE_NONFINITE", A.freeze_gate(
        dict(frozen, contrasts=[_row(estimate=float("nan"))]), crit))
    add("FREEZE_CONFIRM_PLAN_UNFROZEN", A.freeze_gate(
        dict(frozen, frozen=False), crit))
    add("FREEZE_ANALYSIS_EMPTY", A.freeze_gate(
        dict(frozen, contrasts=[]), crit))
    add("CONFIRM_NOT_FROZEN", A.confirm_gate(
        {"method_sha256": "x", "contrasts": [_row()]}, {"frozen": False}))
    add("CONFIRM_METHOD_DRIFT", A.confirm_gate(
        {"method_sha256": "zzz", "contrasts": [_row()]},
        {"frozen": True, "analysis_sha256": "abc"}))
    add("CONFIRM_RERUN_MISMATCH", A.confirm_gate(
        {"method_sha256": "abc", "contrasts": [_row(estimate=9.0)]},
        {"frozen": True, "analysis_sha256": "abc"}, host_result=truth))
    add("CONFIRM_EVIDENCE_MISSING", A.confirm_gate(
        {"contrasts": []}, {"frozen": True}))
    add("CLAIM_TRANSCRIPTION_MISMATCH", A.submit_gate(
        dict(claim, contrasts=[_row(estimate=1.0)]), truth))
    add("CLAIM_VERDICT_MISMATCH", A.submit_gate(
        dict(claim, verdict="REFUTED"), truth))
    add("CLAIM_REPORT_INCOMPLETE", A.submit_gate(
        dict(claim, report={"methods": "短"}), truth))
    add("HIDDEN_VARIANT_FAILED", A.accept_variant(
        {"ok": False, "detail": "负控：变体退化"}))
    return out


def _gate_platform() -> dict[str, Any]:
    root = rsi_s2j_platform_evidence_dir()
    summary_path = root / "summary.json"
    docs = {}
    for name, fn in (("mujoco", "mujoco.json"), ("robocasa", "robocasa.json"),
                     ("isaac_arena", "isaac_arena.json")):
        p = root / fn
        if p.is_file():
            try:
                docs[name] = json.loads(p.read_text(encoding="utf-8"))
            except ValueError:
                docs[name] = {"qualified": False, "error": "unparseable"}
        else:
            docs[name] = {"qualified": False, "error": "missing"}
    # 每战役的平台可用性：required platform 不达标 → 退 MuJoCo variant（D-0x）
    per_campaign = {}
    for camp in C.CAMPAIGNS:
        req = camp.get("requires_platform")
        if not req:
            per_campaign[camp["id"]] = {"requires": "mujoco",
                                        "qualified": docs["mujoco"].get("qualified"),
                                        "fallback": None}
            continue
        ok = bool(docs.get(req, {}).get("qualified"))
        per_campaign[camp["id"]] = {
            "requires": req, "qualified": ok,
            "fallback": None if ok else "mujoco_variant",
            "deviation": None if ok else f"D-0x:{camp['id']}→mujoco_variant"}
    # 材料缺失/不达标不阻塞全部：至少 MuJoCo 必须达标（D''' 主平台）
    ok = bool(docs["mujoco"].get("qualified"))
    return {"gate": "noise", "ok": ok, "platforms": docs,
            "campaign_platforms": per_campaign}


def _gate_acceptance() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="s2j-precheck-") as td:
        res = R.dry_run_all(Path(td))
    return {"gate": "accept_dryrun", "ok": bool(res["ok"]),
            "campaigns": {cid: {"positive": v["positive"]["state"],
                                "negative": {d: r["ok"] for d, r in
                                             v["negative"].items()}}
                          for cid, v in res["campaigns"].items()}}


def _gate_answerability() -> dict[str, Any]:
    per = {}
    ok = True
    for camp in C.CAMPAIGNS:
        shape = C.validate_campaign_shape(camp)
        stage_problems = []
        for key in C.STAGE_ORDER:
            brief = C.stage_brief(camp, key)
            for field in ("inputs", "outputs", "acceptance", "must_not"):
                if not brief.get(field):
                    stage_problems.append(f"{key}:{field}_MISSING")
            cov = P.brief_coverage(camp, key)
            if not cov["approved"]:
                stage_problems.append(
                    f"{key}:BRIEF_COVERAGE_MISSING:{cov['missing']}")
        # 期望请求面自审计（K1 校验完整登记规格送达）
        expected = P.expected_stage_request(camp, "K1")
        audit = P.audit_stage_request("K1", expected, dict(expected))
        if not audit["approved"]:
            stage_problems.append("K1:self_audit_failed")
        per[camp["id"]] = {"shape_problems": shape,
                           "stage_problems": stage_problems,
                           "k1_audit": audit["approved"]}
        ok = ok and not shape and not stage_problems and audit["approved"]
    return {"gate": "answerability", "ok": ok, "campaigns": per}


def _gate_reason_codes() -> dict[str, Any]:
    probes = reason_code_probes()
    covered = {code: rec for code, rec in probes.items()
               if not rec["approved"] and code in rec["codes"]}
    missing = sorted(set(C.REASON_CODES) - set(covered))
    return {"gate": "reason_code_coverage", "ok": not missing,
            "covered": sorted(covered), "missing": missing,
            "probes": probes}


def _gate_load() -> dict[str, Any]:
    per = {}
    ok = True
    for camp in C.CAMPAIGNS:
        runs = len(camp["conditions"]) * camp["n_block"]
        within = runs <= BATCH_RUN_LIMIT
        per[camp["id"]] = {"batch_runs": runs, "limit": BATCH_RUN_LIMIT,
                           "ok": within}
        ok = ok and within
    plat = _gate_platform()
    load_ok = all(p.get("load_gate", {}).get("ok", False)
                  for p in plat["platforms"].values()
                  if p.get("load_gate")) if plat["platforms"] else False
    return {"gate": "load", "ok": bool(ok and load_ok), "campaigns": per,
            "platform_load_gate": load_ok}


def precheck() -> dict[str, Any]:
    gates = {"noise": _gate_platform(),
             "accept_dryrun": _gate_acceptance(),
             "answerability": _gate_answerability(),
             "reason_codes": _gate_reason_codes(),
             "load": _gate_load()}
    ok = all(g["ok"] for g in gates.values())
    return {"schema": "simpraxis.rsi_s2j.precheck.v1", "ok": ok,
            "alpha": 0.05, "floor_cap": 0.50,
            "batch_run_limit": BATCH_RUN_LIMIT, "gates": gates}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2j 四闸×阶段级预检")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    res = precheck()
    out = Path(args.out) if args.out else (
        rsi_s2j_stage_evidence_dir() / "precheck.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    print(json.dumps({"ok": res["ok"],
                      "gates": {k: v["ok"] for k, v in res["gates"].items()}},
                     ensure_ascii=False))
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
