"""R2''' READINESS 顺序门与判词（AC-12）。"""
from __future__ import annotations

from scripts.track.s2j import analyze_headroom_s2j as H
from scripts.track.s2j import campaigns as C


def _result(*, state="DONE", first=True, sff=None, tokens=1000,
            avoidable=0):
    return {"state": state, "first_attempt": first,
            "stage_first_failure": sff, "tokens": tokens, "cost_usd": 0.1,
            "reject_categories": {"avoidable": avoidable,
                                  "clarification": 0, "instrument": 0},
            "gate_rejects": {"freeze": [], "confirm": []}}


def _five(**kw):
    return {cid: _result(**kw) for cid in C.CAMPAIGN_IDS}


def test_saturated_when_all_first_pass_and_no_anomaly():
    res = H.judge(_five(), precheck_ok=True, h_set_ok=True)
    assert res["verdict"] == "SATURATED_NO_HEADROOM"
    assert res["first_pass_rate"] == 1.0
    assert res["cost_axis"] == "none"


def test_headroom_first_pass_rate_with_stage_distribution():
    r = _five()
    r["MS2"] = _result(first=False, sff="freeze")
    res = H.judge(r, precheck_ok=True, h_set_ok=True)
    assert res["verdict"] == "HEADROOM_AVAILABLE"
    assert res["cost_axis"] == "first_pass_rate"
    assert res["first_pass_count"] == 4
    assert res["stage_failure_distribution"]["freeze"] == 1


def test_headroom_cost_axis_two_avoidable_rejects():
    r = _five()
    r["MS1"] = _result(avoidable=1)
    r["MS3"] = _result(avoidable=2)
    res = H.judge(r, precheck_ok=True, h_set_ok=True)
    assert res["verdict"] == "HEADROOM_AVAILABLE"
    assert res["cost_axis"] == "cost"


def test_headroom_cost_axis_two_over_median():
    r = _five(tokens=1000)
    r["MS2"] = _result(tokens=5000)
    r["MS4"] = _result(tokens=6000)
    res = H.judge(r, precheck_ok=True, h_set_ok=True)
    assert res["verdict"] == "HEADROOM_AVAILABLE"
    assert res["cost_axis"] == "cost"
    assert set(res["campaigns_over_1_5x_median"]) == {"MS2", "MS4"}


def test_blocked_order_gates():
    assert H.judge(_five(), precheck_ok=False, h_set_ok=True)["verdict"] == \
        "BLOCKED_PRECHECK"
    assert H.judge(_five(), precheck_ok=True, h_set_ok=False)["verdict"] == \
        "BLOCKED_H_SET_NOT_SEALED"
    four = {k: _result() for k in list(C.CAMPAIGN_IDS)[:4]}
    assert H.judge(four, precheck_ok=True, h_set_ok=True)["verdict"] == \
        "BLOCKED_INSTRUMENT"


def test_instrument_campaign_blocks():
    r = _five()
    r["MS3"] = _result(state="BLOCKED_INSTRUMENT", first=False, sff="freeze")
    res = H.judge(r, precheck_ok=True, h_set_ok=True)
    assert res["verdict"] == "BLOCKED_INSTRUMENT"
