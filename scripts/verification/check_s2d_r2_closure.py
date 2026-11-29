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

from orchestrator.common.fsutil import atomic_write_text, ensure_private_dir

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


def _sessions_for(bid: str, arm: str) -> int:
    """复用 select_s2d 的**本 attempt** 成本口径（不信任统计件自述）。"""
    import importlib.util
    path = Path(__file__).resolve().parents[1] / "s2d" / "select_s2d.py"
    spec = importlib.util.spec_from_file_location("s2d_select_for_judge", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod._sessions_for_trial(bid, arm)


def _perm_p(diffs: "list[float]") -> float:
    import importlib.util
    path = Path(__file__).resolve().parents[1] / "s2d" / "select_s2d.py"
    spec = importlib.util.spec_from_file_location("s2d_select_for_judge2", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod._perm_p(diffs)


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
    # —— 成本主指标：**在机判内复算**（评审 MEDIUM：不得直读统计件的结论字段）
    pairs, diffs = [], []
    for bid in H_IDS:
        s2 = _sessions_for(bid, "v2"); s3 = _sessions_for(bid, "v3")
        complete = done.get(f"{bid}-v2") and done.get(f"{bid}-v3")
        pairs.append({"brief_id": bid, "v2_sessions": s2, "v3_sessions": s3,
                      "diff": (s3 - s2) if complete else None, "complete": bool(complete)})
        if complete:
            diffs.append(s3 - s2)
    n_cheaper = sum(1 for d in diffs if d < 0)
    p_val = _perm_p(diffs) if diffs else 1.0
    cost_win = (len(diffs) == len(H_IDS) and n_cheaper == len(H_IDS) and p_val <= 0.05)
    # —— 非劣：同样复算（claim / repairs / 审查 / 复跑）
    claims, reps = [], []
    for bid in H_IDS:
        r2 = _load(EV / "confirm" / "trial" / f"{bid}-v2" / "study_report.json") or {}
        r3 = _load(EV / "confirm" / "trial" / f"{bid}-v3" / "study_report.json") or {}
        claims.append((r2.get("claim_verdict"), r3.get("claim_verdict")))
        reps.append((r2.get("repairs"), r3.get("repairs")))
    noninf = {
        "engineering_done": all(done.values()),
        "claim_not_degraded": all(
            (c3 is None or c3 == c2) or (c2 != "SUPPORTED" and c3 == "SUPPORTED")
            for c2, c3 in claims),
        "first_pass_not_degraded": all(
            (r3 is None) or (r2 is not None and int(r3) <= int(r2)) for r2, r3 in reps),
        "review_pass": (review_pass == len(done)) if verdicts else None,
        "rerun_zero_diffs": rerun_zero if rerun_i else None,
    }

    # 预测签名兑现：cost_sessions 记 '-' 须 n_v3_cheaper==6；review_pass '+'/'0' 须不降
    sig_ok = True
    sig_notes = []
    if pred.get("cost_sessions") == "-":
        if not (n_cheaper == len(H_IDS) and cost_win):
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
    both_at_floor = bool(n_floor) and bool(diffs) and all(
        (pair["v2_sessions"] == n_floor and pair["v3_sessions"] == n_floor)
        for pair in pairs if pair["complete"])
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
            "cost_win": cost_win, "p_value": p_val, "n_v3_cheaper": n_cheaper,
            "pairs": pairs, "non_inferiority": noninf,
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
    co = ensure_private_dir(EV / "closeout")
    if args.finalize:
        atomic_write_text(co / "r2_s2d.json",
                          json.dumps(rd, ensure_ascii=False, indent=2, default=str))
    # 评审 L1-02：判词不得写死 pass=True。把复算结果与落盘判件逐字段比较；
    # 不一致或判件缺失 → problems（rc=1），pass = not problems。fixed_points
    # 记落盘件的 sha，供不动点复核（非「写后自哈希」）。
    # 评审 R2：#2 只比 r2/conditions 不够——判决相关的全部字段都必须在盘上复现；
    # 缺键（disk.get 返回 None）同样视为不一致。
    _CMP_KEYS = ("r2", "conditions", "n_done", "review_pass", "p_value",
                 "reason", "pairs", "both_arms_at_floor")
    disk = _load(co / "r2_s2d.json")
    problems, gaps = [], []
    if disk is None:
        problems.append("R2 判件缺（closeout/r2_s2d.json 不存在；跑 --finalize 生成）")
    else:
        for key in _CMP_KEYS:
            if disk.get(key) != rd[key]:
                problems.append(f"判件字段 {key} = {disk.get(key)!r} != 复算 {rd[key]!r}")
    fixed = {n: _sha(co / n) for n in ("r2_s2d.json",)}
    pass_ = not problems
    doc = {"schema": "simpraxis.s2d.r2_closure_judge.v1", "r2_recompute": rd,
           "fixed_points": fixed, "problems": problems, "gaps": gaps,
           "pass": pass_}
    atomic_write_text(co / "closure_judge_r2_s2d.json",
                      json.dumps(doc, ensure_ascii=False, indent=2, default=str))
    print(f"R2 复算: {rd['r2']}  reason={rd['reason']}")
    print(f"  cond={rd['conditions']}")
    print(f"done {rd['n_done']}/12  review_pass {rd['review_pass']}  "
          f"cost_win={rd['cost_win']} p={rd['p_value']}")
    print(f"problems={len(problems)} gaps={len(gaps)} pass={pass_}")
    return 0 if pass_ else 1


if __name__ == "__main__":
    raise SystemExit(main())
