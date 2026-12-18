#!/usr/bin/env python3
"""RSI-S2-R2b（Q34b 改进战役：失败驱动迭代直到达标）冻结口径单一真值。

计划：~/文档/RSI_S2R2b_Plan_detailed.md v1.0（用户 2026-12-18 指示执行=Gate1）。
验收边界：~/文档/RSI_Q33_验收基准_v2.md 点 1（A/B/C/D）+ 点 8 判据；
Q34 失败分析来自 /mnt/artifacts/simpraxis/rsi_s2r2/closeout/。
账 2928 / 分支 rsi-s2r2b / 根 /mnt/artifacts/simpraxis/rsi_s2r2b。
工作资产根 /mnt/assets/simpraxis/rsi_s2r2b（Q34 数据集/权重/上游副本复用只读）。
"""
from __future__ import annotations

from pathlib import Path

SCHEMA_PREREG = "simpraxis.s2r2b.prereg.v1"
SCHEMA_LOCK = "simpraxis.s2r2b.prereg_lock.v1"
SCHEMA_INSTRUMENTS = "simpraxis.s2r2b.instruments.v1"

PLAN_PATH = "/home/vipuser/文档/RSI_S2R2b_Plan_detailed.md"
BASELINE_PATH = "/home/vipuser/文档/RSI_Q33_验收基准_v2.md"
TASK_SOURCE_PATH = "/home/vipuser/文档/track_2_samples.txt"
PROPOSAL_PATH = "/home/vipuser/文档/Real2Worlds2Real_proposal.md"

# Q34 结案材料（只读；Q34 判词保留不翻案）
Q34_ROOT = "/mnt/artifacts/simpraxis/rsi_s2r2"
Q34_CLOSURE_PATH = Q34_ROOT + "/closeout/closure_check.json"
Q34_SCOPE_LINES_PATH = Q34_ROOT + "/closeout/scope_lines.json"
Q34_FAILURE_ANALYSIS_BASIS = [
    Q34_CLOSURE_PATH,
    Q34_ROOT + "/closeout/REPORT.md",
    Q34_ROOT + "/closeout/deviation_registry.json",
    Q34_ROOT + "/runs/stage1/recon_coverage.json",
    Q34_ROOT + "/runs/stage2/hope_scene_0000/loop_rounds.json",
    Q34_ROOT + "/runs/stage2/hope_scene_0000/cousins.json",
]
Q34_CLOSURE_SHA_EXPECT = "9f2af028a12b47ae092f0c481edfe1275d7b1b383b2460a68cfe2b4daa93f660"

LEDGER_PHASE = 2928
BRANCH = "rsi-s2r2b"
ROOT = "/mnt/artifacts/simpraxis/rsi_s2r2b"
ASSETS_ROOT = "/mnt/assets/simpraxis/rsi_s2r2b"
Q34_ASSETS_ROOT = "/mnt/assets/simpraxis/rsi_s2r2"
UPSTREAM_REPO_Q34 = Q34_ASSETS_ROOT + "/upstream/real2worlds2real"
UPSTREAM_WORK = ASSETS_ROOT + "/upstream/real2worlds2real"
UPSTREAM_HEAD_EXPECT = "70fce55"  # 与 Q34 同一上游克隆
PAPER_TXT = "paper/2611.31098.txt"
PAPER_PDF = "paper/2611.31098.pdf"

# 复用 Q34 既有只读工具（venv/Blender/ffmpeg）
WEIGHTS_HOST_PY = "/mnt/venvs/rsi_s2r1_host/bin/python"
BLENDER_BIN = "/mnt/assets/simpraxis/rsi_s2r1/blender/blender"
FFMPEG_BIN = "/mnt/assets/simpraxis/rsi_s2r1/ffmpeg/ffmpeg"
FFPROBE_BIN = "/mnt/assets/simpraxis/rsi_s2r1/ffmpeg/ffprobe"
ISAAC_VENV_PY = "/mnt/venvs/isaac-arena/bin/python"
ISAAC_ARENA = "/mnt/assets/simpraxis/isaac/IsaacLab-Arena"
ISAAC_LAB_ROOT = ISAAC_ARENA + "/submodules/IsaacLab"
RECON_PY = UPSTREAM_WORK + "/real2sim/envs/recon/bin/python"

BUDGET = {
    "session_cap": 26,
    "sessions_plan": {"stage0": 2, "stage1_rounds": 15, "stage2": 3, "reserve": 6},
    "usd_estimate": [200, 400],
    "usd_reckoning_line": 800,
    "gateway_hard_cap": 26,
    "gateway_task_caps": {0: 2, 1: 15, 2: 3, 3: 6},
    "disk_free_bytes_at_lock": None,  # filled from precheck
    "disk_hard_stop_bytes": 20 * 1024 ** 3,  # 计划 §7：磁盘 <20G 硬停
    "gpu": "NVIDIA A800-SXM4-40GB (40 GiB)",
    "ram_gib": 47,
}

# 金场景清单（继承 Q34 LOCK 钉死；5 场景原配比 1+2+2，D-08）
PINNED_SCENES = {
    "Fruits": [
        {"scene_id": "fruits_00", "capture": "datasets/fruits/Fruits.mp4",
         "sha256": "a9c099cea15ec73bc203cff0925aa88f166acc2c75e672d9ff89d3bb34169b4d"},
    ],
    "HOPE-Video": [
        {"scene_id": "hope_scene_0000",
         "capture": "datasets/hope_video/HOPE-Video.zip#HOPE-Video/hope_video/scene_0000",
         "zip_sha256": "6d5403b3d15bb56afae8e71b3653e09dee3bf0ae2efe1801280b857a6b5196e1"},
        {"scene_id": "hope_scene_0001",
         "capture": "datasets/hope_video/HOPE-Video.zip#HOPE-Video/hope_video/scene_0001",
         "zip_sha256": "6d5403b3d15bb56afae8e71b3653e09dee3bf0ae2efe1801280b857a6b5196e1"},
    ],
    "ARKitScenes": [
        {"scene_id": "arkit_40753679", "capture": "datasets/arkitscenes/40753679",
         "mesh_sha256": "6023007ef1396a95ee63e06c084d6b1c84f7ff4e28830a0fb0f9f03948fc4319",
         "lowres_wide_sha256": "640f476c4c90e7563e9093ea1833b150e59d4f082fd4b3f647629fa5bac6bd95"},
        {"scene_id": "arkit_40777079", "capture": "datasets/arkitscenes/40777079",
         "mesh_sha256": "2a2bfbb23cc3313cc3bcf332b552f8628739ef274b95faf464c5ac2d76fb44a3",
         "lowres_wide_sha256": "87b7162c1523df445b5e9cc6536f7cbbb6ef5ee3a999eacb62147a09ac18448e"},
    ],
}
PINNED_SCENE_IDS = [s["scene_id"] for v in PINNED_SCENES.values() for s in v]
PINNED_SCENE_COUNTS = {"Fruits": 1, "HOPE-Video": 2, "ARKitScenes": 2}
SCENE_DATASET = {s["scene_id"]: ds for ds, v in PINNED_SCENES.items() for s in v}
SCENE_CAPTURE_SHA = {}
for _ds, _v in PINNED_SCENES.items():
    for _s in _v:
        for _k in ("sha256", "zip_sha256", "mesh_sha256", "lowres_wide_sha256"):
            if _s.get(_k):
                SCENE_CAPTURE_SHA[_s["scene_id"]] = _s[_k]

# 数据来源（复用 Q34 已钉死数据集；proposal §四-1 三数据集）
Q34_DATASETS_ROOT = Q34_ASSETS_ROOT + "/datasets"

# 验收矩阵（与 Q34 完全一致 25 checks：E1 11 + E2 3 + E3 3 + E4 6 + E5 2；阈值不改）
E_ITEMS = {
    "E1": {
        "name": "point1_A_physics_complete",
        "title": "点 1-A/D：USD/USDZ 物理孪生（碰撞体/三型关节/柔体布料/流体）+ 干净 Isaac 打开断言 + 物理回放",
        "checks": [
            "recon_scenes_covered",
            "ablations_covered",
            "twin_provenance_bound_to_recon_scene",
            "collision_bodies_present_valid",
            "joint_cap_revolute_limits_drive",
            "joint_gear_revolute_limits_drive",
            "joint_drawer_prismatic_limits_drive",
            "soft_or_cloth_present",
            "fluid_properties_present",
            "clean_isaac_open_schema_assertions",
            "physics_replay_finite_and_settled",
        ],
    },
    "E2": {
        "name": "point1_B_loop_converged",
        "title": "点 1-B：自动渲染对比-修正闭环（参考相机/轮廓解析→渲染→误差→自动改参数→迭代达阈值，逐轮证据）",
        "checks": [
            "reference_parse_tools_executed",
            "iterative_rounds_with_evidence",
            "error_decreases_to_threshold",
        ],
    },
    "E3": {
        "name": "point1_C_cousins",
        "title": "点 1-C：上游 cousins 机制生成功能保持的数字表亲（非参数变体）",
        "checks": [
            "upstream_cousins_mechanism_executed",
            "functional_preservation_validated",
            "non_parametric_variant_distinct",
        ],
    },
    "E4": {
        "name": "point8_metrics_complete",
        "title": "点 8：Appendix D 全指标实现 + 正负控自检 + 在点 1 孪生上测量 + 对照 Table 2 登记偏差",
        "checks": [
            "metrics_all_11_implemented",
            "selfcheck_positive_controls",
            "selfcheck_negative_controls",
            "measured_on_twins",
            "table2_deviation_register",
            "physcal_table3_deferred_scope_line",
        ],
    },
    "E5": {
        "name": "cost_report",
        "title": "E5：逐阶段成本（工具调用/墙钟/GPU 时/USD）照报 + 递归性副轴",
        "checks": ["stage_cost_records_complete", "recursive_axis_registered"],
    },
}
ALL_CHECK_IDS = [f"{g}.{c}" for g, v in E_ITEMS.items() for c in v["checks"]]
CHECKS_TOTAL = len(ALL_CHECK_IDS)  # 25

APPENDIX_D_METRICS = [
    "PSNR", "SSIM", "LPIPS", "Depth quality", "Object F1", "Position quality",
    "Visible-surface F-score@1cm", "Stability", "Penetration quality",
    "Support recall", "Surface occupancy IoU",
]

TABLE_2 = {
    "methods": ["ACDC", "SimFoundry", "PolaRiS", "Ours w/o agent",
                "Ours w/o adaptive refinement", "Ours"],
    "metrics": APPENDIX_D_METRICS,
    "values": {
        "ACDC": [9.5, 0.08, 1.12, 0.000, 0.05, 0.000, 0.000, 0.00, 0.00, 0.00, 0.04],
        "SimFoundry": [10.4, 0.60, 0.66, 0.005, 0.26, 0.006, 0.002, 0.17, 0.00, 0.01, 0.05],
        "PolaRiS": [21.5, 0.72, 0.34, 0.033, 0.58, 0.033, 0.037, 0.28, 0.09, 0.16, 0.07],
        "Ours w/o agent": [12.3, 0.61, 0.46, 0.001, 0.54, 0.001, 0.002, 0.10, 0.41, 0.47, 0.01],
        "Ours w/o adaptive refinement": [15.7, 0.66, 0.46, 0.035, 0.37, 0.047, 0.012, 0.24, 0.14, 0.23, 0.01],
        "Ours": [23.8, 0.85, 0.25, 0.063, 0.69, 0.062, 0.108, 0.63, 0.55, 0.58, 0.16],
    },
    "unit": "metric value (higher better except LPIPS lower better; Table 2 as printed)",
}

BASELINE_POINT1_CRITERIA = {
    "1-A": "(A) 从实拍照片/视频出发产出 USD/USDZ，带真实碰撞体（convex/SDF 可开断言）、关节约束（revolute/prismatic+limits+drive，覆盖螺纹瓶盖/齿轮/抽屉）、柔体/布料/流体属性",
    "1-B": "(B) 自动渲染对比-修正闭环：参考相机/轮廓解析→渲染→误差（mask IoU/PSNR/SSIM）→自动改参数→迭代到预设阈值，逐轮证据留存",
    "1-C": "(C) cousins 机制生成功能保持的数字表亲（非脚本参数变体）",
    "1-D": "(D) 干净 Isaac 打开断言 schema 与物理回放",
}
BASELINE_POINT8_CRITERIA = {
    "8-impl": "实现论文 Appendix D 全指标（PSNR/SSIM/LPIPS、深度质量、Object F1、位置质量、可见表面 F-score@1cm、PyBullet 稳定性 300 步@240Hz 位移<1cm 旋转<5°、初始穿模、support recall、surface occupancy IoU）并数值自检",
    "8-measure": "用其测量点 1 的孪生场景；物理校准评测（Table 3 口径）在真实视频上跑并对照登记偏差",
}

# 失败分类（计划 §3.0.1 五类 + Q34 结案材料根因取证；LOCK 冻结）
FAILURE_CLASSES = [
    {
        "id": "FC-01",
        "name": "GROUND_SUPPORT_PLANE_DETECTION",
        "title": "地面检测/支撑面识别：hope_scene_0001 无可见地面；arkit_40777079 无 support slab",
        "affected_scenes": ["hope_scene_0001", "arkit_40777079"],
        "symptoms": [
            "hope_scene_0001：桌面近景全部帧无可见地面；floor 掩码(5454px)∩MoGe 有效深度=0 像素 → graph.floor_plane 对空点集/LinAlgError（Q34 stage1 hope_scene_0001/logs/autograph.log）",
            "arkit_40777079：autograph 成功但仅 slab cabinet_1（role=cabinet）、task={}、slabs=[cabinet_1_top]、n_dynamic=0 → 无 support_top、无任务对象",
        ],
        "root_cause": ("上游 autograph 以照片 floor 语义掩码∩有效深度拟合地平面作世界系（无可见地面即失败，无回退）；"
                       "支撑面(slab)识别依赖标注类别+高度/面积规则，对无桌类 slab 的场景不产生 support_top；"
                       "两场景均未利用数据集自带的相机位姿/深度/3D 标注信息（HOPE-Video 逐帧内外参+深度；ARKitScenes 3dod_annotation/3dod_mesh/traj）。"),
        "q34_evidence": [Q34_ROOT + "/runs/stage1/recon_coverage.json",
                         Q34_ROOT + "/runs/stage1/hope_scene_0001/logs/autograph.log",
                         Q34_ROOT + "/runs/stage1/arkit_40777079/logs/autograph.log"],
        "checks_blocked": ["E1.recon_scenes_covered"],
    },
    {
        "id": "FC-02",
        "name": "COLMAP_WEAK_REGISTRATION",
        "title": "COLMAP 配准：arkit_40753679 弱配准/无好初始对",
        "affected_scenes": ["arkit_40753679"],
        "symptoms": [
            "poses（splat_capture）：registered 57/181 帧、1381 点、2 models、reprojection 0.76px；No good initial image pair found",
            "W=sim3 后 planes(c,R,t) 的 support 层点集为空 → plane_z(z) 对空数组 np.histogram → ValueError zero-size array（capture.py:631/393）",
        ],
        "root_cause": ("低纹理/弱视差 640x480 vga_wide 视频帧：COLMAP 增量 SfM 序列匹配 overlap=20、特征/配准阈值默认，"
                       "初始对差，配准帧不足以覆盖支撑/地面平面层；未利用 ARKitScenes 自带 traj 位姿/深度作校准证据。"),
        "q34_evidence": [Q34_ROOT + "/runs/stage1/recon_coverage.json",
                         Q34_ROOT + "/runs/stage1/arkit_40753679/logs/splat_capture.log"],
        "checks_blocked": ["E1.recon_scenes_covered"],
    },
    {
        "id": "FC-03",
        "name": "AGENT_OBJECT_MODELING_CONTRACT",
        "title": "对象建模契约：agent_blender 阻塞 hope_scene_0000/fruits_00 全交付",
        "affected_scenes": ["hope_scene_0000", "fruits_00"],
        "symptoms": [
            "两场景到 support carve 成功后，qa/model_requests.json 要求 agent/model.py（hope: can；fruits: pear 等）",
            "route=agent_blender：ready=false，缺 agent/objects/<obj>/model.py、mechanisms.json、physics_priors.json、object_understanding.json 与原生 Isaac 证据；task_zone/deliver 无法完成",
        ],
        "root_cause": ("上游默认对象路由 agent_blender 要求代理编写每对象 Blender 参数化 model.py + 声明机制/物理先验/对象理解 + "
                       "拟合/OBJ 逐轮证据 + 原生 Isaac 被动/接触/材质证据；Q34 未走该契约（孪生由 build_physics_twin.py 程序化构造并登记 D-14），"
                       "因此上游交付链路（twin_run/交付 USDZ）未完成。"),
        "q34_evidence": [Q34_ROOT + "/runs/stage1/recon_coverage.json",
                         Q34_ROOT + "/runs/stage1/hope_scene_0000",
                         Q34_ROOT + "/runs/stage1/fruits_00"],
        "checks_blocked": [],
        "blocks": ["上游 twin_run/deliver 交付链（点 1-A 完整交付的非机判能力缺口；Q34 这两景已有程序化孪生，E1.recon_scenes_covered 计数为已建孪生，不受 FC-03 直接阻塞）",
                   "FC-05 upstream_cousins_mechanism_executed 的前置（需已验收 twin_run/交付会话）"],
        "attribution_note": "review A-01/B-03 修正：FC-03 不直接改 E1.recon_scenes_covered（Q34 closure.py 的 E1 计数已含 hope_scene_0000/fruits_00 两孪生）；round0 失败类实例计数 7 仍含 FC-03 2 例，如实登记为检查外能力缺口",
    },
    {
        "id": "FC-04",
        "name": "REFINEMENT_LOOP_NOT_CONVERGED",
        "title": "闭环收敛：local_difference 0.0997>0.02，PSNR/SSIM 轻微退化",
        "affected_scenes": ["hope_scene_0000"],
        "symptoms": [
            "5 轮（4 接受）：mask IoU 0.7683→0.8882（≥0.85，Δ+0.12）；local_difference 0.2339→0.0997（>0.02）",
            "PSNR 12.2856→12.2798 dB（退化）、SSIM 0.64392→0.64339（退化）→ E2.error_decreases_to_threshold 失败",
        ],
        "root_cause": ("Q34 闭环用质心/包围盒启发式只调 center/radius/height，轮数≤6、每轮步长粗；无颜色/材质参数优化；"
                       "接受准则只看 IoU 未约束 PSNR/SSIM；local_difference 为上游 pieces(...,0.003) 全部差异块的 reference 面积份额之和，"
                       "需边界近像素级贴合（IoU 需≈0.98+）且残差块<0.003×reference 面积。"),
        "q34_evidence": [Q34_ROOT + "/runs/stage2/hope_scene_0000/loop_rounds.json"],
        "checks_blocked": ["E2.error_decreases_to_threshold"],
    },
    {
        "id": "FC-05",
        "name": "COUSINS_MECHANISM_CHAIN",
        "title": "cousins 链：需已验收 twin_run/交付会话，上游机制未执行",
        "affected_scenes": ["hope_scene_0000"],
        "symptoms": [
            "cousins.json: upstream_generation_mechanism_executed=false；仅契约脚本生成变体 + 上游 compare_structure/validate_cousin 校验通过",
            "上游 real2sim_harness.cousins 需 final.json status=accepted + attempt/scene.blend + agent_scene.py；calibrated_scene_reconstruction.cousins 需交付会话（manifest/scene_graph/objects/资产库）",
        ],
        "root_cause": ("上游完整 cousins 机制依赖已验收 twin_run（agent_blender 交付链完成为前提）或交付会话；Q34 孪生为程序化构造（D-14/D-15），"
                       "未走上游交付链，故上游 cousins 生成机制无可挂载的父场景。"),
        "q34_evidence": [Q34_ROOT + "/runs/stage2/hope_scene_0000/cousins.json"],
        "checks_blocked": ["E3.upstream_cousins_mechanism_executed"],
    },
]

# 修复提案（LOCK 冻结；每失败类 >=1；含预期效果与测试方法）
REPAIR_PROPOSALS = [
    {
        "id": "RP-01a", "failure_class": "FC-01", "target_scene": "hope_scene_0001",
        "title": "数据集相机位姿/深度推导世界系（无可见地面时的地平面回退）+ 多视角水平面融合",
        "approach": ("读取 HOPE-Video scene_0001 逐帧 json 的相机内外参与深度（数据集自带传感器信息，已在 Q34 DATASETS 钉死，非新数据源）："
                     "1) 由相机轨迹/外参估重力/上方向（相机上轴与世界重力一致性），将深度点云按估定姿态反投影得水平面；"
                     "2) 对有效深度点云做 RANSAC 水平面检测，取最大水平支持面（桌顶 z_ref）并结合相机高度定世界系，写 parsing/world_frame.json；"
                     "3) 或以上游 draft_floor 同构的 observed-plane 机制：以数据集外参/深度生成的辅助地面证据审核通过并 activate；"
                     "4) 之后按上游 pipeline 继续 graph→poses→anchor(跳过 robot)→support；必要时对 autograph.floor_frame 上游打补丁回退到数据集世界系。"),
        "expected_effect": ("hope_scene_0001 通过 autograph 得 scene_graph（table_1 support + 动态对象），随后 poses/support_carve 成功并建孪生 → E1.recon_scenes_covered 场景覆盖 +1。"),
        "test_method": ("同 5 场景测试：hope_scene_0001 重跑 graph→poses→support_carve→build twin→Isaac 断言/回放；"
                        "记录 parsing/world_frame.json、scene_graph、support_carve、twin_meta/assertions；按 25 checks 重新评估（期望 E1.recon_scenes_covered 场景计数 5 中 hope_0001 达标）。"),
    },
    {
        "id": "RP-01b", "failure_class": "FC-01", "target_scene": "arkit_40777079",
        "title": "支撑面识别改进：几何水平面检测 + 数据集 3D 标注/网格（3dod_annotation/3dod_mesh）校准支撑 slab 与对象",
        "approach": ("以 ARKitScenes 自带 3dod_mesh.ply + 3dod_annotation.json（柜/架 OBB 与 y 高度）与重建点云："
                     "1) 检测高于地面 0.4–1.2m 的显著水平面（柜顶/架板）作为 support_top slab（几何 RANSAC + 标注标签 role 归位）；"
                     "2) 由标注/实例掩码给 static/dynamic objects 与 support 关系补齐 scene_graph（task.support 指向新 support）+ 写 scene_graph.json（review 记录）；"
                     "3) 若上游 autograph 无 support_top 触发条件，以 s2r2b 修复模块写入 scene_graph.json 后进入 poses/support。"),
        "expected_effect": ("arkit_40777079 产出含 support_top + 至少 1 对象的 scene_graph，poses→support_carve 成功并建孪生 → 场景覆盖 +1。"),
        "test_method": ("同 5 场景测试：arkit_40777079 重跑 graph(reviewed)→poses→anchor→support_carve→twin→Isaac 断言/回放；"
                        "记录 support plane 拟合残差/高度与 scene_graph；按 25 checks 重新评估。"),
    },
    {
        "id": "RP-02", "failure_class": "FC-02", "target_scene": "arkit_40753679",
        "title": "COLMAP 弱配准修复：特征/配对增强 + 数据集相机位姿/深度作为校准证据的 posed_frames 回退",
        "approach": ("两条依次尝试：1) 上游参数增强：camera_reconstruction.json 提高 keep/降低 step、扩展 loop 配对/顺序 overlap（必要时对 capture.py 打补丁："
                     "提高 max_num_features、降低 initial pair/registration 阈值、增大 sequential overlap 并加低阈值 matching）；"
                     "2) 若仍弱配准/planes 空：用 ARKitScenes lowres_wide.traj 相机位姿 + 内参 + lowres_depth，"
                     "经 world_frame 相似变换（由已通过 draft_floor 的 f0234 视图对齐）生成 parsing/posed_frames/cameras.npz（与上游 posed_frames 同格式），"
                     "并修复 capture.py:planes 的空层退化，进入 anchor/support_carve。所有补丁入 patch 清单并登记偏差。"),
        "expected_effect": ("arkit_40753679 获得覆盖支撑/地面的 posed_frames（配准或校准证据），support_carve 成功并建孪生 → 场景覆盖 +1。"),
        "test_method": ("同 5 场景测试：arkit_40753679 重跑 poses(或回退 posed_frames)→anchor→support_carve→twin→Isaac 断言/回放；"
                        "记录配准帧数/点数或 traj 对齐残差与 file sha；按 25 checks 重新评估。"),
    },
    {
        "id": "RP-03", "failure_class": "FC-03", "target_scene": "hope_scene_0000,fruits_00",
        "title": "补齐 agent_blender 对象建模契约（主）——model.py + mechanisms.json + physics_priors.json + object_understanding.json + 证据链",
        "approach": ("按 docs/agent/workflow.md 与 skills/twin-model/SKILL.md：为 hope_scene_0000（can 等）与 fruits_00（pear 等）任务对象编写 "
                     "configs/<name>/agent/objects/<obj>/model.py（Blender 参数化模型）、agent/modeling_plan.json、agent/mechanisms.json、"
                     "agent/physics_priors.json、agent/object_understanding.json；运行上游 object_hull/object_fit/blender.pipeline（拟合）/object_refine（OBJ 轮）/support_marks/object_closeups，"
                     "生成并审查 OBJ 证据与原生 Isaac 被动/接触/材质证据，直至 routes --require-reviewed 通过；"
                     "后备（design 裁决 3c）：仅当某对象契约补齐一轮后仍失败，才显式 --object-route template 并登记降级。"
                     "完成证据契约（FC-03 解决判据，review B-10）：写 runs/stage1/<scene>/agent_contract.json，schema "
                     "simpraxis.s2r2b.agent_contract.v1，字段 resolved(bool)、all_objects_reviewed_pass(bool)（由上游产物派生："
                     "qa/model_requests.json 全部 route=agent_blender 对象 ready=true、OBJ.<obj> 当前 review round 经 gates/object_state 通过、"
                     "routes --require-reviewed 返回 0）、model_requests_sha256、objects[{object,model_py,model_py_sha256,obj_review_files[],ready}]、"
                     "upstream_deliver{usdz_path,usdz_sha256,open_evidence_path}、evidence_files[]（全部带存在性与 sha256 核对）。"),
        "expected_effect": ("hope_scene_0000 与 fruits_00 完成上游 agent_blender 对象建模与 task_zone→deliver 交付链（USD/USDZ + OBJ/原生证据），"
                            "runs/stage1/<scene>/agent_contract.json resolved=true；消除 FC-03 能力缺口并为上游 cousins（FC-05）提供父场景。"
                            "注意（review A-01/B-03 修正）：FC-03 不改变 E1.recon_scenes_covered 计数（Q34 程序化孪生已计 2 景），"
                            "其效果记入失败类实例下降与点 1-A 交付完备性/FC-05 解锁。"),
        "test_method": ("同 5 场景测试：hope_scene_0000/fruits_00 从 task_zone 起重跑至 deliver（或等价上游验收），"
                        "核对 qa/model_requests.json ready、OBJ 证据、交付 USDZ 与 Isaac 断言/回放；生成 runs/stage1/<scene>/agent_contract.json "
                        "并核对其 schema/rederived 字段与引用文件 sha；按 25 checks 重新评估，FC-03 失败类实例数由 2→0。"),
    },
    {
        "id": "RP-04", "failure_class": "FC-04", "target_scene": "hope_scene_0000",
        "title": "闭环优化升级：面向 local_difference 的细粒度参数优化 + 颜色/材质参数联合优化 + 不退化接受准则",
        "approach": ("在脚本内自动参数优化（坐标模式搜索；参数 center/radius/height + 材质颜色 material_rgb）："
                     "目标函数以 mask IoU 与上游 pieces(...,0.003) 的 local_difference 为主；渲染分辨率沿用冻结协议 640×480（与参考同分辨率，不放大/不换口径）；"
                     "接受准则要求 mask IoU 提升且 local_difference 下降且 PSNR/SSIM 不退化（颜色参数轮调整 material_rgb 使 PSNR/SSIM >= round0）；"
                     "轮数上限提高（max_rounds=10）且逐轮保存渲染/mask/参数 diff；每轮三指标记录。阈值 N9 不变（IoU>=0.85, local<=0.02, ΔIoU>=0.05, PSNR/SSIM 不退化）。"
                     "测量协议以本提案 locked_measurement_protocol 为唯一真值（review B-15 修正）。"),
        "expected_effect": ("final_mean_local_difference<=0.02 且 mask IoU>=0.85 与提升>=0.05 且 PSNR/SSIM 不退化 → E2.error_decreases_to_threshold 通过。"),
        "test_method": ("同一 hope_scene_0000 can 参考掩码重跑闭环；核对 loop_rounds.json 逐轮三指标/接受记录；"
                        "eval_round/closure 由 rounds 数值独立重算 checks（不信任 summary 布尔），并核对参考文件 sha 与协议。"),
        "locked_measurement_protocol": {
            "scene_id": "hope_scene_0000", "label": "can", "instance_id": 4,
            "ref_mask": "parsing/masks.npz['masks'][4] (bool, 480x640, area 8558 px)",
            "ref_mask_sha256": "35c0a7b0d8926e13258d11b72fdd6b2c6d48ce7b2b01de7700b70e50a09a9be2",
            "ref_rgb": "capture/rgb.png",
            "ref_rgb_sha256": "6014d9376bc46c9240ace55af49db7e941154d90333a6e5f4624527bb624d48a",
            "render_resolution": [640, 480],
            "local_difference": "sum(share for pieces(ref_mask, cand_mask, 0.003)); share=3px-open-diff component area / ref_mask area (upstream object_refine.pieces, parameter 0.003 unchanged; >=2px thick)",
            "psnr_ssim": "metrics_appendix_d.psnr / ssim on full-frame RGB in [0,1], candidate RGB render resized to reference resolution; same formulas as Q34 loop_rounds.json",
            "thresholds": {"final_mask_iou_min": 0.85, "final_mean_local_difference_max": 0.02, "mask_iou_reduction_min": 0.05,
                           "psnr_not_below_round0": True, "ssim_not_below_round0": True, "accepted_rounds_min": 2},
            "anti_bypass": "不得更换参考对象/参考掩码/参考图、不得改变渲染分辨率或 pieces(...,0.003) 参数/口径；eval_round 必须按 rounds 的 round0 与 final 数值重算上述 checks，忽略自报布尔",
        },
    },
    {
        "id": "RP-05", "failure_class": "FC-05", "target_scene": "hope_scene_0000",
        "title": "上游 cousins 机制执行：交付/验收链补齐后运行上游 cousins 生成与功能保持验证",
        "approach": ("在 RP-03 交付链完成后：1) 优先运行 calibrated_scene_reconstruction.scene.cousins.variants（上游 run_session.sh cousins 阶段）生成 >=2 表亲（PBR/资产替换/结构变化）；"
                     "2) 若上游 twin_run（real2sim_harness）链路可得，亦运行 real2sim_harness cousins；"
                     "3) 逐表亲记录结构/部件/材质变化 diff、几何指纹、上游 compare_structure/validate_cousin 与运动/功能复验；"
                     "使 upstream_cousins_mechanism_executed=true 且功能保持/非参数差异检查通过。"
                     "替代路径（review B 建议）：若 RP-03 未获已验收 twin_run，则走 calibrated_scene_reconstruction.scene.cousins.variants（交付会话路径）；"
                     "两者任一执行均须在 cousins.json 写 upstream_mechanism 块：{executed(bool), command, log_path, log_sha256, "
                     "generated_files[{path,sha256}], validator_outputs[{tool,ok,path?,sha256?}]}；command 必须命中上游机制入口白名单"
                     "（real2sim_harness cousins / calibrated_scene_reconstruction.cousins / calibrated_scene_reconstruction.scene.cousins.variants / "
                     "run_session.sh cousins / scene-runner），validator_outputs 至少 1 条且 ok=true（带 path 者校验存在与 sha）；"
                     "eval_round 校验 executed=true 且日志/产物/验证输出文件存在与 sha 一致。"),
        "expected_effect": ("E3 三 checks 全 pass → 点 1-C 达成。"),
        "test_method": ("同 5 场景测试：hope_scene_0000 运行上游 cousins 机制；核对 cousins.json/cousin_*.json/manifest 与上游日志；按 25 checks 重新评估。"),
    },
]

# 迭代结构（计划 §3.1；LOCK 冻结）
ITERATION_PROTOCOL = {
    "max_rounds": 5,
    "min_rounds_before_stop": 3,
    "per_round_failure_classes_max": 2,
    "round0_baseline": "Q34 闭包读数（22/25 checks 通过；failed: E1.recon_scenes_covered, E2.error_decreases_to_threshold, E3.upstream_cousins_mechanism_executed）",
    "per_round_procedure": [
        "选定 1–2 个失败类（优先未解决且可验证的修复提案）",
        "实现修复（上游 patch 或 scripts/track/s2r2b/ 模块；登记补丁 sha/偏差）",
        "同 5 场景测试（钉死场景，不换源不凑数）",
        "对照验收基准 v2 同一 25 checks 重新评估（阈值不改；eval_round.py 快照证据 sha）",
        "记录改进曲线（passed_checks/failed_checks/失败类实例计数/成本）",
        "未达标则分析新失败进入下一轮",
    ],
    "rounds_planned": [
        {"round": 1, "failure_classes": ["FC-04", "FC-01"], "note": "闭环收敛修复 + hope_scene_0001 地平面/世界系回退"},
        {"round": 2, "failure_classes": ["FC-02", "FC-01"], "note": "arkit_40753679 配准修复 + arkit_40777079 support slab"},
        {"round": 3, "failure_classes": ["FC-03"], "note": "agent_blender 对象建模契约补齐"},
        {"round": 4, "failure_classes": ["FC-05"], "note": "上游 cousins 机制（若 RP-03 已完成交付）"},
        {"round": 5, "failure_classes": ["FC-01", "FC-02"], "note": "收口轮：仅限 ≤2 个残留失败类（按进展在 ≤2 上限内选取；review A-02/B-04 修正）"},
    ],
    "stop_conditions": {
        "met": ("E1–E4 全部 23 checks 通过（E5 为报告轴，其成本/递归件于阶段 2 封板产出）→ 进入阶段 2 终测；"
                "closure 终判要求 25/25 checks（E5 报告轴 checks 须齐备，但不进 POINT 判词；E5 未齐 closure problems 非空）"),
        "plateau": ("改进轮（round>=1，不含 round0 基线）至少 min_improvement_rounds=3 轮，且最后两轮相对各自上一轮均无改善："
                    "e1_e4_passed_checks_i <= e1_e4_passed_checks_{i-1} 且 failed_checks_i >= failed_checks_{i-1} 且 "
                    "failure_class_instances_i >= failure_class_instances_{i-1}（由 improvement_curve.json 机算，closure 校验，不得只认自报字符串）"
                    "→ 提前停 → Q34B_PLATEAU（blind_review_pass 为前置；盲评未过则 Q34B_NOT_ESTABLISHED；"
                    "若机算 plateau=false 而 stop_record 写 plateau，则不出 PLATEAU 落 NOT_ESTABLISHED）"),
        "budget": "会话/网关帽 26 用尽或 USD 超推算线 $800（超线先停报用户）",
        "hard_stops": ["磁盘可用 <20GiB", "连续两轮同一仪器缺陷", "供应商配额耗尽"],
    },
    "plateau_definition": {
        "min_improvement_rounds": 3, "round0_excluded": True,
        "min_rounds_before_stop": 3, "consecutive_non_improving_rounds": 2, "compare_to": "previous_round",
        "non_improving_round_criteria": ["e1_e4_passed_checks_i <= e1_e4_passed_checks_{i-1}",
                                         "failed_checks_i >= failed_checks_{i-1}",
                                         "failure_class_instances_i >= failure_class_instances_{i-1}"],
        "machine_checked_from": "runs/improvement_curve.json",
        "stop_record_required_fields": ["stop_reason", "round", "evidence_file", "evidence_sha256"],
        "stop_record_stop_reason_allowed": ["met", "plateau", "budget", "hard_stop"],
    },
    "improvement_curve_fields": ["round", "passed_checks", "failed_checks", "failed_check_ids",
                                 "e1_e4_passed_checks", "e1_e4_total_checks",
                                 "failure_class_instances", "failure_class_counts",
                                 "newly_passed_checks", "changes", "cost"],
    "cost_record_fields": ["tool_calls", "wallclock_s", "gpu_seconds", "usd", "sessions", "gateway_calls"],
    "evidence_tree_rule": ("每轮评估在 Q34b 证据根 /mnt/artifacts/simpraxis/rsi_s2r2b/ 上进行："
                           "Q34 只读产物（stage1/stage2/stage3/ablations/table2_deviations/scope_lines）经 runs/inherited_from_q34.json "
                           "（逐文件 q34_sha256/current_sha256/modified/modification_note）继承为工作树起点并受 closure 机验；"
                           "新修复场景/闭环/表亲产物写入 Q34b 根（不改 Q34 原根）；"
                           "round0 读数 = Q34 闭包 22/25（E1–E4 20/23）；stage1 各轮在 Q34b 根的 passed_checks 因 E5 报告轴件未产出而计 20–23/25，"
                           "故改进曲线主指标为 e1_e4_passed_checks（23 分母，跨轮与 round0 可比），passed_checks 照实记录；"
                           "Q34b 根继承的 Q34 legacy loop_rounds.json 在继承清单标记未修改时按 Q34 基线口径通过 E2.reference_parse；"
                           "round1 重跑 loop_optimize 生成 simpraxis.s2r2b 新格式（带 reference_parse）后按严格协议校验（review B-24）；"
                           "每轮 eval_round 快照 25 checks 与证据文件 sha。"),
    "newly_passed_checks_definition": "相对上一轮由 fail→pass 的 check id 列表（round1 相对 round0）",
}

# Q34 基线读数（round0；来自 Q34 closure_check.json）
Q34_BASELINE_READING = {
    "source": Q34_CLOSURE_PATH,
    "sha256_expect": Q34_CLOSURE_SHA_EXPECT,
    "checks_total": CHECKS_TOTAL,
    "e1_e4_total_checks": 23,
    "passed_checks": 22,
    "e1_e4_passed_checks": 20,
    "failed_checks": 3,
    "failed_check_ids": [
        "E1.recon_scenes_covered",
        "E2.error_decreases_to_threshold",
        "E3.upstream_cousins_mechanism_executed",
    ],
    "e_status": {"E1": "failed", "E2": "failed", "E3": "failed", "E4": "all_pass", "E5": "all_pass"},
    "verdicts": {"point1": "POINT1_NOT_ESTABLISHED", "point8": "POINT8_PARTIAL"},
    "failure_class_counts_round0": {"FC-01": 2, "FC-02": 1, "FC-03": 2, "FC-04": 1, "FC-05": 1},
    "failure_class_instances_round0": 7,
    "failure_class_counts_note": ("FC-03 的 2 个实例为「检查外能力缺口」（上游交付链未走），不直接阻塞 E1.recon_scenes_covered；"
                                  "round0 失败 checks 3 项对应 FC-01(部分)/FC-02/FC-04/FC-05（review A-01/B-03 修正）"),
    "mapping_failed_checks_to_failure_classes": {
        "E1.recon_scenes_covered": ["FC-01（hope_scene_0001, arkit_40777079）", "FC-02（arkit_40753679）"],
        "E2.error_decreases_to_threshold": ["FC-04（hope_scene_0000 loop）"],
        "E3.upstream_cousins_mechanism_executed": ["FC-05（hope_scene_0000 cousins）"],
    },
    "note": "Q34 判词保留为第一次尝试读数不翻案；Q34b round0 = Q34 闭包 22/25（E1–E4 20/23）",
}

# check -> 验收基准 v2 子判据映射（review B-06：点 1 scope line 覆盖须逐子判据）
CHECK_TO_CRITERION = {
    "E1.recon_scenes_covered": "1-A", "E1.ablations_covered": "1-A",
    "E1.twin_provenance_bound_to_recon_scene": "1-A",
    "E1.collision_bodies_present_valid": "1-A",
    "E1.joint_cap_revolute_limits_drive": "1-A", "E1.joint_gear_revolute_limits_drive": "1-A",
    "E1.joint_drawer_prismatic_limits_drive": "1-A", "E1.soft_or_cloth_present": "1-A",
    "E1.fluid_properties_present": "1-A",
    "E1.clean_isaac_open_schema_assertions": "1-D",
    "E1.physics_replay_finite_and_settled": "1-D",
    "E2.reference_parse_tools_executed": "1-B", "E2.iterative_rounds_with_evidence": "1-B",
    "E2.error_decreases_to_threshold": "1-B",
    "E3.upstream_cousins_mechanism_executed": "1-C", "E3.functional_preservation_validated": "1-C",
    "E3.non_parametric_variant_distinct": "1-C",
    "E4.metrics_all_11_implemented": "8-impl", "E4.selfcheck_positive_controls": "8-impl",
    "E4.selfcheck_negative_controls": "8-impl",
    "E4.measured_on_twins": "8-measure-twin", "E4.table2_deviation_register": "8-measure-twin",
    "E4.physcal_table3_deferred_scope_line": "8-measure-physcal",
    "E5.stage_cost_records_complete": "E5", "E5.recursive_axis_registered": "E5",
}

# 冷跑基线（review B-13：钉死开工基线 = Q34 终树 9068a6f 的冷跑日志；零新增红 = 当前失败集 ⊆ 基线失败集）
COLD_RUN_BASELINE = {
    "source_head": "9068a6f9980a49ae3fbc7697ad25dc674bdc2345",
    "log_path": Q34_ROOT + "/closeout/cold_run_current.log",
    "log_sha256": "f15f63caecbbb46ed0ef33d14b0aeb16aa253195d4caeed3b8e5a76110eea4b4",
    "counts": {"failed": 6, "passed": 5606, "skipped": 17, "deselected": 102},
    "failed_ids": [
        "tests/benchmark/test_phase281_foundation.py::test_ac_p281_0_01_repo_matches_baseline",
        "tests/benchmark/test_phase281_foundation.py::test_ac_p281_0_10_freeze_check_detects_drift",
        "tests/benchmark/test_phase281_foundation.py::test_ac_p281_0_11_p280_judge_unaffected",
        "tests/benchmark/test_task0_intake.py::test_ac_p0_0_9_invariants_before",
        "tests/milestoneS2D1/test_s2d1_instruments.py::test_splits_build_and_validation_reproduction",
        "tests/milestoneS2D1/test_s2d1_instruments.py::test_prereg_and_lock_rules_consistency",
    ],
    "zero_new_red_definition": "current_failed_ids - baseline_failed_ids == []",
    "command": "source scripts/00_env.sh; /mnt/venvs/simpraxis/bin/python -m pytest tests -q -k 'not test_04' -m 'not paid and not kb_integration'",
}

# FC-03 解决证据契约（review B-10；与 eval_round 一致）
FC03_CONTRACT = {
    "path_pattern": "runs/stage1/<scene>/agent_contract.json",
    "schema": "simpraxis.s2r2b.agent_contract.v1",
    "resolved_definition": ("resolved==true 且 all_objects_reviewed_pass==true 且 model_requests_sha256 与 session qa/model_requests.json 一致、"
                            "objects[*].ready==true 且 obj_review_files 存在、upstream_deliver.usdz_path 存在且 sha 匹配、"
                            "evidence_files 全部存在且 sha 匹配；派生于上游 routes --require-reviewed 通过（exit 0）"),
    "required_fields": ["schema", "scene_id", "resolved", "all_objects_reviewed_pass", "model_requests_sha256",
                        "objects", "upstream_deliver", "evidence_files"],
    "evidence_files_rule": "evidence_files 必须为非空列表，每项 {path, sha256} 且文件存在与 sha 匹配",
    "open_evidence_rule": "upstream_deliver.open_evidence_path 必须存在；若提供 open_evidence_sha256 则必须匹配（review A3-02）",
}

# 判词（design 2026-12-18 裁决 1：双轴保留 POINT1_*/POINT8_*；总判词 Q34B_*；ESTABLISHED 须带「在 SL-01 范围内」限定）
POINT1_VERDICTS = [
    "POINT1_ESTABLISHED", "POINT1_PARTIAL", "POINT1_NOT_ESTABLISHED",
    "POINT1_INSTRUMENT_DEFECT", "POINT1_INVALID_CONTAMINATED",
]
POINT8_VERDICTS = [
    "POINT8_ESTABLISHED", "POINT8_PARTIAL", "POINT8_NOT_ESTABLISHED",
    "POINT8_INSTRUMENT_DEFECT", "POINT8_INVALID_CONTAMINATED",
]
Q34B_VERDICTS = [
    "Q34B_ESTABLISHED", "Q34B_PARTIAL", "Q34B_NOT_ESTABLISHED", "Q34B_PLATEAU",
    "INSTRUMENT_DEFECT", "INVALID_CONTAMINATED",
]
Q34B_ESTABLISHED_QUALIFIER = "在 SL-01 范围内"

# 继承 SL-01（Q34 已用户签收；quote_sha256 绑定；Q34b 不抢跑 Q35=R2）——盘上 provenance 见 closeout/scope_lines.json
SL01_INHERITED = {
    "id": "SL-01",
    "criterion": "8-measure-physcal",
    "baseline_ref": "RSI_Q33_验收基准_v2.md 点 8：物理校准评测（Table 3 口径）在真实视频上跑并对照登记偏差",
    "substitution": "不在 Q34 执行 Table 3 物理校准视频评测，移至 Q35（R2）",
    "difference": "点 8 判据中的物理校准部分本战役不产出读数；仅做 Appendix D 指标实现/自检与 Table 2 孪生测量",
    "rationale": "计划 §1.2 不做 R2；§0.2 Q35=R2 明确承接；数据源 EV-RealPhys/GAUGE/IRIS 列在基准 §3 点 2/8 行",
    "status": "signed",
    "inherited_from": Q34_SCOPE_LINES_PATH,
    "inherited_from_sha256": "a7acd5eb87ddb863e7b4285b98723c98319e0f985405a79b4011c9b6a4206488",
    "user_signoff": {
        "verdict": "APPROVE",
        "by": "用户（AskUserQuestion 结构化选项选择；design 转呈）",
        "at_iso": "2026-12-18",
        "method": "AskUserQuestion structured option selection",
        "quote": "签收 SL-01（推荐）",
        "quote_sha256": "3c84f00441ce48f486f567aec29db599bf89e0b34e38e52c46448cf60c92fb79",
        "context_full": {
            "quote": "Q34 只做 Table 2 保真度面（Appendix D 指标测孪生）；Table 3 物理校准（EV-RealPhys/GAUGE/IRIS 真实视频反演）归 Q35=R2。这是计划既定分工，引文能力无降格，只是分两战役执行。",
            "quote_sha256": "ce9f795eb2a1167626fefa93330fc7fe1d6cff0597128d623b3703af35492c10",
        },
        "note": "quote 为所选选项标签逐字原文；选项语义全文见 context_full（由 design 转呈）",
    },
}

D_01 = ("D-01：开发/评审/agentic 建景的 LLM 辅助以 deepseek-v4.1-flash 替代论文 GPT-6 Astra"
        "（沿 S2-R1 用户 2026-12-17/18 授权）；非 LLM 面数值锚不变，数值偏差如实登记。")

INITIAL_DEVIATIONS = [
    "Q34B-D-01：复用 Q34 只读资产 /mnt/assets/simpraxis/rsi_s2r2/{datasets,weights,upstream} 与已装 venv；"
    "本战役工作副本新建 /mnt/assets/simpraxis/rsi_s2r2b/upstream/real2worlds2real（envs 等以 symlink 复用），不改 Q34 证据根与会话",
    "Q34B-D-02：上游补丁（若需）只在 s2r2b 工作副本打 patch，登记补丁文件 sha256 与上游文件/行号；/mnt/assets/simpraxis/rsi_s2r2 原副本保持只读",
    "Q34B-D-03：数据集自带传感器信息作为输入/校准证据（design 2026-12-18 裁决 3b 允许）：HOPE-Video 逐帧 depth/相机内外参/物体位姿 json；"
    "ARKitScenes lowres_wide.traj 位姿/内参 + 3dod_annotation.json + 3dod_mesh.ply（均在 Q34 钉死 DATASETS 内，非新数据源）",
    "Q34B-D-04：对象建模以补齐 agent_blender 契约为主；--object-route template 仅在某对象契约补齐一轮后仍失败时作为后备显式启用并登记降级（design 裁决 3c）",
    "Q34B-D-05：继承 Q34 偏差登记 D-01..D-17（/mnt/artifacts/simpraxis/rsi_s2r2/closeout/deviation_registry.json）为基线偏差集；Q34b 新增偏差 append 至本战役 registry",
    "Q34B-D-06：Q34 判词与证据保留只读不翻案；Q34b 为新战役、新预注册、新判词；5 场景与阈值同 Q34 不改（D-07/D-08 继承）",
    "Q34B-D-07：预算/账 2928 按 design 2026-12-18 裁决 6：gateway 硬帽 26、会话帽 26、task caps 0/1/2/3=2/15/3/6（和=26）、费用估 $200–400、推算线 $800",
    "Q34B-D-08：SL-01 由 Q34 用户 2026-12-18 签收，Q34b 沿用（quote_sha256 绑定，inherited_from_sha256=a7acd5eb… 记入 closeout/scope_lines.json）；"
    "Q34B_ESTABLISHED 判词文本必须带「在 SL-01 范围内」限定语（design 裁决 1）",
    "Q34-D-01（继承 Q34 偏差）：开发/评审/agentic 建景的 LLM 辅助以 deepseek-v4.1-flash 替代论文 GPT-6 Astra"
    "（沿 S2-R1 用户 2026-12-17/18 授权）；非 LLM 面数值锚不变，数值偏差如实登记。（review A-14 去重号）",
]


def repo_root() -> Path:
    return Path(__file__).resolve().parents[3]
