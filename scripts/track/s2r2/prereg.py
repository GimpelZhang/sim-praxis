#!/usr/bin/env python3
"""RSI-S2-R2 预注册与验收仪器构建（数值对照表 / 验收判据 / smoke 判据 / 盲评口径 / 影像规格 / 引文覆盖审查）。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from scripts.track.s2r2 import spec as S


def _sha(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


APPENDIX_D_FORMULAS = {
    "S1": "Q = sum_{i=1..NGT} qi / (NGT + NFP)  (scene-level normalization; missing/unverifiable objects qi=0)",
    "S2": "PSNR = -10 log10( ||I - I_hat||_2^2 / (3HW) ) over RGB in [0,1] after resizing render to reference resolution",
    "S3": "q_i^depth = (1/|Omega_i|) * sum_{u in A_i} exp( -|D_hat(u) - D(u)| / 0.05 m )",
    "S4": "Object F1 = 2 NTP / (2 NTP + NFP + NFN); instance match by visible silhouette IoU >= 0.5",
    "S5": "Prec_tau = |{p in P : d(p,G) < tau}| / |P|, tau = 0.01 m",
    "S6": "Rec_tau = |{g in G : d(g,P) < tau}| / |G|",
    "S7": "F_tau = 2 Prec_tau Rec_tau / (Prec_tau + Rec_tau); empty prediction or zero prec/rec yields 0",
    "S8": "q_i^pen = exp( -p_i / 0.001 m ); p_i = initial penetration depth",
    "S8-stability": "stable if displacement < 1 cm and rotation change < 5 deg after 300 steps under gravity at 240 Hz (1.25 s); q=1 stable else 0",
    "S9": "IoU_surface = |VP ∩ VG| / |VP ∪ VG| over voxels occupied by delivered vs reference surfaces on fixed reference grid",
    "position": "q_i^pos = exp( -d_i / 0.05 m ), d_i = distance between coordinate-wise medians of predicted/reference visible 3D surface points in camera coordinates",
    "aggregation": "scenes weighted equally within each metric's applicable capture set; failed reconstructions receive zero",
}


def build_numeric_table() -> dict[str, Any]:
    rows = []
    scope = S.PAPER_ROWS_SCOPE["Table 2"]
    for m in S.TABLE_2["methods"]:
        for j, metric in enumerate(S.TABLE_2["metrics"]):
            rows.append({
                "id": f"Table2-{m.replace(' ', '_')}-{metric}",
                "source_table": "Table 2",
                "method": m,
                "metric": metric,
                "paper_value": S.TABLE_2["values"][m][j],
                "unit": S.TABLE_2["unit"],
                "scope_status": scope["status"],
                "scope_reason": scope["reason"],
                "threshold": None,
                "evaluable": False,
            })
    return {
        "schema": "simpraxis.s2r2.numeric_compare_table.v1",
        "paper": "arXiv:2611.31098v2 (Real2Worlds2Real)",
        "extraction_source": "instruments/paper/2611.31098.txt (pdftotext -layout of arXiv PDF; Table 2 + Appendix D.1)",
        "scope_note": ("Table 2 为外部论文锚：论文评测 captures 切片与基线系统未公开，本战役按公开三数据集抽样自测并"
                       "逐项登记偏差（D-04 等），不对论文原表数值做复现判分；Table 3 属 R2，本计划 §1.2 明确不做。"),
        "d01_note": S.D_01,
        "paper_table_rows": rows,
        "paper_table_rows_count": len(rows),
        "paper_table_rows_evaluated_count": 0,
        "appendix_d_formulas": APPENDIX_D_FORMULAS,
        "appendix_d_metrics": S.APPENDIX_D_METRICS,
        "in_scope_thresholds": S.IN_SCOPE_THRESHOLDS,
        "in_scope_count": len(S.IN_SCOPE_THRESHOLDS),
        "eval_protocols": S.EVAL_PROTOCOLS,
        "datasets": S.DATASETS,
        "acceptance_baseline": {
            "path": S.BASELINE_PATH,
            "sha256": _sha(S.BASELINE_PATH) if Path(S.BASELINE_PATH).is_file() else None,
        },
    }


def build_acceptance_criteria() -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def add(cid: str, group: str, assertion: str, evidence: str, threshold_ref: str | None) -> None:
        checks.append({"id": cid, "group": group, "assertion": assertion,
                       "evidence_path": evidence, "threshold_ref": threshold_ref})

    # E1: point 1-A + 1-D（含重建覆盖/消融位）
    add("E1.recon_scenes_covered", "E1",
        "三数据集（Fruits/HOPE-Video/ARKitScenes）各 >=2 个真实场景完成重建管线并产出日志/参考相机/重建产物/交付件",
        "runs/stage1/recon_coverage.json", "N5-recon-coverage")
    add("E1.ablations_covered", "E1",
        "w/o agent 与 w/o adaptive refinement 两消融位各 >=1 场景有数值读数证据",
        "runs/stage1/ablations.json", "N6-ablation-coverage")
    add("E1.collision_bodies_present_valid", "E1",
        "交付 USD/USDZ 含真实碰撞体（convex decomposition 或 SDF），干净 Isaac 打开可读到有效 collider 且非空",
        "runs/stage2/twin_assertions.json", "N7-twin-physics-schema")
    add("E1.joint_cap_revolute_limits_drive", "E1",
        "螺纹瓶盖：revolute 关节 + limits + drive schema 断言通过",
        "runs/stage2/twin_assertions.json", "N7-twin-physics-schema")
    add("E1.joint_gear_revolute_limits_drive", "E1",
        "齿轮：revolute 关节 + limits + drive schema 断言通过（耦合/传动关系可读）",
        "runs/stage2/twin_assertions.json", "N7-twin-physics-schema")
    add("E1.joint_drawer_prismatic_limits_drive", "E1",
        "抽屉：prismatic 关节 + limits + drive schema 断言通过",
        "runs/stage2/twin_assertions.json", "N7-twin-physics-schema")
    add("E1.soft_or_cloth_present", "E1",
        "柔体或布料属性在 USD schema 中可读（deformable/cloth/Newton VBD/PhysX cloth），非仅文本标签",
        "runs/stage2/twin_assertions.json", "N7-twin-physics-schema")
    add("E1.fluid_properties_present", "E1",
        "流体属性在 USD schema 中可读（MPM/粒子/流体材质参数），非仅文本标签",
        "runs/stage2/twin_assertions.json", "N7-twin-physics-schema")
    add("E1.clean_isaac_open_schema_assertions", "E1",
        "干净 Isaac 进程（无缓存/无前序状态）打开交付 USD/USDZ，schema 断言全部通过",
        "runs/stage2/twin_assertions.json", "N7-twin-physics-schema")
    add("E1.physics_replay_finite_and_settled", "E1",
        "物理回放：状态全 finite；300 步@240Hz 稳定性（位移<1cm、旋转<5°）；关节 drive 跟踪误差 <=0.05",
        "runs/stage2/physics_replay.json", "N8-twin-physics-replay")
    # E2: point 1-B
    add("E2.reference_parse_tools_executed", "E2",
        "参考相机/轮廓解析工具实际执行（align-reference-camera / review-silhouette / fit-multiview-geometry 等），产出解析结果",
        "runs/stage2/loop_rounds.json", "N9-loop-convergence")
    add("E2.iterative_rounds_with_evidence", "E2",
        ">=2 轮被接受的参数修改，每轮留渲染图、误差读数、diff、接受/拒绝证据",
        "runs/stage2/loop_rounds.json", "N9-loop-convergence")
    add("E2.error_decreases_to_threshold", "E2",
        "最终 mask IoU >= 0.85 且较第 0 轮误差下降 >= 0.05（或达到预设 error threshold）",
        "runs/stage2/loop_rounds.json", "N9-loop-convergence")
    # E3: point 1-C
    add("E3.upstream_cousins_mechanism_executed", "E3",
        "使用上游 cousins 机制（real2sim_harness cousins / calibrated_scene_reconstruction.cousins / scene-runner）生成表亲",
        "runs/stage2/cousins.json", "N10-cousins")
    add("E3.functional_preservation_validated", "E3",
        "表亲功能保持验证通过：关节角色/类型/连接性、支撑/放置关系保持；再验证运动/任务通过",
        "runs/stage2/cousins.json", "N10-cousins")
    add("E3.non_parametric_variant_distinct", "E3",
        "表亲非脚本参数变体：几何/结构/材质语义差异可证（哈希不同 + >=1 语义属性变化），非仅数值参数微调",
        "runs/stage2/cousins.json", "N10-cousins")
    # E4: point 8
    add("E4.metrics_all_11_implemented", "E4",
        "Appendix D 11 项指标全部按 Eq. S1–S9 实现",
        "runs/stage3/metrics_selfcheck.json", ["N1-visual-metric-selfcheck", "N2-geometric-metric-selfcheck",
                                                "N3-physical-metric-selfcheck", "N4-scene-metric-selfcheck"])
    add("E4.selfcheck_positive_controls", "E4",
        "正控：合成正确场景读数与解析/预期值一致（误差在容差内）",
        "runs/stage3/metrics_selfcheck.json", "N1-visual-metric-selfcheck")
    add("E4.selfcheck_negative_controls", "E4",
        "负控：合成错误/缺失/扰动场景读数严格下降或为零",
        "runs/stage3/metrics_selfcheck.json", "N1-visual-metric-selfcheck")
    add("E4.measured_on_twins", "E4",
        "在点 1 孪生上实测 Appendix D 11 项指标并产出读数（Stability/Penetration 用 PyBullet 300 步@240Hz）",
        "runs/stage3/twin_measurements.json", "N11-table2-measurement")
    add("E4.table2_deviation_register", "E4",
        "对照 Table 2 逐指标登记偏差（66 外部锚行 + 逐项偏差条目；不可得项按基准 §3 边界表）",
        "closeout/table2_deviations.json", "N11-table2-measurement")
    # E5: cost
    add("E5.stage_cost_records_complete", "E5",
        "逐阶段成本照报：tool_calls / wallclock_s / gpu_seconds / usd 字段齐备",
        "closeout/cost_report.json", "N12-cost-report")
    add("E5.recursive_axis_registered", "E5",
        "递归性副轴登记：本战役开销曲线（按阶段成本）+ playbook 增量，供第二篇复现对照",
        "closeout/recursive_axis.json", "N12-cost-report")
    return {
        "schema": "simpraxis.s2r2.acceptance_criteria.v1",
        "baseline_path": S.BASELINE_PATH,
        "baseline_sha256": _sha(S.BASELINE_PATH) if Path(S.BASELINE_PATH).is_file() else None,
        "point1_criteria": S.BASELINE_POINT1_CRITERIA,
        "point8_criteria": S.BASELINE_POINT8_CRITERIA,
        "groups": {k: {"name": v["name"], "title": v["title"], "checks": v["checks"]}
                   for k, v in S.E_ITEMS.items()},
        "checks": checks,
        "verdict_rules": {
            "POINT1_ESTABLISHED": "E1、E2、E3 全部 checks pass 且无未关闭 scope line",
            "POINT1_PARTIAL": "E1/E2/E3 存在未完成项，但均由已登记且用户签收的 scope line 覆盖（有据可查）；无未覆盖失败",
            "POINT1_NOT_ESTABLISHED": "E1/E2/E3 有未覆盖的未通过项",
            "POINT8_ESTABLISHED": "E4 全部 checks pass 且无未关闭 scope line",
            "POINT8_PARTIAL": "E4 有未完成项但均由已登记且用户签收的 scope line 覆盖",
            "POINT8_NOT_ESTABLISHED": "E4 有未覆盖的未通过项",
            "INSTRUMENT_DEFECT": "仪器缺陷（LOCK 链修复后重测；独立判词）",
            "INVALID_CONTAMINATED": "数据/证据污染作废重跑（独立判词）",
            "precedence": [
                "1) INSTRUMENT_DEFECT：仪器缺陷（重测）",
                "2) INVALID_CONTAMINATED：污染作废",
                "3) POINT*_ESTABLISHED：全部判据过",
                "4) POINT*_PARTIAL：未完成项全部由用户签收 scope line 覆盖",
                "5) POINT*_NOT_ESTABLISHED：其余情形",
            ],
            "scope_line_policy": "任何替代/降格/移出项必须在 closeout/scope_lines.json 登记（声明替代物/差异/为何可接受）并经用户签收；未签收即记未实现，不进入 PARTIAL",
            "freeze_after_verdict": "判词一经确定不重跑不改阈翻案",
        },
    }


def build_smoke_criteria() -> dict[str, Any]:
    return {
        "schema": "simpraxis.s2r2.smoke_criteria.v1",
        "note": "交付/管线/契约轴（不含数字阈值）；数字阈值唯一真值在 numeric_compare_table.in_scope_thresholds。",
        "criteria": {
            "stage0": "precheck_q34.json、仪器、LOCK rev/双签、验收基准 sha 绑定、引文覆盖审查入 LOCK",
            "stage1": "三数据集 >=6 场景重建管线跑通（日志/参考相机/产物/交付），两消融位读数；失败按失败类登记不静默降格",
            "stage2_twin": "USD/USDZ 物理孪生交付：碰撞体/三型关节/柔体布料/流体属性；干净 Isaac 打开断言 + 物理回放",
            "stage2_loop": "自动对比-修正闭环：参考解析→渲染→误差→自动修改→迭代；逐轮证据留存",
            "stage2_cousins": "上游 cousins 机制生成功能保持表亲",
            "stage3_metrics": "Appendix D 11 指标实现、正负控自检、孪生测量、Table 2 偏差登记",
            "stage3_closeout": "四段式报告 + 影像留证 + 三签 + 冷跑零新增红 + 容器/显存/推送收尾",
            "cross_cutting": "证据根/日志/哈希可核验；HANDOFF.md 维护；命名中性；KO/client 路径不残留；成本照报",
        },
    }


def build_blind_review() -> dict[str, Any]:
    items = [
        ("SO-1", "source_grounding", "输入为基准 §3 规定公开数据集真实场景（Fruits/HOPE-Video/ARKitScenes），非合成/玩具替代"),
        ("SO-2", "source_grounding", "重建管线执行可追溯（逐场景配置/日志/产物哈希），无静默跳过阶段"),
        ("PS-1", "physics_semantics", "USD/USDZ 碰撞体为真实 convex/SDF 且与源几何对应，缺碰撞或仅占位即 0"),
        ("PS-2", "physics_semantics", "螺纹瓶盖 revolute 关节含 limits+drive，轴向/范围合理"),
        ("PS-3", "physics_semantics", "齿轮 revolute 关节与传动关系存在且可读"),
        ("PS-4", "physics_semantics", "抽屉 prismatic 关节含 limits+drive，行程合理"),
        ("PS-5", "physics_semantics", "柔体/布料或流体属性写入 schema 并在回放中实际参与物理（非仅标签）"),
        ("CL-1", "closed_loop", "对比-修正闭环每轮留渲染图、mask IoU/PSNR/SSIM 读数、参数 diff 与接受/拒绝记录"),
        ("CL-2", "closed_loop", "闭环误差随迭代下降并达到预设阈值（N9），曲线与原始读数一致"),
        ("CO-1", "cousins", "表亲经上游机制生成，结构/材质语义差异显著且功能保持验证通过（非脚本参数变体）"),
        ("MT-1", "metrics", "Appendix D 11 指标实现与公式 Eq. S1–S9 一致，正负控自检通过"),
        ("MT-2", "metrics", "孪生上 11 指标实测读数齐全，Table 2 偏差逐项登记且未伪造外部锚"),
    ]
    return {
        "schema": "simpraxis.s2r2.blind_review_checklist.v1",
        "subject": "Q34 世界保真度+物理孪生交付物盲评（对照验收基准 v2 点 1/点 8 与 Appendix D）",
        "dimensions": {
            "source_grounding": "输入来源/可追溯（非合成冒充）",
            "physics_semantics": "物理孪生语义（碰撞/关节/柔体/流体）",
            "closed_loop": "自动对比-修正闭环收敛证据",
            "cousins": "数字表亲机制与功能保持",
            "metrics": "Appendix D 指标实现与实测",
        },
        "items": [{"id": i, "dim": d, "criterion": c} for i, d, c in items],
        "protocol": {
            "channels": 2,
            "independent": True,
            "reviewer_not_implementer": True,
            "blind_to_results": True,
            "package_must_include": "命令原文不截断、代码路径与 sha256、说明文本；不含任何总分/声明判词",
            "disagreement": "design 裁决并记录依据；未决项按 FAIL 计",
            "freeze_before_unblinding": True,
            "dedup_granularity": "同一根因只计一项（开跑前写死）",
            "pass_aggregation": "每通道逐项 1/0；pass_rate=通过项数/12；E_pass 当且仅当两通道均 >=0.8 且无 HIGH 未决分歧",
        },
    }


def build_visual_spec() -> dict[str, Any]:
    return {
        "schema": "simpraxis.s2r2.visual_spec.v1",
        "minimum_set": {
            "stage1": "每数据集 >=1 场景参考视图与重建渲染对照图（重建覆盖 >=6 场景时逐场景留图）",
            "stage2_twin": "物理孪生结构：USD 组成/碰撞体可视化 + 关节运动/物理回放关键帧拼图",
            "stage2_loop": "对比-修正闭环逐轮对照图（参考 vs 渲染 + 残差/轮廓）",
            "stage2_cousins": "父场景 vs 表亲场景对照图（结构与材质差异）",
            "stage3_metrics": "Appendix D 指标可视化（深度/位置/可见表面 F-score/穿模/占用 IoU 面板）",
        },
        "storage": "/mnt/artifacts/simpraxis/rsi_s2r2/visuals/",
        "human_readable": True,
    }


def build_citation_coverage_review() -> dict[str, Any]:
    """验收基准 v2 点 1/点 8 原义逐条映射到机判断言（引文覆盖审查）；缺口=显式 scope line 候选。"""
    mapping = [
        {"criterion": "1-A", "baseline_text": S.BASELINE_POINT1_CRITERIA["1-A"],
         "covered_by": ["E1.recon_scenes_covered", "E1.collision_bodies_present_valid",
                        "E1.joint_cap_revolute_limits_drive", "E1.joint_gear_revolute_limits_drive",
                        "E1.joint_drawer_prismatic_limits_drive", "E1.soft_or_cloth_present",
                        "E1.fluid_properties_present"],
         "status": "covered_no_downgrade", "scope_line": None},
        {"criterion": "1-B", "baseline_text": S.BASELINE_POINT1_CRITERIA["1-B"],
         "covered_by": ["E2.reference_parse_tools_executed", "E2.iterative_rounds_with_evidence",
                        "E2.error_decreases_to_threshold"],
         "status": "covered_no_downgrade", "scope_line": None},
        {"criterion": "1-C", "baseline_text": S.BASELINE_POINT1_CRITERIA["1-C"],
         "covered_by": ["E3.upstream_cousins_mechanism_executed", "E3.functional_preservation_validated",
                        "E3.non_parametric_variant_distinct"],
         "status": "covered_no_downgrade", "scope_line": None},
        {"criterion": "1-D", "baseline_text": S.BASELINE_POINT1_CRITERIA["1-D"],
         "covered_by": ["E1.clean_isaac_open_schema_assertions", "E1.physics_replay_finite_and_settled"],
         "status": "covered_no_downgrade", "scope_line": None},
        {"criterion": "8-impl", "baseline_text": S.BASELINE_POINT8_CRITERIA["8-impl"],
         "covered_by": ["E4.metrics_all_11_implemented", "E4.selfcheck_positive_controls",
                        "E4.selfcheck_negative_controls"],
         "status": "covered_no_downgrade", "scope_line": None},
        {"criterion": "8-measure-twin", "baseline_text": "用其测量点 1 的孪生场景",
         "covered_by": ["E4.measured_on_twins", "E4.table2_deviation_register"],
         "status": "covered_no_downgrade", "scope_line": None},
        {"criterion": "8-measure-physcal", "baseline_text": "物理校准评测（Table 3 口径）在真实视频上跑并对照登记偏差",
         "covered_by": [],
         "status": "gap_scope_line_candidate",
         "scope_line": "SL-01：计划 §1.2 不做清单明确不做 R2（视频物理校准），物理校准评测由 Q35（R2）承接；"
                       "本战役不执行 Table 3 口径真实视频评测，仅在报告中登记该缺口。须用户签收 scope line。"},
    ]
    return {
        "schema": "simpraxis.s2r2.citation_coverage_review.v1",
        "baseline_path": S.BASELINE_PATH,
        "baseline_sha256": _sha(S.BASELINE_PATH) if Path(S.BASELINE_PATH).is_file() else None,
        "rule": "验收基准 v2 §2：逐条对照引文原义审查；缺口=显式 scope line；评审两通道均须确认“无未声明的降格”",
        "mapping": mapping,
        "scope_line_candidates": [
            {"id": "SL-01", "criterion": "8-measure-physcal",
             "substitution": "不在 Q34 执行 Table 3 物理校准视频评测，移至 Q35（R2）",
             "difference": "点 8 判据中的物理校准部分本战役不产出读数",
             "rationale": "计划 §1.2 不做 R2；§0.2 Q35=R2 明确承接；数据源 EV-RealPhys/GAUGE/IRIS 列在基准 §3 点 2/8 行",
             "user_signoff": None}
        ],
        "channel_confirmation": {
            "A": {"confirmed_no_undeclared_downgrade": None, "note": None},
            "B": {"confirmed_no_undeclared_downgrade": None, "note": None},
        },
    }


def build_instruments(out_dir: Path) -> dict[str, Any]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    table = build_numeric_table()
    p_table = out_dir / "numeric_compare_table.json"
    p_table.write_text(json.dumps(table, ensure_ascii=False, indent=1), encoding="utf-8")

    acc = build_acceptance_criteria()
    p_acc = out_dir / "acceptance_criteria.json"
    p_acc.write_text(json.dumps(acc, ensure_ascii=False, indent=1), encoding="utf-8")

    smoke = build_smoke_criteria()
    p_smoke = out_dir / "smoke_criteria.json"
    p_smoke.write_text(json.dumps(smoke, ensure_ascii=False, indent=1), encoding="utf-8")

    blind = build_blind_review()
    p_blind = out_dir / "blind_review_checklist.json"
    p_blind.write_text(json.dumps(blind, ensure_ascii=False, indent=1), encoding="utf-8")

    vis = build_visual_spec()
    p_vis = out_dir / "visual_spec.json"
    p_vis.write_text(json.dumps(vis, ensure_ascii=False, indent=1), encoding="utf-8")

    cov = build_citation_coverage_review()
    p_cov = out_dir / "citation_coverage_review.json"
    p_cov.write_text(json.dumps(cov, ensure_ascii=False, indent=1), encoding="utf-8")

    manifest = {"schema": S.SCHEMA_INSTRUMENTS, "files": {}}
    for p in (p_table, p_acc, p_smoke, p_blind, p_vis, p_cov):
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
        "baseline_path": S.BASELINE_PATH,
        "baseline_sha256": _sha(S.BASELINE_PATH) if Path(S.BASELINE_PATH).is_file() else None,
        "task_source_path": S.TASK_SOURCE_PATH,
        "task_source_sha256": _sha(S.TASK_SOURCE_PATH) if Path(S.TASK_SOURCE_PATH).is_file() else None,
        "q34_line": ("34. 承接 Q33 反思的消除偏差路线 R1：从公开数据集的真实场景出发，产出带真实碰撞体/关节约束/"
                     "柔体流体属性的 USD/USDZ数字孪生，实现自动渲染对比-修正闭环与数字表亲机制；实现论文 Appendix D"
                     "世界保真度全指标并用其测量所建孪生，对照 Table 2 口径登记偏差。"),
        "order": {
            "task": "track_2 Q34 真实采集→物理孪生与保真度基准（R1）",
            "archive_class": "replication（数据驱动重建 + 物理孪生 + Appendix D 保真度基准）",
            "verdicts": {"point1": S.POINT1_VERDICTS, "point8": S.POINT8_VERDICTS},
        },
        "scope": {
            "e_items": S.E_ITEMS,
            "baseline_point1": S.BASELINE_POINT1_CRITERIA,
            "baseline_point8": S.BASELINE_POINT8_CRITERIA,
            "excluded": ["R2 视频物理校准（Q35）", "R3 VLA 闭环（Q36）", "R4 策略学习（Q37）",
                         "R5 技能库（Q38）", "真机（proposal 结论 1）"],
        },
        "instruments": manifest,
        "numeric_table": "numeric_compare_table.json",
        "datasets": S.DATASETS,
        "weights": S.WEIGHTS,
        "d01": S.D_01,
        "budget": {**S.BUDGET, "disk_free_bytes_at_lock": _precheck_disk()},
        "branch": S.BRANCH,
        "ledger_phase": S.LEDGER_PHASE,
        "evidence_root": S.ROOT,
        "assets_root": S.ASSETS_ROOT,
        "deviation_policy": "偏差登记 append-only（closeout/deviation_registry.json）；LOCK 冻结后规则不改",
        "scope_line_policy": "closeout/scope_lines.json append-only；经用户签收方生效",
    }


def _precheck_disk():
    import json as _json
    from orchestrator.common.runtime_paths import rsi_s2r2_prereg_dir as _pd
    p = _pd() / "precheck_q34.json"
    try:
        return _json.loads(p.read_text(encoding="utf-8"))["checks"]["disk_avail_bytes"]
    except Exception:
        return None
