"""Next-phase M2 回归：429 暂停续跑、人话条款、隐藏值脱敏、防泄漏、
简化格式、工具证明（Gazebo 通用观察 + ManiSkill launcher）与超时清理。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from orchestrator.product import cli as CLI
from orchestrator.product import contract_form as CF
from orchestrator.product import delivery_host as DH
from orchestrator.product import live_cards as LC
from orchestrator.product import live_service as LS
from orchestrator.product import live_session as LX
from orchestrator.product import tool_witness as TW
from orchestrator.product.errors import ProductError
from orchestrator.product.task_store import TaskStore
from tests.product import test_core_c_protocol as PC
from tests.product import test_next_m1 as M1

CLAUSES = ["机器人必须在 Gazebo 物理世界中移动",
           "覆盖率与碰撞必须从原始记录复算",
           "隐藏初态由宿主复跑，求解者不得读取"]


# ------------------------------- 429 暂停续跑 -------------------------------
def _res429(spec, elapsed=12.3):
    r = PC._ok_result(spec, ok=False)
    r.rc = 1
    r.elapsed_s = elapsed
    r.transcript = ""
    r.proxy_stats = {"lines": 1, "allow": 1, "deny": 0,
                     "deny_reasons": [], "statuses": [429]}
    r.error = "429 usage limit"
    return r


def test_provider_429_pauses_keeps_task_and_resumes_same_phase(tmp_path,
                                                               monkeypatch):
    M1._no_provisioning(monkeypatch)
    cfg = PC._cfg(tmp_path, max_repair_rounds=2, max_sessions=6)
    store = TaskStore(cfg.root)
    tid = PC._new_task(store, cfg, "429 暂停续跑")
    phases = []

    def sess(spec, calls):
        phases.append(spec.session_id)
        if spec.session_id == "design-1" and len(
                [p for p in phases if p == "design-1"]) == 1:
            return _res429(spec)
        if spec.phase == "design":
            M1._write_valid_design_out(Path(spec.workspace))
            return PC._ok_result(spec)
        PC._write_solve_ws(Path(spec.workspace))
        return PC._ok_result(spec)

    def verifier(**kw):
        if kw.get("run_host_protocol") is False:
            return M1._verifier_controls_ok(**kw)
        return {"accepted": True, "verdict": "success", "checks": []}

    PC._wire(monkeypatch, sess, verifier)
    svc = PC._service(cfg)
    out = svc.run(tid)
    assert out["status"] == "paused" and out["code"] == "PROVIDER_429"
    t = store.get_task(tid)
    assert t["paused"] == 1 and t["state"] not in (
        "delivered", "blocked", "cancelled")
    assert not store.task_path(tid, "result", "result.json").is_file()
    st = json.loads(store.task_path(
        tid, "state", "live_service_state.json").read_text(encoding="utf-8"))
    assert st["sessions"] == [] and st["active_seconds"] == 0.0
    assert st["design_attempts"] == 0
    assert len(st["quota_pauses"]) == 1 and st["quota_resume_epoch"] == 1
    # 恢复后从原阶段（design-1）继续，429 不耗会话/时间/尝试
    store.resume_task(tid)
    assert store.get_task(tid)["paused"] == 0
    out2 = svc.run(tid)
    assert out2["status"] == "accepted", out2
    assert phases == ["design-1", "design-1-r1", "solve-1"]
    st2 = json.loads(store.task_path(
        tid, "state", "live_service_state.json").read_text(encoding="utf-8"))
    assert len(st2["sessions"]) == 2
    assert st2["design_attempts"] == 1 and st2["solve_attempts"] == 1
    assert st2["active_seconds"] == pytest.approx(0.2, abs=0.01)


# ------------------------------- 人话条款 #7 -------------------------------
def test_clauses_required_at_intake_and_bound_into_checklist_card(tmp_path,
                                                                    capsys):
    cfg = PC._cfg(tmp_path)
    cfgp = tmp_path / "cfg.json"
    cfgp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False),
                    encoding="utf-8")
    goal = "使用纸浅，帮我做一个 mujoco 的稳定输出验证"
    assert CLI.main(["--config", str(cfgp), "run", goal]) == 0
    miss = json.loads(capsys.readouterr().out)
    assert miss["status"] == "needs_clarification"
    assert any("3–6" in x for x in miss["clarifications"])
    assert TaskStore(cfg.root).list_tasks() == []
    args = ["--config", str(cfgp), "run", goal]
    for c in CLAUSES:
        args += ["--clause", c]
    assert CLI.main(args) == 0
    ok = json.loads(capsys.readouterr().out)
    assert ok["status"] == "accepted"
    assert ok["understood"]["acceptance_clauses"] == CLAUSES
    store = TaskStore(cfg.root)
    tid = ok["task_id"]
    store.confirm_task(tid)
    contract = CF.build_contract(store.get_task(tid), cfg)["contract"]
    assert contract["acceptance_clauses"] == CLAUSES
    assert contract["checklist"][1:-1] == CLAUSES
    assert contract["environment"]["acceptance_clauses"] == CLAUSES
    card = LC.build_gate1_card(
        task=store.get_task(tid), bound_digest="d" * 64,
        checklist=contract["checklist"], contract=contract, cfg=cfg,
        expires_at_ms=123, callback_prefix="g")
    text = json.dumps(card, ensure_ascii=False)
    for c in CLAUSES:
        assert c in text
    # 缺条款直接调 build_contract 也不得回退套话
    t2, _ = store.create_task(
        submission_key="noclause", statement=goal, track=1, question_no=1,
        toolchain="mujoco", title="t", budget=cfg.budget_dict,
        question_snapshot=None,
        environment={"mode": "production", "run_mode": "production"})
    assert CF.build_contract(t2, cfg)["status"] == "needs_clarification"


def test_clause_map_must_copy_clauses_exactly(tmp_path):
    cfg = PC._cfg(tmp_path, max_repair_rounds=2, max_sessions=6)
    store = TaskStore(cfg.root)
    task, _ = store.create_task(
        submission_key="clmap", statement="条款映射", track=1,
        question_no=1, toolchain="mujoco", title="t",
        budget=cfg.budget_dict, question_snapshot=None,
        environment={"mode": "production", "run_mode": "production",
                     "acceptance_clauses": CLAUSES})
    tid = task["task_id"]
    store.confirm_task(tid)
    contract = CF.build_contract(store.get_task(tid), cfg)["contract"]
    svc = LS.LiveProductionService(cfg, contract=contract)
    M1._write_valid_design_out(tmp_path)
    plan_p = tmp_path / "design_out" / "acceptance_design.json"
    base = json.loads(plan_p.read_text(encoding="utf-8"))
    with pytest.raises(ProductError) as ei:
        svc._design_schema_checks(tid, tmp_path / "design_out")
    assert ei.value.code == "DESIGN_CLAUSE_MAP_INVALID"
    bad = dict(base, clause_map=[
        {"clause": CLAUSES[0] + "（改写）", "checks": ["C1"]},
        {"clause": CLAUSES[1], "checks": ["C2"]},
        {"clause": CLAUSES[2], "checks": ["C3"]}])
    plan_p.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ProductError) as ei2:
        svc._design_schema_checks(tid, tmp_path / "design_out")
    assert ei2.value.code == "DESIGN_CLAUSE_MAP_INVALID"
    good = dict(base, clause_map=[
        {"clause": CLAUSES[0], "checks": ["C1"]},
        {"clause": CLAUSES[1], "checks": ["C2"]},
        {"clause": CLAUSES[2], "checks": ["C3"]}])
    plan_p.write_text(json.dumps(good, ensure_ascii=False), encoding="utf-8")
    plan, _ = svc._design_schema_checks(tid, tmp_path / "design_out")
    assert plan["clause_map"] == good["clause_map"]


# ------------------------------- #5 隐藏值脱敏 ------------------------------
def test_hidden_private_tokens_only_hidden_values_and_full_number_token():
    hidden = {
        "hidden_case": {"case_id": "hid_a"},
        "hidden_initial_state": {"cases": {"hid_a": {
            "box": "box", "shared": "shared-public-word",
            "note": "UNIQUE_HIDDEN_STR", "x": 2.8, "y": 0.85}}}}
    pub = "public contract mentions box shared-public-word and 0.85"
    verify = "verify.py reads shared-public-word and field run_kind"
    toks = LS._hidden_private_tokens(
        hidden, exempt_texts=(pub + "\n" + verify,))
    assert "hid_a" in toks and "UNIQUE_HIDDEN_STR" in toks
    assert "2.8" in toks
    assert "shared-public-word" not in toks
    assert "0.85" not in toks and "box" not in toks
    msg = ("run_kind must be public|hidden; lidar sensor; x=2.8 and "
           "12.8 stays; val=0.85; hid_a UNIQUE_HIDDEN_STR")
    red = LS.LiveProductionService._redact(msg, toks)
    assert "run_kind" in red and "lidar" in red and "12.8" in red
    assert "0.85" in red  # 公开契约已有，不遮
    assert "2.8" not in red.replace("12.8", "")
    assert "hid_a" not in red and "UNIQUE_HIDDEN_STR" not in red


def test_freeze_rejects_verify_py_embedding_hidden_only_values(tmp_path,
                                                              monkeypatch):
    cfg = PC._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid = PC._new_task(store, cfg, "防泄漏")
    svc = PC._service(cfg)
    M1._write_valid_design_out(tmp_path)
    dout = tmp_path / "design_out"
    plan_p = dout / "acceptance_design.json"
    plan = json.loads(plan_p.read_text(encoding="utf-8"))
    plan["public_contract"]["requirements"] = ["shared-public-word 可测"]
    plan["hidden_inputs"] = {
        "hidden_case": {"case_id": "holdout_alpha"},
        "hidden_initial_state": {"state": {"val": "ONLY_HIDDEN_VAL",
                                            "shared": "shared-public-word"}}}
    plan_p.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    # 公私共有值（shared-public-word）出现在 verify.py 不得误判泄漏
    (dout / "verify.py").write_text(
        "print('{}')\n# shared-public-word check\n", encoding="utf-8")
    monkeypatch.setattr(LS, "run_verifier_container",
                        lambda **kw: {"accepted": Path(str(
                            kw["workspace_dir"])).name == "positive",
                            "verdict": "success", "checks": []})
    parsed, _ = svc._design_schema_checks(tid, dout)
    svc._freeze_design(tid, {}, dout, parsed)
    # 命中隐藏 case_id → DESIGN_HIDDEN_LEAK
    (dout / "verify.py").write_text(
        "print('{}')\n# holdout_alpha\n", encoding="utf-8")
    with pytest.raises(ProductError) as ei:
        svc._freeze_design(tid, {}, dout, parsed)
    assert ei.value.code == "DESIGN_HIDDEN_LEAK"
    # 命中仅隐藏值 → DESIGN_HIDDEN_LEAK
    (dout / "verify.py").write_text(
        "print('{}')\n# ONLY_HIDDEN_VAL\n", encoding="utf-8")
    with pytest.raises(ProductError) as ei2:
        svc._freeze_design(tid, {}, dout, parsed)
    assert ei2.value.code == "DESIGN_HIDDEN_LEAK"


# ------------------------------- #8 简化格式 --------------------------------
def _minimal_ws(tmp_path, *, summary=None, records=True):
    ws = tmp_path / "ws"
    (ws / "records").mkdir(parents=True)
    if records:
        (ws / "records" / "episodes.jsonl").write_text(
            json.dumps({"episode_id": "e1", "note": "minimal record"}) +
            "\n", encoding="utf-8")
    if summary is None:
        summary = {"schema": "simpraxis.product.result_summary.v2",
                   "answer": "ok", "rerun_entry": "python run.py"}
    (ws / "result_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    return ws


def test_simplified_format_only_requires_summary_records_rerun(tmp_path):
    ws = _minimal_ws(tmp_path)
    agg = DH.build_aggregate(ws, public_contract={"episode_plan": {
        "no_episodes": False, "conditions": [
            {"key": {"cell": "a"}, "n_main": 1}],
        "required_measurements": [{"name": "dist", "unit": "m"}]}},
        require_candidates=True)
    assert agg["issues"] == []
    assert any("可选字段" in w for w in agg["warnings"])
    assert agg["n_episodes_total"] == 1
    # 缺 answer / rerun_entry / 原始记录 → 强制失败
    ws2 = _minimal_ws(tmp_path / "bad", summary={"schema": "x"})
    res2 = DH.validate_workspace(ws2, None)
    msgs = " ".join(x["message"] for x in res2["issues"])
    assert "answer" in msgs and "rerun_entry" in msgs
    ws3 = _minimal_ws(tmp_path / "nomrec", records=False)
    res3 = DH.validate_workspace(ws3, None)
    assert any("records/episodes.jsonl" in x["path"]
               for x in res3["issues"])


# ------------------------------- #6 工具证明 --------------------------------
def _gazebo_trace(run_dir: Path):
    run_dir.mkdir(parents=True, exist_ok=True)
    rows = [{"t_s": 0.0, "pose": {"x_m": 1.0, "y_m": 2.0}},
            {"t_s": 1.0, "pose": {"x_m": 2.0, "y_m": 2.5}},
            {"t_s": 2.0, "pose": {"x_m": 3.0, "y_m": 3.0}}]
    (run_dir / "trace.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def _gazebo_obs(t=1.0):
    return {
        "process_seen": True, "clocks": [0.0, 1.5],
        "sensor_traffic": True, "command_traffic": True,
        "observer_errors": [],
        "poses": [
            {"t": 0.0, "models": {"robot": [1.0, 2.0, 0.0],
                                   "wall": [0.0, 0.0, 0.0]}},
            {"t": 1.0, "models": {"robot": [2.0, 2.5, 0.0],
                                   "wall": [0.0, 0.0, 0.0]}},
            {"t": 2.0, "models": {"robot": [3.0, 3.0, 0.0],
                                   "wall": [0.0, 0.0, 0.0]}}]}


def test_gazebo_witness_pass_fail_instrument_and_declared_trace(tmp_path):
    rd = tmp_path / "run"
    _gazebo_trace(rd)
    pc = {"tool_evidence": {"trace_file": "trace.jsonl",
                            "time_field": "t_s",
                            "position_fields": ["pose.x_m", "pose.y_m"]}}
    ok = TW.evaluate_gazebo(_gazebo_obs(), rd, pc)
    assert ok["ok"] is True and ok["trace_correlated"] is True
    assert "已核实" in ok["reason"]
    assert ok["trace_check"]["best"]["model"] == "robot"
    # 无进程 → 明确“闭环未在 Gazebo 运行”
    o2 = _gazebo_obs()
    o2["process_seen"] = False
    bad = TW.evaluate_gazebo(o2, rd, pc)
    assert bad["ok"] is False and "闭环未在 Gazebo 运行" in bad["reason"]
    # 旁边空跑 Gazebo（进程/话题/时间/位姿都有），但轨迹位姿不符 → 拒
    (rd / "trace.jsonl").write_text("\n".join(json.dumps({
        "t_s": float(i), "pose": {"x_m": 9.0, "y_m": 9.0}})
        for i in range(3)) + "\n", encoding="utf-8")
    fake = TW.evaluate_gazebo(_gazebo_obs(), rd, pc)
    assert fake["ok"] is False and "不一致" in fake["reason"]
    # observer 自身故障 → instrument_error（假方案不得混判为仪器）
    o3 = _gazebo_obs()
    o3["observer_errors"] = ["docker exec failed"]
    inst = TW.evaluate_gazebo(o3, rd, pc)
    assert inst["instrument_error"] and inst["ok"] is False
    # 自动发现轨迹（无 tool_evidence 声明；旧任务回放）
    _gazebo_trace(rd)
    auto = TW.evaluate_gazebo(_gazebo_obs(), rd, {})
    assert auto["ok"] is True and auto["trace_check"]["trace"][
        "time_field"] == "t_s"


def test_maniskill_witness_steps_state_and_trace(tmp_path):
    rd = tmp_path / "run"
    rd.mkdir()
    rows = [{"step": 0, "t": 0.0, "object_pos_m": [0.2, 0.0, 0.02]},
            {"step": 1, "t": 0.033, "object_pos_m": [0.22, 0.01, 0.02]},
            {"step": 2, "t": 0.066, "object_pos_m": [0.24, 0.02, 0.02]}]
    (rd / "trajectory.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    wp = tmp_path / "engine_witness.jsonl"
    wit = [{"type": "launcher_start"},
           {"type": "launcher_patched", "gym": True},
           {"type": "step", "n": 1,
            "actors": {"obj": [0.2, 0.0, 0.02], "arm": [0.1, 0.0, 0.3]}},
           {"type": "step", "n": 2,
            "actors": {"obj": [0.22, 0.01, 0.02], "arm": [0.11, 0.0, 0.3]}},
           {"type": "step", "n": 3,
            "actors": {"obj": [0.24, 0.02, 0.02], "arm": [0.12, 0.0, 0.3]}},
           {"type": "launcher_end", "rc": 0, "steps": 3}]
    wp.write_text("\n".join(json.dumps(x) for x in wit) + "\n",
                  encoding="utf-8")
    ok = TW.evaluate_maniskill(wp, rd, {})
    assert ok["ok"] is True and ok["steps"] == 3
    assert ok["state_changed"] is True and ok["trace_correlated"] is True
    # 未真正步进 → 拒（“闭环未在指定工具中运行”）
    wp2 = tmp_path / "w2.jsonl"
    wp2.write_text("\n".join(json.dumps(x) for x in wit[:2]) + "\n",
                   encoding="utf-8")
    bad = TW.evaluate_maniskill(wp2, rd, {})
    assert bad["ok"] is False and "闭环未在指定工具中运行" in bad["reason"]
    # 启动器未运行 → 仪器问题
    inst = TW.evaluate_maniskill(tmp_path / "missing.jsonl", rd, {})
    assert inst["instrument_error"]
    assert TW.wrap_maniskill_command(
        "python tools/collect.py --config c.json") == (
        "python3 /host_tools/tool_launcher.py tools/collect.py --config c.json")
    assert TW.profile_for("Gazebo") == "gazebo"
    assert TW.profile_for("ManiSkill") == "maniskill"


def test_host_run_timeout_kills_named_container(tmp_path, monkeypatch):
    vd, ws = M1._host_fixture(tmp_path)
    calls = []

    class R:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(argv, **kw):
        calls.append(argv)
        if argv[:2] == ["docker", "run"]:
            raise LX.subprocess.TimeoutExpired(argv, 1)
        return R()

    monkeypatch.setattr(LX.subprocess, "run", fake_run)
    rep = LX.run_verifier_container(
        verifier_dir=vd, workspace_dir=ws, image="fixture/image:1",
        timeout_s=1)
    assert rep["accepted"] is False
    assert rep["verifier_error"] == "host_run_timeout"
    run_argv = calls[0]
    assert "--name" in run_argv
    cname = run_argv[run_argv.index("--name") + 1]
    assert ["docker", "rm", "-f", cname] in calls
