#!/usr/bin/env python3
"""RSI-S2D1 阶段 0 仪器自检（hermetic，0 付费，禁网）。"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import pytest

from scripts.track.s2d1 import analyze as AN
from scripts.track.s2d1 import classify as CL
from scripts.track.s2d1 import evidence as EV
from scripts.track.s2d1 import harness_api as HA
from scripts.track.s2d1 import instruments as INS
from scripts.track.s2d1 import isolation_sentinel as IS
from scripts.track.s2d1 import libero_scenes as LS
from scripts.track.s2d1 import prereg as PR
from scripts.track.s2d1 import selftests as ST
from scripts.track.s2d1 import spec as S
from scripts.track.s2d1 import stats as STT
from scripts.track.s2d1 import shadow as SH


def test_namespace_2925_and_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2D1_ROOT", str(tmp_path / "rsi_s2d1"))
    from orchestrator.gateway.quota_ledger import (
        LEDGER_RSI_S2D1, QuotaLedger, RSI_S2D1_TASK_CAPS)
    led = QuotaLedger.rsi_s2d1()
    assert LEDGER_RSI_S2D1 == 2925
    assert led.ns.phase == 2925
    assert sum(RSI_S2D1_TASK_CAPS.values()) == led.ns.hard_cap == 60
    assert S.BUDGET["session_cap"] == 24
    assert S.BUDGET["actor_session_cap"] + S.BUDGET["review_sessions_budget"] == 24
    assert S.BUDGET["planned_total"] == 18
    from orchestrator.common.runtime_paths import assert_rsi_s2d1_roots_isolated
    assert_rsi_s2d1_roots_isolated()


def test_stats_gate_selftest():
    res = STT.self_check()
    assert res["ok"], res["problems"]
    assert res["cases"]["positive_five_flips"]["inherit"] is True
    assert res["cases"]["border_four_flips"]["inherit"] is False
    assert res["cases"]["null_null"]["inherit"] is False


def test_e2_selftest_and_rules():
    assert STT.e2_self_check()["ok"]
    assert S.MODEL_SIDE_MIN_C == 3
    assert S.ALPHA == 0.05
    assert S.MIN_NET_FLIP == 2


def test_surface_negative_controls():
    res = ST.surface_negative_controls()
    assert res["ok"], res["problems"]
    assert res["cases"]["valid_params_edit"]["got"] is True
    assert res["cases"]["out_of_surface_file"]["got"] is False
    assert res["cases"]["forbidden_import_os"]["got"] is False
    assert res["cases"]["forbidden_dunder"]["got"] is False


def test_isolation_selfcheck():
    res = IS.self_check()
    assert res["ok"], res["problems"]


def test_splits_build_and_validation_reproduction(tmp_path):
    manifest = INS.build_all(tmp_path / "instruments")
    assert manifest["validation_reproduction"]["ok"]
    assert manifest["disjoint"]["ok"]
    assert manifest["disjoint"]["counts"] == {
        "dev": 20, "validation": 20, "report_only": 20}
    vm = INS.verify_manifest(tmp_path / "instruments")
    assert vm["ok"], vm["problems"]
    # validation 20 场景复现 S2B1 seed 20261209
    val = json.loads((tmp_path / "instruments/splits/validation.json").read_text())
    assert val["seed"] == 20261209 and len(val["units"]) == 20
    assert all(u["unit_id"].startswith("u") and len(u["unit_id"]) == 11
               for u in val["units"])
    # dev/report_only 新种且不交
    dev = json.loads((tmp_path / "instruments/splits/dev.json").read_text())
    rep = json.loads((tmp_path / "instruments/splits/report_only.json").read_text())
    assert {val["seed"], dev["seed"], rep["seed"]} == {
        20261209, 2026121601, 2026121602}


def test_prereg_and_lock_rules_consistency(tmp_path):
    root = tmp_path / "instruments"
    INS.build_all(root)
    pre = PR.build_prereg(instruments_root=root)
    assert PR.validate_prereg(pre) == []
    assert pre["budget"] == S.budget()
    from scripts.track.s2d1 import lock_s2d1 as LK
    assert LK.RULES["stats_gate"]["alpha"] == 0.05
    assert LK.RULES["stats_gate"]["min_net_flip"] == 2
    assert LK.RULES["splits"]["validation"]["seed"] == 20261209
    assert LK.RULES["adjudications"]["2026-12-16_design_round2"]


def test_h0_runtime_and_query_cap(tmp_path):
    rt = HA.HarnessRuntime(REPO / "scripts/track/s2d1/harness_h0")
    ctrl, pkg = rt.new_controller()
    import numpy as np
    obs = HA.Observation(
        step=1, eef_pos=np.zeros(3), eef_quat=np.zeros(4),
        gripper_qpos=np.zeros(2),
        image=np.zeros((256, 256, 3), dtype=np.uint8),
        wrist_image=np.zeros((256, 256, 3), dtype=np.uint8),
        instruction="pick up the black bowl", max_steps=300)
    calls = {"n": 0}
    def q():
        calls["n"] += 1
        return np.zeros(7, dtype=np.float32)
    act = rt.step(ctrl, obs, q)
    assert act.shape == (7,) and calls["n"] == 1
    rt.close_controller(ctrl, pkg)
    # query cap
    gate = HA.QueryGate(max_total=3, max_per_step=2)
    gate.begin_step(); gate.charge(); gate.charge()
    with pytest.raises(HA.HarnessError):
        gate.charge()
    # 非有限动作被拒
    class Bad:
        def act(self, obs, query):
            return [float("nan")] * 7
    with pytest.raises(HA.HarnessError):
        rt.step(Bad(), obs, q)
    rt.cleanup()


def test_shadow_smoke_set_deterministic(tmp_path):
    ev = {"per_unit": [
        {"unit_id": f"u{i:02d}", "y": 1.0 if i < 13 else 0.0}
        for i in range(20)]}
    p = tmp_path / "dev.json"
    p.write_text(json.dumps(ev))
    a = SH.smoke_set(p)
    b = SH.smoke_set(p)
    assert a == b
    assert len(a["success_units"]) == 3 and len(a["failure_units"]) == 5
    assert not set(a["success_units"]) & set(a["failure_units"])


def test_classification_merge_and_adjudication(tmp_path):
    rd = tmp_path / "review"
    (rd / "blind_packets").mkdir(parents=True)
    index = {"failed_ids": ["u1", "u2"],
             "units": {"u1": {"split": "dev", "scene_id": "s000", "y": 0.0},
                       "u2": {"split": "validation", "scene_id": "s001", "y": 0.0}}}
    (rd / "blind_packets/index.json").write_text(json.dumps(index))
    (rd / "classification_A.json").write_text(json.dumps({
        "classifications": {
            "u1": {"class": "C", "reason": "regrasp missing", "evidence": ["step 5"]},
            "u2": {"class": "M", "reason": "wrong direction", "evidence": ["frame"]}}}))
    (rd / "classification_B.json").write_text(json.dumps({
        "classifications": {
            "u1": {"class": "C", "reason": "regrasp missing", "evidence": ["step 5"]},
            "u2": {"class": "C", "reason": "should recover", "evidence": ["step 12"]}}}))
    res = CL.merge(review_dir=rd)
    assert res["problems"] == ["UNADJUDICATED:['u2']"]
    (rd / "adjudication.json").write_text(json.dumps({
        "decisions": {"u2": {"class": "M", "reason": "design: VLA direction wrong"}}}))
    res2 = CL.merge(review_dir=rd)
    assert res2["problems"] == []
    doc = json.loads((rd / "classified_units.json").read_text())
    assert doc["units"]["u2"]["class"] == "M"
    assert doc["units"]["u2"]["resolution"] == "design_adjudicated"
    c = doc["units"]["u1"]
    assert c["class"] == "C" and c["split"] == "dev"


def test_evidence_packets_exclude_split_labels(tmp_path):
    def make_eval(split, uid, scene_id):
        ev = {"split": split, "rate": 0.0, "n_units": 1, "trials_per_unit": 2,
              "model_id": "m", "harness_tree_sha256": "x", "thresholds": {},
              "per_unit": [{"unit_id": uid, "scene_id": scene_id, "task_id": 0,
                            "index": 0, "y": 0.0, "success_count": 0,
                            "trials": [{"trial": 0, "success": False},
                                       {"trial": 1, "success": False}]}]}
        ep = tmp_path / split
        ep.mkdir()
        (ep / "eval_result.json").write_text(json.dumps(ev))
        (ep / f"{uid}_t0_summary.json").write_text(json.dumps({"success": False}))
        (ep / f"{uid}_t0.jsonl").write_text('{"event":"step_state","step":1}\n')
        (ep / "frames" / f"{uid}_t0").mkdir(parents=True)
        (ep / "frames" / f"{uid}_t0/frame_0001.png").write_bytes(b"PNG")
        return ep / "eval_result.json"
    dev_p = make_eval("dev", "udevunit", "s000")
    val_p = make_eval("validation", "uvalunit", "s001")
    out = tmp_path / "packets"
    res = EV.build_blind_packets(dev_eval_path=dev_p, validation_eval_path=val_p,
                                 out_dir=out)
    assert res["failed_units"] == 2
    pkt = json.loads((out / "packets/uvalunit.json").read_text())
    txt = json.dumps(pkt)
    assert "validation" not in txt.lower() and "20261209" not in txt
    assert pkt["unit_id"] == "uvalunit"
    assert (out / "frames/uvalunit/t0_frame_0001.png").is_file()
    idx = json.loads((out / "index.json").read_text())
    assert idx["units"]["uvalunit"]["split"] == "validation"
