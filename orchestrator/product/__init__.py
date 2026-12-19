"""SimPraxis 1.0 产品薄路径（T0–T1 起）。

只保留三份跨模块业务对象（任务单 task / 结果包 result / 经验候选 candidate）
与离线报告渲染；不引入通用工作流语言，不接旧图/旧账套/旧网关默认链。
"""
from __future__ import annotations

__all__ = ["RESULT_SCHEMA_VERSION"]

RESULT_SCHEMA_VERSION = "simpraxis.product.result_summary.v1"
