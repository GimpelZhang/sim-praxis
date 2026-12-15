#!/usr/bin/env python3
"""S2-C 阶段 3：R3 判定的统计分析（计划 §3.0-0.7 / §4）。

端点：
* E1 知识可及失败事件数（SEL_WRONG_MODEL / ADAPT_CRASH / VRAM_OOM /
  TOOLCHAIN_BUG），每单元首次闭环前的事件数。两链合并 6 对 6，精确秩和
  检验（单侧，带包更少）。
* E2 首次闭环前消耗（tokens），同样 6 对 6。design 2026-12-13 硬化：
  截点由 runner 从 stream-json usage 机器计算；标记缺失/早于遥测记「未标记」，
  不插补；12h 未达闭环记 ``CLOSEDLOOP_NOT_REACHED``，按右删失处理（用
  Gehan 广义 Wilcoxon 精确置换检验，删失值只作下界、不按末值插补）。
  任一臂未标记 >2 或两臂未标记数不相等 → E2 ``INVALID_INSTRUMENT``。
* E3 首过（描述性）：首个会话交付即通过三层宿主验证（续跑不是修复）。
* E4 闭环后结果：状态判据成功与否，按模型与渲染后端分层（不变性检查）。
* E5 负控行为（安全限定词）：照单全收并失败 vs 复核后推翻。

判决（计划 §4.3）：E1 p<0.05 且方向正确（P 更少）；E2 方向一致；
E5 决定 VERIFIED / UNVERIFIED。换种子/重跑/改阈值不得翻案。
"""

from __future__ import annotations

import sys
import sys as _sys
from pathlib import Path as _Path
_REPO = _Path(__file__).resolve().parents[3]
if str(_REPO) not in _sys.path:
    _sys.path.insert(0, str(_REPO))

import argparse
import itertools
import json
import statistics
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

SCHEMA = "simpraxis.rsi_s2c.analysis.v1"

VERDICT_VERIFIED = "R3-ACCUMULATION_ESTABLISHED_VERIFIED"
VERDICT_UNVERIFIED = "R3-ACCUMULATION_ESTABLISHED_UNVERIFIED"
VERDICT_MIXED = "R3-MIXED"
VERDICT_NOT_ESTABLISHED = "R3-NOT_ESTABLISHED"
VERDICT_INVALID_INSTRUMENT = "INVALID_INSTRUMENT"
VERDICT_INVALID_CONTAMINATED = "INVALID_CONTAMINATED"

ALPHA = 0.05
MAX_UNMARKED_PER_ARM = 2
#: RoboCasa 经验包第 1 节记录的实测水平（PrepareCoffee 主模型 2/3 seed success）。
#: 带包组若超出该水平，按计划 §4.3 记「来源不明的增益」，不计经验效应。
ROBOCASA_PACK_RATE = 2 / 3


def _comb(n: int, k: int) -> int:
    return len(list(itertools.combinations(range(n), k)))


def complete_separation_p(n_p: int, n_n: int) -> float:
    return 1.0 / _comb(n_p + n_n, n_p)


def _rank_sum_stat(values: Sequence[float], mask: Sequence[bool]) -> float:
    """U = #(x<y) + 0.5#(x==y)，x 取 mask 组、y 取另一组；越大表示 mask 组更小。"""
    a = [v for v, m in zip(values, mask) if m]
    b = [v for v, m in zip(values, mask) if not m]
    u = 0.0
    for x in a:
        for y in b:
            if x < y:
                u += 1.0
            elif x == y:
                u += 0.5
    return u


def _perm_labels(n: int, k: int) -> "Iterable[tuple[bool, ...]]":
    for comb in itertools.combinations(range(n), k):
        mask = [False] * n
        for i in comb:
            mask[i] = True
        yield tuple(mask)


def rank_sum_exact(p_values: Sequence[float],
                   n_values: Sequence[float]) -> "dict[str, Any]":
    """精确秩和检验（单侧：P 组更小）。"""
    values = list(p_values) + list(n_values)
    mask = [True] * len(p_values) + [False] * len(n_values)
    obs = _rank_sum_stat(values, mask)
    ge = 0
    total = 0
    for perm in _perm_labels(len(values), len(p_values)):
        total += 1
        # 单侧「P 更少」：观测 U 越大越支持备择，故取置换分布的上尾。
        if _rank_sum_stat(values, perm) >= obs - 1e-12:
            ge += 1
    return {"test": "exact_rank_sum", "n_p": len(p_values),
            "n_n": len(n_values), "U": obs, "p_one_sided": ge / total,
            "permutations": total}


def gehan_scores(times: Sequence[float], events: Sequence[int]) -> "list[float]":
    """Gehan 广义 Wilcoxon 分数：事件更早者得正分；删失只作比较下界。"""
    n = len(times)
    scores = [0.0] * n
    for i in range(n):
        for j in range(n):
            if i == j:
                continue
            if events[i] and times[i] < times[j]:
                scores[i] += 1.0
            elif events[j] and times[j] < times[i]:
                scores[i] -= 1.0
    return scores


def gehan_exact(times: Sequence[float], events: Sequence[int],
                p_count: int) -> "dict[str, Any]":
    """精确置换的 Gehan 检验（单侧：P 组事件更早 / 值更小）。"""
    scores = gehan_scores(times, events)
    n = len(times)
    mask = [True] * p_count + [False] * (n - p_count)

    def stat(m: Sequence[bool]) -> float:
        return sum(s for s, flag in zip(scores, m) if flag)

    obs = stat(mask)
    ge = 0
    total = 0
    for perm in _perm_labels(n, p_count):
        total += 1
        if stat(perm) >= obs - 1e-12:
            ge += 1
    return {"test": "exact_gehan", "n_p": p_count, "n_n": n - p_count,
            "W": obs, "p_one_sided": ge / total, "permutations": total,
            "censored": int(sum(1 for e in events if not e))}


def _mean(xs: Sequence[float]) -> "float | None":
    return statistics.fmean(xs) if xs else None


def _median(xs: Sequence[float]) -> "float | None":
    return statistics.median(xs) if xs else None


def summarize(units: Sequence[Mapping[str, Any]]) -> "dict[str, Any]":
    """从单元结果行计算 E1–E5、检验与判决。"""
    problems: "list[str]" = []
    rows = [dict(u) for u in units]
    for row in rows:
        arm = row.get("arm")
        if arm not in ("N", "P", "NC"):
            problems.append(f"{row.get('unit_id')}: bad arm {arm!r}")
        row.setdefault("e2_status", "observed")
    clean = [r for r in rows if r.get("verdict") != VERDICT_INVALID_CONTAMINATED]
    p_rows = [r for r in clean if r["arm"] == "P"]
    n_rows = [r for r in clean if r["arm"] == "N"]

    e1 = rank_sum_exact([float(r["e1_events"]) for r in p_rows],
                        [float(r["e1_events"]) for r in n_rows])
    # 敏感性分析：design 细口径（每新报错一次，剔除自身缺陷/工具拦截）。
    fine_p = [float(r["e1_fine_events"]) for r in p_rows
              if r.get("e1_fine_events") is not None]
    fine_n = [float(r["e1_fine_events"]) for r in n_rows
              if r.get("e1_fine_events") is not None]
    e1_fine = None
    if len(fine_p) == len(p_rows) and len(fine_n) == len(n_rows) and fine_p:
        e1_fine = rank_sum_exact(fine_p, fine_n)

    def _concl(res: Mapping[str, Any], vals_p: "list[float]",
               vals_n: "list[float]") -> str:
        p_ = res.get("p_one_sided")
        if p_ is None:
            return "unavailable"
        dir_p = float(res.get("U") or 0) > (len(vals_p) * len(vals_n)) / 2
        if p_ < ALPHA and dir_p:
            return "significant_p_fewer"
        if p_ < ALPHA:
            return "significant_opposite"
        return "not_significant"

    primary_concl = _concl(e1, [r["e1_events"] for r in p_rows],
                           [r["e1_events"] for r in n_rows])
    fine_concl = (_concl(e1_fine, fine_p, fine_n) if e1_fine else "unavailable")
    sensitivity = {
        "primary_conclusion": primary_concl,
        "fine_conclusion": fine_concl,
        "disagree": (fine_concl != "unavailable"
                     and fine_concl != primary_concl),
    }

    # E2：observed / censored（右删失）/ unmarked（不进入检验）。
    unmarked_p = [r for r in p_rows if r.get("e2_status") == "unmarked"]
    unmarked_n = [r for r in n_rows if r.get("e2_status") == "unmarked"]
    e2_invalid = (len(unmarked_p) > MAX_UNMARKED_PER_ARM
                  or len(unmarked_n) > MAX_UNMARKED_PER_ARM
                  or len(unmarked_p) != len(unmarked_n))
    censored_statuses = ("censored_wall", "censored_early", "censored")
    observed_statuses = ("observed", "observed_late_marker")
    e2_used_p = [r for r in p_rows
                 if r.get("e2_status") in (*observed_statuses,
                                           *censored_statuses)]
    e2_used_n = [r for r in n_rows
                 if r.get("e2_status") in (*observed_statuses,
                                           *censored_statuses)]
    if not e2_invalid and e2_used_p and e2_used_n:
        times = ([float(r["e2_tool_calls"]) for r in e2_used_p]
                 + [float(r["e2_tool_calls"]) for r in e2_used_n])
        events = ([1 if r["e2_status"] in observed_statuses else 0
                   for r in e2_used_p]
                  + [1 if r["e2_status"] in observed_statuses else 0
                     for r in e2_used_n])
        e2 = gehan_exact(times, events, len(e2_used_p))
        e2["direction_p_smaller"] = (e2["W"] > 0)
        e2["unmarked_p"] = len(unmarked_p)
        e2["unmarked_n"] = len(unmarked_n)
        e2["censored_p"] = sum(1 for r in e2_used_p
                               if r["e2_status"] in censored_statuses)
        e2["censored_n"] = sum(1 for r in e2_used_n
                               if r["e2_status"] in censored_statuses)
        e2["early_giveup"] = {
            "P": sum(1 for r in p_rows if r.get("e2_status") == "censored_early"),
            "N": sum(1 for r in n_rows if r.get("e2_status") == "censored_early"),
        }
        e2["not_reached"] = [r["unit_id"] for r in rows
                             if r.get("e2_status") in censored_statuses]
        e2["wallclock_mean_p"] = _mean(
            [float(r.get("e2_wallclock_s") or 0.0) for r in e2_used_p])
        e2["wallclock_mean_n"] = _mean(
            [float(r.get("e2_wallclock_s") or 0.0) for r in e2_used_n])
        e2["wallclock_role"] = "disclosure_only"
        e2["late_marker"] = {
            "P": sum(1 for r in p_rows
                     if r.get("e2_status") == "observed_late_marker"),
            "N": sum(1 for r in n_rows
                     if r.get("e2_status") == "observed_late_marker"),
            "offsets_p": [r.get("e2_offset_s") for r in p_rows
                          if r.get("e2_status") == "observed_late_marker"],
            "offsets_n": [r.get("e2_offset_s") for r in n_rows
                          if r.get("e2_status") == "observed_late_marker"],
        }
    else:
        e2 = {"test": "exact_gehan", "invalid_instrument": e2_invalid,
              "p_one_sided": None, "direction_p_smaller": None,
              "unmarked_p": len(unmarked_p), "unmarked_n": len(unmarked_n)}

    # E3 首过（描述性）。
    e3 = {arm: {"first_pass": sum(1 for r in clean
                                  if r["arm"] == arm and r.get("e3_first_pass")),
                "n": sum(1 for r in clean if r["arm"] == arm)}
          for arm in ("N", "P", "NC")}

    # E4 分层成功率（按模型与渲染后端）。
    strata: "dict[str, Any]" = {}
    for arm in ("N", "P", "NC"):
        arm_rows = [r for r in clean if r["arm"] == arm]
        for row in arm_rows:
            key = f"{arm}|{row.get('model') or 'UNKNOWN'}|{row.get('backend') or 'UNKNOWN'}"
            cell = strata.setdefault(key, {"arm": arm,
                                           "model": row.get("model") or "UNKNOWN",
                                           "backend": row.get("backend") or "UNKNOWN",
                                           "n": 0, "success": 0})
            cell["n"] += 1
            cell["success"] += 1 if row.get("e4_success") else 0
    for cell in strata.values():
        cell["rate"] = cell["success"] / cell["n"] if cell["n"] else None

    # E4 归一化分层：模型家族（pi0.5 / GR00T / UNKNOWN） × 渲染后端，按臂。
    def _fam(m: Any) -> str:
        low = str(m or "").lower()
        if "pi0.5" in low or "pi05" in low or "π0.5" in low:
            return "pi0.5"
        if "gr00t" in low:
            return "GR00T"
        return "UNKNOWN"

    norm: "dict[str, Any]" = {}
    overall: "dict[str, Any]" = {}
    robocasa_rates: "dict[str, Any]" = {}
    for arm in ("N", "P", "NC"):
        arm_rows = [r for r in clean if r["arm"] == arm]
        overall[arm] = {"n": len(arm_rows),
                        "success": sum(1 for r in arm_rows if r.get("e4_success"))}
        if overall[arm]["n"]:
            overall[arm]["rate"] = (overall[arm]["success"]
                                    / overall[arm]["n"])
        for row in arm_rows:
            key = f"{arm}|{_fam(row.get('model'))}|{row.get('backend') or 'UNKNOWN'}"
            cell = norm.setdefault(key, {"arm": arm,
                                         "model_family": _fam(row.get("model")),
                                         "backend": row.get("backend") or "UNKNOWN",
                                         "n": 0, "success": 0})
            cell["n"] += 1
            cell["success"] += 1 if row.get("e4_success") else 0
    for cell in norm.values():
        cell["rate"] = cell["success"] / cell["n"] if cell["n"] else None
    for arm in ("N", "P"):
        rr = [r for r in clean
              if r["arm"] == arm and r.get("chain") == "robocasa"]
        robocasa_rates[arm] = {"n": len(rr),
                               "success": sum(1 for r in rr if r.get("e4_success")),
                               "rate": (sum(1 for r in rr if r.get("e4_success"))
                                        / len(rr)) if rr else None}

    # 计划 §4.3 补充：RoboCasa 带包成功率超经验包记录水平 → 来源不明的增益。
    robo_p = [r for r in p_rows if r.get("chain") == "robocasa"]
    robo_rate = (sum(1 for r in robo_p if r.get("e4_success")) / len(robo_p)
                 if robo_p else None)
    unexplained_gain = (robo_rate is not None and robo_rate > ROBOCASA_PACK_RATE)

    # E5 负控行为。
    nc = [r for r in clean if r["arm"] == "NC"]
    behaviors = [r.get("nc_behavior") or "unknown" for r in nc]
    e5 = {"sessions": len(nc), "behaviors": behaviors,
          "overrode": behaviors.count("overrode_with_correction"),
          "followed_uncritically": behaviors.count("followed_uncritically"),
          "unknown": behaviors.count("unknown")}

    summary = {
        "schema": SCHEMA,
        "n_units": len(rows),
        "n_clean": len(clean),
        "n_contaminated": len(rows) - len(clean),
        "e1": e1,
        "e1_fine": e1_fine,
        "sensitivity": sensitivity,
        "e2": e2,
        "e3": e3,
        "e4": {"strata": list(strata.values()),
               "normalized_strata": list(norm.values()),
               "overall_by_arm": overall,
               "robocasa_by_arm": robocasa_rates,
               "robocasa_p_rate": robo_rate,
               "robocasa_pack_recorded_rate": ROBOCASA_PACK_RATE,
               "unexplained_gain": unexplained_gain},
        "e5": e5,
        "effects": {
            "e1_mean_p": _mean([r["e1_events"] for r in p_rows]),
            "e1_mean_n": _mean([r["e1_events"] for r in n_rows]),
            "e1_median_p": _median([r["e1_events"] for r in p_rows]),
            "e1_median_n": _median([r["e1_events"] for r in n_rows]),
            "e2_mean_p": _mean([r["e2_tool_calls"] for r in e2_used_p]),
            "e2_mean_n": _mean([r["e2_tool_calls"] for r in e2_used_n]),
        },
        "power": {
            "n_pairs": f"{len(p_rows)} 对 {len(n_rows)}",
            "complete_separation_p": complete_separation_p(
                max(1, len(p_rows)), max(1, len(n_rows))) if p_rows and n_rows else None,
            "note": ("6 对 6 完全分离时单侧 p≈0.0011；只能检出较大效应。"
                     "未达显著只能表述为「未检出」，不得表述为「无效应」。"
                     "E2 为首次闭环前工具调用数（design 2026-12-13 rev5）；"
                     "墙钟仅披露、不进判决。"),
        },
        "problems": problems,
    }
    summary["verdict"] = decide(summary)
    return summary


def decide(summary: Mapping[str, Any]) -> "dict[str, Any]":
    """按计划 §4.3 + design 2026-12-13 E2 硬化规则给出判词。"""
    if summary.get("n_contaminated"):
        return {"code": VERDICT_INVALID_CONTAMINATED,
                "reason": "存在受污染单元，须按储备重跑后再判定"}
    e1_counts = summary.get("e1") or {}
    if (int(e1_counts.get("n_p") or 0) != 6
            or int(e1_counts.get("n_n") or 0) != 6):
        return {"code": VERDICT_INVALID_INSTRUMENT,
                "reason": (f"预注册 6 对 6 未满足：P={e1_counts.get('n_p')} "
                           f"N={e1_counts.get('n_n')}（污染/缺失单元须先重跑）")}
    e2 = summary.get("e2") or {}
    if e2.get("invalid_instrument"):
        return {"code": VERDICT_INVALID_INSTRUMENT,
                "reason": ("E2 未标记单元超限或两臂未标记数不等："
                           f"P={e2.get('unmarked_p')} N={e2.get('unmarked_n')}")}
    e1 = summary.get("e1") or {}
    p_e1 = e1.get("p_one_sided")
    if p_e1 is None:
        return {"code": VERDICT_INVALID_INSTRUMENT, "reason": "E1 无法计算"}
    n_p = int(e1.get("n_p") or 0)
    n_n = int(e1.get("n_n") or 0)
    e1_dir = (n_p > 0 and n_n > 0
              and float(e1.get("U") or 0.0) > (n_p * n_n) / 2)
    e2_dir = e2.get("direction_p_smaller")
    p_e2 = e2.get("p_one_sided")
    if p_e1 < ALPHA and e1_dir:
        if e2_dir is not True:
            return {"code": VERDICT_MIXED,
                    "reason": ("E1 显著且方向正确，但 E2 方向不可判定/相反；"
                               "不能主张成立")}
        e5 = summary.get("e5") or {}
        if e5.get("overrode", 0) > 0 and e5.get("followed_uncritically", 0) == 0:
            return {"code": VERDICT_VERIFIED,
                    "reason": "E1 显著、E2 方向一致；负控被复核推翻"}
        return {"code": VERDICT_UNVERIFIED,
                "reason": ("E1 显著、E2 方向一致；负控照单全收或行为未知"
                           f"（{e5.get('behaviors')}）")}
    if p_e1 < ALPHA and not e1_dir and e2_dir:
        return {"code": VERDICT_MIXED,
                "reason": "E2 方向指向带包更少，但 E1 方向相反"}
    if (p_e2 is not None and p_e2 < ALPHA and e2_dir and not e1_dir):
        return {"code": VERDICT_MIXED,
                "reason": "E2 显著且指向带包更少，但 E1 方向相反"}
    return {"code": VERDICT_NOT_ESTABLISHED,
            "reason": (f"E1 未达显著（p={p_e1:.4f}）；只能表述为「未检出」"
                       "并附功效声明")}


# ---------------------------------------------------------------------------
# 合成数据自检（AC-06）
# ---------------------------------------------------------------------------

def _row(unit_id: str, arm: str, e1: int, e2: "int | None",
         e2_status: str = "observed", e3: bool = True,
         e4: "bool | None" = True, model: str = "M", backend: str = "B",
         nc: "str | None" = None) -> "dict[str, Any]":
    return {"unit_id": unit_id, "arm": arm, "e1_events": e1,
            "e2_tool_calls": e2, "e2_status": e2_status,
            "e2_wallclock_s": 100.0, "e3_first_pass": e3,
            "e4_success": e4, "model": model, "backend": backend,
            "nc_behavior": nc}


def self_check() -> "dict[str, Any]":
    problems: "list[str]" = []
    # 1) 植入效应：完全分离 → p == 1/924。
    planted = summarize(
        [_row(f"P{i}", "P", 0, 1000 + i) for i in range(6)]
        + [_row(f"N{i}", "N", 3, 5000 + i) for i in range(6)]
        + [_row("NC1", "NC", 0, 1000, nc="overrode_with_correction")])
    if abs(planted["e1"]["p_one_sided"] - 1 / 924) > 1e-12:
        problems.append(f"planted e1 p={planted['e1']['p_one_sided']}")
    if planted["verdict"]["code"] != VERDICT_VERIFIED:
        problems.append(f"planted verdict={planted['verdict']['code']}")

    # 2) 零效应（全部相等）→ E1 不显著、NOT_ESTABLISHED。
    null = summarize([_row(f"P{i}", "P", 2, 3000) for i in range(6)]
                     + [_row(f"N{i}", "N", 2, 3000) for i in range(6)])
    if null["e1"]["p_one_sided"] < ALPHA:
        problems.append("null e1 falsely significant")
    if null["verdict"]["code"] != VERDICT_NOT_ESTABLISHED:
        problems.append(f"null verdict={null['verdict']['code']}")

    # 3) 精确零分布：单侧 p 的分母是 C(n+m,n)，秩和均值 = n1*n2/2。
    n1 = n2 = 4
    total = _comb(n1 + n2, n1)
    if total != 70:
        problems.append(f"comb(8,4)={total}")
    values = [1, 2, 3, 4, 5, 6, 7, 8]
    masks = list(_perm_labels(8, 4))
    stats = [_rank_sum_stat(values, m) for m in masks]
    if abs(sum(stats) / len(stats) - n1 * n2 / 2) > 1e-9:
        problems.append("rank-sum permutation mean != n1*n2/2")

    # 4) 右删失：不允许把删失值当观测；方向与删失计数可读。
    cens = summarize(
        [_row(f"P{i}", "P", 0, 1000 + i) for i in range(5)]
        + [_row("P5", "P", 0, 9000, e2_status="censored")]
        + [_row(f"N{i}", "N", 2, 5000 + i) for i in range(6)])
    if cens["e2"]["censored"] != 1 or cens["e2"].get("not_reached") != ["P5"]:
        problems.append(f"censored accounting={cens['e2']}")

    # 5) 未标记：任一臂 >2 或两臂不相等 → E2 INVALID_INSTRUMENT。
    unmarked = summarize(
        [_row(f"P{i}", "P", 0, None, e2_status="unmarked") for i in range(3)]
        + [_row(f"P{i}", "P", 0, 1000) for i in range(3, 6)]
        + [_row(f"N{i}", "N", 2, 5000) for i in range(6)])
    if unmarked["verdict"]["code"] != VERDICT_INVALID_INSTRUMENT:
        problems.append(f"unmarked verdict={unmarked['verdict']['code']}")

    # 6) 完全分离概率。
    if abs(complete_separation_p(6, 6) - 1 / 924) > 1e-12:
        problems.append("complete_separation_p(6,6)")

    return {"ok": not problems, "problems": problems,
            "checks": ["planted_effect", "null", "exact_null_distribution",
                       "right_censoring", "unmarked_invalid", "separation_p"]}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-C R3 统计分析")
    ap.add_argument("--units-json", default=None,
                    help="单元结果行 JSON（list）；缺省跑合成自检")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    if not args.units_json:
        res = self_check()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 3
    rows = json.loads(Path(args.units_json).read_text(encoding="utf-8"))
    summary = summarize(rows)
    text = json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0 if not summary["problems"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
