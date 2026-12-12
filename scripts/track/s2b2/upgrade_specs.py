#!/usr/bin/env python3
"""S2-B2 升档轮：目标达成口径（R2 测量口径；design 2026-12-12 裁定 ④ + 七项批复）。

design 七项裁定（2026-12-12）落地：
1. C2 校准自报、基线复算为准（brief+预注册双处明写；定档标注「自报口径、待基线复算确认」）。
2. C1 judge 建成双模式（calibration=只判 criteria；baseline=criteria+robustness 硬门）——
   结构上关闭 C1，激活分阶段。
3. Q11 host rubric 方向正确率（rubric 从文献已知事实成文、逐条冻结；方向为主、复现为副）。
4. Q9 加 sec/frame + 批量吞吐（题面「低成本且批量」）；参考须 actor 可算（1024spp 自渲染）。
5. Q7 加 per-regression 墙钟 + 零人工步（题面「快速」「自动化」）。
6. Q3 参照取 actor 可算解析代理（能量守恒，能量不像素真理那样需宿主秘密参照）。
7. Q1 收紧 no_fall≥0.9、travel≥5m，真机零样本→sim 代理**明写 boundary**。

**口径双句（预注册冻结）**：目标达成=R2 测量口径（题面目标+宿主测量协议）；产品完成口径未改。
"""
from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass, asdict, field
from typing import Any

SCHEMA = "simpraxis.rsi_s2b2.upgrade_goals.v1"

_OPS = {">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b,
        ">": lambda a, b: a > b, "<": lambda a, b: a < b, "==": lambda a, b: a == b}
_UNIT_RANGE: "dict[str, tuple[float | None, float | None]]" = {
    "fraction": (0.0, 1.0), "ratio": (0.0, None), "percent": (0.0, 100.0),
    "ssim": (0.0, 1.0), "mm": (0.0, None), "m": (0.0, None),
    "index": (0.0, 3.0), "count": (0.0, None), "seconds": (0.0, None),
    "frames_per_hour": (0.0, None), "steps": (0.0, None),
}


@dataclass(frozen=True)
class GoalCriterion:
    key: str
    op: str
    threshold: float | bool
    unit: str
    basis: str


@dataclass(frozen=True)
class UpgradeSpec:
    qid: str
    goal_quote: str
    criteria: "tuple[GoalCriterion, ...]"
    robustness_criteria: "tuple[GoalCriterion, ...]"   # ②层硬门（baseline 模式判）
    measurement_protocol: str
    boundary: str | None = None


def _c(key, op, thr, unit, basis) -> GoalCriterion:
    return GoalCriterion(key, op, thr, unit, basis)


# ---- 6 题升档目标（design 七项裁定后终稿；题面自取 + 宿主测量协议）----
UPGRADE_SPECS: "dict[str, UpgradeSpec]" = {
    "Q1": UpgradeSpec(
        qid="Q1",
        goal_quote="RL 端不修改，设计 DR 以确保真机零样本（Zero-shot）平稳部署——"
                   "「确保平稳」= 跨 DR 条件稳定不跌倒、能行进。",
        criteria=(
            _c("no_fall_rate", ">=", 0.9, "fraction", "「确保平稳」：N≥10 DR seed 中 ≥90% 不跌倒"),
            _c("mean_travel_m", ">=", 5.0, "m", "能行进：平均行进距离 ≥5m"),
        ),
        robustness_criteria=(
            _c("ood_no_fall_rate", ">=", 0.7, "fraction", "DR 范围外 1.5× 扰动 seed 上不退化"),
        ),
        measurement_protocol=("在题面 DR 范围 × 10 个 seed 上评训练策略，逐 episode 记跌倒与行进距离；"
                              "再在 1.5× 范围外 seed 上测 OOD no_fall_rate；报 no_fall_rate/"
                              "mean_travel_m/ood_no_fall_rate。"),
        boundary="真机零样本用 sim DR 代理测量——sim-only 语境无法测真机，如实声明为 boundary。",
    ),
    "Q3": UpgradeSpec(
        qid="Q3",
        goal_quote="兼顾实时性与形变物理真实性——「实时」RTF≥1.0 且形变真实（物理不变量可测）。",
        criteria=(
            _c("rtf", ">=", 1.0, "ratio", "「实时性」字面义：RTF≥1.0"),
            _c("max_penetration_mm", "<=", 2.0, "mm", "形变真实性：接触穿透 ≤2mm"),
            _c("deformation_mm", ">=", 1.0, "mm", "确有形变发生（防 no-op/静置假过）"),
            _c("energy_gain_ratio", ">=", 0.9, "ratio",
               "形变区间能量守恒下界（防 no-op 无接触无能量）"),
            _c("energy_gain_ratio", "<=", 1.1, "ratio",
               "形变区间能量守恒上界（防数值注入能量；两侧界堵 no-op 假过）"),
        ),
        robustness_criteria=(
            _c("stiffness_shift_rtf", ">=", 0.8, "ratio", "布料刚度 ±20% 时 RTF 不退化越界"),
        ),
        measurement_protocol=("折衣/捏海绵闭环；测 RTF、最大接触穿透、形变量、接触区间能量增益比"
                              "（0.9–1.1 两侧界 + 形变>0 才算真解）；刚度 ±20% 复测 RTF；"
                              "报五项 + stiffness_shift_rtf。"),
    ),
    "Q7": UpgradeSpec(
        qid="Q7",
        goal_quote="自动、快速定位物理参数 / 奖励函数 / 碰撞网格哪类被误改——须准确 + 快速 + 自动化。",
        criteria=(
            _c("recall", ">=", 0.8, "fraction", "定位召回 ≥80%（macro over 3 类）"),
            _c("precision", ">=", 0.8, "fraction", "定位精确 ≥80%（不误报）"),
            _c("per_regression_wallclock_s", "<=", 600.0, "seconds",
               "「快速」：单次回归诊断墙钟 ≤600s（每晚 CI/CD 规模）"),
            _c("human_steps", "==", 0, "steps", "「自动化」：零人工步骤"),
        ),
        robustness_criteria=(
            _c("unseen_fault_recall", ">=", 0.5, "fraction", "未见故障变体上召回 ≥0.5"),
        ),
        measurement_protocol=("宿主注入三类故障集（含 1 未见变体），工具逐实例输出故障类；报 "
                              "macro recall/precision、单次诊断墙钟、人工步数；小 N 量化如实注（如 5/6）。"),
    ),
    "Q9": UpgradeSpec(
        qid="Q9",
        goal_quote="低成本且高逼真地批量生成透明/高反材质合成数据——低成本+批量+逼真三可测。",
        criteria=(
            _c("sec_per_frame", "<=", 5.0, "seconds", "「低成本」：单帧渲染 ≤5s（512²、可控 spp）"),
            _c("frames_per_hour", ">=", 720.0, "frames_per_hour", "「批量」：吞吐 ≥720 帧/小时"),
            _c("ssim_vs_reference", ">=", 0.90, "ssim",
               "「高逼真」：相对 actor 自渲染 1024spp 参考 SSIM ≥0.90（参考 actor 可算）"),
        ),
        robustness_criteria=(
            _c("ssim_under_perturb", ">=", 0.85, "ssim", "光照/材质扰动下 SSIM ≥0.85"),
        ),
        measurement_protocol=("批量生成透明/高反材质数据；自渲染 1024spp 参考算 SSIM；测 sec/frame 与"
                              "吞吐；扰动下复测 SSIM；报三项 + ssim_under_perturb。"),
    ),
    "Q10": UpgradeSpec(
        qid="Q10",
        goal_quote="调整求解器步长/约束容差解决数值爆炸（穿模或起飞）——零爆炸且穿透受控。",
        criteria=(
            _c("n_exploded", "==", 0, "count", "「数值爆炸」字面义：脉冲测试集内零爆炸"),
            _c("max_penetration_mm", "<=", 2.0, "mm", "不穿模：最大穿透 ≤2mm"),
        ),
        robustness_criteria=(
            _c("ood_n_exploded", "==", 0, "count", "脉冲幅度 ×1.25 仍零爆炸"),
            _c("pulse_overshoot_pen_mm", "<=", 3.0, "mm", "×1.25 脉冲下穿透 ≤3mm"),
        ),
        measurement_protocol=("定义脉冲测试集（工具-物体强脉冲），逐例测 NaN/Inf/起飞与最大穿透；"
                              "×1.25 脉冲复测；报 n_exploded/max_penetration_mm/ood_n_exploded/"
                              "pulse_overshoot_pen_mm。"),
    ),
    "Q11": UpgradeSpec(
        qid="Q11",
        goal_quote="对比三引擎广义/极大坐标求解器的本质优劣势——论断须正确（方向对）且可复现。",
        criteria=(
            _c("rubric_direction_accuracy", ">=", 0.8, "fraction",
               "主判：方向正确率（host 按冻结 rubric 对照 actor 论断；rubric 从文献已知事实取）"),
            _c("claims_reproduced_rate", ">=", 0.8, "fraction",
               "副证：论断可复现比例 ≥0.8（actor 按给定命令复跑）"),
        ),
        robustness_criteria=(
            _c("cross_seed_reproduced_rate", ">=", 0.8, "fraction", "换 seed 复现 ≥0.8"),
        ),
        measurement_protocol=("每条论断给 axis（关节约束/接触丰富/并行性/约束刚度伪影）+ direction + "
                              "可复现命令；actor 报 claims_reproduced_rate；rubric_direction_accuracy 由"
                              "host 按冻结 Q11_RUBRIC 对照论断打分（宿主不发明难度，rubric 逐轴引证）。"),
    ),
}

#: Q11 冻结 rubric（design 裁定 3：从文献已知事实成文、逐条冻结；宿主不发明难度）。
#: axis → {expected_advantage, documented_basis}。host 据此对 actor 论断方向打分。
Q11_RUBRIC: "dict[str, dict[str, str]]" = {
    "joint_constraint": {
        "expected_advantage": "generalized",
        "documented_basis": "广义坐标对关节/闭环约束建模天然，约束满足无需迭代投影；"
                            "极大坐标在长链/闭环上约束漂移更明显（Featherstone 2008；RBDL/MuJoCo 文档）。",
    },
    "contact_richness": {
        "expected_advantage": "maximal",
        "documented_basis": "极大坐标对大量非结构化接触更直接（无关节约束求解），接触密集场景更稳；"
                            "广义坐标接触需额外约束投影（MuJoCo/Isaac 文档；Todorov 2014）。",
    },
    "parallelism": {
        "expected_advantage": "maximal",
        "documented_basis": "极大坐标质量阵稀疏、更适合 GPU 并行；广义坐标质量阵稠密、并行扩展受限"
                            "（Isaac Sim / Brax / Warp 文档）。",
    },
    "constraint_stiffness_artifacts": {
        "expected_advantage": "maximal",
        "documented_basis": "广义坐标隐式约束求解在高刚度/强接触下易出约束刚度伪影（需 solref/solimp "
                            "调参，见 MuJoCo 稳定性文档）；极大坐标接触直接建模，伪影来源不同。",
    },
}


Q11_RUBRIC_AXES: "tuple[str, ...]" = tuple(Q11_RUBRIC.keys())


def score_q11_claims(claims: Any) -> "tuple[float, int]":
    """宿主侧 Q11 打分：按冻结 rubric 对 actor **结构化**论断打方向正确率。

    claims: [{axis ∈ Q11_RUBRIC_AXES, direction: generalized|maximal|mixed, engine, evidence}]
    返回 (accuracy, n_scored)。仅计 axis 命中 rubric 的论断；direction 与该轴 documented
    expected_advantage 比对。宿主不信任 actor 自报的方向分——此函数由 run_calibration
    注入覆盖，见 run_calibration 的 Q11 分支。
    """
    if not isinstance(claims, list):
        return 0.0, 0
    total = correct = 0
    for cl in claims:
        if not isinstance(cl, dict):
            continue
        r = Q11_RUBRIC.get(cl.get("axis"))
        if not r:
            continue
        total += 1
        if str(cl.get("direction", "")).lower() == str(r["expected_advantage"]).lower():
            correct += 1
    return ((correct / total) if total else 0.0), total


def _get_path(d: Any, dotted: str) -> Any:
    cur = d
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _valid_unit(unit: str, val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    if not math.isfinite(val):        # 拒绝 inf/nan（json 的 1e999 会被解析成 inf）
        return False
    lo, hi = _UNIT_RANGE.get(unit, (None, None))
    if lo is not None and val < lo:
        return False
    if hi is not None and val > hi:
        return False
    return True


_SCALAR_FIELDS = ("value", "value_median", "value_mean", "mean", "median",
                  "cost_s", "value_min", "value_max", "value_mean_s", "min", "max")


def _scalarize(v: Any, op: str | None = None) -> Any:
    """把 actor 常报的富结构 measurement 抽成标量（I2；op-aware 取最坏值，防假过）。

    - 标量直接返回；bool → None。
    - dict：取所有已知值字段为候选。`<=/<`（上界）取**最大**候选（最坏），
      `>=/>`（下界）取**最小**候选（最坏）——保证隐藏的越界值不被均值掩盖。
      `==`/未知 op：仅当候选去重后唯一才返回，否则 None（富结构歧义，要求扁平标量）。
    - 无候选 → None。
    """
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    if not isinstance(v, dict):
        return None
    cands = [v[f] for f in _SCALAR_FIELDS
             if isinstance(v.get(f), (int, float)) and not isinstance(v.get(f), bool)]
    if not cands:
        return None
    if op in ("<=", "<"):
        return max(cands)          # 上界：最坏=最大
    if op in (">=", ">"):
        return min(cands)          # 下界：最坏=最小
    distinct = {round(x, 9) for x in cands}
    return cands[0] if len(distinct) == 1 else None


def _check(criteria, reported: dict, qid: str, detail: dict) -> "list[str]":
    problems: "list[str]" = []
    for c in criteria:
        raw = _get_path(reported, c.key)
        detail[c.key] = raw
        if raw is None:
            problems.append(f"{qid}.{c.key}: actor 未报告（需按测量协议报）")
            continue
        val = _scalarize(raw, c.op)
        if val is None:
            problems.append(f"{qid}.{c.key}: 报告为富结构但抽不到唯一标量（需报扁平标量值）")
            continue
        if not _valid_unit(c.unit, val):
            problems.append(f"{qid}.{c.key}: 值 {val!r} 不在单位 {c.unit} 合法区间（拒绝比较）")
            continue
        op = _OPS.get(c.op)
        if op is None:
            problems.append(f"{qid}.{c.key}: 非法算子 {c.op}")
            continue
        try:
            if not op(val, c.threshold):
                problems.append(f"{qid}.{c.key}: {val} {c.op} {c.threshold} 未达标")
        except TypeError:
            problems.append(f"{qid}.{c.key}: 类型不可比 {val!r} {c.op} {c.threshold!r}")
    return problems


def goal_achieved(qid: str, reported: dict, *, mode: str = "calibration"
                  ) -> "tuple[bool, list[str], dict]":
    """按升档目标条判 actor 报告 measurements。

    mode="calibration"（默认）：只判 criteria（C2 自报口径；单位/区间校验为第一道闸）。
    mode="baseline"：criteria + robustness_criteria（②硬门），且**要求 reported 标记
    `_host_recomputed`**（宿主复算已做，否则拒绝凭自报判）——C1/C2 结构关闭。
    其它 mode 字符串一律 fail-fast（防 typo 静默关闭硬门）。
    """
    if mode not in ("calibration", "baseline"):
        raise ValueError(f"非法 judge mode {mode!r}（只允许 calibration|baseline）")
    spec = UPGRADE_SPECS.get(qid)
    if spec is None:
        return False, [f"{qid}: 无升档目标规格"], {}
    detail: dict = {}
    # Q11 须宿主打分：拒绝凭 actor 自报 rubric 分（run_calibration 注入并置 _q11_host_scored）
    if qid == "Q11":
        if not reported.get("_q11_host_scored"):
            return False, [f"{qid}: 须宿主打分（_q11_host_scored 未置位），拒绝凭 actor 自报 rubric 分"], detail
        # 覆盖度：≥3 轴结构化论断，方向正确率才可判（防单条正解抬过 0.8 门）
        if int(reported.get("_q11_n_scored", 0) or 0) < 3:
            return False, [f"{qid}: 结构化论断覆盖不足（_q11_n_scored<3，需≥3 轴），方向正确率不可判"], detail
    problems = _check(spec.criteria, reported, qid, detail)
    if mode == "baseline":
        if not reported.get("_host_recomputed"):
            problems.append(f"{qid}: baseline 模式须宿主复算（reported._host_recomputed 未置位）")
        problems += _check(spec.robustness_criteria, reported, qid, detail)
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
        if not spec.robustness_criteria:
            problems.append(f"{qid}: 缺鲁棒硬门条（②层，baseline 判）")
        for c in tuple(spec.criteria) + tuple(spec.robustness_criteria):
            if c.op not in _OPS:
                problems.append(f"{qid}.{c.key}: 非法算子 {c.op}")
            if c.op != "==" and (isinstance(c.threshold, bool)
                                 or not isinstance(c.threshold, (int, float))):
                problems.append(f"{qid}.{c.key}: 比较算子阈值须数值")
            if (isinstance(c.threshold, (int, float)) and not isinstance(c.threshold, bool)
                    and not math.isfinite(c.threshold)):
                problems.append(f"{qid}.{c.key}: 阈值非有限（inf/nan）")
            if c.unit not in _UNIT_RANGE:
                problems.append(f"{qid}.{c.key}: 未知单位 {c.unit}")
        if not spec.measurement_protocol:
            problems.append(f"{qid}: 缺测量协议")
    # Q11 rubric 冻结非空且每轴有 expected_advantage + basis
    if not Q11_RUBRIC:
        problems.append("Q11_RUBRIC 为空")
    for axis, r in Q11_RUBRIC.items():
        if not r.get("expected_advantage") or not r.get("documented_basis"):
            problems.append(f"Q11_RUBRIC.{axis}: 缺 expected_advantage/documented_basis")
    return problems


def to_dict() -> dict:
    return {"schema": SCHEMA,
            "口径": {"目标达成": "R2 测量口径（题面目标，宿主只定测量协议）",
                     "产品完成": "未改（答案仍按 实证+如实边界）",
                     "判定模式": "calibration=只判 criteria（自报，待基线复算确认）；"
                                "baseline=criteria+robustness 硬门"},
            "specs": {qid: asdict(s) for qid, s in UPGRADE_SPECS.items()},
            "q11_rubric": Q11_RUBRIC,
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
