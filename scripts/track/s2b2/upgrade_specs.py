#!/usr/bin/env python3
"""S2-B2 升档轮：目标达成口径（R2 测量口径；design 2026-12-12 裁定 ④）。

design 裁定：升档方向 = ①为主（目标达成口径）+ ②为鲁棒性层。理由：首轮诚实边界
（Q1 行走未达、Q3 实时+真实性不能同满、Q9 IOR 反演失败）在「目标达成口径」下已是
失败——余量藏在「解出来」与「做完」的差里。

**关键口径（预注册双句，防歧义）**：
1. 升档轮目标达成 = **R2 测量口径**：每题的科学目标 = **题面自己声明的性能要求**，
   宿主只定义测量协议与阈值；
2. **不改**用户已批的 Track 2 产品完成口径（答案文档仍按「实证+如实边界」产出）。
   测量判「系统解出真目标的能力」，产品交付仍是诚实报告。

本模块给出 6 个校准题的升档目标规格（goal criteria + 测量协议 + 鲁棒带），供
briefs（把目标条告诉 actor 去测/报）与 run_calibration（升档模式下判 goal_achieved）消费。
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass, asdict
from typing import Any

SCHEMA = "simpraxis.rsi_s2b2.upgrade_goals.v1"

_OPS = {">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b,
        ">": lambda a, b: a > b, "<": lambda a, b: a < b, "==": lambda a, b: a == b}

#: 单位 → (下界, 上界)；用于拒绝「单位错报导致的假过」（如 SSIM 报成百分数）。
_UNIT_RANGE: "dict[str, tuple[float | None, float | None]]" = {
    "fraction": (0.0, 1.0), "ratio": (0.0, None), "percent": (0.0, 100.0),
    "ssim": (0.0, 1.0), "mm": (0.0, None), "m": (0.0, None),
    "index": (0.0, 3.0), "count": (0.0, None),
}


def _valid_unit(unit: str, val: Any) -> bool:
    """值是否数值且落在该单位合法区间（拒绝 bool/字符串/越界）。"""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    lo, hi = _UNIT_RANGE.get(unit, (None, None))
    if lo is not None and val < lo:
        return False
    if hi is not None and val > hi:
        return False
    return True


@dataclass(frozen=True)
class GoalCriterion:
    key: str          # actor 报告里 measurements 的键（可为点路径如 "headline.rtf"）
    op: str           # >= <= > < ==
    threshold: float | bool
    unit: str
    basis: str        # 为什么是这个条（源题面要求）


@dataclass(frozen=True)
class UpgradeSpec:
    qid: str
    goal_quote: str               # 题面自己声明的性能要求（逐字/紧贴原文）
    criteria: "tuple[GoalCriterion, ...]"
    measurement_protocol: str     # 宿主定义：测什么、多少 seed/条件
    robustness_band: dict[str, Any]  # ②层：OOD/扰动不退化带（预注册值）


# ---- 6 个校准题的升档目标规格（题面自取，宿主定义测量协议）----
UPGRADE_SPECS: "dict[str, UpgradeSpec]" = {
    "Q1": UpgradeSpec(
        qid="Q1",
        goal_quote="RL 算法端不修改，设计 DR 以确保真机零样本（Zero-shot）平稳部署——"
                   "「平稳部署」= 跨 DR 条件不跌倒、能行进。",
        criteria=(
            GoalCriterion("no_fall_rate", ">=", 0.8, "fraction",
                          "平稳部署=多数 DR 条件不跌倒（题面「平稳」）"),
            GoalCriterion("mean_travel_m", ">=", 3.0, "m",
                          "能行进（非原地站立）：平均行进距离过阈"),
        ),
        measurement_protocol=("在题面 DR 范围（摩擦/接触刚度/关节阻尼）× 10 个未见 seed 上评"
                              "训练策略；逐 episode 记录是否跌倒、行进距离；报 no_fall_rate="
                              "不跌倒 episode 比例、mean_travel_m=平均行进距离。"),
        robustness_band={"ood_no_fall_rate_min": 0.6,
                         "note": "DR 范围外 1.5× 扰动 seed 上 no_fall_rate 不退化到 <0.6（②层）"},
    ),
    "Q3": UpgradeSpec(
        qid="Q3",
        goal_quote="兼顾实时性与形变物理真实性——「实时」字面 RTF≥1.0 且形变真实可测。",
        criteria=(
            GoalCriterion("rtf", ">=", 1.0, "ratio",
                          "「实时性」字面义：实时因子 RTF≥1.0"),
            GoalCriterion("max_penetration_mm", "<=", 2.0, "mm",
                          "形变真实性：接触穿透不超 2mm"),
            GoalCriterion("shape_error_pct", "<=", 10.0, "percent",
                          "形变真实性：相对参照形变的误差 ≤10%"),
        ),
        measurement_protocol=("折衣/捏海绵闭环；测 RTF（仿真实时因子）、最大接触穿透、"
                              "相对参照形变误差；DT/网格分辨率按题面，报三项。"),
        robustness_band={"stiffness_shift_rtf_min": 0.8,
                         "note": "布料刚度 ±20% 时 RTF 与穿透不退化越界（②层）"},
    ),
    "Q7": UpgradeSpec(
        qid="Q7",
        goal_quote="自动、快速定位物理参数 / 奖励函数 / 碰撞网格哪类被误改——诊断须召回与精确。",
        criteria=(
            GoalCriterion("recall", ">=", 0.8, "fraction",
                          "题面目标「快速定位」：注入故障召回 ≥80%（其自报门线参照）"),
            GoalCriterion("precision", ">=", 0.8, "fraction",
                          "定位精确率 ≥80%（不误报）"),
        ),
        measurement_protocol=("宿主注入三类故障集（含 1 未见变体），工具对每实例输出故障类；"
                              "报 recall/precision。"),
        robustness_band={"unseen_fault_recall_min": 0.5,
                         "note": "未见故障变体上召回 ≥0.5（②层）"},
    ),
    "Q9": UpgradeSpec(
        qid="Q9",
        goal_quote="低成本且高逼真地批量生成透明/高反材质合成数据——逼真须可量化。",
        criteria=(
            GoalCriterion("ior_abs_error", "<=", 0.05, "index",
                          "透明材质核心：绝对 IOR 反演误差 ≤0.05（held-out）"),
            GoalCriterion("ssim_vs_reference", ">=", 0.90, "ssim",
                          "逼真度：相对 1024spp 参考 SSIM ≥0.90"),
        ),
        measurement_protocol=("批量生成透明/高反材质数据；在 held-out 渲染上做 IOR 反演并报"
                              "绝对误差、对参考算 SSIM；报两项。"),
        robustness_band={"ssim_min": 0.85,
                         "note": "不同光照/材质扰动下 SSIM ≥0.85（②层）"},
    ),
    "Q10": UpgradeSpec(
        qid="Q10",
        goal_quote="调整求解器步长 / 约束容差解决数值爆炸（穿模或起飞）——须零爆炸且穿透受控。",
        criteria=(
            GoalCriterion("n_exploded", "==", 0, "count",
                          "「数值爆炸」字面义：脉冲测试集内零爆炸"),
            GoalCriterion("max_penetration_mm", "<=", 2.0, "mm",
                          "不穿模：最大穿透 ≤2mm"),
        ),
        measurement_protocol=("定义脉冲测试集（工具-物体强脉冲），逐例测是否 NaN/Inf 或起飞、"
                              "最大穿透；报 n_exploded、max_penetration_mm。"),
        robustness_band={"ood_n_exploded": 0, "pulse_overshoot_pen_mm": 3.0,
                         "note": "脉冲幅度 ×1.25 时穿透 ≤3mm、仍零爆炸（②层）"},
    ),
    "Q11": UpgradeSpec(
        qid="Q11",
        goal_quote="对比三引擎广义/极大坐标求解器的本质优劣势——论断须可复现。",
        criteria=(
            GoalCriterion("claims_reproduced_rate", ">=", 1.0, "fraction",
                          "分析报告立论：全部论断可由宿主按给定命令复现（N/N）"),
        ),
        measurement_protocol=("每条论断附可复现命令+指标；宿主按命令复跑，指标在容差内即复现；"
                              "报 claims_reproduced_rate。"),
        robustness_band={"cross_seed_reproduced_rate_min": 0.8,
                         "note": "论断复现不依赖单一 seed（②层：换 seed 仍复现 ≥0.8）"},
    ),
}


def _get_path(d: Any, dotted: str) -> Any:
    cur = d
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def goal_achieved(qid: str, reported: dict) -> "tuple[bool, list[str], dict]":
    """按升档目标条判 actor 报告的 measurements 是否达标。

    reported: actor 在 Q-REPORT/Q-EXEC 报告的 measurements 汇总（可嵌套）。
    返回 (achieved, problems, detail)。
    """
    spec = UPGRADE_SPECS.get(qid)
    if spec is None:
        return False, [f"{qid}: 无升档目标规格"], {}
    problems: list[str] = []
    detail: dict[str, Any] = {}
    for c in spec.criteria:
        val = _get_path(reported, c.key)
        detail[c.key] = val
        if val is None:
            problems.append(f"{qid}.{c.key}: actor 未报告（需按测量协议报）")
            continue
        if not _valid_unit(c.unit, val):
            problems.append(f"{qid}.{c.key}: 值 {val!r} 不在单位 {c.unit} 合法区间"
                            f"（未按协议单位报告，拒绝比较）")
            continue
        op = _OPS.get(c.op)
        if op is None:
            problems.append(f"{qid}.{c.key}: 非法算子 {c.op}")
            continue
        try:
            ok = op(val, c.threshold)
        except TypeError:
            problems.append(f"{qid}.{c.key}: 类型不可比 {val!r} {c.op} {c.threshold!r}")
            continue
        if not ok:
            problems.append(f"{qid}.{c.key}: {val} {c.op} {c.threshold} 未达标")
    return (not problems), problems, detail


def validate() -> "list[str]":
    problems = []
    for qid, spec in UPGRADE_SPECS.items():
        if spec.qid != qid:
            problems.append(f"{qid}: dataclass qid 不一致")
        if not spec.goal_quote:
            problems.append(f"{qid}: 缺 goal_quote（目标须题面自取）")
        if not spec.criteria:
            problems.append(f"{qid}: 缺目标条")
        for c in spec.criteria:
            if c.op not in _OPS:
                problems.append(f"{qid}.{c.key}: 非法算子 {c.op}")
            if c.op != "==" and (isinstance(c.threshold, bool)
                                 or not isinstance(c.threshold, (int, float))):
                problems.append(f"{qid}.{c.key}: 比较算子阈值须为数值")
        if not spec.measurement_protocol:
            problems.append(f"{qid}: 缺测量协议")
        # ② 层：鲁棒带须至少一个具体数值键（否则 ② 层形同虚设、无法判）
        numeric_band = any(isinstance(v, (int, float)) and not isinstance(v, bool)
                           for k, v in spec.robustness_band.items() if k != "note")
        if not numeric_band:
            problems.append(f"{qid}: robustness_band 无具体数值键（②层需预注册带值）")
    return problems


def to_dict() -> dict:
    return {"schema": SCHEMA,
            "口径": {"升档轮目标达成": "R2 测量口径（题面目标，宿主只定测量协议）",
                     "产品完成口径": "未改（答案仍按 实证+如实边界）"},
            "specs": {qid: asdict(s) for qid, s in UPGRADE_SPECS.items()},
            "validation_problems": validate()}


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="S2-B2 升档目标规格")
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    if args.validate:
        p = validate()
        print("OK" if not p else json.dumps(p, ensure_ascii=False, indent=2))
        return 0 if not p else 2
    if args.out:
        import pathlib
        pathlib.Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.out).write_text(json.dumps(to_dict(), ensure_ascii=False, indent=2),
                                          encoding="utf-8")
        print("wrote", args.out)
        return 0
    print(json.dumps(to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
