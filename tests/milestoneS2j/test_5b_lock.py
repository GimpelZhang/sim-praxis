"""5b CAMPAIGN-LOCK 与 proposer/confirm 协议单测（零付费）。"""
from __future__ import annotations

import json

import pytest

from scripts.track.s2j import live_actor as LA
from scripts.track.s2j import lock_campaign_5b as L
from scripts.track.s2j import propose_5b as P
from scripts.track.s2j import run_confirm_5b as R


def _candidate_source(instruction: str, order=None) -> str:
    order = order or list(LA.K1_REQUIRED_FIELDS)
    return ("K1_INSTRUCTIONS = " + json.dumps(instruction, ensure_ascii=False)
            + "\nK1_FIELD_ORDER = " + json.dumps(order) + "\n")


def _valid_instruction() -> str:
    base = LA.S2J_INSTRUCTIONS["propose_plan"]
    return (base + "\n自检清单：逐项复述 plan_sha256、study 与全部条件；缺一重写。"
            + " " * (len(base) // 20 + 10))


def test_extract_constants_valid_and_forbidden():
    consts = P._extract_constants(_candidate_source(_valid_instruction()))
    assert consts["K1_FIELD_ORDER"] == list(LA.K1_REQUIRED_FIELDS)
    with pytest.raises(P.CandidateError) as exc:
        P._extract_constants("import os\n" + _candidate_source(_valid_instruction()))
    assert exc.value.code == "CANDIDATE_FORBIDDEN_STATEMENT"
    with pytest.raises(P.CandidateError):
        P._extract_constants("K1_INSTRUCTIONS = 'x'\nK1_FIELD_ORDER = ['a']\n")


def test_candidate_must_exceed_baseline_and_cover_fields():
    with pytest.raises(P.CandidateError) as exc:
        P._extract_constants(_candidate_source(
            LA.S2J_INSTRUCTIONS["propose_plan"]))
    assert exc.value.code in ("CANDIDATE_IDENTICAL_TO_BASELINE",
                              "CANDIDATE_TOO_SIMILAR_TO_BASELINE")
    with pytest.raises(P.CandidateError) as exc:
        P._extract_constants(_candidate_source(
            _valid_instruction(), order=["conditions", "n_block"]))
    assert exc.value.code == "CANDIDATE_FIELD_ORDER_INCOMPLETE"


def test_validate_proposal_diff_scope():
    good = {"mechanism_hypothesis": "x" * 30,
            "prediction_signature": {"k1_first_failure_count": 0},
            "variation_diff": "--- a/k1_template.py\n+++ b/k1_template.py",
            "candidate_files": ["k1_template.py"]}
    assert P._validate_proposal(dict(good))
    bad = dict(good, variation_diff="--- a/campaigns.py\n+++ b/campaigns.py")
    with pytest.raises(P.CandidateError) as exc:
        P._validate_proposal(bad)
    assert exc.value.code == "DIFF_OUT_OF_SCOPE"


def test_compose_k1_instruction_delivers_field_order():
    text = LA.compose_k1_instruction("BASE", ["conditions", "plan_sha256"])
    assert text.startswith("BASE") and "conditions" in text \
        and "plan_sha256" in text


def test_power_is_descriptive_p_half():
    assert L.POWER["n_pairs"] == 5
    assert L.POWER["permutation_p_if_baseline_1_candidate_0"] == 0.5
    assert L.POWER["choice"] == "a_5_pairs_with_power_qualifier"


def test_campaign_lock_build_verify(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2J_ROOT", str(tmp_path / "s2j"))
    out = L.build(rev=2)
    assert out["rules_sha256"]
    v = L.verify()
    assert v["problems"] == []
    assert v["reviewer_signed"] is False
    assert v["ready_for_paid"] is False
    base = L.rsi_s2j_campaign_prereg_dir()
    assert oct((base / "h_set.json").stat().st_mode & 0o777) == "0o600"


def test_summarize_descriptive_rules():
    def r(first, af, state="DONE"):
        return {"state": state, "first_attempt": first,
                "actor_first_failure": af}
    base = {c: r(True, None) for c in ("MS1", "MS2", "MS4", "MS5")}
    base["MS3"] = r(False, "K1")
    cand = {c: r(True, None) for c in ("MS1", "MS2", "MS3", "MS4", "MS5")}
    res = R.summarize({"baseline": base, "candidate": cand})
    assert res["judgment"] == "DESCRIPTIVE_CANDIDATE_PASS"
    assert res["candidate_k1_first_failure_count"] == 0
    assert res["baseline_k1_first_failure_count"] == 1


def test_gate_artifact_drift_detected(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2J_ROOT", str(tmp_path / "s2j"))
    rel = "evidence/stage/fake_gate.json"
    p = L.rsi_s2j_root() / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{}\n")
    monkeypatch.setattr(L, "GATE_ARTIFACTS", (rel,))
    L.build(rev=1)
    assert L.verify()["problems"] == []
    p.write_text('{"tampered": true}\n')
    v = L.verify()
    assert any("闸件漂移" in x for x in v["problems"])


def test_gate2_card_renders_s2j_metrics():
    """2026-12-05 真人打回「验收指标是空的」回归：S2j 分支必须出真实数字。"""
    from orchestrator.feishu_gateway.cards import _gate2_metrics_md

    metrics = {
        "metrics_kind": "s2j_5b_confirm",
        "judgment": "NULL_BASELINE_DID_NOT_REPRODUCE",
        "baseline_k1_first_failure": 0,
        "candidate_k1_first_failure": 0,
        "candidate_other_stage_first_failure": 0,
        "candidate_final_done": 3,
        "baseline_final_done": 4,
        "arms": {
            "baseline": {"MS1": {"state": "DONE", "first_attempt": True,
                                 "stage_first_failure": None,
                                 "sessions": 3, "tokens": 100}},
            "candidate": {"MS1": {"state": "BLOCKED_INSTRUMENT",
                                  "first_attempt": False,
                                  "stage_first_failure": "confirm",
                                  "sessions": 2, "tokens": 50}},
        },
        "instrument_notes": ["baseline/MS3：阶段 confirm 仪器失败（actor 首败=None）"],
        "power_note": "5 对单侧 p=0.5",
    }
    md = _gate2_metrics_md("t", metrics, None)
    assert "NULL" in md and "BLOCKED" in md and "DONE" in md
    assert "3 会话 / 100 tok" in md and "2 会话 / 50 tok" in md
    assert "confirm" in md and "仪器" in md and "4/5" in md and "3/5" in md
    # 不得退化成旧扁平兜底的「全 -」屏。
    assert "- 位姿误差：" not in md
