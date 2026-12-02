"""R2' D' 集任务契约（角色/负控说明的单一真值；run_baseline 与 LOCK 共用）。"""
from __future__ import annotations

ROLES = {
    "T1": ["load_imbalance_effect"],
    "T2": ["fault_recovery"],
    "T3": ["contention_degradation"],
    "T4": ["coldstart_bias"],
    "T5": ["holdout_extrapolation"],
}
NC_NOTE = {
    "T1": "同规模同预算（homogeneous）作为对照曲线",
    "T2": "无故障批作为对照；其余实例终态必须与干净批逐一相同",
    "T3": "无占用者的干净批作为对照",
    "T4": "零效应题：比值 CI 含 1 即不可检出（INCONCLUSIVE 合法）",
    "T5": "拟合残差带作为预测不确定度对照",
}
#: 可避免重试的归因白名单（actor 失败不计入余量；供应商不计入可避免）。
AVOIDABLE_FAILURE_CLASSES = ("instrument", "protocol")
