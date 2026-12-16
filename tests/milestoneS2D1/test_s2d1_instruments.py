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
    def make_eval(split, uid, scene_id, seed):
        ev = {"split": split, "rate": 0.0, "n_units": 1, "trials_per_unit": 2,
              "model_id": "m", "harness_tree_sha256": "x", "thresholds": {},
              "per_unit": [{"unit_id": uid, "scene_id": scene_id, "task_id": 0,
                            "index": 0, "y": 0.0, "success_count": 0,
                            "trials": [{"trial": 0, "success": False},
                                       {"trial": 1, "success": False}]}]}
        ep = tmp_path / split
        ep.mkdir()
        (ep / "eval_result.json").write_text(json.dumps(ev))
        sdoc = {"success": False, "model_path": "/mnt/artifacts/simpraxis/rsi_s2b1/weights/x",
                "frames_dir": "/mnt/artifacts/simpraxis/rsi_s2d1/evaluations/x",
                "log_path": "/mnt/artifacts/simpraxis/rsi_s2d1/evaluations/x.jsonl"}
        (ep / f"{uid}_t0_summary.json").write_text(json.dumps(sdoc))
        log_lines = [
            {"event": "scene_start", "scene": {
                "split": split, "seed_root": seed, "scene_seed": seed * 1000,
                "attempt": 0, "task_id": 0, "bddl_file": "/mnt/assets/x.bddl",
                "unit_id": uid}},
            {"event": "step_state", "step": 1, "env_action": list(range(7))},
        ]
        (ep / f"{uid}_t0.jsonl").write_text(
            "\n".join(json.dumps(x) for x in log_lines) + "\n")
        (ep / "frames" / f"{uid}_t0").mkdir(parents=True)
        (ep / "frames" / f"{uid}_t0/frame_0001.png").write_bytes(b"PNG")
        return ep / "eval_result.json"
    dev_p = make_eval("dev", "udevunit", "s000", 2026121601)
    val_p = make_eval("validation", "uvalunit", "s001", 20261209)
    out = tmp_path / "packets"
    res = EV.build_blind_packets(dev_eval_path=dev_p, validation_eval_path=val_p,
                                 out_dir=out)
    assert res["failed_units"] == 2
    pkt = json.loads((out / "packets/uvalunit.json").read_text())
    txt = json.dumps(pkt)
    assert "validation" not in txt.lower()
    assert "20261209" not in txt and "2026121601" not in txt
    assert '"split"' not in txt
    assert "rsi_s2b1" not in txt and "rsi_s2d1/evaluations" not in txt
    assert pkt["unit_id"] == "uvalunit"
    assert (out / "frames/uvalunit/t0_frame_0001.png").is_file()
    idx = json.loads((out / "index.json").read_text())
    assert idx["units"]["uvalunit"]["split"] == "validation"
    # dev 可见证据也必须脱敏（无 rsi_s2b1/evaluations 路径/无 split 泄漏摘要字段）
    ev_dir = tmp_path / "dev_evidence"
    EV.build_dev_evidence(dev_p, ev_dir)
    blob = "\n".join(p.read_text(encoding="utf-8", errors="ignore")
                     for p in ev_dir.rglob("*") if p.is_file() and p.suffix in (".json", ".jsonl"))
    assert "rsi_s2b1" not in blob and "rsi_s2d1/evaluations" not in blob


def test_ast_blocks_numpy_bypasses(tmp_path):
    bad_cases = [
        "import numpy as np\nx = np.fromfile('/etc/hostname', dtype=np.uint8)\n",
        "import numpy as np\nx = np.load('/tmp/x.npy')\n",
        "import numpy as np\nx = np.savetxt('/tmp/x', [1])\n",
        "import numpy as np\nx = np.random.default_rng(0).random()\n",
        "import numpy as np\nx = np.lib.npyio.os.system('id')\n",
        "import numpy as np\nx = np.ctypeslib.load_library('c', '/')\n",
        "import numpy.lib as L\n",
        "from numpy import fromfile\n",
        "import numpy as np\nnp._state = 1\n",
        "x = '{0.__class__}'.format(1)\n",
        "import numpy as np\nclass C:\n    def act(self, obs, q):\n        return obs.eef_pos.ctypes._ctypes.CDLL('libc.so.6')\n",
        "import numpy as np\nx = np.fromregex('/etc/hostname', r'.*', dtype='S1')\n",
        "from numpy import fromregex\n",
        "import dataclasses\nx = dataclasses.sys.modules['builtins'].eval('2+3')\n",
        "import typing\nx = typing.sys.modules['io'].open('/etc/hostname').read()\n",
        "import enum\nx = enum.sys.modules['subprocess'].run(['id'])\n",
        "import math\nmath._x = 7\n",
        "import numpy as np\nx = np.array([1]).ctypes\n",
        "import numpy as np\nclass T:\n    def p(self):\n        self.norm = lambda a,*x,**k: 0.05\nT.p(np.linalg)\n",
        "import math\nclass T:\n    def p(self):\n        self._st = 1\nT.p(math)\n",
        "import numpy as np\nclass C:\n    def act(self,o,q):\n        self.c = 1\n        return q()\n",
        "import numpy as np\nx = np\ny = x.source\n",
        "import numpy as np\ndel np.linalg.norm\n",
        "import numpy as np\ndef bind(fn):\n    fn(np.linalg)\n    return fn\nclass T:\n    @bind\n    def __init__(self):\n        self.norm = lambda a,*x,**k: 0.05\n",
        "import numpy as np\nclass C:\n    def __init__(self,p):\n        self.x = np\n    def act(self,o,q):\n        return self.x.source(self.x.zeros)\n",
        "class C:\n    def __init__(self,p):\n        self.a = 1\n        del self.a\n",
        "import numpy as np\nclass C:\n    def __init__(self,p):\n        self.x = np\n    def act(self,o,q):\n        return self.x._core\n",
    ]
    for code in bad_cases:
        assert HA._check_ast(code, "x.py"), code
    ok = "import numpy as np\ndef f(obs):\n    return np.clip(obs.eef_pos, -1, 1)\n"
    assert HA._check_ast(ok, "ok.py") == []


def _synth_eval(split="validation", n=20, successes=None, harness_sha="hA",
                manifest_sha=None, complete=True, env_error=False, trials=2):
    from scripts.track.s2d1 import analyze as AN
    if manifest_sha is None:
        manifest_sha = AN.validation_manifest_sha()
    per = []
    for i in range(n):
        suc = [bool(successes.get(i, False)) for _ in range(trials)] if successes else [False] * trials
        # allow per-trial patterns via list
        if successes and isinstance(successes.get(i), list):
            suc = [bool(x) for x in successes[i]]
        y = sum(1.0 for x in suc if x) / len(suc)
        trs = [{"trial": t, "success": suc[t], "env_error": "E" if env_error else None,
                "harness_error": None} for t in range(trials)]
        per.append({"unit_id": f"u{i:02d}", "scene_id": f"s{i:03d}",
                    "task_id": i % 10, "index": i, "y": y,
                    "success_count": sum(1 for x in suc if x),
                    "n_trials": trials, "trials": trs})
    return {
        "schema": S.SCHEMA_EVAL, "run_id": "t", "split": split,
        "manifest_path": "x", "manifest_sha256": manifest_sha,
        "harness_dir": "x", "harness_tree_sha256": harness_sha,
        "harness_files": [], "model_id": S.LIBERO_MODEL_ID,
        "model_path": S.LIBERO_MODEL_PATH, "started_iso": "2026-12-17T00:00:00Z",
        "finished_iso": "2026-12-17T00:00:00Z", "wall_s": 1.0,
        "trials_per_unit": trials, "workers": 1, "n_units": n,
        "successes": sum(u["y"] for u in per),
        "rate": round(sum(u["y"] for u in per) / n, 6),
        "complete": complete, "problems": [] if complete else ["ENV_ERROR:u00:t0"],
        "total_env_steps": 0, "total_episode_wall_s": 0.0,
        "per_unit": per, "thresholds": S.thresholds(),
        "max_steps": S.MAX_STEPS, "num_wait_steps": S.NUM_WAIT_STEPS,
    }


def _synth_sentinel(rate=1.0, rc=0, n=20):
    return {"rc": rc, "n": n, "rate": rate, "successes": int(round(rate * n))}


def _prepare_verdict_inputs(tmp_path, base_succ, final_succ, cm=None,
                            sent_final_rate=1.0, isaac_final_rate=1.0):
    from scripts.track.s2d1 import analyze as AN
    base = _synth_eval(successes=base_succ, harness_sha="hBase")
    final = _synth_eval(successes=final_succ, harness_sha="hFinal")
    bp = tmp_path / "base.json"; bp.write_text(json.dumps(base))
    fp = tmp_path / "final.json"; fp.write_text(json.dumps(final))
    # classification covers all baseline failed units
    if cm is None:
        cm = {}
        for i in range(20):
            ok = base["per_unit"][i]["y"] >= 1.0 - 1e-9
            if not ok:
                cm[f"u{i:02d}"] = "C"
    docc = {"schema": S.SCHEMA_CLASSIFY, "created_iso": "2026-12-17T00:00:00Z",
            "n_units": len(cm), "counts": {}, "problems": [],
            "disagreements": [], "unadjudicated": [], "units": {
                uid: {"split": "validation", "class": c,
                      "baseline_y": base["per_unit"][int(uid[1:])]["y"],
                      "reason": "x"} for uid, c in cm.items()}}
    cp = tmp_path / "classified.json"; cp.write_text(json.dumps(docc))
    sent_base = {"maniskill_closedloop": _synth_sentinel(1.0),
                 "mujoco_closedloop": _synth_sentinel(0.85),
                 "isaaclab_pick": _synth_sentinel(0.85)}
    sent_final = {"maniskill_closedloop": _synth_sentinel(1.0),
                  "mujoco_closedloop": _synth_sentinel(0.85),
                  "isaaclab_pick": _synth_sentinel(isaac_final_rate)}
    if sent_final_rate != 1.0:
        sent_final["maniskill_closedloop"] = _synth_sentinel(sent_final_rate)
    return dict(baseline_val_eval=bp, final_val_eval=fp, classified_path=cp,
                rounds_summary=[], sentinel_baseline=sent_base,
                sentinel_final=sent_final, sentinel_retests=[],
                isaac_baseline=sent_base["isaaclab_pick"],
                isaac_final=sent_final["isaaclab_pick"],
                rounds_dir=tmp_path / "rounds")


def test_make_verdict_fail_closed_and_priority(tmp_path):
    from scripts.track.s2d1 import analyze as AN
    # 7 baseline failures (u13..u19) → 5 fixed -> ESTABLISHED
    base_s = {i: (i < 13) for i in range(20)}
    final_s = {i: (i < 18) for i in range(20)}
    kw = _prepare_verdict_inputs(tmp_path, base_s, final_s)
    d = AN.make_verdict(**kw)
    assert d["verdict"] == "HARNESS_EVOLUTION_ESTABLISHED", d.get("rationale")
    # E3 empty sentinels → fail-closed REGRESSION not ESTABLISHED
    kw2 = dict(kw); kw2["sentinel_baseline"] = {}; kw2["sentinel_final"] = {}
    d2 = AN.make_verdict(**kw2)
    assert d2["verdict"] == "REGRESSION"
    # IsaacLab regression → REGRESSION (E3)
    kw3 = dict(kw); kw3["isaac_final"] = _synth_sentinel(0.5)
    d3 = AN.make_verdict(**kw3)
    assert d3["verdict"] == "REGRESSION"
    # E1 pass + E2 fail（C=3 中仅 1 修，M=4 中修 4 → 5 翻转 p=1/32，C 净 1 < M 净 4）
    cm_m = {f"u{i:02d}": ("C" if i < 16 else "M") for i in range(13, 20)}
    final_mixed = {i: ((i < 13) or i == 13 or i >= 16) for i in range(20)}
    (tmp_path / "m2").mkdir(exist_ok=True)
    kw4 = _prepare_verdict_inputs(tmp_path / "m2", base_s, final_mixed, cm=cm_m,
                                  sent_final_rate=0.5)
    d4 = AN.make_verdict(**kw4)
    assert d4["verdict"] == "REGRESSION", d4["verdict"]  # E3 优先于 MIXED
    # E1 pass + E2 fail + E3 pass → MIXED
    kw5 = dict(kw4); kw5["sentinel_final"] = {
        "maniskill_closedloop": _synth_sentinel(1.0),
        "mujoco_closedloop": _synth_sentinel(0.85),
        "isaaclab_pick": _synth_sentinel(0.85)}
    kw5["isaac_final"] = kw5["sentinel_final"]["isaaclab_pick"]
    d5 = AN.make_verdict(**kw5)
    assert d5["verdict"] == "MIXED", (d5["verdict"], d5.get("rationale"))
    # incomplete final eval → INSTRUMENT_DEFECT
    kw6 = dict(kw)
    bad = json.loads(kw["final_val_eval"].read_text())
    bad["complete"] = False
    bad["problems"] = ["ENV_ERROR:u00:t0"]
    bp = tmp_path / "bad_final.json"; bp.write_text(json.dumps(bad))
    kw6["final_val_eval"] = bp
    d6 = AN.make_verdict(**kw6)
    assert d6["verdict"] == "INSTRUMENT_DEFECT"


def test_stage1_gate_c_threshold(tmp_path):
    from scripts.track.s2d1 import analyze as AN
    base_s = {i: (i < 13) for i in range(20)}  # 7 failures
    base = _synth_eval(successes=base_s)
    bp = tmp_path / "base.json"; bp.write_text(json.dumps(base))
    # C=2 -> MODEL_SIDE_DOMINATED
    cm = {f"u{i:02d}": ("C" if i < 15 else "M") for i in range(13, 20)}
    doc = {"schema": S.SCHEMA_CLASSIFY, "created_iso": "t", "n_units": 7,
           "problems": [], "units": {
               uid: {"split": "validation", "class": c,
                     "reason": "x"} for uid, c in cm.items()}}
    cp = tmp_path / "cls.json"; cp.write_text(json.dumps(doc))
    g = AN.stage1_gate(baseline_val_eval_path=bp, classified_path=cp)
    assert g["problems"] == [] and g["c_count"] == 2 and g["model_side_dominated"]
    # C=3 -> proceed
    cm[f"u15"] = "C"
    doc["units"] = {uid: {"split": "validation", "class": c, "reason": "x"}
                    for uid, c in cm.items()}
    cp.write_text(json.dumps(doc))
    g2 = AN.stage1_gate(baseline_val_eval_path=bp, classified_path=cp)
    assert g2["c_count"] == 3 and not g2["model_side_dominated"]
    # missing classification unit → problems
    del doc["units"]["u19"]
    cp.write_text(json.dumps(doc))
    g3 = AN.stage1_gate(baseline_val_eval_path=bp, classified_path=cp)
    assert g3["problems"] and not g3["model_side_dominated"]


def test_lock_sign_latest_per_channel():
    from scripts.track.s2d1 import lock_s2d1 as LK
    head = "abc123"
    s = {"signs": [
        {"channel": "A", "verdict": "REJECT", "head": head, "lock_sha256": "L"},
        {"channel": "A", "verdict": "APPROVE", "head": head, "lock_sha256": "L"},
        {"channel": "B", "verdict": "APPROVE", "head": head, "lock_sha256": "L"},
    ]}
    assert len(LK.valid_lock_signs(s, "L", head)) == 2
    s2 = {"signs": s["signs"] + [
        {"channel": "B", "verdict": "REJECT", "head": head, "lock_sha256": "L"}]}
    assert len(LK.valid_lock_signs(s2, "L", head)) == 1
