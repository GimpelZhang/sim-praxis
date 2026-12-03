"""S2i LOCK 守卫：build/verify 自洽、h_set 0600、reviewer 签门。

用 tmp 根隔离（SIMPRAXIS_RSI_S2I_ROOT）避免碰真实 /mnt 数据层。
"""
from __future__ import annotations

import json
import os

import pytest

pytest.importorskip("mujoco")

from scripts.track.s2i import lock_s2i as L


@pytest.fixture()
def tmp_root(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2I_ROOT", str(tmp_path))
    return tmp_path / "prereg" / "baseline"


def test_build_verify_and_perms(tmp_root):
    info = L.build(rev=1)
    assert len(info["rules_sha256"]) == 64
    res = L.verify()
    assert res["problems"] == []
    assert res["signers"] == ["executor"]
    assert res["reviewer_signed"] is False
    assert res["ready_for_paid"] is False          # 未双签 → 不可付费
    h = tmp_root / "h_set.json"
    assert oct(h.stat().st_mode & 0o777) == "0o600"
    # h_set 含五任务期望
    doc = json.loads(h.read_text())
    assert set(doc["tasks"]) == {"E1", "E2", "E3", "E4", "E5"}


def test_tamper_h_set_detected(tmp_root):
    L.build(rev=1)
    h = tmp_root / "h_set.json"
    doc = json.loads(h.read_text())
    doc["tasks"]["E1"]["expected_official"] = 999.0
    h.write_text(json.dumps(doc))
    res = L.verify()
    assert any("h_set 漂移" in p for p in res["problems"])
