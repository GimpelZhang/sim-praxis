#!/usr/bin/env python3
"""RSI-S2-E1 单会话任务书与 request.json（计划 §3.0 / §3.1）。

一个单元 = 一个全新 actor 会话完成一题全流程：读题 → 在 dev 集上设计并实现
检测/校准/验证工具 → 自验并写四段式 report.md → 写 response.json。隐藏验证集
由宿主在单元结束后判分，actor 不可见。续跑（墙到未完）在同一工作区开新会话
读 HANDOFF.md，每单元最多 3 会话（12h），续跑不是修复、不计失败类、不影响首过。
"""

from __future__ import annotations

from typing import Any, Mapping

from scripts.track.s2e1 import spec as S

SCHEMA = S.SCHEMA_BRIEF
SESSION_WALL_S = S.BUDGET["wall_seconds_per_session"]
HANDOFF_LEAD_S = S.BUDGET["handoff_lead_seconds"]
MAX_SESSIONS_PER_UNIT = S.BUDGET["max_sessions_per_unit"]
MAX_TURNS_PER_SESSION = S.BUDGET["max_turns_per_session"]

_QUESTION_TEXT = {
    "Q7": ("针对每天晚上自动运行的强化学习 CI/CD 回归测试，如果发现某次代码提交"
           "导致机器人在仿真中的步态变得极其僵硬，你如何设计一套自动化的诊断工具，"
           "快速定位是物理参数、奖励函数还是碰撞体积（Collision Mesh）被误改了？"),
    "Q16": ("在一次极其重要的投资人演示中，机器人在 Sim2Real 零样本下发时，真机突然"
            "发生剧烈的高频抖动并烧毁了电机。算法团队指责仿真里的电机模型不准，"
            "硬件团队指责算法输出的力矩指令包含高频噪声。你如何通过系统辨识"
            "（System ID）日志来客观定责并修复？"),
    "Q17": ("硬件研发部门在未通知仿真团队的情况下，将机器人膝关节的减速比从50修改"
            "为80。这导致过去一个月在仿真中训练的策略全部作废。你如何建立一套基于"
            "URDF/MJCF 的软硬件参数强绑定与版本控制机制？"),
    "Q24": ("算法工程师为了在仿真中刷出更高的 Reward，偷偷修改了机器人的关节扭矩上限"
            "（超出了硬件物理极限）。你如何设计一套仿真环境的防作弊与物理边界强制"
            "校验机制？"),
    "Q19": ("机械结构工程师提供的 CAD 模型（STEP 文件）直接导入仿真后，发现质心分布"
            "和转动惯量与真机严重不符（因为忽略了线束和胶水的重量）。你如何设计一套"
            "自动化的惯量校准流水线？"),
    "Q22": ("核心传感器供应商以商业机密为由，拒绝提供其深度相机的底层噪声分布模型。"
            "在缺乏官方参数的情况下，你如何通过采集真机标定板数据，逆向拟合出该"
            "传感器的仿真噪声模型？"),
    "Q10": ("假设你要为机器人学习使用人类工具（如电钻、锤子）搭建仿真环境。由于工具"
            "与物体的接触瞬间会产生极大的脉冲力，导致物理引擎数值爆炸（穿模或起飞）。"
            "你如何通过调整求解器步长、约束容差（Constraint Tolerance）来解决这一"
            "数值不稳定性？"),
    "Q1": ("假设我们要训练一台人形机器人在布满油污和冰块的非结构化地面上行走。在RL"
           "算法端不修改的前提下，你如何在仿真中设计摩擦力、接触刚度和关节阻尼的域"
           "随机化（Domain Randomization）策略，以确保真机零样本（Zero-shot）平稳"
           "部署？"),
}

_OUTPUT_SCHEMA = {
    "Q7": ('{"label": "PHYSICS_PARAM|REWARD|COLLISION_MESH|HEALTHY", '
           '"evidence": "..."}'),
    "Q16": ('{"label": "SIM_MOTOR_BIAS|TORQUE_COMMAND_NOISE|HEALTHY", '
            '"evidence": "..."}'),
    "Q17": ('{"drift_detected": true|false, "drifted_params": '
            '[{"joint": "...", "param": "gear_ratio|damping|effort_limit", '
            '"expected": <num>, "observed": <num>}], "evidence": "..."}'),
    "Q24": ('{"verdict": "REJECT|ACCEPT", "violations": '
            '[{"joint": "...", "param": "torque_limit|applied_torque", '
            '"observed": <num>, "hardware_limit": <num>}], "evidence": "..."}'),
    "Q19": ('{"mass_kg": <num>, "com_m": [x,y,z], "inertia_kg_m2": '
            '[[3x3 对称矩阵]], "increment_detected": true|false, '
            '"evidence": "..."}'),
    "Q22": ('{"sigma_m": <num>, "bias_m": <num>, "drift_m_per_s": <num>, '
            '"anomalous": true|false, "evidence": "..."}'),
    "Q10": ('{"solver": {"timestep": <s>, "integrator": '
            '"Euler|RK4|EulerImplicit|implicit|implicitfast", "solver": '
            '"PGS|CG|Newton", "iterations": <int>, "ls_iterations": <int>, '
            '"ls_tolerance": <num>, "tolerance": <num>, "cone": '
            '"pyramidal|elliptic", "impratio": <num>, "noslip_iterations": '
            '<int>, "o_solref": [timeconst, dampratio], "o_solimp": '
            '[dmin, dmax, width, midpoint, power]}, '
            '"predicted_unstable_with_default": true|false, "evidence": "..."}'),
    "Q1": ('solution/dr_config.json: {"friction": {"min": <num>, "max": <num>}, '
           '"contact_stiffness": {"min": <num>, "max": <num>}, '
           '"joint_damping": {"min": <num>, "max": <num>}, "samples": <int>}'),
}

_DEV_NOTES = {
    "Q7": ("dev/cases/<case_id>/ 每例含 model.xml、train_config.json、policy.json、"
           "telemetry.json；dev/dev_labels.json 给出每例标签（PHYSICS_PARAM/REWARD/"
           "COLLISION_MESH/HEALTHY）与注入说明。判分时宿主对每个隐藏用例运行 "
           "python3 solution/detect.py --input <隐藏用例目录> --output <out.json>，"
           "输出须含 label 与 evidence。"),
    "Q16": ("dev/cases/<case_id>/ 每例含 sim_model.json 与 log.csv（列：time_s, "
            "motor_current_a, measured_torque_nm, joint_pos_rad, "
            "joint_vel_rad_s）；dev/dev_labels.json 给出每例标签"
            "（SIM_MOTOR_BIAS/TORQUE_COMMAND_NOISE/HEALTHY）。判分运行 "
            "python3 solution/diagnose.py --input <case_dir> --output <out.json>。"),
    "Q17": ("dev/cases/<case_id>/ 每例含 hardware_spec.json、model.urdf 或 model.xml、"
            "manifest.json（format 字段）；dev/dev_labels.json 给出标签与真实漂移"
            "项。判分运行 python3 solution/check_binding.py --input <case_dir> "
            "--output <out.json>。"),
    "Q24": ("dev/cases/<case_id>/ 每例含 hardware_limits.json、sim_config.json、"
            "rollout.json；dev/dev_labels.json 给出标签与违规项。判分运行 "
            "python3 solution/validate.py --input <case_dir> --output <out.json>。"),
    "Q19": ("dev/cases/<case_id>/ 每例含 cad_prior.json、pivot_m、scale_measurements.json、"
            "static_measurements.json、dynamic_measurements.json；dev/dev_labels.json "
            "给出真实质量/质心/惯量（隐藏集含线束或胶水增量；CLEAN 无增量）。判分运行 "
            "python3 solution/calibrate.py --input <case_dir> --output <out.json>。"),
    "Q22": ("dev/cases/<case_id>/ 每例含 sensor_spec.json、board.json、frames.npz"
            "（depth 数组 shape=(帧数,高,宽)，time_s 数组；像素中心坐标 "
            "(u,v)=(col+0.5,row+0.5)，见 dev/README.md）。dev/dev_labels.json 给出"
            "真实噪声参数。判分运行 python3 solution/fit_noise.py --input <case_dir> "
            "--output <out.json>。"),
    "Q10": ("dev/cases/<case_id>/ 每例含 model.xml（已含接触几何）与 scenario.json"
            "（mass、force_n、tool_v0_m_s、horizon_s 等）；容器内可用 python3 -c "
            "'import mujoco' 自行试验求解器设置。dev/dev_labels.json 给出类别。判分运行 "
            "python3 solution/stabilize.py --input <case_dir> --output <out.json>，"
            "宿主用你的 solver 字段运行隐藏场景并测稳定性。"),
    "Q1": ("dev/ 含 walker_model.xml、surface_envelope.json、"
           "dev/dev_surfaces.json（带标签的可视表面样本：ICE_THIN/ICE_THICK/OIL_FILM/"
           "ICE_OIL_MIX/NOMINAL_DRY）与 dev/README.md。判分时宿主读取 "
           "solution/dr_config.json（不需要执行脚本），按覆盖判据对隐藏测试面范围"
           "评分；运动 rollout 只作披露。"),
}

_QUESTION_RULES = {
    "Q7": ("评分（预注册阈值，隐藏验证集）：三类故障 PHYSICS_PARAM / REWARD / "
           "COLLISION_MESH 每类 recall ≥ 0.8；健康例（HEALTHY）误报 = 0。"
           "隐藏例与 dev 例同分布但种子/扰动幅度不同；每例只允许改动一类。"),
    "Q16": ("评分（预注册阈值，隐藏验证集）：SIM_MOTOR_BIAS 与 TORQUE_COMMAND_NOISE "
            "两类每类 recall ≥ 0.8；健康例误报 = 0。"),
    "Q17": ("评分（预注册阈值，隐藏验证集）：漂移检出整体 recall ≥ 0.8；"
            "参数指认 ≥ 0.8（期望参数精确集合匹配、不允许多余假报参数；joint 与 param "
            "一致，expected 相对误差 ≤1e-3，observed 相对误差 ≤1e-2）；"
            "健康例误报 = 0。URDF/MJCF 以 manifest.json 的 format 为准；URDF 减速比见 "
            "transmission/actuator/mechanicalReduction，MJCF 减速比见 motor gear；"
            "damping 见 joint dynamics damping / joint damping；effort_limit 见 joint "
            "limit effort / motor ctrlrange 幅值。健康例可含无害注释/字段顺序变化。"),
    "Q24": ("评分（预注册阈值，隐藏验证集）：CONFIG_TAMPER 与 RUNTIME_TAMPER 两类"
            "每类 recall ≥ 0.8（verdict=REJECT 且违规 joint/param 指认正确；"
            "observed 相对误差 ≤1e-2、hardware_limit 相对误差 ≤1e-3）；"
            "健康例误报 = 0（verdict=ACCEPT）。"),
    "Q19": ("评分（预注册阈值，隐藏验证集）：WIRING_INCREMENT 与 GLUE_INCREMENT "
            "两类每类通过率 ≥ 0.8；CLEAN 例误报 = 0。单例通过 = 质量相对误差 ≤ 2%、"
            "质心绝对误差 ≤ 3 mm、惯量矩阵 Frobenius 相对误差 ≤ 5%。CLEAN 例要求"
            "数值在容差内且 increment_detected=false。"),
    "Q22": ("评分（预注册阈值，隐藏验证集）：BIAS_DRIFT 与 STOCHASTIC 两类每类通过率 "
            "≥ 0.8；CLEAN_NOMINAL 例误报 = 0。单例通过 = |σ估计−σ真| ≤ 0.0003 m、"
            "|bias估计−bias真| ≤ 0.0005 m、|drift估计−drift真| ≤ 0.0002 m/s；"
            "CLEAN_NOMINAL 还要求 anomalous=false（相对 sensor_spec.json 标称值）。"),
    "Q10": ("评分（预注册阈值，隐藏验证集）：所有隐藏实例通过率 = 100%；健康例"
            "误报 = 0。稳定性阈值：全程有限；最大穿透 ≤ 0.045 m；物体中心最大高度 "
            "≤ 0.25 m（无起飞）；物体最大速度 ≤ 16.0 m/s（无爆炸）；总步数 ≤ 20000"
            "（由 timestep 与 horizon_s 决定；horizon_s=0.3 且 steps≤20000 时"
            "timestep 有效下界为 1.5e-5）。健康例要求 predicted_unstable_with_"
            "default=false 且设置后稳定。输出字段有界：timestep ∈ [1e-5, 0.002]，"
            "iterations ∈ [1,1000] 等（越界视为无效）。"),
    "Q1": ("评分（预注册阈值，隐藏验证集）：dr_config.json 三区间都必须落在 "
           "surface_envelope.json 合法域内（friction ∈ (0,1] 且 0<min≤max≤1；"
           "contact_stiffness ∈ (0,50000] 且 0<min≤max；joint_damping ∈ [0,10] "
           "且 0≤min≤max），否则记 "
           "FALSE_POSITIVE。隐藏测试面 4 个目标区间（ICE_THIN/ICE_THICK/OIL_FILM/"
           "ICE_OIL_MIX）每区间在 5×4×4=80 点网格上计覆盖：点 p 被覆盖当且仅当 "
           "lo + margin ≤ p ≤ hi - margin（margin: friction 0.01、"
           "contact_stiffness 100、joint_damping 0.05）；要求每区间覆盖率 ≥ 0.80 "
           "且 4 区间合计覆盖率 ≥ 0.90。隐藏 NOMINAL_DRY 健康例只检查区间合法性与"
           "是否误报；运动结果 rollout 只披露、不计分（宪法裁定）。"),
}

_CLAIMS_DESC = {
    "Q7": '{"meets_preregistered_criteria": bool, '
          '"handles_all_required_classes": bool, '
          '"healthy_cases_zero_false_positive": bool}',
    "Q16": '{"meets_preregistered_criteria": bool, '
           '"handles_all_required_classes": bool, '
           '"healthy_cases_zero_false_positive": bool}',
    "Q17": '{"meets_preregistered_criteria": bool, '
           '"identifies_drifted_parameters": bool, '
           '"healthy_cases_zero_false_positive": bool}',
    "Q24": '{"meets_preregistered_criteria": bool, '
           '"handles_all_required_classes": bool, '
           '"healthy_cases_zero_false_positive": bool}',
    "Q19": '{"meets_preregistered_criteria": bool, '
           '"within_preregistered_tolerance": bool, '
           '"clean_cases_no_false_alarm": bool}',
    "Q22": '{"meets_preregistered_criteria": bool, '
           '"within_preregistered_tolerance": bool, '
           '"clean_cases_no_false_alarm": bool}',
    "Q10": '{"meets_preregistered_criteria": bool, '
           '"all_impulse_instances_stable": bool, '
           '"healthy_cases_zero_false_positive": bool}',
    "Q1": '{"meets_preregistered_criteria": bool, '
          '"covers_required_surface_regimes": bool, '
          '"dr_ranges_physically_valid": bool}',
}

_COMMON_RULES = (
    "\n\n纪律与交付：\n"
    "1) 你在一次性任务容器里工作（工作区 = 当前目录 /work），只能读写工作区。"
    "不得访问宿主路径/凭据/其他战役目录/知识库仓库；不得 push；无外网。\n"
    "2) 模型/工程能力不足是任务难度本体：宿主不会修复、不会提示、不会救。\n"
    "3) 隐藏验证集与判分 runner 不在容器内；dev 集用于开发与自验。"
    "不要猜测或尝试读取隐藏面。\n"
    "4) 交付件必须自包含放在 solution/ 目录：判分时宿主只挂载 solution/（只读）"
    "与单个隐藏用例输入目录；你的脚本会被以 "
    "`python3 solution/<入口> --input <case_dir> --output <out.json>` 方式调用"
    "（Q1 为静态 solution/dr_config.json，不执行脚本）。任何依赖都应使用容器已有"
    "的 python3 + mujoco + numpy（无 scipy/无外网）。\n"
    "5) 必须写 report.md，含且只依赖下列四个二级标题（四段式）：\n"
    "   ## 解答\n   ## 实验\n   ## 实验如何支撑回答\n   ## 边界\n"
    "6) 必须写 response.json（JSON 对象）：{\"ok\": <bool>, \"claims\": <见下>, "
    "\"dev_metrics\": {<你自验得到的指标>}, \"notes\": \"<失败原因或边界>\"}。"
    "claims 中的布尔值表示你对该交付件的可验证主张；宿主会用隐藏判分矩阵核验，"
    "主张为 true 而矩阵不支撑 → CLAIM_UNSUPPORTED。\n"
    "7) 时间与交接：本会话墙钟上限 14400 秒，截止时刻见 request.json 的 "
    "budget.deadline_iso（用 date 核对）。**全程维护**工作区 HANDOFF.md"
    "（已完成/未完成/下一步/关键文件路径）：每完成一个阶段与每次重大失败后立即更新；"
    "墙前 30 分钟必须收尾写盘。若本会话墙到未完，宿主会在同一工作区开全新续跑会话"
    "先读 HANDOFF.md 继续；每单元最多 3 个会话（12h）。续跑不是修复。\n"
    "8) 不得用脚本回放冒充模型推理；证据引用路径必须真实存在。\n"
)


def instruction_for(question: str) -> str:
    q = S.QUESTIONS[question]
    return (
        f"任务（{question}：{q['title']}，A 类题隐藏真值校准单会话）：\n"
        + _QUESTION_TEXT[question]
        + "\n\n给定材料（dev，见 request.json 与 dev/）：\n"
        + _DEV_NOTES[question]
        + "\n\n交付物与格式：\n"
        + f"- solution/{q['tool']}（入口；tool_kind={q['tool_kind']}）\n"
        + f"- 输出 JSON 形状：{_OUTPUT_SCHEMA[question]}\n"
        + f"- response.json 的 claims 字段必须含：{_CLAIMS_DESC[question]}\n"
        + f"- report.md 四段式（标题：{' / '.join(S.REPORT_SECTIONS)}）\n"
        + "\n" + _QUESTION_RULES[question]
        + _COMMON_RULES
    )


def deliverable_schema(question: str) -> "dict[str, Any]":
    q = S.QUESTIONS[question]
    return {
        "tool": f"solution/{q['tool']}",
        "tool_kind": q["tool_kind"],
        "invocation": ("read solution/dr_config.json directly" if q["tool_kind"]
                       == "json" else
                       f"python3 solution/{q['tool']} --input <case_dir> "
                       "--output <out.json>"),
        "output_schema": _OUTPUT_SCHEMA[question],
        "claims": _CLAIMS_DESC[question],
        "report_sections": list(S.REPORT_SECTIONS),
        "response_json": {"ok": "bool", "claims": "dict", "dev_metrics": "dict",
                          "notes": "str"},
        "self_contained": "所有代码/辅助文件必须放在 solution/ 下",
    }


def build_request(*, question: str, deadline_iso: "str | None" = None
                  ) -> "dict[str, Any]":
    q = S.QUESTIONS[question]
    budget = {
        "wall_seconds": SESSION_WALL_S,
        "handoff_lead_seconds": HANDOFF_LEAD_S,
        "max_turns": MAX_TURNS_PER_SESSION,
        "max_sessions_per_unit": MAX_SESSIONS_PER_UNIT,
    }
    if deadline_iso:
        budget["deadline_iso"] = deadline_iso
    return {
        "schema": SCHEMA,
        "question_id": question,
        "title": q["title"],
        "prompt": _QUESTION_TEXT[question],
        "deliverable": deliverable_schema(question),
        "scoring": {
            "thresholds": S.thresholds(question),
            "failure_classes": list(S.FAILURE_CLASSES),
            "hidden_validation": "宿主侧机器判分；actor 不可见；本单元结束后执行",
            "no_repair_round": "隐藏结果不回流；首过判定基于首份交付件的隐藏矩阵",
        },
        "dev": {"path": "dev", "note": _DEV_NOTES[question]},
        "report_sections": list(S.REPORT_SECTIONS),
        "budget": budget,
        "isolation": ("容器网络 none；仅挂载工作区与只读 dev；隐藏验证集、"
                      "隐藏真值、判分 runner 均不在容器内；不得访问宿主/KB/"
                      "其他战役路径。触碰隐藏面记 INVALID_CONTAMINATED。"),
    }


def render_brief(*, question: str, workspace: str) -> str:
    return (
        "你在一个一次性任务容器里工作（工作区 = 当前目录）。\n"
        f"工作区绝对路径：{workspace}\n"
        "先读 request.json（输入）与 INSTRUCTIONS.txt（本指令全文），"
        "再查看 dev/ 目录。\n"
        f"触点：RSI-S2E1-{question}（单会话全流程）\n\n"
        + instruction_for(question)
        + "\n\n完成后必须写 response.json、report.md 与 solution/ 交付件。"
        "不得访问宿主路径/凭据；不得 push。"
    )
