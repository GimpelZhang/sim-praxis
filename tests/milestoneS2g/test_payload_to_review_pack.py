"""S2g 集成回归（零付费）：真实宿主 study → runner 证据载荷 → 验收 → 审查包。

design 2026-12-01 要求（I-26 之后）：后续任务开任何付费会话前，必须有这条真实形状的
集成测试，断言每个 `study:*` 键及其嵌套结构**原样到达**审查包，且不含 raw_blocks。

fixture `tests/fixtures/s2g_fluid_study.json` 是 2026-12-01 宿主参考正控的真实产物
（CPU 科学块 + GPU 跨后端块 + 逐 block 原始行），不是手写样例。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.track import acceptance as A  # noqa: E402
from scripts.track import review_track as RT  # noqa: E402
from scripts.track import run_fluid as RF  # noqa: E402

FIXTURE = REPO / "tests" / "fixtures" / "s2g_fluid_study.json"


def _study() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_payload_keeps_every_study_key_and_drops_raw_blocks():
    out = _study()
    payload = RF._host_study_payload(out)
    assert set(payload["studies"]) == set(out["studies"])
    text = json.dumps(payload, ensure_ascii=False)
    assert "raw_blocks" not in text and "raw_gpu_blocks" not in text
    # 嵌套结构必须原样到达（I-26 的形状）
    assert "not_covered" in text and "non_degenerate" in text
    assert "verdicts_equal" in text and "delta_margins" in text


def test_acceptance_passes_on_real_study_claims(tmp_path: Path):
    out = _study()
    claims = RF._host_claims(out, "0" * 64)
    assert {c["role"] for c in claims} == set(RF.ROLES)
    nc = out["studies"]["study:negative_control"]
    ev = A.question_evidence(
        task_id="T2-5",
        subquestions=[{"id": f"SQ{i}", "answered": True,
                       "answer_ref": f"report.md#sq{i}", "boundary_reason": ""}
                      for i in (1, 2, 3, 4)],
        claims=claims, boundaries="边界示例：最小实证 ≠ 倒水全任务")
    ev["negative_control"] = {
        "verdict": "SUPPORTED",
        "ci": nc["subthreshold_load_perturbation"]["ci"],
        "evidence_control": "subthreshold_load_perturbation",
    }
    v = A.accept_question(ev, require_negative_control=True,
                          required_claim_roles=RF.ROLES)
    assert v.accepted, v.reasons


def test_review_pack_carries_full_studies(tmp_path: Path):
    out = _study()
    claims = RF._host_claims(out, "0" * 64)
    ev_path = RF._write_review_evidence(tmp_path, out, claims)
    evidence = json.loads(ev_path.read_text(encoding="utf-8"))
    assert set(evidence["role_evidence"]) == set(RF.ROLES)
    assert "robustness_worst_case" in evidence["cross_backend_reading"]

    pack = RT.build_pack(instance_id="T2-5-review", kind="question",
                         channel="channel_a",
                         task={"task_id": "T2-5", "title": "厨房倒水（流体耦合）"},
                         public_summary={"deliverable": "答案报告",
                                         "acc_verdict": "ACCEPT", "acc_level": "A5"},
                         evidence=evidence,
                         role_evidence=evidence["role_evidence"],
                         environment=evidence["environment"],
                         repro_commands=evidence["repro_commands"])
    prompt = RT.render_prompt(pack)
    text = json.dumps(pack, ensure_ascii=False) + prompt
    for key in out["studies"]:
        assert key in text, f"审查包丢了 {key}"
    assert "raw_blocks" not in text
    assert "study:negative_control" in text
    assert "subthreshold_load_perturbation" in text


def test_output_contract_matches_acceptance_semantics():
    """I-27 回归：契约文本必须与 acceptance 的覆盖判定一致。

    acceptance：answer_ref 为空 → 任何 answered 取值都算未答。契约必须明写
    「answer_ref 任何情况都必填」，否则 actor 会按字段提示只给 boundary_reason。
    """
    rule = RF._OUTPUT_CONTRACT["rule"]
    ref_hint = RF._OUTPUT_CONTRACT["fields"]["subquestions"][0]["answer_ref"]
    assert "一律" in rule and "answer_ref" in rule
    assert "必填" in ref_hint
    # 行为核对：answered=false + 空 ref 被拒；补上 ref 后被接受
    def ev(ref: str) -> dict:
        return {"schema": A.SCHEMA_QUESTION, "task_id": "T2-5",
                "subquestions": [{"id": "SQ1", "answered": True,
                                  "answer_ref": "report.md#sq1"}],
                "claims": [], "boundaries": "b", "negative_control": {}}
    doc = ev("")
    doc["subquestions"] = [{"id": "SQ3", "answered": False, "answer_ref": "",
                            "boundary_reason": "边界"}]
    v = A.accept_question(doc)
    assert A.Q_SUBQUESTION_UNANSWERED in v.reasons
    doc["subquestions"][0]["answer_ref"] = "report.md#sq3-boundary"
    v2 = A.accept_question(doc)
    assert A.Q_SUBQUESTION_UNANSWERED not in v2.reasons
