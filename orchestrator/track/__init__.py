"""Track 任务域（S2e）：两类闭环 + 验收判据。

模块边界：
* ``acceptance`` —— 纯函数验收判据（Track 1 复现包 / Track 2 答案报告）；
* ``engineering_loop`` —— Track 1 工程闭环 E0–E5（状态机 + 触点调度，全部回调注入）；
* ``question_loop`` —— Track 2 问答闭环 R0–R4（拆解 → 选最小可验证主张 → 研究闭环 → 报告）。

本包不含模型 ID 字面量、不直接发网关请求：所有 LLM 触点经 ``touchpoint`` 回调
（生产上是 ``orchestrator.hk.touchpoints`` 的 headless 会话），付费记账在网关侧。
"""
from __future__ import annotations

from orchestrator.track.acceptance import (  # noqa: F401
    Verdict,
    accept_engineering,
    accept_question,
    engineering_evidence,
    level_of,
    question_evidence,
)

__all__ = ["Verdict", "accept_engineering", "accept_question", "level_of",
           "engineering_evidence", "question_evidence"]
