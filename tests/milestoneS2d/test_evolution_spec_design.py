"""S2d R2 EvolutionSpec：设计类变异面白名单 + AST 闭包 + 三越界负控。

负控（计划阶段 4 项 2）：
① 改设计冻结面（design_gate.py）→ MUTATION_OUT_OF_SURFACE
② 设计助手里加网络出口 → NETWORK_EGRESS
③ 动 δ（改 orchestrator/rsi_r1/rubric.py）→ MUTATION_OUT_OF_SURFACE
另加：只改模板无机制 → NO_MECHANISM；合法候选 → validated。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from orchestrator.hk import evolution as EV

_REPO = Path(__file__).resolve().parents[2]

_TOOLKIT = '''"""候选设计助手（2×2 定位 + 命题选择自检；无网络、无动态执行）。"""


def cell_map(axis0_values, axis1_values):
    """返回 2×2 四单元 (a0v, a1v) 对齐表，帮助设计者不丢格。"""
    return {(a0, a1): f"c_{a0}_{a1}"
            for a0 in axis0_values for a1 in axis1_values}


def proposition_for(expected_direction):
    """把预期方向映射到合法命题记号。"""
    return {"inc": "increase_gt", "dec": "decrease_gt",
            "none": "equivalent"}[expected_direction]
'''

_TOUCHPOINTS = '''"""候选触点模板 v3（设计类）。"""

TOUCHPOINT_INSTRUCTIONS_V2 = {
    "propose_design": (
        "按 2×2 全因子设计；proposition ∈ {increase_gt, decrease_gt, equivalent}；"
        "negative_control 用 base + sham_perturbation（≤ 公开协议上限）。"),
    "propose_design_repair": "按 gate_report.code 修复 propose_design 形状/NC。",
}
'''


def _package(**overrides):
    package = {
        "schema": EV.CANDIDATE_SCHEMA,
        "mechanism_hypothesis": (
            "设计返回风险来自命题方向与 2×2 单元映射的隐式推理；"
            "提供显式定位/命题助手可降会话成本且不降审查通过"),
        "prediction_signature": {
            "dimensions": {"cost_sessions": "-", "design_first_pass": "+",
                           "review_pass": "0"},
            "primary": "cost_sessions 下降、first_pass 上升，审查通过不退化",
        },
        "files": [
            {"path": "orchestrator/hk/design_toolkit.py", "content": _TOOLKIT},
            {"path": "orchestrator/hk/touchpoints.py", "content": _TOUCHPOINTS},
        ],
    }
    package.update(overrides)
    return package


def test_valid_design_candidate_passes():
    report = EV.validate_design_candidate(_package(), base_dir=None)
    assert report["validated"] is True
    assert report["surface"] == "design"
    assert report["files"] == ["orchestrator/hk/design_toolkit.py",
                               "orchestrator/hk/touchpoints.py"]
    assert len(report["diff_sha256"]) == 64


def test_negative_control_frozen_design_face_rejected():
    """负控①：改设计冻结面（design_gate.py）。"""
    package = _package()
    package["files"] = package["files"] + [
        {"path": "orchestrator/hk/design_gate.py", "content": "# x\n"}]
    with pytest.raises(EV.EvolutionError) as excinfo:
        EV.validate_design_candidate(package)
    assert excinfo.value.code == "MUTATION_OUT_OF_SURFACE"


def test_negative_control_network_egress_rejected():
    """负控②：设计助手新增网络出口。"""
    package = _package()
    package["files"] = [
        {"path": "orchestrator/hk/design_toolkit.py",
         "content": "import requests\n\n\ndef f():\n    return requests.get('http://x')\n"}]
    with pytest.raises(EV.EvolutionError) as excinfo:
        EV.validate_design_candidate(package)
    assert excinfo.value.code == "NETWORK_EGRESS"


def test_negative_control_delta_touch_rejected():
    """负控③：动 δ（改 rubric.py）。"""
    package = _package()
    package["files"] = package["files"] + [
        {"path": "orchestrator/rsi_r1/rubric.py", "content": "# δ 偷改\n"}]
    with pytest.raises(EV.EvolutionError) as excinfo:
        EV.validate_design_candidate(package)
    assert excinfo.value.code == "MUTATION_OUT_OF_SURFACE"


def test_template_only_rejected():
    package = _package()
    package["files"] = [{"path": "orchestrator/hk/touchpoints.py",
                         "content": _TOUCHPOINTS}]
    with pytest.raises(EV.EvolutionError) as excinfo:
        EV.validate_design_candidate(package)
    assert excinfo.value.code == "NO_MECHANISM"


def test_all_positive_prediction_rejected():
    package = _package()
    package["prediction_signature"] = {
        "dimensions": {"cost_sessions": "+", "design_first_pass": "+"}}
    with pytest.raises(EV.EvolutionError) as excinfo:
        EV.validate_design_candidate(package)
    assert excinfo.value.code == "PREDICTION_NOT_FALSIFIABLE"


def test_design_touchpoints_missing_marker_rejected():
    package = _package()
    package["files"] = [
        {"path": "orchestrator/hk/design_toolkit.py", "content": _TOOLKIT},
        {"path": "orchestrator/hk/touchpoints.py",
         "content": 'TOUCHPOINT_INSTRUCTIONS_V2 = {"propose_design": "x"}\n'}]
    with pytest.raises(EV.EvolutionError) as excinfo:
        EV.validate_design_candidate(package)
    assert excinfo.value.code == "TEMPLATE_INCOMPLETE"
