"""S2d 阶段4：R2 配对统计（select_s2d）——成本主指标 paired-permutation + 非劣。

配对单位 = H 简报（6 对：每简报 v2 vs v3）。
主指标 = 每完成研究会话数（sessions/study，取会话账 start 行 task=bid-arm）。
- 6 对全部同向（v3 < v2）⇒ 单侧 paired-permutation p = 1/2^6 = 0.015625（≤0.05）。
- 不足 6 对同向 ⇒ 只报 INCONCLUSIVE。
非劣：两臂 done、claim 不退化、双审 PASS（若给审查件）、复跑 n_diffs=0（若给复跑件）。

用法：python scripts/s2d/select_s2d.py [--review PATH] [--rerun-dir DIR]
"""
from __future__ import annotations

import json
import sys
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from orchestrator.common.runtime_paths import rsi_s2d_evidence_root, rsi_s2d_sessions_dir

H_IDS = ("H_c_damp_v0b", "H_c_damp_dropb", "H_c_v0_dropb",
         "H_d_freq_dampingb", "H_d_freq_springb", "H_d_damping_springb")


def _sessions_per_label() -> dict[str, int]:
    p = rsi_s2d_sessions_dir() / "sessions.jsonl"
    counts: dict[str, int] = {}
    if not p.exists():
        return counts
    for line in p.read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("kind") != "session_start":
            continue
        task = str(row.get("task") or "")
        counts[task] = counts.get(task, 0) + 1
    return counts


def _sessions_for_trial(bid: str, arm: str) -> int:
    """本 attempt 的会话数：优先报告内 sessions_used；否则按 trial 目录创建时间过滤账行。

    历史 attempt（崩溃/仪器失败）不混入——否则 v3 臂会替自己的仪器失败"付账"。
    """
    rp = rsi_s2d_evidence_root() / "confirm" / "trial" / f"{bid}-{arm}" / "study_report.json"
    if rp.is_file():
        try:
            used = json.loads(rp.read_text()).get("sessions_used")
        except ValueError:
            used = None
        if isinstance(used, int) and used >= 0:
            return used
    root = rsi_s2d_evidence_root() / "confirm" / "trial"
    trial = root / f"{bid}-{arm}"
    if not trial.exists():
        return 0
    import datetime as _dt
    # 起点 = 该 label **最近一次归档 attempt 的时刻**（archived 目录 mtime）。
    # 不用「最早文件 mtime−宽限」：首个会话若跑得久、期间不落文件，会被整段漏计，
    # 从而把成本算低（评审 HIGH）。无归档 → 该 label 的全部会话都属本 attempt。
    # 归档目录名里带权威时刻（attempt-YYYYMMDDTHHMMSSZ）；目录 mtime 是"最后写入"，
    # 不能当归档时刻用（会把旧 attempt 的会话算进来）。
    created: "_dt.datetime | None" = None
    stamps = []
    for d in root.glob(f"{bid}-{arm}.attempt-*"):
        token = d.name.rsplit(".attempt-", 1)[-1]
        try:
            stamps.append(_dt.datetime.strptime(token, "%Y%m%dT%H%M%SZ").replace(
                tzinfo=_dt.timezone.utc))
        except ValueError:
            continue
    if stamps:
        created = max(stamps)
    p = rsi_s2d_sessions_dir() / "sessions.jsonl"
    if not p.exists():
        return 0
    label, n = f"{bid}-{arm}", 0
    for line in p.read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("kind") != "session_start" or str(row.get("task")) != label:
            continue
        ts = str(row.get("ts_iso") or "")
        try:
            when = _dt.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=_dt.timezone.utc)
        except ValueError:
            continue
        if created is None or when >= created.replace(microsecond=0):
            n += 1
    return n


def _load_trial(bid: str, arm: str) -> dict | None:
    rp = rsi_s2d_evidence_root() / "confirm" / "trial" / f"{bid}-{arm}" / "study_report.json"
    if not rp.is_file():
        return None
    try:
        return json.loads(rp.read_text())
    except ValueError:
        return None


def _perm_p(diffs: list[float]) -> float:
    """单侧配对符号置换：原值均值 ≤ 观测均值（越小越好）的概率。"""
    n = len(diffs)
    if n == 0:
        return 1.0
    obs = sum(diffs) / n
    worse = 0
    total = 0
    for signs in product((1, -1), repeat=n):
        total += 1
        mean = sum(s * d for s, d in zip(signs, diffs)) / n
        if mean <= obs + 1e-12:
            worse += 1
    return worse / total


def select(*, review_path: str | None, rerun_dir: str | None) -> dict:
    counts = _sessions_per_label()
    review = {}
    if review_path and Path(review_path).is_file():
        review = json.loads(Path(review_path).read_text()).get("verdicts", {})
    rerun = {}
    if rerun_dir and Path(rerun_dir).is_dir():
        for p in Path(rerun_dir).glob("*.json"):
            try:
                d = json.loads(p.read_text())
            except ValueError:
                continue
            rerun[p.stem] = d

    pairs, diffs, notes = [], [], []
    for bid in H_IDS:
        a2 = _load_trial(bid, "v2"); a3 = _load_trial(bid, "v3")
        c2 = _sessions_for_trial(bid, "v2"); c3 = _sessions_for_trial(bid, "v3")
        ok2 = (a2 or {}).get("outcome_status") == "done"
        ok3 = (a3 or {}).get("outcome_status") == "done"
        if not (ok2 and ok3):
            notes.append(f"{bid}: 两臂未都 done（v2={ok2},v3={ok3}）→ 该对不进主统计")
            pairs.append({"brief_id": bid, "v2_sessions": c2, "v3_sessions": c3,
                          "complete": False})
            continue
        d = c3 - c2
        diffs.append(d)
        pairs.append({"brief_id": bid, "v2_sessions": c2, "v3_sessions": c3,
                      "diff": d, "complete": True,
                      "claim_v2": (a2 or {}).get("claim_verdict"),
                      "claim_v3": (a3 or {}).get("claim_verdict"),
                      "repairs_v2": (a2 or {}).get("repairs"),
                      "repairs_v3": (a3 or {}).get("repairs")})
    n_same = sum(1 for d in diffs if d < 0)  # v3 更省
    p = _perm_p(diffs) if diffs else 1.0
    cost_win = len(diffs) == len(H_IDS) and n_same == len(H_IDS) and p <= 0.05

    # 非劣
    noninf = {"engineering_done": all(p["complete"] for p in pairs)}
    claims = [(p.get("claim_v2"), p.get("claim_v3")) for p in pairs if p["complete"]]
    noninf["claim_not_degraded"] = all(
        (c3 is None or c3 == c2) or (c2 != "SUPPORTED" and c3 == "SUPPORTED")
        for c2, c3 in claims) if claims else False
    # 设计一次过门（预测签名 design_first_pass=0：v3 修复次数不得多于 v2）
    rep = [(p.get("repairs_v2"), p.get("repairs_v3")) for p in pairs if p["complete"]]
    noninf["first_pass_not_degraded"] = all(
        (r3 is None) or (r2 is not None and int(r3) <= int(r2))
        for r2, r3 in rep) if rep else False
    noninf["review_pass"] = (all(review.get(f"{b}-v2") == "PASS" and review.get(f"{b}-v3") == "PASS"
                                 for b in H_IDS) if review else None)
    rerun_ok = ([rerun.get(f"{b}-{arm}", {}).get("n_diffs")
                 for b in H_IDS for arm in ("v2", "v3")] if rerun else None)
    noninf["rerun_zero_diffs"] = (all(v == 0 for v in rerun_ok) if rerun_ok else None)

    # None = 该项**未跑**（未提供审查件/复跑件）→ 不得当通过（评审 HIGH：
    # 旧逻辑 all(v is not False) 会把 None 当 pass，导致无审查也能印 ESTABLISHED）。
    required = ("engineering_done", "claim_not_degraded",
                "first_pass_not_degraded", "review_pass", "rerun_zero_diffs")
    if cost_win and all(noninf.get(k) is True for k in required):
        verdict = "R2_ESTABLISHED"
    elif cost_win and (noninf.get("review_pass") is None
                       or noninf.get("rerun_zero_diffs") is None):
        verdict = "R2_STAT_PASS_PENDING_REVIEW"
    elif len(diffs) < len(H_IDS):
        verdict = "INCONCLUSIVE_COVERAGE"
    else:
        verdict = "R2_NOT_ESTABLISHED"
    return {"schema": "simpraxis.s2d.select.v1", "pairs": pairs,
            "n_pairs": len(diffs), "n_v3_cheaper": n_same, "p_value": p,
            "main_metric": "sessions_per_completed_study",
            "cost_win": cost_win, "non_inferiority": noninf, "notes": notes,
            "verdict": verdict}


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--review", default=None)
    ap.add_argument("--rerun-dir", default=None)
    ap.add_argument("--finalize", action="store_true")
    args = ap.parse_args()
    out = select(review_path=args.review, rerun_dir=args.rerun_dir)
    co = rsi_s2d_evidence_root() / "confirm"; co.mkdir(parents=True, exist_ok=True)
    (co / "statistics_s2d.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2, default=str))
    print(f"pairs {out['n_pairs']}/6  v3 更省 {out['n_v3_cheaper']}  p={out['p_value']:.4f}  "
          f"verdict={out['verdict']}")
    for p in out["pairs"]:
        if p.get("complete"):
            print(f"  {p['brief_id']}: v2={p['v2_sessions']} v3={p['v3_sessions']} "
                  f"diff={p['diff']} claim {p['claim_v2']}→{p['claim_v3']}")
    print(f"非劣 {out['non_inferiority']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
