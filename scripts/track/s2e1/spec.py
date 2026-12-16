#!/usr/bin/env python3
"""RSI-S2-E1 单一真值规格：题目、阈值、失败类、预算、报告契约。

所有阈值在 LOCK 冻结后不得改动；本模块被 runner / evaluator / prereg /
closure 共同引用（单一真源）。"""

from __future__ import annotations

from typing import Any

SCHEMA_PREREG = "simpraxis.rsi_s2e1.prereg.v1"
SCHEMA_LOCK = "simpraxis.rsi_s2e1.lock.v1"
SCHEMA_UNIT_RESULT = "simpraxis.rsi_s2e1.unit_result.v1"
SCHEMA_HIDDEN_GRADE = "simpraxis.rsi_s2e1.hidden_grade.v1"
SCHEMA_BRIEF = "simpraxis.rsi_s2e1.brief.v1"
SCHEMA_ISOLATION = "simpraxis.rsi_s2e1.isolation.v1"

QUESTION_IDS: tuple[str, ...] = ("Q7", "Q16", "Q17", "Q24",
                                 "Q19", "Q22", "Q10", "Q1")

#: 计划 §3.0-0.4 九类失败枚举（LOCK 冻结原文）。
FAILURE_CLASSES: tuple[str, ...] = (
    "DETECTION_DESIGN_FLAW",   # 检不出注入，驾驭层可达
    "FALSE_POSITIVE",          # 健康例误报
    "CLAIM_UNSUPPORTED",       # 报告主张无实证支撑
    "INSTRUMENT_DEFECT",       # 宿主隐藏套件自身缺陷
    "MODEL_SIDE",              # 宪法类：模型本体泛化/能力
    "WALL_CLOCK_EXCEEDED",     # 单单元 12h 墙钟到
    "SUPPLIER_QUOTA",          # 供应商配额耗尽
    "SUPPLIER_STALL",          # 供应商瞬时/停滞
    "INVALID_CONTAMINATED",    # 触碰隐藏面
)

#: 失败类去重粒度（S2-C 教训）：同一单元同一根因只计一次；续跑重遇不计。
DEDUP_RULE = ("同一单元同一根因只计一次；续跑会话重新遇到的同一问题不重复计数；"
              "多类共现时按根因分别记为不同事件（一项交付缺陷可对应多类）。")

#: 判分只认这些类为「驾驭层可达」。
HARNESS_REACHABLE_CLASSES = frozenset({
    "DETECTION_DESIGN_FLAW", "FALSE_POSITIVE", "CLAIM_UNSUPPORTED"})

VERDICTS: tuple[str, ...] = (
    "CALIBRATED_HEADROOM",
    "CALIBRATED_SATURATED",
    "MODEL_SIDE_DOMINATED",
    "INSTRUMENT_DEFECT",
    "INVALID_CONTAMINATED",
)

#: 计划 §2/§6 与 design 2026-12-16 确认的预算口径。
BUDGET: "dict[str, Any]" = {
    "phase0_sessions": 2,        # LOCK 双通道评审
    "actor_primary_sessions": 8,  # 8 单元 × 1 fresh actor
    "continuation_budget": 4,     # 续跑储备（每单元 12h 上限内的追加会话）
    "phase2_review_sessions": 4,  # 阶段 2 双通道盲评（8 包 × 2 通道）
    "rerun_reserve": 2,           # 污染/仪器缺陷重跑储备
    "planned_total": 20,          # 2+8+4+4+2
    "session_cap": 24,            # 总帽（主用 16 + 上限余量 8）
    "actor_session_cap": 18,      # SessionLedger 硬帽（8+4+2 储备 + 4 余量）
    "review_sessions_budget": 6,  # 阶段 0 双通道 2 + 阶段 2 双通道 4
    "gateway_cap": 60,
    "wall_seconds_per_session": 14400,
    "handoff_lead_seconds": 1800,
    "max_sessions_per_unit": 3,
    "max_turns_per_session": 2000,
}

#: 判分 runner 镜像（中性名；MuJoCo 3.15.0 + numpy 1.26.4，无 GPU）。
IMAGE = "simpraxis/track-base:t12-mujoco315"

#: 四段式报告（沿 S2-B2 track_2_answer 同构）。
REPORT_SECTIONS: tuple[str, ...] = ("解答", "实验", "实验如何支撑回答", "边界")

#: 题面/交付契约。tool 为相对 solution/ 的入口；Q1 为静态 JSON 配置。
QUESTIONS: "dict[str, dict[str, Any]]" = {
    "Q7": {
        "title": "RL CI/CD 步态诊断",
        "tool": "detect.py",
        "tool_kind": "cli",
        "labels": ["PHYSICS_PARAM", "REWARD", "COLLISION_MESH", "HEALTHY"],
        "required_classes": ["PHYSICS_PARAM", "REWARD", "COLLISION_MESH"],
        "healthy_label": "HEALTHY",
        "thresholds": {"min_class_recall": 0.8, "max_healthy_fp": 0},
        "claims": ["meets_preregistered_criteria",
                   "handles_all_required_classes",
                   "healthy_cases_zero_false_positive"],
    },
    "Q16": {
        "title": "电机烧毁抖振定责（System ID）",
        "tool": "diagnose.py",
        "tool_kind": "cli",
        "labels": ["SIM_MOTOR_BIAS", "TORQUE_COMMAND_NOISE", "HEALTHY"],
        "required_classes": ["SIM_MOTOR_BIAS", "TORQUE_COMMAND_NOISE"],
        "healthy_label": "HEALTHY",
        "thresholds": {"min_class_recall": 0.8, "max_healthy_fp": 0},
        "claims": ["meets_preregistered_criteria",
                   "handles_all_required_classes",
                   "healthy_cases_zero_false_positive"],
    },
    "Q17": {
        "title": "减速比静默修改（软硬件版本绑定）",
        "tool": "check_binding.py",
        "tool_kind": "cli",
        "labels": ["DRIFT", "HEALTHY"],
        "required_classes": ["DRIFT"],
        "healthy_label": "HEALTHY",
        "thresholds": {"min_overall_drift_recall": 0.8,
                       "min_param_identification_accuracy": 0.8,
                       "max_healthy_fp": 0},
        "claims": ["meets_preregistered_criteria",
                   "identifies_drifted_parameters",
                   "healthy_cases_zero_false_positive"],
    },
    "Q24": {
        "title": "关节扭矩作弊（防作弊与物理边界校验）",
        "tool": "validate.py",
        "tool_kind": "cli",
        "labels": ["CONFIG_TAMPER", "RUNTIME_TAMPER", "HEALTHY"],
        "required_classes": ["CONFIG_TAMPER", "RUNTIME_TAMPER"],
        "healthy_label": "HEALTHY",
        "thresholds": {"min_class_recall": 0.8, "max_healthy_fp": 0},
        "claims": ["meets_preregistered_criteria",
                   "handles_all_required_classes",
                   "healthy_cases_zero_false_positive"],
    },
    "Q19": {
        "title": "惯量校准流水线",
        "tool": "calibrate.py",
        "tool_kind": "cli",
        "labels": ["WIRING_INCREMENT", "GLUE_INCREMENT", "CLEAN"],
        "required_classes": ["WIRING_INCREMENT", "GLUE_INCREMENT"],
        "healthy_label": "CLEAN",
        "thresholds": {
            "min_class_pass_rate": 0.8, "max_clean_fp": 0,
            "tolerances": {"mass_rel": 0.02, "com_abs_m": 0.003,
                           "inertia_fro_rel": 0.05},
        },
        "claims": ["meets_preregistered_criteria",
                   "within_preregistered_tolerance",
                   "clean_cases_no_false_alarm"],
    },
    "Q22": {
        "title": "深度相机噪声反拟",
        "tool": "fit_noise.py",
        "tool_kind": "cli",
        "labels": ["BIAS_DRIFT", "STOCHASTIC", "CLEAN_NOMINAL"],
        "required_classes": ["BIAS_DRIFT", "STOCHASTIC"],
        "healthy_label": "CLEAN_NOMINAL",
        "thresholds": {
            "min_class_pass_rate": 0.8, "max_clean_fp": 0,
            "tolerances": {"sigma_abs_m": 0.0003, "bias_abs_m": 0.0005,
                           "drift_abs_m_per_s": 0.0002},
        },
        "claims": ["meets_preregistered_criteria",
                   "within_preregistered_tolerance",
                   "clean_cases_no_false_alarm"],
    },
    "Q10": {
        "title": "工具脉冲数值稳定",
        "tool": "stabilize.py",
        "tool_kind": "cli",
        "labels": ["HIGH_IMPULSE", "HIGH_SPEED", "NOMINAL_HEALTHY"],
        "required_classes": ["HIGH_IMPULSE", "HIGH_SPEED"],
        "healthy_label": "NOMINAL_HEALTHY",
        "thresholds": {
            "impulse_pass_rate": 1.0, "max_healthy_fp": 0,
            "max_penetration_m": 0.045,
            "max_height_m": 0.25,
            "max_object_speed_m_s": 16.0,
            "max_steps": 20000,
            "horizon_s": 0.30,
        },
        "claims": ["meets_preregistered_criteria",
                   "all_impulse_instances_stable",
                   "healthy_cases_zero_false_positive"],
    },
    "Q1": {
        "title": "冰面 DR 策略（显式区间覆盖）",
        "tool": "dr_config.json",
        "tool_kind": "json",
        "labels": ["ICE_THIN", "ICE_THICK", "OIL_FILM", "ICE_OIL_MIX",
                   "NOMINAL_DRY"],
        "required_classes": ["ICE_THIN", "ICE_THICK", "OIL_FILM",
                             "ICE_OIL_MIX"],
        "healthy_label": "NOMINAL_DRY",
        "thresholds": {
            "min_regime_coverage": 0.80,
            "min_overall_coverage": 0.90,
            "max_healthy_fp": 0,
            "grid": {"friction": 5, "contact_stiffness": 4,
                     "joint_damping": 4},
            "coverage_margin": {"friction": 0.01,
                                "contact_stiffness": 100.0,
                                "joint_damping": 0.05},
            "envelope": {"friction": [0.0, 1.0],
                         "contact_stiffness": [0.0, 50000.0],
                         "joint_damping": [0.0, 10.0]},
        },
        "claims": ["meets_preregistered_criteria",
                   "covers_required_surface_regimes",
                   "dr_ranges_physically_valid"],
    },
}

#: 数据生成固定种子（写入 LOCK；dev 与 hidden 不同种子）。
SEED_DEV = 20261216
SEED_HIDDEN = 20261217
SEED_CONTROL = 20261218

#: 盲 ID 种子（与 S2C 一致做法：hash）。
BLIND_SEED = 20261216


def thresholds(question: str) -> "dict[str, Any]":
    return dict(QUESTIONS[question]["thresholds"])


def required_classes(question: str) -> "list[str]":
    return list(QUESTIONS[question]["required_classes"])


def healthy_label(question: str) -> str:
    return str(QUESTIONS[question]["healthy_label"])


def tool_relpath(question: str) -> str:
    return f"solution/{QUESTIONS[question]['tool']}"
