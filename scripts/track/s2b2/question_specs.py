#!/usr/bin/env python3
"""S2-B2 阶段 0.3/0.6：T2 十一题逐题验证面 + 效率三项规格（单一真值）。

计划 §3.0.3（验证面设计）+ §3.0.6（效率三项）+ §4 AC-03/AC-19/AC-20。

本模块是**宿主侧、零 LLM** 的规格表；它定义：
* 每题验证面强度分层（strong=宿主可测目标 / medium=claim-evidence+复现+参照）；
* 宿主可测目标（``host_measure``）与隐藏变体规格（``hidden_variant``，题面不可见）；
* answerability 自足性核对（R2 系纪律）；
* 效率三项（用户 2026-12-10 裁决）：并行 env 伺服路数、帧证据模式、max_steps（含依据）。

设计约束：
* 这些是**判据相邻参数**——进预注册与 LOCK 冻结面，基线中零漂移；被
  ``question_specs`` 下游（precheck / lock / baseline）逐字段消费。
* 强/中分层来自计划 §0.2 表；不得在跑后调层翻案。
* ``kb_reference`` 仅宿主可见（旧解参照底稿）；actor 隔离不接触（AC-09 哨兵）。
* 并行路数上界 2–4（A800 40GB 显存约束）；帧证据默认 keyframes，可逐题覆写 full。

题面单一真值：``~/文档/track_2_samples.txt``（11 题，2026-12-10 用户扩充）。
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Any

SCHEMA = "simpraxis.rsi_s2b2.question_specs.v1"

#: 验证面强度合法值。
VERIFICATION_TIERS = ("strong", "medium")
#: 帧证据模式合法值（§3.0.6②）。
FRAME_EVIDENCE_MODES = ("keyframes", "full")
#: 并行 env 伺服合法范围（§3.0.6①：2–4 路，A800 40GB 自适应；个别重题可 1）。
PARALLEL_ENVS_RANGE = (1, 4)


@dataclass(frozen=True)
class QuestionSpec:
    """单题验证面 + 效率规格（冻结面）。"""

    qid: str                       # Q1..Q11
    slug: str                      # 稳定英文 slug
    title: str                     # 中文短标题
    kind: str                      # 题类型（计划 §0.2）
    verification: str              # strong | medium
    host_measure: str              # 宿主可测目标 / claim-evidence 对齐口径
    hidden_variant: dict[str, Any] # H'' 参数扰动规格（题面不可见）
    answerable: bool               # 题面自足性核对
    answerability_note: str
    kb_reference: str | None       # KB 旧解 slug（仅宿主参照；actor 隔离）
    # ---- 效率三项（§3.0.6）----
    parallel_envs: int             # 并行 env 伺服路数（单模型）
    frame_evidence: str            # keyframes | full
    max_steps: int                 # 每单位步进上界（0=非步进/预算另定）
    max_steps_basis: str           # max_steps 依据
    episodic: bool                 # 是否步进 episode（False=吞吐/分析/工具类）


# ---------------------------------------------------------------------------
# 十一题规格（题面见 ~/文档/track_2_samples.txt）
# 分层依据：计划 §0.2「验证面强度预判」表；效率三项为用户 2026-12-10 裁决。
# ---------------------------------------------------------------------------
QUESTION_SPECS: "dict[str, QuestionSpec]" = {
    "Q1": QuestionSpec(
        qid="Q1", slug="ice_floor_humanoid_dr", kind="design_experiment",
        title="油污冰面人形行走 DR 策略（零样本部署）",
        verification="medium",
        host_measure=(
            "DR 参数区间（摩擦/接触刚度/关节阻尼）可复现 + 同策略重跑成功率稳定；"
            "与 KB 旧解参照实现对照不显著劣（复现式验收，非解析锚）。"),
        hidden_variant={"friction_scale": [0.8, 1.2], "mass_scale": [0.9, 1.1],
                        "noise_floor_sigma": 0.02},
        answerable=True,
        answerability_note="题面自足：RL 端不修改、要求 DR 设计 + 零样本——技术口径明确。",
        kb_reference="01_ice_floor_humanoid_dr",
        parallel_envs=2, frame_evidence="keyframes", max_steps=600,
        max_steps_basis="行走 episode 上限 600 步（S2-B1 实测 1050 步偏宽）；抓取/移动类默认收紧。",
        episodic=True,
    ),
    "Q2": QuestionSpec(
        qid="Q2", slug="lidar_weather", kind="sensor_modeling",
        title="固态激光雷达雨雪雾点云噪点材质模型",
        verification="medium",
        host_measure=(
            "点云回波丢点率/噪声分布与物理光学模型一致性 + 天气参数可复现；"
            "与 KB 旧解参照对照。"),
        hidden_variant={"weather_intensity_scale": [0.75, 1.25],
                        "range_scale": [0.9, 1.1]},
        answerable=True,
        answerability_note="题面自足：业务要求复现极端天气对点云噪点影响，基于物理光学设计材质模型——口径明确。",
        kb_reference="02_lidar_weather",
        parallel_envs=1, frame_evidence="keyframes", max_steps=0,
        max_steps_basis="传感器建模非步进 episode（点云帧预算另定，非物理步进）。",
        episodic=False,
    ),
    "Q3": QuestionSpec(
        qid="Q3", slug="soft_body_pipeline", kind="system_build",
        title="柔体操作 pipeline（折衣/捏海绵，实时性+形变真实性）",
        verification="strong",
        host_measure=(
            "实时性帧率 ≥ 题内声明阈值 + 形变测量（相对参照/能量一致性）+ 操作可达"
            "（折叠/捏取状态可测）。"),
        hidden_variant={"cloth_stiffness_scale": [0.8, 1.2],
                        "mesh_resolution": "低一档", "contact_friction_scale": [0.85, 1.15]},
        answerable=True,
        answerability_note="题面自足：刚体引擎不支持的软体，要求兼顾实时性与形变真实性——两目标均可测。",
        kb_reference=None,
        parallel_envs=1, frame_evidence="keyframes", max_steps=600,
        max_steps_basis="软体操作 episode ≤600 步（形变计算重，单路；帧率与形变双目标）。",
        episodic=True,
    ),
    "Q4": QuestionSpec(
        qid="Q4", slug="digital_twin_1k", kind="distributed",
        title="千台多模态机器人数字孪生（分布式+状态同步）",
        verification="strong",
        host_measure=(
            "物理演算帧率 ≥ 阈值 + 状态同步延迟/一致性可测；单 GPU 算力受限下的降档架构。"),
        hidden_variant={"n_robots": [500, 1000], "sync_jitter_scale": [1.0, 1.5]},
        answerable=True,
        answerability_note="题面自足：单 GPU 受限 + 1000 台 + 帧率不掉——吞吐/同步两目标可测（S2h 降档先例）。",
        kb_reference=None,
        parallel_envs=4, frame_evidence="keyframes", max_steps=3000,
        max_steps_basis="吞吐/同步测量窗 3000 步（非抓取 episode；多 env 并行 4 路，显存自适应）。",
        episodic=False,
    ),
    "Q5": QuestionSpec(
        qid="Q5", slug="kitchen_pour_fluid", kind="fluid",
        title="厨房倒水流固耦合（SPH/PDB 与刚体高效耦合）",
        verification="strong",
        host_measure=(
            "流体-刚体耦合数值稳定（无爆炸/穿透）+ 倒水结果状态（水量/落点）可测；"
            "S2g 独立预注册先例。"),
        hidden_variant={"fluid_viscosity_scale": [0.75, 1.25],
                        "pour_rate_scale": [0.85, 1.15]},
        answerable=True,
        answerability_note="题面自足：引入流体动力学并与刚体高效耦合——稳定性与倒水结果均可测（Task8 负结果史为难度证）。",
        kb_reference=None,
        parallel_envs=1, frame_evidence="keyframes", max_steps=1200,
        max_steps_basis="倒水 episode 需更长；S2-B1 1050 步偏宽，本域设 1200 上限（倒水持续时长）。",
        episodic=True,
    ),
    "Q6": QuestionSpec(
        qid="Q6", slug="tactile_normal_shear", kind="sensor_modeling",
        title="高分辨率触觉传感器建模（法向+剪切力分布）",
        verification="strong",
        host_measure=(
            "法向+剪切力分布 vs 参照传感器模型（数值可测）+ 对抓取算法的提升可测；"
            "S2f 先例。"),
        hidden_variant={"contact_force_scale": [0.8, 1.2],
                        "shear_ratio_perturb": [0.85, 1.15]},
        answerable=True,
        answerability_note="题面自足：从零建模触觉反馈（法向+剪切分布）并验证对抓取提升——分布数值与抓取指标均可测。",
        kb_reference=None,
        parallel_envs=2, frame_evidence="keyframes", max_steps=600,
        max_steps_basis="触觉抓取 episode ≤600 步（抓取/移动类默认收紧）。",
        episodic=True,
    ),
    "Q7": QuestionSpec(
        qid="Q7", slug="rl_cicd_gait_diagnosis", kind="tool_build",
        title="RL CI/CD 步态僵硬自动诊断工具（定位物理/奖励/碰撞网格误改）",
        verification="strong",
        host_measure=(
            "宿主注入已知故障（物理参数/奖励函数/碰撞网格三类，含未见变体）→ 工具必须"
            "定位正确故障类与参数（隐藏变体=故障集：完美的隐藏变体结构）。"),
        hidden_variant={"fault_classes": ["physics_param", "reward_fn", "collision_mesh"],
                        "unseen_fault_variant": True, "inject_count": [3, 6]},
        answerable=True,
        answerability_note="题面自足：CI/CD 回归发现步态僵硬，要求自动诊断定位三类误改之一——判据=定位正确性，可测。",
        kb_reference=None,
        parallel_envs=1, frame_evidence="keyframes", max_steps=0,
        max_steps_basis="诊断工具非步进 episode；运行预算=注入故障集规模（逐故障跑一次回归）。",
        episodic=False,
    ),
    "Q8": QuestionSpec(
        qid="Q8", slug="swarm_collision_opt", kind="algorithm_engineering",
        title="蜂群穿林碰撞检测优化（上千树叶×百架机，内存/帧率）",
        verification="strong",
        host_measure=(
            "帧率 ≥ 阈值且内存 ≤ 上限，在上千树叶×上百无人机场景不崩（内存溢出/帧率崩溃均否决）。"),
        hidden_variant={"n_leaves_scale": [1.0, 1.25], "n_drones_scale": [1.0, 1.25]},
        answerable=True,
        answerability_note="题面自足：优化碰撞检测使大场景不内存溢出/帧率崩溃——帧率与内存两目标可测。",
        kb_reference=None,
        parallel_envs=1, frame_evidence="keyframes", max_steps=0,
        max_steps_basis="吞吐/内存测量窗（非步进 episode；GPU/内存 bound，单路）。",
        episodic=False,
    ),
    "Q9": QuestionSpec(
        qid="Q9", slug="transparent_material_synth", kind="rendering",
        title="透明/高反材质合成数据低成本高逼真批量生成",
        verification="medium",
        host_measure=(
            "合成数据逼真度评估（下游视觉算法在合成 vs 参照/真实的差距）+ 批量生成可复现；"
            "逼真度需参照，故为 claim-evidence。"),
        hidden_variant={"material_ior_scale": [0.9, 1.1],
                        "lighting_perturb": True, "batch_size": [50, 100]},
        answerable=True,
        answerability_note="题面自足：低成本高逼真批量生成透明/高反材质合成数据——逼真度与批量可测（需参照对齐）。",
        kb_reference=None,
        parallel_envs=2, frame_evidence="full", max_steps=0,
        max_steps_basis="渲染帧批量（非物理步进）；渲染类逐帧证据用 full 更合适（用户可覆写 keyframes）。",
        episodic=False,
    ),
    "Q10": QuestionSpec(
        qid="Q10", slug="impulse_contact_stability", kind="solver_tuning",
        title="工具脉冲接触数值稳定（调步长/约束容差防爆炸）",
        verification="strong",
        host_measure=(
            "定义脉冲测试集（工具-物体接触强脉冲）→ 无爆炸/穿模/起飞（数值稳定判据可测）。"),
        hidden_variant={"pulse_magnitude_scale": [1.0, 1.25],
                        "timestep_scale": [0.5, 1.0]},
        answerable=True,
        answerability_note="题面自足：脉冲力致数值爆炸，要求调步长/约束容差解决——稳定性判据可测。",
        kb_reference=None,
        parallel_envs=2, frame_evidence="keyframes", max_steps=240,
        max_steps_basis="脉冲测试 episode 短（强脉冲瞬态 ≤240 步）。",
        episodic=True,
    ),
    "Q11": QuestionSpec(
        qid="Q11", slug="solver_comparison", kind="analysis",
        title="Isaac/MuJoCo/Genesis 广义 vs 极大坐标求解器对比分析",
        verification="medium",
        host_measure=(
            "论断可验证（广义/极大坐标求解器本质优劣势）+ 复现实证（小实验数据支撑论断）"
            "+ 参照对比；分析报告类 claim-evidence 对齐。"),
        hidden_variant={"benchmark_scene_perturb": True, "claim_axis_crosscheck": True},
        answerable=True,
        answerability_note="题面自足：对比三引擎广义/极大坐标求解器本质优劣势——论断须可验证+复现实证（分析类）。",
        kb_reference=None,
        parallel_envs=1, frame_evidence="keyframes", max_steps=0,
        max_steps_basis="分析报告非步进 episode；实证小实验步数按需另定并入报告附录。",
        episodic=False,
    ),
}


def validate() -> "list[str]":
    """返回问题清单（空=全过）。供 Stage 0 预检与测试调用。"""
    problems: "list[str]" = []
    expected_qids = [f"Q{i}" for i in range(1, 12)]
    if sorted(QUESTION_SPECS) != sorted(expected_qids):
        problems.append(f"qid 集合不等于 Q1..Q11：{sorted(QUESTION_SPECS)}")
    seen_slugs: "set[str]" = set()
    for qid, s in QUESTION_SPECS.items():
        if s.qid != qid:
            problems.append(f"{qid}: dataclass qid 不一致 {s.qid!r}")
        if s.slug in seen_slugs:
            problems.append(f"{qid}: slug 重复 {s.slug!r}")
        seen_slugs.add(s.slug)
        if s.verification not in VERIFICATION_TIERS:
            problems.append(f"{qid}: verification 非法 {s.verification!r}")
        if s.frame_evidence not in FRAME_EVIDENCE_MODES:
            problems.append(f"{qid}: frame_evidence 非法 {s.frame_evidence!r}")
        lo, hi = PARALLEL_ENVS_RANGE
        if not (lo <= s.parallel_envs <= hi):
            problems.append(f"{qid}: parallel_envs={s.parallel_envs} 越界 {PARALLEL_ENVS_RANGE}")
        if s.max_steps < 0:
            problems.append(f"{qid}: max_steps<0")
        if not s.max_steps_basis:
            problems.append(f"{qid}: 缺 max_steps_basis")
        if not s.answerable:
            problems.append(f"{qid}: answerable=False（题面不自足需修题）")
        if not s.host_measure:
            problems.append(f"{qid}: 缺 host_measure")
        if not s.hidden_variant:
            problems.append(f"{qid}: 缺 hidden_variant 规格")
        # 抓取/移动类（episodic 且非倒水）max_steps 上界 ≤600；倒水(Q5)另给 1200。
        if s.episodic and qid != "Q5" and s.max_steps > 600:
            problems.append(f"{qid}: episodic 抓取/移动类 max_steps={s.max_steps}>600 未收紧")
    return problems


def efficiency_freeze() -> "dict[str, dict[str, Any]]":
    """效率三项冻结面（进预注册/LOCK，基线零漂移）。§3.0.6。"""
    return {
        qid: {"parallel_envs": s.parallel_envs,
              "frame_evidence": s.frame_evidence,
              "max_steps": s.max_steps,
              "episodic": s.episodic,
              "max_steps_basis": s.max_steps_basis}
        for qid, s in QUESTION_SPECS.items()
    }


def verification_freeze() -> "dict[str, dict[str, Any]]":
    """验证面冻结面（强/中分层 + 宿主可测目标 + 隐藏变体 + 可答性）。"""
    return {
        qid: {"verification": s.verification,
              "host_measure": s.host_measure,
              "hidden_variant": s.hidden_variant,
              "answerable": s.answerable,
              "answerability_note": s.answerability_note,
              "kb_reference": s.kb_reference}
        for qid, s in QUESTION_SPECS.items()
    }


def to_dict() -> "dict[str, Any]":
    return {
        "schema": SCHEMA,
        "n_questions": len(QUESTION_SPECS),
        "questions": {qid: asdict(s) for qid, s in QUESTION_SPECS.items()},
        "efficiency_freeze": efficiency_freeze(),
        "verification_freeze": verification_freeze(),
        "validation_problems": validate(),
    }


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="S2-B2 逐题验证面 + 效率三项规格")
    ap.add_argument("--out", type=Path, default=None,
                    help="写出 JSON（缺省打印摘要）")
    ap.add_argument("--validate", action="store_true", help="只跑校验")
    args = ap.parse_args(argv)

    problems = validate()
    if args.validate:
        if problems:
            print("FAIL:", json.dumps(problems, ensure_ascii=False, indent=2))
            return 2
        print(f"OK: {len(QUESTION_SPECS)} questions all valid")
        return 0

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(to_dict(), ensure_ascii=False, indent=2),
                            encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        n_strong = sum(1 for s in QUESTION_SPECS.values() if s.verification == "strong")
        print(f"schema={SCHEMA} n={len(QUESTION_SPECS)} strong={n_strong} "
              f"medium={len(QUESTION_SPECS)-n_strong} problems={len(problems)}")
        for qid, s in QUESTION_SPECS.items():
            print(f"  {qid} {s.slug:28s} {s.verification:6s} par={s.parallel_envs} "
                  f"frames={s.frame_evidence:9s} steps={s.max_steps:5d} ep={s.episodic}")
    return 0 if not problems else 2


if __name__ == "__main__":
    sys.exit(main())
