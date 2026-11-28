"""S2d R2 **探索性** token 成本分析（EXPLORATORY_REV8；不改主判词）。

背景：预注册主指标「每完成研究会话数」在 H 确认集上为结构性下限（两臂均 3），
零动态范围。本脚本度量同构造成本的另一量纲——会话面 token 消耗——按**本 attempt**
窗口求和（session_end 行的 usage 归属到同一 label，且 ts 落在 trial 起点之后）。

声明时点见台账「R2 分析计划补充（rev8）」：本分析写在看到对比结果之前，且明确
**不允许**据此宣布 R2 成立。

用法：python scripts/s2d/analyze_token_cost.py
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from orchestrator.common.runtime_paths import rsi_s2d_evidence_root, rsi_s2d_sessions_dir

from select_s2d import H_IDS, _perm_p  # noqa: E402


def _trial_start(bid: str, arm: str) -> dt.datetime | None:
    trial = rsi_s2d_evidence_root() / "confirm" / "trial" / f"{bid}-{arm}"
    if not trial.exists():
        return None
    stamps = [f.stat().st_mtime for f in trial.rglob("*") if f.is_file()]
    ts = (min(stamps) if stamps else trial.stat().st_ctime) - 180
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc)


def _rows() -> list[dict]:
    p = rsi_s2d_sessions_dir() / "sessions.jsonl"
    if not p.exists():
        return []
    out = []
    for line in p.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _tokens(bid: str, arm: str, rows: list[dict]) -> dict:
    start = _trial_start(bid, arm)
    label = f"{bid}-{arm}"
    acc = {"input_tokens": 0, "output_tokens": 0,
           "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
           "sessions_with_usage": 0}
    if start is None:
        return acc
    # session_end 行**不带 task**：先由 session_start 建 session_id→(task, ts) 映射。
    owner: dict[str, tuple[str, dt.datetime]] = {}
    for row in rows:
        if row.get("kind") != "session_start" or str(row.get("task") or "") != label:
            continue
        ts = str(row.get("ts_iso") or "")
        try:
            when = dt.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=dt.timezone.utc)
        except ValueError:
            continue
        if when < start.replace(microsecond=0):
            continue  # 历史 attempt 的会话不计
        owner[str(row.get("session_id"))] = (label, when)
    for row in rows:
        if row.get("kind") != "session_end":
            continue
        if str(row.get("session_id")) not in owner:
            continue
        usage = row.get("usage") or {}
        if str(usage.get("status")) != "REPORTED":
            continue
        acc["sessions_with_usage"] += 1
        for k in ("input_tokens", "output_tokens",
                  "cache_read_input_tokens", "cache_creation_input_tokens"):
            v = usage.get(k)
            if isinstance(v, int):
                acc[k] += v
    acc["billable_tokens"] = acc["input_tokens"] + acc["output_tokens"]
    return acc


def analyze() -> dict:
    rows = _rows()
    pairs = []
    for bid in H_IDS:
        v2 = _tokens(bid, "v2", rows)
        v3 = _tokens(bid, "v3", rows)
        complete = v2["sessions_with_usage"] > 0 and v3["sessions_with_usage"] > 0
        pairs.append({"brief_id": bid, "v2": v2, "v3": v3, "complete": complete,
                      "diff_billable": v3["billable_tokens"] - v2["billable_tokens"]
                      if complete else None})
    diffs = [p["diff_billable"] for p in pairs if p["complete"]]
    cheaper = sum(1 for d in diffs if d < 0)
    doc = {"schema": "simpraxis.s2d.token_cost.v1", "status": "EXPLORATORY_REV8",
           "metric": "billable_tokens(input+output) per completed study, per attempt",
           "note": "探索性；不改变主判词（会话数饱和）",
           "pairs": pairs, "n_pairs": len(diffs), "n_v3_cheaper": cheaper,
           "p_one_sided": _perm_p(diffs) if diffs else 1.0,
           "all_same_direction": bool(diffs) and cheaper == len(diffs)}
    return doc


def main() -> int:
    doc = analyze()
    out = rsi_s2d_evidence_root() / "confirm" / "token_cost_r2.json"
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2, default=str))
    print(f"[{doc['status']}] 配对 {doc['n_pairs']}/6，v3 更省 {doc['n_v3_cheaper']}，"
          f"单侧 p={doc['p_one_sided']:.4f}")
    for p in doc["pairs"]:
        if p["complete"]:
            print(f"  {p['brief_id']}: v2={p['v2']['billable_tokens']} "
                  f"v3={p['v3']['billable_tokens']} diff={p['diff_billable']}")
    print(f"→ {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
