#!/usr/bin/env python3
"""RSI-S2D1 统计门（E1 口径 B，design 2026-12-16 冻结）。

分析单位 = 验证单元 u（20 个）；每臂每单元 2 试：
  y_u = 两试成功率均值 ∈ {0, 0.5, 1}
  d_u = y_child(u) − y_parent(u) ∈ {−1, −0.5, 0, 0.5, 1}
  T   = Σ_u d_u（±0.5 按幅度计入）
检验：单元级符号置换（sign-flip），H0: d_u 关于 0 对称；H1: 子代更优（单侧）。
精确枚举 2^k 个符号指派（k = d_u != 0 的单元数；等价于对每个非零 |d_u| 取 ±）。
双门槛：p < alpha(0.05) 且 单元级净翻转 #(d>0) − #(d<0) >= 2。
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from scripts.track.s2d1 import spec as S

_SCALE = 2  # d_u ∈ {−1,−0.5,0,0.5,1} → 整数 {−2,−1,0,1,2}


def unit_y(trial_successes: Sequence[bool]) -> float:
    """两试（或任意试次）成功率均值；返回 {0, 0.5, 1} 之一（两试）。"""
    vals = [1.0 if bool(x) else 0.0 for x in trial_successes]
    if not vals:
        raise ValueError("empty trial list")
    return sum(vals) / len(vals)


def outcomes_from_trials(per_unit_trials: Mapping[str, Sequence[bool]]) -> "dict[str, float]":
    return {u: unit_y(v) for u, v in per_unit_trials.items()}


def paired_diffs(parent: Mapping[str, float],
                 child: Mapping[str, float]) -> "dict[str, float]":
    keys = sorted(set(parent) & set(child))
    if set(parent) != set(child):
        raise ValueError(f"unit key mismatch: {sorted(set(parent) ^ set(child))}")
    return {u: round(float(child[u]) - float(parent[u]), 6) for u in keys}


def sign_flip_counts(weights_int: Sequence[int]) -> "dict[int, int]":
    """对每个非零权重取 ±，返回和值的精确计数分布（DP，2^k 指派精确）。"""
    counts: "dict[int, int]" = {0: 1}
    for w in weights_int:
        nxt: "dict[int, int]" = {}
        for s, c in counts.items():
            nxt[s + w] = nxt.get(s + w, 0) + c
            nxt[s - w] = nxt.get(s - w, 0) + c
        counts = nxt
    return counts


def sign_flip_p(diffs: Iterable[float]) -> float:
    """单侧精确符号置换 p = P(T' >= T_obs)（对 d_u 的符号做精确枚举）。"""
    ds = [float(x) for x in diffs]
    ints = []
    for d in ds:
        v = d * _SCALE
        if abs(v - round(v)) > 1e-9:
            raise ValueError(f"d_u not on 0.5 grid: {d}")
        iv = int(round(v))
        if iv != 0:
            ints.append(iv)
    t_obs = sum(ints)
    counts = sign_flip_counts([abs(w) for w in ints])
    total = sum(counts.values())
    ge = sum(c for s, c in counts.items() if s >= t_obs)
    return ge / total


def net_flip(diffs: Iterable[float]) -> int:
    ds = [float(x) for x in diffs]
    return sum(1 for d in ds if d > 1e-9) - sum(1 for d in ds if d < -1e-9)


def gate(parent_y: Mapping[str, float], child_y: Mapping[str, float],
         *, alpha: float = S.ALPHA,
         min_net_flip: int = S.MIN_NET_FLIP) -> "dict[str, Any]":
    diffs = paired_diffs(parent_y, child_y)
    vals = list(diffs.values())
    p = sign_flip_p(vals)
    nf = net_flip(vals)
    t_obs = sum(vals)
    improved = sorted(u for u, d in diffs.items() if d > 1e-9)
    worsened = sorted(u for u, d in diffs.items() if d < -1e-9)
    ties = sorted(u for u, d in diffs.items() if abs(d) <= 1e-9)
    k = sum(1 for d in vals if abs(d) > 1e-9)
    rate_parent = sum(parent_y.values()) / max(1, len(parent_y))
    rate_child = sum(child_y.values()) / max(1, len(child_y))
    return {
        "schema": "simpraxis.rsi_s2d1.stats_gate.v1",
        "n_units": len(diffs),
        "n_nonzero": k,
        "T": round(t_obs, 6),
        "p_one_sided": round(float(p), 10),
        "alpha": alpha,
        "net_flip": nf,
        "min_net_flip": min_net_flip,
        "improved_units": improved,
        "worsened_units": worsened,
        "tied_units": ties,
        "rate_parent": round(rate_parent, 6),
        "rate_child": round(rate_child, 6),
        "rate_diff": round(rate_child - rate_parent, 6),
        "p_ok": bool(p < alpha),
        "effect_ok": bool(nf >= min_net_flip),
        "inherit": bool(p < alpha and nf >= min_net_flip),
        "diffs": diffs,
    }


def e2_analysis(diffs: Mapping[str, float], cm: Mapping[str, str]
                ) -> "dict[str, Any]":
    """E2 机制集中度：C/M 仅覆盖 y_parent<1 已分类单元。

    cm: unit_id -> 'C' | 'M'（未分类单元不在映射内）。
    """
    unknown = set(cm) - set(diffs)
    if unknown:
        raise ValueError(f"classified units not in diffs: {sorted(unknown)}")
    c_units = sorted(u for u, lab in cm.items() if lab == "C")
    m_units = sorted(u for u, lab in cm.items() if lab == "M")
    net_c = round(sum(float(diffs[u]) for u in c_units), 6)
    net_m = round(sum(float(diffs[u]) for u in m_units), 6)
    other = sorted(set(diffs) - set(cm))
    other_net = round(sum(float(diffs[u]) for u in other), 6)
    signature = bool(net_c > 0 and net_c > net_m)
    return {
        "schema": "simpraxis.rsi_s2d1.e2.v1",
        "classified_units": len(cm),
        "c_units": c_units,
        "m_units": m_units,
        "unclassified_units": other,
        "net_flip_c": net_c,
        "net_flip_m": net_m,
        "net_flip_unclassified": other_net,
        "signature_holds": signature,
        "rule": S.E2_SIGNATURE_RULE,
        "per_unit": {u: {"class": cm.get(u), "d": round(float(diffs[u]), 6)}
                     for u in sorted(diffs)},
    }


# ---------------------------------------------------------------------------
# 合成正负控（AC-04）
# ---------------------------------------------------------------------------

def _synthetic(parent_y: Mapping[str, float], child_y: Mapping[str, float]) -> "dict[str, Any]":
    return gate(parent_y, child_y)


def self_check() -> "dict[str, Any]":
    """合成正负控（无效应不得继承；大效应必须继承；边界不误判）。"""
    n = 20
    units = [f"u{i:02d}" for i in range(n)]
    base = {u: (1.0 if i < 13 else 0.0) for i, u in enumerate(units)}
    cases: "dict[str, dict[str, Any]]" = {}

    # 负控 1：无效应（子代=父代）
    cases["null_null"] = {
        "res": _synthetic(base, dict(base)),
        "expect_inherit": False,
    }
    # 负控 2：子代更差（3 个 1→0）
    worse = dict(base)
    for u in units[:3]:
        worse[u] = 0.0
    cases["null_worse"] = {"res": _synthetic(base, worse), "expect_inherit": False}
    # 负控 3：4 个 0→1（净翻转 4 但 p=1/16=0.0625 >= 0.05）不得继承
    four = dict(base)
    fails = [u for u in units if base[u] == 0.0]
    for u in fails[:4]:
        four[u] = 1.0
    cases["border_four_flips"] = {"res": _synthetic(base, four), "expect_inherit": False}
    # 正控 1：5 个 0→1（p=1/32=0.03125）必须继承
    five = dict(base)
    for u in fails[:5]:
        five[u] = 1.0
    cases["positive_five_flips"] = {"res": _synthetic(base, five), "expect_inherit": True}
    # 正控 2：两试部分翻转：5 个 0→0.5（各 d=0.5, T=2.5, p=1/32）必须继承
    half = dict(base)
    for u in fails[:5]:
        half[u] = 0.5
    cases["positive_five_half_flips"] = {
        "res": _synthetic(base, half), "expect_inherit": True}
    # 正控 3：4 个 0→1 + 1 个 0→0.5：k=5 全正，T=4.5，p=1/32，必须继承
    mix = dict(base)
    for u in fails[:4]:
        mix[u] = 1.0
    mix[fails[4]] = 0.5
    cases["positive_4full_1half"] = {"res": _synthetic(base, mix), "expect_inherit": True}
    # 负控 4：正负混合但 p 不显著（2 正 1 负）不得继承
    mixed = dict(base)
    mixed[fails[0]] = 1.0
    mixed[fails[1]] = 1.0
    mixed[units[0]] = 0.0
    cases["null_mixed_small"] = {"res": _synthetic(base, mixed), "expect_inherit": False}

    problems: "list[str]" = []
    summary = {}
    for name, c in cases.items():
        res = c["res"]
        got = bool(res["inherit"])
        ok = got == bool(c["expect_inherit"])
        summary[name] = {
            "inherit": got, "expect": bool(c["expect_inherit"]),
            "p": res["p_one_sided"], "net_flip": res["net_flip"], "ok": ok,
        }
        if not ok:
            problems.append(f"{name}: inherit={got} expect={c['expect_inherit']}")
    # 精确枚举自检：对 k=5 全正，p 必为 1/32
    if abs(cases["positive_five_flips"]["res"]["p_one_sided"] - 1 / 32) > 1e-12:
        problems.append("exact p for 5 flips != 1/32")
    if abs(cases["border_four_flips"]["res"]["p_one_sided"] - 1 / 16) > 1e-12:
        problems.append("exact p for 4 flips != 1/16")
    return {"ok": not problems, "problems": problems, "cases": summary,
            "policy": S.PERMUTATION_POLICY}


def e2_self_check() -> "dict[str, Any]":
    """E2 规则合成自检。"""
    diffs = {"c1": 1.0, "c2": 1.0, "c3": 0.5, "m1": 0.5, "n1": 0.0}
    cm = {"c1": "C", "c2": "C", "c3": "C", "m1": "M"}
    r = e2_analysis(diffs, cm)
    ok1 = r["net_flip_c"] == 2.5 and r["net_flip_m"] == 0.5 and r["signature_holds"]
    diffs2 = {"c1": 0.5, "m1": 0.5, "m2": 1.0}
    cm2 = {"c1": "C", "m1": "M", "m2": "M"}
    r2 = e2_analysis(diffs2, cm2)
    ok2 = (not r2["signature_holds"])
    diffs3 = {"c1": 1.0, "m1": 1.0}
    r3 = e2_analysis(diffs3, {"c1": "C", "m1": "M"})
    ok3 = (not r3["signature_holds"])  # 1 > 1 false
    problems = [] if ok1 and ok2 and ok3 else ["e2 rule check failed"]
    return {"ok": not problems, "problems": problems,
            "case1": r, "case2": r2, "case3": r3}
