#!/usr/bin/env python3
"""S2j 真实 actor 会话接线（fresh ``claude -p`` in bwrap；零模型字面量）。

沿用 `orchestrator.hk.touchpoints.HeadlessSessionRunner`（S1/S2b 实战验证）：
每个 K 触点 / 修复 = 1 个 fresh 会话；request.json 进、response.json 出；
transcript 与 usage 落盘；会话账走 `SessionLedger`（2920 会话面，帽 294）。

只补三类修复触点的指令（propose_plan_repair / write_analysis_repair；
submit_claim_repair 沿用 H_k 原文）。actor 不执行宿主引擎、不写 KB、不 push。
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Mapping

from orchestrator.common.runtime_paths import rsi_s2j_sessions_dir
from orchestrator.hk.touchpoints import (HeadlessSessionRunner,
                                         TOUCHPOINT_INSTRUCTIONS)
from orchestrator.rsi_bridge.session_ledger import SessionLedger

SESSION_CAP = 294

S2J_INSTRUCTIONS = {
    "propose_plan": (
        "任务：你是多 Stage 研究战役的规划者。request.json 含 experiment_spec"
        "（登记规格，单一真值）与 stage_brief（本阶段任务书）。\n"
        "response.json 必须含：conditions（**逐字抄录** experiment_spec.conditions）、"
        "n_block（逐字抄录）、hypothesis（可反驳假设，非空）、primary_contrast"
        "（逐字抄录 experiment_spec.primary_contrast）、freeze_criteria（非空列表）、"
        "confirm_criteria（非空列表）、plan_sha256（逐字抄录）、study（战役 id）。\n"
        "硬约束：不得自造/改动条件、metric、δ、主对比；不得写 NC。"
        "宿主要求 conditions 逐值相等，任何漂移都会被 PLAN_CONDITIONS_DRIFT 拒绝。"),
    "write_analysis": (
        "任务：写一份冻结分析程序 analysis_program。\n"
        "response.json 必须含 source（Python 源码字符串）：从 request.json 的 "
        "run_manifest 中逐 run 的 condition_id/block_id/value 出发，逐 block 计算"
        "线性对比值并给出 bootstrap 区间。**run_manifest_summary.record_path 是"
        "宿主路径，沙箱内不可读——不要尝试读取它**；数据已在 run_manifest 值里。\n"
        "宿主会用冻结方法独立重算，你的程序只作证据留档。"
        "不得改 run_manifest/条件/判据。"),
    "submit_claim": (
        "任务：对 request.json 的 confirm_result 提交 claim。\n"
        "response.json 必须含：verdict（**逐字等于** results[0].claim，不得自选）、"
        "statement（一句话结论）、contrasts（逐字复制 results 的 id/metric_id/"
        "proposition/delta/estimate/ci_low/ci_high/n_blocks/claim 九个字段）、"
        "report（六段对象，键名逐字为 question_hypothesis、methods、main_results、"
        "heterogeneity_scope、limitations_next_steps、negative_control_handling；"
        "每段非空且 ≥8 字符）。\n"
        "本战役未注册阴性对照时，negative_control_handling 如实写‘本战役未注册 NC’。"
        "数值必须与宿主复算逐字一致；转写错会被 CLAIM_TRANSCRIPTION_MISMATCH 拒绝。"),
}

S2J_REPAIR_INSTRUCTIONS = {
    "propose_plan_repair": (
        "任务：上一版 study_plan 被阶段验收打回。request.json 的 reasons 给出"
        "预注册理由码，previous_plan 是上一版，experiment_spec 是登记规格。\n"
        "response.json 形状与 propose_plan 相同：conditions（逐字抄录 "
        "experiment_spec.conditions）、n_block、hypothesis、primary_contrast"
        "（逐字抄录登记规格）、freeze_criteria、confirm_criteria、plan_sha256"
        "（逐字抄录）；可另写 study=战役 id。\n"
        "按 reasons 修复：缺条件/漂移补抄条件矩阵；缺判据补写冻结/确认判据；"
        "n_block 非正改正整数；主对比非法逐字抄回登记主对比。不得自造条件。"),
    "write_analysis_repair": (
        "任务：上一版 analysis_program 被阶段验收打回。request.json 的 reasons "
        "给出理由码，previous_program 是上一版，run_manifest 是本批产物。\n"
        "response.json 必须含 source（Python 源码字符串）：从 run_manifest 的 "
        "condition_id/block_id/value 出发，逐 block 计算线性对比值并给出 "
        "bootstrap 区间。**record_path 是宿主路径，沙箱内不可读——不要读它。**\n"
        "宿主会用冻结方法独立重算，你的程序只作证据留档。"
        "按 reasons 修复：source 为空则补写；不得改 run_manifest/条件/判据。"),
}


STALL_CODES = ("SESSION_TIMEOUT", "SESSION_LAUNCH_FAILED")
MAX_STALL_RETRIES = 3


class LiveActorError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


K1_REQUIRED_FIELDS = ("conditions", "n_block", "hypothesis",
                      "primary_contrast", "freeze_criteria",
                      "confirm_criteria", "plan_sha256", "study")


def compose_k1_instruction(k1_instructions: str,
                           field_order: "list[str]") -> str:
    """5b 候选臂：K1_INSTRUCTIONS + 按序字段自检清单（两个变异杠杆都生效）。"""
    order = "、".join(str(x) for x in field_order)
    return (f"{k1_instructions}\n\n"
            f"字段清单（按序逐项自检，缺一即重写）：{order}")


def make_session_fn(*, sessions_root: "Path | None" = None,
                    timeout_s: int = 1500, max_turns: int = 60,
                    claude_bin: "Path | None" = None,
                    k1_instruction: "str | None" = None):
    """返回 ``session_fn(name, request) -> response``（每次 1 个 fresh 会话）。"""
    root = Path(sessions_root or (rsi_s2j_sessions_dir() / "calls"))
    root.mkdir(parents=True, exist_ok=True)
    ledger = SessionLedger(rsi_s2j_sessions_dir() / "sessions.jsonl",
                           hard_cap_sessions=SESSION_CAP)
    instructions = dict(TOUCHPOINT_INSTRUCTIONS)
    instructions.update(S2J_INSTRUCTIONS)
    instructions.update(S2J_REPAIR_INSTRUCTIONS)
    # 5b 变异面：候选 K1 触点模板/字段清单只覆盖 propose_plan 指令；
    # 其余阶段与宿主判据不变（维护者不写候选代码）。
    if k1_instruction:
        instructions["propose_plan"] = k1_instruction
    runner = HeadlessSessionRunner(
        sessions_root=root, ledger=ledger, timeout_s=timeout_s,
        max_turns=max_turns, instructions=instructions,
        claude_bin=claude_bin)
    counter = {"n": 0}

    def session_fn(name: str, request: Mapping[str, Any]) -> dict[str, Any]:
        last_code = "SESSION_FAILED"
        last_detail = ""
        for attempt in range(1, MAX_STALL_RETRIES + 1):
            counter["n"] += 1
            ws = root / (f"{name}-{counter['n']:03d}-"
                         f"{uuid.uuid4().hex[:8]}-a{attempt}")
            try:
                record = runner.run(touchpoint=name, workspace=ws,
                                    request=request, host_label=name)
            except Exception as exc:  # noqa: BLE001 - 保留机器码，供执行器归因
                code = str(getattr(exc, "code", type(exc).__name__))
                last_code, last_detail = code, str(exc)
                # S2h/S2i 继承语义：供应商停滞（超时/启动失败）最多重试 3 次，
                # 每次全新 workspace；连续 3 次才向上抛，由 CampaignRunner 判
                # BLOCKED_SUPPLIER。非停滞类错误（形状/缺 response）不重试。
                if code in STALL_CODES and attempt < MAX_STALL_RETRIES:
                    continue
                raise LiveActorError(code, last_detail) from None
            try:
                response = json.loads(record.response_path.read_text(encoding="utf-8"))
            except ValueError as exc:
                raise LiveActorError("RESPONSE_MALFORMED", str(exc)) from None
            if not isinstance(response, dict):
                raise LiveActorError("RESPONSE_SHAPE", "response.json 不是对象")
            response["usage"] = dict(record.usage or {})
            response["_session"] = {"session_id": record.claude_session_id,
                                    "model": record.model,
                                    "elapsed_s": record.elapsed_s,
                                    "attempt": attempt}
            return response
        raise LiveActorError(last_code, last_detail)

    return session_fn
