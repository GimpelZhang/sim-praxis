"""评审 2026-11-28 L5-01：kb_integration 守卫统一到收集期 gate 的回归测试。

修复点：``tests/conftest.py::pytest_collection_modifyitems`` 原本只 deselect
``container`` / ``milestone_closeout``，不含 ``kb_integration``；于是仅靠体内
``require_kb_integration()`` 自 skip 的用例在裸跑时仍会被收集并真实触达活数据层/
docker/``check_solutions.py``——漏写守卫即变假失败。

本测试直接驱动该 hook：构造带/不带 kb_integration 标记的假 item，验证
``SIMPRAXIS_KB_INTEGRATION`` 未置 1 时该标记被 deselect、置 1 时被保留，
且无标记用例恒保留（防止 gate 误伤）。
"""
from __future__ import annotations

from tests.conftest import pytest_collection_modifyitems


class _FakeItem:
    """最小 item：只需 ``get_closest_marker``，与 conftest hook 的用法一致。"""

    def __init__(self, marker: str | None) -> None:
        self._marker = marker

    def get_closest_marker(self, name: str):
        return object() if name == self._marker else None


class _FakeHook:
    def __init__(self) -> None:
        self.deselected: list[object] = []

    def pytest_deselected(self, items) -> None:  # noqa: D401 - 与 pytest hook 同名
        self.deselected.extend(items)


class _FakeConfig:
    def __init__(self) -> None:
        self.hook = _FakeHook()


def _run_hook(markers: list[str | None]):
    """跑一次 hook，返回 (保留 items, 被 deselect 的 markers)。"""
    items = [_FakeItem(m) for m in markers]
    config = _FakeConfig()
    pytest_collection_modifyitems(config, items)
    kept = [it._marker for it in items]
    dropped = [it._marker for it in config.hook.deselected]
    return kept, dropped


def test_kb_integration_deselected_without_flag(monkeypatch):
    # 显式清掉开关（shell 里可能残留），确保进入「裸跑」语义
    monkeypatch.delenv("SIMPRAXIS_KB_INTEGRATION", raising=False)
    kept, dropped = _run_hook(["kb_integration", None])
    assert "kb_integration" not in kept          # 收集期被剔除
    assert dropped == ["kb_integration"]         # 走的是 deselect 而非 skip
    assert None in kept                           # 无标记用例不受影响


def test_kb_integration_kept_with_flag(monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_KB_INTEGRATION", "1")
    kept, dropped = _run_hook(["kb_integration", None])
    assert "kb_integration" in kept
    assert dropped == []
    assert None in kept


def test_flag_value_must_be_exact_one(monkeypatch):
    # 非 "1"（如 "0"/"true"）一律视为关闭——与既有 container gate 同一口径。
    monkeypatch.setenv("SIMPRAXIS_KB_INTEGRATION", "0")
    kept, dropped = _run_hook(["kb_integration"])
    assert kept == []
    assert dropped == ["kb_integration"]


def test_other_gates_still_independent(monkeypatch):
    # kb_integration 开启不应顺带放行 container / milestone_closeout。
    monkeypatch.setenv("SIMPRAXIS_KB_INTEGRATION", "1")
    monkeypatch.delenv("SIMPRAXIS_CONTAINER", raising=False)
    monkeypatch.delenv("SIMPRAXIS_MILESTONE_CLOSEOUT", raising=False)
    kept, dropped = _run_hook(["kb_integration", "container",
                               "milestone_closeout", None])
    assert kept == ["kb_integration", None]
    assert set(dropped) == {"container", "milestone_closeout"}


def test_kb_integration_marker_registered():
    # 标记必须在 pytest_configure 注册，否则未知标记会告警（-W error 下即红）。
    # 借用 conftest 的注册函数对假 config 跑一遍，确认写入包含 kb_integration。
    from tests.conftest import pytest_configure

    seen: list[str] = []

    class _Cfg:
        def addinivalue_line(self, name: str, line: str) -> None:
            seen.append(line)

    pytest_configure(_Cfg())
    assert any(line.startswith("kb_integration:") for line in seen)
