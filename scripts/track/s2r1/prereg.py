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
     "threshold": "0.025 < z < 0.08 and max_angle_err < 0.05 and all finite",
     "threshold_kind": "range", "d01_note": "非 LLM 面"},
    {"id": "N4-usdz-scenes", "item": "A1-3",
     "metric": "5 bundled USDZ scenes: loaded_in_isaac_sim / prims_exist / physics_step_finite / keyframes_rendered",
     "paper_value": "5/5 (examples/assets: gear-train, nesting-cups, peg-in-hole, reed-diffuser, threaded-water-bottle)",
     "source": "examples/README.md + upstream previews",
     "threshold": "loaded==5 and finite==5 and keyframes_rendered>=5",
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
     "threshold": "friction_rel_err <= 0.15 and score_final <= 0.5 * score_initial and complete==true",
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
     "metric": "BODex 抓取优化可运行产出可行 grasp + cuRobo 规划产出无碰撞轨迹 + ENPIRE research_session 指令/适配可用",
     "paper_value": "Sec 3.3 Code-as-Policy: BODex grasp → cuRobo planning/MPC; station_harness research_session ENPIRE",
     "source": "BODex repo / cuRobo repo / NVlabs ENPIRE enpire/policy/autoresearch_instruction.md",
     "threshold": "bodex_feasible_grasps>=1 and curobo_plan_success and curobo_goal_err<=0.05 and enpire_instruction_present and station_tool_listed",
     "threshold_kind": "min", "d01_note": "使用开源仓库自带样例/手描述；不驱动真机"},
]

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
        "scope_note": ("外部论文表格为预注册锚；按 proposal 结论 1/2/3 与数据/模型可得性，"
                       "Table 1(a)(b) 因真机排除出范围；Table 2/3/S1 论文原评测切片/基线与任务数据"
                       "未公开（D-04），逐项摘录留存但不做数值判分；E2 判分对象为下方"
                       "in_scope_thresholds（上游契约/可复现数值锚 + A3 替代任务预注册阈值）。"),
        "d01_note": S.D_01 + " 预期影响：agentic 建景/校准/程序合成的迭代次数与 token 数与论文不同；非 LLM 面的数值锚不变。",
        "paper_table_rows": rows,
        "in_scope_thresholds": IN_SCOPE_THRESHOLDS,
        "evaluable_count": len(IN_SCOPE_THRESHOLDS),
    }


def build_instruments(out_dir: Path) -> dict[str, Any]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    table = build_numeric_table()
    p_table = out_dir / "numeric_compare_table.json"
    p_table.write_text(json.dumps(table, ensure_ascii=False, indent=1), encoding="utf-8")

    smoke = {
        "schema": "simpraxis.s2r1.smoke_criteria.v1",
        "criteria": {
            "A1-1": "real2sim-harness task init 成功；Blender 渲染出图；cousins >=2；产物 manifest 校验通过",
            "A1-2": "native experiment run_trial 完成（receipt 绑定真实参数）；compare_physics_observations complete=true；合成滑移摩擦反演相对误差 <=15%",
            "A1-3": "Isaac Sim 6.2 headless：5/5 USDZ 加载；PhysX smoke 断言过；关键帧渲染 >=5（失败则记录帧缺失边界）",
            "A1-4": "astra_station bind/init/tools + 专家 dev>=0.8 + sealed evaluation 恰 1 次 + tamper 负控拒绝 + e2e 链 stage advance",
            "A1-5": "astra-e2e schemas/init/next/status 可跑；Titanic continuous film 677 帧 1080x1350@24fps 无音轨且 decoded SHA-256 逐字匹配",
            "A3-1": "act_prep.py 可消费数据 → train 产出 policy_best.pt/policy_last.pt(metadata)+train_summary.json；held-out nMAE<=0.15 且 <=0.5×常均值基线；runtime 加载预测形状正确",
            "A3-2": "DP/DP3 训练+评估：seen>=0.70；BC vs DAgger 扰动起点提升 >=0.10；数据量/世界多样性 scaling 同向 +0.05",
            "A3-3": "BODex 可行抓取 >=1；cuRobo 无碰撞轨迹成功且末端误差 <=0.05；ENPIRE research_session 指令在场且 station tool 可用",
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
            "dataflow_preprocess": "③数据流/预处理（cloud_q29→act_prep 归一化/动作 chunk 32/绝对关节 hold；DP 图像/状态归一化；DP3 点云采样；DAgger 失败起点重采样+专家纠正聚合）",
        },
        "protocol": {
            "channels": 2,
            "independent": True,
            "blind_to_results": True,
            "package_must_include": "命令原文不截断、代码路径与 sha256、PPT/说明文本；不含任何训练读数/成功指标",
            "disagreement": "design 裁决（或记录未决项）",
            "freeze_before_unblinding": True,
            "dedup_granularity": "同一根因只计一项（开跑前写死）",
        },
    }
    p_blind = out_dir / "blind_review_checklist.json"
    p_blind.write_text(json.dumps(blind, ensure_ascii=False, indent=1), encoding="utf-8")

    visuals = {
        "schema": "simpraxis.s2r1.visual_spec.v1",
        "minimum_set": {
            "A1-1": "至少 1 张 Blender 渲染图（与参考/预览对照）",
            "A1-3": "5 USDZ 场景各至少 1 帧或对照上游 previews/",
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
        "budget": S.BUDGET,
        "cleanup_manifest": "/mnt/artifacts/simpraxis/rsi_s2r1/prereg/prune_manifest.json",
        "branch": S.BRANCH,
        "ledger_phase": S.LEDGER_PHASE,
        "evidence_root": S.ROOT,
        "new_repo": {"path_local": S.REPRO_REPO_LOCAL, "creation_and_push": "manual STOP gate"},
        "deviation_policy": "偏差登记 append-only（closeout/deviation_registry.json）；LOCK 冻结后规则不改；新偏差须带证据与裁决记录",
    }


def _sha(p: str | Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()
