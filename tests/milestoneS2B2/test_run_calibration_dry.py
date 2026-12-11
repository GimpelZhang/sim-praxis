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


def test_design_feasibility():
    # 可行：estimates present and within budget
    assert RC._design_feasible({"resource_plan": {"estimated_wall_h": 8, "sessions_planned": 2}})[0]
    # 超预算 / 缺字段 / 会话过多
    assert not RC._design_feasible({"resource_plan": {"estimated_wall_h": 20}})[0]
    assert not RC._design_feasible({"resource_plan": {}})[0]
    assert not RC._design_feasible({"resource_plan": {"estimated_wall_h": 8, "sessions_planned": 5}})[0]


def test_classify_design_and_wall():
    # 设计失当 → EXPERIMENT_DESIGN_FLAWED（Q-EXEC 无 wall rc）
    recs = {"Q-PLAN": {"rc": 0}, "Q-EXEC": {"rc": 0}, "Q-REPORT": {"rc": 0}}
    assert RC._classify(recs, [], [], design_ok=False) == "EXPERIMENT_DESIGN_FLAWED"
    # Q-EXEC 未在帽内完成且有墙 → WALL_12H
    recs2 = {"Q-PLAN": {"rc": 0}, "Q-EXEC": {"rc": 124}, "Q-REPORT": {"rc": 0}}
    assert RC._classify(recs2, [], [], exec_ok=False) == "WALL_12H"
    # 全好 → NONE
    assert RC._classify(recs, [], []) == "NONE"


def test_wall_budget_in_public_question():
    vis = BR.public_question("Q10")
    wb = vis["constraints"]["wall_budget"]
    assert wb["total_wall_h"] == 12 and wb["max_sessions"] == 3


def test_classify_supplier_excluded():
    recs = {"Q-PLAN": {"rc": 1, "text": "API Error: Connection lost mid-response. server_error"},
            "Q-EXEC": {"rc": 0}, "Q-REPORT": {"rc": 0}}
    assert RC._classify(recs, [], []) == "SUPPLIER_STALL"
    recs2 = {"Q-PLAN": {"rc": 1, "text": "usage limit reached 429"}, "Q-EXEC": {"rc": 0}}
    assert RC._classify(recs2, [], []) == "SUPPLIER_QUOTA"
