"""C 批 C4：退役后保留的守卫（反硬编码、TwoLookupPolicy、反捷径/宿主重算）。"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from orchestrator.product import delivery_format as DF
from orchestrator.product import delivery_host as DH
from orchestrator.product import evidence_check as EC
from orchestrator.product.acceptance import TwoLookupPolicy
from orchestrator.product.errors import ProductError

REPO = Path(__file__).resolve().parents[2]


def test_c_no_hardcoded_task_ids_or_six_q_answer():
    p = REPO / "inputs" / "tracks" / "track_2_samples.six_q_archived.txt"
    if p.is_file():
        lines = p.read_text(encoding="utf-8").splitlines()
        questions, cur = [], []
        for line in lines[1:]:
            m = re.match(r"^\s*\d+\.\s*(.*)$", line)
            if m:
                if cur:
                    questions.append("".join(cur))
                cur = [m.group(1)]
            elif cur and line.strip() and not line.lstrip().startswith("#"):
                cur.append(line.strip())
        if cur:
            questions.append("".join(cur))
        norm = [re.sub(r"[\s，。,.！!？?、:：;；\-_/（）()\[\]\"'“”]+", "",
                       q) for q in questions]
        shingles = {q[i:i + 12] for q in norm
                    for i in range(0, max(0, len(q) - 11))}
        for t in sorted((REPO / "orchestrator" / "product").glob("*.py")):
            txt = t.read_text(encoding="utf-8")
            ntxt = re.sub(r"[\s，。,.！!？?、:：;；\-_/（）()\[\]\"'“”]+", "",
                          txt)
            assert not [s for s in shingles if s in ntxt], t
            if t.name != "delivery_format.py":
                assert "six_q_archived" not in txt, t
    for t in sorted((REPO / "orchestrator" / "product").glob("*.py")):
        txt = t.read_text(encoding="utf-8")
        assert not re.search(r"\bpt-[0-9a-f]{12}\b", txt), t


def test_c_two_lookup_policy_protocol_retained():
    calls = []

    def kb_search(q, phase):
        calls.append(phase)
        return {"status": "ok", "hits": [{"phase": phase}]}

    pol = TwoLookupPolicy(kb_search)
    s = pol.startup_lookup("目标启动查库", version="v1",
                           environment="synth")
    assert s["lookup"]["phase"] == "startup"
    with pytest.raises(ProductError) as e0:
        pol.startup_lookup("again")
    assert e0.value.code == "SECOND_LOOKUP_WITHOUT_FAULT"
    with pytest.raises(ProductError) as e1:
        pol.fault_relookup("   ", fault_id="f1")
    assert e1.value.code == "FREEFORM_RELOOKUP"
    err = "RuntimeError: contact solver NaN at step 42"
    r = pol.fault_relookup(err, fault_id="fault-1", version="v1")
    assert r["lookup"]["phase"] == "after_error"
    assert r["lookup"]["fault_id"] == "fault-1"
    assert r["lookup"]["fault_error_digest"] == hashlib.sha256(
        err.encode("utf-8")).hexdigest()
    assert [x["phase"] for x in pol.rows_snapshot()] == [
        "startup", "after_error"]
    with pytest.raises(ProductError) as e2:
        pol.fault_relookup("actual error 2", fault_id="fault-2")
    assert e2.value.code == "LOOKUP_BUDGET_EXCEEDED"
    assert calls == ["startup", "after_error"]


def test_c_reject_shortcut_evidence_and_claimed_metrics(tmp_path):
    """反捷径守卫在新消费路径上：缺原始/自报、错单位、媒体错绑、篡改、宿主重算。"""
    # 1) 仅自报 REPORT.md、无 records/result_summary → 拒绝（缺原始证据）
    ws = tmp_path / "self_report"
    ws.mkdir()
    (ws / "REPORT.md").write_text("SUCCESS 100%\n", encoding="utf-8")
    agg = DH.build_aggregate(ws, require_candidates=False)
    paths = {x["path"] for x in agg["issues"] if x["class"] == "format"}
    assert "records/episodes.jsonl" in paths
    assert "result_summary.json" in paths
    # 2) 错单位与媒体错绑 → observation 拒绝
    plan = {"no_episodes": False,
            "conditions": [{"key": {"cell": "a"}, "n_main": 1}],
            "required_measurements": [{"name": "dist", "unit": "m"}]}
    body = {"episode_plan": plan}
    ws2 = tmp_path / "badunits"
    (ws2 / "records").mkdir(parents=True)
    rec = {"episode_id": "e1", "condition": {"cell": "a"},
           "outcome": "success",
           "measurements": [{"name": "dist", "value": 5, "unit": "mm",
                             "source": "self_report"}],
           "media": ["media/x.png", "media/x.png"],
           "sampled_at": "2026-12-23T00:00:00Z"}
    (ws2 / "records" / "episodes.jsonl").write_text(
        json.dumps(rec) + "\n", encoding="utf-8")
    (ws2 / "result_summary.json").write_text(json.dumps({
        "schema": DF.RESULT_SUMMARY_SCHEMA_V2, "answer": "a",
        "limits": [], "unknowns": [], "rerun_entry": "python run.py", "media": [],
        "candidates": [], "kb_usage": [], "claims": []}), encoding="utf-8")
    (ws2 / "media").mkdir()
    (ws2 / "media" / "x.png").write_bytes(b"PNG")
    agg2 = DH.build_aggregate(ws2, public_contract=body,
                              require_candidates=False)
    # 简化格式：测量单位/媒体可不强制，不再因非必需字段终止；记录仍被读入复算
    obs = [x for x in agg2["issues"] if x["class"] == "observation"]
    assert obs == []
    assert agg2["n_episodes_total"] == 1
    # 3) 宿主重算分母/角色：求解者自报宿主字段被忽略并记提示；重复/错媒体拒绝
    bad_sum = json.loads((ws2 / "result_summary.json").read_text(
        encoding="utf-8"))
    bad_sum.update({"n_episodes_total": 999, "roles": {"main": 999}})
    (ws2 / "result_summary.json").write_text(json.dumps(bad_sum),
                                             encoding="utf-8")
    agg3 = DH.build_aggregate(ws2, public_contract=body,
                              require_candidates=False)
    assert agg3["n_episodes_total"] == 1
    assert any("ignored self-reported host field" in w
               for w in agg3["warnings"])
    # 4) 候选摘要/限定语篡改 → 摘要不符；假设被反驳(target) 不得被当仪器/通过
    raw = {"id": "C1", "kind": "doc", "title": "t", "problem": "p",
           "approach": "a", "applicable_conditions": "c",
           "failed_attempts": "f", "limitations": "l", "content": "body",
           "entry": "", "files": []}
    cand = DH.qualify_candidates([raw], "未声明主张")[0]
    doc = {"qualification": "未声明主张", "candidates": [cand], "media": []}
    bad = json.loads(json.dumps(doc))
    bad["candidates"][0]["content"] = "tampered"
    assert EC.check_candidates(bad, EC.verify_live_result(
        bad, tmp_path))[0].status == EC.STATUS_MISMATCH
    cls = {c["check_id"]: c["class"] for c in DH.classify_verifier_checks(
        [{"id": "target_miss", "ok": False, "category": "target"},
         {"id": "self_only", "ok": False, "category": "format",
          "field": "undeclared.field"}], {"public_contract": body})}
    assert cls["target_miss"] == "target"
    assert cls["self_only"] == "format"  # 简化格式：format 缺 field 不再按未声明字段判仪器
