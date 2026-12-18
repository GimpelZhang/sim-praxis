#!/usr/bin/env python3
"""RSI-S2-R2（track_2 Q34 真实采集→物理孪生与保真度基准）冻结口径单一真值。

计划：~/文档/RSI_S2R2_Plan_detailed.md v1.0（用户 2026-12-18 指示执行=Gate1）。
验收边界：~/文档/RSI_Q33_验收基准_v2.md 点 1（A/B/C/D）+ 点 8 判据。
账 2927 / 分支 rsi-s2r2 / 根 /mnt/artifacts/simpraxis/rsi_s2r2。
"""
from __future__ import annotations

from pathlib import Path

SCHEMA_PREREG = "simpraxis.s2r2.prereg.v1"
SCHEMA_LOCK = "simpraxis.s2r2.prereg_lock.v1"
SCHEMA_INSTRUMENTS = "simpraxis.s2r2.instruments.v1"

PLAN_PATH = "/home/vipuser/文档/RSI_S2R2_Plan_detailed.md"
BASELINE_PATH = "/home/vipuser/文档/RSI_Q33_验收基准_v2.md"
TASK_SOURCE_PATH = "/home/vipuser/文档/track_2_samples.txt"
PROPOSAL_PATH = "/home/vipuser/文档/Real2Worlds2Real_proposal.md"

LEDGER_PHASE = 2927
BRANCH = "rsi-s2r2"
ROOT = "/mnt/artifacts/simpraxis/rsi_s2r2"
ASSETS_ROOT = "/mnt/assets/simpraxis/rsi_s2r2"
UPSTREAM_REPO = "/mnt/assets/simpraxis/rsi_s2r2/upstream/real2worlds2real"
UPSTREAM_HEAD_EXPECT = "70fce55"  # S2-R1 已验证的同一克隆副本
PAPER_TXT = "paper/2611.31098.txt"
PAPER_PDF = "paper/2611.31098.pdf"

# 复用 S2-R1 既有只读工具（venv/Blender/ffmpeg）
WEIGHTS_HOST_PY = "/mnt/venvs/rsi_s2r1_host/bin/python"
BLENDER_BIN = "/mnt/assets/simpraxis/rsi_s2r1/blender/blender"
FFMPEG_BIN = "/mnt/assets/simpraxis/rsi_s2r1/ffmpeg/ffmpeg"
FFPROBE_BIN = "/mnt/assets/simpraxis/rsi_s2r1/ffmpeg/ffprobe"
ISAAC_VENV_PY = "/mnt/venvs/isaac-arena/bin/python"
ISAAC_ARENA = "/mnt/assets/simpraxis/isaac/IsaacLab-Arena"
ISAAC_LAB_ROOT = ISAAC_ARENA + "/submodules/IsaacLab"

BUDGET = {
    "session_cap": 30,
    "sessions_plan": {"stage0": 3, "stage1": 6, "stage2": 8, "stage3": 5, "reserve": 3},
    "usd_estimate": [300, 600],
    "usd_reckoning_line": 1200,
    "gateway_hard_cap": 60,
    "gateway_task_caps": {1: 8, 2: 14, 3: 16, 4: 10, 5: 12},
    "disk_free_bytes_at_lock": None,  # filled from precheck
    "disk_hard_stop_bytes": 20 * 1024 ** 3,  # 计划 §7：磁盘 <20G 硬停
    "disk_budget_warn_bytes": 80 * 1024 ** 3,  # 计划 §6：数据集+重建产物估 80–150GB
    "repro_disk_budget": {
        "datasets_and_weights_cap_bytes": 80 * 1024 ** 3,
        "outputs_cap_bytes": 70 * 1024 ** 3,
        "total_new_repro_footprint_cap_bytes": 150 * 1024 ** 3,
    },
    "gpu": "NVIDIA A800-SXM4-40GB (40 GiB)",
    "ram_gib": 47,
    "vr_route": "24GB_route_mesh_background_no_sam3d_no_3dgrut",
}

# 金场景清单（LOCK 钉死；D-08：Fruits 公开仅 1 段 capture，总 5 场景原配比 1+2+2）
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

# 数据来源（proposal 已规定；Q34 只用前三者）
DATASETS = {
    "Fruits": {
        "source": "NVlabs/SimFoundry docs/assets/example_videos/Fruits.mp4 (real capture; ref [44])",
        "url": "https://raw.githubusercontent.com/NVlabs/SimFoundry/main/docs/assets/example_videos/Fruits.mp4",
        "license": "NVlabs/SimFoundry 仓库 Apache-2.0；capture 源为 DROID fruits 片段（研究用途，随 SimFoundry 公开）",
        "local_path": ASSETS_ROOT + "/datasets/fruits/Fruits.mp4",
        "expected_bytes": 1733022,
        "sha256": "a9c099cea15ec73bc203cff0925aa88f166acc2c75e672d9ff89d3bb34169b4d",
        "sampling_plan": "整段 15.07s/1280x720/30fps 视频作为 1 个 capture 状态（fruits_00）；公开仅此 1 段（D-08）",
    },
    "HOPE-Video": {
        "source": "HF dataset Linpeng502502/HOPE-Video (HOPE-Video.zip, refs [33,49])",
        "url": "https://huggingface.co/datasets/Linpeng502502/HOPE-Video/resolve/main/HOPE-Video.zip",
        "license": "HF 数据集卡片未附 LICENSE 文件（zip 内仅数据+extract_hope.sh）；按公开 HF 数据集研究用途使用，许可文本缺失登记为边界（D-06）",
        "local_path": ASSETS_ROOT + "/datasets/hope_video/HOPE-Video.zip",
        "expected_bytes": 2970359429,
        "sha256": "6d5403b3d15bb56afae8e71b3653e09dee3bf0ae2efe1801280b857a6b5196e1",
        "sampling_plan": "zip 内 10 场景中钉死 scene_0000、scene_0001（hope_scene_0000/0001）；逐帧 rgb/depth/json+对象 obj 网格",
    },
    "ARKitScenes": {
        "source": "Apple ARKitScenes docs-assets v1 raw Training (ref [1])",
        "url": "https://docs-assets.developer.apple.com/ml-research/datasets/arkitscenes/v1",
        "license": "Apple ARKitScenes License（非商业研究用途；github.com/apple/ARKitScenes LICENSE）",
        "scene_ids": ["40753679", "40777079"],
        "local_root": ASSETS_ROOT + "/datasets/arkitscenes",
        "assets_per_scene": [
            "lowres_wide.zip", "lowres_depth.zip", "lowres_wide_intrinsics.zip",
            "lowres_wide.traj", "confidence.zip",
            "{vid}_3dod_mesh.ply", "{vid}_3dod_annotation.json",
        ],
        "sha256": {
            "40753679/lowres_wide.zip": "640f476c4c90e7563e9093ea1833b150e59d4f082fd4b3f647629fa5bac6bd95",
            "40753679/lowres_depth.zip": "611110eeb01f7cc4de7c6b85fbb5838e79d63654d1109d5bcc4894e22bed7988",
            "40753679/lowres_wide_intrinsics.zip": "beabc67e1d460819a442770e4dea1892dff0ba82c9761d8a05dcea0b630b4d6a",
            "40753679/lowres_wide.traj": "f7f4df32d99b3559e7cde1d0c621d43261acec13d7e38c2f121e9e4ca894b10d",
            "40753679/confidence.zip": "a907d0e0e083550d56dc36436e319d0f6108966c87e4c1c3ff0e5f6def4c301b",
            "40753679/40753679_3dod_mesh.ply": "6023007ef1396a95ee63e06c084d6b1c84f7ff4e28830a0fb0f9f03948fc4319",
            "40753679/40753679_3dod_annotation.json": "bd99db3bd3b58712db3a292e360112864972d82374e86f0fdef1665dd7af34a4",
            "40777079/lowres_wide.zip": "87b7162c1523df445b5e9cc6536f7cbbb6ef5ee3a999eacb62147a09ac18448e",
            "40777079/lowres_depth.zip": "0a5bdebde3f14bb2b0699ee1822fdb779b559da32a2ba8253c03a92e0e3daad1",
            "40777079/lowres_wide_intrinsics.zip": "122e352bcad7dfb80b0c94d4e27d78a7442a3ac20256b7dfd7ebbb5a182a4e70",
            "40777079/lowres_wide.traj": "e219dbabc8ead2e643f6493f87225d091cc20c180cd923f74bc694d2761ee8c0",
            "40777079/confidence.zip": "56561005c81b52e2c9f349f98c5486c5be9dba04df6f0b4109b79e2612eb64f8",
            "40777079/40777079_3dod_mesh.ply": "2a2bfbb23cc3313cc3bcf332b552f8628739ef274b95faf464c5ac2d76fb44a3",
            "40777079/40777079_3dod_annotation.json": "ae60a82db79bbc5d256c1d9068cf0579b38b0bdce87d936fccd30e831ec7e6f7",
        },
        "sampling_plan": "钉死 2 个 raw Training 场景 40753679、40777079（arkit_40753679/40777079）：lowres_wide/lowres_depth/intrinsics/traj+confidence+3dod mesh/annotation 作参考",
    },
}

# 视觉权重探针清单（24GB 路线：不开 SAM 3D Objects；mesh 背景不开 3DGRUT）
WEIGHTS = {
    "SAM 3": {
        "repo": "facebook/sam3", "gated": "manual", "hf_access_with_token": True,
        "files": {"model.safetensors": 3439938512},
        "license": "SAM 3 License（gated；账号 token 已可访问）",
        "route": "enabled",
    },
    "SAM 3D Objects": {
        "repo": "facebook/sam-3d-objects", "gated": "manual", "hf_access_with_token": True,
        "files": {"checkpoints/pipeline.yaml": 3548},
        "license": "SAM 3D Objects License（gated；token 探针可达）",
        "route": "disabled_24gb_route",
    },
    "MoGe-2": {
        "repo": "microsoft/moge-2-vitl-normal", "gated": False, "hf_access_with_token": True,
        "files": {"model.pt": 1323815904},
        "license": "CC BY-NC-SA 4.0（microsoft/moge-2-vitl-normal；旧 id Ruicheng/moge-2-vitl-normal 已迁走权重）",
        "route": "enabled",
        "compat_note": "上游代码硬编码旧 id Ruicheng/moge-2-vitl-normal（权重已迁至 microsoft/moge-2-vitl-normal）；D-09 登记本地兼容 shim",
    },
    "Depth Anything 3": {
        "repo": "depth-anything/DA3NESTED-GIANT-LARGE-1.1", "gated": False,
        "hf_access_with_token": True,
        "files": {"model.safetensors": 6759558100},
        "license": "CC BY-NC 4.0（upstream setup_da3_env.sh 注：non-commercial）",
        "route": "enabled",
    },
    "LaMa": {
        "repo": "smartywu/big-lama", "gated": False, "hf_access_with_token": True,
        "files": {"big-lama.zip": 381428720},
        "license": "Apache-2.0（LaMa；simple-lama-inpainting 包装）",
        "route": "enabled",
    },
    "3DGRUT": {
        "repo": "nv-tlabs/3dgrut", "gated": False, "hf_access_with_token": None,
        "files_note": "repo submodule（third_party/3dgrut 空目录待初始化）",
        "license": "NVIDIA license",
        "route": "disabled_mesh_background_route",
    },
}

# E1-E5 验收矩阵（对应基准点 1 的 A/B/C/D 与点 8 判据；每项为布尔检查组）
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

# 阶段 1 重建覆盖（钉死 5 场景：Fruits 1 + HOPE-Video 2 + ARKitScenes 2；D-08）+ 两消融位
RECON_DATASETS = ["Fruits", "HOPE-Video", "ARKitScenes"]
ABLATIONS = ["wo_agent", "wo_adaptive_refinement"]

# 三型关节实例（plan §3.0.4：螺纹瓶盖/齿轮/抽屉三型至少各一；基准 1-A：revolute/prismatic+limits+drive）
JOINT_TYPES_REQUIRED = {
    "threaded_cap": {"type": "revolute", "requires": ["limits", "drive"], "instance_label": "cap"},
    "gear": {"type": "revolute", "requires": ["limits", "drive"], "instance_label": "gear"},
    "drawer": {"type": "prismatic", "requires": ["limits", "drive"], "instance_label": "drawer"},
}

# Appendix D 全部 11 指标（Table 2 列名）
APPENDIX_D_METRICS = [
    "PSNR", "SSIM", "LPIPS", "Depth quality", "Object F1", "Position quality",
    "Visible-surface F-score@1cm", "Stability", "Penetration quality",
    "Support recall", "Surface occupancy IoU",
]

# 论文 Table 2 逐项摘录（arXiv:2611.31098v2 Table 2；方法与 11 指标）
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

# 验收基准 v2 §1 点 1 / 点 8 原义判据（逐字引用核心；LOCK citation_coverage 逐条映射）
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

# N 阈值清单（E2 数值轴；评估协议与 rationale 分离防事后软化）
IN_SCOPE_THRESHOLDS = [
    {"id": "N1-visual-metric-selfcheck", "item": "E4",
     "metric": "Appendix D 视觉指标实现正负控（PSNR/SSIM/LPIPS）",
     "paper_value": "Appendix D Eq. S2（PSNR formula）、SSIM（luminance/contrast/structure）、LPIPS（AlexNet features）",
     "source": "arXiv:2611.31098v2 Appendix D.1",
     "threshold": "positive: PSNR identical >= 60 dB (infinite treated as pass); SSIM identical within 1e-6 of 1.0; LPIPS identical <= 1e-6; PSNR on synthetic noise matches Eq.S2 within 1e-6 rel; negative controls strictly worse",
     "threshold_kind": "max", "d01_note": "非 LLM 面；LPIPS AlexNet 特征实现数值自检"},
    {"id": "N2-geometric-metric-selfcheck", "item": "E4",
     "metric": "Appendix D 几何指标实现正负控（Depth quality, Object F1, Position quality, Visible-surface F-score@1cm）+ Eq.S1 聚合与 S4 IoU>=0.5 匹配自检",
     "paper_value": "Eq. S1 聚合 Q=sum qi/(NGT+NFP)（缺失 qi=0，FP 入分母）；Eq. S3–S7；实例匹配 visible silhouette IoU>=0.5",
     "source": "arXiv:2611.31098v2 Appendix D.1",
     "threshold": "positive synthetic exact scenes match closed-form within 1e-6 (or <=1e-9 abs); negative controls strictly lower / zero; F1 unmatched zero case == 0; S1 aggregation case (1 missing object qi=0 + 1 false positive in NFP) matches exact analytic value within 1e-6; S4 matching selfcheck: IoU=0.49 pair unmatched, IoU=0.50 pair matched, F1 matches analytic",
     "threshold_kind": "max", "d01_note": "非 LLM 面"},
    {"id": "N3-physical-metric-selfcheck", "item": "E4",
     "metric": "Appendix D 物理指标实现正负控（Stability 300 steps@240Hz, Penetration quality）",
     "paper_value": "Stability: displacement <1cm & rotation <5deg after 300 steps@240Hz; qpen=exp(-p/0.001m) Eq. S8",
     "source": "arXiv:2611.31098v2 Appendix D.1 + proposal §四-1 PyBullet 口径",
     "threshold": "stable positive control -> q=1; unstable synthetic -> q=0; penetration p=0 -> q=1; p=0.001m -> q=exp(-1) within 1e-6; negative controls strictly lower; measurement engine=PyBullet (300 steps@240Hz)",
     "threshold_kind": "max", "d01_note": "非 LLM 面"},
    {"id": "N4-scene-metric-selfcheck", "item": "E4",
     "metric": "Appendix D 场景级指标实现正负控（Support recall, Surface occupancy IoU）",
     "paper_value": "Support recall = (#以正确父节点匹配且两端都恢复的 object–support 关系)/(#标注关系)；IoU_surface=|VP∩VG|/|VP∪VG| Eq. S9",
     "source": "arXiv:2611.31098v2 Appendix D.1",
     "threshold": "complete synthetic -> 1.0 within 1e-6; disjoint/missing support -> 0; partial analytic case matches within 1e-6; negative controls strictly lower",
     "threshold_kind": "max", "d01_note": "非 LLM 面"},
    {"id": "N5-recon-coverage", "item": "E1",
     "metric": "重建覆盖：钉死 5 个公开真实场景（Fruits 1 + HOPE-Video 2 + ARKitScenes 2；D-08），每场景跑通 calibrated_scene_reconstruction 并交付 .usd/.usdz + 打开证据",
     "paper_value": "Table 2 口径三数据集 Fruits/HOPE-Video/ARKitScenes（论文原切片未公开，按公开数据集抽样）",
     "source": "plan §3.0.3 + 基准 §3 数据来源表 + design 2026-12-18 D-08 裁定",
     "threshold": "scenes_total>=5 and pinned_scene_ids_covered==all(5) and each scene has logs+posed_cameras+outputs+usd_or_usdz_file+open_evidence",
     "threshold_kind": "count", "d01_note": "agentic 编排 LLM 以 deepseek 执行（D-01）；对象为公开数据集真实场景"},
    {"id": "N6-ablation-coverage", "item": "E1",
     "metric": "两消融位读数（w/o agent、w/o adaptive refinement）各 >=1 场景（须来自钉死重建场景）",
     "paper_value": "Table 2 消融列（Ours w/o agent / w/o adaptive refinement）",
     "source": "proposal §四-1 + plan §0.1/§3.0.3",
     "threshold": "wo_agent_scenes>=1 and wo_adaptive_refinement_scenes>=1 and each in pinned_5_scenes and has numeric reading evidence",
     "threshold_kind": "count", "d01_note": "非 LLM 面/固定流水线"},
    {"id": "N7-twin-physics-schema", "item": "E1",
     "metric": "USD/USDZ 物理 schema 断言（碰撞体 convex/SDF + 螺纹瓶盖/齿轮/抽屉三型关节 limits+drive + 柔体布料 + 流体）+ 孪生来源绑定钉死重建场景",
     "paper_value": "基准点 1-A 判据；上游 USD schema/PhysX/Newton 契约",
     "source": "基准 v2 §1 点 1-A + plan §3.0.4",
     "threshold": "twin_source_scene_in_pinned_recon_scenes==true and source_capture_sha256_bound==true and collision>=1(valid convex/SDF) and cap_revolute_limits_drive==true and gear_revolute_limits_drive==true and drawer_prismatic_limits_drive==true and soft_or_cloth>=1 and fluid>=1 and clean_isaac_open_ok",
     "threshold_kind": "count", "d01_note": "非 LLM 面；Isaac 6.2 适配见 D-02"},
    {"id": "N8-twin-physics-replay", "item": "E1",
     "metric": "干净 Isaac 物理回放：状态 finite、重力沉降稳定（有界）、有 drive 的关节（revolute rad/prismatic m）跟踪误差 <=0.05",
     "paper_value": "基准 1-D（干净 Isaac 打开断言+物理回放）；drive 关节由 1-A 的 limits+drive 契约导出；0.05 rad/m 为战役预设工程阈值（非论文数值）",
     "source": "基准 v2 点 1-D + plan §3.0.4（PyBullet 权威稳定性读数归 N11）",
     "threshold": "replay_states_finite==true and gravity_settle_bounded==true and joint_track_err<=0.05 rad (revolute driven joints) / <=0.05 m (prismatic driven joints); only joints declared with drive; passive/coupled joints excluded",
     "threshold_kind": "max", "d01_note": "非 LLM 面；Isaac 6.2 适配见 D-02"},
    {"id": "N9-loop-convergence", "item": "E2",
     "metric": "自动渲染对比-修正闭环收敛：逐轮 mask IoU/PSNR/SSIM 误差曲线达预设阈值（作用于钉死重建场景）",
     "paper_value": "上游 quality_targets 示例 min_mean_iou=0.85, max_mean_local_difference=0.02；本战役预设阈值：final_mask_iou>=0.85 AND final_mean_local_difference<=0.02 AND mask_iou_reduction>=0.05",
     "source": "real2sim/docs/RECONSTRUCTION_REFINEMENT.md（quality_targets 示例）+ plan §3.0.4",
     "threshold": "loop_source_scene_in_pinned_recon_scenes==true and accepted_modification_rounds>=2 and all_three_metrics_logged_per_round(mask_iou,psnr,ssim) and final_mask_iou>=0.85 and final_mean_local_difference<=0.02 and (final_mask_iou - round0_mask_iou)>=0.05 and final_psnr>=round0_psnr and final_ssim>=round0_ssim",
     "threshold_kind": "min", "d01_note": "非 LLM 面；错误读数含 mask IoU/PSNR/SSIM"},
    {"id": "N10-cousins", "item": "E3",
     "metric": "上游 cousins 机制产物：数量、功能保持验证（关节角色/类型/连通性+支撑/布局保持）、非参数变体结构语义差异",
     "paper_value": "上游 docs/SCENE_COUSINS.md 契约（joint roles/types/connectivity 保持；layout/support 保持；再验证运动）",
     "source": "real2sim/docs/SCENE_COUSINS.md + 基准 v2 点 1-C",
     "threshold": "upstream_mechanism_executed==true and cousins_count>=2 and functional_validation_pass==all and joint_roles_types_connectivity_preserved==all and support_layout_preserved==all and structural_semantic_change==all (each cousin: geometry hash differs AND >=1 non-uniform structural/topology/part/material-class change with explicit diff record; uniform scaling or single numeric parameter tweak alone does not count)",
     "threshold_kind": "count", "d01_note": "agent 评审若经 LLM 则 deepseek（D-01）；机制/验证为上游脚本"},
    {"id": "N11-table2-measurement", "item": "E4",
     "metric": "在点 1 孪生上实测 Appendix D 全部 11 指标（Stability/Penetration 用 PyBullet 300 步@240Hz）+ 对照 Table 2 逐项偏差登记",
     "paper_value": "Table 2 (Ours): PSNR 23.8/SSIM 0.85/LPIPS 0.25/Depth 0.063/Object F1 0.69/Position 0.062/F@1cm 0.108/Stability 0.63/Penetration 0.55/Support recall 0.58/Occupancy IoU 0.16",
     "source": "arXiv:2611.31098v2 Table 2 + proposal §四-1 PyBullet 口径（外部锚；不可得项按基准 §3 边界表登记）",
     "threshold": "metrics_measured==11 and stability_penetration_via_pybullet==true and pybullet_steps==300 and pybullet_hz==240 and stability_threshold_disp<0.01m and stability_threshold_rot<5deg and deviation_entries==11 and baseline_sha256_bound",
     "threshold_kind": "count", "d01_note": "非 LLM 面"},
    {"id": "N12-cost-report", "item": "E5",
     "metric": "逐阶段成本照报（工具调用/墙钟/GPU 时/USD）+ 递归性副轴",
     "paper_value": "plan §4 E5 + 递归性副轴 AC-16",
     "source": "plan §4/§5 AC-16",
     "threshold": "stage_cost_entries>=5 with tool_calls/wallclock_s/gpu_seconds/usd fields and recursive_axis_registered==true",
     "threshold_kind": "count", "d01_note": "非 LLM 面"},
]

EVAL_PROTOCOLS = {
    "N1-visual-metric-selfcheck": {"n_synthetic_pairs": 6, "seeds": [0, 1, 2, 3, 4, 5],
                                   "mapping": "one synthetic pair per seed (3 identical/edge + 3 perturbed)",
                                   "aggregation": "analytic closed-form for PSNR; identical/edge values for SSIM/LPIPS; negative controls compare strictly lower"},
    "N2-geometric-metric-selfcheck": {"n_synthetic": 8, "seeds": [0, 1],
                                      "aggregation": "closed-form Eq. S1/S3-S7 positive/negative controls; includes S1 missing-object qi=0 + false-positive NFP case and S4 IoU 0.49 vs 0.50 matching self-check",
                                      "support_recall_formula": "support recall = recovered annotated object-support relations (both endpoints present and supporting parent correctly identified) / total annotated object-support relations"},
    "N3-physical-metric-selfcheck": {"n_synthetic": 4, "steps": 300, "hz": 240, "engine": "PyBullet",
                                     "aggregation": "closed-form stability (disp<1cm, rot<5deg) and penetration Eq.S8 positive/negative"},
    "N4-scene-metric-selfcheck": {"n_synthetic": 6, "seeds": [0, 1, 2],
                                  "aggregation": "closed-form support recall and occupancy IoU Eq.S9 positive/negative"},
    "N5-recon-coverage": {"datasets": ["Fruits", "HOPE-Video", "ARKitScenes"],
                          "pinned_scenes": PINNED_SCENES,
                          "counts_expected": PINNED_SCENE_COUNTS,
                          "note": "D-08：Fruits 公开仅 1 段 capture，按 design 裁定接受 1+2+2=5 场景；不凑数不换源",
                          "scene_pinning": "LOCK 已钉死 scene_id/capture/sha256；运行中不得替换"},
    "N6-ablation-coverage": {"ablations": ["wo_agent", "wo_adaptive_refinement"],
                             "min_scenes_each": 1, "scene_pool": PINNED_SCENE_IDS},
    "N7-twin-physics-schema": {"engine": "Isaac Sim 6.2 headless (clean process)",
                               "required_joint_types": ["threaded_cap", "gear", "drawer"],
                               "requires_limits_drive_for_all_three": True,
                               "twin_provenance": "twin assertions bind source_scene_id ∈ pinned scenes + source capture sha256"},
    "N8-twin-physics-replay": {"engine": "Isaac Sim 6.2 headless (clean process)",
                               "steps_gravity_settle": 300, "physics_hz": 240,
                               "joint_track_max": {"revolute_rad": 0.05, "prismatic_m": 0.05},
                               "applies_to": "driven joints only (declared drive); passive/coupled joints excluded",
                               "note": "Appendix D Stability/Penetration 的权威读数在 PyBullet（N11），Isaac 仅 1-D 打开/回放断言"},
    "N9-loop-convergence": {"metrics": ["mask_iou", "psnr", "ssim"],
                            "final_mask_iou_min": 0.85, "max_mean_local_difference": 0.02,
                            "mask_iou_reduction_min": 0.05,
                            "min_accepted_modification_rounds": 2,
                            "scene_source": "must be one of pinned stage1 real reconstruction scenes",
                            "rationale": "0.85/0.02 取自上游 quality_targets 示例并显式预注册为预设阈值；0.05 降幅与 >=2 轮为战役预设（非论文数值）"},
    "N10-cousins": {"min_count": 2, "mechanism": "upstream cousins flow",
                    "validation": "functional preservation + replay/review",
                    "non_parametric_definition": "geometry hash differs AND >=1 non-uniform structural/topology/part/material-class change with explicit diff record; uniform scaling or single numeric param tweak alone fails"},
    "N11-table2-measurement": {"metrics": APPENDIX_D_METRICS,
                               "stability_penetration_engine": "PyBullet",
                               "stability_steps": 300, "stability_hz": 240,
                               "stability_threshold": "displacement < 1 cm and rotation < 5 deg",
                               "table2_source": "instruments/numeric_compare_table.json",
                               "external_anchor": True},
    "N12-cost-report": {"stages": ["stage0", "stage1", "stage2", "stage3", "reserve"]},
    "rationale": {
        "N1-N4": "Appendix D 公式给出闭式定义；正负控以解析值验证实现，不以仿真器结果替代解析真值",
        "N5": "基准 §1 点 1 要求从实拍出发；D-08 登记 Fruits 公开仅 1 段（SimFoundry 示例视频），按 design 裁定接受 5 场景原配比 1+2+2，不凑数不换源",
        "N7-N8": "点 1-A/D 明列碰撞体、三型关节 limits+drive、柔体/流体与干净 Isaac 断言+物理回放；N8 仅判打开/回放与 driven joint 跟踪，稳定性权威读数归 PyBullet（基准 §3/N11）",
        "N9": "上游 quality_targets 示例给出 min_mean_iou=0.85/loc_diff=0.02，本战役预注册为预设阈值并加 >=0.05 IoU 降幅与 >=2 轮修改；绑定真实重建场景防代理",
        "N10": "SCENE_COUSINS 契约要求保留关节角色/类型/连接性与支持/布局关系并重新验证运动；非参数变体以结构/拓扑/材质类别实质性变化+显式 diff 判定",
        "N11": "点 8 要求用 Appendix D 全指标测量点 1 孪生并对照 Table 2 登记偏差；PyBullet 300 步@240Hz 为基准 §3 与 Appendix D 明确口径",
        "N12": "plan §4 E5 成本照报；递归性副轴 AC-16",
    },
}

PAPER_ROWS_SCOPE = {
    "Table 2": {"status": "external_anchor_not_evaluable",
                "reason": ("论文 Table 2 的评测 captures 切片与基线系统（ACDC/SimFoundry/PolaRiS 与两消融）未随仓库发布；"
                           "本战役按公开三数据集抽样自测并逐项登记偏差，不对论文原表数值做复现判分")},
    "Table 3": {"status": "out_of_scope_R2",
                "reason": "R2（视频物理参数校准）按计划 §1.2 不做清单留给 Q35；点 8 该部分登记 SL-01"},
}

# 评价词表（plan §4；点 1 与点 8 分轴）
POINT1_VERDICTS = [
    "POINT1_ESTABLISHED", "POINT1_PARTIAL", "POINT1_NOT_ESTABLISHED",
    "POINT1_INSTRUMENT_DEFECT", "POINT1_INVALID_CONTAMINATED",
]
POINT8_VERDICTS = [
    "POINT8_ESTABLISHED", "POINT8_PARTIAL", "POINT8_NOT_ESTABLISHED",
    "POINT8_INSTRUMENT_DEFECT", "POINT8_INVALID_CONTAMINATED",
]

D_01 = ("D-01：开发/评审/agentic 建景的 LLM 辅助以 deepseek-v4.1-flash 替代论文 GPT-6 Astra"
        "（沿 S2-R1 用户 2026-12-17/18 授权）；非 LLM 面数值锚不变，数值偏差如实登记。")

# 偏差初始集（append-only；LOCK 冻结后规则不改）
INITIAL_DEVIATIONS = [
    D_01,
    "D-02：执行环境为 Isaac Sim 6.2.0 / Isaac Lab 3（isaaclab 28.0.0）/ Newton 1.6.1 / Warp 1.17.0；"
    "上游文档默认 Isaac Sim 5.1/Lab 2.3，6.2 适配按 S2-R1 锁内适配登记（LD_LIBRARY_PATH 清空+延迟导入）",
    "D-03：本机 RAM 47GB < 基准 §3 建议 64GB；登记为边界（重建大场景降低帧数/并发）",
    "D-04：Table 2 论文原评测 captures 切片与基线系统未公开；以公开三数据集抽样自测并逐项登记偏差，"
    "不对论文原表数值做复现判分（外部锚）",
    "D-05：选 24GB 路线（不启用 SAM 3D Objects 与 3DGRUT；mesh 背景 + Agent-Blender 默认路径；"
    "A800 40GB 可容，符合计划 §3.0.1 二选一）",
    "D-06：许可登记与边界——SAM 3 gated（账号 token 已获访问）；SAM 3D Objects gated（token 可达但 24GB 路线不启用）；"
    "MoGe-2 CC BY-NC-SA 4.0；DA3 CC BY-NC 4.0；LaMa Apache-2.0；ARKitScenes Apple 非商业研究许可；"
    "HOPE-Video HF 数据集未附 LICENSE 文件（登记许可文本缺失边界）；Fruits 源为 NVlabs/SimFoundry Apache-2.0 示例视频",
    "D-07：评测场景为公开数据抽样共 5 景（Fruits 1 + HOPE-Video scene_0000/0001 + ARKitScenes 40753679/40777079），"
    "非论文原评测切片（后者未公开）；场景 ID 与文件 sha256 钉于 LOCK PINNED_SCENES",
    "D-08：Fruits 公开可得仅 SimFoundry 示例视频 Fruits.mp4 一段（15.07s/1280x720）；计划 §3.0.3「各抽 ≥2 场景」不可满；"
    "按 design 2026-12-18 裁决接受 5 场景原配比（1+2+2），不凑数/不换源/不拿合成冒充；"
    "Table 2 对照 Fruits 面 n=1 的统计局限写入判件 limitations；用户若提供其他 Fruits 公开采集源可补测（补测不改判）",
    "D-09：MoGe-2 上游代码硬编码仓库 id Ruicheng/moge-2-vitl-normal，该仓库 README 声明权重已迁移至 "
    "microsoft/moge-2-vitl-normal（旧仓权重移除）；采用新仓权重 + 本地缓存/兼容 shim（不改上游代码逻辑），"
    "权重 sha256 与来源登记于 precheck_q34/weights",
    "D-10：阶段 0 双签前已完成公开数据下载/解压与 Python/venv 准备（仅环境准备，无实验运行、无付费单元；"
    "账 2927 为 0 行；证据根 instruments/prereg 冻结面未受影响）；实验读数在双签后产生",
]

# 路径辅助
def repo_root() -> Path:
    return Path(__file__).resolve().parents[3]
