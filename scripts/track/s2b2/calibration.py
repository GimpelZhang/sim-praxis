#!/usr/bin/env python3
"""S2-B2 阶段 1：校准抽样 + 定档决策（计划 §3.1；doctrine 难度校准先行）。

* 抽样覆盖类型谱：强验证 2（Q7/Q10 类）、中验证 2（Q9/Q11 类）、历史有解 1
  （Q1 或 Q2 类）、系统搭建 1（Q3/Q4/Q5 类）——共 6 题，每题 1 次 fresh 全自主
  A–D 流程（不教不救）。
* 定档决策规则（预注册写死，与 S2-B1 同构）：
  - 题级综合首过率 **≥0.8** → 难度不足 → **升档一轮**（更严实验目标/更强隐藏
    变体）再校准，一轮为限；再高则如实记录「incumbent 强于此难度档」；
  - **≤0.6** → D 集就建在此难度；
  - **0.6–0.8** → 建在此难度，每题双 fresh 试跑稳定读数。

本模块只做**确定性抽样与决策**（纯函数，不触网不付费）；真正跑 actor 的驱动
在 ``run_calibration``（阶段 1 实跑时接线）。
"""
from __future__ import annotations

from scripts.track.s2b2 import question_specs as QS

SCHEMA_CALIBRATION = "simpraxis.rsi_s2b2.calibration.v1"

#: 校准抽样（6 题，覆盖 §3.1 类型谱）。每项标注该题在谱中的角色，便于复核覆盖。
CALIBRATION_SAMPLE: "dict[str, str]" = {
    "Q7": "strong_tool",        # 极强：宿主注入故障→工具定位（完美隐藏变体）
    "Q10": "strong_solver",     # 强：脉冲测试集无爆炸（数值稳定可测）
    "Q9": "medium_rendering",   # 中：合成数据逼真度（需参照）
    "Q11": "medium_analysis",   # 中：求解器对比（claim-evidence）
    "Q1": "historical_solution",# 历史有解（KB 01_ice；actor 隔离，宿主参照）
    "Q3": "system_build",       # 系统搭建（柔体 pipeline，实时性+形变双目标）
}

#: 类型谱覆盖要求（抽样必须每题角色齐全）。
REQUIRED_ROLES = (
    "strong_tool", "strong_solver", "medium_rendering", "medium_analysis",
    "historical_solution", "system_build",
)


def validate_sample() -> "list[str]":
    problems = []
    if len(CALIBRATION_SAMPLE) != 6:
        problems.append(f"抽样应为 6 题，实为 {len(CALIBRATION_SAMPLE)}")
    for qid in CALIBRATION_SAMPLE:
        if qid not in QS.QUESTION_SPECS:
            problems.append(f"抽样题 {qid} 不在题库")
    roles = set(CALIBRATION_SAMPLE.values())
    missing = [r for r in REQUIRED_ROLES if r not in roles]
    if missing:
        problems.append(f"类型谱缺角色：{missing}")
    # 强/中分层与 question_specs 一致
    strong = [q for q, r in CALIBRATION_SAMPLE.items() if r.startswith("strong")]
    for q in strong:
        if QS.QUESTION_SPECS[q].verification != "strong":
            problems.append(f"{q} 标 strong 但 specs.verification={QS.QUESTION_SPECS[q].verification}")
    medium = [q for q, r in CALIBRATION_SAMPLE.items() if r.startswith("medium")]
    for q in medium:
        if QS.QUESTION_SPECS[q].verification != "medium":
            problems.append(f"{q} 标 medium 但 specs.verification={QS.QUESTION_SPECS[q].verification}")
    return problems


_REPORTING_BASIS = "自报口径、待基线复算确认"


def decision_from_calibration(first_pass_rate: float, *,
                              upgrade_already_done: bool = False) -> "dict[str, object]":
    """定档决策（预注册 §3.1）。返回 {band, action, note, reporting_basis}。

    band: "incumbent_strong" | "upgrade" | "build" | "dual_trial"
    reporting_basis: 「自报口径、待基线复算确认」（design 七项 1；校准读数是自报，基线复算为准）。
    """
    if not (0.0 <= first_pass_rate <= 1.0):
        raise ValueError(f"首过率越界：{first_pass_rate}")
    if first_pass_rate >= 0.8:
        if upgrade_already_done:
            r = {"band": "incumbent_strong",
                 "action": "record_strong_then_build_or_seek_harder",
                 "note": ("升档一轮后仍 ≥0.8：如实记录「incumbent 强于此难度档」；"
                          "如需 D 集须换更难任务/更强隐藏变体（新预注册）。")}
        else:
            r = {"band": "upgrade", "action": "upgrade_one_round",
                 "note": "首过 ≥0.8：升档一轮（更严实验目标/更强隐藏变体）再校准，一轮为限。"}
    elif first_pass_rate <= 0.6:
        r = {"band": "build", "action": "build_dset_at_this_difficulty",
             "note": "首过 ≤0.6：D 集就建在此难度。"}
    else:
        r = {"band": "dual_trial", "action": "build_with_dual_trial",
             "note": "0.6–0.8：建在此难度，每题双 fresh 试跑稳定读数。"}
    r["reporting_basis"] = _REPORTING_BASIS
    return r


def summarize_calibration(results: "list[dict]", *,
                          upgrade_already_done: bool = False) -> "dict[str, object]":
    """把逐题校准结果汇总成定档输入。

    results: [{qid, first_pass(bool), session_rc, failure_class, ...}]
    upgrade_already_done=True（升档轮）时，≥0.8 记 INCUMBENT_STRONG 停，不再升档（一轮为限）。
    """
    n = len(results)
    if n == 0:
        raise ValueError("校准结果为空")
    first = sum(1 for r in results if r.get("first_pass"))
    rate = first / n
    from collections import Counter
    classes = Counter((r.get("failure_class") or "NONE") for r in results
                      if not r.get("first_pass"))
    return {
        "schema": SCHEMA_CALIBRATION,
        "n": n,
        "first_pass_count": first,
        "first_pass_rate": round(rate, 4),
        "failure_classes": dict(classes),
        "decision": decision_from_calibration(rate,
                                              upgrade_already_done=upgrade_already_done),
    }


def main(argv: "list[str] | None" = None) -> int:
    import argparse, json
    ap = argparse.ArgumentParser(description="S2-B2 校准抽样/定档")
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--rate", type=float, default=None, help="按首过率给决策")
    ap.add_argument("--upgrade-done", action="store_true")
    args = ap.parse_args(argv)
    if args.validate:
        p = validate_sample()
        print("OK" if not p else json.dumps(p, ensure_ascii=False, indent=2))
        return 0 if not p else 2
    if args.rate is not None:
        print(json.dumps(decision_from_calibration(args.rate,
                        upgrade_already_done=args.upgrade_done),
                        ensure_ascii=False, indent=2))
        return 0
    print(json.dumps({"sample": CALIBRATION_SAMPLE,
                      "problems": validate_sample()}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
