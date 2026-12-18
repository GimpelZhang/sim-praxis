#!/usr/bin/env python3
"""批次配额账本 + 双层计数闸门（详细计划 §0.2/§6，D1/D3 签收；Phase 2 Task0 起为 Phase 2 账）。

本模块【不含任何网络代码】：只做批次凭据校验、ledger 记账与预算闸门；
HTTP 分类/退避仍在 router.py，m9/m12 逻辑零改动（§6.3）。

Phase 2（Task0，D-1 独立新账）：台账路径切到 $SIMPRAXIS_PHASE2_ROOT/quota/，
新账 seq 从 0 起；Phase 1 封存账（29 行）保持只读，新代码不以写方式打开。
路径（全部 /mnt，仓外）：
  $SIMPRAXIS_PHASE2_ROOT/quota/ledger.jsonl     # 每行一次实呼或一次 preflight 拦截
  $SIMPRAXIS_PHASE2_ROOT/quota/counters.json    # 连续配额错误计数
  $SIMPRAXIS_PHASE2_ROOT/quota/approvals/<batch_id>.json   # 每批书面批准凭据
  $SIMPRAXIS_PHASE2_ROOT/quota/resume_audit.jsonl          # 人工恢复流水
  $SIMPRAXIS_PHASE1_ROOT/quota/ledger.jsonl     # Phase 1 封存账（只读，见 normalize 脚本）
暂停态文件不在这里：沿用 router.py 的 $SIMPRAXIS_GATEWAY_STATE/quota_pause.json，
is_paused() 直接复用 router 实现（不复制其逻辑）。预算类暂停 resume_at_epoch=null
（无票不自动恢复），在既有 7 键上追加 schema_version=2 的超集键（§6.1）。
Phase 2 新行 ts_iso 全部严格 UTC Z（orchestrator.common.clock）。

接线状态（Task3 已收口，§6.3「倾向并入 Task3」）：Task2 阶段账本先行，
direction_setter 显式 preflight/record；Task3 起同一对门只在
ModelGateway.call/call_visual 内部各执行一次（BillingGate），setter 的显式
记账已移除，杜绝双计数。一次逻辑调用 = 一次 preflight + 至多一行整数 seq
（出口成功/失败都记），call 内部 HTTP 退避重试不重复记账。

口径签收（2026-10-14 代码评审 L1/L4）：
- resume_ticket：§6.1 设想双方把持（人工写票、操作者持票解封）；Phase 1 单机
  单人操作，当前 resume CLI 只校验票非空并记入 resume_audit.jsonl（票仅留痕、
  不与暂停文件中的值比对）。多机/多人运行前必须升级为双向校验。
- 并发：preflight 与 record 分持文件锁（TOCTOU 窗口）。Phase 1 形态是单机
  顺序 CLI；Task3 收口后唯一触网线程是 LangGraph invoke 主线程（飞书 WS 回调
  线程只写 pending_gates + set Event，不调模型），保持单调用方语义，接受该窗口；
  出现并发 runner 前必须在 record() 内复检上限或把 preflight+record 收进同一把锁。
- tokens_in/out：Task3 收口后由 call/call_visual 从 usage 回填
  （litellm input/output_tokens，直 POST body.usage.input_tokens/output_tokens）；
  Task2 的 9 行历史记录维持 null 不回改。
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
import time
import types
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from collections.abc import Callable, Mapping

from orchestrator.common.clock import parse_ts_iso_strict, utc_now_iso_z
from orchestrator.common.fsutil import atomic_write_text, ensure_private_dir
from orchestrator.common.runtime_paths import (
    gateway_state_dir as router_state_dir,  # 统一入口：暂停态目录
    gateway_state_path as router_state_path,
    assert_phase25_roots_isolated,  # M-B：三根别名/嵌套 fail-fast
    assert_phase26_roots_isolated,  # Phase 2.6：四根互异互斥 fail-fast
    assert_phase27_roots_isolated,  # Phase 2.7：五根互异互斥 fail-fast
    open_ledger_append,  # Phase 2.5：带封存守卫的唯一追加写入口
    phase1_root as phase1_root,  # 转出：外部只读使用者取 Phase 1 封存账根
    phase25_approvals_dir,
    phase25_counters_path,
    phase25_gateway_state_dir,
    phase25_gateway_state_path,
    phase25_ledger_path,
    phase25_quota_dir,
    phase26_approvals_dir,
    phase26_counters_path,
    phase26_gateway_state_dir,
    phase26_gateway_state_path,
    phase26_ledger_path,
    phase26_quota_dir,
    phase27_approvals_dir,
    phase27_counters_path,
    phase27_gateway_state_dir,
    phase27_gateway_state_path,
    phase27_ledger_path,
    phase27_quota_dir,
    assert_phase281_roots_isolated,  # Phase 2.8.1：六根互异互斥 fail-fast
    phase281_approvals_dir,
    phase281_counters_path,
    phase281_gateway_state_dir,
    phase281_gateway_state_path,
    phase281_ledger_path,
    phase281_quota_dir,
    phase2_approvals_dir,
    phase2_counters_path,
    phase2_ledger_path,
    phase2_quota_dir,
    assert_rsi_r0_roots_isolated,  # RSI-R0：七根互异互斥 fail-fast
    rsi_r0_approvals_dir,
    rsi_r0_counters_path,
    rsi_r0_gateway_state_dir,
    rsi_r0_gateway_state_path,
    rsi_r0_ledger_path,
    rsi_r0_quota_dir,
    assert_rsi_r01_roots_isolated,  # RSI-R0.1：八根（含 R0 家族根）互异互斥
    rsi_r01_approvals_dir,
    rsi_r01_counters_path,
    rsi_r01_gateway_state_dir,
    rsi_r01_gateway_state_path,
    rsi_r01_ledger_path,
    rsi_r01_quota_dir,
    assert_rsi_r02_roots_isolated,  # RSI-R0.2：九根（含 R0/R0.1 家族根）互异互斥
    rsi_r02_approvals_dir,
    rsi_r02_counters_path,
    rsi_r02_gateway_state_dir,
    rsi_r02_gateway_state_path,
    rsi_r02_ledger_path,
    rsi_r02_quota_dir,
    assert_rsi_r1_roots_isolated,  # RSI-R1：十根（含 R0/R0.1/R0.2 家族根）互异互斥
    rsi_r1_approvals_dir,
    rsi_r1_counters_path,
    rsi_r1_gateway_state_dir,
    rsi_r1_gateway_state_path,
    rsi_r1_ledger_path,
    rsi_r1_quota_dir,
    assert_rsi_r12_roots_isolated,  # RSI-R1.2：十一根（含 R0/R0.1/R0.2/R1 家族根）互异互斥
    rsi_r12_approvals_dir,
    rsi_r12_counters_path,
    rsi_r12_gateway_state_dir,
    rsi_r12_gateway_state_path,
    rsi_r12_ledger_path,
    rsi_r12_quota_dir,
    assert_rsi_r13_roots_isolated,  # RSI-R1.3：十二根（含 R0…R1.2 家族根）互异互斥
    rsi_r13_approvals_dir,
    rsi_r13_counters_path,
    rsi_r13_gateway_state_dir,
    rsi_r13_gateway_state_path,
    rsi_r13_ledger_path,
    rsi_r13_quota_dir,
    assert_rsi_rv_roots_isolated,  # RSI-R1-RV：全旧族根 + G1/G2/G2.1 互异互斥
    rsi_rv_approvals_dir,
    rsi_rv_counters_path,
    rsi_rv_gateway_state_dir,
    rsi_rv_gateway_state_path,
    rsi_rv_ledger_path,
    rsi_rv_quota_dir,
    assert_rsi_r1n_roots_isolated,  # RSI-R1-N：全旧族根（含 RV）+ 诊断族互异互斥
    rsi_r1n_approvals_dir,
    rsi_r1n_counters_path,
    rsi_r1n_gateway_state_dir,
    rsi_r1n_gateway_state_path,
    rsi_r1n_ledger_path,
    rsi_r1n_quota_dir,
    assert_rsi_s0_roots_isolated,  # RSI-S0：与封存/历史族根互异互斥
    rsi_s0_approvals_dir,
    rsi_s0_counters_path,
    rsi_s0_gateway_state_dir,
    rsi_s0_gateway_state_path,
    rsi_s0_ledger_path,
    rsi_s0_quota_dir,
    assert_rsi_s1_roots_isolated,  # RSI-S1：与封存/历史族根互异互斥
    rsi_s1_approvals_dir,
    rsi_s1_counters_path,
    rsi_s1_gateway_state_dir,
    rsi_s1_gateway_state_path,
    rsi_s1_ledger_path,
    rsi_s1_quota_dir,
    assert_rsi_s2_roots_isolated,  # RSI-S2：与封存/历史族根互异互斥
    rsi_s2_approvals_dir,
    rsi_s2_counters_path,
    rsi_s2_gateway_state_dir,
    rsi_s2_gateway_state_path,
    rsi_s2_ledger_path,
    rsi_s2_quota_dir,
    assert_rsi_s2b_roots_isolated,  # RSI-S2b：与封存/历史族根互异互斥
    rsi_s2b_approvals_dir,
    rsi_s2b_counters_path,
    rsi_s2b_gateway_state_dir,
    rsi_s2b_gateway_state_path,
    rsi_s2b_ledger_path,
    rsi_s2b_quota_dir,
    assert_rsi_s2c_roots_isolated,  # RSI-S2c：与封存/历史族根互异互斥
    rsi_s2c_approvals_dir,
    rsi_s2c_counters_path,
    rsi_s2c_gateway_state_dir,
    rsi_s2c_gateway_state_path,
    rsi_s2c_ledger_path,
    rsi_s2c_quota_dir,
    assert_rsi_s2d_roots_isolated,  # RSI-S2d：与封存/历史族根互异互斥
    rsi_s2d_approvals_dir,
    rsi_s2d_counters_path,
    rsi_s2d_gateway_state_dir,
    rsi_s2d_gateway_state_path,
    rsi_s2d_ledger_path,
    rsi_s2d_quota_dir,
    assert_rsi_s2e_roots_isolated,  # RSI-S2e：与封存/历史族根互异互斥
    rsi_s2e_approvals_dir,
    rsi_s2e_counters_path,
    rsi_s2e_gateway_state_dir,
    rsi_s2e_gateway_state_path,
    rsi_s2e_ledger_path,
    rsi_s2e_quota_dir,
    assert_rsi_s2f_roots_isolated,  # RSI-S2f：与封存/历史族根互异互斥
    rsi_s2f_approvals_dir,
    rsi_s2f_counters_path,
    rsi_s2f_gateway_state_dir,
    rsi_s2f_gateway_state_path,
    rsi_s2f_ledger_path,
    rsi_s2f_quota_dir,
    assert_rsi_s2g_roots_isolated,  # RSI-S2g：流体独立预注册（与 S2e/S2f 互不继承）
    rsi_s2g_approvals_dir,
    rsi_s2g_counters_path,
    rsi_s2g_gateway_state_dir,
    rsi_s2g_gateway_state_path,
    rsi_s2g_ledger_path,
    rsi_s2g_quota_dir,
    assert_rsi_r2_roots_isolated,  # RSI-R2：Track 首次受控自改（新账 2917）
    rsi_r2_approvals_dir,
    rsi_r2_counters_path,
    rsi_r2_gateway_state_dir,
    rsi_r2_gateway_state_path,
    rsi_r2_ledger_path,
    rsi_r2_quota_dir,
    assert_rsi_s2h_roots_isolated,  # RSI-S2h：Track 硬项 + R2' 重开（新账 2918）
    rsi_s2h_approvals_dir,
    rsi_s2h_counters_path,
    rsi_s2h_gateway_state_dir,
    rsi_s2h_gateway_state_path,
    rsi_s2h_ledger_path,
    rsi_s2h_quota_dir,
    assert_rsi_s2i_roots_isolated,  # RSI-S2i：「做更多」工程搭建域重开 R2''（新账 2919）
    rsi_s2i_approvals_dir,
    rsi_s2i_counters_path,
    rsi_s2i_gateway_state_dir,
    rsi_s2i_gateway_state_path,
    rsi_s2i_ledger_path,
    rsi_s2i_quota_dir,
    assert_rsi_s2j_roots_isolated,  # RSI-S2j：多 Stage 战役域重开 R2'''（新账 2920）
    rsi_s2j_approvals_dir,
    rsi_s2j_counters_path,
    rsi_s2j_gateway_state_dir,
    rsi_s2j_gateway_state_path,
    rsi_s2j_ledger_path,
    rsi_s2j_quota_dir,
    assert_rsi_s2b1_roots_isolated,  # RSI-S2-B1：原型任务域首批战役（新账 2921）
    rsi_s2b1_approvals_dir,
    rsi_s2b1_counters_path,
    rsi_s2b1_gateway_state_dir,
    rsi_s2b1_gateway_state_path,
    rsi_s2b1_ledger_path,
    rsi_s2b1_quota_dir,
    assert_rsi_s2b2_roots_isolated,  # RSI-S2-B2：T2 自主研究题域（新账 2922）
    rsi_s2b2_approvals_dir,
    rsi_s2b2_counters_path,
    rsi_s2b2_gateway_state_dir,
    rsi_s2b2_gateway_state_path,
    rsi_s2b2_ledger_path,
    rsi_s2b2_quota_dir,
    assert_rsi_s2c_accum_roots_isolated,  # RSI-S2-C：R3 经验积累判定（新账 2923）
    rsi_s2c_accum_approvals_dir,
    rsi_s2c_accum_counters_path,
    rsi_s2c_accum_gateway_state_dir,
    rsi_s2c_accum_gateway_state_path,
    rsi_s2c_accum_ledger_path,
    rsi_s2c_accum_quota_dir,
    assert_rsi_s2e1_roots_isolated,  # RSI-S2-E1：A 类题隐藏真值校准（新账 2924）
    rsi_s2e1_approvals_dir,
    rsi_s2e1_counters_path,
    rsi_s2e1_gateway_state_dir,
    rsi_s2e1_gateway_state_path,
    rsi_s2e1_ledger_path,
    rsi_s2e1_quota_dir,

    assert_rsi_s2d1_roots_isolated,  # RSI-S2-D1：操作域驾驭层进化（新账 2925）
    rsi_s2d1_approvals_dir,
    rsi_s2d1_counters_path,
    rsi_s2d1_gateway_state_dir,
    rsi_s2d1_gateway_state_path,
    rsi_s2d1_ledger_path,
    rsi_s2d1_quota_dir,
    assert_rsi_s2r1_roots_isolated,  # RSI-S2-R1：Real2Worlds2Real 复现战役（新账 2926）
    rsi_s2r1_approvals_dir,
    rsi_s2r1_counters_path,
    rsi_s2r1_gateway_state_dir,
    rsi_s2r1_gateway_state_path,
    rsi_s2r1_ledger_path,
    rsi_s2r1_quota_dir,

    assert_rsi_s2r2_roots_isolated,  # RSI-S2-R2：Q34 真实采集→物理孪生与保真度基准（新账 2927）
    rsi_s2r2_approvals_dir,
    rsi_s2r2_counters_path,
    rsi_s2r2_gateway_state_dir,
    rsi_s2r2_gateway_state_path,
    rsi_s2r2_ledger_path,
    rsi_s2r2_quota_dir,

    assert_rsi_s2r2b_roots_isolated,  # RSI-S2-R2b：Q34b 失败驱动改进战役（新账 2928）
    rsi_s2r2b_approvals_dir,
    rsi_s2r2b_counters_path,
    rsi_s2r2b_gateway_state_dir,
    rsi_s2r2b_gateway_state_path,
    rsi_s2r2b_ledger_path,
    rsi_s2r2b_quota_dir,

    assert_rsi_s2r2c_roots_isolated,  # RSI-S2-R2c：Q34c 平台期诊断+改进战役（新账 2929）
    rsi_s2r2c_approvals_dir,
    rsi_s2r2c_counters_path,
    rsi_s2r2c_gateway_state_dir,
    rsi_s2r2c_gateway_state_path,
    rsi_s2r2c_ledger_path,
    rsi_s2r2c_quota_dir,
)
from orchestrator.common.validators import validate_batch_id
from orchestrator.gateway.router import (
    GatewayPausedError,
    PauseStateCorruptError,
    _QUOTA_FIELD_RE,  # CR-39：配额正则单一源（router 分类器）
    is_paused,
    redact,
)

# Phase 2 独立新账预算（§6.2：常态 60、全局硬顶 80；2026-10-16 用户自主授权，
# Agent 可按 §6 SOP 自批提顶；触顶是自批提顶而非停工审批）。Phase 1 封存账
# 的 36/48 双门随 29 行终值冻结，不再由本常量表达。
NORMAL_BUDGET = 60       # 常态批准总量
# 2026-10-21 run2 chunk3 守卫三振后用户裁决首次提全局硬顶 80→104（此前四次
# 提顶均只动 task6 单任务顶，全局 60/80 从未动）；run3 信封 ≤14 seq（出生
# 最坏 3×4=12+修复 2），全局 79→≤93/104。NORMAL_BUDGET 60 不动、模型 ID 不动。
# 2026-10-21 run4 第二次提全局硬顶 104→112（第六次提顶批次；用户裁决
# 「接缝加固后 run4」，sentinel 围栏纯文本定界 + n=4→6 工厂规格变更，设计
# 终稿 task6-sentinel-seam-design.md §4/§10.5，票 T6-B9-run4-birth 信封
# 21 = 出生最坏 3×6=18 + 出生后至多 2 轮单补丁修复 + 1 次 kill-9 重放）：
# 全局已用 89（含 seq89 JSON mode 诊断探针 1 发）→ ≤110/112。NORMAL_BUDGET
# 60 不动，4/7/8 三任务顶不动，模型 ID/32768 输出顶不动。
# 2026-10-22 run5 第七次自批（用户裁决②「run5：引擎加大块定向二拆协议」，
# 设计终稿 task6-sentinel-seam-design.md §15.1-G/§15.4-MINOR3）：闭合大块
# 18001–36000 的机器定向二拆是本地纯计算，0 新增调用路径（callcache/缓存键/
# 网关 kwargs 全不动），信封仍 21 = 出生最坏 3×6=18 + 出生后至多 2 轮单补丁
# 修复 + 1 次 kill-9 重放。2026-10-22 账实：ledger 106 行/全局 100 seq
# （61 ok+15 ok=false 为 task6，ok=false 同样烧 seq）→ 100+21=121≤122；
# 打满后全局余量 1。NORMAL_BUDGET 60、4/7/8 三任务顶、模型 ID 不动；
# 票 T6-B10-run5-frag，常量提交先于出票（write_approval used+approved>
# HARD_CAP 硬校验）。
# 2026-10-22 run6 第八次自批（付费 r1，设计终稿 task6-sentinel-seam-design.md
# §15.8.3/LEAD 裁决 4）：G4 活探针实证 run5 终态 human_failure 节点 2026-10-22
# 追加真实学习行 24681e47…（与 ledger seq107 同秒），learning 渲染块指纹漂移
# 致 r1 六缓存键同名必 miss，零付费重放前提证伪——矛盾即结论（硬规则 7），
# kb 面 6/6 逐字节相等、漂移仅 learning 一进一出，禁删学习行/伪造指纹。非模型
# 变更，硬规则 1 不触发，模型 ID 零变更。新票 T6-B10-run6-paid-r1 approved=19
# beyond_normal（最坏信封 6 r1 付费重出+6 r2+6 r3+1 kill-9 重放）。账实
# 113 行/int-seq 107/task6 83（68 ok+15 ok=false）：三门算术 全局
# 107+19=126≤128、task6 83+19=102≤106、批次 0+19=19 恰顶；打满后全局余 2、
# task6 余 4。NORMAL_BUDGET 60、4/7/8 三任务顶不动；常量必须先于出票提交
# （write_approval used+approved>HARD_CAP 硬门）。
# 2026-10-25 run8 第九次自批（修复环 v1.4 首跑，协议 97f6c90 三签 + 探针
# 保真 8b147de；用户当次报备确认「确认启动 run8」）：探针 T6-B12 两实呼后
# 账实 int-seq 122/task6 98；新票 T6-B13-run8 approved=8 beyond_normal
# （镜像 run7 信封：5 coding 轮帽+2 节点重放 miss+1 储备）→ 122+8=130>128
# 越旧顶，须抬顶。全局 122+8=130≤136、task6 98+8=106≤106（恰顶）、批次
# 0+8=8 恰顶。非模型变更、硬规则 1 不触发；NORMAL_BUDGET 60、4/7/8 任务顶
# 不动；常量先于出票提交。
# 2026-10-25 run8 第十次自批（配套全局硬顶史上第五提 136→148；同日第九次
# 后数小时）：T6-B13-run8 实跑烧满——seq123-128 V2 出生 round1 六 chunk
# 全 ok 但组装闸顶层 def/class 重名硬失败（applied=[]，整轮重生），round2
# chunk0/1（seq129/130）后批 8/8 用满且 task6 恰顶 106/106，chunk2 preflight
# 双触顶（reason=task_hard_cap，seq=None blocked 行占批不占实呼），
# GatewayPausedError 原样穿透（cli 设计：不包装成 human_failure，rc=1，
# 线程形状干净 latest=KEEP/ns0=5/writes=1）。续跑语义：resume 重启
# agent_run run_idx=1，callcache 键 r1_round1_chunk0-5 与 r1_round2_chunk0-1
# 指纹命中确定性重放（round1 重名拒绝将复现，0 实呼），新付费自 round2
# chunk2（seq131）起。新票 T6-B14-run8b approved=8 beyond_normal 信封 =
# round2 余 4 chunk + exec 修复至多 2 + kill-9/重放储备 2。三门算术：
# 全局 130+8=138≤148、task6 106+8=114≤118、批次 0+8=8 恰顶；打满后全局
# 余 10、task6 余 4。非模型变更、硬规则 1 不触发；NORMAL_BUDGET 60、
# 4/7/8 三任务顶、32768/600/n=6/温度/种子均不动；常量先于出票提交。
# 2026-10-25 run8c 第十一次自批（配套全局硬顶史上第六提 148→168；同日第十次
# 后约一小时）：T6-B15-run8b2 烧满 4（seq139-142 为 round1 重生 c0-c3——指纹
# 失配之谜：run8b 全命中重放、run8c 同码同检查点却自 c0 起全 miss，所有可见
# 输入（stage/model/extra/召回段 sha/工厂文本）已逐一排除，矛盾三角未破；
# run8c 时代 r1c0-c4 证据与缓存已快照
# anomaly_run8c_round1_repay_20261025T0339Z 作对照件），c4 写 req 后
# preflight 拦（task_hard_cap 118>=118，seq=None 占批不占实呼），
# GatewayPausedError rc=1、线程形状干净。引擎侧已实证：chunked birth 每块
# prompt 经 previous_code="\n".join(codes) 携带前序块提取码（runner.py
# _run_chunked_birth_round），c0 重付后 c1-c4 级联失配由新前块码长度差
# 解释（同索引体积差 c1+241/c2+3464/c3+2883/c4+7989 字节，非单调恰符
# 响应长度波动）；唯 c0 首笔失配根因未明，留 run8d 新旧 req 字节 diff
# 定位。续跑 run8d 双预测：A（隐藏输入已稳定）：c0-c3 命中 run8c 缓存、
# 付 c4+c5 后组装闸裁决；B（再失配）：首笔 c0 付费后即比对快照 diff、
# 停烧票转引擎确定性缺陷修复。信封 18 = round1 收尾 2 + round2/3 整轮
# 重生 ≤12 + 出生后 exec 修复 ≤2 + kill-9/重放储备 ≤2。三门算术：全局
# 142+18=160≤168、task6 118+18=136≤138（打满后余 2）、批次 0+18=18 恰顶。
# 非模型变更、硬规则 1 不触发；NORMAL_BUDGET 60、4/7/8 三任务顶、
# 32768/600/n=6/温度/种子均不动；常量先于出票提交。
# 2026-10-25 run9 烧满后第十二次自批（配套全局硬顶史上第七提 168→176；同日
# 第十一次后数小时）：run8d V2 出生后 exec 死点逐层推进（NameError run_batch
# → transport 拒 round5 → run9：vel 属性→rot 属性→KeyError in_swing，仿真已
# 真跑到 ~400 FPS），T6-B17-run9 approved=5 烧满（seq155-159：r1 tool-call
# 残片 transport 拒、r2-r4 三连 applied、r5 rot→quat applied 后 exec#6 死
# gait 状态机缺键）→ 5 轮帽尽 human_failure rc=3（设计内终态）。信封预扩
# 三轮修复帽 15 = run10/11/12 各 5（V2 在世免重生、evaluate 零视觉实呼，
# 每轮独立票）。三门算术（run10 票出票时点）：全局 159+15=174≤176、
# task6 135+15=150≤152、批次 0+5=5 恰顶；不抬则 run10 第 4 笔即触
# task_used 138>=138 拦。非模型变更、硬规则 1 不触发；NORMAL_BUDGET 60、
# 4/7/8 三任务顶、32768/600/n=6/温度/种子均不动；常量先于出票提交。
# 2026-10-25 run12 烧满后第十三次自批（配套全局硬顶史上第八提 176→190；同日
# 第十二次后约 1 小时）：run10/11/12 三轮修复帽 15 烧满（seq160-174），
# exec 死点 vel→rot→NoneType fr[k]→pd_update _ank/th 逐层推进（run11 起仿真
# 主环真跑 ~376 FPS），T6-B20-run12 5 笔 ledger 全 ok（r3/r4 transport 拒、
# r1/r2/r5 applied）→ 5 轮帽尽 human_failure rc=3（设计内终态）。信封预扩
# 三轮修复帽 15 = run13/14/15 各 5（V2 在世免重生、evaluate 零视觉实呼，
# 每轮独立票）。三门算术（run13 票出票时点）：全局 174+15=189≤190、
# task6 150+15=165≤167、批次 0+5=5 恰顶；不抬则 run13 第 3 笔即触
# task_used 152>=152 拦。非模型变更、硬规则 1 不触发；NORMAL_BUDGET 60、
# 4/7/8 三任务顶、32768/600/n=6/温度/种子均不动；常量先于出票提交。
# 2026-10-25 run15 后第十四次自批（配套全局硬顶史上第九提 190→205；同日
# 第十三次后约 1 小时）：run13/14/15 三轮修复帽烧满（seq175-186，run15 仅
# 2 笔即被卫生预检拦停）。run13 批次产出 normal×3+ice_nominal×3 完整遥测
# 死于 ice_dr set_sol_params；run14 修通后 9 局全落盘+summary/energy_audit/
# innovation 齐全，但遥测序列 400 帧全零退化（_torso_pose 静默返零，5/5
# claim vacuous met，rc=1）；run15 r1 transport 拒、r2 模型写 usercustomize.py
# 引导劫持件（诊断 Genesis teardown 崩 rc=1 方向有价值、手段不可接受），
# exec3 卫生预检（runner §3.6 三 stem）正确拦停，LEAD 核查来源=本轮 r2 补丁
# 后 rename 隔离。task_used=162；run16 票 approved=5 若不抬，第 3 笔写后
# task_used=167 即触 167>=167 拦，且全局 186+5=191>190 同拦。新顶 182：
# 预扩三轮修复帽 15（run16/17/18 各 5），162+15=177≤182（打满后余 5）。
# 2026-10-25 run18 后第十五次自批（配套全局硬顶第十提 205→220；同日
# 第十四次后约 1.7 小时）：run16/17/18 三轮修复帽烧满（seq187-201）。
# 推进轨迹：run16 r2/r3 两补丁应用、9 局 ~135FPS 真跑落盘但物理序列仍
# 全零仅 t 非零（_torso_pose 静默返零未修），末轮死于 plot_slip_comparison
# PIL y1<y0；run17 五轮 applied 全空（V2 未变 100906B），死点同 plot；
# run18 五轮 applied 全空（末轮 hunk 上下文 0 命中误锚 gpu_sampler.py），
# 死点仍 plot_slip_comparison。task_used=177；run19 票 approved=5 若不抬，
# 全局 201+5=206>205 拦、且 run19/20 两轮帽 15 无余量（177+15=192>182）。
# 新顶 220：预扩三轮修复帽 15（run19/20/21 各 5），177+15=192≤220（余 28）。
# 2026-10-25 run21 后第十六次自批（配套全局硬顶第十一提 220→235；同日
# 第十五次后约 1.5 小时）：run19/20/21 三轮修复帽烧满（seq202-216）。
# 推进轨迹：run19 五轮 applied 全空（V2 未变）；run20 r2/r4/r5 三补丁应用
# （V2 89786B）、exec 6 次；run21 r1/r2/r3/r5 四补丁应用（V2 101406B）、
# exec 6 次全 rc=0（批次首次 exit 0），但物理序列仍全零，末轮死于批次
# 结构闸「共 9 条，去重 1 类」（9 局标签各异但物理序列全零 → 退化类）。
# task_used=192；run22 票 approved=5：全局 216+5=221>220 拦（必须抬顶）；
# task6 192+5=197≤197 恰顶但无余量。新顶 235：预扩三轮修复帽 15
# （run22/23/24 各 5），192+15=207≤235（余 28）。非模型变更、硬规则 1
# 不触发；NORMAL_BUDGET 60、4/7/8 三任务顶、32768/600/n=6/温度/种子均
# 不动；常量先于出票提交。
# 2026-10-26 run26 后第十七次自批（配套全局硬顶第十二提 235→250；同日
# 十六次后）：run26 是 Option 2 首次实跑（894aa77），5 轮 req 全含
# 拓扑反馈但模型侧 4/5 轮响应格式劣化，seq230-234 五笔全 ok 烧满修复帽，
# rc=3 human_failure。终态账实 int-seq 234/task6 210。run27 票 T6-B35
# approved=5：234+5=239≤250（余 11）、210+5=215≤227（余 12）、批次
# 0+5=5 恰顶。新顶 250：预扩三轮修复帽 15（run27/28/29 各 5），
# 234+15=249≤250（余 1）、task6 210+15=225≤227（余 2）。非模型变更、
# 硬规则 1 不触发；NORMAL_BUDGET 60、4/7/8 三任务顶、32768/600/n=6/
# 温度/种子均不动；常量先于出票提交。
# 2026-10-26 Task7 Stage1 run2 后第十八次自批（配套全局硬顶第十三提 250→265；
# 同日十七次后）：Task7 B 线首启（攢批71 接线+攢批72 compose 修复）。run1
# 真人 Gate1 批后 5 轮出生爬墙至 robosuite/mujoco 关节类型断言真兼容墙，
# RunSpec 帽尽 human_failure（学习行 42b7de2b）；run2 起飞后 seq242 ok 即
# 触 T7-M1 批次帽 3/3（batch_budget_reached 全局熔断，GatewayPausedError
# rc=1 线程形状干净）。账实 int-seq 242/task7 8（seq235-242 全 ok）。续跑票
# 结构：T7-M2-stage1 macro 3 + T7-C2-stage1 coding 8（已出）＝11 额。
# 三门算术：全局 242+11=253≤265（余 12）、task7 8+11=19≤24（余 5）、
# 批次各自 0+N 恰顶信封。新顶 265/task7 24：为 run2 复飞+后续 stage2/stage3
# 预留打回余量（宏提案打回≤2+出生修复帽 5+run2/3 打回重跑）。非模型变更、
# 硬规则 1 不触发；NORMAL_BUDGET 60、4/6/8 任务顶、32768/600/温度/种子均
# 不动；常量先于出票/恢复提交（write_approval used+approved>HARD_CAP 硬门、
# resume 预算类恢复验新票 beyond_normal）。
# 2026-10-26 run2h 烧满 T7-C3 后第十九次自批（配套全局硬顶第十四提 265→290；
# 同日十八次后）：run2h（T7-C3 coding 7 额）出生循环 5 轮帽尽 human_failure
# （executions=6）。**复盘非 run1 真兼容墙**——run2h 死在 LIBERO API 名墙
# （模型 import benchmark_dict，tour 只导出 get_benchmark_dict()/get_benchmark()），
# 5 轮浪费在猜 API 名+依赖（easydict/gym），从未到 env-sim。真根因＝Stage0
# "compatible" 谎言性遗漏（只验 import libero.libero，未验 OffScreenRenderEnv
# 导入链）。已容器实证：venv 补装 easydict+gym==0.26.2（0 付费，四 pin 零漂移）
# 后 import 三连全绿；并在 stage0_facts_text 注入实测 API 真值段（get_benchmark_dict/
# OffScreenRenderEnv，攢批待提交）供新出生脚本一次写对。run2i 起新线程（旧脚本
# benchmark_dict 错值不可 resume，recycle 态无出生合同模型无从发现改名）需新 Gate1。
# 续跑票结构：T7-M3-stage1 macro 3 + T7-C4-stage1 coding 11（各已出）＝14 额。
# 三门算术：全局 256+14=270≤290（余 20）、task7 22+14=36≤36（余 0）、批次
# 各自 0+N 恰顶信封。新顶 290/task7 36：为 run2i 出生修复帽 5 + Stage1 通过后
# Stage2/3 预留余量。非模型变更、硬规则 1 不触发；NORMAL_BUDGET 60、4/6/8
# 任务顶、32768/600/温度/种子均不动；常量先于出票提交（write_approval
# used+approved>HARD_CAP 硬门）。
HARD_CAP = 450           # 全局先到先停硬门（2026-10-28 第三十七次自批，430→450；
                         # run_5 C6 第三次出生 8 轮帽熔断（T8-C10 13/14 用尽，
                         # seq411–423 全 ok；失败模式已从非流形网格推进到合同 3
                         # 间隙探针哨兵 -1.0 + 合同 6 smoothstep 峰值角速度
                         # 86.54>80 两个测量/数值条款）后用户 AskUserQuestion
                         # 显式裁决「C7合同强化后再战」：攢批104 合同加两条只给
                         # what 的判据（见证量禁哨兵/非物理负值——-1 即测量代码
                         # 缺陷须修测量不调参；角速度按逐帧数值导数峰值判且时间
                         # 设计按峰值留余量），rehang+第四次出生。账实 int-seq
                         # 423，T8-C11 批 20=出生最坏 12（拼装失败重拼）+8 修复
                         # 帽，423+20=443≤450 余 7；规则 2 授权含提总预算；模型
                         # ID 零变更，85%/WJ/D10/RunSpec 8 轮帽不放宽；T8-C10 票
                         # note 自述「再机判熔断即停手报用户」条件由用户本次裁决
                         # 显式解除（仅此一战），本批再机判熔断且未到卡#5 即
                         # 停手报用户、不四提）
                         # —— 2026-10-28 第三十五次自批 406→430 溯源保留：
                         # run_4 卡#4 真人 reject（散件壶根因）后用户 AskUserQuestion
                         # 显式裁决「再授权 run_5（我先出方案）」并书面批准合同 v2
                         # 方案（~/文档/Task8_run5_plan_2026-10-28.md）：run_5 为新
                         # workdir n=6 拆块出生（拼装失败重拼最坏 12）+8 修复帽=20，
                         # 账实 int-seq 397，397+20=417≤430 余 13；T8-C9 批 20；
                         # 规则 2 授权含提总预算；模型 ID 零变更，85%/WJ/D10 不放宽；
                         # 用户二次裁决「批准，按方案执行」授权到真人 Gate2 卡#5，
                         # 卡#5 再 reject 即 D10 终熔，按方案 §5 诚实负结果结案，
                         # 无新裁决不四还。
                         # —— 2026-10-28 第三十三次自批 390→406 溯源保留：
                         # run_4 出生环实测：round1 六块拼装 ast.parse 失败整体
                         # 拒收（0 落盘），round2 六块重拼成功（47KB；新构造性
                         # 合同纯 CPU precheck 在 scene.build 前开火，z_max=
                         # 1.0736 超 1.07 仅 3.6mm，零 GPU 零人眼即给证人值），
                         # round3/4 两修复呼模型误用攢批97 上一 run 参考脚本的
                         # 异架构名当 func= 锚点（0 命中 begin 行1，两连拒）；
                         # 14 呼触 C6 批次帽 batch_budget_reached 熔断，账实 389
                         # 零越界。配套攢批100 现存锚点白名单机器注入；进程重启
                         # 后 run_4 同 workdir 入口已存在→修复模式不重出生；
                         # T8-C7 批 16，389+16=405≤406 余 1；规则 2 授权含提
                         # 总预算；模型 ID 零变更，85%/D10 不放宽）
                         # —— 2026-10-28 第三十二次自批 380→390 溯源保留：
                         # D10 二次熔断后用户 AskUserQuestion 显式裁决「再授权
                         # run_4（换打法）」：账实 int-seq 375，run_4 新 workdir
                         # n=6 出生+8 修复最坏 14，375+14=389≤390 余 1；规则 2
                         # 授权含提总预算；模型 ID 零变更，85%/D10 不放宽）
                         # —— 2026-10-28 第二十八次自批 350→380 溯源保留：
                         # Task8 fluid run8 五轮帽尽（seq330–334）后，攢批95
                         # 修复轮全文可见锁内适配，续窗票 T8-C2 coding 24：
                         # 账实 int-seq 334，最坏全用 334+24=358≤380 余 22。
                         # —— 2026-10-27 第二十七次自批 310→350 溯源保留：
                         # Task8 fluid Stage1 启动 int-seq 308，T8-M1 2+T8-C1 24
                         # 最坏 334≤350。
LEDGER_PHASE = 2         # 台账期：写入批准件/恢复流水的 phase 断言标记
# Phase 1 各任务局部硬上限（封存值，仅作历史并集保留；Task2 14 为 D1 签收）。
PHASE1_TASK_CAPS = {2: 14, 4: 8, 5: 6, 7: 14, 8: 14, 9: 4}
# Phase 2 task 集（§6.2/§6.5 估算初始值）：Task4 标定占 task=4 账套，编号沿用
# Stage 账套避免新增（Phase 2 限 24，覆盖 Phase 1 的 8）。
# Task6 2026-10-20 因 thinking 失控诊断 + V2 出生实呼触顶（task_used=16/16，
# reason=task_hard_cap），依 §6.3 自批 16→24（2026-10-16 用户预算自主授权）。
# Task6 2026-10-20 晚拆块出生生产首验再触顶（task_used=24/24，seq48 块0 实呼
# 成功但冗长产出吃满 16384 output 被截断，round2 preflight 暂停），依同授权
# 自批 24→40；全局 60/80 双门不动（此刻全局已用 48/80），模型 ID 不动
# （提交见同日 chunked 接缝后）。
# Task6 2026-10-21 凌晨 32k 拆块出生再触顶（task_used=40/40，seq64 为 round2
# chunk1 成功实呼 14005 out，round2 chunk2 写 req 后 preflight 拦停
# reason=task_hard_cap、scope=task，0 多发；此时全局 64/80），依同授权自批
# 40→48。最坏信封 7 seq（节点重放 r1：块0/1/2 缓存命中，块3 因 seq62 网关
# 成功但 code 24661>20000 机器拒绝、未入缓存须重付 1；r2 块0/1 命中、
# 块2/3 重付 2；r3 整轮 4）：task6≤47/48、全局≤71/80；控制票 T6-B5
# （8 额 beyond_normal，T6-B4 6 额未引用即废）。全局 60/80 双门、4/7/8
# 三顶、模型 ID 均不动。
# Task6 2026-10-21 晚第四次自批：seq64 第三次提顶（40→48，f918239）后
# run1 出生成功（seq65 仅重付 1），但 seq66/67 修复后轮次耗尽 human_failure
# （模型自写脚本临时 chdir 只读 site-packages/genesis/assets 后裸调
# start_recording 相对路径，编码器首个 scene.step 才惰性开文件撞只读 cwd）；
# 用户裁决①加通用产物路径纪律合同条款后重挂 run_idx=2，依同授权自批 48→56。
# run2 信封：倒带后 run_idx 重算为 1（run 目录重编号，见 rehang runbook），
# callcache 键名仍是 coding_<thread>_r1_round*_chunk*，但指纹含消息体——合同
# 新增第 7 条+骨架两注后全 miss（runner.py L822/L915 语义，安全方向），出生
# 4 块全付；最坏三轮拆块出生全败 3×4=12（现实：出生 4+至多 2 轮单补丁修复=6）；
# task6 已用 43 → ≤55/56；全局 67 → ≤79/80（HARD_CAP 不动）；控制票 T6-B6
# （12 额 beyond_normal，由 LEAD 自批落 quota/approvals/）。60/80 双门、
# 4/7/8 三顶、模型 ID 均不动；口径 32768/20000/n=4 不动。
# Task6 2026-10-21 晚第五次自批（配套全局硬顶史上首提）：run2（T6-B6
# 12 seq 用满，seq68-79）三轮拆块出生 chunk3 全败于 20000 字符守卫
# （code 21256/24514/22293>20000），用户裁决守卫回提 26000（runner.py
# CHUNK_MAX_CODE_CHARS）并重挂 run3；依同授权本任务顶 56→80 配套。run3
# 信封 14 seq（出生最坏 3×4=12+出生后至多 2 轮单补丁修复），task6
# 55→≤69/80；全局硬顶同日首次 80→104（见上 HARD_CAP 溯源）。60 常态门、
# 4/7/8 三顶、模型 ID、n=4、32768 输出顶均不动。
# Task6 2026-10-21 run4 第六次自批（配套全局硬顶史上第二提 104→112）：
# run3 九发出生调用两次完整流非法手写 JSON（22%，失败轴是转义纪律非预算），
# 出生管道改 sentinel 围栏纯文本定界、n=4→6 工厂规格变更（设计 §3，行预算
# 合计 860）。票 T6-B9-run4-birth 信封 21 = 出生最坏 3×6=18 + 出生后至多
# 2 轮单补丁修复 + 1 次 kill-9 重放；task6 已用 65 → ≤86/86（恰顶），
# 全局 89 → ≤110/112。NORMAL_BUDGET 60、4/7/8 三任务顶、模型 ID、
# 32768 输出顶/600s 超时均不动。
# Task6 2026-10-22 run5 第七次自批（配套全局硬顶史上第三提 112→122）：
# run4 三振于出生体积闸（sentinel 围栏通道 11/11 成功，n=6 体积合同 3/3
# 被证伪），run5 引擎对 18001–36000 闭合多行件做本地确定性定向二拆
# （设计 §15；0 新增调用路径），信封仍 21；task6 已用 76（=61 ok+
# 15 ok=false）→ 76+21=97≤98，打满后 task6 余量 1。60 常态门、4/7/8
# 三任务顶、模型 ID、32768/600/n=6 均不动。
# Task6 2026-10-22 run6 第八次自批（配套全局硬顶史上第四提 122→128）：
# G4 实证 run5 终态真实学习行 24681e47… 致 learning 指纹漂移，零付费 r1
# 重放前提证伪（矛盾即结论，硬规则 7；kb 面 6/6 逐字节相等），run6 改为
# 付费 r1（设计 §15.8.3/裁决 4）。新票 T6-B10-run6-paid-r1 approved=19
# beyond_normal（6 r1 付费重出+6 r2+6 r3+1 kill-9 重放）；task6 已用
# 83（=68 ok+15 ok=false）→ 83+19=102≤106，打满后 task6 余量 4；
# 批次 0+19=19 恰顶，全局 107+19=126≤128（余量 2）。非模型变更、模型 ID
# 零变更；NORMAL_BUDGET 60、4/7/8 三任务顶、32768/600/n=6/温度/种子均不动；
# 常量先于出票落地（write_approval 硬门）。
# Task6 2026-10-25 run8 第十次自批（配套全局硬顶第五提 136→148，溯源见上
# HARD_CAP 块）：run8 烧满 T6-B13-run8 后 task6 恰顶 106/106 与批顶同时触
# 拦（round2 chunk2 preflight，reason=task_hard_cap），续跑新票
# T6-B14-run8b approved=8 → 106+8=114≤118（新顶），打满后 task6 余 4。
# Task6 2026-10-25 run8c 第十一次自批（配套全局硬顶第六提 148→168，溯源见
# 上 HARD_CAP 块）：run8c 烧满 T6-B15-run8b2（seq139-142 round1 重生 c0-c3
# 指纹失配重付）后 task6 恰顶 118/118（round1 c4 preflight 拦，
# reason=task_hard_cap），续跑新票 T6-B16-run8d approved=18 →
# 118+18=136≤138（新顶），打满后 task6 余 2。
# Task6 2026-10-25 run9 第十二次自批（配套全局硬顶第七提 168→176，溯源见
# 上 HARD_CAP 块）：run9 烧满 T6-B17-run9（seq155-159 修复环五轮：r1
# transport 拒 + r2/r3/r4/r5 全 applied，exec 死点 vel→rot→in_swing 逐层
# 推进）后 task_used=135；run10 票 approved=5 若不抬，第 4 笔写后
# task_used=138 即触 138>=138 拦，实际只能烧 3 笔。新顶 152：预扩三轮
# 修复帽 15（run10/11/12 各 5），135+15=150≤152（打满后余 2）。
# Task6 2026-10-25 run12 第十三次自批（配套全局硬顶第八提 176→190，溯源见
# 上 HARD_CAP 块）：run10/11/12 三轮修复帽烧满（seq160-174），exec 死点逐层
# 推进——run10 Key in_swing→IndentErr→NameErr→dofs 形状→RigidLink.rot；
# run11 修通 rot/vel 后仿真主环真跑 ~376 FPS，死于 r4 缩进修复 stray return
# None 致采集器 fr[k] TypeError；run12 消除 NoneType 后死点进入 pd_update
# 控制环（_ank→th 未绑定）。task_used=150；run13 票 approved=5 若不抬，第
# 3 笔写后 task_used=152 即触 152>=152 拦。新顶 167：预扩三轮修复帽 15
# （run13/14/15 各 5），150+15=165≤167（打满后余 2）。
# Task6 2026-10-25 run15 第十四次自批（配套全局硬顶第九提 190→205，溯源见
# 上 HARD_CAP 块）：run13/14/15 三轮修复帽烧满（seq175-186）。run13 修通
# pd_update 后 6 局完整遥测落盘、死于 ice_dr set_sol_params；run14 修通
# 后 9 局全落盘+summary/energy_audit/innovation 齐全，但遥测序列 400 帧
# 全零退化（_torso_pose 静默返零，5/5 claim vacuous met，rc=1）；run15
# r1 transport 拒、r2 模型写 usercustomize.py 引导劫持件（诊断方向有价值、
# 手段不可接受），exec3 卫生预检（runner §3.6 三 stem）正确拦停，仅烧
# seq185-186 两笔。LEAD 核查来源=本轮 r2 补丁后 rename 隔离。task_used=
# 162；run16 票 approved=5 若不抬，第 3 笔写后 task_used=167 即触
# 167>=167 拦，且全局 186+5=191>190 同拦。新顶 182：预扩三轮修复帽 15
# （run16/17/18 各 5），162+15=177≤182（打满后余 5）。
# Task6 2026-10-25 run18 第十五次自批（配套全局硬顶第十提 205→220，溯源见
# 上 HARD_CAP 块）：run16/17/18 三轮修复帽烧满（seq187-201）。run16 两补丁
# 应用、9 局 ~135FPS 真跑但物理序列仍全零仅 t 非零，末轮死于
# plot_slip_comparison PIL y1<y0；run17/18 五轮 applied 全空（V2 未变
# 100906B），死点仍 plot_slip_comparison（run18 末轮误锚 gpu_sampler.py）。
# task_used=177；run19 票 approved=5 若不抬，全局 201+5=206>205 拦、且
# run19/20 两轮帽 15 无余量（177+15=192>182）。新顶 197：预扩三轮修复帽 15
# （run19/20/21 各 5），177+15=192≤197（打满后余 5）。
# Task6 2026-10-25 run21 第十六次自批（配套全局硬顶第十一提 220→235，溯源
# 见上 HARD_CAP 块）：run19/20/21 三轮修复帽烧满（seq202-216）。run19 五轮
# applied 全空；run20 三补丁应用（V2 89786B）；run21 四补丁应用（V2
# 101406B）、exec 6 次全 rc=0（批次首次 exit 0），物理序列仍全零，末轮死于
# 批次结构闸「共 9 条，去重 1 类」。task_used=192；run22 票 approved=5：
# task6 192+5=197≤197 恰顶但无余量。新顶 212：预扩三轮修复帽 15
# （run22/23/24 各 5），192+15=207≤212（打满后余 5）。非模型变更、硬规则
# 1 不触发；NORMAL_BUDGET 60、4/7/8 三任务顶、32768/600/n=6/温度/种子均
# 不动；常量先于出票提交。
# Task6 2026-10-26 run26 后第十七次自批（配套全局硬顶第十二提 235→250，
# 溯见上 HARD_CAP 块）：run26 五笔全 ok 烧满修复帽（seq230-234），
# rc=3 human_failure，账实 task6 210。run27 票 approved=5：210+5=215≤227
# （余 12）、批次 0+5=5 恰顶。新顶 227：预扩三轮修复帽 15（run27/28/29
# 各 5），210+15=225≤227（打满后余 2）。非模型变更、硬规则 1 不触发；
# NORMAL_BUDGET 60、4/7/8 三任务顶、32768/600/n=6/温度/种子均不动；
# 常量先于出票提交。
# Task7 2026-10-26 Stage1 run2 后第十八次自批（配套全局硬顶第十三提 250→265，
# 溯见上 HARD_CAP 块）：run1 出生 5 轮帽尽 human_failure、run2 触 T7-M1
# 批次帽熔断；账实 task7 8（seq235-242）。续跑 T7-M2(3)+T7-C2(8)=11：
# 8+11=19≤24（余 5）。新顶 24：run2 复飞+出生修复帽+stage2 预留。非模型
# 变更、硬规则 1 不触发；NORMAL_BUDGET 60、4/6/8 任务顶不动；常量先于
# 出票/恢复提交。
# Task7 2026-10-26 run2h 后第十九次自批（配套全局硬顶第十四提 265→290，
# 溯见上 HARD_CAP 块）：run2h 烧满 T7-C3 后 human_failure，账实 task7 22。
# run2i 新线程票 T7-M3(3)+T7-C4(11)=14：22+14=36≤36（余 0）。新顶 36：
# run2i 出生修复帽 5 + Stage1 通过后 Stage2/3 预留。非模型变更、硬规则 1
# 不触发；NORMAL_BUDGET 60、4/6/8 任务顶不动；常量先于出票提交。
# Task7 2026-10-26 run2j 后第二十次自批（HARD_CAP 290 不动）：run2j（新线程
# t7-libero-stage1-20261026d）出生循环 5 轮帽尽 human_failure（executions=6）。
# 复盘：攢批75/76 注入的 API 真值已生效——模型一次写对 get_benchmark 实例化
# +OffScreenRenderEnv 导入链，**env 墙已过**（降 mujoco 3.1.6 后 ENV_OK+RESET_OK），
# 死因收敛到 3 个 LIBERO env API 用法坑：gym 式 action_space/action_spec 全不
# 存在（动作维=7 硬断言、值域 [-1,1]、step 返回 4 元组）、get_task_init_states
# 入参是 int 索引非任务名、无 env.render()（帧在 obs['agentview_image']
# (128,128,3) uint8）。三坑已 0 补丁容器取证并随攢批77 注入 stage0_facts_text。
# 账实 task7 31（seq235-265：run1/run2h/run2i/run2j 四次出生帽+断流）。run2k
# 新线程票需 1 macro + ≤5 coding，31+6=37>36 恰顶无缓冲，故 task7 36→44（run2k
# 出生帽 5 + Stage1 通过后 Stage2/3 预留）。全局 265+6=271≤290（余 19），HARD_CAP
# 不动。非模型变更、硬规则 1 不触发；NORMAL_BUDGET 60、4/6/8 任务顶不动。
# Task7 2026-10-26 run2k 修复环第二十一次自批（HARD_CAP 290 不动）：run2k 首轮
# 全套产物落地（seq267 一次 coding 写对全部 env API、容器真跑仿真+EGL 渲染五件套）
# → Gate2 真人 reject_with_comments（批注：0/20 成功、夹爪无序抖动、要成功抓取 demo）
# → 图路由回 agent_run 修复环（gate2_rejects=1，human_notes 进修复上下文）。修复轮
# 连遇供应侧断流坏窗（2026-10-26 14:17Z 起 >5h，seq268-277 十连 GatewayError
# incomplete chunked read，router 5 重试阶梯仍死；0 付费 stale-model 探针 400/0.12s
# 证明前门传输活，断流仅在真实流式补全路径——与 run2e A/B 结论一致，非客户端可修）。
# 每次断流死占 1 coding 额（ok=false 也占 seq）。账实 task7 43（T7-M1/M2/M3/M4 macro 8
# + T7-C1..C6 coding 35，其中 C6 已用 5/6）。seq278 将填满 task7 44/44 且 T7-C6 6/6
# 双触顶。故 task7 44→52（修复环续窗缓冲 + Stage1 通过后 Stage2/3 预留）。全局
# 277+…≤290（断流窗内每次 +1，预留 ≤13 格续窗），HARD_CAP 不动。非模型变更、
# 硬规则 1 不触发；NORMAL_BUDGET 60、4/6/8 任务顶不动。
# Task7 2026-10-27 断流坏窗续窗第二十二次自批（HARD_CAP 290 不动）：断流窗
# 14:17Z 起拖过夜（seq268-285 十八连 GatewayError，T7-C5/C6/C7 各 6/6 烧尽 +
# T7-C8 1/2）。账实 int-seq 285/task7 51（T7-C8 末格 r20 在途将填 52/52 双触顶）。
# 全局 285 余 5（290-285），故 task7 52→60 只解锁任务门、全局门仍是真瓶颈：
# 下一批 T7-C9 至多 5（285+5=290 恰顶）。抬顶为窗口拖长留任务门余量，
# 非模型变更、硬规则 1 不触发；NORMAL_BUDGET 60、4/6/8 任务顶不动。
# Task7 2026-10-27 r25 重生修复环第二十五次自批（HARD_CAP 310 不动）：攢批82
# 倒带重生后 r25 round1 一次生出 servo 合同脚本（seq299），round2 整文件重生成
# 撞 32768 输出顶被截断（transport reject），round3 围栏整替修好 BDDL goal 解析
# （大写 On 谓词，seq301 applied）；exec2 跑出 7.3MB 视频后崩（无 results.json）
# → round4 preflight 撞 T7-C11 8/8 批次熔断（preflight_blocked seq=null，
# schema v2 pause 已写）。账实 int-seq 301/task7 67/T7-C11 8/8。续窗票
# T7-C12（coding 8 beyond_normal）：task7 67+8=75≤76、全局 301+8=309≤310。
# 非模型变更、硬规则 1 不触发；NORMAL_BUDGET 60、4/6/8 任务顶不动。
PHASE2_TASK_CAPS = {4: 24, 6: 227, 7: 76, 8: 140}  # 2026-10-28 第三十七次自批 task8 122→140（C7：用户 AskUserQuestion 显式裁决「C7合同强化后再战」，攢批104 哨兵/峰值两条只给 what 的判据 + rehang 第四次出生；账实 task8 115 charged，T8-C11 批 20=出生最坏 12+8 修复帽，115+20=135≤140 余 5；task4/6/7 顶不动）；前值 122 为第三十五次（run_5 合同 v2 单体运动学壶 T8-C9），98 为第三十三次（run_4 C6/C7），82 为第三十二次（攢批99 run_4 换打法），72 为第三十一次（D10 首次还案 run_3），66 为第二十八次（攢批95），40 为第二十七次（Stage1 启动）
# 执行口径：并集，Phase 2 字典对重复 task（4）生效；approve CLI 的 --task
# choices 同样取并集，Phase 1 编号仍可开凭据（全局 60/128 双门：常态门 60
# 始终未动，硬顶 2026-10-21 80→104→112、2026-10-22 112→122→128，见上溯源）。
# M-caps（2026-10-29 评审修单）：命名空间持有的任务帽封成 MappingProxyType，
# 任何原地提顶（TASK_HARD_CAPS[k]=...）立即 TypeError——提顶只能改源码常量
# +注释溯源并随提交走（全仓 grep 已确认零原地突变依赖，身份断言 is 仍成立）。
TASK_HARD_CAPS = types.MappingProxyType({**PHASE1_TASK_CAPS, **PHASE2_TASK_CAPS})
CONSECUTIVE_QUOTA_LIMIT = 3
LOCK_NAME = ".ledger.lock"

# ---- Phase 2.5：D-1 独立新账（task 编号空间与 Phase1/2 碰撞但永不并表） ----
LEDGER_PHASE25 = 25       # phase25 批准件/恢复流水的 phase 断言标记
# 初始估算帽（Plan §11，AC-T0-5）：
#   T3=6 / T5=28 是预注册【科学硬帽】（预算完全自治也不得抬——呼量算术
#   P1≤2/P2≤3/P3≤1 与两墙共享池 28；见 PHASE25_SCIENTIFIC_TASKS）；
#   T9=160 是占位【预算帽】（非科学值，Task 1 方法学 v2 在 G3 前以
#   P50/P90 区间替换）；T10=2 收官机判。
# task 3/5/9/10 与 Phase1/2 编号碰撞（9 在 PHASE1_TASK_CAPS 为 4）：
# 本字典【禁止】并入 TASK_HARD_CAPS，闸门/CLI 一律按 ledger 期各取各字典。
# M-caps：同样封 MappingProxyType（科学帽 3/5 只能经预注册改，见
# PHASE25_SCIENTIFIC_TASKS；运行时原地改一律 TypeError）。
#
# 预注册修订 R1（2026-10-30，用户 AskUserQuestion 逐字裁决「抬帽 28→53
# 后继续」；三签门 lead/verifier/reviewer 独立确认 BLOCKER-1 后放行）：
#   Task 5b（task5b_spec.md 附录 A）是 D-4 裁决追加的【独立第二实验批次】
#   P25-B4(墙A 16)+P25-B5(墙B 9)=25 呼，与 G2 首实验已用 25 呼（B2+B3）
#   共池；原 28 帽（=G2 单实验子帽 16+9+污染储备 3）余量仅 3，B4 第 4 呼
#   即确定性撞门4（task_hard_cap 不可恢复）。新帽 53 = 25 已用 + 25 新批
#   + 3 储备原样（储备仍只供污染重跑，5b 不借调）。这是呼量信封修订，
#   不改动 G2「不成立」结论（硬规则 7）。原始估算出处
#   estimates/interval_t5.json（p90=28 是 G2 单实验信封）历史不动。
PHASE25_TASK_CAPS = types.MappingProxyType({3: 6, 5: 53, 9: 160, 10: 2})
# 科学硬帽任务子集：这些 cap 只能经预注册改，预算自批不含提帽（§0.1/R13；
# 2026-10-30 R1 经用户显式裁决，见上注释与 task5b_spec.md 附录 A）。
PHASE25_SCIENTIFIC_TASKS = frozenset({3, 5})
# 全局兜底硬门 = 四任务帽之和 6+53+160+2=221（R1 前为 6+28+160+2=196；
# T9 帽被方法学值替换后本常量随提顶 SOP 自批调整并留溯源注释）。
PHASE25_HARD_CAP = sum(PHASE25_TASK_CAPS.values())
# Phase 2.5 批次全部自批（2026-10-28 预算完全自治授权），不存在 60→硬顶的
# beyond_normal 分层票：常态门等于硬门，preflight 常态闸永不先于全局硬闸触发，
# 任务帽/批次帽/全局帽三道硬计数门不变。
PHASE25_NORMAL_BUDGET = PHASE25_HARD_CAP

# ---- Phase 2.6：D0-1 独立新账（照 PHASE25 复制，不泛化；两期绝不并表） ----
LEDGER_PHASE26 = 26       # phase26 批准件/恢复流水的 phase 断言标记
# 计划 §6.1 四个非零 Cap：T4=28 / T7=16 / T8=70 / T9=2。
# **不列 Cap=0 的 Task**：preflight 第 4 道闸取 `cap = ns.task_caps.get(task)`，
# 把 0 写进映射会让该任务第一条预检行就撞帽（含 AC-T0-2 的开账行）。0 付费
# 任务由第 2 道闸（批次批准件必须存在）真正兜住。注意 PHASE25_TASK_CAPS 的
# {10: 2} 是先例——0 付费任务也可以有帽；真实规则是「Cap=0 ⇒ 不设帽」。
PHASE26_TASK_CAPS = types.MappingProxyType({4: 56, 7: 16, 8: 70, 9: 2})
# 全案硬熔断（A-14）。**不写成 sum(PHASE26_TASK_CAPS.values())**：本 Phase 的
# 120 原为独立常量，与计划 §6.1 表末行一致（账行 116 + 账外 --validate-models
# 4 = 真实付费 120）。
#
# 锁内适配（2026-11-03，Complete §T4.10）：STOP-4a 用户裁决 **(b) 同墙同帽换
# 预注册再战一次** 授权在**同一批冻结墙、同一组帽、同一模型**上花第二个 28 呼
# 信封（票据 `P26-B1b`，新判据 sha、新目录 `walls/retest_v4/`，明令不得称为
# V3 的「重跑」）。故 task4 帽 28→56 = 两个信封各 28 的**授权上限**之和
# （V3 实花 20、V4 实花 28，合计 48；帽按信封授权相加，**不按实花相加**——
# 按实花相加得 48，等于把两战役尚未花完的额度抹平，会让 V4 在第 21 呼撞帽）。
# 硬帽与正常预算同步 +28：120→148。**只有 Task 4 的帽变了**，7/8/9 三项
# 一字未改；模型与阈值不变（硬规则 1/7 不受影响）。历史 120 的账审口径见
# T4 台账。
PHASE26_HARD_CAP = 148
# 与 PHASE25_NORMAL_BUDGET 同语义，**取与硬帽同值**（不复用四个 Cap 的合计，
# 取合计会让第 5 道闸先于第 3 道凭空多造一道门）。
PHASE26_NORMAL_BUDGET = PHASE26_HARD_CAP

# ---- Phase 2.7：D0-1 独立新账（照 PHASE26 复制，不泛化；三账绝不并表） ----
LEDGER_PHASE27 = 27       # phase27 批准件/恢复流水的 phase 断言标记
# 任务帽按**信封**相加（同 Phase 2.6 T4 的 56=28+28 先例）：
#   Task 4 双墙战役 = 模式 R 回归闸 28 + 模式 N 新标尺 35 = 63
#   Task 6 LIBERO VLA   = 85
# 受账下限 148 = 63 + 85；全局硬帽 178 = 148 + 30 缓冲（BR-6 用户裁决
# 2026-11-03）。**不写成 sum(PHASE27_TASK_CAPS.values())**：148 是受账下限，
# 178 才是硬帽（缓冲不是任务帽的合计）。
PHASE27_TASK_CAPS = types.MappingProxyType({4: 63, 6: 85})
PHASE27_HARD_CAP = 178
# 与 PHASE25/26_NORMAL_BUDGET 同语义，取与硬帽同值（不复用任务帽合计）。
PHASE27_NORMAL_BUDGET = PHASE27_HARD_CAP

# ---- Phase 2.8.1：D0-1 独立新账（照 PHASE27 复制，不泛化；四账绝不并表） ----
LEDGER_PHASE281 = 281     # phase281 批准件/恢复流水的 phase 断言标记
# 用户 2026-11-06 裁决：总预算 90 → **180** =
#   10 呼/Trial × 3 任务（M1/L1/R1）× 2 臂（legacy_v1/agentic_v1）× 3 rep
#   = Pilot rep0 **60** + 确认性 rep{1,2} **120**。
# 每任务帽 **60** = 10 呼 × 2 臂 × 3 rep。三任务帽之和恰为 180，但 HARD_CAP
# 仍按**独立字面量**写（同 PHASE26_HARD_CAP / PHASE27_HARD_CAP 的先例：
# 硬帽不是任务帽的合计，任何一处单方面改动都不该悄悄让另一处跟着变）。
PHASE281_TASK_CAPS = types.MappingProxyType({1: 60, 2: 60, 3: 60})
PHASE281_HARD_CAP = 180
# 与 PHASE25/26/27_NORMAL_BUDGET 同语义，取与硬帽同值（不复用任务帽合计）。
PHASE281_NORMAL_BUDGET = PHASE281_HARD_CAP

# ---- RSI-R0：独立新账（T1，2026-11-08；照 PHASE281 复制，不泛化；六账绝不并表）----
# 期号取 **2900** 而非复用 281（计划 §5.2：新兼容标识，T0 扫描确认与 2/25/26/27/281
# 无冲突后锁定）。它是内部整数标识，对外公开名称是 ``rsi_r0``。
LEDGER_RSI_R0 = 2900
# 任务编号（计划 §7 T0「定义任务ID（协议0、E1、D2、R3）」）：
#   0 = protocol（T5 协议六次）  1 = E 族  2 = D 族  3 = R 族
# 每族帽 = 开发 24 + 验证 2×24 = 72（E/D/R 三族各 72），协议 6，合计恰 222。
RSI_R0_TASK_CAPS = types.MappingProxyType({0: 6, 1: 72, 2: 72, 3: 72})
# 硬帽按**独立字面量**写（同 PHASE26/27/281 先例：硬帽不是任务帽合计，任一处
# 单方面改动都不该悄悄让另一处跟着变）。222 = 6 + 72×3。
RSI_R0_HARD_CAP = 222
# 条件换供重验（≤4 请求）**不**计入本硬帽：它是另一批批准件（计划 §6.1 末两行，
# 总上限 226 含它）。把它压进 222 会让重验悄悄吃掉正式校准额度。
RSI_R0_NORMAL_BUDGET = RSI_R0_HARD_CAP

# ---- RSI-R0.1：独立新账（T0，2026-11-09；计划 §3.1/§6.3；照 RSI-R0 复制，不泛化）----
# 期号取 **2901**（计划 §3.1 建议值；T0 全仓扫描确认 2/25/26/27/281/2900 已占用、
# 2901 无冲突后锁定）。旧 R0 账（2900）自 R0.1 起**封存只读**——其 campaign 根在
# runtime_paths.protected_write_roots() 中，R0.1 的任何写路径都拒绝落进去。
LEDGER_RSI_R01 = 2901
# 任务编号沿用 R0 口径（协议0、E1、D2、R3）；每族帽 = 开发 24 + 验证 2×24 = 72，
# 协议 12，合计恰 228 = 12 + 72×3（计划 §0/§4.1/§6.3）。
RSI_R01_TASK_CAPS = types.MappingProxyType({0: 12, 1: 72, 2: 72, 3: 72})
# 硬帽按**独立字面量**写（同 PHASE26/27/281/RSI_R0 先例：硬帽不是任务帽合计）。
RSI_R01_HARD_CAP = 228
# 条件换供重验（≤4 请求，批次 R01-M0）**不**计入本硬帽：它是独立预准入账套
# （计划 §6.3 唯一时间线），混进 228 会让重验悄悄吃掉正式校准额度。
RSI_R01_NORMAL_BUDGET = RSI_R01_HARD_CAP

# ---- RSI-R0.2：独立新账（T0，2026-11-09；计划 §3.3/§7；照 RSI-R0.1 复制，不泛化）----
# 期号取 **2902**（计划 §3.3 建议值；T0 全仓扫描确认 2/25/26/27/281/2900/2901 已占用、
# 2902 无冲突后锁定）。R0 与 R0.1 两本账自 R0.2 起**封存只读**——两家 campaign 根在
# runtime_paths.rsi_r02_protected_write_roots() 中，R0.2 的任何写路径都拒绝落进去。
LEDGER_RSI_R02 = 2902
# 任务编号沿用 R0/R0.1 口径（协议0、E1、D2、R3）；每族帽 = 开发 24 + 验证 2×24 = 72，
# 协议 **12**（2026-11-10 用户裁决「开新票据重做协议链」后由 8 上调：两条同路径链各
# 4 个必做动作 + 2 个自修余量槽；首跑 G-D FAIL 的根因之一是 4 槽对自修循环零余量），
# 合计 228 = 12 + 72×3。
RSI_R02_TASK_CAPS = types.MappingProxyType({0: 12, 1: 72, 2: 72, 3: 72})
# 硬帽按**独立字面量**写（同 PHASE26/27/281/RSI_R0/RSI_R01 先例：硬帽不是任务帽合计，
# 任一处单方面改动都不该悄悄让另一处跟着变）。228 = 12 + 72×3。
RSI_R02_HARD_CAP = 228
# 条件换供重验**不**计入本硬帽：R0.2 计划未设 R0.1 那样的独立预准入账套（§6.1 明确
# 用两条真链替代换供长上下文证明），故本值等于硬帽，不留账外开口。
RSI_R02_NORMAL_BUDGET = RSI_R02_HARD_CAP

# ---- RSI-R1：独立新账（T0，2026-11-11；Plan §8.1；照 RSI-R0.2 复制，不泛化）----
# 期号取 **2903**（Plan §1 建议的候选值；T0 全仓扫描确认 2/25/26/27/281/2900/
# 2901/2902 已占用、2903 无冲突后锁定）。R0/R0.1/R0.2 三族家族根全部进入 R1 的
# 不可写根集（runtime_paths.rsi_r1_protected_write_roots）。
LEDGER_RSI_R1 = 2903
# R1 的记账单位不再是 R0 家族的「协议/E/D/R 四族」，而是 Plan §8.1 的五条 lane：
#   probe8 / practice16 / study_A48 / study_B48 / repair_reserve24 = 144。
# lane 单一真值在 ``orchestrator/rsi_r1/lanes.py``（零 import 的中性模块），此处
# 只做转出，**不再写第二份字面量表**——AC02 机判比对的就是这两处派生值。
from orchestrator.rsi_r1.lanes import (  # noqa: E402  —— 常量区就近转出，见上
    RSI_R1_HARD_CAP as _RSI_R1_HARD_CAP,
    RSI_R1_NORMAL_BUDGET as _RSI_R1_NORMAL_BUDGET,
    RSI_R1_TASK_CAPS as _RSI_R1_TASK_CAPS,
)

RSI_R1_TASK_CAPS = _RSI_R1_TASK_CAPS
# 硬帽 = 144（Plan §8.1）；每个 lane 帽由 lanes.py 的自洽检查兜底。
RSI_R1_HARD_CAP = _RSI_R1_HARD_CAP
# 正常预算 = 120（不含条件储备 24）；同一自洽检查覆盖。
RSI_R1_NORMAL_BUDGET = _RSI_R1_NORMAL_BUDGET

# ---- RSI-R1.2：独立新账（T0，2026-11-12；RSI-R1.2 Plan §1；照 RSI-R1 复制）----
# 期号取 **2904**（Plan §1 建议的候选值；T0 全仓扫描确认 2/25/26/27/281/2900/
# 2901/2902/2903 已占用、2904 无冲突后锁定）。R1 家族根整棵进入 R1.2 的不可写
# 根集（runtime_paths.rsi_r12_protected_write_roots）。
LEDGER_RSI_R12 = 2904
# R1.2 的记账单位是 Plan §1.1 的四条 lane（**无 repair_reserve**）：
#   probe12 / practice16 / study_A48 / study_B48 = 124。
# lane 单一真值在 ``orchestrator/rsi_r1/profiles.py``（版本化 profile 模块），
# 此处只做转出，**不再写第二份字面量表**——AC04 机判比对的就是这两处派生值。
from orchestrator.rsi_r1.profiles import (  # noqa: E402  —— 常量区就近转出，见上
    RSI_R12_HARD_CAP as _RSI_R12_HARD_CAP,
    RSI_R12_NORMAL_BUDGET as _RSI_R12_NORMAL_BUDGET,
    RSI_R12_TASK_CAPS as _RSI_R12_TASK_CAPS,
)

RSI_R12_TASK_CAPS = _RSI_R12_TASK_CAPS
# 硬帽 = 124（Plan §1.1）；无 repair_reserve ⇒ 正常预算 == 硬帽。
RSI_R12_HARD_CAP = _RSI_R12_HARD_CAP
RSI_R12_NORMAL_BUDGET = _RSI_R12_NORMAL_BUDGET

# ---- RSI-R1.3：独立新账（T0，2026-11-15；期号 2905）----
LEDGER_RSI_R13 = 2905
from orchestrator.rsi_r1.profiles import (  # noqa: E402
    RSI_R13_HARD_CAP as _RSI_R13_HARD_CAP,
    RSI_R13_NORMAL_BUDGET as _RSI_R13_NORMAL_BUDGET,
    RSI_R13_TASK_CAPS as _RSI_R13_TASK_CAPS,
)

RSI_R13_TASK_CAPS = _RSI_R13_TASK_CAPS
RSI_R13_HARD_CAP = _RSI_R13_HARD_CAP
RSI_R13_NORMAL_BUDGET = _RSI_R13_NORMAL_BUDGET

# ---- RSI-R1-RV：独立新账（2026-11-16；期号 2906；单轮 24 POST）----
# T0 全仓扫描确认 2/25/26/27/281/2900/2901/2902/2903/2904/2905 已占用、
# 2906 无冲突后锁定。RV 的记账单位是 Plan §5 的四条 lane：
#   review_calibration 4 / suffix_A 8 / suffix_B 8 / review_final 4 = 24。
# lane 单一真值在 ``orchestrator/rsi_r1/rv_contract.py``，此处只转出。
LEDGER_RSI_RV = 2906
from orchestrator.rsi_r1.rv_contract import (  # noqa: E402
    RV_HARD_CAP as _RV_HARD_CAP,
    RV_TASK_CAPS as _RV_TASK_CAPS,
)

RSI_RV_TASK_CAPS = _RV_TASK_CAPS
RSI_RV_HARD_CAP = _RV_HARD_CAP
RSI_RV_NORMAL_BUDGET = _RV_HARD_CAP

# ---- RSI-R1-N：独立新账（2026-11-17；期号 2907；单轮 132 POST）----
# T0 全仓扫描确认 2/25/26/27/281/2900/2901/2902/2903/2904/2905/2906 已占用、
# 2907 无冲突后锁定。记账单位是 Plan §2.1 的六条 lane：
#   probe 12 / practice 16 / study_A 48 / study_B 48 /
#   review_calibration 4 / review_final 4 = 132。
# lane 单一真值在 ``orchestrator/rsi_r1/profiles.py``，此处只转出。
LEDGER_RSI_R1N = 2907
from orchestrator.rsi_r1.profiles import (  # noqa: E402
    RSI_R1N_HARD_CAP as _RSI_R1N_HARD_CAP,
    RSI_R1N_NORMAL_BUDGET as _RSI_R1N_NORMAL_BUDGET,
    RSI_R1N_TASK_CAPS as _RSI_R1N_TASK_CAPS,
)

RSI_R1N_TASK_CAPS = _RSI_R1N_TASK_CAPS
RSI_R1N_HARD_CAP = _RSI_R1N_HARD_CAP
RSI_R1N_NORMAL_BUDGET = _RSI_R1N_NORMAL_BUDGET

# Task0：quota_pause v2 schema 签收冻结。代码只允许写这 12 个键；扩键/改名
# 必须先取得用户对操作件（$PHASE2_ROOT/quota/quota_pause_schema_v2.signed.json，
# 模板 scripts/milestone2/quota_pause_schema_v2.template.json）的书面签收并
# 升 schema_version。顺序即写件键序（_write_budget_pause 必须与此常量一致）。
QUOTA_PAUSE_SCHEMA_V2_KEYS: tuple[str, ...] = (
    "schema_version", "status", "stage", "reason",
    "paused_at_epoch", "paused_at_iso",
    "resume_at_epoch", "resume_at_iso",
    "scope", "trigger", "resume_ticket", "affected_stages",
)


class QuotaError(RuntimeError):
    """账本/凭据自身错误（区别于 GatewayPausedError 的预算熔断）。"""


class LedgerSequenceError(QuotaError):
    """台账机判失败（AC-T0-7）：整数 seq 跳号/重号、int/null 混列或 ts 非严格 UTC Z。"""


class LedgerDegradedError(QuotaError):
    """G-4：ledger 行追加失败（磁盘满/IO 错误等）——禁止假装记账成功。

    伴随一个独立 .degraded JSON 告警件（原子 0600）落 quota 目录，供人工核查；
    调用方必须把本次调用当失败处理，绝不允许账外放行付费调用。
    """


# 路径统一走 orchestrator.common.runtime_paths（Phase 2 独立新账）。
# phase1_root 由该模块导入再转出，供 normalize 脚本/外部只读使用者取封存账根。
def quota_dir() -> Path:
    # G-7：配额目录统一 0700（已存在且被放宽时同样收敛）。
    return phase2_quota_dir()


def ledger_path() -> Path:
    return phase2_ledger_path()


def counters_path() -> Path:
    return phase2_counters_path()


def approvals_dir() -> Path:
    # G-7：批次凭据目录 0700。
    return phase2_approvals_dir()


# ---- 台账命名空间（Phase 2.5 D-1）：路径/暂停态/caps/预算门整组绑定， ----
# ---- Phase2 与 Phase25 两套实例，task 编号碰撞也绝不串账/并表。       ----

@dataclass(frozen=True)
class _LedgerNamespace:
    """一套账的全部解析点与预算门：QuotaLedger 经本对象间接寻址。

    frozen + 纯函数字段：默认 PHASE2_NAMESPACE 的行为与命名空间化之前逐字节
    一致（路径仍读 SIMPRAXIS_PHASE2_ROOT、暂停态仍读全局 GATEWAY_STATE）；
    PHASE25_NAMESPACE 全部指向 phase25 私目录族（含独立 quota/gateway_state）。
    """

    phase: int
    quota_dir_fn: Callable[[], Path]
    ledger_path_fn: Callable[[], Path]
    counters_path_fn: Callable[[], Path]
    approvals_dir_fn: Callable[[], Path]
    pause_dir_fn: Callable[[], Path]
    pause_path_fn: Callable[[], Path]
    task_caps: Mapping[int, int]
    hard_cap: int
    normal_budget: int

    # ---- Phase 2.7（C-2 收敛）：按期分支的判定收敛为方法，不再十处各打补丁 ----

    def in_sealed_set(self) -> bool:
        """本命名空间是否走「带封存守卫的追加入口」（phase 25/26/27）。

        Phase 2（2）仍走模块级 ``_append_line`` 旧路径——**不是**在绕过守卫：
        它的落点是 ``phase2_ledger_path()``，而封存集里那份 phase2 账只在
        测试把 ``SIMPRAXIS_PHASE2_ROOT`` 指到 tmp 时才与之同路径；生产上
        phase2 早已结案（历史 455 行），2.7 起不会再有 phase2 写入者。
        """
        return self.phase in (LEDGER_PHASE25, LEDGER_PHASE26, LEDGER_PHASE27,
                              LEDGER_PHASE281, LEDGER_RSI_R0, LEDGER_RSI_R01,
                              LEDGER_RSI_R02, LEDGER_RSI_R1, LEDGER_RSI_R12,
                              LEDGER_RSI_R13, LEDGER_RSI_RV,
                              LEDGER_RSI_R1N, LEDGER_RSI_S0,
                              LEDGER_RSI_S1, LEDGER_RSI_S2, LEDGER_RSI_S2B, LEDGER_RSI_S2C,
                              LEDGER_RSI_S2D, LEDGER_RSI_S2E, LEDGER_RSI_S2F, LEDGER_RSI_S2G,
                              LEDGER_RSI_R2, LEDGER_RSI_S2H, LEDGER_RSI_S2I,
                              LEDGER_RSI_S2J, LEDGER_RSI_S2B2,
                              LEDGER_RSI_S2C_ACCUM, LEDGER_RSI_S2E1, LEDGER_RSI_S2D1,
                              LEDGER_RSI_S2R1, LEDGER_RSI_S2R2, LEDGER_RSI_S2R2B)

    def uses_batch_occupancy(self) -> bool:
        """blocked 行是否占批次（2.5 起签收口径：含 seq=null 行）。"""
        return self.phase in (LEDGER_PHASE25, LEDGER_PHASE26, LEDGER_PHASE27,
                              LEDGER_PHASE281, LEDGER_RSI_R0, LEDGER_RSI_R01,
                              LEDGER_RSI_R02, LEDGER_RSI_R1, LEDGER_RSI_R12,
                              LEDGER_RSI_R13, LEDGER_RSI_RV,
                              LEDGER_RSI_R1N, LEDGER_RSI_S0,
                              LEDGER_RSI_S1, LEDGER_RSI_S2, LEDGER_RSI_S2B, LEDGER_RSI_S2C,
                              LEDGER_RSI_S2D, LEDGER_RSI_S2E, LEDGER_RSI_S2F, LEDGER_RSI_S2G,
                              LEDGER_RSI_R2, LEDGER_RSI_S2H, LEDGER_RSI_S2I,
                              LEDGER_RSI_S2J, LEDGER_RSI_S2B2,
                              LEDGER_RSI_S2C_ACCUM, LEDGER_RSI_S2E1, LEDGER_RSI_S2D1,
                              LEDGER_RSI_S2R1, LEDGER_RSI_S2R2, LEDGER_RSI_S2R2B)

    def in_sealed_set_for_read(self) -> bool:
        """读侧严格校验 + 放行开账 selfcheck 行（2.5/2.6/2.7 新账口径）。"""
        return self.phase in (LEDGER_PHASE25, LEDGER_PHASE26, LEDGER_PHASE27,
                              LEDGER_PHASE281, LEDGER_RSI_R0, LEDGER_RSI_R01,
                              LEDGER_RSI_R02, LEDGER_RSI_R1, LEDGER_RSI_R12,
                              LEDGER_RSI_R13, LEDGER_RSI_RV,
                              LEDGER_RSI_R1N, LEDGER_RSI_S0,
                              LEDGER_RSI_S1, LEDGER_RSI_S2, LEDGER_RSI_S2B, LEDGER_RSI_S2C,
                              LEDGER_RSI_S2D, LEDGER_RSI_S2E, LEDGER_RSI_S2F, LEDGER_RSI_S2G,
                              LEDGER_RSI_R2, LEDGER_RSI_S2H, LEDGER_RSI_S2I,
                              LEDGER_RSI_S2J, LEDGER_RSI_S2B2,
                              LEDGER_RSI_S2C_ACCUM, LEDGER_RSI_S2E1, LEDGER_RSI_S2D1,
                              LEDGER_RSI_S2R1, LEDGER_RSI_S2R2, LEDGER_RSI_S2R2B)


PHASE2_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_PHASE,
    quota_dir_fn=quota_dir,
    ledger_path_fn=ledger_path,
    counters_path_fn=counters_path,
    approvals_dir_fn=approvals_dir,
    pause_dir_fn=router_state_dir,
    pause_path_fn=router_state_path,
    task_caps=TASK_HARD_CAPS,
    hard_cap=HARD_CAP,
    normal_budget=NORMAL_BUDGET,
)

PHASE25_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_PHASE25,
    quota_dir_fn=phase25_quota_dir,
    ledger_path_fn=phase25_ledger_path,
    counters_path_fn=phase25_counters_path,
    approvals_dir_fn=phase25_approvals_dir,
    pause_dir_fn=phase25_gateway_state_dir,
    pause_path_fn=phase25_gateway_state_path,
    task_caps=PHASE25_TASK_CAPS,
    hard_cap=PHASE25_HARD_CAP,
    normal_budget=PHASE25_NORMAL_BUDGET,
)

PHASE26_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_PHASE26,
    quota_dir_fn=phase26_quota_dir,
    ledger_path_fn=phase26_ledger_path,
    counters_path_fn=phase26_counters_path,
    approvals_dir_fn=phase26_approvals_dir,
    pause_dir_fn=phase26_gateway_state_dir,
    pause_path_fn=phase26_gateway_state_path,
    task_caps=PHASE26_TASK_CAPS,
    hard_cap=PHASE26_HARD_CAP,
    normal_budget=PHASE26_NORMAL_BUDGET,
)

PHASE27_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_PHASE27,
    quota_dir_fn=phase27_quota_dir,
    ledger_path_fn=phase27_ledger_path,
    counters_path_fn=phase27_counters_path,
    approvals_dir_fn=phase27_approvals_dir,
    pause_dir_fn=phase27_gateway_state_dir,
    pause_path_fn=phase27_gateway_state_path,
    task_caps=PHASE27_TASK_CAPS,
    hard_cap=PHASE27_HARD_CAP,
    normal_budget=PHASE27_NORMAL_BUDGET,
)

PHASE281_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_PHASE281,
    quota_dir_fn=phase281_quota_dir,
    ledger_path_fn=phase281_ledger_path,
    counters_path_fn=phase281_counters_path,
    approvals_dir_fn=phase281_approvals_dir,
    pause_dir_fn=phase281_gateway_state_dir,
    pause_path_fn=phase281_gateway_state_path,
    task_caps=PHASE281_TASK_CAPS,
    hard_cap=PHASE281_HARD_CAP,
    normal_budget=PHASE281_NORMAL_BUDGET,
)



RSI_R0_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_R0,
    quota_dir_fn=rsi_r0_quota_dir,
    ledger_path_fn=rsi_r0_ledger_path,
    counters_path_fn=rsi_r0_counters_path,
    approvals_dir_fn=rsi_r0_approvals_dir,
    pause_dir_fn=rsi_r0_gateway_state_dir,
    pause_path_fn=rsi_r0_gateway_state_path,
    task_caps=RSI_R0_TASK_CAPS,
    hard_cap=RSI_R0_HARD_CAP,
    normal_budget=RSI_R0_NORMAL_BUDGET,
)

RSI_R01_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_R01,
    quota_dir_fn=rsi_r01_quota_dir,
    ledger_path_fn=rsi_r01_ledger_path,
    counters_path_fn=rsi_r01_counters_path,
    approvals_dir_fn=rsi_r01_approvals_dir,
    pause_dir_fn=rsi_r01_gateway_state_dir,
    pause_path_fn=rsi_r01_gateway_state_path,
    task_caps=RSI_R01_TASK_CAPS,
    hard_cap=RSI_R01_HARD_CAP,
    normal_budget=RSI_R01_NORMAL_BUDGET,
)

RSI_R02_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_R02,
    quota_dir_fn=rsi_r02_quota_dir,
    ledger_path_fn=rsi_r02_ledger_path,
    counters_path_fn=rsi_r02_counters_path,
    approvals_dir_fn=rsi_r02_approvals_dir,
    pause_dir_fn=rsi_r02_gateway_state_dir,
    pause_path_fn=rsi_r02_gateway_state_path,
    task_caps=RSI_R02_TASK_CAPS,
    hard_cap=RSI_R02_HARD_CAP,
    normal_budget=RSI_R02_NORMAL_BUDGET,
)

RSI_R1_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_R1,
    quota_dir_fn=rsi_r1_quota_dir,
    ledger_path_fn=rsi_r1_ledger_path,
    counters_path_fn=rsi_r1_counters_path,
    approvals_dir_fn=rsi_r1_approvals_dir,
    pause_dir_fn=rsi_r1_gateway_state_dir,
    pause_path_fn=rsi_r1_gateway_state_path,
    task_caps=RSI_R1_TASK_CAPS,
    hard_cap=RSI_R1_HARD_CAP,
    normal_budget=RSI_R1_NORMAL_BUDGET,
)


RSI_R13_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_R13,
    quota_dir_fn=rsi_r13_quota_dir,
    ledger_path_fn=rsi_r13_ledger_path,
    counters_path_fn=rsi_r13_counters_path,
    approvals_dir_fn=rsi_r13_approvals_dir,
    pause_dir_fn=rsi_r13_gateway_state_dir,
    pause_path_fn=rsi_r13_gateway_state_path,
    task_caps=RSI_R13_TASK_CAPS,
    hard_cap=RSI_R13_HARD_CAP,
    normal_budget=RSI_R13_NORMAL_BUDGET,
)


RSI_R12_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_R12,
    quota_dir_fn=rsi_r12_quota_dir,
    ledger_path_fn=rsi_r12_ledger_path,
    counters_path_fn=rsi_r12_counters_path,
    approvals_dir_fn=rsi_r12_approvals_dir,
    pause_dir_fn=rsi_r12_gateway_state_dir,
    pause_path_fn=rsi_r12_gateway_state_path,
    task_caps=RSI_R12_TASK_CAPS,
    hard_cap=RSI_R12_HARD_CAP,
    normal_budget=RSI_R12_NORMAL_BUDGET,
)


RSI_RV_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_RV,
    quota_dir_fn=rsi_rv_quota_dir,
    ledger_path_fn=rsi_rv_ledger_path,
    counters_path_fn=rsi_rv_counters_path,
    approvals_dir_fn=rsi_rv_approvals_dir,
    pause_dir_fn=rsi_rv_gateway_state_dir,
    pause_path_fn=rsi_rv_gateway_state_path,
    task_caps=RSI_RV_TASK_CAPS,
    hard_cap=RSI_RV_HARD_CAP,
    normal_budget=RSI_RV_NORMAL_BUDGET,
)

RSI_R1N_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_R1N,
    quota_dir_fn=rsi_r1n_quota_dir,
    ledger_path_fn=rsi_r1n_ledger_path,
    counters_path_fn=rsi_r1n_counters_path,
    approvals_dir_fn=rsi_r1n_approvals_dir,
    pause_dir_fn=rsi_r1n_gateway_state_dir,
    pause_path_fn=rsi_r1n_gateway_state_path,
    task_caps=RSI_R1N_TASK_CAPS,
    hard_cap=RSI_R1N_HARD_CAP,
    normal_budget=RSI_R1N_NORMAL_BUDGET,
)


# RSI-S0（2026-11-18）：基座与外环引擎就绪探针账；命名空间 2908（历史 2900–2907 已占用）。
# 预算：硬帽 12 实呼（计划 §6：S0-0…S0-8 零付费；S0-9 四出口探针小付费批次）。
LEDGER_RSI_S0 = 2908
RSI_S0_HARD_CAP = 12
RSI_S0_NORMAL_BUDGET = 12
RSI_S0_TASK_CAPS = types.MappingProxyType({1: 12})  # task 1 = s0_probe 四出口探针

RSI_S0_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S0,
    quota_dir_fn=rsi_s0_quota_dir,
    ledger_path_fn=rsi_s0_ledger_path,
    counters_path_fn=rsi_s0_counters_path,
    approvals_dir_fn=rsi_s0_approvals_dir,
    pause_dir_fn=rsi_s0_gateway_state_dir,
    pause_path_fn=rsi_s0_gateway_state_path,
    task_caps=RSI_S0_TASK_CAPS,
    hard_cap=RSI_S0_HARD_CAP,
    normal_budget=RSI_S0_NORMAL_BUDGET,
)


# RSI-S1（2026-11-18）：最小自主研究闭环账；命名空间 2909（历史 2900–2908 已占用）。
# 预算：硬帽 40 实呼（计划 §6：双审 4 + 审查校准 4 + 探针/冒烟 4 + 修复储备 8 +
# 余量 20）。会话面（headless claude -p 外耗）另立 session_ledger，硬帽 20 会话，
# 两面分列不混算（S0 残尾③）。
LEDGER_RSI_S1 = 2909
RSI_S1_HARD_CAP = 40
RSI_S1_NORMAL_BUDGET = 40
RSI_S1_TASK_CAPS = types.MappingProxyType({
    1: 4,    # s1_probe：探针/冒烟
    2: 8,    # s1_review：审查仪器校准 4 + 正式双审 4
    3: 8,    # s1_repair：修复储备
    4: 20,   # s1_margin：余量
})

RSI_S1_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S1,
    quota_dir_fn=rsi_s1_quota_dir,
    ledger_path_fn=rsi_s1_ledger_path,
    counters_path_fn=rsi_s1_counters_path,
    approvals_dir_fn=rsi_s1_approvals_dir,
    pause_dir_fn=rsi_s1_gateway_state_dir,
    pause_path_fn=rsi_s1_gateway_state_path,
    task_caps=RSI_S1_TASK_CAPS,
    hard_cap=RSI_S1_HARD_CAP,
    normal_budget=RSI_S1_NORMAL_BUDGET,
)


# RSI-S2（2026-11-19）：首轮自改合并战役账；命名空间 2910（历史 2900–2909 已占用）。
# 预算：网关面硬帽 40 实呼（计划 §6：双审 24 + 校准 2 + 探针 2 + 修复储备 8 +
# 余量 4）。会话面（headless claude -p 外耗）另立 session_ledger，硬帽 48 会话
# （proposer 3 + smoke 1 + 12 运行×3 触点 = 36 + diagnose/修复 8），两面分列不混算。
LEDGER_RSI_S2 = 2910
RSI_S2_HARD_CAP = 40
RSI_S2_NORMAL_BUDGET = 40
RSI_S2_TASK_CAPS = types.MappingProxyType({
    1: 0,    # s2_probe：校准 2 呼已计入双审车道（首个批准批误用 task 2）
    # 2026-11-19 仪器重跑处置：双审车道取满硬帽 40。原因逐条留痕——
    # ① 校准 2 呼误记 task 2；② 仪器丢失 2 呼（review/ 缺目录）；
    # ③ 首版审查包缺 δ/proposition 致 12 包重审；④ 降样本至 5 对后仍需 20 呼。
    # 修复储备（8）与余量（4）未使用，划归双审；**硬帽 40 不放宽**。
    2: 40,   # s2_dual_review（含仪器重跑，见上）
    3: 0,    # s2_repair：未使用（划归双审）
    4: 0,    # s2_margin：未使用（划归双审）
})

RSI_S2_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2,
    quota_dir_fn=rsi_s2_quota_dir,
    ledger_path_fn=rsi_s2_ledger_path,
    counters_path_fn=rsi_s2_counters_path,
    approvals_dir_fn=rsi_s2_approvals_dir,
    pause_dir_fn=rsi_s2_gateway_state_dir,
    pause_path_fn=rsi_s2_gateway_state_path,
    task_caps=RSI_S2_TASK_CAPS,
    hard_cap=RSI_S2_HARD_CAP,
    normal_budget=RSI_S2_NORMAL_BUDGET,
)


# RSI-S2b（2026-11-25）：K8 信息面修复 + R1 重验轮账；命名空间 2911。
# 预算：网关面硬帽 40 实呼（双审 4 + 校准 2 + 探针 2 + 修复储备 8 + 余量 24）；
# 会话面硬帽 24（2 研究×3 触点=6 + smoke 1 + 修复触点 2 + 余量 15），双面分列不混算。
LEDGER_RSI_S2B = 2911
RSI_S2B_HARD_CAP = 40
RSI_S2B_NORMAL_BUDGET = 40
RSI_S2B_TASK_CAPS = types.MappingProxyType({
    1: 2,    # s2b_probe：校准探针
    2: 4,    # s2b_dual_review：双审 2 通道 × 2 研究
    3: 8,    # s2b_repair：修复储备（G-REPORT_NC_MISMATCH 修复触点等）
    4: 26,   # s2b_margin：余量
})

RSI_S2B_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2B,
    quota_dir_fn=rsi_s2b_quota_dir,
    ledger_path_fn=rsi_s2b_ledger_path,
    counters_path_fn=rsi_s2b_counters_path,
    approvals_dir_fn=rsi_s2b_approvals_dir,
    pause_dir_fn=rsi_s2b_gateway_state_dir,
    pause_path_fn=rsi_s2b_gateway_state_path,
    task_caps=RSI_S2B_TASK_CAPS,
    hard_cap=RSI_S2B_HARD_CAP,
    normal_budget=RSI_S2B_NORMAL_BUDGET,
)


# RSI-S2c（2026-11-26）：v2 余量调查 + 自主设计度调查账；命名空间 2912。
# 预算：网关面硬帽 44 实呼（双审 24 = 2 通道 × 12 包 + 仪器校准 4 + 修复储备 8 + 余 8）；
# 会话面硬帽 56（P 池 6×3=18 + Q 池 6×5=30 + smoke 1 + 余 7），双面分列不混算。
LEDGER_RSI_S2C = 2912
RSI_S2C_HARD_CAP = 44
RSI_S2C_NORMAL_BUDGET = 44
RSI_S2C_TASK_CAPS = types.MappingProxyType({
    1: 4,    # s2c_calib：审查仪器校准（6 例 + 2 设计类）
    2: 24,   # s2c_dual_review：双审 2 通道 × 12 包（P×6 + Q×6）
    3: 8,    # s2c_repair：修复储备（仪器/重做批）
    4: 8,    # s2c_margin：余量
})

RSI_S2C_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2C,
    quota_dir_fn=rsi_s2c_quota_dir,
    ledger_path_fn=rsi_s2c_ledger_path,
    counters_path_fn=rsi_s2c_counters_path,
    approvals_dir_fn=rsi_s2c_approvals_dir,
    pause_dir_fn=rsi_s2c_gateway_state_dir,
    pause_path_fn=rsi_s2c_gateway_state_path,
    task_caps=RSI_S2C_TASK_CAPS,
    hard_cap=RSI_S2C_HARD_CAP,
    normal_budget=RSI_S2C_NORMAL_BUDGET,
)


# RSI-S2d（2026-11-27）：题面适定化 + v2 基线 + R2；命名空间 2913。
# 预算（沿 S2d Plan §6）：网关面硬帽 96（正控/仪器校准 8 + 基线双审 48 +
# 确认双审 28 + 余 8）；会话面硬帽 170（走独立 session_ledger，双面分列不混算）。
# **2026-11-28 LOCK rev6 提帽（用户逐字授权「我要开R2，授权你提帽」）**：
# 网关硬帽 80→96、task3 16→28（确认双审 2×12 需 24 + 余 4）；会话帽 104→170
# （基线+修复轮已耗 43 会话，确认 12 实例两臂约需 72，проposer ~3，留失败余量）。
# 提帽在 R2 主战役**启动之前**完成并重签 LOCK（非战役中静默透帽）。
LEDGER_RSI_S2D = 2913
RSI_S2D_HARD_CAP = 112
RSI_S2D_NORMAL_BUDGET = 112
RSI_S2D_TASK_CAPS = types.MappingProxyType({
    1: 8,    # s2d_calib：正控审查校准 + 仪器
    2: 48,   # s2d_baseline_review：基线双审 2 通道 × 6 包
    3: 40,   # s2d_confirm_review：确认双审 2×12 需 24；rev9 另留 12 供供应商 400 重试
    4: 8,    # s2d_margin：余量
})

RSI_S2D_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2D,
    quota_dir_fn=rsi_s2d_quota_dir,
    ledger_path_fn=rsi_s2d_ledger_path,
    counters_path_fn=rsi_s2d_counters_path,
    approvals_dir_fn=rsi_s2d_approvals_dir,
    pause_dir_fn=rsi_s2d_gateway_state_dir,
    pause_path_fn=rsi_s2d_gateway_state_path,
    task_caps=RSI_S2D_TASK_CAPS,
    hard_cap=RSI_S2D_HARD_CAP,
    normal_budget=RSI_S2D_NORMAL_BUDGET,
)


# RSI-S2e（2026-11-29）：Track 任务域准入与首批自主实跑；命名空间 2914。
# 预算（S2e Plan §6 初值，阶段 1 实测后定稿写入战役面 LOCK）：
# 网关面硬帽 40（仪器校准/正负控 8 + 交付件双审 16 + 修复储备 8 + 余 8）；
# 会话面硬帽 150（每项含修复 ≤20 工作会话；走独立 session_ledger，双面分列不混算）。
LEDGER_RSI_S2E = 2914
RSI_S2E_HARD_CAP = 40
RSI_S2E_NORMAL_BUDGET = 40
RSI_S2E_TASK_CAPS = types.MappingProxyType({
    1: 8,    # track_calib：审查仪器校准 + 真实形状正/负控
    2: 16,   # track_review：交付件双审 2 通道 × 2 项 × 2 轮
    3: 8,    # track_repair：仪器/重做批
    4: 8,    # track_margin：余量
})

# RSI-S2f（2026-11-30）：触觉补证 → Track 扩基线 → R2 准入门；命名空间 2915。
# 预算（S2f Plan §6，LOCK 时定稿，战役中不上调）：
# 网关面 48 = 触觉 8 + 软体 4 + RoboCasa 8 + 孪生 4 + R2 预留 24；
# 会话面 128 = 12 + 10 + 30 + 10 + 66。预留不用即封存。
LEDGER_RSI_S2F = 2915
RSI_S2F_HARD_CAP = 48
RSI_S2F_NORMAL_BUDGET = 48
RSI_S2F_TASK_CAPS = types.MappingProxyType({
    1: 8,    # s2f_tactile：触觉补证 + 一次复审
    2: 4,    # s2f_soft：软体问答/审查/修复
    3: 8,    # s2f_robocasa：工程复现与诊断
    4: 6,    # s2f_twin：孪生问答/审查/修复；rev3 一次性 +2（仪器修复后补审，见
             # quota/approvals/s2f-t2-4-review-retry.json；全局硬帽 48 不动）
    5: 24,   # s2f_r2_reserved：仅 R2-READINESS 放行后使用
    6: 8,    # s2f_t12_fresh（rev4）：T1-2 既有包 fresh actor 复跑 + 一次双审
})

RSI_S2F_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2F,
    quota_dir_fn=rsi_s2f_quota_dir,
    ledger_path_fn=rsi_s2f_ledger_path,
    counters_path_fn=rsi_s2f_counters_path,
    approvals_dir_fn=rsi_s2f_approvals_dir,
    pause_dir_fn=rsi_s2f_gateway_state_dir,
    pause_path_fn=rsi_s2f_gateway_state_path,
    task_caps=RSI_S2F_TASK_CAPS,
    hard_cap=RSI_S2F_HARD_CAP,
    normal_budget=RSI_S2F_NORMAL_BUDGET,
)

#: RSI-S2g：T2-5 流体**独立新预注册**（2026-12-01）。与 S2e/S2f 互不继承：
#: 新实例（溃坝液柱冲刚性桨）、新对照（无流体 + 假载荷）、新判据、新预算、新停止条件；
#: Task8 的 85% 入杯率目标与 8 轮修复帽不进入本战役。
LEDGER_RSI_S2G = 2916
RSI_S2G_HARD_CAP = 24
RSI_S2G_NORMAL_BUDGET = 24
RSI_S2G_TASK_CAPS = types.MappingProxyType({
    # design 2026-12-01 裁决：零 LLM 物理段的网关帽为 **0**——纯物理不需要网关；
    # 网关只用于审查校准、双审与补审，合计 24。
    1: 0,    # s2g_fluid：宿主零 LLM 物理段（不给网关额度）
    2: 16,   # s2g_review：双通道审查（含一次复审上限）
    3: 8,    # s2g_repair：仪器修复后补审（仅仪器缺陷，不用于科学翻案）
})


RSI_S2G_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2G,
    quota_dir_fn=rsi_s2g_quota_dir,
    ledger_path_fn=rsi_s2g_ledger_path,
    counters_path_fn=rsi_s2g_counters_path,
    approvals_dir_fn=rsi_s2g_approvals_dir,
    pause_dir_fn=rsi_s2g_gateway_state_dir,
    pause_path_fn=rsi_s2g_gateway_state_path,
    task_caps=RSI_S2G_TASK_CAPS,
    hard_cap=RSI_S2G_HARD_CAP,
    normal_budget=RSI_S2G_NORMAL_BUDGET,
)

#: RSI-R2：Track 任务域首次受控自改（2026-12-01，R2 Track Plan §6）。
#: 与 S2e/S2f/S2g 互不继承：D/H 两集、基线测量、proposer、配对确认各有独立段，
#: 未用额度不挪用；战役中不上调硬帽。
#: 会话面（SessionLedger，非本账）：基线 60 / proposer 12 / H 集 96 = 168。
LEDGER_RSI_R2 = 2917
RSI_R2_HARD_CAP = 72
RSI_R2_NORMAL_BUDGET = 72
RSI_R2_TASK_CAPS = types.MappingProxyType({
    # 2026-12-02 用户裁决：仪器修复后需 rev9 全量复审，从尚未使用的 proposer/confirm
    # 额度划拨 10 次到基线复审（硬帽 72 不变）：34 + 0 + 38 = 72。
    1: 34,   # r2_baseline：D 集首次尝试、当前协议内修复、复跑、基线双审（含复审）
    2: 0,    # r2_propose：本轮未使用（若开出 HEADROOM 需另行裁决）
    3: 38,   # r2_confirm：H 集两臂、双审、独立复跑（划出 2 次）
})

RSI_R2_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_R2,
    quota_dir_fn=rsi_r2_quota_dir,
    ledger_path_fn=rsi_r2_ledger_path,
    counters_path_fn=rsi_r2_counters_path,
    approvals_dir_fn=rsi_r2_approvals_dir,
    pause_dir_fn=rsi_r2_gateway_state_dir,
    pause_path_fn=rsi_r2_gateway_state_path,
    task_caps=RSI_R2_TASK_CAPS,
    hard_cap=RSI_R2_HARD_CAP,
    normal_budget=RSI_R2_NORMAL_BUDGET,
)

#: RSI-S2h：S2 阶段收尾轮——Track 硬项战役 + R2' 更难域重开（2026-12-02，
#: RSI_S2h_Plan_detailed.md §5）。与 S2e/S2f/S2g/R2 四本 Track 账**互不继承**：
#: 新任务域、新 D' 集、新预注册、新预算、新停止条件；未用额度不挪用。
#: 预算两级口径（2026-12-03 design 裁）：**战役硬帽（网关 92 / 会话 210）战役中
#: 不上调**；**任务级分配帽是硬帽内的分配机制**，按需调整须走完整 LOCK 变更链
#: （commit→rebuild→双通道→design 签），每次调整带用量论证入档。段帽见计划 §5：
#: 阶段 0 0/2、T2-4 8/16、RoboCasa 8/16、IsaacLab 10/24、D'+预注册 2/4、
#: R2' 基线 24/60、5b proposer 8/12、5b 确认 32/76。
#: 会话面（SessionLedger，非本账）：210。
LEDGER_RSI_S2H = 2918
RSI_S2H_HARD_CAP = 92
RSI_S2H_NORMAL_BUDGET = 92
RSI_S2H_TASK_CAPS = types.MappingProxyType({
    1: 0,    # s2h_prep：阶段 0 前置与 KB 写回（零 LLM，不给网关额度）
    2: 8,    # s2h_twin：阶段 1 T2-4 孪生降档重设计（actor + 双审）
    3: 8,    # s2h_robocasa：阶段 2 T1-5 RoboCasa（安装攻关 + 任务 + 双审）
    4: 10,   # s2h_isaaclab：阶段 3 T1-6 IsaacLab（磁盘门后）
    5: 2,    # s2h_dprime：阶段 4 D' 集构造 + R2' 预注册（宿主侧为主）
    6: 44,   # s2h_baseline：阶段 5 R2' 基线（2026-12-03 design 裁 24→44）
             # 当前全局实花 30/92；task6 已用 24、分配帽 44（+rev17 双审 10 +复评余量 10）；
             # 全局预计 40/92。分配帽可超额认购：总花费由全局硬帽 92 经 preflight 强制。
    7: 8,    # s2h_propose：阶段 5b proposer 预留（有余量才用）
    8: 32,   # s2h_confirm：阶段 5b 配对确认预留（有余量才用）
})

RSI_S2H_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2H,
    quota_dir_fn=rsi_s2h_quota_dir,
    ledger_path_fn=rsi_s2h_ledger_path,
    counters_path_fn=rsi_s2h_counters_path,
    approvals_dir_fn=rsi_s2h_approvals_dir,
    pause_dir_fn=rsi_s2h_gateway_state_dir,
    pause_path_fn=rsi_s2h_gateway_state_path,
    task_caps=RSI_S2H_TASK_CAPS,
    hard_cap=RSI_S2H_HARD_CAP,
    normal_budget=RSI_S2H_NORMAL_BUDGET,
)


#: RSI-S2i：「做更多」工程搭建域重开 R2''（2026-12-03，RSI_S2i_Plan_detailed.md §5）。
#: 与 S2h（2918）及 S2e/S2f/S2g/R2 四本 Track 账**互不继承**：新 D'' 集、新预注册、
#: 新预算、新停止条件；未用额度不挪用。预算两级口径（沿 S2h rev18）：
#: **战役硬帽（网关 100 / 会话 260）战役中不上调**；任务级分配帽是硬帽内的分配机制，
#: 按 S2h 教训一次给余量（预算基线+一轮复评+blocked 余量），分配帽之和可超额认购，
#: 总花费由全局硬帽 100 经 preflight 强制。计划 §5 段基线：阶段 0 2/4、D'' 4/8、
#: LOCK 2/4、基线 40/120、判定 0/0、5b proposer 12/24、5b 确认 40/100。
#: 会话面（SessionLedger，非本账）：260。
LEDGER_RSI_S2I = 2919
RSI_S2I_HARD_CAP = 100
RSI_S2I_NORMAL_BUDGET = 100
RSI_S2I_TASK_CAPS = types.MappingProxyType({
    1: 4,    # s2i_prep：阶段 0 前置（成本计量验证实验小呼 + 准入四项；计划基线 2 +余量）
    2: 8,    # s2i_dprime：阶段 1 D'' 集构造 + 四闸预检 + 预注册（宿主侧为主；基线 4 +复评余量）
    3: 4,    # s2i_lock：阶段 2 R2''-BASELINE-LOCK（预注册 + 双通道评审；基线 2 +一次复评）
    4: 48,   # s2i_baseline：阶段 3 基线（5 项×多会话 + 双审；计划基线 40 +一轮复评 +blocked 余量）
    5: 0,    # s2i_judge：阶段 4 READINESS 机判（零 LLM，不给网关额度）
    6: 12,   # s2i_propose：阶段 5b proposer 预留（有余量才用）
    7: 40,   # s2i_confirm：阶段 5b 配对确认预留（有余量才用）
})

RSI_S2I_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2I,
    quota_dir_fn=rsi_s2i_quota_dir,
    ledger_path_fn=rsi_s2i_ledger_path,
    counters_path_fn=rsi_s2i_counters_path,
    approvals_dir_fn=rsi_s2i_approvals_dir,
    pause_dir_fn=rsi_s2i_gateway_state_dir,
    pause_path_fn=rsi_s2i_gateway_state_path,
    task_caps=RSI_S2I_TASK_CAPS,
    hard_cap=RSI_S2I_HARD_CAP,
    normal_budget=RSI_S2I_NORMAL_BUDGET,
)


#: RSI-S2j：多 Stage 战役域重开 R2'''（2026-12-04，RSI_S2j_Plan_detailed.md §5）。
#: 与 S2h（2918）/S2i（2919）及全部历史账**互不继承**：新 D''' 战役集、新预注册、
#: 新预算、新停止条件；未用额度不挪用。预算口径沿 S2i：**战役硬帽（网关 100 /
#: 会话 294）战役中不上调**；任务级分配帽是硬帽内的分配机制，之和恰为 100
#: （阶段 0 4 + 阶段 1 2 + 阶段 2 2 + 阶段 3 40 + 判定 0 + 5b proposer 12 +
#: 5b confirm 40）。5b 预留未用即封存。
#: 会话面（SessionLedger，非本账）：294。
LEDGER_RSI_S2J = 2920
RSI_S2J_HARD_CAP = 100
RSI_S2J_NORMAL_BUDGET = 100
RSI_S2J_TASK_CAPS = types.MappingProxyType({
    1: 4,    # s2j_prep：阶段 0 前置（账套 + H_k 战役化接线 + 准入 + 平台表征；计划 4/10）
    2: 2,    # s2j_dprime：阶段 1 D''' 构造 + 四闸×阶段级预检（计划 2/6）
    3: 2,    # s2j_lock：阶段 2 R2'''-BASELINE-LOCK（两通道评审；计划 2/4）
    4: 40,   # s2j_baseline：阶段 3 五战役 × K 链（计划 40/150）
    5: 0,    # s2j_judge：阶段 4 READINESS 机判（零 LLM，不给网关额度）
    6: 12,   # s2j_propose：阶段 5b proposer 预留（有余量才用；计划 12/24）
    7: 40,   # s2j_confirm：阶段 5b 配对确认预留（有余量才用；计划 40/100）
})

RSI_S2J_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2J,
    quota_dir_fn=rsi_s2j_quota_dir,
    ledger_path_fn=rsi_s2j_ledger_path,
    counters_path_fn=rsi_s2j_counters_path,
    approvals_dir_fn=rsi_s2j_approvals_dir,
    pause_dir_fn=rsi_s2j_gateway_state_dir,
    pause_path_fn=rsi_s2j_gateway_state_path,
    task_caps=RSI_S2J_TASK_CAPS,
    hard_cap=RSI_S2J_HARD_CAP,
    normal_budget=RSI_S2J_NORMAL_BUDGET,
)

#: RSI-S2-B1（原型任务域首批战役；新账 2921）。与 S2j（2920）及全部历史账
#: **互不继承**：新 D 集、新预注册、新预算、新停止条件；未用额度不挪用。
#: 硬帽（网关 152 / 会话 380）战役中不上调；任务级分配帽之和恰为 152
#: （阶段 0 4 + 阶段 1 校准 30 + 阶段 2 2 + 阶段 3 LOCK 2 + 阶段 4 基线 60 +
#: 5b proposer 12 + 5b confirm 40）。5b 预留未用即封存。
#: 会话面（SessionLedger，非本账）：380。
LEDGER_RSI_S2B1 = 2921
RSI_S2B1_HARD_CAP = 152
RSI_S2B1_NORMAL_BUDGET = 152
RSI_S2B1_TASK_CAPS = types.MappingProxyType({
    1: 4,    # s2b1_prep：阶段 0 前置（账套 + 验收四层代码 + 触点设计 + 准入；计划 4/10）
    2: 30,   # s2b1_calibrate：阶段 1 两链校准跑（计划 30/60）
    3: 4,    # s2b1_dset：阶段 2 D 集定稿 + 四闸预检（计划 4/10）
    4: 2,    # s2b1_lock：阶段 3 R2-B1-BASELINE-LOCK（两通道评审；计划 2/6）
    5: 60,   # s2b1_baseline：阶段 4 五任务 × pattern-1→2 全流程（计划 60/170）
    6: 12,   # s2b1_propose：阶段 5b proposer 预留（有余量才用；计划 12/24）
    7: 40,   # s2b1_confirm：阶段 5b 配对确认预留（有余量才用；计划 40/100）
})

RSI_S2B1_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2B1,
    quota_dir_fn=rsi_s2b1_quota_dir,
    ledger_path_fn=rsi_s2b1_ledger_path,
    counters_path_fn=rsi_s2b1_counters_path,
    approvals_dir_fn=rsi_s2b1_approvals_dir,
    pause_dir_fn=rsi_s2b1_gateway_state_dir,
    pause_path_fn=rsi_s2b1_gateway_state_path,
    task_caps=RSI_S2B1_TASK_CAPS,
    hard_cap=RSI_S2B1_HARD_CAP,
    normal_budget=RSI_S2B1_NORMAL_BUDGET,
)


# ---------------------------------------------------------------------------
# RSI-S2-B2（T2 自主研究题域；新账 2922）。硬帽 150 网关实呼 + 386 会话面
# （计划 §5：150/386，含 5b 预留 12+40/24+100，未用封存、不上调）。
# ---------------------------------------------------------------------------
LEDGER_RSI_S2B2 = 2922
RSI_S2B2_HARD_CAP = 150
RSI_S2B2_NORMAL_BUDGET = 150
RSI_S2B2_TASK_CAPS = types.MappingProxyType({
    1: 2,    # s2b2_prep：阶段 0 前置（题库同步 + 验证面 + 账套 + 触点 + 效率三项；计划 2/6）
    2: 30,   # s2b2_calibrate：阶段 1 六题抽样校准跑（计划 30/70）
    3: 4,    # s2b2_dset：阶段 2 D 集定稿 + 四闸预检（计划 4/10）
    4: 2,    # s2b2_lock：阶段 3 R2-B2-BASELINE-LOCK（两通道评审；计划 2/6）
    5: 60,   # s2b2_baseline：阶段 4 D 集 ≥5 × A–D 全流程（计划 60/170）
    6: 12,   # s2b2_propose：阶段 5b proposer 预留（有余量才用；计划 12/24）
    7: 40,   # s2b2_confirm：阶段 5b 配对确认预留（有余量才用；计划 40/100）
})

RSI_S2B2_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2B2,
    quota_dir_fn=rsi_s2b2_quota_dir,
    ledger_path_fn=rsi_s2b2_ledger_path,
    counters_path_fn=rsi_s2b2_counters_path,
    approvals_dir_fn=rsi_s2b2_approvals_dir,
    pause_dir_fn=rsi_s2b2_gateway_state_dir,
    pause_path_fn=rsi_s2b2_gateway_state_path,
    task_caps=RSI_S2B2_TASK_CAPS,
    hard_cap=RSI_S2B2_HARD_CAP,
    normal_budget=RSI_S2B2_NORMAL_BUDGET,
)


# RSI-S2-C（2026-12-13，路线图第二版 R3 经验积累判定；新账 2923）。
# 锁内适配：计划以 ``QuotaLedger.rsi_s2c()``/根 ``rsi_s2c`` 命名，但该标识符
# 已被历史 S2c（2912）占用；本战役用 ``rsi_s2c_accum``（2923，独立根）。
# 预算（计划 §6）：网关面硬帽 60（阶段 0 LOCK 双通道 8 + 阶段 1/2 裁决储备 2
# + 阶段 3 盲评 2 通道 × 14 包 28 + 修复储备 8 + 余 6 = 60）；会话面 28 走
# 独立 SessionLedger，双面分列不混算；actor 会话为供应商面外耗，如实登记。
LEDGER_RSI_S2C_ACCUM = 2923
RSI_S2C_ACCUM_HARD_CAP = 60
RSI_S2C_ACCUM_NORMAL_BUDGET = 60
RSI_S2C_ACCUM_TASK_CAPS = types.MappingProxyType({
    1: 8,    # s2c_accum_prep：阶段 0 预注册 LOCK 双通道评审
    2: 2,    # s2c_accum_judge：阶段 1/2 中途归因裁决储备
    3: 36,   # s2c_accum_review：阶段 3 双通道盲评 28 + 修复/重审 8
    4: 8,    # s2c_accum_reserve：污染/仪器缺陷后重测
    5: 6,    # s2c_accum_margin：余量
})

RSI_S2C_ACCUM_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2C_ACCUM,
    quota_dir_fn=rsi_s2c_accum_quota_dir,
    ledger_path_fn=rsi_s2c_accum_ledger_path,
    counters_path_fn=rsi_s2c_accum_counters_path,
    approvals_dir_fn=rsi_s2c_accum_approvals_dir,
    pause_dir_fn=rsi_s2c_accum_gateway_state_dir,
    pause_path_fn=rsi_s2c_accum_gateway_state_path,
    task_caps=RSI_S2C_ACCUM_TASK_CAPS,
    hard_cap=RSI_S2C_ACCUM_HARD_CAP,
    normal_budget=RSI_S2C_ACCUM_NORMAL_BUDGET,
)


# RSI-S2-E1（2026-12-16，A 类题隐藏真值校准；新账 2924）。
# 计划 §3.0/§4/§6：网关面硬帽 60（阶段 0 预注册/评审 8 + 中途裁决储备 2 +
# 阶段 2 双通道盲评 36 + 重测储备 8 + 余量 6 = 60）；会话面 24（主用 16 +
# 续跑储备 4 + 上限余量 4；actor SessionLedger 硬帽 18，评审会话预算 6，
# 合计 24）双面分列不混算。命名先查重：2924 未占用。
LEDGER_RSI_S2E1 = 2924
RSI_S2E1_HARD_CAP = 60
RSI_S2E1_NORMAL_BUDGET = 60
RSI_S2E1_TASK_CAPS = types.MappingProxyType({
    1: 8,    # s2e1_prep：阶段 0 预注册 LOCK 双通道评审与仪器自检
    2: 2,    # s2e1_judge：阶段 1/2 中途归因裁决储备
    3: 36,   # s2e1_review：阶段 2 双通道盲评（8 包×2 通道）+ 修复/重审
    4: 8,    # s2e1_reserve：污染/仪器缺陷后重测
    5: 6,    # s2e1_margin：余量
})

RSI_S2E1_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2E1,
    quota_dir_fn=rsi_s2e1_quota_dir,
    ledger_path_fn=rsi_s2e1_ledger_path,
    counters_path_fn=rsi_s2e1_counters_path,
    approvals_dir_fn=rsi_s2e1_approvals_dir,
    pause_dir_fn=rsi_s2e1_gateway_state_dir,
    pause_path_fn=rsi_s2e1_gateway_state_path,
    task_caps=RSI_S2E1_TASK_CAPS,
    hard_cap=RSI_S2E1_HARD_CAP,
    normal_budget=RSI_S2E1_NORMAL_BUDGET,
)


# RSI-S2-D1（2026-12-16，操作域驾驭层进化；新账 2925）。
# 计划 §3.0-0.1/§6：网关面硬帽 60、会话面 24（主用 18 + 余量 6）。任务帽
# 按「阶段/门」分列，和=60；命名先查重：2925 未占用。
LEDGER_RSI_S2D1 = 2925
RSI_S2D1_HARD_CAP = 60
RSI_S2D1_NORMAL_BUDGET = 60
RSI_S2D1_TASK_CAPS = types.MappingProxyType({
    1: 8,    # s2d1_prep：阶段 0 LOCK 双通道评审与仪器自检
    2: 2,    # s2d1_judge：盲分类分歧/中途归因裁决储备
    3: 36,   # s2d1_review：阶段 1 盲分类双通道 + 阶段 2/3 评审与修复
    4: 8,    # s2d1_reserve：污染/仪器缺陷后重测
    5: 6,    # s2d1_margin：余量
})

# RSI-S2-R1（2026-12-17，track_2 Q33 Real2Worlds2Real 复现战役；新账 2926）。
# 计划 §3.0-0.1/§6：会话帽 36（主用 26 + 储备 4 + 余量 6），费用推算线 $1,000；
# 网关面（若发生）硬帽按阶段/储备分列、和=60。命名先查重：2926 未占用。
LEDGER_RSI_S2R1 = 2926
RSI_S2R1_HARD_CAP = 60
RSI_S2R1_NORMAL_BUDGET = 60
RSI_S2R1_TASK_CAPS = types.MappingProxyType({
    1: 8,    # s2r1_prep：阶段 0 仪器/LOCK 与探针
    2: 8,    # s2r1_a13：阶段 1 A1-三 复现辅助
    3: 24,   # s2r1_a3：阶段 2 A3 三模块重实现辅助
    4: 8,    # s2r1_closeout：阶段 3 终测/盲评/封板
    5: 12,   # s2r1_reserve：仪器缺陷/污染重跑/余量
})
RSI_S2R1_SESSION_CAP = 36    # 计划 §6：主用 26（4/6/12/4）+ 储备 4 + 余量

RSI_S2R1_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2R1,
    quota_dir_fn=rsi_s2r1_quota_dir,
    ledger_path_fn=rsi_s2r1_ledger_path,
    counters_path_fn=rsi_s2r1_counters_path,
    approvals_dir_fn=rsi_s2r1_approvals_dir,
    pause_dir_fn=rsi_s2r1_gateway_state_dir,
    pause_path_fn=rsi_s2r1_gateway_state_path,
    task_caps=RSI_S2R1_TASK_CAPS,
    hard_cap=RSI_S2R1_HARD_CAP,
    normal_budget=RSI_S2R1_NORMAL_BUDGET,
)

# RSI-S2-R2（2026-12-18，track_2 Q34 真实采集→物理孪生与保真度基准战役；新账 2927）。
# 计划 §2/§6：会话 25（帽 30）；费用估 $300–600、推算线 $1,200；
# 网关面（若发生）硬帽按阶段/储备分列、和=60。命名先查重：2927 未占用。
LEDGER_RSI_S2R2 = 2927
RSI_S2R2_HARD_CAP = 60
RSI_S2R2_NORMAL_BUDGET = 60
RSI_S2R2_TASK_CAPS = types.MappingProxyType({
    1: 8,    # s2r2_prep：阶段 0 前置探针/仪器/LOCK 与双签
    2: 14,   # s2r2_recon：阶段 1 三数据集重建管线 + 消融位
    3: 16,   # s2r2_twin：阶段 2 物理孪生/对比修正闭环/cousins
    4: 10,   # s2r2_closeout：阶段 3 Appendix D 指标/测量/报告/封板
    5: 12,   # s2r2_reserve：仪器缺陷/污染重跑/余量
})
RSI_S2R2_SESSION_CAP = 30    # 计划 §2：会话 25（3/6/8/5/3）+ 余量 5

RSI_S2R2_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2R2,
    quota_dir_fn=rsi_s2r2_quota_dir,
    ledger_path_fn=rsi_s2r2_ledger_path,
    counters_path_fn=rsi_s2r2_counters_path,
    approvals_dir_fn=rsi_s2r2_approvals_dir,
    pause_dir_fn=rsi_s2r2_gateway_state_dir,
    pause_path_fn=rsi_s2r2_gateway_state_path,
    task_caps=RSI_S2R2_TASK_CAPS,
    hard_cap=RSI_S2R2_HARD_CAP,
    normal_budget=RSI_S2R2_NORMAL_BUDGET,
)

# RSI-S2-R2b（2026-12-18，Q34b 改进战役：失败驱动迭代直到达标；新账 2928）。
# 计划 §2/§6 + design 2026-12-18 裁决：会话 13–22（帽 26）；费用估 $200–400、推算线 $800；
# 网关面（若发生）硬帽 26，task caps 0/1/2/3 = stage0 2 / stage1 15 / stage2 3 / reserve 6（和=26）。
# 命名先查重：2928 未占用，rsi_s2r2b 根不存在。
LEDGER_RSI_S2R2B = 2928
RSI_S2R2B_HARD_CAP = 26
RSI_S2R2B_NORMAL_BUDGET = 26
RSI_S2R2B_TASK_CAPS = types.MappingProxyType({
    0: 2,    # s2r2b_prep：阶段 0 失败分析/修复提案/LOCK 与双签
    1: 15,   # s2r2b_rounds：阶段 1 改进轮（3–5 轮实现+测试+对照）
    2: 3,    # s2r2b_closeout：阶段 2 终测/判件/封板
    3: 6,    # s2r2b_reserve：仪器缺陷/污染重跑/余量
})
RSI_S2R2B_SESSION_CAP = 26    # 计划 §2：会话 13–22（上限 26）

RSI_S2R2B_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2R2B,
    quota_dir_fn=rsi_s2r2b_quota_dir,
    ledger_path_fn=rsi_s2r2b_ledger_path,
    counters_path_fn=rsi_s2r2b_counters_path,
    approvals_dir_fn=rsi_s2r2b_approvals_dir,
    pause_dir_fn=rsi_s2r2b_gateway_state_dir,
    pause_path_fn=rsi_s2r2b_gateway_state_path,
    task_caps=RSI_S2R2B_TASK_CAPS,
    hard_cap=RSI_S2R2B_HARD_CAP,
    normal_budget=RSI_S2R2B_NORMAL_BUDGET,
)

# RSI-S2-R2c（2026-12-18，Q34c 平台期诊断+改进战役；新账 2929）。
# 计划 §6 + design 2026-12-18 裁决：会话 13–20（帽 24）；费用估 $200–400、推算线 $800；
# 网关面（若发生）硬帽 24，task caps 0/1/2/3 = stage0 3 / stage1 12 / stage2 3 / reserve 6（和=24）。
# 命名先查重：2929 未占用，rsi_s2r2c 根不存在。
LEDGER_RSI_S2R2C = 2929
RSI_S2R2C_HARD_CAP = 24
RSI_S2R2C_NORMAL_BUDGET = 24
RSI_S2R2C_TASK_CAPS = types.MappingProxyType({
    0: 3,    # s2r2c_diagnose：阶段 0 平台期诊断/改进路径决策/LOCK 与双签
    1: 12,   # s2r2c_rounds：阶段 1 改进轮
    2: 3,    # s2r2c_closeout：阶段 2 终测/判件/封板
    3: 6,    # s2r2c_reserve：仪器缺陷/污染重跑/余量
})
RSI_S2R2C_SESSION_CAP = 24    # 计划 §2：会话 13–20（上限 24）

RSI_S2R2C_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2R2C,
    quota_dir_fn=rsi_s2r2c_quota_dir,
    ledger_path_fn=rsi_s2r2c_ledger_path,
    counters_path_fn=rsi_s2r2c_counters_path,
    approvals_dir_fn=rsi_s2r2c_approvals_dir,
    pause_dir_fn=rsi_s2r2c_gateway_state_dir,
    pause_path_fn=rsi_s2r2c_gateway_state_path,
    task_caps=RSI_S2R2C_TASK_CAPS,
    hard_cap=RSI_S2R2C_HARD_CAP,
    normal_budget=RSI_S2R2C_NORMAL_BUDGET,
)

RSI_S2D1_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2D1,
    quota_dir_fn=rsi_s2d1_quota_dir,
    ledger_path_fn=rsi_s2d1_ledger_path,
    counters_path_fn=rsi_s2d1_counters_path,
    approvals_dir_fn=rsi_s2d1_approvals_dir,
    pause_dir_fn=rsi_s2d1_gateway_state_dir,
    pause_path_fn=rsi_s2d1_gateway_state_path,
    task_caps=RSI_S2D1_TASK_CAPS,
    hard_cap=RSI_S2D1_HARD_CAP,
    normal_budget=RSI_S2D1_NORMAL_BUDGET,
)


RSI_S2E_NAMESPACE = _LedgerNamespace(
    phase=LEDGER_RSI_S2E,
    quota_dir_fn=rsi_s2e_quota_dir,
    ledger_path_fn=rsi_s2e_ledger_path,
    counters_path_fn=rsi_s2e_counters_path,
    approvals_dir_fn=rsi_s2e_approvals_dir,
    pause_dir_fn=rsi_s2e_gateway_state_dir,
    pause_path_fn=rsi_s2e_gateway_state_path,
    task_caps=RSI_S2E_TASK_CAPS,
    hard_cap=RSI_S2E_HARD_CAP,
    normal_budget=RSI_S2E_NORMAL_BUDGET,
)


def _now_iso() -> str:
    # P2：Phase 2 所有新行严格 UTC Z。
    return utc_now_iso_z()


def _assert_namespace_roots_isolated(ns: "_LedgerNamespace") -> None:
    """按期号做根隔离 fail-fast 的**唯一实现**（C-2 收敛：3 个站点共用）。

    任何 mkdir/写系统调用之前调用：QuotaLedger.__init__、write_approval、
    resume 三个卡口（模块级 CLI 直连函数不经构造器，卡口必须单设）。
    """
    if ns.phase == LEDGER_PHASE25:
        assert_phase25_roots_isolated()
    elif ns.phase == LEDGER_PHASE26:
        assert_phase26_roots_isolated()
    elif ns.phase == LEDGER_PHASE27:
        assert_phase27_roots_isolated()
    elif ns.phase == LEDGER_PHASE281:
        assert_phase281_roots_isolated()
    elif ns.phase == LEDGER_RSI_R0:
        assert_rsi_r0_roots_isolated()
    elif ns.phase == LEDGER_RSI_R01:
        assert_rsi_r01_roots_isolated()
    elif ns.phase == LEDGER_RSI_R02:
        assert_rsi_r02_roots_isolated()
    elif ns.phase == LEDGER_RSI_R1:
        assert_rsi_r1_roots_isolated()
    elif ns.phase == LEDGER_RSI_R12:
        assert_rsi_r12_roots_isolated()
    elif ns.phase == LEDGER_RSI_R13:
        assert_rsi_r13_roots_isolated()
    elif ns.phase == LEDGER_RSI_RV:
        assert_rsi_rv_roots_isolated()
    elif ns.phase == LEDGER_RSI_R1N:
        assert_rsi_r1n_roots_isolated()
    elif ns.phase == LEDGER_RSI_S0:
        assert_rsi_s0_roots_isolated()
    elif ns.phase == LEDGER_RSI_S1:
        assert_rsi_s1_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2:
        assert_rsi_s2_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2B:
        assert_rsi_s2b_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2C:
        assert_rsi_s2c_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2D:
        assert_rsi_s2d_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2E:
        assert_rsi_s2e_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2F:
        assert_rsi_s2f_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2G:
        assert_rsi_s2g_roots_isolated()
    elif ns.phase == LEDGER_RSI_R2:
        assert_rsi_r2_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2H:
        assert_rsi_s2h_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2I:
        assert_rsi_s2i_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2J:
        assert_rsi_s2j_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2B1:
        assert_rsi_s2b1_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2B2:
        assert_rsi_s2b2_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2C_ACCUM:
        assert_rsi_s2c_accum_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2E1:
        assert_rsi_s2e1_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2D1:
        assert_rsi_s2d1_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2R1:
        assert_rsi_s2r1_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2R2:
        assert_rsi_s2r2_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2R2B:
        assert_rsi_s2r2b_roots_isolated()
    elif ns.phase == LEDGER_RSI_S2R2C:
        assert_rsi_s2r2c_roots_isolated()
    elif ns.phase == LEDGER_PHASE:
        # 历史 Phase 2 缺省命名空间自 2.5 起就不参与根隔离检查——此处显式列名，
        # 只为让「未知期号」fail-fast 能区分「已知但豁免」与「真未知」。
        return
    else:
        raise RuntimeError(f"未知 ledger 期号 {ns.phase}：无根隔离实现，拒绝构造")


class _FileLock:
    """ledger 跨线程/跨进程互斥（fcntl 建议锁；单机单盘 /mnt）。"""

    def __init__(self, dir_path: "Path | None" = None) -> None:
        # 缺省=Phase 2 quota 目录（旧行为）；phase25 传本命名空间 quota 目录。
        lock_dir = dir_path if dir_path is not None else quota_dir()
        self._fh = open(lock_dir / LOCK_NAME, "a+")  # noqa: SIM115

    def __enter__(self) -> "_FileLock":
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc: object) -> None:
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        self._fh.close()


def read_lines(path: "Path | None" = None) -> list[dict[str, Any]]:
    # 缺省=Phase 2 账（外部只读脚本/单测旧行为不变）；phase25 显式传本账路径。
    p = path if path is not None else ledger_path()
    if not p.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            # 账本只追加、逐行 json；坏行必须显式暴露，不许静默跳过
            raise QuotaError(f"ledger 存在不可解析行：{line[:120]}")
    return rows


def call_lines(rows: "list[dict[str, Any]] | None" = None) -> list[dict[str, Any]]:
    """真正触网的实呼行（seq 为整数）；preflight 拦截行 seq=null 不计数。"""
    return [r for r in (rows if rows is not None else read_lines())
            if isinstance(r.get("seq"), int)]


def load_approval(batch_id: str,
                  approvals_path: "Path | None" = None, *,
                  expected_phase: "int | None" = None) -> dict[str, Any]:
    # G-9：batch_id 是路径段，读法先过字符集白名单（拒绝 ../、斜杠等遍历形态）。
    # approvals_path 缺省=Phase 2 凭据目录（旧行为）；phase25 传本命名空间目录。
    # CR-37：expected_phase 传入当前账期时，凭据里写过的 ledger_phase 必须一致，
    # 防止批准件被复制/误放到另一命名空间仍被接受（字段缺失的旧件不回溯）。
    try:
        validate_batch_id(batch_id)
    except (TypeError, ValueError) as exc:
        raise QuotaError(f"batch_id 非法：{exc}") from exc
    base = approvals_path if approvals_path is not None else approvals_dir()
    p = base / f"{batch_id}.json"
    if not p.exists():
        raise QuotaError(f"批次批准凭据不存在：{p}（实呼前必须有书面批次批准）")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        # 评审 L3：凭据损坏按"凭据缺失"fail-closed，且让 preflight 的审计行不致断链
        raise QuotaError(f"批次批准凭据损坏不可读：{p}（{type(exc).__name__}）") from exc
    if not isinstance(data, dict):
        raise QuotaError(f"批次凭据 {batch_id} 顶层不是 JSON 对象")
    for k in ("batch_id", "task", "stage", "approved", "beyond_normal"):
        if k not in data:
            raise QuotaError(f"批次凭据 {batch_id} 缺字段 {k}")
    if data["batch_id"] != batch_id:
        raise QuotaError(f"批次凭据 batch_id 不一致：{data['batch_id']} != {batch_id}")
    # G-9：bool 是 int 子类（True==1），必须显式拒绝，防止 {"approved": true}
    # 被当成 1 次书面批准。
    approved = data["approved"]
    if not isinstance(approved, int) or isinstance(approved, bool) or approved <= 0:
        raise QuotaError(f"批次凭据 {batch_id} approved 必须为正整数（不接受 bool）")
    # CR-37：跨命名空间复制件拒绝——凭据自带 ledger_phase 时必须与当前账期相等。
    doc_phase = data.get("ledger_phase")
    if expected_phase is not None and doc_phase is not None \
            and doc_phase != expected_phase:
        raise QuotaError(
            f"批次凭据 {batch_id} 的 ledger_phase={doc_phase!r} 与当前账期 "
            f"{expected_phase} 不一致（跨命名空间凭据不接受）")
    return data


def _write_budget_pause(reason: str, trigger: dict[str, Any], *,
                        stage: str = "*", scope: str = "global",
                        affected_stages: "list[str] | None" = None,
                        ns: "_LedgerNamespace | None" = None
                        ) -> dict[str, Any]:
    """写 v2 超集暂停态：前 7 键名/原义与 router._write_pause_state 完全一致，
    resume_at_epoch=null 表示不自动恢复（§6.1）。

    G-11：任务局部硬顶用独立 reason=task_hard_cap，stage 写实际 stage（非 "*"）、
    scope="task"、affected_stages=[stage]——任务硬顶是该任务绝对上限，resume()
    据此拒绝以批次扩展恢复。
    G-7：fsutil 原子写（唯一 tmp 名，fchmod 0600 在 replace 之前）。
    """
    now = time.time()
    if affected_stages is None:
        affected_stages = ["*"] if stage == "*" else [stage]
    state = {
        "schema_version": 2,
        "status": "PAUSED_WAITING_QUOTA",
        "stage": stage,
        "reason": reason,
        "paused_at_epoch": now,
        "paused_at_iso": _now_iso(),
        "resume_at_epoch": None,
        "resume_at_iso": None,
        "scope": scope,
        "trigger": trigger,
        "resume_ticket": None,
        "affected_stages": affected_stages,
    }
    # Task0 v2 schema 签收冻结：写件键集必须恰为 12 键常量，多写/漏写即编码错误。
    if tuple(state) != QUOTA_PAUSE_SCHEMA_V2_KEYS or len(state) != 12:
        raise AssertionError(
            f"quota_pause 键集漂移：{tuple(state)} != {QUOTA_PAUSE_SCHEMA_V2_KEYS}"
        )
    namespace = ns or PHASE2_NAMESPACE
    ensure_private_dir(namespace.pause_dir_fn())
    atomic_write_text(namespace.pause_path_fn(),
                      json.dumps(state, ensure_ascii=False, indent=2))
    return state


def _append_line(row: dict[str, Any]) -> None:
    # L2（2026-10-29 评审修单）：本函数仅为封存期 Phase 2 历史路径保留，
    # 禁止新增调用方；新代码（Phase 2.5 起，Phase 2.6 继续）一律走
    # QuotaLedger.phase26() 的 _append（open_ledger_append 带封存守卫/0600 收敛）。
    p = ledger_path()
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    os.chmod(p, 0o600)


def _write_degraded_alert(exc: BaseException, meta: dict[str, Any],
                          quota_path: "Path | None" = None) -> "Path | None":
    """G-4：ledger 追加失败时落独立 .degraded 告警件（原子 0600），绝不假装成功。

    告警件本身写入失败不得顶掉原始异常（告警是辅助证据，调用失败语义不变）。
    quota_path 缺省=Phase 2 quota 目录；phase25 传本命名空间 quota 目录。
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    qdir = quota_path if quota_path is not None else quota_dir()
    p = qdir / (f"ledger.degraded.{stamp}.{os.getpid()}."
                f"{uuid.uuid4().hex[:8]}.json")
    doc = {"ts_iso": _now_iso(),
           "exception_type": type(exc).__name__,
           "exception": redact(str(exc))[:500],
           "call_meta": meta}
    try:
        atomic_write_text(p, json.dumps(doc, ensure_ascii=False, indent=2))
    except Exception:  # noqa: BLE001 —— 告警失败只吞告警，原始异常照抛
        return None
    return p


def _read_counters(path: "Path | None" = None) -> dict[str, Any]:
    p = path if path is not None else counters_path()
    if not p.exists():
        return {"consecutive_quota_errors": 0}
    return json.loads(p.read_text(encoding="utf-8"))


def _quarantine_counters(path: "Path | None" = None) -> dict[str, Any]:
    """G-4：counters.json 损坏（不可解析/非对象/IO 错误）时把原件改名隔离，
    回退零值——成功追加的账行绝不允许被计数件读失败反向抹掉。"""
    cp = path if path is not None else counters_path()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = cp.with_name(f"counters.corrupt.{stamp}.{os.getpid()}."
                          f"{uuid.uuid4().hex[:8]}.json")
    try:
        if cp.exists():
            os.replace(cp, backup)
    except OSError:
        # 隔离失败也不阻塞记账：零值回退语义不变（损坏件下次仍会被读到并再试）。
        return {"consecutive_quota_errors": 0}
    return {"consecutive_quota_errors": 0}


def _write_counters(c: dict[str, Any], path: "Path | None" = None) -> None:
    # G-7：原子 0600 tmp+replace（唯一 tmp 名，杜绝固定 .json.tmp 互踩与权限窗口）。
    c["updated_at_iso"] = _now_iso()
    cp = path if path is not None else counters_path()
    atomic_write_text(cp,
                      json.dumps(c, ensure_ascii=False, indent=2))


def _is_quota_err(err: "str | None") -> bool:
    # CR-39：复用 router 的已编译配额正则（单一源），不再维护第二份字面量表；
    # 原字面量 "resource exhausted" 漏掉下划线/连字符形态（resource_exhausted）。
    if not err:
        return False
    return bool(_QUOTA_FIELD_RE.search(err))


class QuotaLedger:
    """批次闸门 + 记账（方向 setter/runner 在每次实呼前后各调一次）。

    namespace 缺省 PHASE2_NAMESPACE：Phase 1/2 路径/暂停态/caps 逐字节保留；
    Phase 2.5 用 QuotaLedger(PHASE25_NAMESPACE) 或 QuotaLedger.phase25()，
    账/锁/凭据/暂停态/任务帽全部落在 phase25 命名空间（D-1，两账绝不串写）；
    Phase 2.6 起一律 QuotaLedger(PHASE26_NAMESPACE) 或 QuotaLedger.phase26()
    （phase25 已随 2.5 结案封存，写入即 SealedLedgerError）。
    """

    def __init__(self, namespace: "_LedgerNamespace | None" = None) -> None:
        ns = namespace or PHASE2_NAMESPACE
        # M-B / D0-2 / C-2：卡口唯一实现（任何 mkdir/写系统调用之前）。
        _assert_namespace_roots_isolated(ns)
        self.ns = ns
        self.quota_dir = self.ns.quota_dir_fn()

    @classmethod
    def phase25(cls) -> "QuotaLedger":
        """Phase 2.5 独立账构造入口（D-1）。"""
        return cls(PHASE25_NAMESPACE)

    @classmethod
    def phase26(cls) -> "QuotaLedger":
        """Phase 2.6 独立账构造入口（D0-1；phase25 已随 Phase 2.5 结案封存）。"""
        return cls(PHASE26_NAMESPACE)

    @classmethod
    def phase27(cls) -> "QuotaLedger":
        """Phase 2.7 独立账构造入口（D0-1；phase26 已随 Phase 2.6 收束封存）。"""
        return cls(PHASE27_NAMESPACE)

    @classmethod
    def phase281(cls) -> "QuotaLedger":
        """Phase 2.8.1 账（2026-11-08 起已封存；写打开由封存守卫拒绝）。"""
        return cls(PHASE281_NAMESPACE)

    @classmethod
    def rsi_r0(cls) -> "QuotaLedger":
        """RSI-R0 账（2026-11-09 R0 结案后已封存；结案 campaign 的写打开由封存守卫拒绝，
        判据是该根 ``closeout/`` 下的结案产物件）。

        campaign 由 ``SIMPRAXIS_RSI_R0_CAMPAIGN`` 选定，未设置即 fail-closed
        （``RsiR0CampaignUnsetError``），绝不回退到别人的 campaign 账。
        """
        return cls(RSI_R0_NAMESPACE)

    @classmethod
    def rsi_r01(cls) -> "QuotaLedger":
        """RSI-R0.1 账（家族账；已结案 campaign 由 closeout 标记封存只读，新战役须新建 campaign）。

        campaign 由 ``SIMPRAXIS_RSI_R01_CAMPAIGN`` 选定，未设置即 fail-closed
        （``RsiR01CampaignUnsetError``），绝不回退到任何缺省 campaign。
        """
        return cls(RSI_R01_NAMESPACE)

    @classmethod
    def rsi_r02(cls) -> "QuotaLedger":
        """RSI-R0.2 账（家族账；已结案 campaign 由 closeout 标记封存只读，新战役须新建 campaign）。

        campaign 由 ``SIMPRAXIS_RSI_R02_CAMPAIGN`` 选定，未设置即 fail-closed
        （``RsiR02CampaignUnsetError``），绝不回退到任何缺省 campaign。
        """
        return cls(RSI_R02_NAMESPACE)

    @classmethod
    def rsi_r1(cls) -> "QuotaLedger":
        """RSI-R1 账（家族账；已结案 campaign 由 closeout 标记封存只读，新战役须新建 campaign）。

        campaign 由 ``SIMPRAXIS_RSI_R1_CAMPAIGN`` 选定，未设置即 fail-closed
        （``RsiR1CampaignUnsetError``），绝不回退到任何缺省 campaign。
        """
        return cls(RSI_R1_NAMESPACE)

    @classmethod
    def rsi_r13(cls) -> "QuotaLedger":
        """RSI-R1.3 账（2905；campaign 由 SIMPRAXIS_RSI_R13_CAMPAIGN 选定）。"""
        return cls(RSI_R13_NAMESPACE)

    @classmethod
    def rsi_rv(cls) -> "QuotaLedger":
        """RSI-R1-RV 账（2906；campaign 由 SIMPRAXIS_RSI_RV_CAMPAIGN 选定）。"""
        return cls(RSI_RV_NAMESPACE)

    @classmethod
    def rsi_r1n(cls) -> "QuotaLedger":
        """RSI-R1-N 账（2907；campaign 由 SIMPRAXIS_RSI_R1N_CAMPAIGN 选定）。"""
        return cls(RSI_R1N_NAMESPACE)

    @classmethod
    def rsi_s0(cls) -> "QuotaLedger":
        """RSI-S0 账（2908；单阶段无 campaign，硬帽 12 实呼）。"""
        return cls(RSI_S0_NAMESPACE)

    @classmethod
    def rsi_s1(cls) -> "QuotaLedger":
        """RSI-S1 账（2909；单阶段无 campaign，硬帽 40 实呼）。"""
        return cls(RSI_S1_NAMESPACE)

    @classmethod
    def rsi_s2(cls) -> "QuotaLedger":
        """RSI-S2 账（2910；单阶段无 campaign，硬帽 40 实呼 + 48 会话面）。"""
        return cls(RSI_S2_NAMESPACE)

    @classmethod
    def rsi_s2b(cls) -> "QuotaLedger":
        """RSI-S2b 账（2911；硬帽 40 网关实呼 + 24 会话面）。"""
        return cls(RSI_S2B_NAMESPACE)

    @classmethod
    def rsi_s2c(cls) -> "QuotaLedger":
        """RSI-S2c 账（2912；硬帽 44 网关实呼 + 56 会话面）。"""
        return cls(RSI_S2C_NAMESPACE)

    @classmethod
    def rsi_s2d(cls) -> "QuotaLedger":
        """RSI-S2d 账（2913；硬帽 52 网关实呼 + 104 会话面）。"""
        return cls(RSI_S2D_NAMESPACE)

    @classmethod
    def rsi_s2f(cls) -> "QuotaLedger":
        """RSI-S2f 账（2915；硬帽 48 网关实呼 + 128 会话面）。"""
        return cls(RSI_S2F_NAMESPACE)

    @classmethod
    def rsi_s2g(cls) -> "QuotaLedger":
        """RSI-S2g 账（2916；硬帽 24 网关实呼 + 48 会话面）。"""
        return cls(RSI_S2G_NAMESPACE)

    @classmethod
    def rsi_r2(cls) -> "QuotaLedger":
        """RSI-R2 账（2917；硬帽 72 网关实呼 + 168 会话面）。"""
        return cls(RSI_R2_NAMESPACE)

    @classmethod
    def rsi_s2h(cls) -> "QuotaLedger":
        """RSI-S2h 账（2918；硬帽 92 网关实呼 + 210 会话面）。"""
        return cls(RSI_S2H_NAMESPACE)

    @classmethod
    def rsi_s2i(cls) -> "QuotaLedger":
        """RSI-S2i 账（2919；硬帽 100 网关实呼 + 260 会话面）。"""
        return cls(RSI_S2I_NAMESPACE)

    @classmethod
    def rsi_s2j(cls) -> "QuotaLedger":
        """RSI-S2j 账（2920；硬帽 100 网关实呼 + 294 会话面）。"""
        return cls(RSI_S2J_NAMESPACE)

    @classmethod
    def rsi_s2b1(cls) -> "QuotaLedger":
        """RSI-S2-B1 账（2921；硬帽 152 网关实呼 + 380 会话面）。"""
        return cls(RSI_S2B1_NAMESPACE)

    @classmethod
    def rsi_s2b2(cls) -> "QuotaLedger":
        """RSI-S2-B2 账（2922；硬帽 150 网关实呼 + 386 会话面）。"""
        return cls(RSI_S2B2_NAMESPACE)

    @classmethod
    def rsi_s2c_accum(cls) -> "QuotaLedger":
        """RSI-S2-C R3 经验积累账（2923；硬帽 60 网关实呼 + 28 会话面）。

        命名带 ``_accum`` 以免与历史 S2c 账（2912，``rsi_s2c()``）冲突。
        """
        return cls(RSI_S2C_ACCUM_NAMESPACE)

    @classmethod
    def rsi_s2e1(cls) -> "QuotaLedger":
        """RSI-S2-E1 A 类题隐藏真值校准账（2924；硬帽 60 网关实呼 + 24 会话面）。"""
        return cls(RSI_S2E1_NAMESPACE)

    @classmethod
    def rsi_s2d1(cls) -> "QuotaLedger":
        """RSI-S2-D1 操作域驾驭层进化账（2925；硬帽 60 网关实呼 + 24 会话面）。"""
        return cls(RSI_S2D1_NAMESPACE)

    @classmethod
    def rsi_s2r1(cls) -> "QuotaLedger":
        """RSI-S2-R1 Real2Worlds2Real 复现战役账（2926；硬帽 60 网关 + 会话帽 36）。"""
        return cls(RSI_S2R1_NAMESPACE)

    @classmethod
    def rsi_s2r2(cls) -> "QuotaLedger":
        """RSI-S2-R2 Q34 真实采集→物理孪生与保真度基准账（2927；硬帽 60 网关 + 会话帽 30）。"""
        return cls(RSI_S2R2_NAMESPACE)

    @classmethod
    def rsi_s2r2b(cls) -> "QuotaLedger":
        """RSI-S2-R2b Q34b 失败驱动改进战役账（2928；硬帽 26 网关 + 会话帽 26）。"""
        return cls(RSI_S2R2B_NAMESPACE)

    @classmethod
    def rsi_s2r2c(cls) -> "QuotaLedger":
        """RSI-S2-R2c Q34c 平台期诊断+改进战役账（2929；硬帽 24 网关 + 会话帽 24）。"""
        return cls(RSI_S2R2C_NAMESPACE)

    @classmethod
    def rsi_track(cls) -> "QuotaLedger":
        """RSI-S2e / Track 任务域账（2914；硬帽 40 网关实呼 + 150 会话面）。"""
        return cls(RSI_S2E_NAMESPACE)

    @classmethod
    def rsi_r12(cls) -> "QuotaLedger":
        """RSI-R1.2 账（家族账；已结案 campaign 由 closeout 标记封存只读，新战役须新建 campaign）。

        campaign 由 ``SIMPRAXIS_RSI_R12_CAMPAIGN`` 选定，未设置即 fail-closed
        （``RsiR12CampaignUnsetError``），绝不回退到任何缺省 campaign。
        """
        return cls(RSI_R12_NAMESPACE)

    # ---- 命名空间内寻址（所有 IO 经 ns 间接，函数每次调用读 env） ----

    def _ledger_path(self) -> Path:
        return self.ns.ledger_path_fn()

    def _read_rows(self) -> "list[dict[str, Any]]":
        return read_lines(self._ledger_path())

    def _call_rows(self) -> "list[dict[str, Any]]":
        return call_lines(self._read_rows())

    def _is_paused(self, stage: str) -> "dict[str, Any] | None":
        # 复用 router.is_paused 逻辑，仅把暂停件路径换成本命名空间路径。
        return is_paused(stage, state_path=self.ns.pause_path_fn())

    def _append(self, row: "dict[str, Any]") -> None:
        if self.ns.in_sealed_set():
            # Phase 2.5/2.6/2.7：带封存守卫的唯一追加入口（封存账写打开即拒，0600）。
            with open_ledger_append(self._ledger_path()) as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        elif self.ns.phase == LEDGER_PHASE:
            # Phase 2：模块级 _append_line 旧路径，行为逐字节不变。
            _append_line(row)
        else:
            # C-2 收敛：除 2/2.5/2.6/2.7 外的期号一律拒绝——
            # 否则新期会静默落进 _append_line（写 phase2_ledger_path()，绕过封存
            # 守卫，且 _read_rows() 读空账 → seq 恒 1、global_used 恒 0 → 全局
            # 硬帽静默失效）。
            raise RuntimeError(
                f"未知 ledger 期号 {self.ns.phase}：拒绝落入 phase2 旧写入路径"
                "（新期必须在 _LedgerNamespace.in_sealed_set() 中显式登记）")

    # ---------- 调用前：不发网拦截（命中另写一行 ok=false err=preflight_blocked） ----------

    def preflight(self, stage: str, *, task: int, batch_id: str) -> dict[str, Any]:
        with _FileLock(self.ns.quota_dir_fn()):
            # 1) router 既有暂停态（m9 长熔断/人工暂停）——复用 is_paused，不复制逻辑
            try:
                paused = self._is_paused(stage)
            except PauseStateCorruptError:
                # G-14：暂停件损坏 fail-closed——不触网、不覆盖/删除损坏件，
                # 留 seq=null blocked 审计行后原样抛，交人工核查。
                self._record_blocked(
                    stage, task, batch_id,
                    "preflight_blocked: pause_state_corrupt：熔断状态文件损坏，人工核查")
                raise
            if paused:
                self._record_blocked(stage, task, batch_id,
                                     f"preflight_blocked: paused:{paused.get('reason')}")
                raise GatewayPausedError(paused)

            # 2) 批次书面批准凭据必须存在。
            # 锁内适配（计划 §6.2）：凭据缺失/不匹配不属于 §6.2 列举的持久熔断原因，
            # 只做当次不发网拦截 + 审计行（内存态、不落 quota_pause.json）；
            # 凭据补齐后下一次 preflight 自然放行，无需 resume ticket。
            try:
                approval = load_approval(batch_id, self.ns.approvals_dir_fn(),
                                         expected_phase=self.ns.phase)
            except QuotaError as exc:
                self._record_blocked(stage, task, batch_id,
                                     f"preflight_blocked: {redact(str(exc))[:200]}")
                raise GatewayPausedError({
                    "status": "BLOCKED_BATCH_APPROVAL_MISSING",
                    "persisted": False, "stage": stage, "reason": "batch_approval_missing",
                    "trigger": {"task": task, "batch_id": batch_id},
                }) from exc
            if approval["task"] != task or approval["stage"] != stage:
                self._record_blocked(stage, task, batch_id,
                                     "preflight_blocked: batch credential task/stage mismatch")
                raise GatewayPausedError({
                    "status": "BLOCKED_BATCH_APPROVAL_MISMATCH",
                    "persisted": False, "stage": stage,
                    "reason": "batch_approval_mismatch",
                    "trigger": {"task": task, "batch_id": batch_id,
                                "approval_task": approval["task"],
                                "approval_stage": approval["stage"]},
                })

            rows = self._call_rows()
            global_used = max((r["global_used_after"] for r in rows), default=0)
            task_used = sum(1 for r in rows if r.get("task") == task)
            # Phase 2.5：null-seq blocked 占批次（§11/AC-T0-7）——批次用量统计
            # 全部行；Phase 2 旧口径只数整数 seq 行，逐字节保留。
            batch_source = (self._read_rows()
                            if self.ns.uses_batch_occupancy()
                            else rows)
            batch_used = sum(1 for r in batch_source
                             if r.get("batch_id") == batch_id)

            trigger = {"stage": stage, "task": task, "batch_id": batch_id,
                       "batch_approved": approval["approved"], "batch_used": batch_used,
                       "global_used": global_used, "global_cap": self.ns.hard_cap}

            # 3) 全局硬门（先到先停，与单任务列无关；phase25=221 兜底，R1）
            if global_used >= self.ns.hard_cap:
                state = _write_budget_pause("global_hard_cap", trigger, ns=self.ns)
                self._record_blocked(stage, task, batch_id,
                                     f"preflight_blocked: global_hard_cap {global_used}")
                raise GatewayPausedError(state)

            # 4) 单任务局部硬上限。G-11：独立 reason=task_hard_cap + scope=task +
            # 实际 stage（历史误写 global_hard_cap 导致 resume 把任务顶当全局顶处理；
            # 任务顶是该任务绝对上限，批次扩展不能恢复——resume() 见 reason 直接拒绝）。
            # phase25 只查 PHASE25_TASK_CAPS（3/5/9/10），绝不回退旧字典。
            cap = self.ns.task_caps.get(task)
            if cap is not None and task_used >= cap:
                state = _write_budget_pause(
                    "task_hard_cap",
                    {**trigger, "task_used": task_used, "task_hard_cap": cap},
                    stage=stage, scope="task", affected_stages=[stage], ns=self.ns)
                self._record_blocked(stage, task, batch_id,
                                     f"preflight_blocked: task{task}_hard_cap {task_used}>={cap}")
                raise GatewayPausedError(state)

            # 5) 常态门：越过区间必须持单独书面批准的 beyond_normal 凭据。
            # phase25 normal==hard（预算全自治、无分层票），本闸永不先于全局硬闸触发。
            if global_used >= self.ns.normal_budget and not approval.get("beyond_normal"):
                state = _write_budget_pause("batch_budget_reached", trigger, ns=self.ns)
                self._record_blocked(stage, task, batch_id,
                                     f"preflight_blocked: normal budget {global_used}"
                                     " without beyond_normal approval")
                raise GatewayPausedError(state)

            # 6) 本批次计数（暂停态同样落本命名空间——phase25 不得写 phase2 state）
            if batch_used >= approval["approved"]:
                state = _write_budget_pause("batch_budget_reached", trigger,
                                            ns=self.ns)
                self._record_blocked(stage, task, batch_id,
                                     f"preflight_blocked: batch {batch_id} used "
                                     f"{batch_used}>={approval['approved']}")
                raise GatewayPausedError(state)

            return {"global_used": global_used, "batch_used": batch_used,
                    "task_used": task_used, "batch_approved": approval["approved"]}

    # ---------- 调用出口：成功与配额类失败都记账 ----------

    def record(self, stage: str, *, task: int, batch_id: str, ok: bool,
               model: "str | None" = None, thread_id: str = "",
               tokens_in: "int | None" = None, tokens_out: "int | None" = None,
               tokens_cache_read: "int | None" = None,
               tokens_cache_create: "int | None" = None,
               err: "str | None" = None, evidence: "str | None" = None) -> dict[str, Any]:
        with _FileLock(self.ns.quota_dir_fn()):
            # CR-34：账本里一条截断/不可解析行会在这里抛 QuotaError，且原实现
            # 发生在 _append 的 try 之外——既无 .degraded 告警，又会在调用方
            # 的失败出口顶掉真正的 provider 异常。先落告警再抛专用 degraded 错。
            try:
                rows = self._call_rows()
            except Exception as exc:  # noqa: BLE001 —— 读账失败同样禁止静默
                alert = _write_degraded_alert(exc, {
                    "time": _now_iso(), "phase": "read_before_append",
                    "stage": stage, "task": task, "batch_id": batch_id,
                    "model": model, "ok": bool(ok), "thread_id": thread_id,
                    "err": redact(err)[:300] if err else None,
                }, self.ns.quota_dir_fn())
                where = (f"，告警件 {alert}" if alert is not None
                         else "（告警件同样写入失败）")
                raise LedgerDegradedError(
                    f"ledger 读账失败（{type(exc).__name__}），本次调用未入账"
                    f"{where}：{redact(str(exc))[:200]}") from exc
            seq = max((int(r["seq"]) for r in rows), default=0) + 1
            global_after = max((r["global_used_after"] for r in rows), default=0) + 1
            try:
                approval = load_approval(batch_id, self.ns.approvals_dir_fn(),
                                         expected_phase=self.ns.phase)
                batch_approved = approval["approved"]
                approval_ref = f"quota/approvals/{batch_id}.json"
            except QuotaError:
                # 正常不会发生（preflight 已拦）；记账不允许因凭据缺失而丢失
                batch_approved, approval_ref = None, None
            if self.ns.uses_batch_occupancy():
                # blocked 占批次：含 null-seq 行（§11/AC-T0-7）。
                batch_prior = sum(1 for r in self._read_rows()
                                  if r.get("batch_id") == batch_id)
            else:
                batch_prior = sum(1 for r in rows
                                  if r.get("batch_id") == batch_id)
            batch_after = batch_prior + 1
            # L1-03（评审 2026-11-28）：preflight 与 record 各持一把 _FileLock，
            # 两个并发 preflight 可同时读到 cap-1 都放行，随后各自追加 cap / cap+1
            # 击穿硬帽。record 已在锁内重读当前用量——追加前再复检一次：若本次
            # 追加会越过全局/任务/批次帽，则不落呼行（不递增 seq/global），使硬帽
            # 在并发下也绝不被击穿。
            #
            # 取舍（评审 R2 #3）：本分支只在并发窗口触发（单线程 preflight 正常路径
            # 永不走到——preflight 已保证追加后 <= 帽）；触发时该次调用已发出且已
            # 计费，却因越帽不落呼行，属于「宁可不越帽、也不让账本记出 cap+1」的
            # 有意选择。为不丢失「有一次付费调用被拒记」的痕迹，这里用既有的
            # blocked 审计行（seq=null、不新增 schema）留痕，再抛 GatewayPausedError；
            # 调用方据此把原始异常按失败处理。
            task_used_now = sum(1 for r in rows if r.get("task") == task)
            task_cap = self.ns.task_caps.get(task)
            over: "tuple[str, dict, dict] | None" = None
            if global_after > self.ns.hard_cap:
                over = ("global_hard_cap",
                        {"stage": stage, "task": task, "batch_id": batch_id,
                         "global_used": global_after - 1,
                         "global_cap": self.ns.hard_cap}, {})
            elif task_cap is not None and task_used_now >= task_cap:
                over = ("task_hard_cap",
                        {"stage": stage, "task": task, "batch_id": batch_id,
                         "task_used": task_used_now, "task_hard_cap": task_cap},
                        {"stage": stage, "scope": "task",
                         "affected_stages": [stage]})
            elif batch_approved is not None and batch_after > batch_approved:
                over = ("batch_budget_reached",
                        {"stage": stage, "task": task, "batch_id": batch_id,
                         "batch_used": batch_after - 1,
                         "batch_approved": batch_approved}, {})
            if over is not None:
                reason, trigger, extra = over
                # 既有 blocked 审计行（event=preflight_blocked、seq=null）留痕：
                # 复用同一 schema，不新增事件类型。err 前缀标明是 record 期越帽。
                self._record_blocked(
                    stage, task, batch_id,
                    f"record_blocked: {reason}（追加会越帽，已拒绝落呼行）")
                state = _write_budget_pause(reason, trigger, ns=self.ns, **extra)
                raise GatewayPausedError(state)
            row = {
                "ts_iso": _now_iso(), "event": "call",
                "stage": stage, "model": model, "thread_id": thread_id,
                "task": task, "batch_id": batch_id, "seq": seq,
                "global_used_after": global_after,
                "batch_approved": batch_approved,
                "batch_used_after": batch_after,
                "tokens_in": tokens_in, "tokens_out": tokens_out,
                # Task0：prompt cache 两列（Anthropic cache_read/cache_create），
                # 取不到为 None，不猜不补。
                "tokens_cache_read": tokens_cache_read,
                "tokens_cache_create": tokens_cache_create,
                "ok": bool(ok), "err": redact(err)[:500] if err else None,
                "approval_ref": approval_ref, "evidence": evidence,
            }
            # G-4：账行追加失败（磁盘满/IO 错误）禁止假装成功——落独立 .degraded
            # 告警件后抛 LedgerDegradedError；调用方必须按失败处理，不得账外放行。
            try:
                self._append(row)
            except Exception as exc:  # noqa: BLE001
                alert = _write_degraded_alert(exc, {
                    "time": _now_iso(), "stage": stage, "task": task,
                    "batch_id": batch_id, "seq": seq, "model": model,
                    "ok": bool(ok), "thread_id": thread_id,
                    "tokens_in": tokens_in, "tokens_out": tokens_out,
                    "tokens_cache_read": tokens_cache_read,
                    "tokens_cache_create": tokens_cache_create,
                    "err": redact(err)[:300] if err else None,
                }, self.ns.quota_dir_fn())
                where = f"，告警件 {alert}" if alert is not None else "（告警件同样写入失败）"
                raise LedgerDegradedError(
                    f"ledger 账行追加失败（seq={seq}，{type(exc).__name__}）{where}："
                    "本次调用未入账，禁止按记账成功处理") from exc

            # 连续配额错误计数（成功归零；连续 3 次 → 长熔断，§6 阈值）
            # G-4：counters.json 损坏时改名隔离 + 零值回退——已成功追加的账行
            # 绝不允许被计数件读失败反向抹掉（调用方已付费，账必须算成功）。
            counters_p = self.ns.counters_path_fn()
            try:
                counters = _read_counters(counters_p)
                if not isinstance(counters, dict):
                    raise TypeError("counters.json 顶层不是 JSON 对象")
            except (json.JSONDecodeError, TypeError, OSError):
                counters = _quarantine_counters(counters_p)
            if ok:
                counters["consecutive_quota_errors"] = 0
            elif _is_quota_err(err):
                counters["consecutive_quota_errors"] = \
                    int(counters.get("consecutive_quota_errors", 0)) + 1
            _write_counters(counters, counters_p)
            if counters.get("consecutive_quota_errors", 0) >= CONSECUTIVE_QUOTA_LIMIT:
                # G-14：暂停件已损坏时不覆盖（损坏件优先交人工核查）。
                try:
                    already_paused = self._is_paused(stage)
                except PauseStateCorruptError:
                    already_paused = True
                if already_paused is None:
                    _write_budget_pause("consecutive_quota_errors",
                                        {"consecutive_errors":
                                         counters["consecutive_quota_errors"],
                                         "stage": stage}, ns=self.ns)
            return row

    def _record_blocked(self, stage: str, task: int, batch_id: str,
                        err: str, thread_id: str = "") -> None:
        """preflight 拦截审计行：不触网、不递增 seq/全局计数（§6.3）。

        LOW-5：审计行自身追加失败不得静默——落独立 .degraded 告警件；但拦截
        语义不变（调用方紧接着抛 GatewayPausedError，本次本就不发网），故告警
        后吞掉写入异常，避免顶掉真正的拦截异常。
        """
        call_rows = self._call_rows()
        all_rows = self._read_rows()
        global_used = max((r["global_used_after"] for r in call_rows), default=0)
        if self.ns.uses_batch_occupancy():
            # Phase 2.5/2.6/2.7（Plan §11/AC-T0-7）：blocked 占批次不占实呼——批次计数
            # 必须同时数整数 seq 行与 null-seq blocked 行；global/task 只数实呼。
            batch_rows = all_rows
        else:
            # Phase 2 旧口径逐字节保留（call_rows；拦截即写暂停态，进程退出）。
            batch_rows = call_rows
        batch_used = sum(1 for r in batch_rows
                         if r.get("batch_id") == batch_id)
        row = {
            "ts_iso": _now_iso(), "event": "preflight_blocked",
            "stage": stage, "model": None, "thread_id": thread_id,
            "task": task, "batch_id": batch_id, "seq": None,
            "global_used_after": global_used,
            "batch_approved": None, "batch_used_after": batch_used,
            "tokens_in": None, "tokens_out": None,
            "tokens_cache_read": None, "tokens_cache_create": None,
            "ok": False, "err": err, "approval_ref": None, "evidence": None,
        }
        try:
            self._append(row)
        except Exception as exc:  # noqa: BLE001 —— LOW-5：见 docstring
            _write_degraded_alert(exc, {"degraded": True,
                                        "audit_event": "preflight_blocked",
                                        "time": _now_iso(), "stage": stage,
                                        "task": task, "batch_id": batch_id,
                                        "err": redact(err)[:300]},
                                  self.ns.quota_dir_fn())


# ---------- Task3：调用方记账上下文 + 网关统一记账门 ----------

@dataclass
class BillingContext:
    """一次业务运行（CLI 进程 / graph 线程）的记账归属。

    task/batch_id 是 preflight 校验批次凭据的输入；thread_id/evidence 写入每行
    ledger。evidence 是每次实呼粒度，由调用方在 call() 前通过
    set_current_evidence() 刷新（如 direction 的 *.req.json 落盘后）。
    """

    task: int
    batch_id: str
    thread_id: str = ""
    evidence: "str | None" = None


_BILLING_CTX: ContextVar["BillingContext | None"] = ContextVar(
    "simpraxis_billing_ctx", default=None)


@contextmanager
def billing_context(*, task: int, batch_id: str, thread_id: str = ""):
    """生产入口必须用本上下文包住实呼；无上下文的挂账本网关 fail-closed。"""
    ctx = BillingContext(task=task, batch_id=batch_id, thread_id=thread_id)
    token = _BILLING_CTX.set(ctx)
    try:
        yield ctx
    finally:
        _BILLING_CTX.reset(token)


def current_billing() -> "BillingContext | None":
    return _BILLING_CTX.get()


def set_current_evidence(ref: "str | None") -> None:
    """把「本次实呼」的证据引用挂到当前上下文（无上下文时静默 no-op，
    供 monkeypatch/未挂账本的测试路径使用）。"""
    ctx = _BILLING_CTX.get()
    if ctx is not None:
        ctx.evidence = ref


class BillingGate:
    """ModelGateway.call/call_visual 入口/出口的唯一记账门（§1.5/§6.3）。

    入口：复用 router.is_paused → ledger.preflight（含凭据/全局/任务/批次六段）；
    出口：成功与失败都 ledger.record 一行整数 seq。preflight 拦截自身的
    seq=null 审计行由 QuotaLedger 负责，出口不重复记账。
    BillingGate 自身不含任何网络代码。
    """

    def __init__(self, ledger: "QuotaLedger | None" = None) -> None:
        self.ledger = ledger or QuotaLedger()

    @staticmethod
    def _ctx() -> BillingContext:
        ctx = _BILLING_CTX.get()
        if ctx is None:
            raise QuotaError(
                "网关挂了账本但缺少 billing_context（task/batch_id/thread_id）："
                "生产入口必须用 quota_ledger.billing_context(...) 包住实呼，"
                "无记账上下文的付费调用 fail-closed（禁止裸跑烧预算）")
        return ctx

    def preflight(self, stage: str) -> dict[str, Any]:
        ctx = self._ctx()
        return self.ledger.preflight(stage, task=ctx.task, batch_id=ctx.batch_id)

    def record(self, stage: str, *, ok: bool,
               model: "str | None" = None,
               tokens_in: "int | None" = None, tokens_out: "int | None" = None,
               tokens_cache_read: "int | None" = None,
               tokens_cache_create: "int | None" = None,
               err: "str | None" = None) -> dict[str, Any]:
        ctx = self._ctx()
        return self.ledger.record(
            stage, task=ctx.task, batch_id=ctx.batch_id, ok=ok, model=model,
            thread_id=ctx.thread_id, tokens_in=tokens_in, tokens_out=tokens_out,
            tokens_cache_read=tokens_cache_read,
            tokens_cache_create=tokens_cache_create,
            err=err, evidence=ctx.evidence)

    def record_blocked(self, stage: str, reason: str) -> None:
        """G-2/G-10/G-14：preflight 之前的不发网拦截（凭据缺失/入口暂停态/暂停件
        损坏）也要留 seq=null blocked 审计行。无 billing_context（账外 validate /
        monkeypatch 单测）时无账可写，静默 no-op——与 record() 的 fail-closed 不同，
        这些路径本就不挂账本（G-13 显式 unguarded=True）。
        """
        ctx = _BILLING_CTX.get()
        if ctx is None:
            return
        self.ledger._record_blocked(
            stage, ctx.task, ctx.batch_id,
            f"preflight_blocked: {reason}", thread_id=ctx.thread_id)


# ---------- Phase 2.5 AC-T0-7：台账机判（seq 连续 + blocked 分列） ----------

def validate_ledger_rows(rows: "list[dict[str, Any]]", *,
                         label: str = "phase25 ledger",
                         allow_events: "tuple[str, ...]" = ()) -> None:
    """机判台账行：

    1. 整数 seq 行（event=call）从空账 0 次实呼起，首行 seq=1，排序后必须恰为
       1..n——跳号、重号必红；
    2. null seq 行必须且只能是 event=preflight_blocked；整数行 event 必须是 call
       （int/null 混列必红，bool 是 int 子类，显式拒）；
    3. 每行 ts_iso 必须是严格 UTC Z（clock.parse_ts_iso_strict，吸取 +0000/+0800
       混写教训）。

    ``allow_events``（Phase 2.6 T0 新增）：允许占整数 seq 但不计实呼的显式事件
    （现仅 ``"selfcheck"`` 开账行）。**缺省空元组 = phase25 原判据逐字节不变**，
    只有 phase26 的调用点显式放行，绝不放宽封存账的判据。

    只用于 phase25/phase26 新账机判；Phase 1/2 历史账封存，不拿本判据回溯。
    """
    errors: list[str] = []
    int_seqs: list[int] = []
    allowed = frozenset(allow_events)
    for idx, row in enumerate(rows):
        seq = row.get("seq")
        event = row.get("event")
        if isinstance(seq, bool):
            errors.append(f"第 {idx} 行 seq 不得为 bool：{seq!r}")
        elif isinstance(seq, int):
            if event != "call" and event not in allowed:
                errors.append(
                    f"第 {idx} 行 seq={seq}：整数 seq 行 event 必须为 call，"
                    f"收到 {event!r}")
            int_seqs.append(seq)
        elif seq is None:
            if event != "preflight_blocked":
                errors.append(
                    f"第 {idx} 行：null-seq 行 event 必须为 preflight_blocked，"
                    f"收到 {event!r}")
        else:
            errors.append(
                f"第 {idx} 行：seq 必须为 int 或 null，收到 {type(seq).__name__}")
        try:
            parse_ts_iso_strict(row.get("ts_iso"))
        except (TypeError, ValueError):
            errors.append(
                f"第 {idx} 行 ts_iso 非严格 UTC Z（YYYY-MM-DDTHH:MM:SSZ）："
                f"{row.get('ts_iso')!r}")
    ordered = sorted(int_seqs)
    expected = list(range(1, len(int_seqs) + 1))
    if ordered != expected:
        if not ordered:
            detail = "无整数 seq 行"
        else:
            missing = sorted(set(expected) - set(ordered))
            dups = sorted({s for s in ordered if ordered.count(s) > 1})
            detail = (f"实际 {ordered}（跳号 {missing or '无'}，"
                      f"重号 {dups or '无'}）")
        errors.append(f"整数 seq 必须从 1 严格连续（空账=0 次实呼、首行 seq=1）：{detail}")
    if errors:
        raise LedgerSequenceError(
            f"{label} 机判失败（{len(errors)} 项）：" + "；".join(errors))


def ledger_summary(rows: "list[dict[str, Any]]", *,
                   validate: bool = True,
                   allow_events: "tuple[str, ...]" = ()) -> dict[str, Any]:
    """两栏并陈汇总：整数 seq 实呼行 / null-seq preflight_blocked 行。

    blocked 占批次不占实呼：batches.<id>.rows = calls + blocked，与 preflight
    批次门的计数口径一致；call_rows 永不把 blocked 计入。

    Phase 2.6 T0：``allow_events`` 透传给机判（现仅 ``"selfcheck"`` 开账行）；
    非 call 的整数 seq 行（selfcheck）单列 ``selfcheck_rows``，**不计入
    call_rows / calls_ok / calls_by_* / batches**。缺省空元组时与 phase25
    原行为逐字节相同。
    """
    if validate:
        validate_ledger_rows(rows, allow_events=allow_events)

    def _is_call(r: dict[str, Any]) -> bool:
        seq = r.get("seq")
        return (isinstance(seq, int) and not isinstance(seq, bool)
                and r.get("event") == "call")

    def _is_selfcheck(r: dict[str, Any]) -> bool:
        return r.get("event") == "selfcheck"

    int_seq_rows = [r for r in rows
                    if isinstance(r.get("seq"), int)
                    and not isinstance(r.get("seq"), bool)]
    calls = [r for r in rows if _is_call(r)]
    selfchecks = [r for r in int_seq_rows if _is_selfcheck(r)]
    blocked = [r for r in rows
               if r.get("seq") is None and r.get("event") == "preflight_blocked"]

    def _tally(key: str) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in calls:
            k = str(r.get(key))
            out[k] = out.get(k, 0) + 1
        return dict(sorted(out.items()))

    batches: dict[str, dict[str, int]] = {}
    for r in rows:
        bid = r.get("batch_id")
        if bid is None:
            continue
        cell = batches.setdefault(bid, {"calls": 0, "blocked": 0, "rows": 0})
        cell["rows"] += 1
        if _is_call(r):
            cell["calls"] += 1
        elif r.get("event") == "preflight_blocked":
            cell["blocked"] += 1
    ok_true = sum(1 for r in calls if r.get("ok") is True)
    seqs = [int(r["seq"]) for r in int_seq_rows]
    return {
        "call_rows": len(calls),
        "selfcheck_rows": len(selfchecks),
        "blocked_rows": len(blocked),
        "total_rows": len(rows),
        # seq 端点按**整数 seq 行**取（含 selfcheck 开账行）：Phase 2.6 的开账行
        # 占 seq=1 但不计实呼，用 len(calls) 当 seq_last 会把「账尾 seq」说小。
        "seq_first": min(seqs) if seqs else None,
        "seq_last": max(seqs) if seqs else None,
        "calls_by_task": _tally("task"),
        "calls_by_stage": _tally("stage"),
        "calls_ok": {"true": ok_true, "false": len(calls) - ok_true},
        "batches": dict(sorted(batches.items())),
    }


# ---------- 批次批准凭据 / 恢复（只接受显式参数的 CLI） ----------

def write_approval(*, batch_id: str, task: int, stage: str, approved: int,
                   beyond_normal: bool, note: str,
                   namespace: "_LedgerNamespace | None" = None) -> Path:
    # G-9：写侧与读侧同一字符集白名单（路径段不可信）。
    ns = namespace or PHASE2_NAMESPACE
    # M-B / D0-2 / C-2：模块级 CLI 直连函数不经 QuotaLedger.__init__，卡口单设；
    # 必须在 caps 校验/读账/approvals_dir_fn() 建目录之前（唯一实现）。
    _assert_namespace_roots_isolated(ns)
    # 任务编号必须在【本命名空间】caps 字典内——phase25 的 3/5/9/10 与旧编号
    # 碰撞，绝不回退 TASK_HARD_CAPS（D-1 严格隔离）。
    if task not in ns.task_caps:
        raise QuotaError(
            f"task {task} 不属于 ledger 期 {ns.phase} 的任务帽命名空间"
            f"（合法任务：{sorted(ns.task_caps)}）")
    try:
        validate_batch_id(batch_id)
    except (TypeError, ValueError) as exc:
        raise QuotaError(f"batch_id 非法：{exc}") from exc
    # G-9：bool 是 int 子类，显式拒绝 approved=True/False。
    if isinstance(approved, bool) or not isinstance(approved, int) or approved <= 0:
        raise QuotaError("approved 必须为正整数（不接受 bool）")
    rows = call_lines(read_lines(ns.ledger_path_fn()))
    used = max((r["global_used_after"] for r in rows), default=0)
    if ns.normal_budget < ns.hard_cap:
        # Phase 2 旧口径（逐字节保留）：beyond_normal 分层票只能在越过常态门后
        # 开，且 used+approved 不得越过全局硬顶。
        if beyond_normal:
            if used < ns.normal_budget:
                raise QuotaError(
                    f"beyond_normal 凭据只允许在全局已用 >= {ns.normal_budget} 时开具"
                    f"（当前 {used}）；{ns.normal_budget}→{ns.hard_cap} 每批单独书面批准（D1）")
            if used + approved > ns.hard_cap:
                raise QuotaError(
                    f"本批 {approved} 次将越过全局硬顶 {ns.hard_cap}（当前已用 {used}）")
    else:
        # Phase 2.5：预算全自批、无分层票；全局硬门对所有票生效（T9 占位帽 160
        # 在内，科学帽 task 3/5 的提顶另由预注册禁止，不靠本函数）。
        if used + approved > ns.hard_cap:
            raise QuotaError(
                f"本批 {approved} 次将越过 phase25 全局硬门 {ns.hard_cap}"
                f"（当前已用 {used}）")
    p = ns.approvals_dir_fn() / f"{batch_id}.json"
    if p.exists():
        raise QuotaError(f"批次凭据已存在，禁止覆盖：{p}")
    doc = {"batch_id": batch_id, "task": task, "stage": stage,
           "approved": int(approved), "beyond_normal": bool(beyond_normal),
           "ledger_phase": ns.phase,
           "created_at_iso": _now_iso(), "note": redact(note)[:1000]}
    # G-7：0600 tmp+replace 原子写（approvals 目录已由 approvals_dir_fn() 收敛 0700）。
    atomic_write_text(p, json.dumps(doc, ensure_ascii=False, indent=2))
    return p


def resume(*, ticket: str, batch_id: "str | None" = None,
           namespace: "_LedgerNamespace | None" = None) -> Path:
    """唯一恢复路径：显式 uuid 票 + 预算暂停时须带新批次凭据（§6.2）。"""
    ns = namespace or PHASE2_NAMESPACE
    # M-B / D0-2 / C-2：同上，resume 也是模块级 CLI 直连；须在 pause_path_fn()
    # （会 ensure_private_dir）与 resume_audit 写之前（唯一实现）。
    _assert_namespace_roots_isolated(ns)
    if not ticket or len(ticket) < 8:
        raise QuotaError("--ticket 必须是非空 uuid（>=8 字符）")
    pause = ns.pause_path_fn()
    if not pause.exists():
        raise QuotaError("无暂停态文件，无需 resume")
    # G-14：暂停件损坏 fail-closed——resume 绝不删除损坏件，交人工核查。
    try:
        state = json.loads(pause.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise QuotaError(
            "熔断状态文件损坏，人工核查（resume 不删除损坏件）："
            f"{pause}：{type(exc).__name__}") from exc
    if not isinstance(state, dict):
        raise QuotaError(f"熔断状态文件损坏（顶层不是 JSON 对象），人工核查：{pause}")
    reason = state.get("reason", "")
    # G-11：任务局部硬顶是该任务的绝对上限，新批次凭据（批次扩展）不能恢复；
    # 只能在调高 TASK_HARD_CAPS 后人工处置或换任务。必须在预算/批次逻辑之前拒绝。
    if reason == "task_hard_cap":
        trig = state.get("trigger") if isinstance(state.get("trigger"), dict) else {}
        raise QuotaError(
            f"任务硬顶不可恢复（reason=task_hard_cap，scope=task，stage={state.get('stage')}，"
            f"task={trig.get('task')}，已用 {trig.get('task_used')}/"
            f"上限 {trig.get('task_hard_cap')}）：任务局部硬顶是绝对上限，"
            "不能用 --batch-id 批次扩展恢复；请人工核查（必要时调整 TASK_HARD_CAPS"
            "并重开审批），暂停件保留不删。")
    rows = call_lines(read_lines(ns.ledger_path_fn()))
    used = max((r["global_used_after"] for r in rows), default=0)
    if reason in ("batch_budget_reached", "global_hard_cap") or used >= ns.normal_budget:
        if not batch_id:
            raise QuotaError("预算类恢复必须同时给 --batch-id 指向新批次批准凭据")
        approval = load_approval(batch_id, ns.approvals_dir_fn(),
                                 expected_phase=ns.phase)
        if (ns.normal_budget < ns.hard_cap
                and used >= ns.normal_budget
                and not approval.get("beyond_normal")):
            raise QuotaError(
                f"{ns.normal_budget}→{ns.hard_cap} 区间恢复：新批次凭据必须 "
                "--beyond-normal 开具")
    audit = ns.quota_dir_fn() / "resume_audit.jsonl"
    with open(audit, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts_iso": _now_iso(), "ledger_phase": ns.phase,
                             "ticket": ticket,
                             "reason": reason, "batch_id": batch_id,
                             "global_used": used}, ensure_ascii=False) + "\n")
    os.chmod(audit, 0o600)
    pause.unlink()
    return audit


def _namespace_for_cli(phase: int) -> _LedgerNamespace:
    if phase == LEDGER_PHASE25:
        return PHASE25_NAMESPACE
    if phase == LEDGER_PHASE26:
        return PHASE26_NAMESPACE
    if phase == LEDGER_PHASE27:
        return PHASE27_NAMESPACE
    if phase == LEDGER_PHASE281:
        return PHASE281_NAMESPACE
    if phase == LEDGER_RSI_R0:  # RSI-R0：2900 命名空间（campaign 由 env 选定）
        return RSI_R0_NAMESPACE
    if phase == LEDGER_RSI_R01:  # RSI-R0.1：2901（campaign 由 env 选定）
        return RSI_R01_NAMESPACE
    if phase == LEDGER_RSI_R02:  # RSI-R0.2：2902（campaign 由 env 选定）
        return RSI_R02_NAMESPACE
    if phase == LEDGER_RSI_R1:  # RSI-R1：2903（campaign 由 env 选定）
        return RSI_R1_NAMESPACE
    if phase == LEDGER_RSI_R12:  # RSI-R1.2：2904（campaign 由 env 选定）
        return RSI_R12_NAMESPACE
    if phase == LEDGER_RSI_S0:  # RSI-S0：2908（单阶段，无 campaign）
        return RSI_S0_NAMESPACE
    if phase == LEDGER_RSI_S1:  # RSI-S1：2909（单阶段，无 campaign）
        return RSI_S1_NAMESPACE
    return PHASE2_NAMESPACE


def main(argv: "list[str] | None" = None) -> int:
    p = argparse.ArgumentParser(
        description="配额账本（批准凭据/恢复/计数；Phase 1/2/2.5/2.6/2.7/2.8.1、"
                    "RSI-R0/R0.1/R0.2 账已封存；2903 为 RSI-R1 旧账（R1.1 已结案，"
                    "只读纪律）；--ledger-phase 2904 走 RSI-R1.2 独立新账；"
                    "2908 为 RSI-S0 探针账（硬帽 12））")
    # 缺省 2：Phase 1/2 所有既有 CLI 用法逐字节不变；25/26/27/281/2900/2901/2902
    # 为封存账，2903 为 R1 独立新账（唯一可写）。
    p.add_argument("--ledger-phase", type=int, default=LEDGER_PHASE,
                   choices=(LEDGER_PHASE, LEDGER_PHASE25, LEDGER_PHASE26,
                            LEDGER_PHASE27, LEDGER_PHASE281, LEDGER_RSI_R0,
                            LEDGER_RSI_R01, LEDGER_RSI_R02, LEDGER_RSI_R1,
                            LEDGER_RSI_R12, LEDGER_RSI_S0,
                            LEDGER_RSI_S1),
                   help=("台账期：2=Phase 2 封存前旧账（缺省），25=Phase 2.5 "
                         "封存账，26=Phase 2.6 封存账，27=Phase 2.7 封存账，"
                         "281=Phase 2.8.1 封存账，2900=RSI-R0 封存账，"
                         "2901=RSI-R0.1 封存账，2902=RSI-R0.2 封存账，"
                         "2903=RSI-R1 旧账（R1.1 已结案），2904=RSI-R1.2 独立新账"))
    sub = p.add_subparsers(dest="cmd", required=True)

    # Task0：--task choices 取各期 caps 并集仅为通过 argparse；写侧 write_approval
    # 再按 --ledger-phase 的本命名空间严格校验（task 9 在不同期 cap 不同，绝不并表）。
    all_tasks = sorted(set(PHASE1_TASK_CAPS) | set(PHASE2_TASK_CAPS)
                       | set(PHASE25_TASK_CAPS) | set(PHASE26_TASK_CAPS)
                       | set(PHASE27_TASK_CAPS) | set(PHASE281_TASK_CAPS)
                       | set(RSI_R0_TASK_CAPS) | set(RSI_R01_TASK_CAPS)
                       | set(RSI_R02_TASK_CAPS) | set(RSI_R1_TASK_CAPS)
                       | set(RSI_R12_TASK_CAPS))
    pa = sub.add_parser("approve", help="写入一批书面批准凭据（显式参数，无默认值）")
    pa.add_argument("--batch-id", required=True)
    pa.add_argument("--task", type=int, required=True, choices=all_tasks)
    pa.add_argument("--stage", required=True,
                    choices=("macro_ideation", "coding_debug", "visual_rollout"))
    pa.add_argument("--approved", type=int, required=True)
    pa.add_argument("--beyond-normal", action="store_true",
                    help="分层缓冲区间批次（仅 Phase 2 旧口径生效）")
    pa.add_argument("--note", required=True, help="书面批准出处/要点（必填）")

    pr = sub.add_parser("resume", help="凭显式 uuid 票解除暂停态")
    pr.add_argument("--ticket", required=True)
    pr.add_argument("--batch-id", default=None)

    st = sub.add_parser("status", help="打印当前计数与暂停态，不触网不写账")

    args = p.parse_args(argv)
    ns = _namespace_for_cli(args.ledger_phase)
    try:
        if args.cmd == "approve":
            path = write_approval(batch_id=args.batch_id, task=args.task,
                                  stage=args.stage, approved=args.approved,
                                  beyond_normal=args.beyond_normal, note=args.note,
                                  namespace=ns)
            print(f"[quota] 批次凭据已写（0600，ledger 期 {ns.phase}）：{path}")
            return 0
        if args.cmd == "resume":
            path = resume(ticket=args.ticket, batch_id=args.batch_id, namespace=ns)
            print(f"[quota] 暂停已解除，恢复流水：{path}")
            return 0
    except QuotaError as exc:
        # G-11/G-14：任务硬顶/损坏件/凭据问题给明确文案 + 退出码 2（不打 traceback）。
        print(f"[quota ERROR] {exc}", file=sys.stderr)
        return 2
    rows = read_lines(ns.ledger_path_fn())
    # 严格机判只用于 phase25/phase26 新账（validate_ledger_rows 契约：Phase 1/2
    # 封存账不拿本判据回溯）；旧账 status 只汇总、不判序。phase26 额外放行
    # 开账 selfcheck 行（占 seq、不计实呼）。
    # C-2 站点 1542-1543：严格机判对 2.5/2.6/2.7 新账一律开（方法单一源）；
    # 开账 selfcheck 行的放行**仍只给 2.6/2.7**——2.5 账无此行，放行会无声
    # 放宽其既有判据（不动历史口径）。
    summary = ledger_summary(
        rows, validate=ns.in_sealed_set_for_read(),
        # CR-36：RSI-R1/R1.2 与其他新账同口径——开账 selfcheck 行（占 seq、
        # 不计实呼）必须能在严格机判下通过，否则 status 报 LedgerSequenceError。
        allow_events=(("selfcheck",)
                      if ns.phase in (LEDGER_PHASE26, LEDGER_PHASE27,
                                      LEDGER_PHASE281, LEDGER_RSI_R0,
                                      LEDGER_RSI_R01, LEDGER_RSI_R02,
                                      LEDGER_RSI_R1, LEDGER_RSI_R12) else ()))
    # G-14：只读 status 也要把损坏件显式报成 pause_corrupt，不许崩溃或当无暂停。
    pause_view: Any
    try:
        pause_view = is_paused(state_path=ns.pause_path_fn())
    except PauseStateCorruptError as exc:
        pause_view = {"corrupt": str(exc)}
    print(json.dumps({"ledger_phase": ns.phase,
                      "ledger_path": str(ns.ledger_path_fn()),
                      "global_used": summary["seq_last"] or 0,
                      "normal_budget": ns.normal_budget,
                      "hard_cap": ns.hard_cap,
                      "task_caps": dict(sorted(ns.task_caps.items())),
                      "call_rows": summary["call_rows"],
                      "blocked_rows": summary["blocked_rows"],
                      # blocked_lines 为旧键名别名（Phase 2 status 输出兼容）。
                      "blocked_lines": summary["blocked_rows"],
                      "calls_by_task": summary["calls_by_task"],
                      "paused": pause_view}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
