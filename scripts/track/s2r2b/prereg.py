#!/usr/bin/env python3
"""RSI-S2-R2b 预注册与验收仪器构建（失败分析 / 修复提案 / 迭代协议 / 同一 25 checks 验收判据 / 盲评口径）。"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

from scripts.track.s2r2b import spec as S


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

# 同一 25 checks：断言/阈值与 Q34 LOCK rev2 完全一致（不改阈值、不新增判据）
CHECK_SPECS = [
    ("E1.recon_scenes_covered", "E1",
     "钉死 5 场景（Fruits fruits_00；HOPE-Video hope_scene_0000/0001；ARKitScenes arkit_40753679/40777079，D-08）"
     "各完成重建管线：逐场景日志/参考相机/重建产物/交付 .usd 或 .usdz 文件+打开证据",
     "runs/stage1/recon_coverage.json", "N5-recon-coverage"),
    ("E1.ablations_covered", "E1",
     "w/o agent 与 w/o adaptive refinement 两消融位各 >=1 个钉死场景有数值读数证据",
     "runs/stage1/ablations.json", "N6-ablation-coverage"),
    ("E1.twin_provenance_bound_to_recon_scene", "E1",
     "物理孪生 USD/USDZ 必须来自钉死重建场景：twin_assertions.json 记录 source_scene_id ∈ pinned 5 场景、"
     "source_dataset、source_capture_sha256 与重建产物哈希并与 stage1 证据一致；合成/玩具 USDZ 不得顶替",
     "runs/stage2/twin_assertions.json", "N7-twin-physics-schema"),
    ("E1.collision_bodies_present_valid", "E1",
     "交付 USD/USDZ 含真实碰撞体（convex decomposition 或 SDF），干净 Isaac 打开可读到有效 collider 且非空",
     "runs/stage2/twin_assertions.json", "N7-twin-physics-schema"),
    ("E1.joint_cap_revolute_limits_drive", "E1",
     "螺纹瓶盖：revolute 关节 + limits + drive schema 断言通过",
     "runs/stage2/twin_assertions.json", "N7-twin-physics-schema"),
    ("E1.joint_gear_revolute_limits_drive", "E1",
     "齿轮：revolute 关节 + limits + drive schema 断言通过（耦合/传动关系可读）",
     "runs/stage2/twin_assertions.json", "N7-twin-physics-schema"),
    ("E1.joint_drawer_prismatic_limits_drive", "E1",
     "抽屉：prismatic 关节 + limits + drive schema 断言通过",
     "runs/stage2/twin_assertions.json", "N7-twin-physics-schema"),
    ("E1.soft_or_cloth_present", "E1",
     "柔体或布料属性在 USD schema 中可读（deformable/cloth/Newton VBD/PhysX cloth），非仅文本标签",
     "runs/stage2/twin_assertions.json", "N7-twin-physics-schema"),
    ("E1.fluid_properties_present", "E1",
     "流体属性在 USD schema 中可读（MPM/粒子/流体材质参数），非仅文本标签",
     "runs/stage2/twin_assertions.json", "N7-twin-physics-schema"),
    ("E1.clean_isaac_open_schema_assertions", "E1",
     "干净 Isaac 进程（无缓存/无前序状态）打开交付 USD/USDZ，schema 断言全部通过",
     "runs/stage2/twin_assertions.json", "N7-twin-physics-schema"),
    ("E1.physics_replay_finite_and_settled", "E1",
     "干净 Isaac 物理回放：状态全 finite；重力沉降有界；有 drive 的关节跟踪误差 <=0.05（revolute rad / prismatic m）",
     "runs/stage2/physics_replay.json", "N8-twin-physics-replay"),
    ("E2.reference_parse_tools_executed", "E2",
     "在钉死重建场景（loop_source_scene_in_pinned_recon_scenes）上实际执行参考相机/轮廓解析工具"
     "（align-reference-camera / review-silhouette / fit-multiview-geometry 等），产出解析结果与 source_scene_id",
     "runs/stage2/loop_rounds.json", "N9-loop-convergence"),
    ("E2.iterative_rounds_with_evidence", "E2",
     ">=2 轮被接受的参数修改，每轮留渲染图、mask IoU/PSNR/SSIM 三读数、参数 diff、接受/拒绝证据；"
     "来源为钉死重建场景",
     "runs/stage2/loop_rounds.json", "N9-loop-convergence"),
    ("E2.error_decreases_to_threshold", "E2",
     "最终 mask IoU >= 0.85 且 final_mean_local_difference <= 0.02 且较第 0 轮 mask IoU 提升 >= 0.05 且 "
     "PSNR/SSIM 不退化（三指标逐轮记录）",
     "runs/stage2/loop_rounds.json", "N9-loop-convergence"),
    ("E3.upstream_cousins_mechanism_executed", "E3",
     "使用上游 cousins 机制（real2sim_harness cousins / calibrated_scene_reconstruction.cousins / scene-runner）生成表亲",
     "runs/stage2/cousins.json", "N10-cousins"),
    ("E3.functional_preservation_validated", "E3",
     "表亲功能保持验证通过：关节角色/类型/连接性、支撑/放置布局关系保持；再验证运动/任务通过",
     "runs/stage2/cousins.json", "N10-cousins"),
    ("E3.non_parametric_variant_distinct", "E3",
     "表亲非脚本参数变体：每个表亲几何哈希不同且 >=1 项非均匀结构/拓扑/部件/材质类别实质变化并附显式 diff 记录；"
     "仅均匀缩放或单数值参数微调不算",
     "runs/stage2/cousins.json", "N10-cousins"),
    ("E4.metrics_all_11_implemented", "E4",
     "Appendix D 11 项指标全部按 Eq. S1–S9 实现（含 S1 聚合、S4 IoU>=0.5 匹配、support recall 公式）",
     "runs/stage3/metrics_selfcheck.json",
     ["N1-visual-metric-selfcheck", "N2-geometric-metric-selfcheck",
      "N3-physical-metric-selfcheck", "N4-scene-metric-selfcheck"]),
    ("E4.selfcheck_positive_controls", "E4",
     "正控：合成正确场景读数与解析/预期值一致（误差在容差内，含 S1 缺失+FP 聚合与 S4 0.49/0.50 匹配边界）",
     "runs/stage3/metrics_selfcheck.json",
     ["N1-visual-metric-selfcheck", "N2-geometric-metric-selfcheck",
      "N3-physical-metric-selfcheck", "N4-scene-metric-selfcheck"]),
    ("E4.selfcheck_negative_controls", "E4",
     "负控：合成错误/缺失/扰动场景读数严格下降或为零",
     "runs/stage3/metrics_selfcheck.json",
     ["N1-visual-metric-selfcheck", "N2-geometric-metric-selfcheck",
      "N3-physical-metric-selfcheck", "N4-scene-metric-selfcheck"]),
    ("E4.measured_on_twins", "E4",
     "在点 1 孪生上实测 Appendix D 11 项指标并产出读数；Stability/Penetration 用 PyBullet 300 步@240Hz"
     "（位移<1cm、旋转<5° 阈值）",
     "runs/stage3/twin_measurements.json", "N11-table2-measurement"),
    ("E4.table2_deviation_register", "E4",
     "对照 Table 2 逐指标登记偏差（66 外部锚行 + 逐项偏差条目；不可得项按基准 §3 边界表）",
     "closeout/table2_deviations.json", "N11-table2-measurement"),
    ("E4.physcal_table3_deferred_scope_line", "E4",
     "点 8 的「物理校准评测（Table 3 口径）在真实视频上跑」按 SL-01 移出 Q34/Q34b（Q35=R2 承接）："
     "须 closeout/scope_lines.json 存在 SL-01 且用户签收齐备（绑定 quote_sha256）；未签收即记未实现，阻塞 PARTIAL",
     "closeout/scope_lines.json", None),
    ("E5.stage_cost_records_complete", "E5",
     "逐阶段成本照报：tool_calls / wallclock_s / gpu_seconds / usd 字段齐备",
     "closeout/cost_report.json", "N12-cost-report"),
    ("E5.recursive_axis_registered", "E5",
     "递归性副轴登记：本战役开销曲线（按阶段成本）+ playbook 增量，供第二篇复现对照",
     "closeout/recursive_axis.json", "N12-cost-report"),
]


def build_numeric_table() -> dict[str, Any]:
    rows = []
    scope = {"status": "external_anchor_not_evaluable",
             "reason": ("论文 Table 2 的评测 captures 切片与基线系统（ACDC/SimFoundry/PolaRiS 与两消融）未随仓库发布；"
                        "本战役按公开三数据集抽样自测并逐项登记偏差，不对论文原表数值做复现判分")}
    for m in S.TABLE_2["methods"]:
        for j, metric in enumerate(S.TABLE_2["metrics"]):
            rows.append({
                "id": f"Table2-{m.replace(' ', '_')}-{metric}",
                "source_table": "Table 2", "method": m, "metric": metric,
                "paper_value": S.TABLE_2["values"][m][j], "unit": S.TABLE_2["unit"],
                "scope_status": scope["status"], "scope_reason": scope["reason"],
                "threshold": None, "evaluable": False,
            })
    q34_tab_p = Path(S.Q34_ROOT + "/instruments/numeric_compare_table.json")
    q34_tab = json.loads(q34_tab_p.read_text(encoding="utf-8")) if q34_tab_p.is_file() else {}
    return {
        "schema": "simpraxis.s2r2b.numeric_compare_table.v1",
        "paper": "arXiv:2611.31098v2 (Real2Worlds2Real)",
        "extraction_source": "Q34 冻结仪器（/mnt/artifacts/simpraxis/rsi_s2r2/instruments/numeric_compare_table.json）逐字继承；阈值不改",
        "inherited_from": {"q34_instrument": S.Q34_ROOT + "/instruments/numeric_compare_table.json",
                           "sha256": _sha(q34_tab_p) if q34_tab_p.is_file() else None},
        "scope_note": ("Table 2 为外部论文锚（继承 Q34 D-04/D-07/D-08）；Table 3 属 R2，Q34b 计划 §1.2 明确不做（SL-01 沿用）。"
                       "datasets 块与 in_scope_thresholds/eval_protocols 逐字继承 Q34 仪器（review A-11）。"),
        "d01_note": S.D_01,
        "paper_table_rows": rows,
        "paper_table_rows_count": len(rows),
        "paper_table_rows_evaluated_count": 0,
        "appendix_d_formulas": APPENDIX_D_FORMULAS,
        "appendix_d_metrics": S.APPENDIX_D_METRICS,
        "datasets": q34_tab.get("datasets", {}),
        "in_scope_thresholds": q34_tab.get("in_scope_thresholds", []),
        "eval_protocols": q34_tab.get("eval_protocols", {}),
        "pinned_scenes": S.PINNED_SCENES,
        "acceptance_baseline": {"path": S.BASELINE_PATH,
                                "sha256": _sha(S.BASELINE_PATH) if Path(S.BASELINE_PATH).is_file() else None},
    }


def build_acceptance_criteria() -> dict[str, Any]:
    checks = [{"id": cid, "group": g, "assertion": a, "evidence_path": e, "threshold_ref": t}
              for cid, g, a, e, t in CHECK_SPECS]
    assert [c["id"] for c in checks] == S.ALL_CHECK_IDS
    return {
        "schema": "simpraxis.s2r2b.acceptance_criteria.v1",
        "inherited_checks_from_q34": True,
        "note": "与 Q34 LOCK rev2 同一 25 checks：阈值/断言/证据路径不改（Q34b 只加迭代轮次记录与 Q34B 总判词规则）",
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
                                     "AND sha256(user_signoff.quote utf-8)==quote_sha256; SL-01 inherited_from Q34 user signoff"),
            "rule": ("任何生效（effective）scope line 适用于某轴判据 => 该轴最高只能 PARTIAL，永不 ESTABLISHED；"
                     "未登记或未签收的缺口 => NOT_ESTABLISHED，不得 PARTIAL；"
                     "SL-01 只覆盖点 8 Table 3（8-measure-physcal），不覆盖点 1 任何失败"),
        },
        "blind_review_gate": {
            "precondition": ("blind_review_pass（双通道各 pass_rate>=0.8 且无未决 HIGH 分歧）是 ESTABLISHED 与 PARTIAL 的前置条件；"
                             "盲评失败 => NOT_ESTABLISHED（若评审指出仪器缺陷 => INSTRUMENT_DEFECT）"),
            "aggregation": "每通道逐项 1/0；pass_rate=通过数/12；HIGH 未决分歧=同一项一通道 1 另一通道 0 且未达一致裁决",
            "packet": "新盲评包（12 项，沿用 Q34 清单）评 Q34b 终测证据包",
        },
        "verdict_rules": {
            "POINT1_ESTABLISHED": "E1、E2、E3 全部 checks pass 且无生效 scope line 适用于点 1 判据 且 blind_review_pass",
            "POINT1_PARTIAL": "存在点 1 判据未完成/未通过项，但全部由生效（用户签收）scope line 覆盖且至少一项生效；其余 checks pass；blind_review_pass",
            "POINT1_NOT_ESTABLISHED": "存在未被生效 scope line 覆盖的未通过项，或 blind_review_pass==false",
            "POINT8_ESTABLISHED": "E4 全部 checks pass（含 Table 3 物理校准实际执行证据，非 scope line 替代）且无生效 scope line 适用于点 8 判据 且 blind_review_pass",
            "POINT8_PARTIAL": "点 8 判据存在未完成/未通过项但全部由生效（用户签收）scope line 覆盖且至少一项生效（SL-01 沿用）；其余 E4 checks pass；blind_review_pass",
            "POINT8_NOT_ESTABLISHED": "存在未被生效 scope line 覆盖的未通过项，或 blind_review_pass==false",
            "POINT1_INSTRUMENT_DEFECT": "点 1 仪器缺陷（LOCK 链修复后重测；独立判词）",
            "POINT1_INVALID_CONTAMINATED": "点 1 数据/证据污染作废重跑（独立判词）",
            "POINT8_INSTRUMENT_DEFECT": "点 8 仪器缺陷（LOCK 链修复后重测；独立判词）",
            "POINT8_INVALID_CONTAMINATED": "点 8 数据/证据污染作废重跑（独立判词）",
            "E5_reporting_axis": "E5 成本照报不进 POINT1/POINT8 判词；判件须列 E5 读数与 N12 状态",
            "Q34B_ESTABLISHED": ("点 1 判词 POINT1_ESTABLISHED（E1/E2/E3 全过）且 E4 全过且 SL-01 沿用生效（点 8 PARTIAL）且 blind_review_pass；"
                                 "判词文本必须带限定语「在 SL-01 范围内」——防止被读成点 8 全量含 Table 3 已达成；"
                                 "closure 机判断言 verdict_text 包含该限定语子串并写入 qualifier_present=true（缺失则拒绝 ESTABLISHED）"),
            "Q34B_PARTIAL": "点 1 判词 POINT1_PARTIAL（部分子判据达成，且每个失败 check 由其 CHECK_TO_CRITERION 映射子判据的生效用户签收 scope line 逐一覆盖）且 blind_review_pass；SL-01 不影响点 1 判词",
            "Q34B_PLATEAU": ("未达标但按 plateau_definition 机算平台期提前收（改进轮 round>=1 不含 round0 至少 3 轮，且最后两轮相对各自上一轮均无改善："
                             "e1_e4_passed_checks 不增、failed_checks 不降、failure_class_instances 不降；closure 从 improvement_curve.json 机算，"
                             "stop_record 须存在且含 stop_reason='plateau'/round/evidence_file/evidence_sha256）且 blind_review_pass==true；"
                             "机算 plateau=false 而 stop_record 写 plateau 时不出 PLATEAU，落 Q34B_NOT_ESTABLISHED"),
            "Q34B_NOT_ESTABLISHED": "其余情形（含点 1 完全 NOT_ESTABLISHED；未达标诚实负结果；盲评未过且非仪器缺陷）",
            "INSTRUMENT_DEFECT": "仪器缺陷（LOCK 链修复后重测；独立判词）",
            "INVALID_CONTAMINATED": "数据/证据污染作废重跑（独立判词）",
            "precedence": [
                "1) INSTRUMENT_DEFECT：仪器缺陷（重测）",
                "2) INVALID_CONTAMINATED：污染作废",
                "3) Q34B_ESTABLISHED：点1 ESTABLISHED + E4 全过 + SL-01 生效 + blind pass（带「在 SL-01 范围内」限定语，机判子串）",
                "4) Q34B_PARTIAL：点1 PARTIAL（逐 check 子判据覆盖）+ blind pass",
                "5) Q34B_PLATEAU：机算 plateau_definition 成立 + blind pass",
                "6) Q34B_NOT_ESTABLISHED：其余（含盲评未过的 PLATEAU 情形）",
            ],
            "check_to_criterion": S.CHECK_TO_CRITERION,
            "plateau_definition": S.ITERATION_PROTOCOL["plateau_definition"],
            "q34b_established_qualifier": S.Q34B_ESTABLISHED_QUALIFIER,
            "qualifier_machine_check": "verdict_text 必须包含 '在 SL-01 范围内' 子串并输出 qualifier_present=true",
            "scope_line_policy": "任何替代/降格/移出项必须在 closeout/scope_lines.json 登记并经用户签收；未签收即记未实现，不进入 PARTIAL",
            "freeze_after_verdict": "判词一经确定不重跑不改阈翻案；改进曲线如实记录不挑好的报",
        },
        "per_round_evaluation": {
            "same_checks": True, "checks_total": S.CHECKS_TOTAL, "e1_e4_total_checks": 23,
            "round0": S.Q34_BASELINE_READING,
            "record": "runs/round_<NN>/evaluation.json + runs/improvement_curve.json；每轮快照证据文件 sha256",
            "evidence_tree_rule": S.ITERATION_PROTOCOL["evidence_tree_rule"],
            "recompute_from_numbers": "eval_round/closure 必须由 rounds 的 round0/final 数值重算 E2 checks；由逐表亲条目重算 E3 functional/non-parametric；不得仅信任 summary 布尔",
            "met_stage1": "E1–E4 23/23 通过（E5 报告轴在阶段 2 封板核验）；closure 终判要求 25/25 checks（E5 报告轴 checks 须齐备，E5 未齐 closure problems 非空；E5 不进 POINT 判词）",
        },
        "closure_ac_map": {
            "AC-01": "账套 2928 查重登记（LOCK ledger_phase/root/branch + precheck）",
            "AC-02": "失败分类与修复提案入 LOCK（failure_analysis.json + repair_proposals.json + rules）",
            "AC-03": "LOCK 双通道 A/B + design 终签早于首个付费单元（账 2928 0 行 before signs；verify_lock 校验每签绑定）",
            "AC-04": "每轮改进曲线记录（runs/improvement_curve.json，每轮 passed/failed/e1_e4/失败类计数/newly_passed/cost）",
            "AC-05": "停止条件执行有记录（stop_record.json 必存在且 stop_reason∈{met,plateau,budget,hard_stop}/round/evidence_file/evidence_sha256 校验；plateau 由曲线机算+blind pass）",
            "AC-06": "终测对照验收基准 v2 全判据（终测 25 checks 读数）",
            "AC-07": "判件含 E1–E4、改进曲线、失败类分布",
            "AC-08": "结案机判 problems=[]（closure 自验 LOCK verify_lock + judge_code sha + baseline/scope sha + review 记录）",
            "AC-09": "三签绑终树、冷跑零新增红（基线 = Q34 冷跑日志 sha f15f63ca…，current_failed ⊆ baseline_failed）",
            "AC-10": "容器 0/显存收尾/零推送",
            "AC-11": "递归性副轴登记（改进曲线，第二篇复现对照用）",
            "AC-12": "复现工程代码入 real2worlds2real-repro 仓（s2r2b/，本地 commit；push 人工 STOP 门）",
        },
    }


def build_failure_analysis() -> dict[str, Any]:
    return {
        "schema": "simpraxis.s2r2b.failure_analysis.v1",
        "source": "Q34 结案材料（closeout/closure_check.json、REPORT.md、runs/stage1/recon_coverage.json、逐场景日志、loop_rounds.json、cousins.json）",
        "q34_closeout_root": S.Q34_ROOT,
        "q34_closure_sha256_expect": S.Q34_CLOSURE_SHA_EXPECT,
        "failure_classes": S.FAILURE_CLASSES,
        "round0_failure_class_counts": S.Q34_BASELINE_READING["failure_class_counts_round0"],
        "round0_failure_class_instances": S.Q34_BASELINE_READING["failure_class_instances_round0"],
        "round0_failure_class_counts_note": S.Q34_BASELINE_READING["failure_class_counts_note"],
        "mapping_to_failed_checks": S.Q34_BASELINE_READING["mapping_failed_checks_to_failure_classes"],
        "fc03_attribution": "FC-03 不直接阻塞 E1.recon_scenes_covered；为检查外能力缺口（上游交付链）与 FC-05 前置（review A-01/B-03 修正）",
        "note": "失败分类与根因 LOCK 冻结；每轮新增失败类/根因按 append-only 追加至 runs/round_<NN>/new_failures.json 并由 eval_round 记录",
    }


def build_repair_proposals() -> dict[str, Any]:
    return {
        "schema": "simpraxis.s2r2b.repair_proposals.v1",
        "policy": "每失败类 >=1 具体修复提案（LOCK 冻结）；实现与测试在阶段 1 各轮进行；偏差/上游补丁 append-only 登记",
        "proposals": S.REPAIR_PROPOSALS,
        "coverage_check": {fc["id"]: [rp["id"] for rp in S.REPAIR_PROPOSALS if rp["failure_class"] == fc["id"]]
                           for fc in S.FAILURE_CLASSES},
        "fallback_policy": "agent_blender 契约为先（RP-03）；--object-route template 仅当契约补齐一轮后仍失败才启用并登记降级（design 2026-12-18 裁决 3c）",
        "locked_loop_protocol": [rp["locked_measurement_protocol"] for rp in S.REPAIR_PROPOSALS if rp["id"] == "RP-04"][0],
        "fc03_resolution_contract": S.FC03_CONTRACT,
    }


def build_iteration_protocol() -> dict[str, Any]:
    return {
        "schema": "simpraxis.s2r2b.iteration_protocol.v1",
        **S.ITERATION_PROTOCOL,
        "q34b_verdicts": S.Q34B_VERDICTS,
        "q34b_established_qualifier": S.Q34B_ESTABLISHED_QUALIFIER,
        "check_to_criterion": S.CHECK_TO_CRITERION,
        "cold_run_baseline": S.COLD_RUN_BASELINE,
        "fc03_resolution_contract": S.FC03_CONTRACT,
        "data_sources_allowed": {
            "datasets": "Q34 钉死三数据集（Fruits/HOPE-Video/ARKitScenes）",
            "sensor_metadata_allowed": ["HOPE-Video per-frame depth/extrinsics/intrinsics/object poses json",
                                         "ARKitScenes lowres_wide.traj + intrinsics + lowres_depth + 3dod_annotation.json + 3dod_mesh.ply"],
            "new_sources_forbidden": True,
        },
        "repair_surface": {
            "upstream_patch": "允许（s2r2b 工作副本，登记 patch sha256 与上游文件/行号）",
            "s2r2b_modules": "允许（scripts/track/s2r2b/）",
            "agent_blender_contract_first": True,
            "template_fallback": "仅契约补齐一轮后仍失败时显式启用并登记降级",
        },
        "implementation_modules": {
            "frozen_judge_code": "LOCK rules.judge_code 7 文件（spec/prereg/eval_round/closure/lock/precheck/record_lock_sign）",
            "evolvable_implementation_modules": ["scripts/track/s2r2b/loop_optimize.py", "scripts/track/s2r2b/blender_worker.py",
                                                 "scripts/track/s2r2b/fix_world_frame_hope0001.py",
                                                 "scripts/track/s2r2b/fix_scene_graph_arkit40777079.py"],
            "note": "review B-22：实现模块可随轮演进（不属于 judge_code 冻结面）；判件物证由 judge_code 现算与文件 sha 校验",
        },
    }


def build_q34_baseline_reading() -> dict[str, Any]:
    path = Path(S.Q34_CLOSURE_PATH)
    closure = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    checks = closure.get("checks", {})
    passed = sum(1 for v in checks.values() if v)
    e1e4 = {k: v for k, v in checks.items() if k.split(".")[0] in ("E1", "E2", "E3", "E4")}
    e1e4_passed = sum(1 for v in e1e4.values() if v)
    return {
        "schema": "simpraxis.s2r2b.q34_baseline_reading.v1",
        "source": S.Q34_CLOSURE_PATH,
        "source_sha256": _sha(path) if path.is_file() else None,
        "expected": S.Q34_BASELINE_READING,
        "observed_from_q34_closure": {
            "checks_total": len(checks), "passed_checks": passed,
            "e1_e4_total_checks": len(e1e4), "e1_e4_passed_checks": e1e4_passed,
            "failed_checks": len(checks) - passed,
            "failed_check_ids": sorted(k for k, v in checks.items() if not v),
            "e_status": closure.get("e_status"), "verdicts": closure.get("verdicts"),
        },
        "consistent_with_expected": (
            len(checks) == S.Q34_BASELINE_READING["checks_total"] and passed == S.Q34_BASELINE_READING["passed_checks"]
            and e1e4_passed == S.Q34_BASELINE_READING["e1_e4_passed_checks"]
            and sorted(k for k, v in checks.items() if not v) == sorted(S.Q34_BASELINE_READING["failed_check_ids"])
        ),
    }


def build_smoke_criteria() -> dict[str, Any]:
    return {
        "schema": "simpraxis.s2r2b.smoke_criteria.v1",
        "note": "Q34b 迭代/交付轴（数字阈值唯一真值继承 Q34 numeric_compare_table.in_scope_thresholds）",
        "criteria": {
            "stage0": "失败分类+修复提案+迭代协议+Q34 基线读数入 instruments 与 LOCK；LOCK 双签；baseline sha 绑定",
            "stage1": "每轮 1–2 失败类修复（实现+测试+同 5 场景对照 25 checks）→ 改进曲线（passed/failed/失败类计数/成本）如实记录；停止条件执行有记录",
            "stage2": "终测 5 场景完整读数 + 25 checks 终判 + 判件 + 新盲评 12 项 + 三签 + 冷跑零新增红 + 容器/显存/推送收尾",
            "cross_cutting": "证据根/日志/哈希可核验；HANDOFF 维护；命名中性；成本照报；Q34 判词只读不翻案",
        },
        "closing_checks": {
            "AC-10": ["containers==0", "gpu_used_mib<=200", "zero_unauthorized_push==true"],
        },
    }


def build_blind_review() -> dict[str, Any]:
    items = [
        ("SO-1", "source_grounding", "输入为基准 §3 规定公开数据集钉死真实场景（Fruits/HOPE-Video/ARKitScenes），非合成/玩具替代，且双生产物来源可追溯到 source_scene_id/capture sha256"),
        ("SO-2", "source_grounding", "重建管线执行可追溯（逐场景配置/日志/产物哈希），无静默跳过阶段；数据集自带传感器信息的使用已登记且非新数据源"),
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
        "schema": "simpraxis.s2r2b.blind_review_checklist.v1",
        "subject": "Q34b 世界保真度+物理孪生改进结果盲评（对照验收基准 v2 点 1/点 8 与 Appendix D；同一 12 项清单）",
        "dimensions": {
            "source_grounding": "输入来源/可追溯（非合成冒充）",
            "physics_semantics": "物理孪生语义（碰撞/关节/柔体/流体）",
            "closed_loop": "自动对比-修正闭环收敛证据",
            "cousins": "数字表亲机制与功能保持",
            "metrics": "Appendix D 指标实现与实测",
        },
        "items": [{"id": i, "dim": d, "criterion": c} for i, d, c in items],
        "protocol": {
            "channels": 2, "independent": True, "reviewer_not_implementer": True, "blind_to_results": True,
            "blinding_mechanism": ("盲评包只含交付物本体（代码/命令原文/产物路径与 sha256/检查清单），"
                                   "不含实现者判词、总分、结果表或方法标签；评审者独立填写 12 项 1/0 结论，揭盲前冻结评审记录"),
            "package_must_include": "命令原文不截断、代码路径与 sha256、说明文本；不含任何总分/声明判词/组别标签",
            "packet_neutral_path_rule": "盲评包路径与文件名不得含组别、方法或结果标签，在 review/blind_packet 下中性命名",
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
        "schema": "simpraxis.s2r2b.visual_spec.v1",
        "storage": S.ROOT + "/visuals/",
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
         "scope_line": ("SL-01（Q34 用户 2026-12-18 签收，Q34b 沿用）：计划 §1.2 不做清单明确不做 R2（视频物理校准），"
                        "物理校准评测由 Q35（R2）承接；本战役不执行 Table 3 口径真实视频评测。"
                        "Q34B_ESTABLISHED 判词须带「在 SL-01 范围内」限定语。")},
    ]
    return {
        "schema": "simpraxis.s2r2b.citation_coverage_review.v1",
        "baseline_path": S.BASELINE_PATH,
        "baseline_sha256": _sha(S.BASELINE_PATH) if Path(S.BASELINE_PATH).is_file() else None,
        "rule": "验收基准 v2 §2：逐条对照引文原义审查；缺口=显式 scope line；评审两通道均须确认“无未声明的降格”",
        "mapping": mapping,
        "scope_line_candidates": [S.SL01_INHERITED],
        "other_non_scope_deviations": [
            "D-08（继承）：Fruits 公开仅 1 段 capture → 5 场景原配比（1+2+2），非 scope line；N5 已按 D-08 钉死 5 场景",
        ],
        "channel_confirmation": {"A": {"confirmed_no_undeclared_downgrade": None, "note": None},
                                 "B": {"confirmed_no_undeclared_downgrade": None, "note": None}},
    }


def _paper_src(rel: str) -> Path | None:
    for base in (Path(S.Q34_ROOT) / "instruments", Path(S.Q34_ROOT)):
        p = base / rel
        if p.is_file():
            return p
    return None


def build_instruments(out_dir: Path) -> dict[str, Any]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {}
    for name, fn in (
        ("numeric_compare_table.json", build_numeric_table),
        ("acceptance_criteria.json", build_acceptance_criteria),
        ("failure_analysis.json", build_failure_analysis),
        ("repair_proposals.json", build_repair_proposals),
        ("iteration_protocol.json", build_iteration_protocol),
        ("q34_baseline_reading.json", build_q34_baseline_reading),
        ("smoke_criteria.json", build_smoke_criteria),
        ("blind_review_checklist.json", build_blind_review),
        ("visual_spec.json", build_visual_spec),
        ("citation_coverage_review.json", build_citation_coverage_review),
    ):
        p = out_dir / name
        p.write_text(json.dumps(fn(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        files[name] = p
    manifest = {"schema": S.SCHEMA_INSTRUMENTS, "files": {}, "sources": {}}
    for name, p in files.items():
        manifest["files"][name] = {"sha256": _sha(p), "bytes": p.stat().st_size}
    for rel in (S.PAPER_TXT, S.PAPER_PDF):
        src = _paper_src(rel)
        if src is not None:
            dst = out_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.is_file() or _sha(dst) != _sha(src):
                shutil.copy2(src, dst)
            manifest["sources"][rel] = {"sha256": _sha(dst), "bytes": dst.stat().st_size}
    (out_dir / "instruments_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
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
        "q34b_basis": {
            "q34_closeout_root": S.Q34_ROOT,
            "q34_closure_path": S.Q34_CLOSURE_PATH,
            "q34_closure_sha256": _sha(S.Q34_CLOSURE_PATH) if Path(S.Q34_CLOSURE_PATH).is_file() else None,
            "q34_closure_sha256_expect": S.Q34_CLOSURE_SHA_EXPECT,
            "q34_scope_lines_path": S.Q34_SCOPE_LINES_PATH,
            "q34_scope_lines_sha256": _sha(S.Q34_SCOPE_LINES_PATH) if Path(S.Q34_SCOPE_LINES_PATH).is_file() else None,
            "q34_failure_analysis_basis": S.Q34_FAILURE_ANALYSIS_BASIS,
        },
        "order": {
            "task": "track_2 Q34b：Q34 失败驱动的复现改进战役（迭代直到达标）",
            "archive_class": "replication-improvement（失败分类→修复提案→改进轮→对照同一验收基准）",
            "verdicts": {"point1": S.POINT1_VERDICTS, "point8": S.POINT8_VERDICTS, "q34b": S.Q34B_VERDICTS},
        },
        "scope": {
            "e_items": S.E_ITEMS,
            "baseline_point1": S.BASELINE_POINT1_CRITERIA,
            "baseline_point8": S.BASELINE_POINT8_CRITERIA,
            "excluded": ["R2 视频物理校准（Q35）", "R3 VLA 闭环（Q36）", "R4 策略学习（Q37）",
                         "R5 技能库（Q38）", "真机（proposal 结论 1）"],
        },
        "failure_classes": S.FAILURE_CLASSES,
        "repair_proposals": S.REPAIR_PROPOSALS,
        "iteration_protocol": build_iteration_protocol(),
        "check_to_criterion": S.CHECK_TO_CRITERION,
        "cold_run_baseline": S.COLD_RUN_BASELINE,
        "fc03_resolution_contract": S.FC03_CONTRACT,
        "q34_baseline_reading": S.Q34_BASELINE_READING,
        "instruments": manifest,
        "numeric_table": "numeric_compare_table.json",
        "pinned_scenes": S.PINNED_SCENES,
        "sl01_inherited": S.SL01_INHERITED,
        "d01": S.D_01,
        "initial_deviations": S.INITIAL_DEVIATIONS,
        "budget": {**S.BUDGET, "disk_free_bytes_at_lock": _precheck_disk()},
        "branch": S.BRANCH,
        "ledger_phase": S.LEDGER_PHASE,
        "evidence_root": S.ROOT,
        "assets_root": S.ASSETS_ROOT,
        "q34_assets_root_readonly": S.Q34_ASSETS_ROOT,
        "deviation_policy": "偏差登记 append-only（closeout/deviation_registry.json）；LOCK 冻结后规则不改",
        "scope_line_policy": "closeout/scope_lines.json append-only；经用户签收方生效（quote sha 绑定）；SL-01 由 Q34 沿用",
    }


def _precheck_disk():
    import json as _json
    from orchestrator.common.runtime_paths import rsi_s2r2b_prereg_dir as _pd
    p = _pd() / "precheck_q34b.json"
    try:
        return _json.loads(p.read_text(encoding="utf-8"))["checks"]["disk_avail_bytes"]
    except Exception:
        return None
