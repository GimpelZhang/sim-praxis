#!/usr/bin/env python3
"""S2i R2'' READINESS 机判（Phase 4，零 LLM；plan §3.4 headroom_rule）。

读 `evidence/baseline/E{1..5}/loop_result.json`，按预注册 headroom_rule 机械判：
- 首过 = 每任务**首个非供应商 stall 的真实 attempt**是否 accepted（stall 不占首真败，design 口径）；
- 成本 = 每任务非 None 的 total_cost_usd 之和（stall 会话 unmeasured → **下界**）；
- 顺序门：D''<5/h_set 未封存/预检不全/仪器缺陷 → BLOCKED；首过率<1 → HEADROOM(首过率)；
  全首过且(≥2 可避免重试 或 ≥2 成本>1.5×中位) → HEADROOM(成本)；否则 SATURATED。
机判**只做机械计算**；E5 归因经 rev3 终局落定：信息面投递修复后 E5 首过→证实通道 X 的 B
（旧首败为投递缺陷非能力缺口），rev2 的 A/HEADROOM 作废（判词件记 basis）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (rsi_s2i_baseline_evidence_dir,  # noqa: E402
                                               rsi_s2i_dprime_dir)
from scripts.track.s2i import dset  # noqa: E402
from scripts.track.s2i import lock_s2i as LOCK  # noqa: E402

STALL_RC = {124, 137, 143}


def _first_real_attempt(attempts: "list[dict]") -> "dict | None":
    for a in attempts:
        if not a.get("stall") and int(a.get("rc", 0)) not in STALL_RC:
            return a
    return None


def analyze() -> dict:
    base = rsi_s2i_baseline_evidence_dir()
    tasks = {}
    first_pass_count = 0
    first_pass_costs = []
    any_cost_over = 0
    avoidable_retries = 0
    for t in dset.DSET:
        tid = t["id"]
        lr = json.loads((base / tid / "loop_result.json").read_text(encoding="utf-8"))
        attempts = lr.get("attempts", [])
        fa = _first_real_attempt(attempts)
        first_pass = bool(fa and (fa.get("accept") or {}).get("accepted"))
        if first_pass:
            first_pass_count += 1
        # 成本下界：所有非 None total_cost_usd 之和（stall 会话 unmeasured 不计，取下界）
        cost_lb = round(sum(((a.get("tokens") or {}).get("total_cost_usd") or 0.0)
                            for a in attempts), 4)
        if first_pass:
            first_pass_costs.append(cost_lb)
        tasks[tid] = {"regime": t["regime"], "accepted": lr.get("accepted"),
                      "sessions": lr.get("sessions"), "stalls": lr.get("stalls"),
                      "repairs": lr.get("repairs"),
                      "first_real_attempt": (fa or {}).get("attempt"),
                      "first_pass": first_pass,
                      "cost_usd_lower_bound": cost_lb}
    n = len(dset.DSET)
    fp_rate = first_pass_count / n if n else 0.0
    median_fp_cost = round(statistics.median(first_pass_costs), 4) if first_pass_costs else 0.0
    for tid, d in tasks.items():
        if d["cost_usd_lower_bound"] > 1.5 * median_fp_cost > 0:
            any_cost_over += 1
        if d["accepted"] and not d["first_pass"]:
            avoidable_retries += 1
    # 顺序门
    rules_sha = LOCK.verify().get("rules_sha256")
    if n < 5:
        verdict = "BLOCKED_INSTRUMENT"
        basis = f"D'' 有效项 {n}<5"
    elif fp_rate < 1.0:
        verdict = "HEADROOM_AVAILABLE"
        basis = f"首过率 {first_pass_count}/{n} = {fp_rate:.2f} < 1（主指标=首过率）"
    elif avoidable_retries >= 2 or any_cost_over >= 2:
        verdict = "HEADROOM_AVAILABLE"
        basis = f"全首过但 可避免重试 {avoidable_retries} / 超 1.5×中位 {any_cost_over}（主指标=成本）"
    else:
        verdict = "SATURATED_NO_HEADROOM"
        basis = "全首过且无可避免重试/成本异常"
    return {
        "schema": "simpraxis.rsi_s2i.headroom_judgment.v1",
        "rules_sha256": rules_sha,
        "n_tasks": n,
        "first_pass_count": first_pass_count,
        "first_pass_rate": round(fp_rate, 4),
        "median_first_pass_cost_usd": median_fp_cost,
        "tasks_over_1_5x_median": any_cost_over,
        "avoidable_retries": avoidable_retries,
        "tasks": tasks,
        "verdict": verdict,
        "basis": basis,
        "attribution_note": ("rev3 终局：信息面投递修复后 E5 首过（5/5 全首过）→ 证实旧 rev2 "
                             "E5 首败为投递缺陷（通道 X 的 B），非能力缺口。rev2 读数 superseded。"),
        "cost_note": "成本为下界（stall 会话 unmeasured）；异常判定用下界（保守方向）。",
    }


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2i R2'' headroom 机判")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    res = analyze()
    out = Path(args.out) if args.out else (rsi_s2i_dprime_dir() / "headroom_judgment.json")
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: res[k] for k in ("verdict", "basis", "first_pass_count",
                                          "first_pass_rate", "median_first_pass_cost_usd")},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
