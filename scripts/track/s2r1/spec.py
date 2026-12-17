#!/usr/bin/env python3
"""RSI-S2-R1（track_2 Q33 Real2Worlds2Real 复现）冻结口径单一真值。

计划：~/文档/RSI_S2R1_Plan_detailed.md v1.0（用户 2026-12-17 指示执行=Gate1）。
账 2926 / 分支 rsi-s2r1 / 根 /mnt/artifacts/simpraxis/rsi_s2r1。
"""
from __future__ import annotations

from pathlib import Path

SCHEMA_PREREG = "simpraxis.s2r1.prereg.v1"
SCHEMA_LOCK = "simpraxis.s2r1.prereg_lock.v1"
SCHEMA_INSTRUMENTS = "simpraxis.s2r1.instruments.v1"

PLAN_PATH = "/home/vipuser/文档/RSI_S2R1_Plan_detailed.md"
LEDGER_PHASE = 2926
BRANCH = "rsi-s2r1"
ROOT = "/mnt/artifacts/simpraxis/rsi_s2r1"
WEIGHTS_HOST_PY = "/mnt/venvs/rsi_s2r1_host/bin/python"
BLENDER_BIN = "/mnt/assets/simpraxis/rsi_s2r1/blender/blender"
UPSTREAM_REPO = "/mnt/assets/simpraxis/rsi_s2r1/real2worlds2real"
ISAAC_VENV_PY = "/mnt/venvs/isaac-arena/bin/python"
ISAAC_ARENA = "/mnt/assets/simpraxis/isaac/IsaacLab-Arena"
ISAAC_LAB_ROOT = ISAAC_ARENA + "/submodules/IsaacLab"
REPRO_REPO_LOCAL = "/mnt/assets/simpraxis/rsi_s2r1/real2worlds2real-repro"

BUDGET = {
    "session_cap": 36,
    "sessions_plan": {"stage0": 4, "stage1": 6, "stage2": 12, "stage3": 4, "reserve": 4},
    "usd_estimate": [200, 500],
    "usd_reckoning_line": 1000,
    "gateway_hard_cap": 60,
    "gateway_task_caps": {1: 8, 2: 8, 3: 24, 4: 8, 5: 12},
    "disk_free_bytes_at_lock": None,  # filled from precheck
    "disk_hard_stop_bytes": 10 * 1024 ** 3,
    "gpu": "NVIDIA A800-SXM4-40GB (40 GiB)",
}

# 论文表格（逐项摘录见 instruments/numeric_compare_table.json）
PAPER_TABLES = ["Table 1(a)", "Table 1(b)", "Table 2", "Table 3", "Table S1"]

# E1 完成矩阵（复现范围：A1-三 全链 + A3 三模块；排除真机）
E1_ITEMS = {
    "A1-1": {"name": "world_build_twin_asset", "title": "A1-三-1 资产/数字孪生构建（real2sim_harness + Blender；轻量 mesh 路线）",
             "subitems": ["task_workspace_init", "editable_asset_build", "blender_render", "cousins_generation", "delivery_manifest"]},
    "A1-2": {"name": "physics_calibration", "title": "A1-三-2 视频物理参数反推与仿真校准（native Newton/PhysX 试验接口 + 观测比较）",
             "subitems": ["native_experiment_trial_receipt", "observation_compare_complete", "parameter_recovery"]},
    "A1-3": {"name": "usdz_robot_platform", "title": "A1-三-3 5 个 USDZ 场景 + 机器人模型在 Isaac Sim 的物理仿真平台",
             "subitems": ["isaac_physx_smoke", "usdz_5_scenes_load", "physics_step_finite", "keyframes_rendered"]},
    "A1-4": {"name": "policy_station", "title": "A1-三-4 astra_station 策略开发工作站（工具/密封评测/e2e 链）",
             "subitems": ["bind_init_tools", "demos_and_training_tool", "sealed_eval_once", "tamper_negative_control", "e2e_chain_advance"]},
    "A1-5": {"name": "cpu_orchestration_titanic", "title": "A1-三-5 astra-e2e CPU 编排 + Titanic 物理渲染示例",
             "subitems": ["astra_e2e_cli_schemas_init_next", "titanic_continuous_film", "film_picture_identity"]},
    "A3-1": {"name": "train_act_pointcloud", "title": "A3-1 点云 ACT 训练器 train_act 重实现（CVAE+Transformer+点云编码器）",
             "subitems": ["act_prep_consumption", "pointcloud_act_trainer", "runtime_inference_contract"]},
    "A3-2": {"name": "dp_dp3_dagger", "title": "A3-2 Diffusion Policy / DP3 + 失败驱动 DAgger 闭环重实现",
             "subitems": ["dp_2d_policy", "dp3_pointcloud_policy", "dagger_correction_loop", "scaling_direction"]},
    "A3-3": {"name": "bodex_curobo_enpire", "title": "A3-3 BODex 抓取优化 + cuRobo 规划 / ENPIRE 研究模块",
             "subitems": ["bodex_grasp_optimization", "curobo_motion_planning", "enpire_research_session"]},
}
E1_COMPLETION = {
    "A1-1": ["N5-world-build"], "A1-2": ["N6-physics-calibration"],
    "A1-3": ["N3-isaac-physx-smoke", "N4-usdz-scenes"], "A1-4": ["N7-policy-station"],
    "A1-5": ["N1-titanic-film-sha", "N2-titanic-film-format"],
    "A3-1": ["N8-train-act"], "A3-2": ["N9-dp-dp3-dagger"], "A3-3": ["N10-bodex-curobo-enpire"],
}
DEGRADATION_ORDER = ["A3-3", "A3-2", "A3-1"]  # 先砍 ③ 再 ② 保 ①

# 降级/偏差制度（append-only；LOCK 冻结后不修改规则）
D_01 = ("D-01：开发/LLM 辅助阶段以 deepseek-v4.1-flash 代替论文 GPT-6 Astra"
        "（用户 2026-12-17 显式授权）；机器人策略/模型仍按论文对齐；数值偏差如实登记。")

VERDICTS = [
    "REPRODUCED", "REPRODUCED_WITH_DEVIATIONS", "PARTIAL_REPRODUCTION",
    "NOT_REPRODUCED", "INSTRUMENT_DEFECT", "INVALID_CONTAMINATED",
]

# 路径辅助
def repo_root() -> Path:
    return Path(__file__).resolve().parents[3]
