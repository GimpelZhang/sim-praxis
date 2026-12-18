#!/usr/bin/env python3
"""RSI-S2-R2c（Q34c 平台期诊断+改进战役）冻结口径单一真值。

计划：~/文档/RSI_S2R2c_Plan_detailed.md v1.0（用户 2026-12-18 指示执行=Gate1；
design 2026-12-18 六项口径裁决见台账 §1.0）。
验收边界：~/文档/RSI_Q33_验收基准_v2.md 点 1（A/B/C/D）+ 点 8 判据（sha 绑定 LOCK）。
基线材料：Q34b 结案 /mnt/artifacts/simpraxis/rsi_s2r2b/closeout/（只读；判词不翻案）。
账 2929 / 分支 rsi-s2r2c / 根 /mnt/artifacts/simpraxis/rsi_s2r2c。
工作资产根 /mnt/assets/simpraxis/rsi_s2r2c（Q34/Q34b 只读资产复用）。
"""
from __future__ import annotations

from scripts.track.s2r2b import spec as S2B

# ---------------------------------------------------------------------------
# schema 标识
# ---------------------------------------------------------------------------
SCHEMA_PREREG = "simpraxis.s2r2c.prereg.v1"
SCHEMA_LOCK = "simpraxis.s2r2c.prereg_lock.v1"
SCHEMA_INSTRUMENTS = "simpraxis.s2r2c.instruments.v1"
SCHEMA_DIAGNOSIS = "simpraxis.s2r2c.diagnosis_report.v1"
SCHEMA_ROUND_EVAL = "simpraxis.s2r2c.round_evaluation.v1"
SCHEMA_CURVE = "simpraxis.s2r2c.improvement_curve.v1"
SCHEMA_CLOSURE = "simpraxis.s2r2c.closure_check.v1"
SCHEMA_INHERITED = "simpraxis.s2r2c.inherited_from_q34b.v1"

# ---------------------------------------------------------------------------
# 路径与冻结输入
# ---------------------------------------------------------------------------
PLAN_PATH = "/home/vipuser/文档/RSI_S2R2c_Plan_detailed.md"
BASELINE_PATH = S2B.BASELINE_PATH
TASK_SOURCE_PATH = S2B.TASK_SOURCE_PATH
PROPOSAL_PATH = S2B.PROPOSAL_PATH

Q34_ROOT = S2B.Q34_ROOT
Q34_CLOSURE_PATH = S2B.Q34_CLOSURE_PATH
Q34_SCOPE_LINES_PATH = S2B.Q34_SCOPE_LINES_PATH
Q34_CLOSURE_SHA_EXPECT = S2B.Q34_CLOSURE_SHA_EXPECT
Q34_SCOPE_LINES_SHA_EXPECT = S2B.SL01_INHERITED["inherited_from_sha256"]

Q34B_ROOT = "/mnt/artifacts/simpraxis/rsi_s2r2b"
Q34B_CLOSURE_PATH = Q34B_ROOT + "/closeout/closure_check.json"
Q34B_CLOSURE_SHA_EXPECT = "e1f1f7cc16cbb2a96b4967a1e102ceddda4036e6e63fdd144372476876e6aff0"
Q34B_SCOPE_LINES_PATH = Q34B_ROOT + "/closeout/scope_lines.json"
Q34B_SCOPE_LINES_SHA_EXPECT = "70f3f38aad023777d738952404a0d44f9901238b7ac72c018d6abb8f7b2a1073"
Q34B_IMPROVEMENT_CURVE_PATH = Q34B_ROOT + "/runs/improvement_curve.json"
Q34B_TABLE2_DEVIATIONS_PATH = Q34B_ROOT + "/closeout/table2_deviations.json"
Q34B_REPORT_PATH = Q34B_ROOT + "/closeout/REPORT.md"

LEDGER_PHASE = 2929
BRANCH = "rsi-s2r2c"
ROOT = "/mnt/artifacts/simpraxis/rsi_s2r2c"
ASSETS_ROOT = "/mnt/assets/simpraxis/rsi_s2r2c"
Q34_ASSETS_ROOT = S2B.Q34_ASSETS_ROOT
Q34B_ASSETS_ROOT = "/mnt/assets/simpraxis/rsi_s2r2b"
UPSTREAM_REPO_Q34 = S2B.UPSTREAM_REPO_Q34
UPSTREAM_WORK_Q34B = Q34B_ASSETS_ROOT + "/upstream/real2worlds2real"
UPSTREAM_WORK = ASSETS_ROOT + "/upstream/real2worlds2real"
UPSTREAM_HEAD_EXPECT = S2B.UPSTREAM_HEAD_EXPECT
PAPER_TXT = S2B.PAPER_TXT
PAPER_PDF = S2B.PAPER_PDF

# 复用既有只读工具（venv/Blender/ffmpeg/Isaac）
WEIGHTS_HOST_PY = S2B.WEIGHTS_HOST_PY
BLENDER_BIN = S2B.BLENDER_BIN
FFMPEG_BIN = S2B.FFMPEG_BIN
FFPROBE_BIN = S2B.FFPROBE_BIN
ISAAC_VENV_PY = S2B.ISAAC_VENV_PY
ISAAC_ARENA = S2B.ISAAC_ARENA
ISAAC_LAB_ROOT = S2B.ISAAC_LAB_ROOT
RECON_PY = UPSTREAM_WORK + "/real2sim/envs/recon/bin/python"

# 本战役资产目录（官方上游资产下载落点；不写入 Q34/Q34b 只读目录）
ASSETS_LIB_ROOT = ASSETS_ROOT + "/assets_lib"
POLYHAVEN_DIR = ASSETS_LIB_ROOT + "/polyhaven"
YCB_ROOT = ASSETS_LIB_ROOT + "/ycb/models"
ABO_DIR = ASSETS_LIB_ROOT + "/abo"

BUDGET = {
    "session_cap": 24,
    "sessions_plan": {"stage0": 3, "stage1": 12, "stage2": 3, "reserve": 6},
    "usd_estimate": [200, 400],
    "usd_reckoning_line": 800,
    "gateway_hard_cap": 24,
    "gateway_task_caps": {0: 3, 1: 12, 2: 3, 3: 6},
    "disk_free_bytes_at_lock": None,  # precheck 填
    "disk_hard_stop_bytes": 20 * 1024 ** 3,
    "gpu": "NVIDIA A800-SXM4-40GB (40 GiB)",
    "ram_gib": 47,
}

# ---------------------------------------------------------------------------
# 继承自 Q34b 的检查/场景/阈值（同一 25 checks，阈值不改）
# ---------------------------------------------------------------------------
PINNED_SCENES = S2B.PINNED_SCENES
PINNED_SCENE_IDS = S2B.PINNED_SCENE_IDS
PINNED_SCENE_COUNTS = S2B.PINNED_SCENE_COUNTS
SCENE_DATASET = S2B.SCENE_DATASET
SCENE_CAPTURE_SHA = S2B.SCENE_CAPTURE_SHA
Q34_DATASETS_ROOT = S2B.Q34_DATASETS_ROOT
E_ITEMS = S2B.E_ITEMS
ALL_CHECK_IDS = list(S2B.ALL_CHECK_IDS)
CHECKS_TOTAL = len(ALL_CHECK_IDS)
APPENDIX_D_METRICS = S2B.APPENDIX_D_METRICS
TABLE_2 = S2B.TABLE_2
BASELINE_POINT1_CRITERIA = S2B.BASELINE_POINT1_CRITERIA
BASELINE_POINT8_CRITERIA = S2B.BASELINE_POINT8_CRITERIA
FAILURE_CLASSES = S2B.FAILURE_CLASSES
CHECK_TO_CRITERION = dict(S2B.CHECK_TO_CRITERION)
FC03_CONTRACT = dict(S2B.FC03_CONTRACT)
MEASUREMENT_PROTOCOL = next(x["locked_measurement_protocol"] for x in S2B.REPAIR_PROPOSALS
                            if x.get("locked_measurement_protocol"))
D_01 = S2B.D_01

# ---------------------------------------------------------------------------
# 判词与停止规则（design 2026-12-18 裁决 1/2）
# ---------------------------------------------------------------------------
POINT1_VERDICTS = list(S2B.POINT1_VERDICTS)
POINT8_VERDICTS = list(S2B.POINT8_VERDICTS)
Q34C_VERDICTS = [
    "Q34C_ESTABLISHED", "Q34C_PARTIAL", "Q34C_NOT_ESTABLISHED",
    "Q34C_DIAGNOSED_FUNDAMENTAL", "INSTRUMENT_DEFECT", "INVALID_CONTAMINATED",
]
Q34C_ESTABLISHED_QUALIFIER = "在 SL-01 范围内"
DIAGNOSIS_CONCLUSIONS = ["repairable", "fundamental", "mechanism_defect"]
DIAGNOSIS_QUESTIONS = [
    "q1_repairable_or_fundamental",
    "q2_proposals_exhausted_or_fixes_ineffective",
    "q3_loop_bottleneck",
]
STOP_REASONS = ["met", "budget_exhausted", "hard_stop", "diagnosed_fundamental"]

# ---------------------------------------------------------------------------
# Q34b 基线读数（round0；Q34b 判词只读不翻案）
# ---------------------------------------------------------------------------
Q34B_BASELINE_READING = {
    "source": Q34B_CLOSURE_PATH,
    "sha256_expect": Q34B_CLOSURE_SHA_EXPECT,
    "checks_total": CHECKS_TOTAL,
    "e1_e4_total_checks": 23,
    "passed_checks": 24,
    "e1_e4_passed_checks": 22,
    "failed_checks": 1,
    "failed_check_ids": ["E3.upstream_cousins_mechanism_executed"],
    "e_status": {"E1": "all_pass", "E2": "all_pass", "E3": "failed", "E4": "all_pass", "E5": "all_pass"},
    "verdicts": {"point1": "POINT1_NOT_ESTABLISHED", "point8": "POINT8_PARTIAL", "q34b": "Q34B_PLATEAU"},
    "failure_class_counts_round0": {"FC-01": 0, "FC-02": 0, "FC-03": 2, "FC-04": 0, "FC-05": 1},
    "failure_class_instances_round0": 3,
    "note": ("Q34b 闭包读数 24/25（E1–E4 22/23；唯一失败 E3.upstream_cousins_mechanism_executed）；"
             "Q34b 判词 Q34B_PLATEAU 保留只读不翻案；Q34c round0 以此为基线"),
}

# ---------------------------------------------------------------------------
# 诊断报告（阶段 0；回答 plan §0.2 三问；design 已认可结论与路径）
# ---------------------------------------------------------------------------
DIAGNOSIS_EVIDENCE_FILES = [
    "diagnosis/can_fit_probe.py",
    "diagnosis/can_fit_probe_result.json",
    "diagnosis/can_perframe_probe.py",
    "diagnosis/can_perframe_probe.out",
    "diagnosis/can_shape_probe.py",
    "diagnosis/can_shape_probe.json",
    "diagnosis/can_pose_probe.py",
    "diagnosis/can_pose_probe_result.json",
    "diagnosis/mesh_cam_glue_probe.py",
    "diagnosis/mesh_cam_glue_probe.json",
    "diagnosis/fc05_contract_probe.py",
    "diagnosis/fc05_contract_probe.json",
    "diagnosis/can_bad_frames.png",
    "diagnosis/can_masks_zoom.png",
    "diagnosis/bestfit_59.png",
    "diagnosis/bestfit_85.png",
    "diagnosis/bestfit_146.png",
]

DIAGNOSIS_REPORT = {
    "schema": SCHEMA_DIAGNOSIS,
    "subject": "Q34b 平台期（Q34B_PLATEAU）根因诊断：r3/r4 失败 vs r1/r2 成功修复",
    "scope": "Q34b round 0–4（/mnt/artifacts/simpraxis/rsi_s2r2b）+ 上游工作副本只读取证",
    "round_history_summary": [
        {"round": 0, "e1_e4_passed": 20, "failed_checks": ["E1.recon_scenes_covered",
                                                          "E2.error_decreases_to_threshold",
                                                          "E3.upstream_cousins_mechanism_executed"],
         "fc_instances": 7, "outcome": "Q34 闭包基线"},
        {"round": 1, "e1_e4_passed": 21, "failed_checks": [
            "E1.recon_scenes_covered", "E3.upstream_cousins_mechanism_executed",
            "E5.recursive_axis_registered", "E5.stage_cost_records_complete"],
         "fc_instances": 5, "outcome": "FC-04/FC-01 修复有效（E2 闭环全过）；E5 报告轴件阶段2前未产出"},
        {"round": 2, "e1_e4_passed": 22, "failed_checks": [
            "E3.upstream_cousins_mechanism_executed",
            "E5.recursive_axis_registered", "E5.stage_cost_records_complete"],
         "fc_instances": 3, "outcome": "FC-02/FC-01 修复有效（E1 5/5 场景）；E5 报告轴件阶段2前未产出"},
        {"round": 3, "e1_e4_passed": 22, "failed_checks": [
            "E3.upstream_cousins_mechanism_executed",
            "E5.recursive_axis_registered", "E5.stage_cost_records_complete"],
         "fc_instances": 3, "outcome": "FC-03 修复无效（agent 拟合 local 0.109/0.098 >0.02；template 后备拟合过但 deliver 缺资产）"},
        {"round": 4, "e1_e4_passed": 22, "failed_checks": [
            "E3.upstream_cousins_mechanism_executed",
            "E5.recursive_axis_registered", "E5.stage_cost_records_complete"],
         "fc_instances": 3, "outcome": "FC-05 修复无效（2 条命令即收，未做资产/契约分析）"},
    ],
    "round_history_note": "failed_checks 列 Q34b improvement_curve 原样记录（含阶段2前尚未产出的 E5 报告轴失败项）",
    "questions": {
        "q1_repairable_or_fundamental": {
            "question": "剩余失败（E3 cousins 链 / FC-03 对象建模契约 + FC-05 cousins）是可修的还是根本的？",
            "answer": "repairable",
            "verification_status": "path_hypothesis_pending_stage1_rounds",
            "summary": ("两处剩余失败均落在接口/契约 + 资产预置 + 观测策略层面，不是上游机制根本不支持；"
                        "结论为可修路径假设（静态契约已取证，动态执行留待阶段 1 验证）："
                        "(1) E3 白名单入口 calibrated_scene_reconstruction.scene.cousins.variants 是确定性上游机制"
                        "（不依赖 LLM/API），真实输入契约经静态盘点（diagnosis/fc05_contract_probe.json）："
                        "objects/<obj>/mesh_cam.glb（can + box_2）、objects/can/albedo.png（augment 复色）、"
                        "scene/twin.json、Poly Haven index（hdris/models/meta rest_offset_m）或 YCB、configs/themes。"
                        "Q34b r4 只报了 compat 下游症状（缺 mesh_cam.glb / 未预置资产），未按契约盘点。"
                        "SAM3D 权重 HF gated(manual, resolve 401) 是外部前置边界，但 agent/template 路线不依赖 "
                        "SAM3D 即可产出 objects/task/<obj>/mesh.glb 与 round mesh；按 manifest 相机转为 mesh_cam "
                        "的 glue 已在静态探针验证（往返误差 6.67e-16；diagnosis/mesh_cam_glue_probe.json）。"
                        "Poly Haven/YCB 下载、Isaac 6.2 gltf_to_usd/library_drop_test 转换与 variants 实跑尚未执行，"
                        "属 round 1 待验证项（阶段 0 不先于 LOCK 实施）。"
                        "(2) FC-03 agent 拟合失败：48 帧观测缓存复算 median local 0.1061（Q34b fit 自报 0.1091），"
                        "仅约 10/48 帧 local<=0.03；逐帧 6-DOF+尺度自由拟合（8 代表帧：6 坏帧+2 好帧）把坏帧 "
                        "0.140–0.188 降到 0.016–0.048（IoU 0.91–0.93；diagnosis/can_pose_probe_result.json），"
                        "而单帧平移/缩放/倾角释放无效（12 坏帧 trans3 0.085–0.145、trans3+scale 0.076–0.125）；"
                        "残差与观测掩码污染/边界偏差及可能的相机位姿误差一致（属受限假设，区分证据需阶段 1 用上游 "
                        "observation policies 验证）。上游为掩码污染/遮挡提供正规机制（fit.observation_domain、"
                        "observation_exclusions.json、semantic_query_policy.exclude_prompts、mask_component_gap_pixels、"
                        "object_label_union、part_label_review）；Q34b r3 仅用 2 参数圆柱 model.py + 默认观测策略，"
                        "未做观测诊断。"),
            "evidence_refs": DIAGNOSIS_EVIDENCE_FILES,
            "boundaries": [
                "SAM3D Objects 权重：HF facebook/sam-3d-objects 为 gated: manual；无 HF token；resolve 401；third_party/sam-3d-objects 为空（边界登记 Q34C-D-04）",
                "Poly Haven / GitHub / HF 可达性以 precheck_q34c.json 的实测 network_probe 为准（含时间戳）；未用硬编码常量",
                "阶段 0 未执行资产下载 / Isaac 转换 / variants 实跑 / 观测策略重采（LOCK 冻结先于阶段 1）；动态验证结果记入 round 证据",
            ],
        },
        "q2_proposals_exhausted_or_fixes_ineffective": {
            "question": "平台期是「提案穷尽」还是「修复无效」？",
            "answer": "fixes_ineffective",
            "summary": ("r1/r2 的修复有效（e1_e4 20→21→22；FC 实例 7→5→3），说明改进回路本身能产生真实修复；"
                        "r3/r4 无改善不是提案穷尽（整个 Q34b 只有 5 个失败类，r3/r4 各只做了一次浅层尝试），"
                        "而是修复无效：r3 的 FC-03 未诊断观测数据质量（只用 2 参数模型拟合 48 帧受污染掩码）；"
                        "r4 的 FC-05 未查上游 variants 的真实输入契约（2 条命令即判阻塞），也未预置上游规定资产。"
                        "另有 1 个机制缺陷维度：本轮改进循环的成功/失败反馈粒度只用 25 checks 总数与失败类计数，"
                        "缺少逐帧观测诊断，导致 r3 把观测掩码问题误当模型/阈值问题。"),
            "evidence_refs": DIAGNOSIS_EVIDENCE_FILES,
        },
        "q3_loop_bottleneck": {
            "question": "改进循环的瓶颈在哪？（失败分析深度 / 修复实现 / 测试反馈速度）",
            "answer": ["failure_analysis_not_deep_enough", "fix_implementation_incomplete", "test_feedback_too_coarse"],
            "summary": ("(a) 失败分析不够深：r3 未区分观测掩码污染 vs 模型几何 vs 相机位姿（阶段 0 的 48 帧复算与 "
                        "逐帧拟合只支持「掩码/位姿假设」，待阶段 1 观测策略验证）；r4 未读出 variants.py 的"
                        "真实输入契约（mesh_cam.glb/albedo/twin.json/polyhaven index）。"
                        "(b) 修复实现不完整：未利用上游已有观测策略/排除机制，未下载上游规定资产，未写 "
                        "mesh_cam/albedo glue，未跑上游 variants 与 validator。"
                        "(c) 测试反馈较粗：每轮只看 25 checks 总数与 FC 计数，没有逐帧/逐帧局部差诊断反馈。"
                        "Q34c 对策：诊断报告入 LOCK；round 1 先打通 E3（上游机制实跑+资产预置+glue+validators）；"
                        "round 2 修 FC-03（观测策略/掩码污染 + 模型/拟合）；每轮保留逐帧诊断证据。"),
            "evidence_refs": DIAGNOSIS_EVIDENCE_FILES,
        },
    },
    "conclusion": "repairable",
    "improvement_path_decision": {
        "decision": "continue_improvement",
        "stop_condition": "met_or_budget_exhausted_no_plateau_stop",
        "rationale": ("剩余失败可修（repairable）→ 开改进轮；停止条件=达标或预算耗尽（不设平台期停止）；"
                      "硬停沿用（预算/磁盘<20G/连续两轮同一仪器缺陷/供应商配额）。"),
        "rounds_planned": [
            {"round": 1, "failure_classes": ["FC-05"],
             "note": "E3：上游规定资产预置（Poly Haven 等）+ materials + mesh_cam/albedo glue + "
                     "scene.cousins.variants（白名单）+ compare_structure/validate_cousin 校验 → cousins.json 证据"},
            {"round": 2, "failure_classes": ["FC-03"],
             "note": "agent_blender 契约：观测策略/掩码污染修复（exclude_prompts / observation_domain / "
                     "exclusions / part_label_review）+ 模型/拟合改进；不行再评估 template 后备（登记降级）"},
        ],
        "design_ruling_ref": "台账 §1.0（design 2026-12-18 六项裁决）",
    },
    "limitations": [
        "SAM3D Objects 权重 gated 不可得（边界登记，不静默降格；走 agent/template 路线绕开初始化）",
        "诊断证据基于 Q34b 只读上游副本与既有观测缓存；不修改 Q34b 证据根",
    ],
}

# ---------------------------------------------------------------------------
# Q34c 失败分析（append-only 继承 Q34b FC-01..05 + r3/r4 根因深化）
# ---------------------------------------------------------------------------
FAILURE_ANALYSIS_Q34C = {
    "schema": "simpraxis.s2r2c.failure_analysis.v1",
    "inherits": "Q34b instruments/failure_analysis.json（FC-01..FC-05 定义与检查映射不改）",
    "q34b_root": Q34B_ROOT,
    "failure_classes": FAILURE_CLASSES,
    "round0_failure_class_counts": Q34B_BASELINE_READING["failure_class_counts_round0"],
    "round0_failure_class_instances": Q34B_BASELINE_READING["failure_class_instances_round0"],
    "root_cause_deepening": [
        {
            "id": "FC-03",
            "q34b_r3_outcome": "fit local_difference 0.1091/0.0978 > 0.02（IoU 0.8759/0.8861）；template 后备拟合过但 deliver 缺 polyhaven/SAM3D 资产",
            "q34c_diagnosis": ("48 帧观测缓存复算 median local 0.1061（fit 自报 0.1091），仅 ~10/48 帧 ≤0.03；"
                               "6-DOF+尺度逐帧自由拟合（8 代表帧）把坏帧 0.140–0.188 降到 0.016–0.048（IoU 0.91–0.93），"
                               "单帧平移/缩放/倾角释放无效（12 坏帧 trans3 0.085–0.145、trans3+scale 0.076–0.125）"
                               "→ 残差与掩码污染/边界偏差及可能相机位姿误差一致的受限假设，待阶段 1 验证。"
                               "上游存在 observation_domain/observation_exclusions/exclude_prompts/mask_component/"
                               "object_label_union/part_label_review 的合法策略；Q34b r3 未用。"
                               "deliver 缺资产（Poly Haven 可下载；SAM3D gated 边界；box/box_2 需 mesh_cam glue）。"),
            "evidence_refs": DIAGNOSIS_EVIDENCE_FILES,
        },
        {
            "id": "FC-05",
            "q34b_r4_outcome": "上游 cousins variants 缺 can/mesh_cam.glb 失败；real2sim_harness cousins 无已验收 twin_run",
            "q34c_diagnosis": ("白名单确定性入口 scene.cousins.variants 的真实输入契约（静态盘点 fc05_contract_probe.json）："
                               "objects/<obj>/mesh_cam.glb（can + box_2）、objects/can/albedo.png（augment）、"
                               "scene/twin.json、polyhaven index（hdris/models/meta/rest_offset_m）或 YCB、themes。"
                               "缺件拟由上游工具/公开资产补齐（待 round 1 验证）：mesh_cam 由 template/agent 上游"
                               "拟合网格按 manifest 相机变换转换（静态探针往返误差 6.67e-16）；albedo 由上游纹理"
                               "烘焙/材质色产出；资产用 assets.polyhaven/assets.styles/gltf_to_usd/library_drop_test "
                               "上游脚本下载转换。"),
            "evidence_refs": DIAGNOSIS_EVIDENCE_FILES,
        },
    ],
    "note": "失败分类与检查映射冻结不改；每轮新失败类/根因 append-only 至 runs/round_<NN>/new_failures.json",
}

REPAIR_PROPOSALS_Q34C = {
    "schema": "simpraxis.s2r2c.repair_proposals.v1",
    "policy": "每未解决失败类 >=1 具体修复提案（LOCK 冻结）；实现与测试在阶段 1 各轮进行；偏差/补丁 append-only 登记",
    "proposals": [
        {
            "id": "RP-C01",
            "failure_class": "FC-05",
            "title": "E3 上游 cousins 机制实跑：上游规定资产预置 + materials + mesh_cam/albedo glue + variants + validators",
            "approach": ("1) 用上游脚本下载上游规定公开资产（Poly Haven 纹理/模型/HDRI；必要时 YCB 官方模型；ABO 若用到）"
                         "到本战役资产目录（env POLYHAVEN_DIR/YCB_ROOT/ABO_DIR），按上游流程跑 gltf_to_usd + library_drop_test "
                         "（Isaac 6.2）生成 index 与 meta；2) 跑 scene.background.materials 生成 scene/twin.json；"
                         "3) 写 glue：把上游 template/agent 拟合网格（objects/task/<obj>/mesh.glb 或 round mesh）经 manifest "
                         "photo_camera T_world_cam_cv 转为 objects/<obj>/mesh_cam.glb，并用上游纹理工具/材质色生成 albedo.png；"
                         "为 box_2（及必要静态 box）补上游 template fit（route=template）或等价上游件；"
                         "4) 运行白名单上游入口 python -m calibrated_scene_reconstruction.scene.cousins.variants "
                         "<session> --n N（记录命令/日志 sha/生成文件 shas）；5) 用上游 compare_structure/validate_cousin "
                         "校验父子结构，并按 eval_round E3 格式写 runs/stage2/hope_scene_0000/cousins.json（parent/child "
                         "geometry_fingerprint、diff_record、functional_preservation_pass、upstream_mechanism 证据块）。"),
            "expected_effect": "E3 三 checks 全过（机制 executed + 功能保持 + 非参数变体互异）；FC-05 实例 1→0。",
            "test_method": ("同 5 场景测试：hope_scene_0000 上实跑 variants 生成 ≥2 表亲；核对生成文件/校验输出/日志 sha；"
                            "按 25 checks 重新评估（eval_round；E3 由逐表亲条目与 upstream_mechanism 独立重算）。"),
        },
        {
            "id": "RP-C02",
            "failure_class": "FC-03",
            "title": "agent_blender 对象建模契约：观测策略/掩码污染修复 + 模型/拟合改进（必要时 template 后备登记降级）",
            "approach": ("1) 先做观测诊断：对 48 帧对象观测缓存逐帧比较 mask vs 拟合（已有：~38/48 帧污染/边界差）；"
                         "2) 用上游合法策略重建观测：semantic_query_policy.exclude_prompts（排除相邻对象）、"
                         "fit.observation_domain（独立 background/occluder 标签 revision）、agent/observation_exclusions.json、"
                         "mask_component_gap_pixels、part_label_review/object_label_union 等；重新采集并复核逐帧 local；"
                         "3) 按上游 SKILL 修订 agent model.py/机制/先验/understanding（含可见结构如拉环/顶缘，参数化合理），"
                         "跑 Blender fit/OBJ 评审/native 证据链；若 agent 路线仍不达标，显式 template 后备并登记降级；"
                         "4) deliver 所需静态/动态对象的 mesh_cam/albedo 缺件用 RP-C01 glue 补齐；跑 deliver（tour/USD/USDZ/"
                         "open evidence）；5) 写 runs/stage1/<scene>/agent_contract.json（Q34b FC03_CONTRACT schema；"
                         "resolved 按真实证据，template 后备=resolved false）。"),
            "expected_effect": ("FC-03 契约按真实证据推进：若 agent 路线过阈并完成 deliver → agent_contract resolved=true，"
                                "FC-03 实例 2→0；否则如实登记 resolved=false 与降级模板（FC-03 计数照实）。"),
            "test_method": ("hope_scene_0000/fruits_00 重跑观测→fit→OBJ→deliver；核对 model_requests/OBJ 评审/交付 USDZ/"
                            "open evidence/契约文件 sha；按 25 checks 重新评估。"),
        },
    ],
    "coverage_check": {"FC-03": ["RP-C02"], "FC-05": ["RP-C01"]},
    "fallback_policy": "agent_blender 契约为先；template 后备仅显式选择并登记降级（resolved=false 按真实证据）",
    "locked_measurement_protocol": MEASUREMENT_PROTOCOL,
    "fc03_resolution_contract": FC03_CONTRACT,
    "asset_policy": {
        "official_public_assets_allowed": ["Poly Haven (CC0)", "YCB (官方)", "ABO (CC BY 4.0, 若用到)"],
        "download_scripts": ["calibrated_scene_reconstruction.assets.polyhaven",
                             "calibrated_scene_reconstruction.assets.styles",
                             "apps/gltf_to_usd.py", "apps/library_drop_test.py"],
        "not_a_substitute_data_source": True,
        "sam3d_boundary": ("facebook/sam-3d-objects 为 HF gated: manual，无 token，resolve 401；"
                           "third_party/sam-3d-objects 为空；SAM3D 初始化不可得（边界登记，不静默降格）；"
                           "允许 agent/template 路线绕开 SAM3D 初始化。"),
        "glue_allowed": ("mesh_cam.glb 转换（template/agent 上游拟合网格经 manifest 相机变换）、albedo.png 上游纹理烘焙、"
                         "template fit；登记 deviations + 脚本 sha。"),
        "e3_entry": "calibrated_scene_reconstruction.scene.cousins.variants（eval_round 白名单；确定性，不碰 LLM harness 链）。",
    },
    "deviation_registry_initial": [
        "Q34C-D-01：复用 Q34/Q34b 只读资产与证据根；本战役工作副本 = Q34b 上游工作副本拷贝（upstream/real2worlds2real），envs/third_party 以 symlink 复用 Q34；不修改 Q34/Q34b 证据根。",
        "Q34C-D-02：上游补丁/glue 只在 s2r2c 工作副本或本战役资产目录落盘，登记脚本/补丁 sha256 与上游文件/行号；Q34 原副本只读。",
        "Q34C-D-03：官方公开资产（Poly Haven/YCB/ABO）经上游脚本下载至本战役资产目录（POLYHAVEN_DIR/YCB_ROOT/ABO_DIR 环境变量），属上游规定资产，非替代数据源；逐件登记 sha/index。",
        "Q34C-D-04：SAM3D Objects 权重 HF gated(manual) 不可得（无 token，resolve 401）；登记边界，不静默降格；走 agent/template 路线绕开 SAM3D 初始化。",
        "Q34C-D-05：E3 走白名单确定性入口 calibrated_scene_reconstruction.scene.cousins.variants（不碰 real2sim_harness LLM API 链）。",
        "Q34C-D-06：上游拟合网格→objects/<obj>/mesh_cam.glb 转换与 albedo.png 烘焙为修复 glue，登记脚本 sha 与每对象映射；template fit 用于未建模对象（box/box_2）时同样登记。",
        "Q34C-D-07：FC-03 契约沿用 Q34b FC03_CONTRACT；template 后备 resolved=false 如实记录（design 裁决 5）。",
        "Q34C-D-08：继承 Q34/Q34b 相关偏差（D-01 模型替换、D-07/D-08 场景钉死、SL-01 等）；Q34/Q34b 判词与证据只读不翻案。",
        "Q34C-D-09：非决策点不停止：长跑经工程内置看门狗 scripts/track/s2r2c/watch_run.sh 包裹；失败/重试记入 runs 日志。",
        "Q34C-D-10：0 付费网关实呼（gateway 0 行）；成本按会话/工具调用/墙钟/GPU 时/USD 照报。",
    ],
}

# ---------------------------------------------------------------------------
# 迭代协议（design 裁决 2：停止=达标或预算耗尽，平台期仅记录不作停止）
# ---------------------------------------------------------------------------
_PLATEAU_RECORD_ONLY = {
    "role": "record_only_not_a_stop_condition (plan §3.1: 停止条件=达标或预算耗尽)",
    "min_improvement_rounds": 3,
    "round0_excluded": True,
    "consecutive_non_improving_rounds": 2,
    "compare_to": "previous_round",
    "non_improving_round_criteria": [
        "e1_e4_passed_checks_i <= e1_e4_passed_checks_{i-1}",
        "failed_checks_i >= failed_checks_{i-1}",
        "failure_class_instances_i >= failure_class_instances_{i-1}",
    ],
    "machine_checked_from": "runs/improvement_curve.json",
    "stop_record_stop_reason_allowed": list(STOP_REASONS),
    "note": "与顶层 stop_reasons_allowed 一致；平台期机算仅写入 improvement_curve.plateau_check，不作停止条件（design 裁决 2）",
}

ITERATION_PROTOCOL = {
    "schema": "simpraxis.s2r2c.iteration_protocol.v1",
    "max_rounds": None,  # 不设固定轮数上限；停止=达标或预算耗尽/硬停（plan §3.1）
    "per_round_failure_classes_max": 2,
    "round0_baseline": ("Q34b 闭包读数 24/25（e1_e4 22/23；failed: E3.upstream_cousins_mechanism_executed；"
                        "FC 实例 3 = FC-03:2 + FC-05:1）"),
    "per_round_procedure": [
        "选定 1–2 个失败类（优先未解决且可验证的修复提案 RP-C01/RP-C02）",
        "实现修复（上游 patch/glue/资产预置/观测策略；登记补丁与 glue sha/偏差）",
        "同 5 场景测试（钉死场景，不换源不凑数）",
        "对照验收基准 v2 同一 25 checks 重新评估（阈值不改；eval_round.py 重算并快照证据 sha）",
        "记录改进曲线（passed_checks/failed_checks/失败类实例计数/成本）与逐帧/逐件诊断证据",
        "未达标则分析新失败进入下一轮；达标或预算耗尽/硬停则停止",
    ],
    "rounds_planned": DIAGNOSIS_REPORT["improvement_path_decision"]["rounds_planned"],
    "stop_conditions": {
        "met": ("E1–E4 全部 23 checks 通过（E5 为报告轴，阶段 2 封板产出；closure 终判要求 25/25 checks 齐备）"
                "→ 进入阶段 2 终测；stop_record.stop_reason='met'"),
        "budget_exhausted": "预算耗尽（会话/费用/账帽）→ 停止并如实判 Q34C_PARTIAL/NOT_ESTABLISHED；stop_reason='budget_exhausted'",
        "hard_stop": "硬停：预算耗尽前触线、磁盘 <20G、连续两轮同一仪器缺陷、供应商配额耗尽；stop_reason='hard_stop'",
        "diagnosed_fundamental": ("若阶段 0 诊断判定根本能力边界（本战役诊断结论=repairable，未触发）→ "
                                  "诚实收兵；stop_reason='diagnosed_fundamental'"),
        "plateau_record_only": "平台期机算仅记录在 improvement_curve，不作停止条件（design 裁决 2）",
    },
    "plateau_definition": _PLATEAU_RECORD_ONLY,
    "improvement_curve_fields": [
        "round", "passed_checks", "failed_checks", "failed_check_ids", "e1_e4_passed_checks",
        "failure_class_instances", "failure_class_counts", "newly_passed_checks", "changes",
        "failure_classes_targeted", "cost", "evidence_file", "evidence_file_sha256",
    ],
    "cost_record_fields": ["tool_calls", "wallclock_s", "gpu_seconds", "usd", "sessions", "gateway_calls"],
    "evidence_tree_rule": ("runs/round_<NN>/{evaluation.json,cost.json,logs/}；stage 证据落 runs/stage1|2|3；"
                           "round 证据 append-only；继承基线在 runs/inherited_from_q34b.json 逐件登记 source/current sha；"
                           "修改继承文件须标记 modified=true + modification_note"),
    "newly_passed_checks_definition": "相对上一轮 evaluation.json，checks 由 false→true 的 id 集合（首轮相对 round0）",
    "q34c_verdicts": Q34C_VERDICTS,
    "q34c_established_qualifier": Q34C_ESTABLISHED_QUALIFIER,
    "diagnosis_conclusions": DIAGNOSIS_CONCLUSIONS,
    "stop_reasons_allowed": STOP_REASONS,
    "repair_surface": {
        "upstream_patches_or_glue_allowed": True,
        "glue_examples": ["mesh_cam.glb conversion from template/agent fit mesh via manifest camera",
                          "albedo.png upstream texture baking", "template fit for unmodeled objects"],
        "official_assets_allowed": ["Poly Haven", "YCB", "ABO"],
        "sam3d_bypass_allowed": True,
        "fc03_agent_contract_contract": FC03_CONTRACT,
        "note": "design 2026-12-18 裁决 4/5：全部照准；所有 patch/glue/资产登记 deviations + sha",
    },
    "data_sources_allowed": {
        "datasets_pinned": [s["scene_id"] for v in PINNED_SCENES.values() for s in v],
        "official_asset_sources": ["Poly Haven (CC0)", "YCB official", "ABO (CC BY 4.0)"],
        "substitute_data_sources_forbidden": True,
    },
    "check_to_criterion": CHECK_TO_CRITERION,
    "fc03_resolution_contract": FC03_CONTRACT,
    "implementation_modules": [
        "scripts/track/s2r2c/*（本战役仪器；judge code 入 LOCK 冻结）",
        "上游工作副本 patches/glue（登记 deviations + sha）",
    ],
}

# ---------------------------------------------------------------------------
# 冷跑基线（Q34b 终树 HEAD 86249b9 的冷跑日志；零新增红）
# ---------------------------------------------------------------------------
COLD_RUN_BASELINE = {
    "source_head": "86249b908e542f794865f0a96f1082f3d6eb179b",
    "log_path": Q34B_ROOT + "/closeout/cold_run_current.log",
    "log_sha256": "4e393afc965539b8ed2b32483e453ab16874f93442ac23b8ebe74ec1a1c2b6dc",
    "counts": {"failed": 6, "passed": 5614, "skipped": 17, "deselected": 102},
    "failed_ids": [
        "tests/benchmark/test_phase281_foundation.py::test_ac_p281_0_01_repo_matches_baseline",
        "tests/benchmark/test_phase281_foundation.py::test_ac_p281_0_10_freeze_check_detects_drift",
        "tests/benchmark/test_phase281_foundation.py::test_ac_p281_0_11_p280_judge_unaffected",
        "tests/benchmark/test_task0_intake.py::test_ac_p0_0_9_invariants_before",
        "tests/milestoneS2D1/test_s2d1_instruments.py::test_prereg_and_lock_rules_consistency",
        "tests/milestoneS2D1/test_s2d1_instruments.py::test_splits_build_and_validation_reproduction",
    ],
    "zero_new_red_definition": "current_failed_ids - baseline_failed_ids == []",
    "command": "source scripts/00_env.sh; /mnt/venvs/simpraxis/bin/python -m pytest tests -q -k 'not test_04' -m 'not paid and not kb_integration'",
}

# ---------------------------------------------------------------------------
# 继承 SL-01（Q34 用户签收 → Q34b 沿用 → Q34c 沿用；verbatim 校验见 closure）
# ---------------------------------------------------------------------------
SL01_INHERITED_FROM_Q34B_SHA = Q34B_SCOPE_LINES_SHA_EXPECT
INITIAL_DEVIATIONS = list(REPAIR_PROPOSALS_Q34C["deviation_registry_initial"])

# 用户冻结 scope line 白名单（B-06：非 SL-01 的“自签”生效 scope line 不得降格判词；新增须新 LOCK rev + 用户签收）
USER_FROZEN_SCOPE_LINES = {
    "SL-01": {
        "criterion": "8-measure-physcal",
        "quote_sha256": "3c84f00441ce48f486f567aec29db599bf89e0b34e38e52c46448cf60c92fb79",
        "inherited_from_sha256": "a7acd5eb87ddb863e7b4285b98723c98319e0f985405a79b4011c9b6a4206488",
        "q34b_scope_lines_sha256": Q34B_SCOPE_LINES_SHA_EXPECT,
    }
}

# 仪器缺陷/污染状态件（A-07/B-05：closure 机判 INSTRUMENT_DEFECT / INVALID_CONTAMINATED 的输入）
INSTRUMENT_STATUS_REL = "closeout/instrument_status.json"
INSTRUMENT_STATUS_SCHEMA = "simpraxis.s2r2c.instrument_status.v1"

# 阶段 2 Q34c 收尾件（B-08：不许 Q34b 继承件静默通过 E5；closure 校验 schema/campaign）
COST_REPORT_REL = "closeout/cost_report.json"
COST_REPORT_SCHEMA = "simpraxis.s2r2c.cost_report.v1"
RECURSIVE_AXIS_REL = "closeout/recursive_axis.json"
RECURSIVE_AXIS_SCHEMA = "simpraxis.s2r2c.recursive_axis.v1"
CAMPAIGN_ID = "RSI-S2-R2c"
