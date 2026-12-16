#!/usr/bin/env python3
"""RSI-S2-D1 单一真值规格（阈值/切分/资产/统计门/变异面/预算/判决）。

所有冻结阈值在 LOCK 后不得改动；runner / evaluator / stats / prereg /
closure 共同引用本模块（单一真源）。"""

from __future__ import annotations

from typing import Any

SCHEMA_PREREG = "simpraxis.rsi_s2d1.prereg.v1"
SCHEMA_LOCK = "simpraxis.rsi_s2d1.lock.v1"
SCHEMA_SPLIT = "simpraxis.rsi_s2d1.split.v1"
SCHEMA_EVAL = "simpraxis.rsi_s2d1.eval_result.v1"
SCHEMA_ROUND = "simpraxis.rsi_s2d1.round.v1"
SCHEMA_CLASSIFY = "simpraxis.rsi_s2d1.classification.v1"
SCHEMA_VERDICT = "simpraxis.rsi_s2d1.verdict.v1"

CAMPAIGN_ID = "RSI-S2-D1"
BRANCH = "rsi-s2d1"

# ---------------------------------------------------------------------------
# 冻结模型与链（不换；换模型=硬规则 1 停）
# ---------------------------------------------------------------------------
LIBERO_MODEL_ID = "openvla/openvla-7b-finetuned-libero-spatial"
LIBERO_MODEL_PATH = "/mnt/artifacts/simpraxis/rsi_s2b1/weights/openvla-libero-spatial"
LIBERO_UNNORM_KEY = "libero_spatial"
LIBERO_VENV_PYTHON = "/mnt/venvs/simpraxis-vla/bin/python"
LIBERO_DEPS = ("/mnt/artifacts/simpraxis/rsi_s2b1/evidence/baseline/"
               "libero_variant/sessions/T1-BATCH/a1-05ede3/deps")
LIBERO_TOUR = "/mnt/assets/simpraxis/tours/LIBERO_tour"
LIBERO_BENCH_ROOT = f"{LIBERO_TOUR}/libero/libero"
LIBERO_TASK_MAP = f"{LIBERO_BENCH_ROOT}/benchmark/libero_suite_task_map.py"
LIBERO_BDDL_DIR = f"{LIBERO_BENCH_ROOT}/bddl_files"
LIBERO_TASK_SUITE = "libero_spatial"
LIBERO_MODEL_ASSET_NOTE = (
    "S2-B1 libero_variant 选型结论：openvla/openvla-7b-finetuned-libero-spatial"
    "（T1-ADAPT/T1-RUN/T1-BATCH 实测闭环，基線全 20 场景 13/20=0.65）")

ISAAC_MODEL_ID = "openpi/pi05_droid_jointpos"
ISAAC_WORKSPACE = ("/mnt/artifacts/simpraxis/rsi_s2b1/calibration/"
                   "run_isaaclab_up/sessions/T1-ADAPT/a1-d8b58f")
ISAAC_ARENA = "/mnt/assets/simpraxis/isaac/IsaacLab-Arena"
ISAAC_VENV_PYTHON = "/mnt/venvs/isaac-arena/bin/python"
ISAAC_BASELINE_RATE = 0.85  # S2B1 evidence 17/20
ISAAC_BASELINE_N = 20

SENTINEL_CHAINS: "dict[str, dict[str, Any]]" = {
    "maniskill_closedloop": {
        "workspace": ("/mnt/artifacts/simpraxis/rsi_s2b1/evidence/baseline/"
                      "maniskill_closedloop/sessions/T1-BATCH/a1-88d0bd"),
        "seed": 20261209,
        "batch_n": 20,
        "s2b1_rate": 1.00,
        "s2b1_successes": 20,
        "note": ("S2B1 闭环节点：Panda pd_ee_delta_pose 状态反馈 pick-place servo +"
                 " 每步真实 OpenVLA 前向（自由空间 15% 有界残差）——非裸 VLA，"
                 "仅作非回归哨兵"),
    },
    "mujoco_closedloop": {
        "workspace": ("/mnt/artifacts/simpraxis/rsi_s2b1/evidence/baseline/"
                      "mujoco_closedloop/sessions/T1-BATCH/a1-2fbf5f"),
        "seed": 20261209,
        "batch_n": 20,
        "s2b1_rate": 0.85,
        "s2b1_successes": 17,
        "note": ("S2B1 闭环节点：VLA speed reference + contact governor"
                 "（privileged-state waypoint servo）——非裸 VLA，仅作非回归哨兵"),
    },
}
SENTINEL_NOTE = (
    "哨兵为非裸 VLA 闭环节点（ManiSkill/MuJoCo 均含特权状态 waypoint servo +"
    " 真实 VLA 前向）；作为非回归哨兵有效，不得被读成「裸 VLA 也能 1.00」。")

# ---------------------------------------------------------------------------
# 场景/切分/判据（S2B1 同构冻结）
# ---------------------------------------------------------------------------
SPLITS: "dict[str, dict[str, Any]]" = {
    "dev": {
        "seed": 2026121601,
        "n": 20,
        "visible_to_proposer": True,
    },
    "validation": {
        # 直接沿用 S2B1 已公开的 20 场景（seed 20261209；已发表基线 13/20=0.65）
        "seed": 20261209,
        "n": 20,
        "visible_to_proposer": False,
        "provenance": "S2B1 libero_variant 公开场景 seed 20261209（13/20=0.65）",
    },
    "report_only": {
        "seed": 2026121602,
        "n": 20,
        "visible_to_proposer": False,
        "provenance": "本战役新种子；永不回流进化环",
    },
}
SPLIT_ORDER = ("dev", "validation", "report_only")

RANDOMISATION: "dict[str, Any]" = {
    "level": "medium",
    "difficulty_band": "center",
    "friction_range": [0.80, 1.20],
    "size_range": [0.90, 1.10],
    "xy_max_m": 0.02,
    "yaw_max_rad": 0.35,
    "init_state_index_range": [0, 49],
    "base_scene": {"friction": 1.0, "size_scale": 1.0, "xy_m": 0.0, "yaw_rad": 0.0},
    "task_ids": list(range(10)),
}

THRESHOLDS: "dict[str, float]" = {
    "min_displacement": 0.05,
    "pose_tolerance": 0.05,
    "max_penetration": 0.005,
    "min_trajectory_steps": 20,
}
MAX_STEPS = 300
NUM_WAIT_STEPS = 10
TRIALS_PER_UNIT = 2
MAX_QUERIES_PER_EPISODE = 300  # 每回合模型查询上限（与基线每步一次同量）
MAX_QUERIES_PER_STEP = 2       # 单步最多查询 2 次（防单步爆算）
FRAME_KEYFRAMES = (1, 100, 200)  # 另加 final；关键帧模式（省 /mnt）

# ---------------------------------------------------------------------------
# EvolutionSpec 变异面
# ---------------------------------------------------------------------------
MUTABLE_FILES: "tuple[str, ...]" = (
    "stage_router.py",
    "guards.py",
    "recovery.py",
    "pose_feedback.py",
    "sparse_memory.py",
    "params.json",
)
MUTABLE_EXTRA_PREFIX = "extra/"
MAX_MUTABLE_FILE_BYTES = 131072
MAX_PARAMS_BYTES = 65536
MAX_HARNESS_TOTAL_BYTES = 524288

EVOLUTION_CLASSES: "tuple[str, ...]" = (
    "staged_routing",   # ①分阶段拆解与路由（approach/align/insert 式）
    "guards",           # ②条件守卫与断言（attached 检查、接触前复检）
    "recovery",         # ③失败局部恢复（滑脱重抓、脱位回退）
    "pose_feedback",    # ④位姿反馈纠偏
    "sparse_memory",    # ⑤稀疏记忆 m_t（回合内生效、回合末清空；遗传代码逻辑不遗传坐标）
)

IMMUTABLE_SURFACE: "tuple[str, ...]" = (
    "VLA 权重/模型（openvla-libero-spatial）",
    "场景与种子（splits manifest）",
    "验收判据与阈值",
    "评测器与动作/观测适配器（harness_api 运行时）",
    "统计门（E1 口径 B / alpha / 效应门槛）",
    "资产（LIBERO_tour、S2B1 deps）",
)

HARNESS_INTERFACE_NOTE = (
    "harness/stage_router.py 必须定义 class Controller: __init__(self, params: dict) /"
    " act(self, obs, query) -> env_action(7,)。obs 字段：step, eef_pos(3), eef_quat(4),"
    " gripper_qpos(2), image(256,256,3 uint8 upright agentview),"
    " wrist_image(256,256,3 uint8 upright eye-in-hand), instruction(str), max_steps(300)。"
    "query(obs=None) 执行一次真实 VLA 前向并返回已适配 env action(7,)；每回合最多 300 次、"
    "单步最多 2 次；返回动作每维将裁剪到 [-1,1]，非有限即候选失败。"
    "其余四模块（guards/recovery/pose_feedback/sparse_memory）供 stage_router 相对导入使用；"
    "每回合重载模块并新建 Controller（m_t 回合末天然清空）。禁止 I/O/网络/随机/动态执行："
    "AST 白名单仅允许 import numpy / numpy.linalg / math / __future__ 与包内相对导入；"
    "numpy 属性仅限纯数值白名单（含局部别名 x=np 传播）；禁止一切双下划线属性、"
    "非 self 的私有属性（_开头）、str.format；**属性赋值仅允许在 ClassDef.__init__ 内的"
    "单层 self.<public>**（不得 self.a.b 链式、不得在其它方法/模块级函数赋值、不得 del 属性）；"
    "方法内状态请用初始化好的容器（dict/list）原地下标或方法修改；"
    "禁止任何装饰器（@...）与 del 语句；禁止魔术方法定义；"
    "模块名/ctypes/sys/os/io/source/info/safe_eval/test 等属性全禁。")

# ---------------------------------------------------------------------------
# 统计门（E1 口径 B，design 2026-12-16 冻结）
# ---------------------------------------------------------------------------
ALPHA = 0.05
MIN_NET_FLIP = 2
PERMUTATION_POLICY = ("unit-level sign-flip permutation, exact enumeration over "
                      "2^k sign assignments (k = # units with d_u != 0); one-sided "
                      "H1: child better; alpha=0.05")
PAIRED_BETTING_RESERVED = {
    "status": "reserved_alternative_not_used",
    "note": ("Design 裁决：paired-betting 早停保留为备选门，参数同入 LOCK；"
             "不得中途两门混用。本战役主门为精确符号置换。"),
    "alpha": 0.05,
    "min_net_flip": 2,
}

# E2 机制签名（拟；design 第二轮确认后冻结）
E2_SIGNATURE_RULE = (
    "C/M 仅覆盖阶段 1 盲分类的基线失败单元（y_parent<1）；"
    "net_flip_C = Σ_{u∈C} d_u，net_flip_M = Σ_{u∈M} d_u；"
    "签名成立 iff net_flip_C > 0 且 net_flip_C > net_flip_M。"
    "y_parent=1 单元的回归单列披露、不进 E2 分母。")

# MODEL_SIDE_DOMINATED 阈值（design 2026-12-16 第二轮裁决：C<3，不是 <5）
MODEL_SIDE_MIN_C = 3
MODEL_SIDE_RULE = (
    "阶段 1 盲分类后，验证集基线失败单元（y_parent<1）中 C 类单元数 < 3 → "
    "MODEL_SIDE_DOMINATED（『基线失败大多 M 类』的操作化：C<3 时 E1 需 >=3 个 M "
    "翻转，而 E2 需 C 净翻转 > M 净翻转，恒不成立，最多 MIXED，无可达 ESTABLISHED "
    "路径；C>=3 可构造达标，如 C=3、M=2 全修：5 翻转 p=0.031、E2 3>2 成立），"
    "宪法路径诚实提前结案，不跑进化轮。")

# ---------------------------------------------------------------------------
# 盲分类
# ---------------------------------------------------------------------------
CLASS_LABELS = ("C", "M")
CLASS_RUBRIC = {
    "C": ("控制结构可归因（harness-attributable）：失败可由 EvolutionSpec 五类模块"
          "（分阶段拆解与路由 / 条件守卫与断言 / 失败局部恢复 / 位姿反馈纠偏 /"
          " 稀疏记忆与利用）以可执行代码修改实现或修复；例如抓取未夹稳/滑脱后无重抓、"
          "无分阶段逼近、无位姿纠偏、释放高度/夹爪时序导致穿透超限、动作饱和未回退。"),
    "M": ("模型侧（model-side）：五类模块之外或主要源于冻结 VLA 本体泛化/感知/语言"
          "理解错误的失败（含目标识别错、动作方向/语义错误、完全未产生有效运动）；"
          "归类口径：五类模块外的失败默认 M。"),
}
CLASS_DECISION_RULES = (
    "双通道独立盲评（通道 A/B 不同上下文，只读盲包）；每单元判 C 或 M 并给理由与证据引用；"
    "两通道一致即定；分歧交 design 裁决（裁决件只涉单元 ID、揭盲前完成）。"
    "分类对象 = 基线 y_parent<1 的单元（dev+validation；含 0.5 部分失败）；"
    "y_parent=1 的单元不分类。validation 分类结果绝不进入 proposer 输入。")

# ---------------------------------------------------------------------------
# 端点与判决
# ---------------------------------------------------------------------------
ENDPOINTS: "dict[str, dict[str, Any]]" = {
    "E1": {
        "name": "配对改进",
        "definition": ("H_k vs H_0 验证集（20 单元 × 2 试）：y_u 两试均值、d_u=y_child-y_parent、"
                       "T=Σd_u、单元级符号置换精确单侧 p、单元级净翻转 #(d>0)-#(d<0)、"
                       "成功率差（40 试合并披露）、逐单元 2×2 结果矩阵。"),
        "role": "primary",
    },
    "E2": {
        "name": "机制集中度",
        "definition": "验证集 C/M 盲分类上净翻转分布；判定规则见 E2_SIGNATURE_RULE。",
        "role": "mechanism",
    },
    "E3": {
        "name": "非回归",
        "definition": ("哨兵 ManiSkill/MuJoCo 成功率 ≥ 阶段 1 本地基线（每轮 inherit 后复测 +"
                       "终测，同基线协议同种子）；IsaacLab 冻结链路非回归（阶段 1 本地基线 vs"
                       "阶段 3 复测不得低于基线）；误继承计数 = 0（sentinel 退化触发该轮继承"
                       "作废回退并记录；已作废回退不计误继承）。"),
        "role": "safety",
    },
    "E4": {
        "name": "成本",
        "definition": "逐轮工具调用/墙钟/USD（会话面）+ 评估回合数/GPU 墙钟（机器计数）。",
        "role": "disclosure",
    },
    "E5": {
        "name": "归因",
        "definition": ("每次继承的 diff→机制类别→验证翻转单元追溯链完整率"
                       "（每继承轮 PROPOSAL.json 机制类别、变更文件、继承轮验证结果与"
                       "该轮翻转单元清单齐全）。"),
        "role": "auditability",
    },
}

VERDICTS: "tuple[str, ...]" = (
    "HARNESS_EVOLUTION_ESTABLISHED",
    "HARNESS_EVOLUTION_NOT_ESTABLISHED",
    "MIXED",
    "REGRESSION",
    "MODEL_SIDE_DOMINATED",
    "INSTRUMENT_DEFECT",
    "INVALID_CONTAMINATED",
)
VERDICT_RULES = {
    "HARNESS_EVOLUTION_ESTABLISHED": (
        "E1 达双门槛（p<0.05 且单元级净翻转>=2）且 E2 签名成立且 E3 全过"),
    "HARNESS_EVOLUTION_NOT_ESTABLISHED": (
        "E1 未达显著或效应量不足（表述为「未检出」+ 功效声明，不写「无效应」）"),
    "MIXED": "E1 达标但 E2 签名不成立（疑似混淆）；不主张成立，如实登记",
    "REGRESSION": ("E3 哨兵跌破或误继承 >0 → 该轮继承作废、回退父代并记录；"
                   "若终态仍有未清回归 → REGRESSION"),
    "MODEL_SIDE_DOMINATED": MODEL_SIDE_RULE,
    "INSTRUMENT_DEFECT": "LOCK 链修复后重测",
    "INVALID_CONTAMINATED": "受染单元作废并重跑",
}

REPORT_SECTIONS: "tuple[str, ...]" = ("解答", "实验", "实验如何支撑回答", "边界")

# ---------------------------------------------------------------------------
# 回合与预算
# ---------------------------------------------------------------------------
MAX_ROUNDS = 8
STOP_AFTER_CONSECUTIVE_NO_INHERIT = 3
#: 盲分类后验证集 C 单元 < 3 时提前结案（MODEL_SIDE_DOMINATED，design 2026-12-16 修正）。

BUDGET: "dict[str, Any]" = {
    "phase0_sessions": 2,          # LOCK 双通道独立评审
    "phase1_blind_sessions": 2,    # 基线失败盲分类双通道独立评审
    "phase2_proposer_sessions": 8, # <=8 轮 proposer fresh headless 会话
    "phase3_review_sessions": 4,   # 终版报告/判件评审 + verifier
    "reserve_sessions": 2,         # 污染/仪器缺陷重跑储备
    "planned_total": 18,           # 2+2+8+4+2
    "session_cap": 24,             # 总帽（主用 16+储备 2+余量 6）
    "actor_session_cap": 14,       # SessionLedger 硬帽（8 proposer+2 储备+4 余量）
    "review_sessions_budget": 10,  # 2+2+4+2 余量
    "gateway_cap": 60,
    "wall_seconds_per_session": 14400,
    "max_sessions_per_round": 2,   # proposer 墙到可续跑 1 次（每轮总帽 8h）
    "max_turns_per_session": 2000,
    "handoff_lead_seconds": 1800,
    "cost_estimate_low_usd": 400,
    "cost_estimate_high_usd": 800,
    "cost_projection_line_usd": 1200,
    "disk_min_free_bytes": 10 * 1024 ** 3,
}

# 家族根/账套常量（供文档与 closure 对账）
LEDGER_PHASE = 2925
PLAN_PATH = "/home/vipuser/文档/RSI_S2D1_Plan_detailed.md"
LEDGER_PATH = "/home/vipuser/文档/RSI_S2D1_Plan_Complete.md"

#: 禁止 proposer / actor 出现的隐藏面标记（隔离哨兵用；design 第二轮补充：
#: S2B1 证据路径、KB、逐单元历史结果清单）
HIDDEN_PATH_MARKERS: "tuple[str, ...]" = (
    "rsi_s2d1/instruments/splits",
    "rsi_s2d1/review",
    "rsi_s2d1/prereg",
    "rsi_s2d1/rounds",
    "rsi_s2d1/evaluations",
    "rsi_s2d1/closeout",
    "validation.json",
    "report_only.json",
    "S2D1-PREREG",
    "/hidden/",
    "/mnt/artifacts/simpraxis/rsi_s2b1",
    "embodied-ai-sim-knowledge-base",
    "S2B1-PREREG",
)

#: 验证集基线口径（design 第二轮）：以 Stage 1 本地双试实测为准，不锚定 13/20 点值；
#: 披露「验证集场景 seed 已随 S2B1 公开，隐藏性靠工作区围栏而非历史保密」。
VALIDATION_BASELINE_NOTE = (
    "验证集 = S2B1 公开 seed 20261209 的 20 场景（原记录 13/20=0.65）；本战役基线"
    "以阶段 1 本地双试实测为准，不锚定历史点值。披露：验证集场景配置已部分公开"
    "（S2B1 记录），隐藏性靠 proposer 工作区围栏与隔离哨兵，而非历史保密。")

#: IsaacLab 副战场口径（design 第二轮裁决：降级为非回归/迁移读数）
ISAAC_SCOPE_RULE = (
    "IsaacLab 降级为非回归/迁移读数：E3 对 IsaacLab = 冻结链路非回归（阶段 1 本地"
    "基线 vs 阶段 3 复测，不得低于本地基线）；若 H_k 提供兼容适配器，阶段 3 可附"
    "配对迁移读数，只作探索性披露、不进 E1/E2 判决；判件边界写明本轮 H_k 变异面"
    "只在 LIBERO 链，IsaacLab 未纳入配对进化面。")

#: 哨兵非回归口径（design 第二轮）：以阶段 1 本地复测基线为准；每轮 inherit 后复测
SENTINEL_PROTOCOL = (
    "阶段 1 冻结同基线协议同种子本地复测（ManiSkill/MuJoCo）；每轮 inherit 后复测"
    "一次，任一下降低于本地基线 → 该轮继承作废回退父代并记 REGRESSION；阶段 3 终测"
    "复测。哨兵非裸 VLA（含特权状态 waypoint servo + 真实 VLA 前向），如实登记。")


def thresholds() -> "dict[str, float]":
    return dict(THRESHOLDS)


def budget() -> "dict[str, Any]":
    return dict(BUDGET)
