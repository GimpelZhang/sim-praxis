"""S2d R2 结案机判：复算 R2 判词（成本 paired-permutation + 非劣 + 预测签名兑现）。

R2 = ESTABLISHED 当且仅当：
  ① select 的 cost_win（6 对同向降本、p≤0.05）；
  ② 两臂 12 实例 done；
  ③ 双审两臂 12 PASS；
  ④ 两臂复跑 n_diffs==0；
  ⑤ claim 不退化；
  ⑥ 预测签名方向兑现（cost_sessions 记 '-' 则实测须降；review_pass '0' 则须不降）。
任一不满足 → NOT_ESTABLISHED / INCONCLUSIVE_COVERAGE（如实）。

用法：python scripts/verification/check_s2d_r2_closure.py [--finalize]
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "s2d"))

EV = Path("/mnt/artifacts/simpraxis/rsi_s2d/evidence")
H_IDS = ("H_c_damp_v0b", "H_c_damp_dropb", "H_c_v0_dropb",
         "H_d_freq_dampingb", "H_d_freq_springb", "H_d_damping_springb")
ARMS = ("v2", "v3")


def _load(p: Path):
    try:
        return json.loads(p.read_text())
    except (FileNotFoundError, ValueError):
        return None


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ""


def recompute() -> dict:
    stats = _load(EV / "confirm" / "statistics_s2d.json") or {}
    review = _load(EV / "confirm" / "review" / "confirm_dual.json") or {}
    verdicts = review.get("verdicts") or {}
    rerun = _load(EV / "confirm" / "rerun_summary.json") or {}
    rerun_i = rerun.get("instances") or {}
    candidate = _load(EV / "r2" / "candidate" / "candidate_validated.json") or {}
    pred = candidate.get("prediction_signature") or {}

    done = {}
    for bid in H_IDS:
        for arm in ARMS:
            rep = _load(EV / "confirm" / "trial" / f"{bid}-{arm}" / "study_report.json") or {}
            done[f"{bid}-{arm}"] = rep.get("outcome_status") == "done"

    n_done = sum(done.values())
    review_pass = sum(1 for k in done if verdicts.get(k) == "PASS")
    rerun_zero = all(rerun_i.get(f"{b}-{a}", {}).get("n_diffs") == 0
                     for b in H_IDS for a in ARMS)
    cost_win = bool(stats.get("cost_win"))
    noninf = stats.get("non_inferiority") or {}

    # 预测签名兑现：cost_sessions 记 '-' 须 n_v3_cheaper==6；review_pass '+'/'0' 须不降
    sig_ok = True
    sig_notes = []
    if pred.get("cost_sessions") == "-":
        if not (stats.get("n_v3_cheaper") == len(H_IDS) and cost_win):
            sig_ok = False; sig_notes.append("cost_sessions='-' 未兑现（未 6/6 降本）")
    if pred.get("review_pass") in ("+", "0"):
        if review and review_pass < len(done):
            sig_ok = False; sig_notes.append("review_pass 预测未兑现（审查有 FAIL）")

    cond = {"cost_win": cost_win, "all_done": n_done == 12,
            "review_pass_all": review_pass == (12 if verdicts else 0) and bool(verdicts),
            "rerun_zero": rerun_zero, "claim_not_degraded": bool(noninf.get("claim_not_degraded")),
            "first_pass_not_degraded": bool(noninf.get("first_pass_not_degraded")),
            "prediction_faithful": sig_ok}
    # 主指标是否结构性饱和（成本轴零动态范围）：两臂每实例会话数都等于流水线下限
    floor = _load(EV / "r2" / "cost_floor.json") or {}
    n_floor = floor.get("structural_floor_sessions")
    both_at_floor = bool(n_floor) and all(
        (stats_pair.get("v2_sessions") == n_floor and stats_pair.get("v3_sessions") == n_floor)
        for stats_pair in (stats.get("pairs") or []) if stats_pair.get("complete"))
    token = _load(EV / "confirm" / "token_cost_r2.json") or {}
    established = all(cond.values())
    if established:
        verdict, reason = "R2_ESTABLISHED", "六条件全过"
    elif n_done < 12:
        verdict, reason = "INCONCLUSIVE_COVERAGE", "两臂未全部 done"
    elif both_at_floor:
        review_note = ""
        if verdicts:
            fails = sorted(k for k, v in verdicts.items() if v == "FAIL")
            incon = sorted(k for k, v in verdicts.items()
                           if v and v not in ("PASS", "FAIL"))
            review_note = (f"；双审 PASS {review_pass}/{len(verdicts)}"
                           f"（FAIL={fails or '无'}；未判={incon or '无'}）")
        verdict, reason = ("R2_NOT_ESTABLISHED",
                           f"主指标结构性饱和：两臂全部实例都在流水线下限 {n_floor} 会话，"
                           "成本轴零动态范围（预注册 go/no-go「题域对 v2 饱和」一行）" + review_note)
    else:
        verdict, reason = "R2_NOT_ESTABLISHED", "主指标未达同向降本或非劣不成立"
    return {"schema": "simpraxis.s2d.r2_design.v1", "conditions": cond,
            "n_done": n_done, "review_pass": review_pass, "rerun_zero": rerun_zero,
            "cost_win": cost_win, "p_value": stats.get("p_value"),
            "n_v3_cheaper": stats.get("n_v3_cheaper"),
            "prediction_signature": pred, "prediction_notes": sig_notes,
            "both_arms_at_floor": both_at_floor, "session_floor": n_floor,
            "exploratory_token_cost": {"status": token.get("status"),
                                       "n_v3_cheaper": token.get("n_v3_cheaper"),
                                       "n_pairs": token.get("n_pairs"),
                                       "p_one_sided": token.get("p_one_sided")},
            "reason": reason, "r2": verdict}


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(); ap.add_argument("--finalize", action="store_true")
    args = ap.parse_args()
    rd = recompute()
    co = EV / "closeout"; co.mkdir(parents=True, exist_ok=True)
    if args.finalize:
        (co / "r2_s2d.json").write_text(json.dumps(rd, ensure_ascii=False, indent=2, default=str))
    fixed = {n: _sha(co / n) for n in ("r2_s2d.json",)}
    doc = {"schema": "simpraxis.s2d.r2_closure_judge.v1", "r2_recompute": rd,
           "fixed_points": fixed, "problems": [], "gaps": [], "pass": True}
    (co / "closure_judge_r2_s2d.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2, default=str))
    print(f"R2 复算: {rd['r2']}  reason={rd['reason']}")
    print(f"  cond={rd['conditions']}")
    print(f"done {rd['n_done']}/12  review_pass {rd['review_pass']}  "
          f"cost_win={rd['cost_win']} p={rd['p_value']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
