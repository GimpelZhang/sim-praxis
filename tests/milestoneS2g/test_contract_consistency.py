"""S2g 契约一致性：提示文本里声明的每条必填项，必须与验收拒收码一一对应。

design 2026-12-01：I-26（证据投影）与 I-27（契约文本）是同一类问题——runner 是审签后
新建的，提示没与验收逐条对账。本测试把「严格按提示构造的响应必须过验收」与
「提示声明的每条必填项置空必须被对应拒收码拒绝」都钉死；任一边改了，测试会红。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.track import acceptance as A  # noqa: E402
from scripts.track import run_fluid as RF  # noqa: E402

FIXTURE = REPO / "tests" / "fixtures" / "s2g_fluid_study.json"


def _claims() -> "list[dict]":
    out = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return RF._host_claims(out, "0" * 64)


def _nc() -> dict:
    out = json.loads(FIXTURE.read_text(encoding="utf-8"))
    nc = out["studies"]["study:negative_control"]
    return {"verdict": "SUPPORTED",
            "ci": nc["subthreshold_load_perturbation"]["ci"],
            "evidence_control": "subthreshold_load_perturbation"}


def _conforming() -> dict:
    """严格按 output_contract 构造的响应（SQ 全部有 ref；SQ3 未答但给了边界节 ref）。"""
    subs = [
        {"id": "SQ1", "answered": True, "answer_ref": "report.md#sq1",
         "boundary_reason": ""},
        {"id": "SQ2", "answered": True, "answer_ref": "report.md#sq2",
         "boundary_reason": ""},
        {"id": "SQ3", "answered": False, "answer_ref": "report.md#sq3-boundary",
         "boundary_reason": "性能只在 1000/2000 粒子、A800 共用卡下实测"},
        {"id": "SQ4", "answered": True, "answer_ref": "report.md#sq4",
         "boundary_reason": ""},
    ]
    ev = A.question_evidence(task_id="T2-5", subquestions=subs, claims=_claims(),
                             boundaries="B1 倒水全任务未测；B5 性能不可外推")
    ev["negative_control"] = _nc()
    return ev


def _accept(ev: dict) -> A.Verdict:
    return A.accept_question(ev, require_negative_control=True,
                             required_claim_roles=RF.ROLES)


def test_contract_declares_all_four_subquestions():
    ids = RF._OUTPUT_CONTRACT["subquestion_ids"]
    assert list(ids) == ["SQ1", "SQ2", "SQ3", "SQ4"]
    for text in ids.values():
        assert isinstance(text, str) and text.strip()
    assert "INCONCLUSIVE" in RF._OUTPUT_CONTRACT["boundaries_note"]
    assert "manipulation check" in RF._OUTPUT_CONTRACT["negative_control_note"]


def test_conforming_response_passes_acceptance():
    v = _accept(_conforming())
    assert v.accepted, v.reasons
    assert v.level == "A5"


def test_blank_answer_ref_is_rejected():
    ev = _conforming()
    ev["subquestions"][2]["answer_ref"] = ""
    v = _accept(ev)
    assert not v.accepted and A.Q_SUBQUESTION_UNANSWERED in v.reasons


def test_unanswered_without_boundary_reason_is_rejected():
    ev = _conforming()
    ev["subquestions"][2]["boundary_reason"] = "  "
    v = _accept(ev)
    assert not v.accepted and A.Q_SUBQUESTION_UNANSWERED in v.reasons


def test_missing_negative_control_is_rejected():
    ev = _conforming()
    ev.pop("negative_control")
    v = _accept(ev)
    assert not v.accepted and A.Q_NO_NC in v.reasons


def test_empty_boundaries_is_rejected():
    ev = _conforming()
    ev["boundaries"] = "   "
    v = _accept(ev)
    assert not v.accepted and A.Q_BOUNDARY_MISSING in v.reasons


def test_inconclusive_claim_must_appear_in_boundaries():
    ev = _conforming()
    claims = ev["claims"]
    claims.append({**claims[0], "id": "extra_inconclusive",
                   "verdict": "INCONCLUSIVE"})
    v = _accept(ev)
    assert not v.accepted and A.Q_BOUNDARY_MISSING in v.reasons
    ev["boundaries"] += "；extra_inconclusive 未测"
    assert _accept(ev).accepted


def test_missing_role_is_rejected():
    ev = _conforming()
    ev["claims"] = [c for c in ev["claims"] if c["role"] != "coupling_efficiency"]
    v = _accept(ev)
    assert not v.accepted
    assert any(r.startswith(A.Q_MISSING_REQUIRED_ROLE) for r in v.reasons)


def test_self_reported_claim_is_rejected():
    ev = _conforming()
    ev["claims"][0] = {**ev["claims"][0], "verdict_source": "actor"}
    v = _accept(ev)
    assert not v.accepted and A.Q_SELF_REPORTED in v.reasons


def test_main_uses_shared_evidence_writer():
    """I-29 回归：main 必须走 _write_review_evidence（否则 host_studies 不会进审查包）。"""
    src = (REPO / "scripts" / "track" / "run_fluid.py").read_text(encoding="utf-8")
    assert "_write_review_evidence(root, out, claims)" in src
    assert src.count('"review_evidence.json"') == 1   # 只有 helper 里那一处写法
