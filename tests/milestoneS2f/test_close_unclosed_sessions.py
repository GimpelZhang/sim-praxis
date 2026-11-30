"""S2f AC-02：补账脚本只结账、不伪填用量、不重复结账。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from orchestrator.rsi_bridge.session_ledger import SessionLedger

_MOD = Path(__file__).resolve().parents[2] / "scripts" / "track" / "close_unclosed_sessions.py"


def _load():
    spec = importlib.util.spec_from_file_location("close_unclosed_sessions", _MOD)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_closes_only_unclosed_and_keeps_usage_unknown(tmp_path):
    mod = _load()
    path = tmp_path / "sessions.jsonl"
    led = SessionLedger(path, hard_cap_sessions=100)
    led.start(session_id="a", model="m", task="t", touchpoint="x")
    led.finish(session_id="a", usage={"input_tokens": 5, "status": "REPORTED"},
               exit_status="OK")
    led.start(session_id="b", model="m", task="t", touchpoint="y")
    led.start(session_id="c", model="m", task="t", touchpoint="z")
    led.finish(session_id="c", usage=None, exit_status="OK")

    rep = mod.close_unclosed(ledger_path=path)
    assert rep["still_unclosed"] == 0
    assert [c["session_id"] for c in rep["closed"]] == ["b"]

    rows = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    ends = [r for r in rows if r["kind"] == "session_end"]
    b = next(r for r in ends if r["session_id"] == "b")
    assert b["usage"]["status"] == "UNKNOWN" and "input_tokens" not in b["usage"]
    assert b["exit_status"] == "UNKNOWN_END"
    # a 的用量没被改写
    a = next(r for r in ends if r["session_id"] == "a")
    assert a["usage"]["input_tokens"] == 5

    # 幂等：再跑一次不再新增结账
    rep2 = mod.close_unclosed(ledger_path=path)
    assert rep2["closed"] == [] and rep2["still_unclosed"] == 0
