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
    "S1": "Q = sum_{i=1..NGT} qi / (NGT + NFP)  (scene-level normalization; missing/unverifiable objects qi=0; false-positive predictions enter NFP denominator)",
    "S2": "PSNR = -10 log10( ||I - I_hat||_2^2 / (3HW) ) over RGB in [0,1] after resizing render to reference resolution",
    "S3": "q_i^depth = (1/|Omega_i|) * sum_{u in A_i} exp( -|D_hat(u) - D(u)| / 0.05 m )",
    "S4": "Object F1 = 2 NTP / (2 NTP + NFP + NFN); instance match by visible silhouette IoU >= 0.5; NTP counts matched instances; NFP/NfN unmatched predictions/references",
    "S5": "Prec_tau = |{p in P : d(p,G) < tau}| / |P|, tau = 0.01 m",
    "S6": "Rec_tau = |{g in G : d(g,P) < tau}| / |G|",
    "S7": "F_tau = 2 Prec_tau Rec_tau / (Prec_tau + Rec_tau); empty prediction or zero prec/rec yields 0",
    "S8": "q_i^pen = exp( -p_i / 0.001 m ); p_i = initial penetration depth",
    "S8-stability": "stable if displacement < 1 cm and rotation change < 5 deg after 300 steps under gravity at 240 Hz (1.25 s); q=1 stable else 0",
    "S9": "IoU_surface = |VP ∩ VG| / |VP ∪ VG| over voxels occupied by delivered vs reference surfaces on fixed reference grid",
    "position": "q_i^pos = exp( -d_i / 0.05 m ), d_i = distance between coordinate-wise medians of predicted/reference visible 3D surface points in camera coordinates",
    "support_recall": "support recall = (# annotated object-support relations recovered with both endpoints present/matched and supporting parent correctly identified) / (# annotated object-support relations)",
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
                       "逐项登记偏差（D-04/D-07/D-08），不对论文原表数值做复现判分；Table 3 属 R2，本计划 §1.2 明确不做（SL-01）。"),
        "d01_note": S.D_01,
        "paper_table_rows": rows,
        "paper_table_rows_count": len(rows),
        "paper_table_rows_evaluated_count": 0,
        "appendix_d_formulas": APPENDIX_D_FORMULAS,
        "appendix_d_metrics": S.APPENDIX_D_METRICS,
        "in_scope_thresholds": S.IN_SCOPE_THRESHOLDS,
        "in_scope_count": len(S.IN_SCOPE_THRESHOLDS),
        "eval_protocols": S.EVAL_PROTOCOLS,
        "pinned_scenes": S.PINNED_SCENES,
        "datasets": S.DATASETS,
        "acceptance_baseline": {
            "path": S.BASELINE_PATH,
            "sha256": _sha(S.BASELINE_PATH) if Path(S.BASELINE_PATH).is_file() else None,
        },
    }


def build_acceptance_criteria() -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def add(cid: str, group: str, assertion: str, evidence: str, threshold_ref: Any) -> None:
        checks.append({"id": cid, "group": group, "assertion": assertion,
                       "evidence_path": evidence, "threshold_ref": threshold_ref})

    # E1: point 1-A + 1-D（含重建覆盖/消融位/孪生来源绑定）
    add("E1.recon_scenes_covered", "E1",
        "钉死 5 场景（Fruits fruits_00；HOPE-Video hope_scene_0000/0001；ARKitScenes arkit_40753679/40777079，D-08）"
        "各完成重建管线：逐场景日志/参考相机/重建产物/交付 .usd 或 .usdz 文件+打开证据",
        "runs/stage1/recon_coverage.json", "N5-recon-coverage")
    add("E1.ablations_covered", "E1",
        "w/o agent 与 w/o adaptive refinement 两消融位各 >=1 个钉死场景有数值读数证据",
        "runs/stage1/ablations.json", "N6-ablation-coverage")
    add("E1.twin_provenance_bound_to_recon_scene", "E1",
        "物理孪生 USD/USDZ 必须来自钉死重建场景：twin_assertions.json 记录 source_scene_id ∈ pinned 5 场景、"
        "source_dataset、source_capture_sha256 与重建产物哈希并与 stage1 证据一致；合成/玩具 USDZ 不得顶替",
        "runs/stage2/twin_assertions.json", "N7-twin-physics-schema")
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
        "干净 Isaac 物理回放：状态全 finite；重力沉降有界；有 drive 的关节跟踪误差 <=0.05（revolute rad / prismatic m）",
        "runs/stage2/physics_replay.json", "N8-twin-physics-replay")
    # E2: point 1-B（绑定钉死重建场景）
    add("E2.reference_parse_tools_executed", "E2",
        "在钉死重建场景（loop_source_scene_in_pinned_recon_scenes）上实际执行参考相机/轮廓解析工具"
        "（align-reference-camera / review-silhouette / fit-multiview-geometry 等），产出解析结果与 source_scene_id",
        "runs/stage2/loop_rounds.json", "N9-loop-convergence")
    add("E2.iterative_rounds_with_evidence", "E2",
        ">=2 轮被接受的参数修改，每轮留渲染图、mask IoU/PSNR/SSIM 三读数、参数 diff、接受/拒绝证据；"
        "来源为钉死重建场景",
        "runs/stage2/loop_rounds.json", "N9-loop-convergence")
    add("E2.error_decreases_to_threshold", "E2",
        "最终 mask IoU >= 0.85 且 final_mean_local_difference <= 0.02 且较第 0 轮 mask IoU 提升 >= 0.05 且 "
        "PSNR/SSIM 不退化（三指标逐轮记录）",
        "runs/stage2/loop_rounds.json", "N9-loop-convergence")
    # E3: point 1-C
    add("E3.upstream_cousins_mechanism_executed", "E3",
        "使用上游 cousins 机制（real2sim_harness cousins / calibrated_scene_reconstruction.cousins / scene-runner）生成表亲",
        "runs/stage2/cousins.json", "N10-cousins")
    add("E3.functional_preservation_validated", "E3",
        "表亲功能保持验证通过：关节角色/类型/连接性、支撑/放置布局关系保持；再验证运动/任务通过",
        "runs/stage2/cousins.json", "N10-cousins")
    add("E3.non_parametric_variant_distinct", "E3",
        "表亲非脚本参数变体：每个表亲几何哈希不同且 >=1 项非均匀结构/拓扑/部件/材质类别实质变化并附显式 diff 记录；"
        "仅均匀缩放或单数值参数微调不算",
        "runs/stage2/cousins.json", "N10-cousins")
    # E4: point 8
    add("E4.metrics_all_11_implemented", "E4",
        "Appendix D 11 项指标全部按 Eq. S1–S9 实现（含 S1 聚合、S4 IoU>=0.5 匹配、support recall 公式）",
        "runs/stage3/metrics_selfcheck.json",
        ["N1-visual-metric-selfcheck", "N2-geometric-metric-selfcheck",
         "N3-physical-metric-selfcheck", "N4-scene-metric-selfcheck"])
    add("E4.selfcheck_positive_controls", "E4",
        "正控：合成正确场景读数与解析/预期值一致（误差在容差内，含 S1 缺失+FP 聚合与 S4 0.49/0.50 匹配边界）",
        "runs/stage3/metrics_selfcheck.json",
        ["N1-visual-metric-selfcheck", "N2-geometric-metric-selfcheck",
         "N3-physical-metric-selfcheck", "N4-scene-metric-selfcheck"])
    add("E4.selfcheck_negative_controls", "E4",
        "负控：合成错误/缺失/扰动场景读数严格下降或为零",
        "runs/stage3/metrics_selfcheck.json",
        ["N1-visual-metric-selfcheck", "N2-geometric-metric-selfcheck",
         "N3-physical-metric-selfcheck", "N4-scene-metric-selfcheck"])
    add("E4.measured_on_twins", "E4",
        "在点 1 孪生上实测 Appendix D 11 项指标并产出读数；Stability/Penetration 用 PyBullet 300 步@240Hz"
        "（位移<1cm、旋转<5° 阈值）",
        "runs/stage3/twin_measurements.json", "N11-table2-measurement")
    add("E4.table2_deviation_register", "E4",
        "对照 Table 2 逐指标登记偏差（66 外部锚行 + 逐项偏差条目；不可得项按基准 §3 边界表）",
        "closeout/table2_deviations.json", "N11-table2-measurement")
    add("E4.physcal_table3_deferred_scope_line", "E4",
        "点 8 的「物理校准评测（Table 3 口径）在真实视频上跑」按 SL-01 移出 Q34（Q35=R2 承接）："
        "须 closeout/scope_lines.json 存在 SL-01 且用户签收齐备（绑定 quote_sha256）；未签收即记未实现，阻塞 PARTIAL",
        "closeout/scope_lines.json", None)
    # E5: cost + recursive axis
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
        "scope_lines_schema": {
            "file": "closeout/scope_lines.json",
            "entry_required_fields": ["id", "criterion", "substitution", "difference", "rationale",
                                      "status", "user_signoff"],
            "user_signoff_required_fields": ["verdict", "by", "at_iso", "quote", "quote_sha256"],
            "effective_definition": ("status=='signed' AND user_signoff.verdict=='APPROVE' AND all fields present "
                                     "AND sha256(user_signoff.quote utf-8)==quote_sha256; file sha256 bound in closure presign"),
            "rule": ("任何生效（effective）scope line 适用于某轴判据 => 该轴最高只能 PARTIAL，永不 ESTABLISHED；"
                     "未登记或未签收的缺口 => NOT_ESTABLISHED，不得 PARTIAL；"
                     "用户签收必须绑定可核验原文 quote 的 sha256 与时点"),
        },
        "blind_review_gate": {
            "precondition": ("blind_review_pass（双通道各 pass_rate>=0.8 且无未决 HIGH 分歧）是 ESTABLISHED 与 PARTIAL 的前置条件；"
                             "盲评失败 => NOT_ESTABLISHED（若评审指出仪器缺陷 => INSTRUMENT_DEFECT）"),
            "aggregation": "每通道逐项 1/0；pass_rate=通过数/12；HIGH 未决分歧=同一项一通道 1 另一通道 0 且未达一致裁决",
        },
        "verdict_rules": {
            "POINT1_ESTABLISHED": "E1、E2、E3 全部 checks pass 且无生效 scope line 适用于点 1 判据 且 blind_review_pass",
            "POINT1_PARTIAL": "存在点 1 判据未完成/未通过项，但全部由生效（用户签收）scope line 覆盖且至少一项生效；其余 checks pass；blind_review_pass",
            "POINT1_NOT_ESTABLISHED": "存在未被生效 scope line 覆盖的未通过项，或 blind_review_pass==false",
            "POINT8_ESTABLISHED": "E4 全部 checks pass（含 Table 3 物理校准实际执行证据，非 scope line 替代）且无生效 scope line 适用于点 8 判据 且 blind_review_pass",
            "POINT8_PARTIAL": "点 8 判据存在未完成/未通过项但全部由生效（用户签收）scope line 覆盖且至少一项生效（如 SL-01 已签收）；其余 E4 checks pass；blind_review_pass",
            "POINT8_NOT_ESTABLISHED": "存在未被生效 scope line 覆盖的未通过项，或 blind_review_pass==false",
            "POINT1_INSTRUMENT_DEFECT": "点 1 仪器缺陷（LOCK 链修复后重测；独立判词）",
            "POINT1_INVALID_CONTAMINATED": "点 1 数据/证据污染作废重跑（独立判词）",
            "POINT8_INSTRUMENT_DEFECT": "点 8 仪器缺陷（LOCK 链修复后重测；独立判词）",
            "POINT8_INVALID_CONTAMINATED": "点 8 数据/证据污染作废重跑（独立判词）",
            "E5_reporting_axis": "E5 成本照报不进 POINT1/POINT8 判词；判件须列 E5 读数与 N12 状态",
            "precedence": [
                "1) POINT*_INSTRUMENT_DEFECT：仪器缺陷（重测）",
                "2) POINT*_INVALID_CONTAMINATED：污染作废",
                "3) POINT*_ESTABLISHED：全部判据过且无生效 scope line 且盲评过",
                "4) POINT*_PARTIAL：未完成项全部由生效用户签收 scope line 覆盖且 blind_review_pass",
                "5) POINT*_NOT_ESTABLISHED：其余情形",
            ],
            "scope_line_policy": "任何替代/降格/移出项必须在 closeout/scope_lines.json 登记（声明替代物/差异/为何可接受）并经用户签收；未签收即记未实现，不进入 PARTIAL",
            "freeze_after_verdict": "判词一经确定不重跑不改阈翻案",
        },
        "closure_ac_map": {
            "AC-01": "账套 2927 查重登记（LOCK ledger_phase/root/branch + precheck）",
            "AC-02": "precheck_q34.json 逐项可得/不可得/边界（LOCK precheck_sha256）",
            "AC-03": "验收基准 v2 sha256 入 LOCK + citation_coverage_review 双通道记录",
            "AC-04": "LOCK 双签早于首个付费单元（账 2927 0 行 before signs）",
            "AC-05": "N5 钉死 5 场景重建 + N6 两消融位读数",
            "AC-06": "N7/N8 物理 schema + 干净 Isaac 断言/回放",
            "AC-07": "N9 闭环误差曲线达阈与逐轮证据",
            "AC-08": "N10 cousins 机制与功能保持",
            "AC-09": "E4 metrics selfcheck + N11 孪生读数",
            "AC-10": "closeout/table2_deviations.json 11 项偏差与 66 外部锚",
            "AC-11": "closeout/scope_lines.json 完整（SL-01）经用户签收 + sha 绑定",
            "AC-12": "四段式报告 + visual_spec 机判清单（visuals_manifest.json sha/宽度核验）",
            "AC-13": "closure 机判 problems=[]",
            "AC-14": "三签绑终树 + 冷跑零新增红",
            "AC-15": "容器 0 / 显存<=200MiB / 零未授权推送 / 清理顺序清单",
            "AC-16": "closeout/recursive_axis.json 递归性副轴登记",
        },
    }


def build_smoke_criteria() -> dict[str, Any]:
    return {
        "schema": "simpraxis.s2r2.smoke_criteria.v1",
        "note": "交付/管线/契约轴（不含数字阈值）；数字阈值唯一真值在 numeric_compare_table.in_scope_thresholds。",
        "criteria": {
            "stage0": "precheck_q34.json、仪器、LOCK rev/双签、验收基准 sha 绑定、引文覆盖审查入 LOCK",
            "stage1": "钉死 5 场景重建管线跑通（日志/参考相机/产物/.usd|.usdz 交付+打开证据），两消融位读数；失败按失败类登记不静默降格",
            "stage2_twin": "USD/USDZ 物理孪生交付（来源绑定钉死重建场景）：碰撞体/三型关节 limits+drive/柔体布料/流体属性；干净 Isaac 打开断言 + 物理回放",
            "stage2_loop": "自动对比-修正闭环（钉死重建场景）：参考解析→渲染→误差→自动修改→迭代；逐轮证据留存",
            "stage2_cousins": "上游 cousins 机制生成功能保持表亲（结构语义差异+功能验证）",
            "stage3_metrics": "Appendix D 11 指标实现、正负控自检、孪生测量（PyBullet 300 步@240Hz）、Table 2 偏差登记",
            "stage3_closeout": "四段式报告 + 影像留证 + 三签 + 冷跑零新增红 + 容器/显存/推送收尾",
            "cross_cutting": "证据根/日志/哈希可核验；HANDOFF.md 维护；命名中性；成本照报",
        },
        "closing_checks": {
            "AC-15": ["containers==0 (docker ps -aq | wc -l)==0",
                      "gpu_used_mib<=200",
                      "zero_unauthorized_push==true（除用户明确批准窗口）",
                      "cleanup_order_documented (保留 evidence_keep → 删大件前复制引用件)"],
            "PAT_rotation_account": "推送门批准记录须含 PAT 轮换挂账状态（凭据不落盘/不回显/不入日志）",
        },
    }


def build_blind_review() -> dict[str, Any]:
    items = [
        ("SO-1", "source_grounding", "输入为基准 §3 规定公开数据集钉死真实场景（Fruits/HOPE-Video/ARKitScenes），非合成/玩具替代，且双生产物来源可追溯到 source_scene_id/capture sha256"),
        ("SO-2", "source_grounding", "重建管线执行可追溯（逐场景配置/日志/产物哈希），无静默跳过阶段"),
        ("PS-1", "physics_semantics", "USD/USDZ 碰撞体为真实 convex/SDF 且与源几何对应（来源绑定重建场景），缺碰撞或仅占位即 0"),
        ("PS-2", "physics_semantics", "螺纹瓶盖 revolute 关节含 limits+drive，轴向/范围合理"),
        ("PS-3", "physics_semantics", "齿轮 revolute 关节含 limits+drive 与传动关系存在且可读"),
        ("PS-4", "physics_semantics", "抽屉 prismatic 关节含 limits+drive，行程合理"),
        ("PS-5", "physics_semantics", "柔体/布料或流体属性写入 schema 并在回放中实际参与物理（非仅标签）"),
        ("CL-1", "closed_loop", "对比-修正闭环每轮留渲染图、mask IoU/PSNR/SSIM 读数、参数 diff 与接受/拒绝记录，且来源为钉死重建场景"),
        ("CL-2", "closed_loop", "闭环误差随迭代下降并达到预设阈值（N9：mask IoU>=0.85、loc_diff<=0.02、IoU 提升>=0.05、PSNR/SSIM 不退化），曲线与原始读数一致"),
        ("CO-1", "cousins", "表亲经上游机制生成，结构/拓扑/材质语义实质差异显著（非均匀缩放或单参数微调）且功能保持验证通过"),
        ("MT-1", "metrics", "Appendix D 11 指标实现与公式 Eq. S1–S9（含 S1 聚合/S4 IoU>=0.5/Support recall）一致，正负控自检通过"),
        ("MT-2", "metrics", "孪生上 11 指标实测读数齐全（Stability/Penetration 用 PyBullet 300 步@240Hz），Table 2 偏差逐项登记且未伪造外部锚"),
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
            "blinding_mechanism": ("盲评包只含交付物本体（代码/命令原文/产物路径与 sha256/检查清单），"
                                   "不含实现者判词、总分、结果表或方法标签；评审者独立填写 12 项 1/0 结论，"
                                   "揭盲前冻结评审记录"),
            "package_must_include": "命令原文不截断、代码路径与 sha256、说明文本；不含任何总分/声明判词/组别标签",
            "packet_neutral_path_rule": "盲评包路径与文件名不得含组别、方法或结果标签（S2-C 教训），在 runs/blind_packet 下中性命名",
            "disagreement": "design（独立会话，非实现者 praxis_14）裁决并记录理由；未决项按 FAIL 计",
            "severity_definition": {"HIGH": "同一项一通道判 1 另一通道判 0 且未达成一致裁决（未决 HIGH 阻断 E_pass）",
                                    "LOW": "文书/措辞类分歧，不改变 1/0 判定"},
            "freeze_before_unblinding": True,
            "dedup_granularity": "同一根因只计一项（开跑前写死）",
            "pass_aggregation": "每通道逐项 1/0；pass_rate=通过项数/12；E_pass 当且仅当两通道均 >=0.8 且无 HIGH 未决分歧",
        },
    }


def build_visual_spec() -> dict[str, Any]:
    metrics_slugs = {
        "PSNR": "psnr", "SSIM": "ssim", "LPIPS": "lpips",
        "Depth quality": "depth_quality", "Object F1": "object_f1",
        "Position quality": "position_quality",
        "Visible-surface F-score@1cm": "visible_surface_fscore",
        "Stability": "stability", "Penetration quality": "penetration_quality",
        "Support recall": "support_recall", "Surface occupancy IoU": "surface_occupancy_iou",
    }
    return {
        "schema": "simpraxis.s2r2.visual_spec.v1",
        "storage": "/mnt/artifacts/simpraxis/rsi_s2r2/visuals/",
        "manifest": "visuals/visuals_manifest.json",
        "manifest_required_fields": ["path", "sha256", "width_px", "height_px", "kind", "mapped_checks"],
        "files": [
            {"id": "V1", "path_pattern": "stage1/<scene_id>/reference_vs_render.png",
             "min_count": 5, "per": "pinned_5_scenes", "formats": ["png"], "min_width_px": 640,
             "mapped_checks": ["E1.recon_scenes_covered", "E2.reference_parse_tools_executed"]},
            {"id": "V2", "path_pattern": "stage2/twin_structure.png",
             "min_count": 1, "formats": ["png"], "min_width_px": 640,
             "mapped_checks": ["E1.collision_bodies_present_valid", "E1.clean_isaac_open_schema_assertions"]},
            {"id": "V3", "path_pattern": "stage2/physics_replay_contact_sheet.png",
             "min_count": 1, "min_frames": 3, "formats": ["png"], "min_width_px": 640,
             "mapped_checks": ["E1.physics_replay_finite_and_settled"]},
            {"id": "V4", "path_pattern": "stage2/loop_round_<k>.png",
             "min_count": 2, "formats": ["png"], "min_width_px": 640,
             "mapped_checks": ["E2.iterative_rounds_with_evidence", "E2.error_decreases_to_threshold"]},
            {"id": "V5", "path_pattern": "stage2/cousins_compare.png",
             "min_count": 1, "formats": ["png"], "min_width_px": 640,
             "mapped_checks": ["E3.functional_preservation_validated", "E3.non_parametric_variant_distinct"]},
            {"id": "V6", "path_pattern": "stage3/metrics_panels/<metric_slug>.png",
             "min_count": 11, "slugs": metrics_slugs, "formats": ["png"], "min_width_px": 640,
             "mapped_checks": ["E4.measured_on_twins"]},
        ],
        "human_readable": True,
    }


def build_citation_coverage_review() -> dict[str, Any]:
    """验收基准 v2 点 1/点 8 原义逐条映射到机判断言（引文覆盖审查）；缺口=显式 scope line 候选。"""
    mapping = [
        {"criterion": "1-A", "baseline_text": S.BASELINE_POINT1_CRITERIA["1-A"],
         "covered_by": ["E1.recon_scenes_covered", "E1.twin_provenance_bound_to_recon_scene",
                        "E1.collision_bodies_present_valid",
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
         "covered_by": ["E4.physcal_table3_deferred_scope_line"],
         "status": "gap_scope_line_candidate",
         "scope_line": "SL-01：计划 §1.2 不做清单明确不做 R2（视频物理校准），物理校准评测由 Q35（R2）承接；"
                       "本战役不执行 Table 3 口径真实视频评测，仅在报告中登记该缺口。须用户签收 scope line；"
                       "未签收则点 8 记未实现（不能 ESTABLISHED/PARTIAL）。"},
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
        "other_non_scope_deviations": [
            "D-08：Fruits 公开仅 1 段 capture → 5 场景原配比（1+2+2），design 裁定为抽样偏差非 scope line（引文能力未降格；"
            "N5 已按 D-08 钉死 5 场景）",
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

    manifest = {"schema": S.SCHEMA_INSTRUMENTS, "files": {}, "sources": {}}
    for p in (p_table, p_acc, p_smoke, p_blind, p_vis, p_cov):
        manifest["files"][p.name] = {"sha256": _sha(p), "bytes": p.stat().st_size}
    for rel in (S.PAPER_TXT, S.PAPER_PDF):
        sp = out_dir / rel
        if sp.is_file():
            manifest["sources"][rel] = {"sha256": _sha(sp), "bytes": sp.stat().st_size}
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
        "pinned_scenes": S.PINNED_SCENES,
        "datasets": S.DATASETS,
        "weights": S.WEIGHTS,
        "d01": S.D_01,
        "initial_deviations": S.INITIAL_DEVIATIONS,
        "budget": {**S.BUDGET, "disk_free_bytes_at_lock": _precheck_disk()},
        "branch": S.BRANCH,
        "ledger_phase": S.LEDGER_PHASE,
        "evidence_root": S.ROOT,
        "assets_root": S.ASSETS_ROOT,
        "deviation_policy": "偏差登记 append-only（closeout/deviation_registry.json）；LOCK 冻结后规则不改",
        "scope_line_policy": "closeout/scope_lines.json append-only；经用户签收方生效（quote sha 绑定）",
    }


def _precheck_disk():
    import json as _json
    from orchestrator.common.runtime_paths import rsi_s2r2_prereg_dir as _pd
    p = _pd() / "precheck_q34.json"
    try:
        return _json.loads(p.read_text(encoding="utf-8"))["checks"]["disk_avail_bytes"]
    except Exception:
        return None
