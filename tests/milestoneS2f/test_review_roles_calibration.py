"""S2f AC-08：审查仪器三角色校准（零付费确定性）：齐全→PASS，缺 shear→FAIL。"""
from __future__ import annotations

from scripts.track import review_track as RT


def test_role_calibration_ready():
    rep = RT.calibrate(RT.fake_call_factory)
    assert rep["ready"] is True
    names = {c["case"]: c for c in rep["cases"]}
    assert names["q_roles_complete"]["got"] == "PASS"
    assert names["q_roles_missing_shear"]["got"] == "FAIL"
