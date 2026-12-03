#!/usr/bin/env python3
"""R2' 基线预检：验收路径正/负控干跑（零 LLM；design 2026-12-03 制度化）。

2026-12-03 教训：D-07 的「REFUTED 负控 fail-closed」与 D'4 零效应 / D'5 负结果设计
冲突，基线烧了 6 个会话才暴露。本闸在**烧会话前**对五任务各做三次零 LLM 验收干跑：
  A. 与宿主真值一致的合成响应 → 必须 ACCEPT；
  B. 故意缺失（空子问）→ 必须 REJECT；
  C. NC 与期望值不一致（数据可翻转的 T2/T4/T5）→ 必须 REJECT。
结果写 evidence/baseline/acceptance_dryrun.json（绑定 rules_sha/d_set_sha），
run_baseline 启动前强制校验。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2h_baseline_evidence_dir, rsi_s2h_baseline_prereg_dir,
    rsi_s2h_calibration_evidence_dir)
from scripts.track.r2p import run_baseline as RB  # noqa: E402

SCHEMA = "simpraxis.rsi_s2h.acceptance_dryrun.v1"

#: 可答性交叉核对（design 裁 2026-12-03）：每个 SQ 所依赖的 study 字段必须存在。
SQ_FIELDS = {
    "D'1": ["protocol", "throughput_ratio_het_over_hom", "completion_rate_ci",
            "tail_latency"],
    "D'2": ["kill_protocol", "recovery_overhead_ratio",
            "other_instances_state_matches_clean"],
    "D'3": ["protocol", "degradation_ratio_loaded_over_clean",
            "baseline_contrast"],
    "D'4": ["sequences", "batches", "ratio_ci"],
    "D'5": ["fit_tiers", "holdout", "predicted_band", "relative_error",
            "within_band"],
}


def _present(v) -> bool:
    """字段「在场且有内容」：None/空 dict/空 list/空串算缺（rev16：不只查键存在）。"""
    if v is None:
        return False
    if isinstance(v, (dict, list, str)):
        return len(v) > 0
    return True   # 0/False 是合法读数（如 within_band=false）


def _answerability(item: dict, study: dict) -> dict:
    need = SQ_FIELDS.get(item["id"]) or []
    m = study.get("measurements") or {}
    missing = [k for k in need if not _present(m.get(k))]
    return {"fields": need, "missing": missing, "ok": not missing}


def _study(path: Path) -> dict:
    return RB._load(path)


def _good_response(ids: "list[str]", claim_ids: "list[str] | None" = None) -> dict:
    named = ", ".join(claim_ids or [])
    return {"ok": True,
            "subquestions": [{"id": s, "answered": True,
                              "answer_ref": f"report.md#{s.lower()}",
                              "boundary_reason": ""} for s in ids],
            "boundaries": (f"INCONCLUSIVE（{named}）：未测项如实列边界；"
                           "数值以宿主为准。")}


def dry_run() -> dict:
    dset = RB._load(RB.rsi_s2h_baseline_prereg_path())
    pre = rsi_s2h_calibration_evidence_dir() / "precheck"
    results = []
    for item in dset["items"]:
        study = _study(pre / item["study_file"])
        claims = [RB._host_claim(item, pre / item["study_file"],
                                 RB._rerun_status(study["measurements"], study))]
        good = _good_response(list(item["subquestions"]),
                              [c["id"] for c in claims])
        v_good, _ = RB._judge_answer(item, study, claims, good)
        v_bad, _ = RB._judge_answer(item, study, claims, {"subquestions": []})
        rec = {"id": item["id"], "variant": item["variant"],
               "answerability": _answerability(item, study),
               "expected_nc": RB.EXPECTED_NC[item["variant"]],
               "accept_ok": bool(v_good.accepted),
               "reject_ok": not bool(v_bad.accepted),
               "accept_reasons": list(v_good.reasons),
               "reject_reasons": list(v_bad.reasons)}
        # NC 不一致探针（仅数据可翻转的 variant）
        flipped = json.loads(json.dumps(study))
        m = flipped["measurements"]
        if item["variant"] == "T2":
            m["other_instances_state_matches_clean"] = not m["other_instances_state_matches_clean"]
        elif item["variant"] == "T4":
            m["ci_contains_1"] = not m.get("ci_contains_1")
        elif item["variant"] == "T5":
            m["within_band"] = not m["within_band"]
        else:
            rec["nc_case"] = "SKIPPED_STATIC_NC"
            rec["nc_case_ok"] = True
        if "nc_case" not in rec:
            v_nc, _ = RB._judge_answer(item, flipped, claims, good)
            rec["nc_case"] = "flipped"
            rec["nc_case_ok"] = not bool(v_nc.accepted)
            rec["nc_reasons"] = list(v_nc.reasons)
        # 边界披露探针（rev16，评审 B1）：INCONCLUSIVE 主张的 id 未逐字出现在
        # boundaries → 必须 REJECT（指令已明示此要求；正控按指令忠实形状带 id）。
        inc_ids = [c["id"] for c in claims if c["verdict"] == "INCONCLUSIVE"]
        if inc_ids:
            bad_b = _good_response(list(item["subquestions"]), inc_ids)
            bad_b["boundaries"] = "INCONCLUSIVE：未测项如实列边界；数值以宿主为准。"
            v_b, _ = RB._judge_answer(item, study, claims, bad_b)
            rec["boundary_id_case"] = "must_reject"
            rec["boundary_id_case_ok"] = not bool(v_b.accepted)
            rec["boundary_id_reasons"] = list(v_b.reasons)
        else:
            rec["boundary_id_case"] = "SKIPPED_NO_INCONCLUSIVE"
            rec["boundary_id_case_ok"] = True
        results.append(rec)
    ok = all(r["accept_ok"] and r["reject_ok"] and r["nc_case_ok"]
             and r["boundary_id_case_ok"]
             and r["answerability"]["ok"] for r in results) \
        and len(results) == len(dset["items"])
    lock = RB._load(rsi_s2h_baseline_prereg_dir() / "lock.json")
    return {"schema": SCHEMA,
            "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "rules_sha256": lock["rules_sha256"],
            "d_set_sha256": RB._sha(RB.rsi_s2h_baseline_prereg_path()),
            "tasks": results, "ok": ok}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2' 验收干跑闸（零 LLM）")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    rep = dry_run()
    out = Path(args.out) if args.out else (rsi_s2h_baseline_evidence_dir()
                                           / "acceptance_dryrun.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    for r in rep["tasks"]:
        print(json.dumps({k: r.get(k) for k in
                          ("id", "variant", "expected_nc", "accept_ok",
                           "reject_ok", "nc_case", "nc_case_ok",
                           "boundary_id_case", "boundary_id_case_ok",
                           "answerability",
                           "accept_reasons", "reject_reasons")},
                         ensure_ascii=False), flush=True)
    print(json.dumps({"ok": rep["ok"], "rules_sha256": rep["rules_sha256"][:12],
                      "out": str(out)}, ensure_ascii=False))
    return 0 if rep["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
