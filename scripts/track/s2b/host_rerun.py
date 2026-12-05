"""S2-B1 验收四层之④：宿主独立复跑（计划 §0.2/§3.4）。

- 同 seed 确定性复现：参考 run 与复跑 run 的状态结构逐字段比较（数值容差
  默认 1e-6，确定性量口径）；
- 跨 seed 统计：多 seed 的标量读数均值/标准差（n<2 不估方差）；
- 复跑裁决件：``{"reproduced": bool, "max_abs_diff": ..., "path": ...}``，
  供 loop_result 与判词直接引用。
"""
from __future__ import annotations

import math
import statistics
from typing import Any, Mapping

SCHEMA = "simpraxis.s2b1.host_rerun.v1"


class RerunError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _compare(ref: Any, got: Any, tol: float, path: str) -> "tuple[float, str]":
    """递归比较嵌套 dict/list/数值；返回 (max_abs_diff, 首个超差路径)。"""
    if isinstance(ref, Mapping) and isinstance(got, Mapping):
        max_diff, worst = 0.0, ""
        for key in sorted(set(ref) | set(got)):
            if key not in ref or key not in got:
                return math.inf, f"{path}.{key} (missing)"
            d, w = _compare(ref[key], got[key], tol, f"{path}.{key}")
            if d > max_diff:
                max_diff, worst = d, w
        return max_diff, worst
    if isinstance(ref, (list, tuple)) and isinstance(got, (list, tuple)):
        if len(ref) != len(got):
            return math.inf, f"{path} (len)"
        max_diff, worst = 0.0, ""
        for i, (a, b) in enumerate(zip(ref, got)):
            d, w = _compare(a, b, tol, f"{path}[{i}]")
            if d > max_diff:
                max_diff, worst = d, w
        return max_diff, worst
    if isinstance(ref, bool) or isinstance(got, bool):
        return (0.0, "") if ref == got else (math.inf, path)
    if isinstance(ref, (int, float)) and isinstance(got, (int, float)):
        diff = abs(float(ref) - float(got))
        return diff, (path if diff > tol else "")
    return (0.0, "") if ref == got else (math.inf, path)


def compare_same_seed(reference: Mapping[str, Any], rerun: Mapping[str, Any],
                      *, tol: float = 1e-6) -> "dict[str, Any]":
    """同 seed 复现判定：``reproduced = max_abs_diff <= tol``。"""
    if not isinstance(reference, Mapping) or not isinstance(rerun, Mapping):
        raise RerunError("NOT_MAPPING", "reference/rerun 必须是对象")
    if tol < 0:
        raise RerunError("BAD_TOL", str(tol))
    max_diff, path = _compare(reference, rerun, tol, "$")
    return {
        "schema": SCHEMA,
        "reproduced": max_diff <= tol,
        "max_abs_diff": max_diff,
        "first_over_tolerance": path or None,
        "tolerance": tol,
    }


def cross_seed_stats(reads: "Mapping[str | int, float]") -> "dict[str, Any]":
    """跨 seed 标量统计；n<2 时 stdev=None（不补零冒充）。"""
    if not reads:
        raise RerunError("NO_READS", "空集")
    values = [float(v) for v in reads.values()]
    if any(not math.isfinite(v) for v in values):
        raise RerunError("NON_FINITE", str(values))
    return {
        "schema": SCHEMA,
        "n": len(values),
        "mean": statistics.mean(values),
        "stdev": statistics.stdev(values) if len(values) > 1 else None,
        "min": min(values),
        "max": max(values),
    }


def rerun_verdict(reference: Mapping[str, Any], rerun: Mapping[str, Any],
                  *, tol: float = 1e-6) -> "dict[str, Any]":
    """复跑裁决件（确定性量口径）：reproduced 即成功率主判的复跑门。"""
    return compare_same_seed(reference, rerun, tol=tol)
