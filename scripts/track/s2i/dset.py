"""S2i D'' 集定义（5 类 MuJoCo 工程搭建任务；design 2026-12-03 裁 MuJoCo-5，D-04）。

每项满足「做更多」三条件：
1. actor 须规划并执行 ≥3 个有序阶段（install → build/step → package）；
2. 交付物是可独立复跑的工件（代码 + README + manifest，Track 1 口径）；
3. 验收含隐藏变体不退化 + 宿主独立复跑（actor 无法只对官样例过拟合）。

每项**物理 regime 实质不同**（design 条件 1，防模板坍缩）：E1 简谐/重力摆、E2 线性
振子、E3 常力运动学、E4 2D 弹道、E5 模态耦合/能量传递。隐藏变体改参数使 actor 无法
从 E1 模板直接迁移通关（metric 随参数按各自物理标度变）。

D-05：计划候选 4「软体 MjSpec 变形」仪器不稳（flex 重脆 / 柔顺梁 RK4 NaN），本轮缺位，
E4 以 2D 弹道替代，如实登记。
"""
from __future__ import annotations

from typing import Any

#: D'' 五项。``kind`` 对应 scripts/track/s2i/items/ref_physics.py 的 --kind；
#: ``official_params`` / ``variant_params`` 为宿主参照与隐藏变体的参数集；
#: ``metric`` 为 actor 必须报告 + 宿主复算的功能指标键。
DSET: "list[dict[str, Any]]" = [
    {
        "id": "E1", "kind": "pendulum", "regime": "shm_gravity_pendulum",
        "title": "MuJoCo 单摆周期复现（自建铰链场景 + 真实步进 + 周期测量）",
        "objective": ("在 MuJoCo 中自建球摆（无摩擦铰链、摆长 L、质点 m），从初始小角"
                      "释放，真实步进测量周期 T 并报告。"),
        "metric": "period_s",
        "official_params": {"length": 0.5, "mass": 0.05, "gravity": 9.81},
        "variant_params": {"length": 2.0, "mass": 0.05, "gravity": 9.81},
        "reference_derivation": "T=2π√(L/g)；变体 L→4L 则 T→2T（√L 标度）",
        "difficulty_increment": ("须建铰链+质量+重力+积分器耦合的场景，测周期精度；"
                                 "E2-E5 不能从本模板直接迁移（不同 regime）"),
    },
    {
        "id": "E2", "kind": "damped", "regime": "underdamped_dissipative",
        "title": "MuJoCo 阻尼振子衰减复现（耗散系统，测对数减量）",
        "objective": ("自建滑块-弹簧-阻尼振子（刚度 k、质量 m、阻尼 c），从初始位移释放，"
                      "测相邻整周期峰振幅的对数减量 δ=ln(A_n/A_{n+2})。"),
        "metric": "log_decrement",
        "official_params": {"mass": 0.05, "k": 50.0, "c": 0.05},
        "variant_params": {"mass": 0.05, "k": 50.0, "c": 0.15},
        "reference_derivation": "δ=2πζ/√(1-ζ²)，ζ=c/(2√(km))；变体 c↑ 则 δ↑（耗散更强）",
        "difficulty_increment": ("regime 从保守谐振（E1）分流为**耗散系统**：metric 是衰减率"
                                 "而非周期，E1 的 T=2π√(L/g) 模板不能直接通关；须正确建模阻尼"
                                 "+ 峰检测 + 对数减量。"),
    },
    {
        "id": "E3", "kind": "incline", "regime": "constant_force_kinematics",
        "title": "MuJoCo 无摩擦斜面加速度复现（沿坡滑移量→加速度）",
        "objective": "自建无摩擦斜面（倾角 θ），块沿坡滑移，由滑移量/时间反推加速度 a。",
        "metric": "accel_m_s2",
        "official_params": {"angle_deg": 20.0, "gravity": 9.81},
        "variant_params": {"angle_deg": 45.0, "gravity": 9.81},
        "reference_derivation": "a=g·sinθ；变体 θ 变则 a∝sinθ",
        "difficulty_increment": "斜面几何/滑移约束建模 + 运动学反推（非直接测量）",
    },
    {
        "id": "E4", "kind": "projectile", "regime": "ballistic_2d",
        "title": "MuJoCo 无接触抛体射程复现（2D 弹道）",
        "objective": "自建抛体（初速 vx,vz，仅重力），测射程 R 与飞行时间。",
        "metric": "range_m",
        "official_params": {"vx": 3.0, "vz": 4.0, "gravity": 9.81},
        "variant_params": {"vx": 5.0, "vz": 6.0, "gravity": 9.81},
        "reference_derivation": "R=2·vx·vz/g；变体 vx,vz 变则 R 按 2vx·vz/g 变",
        "difficulty_increment": "2D 初速设定 + 落地判定 + 射程测量",
    },
    {
        "id": "E5", "kind": "coupled", "regime": "coupled_energy_transfer",
        "title": "MuJoCo 双振子能量传递复现（二自由度耦合）",
        "objective": ("自建两滑块（各弹簧接地 k）+ 相互耦合，仅激发 m1，测能量传递到 m2"
                      "的振幅比（m2_amp/m1_amp）。"),
        "metric": "energy_transfer_ratio",
        "official_params": {"mass": 0.05, "k": 50.0, "kc_solref": 0.02},
        "variant_params": {"mass": 0.05, "k": 50.0, "kc_solref": 0.01},
        "reference_derivation": ("无简洁闭式；host 参照以受保护 ref_physics 实测比值，"
                                 "actor 入口复跑须与之容差内一致；变体改耦合 solref（kc_solref）"
                                 "改变能量传递比值"),
        "difficulty_increment": "二自由度耦合建模（equality connect 耦合）+ 能量传递测量——单振子模板不产生能量传递",
    },
]

DSET_IDS = tuple(t["id"] for t in DSET)


def get(task_id: str) -> "dict[str, Any]":
    for t in DSET:
        if t["id"] == task_id:
            return t
    raise KeyError(f"未知 D'' 任务：{task_id}")
