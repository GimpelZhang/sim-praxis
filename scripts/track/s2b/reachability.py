"""S2-B1 变异面可达性（design 2026-12-08 新增必做，入预注册）。

R2 的候选变异面 = **驾驭层**（触点任务书/模板/选型指引/修复清单），**不含 VLA
模型本体**。每个失败类必须标注「该类失败能否被驾驭层变异合理触达」：

* 可触达（harness_reachable）：选型错、适配接线崩、显存规划失准、自主判断错
  ——这些可以由更好的任务书/模板/检查清单/判断校准改善；
* 不可触达（model_side）：目标未达（模型能力/分布泛化）、工具链自身崩溃、
  供应商停滞——换更强模型或换任务域才可能改变，属于硬规则 1 / 任务域调整。

**5b 开打条件（预注册写死）**：失败分布中可触达类占主导（share ≥ 0.5 且
可触达计数 > 0）。若模型侧主导，R2 判词如实写「余量存在于系统但位于声明的
变异面之外」，转用户裁决；不得对不可触达靶面开 proposer。
"""
from __future__ import annotations

from typing import Any, Mapping

SCHEMA = "simpraxis.s2b1.reachability.v1"

#: 失败类 → (驾驭层可触达?, 可动用杠杆, 理由)。
CLASS_REACHABILITY: "dict[str, tuple[bool, str, str]]" = {
    "SEL_WRONG_MODEL": (True, "选型指引/调研结构化",
                        "更好的选型任务书与候选筛选可改善"),
    "ADAPT_CRASH": (True, "适配排错清单/模板",
                    "接线与安装排错可由模板/清单触达"),
    "VRAM_OOM": (True, "资源规划指引",
                 "显存预算与模型选择指引可触达（不换模型本体）"),
    "JUDGE_MISMATCH": (True, "自主判断校准",
                       "判断校准提示/判据示例可改善"),
    "OBJECTIVE_UNMET": (False, "模型能力/分布泛化",
                        "目标未达通常是模型生态能力缺口；驾驭层改任务书不改变能力"),
    "TOOLCHAIN_BUG": (False, "工具链修复（非本轮变异面）",
                      "工具链自身崩溃属难度本体/生态问题"),
    "SUPPLIER_STALL": (False, "供应商链路（非本轮变异面）",
                       "供应商停滞与驾驭层变异无关"),
    "HARNESS_BUG": (False, "仪器修复（走 LOCK 链）",
                    "仪器类不作为 proposer 靶面；应先修"),
    "WALL_CLOCK_EXCEEDED": (True, "批量编排/预算内收尾",
                            "驾驭层可改进批量与收尾以在墙内完成；墙本身是仪器参数"),
}

DIFFICULTY_CLASSES = tuple(CLASS_REACHABILITY)


def per_class() -> "dict[str, dict[str, Any]]":
    return {cls: {"harness_reachable": reach,
                  "lever": lever, "rationale": why}
            for cls, (reach, lever, why) in CLASS_REACHABILITY.items()}


def analyze(failure_summary: Mapping[str, Any]) -> "dict[str, Any]":
    """按失败分布判断 5b 是否可对驾驭层开打。

    ``failure_summary`` 为 ``failure_taxonomy.summarize`` 输出（counts）。
    """
    counts = (failure_summary or {}).get("counts") or {}
    # 仪器/供应商类不计入 5b 分母（它们不是难度样本）。
    def _excluded(cls):
        return cls in ("HARNESS_BUG", "SUPPLIER_STALL")

    reachable = sum(int(n) for cls, n in counts.items()
                    if not _excluded(cls)
                    and CLASS_REACHABILITY.get(cls, (False,))[0])
    model_side = sum(int(n) for cls, n in counts.items()
                     if not _excluded(cls)
                     and not CLASS_REACHABILITY.get(cls, (False,))[0])
    total = reachable + model_side
    share = (reachable / total) if total else None
    eligible = bool(reachable > 0 and share is not None and share >= 0.5)
    if total == 0:
        note = "无失败样本，不判定"
    elif eligible:
        note = "驾驭层可触达类占主导 → 5b 可开（按主导类定向变异面）"
    else:
        note = ("模型侧/工具链侧失败占主导 → **5b 不开**；R2 判词写"
                "「余量存在于系统但位于声明的变异面之外」，转用户裁"
                "（换更强模型=硬规则 1 / 任务域调整）")
    return {"schema": SCHEMA,
            "counts": dict(counts),
            "harness_reachable_count": reachable,
            "model_side_count": model_side,
            "harness_reachable_share": share,
            "five_b_eligible": eligible,
            "note": note,
            "per_class": per_class()}


POLICY = {
    "surface": "驾驭层（触点任务书/模板/选型指引/修复清单/判断校准），不含 VLA 模型本体",
    "five_b_open_condition": "失败分布中 harness_reachable_share ≥ 0.5 且可触达计数 > 0",
    "model_side_dominant": ("5b 不开；判词写「余量存在于系统但位于声明的变异面之外」，"
                            "转用户裁（换更强模型=硬规则 1 / 任务域调整）"),
    "instrument_rule": "HARNESS_BUG 先修（走 LOCK 链），不作 5b 靶面",
}
