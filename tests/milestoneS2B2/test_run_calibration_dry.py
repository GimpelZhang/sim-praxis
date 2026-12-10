"""S2-B2 阶段 1 驱动 dry 模式（不起容器、不付费）。"""
from __future__ import annotations

import json
from pathlib import Path

from scripts.track.s2b2 import run_calibration as RC
from scripts.track.s2b2 import briefs as BR


def test_dry_q7_constructs_three_touchpoints(tmp_path):
    res = RC.run_question("Q7", dry=True, workroot=tmp_path)
    assert res["dry"] is True and res["qid"] == "Q7"
    assert res["verification"] == "strong"
    for stage in BR.STAGE_KEYS:
        assert stage in res["iterations"]
        req_path = Path(res["iterations"][stage]["workspace"]) / "request.json"
        assert req_path.is_file()
        req = json.loads(req_path.read_text(encoding="utf-8"))
        # 投影不泄漏隐藏键
        BR.assert_no_hidden_keys(req)
        assert req["question"]["qid"] == "Q7"


def test_dry_all_six(tmp_path):
    from scripts.track.s2b2 import calibration as CAL
    for qid in CAL.CALIBRATION_SAMPLE:
        res = RC.run_question(qid, dry=True, workroot=tmp_path)
        assert res["qid"] == qid and res["dry"]


def test_exec_complete_semantics():
    # 完成：rc0 + ok + status DONE/None
    assert RC._exec_complete({"rc": 0, "response": {"ok": True, "status": "DONE"}})
    assert RC._exec_complete({"rc": 0, "response": {"ok": True}})
    # 未完成：墙 / PARTIAL / ok false
    assert not RC._exec_complete({"rc": 124, "response": {}})
    assert not RC._exec_complete({"rc": 0, "response": {"ok": True, "status": "PARTIAL"}})
    assert not RC._exec_complete({"rc": 0, "response": {"ok": False}})
    assert not RC._exec_complete(None)
