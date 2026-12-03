"""S2i D'' 参照仪器验证（AC-06 前身）：五类 regime 解析/参照自洽 + 变体标度。

纯 MuJoCo 计算，无网络无付费。slow-ish（每类数秒）；守护 ref_physics 一旦被改坏即红。
"""
from __future__ import annotations

import pytest

pytest.importorskip("mujoco")

from scripts.track.s2i.items import ref_physics as R  # noqa: E402
from scripts.track.s2i import dset  # noqa: E402


def test_dset_is_five_distinct_regimes():
    assert dset.DSET_IDS == ("E1", "E2", "E3", "E4", "E5")
    regimes = [t["regime"] for t in dset.DSET]
    assert len(set(regimes)) == 5, "五类 regime 必须互异"


@pytest.mark.parametrize("kind,tol", [
    ("pendulum", 0.01), ("spring", 0.01), ("damped", 0.01), ("incline", 0.01),
    ("projectile", 0.01),
])
def test_analytic_kinds_match(kind, tol):
    res = R.KINDS[kind](mass=0.05, g=9.81, k=50.0, length=0.5, angle_deg=20.0,
                        vx=3.0, vz=4.0, c=0.05)
    assert res["rel_error"] is not None
    assert res["rel_error"] < tol, f"{kind} rel_error={res['rel_error']} >= {tol}"


def test_coupled_transfers_energy():
    res = R.run_coupled(mass=0.05, k=50.0, kc_solref=0.02)
    # m2 收到显著能量（单振子模板在此为 0）——>0.3 即证耦合成立
    assert res["energy_transfer_ratio"] > 0.3, res


def test_variant_changes_metric():
    # E1：L 4× → T 2×（√L 标度）
    a = R.run_pendulum(length=0.5, mass=0.05, g=9.81)["period_s"]
    b = R.run_pendulum(length=2.0, mass=0.05, g=9.81)["period_s"]
    assert abs(b / a - 2.0) < 0.05
    # E2：k 4× → T 1/2
    a = R.run_spring(mass=0.05, k=50.0)["period_s"]
    b = R.run_spring(mass=0.05, k=200.0)["period_s"]
    assert abs(b / a - 0.5) < 0.05
