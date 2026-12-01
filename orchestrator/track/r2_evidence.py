"""R2 成本归因与 go/no-go 判定（纯函数；零 IO）。

R2 Track Plan §3 阶段 1/2 的代码化：

* 成本按**任务**归因：actor（全部尝试、失败会话不得剔除）+ 该任务的双审调用；
  LOCK/校准/公共预检费用不摊入单任务（由调用方单列，不进 ``items``）。
* 主指标二选一（LOCK 冻结，不看结果改条件）：
  - ``first_pass_rate``：首次尝试即 DONE 的比例；
  - ``cost_per_delivery``：每个有效交付的总 token 成本（含失败尝试与审查）。
* 判定顺序（§3 阶段 2）：
  1. D 集不足 / H 集未封存 / 参考预检不全 / 有未关闭仪器缺陷 → ``BLOCKED``；
  2. ``first_pass_rate < 1.0`` → ``HEADROOM_AVAILABLE``，主指标 ``first_pass_rate``；
  3. 全部首次通过，但 (≥2 项发生可避免的协议/流程重试) 或
     (≥2 项总成本 > 1.5 × 全部首次通过任务成本中位数) → ``HEADROOM_AVAILABLE``，
     主指标 ``cost_per_delivery``；
  4. 否则 ``SATURATED_NO_HEADROOM``，不开 proposer。

「可避免的协议/流程重试」= ``attempts > 1`` 且首次失败归因是 ``protocol`` 或
``instrument``（actor 自身能力失败不算可避免的流程重试，但它仍计入成本与分母）。
"""
from __future__ import annotations

import statistics
from typing import Any, Mapping, Sequence

SCHEMA_BASELINE = "simpraxis.rsi_r2.baseline_item.v1"
SCHEMA_SUMMARY = "simpraxis.rsi_r2.baseline_summary.v1"
SCHEMA_HEADROOM = "simpraxis.rsi_r2.headroom.v1"

FAILURE_CLASSES = ("actor", "instrument", "protocol", "supplier", "none")
#: 可避免的流程重试归因（不是 actor 能力失败）。
AVOIDABLE_CLASSES = ("protocol", "instrument")


def _int(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _num(v: Any) -> float:
    try:
        out = float(v)
    except (TypeError, ValueError):
        return 0.0
    return out if out == out else 0.0


def cost_of_task(item: Mapping[str, Any]) -> dict[str, Any]:
    """把一项 loop 结果折算为统一成本读数（token 为主，会话/墙钟为辅）。"""
    actor = item.get("actor_cost") or {}
    review = item.get("review_cost") or {}
    a_in = _int(actor.get("input_tokens"))
    a_out = _int(actor.get("output_tokens"))
    r_in = _int(review.get("input_tokens"))
    r_out = _int(review.get("output_tokens"))
    return {
        "sessions": _int(actor.get("sessions", item.get("sessions", 0))),
        "attempts": _int(item.get("attempts", 1)),
        "actor_input_tokens": a_in,
        "actor_output_tokens": a_out,
        "review_calls": _int(review.get("calls", 0)),
        "review_input_tokens": r_in,
        "review_output_tokens": r_out,
        "wall_s": round(_num(actor.get("wall_s")), 3),
        "token_cost": a_in + a_out + r_in + r_out,
    }


def normalize_item(item: Mapping[str, Any]) -> dict[str, Any]:
    """补齐 baseline item 的必需字段并做形状校验（问题以 ``problems`` 返回）。"""
    problems: "list[str]" = []
    for key in ("task_id", "first_attempt_state", "final_state", "attempts",
                "failure_class", "review", "independent_rerun", "leak_scan"):
        if key not in item:
            problems.append(f"MISSING:{key}")
    fa = str(item.get("first_attempt_state") or "")
    fin = str(item.get("final_state") or "")
    if fa not in ("DONE", "FAILED"):
        problems.append("FIRST_ATTEMPT_STATE_INVALID")
    if fin not in ("DONE", "FAILED"):
        problems.append("FINAL_STATE_INVALID")
    fc = str(item.get("failure_class") or "")
    if fc not in FAILURE_CLASSES:
        problems.append("FAILURE_CLASS_INVALID")
    rerun = item.get("independent_rerun") or {}
    if not isinstance(rerun, Mapping) or "ok" not in rerun:
        problems.append("RERUN_INVALID")
    elif not rerun.get("ok"):
        problems.append("RERUN_NOT_OK")
    out = {"schema": SCHEMA_BASELINE, "task_id": str(item.get("task_id") or ""),
           "first_attempt_state": fa, "final_state": fin,
           "attempts": _int(item.get("attempts", 1)),
           "first_failure": item.get("first_failure"),
           "failure_class": fc,
           "review": str(item.get("review") or ""),
           "independent_rerun": dict(rerun),
           "leak_scan": str(item.get("leak_scan") or ""),
           "instrument_defects": list(item.get("instrument_defects") or []),
           "cost": cost_of_task(item),
           "problems": problems}
    return out


def summarize_baseline(items: "Sequence[Mapping[str, Any]]") -> dict[str, Any]:
    """聚合读数：首次通过率、有效交付数、每交付成本、失败直方图。"""
    rows = [normalize_item(it) for it in items]
    valid = [r for r in rows if not r["problems"]]
    first_pass = [r for r in valid if r["first_attempt_state"] == "DONE"]
    accepted = [r for r in valid if r["final_state"] == "DONE"]
    total_tokens = sum(r["cost"]["token_cost"] for r in valid)
    total_sessions = sum(r["cost"]["sessions"] for r in valid)
    hist: "dict[str, int]" = {}
    for r in valid:
        if r["first_attempt_state"] == "FAILED":
            hist[r["failure_class"]] = hist.get(r["failure_class"], 0) + 1
    return {
        "schema": SCHEMA_SUMMARY,
        "n_tasks": len(rows), "n_valid": len(valid),
        "first_pass_count": len(first_pass),
        "accepted_count": len(accepted),
        "first_pass_rate": (len(first_pass) / len(valid)) if valid else 0.0,
        "total_token_cost": total_tokens,
        "total_sessions": total_sessions,
        "total_cost_per_accepted": (total_tokens / len(accepted)) if accepted else None,
        "failure_histogram": hist,
        "items": rows,
        "problems": [p for r in rows for p in r["problems"]],
    }


def analyze_headroom(*, d_ids: "Sequence[str]",
                     h_set: Mapping[str, Any],
                     baseline: Mapping[str, Any],
                     precheck_complete: bool,
                     open_instrument_defects: "Sequence[str]" = (),
                     required_slots: int = 5) -> dict[str, Any]:
    """§3 阶段 2 的 go/no-go（LOCK 冻结顺序；不许看结果改条件）。"""
    blockers: "list[str]" = []
    if len(set(d_ids)) < required_slots:
        blockers.append(f"D_SET_SIZE={len(set(d_ids))}/{required_slots}")
    if not h_set or not h_set.get("sealed"):
        blockers.append("H_SET_NOT_SEALED")
    elif h_set.get("problems"):
        blockers.append("H_SET_INVALID")
    if not precheck_complete:
        blockers.append("PRECHECK_INCOMPLETE")
    if open_instrument_defects:
        blockers.append("OPEN_INSTRUMENT_DEFECTS:" + ",".join(sorted(
            str(x) for x in open_instrument_defects)))
    if blockers:
        return {"schema": SCHEMA_HEADROOM, "verdict": "BLOCKED",
                "blockers": blockers, "primary_metric": None}

    all_items = list(baseline.get("items") or [])
    items = [r for r in all_items if not r.get("problems")]
    if not items:
        return {"schema": SCHEMA_HEADROOM, "verdict": "BLOCKED",
                "blockers": ["BASELINE_EMPTY"], "primary_metric": None}
    want = {str(t) for t in d_ids}
    have = {str(r.get("task_id")) for r in items}
    if have != want or len(items) != len(want):
        return {"schema": SCHEMA_HEADROOM, "verdict": "BLOCKED",
                "blockers": ["D_SET_COVERAGE:"
                             f"missing={sorted(want - have)},"
                             f"extra={sorted(have - want)},"
                             f"invalid={len(all_items) - len(items)}"],
                "primary_metric": None}
    first_pass = [r for r in items if r["first_attempt_state"] == "DONE"]
    rate = len(first_pass) / len(items)
    if rate < 1.0:
        return {"schema": SCHEMA_HEADROOM, "verdict": "HEADROOM_AVAILABLE",
                "primary_metric": "first_pass_rate", "first_pass_rate": rate,
                "blockers": [], "evidence": {"first_pass": len(first_pass),
                                             "n": len(items)}}

    costs = [r["cost"]["token_cost"] for r in first_pass]
    median = statistics.median(costs) if costs else 0.0
    avoidable = [r["task_id"] for r in items
                 if r["cost"]["attempts"] > 1
                 and r["failure_class"] in AVOIDABLE_CLASSES]
    costly = [r["task_id"] for r in items
              if median > 0 and r["cost"]["token_cost"] > 1.5 * median]
    if len(avoidable) >= 2 or len(costly) >= 2:
        return {"schema": SCHEMA_HEADROOM, "verdict": "HEADROOM_AVAILABLE",
                "primary_metric": "cost_per_delivery", "first_pass_rate": rate,
                "blockers": [], "evidence": {"median_cost": median,
                                             "avoidable_retries": avoidable,
                                             "costly_tasks": costly}}
    return {"schema": SCHEMA_HEADROOM, "verdict": "SATURATED_NO_HEADROOM",
            "primary_metric": None, "first_pass_rate": rate, "blockers": [],
            "evidence": {"median_cost": median, "avoidable_retries": avoidable,
                         "costly_tasks": costly}}
