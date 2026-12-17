#!/usr/bin/env python3
"""RSI-S2-R1 预注册与验收仪器构建（数值对照表 / smoke 判据 / 盲评口径 / 影像规格）。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from scripts.track.s2r1 import spec as S


def _sha(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# 论文表格逐项摘录（数字取自 arXiv:2611.31098v2 pdftotext 文本）
TABLE_1A = {
    "methods": ["ACT (Imitation Learning)", "Real-World Training", "PolaRiS", "SimFoundry", "Real2Worlds2Real"],
    "tasks": ["Peg", "Cup", "Gear", "Wipe", "Cap"],
    "values": {
        "ACT (Imitation Learning)": [66.7, 53.3, 43.3, 46.7, 53.3],
        "Real-World Training": [86.7, 96.7, 86.7, 60.0, 93.3],
        "PolaRiS": [83.3, 66.7, 60.0, 50.0, 63.3],
        "SimFoundry": [73.3, 83.3, 40.0, 46.7, 56.7],
        "Real2Worlds2Real": [100.0, 100.0, 93.3, 70.0, 93.3],
    },
    "unit": "% success (30 trials/task, real robot)",
}
TABLE_1B = {
    "methods": ["ACT (Imitation Learning)", "ENPIRE", "ASPIRE", "Real2Worlds2Real"],
    "tasks": ["Lift", "PickPlace", "Nut", "Cup"],
    "values": {
        "ACT (Imitation Learning)": [56.7, 50.0, 40.0, 53.3],
        "ENPIRE": [76.7, 83.3, 53.3, 80.0],
        "ASPIRE": [90.0, 86.7, 63.3, 80.0],
        "Real2Worlds2Real": [100.0, 90.0, 73.3, 100.0],
    },
    "unit": "% success (30 trials/task, real robot)",
}
TABLE_2 = {
    "methods": ["ACDC", "SimFoundry", "PolaRiS", "Ours w/o agent", "Ours w/o adaptive refinement", "Ours"],
    "metrics": ["PSNR", "SSIM", "LPIPS", "Depth quality", "Object F1", "Position quality",
                "Visible-surface F-score@1cm", "Stability", "Penetration quality",
                "Support recall", "Surface occupancy IoU"],
    "values": {
        "ACDC": [9.5, 0.08, 1.12, 0.000, 0.05, 0.000, 0.000, 0.00, 0.00, 0.00, 0.04],
        "SimFoundry": [10.4, 0.60, 0.66, 0.005, 0.26, 0.006, 0.002, 0.17, 0.00, 0.01, 0.05],
        "PolaRiS": [21.5, 0.72, 0.34, 0.033, 0.58, 0.033, 0.037, 0.28, 0.09, 0.16, 0.07],
        "Ours w/o agent": [12.3, 0.61, 0.46, 0.001, 0.54, 0.001, 0.002, 0.10, 0.41, 0.47, 0.01],
        "Ours w/o adaptive refinement": [15.7, 0.66, 0.46, 0.035, 0.37, 0.047, 0.012, 0.24, 0.14, 0.23, 0.01],
        "Ours": [23.8, 0.85, 0.25, 0.063, 0.69, 0.062, 0.108, 0.63, 0.55, 0.58, 0.16],
    },
}
TABLE_3 = {
    "methods": ["PhysX default", "LLM handbook values", "NIRPI", "Garcia et al.",
                "2D tracking + analytic", "Qwen3-VL-8B", "Claude Opus 5.5", "Ours"],
    "metrics": ["Param Err", "Predict Err", "Bound Viol"],
    "values": {
        "PhysX default": [119.4, 83.1, 20.1],
        "LLM handbook values": [25.0, 18.3, 20.1],
        "NIRPI": [48.4, 17.1, None],
        "Garcia et al.": [3702.0, 515.0, None],
        "2D tracking + analytic": [24.4, 13.1, None],
        "Qwen3-VL-8B": [48.2, 23.6, 33.9],
        "Claude Opus 5.5": [25.4, 15.4, 20.0],
        "Ours": [4.2, 2.6, 0.0],
    },
    "unit": "% (lower is better; 7 parameter tasks)",
}
TABLE_S1 = {
    "methods": ["MimicGen", "ACDC", "SimFoundry", "Real2Worlds2Real"],
    "task_sets": ["StackCups/Twin", "StackCups/Seen", "StackCups/Unseen", "FoldCloth/Seen", "FoldCloth/Unseen"],
    "values": {
        "MimicGen": [67.0, 59.0, 46.0, 65.0, 42.5],
        "ACDC": [10.0, 1.0, 0.0, None, None],
        "SimFoundry": [32.0, 11.0, 4.0, None, None],
        "Real2Worlds2Real": [93.0, 87.0, 73.0, 83.0, 55.0],
    },
    "unit": "% success (simulation: Stack Cups 100 cases/set; Fold Cloth 200 Seen / 40 Unseen)",
}


# 可评估的管线/模块数值阈值（冻结；E2 在整理表上机器判）
IN_SCOPE_THRESHOLDS: list[dict[str, Any]] = [
    {"id": "N1-titanic-film-sha", "item": "A1-5",
     "metric": "Titanic continuous silent film concatenated decoded YUV420p frame-hash SHA-256",
     "paper_value": "e326c40c36997f8fc68fdd2f54fd98965a090bd57281807d316e6a69c6c671b9",
     "source": "examples/titanic/continuous/README.md picture identity (v31)",
     "threshold": "==", "threshold_kind": "exact",
     "d01_note": "非 LLM 面，deepseek 替换不影响"},
    {"id": "N2-titanic-film-format", "item": "A1-5",
     "metric": "frames / resolution / fps / no audio track",
     "paper_value": "677 frames; 1080x1350; 24 fps; no audio",
     "source": "examples/titanic/continuous/README.md",
     "threshold": "frames==677 and width==1080 and height==1350 and fps==24 and audio_streams==0",
     "threshold_kind": "exact", "d01_note": "非 LLM 面"},
    {"id": "N3-isaac-physx-smoke", "item": "A1-3",
     "metric": "Isaac Sim 6.2 headless PhysX smoke: cube final z (m) and hinge tracking error (rad)",
     "paper_value": "upstream isaac_physx_smoke.py assertions: 0.025 < z < 0.08; max|angle-target| < 0.05",
     "source": "real2sim/scripts/isaac_physx_smoke.py（上游一致性断言；Sim 6.2 锁内适配）",
     "threshold": "initial_z - z > 0.3 and 0.025 < z < 0.08 and speed < 0.1 and max|angle-target| < 0.05 and all finite",
     "threshold_kind": "range", "d01_note": "非 LLM 面"},
    {"id": "N4-usdz-scenes", "item": "A1-3",
     "metric": "5 bundled USDZ scenes: loaded_in_isaac_sim / prims_exist / physics_step_finite / per_scene_keyframes_rendered",
     "paper_value": "5/5 (examples/assets: gear-train, nesting-cups, peg-in-hole, reed-diffuser, threaded-water-bottle)",
     "source": "examples/README.md + upstream previews",
     "threshold": "loaded==5 and prims_exist==5 and finite==5 and min_per_scene_keyframes>=1 (total>=5)",
     "threshold_kind": "count", "d01_note": "非 LLM 面"},
    {"id": "N5-world-build", "item": "A1-1",
     "metric": "real2sim_harness：task init + Blender 可编辑资产/渲染输出 + cousins 生成 + delivery/证据可核验",
     "paper_value": "A1-三-1 轻量路线（Agent-Blender + mesh 背景；放弃 3DGRUT/SAM3D 重路线）",
     "source": "plan §3.1 + proposal A1-三-1/A2 省显存替代",
     "threshold": "asset_outputs>=1 and rendered_image>=1 and cousins_generated>=2 and manifest_ok",
     "threshold_kind": "count", "d01_note": "agentic 层以 deepseek 驱动；预期迭代次数/token 与论文不同，阈值只判产物"},
    {"id": "N6-physics-calibration", "item": "A1-2",
     "metric": "native Newton/PhysX 试验接口：已知真值参数反演相对误差 + 观测比较分数（合成分段滑移）",
     "paper_value": "Table 3 Ours: Param Err 4.2% / Predict Err 2.6% / Bound Viol 0.0%（论文 7 任务外部锚）",
     "source": "real2sim/docs/PHYSICS_INFERENCE.md + 合成试验（external anchor 已单列）",
     "threshold": "median friction_rel_err over 5 trials (seeds 0..4) <= 0.15 AND each trial score_final <= 0.5*score_initial AND complete==true",
     "threshold_kind": "max", "d01_note": "合成试验非论文 7 任务；仅作管线数值验收，不冒充 Table 3"},
    {"id": "N7-policy-station", "item": "A1-4",
     "metric": "astra_station：bind/init/tools/record_demos/train_residual(or synthesize_program)/heldout 链可跑 + tamper 拒绝负控",
     "paper_value": "A1-三-4 工作站能力（open-source astra_station + 200 reward library + e2e chain）",
     "source": "policy_development/README.md、station_harness.md",
     "threshold": "expert_dev_success>=0.8 and sealed_eval_count==1 and tamper_negative_control_rejected and chain_stage_advance_ok",
     "threshold_kind": "min", "d01_note": "任务为自建轻量站（无 Dexmate 真机/私有任务目录）"},
    {"id": "N8-train-act", "item": "A3-1",
     "metric": "点云 ACT 重实现：held-out 归一化动作 MAE（按动作范围归一）与相对常均值基线改进 + 契约件齐全",
     "paper_value": "station_harness train_act 契约（{prep}{out}{seed}{epochs} → policy_best.pt/policy_last.pt(metadata)+train_summary.json；cloud_q29→29 维绝对关节）",
     "source": "policy_development/docs/station_harness.md + tools/train_act.py",
     "threshold": "heldout_nMAE <= 0.15 and heldout_nMAE <= 0.5 * const_baseline_nMAE and metadata_ok and summary_ok",
     "threshold_kind": "max", "d01_note": "训练数据为自建 cloud_q29 合成/仿真示范；无论文 60 条真机示范"},
    {"id": "N9-dp-dp3-dagger", "item": "A3-2",
     "metric": "DP（2D）/ DP3（点云）重实现 + DAgger 闭环：seen 成功率、DAgger 纠错提升、数据量/世界多样性 scaling 方向",
     "paper_value": "Table S1 Real2Worlds2Real: StackCups Twin 93.0/Seen 87.0/Unseen 73.0; FoldCloth Seen 83.0/Unseen 55.0；Fig4 DAgger 76→87(seen)/49→73(unseen)",
     "source": "论文 Table S1/Fig4（外部锚）；本战役轻量替代任务",
     "threshold": "dp_seen_success >= 0.70 and dp3_seen_success >= 0.70 and (dagger_perturbed_success - bc_perturbed_success) >= 0.10 and scaling_large >= scaling_small + 0.05",
     "threshold_kind": "min", "d01_note": "替代任务非论文 Stack Cups/Fold Cloth 原任务；只看机制方向与门槛"},
    {"id": "N10-bodex-curobo-enpire", "item": "A3-3",
     "metric": "BODex 抓取优化可运行产出可行 grasp + cuRobo 规划产出无碰撞轨迹 + ENPIRE research_session 指令在场且 preflight 通过（instruction sha256 + 契约自检 + station 工具表 listed）",
     "paper_value": "Sec 3.3 Code-as-Policy: BODex grasp → cuRobo planning/MPC; station_harness research_session ENPIRE",
     "source": "BODex repo / cuRobo repo / NVlabs ENPIRE enpire/policy/autoresearch_instruction.md",
     "threshold": "bodex_feasible_grasps>=1 and curobo_plan_success>=4 and max_goal_err<=0.05 and enpire_instruction_present and research_session_preflight_ok and station_tool_listed",
     "threshold_kind": "min", "d01_note": "使用开源仓库自带样例/手描述；不驱动真机"},
]

# 每个 in-scope 阈值项的冻结评估协议（n/种子/划分/聚合；防挑种子软化门槛）
EVAL_PROTOCOLS: dict[str, dict[str, Any]] = {
    "N1-titanic-film-sha": {"n": 1, "aggregation": "exact file decoded frame hash",
                            "inputs": "official pinned v31 supplement (release.json sha256 581091af...)"},
    "N2-titanic-film-format": {"n": 1, "aggregation": "exact ffprobe stream fields"},
    "N3-isaac-physx-smoke": {"n": 1, "aggregation": "all upstream assertions must hold",
                             "runner": "scripts/track/s2r1/isaac_physx_probe.py --viz none --device cuda:0 --steps 120"},
    "N4-usdz-scenes": {"n": 5, "aggregation": "each scene loaded, prims_exist, physics_step_finite and >=1 keyframe rendered (5 total)",
                       "scenes": ["gear-train.usdz", "nesting-cups.usdz", "peg-in-hole.usdz",
                                  "reed-diffuser.usdz", "threaded-water-bottle.usdz"]},
    "N5-world-build": {"n": 1, "seeds": [20261217], "aggregation": "all listed artifacts exist and verify",
                       "inputs": "1 reference image from upstream examples/previews; Blender 4.5.15"},
    "N6-physics-calibration": {"n": 5, "seeds": [0, 1, 2, 3, 4],
                               "aggregation": "median over 5 deterministic synthetic planar-slide trials",
                               "truth": {"friction": 0.35}, "tracks": 2,
                               "threshold": "median friction rel err <= 0.15 AND each trial score_final <= 0.5*score_initial AND complete==true"},
    "N7-policy-station": {"n": 15, "dev_starts": list(range(51, 66)),
                          "aggregation": "expert success on all 15 dev starts >= 0.8 (>=12/15); sealed_eval_count==1; 1 tamper negative control rejected; 1 chain advance succeeds",
                          "expert_dev_success_definition": "scripted privileged-state expert on station dev starts (site splits.development 51..65), success = station's hidden judge True",
                          "sealed_eval_seeds": "partitions.py sealed starts (deterministic from station seed 20261217)"},
    "N8-train-act": {"n_train_episodes": 40, "n_heldout_episodes": 10,
                     "train_seeds": list(range(100, 140)), "heldout_seeds": list(range(900, 910)),
                     "dev_fraction": 0.1, "epochs": 200, "train_seed": 2026,
                     "aggregation": "mean over all held-out timesteps & 29 dims of |pred-target|/(act_max-act_min); const-mean baseline same metric; single run fixed seed",
                     "threshold": "heldout_nMAE <= 0.15 AND heldout_nMAE <= 0.5*const_baseline_nMAE"},
    "N9-dp-dp3-dagger": {"n_eval": 100, "eval_seeds": list(range(0, 100)),
                         "train_seeds": list(range(1000, 1200)),
                         "aggregation": "mean success rate over 100 fixed eval episodes; all conditions share identical eval seeds",
                         "threshold": "dp_seen>=0.70 and dp3_seen>=0.70 and (dagger_perturbed - bc_perturbed)>=0.10 and scaling_large>=scaling_small+0.05",
                         "scaling_budgets": {"small": 50, "large": 200}},
    "N10-bodex-curobo-enpire": {"n_goals": 5, "goal_seeds": [0, 1, 2, 3, 4],
                               "aggregation": "bodex feasible grasps >=1 on bundled sample; cuRobo >=4/5 collision-free successful plans and max goal pose error <=0.05 m/rad; ENPIRE instruction file present; station tool list includes research_session",
                               "threshold": "bodex_feasible_grasps>=1 and curobo_plan_success>=4 and max_goal_err<=0.05 and enpire_instruction_present and research_session_preflight_ok and station_tool_listed",
                               "research_session_preflight": "verify enpire/policy/autoresearch_instruction.md sha256 + station tool manifest research_session requires_compute/status + adapter argv --help/parse check"},
    "rationale": {
        "N6": "Table 3 Ours 4.2% 是论文 7 任务 + agentic 迭代 + 感知栈结果；本战役 native 合成滑移试验无感知噪声、无 agent 迭代，阈值 15%（3.5×）为管线验收保守上界，仅判管线可工作，不冒充 Table 3",
        "N7": "脚本特权状态专家在 15 个 dev 起点应接近全胜（≥12/15）为 station 任务/判分手动门槛；密封评测恰一次/tamper 拒绝/链 advance 为上游契约硬断言",
        "N8": "合成云数据由确定性运动学专家生成，一步动作可由点云质心+q29 近线性预测；nMAE 以动作归一化区间 [-1,1] 计，0.15 约为常均值基线误差的保守一半以下（要求 ≤0.5×基线），为契约可学性门槛而非论文真机 60 示范精度",
        "N9": "Table S1 论文值 87–93% 是论文原任务+真机式采样；替代轻量任务更简单且观测维度更低，取 0.70 为下限；DAgger +0.10 与 scaling +0.05 对应论文 Fig4/Fig5 方向性最小效应量（论文 seen DAgger +11pp），非绝对复刻",
    },
}


PAPER_ROWS_SCOPE = {
    "Table 1(a)": {"status": "out_of_scope_real_robot",
                   "reason": "proposal 结论 1 明确排除真机；无 Dexmate+Sharpa 真机与 60 条真机示范"},
    "Table 1(b)": {"status": "out_of_scope_real_robot", "reason": "同上"},
    "Table 2": {"status": "external_anchor_not_evaluable",
                "reason": "论文评测 captures 切片与基线系统 (ACDC/SimFoundry/PolaRiS + 两个消融) 未随仓库发布；SAM 3D Objects / SAM 3 为 gated 权重，完整重构栈不在本战役轻量路线内（D-04）"},
    "Table 3": {"status": "external_anchor_not_evaluable",
                "reason": "论文 7 参数任务评测数据 EV-RealPhys/IRIS 检索不可得、GAUGE 仅得 HF 镜像地址且论文评测切片与 NIRPI/Garcia/VLM 基线未随仓库发布；A1-2 以 native 试验接口合成试验验收（D-04）"},
    "Table S1": {"status": "external_anchor_not_evaluable",
                 "reason": "Stack Cups 任务定义与训练集未开源；LeHome 数据虽在 HF 可达但论文用的任务站/基线配置未发布；A3-2 以自建轻量任务替代并预注册方向阈值（D-04）"},
}


def build_numeric_table() -> dict[str, Any]:
    rows = []
    def add_table(table: str, methods: list[str], cols: list[str], values: dict, unit: str):
        scope = PAPER_ROWS_SCOPE[table]
        for m in methods:
            for j, c in enumerate(cols):
                v = values[m][j]
                rows.append({
                    "id": f"{table.replace(' ', '')}-{m.replace(' ', '_')}-{c}",
                    "source_table": table, "method": m, "metric": c,
                    "paper_value": v, "unit": unit,
                    "scope_status": scope["status"], "scope_reason": scope["reason"],
                    "threshold": None,
                    "evaluable": False,
                })
    add_table("Table 1(a)", TABLE_1A["methods"], TABLE_1A["tasks"], TABLE_1A["values"], TABLE_1A["unit"])
    add_table("Table 1(b)", TABLE_1B["methods"], TABLE_1B["tasks"], TABLE_1B["values"], TABLE_1B["unit"])
    add_table("Table 2", TABLE_2["methods"], TABLE_2["metrics"], TABLE_2["values"], "metric value")
    add_table("Table 3", TABLE_3["methods"], TABLE_3["metrics"], TABLE_3["values"], TABLE_3["unit"])
    add_table("Table S1", TABLE_S1["methods"], TABLE_S1["task_sets"], TABLE_S1["values"], TABLE_S1["unit"])
    return {
        "schema": "simpraxis.s2r1.numeric_compare_table.v1",
        "paper": "arXiv:2611.31098v2 (Real2Worlds2Real: Scaling Self-Improving Agentic Real2Sim2Real for Robot Manipulation)",
        "extraction_source": "instruments/paper/2611.31098.txt (pdftotext -layout of arXiv PDF)",
        "qualitative_tables_note": "Table S2 为方法定性属性对照表（11 方法 × 10 列属性，无数值读数），不纳入数值对照行；其方法属性仅作机制忠实核对参考。",
        "scope_note": ("外部论文表格为预注册锚；按 proposal 结论 1/2/3 与数据/模型可得性，"
                       "Table 1(a)(b) 因真机排除出范围；Table 2/3/S1 论文原评测切片/基线与任务数据"
                       "未公开（D-04），逐项摘录留存但不做数值判分；E2 判分对象为下方"
                       "in_scope_thresholds（上游契约/可复现数值锚 + A3 替代任务预注册阈值）。"),
        "d01_note": S.D_01 + " 预期影响：agentic 建景/校准/程序合成的迭代次数与 token 数与论文不同；非 LLM 面的数值锚不变。",
        "paper_table_rows": rows,
        "in_scope_thresholds": IN_SCOPE_THRESHOLDS,
        "in_scope_count": len(IN_SCOPE_THRESHOLDS),
        "paper_table_rows_evaluated_count": 0,
        "eval_protocols": EVAL_PROTOCOLS,
    }


def build_instruments(out_dir: Path) -> dict[str, Any]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    table = build_numeric_table()
    p_table = out_dir / "numeric_compare_table.json"
    p_table.write_text(json.dumps(table, ensure_ascii=False, indent=1), encoding="utf-8")

    smoke = {
        "schema": "simpraxis.s2r1.smoke_criteria.v1",
        "note": "E1 完成轴只判交付/管线/契约证据（两值轴与 E2 N1-N10 数值轴正交）；任何数字阈值以 numeric_compare_table.in_scope_thresholds 为唯一真值。",
        "criteria": {
            "A1-1": "交付/管线：real2sim-harness task init 成功；可编辑资产构建；Blender 渲染出图；cousins 生成产物；manifest 校验通过（数量/数值门槛见 N5）",
            "A1-2": "交付/管线：native experiment run_trial 完成且 receipt 绑定真实参数；compare_physics_observations complete=true；观测对比/反演读数产出（数值门槛见 N6）",
            "A1-3": "交付/管线：Isaac Sim 6.2 headless PhysX smoke 断言通过；全部 5 个 USDZ 加载且 prims_exist；物理步 finite；每场景自有渲染关键帧产出（数值门槛见 N3/N4；渲染失败则 A1-3 partial）",
            "A1-4": "交付/管线：astra_station bind/init/tools 可跑；脚本专家 dev 读数产出；sealed evaluation 恰 1 次；tamper 负控拒绝；e2e 链 stage advance（数值门槛见 N7）",
            "A1-5": "交付/管线：astra-e2e schemas/init/next/status 可跑；Titanic continuous film 成片产出且 verify 校验通过（数值门槛见 N1/N2）",
            "A3-1": "交付/管线：act_prep.py 可消费数据 → train 产出 policy_best.pt/policy_last.pt(metadata)+train_summary.json；station runtime 加载并预测形状正确（数值门槛见 N8）",
            "A3-2": "交付/管线：DP/DP3 训练+评估管线可跑并产出固定种子读数；DAgger 闭环产出 BC/DAgger 对照读数；数据量/世界多样性 scaling 读数产出（数值门槛见 N9）",
            "A3-3": "交付/管线：BODex 抓取优化产出可行 grasp；cuRobo 规划产出轨迹；ENPIRE research_session 指令在场且 preflight 通过且 station tool listed（数值门槛见 N10）",
        },
    }
    p_smoke = out_dir / "smoke_criteria.json"
    p_smoke.write_text(json.dumps(smoke, ensure_ascii=False, indent=1), encoding="utf-8")

    blind = {
        "schema": "simpraxis.s2r1.blind_review_checklist.v1",
        "subject": "A3 三模块重实现 vs 论文方法（Sec 3.3 / Appendix B）的机制忠实盲评",
        "dimensions": {
            "network_structure": "①网络结构对齐（ACT CVAE+Transformer+点云编码器；DP/DP3 UNet/点云条件；BODex 双层优化+cuRobo 规划接口）",
            "losses": "②损失项（ACT L1+KL β；DP/DP3 DDPM ε-MSE + 条件 mask；BODex 抓取目标）",
            "dataflow_preprocess": "③数据流/预处理（cloud_q29 为 29 维绝对关节目标；ACT 运行契约为 delta_to_measured_state + hold=measured joints；act_prep 归一化/chunk 32；DP 图像/状态归一化；DP3 点云采样；DAgger 失败起点重采样+专家纠正聚合）",
        },
        "items": [
            {"id": "NS-1", "dim": "network_structure", "criterion": "ACT 策略含 CVAE 隐变量 + Transformer 编码/解码 + 点云编码器分支，动作 chunk=32"},
            {"id": "NS-2", "dim": "network_structure", "criterion": "DP 策略为图像/状态条件扩散模型（含去噪网络与动作 horizon）"},
            {"id": "NS-3", "dim": "network_structure", "criterion": "DP3 策略以点云作为条件输入（点云编码器+扩散去噪）"},
            {"id": "NS-4", "dim": "network_structure", "criterion": "A3-3 管线为 BODex 抓取优化接口 + cuRobo 轨迹规划接口，而非单步脚本"},
            {"id": "LS-1", "dim": "losses", "criterion": "ACT 训练损失含动作 L1 重建项与 KL 正则项（系数可查）"},
            {"id": "LS-2", "dim": "losses", "criterion": "DP/DP3 训练损失为噪声预测 ε-MSE（含条件 mask 或等价处理）"},
            {"id": "LS-3", "dim": "losses", "criterion": "A3-3 抓取目标函数/规划约束与 BODex/cuRobo 公开定义一致（引文/代码对照）"},
            {"id": "DF-1", "dim": "dataflow_preprocess", "criterion": "cloud_q29 数据经 act_prep 归一化/动作目标 delta 或 absolute 一致，hold=measured joints"},
            {"id": "DF-2", "dim": "dataflow_preprocess", "criterion": "DP/DP3 观测与动作归一化、episode 划分与评估种子固定且不含测试泄密"},
            {"id": "DF-3", "dim": "dataflow_preprocess", "criterion": "DAgger 闭环：策略 rollout 失败起点重采样→专家纠正动作→并入训练集→重训，流程在代码与产物可追踪"},
            {"id": "DF-4", "dim": "dataflow_preprocess", "criterion": "A3-3 ENPIRE research_session 契约/指令接入且不伪造真机输出"},
            {"id": "DF-5", "dim": "dataflow_preprocess", "criterion": "A3-1 cloud_q29 运行时契约：接口输出 29 维绝对关节目标（hold=measured joints）；stamped ACT metadata action_target==delta_to_measured_state（增量相对 measured state，或所选语义在 metadata 自洽）、gear_input.hand、point_ops_backend 齐备"},
        ],
        "protocol": {
            "channels": 2,
            "independent": True,
            "reviewer_not_implementer": True,
            "blind_to_results": True,
            "package_must_include": "命令原文不截断、代码路径与 sha256、说明文本；不含任何训练读数/成功指标",
            "disagreement": "design 裁决并记录裁决依据；未决项按 FAIL 计，不留未决出口",
            "freeze_before_unblinding": True,
            "dedup_granularity": "同一根因只计一项（开跑前写死）",
            "e3_aggregation": "每通道逐项 1/0；pass_rate = 通过项数 / 12；E3 pass 当且仅当两通道均 pass_rate >= 0.8 且无 HIGH 级未决分歧（分歧经 design 裁决后记 1/0）",
        },
    }
    p_blind = out_dir / "blind_review_checklist.json"
    p_blind.write_text(json.dumps(blind, ensure_ascii=False, indent=1), encoding="utf-8")

    visuals = {
        "schema": "simpraxis.s2r1.visual_spec.v1",
        "minimum_set": {
            "A1-1": "至少 1 张 Blender 渲染图（与参考/预览对照）",
            "A1-2": "物理校准：观测 vs 仿真轨迹对比图/曲线 1 张",
            "A1-3": "5 USDZ 场景各至少 1 张自有渲染关键帧（与上游 previews/ 对照）",
            "A1-4": "工作站：episode 回放/评测读数图 1 张",
            "A1-5": "Titanic continuous silent film 成片（或关键帧拼图）与上游封面/帧对照",
            "A3-1": "训练曲线/预测动作对比图 1 张",
            "A3-2": "DP/DP3 任务 rollouts 关键帧拼图 + DAgger 前后成功率曲线 1 张",
            "A3-3": "BODex 抓取位姿可视化 + cuRobo 轨迹图 1 张",
        },
        "storage": "/mnt/artifacts/simpraxis/rsi_s2r1/visuals/",
        "human_readable": True,
    }
    p_vis = out_dir / "visual_spec.json"
    p_vis.write_text(json.dumps(visuals, ensure_ascii=False, indent=1), encoding="utf-8")

    manifest = {
        "schema": S.SCHEMA_INSTRUMENTS,
        "files": {},
    }
    for p in (p_table, p_smoke, p_blind, p_vis):
        manifest["files"][p.name] = {"sha256": _sha(p), "bytes": p.stat().st_size}
    (out_dir / "instruments_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


def build_prereg(instruments_root: Path) -> dict[str, Any]:
    instruments_root = Path(instruments_root)
    manifest = json.loads((instruments_root / "instruments_manifest.json").read_text(encoding="utf-8"))
    return {
        "schema": S.SCHEMA_PREREG,
        "plan_path": S.PLAN_PATH,
        "plan_sha256": _sha(S.PLAN_PATH) if Path(S.PLAN_PATH).is_file() else None,
        "order": {
            "task": "track_2 Q33 Real2Worlds2Real 复现（A1-三 全链 + A3 三模块，排除真机）",
            "archive_class": "replication（主 B + A 级数值脊柱；论文表格=外部预注册锚）",
            "verdicts": S.VERDICTS,
        },
        "scope": {
            "e1_items": S.E1_ITEMS,
            "degradation_order": S.DEGRADATION_ORDER,
            "excluded": ["真机部分（proposal 结论 1）", "论文未提及处不推测", "不重训论文未涉及模型"],
        },
        "instruments": manifest,
        "numeric_table": "numeric_compare_table.json",
        "paper_tables": S.PAPER_TABLES,
        "d01": S.D_01,
        "budget": {**S.BUDGET, "disk_free_bytes_at_lock": _precheck_disk()},
        "cleanup_manifest": "/mnt/artifacts/simpraxis/rsi_s2r1/prereg/prune_manifest.json",
        "branch": S.BRANCH,
        "ledger_phase": S.LEDGER_PHASE,
        "evidence_root": S.ROOT,
        "new_repo": {"path_local": S.REPRO_REPO_LOCAL, "creation_and_push": "manual STOP gate"},
        "deviation_policy": "偏差登记 append-only（closeout/deviation_registry.json）；LOCK 冻结后规则不改；新偏差须带证据与裁决记录",
    }




def _precheck_disk():
    import json as _json
    from orchestrator.common.runtime_paths import rsi_s2r1_prereg_dir as _pd
    p = _pd() / "precheck_s2r1.json"
    try:
        return _json.loads(p.read_text(encoding="utf-8"))["checks"]["disk_avail_bytes"]
    except Exception:
        return None
