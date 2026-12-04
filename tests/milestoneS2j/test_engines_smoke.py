"""真实平台引擎零付费冒烟（AC-02/AC-09 前置）：只跑 1 条件 × 1 block。"""
from __future__ import annotations

from scripts.track.s2j import campaigns as C
from scripts.track.s2j.engines import (DETERMINISTIC_TOL, make_engine,
                                       platform_tolerance)


def test_mujoco_engine_smoke(tmp_path):
    camp = C.get_campaign("MS1")
    plan = C.registered_spec(camp)
    plan["conditions"] = plan["conditions"][:1]
    plan["n_block"] = 1
    manifest = make_engine(camp).run_batch(
        plan, {"observations_root": tmp_path / "MS1"})
    assert len(manifest["runs"]) == 1
    value = float(manifest["runs"][0]["value"])
    assert 0.1 < value < 10.0  # 单摆周期量级


def test_platform_tolerance_layers():
    assert platform_tolerance(C.get_campaign("MS1")) == DETERMINISTIC_TOL
    # 随机平台读实测 floor（exists 时）或保守 0.5；两者都 > 解析容差
    assert platform_tolerance(C.get_campaign("MS3")) > DETERMINISTIC_TOL
