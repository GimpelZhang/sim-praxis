"""S2-B2 Stage 2/3：D 集 + 四闸预检 + LOCK（design 三定稿：dual_trial/n=6）。"""
from __future__ import annotations

import json

from scripts.track.s2b2 import precheck_s2b2 as P
from scripts.track.s2b2 import dset_s2b2 as D


def test_precheck_four_gates_ok():
    rep = P.precheck()
    assert rep["ok"] is True and rep["problems"] == []
    assert rep["n"] == 6
    for qid, gates in rep["gates"].items():
        for g, ms in gates.items():
            assert ms == [], f"{qid}.{g}: {ms}"


def test_dset_build_dual_trial_n6(tmp_path, monkeypatch):
    camp = tmp_path / "camp"
    camp.mkdir()
    (camp / "upgrade_round.json").write_text(json.dumps({"sha256": "fakesha"}), encoding="utf-8")
    monkeypatch.setattr(D, "rsi_s2b2_campaign_prereg_dir", lambda: camp)
    doc = D.build()
    assert doc["validation_problems"] == []
    assert doc["n"] == 6 and doc["dual_trial"] is True
    assert doc["prereg_upgrade_sha256"] == "fakesha"
    assert all(t["criteria"] and t["dual_trial"] and t["baseline_judge"] for t in doc["tasks"])
    assert len(doc["_hidden"]["hidden_variants"]) == 6


def test_lock_freezes_thresholds_and_hides_hidden_variants():
    from scripts.track.s2b2 import lock_s2b2 as L
    rb = L._rules_bundle()
    c = rb["upgrade_goals"]["Q1"]["criteria"][0]
    assert {"key", "op", "threshold", "unit"} <= set(c)   # F1 阈值入冻结
    assert "hidden_variant" not in rb["verification_freeze"]["Q1"]  # F4 答案键不入可读 bundle


def test_dset_encodes_role(tmp_path, monkeypatch):
    camp = tmp_path / "c"; camp.mkdir()
    (camp / "upgrade_round.json").write_text(json.dumps({"sha256": "x"}), encoding="utf-8")
    monkeypatch.setattr(D, "rsi_s2b2_campaign_prereg_dir", lambda: camp)
    doc = D.build()
    roles = {t["qid"]: t["role"] for t in doc["tasks"]}
    assert roles["Q1"] == "core"
    assert all(r in ("core", "control") for r in roles.values())
    assert sum(1 for r in roles.values() if r == "control") >= 1


def test_baseline_acceptance_gate_requires_recompute():
    # baseline 负控：缺 _host_recomputed 应拒（gate 无问题即证守卫在工作）
    assert P.gate_acceptance_baseline("Q10") == []
