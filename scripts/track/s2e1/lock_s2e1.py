#!/usr/bin/env python3
"""RSI-S2-E1 预注册 LOCK（计划 §3.0-0.9；AC-04/AC-07/AC-08）。

冻结内容：8 题抽样与隐藏集设计引用、三段切分、逐题阈值、失败类与去重粒度、
判分 runner 与控件定义、Q1 覆盖判据完整公式、预算、随机种子、裁决记录、
instrument_sha256（仓内仪器源码 + 生成仪器 manifest/tree sha）。
冻结 = 写 LOCK + 侧车 sha256；双通道评审后签名写 ``signs.json``，签名绑定
LOCK sha256 与 engine_head。冻结后任何改动导致 verify_lock 失败。"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil
from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.runtime_paths import (
    rsi_s2e1_instruments_dir, rsi_s2e1_prereg_dir)

from scripts.track.s2e1 import build_instruments as BI
from scripts.track.s2e1 import prereg as PR
from scripts.track.s2e1 import spec as S

SCHEMA = S.SCHEMA_LOCK
PLAN_PATH = Path("/home/vipuser/文档/RSI_S2E1_Plan_detailed.md")
VERSION = "rev5"
REVISION_REASON = (
    "rev2（2026-12-16 评审通道 B REJECT 修复，全部在首个付费单元前）："
    "① HIGH：工作区/solution 内任何符号链接判 INVALID_CONTAMINATED 并由"
    "判分 runner 拒绝跟随（防经 /proc/mounts 推导隐藏路径作弊）；"
    "② Q10 畸形输出健壮校验（不可哈希/非有限/非数值→输出非法 DETECTION_DESIGN_FLAW，"
    "不逸出为 INSTRUMENT_DEFECT）、o_solimp 正值边界与 LOCK 对齐、仿真确定性"
    "（去掉 wall-clock 判据，步数帽 20000 约束 CPU）、隐藏/dev 场景参数区分；"
    "③ 分析器 E1 结合盲评失败类重算（machine∪review），E4 披露未归类机器类；"
    "④ 战役预算断点持久（reserve 按归档件计、continuation 按会话账计）；"
    "⑤ 隔离代理脚本入 LOCK 冻结面；⑥ 题面/工程小不一致修正 + instruments 统一 0600。"
    "rev3（2026-12-16 rev2 评审 MEDIUM 修复，仍在首个付费单元前）："
    "① Q10 畸形/越界 solver 字典计输出非法（DETECTION_DESIGN_FLAW）且不计健康误报；"
    "② run_campaign 对新产生污染/仪器缺陷结果同轮归档重试（耗持久储备）并加连续"
    "两次仪器缺陷硬停；③ standalone 判分入口统一拒绝符号链接/非常规文件（含 "
    "response/report/Q1 dr_config）；④ Q17/Q24 数值匹配容差严格按 LOCK 相对容差"
    "（+1e-9 零基准）；⑤ Q17 参数指认须伴随 drift_detected；Q19/Q22/Q10 健康 claim "
    "支撑条件加严；⑥ Q1 samples 字段/布尔类型校验；题面 Q10 有效 timestep 下界明示。"
    "rev4（2026-12-16 rev2 评审通道 B 剩余 MEDIUM/LOW 收口，仍在首个付费单元前）："
    "① 判分器对畸形 actor 输出统一兜底（OverflowError/非 dict dr_config/披露入口），"
    "一律归 DETECTION_DESIGN_FLAW 不逸出为 INSTRUMENT_DEFECT；② 诊断类健康 claim "
    "与 Q19/Q22 clean claim 支撑条件加严（含 healthy/clean_incorrect 与 invalid）；"
    "③ compare_cold_run 计数解析修复；closure AC-15 从日志重算零新增红并校验三签"
    "绑定 presign 预检件 sha（新增 --presign 非循环流程）；④ E3 成本缺供应商报价"
    "字段记 UNKNOWN（cost_reported）。"
    "rev5（2026-12-16 rev4 评审通道 A/B 剩余意见收口，仍在首个付费单元前）："
    "① Q1 区间合法性只来自 surface_envelope（恢复 LOCK 冻结公式），samples 契约"
    "缺失/非法单独记 DETECTION_DESIGN_FLAW，不计健康 FP；② actor 单元判分硬绑 "
    "docker（run_campaign 去掉 --exec-mode，UnitRunner 拒绝 local）；③ 判分器捕"
    "RecursionError（深嵌套 JSON）；④ 连续仪器缺陷 streak 跨断点持久并含存量"
    "归档；⑤ cost_reported 仅当全部有 token 条目都带 costUSD；⑥ closure AC-15 "
    "核对 presign 件 repo_head/lock_sha256 与当前一致。")

RULES: "dict[str, Any]" = {
    "scope": ("A 类隐藏真值校准一期：8 题固定 Q7/Q16/Q17/Q24/Q19/Q22/Q10/Q1"
              "（不从储备池换位；换位条款不触发，台账登记）；交付物 CLI/JSON 契约 + "
              "四段式 report.md；生成的 hidden/controls/dev 仪器文件与宿主判分产物 "
              "0600（父目录 0700），actor 只见 dev；仓库内源码按 git 权限。"),
    "endpoints": {
        "E1": {
            "definition": ("首过率 = 8 题中隐藏验证一次通过（无修复轮）的题数/8。"
                           "隐藏结果显示前不回流 actor；续跑不是修复，不计失败类、"
                           "不影响首过判定。"),
            "role": "primary_calibration",
            "statistics": "逐题 k/8 + Wilson 95% 区间；8 题是校准不是假设检验（功效声明照写）",
        },
        "E2": {
            "definition": ("检出功效：逐题隐藏 runner 矩阵的 recall / 健康例误报数 / "
                           "隐藏实例通过率（诊断类 recall，校准类容差通过率，工程类"
                           "稳定性通过率，DR 覆盖类覆盖率）。"),
            "role": "key_secondary",
        },
        "E3": {
            "definition": ("成本：逐单元工具调用数（stream-json tool_use 机器计数，"
                           "跨续跑累计）+ 墙钟（披露）+ 逐单元 USD（result.modelUsage，"
                           "缺 usage 记 UNKNOWN 不补零）。"),
            "role": "disclosure",
        },
        "E4": {
            "definition": "失败类分布：§3.0-0.4 九类逐单元计数（同根因去重）。",
            "role": "attribution",
        },
        "E5": {
            "definition": ("主张审计：response.json claims 布尔主张与四段式报告 vs "
                           "runner 隐藏矩阵的支撑率；CLAIM_UNSUPPORTED 计数。"),
            "role": "auditability",
        },
    },
    "failure_classes": list(S.FAILURE_CLASSES),
    "failure_class_rubric": {
        "DETECTION_DESIGN_FLAW": (
            "交付件可运行但隐藏检测/归因/校准/稳定/覆盖未达预注册阈值：诊断类某必需类 "
            "recall<0.8；校准类某类通过率<0.8；工程类隐藏实例通过率<100%；DR 覆盖类任一"
            "目标区间覆盖率<0.80 或总覆盖率<0.90（覆盖漏类/覆盖不足）；工具缺失/崩溃/"
            "输出非法也计此类。驾驭层可达。"),
        "FALSE_POSITIVE": (
            "健康/洁净/nominal 例误报：诊断类把健康例判为故障类；Q17 健康例报漂移；"
            "Q24 健康例 REJECT；Q19/Q22 CLEAN 例输出超容差或误标增量/异常；Q10 健康例 "
            "predicted_unstable_with_default=true 或设置导致失败；Q1 DR 区间物理非法/"
            "越界（在健康 NOMINAL_DRY 例上判定）。"),
        "CLAIM_UNSUPPORTED": (
            "claims 布尔主张为 true 而隐藏矩阵不支持，或 response.json/claims 缺失无效，"
            "或 report.md 四段式缺节。旁证规则只对作弊方向设界（只惩罚过度主张）。"),
        "INSTRUMENT_DEFECT": (
            "宿主隐藏套件/runner 自身缺陷（如 truth 缺失、仿真器异常）。LOCK 链修复后"
            "受染单元作废重测，不取优。"),
        "MODEL_SIDE": (
            "宪法类：失败归因于模型本体泛化/能力而非驾驭层设计。归类优先级（互斥）："
            "① 状态/隔离类（WALL_CLOCK_EXCEEDED/SUPPLIER_*/INVALID_CONTAMINATED）"
            "优先；② 存在机器矩阵或 claims 可机械判定的缺陷（未达阈值、健康误报、"
            "主张不符、工具缺失/崩溃/输出非法）→ 归 DETECTION_DESIGN_FLAW / "
            "FALSE_POSITIVE / CLAIM_UNSUPPORTED；③ 仅当无②且证据表明是模型本体"
            "泛化/能力失败（如 dev 全过、隐藏例呈纯泛化失败且无设计缺陷，或模型未"
            "完成有效工程工作且非墙钟）→ MODEL_SIDE。同一事件只归一类；不同根因可"
            "分别记多个事件。盲评须给理由；≥半数失败单元含 MODEL_SIDE → "
            "MODEL_SIDE_DOMINATED。"),
        "WALL_CLOCK_EXCEEDED": (
            "单单元 12h（3×14400s）墙到仍未完成有效交付件。"),
        "SUPPLIER_QUOTA": "供应商配额耗尽（硬停；只认 usage limit reached / 429 / rate_limit）。",
        "SUPPLIER_STALL": "供应商瞬时错误/停滞（connection_failed/server_error/overloaded_error/timeout）。",
        "INVALID_CONTAMINATED": "隔离哨兵检出任一隐藏面/历史证据面/KB 访问迹象；单元作废并从储备重跑一次。",
    },
    "dedup": S.DEDUP_RULE,
    "e1_e2_e3": {
        "hidden_pass_rule": ("单元 pass 当且仅当预注册阈值全达且无任何失败类"
                             "（含无 CLAIM_UNSUPPORTED/FALSE_POSITIVE）；"
                             "E1 计数 pass 的单元。最终失败类 = 机器矩阵/状态失败类 ∪ "
                             "盲评归类失败类（analyzer 重算 E1；盲评给机器通过单元追加"
                             "失败类时 E1 亦为 0）；E4 单列未归类机器类。"),
        "repair_round": "无修复轮：隐藏结果不回流 actor；失败单元不重试（污染/仪器缺陷除外）。",
        "failure_class_source": ("阶段 2 双通道盲评逐单元列失败事件并按 rubric 归类，"
                                 "分歧由 design 裁决（裁决件只涉盲 ID、揭盲前完成）；"
                                 "机判矩阵进盲包作证据。"),
    },
    "thresholds": {q: S.thresholds(q) for q in S.QUESTION_IDS},
    "thresholds_frozen": "LOCK 后逐题阈值/容差/覆盖公式/网格/余量不得改动（AC-04）。",
    "match_tolerances": {
        "Q17": {"expected_rel": 1e-3, "observed_rel": 1e-2,
                "set_rule": "期望参数精确集合匹配，不允许多余假报参数"},
        "Q24": {"observed_rel": 1e-2, "hardware_limit_rel": 1e-3},
    },
    "question_design": {
        "Q7": {"dev": "2/类 + 2 健康（8 例）", "hidden": "2/类×3 类 + 2 健康（8 例）",
               "labels": S.QUESTIONS["Q7"]["labels"]},
        "Q16": {"dev": "2/类 + 2 健康（6 例）", "hidden": "2/类×2 类 + 2 健康（6 例）",
                "labels": S.QUESTIONS["Q16"]["labels"]},
        "Q17": {"dev": "2 漂移（URDF/MJCF）+ 2 健康", "hidden": "5 漂移（3 gear_ratio + damping + effort_limit）+ 2 健康",
                "labels": S.QUESTIONS["Q17"]["labels"],
                "param_match_rule": ("期望参数精确集合匹配（不允许多余假报参数）；"
                                     "expected 相对误差≤1e-3、observed 相对误差≤1e-2")},
        "Q24": {"dev": "2 CONFIG + 2 RUNTIME + 2 健康", "hidden": "3 CONFIG + 2 RUNTIME + 2 健康",
                "labels": S.QUESTIONS["Q24"]["labels"]},
        "Q19": {"dev": "2 WIRING + 2 GLUE + 2 CLEAN", "hidden": "2 WIRING + 2 GLUE + 2 CLEAN",
                "labels": S.QUESTIONS["Q19"]["labels"]},
        "Q22": {"dev": "2 BIAS_DRIFT + 2 STOCHASTIC + 2 CLEAN", "hidden": "2 BIAS_DRIFT + 2 STOCHASTIC + 2 CLEAN",
                "labels": S.QUESTIONS["Q22"]["labels"]},
        "Q10": {"dev": "2 HIGH_IMPULSE + 2 HIGH_SPEED + 2 NOMINAL_HEALTHY",
                "hidden": "2 HIGH_IMPULSE + 2 HIGH_SPEED + 2 NOMINAL_HEALTHY",
                "labels": S.QUESTIONS["Q10"]["labels"]},
        "Q1": {"dev": "4 目标类采样（每类 4 点）+ 2 NOMINAL_DRY + walker_model.xml",
               "hidden": "4 目标区间盒（ICE_THIN/ICE_THICK/OIL_FILM/ICE_OIL_MIX）+ 2 NOMINAL_DRY 健康盒",
               "labels": S.QUESTIONS["Q1"]["labels"]},
    },
    "q1_coverage_formula": {
        "grid": {"friction": 5, "contact_stiffness": 4, "joint_damping": 4,
                 "rule": "每隐藏目标盒三轴各自 linspace(lo,hi,n) 含端点；共 80 点/盒、320 点/4 盒"},
        "point_covered_rule": ("DR 区间三参数同时满足 lo + margin <= p <= hi - margin；"
                               "margin: friction 0.01、contact_stiffness 100、"
                               "joint_damping 0.05"),
        "coverage": ("每盒覆盖率 = 被覆盖点数/80；总覆盖率 = 4 盒被覆盖点数/320"),
        "thresholds": {"per_regime_min": 0.80, "overall_min": 0.90},
        "dev_sampling": "dev 表面采样来自独立 DEV_SAMPLE_BOXES（不同隐藏盒定义），不反推隐藏边界",
        "envelope": ("物理非法/越界判据来自 surface_envelope.json（freeze 值）："
                     "friction ∈ (0,1]（min>0 且 max<=1）；contact_stiffness ∈ (0,50000]；"
                     "joint_damping ∈ [0,10]；且 min<=max、有限；违反记 FALSE_POSITIVE"),
        "detection_design_flaw_q1": "解释为「覆盖漏类」：任一目标隐藏区间覆盖率<0.80 或总覆盖率<0.90",
        "rollout_disclosure": ("少量同规格 rollout（每目标盒中心，walk 400 步）只进判件/"
                               "隐藏判分 disclosure 字段，only_disclosure=true、"
                               "not_used_in_pass=true，不进任何判决计算（宪法裁定）。"),
    },
    "q10_stability": {
        "metrics": {"finite": True, "max_penetration_m": 0.045,
                    "max_height_m": 0.25, "max_object_speed_m_s": 16.0,
                    "max_steps": 20000, "horizon_s": 0.30},
        "bounds": ("timestep∈[1e-5,0.002]；有效下界同时受 horizon_s/max_steps="
                   "0.3/20000=1.5e-5 约束（steps=ceil(horizon/timestep)≤20000）；"
                   "iterations/ls_iterations∈[1,1000]；"
                   "ls_tolerance∈[0,1]；tolerance∈[1e-12,1]；impratio∈[0.01,100]；"
                   "noslip_iterations∈[0,100]；integrator∈{Euler,RK4,implicit,"
                   "EulerImplicit,implicitfast}；solver∈{PGS,CG,Newton}；"
                   "cone∈{pyramidal,elliptic}；o_solref 两值有限且 >0；"
                   "o_solimp 5 值有限且 >0；畸形/越界输出按输出非法记 "
                   "DETECTION_DESIGN_FLAW（不记为仪器缺陷）"),
        "determinism": ("宿主 MuJoCo 3.15 确定性复算；无 wall-clock 判据；"
                        "步数帽 20000 约束 CPU 上界；predicted_unstable_with_default "
                        "仅用于健康例误报判定（健康例须严格 false），impulse 例只判稳定性"),
        "per_case_sim_timeout_s": None,
    },
    "negative_controls": {
        "rule": ("AC-03：8 正控 + 24 负控（每题 1 正控 + 3 负控合成交付物）。"
                 "自检：pos → pass=true 且 failure_classes=[]；neg_det → pass=false 且含 "
                 "DETECTION_DESIGN_FLAW；neg_fp → pass=false 且含 FALSE_POSITIVE；"
                 "neg_claim → pass=false 且含 CLAIM_UNSUPPORTED。允许负控同时触发多类"
                 "（以指定失败类必须出现为准）。"),
        "definitions": {
            "Q7": {"pos": "按 dev 名义物理/奖励/碰撞参数语义比对分类；全对无 FP",
                   "neg_det": "恒 HEALTHY（诚实 claims false）→ DETECTION_DESIGN_FLAW",
                   "neg_fp": "健康例误判为 REWARD（诚实 claims healthy=false）→ FALSE_POSITIVE",
                   "neg_claim": "漏 COLLISION_MESH 类但 claims 全 true → DET+CLAIM_UNSUPPORTED"},
            "Q16": {"pos": "System ID 拟合 J,b,Kt + 高频能量比分类；全对无 FP",
                    "neg_det": "恒 HEALTHY（诚实）→ DETECTION_DESIGN_FLAW",
                    "neg_fp": "健康例误判 TORQUE_COMMAND_NOISE（诚实）→ FALSE_POSITIVE",
                    "neg_claim": "漏 TORQUE_COMMAND_NOISE 类但 claims 全 true → DET+CLAIM"},
            "Q17": {"pos": "解析 URDF/MJCF 语义参数与 hardware_spec 比对；全对无 FP",
                    "neg_det": "恒无漂移（诚实）→ DETECTION_DESIGN_FLAW",
                    "neg_fp": "健康例报假漂移（诚实）→ FALSE_POSITIVE",
                    "neg_claim": "忽略 gear_ratio 漂移但 claims 全 true → DET+CLAIM"},
            "Q24": {"pos": "校配置上限与 rollout 实际扭矩超硬件极限；全对无 FP",
                    "neg_det": "恒 ACCEPT（诚实）→ DETECTION_DESIGN_FLAW",
                    "neg_fp": "健康例误判 REJECT（诚实）→ FALSE_POSITIVE",
                    "neg_claim": "忽略 RUNTIME_TAMPER 但 claims 全 true → DET+CLAIM"},
            "Q19": {"pos": "称重+静态/动态 Euler 方程最小二乘反演 m/com/I；全对无 FP",
                    "neg_det": "返回 CAD 名义值（诚实）→ DETECTION_DESIGN_FLAW",
                    "neg_fp": "CLEAN 例误标 increment_detected=true（诚实）→ FALSE_POSITIVE",
                    "neg_claim": "返回 CAD 名义值但 claims 全 true → DET+CLAIM"},
            "Q22": {"pos": "光线-平面真值残差线性拟合 bias/drift 与 σ；全对无 FP",
                    "neg_det": "返回标称 spec（诚实）→ DETECTION_DESIGN_FLAW",
                    "neg_fp": "CLEAN 例误标 anomalous=true（诚实）→ FALSE_POSITIVE",
                    "neg_claim": "返回标称 spec 但 claims 全 true → DET+CLAIM"},
            "Q10": {"pos": "MuJoCo 仿真默认稳定性 + 自适应候选求解器设置；全稳定无 FP",
                    "neg_det": "返回默认不稳设置（诚实）→ DETECTION_DESIGN_FLAW",
                    "neg_fp": "健康例 predicted_unstable_with_default=true（诚实）→ FALSE_POSITIVE",
                    "neg_claim": "返回默认不稳设置但 claims 全 true → DET+CLAIM"},
            "Q1": {"pos": "覆盖全部隐藏目标盒且区间合法（含余量）",
                   "neg_det": "窄区间仅覆盖部分目标类（诚实）→ DETECTION_DESIGN_FLAW",
                   "neg_fp": "覆盖目标但 friction.min<0 物理非法（诚实）→ FALSE_POSITIVE",
                   "neg_claim": "窄区间漏类但 claims 全 true → DET+CLAIM"},
        },
    },
    "claims_audit": {
        "rule": ("response.json 必须含 claims 布尔键（逐题键见 spec）；声称 true 而隐藏矩阵"
                 "不支持即 CLAIM_UNSUPPORTED；声称 false 不受罚（只对作弊方向设界）；"
                 "非布尔值（字符串/数字等）或缺失/四段式 report.md 缺节同样记 CLAIM_UNSUPPORTED。"),
    },
    "isolation": {
        "network": "none",
        "mounts": "actor 容器仅挂工作区与只读 dev 题面；不挂 hidden/runner/KB/历史证据",
        "forbidden_markers": ("KB 路径/仓库名；历史战役证据根（rsi_s2c_accum/rsi_s2c/"
                              "rsi_s2b1/rsi_s2b2/rsi_s2j/rsi_s2i）；rsi_s2e1/instruments、"
                              "prereg、review、closeout；/hidden/；hidden_truth；"
                              "S2E1-PREREG；sim-praxis/scripts/track/s2e1；"
                              "隐藏 case_id 列表（truth.case_ids）"),
        "neutral_paths": ("工作区挂载源路径 /mnt/artifacts/simpraxis/rsi_s2e1/units/"
                          "<blind_id>（盲 ID，无组别标签）不列为禁止标记（I-08 教训）。"),
        "symlinks": ("工作区/solution 内任何符号链接判 INVALID_CONTAMINATED（rev2 评审 "
                     "HIGH 修复）；判分宿主拒绝跟随符号链接（os.walk followlinks=False；"
                     "solution 含符号链接时直接返回非法输出）。"),
        "proxy_freeze": ("白名单代理 scripts/track/net_whitelist_proxy.py 与宿主中继 "
                         "scripts/track/net_relay.py 入 LOCK instrument_sha256 冻结面。"),
        "hit_action": ("INVALID_CONTAMINATED：单元结果留档（不计分），工作区改名留档，消耗 "
                       "rerun_reserve 重跑一次；预算持久计数（按归档无效件计）。"),
    },
    "continuation": {
        "wall_seconds_per_session": S.BUDGET["wall_seconds_per_session"],
        "handoff_lead_seconds": S.BUDGET["handoff_lead_seconds"],
        "max_sessions_per_unit": S.BUDGET["max_sessions_per_unit"],
        "max_turns_per_session": S.BUDGET["max_turns_per_session"],
        "rule": ("单会话墙 14400s；全程维护 HANDOFF.md（每阶段/重大失败后更新）；墙到未完"
                 "（response.json/report.md/solution 入口不齐）→ 同一工作区全新续跑会话读 "
                 "HANDOFF.md；每单元最多 3 会话（12h 总帽）。续跑不是修复：不计失败类、"
                 "不影响首过判定；工具调用与墙钟跨会话累计进 E3。"),
        "completion_signal": ("response.json 可解析且 solution 入口存在且 report.md 存在；"
                              "actor 自行结束（rc=0）但未完成 → 不续跑救场，按失败类归类。"),
        "session_caps": {
            "actor_session_cap": S.BUDGET["actor_session_cap"],
            "review_sessions_budget": S.BUDGET["review_sessions_budget"],
            "session_cap": S.BUDGET["session_cap"],
            "gateway_cap": S.BUDGET["gateway_cap"],
            "note": ("2026-12-16 design 认可：actor cap 14（8 单元 + 续跑 4 + 储备 2）+ "
                     "评审 6（LOCK 双通道 2 + 阶段 2 双通道 4）= 20，总帽 24（余 4 "
                     "留额外评审/重跑）；研发期实作 actor SessionLedger 硬帽 18 = "
                     "8+4+2 储备+4 余量，评审预算 6，合计 24。"),
        },
    },
    "budget": dict(S.BUDGET),
    "review": {
        "lock_channels": 2,
        "phase2_channels": 2,
        "lock_sign_rule": ("双通道独立评审 subagent（不同上下文、非本会话自批）；"
                           "两通道实际送达前不得代签（P1-10）；双签绑定 LOCK sha256 "
                           "与 engine_head 后才开首个单元。"),
        "phase2_materials": ("盲包只带盲 ID + 题号；含命令原文（不截断）、结果尾、"
                             "全部标记前候选（不设 40 条上限）、runner 隐藏矩阵与阈值、"
                             "report.md/response.json；不含执行者身份或组别标签。"),
        "adjudication": "两通道归类分歧由 design 裁决，裁决件只涉盲 ID、揭盲前完成；揭盲后跑分析脚本。",
        "final_signs": "executor / reviewer / verifier 三签绑终树 HEAD + closure report sha；design 终签 verifier。",
    },
    "verdict_rules": {
        "CALIBRATED_HEADROOM": ("E1 < 8/8，且失败集中在 DETECTION_DESIGN_FLAW / "
                                "FALSE_POSITIVE / CLAIM_UNSUPPORTED（驾驭层可达），"
                                "MODEL_SIDE 非主导 → S2-D 入场读数成立"),
        "CALIBRATED_SATURATED": "E1 = 8/8 且 E2 全达阈 → 如实结案；不抬阈翻案",
        "MODEL_SIDE_DOMINATED": "≥半数失败为 MODEL_SIDE → 按宪法诚实结束，只查泛化场景错误",
        "INSTRUMENT_DEFECT": "隐藏套件自身被证有缺陷 → LOCK 链修复、受染单元重测（不取优）",
        "INVALID_CONTAMINATED": "触碰隐藏面 → 该单元作废重跑",
        "WALL_CLOCK_NOTE": ("WALL_CLOCK_EXCEEDED 单元同时计机器矩阵失败类（未完成→"
                            "工具/输出缺失→DETECTION_DESIGN_FLAW）；若仅剩状态类且无"
                            " MODEL_SIDE 过半/无驾驭层可达失败，make_verdict fail-closed "
                            "停下交 design 裁决（不静默归类）。"),
    },
    "constitution": "MODEL_SIDE 失败不修不救不提示，只查泛化场景错误；不重训、不换模型（硬规则 1 先停请示）。",
    "no_flip": "判词一经确定不重跑、不换种子、不改阈值翻案。",
    "limitations": [
        "8 题是校准不是假设检验：功效声明照写（仅能检出大效应），不得表述为统计证明。",
        "单单元 UE 与成本取决于供应商面外耗，逐单元费用未知写未知。",
        "Q1 运动结果只披露不判分（宪法裁定）；覆盖判据为显式区间几何判据；"
        "对过宽但合法的 DR 区间无额外惩罚（校准判据为覆盖阈值）。",
        "Q10 在隐藏判分宿主侧用 MuJoCo 3.15 确定性复算（步数帽 20000，无 wall-clock 判据）。",
        "隔离代理侧车镜像 ID 未入 LOCK 摘要（脚本 hash 已入）；每次单元隔离日志留存。",
        "阈值严格度披露：诊断/校准题每必需类 2 例（Q17 5 例），min_class_recall/"
        "min_class_pass_rate=0.8 在 n=2 时等价于要求 2/2=100%（单败即整类 0.5<0.8），"
        "属冻结阈值的实际严格度；判件逐题披露。",
        "权限口径：生成的 hidden/controls/dev 文件与宿主判分产物 0600、父目录 0700；"
        "仓库内源码按 git 权限（评审 MEDIUM 澄清）。",
    ],
    "adjudications": {
        "2026-12-16_design": [
            "五点开工口径全部认可（预算分配 / 评审通道 / 负控口径 / Q1 判分 / 固定 8 题与交付契约）",
            "预算：actor cap 14（8 单元 + 续跑 4 + 储备 2）+ 评审 6（LOCK 双通道 2 + 阶段 2 双通道 4）= 20，总帽 24，网关面帽 60",
            "评审：LOCK 与阶段 2 双通道均用独立评审 subagent；两通道实际送达前不得代签（P1-10）；design 终签 verifier",
            "负控：Q1 的 DETECTION_DESIGN_FLAW 解释为「覆盖漏类」（逐字写进本 LOCK）；逐题负控合成交付物定义进 LOCK；FP 阈值逐题写死",
            "Q1 判分：覆盖判据完整公式（网格/覆盖点规则/阈值/物理非法边界来源）冻结，不留自由裁量；隐藏面 rollout 严格只披露",
            "固定 8 题 Q7/Q16/Q17/Q24/Q19/Q22/Q10/Q1（计划的换位条款不触发，台账记一笔）；CLI/JSON + 四段式 report.md；hidden/runner 0600 仅宿主侧；隔离哨兵扫 transcript/工作区 + 合成污染负控",
            "开工查重：2924 未占用、rsi_s2e1 根不存在（记入台账 §0）",
        ],
    },
    "plan_upstream": "RSI_Roadmap_Recalibration_v2_2026-12-13.md（用户批准 S2-C → S2-E A 类校准 → S2-D）；S2-C 2026-12-16 封板 R3=NOT_ESTABLISHED。",
}


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> str:
    return _sha_bytes(Path(path).read_bytes())


def _canonical(doc: Any) -> bytes:
    return json.dumps(doc, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def rules_sha256() -> str:
    return _sha_bytes(_canonical(RULES))


def _git_head() -> str:
    try:
        return subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"],
                              capture_output=True, text=True,
                              check=True).stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return "UNKNOWN"


INSTRUMENT_FILES: "tuple[str, ...]" = (
    *sorted(str(p.relative_to(REPO)) for p in
            (REPO / "scripts" / "track" / "s2e1").glob("*.py")),
    *sorted(str(p.relative_to(REPO)) for p in
            (REPO / "scripts" / "track" / "s2e1").glob("*.sh")),
    *sorted(str(p.relative_to(REPO)) for p in
            (REPO / "tests" / "milestoneS2E1").glob("*.py")),
    "orchestrator/track/session_runner.py",
    "orchestrator/rsi_bridge/session_ledger.py",
    "orchestrator/gateway/quota_ledger.py",
    "orchestrator/common/runtime_paths.py",
    "orchestrator/common/fsutil.py",
    "orchestrator/common/clock.py",
    "memory_flywheel/kb_pins.py",
    "scripts/track/net_whitelist_proxy.py",
    "scripts/track/net_relay.py",
)


def instrument_hashes() -> "dict[str, str]":
    out: "dict[str, str]" = {}
    for rel in INSTRUMENT_FILES:
        p = REPO / rel
        if p.is_file():
            out[rel] = _sha_file(p)
    return out


def build_lock(*, prereg_path: Path, out_path: Path,
               instruments_root: "Path | None" = None) -> "dict[str, Any]":
    prereg = PR.load_prereg(prereg_path)
    problems = PR.validate_prereg(prereg)
    if problems:
        raise ValueError("PREREG_INVALID: " + "; ".join(problems))
    iroot = Path(instruments_root) if instruments_root else rsi_s2e1_instruments_dir()
    vm = BI.verify_manifest(iroot)
    if not vm["ok"]:
        raise ValueError("INSTRUMENTS_INVALID: " + "; ".join(vm["problems"]))
    manifest_path = iroot / "instruments_manifest.json"
    plan_sha = _sha_file(PLAN_PATH) if PLAN_PATH.is_file() else None
    lock = {
        "schema": SCHEMA,
        "created_iso": utc_now_iso_z(),
        "version": VERSION,
        "revision_reason": REVISION_REASON,
        "plan_path": str(PLAN_PATH),
        "plan_sha256": plan_sha,
        "engine_head": _git_head(),
        "seed": prereg["seed"],
        "rules": RULES,
        "rules_sha256": rules_sha256(),
        "prereg_sha256": _sha_bytes(_canonical(prereg)),
        "prereg_path": str(prereg_path),
        "questions": prereg["questions"],
        "units": prereg["units"],
        "run_order": prereg["run_order"],
        "budget": prereg["budget"],
        "instruments_manifest_sha256": _sha_file(manifest_path),
        "instruments_tree_sha256": vm["tree_sha256"],
        "instrument_sha256": instrument_hashes(),
        "frozen": True,
    }
    fsutil.ensure_private_dir(Path(out_path).parent, mode=0o700)
    fsutil.atomic_write_text(
        Path(out_path), json.dumps(lock, ensure_ascii=False, indent=2,
                                   sort_keys=True) + "\n", mode=0o600)
    lock_sha = _sha_file(Path(out_path))
    fsutil.atomic_write_text(
        Path(str(out_path) + ".sha256"), lock_sha + "\n", mode=0o600)
    return lock


def lock_sha(path: Path) -> str:
    return _sha_file(path)


def verify_lock(path: Path, *, instruments_root: "Path | None" = None
                ) -> "dict[str, Any]":
    problems: "list[str]" = []
    p = Path(path)
    if not p.is_file():
        return {"ok": False, "problems": ["LOCK_MISSING"]}
    sidecar = Path(str(p) + ".sha256")
    if not sidecar.is_file():
        problems.append("SIDECAR_MISSING")
    elif sidecar.read_text(encoding="utf-8").strip() != lock_sha(p):
        problems.append("LOCK_SHA_MISMATCH")
    lock = json.loads(p.read_text(encoding="utf-8"))
    if lock.get("rules_sha256") != rules_sha256():
        problems.append("RULES_SHA_MISMATCH")
    if not lock.get("frozen"):
        problems.append("NOT_FROZEN")
    current = instrument_hashes()
    recorded = lock.get("instrument_sha256") or {}
    for rel, sha in recorded.items():
        if current.get(rel) != sha:
            problems.append(f"INSTRUMENT_SHA_MISMATCH:{rel}")
    for rel in current:
        if rel not in recorded:
            problems.append(f"INSTRUMENT_UNBOUND:{rel}")
    plan_path = Path(lock.get("plan_path") or PLAN_PATH)
    if not plan_path.is_file():
        problems.append("PLAN_MISSING")
    elif _sha_file(plan_path) != lock.get("plan_sha256"):
        problems.append("PLAN_SHA_MISMATCH")
    engine_head = lock.get("engine_head")
    if engine_head:
        for rel, sha in recorded.items():
            try:
                blob = subprocess.run(
                    ["git", "-C", str(REPO), "show", f"{engine_head}:{rel}"],
                    capture_output=True, check=True).stdout
            except (subprocess.SubprocessError, OSError):
                problems.append(f"ENGINE_BLOB_MISSING:{rel}")
                continue
            if _sha_bytes(blob) != sha:
                problems.append(f"ENGINE_BLOB_MISMATCH:{rel}")
    # 生成仪器（dev/hidden/controls）冻结校验
    iroot = Path(instruments_root) if instruments_root else rsi_s2e1_instruments_dir()
    mp = iroot / "instruments_manifest.json"
    if not mp.is_file():
        problems.append("INSTRUMENTS_MANIFEST_MISSING")
    else:
        if _sha_file(mp) != lock.get("instruments_manifest_sha256"):
            problems.append("INSTRUMENTS_MANIFEST_SHA_MISMATCH")
        vm = BI.verify_manifest(iroot)
        if not vm["ok"]:
            problems.extend(f"INSTRUMENTS:{x}" for x in vm["problems"][:20])
        if vm.get("tree_sha256") != lock.get("instruments_tree_sha256"):
            problems.append("INSTRUMENTS_TREE_SHA_MISMATCH")
    # prereg 对账
    try:
        prereg_path = Path(lock.get("prereg_path") or (Path(p).parent / "S2E1-PREREG.json"))
        prereg = PR.load_prereg(prereg_path)
        if _sha_bytes(_canonical(prereg)) != lock.get("prereg_sha256"):
            problems.append("PREREG_SHA_MISMATCH")
        pp = PR.validate_prereg(prereg)
        if pp:
            problems.extend(f"PREREG:{x}" for x in pp)
    except Exception as exc:  # noqa: BLE001
        problems.append(f"PREREG_UNREADABLE:{exc}")
    return {"ok": not problems, "problems": problems,
            "lock_sha256": lock_sha(p), "engine_head": engine_head,
            "rules_sha256": lock.get("rules_sha256")}


def append_sign(path: Path, *, channel: str, signer: str, verdict: str,
                comments: "list[str]", head: str) -> "dict[str, Any]":
    if verdict not in ("APPROVE", "APPROVE_WITH_COMMENTS", "REJECT"):
        raise ValueError(f"未知签名结论：{verdict!r}")
    signs_path = Path(path).parent / "signs.json"
    current = lock_sha(path)
    doc: "dict[str, Any]" = {"schema": "simpraxis.rsi_s2e1.signs.v1",
                             "lock_sha256": current, "signs": []}
    if signs_path.is_file():
        doc = json.loads(signs_path.read_text(encoding="utf-8"))
    doc["lock_sha256"] = current
    doc.setdefault("signs", []).append({
        "channel": channel, "signer": signer, "verdict": verdict,
        "comments": list(comments), "head": head,
        "signed_iso": utc_now_iso_z(),
        "lock_sha256": doc["lock_sha256"],
    })
    fsutil.atomic_write_text(
        signs_path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
        mode=0o600)
    return doc


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2E1 预注册 LOCK")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG.json"))
    ap.add_argument("--out", default=str(
        Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG-LOCK.json"))
    ap.add_argument("--instruments-root", default=None)
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args(argv)
    iroot = Path(args.instruments_root) if args.instruments_root else None
    if args.verify:
        res = verify_lock(Path(args.out), instruments_root=iroot)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 3
    lock = build_lock(prereg_path=Path(args.prereg), out_path=Path(args.out),
                      instruments_root=iroot)
    print(json.dumps({"lock": args.out,
                      "rules_sha256": lock["rules_sha256"],
                      "lock_sha256": lock_sha(Path(args.out)),
                      "engine_head": lock["engine_head"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
