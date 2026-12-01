"""R2 任务池 / 预检契约 / D-H 集 / 工作区哨兵（纯函数）。"""
from __future__ import annotations

from pathlib import Path

from orchestrator.track import r2_taskset as TS


def _eng_pass(task_id="D1", **ev):
    evidence = {"official_level": "A5", "hidden_discriminating": True,
                "rerun_n_diffs": 0, "fingerprint_ok": True, **ev}
    return {"schema": TS.PRECHECK_SCHEMA, "task_id": task_id, "kind": "engineering",
            "verdict": "PASS", "evidence": evidence,
            "reference_derivation": {"kb_source": "kb/track1_tools/01",
                                     "modifications": "new lateral-offset goal",
                                     "new_verification_target": "corrective push"}}


_ROLES = {"D3": ["dr_effect", "dr_extrapolation"],
          "D4": ["weather_attenuation", "detection_degradation"],
          "D5": ["scaling_performance", "state_consistency"],
          "D7": ["deformation_validity", "overhang_effect", "realtime_performance"],
          "D8": ["fluid_dynamics", "rigid_fluid_coupling"]}


def _q_pass(task_id="D3", **ev):
    evidence = {"design_ready": True, "negative_control_non_degenerate": True,
                "roles_present": _ROLES[task_id],
                "independent_rerun": {"ok": True, "n_diffs": 0}, **ev}
    return {"schema": TS.PRECHECK_SCHEMA, "task_id": task_id, "kind": "question",
            "verdict": "PASS", "evidence": evidence,
            "reference_derivation": {"kb_source": "kb/track2_questions/01",
                                     "modifications": "new condition/seed/load",
                                     "new_verification_target": "new DR claim"}}


def test_pool_order_and_backups():
    ids = [t["id"] for t in TS.TASK_POOL]
    assert ids == [f"D{i}" for i in range(1, 9)]
    assert sum(1 for t in TS.TASK_POOL if t["backup"]) == 3


def test_precheck_requires_new_verification_target():
    doc = _eng_pass()
    doc.pop("reference_derivation")
    problems = TS.precheck_doc_ok(doc)
    assert "MISSING_DERIVATION:new_verification_target" in problems


def test_engineering_precheck_rules():
    assert TS.precheck_doc_ok(_eng_pass()) == []
    bad = _eng_pass(official_level="A3", hidden_discriminating=False,
                    rerun_n_diffs=1)
    problems = TS.precheck_doc_ok(bad)
    assert "LEVEL_BELOW_A4" in problems
    assert "HIDDEN_NOT_DISCRIMINATING" in problems
    assert "RERUN_INCONSISTENT" in problems


def test_question_precheck_rules():
    assert TS.precheck_doc_ok(_q_pass()) == []
    bad = _q_pass(roles_present=["dr_effect"], negative_control_non_degenerate=False)
    problems = TS.precheck_doc_ok(bad)
    assert "MISSING_ROLES:dr_extrapolation" in problems
    assert "NC_DEGENERATE" in problems


def test_select_d_set_fixed_order_first_five():
    docs = {"D1": _eng_pass("D1"), "D2": {"schema": TS.PRECHECK_SCHEMA,
                                           "task_id": "D2", "kind": "engineering",
                                           "verdict": "FAIL", "evidence": {},
                                           "reference_derivation": {
                                               "kb_source": "x", "modifications": "x",
                                               "new_verification_target": "x"}},
            "D3": _q_pass("D3"), "D4": _q_pass("D4"), "D5": _q_pass("D5"),
            "D6": _eng_pass("D6"), "D7": _q_pass("D7"), "D8": _q_pass("D8")}
    out = TS.select_d_set(docs)
    assert out["ok"] is True
    assert out["d_ids"] == ["D1", "D3", "D4", "D5", "D6"]


def test_select_d_set_insufficient():
    out = TS.select_d_set({"D1": _eng_pass("D1")})
    assert out["ok"] is False and out["gap"].startswith("D_SET_SIZE=1/")


def test_h_set_seal_shape():
    items = [{"id": f"H{i}", "kind": "question", "params": {"seed": i},
              "expected": {"x": i}} for i in range(5)]
    doc = TS.h_set_doc(items=items, sealed_at_utc="2026-12-01T00:00:00Z")
    assert doc["sealed"] is True and doc["problems"] == []
    assert TS.instance_doc_ok(items[0]) == []
    broken = TS.h_set_doc(items=items[:4], sealed_at_utc="t")
    assert any(p.startswith("H_SET_SIZE") for p in broken["problems"])


def test_workspace_marker_scan(tmp_path: Path):
    (tmp_path / "ok.py").write_text("print('hello')\n", encoding="utf-8")
    (tmp_path / "leak.txt").write_text(
        "see solutions/track1_tools/02_mujoco_contact_push\n", encoding="utf-8")
    hits = TS.scan_workspace_markers(tmp_path)
    assert {h["path"] for h in hits} == {"leak.txt"}
    assert {h["line"] for h in hits} == {1}
    assert len({h["marker"] for h in hits}) >= 2
    # 符号链接不跟随
    target = tmp_path / "outside.txt"
    target.write_text("solutions/track2_questions/02_lidar_weather\n", encoding="utf-8")
    link = tmp_path / "link.txt"
    link.symlink_to(target)
    assert all(h["path"] != "link.txt" for h in TS.scan_workspace_markers(tmp_path))
