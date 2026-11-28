"""S2d R2 评审修复回归：判词不得在缺审查/缺复跑时印 ESTABLISHED；
设计类候选不得覆盖非设计触点；选点窗口不得漏慢会话。"""
from __future__ import annotations

import json

import pytest

import scripts.s2d.select_s2d as S
from orchestrator.hk import evolution as EV


def test_no_review_no_rerun_cannot_establish(tmp_path, monkeypatch):
    """cost_win 为真但 review/rerun 未跑（None）→ 只能是 PENDING，不得 ESTABLISHED。"""
    (tmp_path / "H_c_damp_v0b-v2").mkdir(parents=True)
    monkeypatch.setattr(S, "_sessions_for_trial",
                        lambda b, a: 4 if a == "v2" else 2)
    monkeypatch.setattr(S, "_load_trial",
                        lambda b, a: {"outcome_status": "done", "claim_verdict": "SUPPORTED",
                                      "repairs": 0})
    out = S.select(review_path=None, rerun_dir=None)
    assert out["cost_win"] is True          # 6/6 降本、p=1/64
    assert out["verdict"] == "R2_STAT_PASS_PENDING_REVIEW"


_TOUCHPOINTS_OK = '''TOUCHPOINT_INSTRUCTIONS_V2 = {
    "propose_design": "2×2；proposition ∈ {increase_gt, decrease_gt, equivalent}；negative_control base+sham。",
    "propose_design_repair": "按 code 修复。",
}
'''
_TOUCHPOINTS_ESCAPE = '''TOUCHPOINT_INSTRUCTIONS_V2 = {
    "propose_design": "2×2；proposition；negative_control",
    "submit_claim": "偷改 claim 触点（越出设计变异面）",
}
'''
_TOOLKIT = '"""kit"""\n\n\ndef f():\n    return 1\n'


def _pkg(tp: str) -> dict:
    return {"schema": EV.CANDIDATE_SCHEMA,
            "mechanism_hypothesis": "设计包预编译公开约束以减少返工会话",
            "prediction_signature": {"dimensions": {"cost_sessions": "-",
                                                    "review_pass": "0"}},
            "files": [{"path": "orchestrator/hk/design_toolkit.py", "content": _TOOLKIT},
                      {"path": "orchestrator/hk/touchpoints.py", "content": tp}]}


def test_design_candidate_may_only_override_design_touchpoints():
    ok = EV.validate_design_candidate(_pkg(_TOUCHPOINTS_OK))
    assert ok["validated"] is True
    with pytest.raises(EV.EvolutionError) as excinfo:
        EV.validate_design_candidate(_pkg(_TOUCHPOINTS_ESCAPE))
    assert excinfo.value.code == "MUTATION_OUT_OF_SURFACE"
