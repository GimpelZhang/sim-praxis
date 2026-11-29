"""S2e 阶段 1：可行性探针的纯逻辑回归（不跑 docker / 不联网 / 不建仿真）。

重活（MuJoCo 真步进、容器正控、网络探测）由 ``scripts/track/feasibility_probe.py``
手工/CI 外跑；这里只锁矩阵骨架与判词规则的确定性，防止「探针矩阵」被随手改坏。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_MOD_PATH = Path(__file__).resolve().parents[2] / "scripts" / "track" / "feasibility_probe.py"


def _load():
    spec = importlib.util.spec_from_file_location("feasibility_probe", _MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules.setdefault("feasibility_probe", mod)
    spec.loader.exec_module(mod)
    return mod


FP = _load()


def test_seven_undone_items_registered():
    # 记分牌：7 个未做条目（台账 D-01：计划正文「6」为算术笔误）
    assert set(FP.ITEMS) == {"T1-3", "T1-5", "T1-6", "T2-3", "T2-4", "T2-5", "T2-6"}
    assert sum(1 for m in FP.ITEMS.values() if m["track"] == "1") == 3
    assert sum(1 for m in FP.ITEMS.values() if m["track"] == "2") == 4


def test_verdict_rules():
    assert FP.verdict_for("T1-6", {"ok": True}) == "deferred"
    assert FP.verdict_for("T1-6", {"ok": False}) == "deferred"
    assert FP.verdict_for("T2-3", {"ok": True}) == "feasible"
    assert FP.verdict_for("T2-6", {"ok": True}) == "feasible"
    assert FP.verdict_for("T1-3", {"ok": True}) == "feasible_with_conditions"
    assert FP.verdict_for("T2-4", {"ok": True}) == "feasible_with_conditions"
    assert FP.verdict_for("T1-3", {"ok": False}) == "infeasible"
    # 缺 ok 键按不可行处理（fail-closed，不允许静默当作可行）
    assert FP.verdict_for("T2-3", {}) == "infeasible"


def test_first_batch_preselect_is_gazebo_plus_tactile():
    assert FP.ITEMS["T1-3"]["name"] == "Gazebo"
    assert FP.ITEMS["T2-6"]["name"] == "触觉传感器"


def test_matrix_schema_constant():
    assert FP.MATRIX_SCHEMA == "simpraxis.rsi_s2e.feasibility.v1"
    assert FP.TRACK_BASE_IMAGE == "sim-praxis/track-base:1"
