"""L2-08 收尾：agentic 模型缝在发前把 max_tokens 钳到 token 帽内剩余。

评审发现（L2-08）：`caps.BudgetTracker` 只有 post-hoc 判帽，越界那次调用已经
发生。修复在 caps 侧加了 `projected_tokens/remaining_tokens/clamp_max_tokens`，
但真正的发前钳位必须落在网关调用点；本测试钉死 `build_gateway_model` 的
`effective_max_tokens()` 在指纹与实呼两处同时生效，且无帽时行为逐字不变。
"""
from __future__ import annotations

import pytest

from orchestrator.agentic.caps import BudgetTracker, CapExceeded
from orchestrator.agentic.model import DEFAULT_MAX_TOKENS, build_gateway_model


class _FakeGateway:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def model_id(self, stage: str) -> str:
        return "unit-fake-model"

    def call(self, stage, messages, **kwargs):
        self.calls.append({"stage": stage, "messages": messages,
                           "kwargs": kwargs})
        return "模型回复", (13, 7)


def _user(content: str = "hello") -> dict:
    return {"role": "user", "content": [{"type": "text", "text": content}]}


def test_max_tokens_clamped_to_remaining_cap_before_gateway_call():
    gw = _FakeGateway()
    budget = BudgetTracker(token_cap=1500)
    budget.tokens_used = 1400  # 仅剩 100
    m = build_gateway_model(gw, budget=budget)
    m.generate([_user()])
    assert len(gw.calls) == 1
    sent = gw.calls[0]["kwargs"]["max_tokens"]
    assert sent == 100, f"发前应钳到剩余 100，实发 {sent}"
    assert sent < DEFAULT_MAX_TOKENS


def test_no_token_cap_keeps_requested_max_tokens():
    gw = _FakeGateway()
    budget = BudgetTracker()  # token_cap=0 => 不限
    m = build_gateway_model(gw, budget=budget)
    m.generate([_user()])
    assert gw.calls[0]["kwargs"]["max_tokens"] == DEFAULT_MAX_TOKENS


def test_no_budget_keeps_requested_max_tokens():
    gw = _FakeGateway()
    m = build_gateway_model(gw)  # budget=None
    m.generate([_user()])
    assert gw.calls[0]["kwargs"]["max_tokens"] == DEFAULT_MAX_TOKENS


def test_exhausted_cap_clamps_to_one_and_post_hoc_still_catches():
    gw = _FakeGateway()
    budget = BudgetTracker(token_cap=1000)
    budget.tokens_used = 1000  # 已无余量
    m = build_gateway_model(gw, budget=budget)
    # 发前钳到 1（不放宽帽），调用照发；返回后的 post-hoc 判据仍然收口。
    with pytest.raises(CapExceeded):
        m.generate([_user()])
    assert gw.calls[0]["kwargs"]["max_tokens"] == 1
