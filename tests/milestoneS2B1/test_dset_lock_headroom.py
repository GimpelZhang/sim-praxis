"""难度定档、D 集、LOCK 与 READINESS 机判（AC-05/06/07/09/10/14）。"""
from __future__ import annotations

import json

import pytest

from scripts.track.s2b import dset as DS
from scripts.track.s2b import lock_s2b as LOCK
from scripts.track.s2b import analyze_headroom_s2b as AH
from scripts.track.s2b import reachability as REACH
from scripts.track.s2b import summarize_calibration as SC


def _calib(rate_flags: "list[bool]") -> dict:
    stages = [{"first_attempt": flag} for flag in rate_flags]
    return {"chains": {"robocasa": {"key": "robocasa", "stages": stages}}}


def test_decision_thresholds():
    assert DS.decision_from_calibration(_calib([True] * 4))["decision"] == \
        "UPGRADE_ONE_ROUND"
    assert DS.decision_from_calibration(
        _calib([True] * 4), upgraded_once=True)["decision"] == \
        "RECORD_INCUMBENT_STRONG"
    assert DS.decision_from_calibration(
        _calib([True, True, False, False]))["decision"] == \
        "BUILD_AT_THIS_DIFFICULTY"
    assert DS.decision_from_calibration(
        _calib([True, True, True, False]))["decision"] == \
        "BUILD_WITH_DUAL_TRIAL"


def test_combined_rate_weights_by_stage_count():
    calib = {"chains": {
        "a": {"stages": [{"first_attempt": True}] * 4},
        "b": {"stages": [{"first_attempt": False}] * 2},
    }}
    out = DS.combined_rate(calib)
    assert out["passed"] == 4 and out["stages"] == 6
    assert out["rate"] == pytest.approx(4 / 6)


def test_dset_requires_calibration(tmp_path):
    with pytest.raises(DS.DSetError):
        DS.build(calibration_path=tmp_path / "missing.json",
                 out_dir=tmp_path)


def test_dset_builds_five_tasks_and_hidden_sealed(tmp_path, monkeypatch):
    calib = tmp_path / "calibration.json"
    calib.write_text(json.dumps(_calib([True, True, False, False])),
                     encoding="utf-8")
    out = DS.build(calibration_path=calib, out_dir=tmp_path)
    assert out["built"] is True
    d = json.loads((tmp_path / "d_set.json").read_text())
    assert len(d["tasks"]) == 5
    import hashlib
    assert d["calibration_sha256"] == hashlib.sha256(
        calib.read_bytes()).hexdigest()
    assert all(t["stages"] for t in d["tasks"])
    hidden = json.loads((tmp_path / "hidden_variants.json").read_text())
    assert len(hidden["tasks"]) == 5
    assert oct((tmp_path / "hidden_variants.json").stat().st_mode & 0o777) \
        == "0o600"


def test_dset_refuses_upgrade_without_writing(tmp_path):
    calib = tmp_path / "calibration.json"
    calib.write_text(json.dumps(_calib([True] * 4)), encoding="utf-8")
    out = DS.build(calibration_path=calib, out_dir=tmp_path)
    assert out["built"] is False
    assert out["decision"]["decision"] == "UPGRADE_ONE_ROUND"
    assert not (tmp_path / "d_set.json").exists()


def test_lock_build_verify_and_reviewer_gate(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2B1_ROOT", str(tmp_path / "root"))
    root = tmp_path / "root"
    (root / "evidence" / "calibration").mkdir(parents=True)
    calib = root / "evidence" / "calibration" / "calibration.json"
    calib.write_text(json.dumps(_calib([True, True, False, False])),
                     encoding="utf-8")
    prereg = root / "prereg" / "baseline"
    prereg.mkdir(parents=True)
    DS.build(calibration_path=calib, out_dir=prereg)
    out = LOCK.build(rev=1)
    assert out["d_set_sha256"] and out["h_set_sha256"]
    v = LOCK.verify()
    assert v["problems"] == []
    assert v["reviewer_signed"] is False
    assert v["ready_for_paid"] is False
    rules = json.loads((prereg / "rules_bundle.json").read_text())
    assert rules["difficulty_ontology"]["instrument_classes"] == ["HARNESS_BUG"]
    assert rules["budget"]["hard_cap_gateway"] == 152
    assert "difficulty_calibration_first" in rules["admission_controls"]


def test_lock_build_refuses_without_dset(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2B1_ROOT", str(tmp_path / "root2"))
    from orchestrator.track import s2i_admission as ADM
    with pytest.raises(ADM.CriterionDriftError):
        LOCK.build(rev=1)


def _result(tid, *, first=True, tokens=100, avoidable=0, attempts=()):
    return {"task_id": tid, "first_attempt": first,
            "stage_first_failure": None if first else "T1-ADAPT",
            "sessions": 3, "tokens": tokens, "cost_usd": None,
            "avoidable_retries": avoidable,
            "attempts": list(attempts),
            "judge_pairs": [{"agree": True}]}


def test_headroom_first_pass_failure_is_headroom():
    results = {f"t{i}": _result(f"t{i}", first=(i != 0)) for i in range(5)}
    out = AH.judge(results)
    assert out["verdict"] == "HEADROOM_AVAILABLE"
    assert out["main_metric"] == "first_pass_rate"


def test_headroom_cost_axis():
    results = {f"t{i}": _result(f"t{i}", tokens=100) for i in range(5)}
    results["t0"]["tokens"] = 1000
    out = AH.judge(results)
    assert out["verdict"] == "HEADROOM_AVAILABLE"
    assert out["main_metric"] == "cost"
    assert "t0" in out["cost"]["over_1_5x"]


def test_headroom_saturated_and_blocked():
    results = {f"t{i}": _result(f"t{i}") for i in range(5)}
    out = AH.judge(results)
    assert out["verdict"] == "SATURATED_NO_HEADROOM"
    blocked = AH.judge(results, precheck_ok=False)
    assert blocked["verdict"] == "BLOCKED"
    assert "PRECHECK_NOT_GREEN" in blocked["blocked"]


def test_headroom_failure_summary_and_judge_accuracy():
    results = {f"t{i}": _result(f"t{i}", first=(i != 0)) for i in range(5)}
    results["t0"]["attempts"] = [{"failure_class": "ADAPT_CRASH"}]
    out = AH.judge(results)
    assert out["failure_summary"]["nonzero"] == {"ADAPT_CRASH": 1}
    assert out["judge_accuracy"] == {"n": 5, "agree": 5, "rate": 1.0}


def test_calibration_summary_reads_first_pass_and_untested():
    chain = {"chain": "robocasa", "task_id": "cal_robocasa",
             "stages": ["T1-SEL", "T1-ADAPT", "T1-RUN"],
             "outcomes": [
                 {"stage": "T1-SEL", "ok": True, "attempts": 1,
                  "repairs": 0, "failure_class": None},
                 {"stage": "T1-ADAPT", "ok": True, "attempts": 2,
                  "repairs": 1, "failure_class": None}],
             "first_attempt": False, "stage_first_failure": "T1-ADAPT",
             "sessions": 3, "tokens": 100, "cost_usd": None}
    s = SC.summarize_chain(chain)
    assert s["stage_first_pass_rate"] == pytest.approx(1 / 3)
    assert s["untested_stages"] == ["T1-RUN"]
    assert s["stages"][1]["repairs"] == 1
    assert s["stages"][2]["untested"] is True
    assert s["failure_summary"]["nonzero"] == {}
    assert s["cost_usd"] is None
    doc = SC.summarize([chain])
    assert list(doc["chains"]) == ["robocasa"]
    with pytest.raises(ValueError):
        SC.merge_chain_results([chain, dict(chain, chain="other")])


def test_merge_chain_results_prefers_real_over_preloaded():
    r1 = {"chain": "robocasa", "stages": ["A", "B"], "sessions": 2,
          "tokens": 10, "cost_usd": 1.0, "outcomes": [
              {"stage": "A", "ok": True, "attempts": 2, "repairs": 1},
              {"stage": "B", "ok": False, "attempts": 3, "repairs": 2}]}
    r2 = {"chain": "robocasa", "stages": ["A", "B"], "sessions": 2,
          "tokens": 20, "cost_usd": 2.0, "outcomes": [
              {"stage": "A", "ok": True, "preloaded": True, "attempts": 0,
               "repairs": 0},
              {"stage": "B", "ok": True, "attempts": 1, "repairs": 0}]}
    merged = SC.merge_chain_results([r1, r2])
    assert merged["sessions"] == 4 and merged["tokens"] == 30
    assert merged["cost_usd"] == 3.0
    summary = SC.summarize_chain(merged)
    assert summary["stages"][0]["repairs"] == 1   # 真实 ADAPT 修复保留
    assert summary["stages"][1]["first_attempt"] is True
    assert summary["stage_first_pass_rate"] == 0.5


def test_reachability_gate():
    model_side = REACH.analyze({"counts": {"OBJECTIVE_UNMET": 3}})
    assert model_side["five_b_eligible"] is False
    assert model_side["harness_reachable_share"] == 0.0
    harness = REACH.analyze({"counts": {"ADAPT_CRASH": 2, "OBJECTIVE_UNMET": 1}})
    assert harness["five_b_eligible"] is True
    assert harness["harness_reachable_share"] == pytest.approx(2 / 3)
    eq = REACH.analyze({"counts": {"SEL_WRONG_MODEL": 1, "VRAM_OOM": 0,
                                   "OBJECTIVE_UNMET": 1}})
    assert eq["five_b_eligible"] is True  # share=0.5 边界
    empty = REACH.analyze({"counts": {}})
    assert empty["five_b_eligible"] is False and empty["note"].startswith("无失败")


def test_dset_difficulty_bands(tmp_path):
    calib = tmp_path / "calibration.json"
    calib.write_text(json.dumps(_calib([True, True, False, False])),
                     encoding="utf-8")
    out = DS.build(calibration_path=calib, out_dir=tmp_path)
    d = json.loads((tmp_path / "d_set.json").read_text())
    bands = d["difficulty_bands"]
    assert bands["robocasa_pick"]["band"] == "hard"
    assert bands["maniskill_closedloop"]["min_success_rate"] == 0.35
    assert bands["libero_variant"]["hidden_band_scale"] == 0.75
    assert d["mutation_surface"]["policy"]["five_b_open_condition"]
    for task in d["tasks"]:
        assert task["difficulty_band"] in ("hard", "mild", "center")
        assert task["batch_acceptance"]["n"] == 20


def test_reachability_wall_is_harness_reachable():
    out = REACH.analyze({"counts": {"WALL_CLOCK_EXCEEDED": 1}})
    assert out["five_b_eligible"] is True
    assert out["harness_reachable_share"] == 1.0
