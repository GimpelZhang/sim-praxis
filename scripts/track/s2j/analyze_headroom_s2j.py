#!/usr/bin/env python3
"""S2j R2''' READINESS 机判（计划 §3.4 / AC-12；零 LLM）。

读 `evidence/campaigns/<MS>/loop_result.json`（五战役基线执行件），按预注册
`headroom_rule` 机械判：

顺序门：
1. D''' 有效战役 <5 / h_set 未封存 / 预检不全 / 任一战役 BLOCKED_INSTRUMENT
   → ``BLOCKED_*``；
2. **战役级首过率 <1** → ``HEADROOM_AVAILABLE``（主指标=首过率，**附阶段级分布**
   ——proposer 的变异面由此指向具体 K 阶段）；
3. 全首过且（≥2 战役有可避免打回 或 ≥2 战役成本 >1.5×中位）→
   ``HEADROOM_AVAILABLE``（主指标=成本）；
4. 否则 ``SATURATED_NO_HEADROOM``。

成本口径：tokens（input+output+review）为主，USD 双记；UNKNOWN 不阻塞首过率轴。
本模块只做机械计算，不解释、不调参。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any, Mapping

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2j_baseline_prereg_dir, rsi_s2j_campaigns_evidence_dir,
    rsi_s2j_stage_evidence_dir)
from scripts.track.s2j import campaigns as C  # noqa: E402

STAGE_KEYS = ("K1", "K3", "K4", "K5", "freeze", "K7", "confirm",
              "hidden_variant", "K8")


def _campaign_cost(result: Mapping[str, Any]) -> float:
    tokens = float(result.get("tokens") or 0.0)
    usd = float(result.get("cost_usd") or 0.0)
    return tokens if tokens else usd


def judge(results: Mapping[str, Mapping[str, Any]], *, precheck_ok: bool,
          h_set_ok: bool) -> dict[str, Any]:
    ids = [cid for cid in C.CAMPAIGN_IDS if cid in results]
    n = len(ids)
    if not h_set_ok:
        return _blocked("BLOCKED_H_SET_NOT_SEALED", results, ids)
    if not precheck_ok:
        return _blocked("BLOCKED_PRECHECK", results, ids)
    if n < 5:
        return _blocked("BLOCKED_INSTRUMENT", results, ids,
                        detail=f"D''' 有效项 {n}<5")
    per = {}
    first_pass_count = 0
    stage_dist: "dict[str, int]" = {k: 0 for k in STAGE_KEYS}
    costs = []
    avoidable_campaigns = 0
    instrument = []
    for cid in ids:
        r = results[cid]
        # 首过率是 **actor 首过**：仪器类首败不占（AC-11）；actor_first_failure
        # 为 None 且最终 DONE 才算首过。
        first_pass = (bool(r.get("first_attempt")) and r.get("state") == "DONE"
                      and not r.get("actor_first_failure"))
        if first_pass:
            first_pass_count += 1
        sff = r.get("stage_first_failure")
        if sff in stage_dist:
            stage_dist[sff] += 1
        cost = _campaign_cost(r)
        costs.append(cost)
        rej = (r.get("reject_categories") or {}).get("avoidable", 0)
        if rej:
            avoidable_campaigns += 1
        if r.get("state") == "BLOCKED_INSTRUMENT":
            instrument.append(cid)
        per[cid] = {"state": r.get("state"), "first_attempt": bool(r.get("first_attempt")),
                    "first_pass": first_pass, "stage_first_failure": sff,
                    "cost_tokens": r.get("tokens"), "cost_usd": r.get("cost_usd"),
                    "cost_used": cost,
                    "reject_categories": r.get("reject_categories"),
                    "gate_rejects": r.get("gate_rejects")}
    if instrument:
        return _blocked("BLOCKED_INSTRUMENT", results, ids,
                        detail=f"仪器阻塞战役：{instrument}", per=per)
    fp_rate = first_pass_count / n
    median = round(statistics.median(costs), 6) if costs else 0.0
    over = [cid for cid in ids if median > 0 and per[cid]["cost_used"] > 1.5 * median]
    if fp_rate < 1.0:
        verdict = "HEADROOM_AVAILABLE"
        basis = (f"战役级首过率 {first_pass_count}/{n} = {fp_rate:.2f} < 1"
                 f"（主指标=首过率；阶段级分布={stage_dist}）")
        axis = "first_pass_rate"
    elif avoidable_campaigns >= 2 or len(over) >= 2:
        verdict = "HEADROOM_AVAILABLE"
        basis = (f"全首过但 可避免打回战役 {avoidable_campaigns} / "
                 f"成本>1.5×中位 {len(over)}（主指标=成本）")
        axis = "cost"
    else:
        verdict = "SATURATED_NO_HEADROOM"
        basis = "全首过且无可避免打回/成本异常；单发与战役两级形态均无落点"
        axis = "none"
    return {
        "schema": "simpraxis.rsi_s2j.headroom_judgment.v1",
        "scope": ("认知链多 Stage 战役（actor 执行 K1/K4/K8 + Gate 修复；"
                  "K2/K3/K5/K6/K7 宿主引擎/验证点）"),
        "n_campaigns": n, "first_pass_count": first_pass_count,
        "first_pass_rate": round(fp_rate, 4),
        "median_cost": median, "campaigns_over_1_5x_median": over,
        "avoidable_reject_campaigns": avoidable_campaigns,
        "stage_failure_distribution": stage_dist,
        "campaigns": per, "verdict": verdict, "basis": basis,
        "cost_axis": axis,
        "cost_note": "成本主口径 tokens（input+output+review），USD 双记；"
                     "UNKNOWN 不阻塞首过率轴。",
    }


def _blocked(code: str, results: Mapping[str, Mapping[str, Any]],
             ids: "list[str]", *, detail: str = "",
             per: "dict[str, Any] | None" = None) -> dict[str, Any]:
    return {"schema": "simpraxis.rsi_s2j.headroom_judgment.v1",
            "scope": ("认知链多 Stage 战役（actor 执行 K1/K4/K8 + Gate 修复；"
                      "K2/K3/K5/K6/K7 宿主引擎/验证点）"),
            "n_campaigns": len(ids), "verdict": code,
            "basis": detail or code, "campaigns": per or {},
            "first_pass_rate": 0.0, "stage_failure_distribution": {},
            "cost_axis": "none"}


def load_results() -> dict[str, Any]:
    base = rsi_s2j_campaigns_evidence_dir()
    out = {}
    for cid in C.CAMPAIGN_IDS:
        p = base / cid / "loop_result.json"
        if p.is_file():
            out[cid] = json.loads(p.read_text(encoding="utf-8"))
    return out


def _precheck_ok() -> bool:
    p = rsi_s2j_stage_evidence_dir() / "precheck.json"
    if not p.is_file():
        return False
    try:
        return bool(json.loads(p.read_text(encoding="utf-8")).get("ok"))
    except ValueError:
        return False


def _h_set_ok() -> bool:
    """h_set 封存 + LOCK 完整性（sha/生成器 stamp/闸件锚点）。"""
    h = rsi_s2j_baseline_prereg_dir() / "h_set.json"
    if not (h.is_file() and oct(h.stat().st_mode & 0o777) == "0o600"):
        return False
    from scripts.track.s2j import lock_s2j as LOCK
    v = LOCK.verify()
    return not v.get("problems")


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2j R2''' READINESS 机判")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    res = judge(load_results(), precheck_ok=_precheck_ok(), h_set_ok=_h_set_ok())
    out = Path(args.out) if args.out else (
        rsi_s2j_stage_evidence_dir() / "headroom_judgment.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    print(json.dumps({k: res[k] for k in ("verdict", "basis", "first_pass_rate",
                                          "stage_failure_distribution")},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
