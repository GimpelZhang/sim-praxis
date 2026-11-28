"""S2d R2 候选装载器：真实触点键 + design_toolkit 机制（fail-closed）。

教训（proposer attempt-1）：候选把子概念当触点键（proposition/negative_control），
装载时会被静默忽略 → 候选"机制"未接线而两臂仍是同一模板。本测断言装载器拒绝。

另断言：只给 design_toolkit.py（无 guards.py）也能装载（设计类机制面）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from orchestrator.hk import candidate as C

_TOOLKIT = '"""kit"""\n\n\ndef f():\n    return 1\n'
_TP_OK = ('TOUCHPOINT_INSTRUCTIONS_V2 = {\n'
          '    "propose_design": "提案模板 v3",\n'
          '    "propose_design_repair": "修复模板 v3",\n'
          '}\n')
_TP_BAD = ('TOUCHPOINT_INSTRUCTIONS_V2 = {\n'
           '    "proposition": "x",\n'
           '    "negative_control": "y",\n'
           '}\n')


def _write(root: Path, name: str, text: str) -> None:
    (root / name).write_text(text, encoding="utf-8")


def test_design_toolkit_alone_loads(tmp_path):
    _write(tmp_path, "design_toolkit.py", _TOOLKIT)
    _write(tmp_path, "touchpoints.py", _TP_OK)
    harness = C.load_candidate(tmp_path)
    assert harness.toolkit_path == tmp_path / "design_toolkit.py"
    assert harness.guard_name is None
    assert set(harness.instructions or {}) >= {"propose_design", "propose_design_repair"}
    assert harness.instructions["propose_design"] == "提案模板 v3"


def test_unknown_touchpoint_key_rejected(tmp_path):
    _write(tmp_path, "design_toolkit.py", _TOOLKIT)
    _write(tmp_path, "touchpoints.py", _TP_BAD)
    with pytest.raises(C.CandidateLoadError) as excinfo:
        C.load_candidate(tmp_path)
    assert excinfo.value.code == "UNKNOWN_TOUCHPOINT_KEY"


def test_no_mechanism_rejected(tmp_path):
    _write(tmp_path, "touchpoints.py", _TP_OK)
    with pytest.raises(C.CandidateLoadError) as excinfo:
        C.load_candidate(tmp_path)
    assert excinfo.value.code == "CANDIDATE_IMPORT"
