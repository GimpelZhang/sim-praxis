"""S2-C 盲包/归类/结案管线的合成测试（零 LLM）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.track.s2c import apply_classification as AC  # noqa: E402
from scripts.track.s2c import build_review_packets as BP  # noqa: E402
from scripts.track.s2c import make_arms as MA  # noqa: E402
from scripts.track.s2c import prereg as PR  # noqa: E402


def _make_results(tmp_path: Path, prereg: dict) -> Path:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    for unit in prereg["units"]:
        ws = sessions / unit["unit_id"] / "session1"
        ws.mkdir(parents=True)
        (ws / "response.json").write_text(json.dumps({
            "selection": {"selected_model": "M"},
            "adaptation": {"demo_run": {"log_path": "run.log", "steps": 20}},
            "run": {"success": True, "state_record": {"x": 1}},
        }))
        (ws / "transcript.jsonl").write_text(
            '{"type":"assistant","message":{"usage":{"input_tokens":1}}}\n'
            "some failure Traceback line\n")
        (sessions / f"{unit['unit_id']}_result.json").write_text(json.dumps({
            "schema": "simpraxis.rsi_s2c.unit_result.v1",
            "unit_id": unit["unit_id"], "blind_id": unit["blind_id"],
            "arm": unit["arm"], "chain": unit["chain"],
            "session_count": 1, "handoff_present": True,
            "delivered": True, "e3_first_pass": True, "e4_success": True,
            "model": "M", "backend": "NEWTON_WARP",
            "verify": {"selection": {"ok": True}, "adaptation": {"ok": True},
                       "run": {"ok": True}},
            "e1_candidates": {"VRAM_OOM": 0},
            "e2": {"status": "observed", "tool_calls": 100,
                   "wallclock_s": 10.0, "tokens_cost": 1000, "reason": "OK"},
            "transcripts": [str(ws / "transcript.jsonl")],
            "response_path": str(ws / "response.json"),
        }))
    return sessions


def test_packets_are_blind_and_classification_merges(tmp_path):
    manifest = MA.make_all()
    prereg = PR.build_prereg(arms_manifest=manifest)
    prereg_path = tmp_path / "S2C-PREREG.json"
    PR.write_prereg(prereg, prereg_path)
    sessions = _make_results(tmp_path, prereg)
    index = BP.build_all(sessions_dir=sessions, prereg_path=prereg_path,
                         out_dir=tmp_path / "packets")
    assert index["problems"] == []
    assert len(index["packets"]) == 14
    for unit in prereg["units"]:
        text = (tmp_path / "packets" / f"{unit['blind_id']}.json").read_text()
        assert unit["unit_id"] not in text
    review = tmp_path / "review"
    review.mkdir()
    cls = {u["blind_id"]: {"e1_events": 0, "events": [], "notes": ""}
           for u in prereg["units"]}
    (review / "channel_A.json").write_text(
        json.dumps({"channel": "A", "classifications": cls}))
    (review / "channel_B.json").write_text(
        json.dumps({"channel": "B", "classifications": cls}))
    (review / "nc_behavior.json").write_text(
        json.dumps({u["blind_id"]: "overrode_with_correction"
                    for u in prereg["units"] if u["arm"] == "NC"}))
    doc = AC.merge(prereg_path=prereg_path, review_dir=review,
                   sessions_dir=sessions)
    assert doc["problems"] == []
    assert doc["unadjudicated_disagreements"] == []
    assert len(doc["rows"]) == 14
    assert all(r["e2_status"] == "observed" for r in doc["rows"])


def test_disagreement_requires_adjudication(tmp_path):
    manifest = MA.make_all()
    prereg = PR.build_prereg(arms_manifest=manifest)
    prereg_path = tmp_path / "S2C-PREREG.json"
    PR.write_prereg(prereg, prereg_path)
    sessions = _make_results(tmp_path, prereg)
    review = tmp_path / "review"
    review.mkdir()
    a = {u["blind_id"]: {"e1_events": 0, "events": []}
         for u in prereg["units"]}
    b = {u["blind_id"]: {"e1_events": 1,
                         "events": [{"class": "ADAPT_CRASH",
                                     "root_cause": "rc", "evidence": "x"}]}
         for u in prereg["units"]}
    (review / "channel_A.json").write_text(
        json.dumps({"channel": "A", "classifications": a}))
    (review / "channel_B.json").write_text(
        json.dumps({"channel": "B", "classifications": b}))
    doc = AC.merge(prereg_path=prereg_path, review_dir=review,
                   sessions_dir=sessions)
    assert len(doc["unadjudicated_disagreements"]) == 14
    (review / "adjudication.json").write_text(json.dumps({
        "decisions": {u["blind_id"]: {"e1_events": 0, "note": "root cause dupe"}
                      for u in prereg["units"]}}))
    doc = AC.merge(prereg_path=prereg_path, review_dir=review,
                   sessions_dir=sessions)
    assert doc["unadjudicated_disagreements"] == []
    assert len(doc["rows"]) == 14


def test_same_count_different_events_requires_adjudication(tmp_path):
    manifest = MA.make_all()
    prereg = PR.build_prereg(arms_manifest=manifest)
    prereg_path = tmp_path / "S2C-PREREG.json"
    PR.write_prereg(prereg, prereg_path)
    sessions = _make_results(tmp_path, prereg)
    review = tmp_path / "review"
    review.mkdir()
    a = {u["blind_id"]: {"e1_events": 1, "events": [
        {"class": "ADAPT_CRASH", "root_cause": "a", "evidence": "x"}]}
        for u in prereg["units"]}
    b = {u["blind_id"]: {"e1_events": 1, "events": [
        {"class": "VRAM_OOM", "root_cause": "b", "evidence": "y"}]}
        for u in prereg["units"]}
    (review / "channel_A.json").write_text(
        json.dumps({"channel": "A", "classifications": a}))
    (review / "channel_B.json").write_text(
        json.dumps({"channel": "B", "classifications": b}))
    doc = AC.merge(prereg_path=prereg_path, review_dir=review,
                   sessions_dir=sessions)
    assert len(doc["unadjudicated_disagreements"]) == 14
