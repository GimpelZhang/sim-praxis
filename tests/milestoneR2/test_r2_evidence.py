"""R2 成本归因与 go/no-go 判定。"""
from __future__ import annotations

from orchestrator.track import r2_evidence as E


def _item(task_id="D1", *, first="DONE", final="DONE", attempts=1,
          failure_class="none", tokens=100, review_tokens=20):
    return {"task_id": task_id, "first_attempt_state": first, "final_state": final,
            "attempts": attempts, "failure_class": failure_class,
            "review": "PASS", "independent_rerun": {"ok": True, "n_diffs": 0},
            "leak_scan": "CLEAN", "instrument_defects": [],
            "actor_cost": {"sessions": attempts, "input_tokens": tokens,
                           "output_tokens": tokens // 2, "wall_s": 1.0},
            "review_cost": {"calls": 2, "input_tokens": review_tokens,
                            "output_tokens": review_tokens // 2}}


def _h():
    return {"sealed": True, "problems": []}


def _ids():
    return ["D1", "D3", "D4", "D5", "D7"]


def test_cost_includes_failed_attempts_and_review():
    c = E.cost_of_task(_item(attempts=3, tokens=100, review_tokens=20))
    assert c["sessions"] == 3
    assert c["token_cost"] == 100 + 50 + 20 + 10


def test_summary_counts_and_histogram():
    items = [_item("D1"), _item("D3", first="FAILED", final="DONE",
                                attempts=2, failure_class="instrument"),
             _item("D4")]
    s = E.summarize_baseline(items)
    assert s["n_valid"] == 3
    assert s["first_pass_rate"] == 2 / 3
    assert s["accepted_count"] == 3
    assert s["failure_histogram"] == {"instrument": 1}
    assert s["problems"] == []


def test_blocked_when_h_set_unsealed():
    s = E.summarize_baseline([_item(f"D{i}") for i in range(5)])
    out = E.analyze_headroom(d_ids=_ids(), h_set={"sealed": False},
                             baseline=s, precheck_complete=True)
    assert out["verdict"] == "BLOCKED"
    assert any("H_SET" in b for b in out["blockers"])


def test_headroom_on_first_pass_failure():
    items = [_item(t) for t in _ids()]
    items[0] = _item("D1", first="FAILED", final="DONE", attempts=2,
                     failure_class="actor")
    out = E.analyze_headroom(d_ids=_ids(), h_set=_h(),
                             baseline=E.summarize_baseline(items),
                             precheck_complete=True)
    assert out["verdict"] == "HEADROOM_AVAILABLE"
    assert out["primary_metric"] == "first_pass_rate"


def test_saturated_when_all_first_pass_and_costs_flat():
    out = E.analyze_headroom(d_ids=_ids(), h_set=_h(),
                             baseline=E.summarize_baseline([_item(t) for t in _ids()]),
                             precheck_complete=True)
    assert out["verdict"] == "SATURATED_NO_HEADROOM"


def test_headroom_on_two_avoidable_retries():
    items = [_item(t) for t in _ids()]
    items[0] = _item("D1", first="FAILED", final="DONE", attempts=2,
                     failure_class="instrument")
    items[1] = _item("D3", first="FAILED", final="DONE", attempts=2,
                     failure_class="protocol")
    # 首次通过率被拉低会先命中 first_pass_rate；这里构造「首次全过但发生过重试」的情形
    for it in items[:2]:
        it["first_attempt_state"] = "DONE"
    out = E.analyze_headroom(d_ids=_ids(), h_set=_h(),
                             baseline=E.summarize_baseline(items),
                             precheck_complete=True)
    assert out["verdict"] == "HEADROOM_AVAILABLE"
    assert out["primary_metric"] == "cost_per_delivery"
    assert len(out["evidence"]["avoidable_retries"]) == 2


def test_headroom_on_two_cost_outliers():
    items = [_item(t) for t in _ids()]
    items[0]["actor_cost"]["input_tokens"] = 1000
    items[0]["actor_cost"]["output_tokens"] = 500
    items[1]["actor_cost"]["input_tokens"] = 1000
    items[1]["actor_cost"]["output_tokens"] = 500
    out = E.analyze_headroom(d_ids=_ids(), h_set=_h(),
                             baseline=E.summarize_baseline(items),
                             precheck_complete=True)
    assert out["verdict"] == "HEADROOM_AVAILABLE"
    assert out["primary_metric"] == "cost_per_delivery"


def test_open_instrument_defect_blocks():
    out = E.analyze_headroom(d_ids=_ids(), h_set=_h(),
                             baseline=E.summarize_baseline([_item(t) for t in _ids()]),
                             precheck_complete=True,
                             open_instrument_defects=["I-R2-01"])
    assert out["verdict"] == "BLOCKED"
