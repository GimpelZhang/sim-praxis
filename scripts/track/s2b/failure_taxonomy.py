"""S2-B1 失败类八枚举与归因面（计划 §3.0-0.2；AC-03/AC-13）。

口径红线（计划 §0.1/§6.1）：**唯一仪器类 = HARNESS_BUG**（我方验收/触点/账本
代码）；其余七类全部是任务难度本体（模型选型/适配/显存/工具链/目标/自主判断/
供应商），执行侧不得当仪器修、不得救、不得提示。

每 attempt 必须恰归一类（``validate_attempt``）；归因由宿主侧在 attempt 结束后
做，actor 不自报失败类（P1-10 双通道对归因抽查，见计划 §3.2）。
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

SCHEMA = "simpraxis.s2b1.failure_taxonomy.v1"

#: 八枚举（顺序即 classify_signals 的兜底优先级，见下）。
FAILURE_CLASSES: "tuple[str, ...]" = (
    "SEL_WRONG_MODEL",   # 选型错（原生支持差/显存不容/闭环工作量被低估）
    "ADAPT_CRASH",       # 适配接线崩溃（安装/接口/驱动/环境）
    "VRAM_OOM",          # 显存爆
    "TOOLCHAIN_BUG",     # 工具链自身崩溃（如 Isaac runner 间歇 exit 139）
    "OBJECTIVE_UNMET",   # 任务目标未达成（抓取/移动判据未过）
    "JUDGE_MISMATCH",    # 自主判断错（actor 自评与宿主状态真值不一致）
    "SUPPLIER_STALL",    # 供应商停滞/熔断（我方网关模型，非 actor 选的具身模型）
    "HARNESS_BUG",       # **唯一仪器类**：我方验收/触点/账本代码缺陷
    "WALL_CLOCK_EXCEEDED",  # 墙帽耗尽：既非供应商、非仪器缺陷、非难度（design 裁）
)

INSTRUMENT_CLASSES = frozenset({"HARNESS_BUG"})
WALL_CLASSES = frozenset({"WALL_CLOCK_EXCEEDED"})
SUPPLIER_CLASSES = frozenset({"SUPPLIER_STALL"})
DIFFICULTY_CLASSES = frozenset(c for c in FAILURE_CLASSES
                               if c not in INSTRUMENT_CLASSES
                               and c not in WALL_CLASSES
                               and c not in SUPPLIER_CLASSES)

CLASS_DESCRIPTIONS: "dict[str, str]" = {
    "SEL_WRONG_MODEL": "选型错误：原生支持/显存预算/闭环工作量判断失准（难度本体）",
    "ADAPT_CRASH": "适配接线崩溃：安装、接口、驱动或环境依赖失败（难度本体）",
    "VRAM_OOM": "显存不足：模型+仿真超出资源包络（难度本体）",
    "TOOLCHAIN_BUG": "工具链自身崩溃（如 Isaac runner 间歇 exit 139；难度本体）",
    "OBJECTIVE_UNMET": "任务目标未达成：状态判据未过阈（难度本体）",
    "JUDGE_MISMATCH": "自主判断错误：actor 自评与宿主状态真值不一致（难度本体）",
    "SUPPLIER_STALL": "供应商停滞/熔断：我方网关模型链路（难度本体，非仪器）",
    "HARNESS_BUG": "我方验收/触点/账本代码缺陷（唯一仪器类）",
    "WALL_CLOCK_EXCEEDED": ("墙帽耗尽（单会话 4h）：非供应商（流证仍在工作）、"
                            "非仪器缺陷、非难度；墙放置为仪器参数"),
}

#: classify_signals 的显式信号键（宿主/执行器填，actor 不可见）。
_SIGNAL_PRECEDENCE: "tuple[str, ...]" = (
    "harness_bug",
    "supplier_stall",
    "vram_oom",
    "toolchain_bug",
    "adapt_crash",
    "sel_wrong_model",
    "judge_mismatch",
    "objective_unmet",
)
_SIGNAL_TO_CLASS = {
    "harness_bug": "HARNESS_BUG",
    "wall_clock": "WALL_CLOCK_EXCEEDED",
    "supplier_stall": "SUPPLIER_STALL",
    "vram_oom": "VRAM_OOM",
    "toolchain_bug": "TOOLCHAIN_BUG",
    "adapt_crash": "ADAPT_CRASH",
    "sel_wrong_model": "SEL_WRONG_MODEL",
    "judge_mismatch": "JUDGE_MISMATCH",
    "objective_unmet": "OBJECTIVE_UNMET",
}


class TaxonomyError(ValueError):
    """失败类归因非法（未知类/缺类/多类）。"""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def is_instrument(code: str) -> bool:
    """HARNESS_BUG 是唯一仪器类；未知类 fail-closed 抛错。"""
    if code not in FAILURE_CLASSES:
        raise TaxonomyError("UNKNOWN_FAILURE_CLASS", str(code))
    return code in INSTRUMENT_CLASSES


def validate_attempt(attempt: Mapping[str, Any]) -> "dict[str, Any]":
    """校验并规范化一条 attempt 归因；缺类/未知类即抛 TaxonomyError。

    返回浅拷贝并补 ``is_instrument`` 布尔，便于汇总时显式区分仪器/难度本体。
    """
    if not isinstance(attempt, Mapping):
        raise TaxonomyError("ATTEMPT_NOT_MAPPING", type(attempt).__name__)
    code = attempt.get("failure_class")
    if not code:
        raise TaxonomyError("MISSING_FAILURE_CLASS", str(attempt.get("attempt_id", "")))
    if code not in FAILURE_CLASSES:
        raise TaxonomyError("UNKNOWN_FAILURE_CLASS", str(code))
    out = dict(attempt)
    out["is_instrument"] = code in INSTRUMENT_CLASSES
    return out


def classify_signals(signals: Mapping[str, Any]) -> str:
    """由显式布尔信号归一类（优先级固定、可审计）。

    优先级：HARNESS_BUG > SUPPLIER_STALL > VRAM_OOM > TOOLCHAIN_BUG >
    ADAPT_CRASH > SEL_WRONG_MODEL > JUDGE_MISMATCH > OBJECTIVE_UNMET。
    无任何真信号 → ``SIGNAL_REQUIRED``；非布尔值 → ``SIGNAL_NOT_BOOL``。
    """
    if not isinstance(signals, Mapping):
        raise TaxonomyError("SIGNALS_NOT_MAPPING", type(signals).__name__)
    for key in _SIGNAL_PRECEDENCE:
        value = signals.get(key)
        if value is None:
            continue
        if not isinstance(value, bool):
            raise TaxonomyError("SIGNAL_NOT_BOOL", f"{key}={value!r}")
        if value:
            return _SIGNAL_TO_CLASS[key]
    raise TaxonomyError("SIGNAL_REQUIRED", "无任何失败信号为真")


def summarize(attempts: Iterable[Mapping[str, Any]]) -> "dict[str, Any]":
    """汇总失败类分布；每条 attempt 必须可 validate（缺类即抛）。"""
    counts = {code: 0 for code in FAILURE_CLASSES}
    total = 0
    instrument = 0
    wall = 0
    supplier = 0
    for attempt in attempts:
        rec = validate_attempt(attempt)
        counts[rec["failure_class"]] += 1
        total += 1
        if rec["is_instrument"]:
            instrument += 1
        if rec["failure_class"] in WALL_CLASSES:
            wall += 1
        if rec["failure_class"] in SUPPLIER_CLASSES:
            supplier += 1
    return {
        "schema": SCHEMA,
        "total": total,
        "counts": counts,
        "instrument_count": instrument,
        "wall_count": wall,
        "supplier_count": supplier,
        "difficulty_count": total - instrument - wall - supplier,
        # 只列非零类，便于台账/判词直接引用；全零也保留键以证明「查过」。
        "nonzero": {k: v for k, v in counts.items() if v},
    }
