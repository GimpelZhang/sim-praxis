"""S2e AC-08：两类闭环的假 actor 全链集成测试（含 NC 灵敏度在场的脚手架项）。

覆盖：Track 1 E0–E5 快乐路径 / 修复环 / 修复耗尽 / 指纹不可用阻塞 / 会话帽；
Track 2 R0–R4 快乐路径 / 无可登记主张 / 研究全失败（NC 退化） / 报告修复环。
"""
from __future__ import annotations

import pytest

from orchestrator.track.acceptance import engineering_evidence, question_evidence
from orchestrator.track.engineering_loop import (STATE_BLOCKED, STATE_DONE,
                                                 STATE_FAILED, EngineeringLoop,
                                                 TrackTask)
from orchestrator.track.question_loop import QuestionLoop


def _task(**over):
    doc = dict(task_id="T1-demo", slug="demo", track=1, title="demo task",
               official_sample="official sample", hidden_variant="hidden variant",
               budget_sessions=20, max_repairs=3)
    doc.update(over)
    return TrackTask(**doc)


class _Recorder:
    def __init__(self, ok=True):
        self.calls = []
        self.ok = ok

    def __call__(self, name, request):
        self.calls.append((name, dict(request)))
        return {"ok": self.ok, "name": name}


def _good_evidence(_task=None, *, phase, **_):
    base = {"exit_code": 0, "steps": 1000,
            "metrics": {"metric_a": 1.0},
            "raw_logs": [{"path": "run.log", "sha256": "1" * 64}]}
    if phase == "official_sample":
        return {"schema": "simpraxis.track.engineering_evidence.v1",
                "official_sample": base,
                "readme": True,
                "manifest": {"schema": "simpraxis.solution_manifest.v1",
                             "solution_id": "track1_tools/99_demo",
                             "files": {"a": {"sha256": "0" * 64}}}}
    if phase == "hidden_variant":
        return {"exit_code": 0, "metrics": {"metric_a": 1.0}}
    if phase == "independent_rerun":
        return {"ok": True, "n_diffs": 0}
    raise AssertionError(phase)


def test_engineering_happy_path_done_and_not_assisted():
    tp = _Recorder()
    loop = EngineeringLoop(_task(), touchpoint=tp,
                           fingerprint_fn=lambda t: {"sha256": "f" * 64},
                           evidence_fn=_good_evidence)
    res = loop.run()
    assert res.state == STATE_DONE and res.assisted is False
    assert [c[0] for c in tp.calls] == ["plan_install", "work_session", "write_pack"]
    assert res.sessions == 3 and res.repairs == 0
    assert res.acceptance["verdict"] == "ACCEPT"


def test_engineering_repair_then_pass():
    tp = _Recorder()
    state = {"n": 0}

    def evidence(task, *, phase):
        if phase == "hidden_variant":
            state["n"] += 1
            if state["n"] == 1:                     # 第一次隐藏变体退化
                return {"exit_code": 0, "metrics": {"metric_a": 0.1}}
        return _good_evidence(task, phase=phase)

    loop = EngineeringLoop(_task(), touchpoint=tp,
                           fingerprint_fn=lambda t: {"sha256": "f" * 64},
                           evidence_fn=evidence)
    res = loop.run()
    assert res.state == STATE_DONE
    assert res.repairs == 1 and res.assisted is True
    assert res.first_failure == "HIDDEN_VARIANT_DEGRADED"
    assert [c[0] for c in tp.calls] == ["plan_install", "work_session",
                                       "diagnose_repair", "work_session", "write_pack"]


def test_engineering_exhausts_repairs_and_fails_honestly():
    tp = _Recorder()

    def bad_hidden(task, *, phase):
        ev = _good_evidence(task, phase=phase)
        if phase == "hidden_variant":
            return {"exit_code": 0, "metrics": {"metric_a": 0.0}}
        return ev

    loop = EngineeringLoop(_task(max_repairs=3), touchpoint=tp,
                           fingerprint_fn=lambda t: {"sha256": "f" * 64},
                           evidence_fn=bad_hidden)
    res = loop.run()
    assert res.state == STATE_FAILED
    assert res.repairs == 3
    assert res.first_failure == "HIDDEN_VARIANT_DEGRADED"
    assert res.acceptance["verdict"] == "REJECT"


def test_engineering_fingerprint_unavailable_blocks():
    loop = EngineeringLoop(_task(), touchpoint=_Recorder(),
                           fingerprint_fn=lambda t: {},
                           evidence_fn=_good_evidence)
    res = loop.run()
    assert res.state == STATE_BLOCKED
    assert res.first_failure == "FINGERPRINT_UNAVAILABLE"
    assert res.sessions == 0


def test_engineering_session_cap_raises():
    tp = _Recorder()

    def bad_hidden(task, *, phase):
        ev = _good_evidence(task, phase=phase)
        if phase == "hidden_variant":
            return {"exit_code": 0, "metrics": {"metric_a": 0.0}}
        return ev

    loop = EngineeringLoop(_task(budget_sessions=2, max_repairs=9), touchpoint=tp,
                           fingerprint_fn=lambda t: {"sha256": "f" * 64},
                           evidence_fn=bad_hidden)
    with pytest.raises(RuntimeError):
        loop.run()


# ---------------------------------------------------------------------------
# Track 2
# ---------------------------------------------------------------------------

def _qtask(**over):
    doc = dict(task_id="T2-demo", slug="tactile", track=2, title="tactile question",
               official_sample="n/a", hidden_variant="n/a", budget_sessions=20)
    doc.update(over)
    return TrackTask(**doc)


def _plan_ok(name, request):
    return {"ok": True,
            "subquestions": [{"id": "q1", "question": "如何建模法向力？"},
                             {"id": "q2", "question": "如何建模剪切力？"}],
            "claims": [{"id": "c1", "proposition": "abs_gt", "metric": "touch_n"},
                       {"id": "c2", "proposition": "abs_gt", "metric": "unregistered"}]}


def test_question_happy_path_done():
    tp = _Recorder()
    calls = []

    def tp_fn(name, request):
        calls.append((name, dict(request)))
        return _plan_ok(name, request)

    def registrable(claim):
        return (claim["metric"] == "touch_n", claim["metric"])

    def research(claim):
        return {"ok": True, "verdict": "SUPPORTED", "verdict_source": "host",
                "evidence": {"report_sha256": "3" * 64,
                             "independent_rerun": {"ok": True, "n_diffs": 0}}}

    def evidence(hypothesis):
        claims = [{"id": c["id"], "verdict": c["verdict"],
                   "verdict_source": c["verdict_source"], "evidence": c["evidence"]}
                  for c in hypothesis["claims"]]
        return question_evidence(
            task_id="T2-demo",
            subquestions=[{"id": "q1", "answered": True, "answer_ref": "r#q1"},
                          {"id": "q2", "answered": True, "answer_ref": "r#q2"}],
            claims=claims,
            boundaries="剪切力分布 c2 未实证（未登记指标），如实列出。")

    loop = QuestionLoop(_qtask(), touchpoint=tp_fn, claim_registrable_fn=registrable,
                        research_fn=research, evidence_fn=evidence)
    res = loop.run()
    assert res.state == STATE_DONE, res.events
    assert res.repairs == 0 and res.assisted is False
    assert [c["id"] for c in res.claims] == ["c1"]
    assert [c[0] for c in calls] == ["decompose_question", "write_answer"]


def _decompose_tp(name, request):
    return _plan_ok(name, request)


def test_question_no_operational_claim_fails():
    def registrable(claim):
        return (False, "")

    loop = QuestionLoop(_qtask(), touchpoint=_decompose_tp,
                        claim_registrable_fn=registrable,
                        research_fn=lambda c: {"ok": True},
                        evidence_fn=lambda h: question_evidence(
                            task_id="t", subquestions=[], claims=[], boundaries=""))
    res = loop.run()
    assert res.state == STATE_FAILED and res.first_failure == "NO_OPERATIONAL_CLAIM"


def test_question_research_fails_all_with_nc_degenerate():
    """NC 灵敏度脚手架项：研究闭环因 NC 退化返回 ok=False → 不得进报告。"""
    def research(claim):
        return {"ok": False, "reason": "NC_DEGENERATE"}

    loop = QuestionLoop(_qtask(), touchpoint=_decompose_tp,
                        claim_registrable_fn=lambda c: (True, c["metric"]),
                        research_fn=research,
                        evidence_fn=lambda h: {"schema": "x"})
    res = loop.run()
    assert res.state == STATE_FAILED and res.first_failure == "RESEARCH_FAILED"


def test_question_answer_repair_then_pass():
    calls = []

    def tp_fn(name, request):
        calls.append(name)
        return _plan_ok(name, request)

    state = {"n": 0}

    def evidence(hypothesis):
        state["n"] += 1
        claims = [{"id": c["id"], "verdict": c["verdict"],
                   "verdict_source": c["verdict_source"], "evidence": c["evidence"]}
                  for c in hypothesis["claims"]]
        subs = [{"id": "q1", "answered": True, "answer_ref": "r#q1"},
                {"id": "q2", "answered": state["n"] > 1,     # 第一次漏答 q2
                 "answer_ref": "r#q2" if state["n"] > 1 else ""}]
        return question_evidence(task_id="T2-demo", subquestions=subs,
                                 claims=claims,
                                 boundaries="c2 未实证，列边界。")

    loop = QuestionLoop(_qtask(), touchpoint=tp_fn,
                        claim_registrable_fn=lambda c: (c["metric"] == "touch_n", c["metric"]),
                        research_fn=lambda c: {"ok": True, "verdict": "SUPPORTED",
                                               "verdict_source": "host",
                                               "evidence": {"report_sha256": "3" * 64,
                                                            "independent_rerun": {"ok": True,
                                                                                  "n_diffs": 0}}},
                        evidence_fn=evidence)
    res = loop.run()
    assert res.state == STATE_DONE
    assert res.repairs == 1 and res.assisted is True
    assert res.first_failure == "SUBQUESTION_UNANSWERED"
    assert calls == ["decompose_question", "write_answer", "write_answer"]
