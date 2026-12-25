"""C 批 C2：接到真机路径——格式校验/汇总挂载/五类路由/隐藏协议/旧版重批。"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest

from orchestrator.product import delivery_format as DF
from orchestrator.product import delivery_host as DH
from orchestrator.product import live_cards as LC
from orchestrator.product import live_service as LS
from orchestrator.product import live_session as LX
from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.feishu_live import PRODUCT_MARKER, CallbackStore
from orchestrator.product.gate1 import (
    apply_decision, create_gate1_request, fixture_payload, get_decision)
from orchestrator.product.task_store import TaskStore

PLAN = {"no_episodes": False,
        "conditions": [{"key": {"mass_level": "light"}, "n_main": 1}],
        "required_measurements": [{"name": "distance_m", "unit": "m"}]}
CONTRACT = {
    "title": "C2 合成任务", "checklist": ["目标可测"],
    "environment": {"image": "synthetic:1",
                    "timeouts": {"design_timeout_s": 600,
                                 "solve_timeout_s": 600,
                                 "gate1_timeout_s": 10,
                                 "signoff_timeout_s": 10}},
    "external_contact_scope": ["provider only"],
    "media_scope": ["report"],
    "design_constraints": "仅依据目标",
    "acceptance_level": "L3", "signoff_required": False,
    "require_candidates": False, "delivery_format_version": 2,
    "contract_version": 1}


def _cfg(tmp_path, *, max_repair_rounds=2, max_sessions=4):
    tmp_path.mkdir(parents=True, exist_ok=True)
    b1 = tmp_path / "b1.txt"
    b1.write_text("Track 1: tools\n1. mujoco\nmu\n", encoding="utf-8")
    b2 = tmp_path / "b2.txt"
    b2.write_text("Track 2: q\n1. q\n", encoding="utf-8")
    return ProductConfig(
        root=tmp_path / "prod", track1_bank=b1, track2_bank=b2,
        run_mode="production", human_approver_id="human:owner",
        external_contact_scope=["provider only"],
        max_sessions=max_sessions, max_repair_rounds=max_repair_rounds,
        max_active_seconds=5400, min_free_bytes=1,
        extra={"data_root": str(tmp_path / "data"),
               "kb_root": str(tmp_path / "kb"),
               "data_product_root": str(tmp_path / "data" / "product"),
               "platforms": {"mujoco": {"image": "synthetic:1"}}})


def _approve(store, cfg, tid, contract, *, with_contract_sha=False):
    env = dict(contract.get("environment") or {})
    if with_contract_sha:
        env["contract_sha256"] = store.get_task(tid)["environment"][
            "contract_sha256"]
    req = create_gate1_request(
        store, tid, checklist=list(contract["checklist"]),
        environment=env,
        external_contact_scope=list(contract.get("external_contact_scope")
                                    or ["provider only"]),
        media_scope=list(contract.get("media_scope") or ["report"]))
    res = apply_decision(
        store, tid, fixture_payload(
            task_id=tid, bound_digest=req.bound_digest,
            expires_at_ms=10**15, approver_id=cfg.human_approver_id,
            source="human_card", nonce="n-" + str(time.time_ns())),
        config=cfg, now_ms=1000)
    assert res.ok, res.to_dict()


def _new_task(store, cfg, text, *, contract=CONTRACT, approve=True):
    task, _ = store.create_task(
        submission_key="k-" + hashlib.sha256(
            (text + str(time.time_ns())).encode()).hexdigest()[:12],
        statement=text, track=1, question_no=1, toolchain="mujoco",
        title="C2", question_snapshot=None, budget=cfg.budget_dict,
        environment={"mode": "production", "run_mode": "production"},
        external_contact_scope=["provider only"], media_scope=["report"])
    tid = task["task_id"]
    store.confirm_task(tid)
    if approve:
        _approve(store, cfg, tid, contract)
    return tid


def _prefreeze(store, tid, hidden=None, plan=None):
    frozen = store.task_path(tid, "state", "l3_frozen")
    vdir = frozen / "verifier"
    vdir.mkdir(parents=True, exist_ok=True)
    (frozen / "freeze.json").write_text(json.dumps({
        "schema": "simpraxis.product.l3_freeze.v1", "task_id": tid,
        "freeze_digest": "f" * 64, "controls_passed": True}),
        encoding="utf-8")
    (frozen / "public_contract.json").write_text(json.dumps({
        "schema": "simpraxis.product.public_contract.v1", "task_id": tid,
        "public_contract": {"requirements": ["r"], "episode_plan":
                            plan or PLAN},
        "criteria": []}), encoding="utf-8")
    (vdir / "verify.py").write_text("print('{}')\n", encoding="utf-8")
    if hidden is not None:
        (vdir / "hidden_inputs.json").write_text(
            json.dumps(hidden, ensure_ascii=False), encoding="utf-8")
    return frozen


def _write_solve_ws(ws, *, valid=True, derived=None, extra_summary=None):
    ws = Path(ws)
    (ws / "records").mkdir(parents=True, exist_ok=True)
    if valid:
        rec = {"episode_id": "e1",
               "condition": {"mass_level": "light"}, "outcome": "success",
               "measurements": [{"name": "distance_m", "value": 0.1,
                                 "unit": "m", "source": "sim"}],
               "media": [], "sampled_at": "2026-12-23T00:00:00Z"}
        summary = {"schema": DF.RESULT_SUMMARY_SCHEMA_V2,
                   "answer": "合成答案", "limits": [], "unknowns": [],
                   "rerun_entry": "", "media": [],
                   "candidates": [{"id": "C1", "title": "t",
                                   "problem": "p", "approach": "a",
                                   "applicable_conditions": "c",
                                   "failed_attempts": "f",
                                   "limitations": "l", "content": "body"}],
                   "kb_usage": [], "claims": []}
    else:
        rec = {"episode_id": "e1",
               "condition": {"mass_level": "light"}, "outcome": "success",
               "measurements": [{"name": "distance_m", "value": "bad",
                                 "unit": "m"}],
               "media": [], "sampled_at": "not-a-date"}
        summary = {"schema": DF.RESULT_SUMMARY_SCHEMA_V2, "limits": [],
                   "unknowns": [], "rerun_entry": "", "media": [],
                   "candidates": [], "kb_usage": [], "claims": []}
    (ws / "records" / "episodes.jsonl").write_text(
        json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
    if extra_summary:
        summary.update(extra_summary)
    (ws / "result_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    if derived is not None:
        (ws / "derived").mkdir(exist_ok=True)
        (ws / "derived" / "aggregate.json").write_text(
            json.dumps(derived), encoding="utf-8")
    return ws


def _ok_result(spec, *, ok=True):
    return LX.LiveSessionResult(
        session_id=spec.session_id, task_id=spec.task_id, phase=spec.phase,
        ok=ok, rc=0, timed_out=False, elapsed_s=0.1, stdout_path="",
        stderr_path="", transcript="", watchdog={}, proxy_stats={},
        cleanup={"container_down": True, "proxy_stopped": True, "container_absent_after": True}, error="")


def _wire(monkeypatch, session_fn, verifier_fn=None):
    calls = {"sessions": [], "verifiers": []}

    def fake_live_session(spec):
        calls["sessions"].append(spec)
        return session_fn(spec, calls) or _ok_result(spec)

    monkeypatch.setattr(LS, "run_live_session", fake_live_session)

    def default_verify(**kw):
        return {"accepted": True, "verdict": "success", "checks": [],
                "rc": 0}

    def run_verify(**kw):
        calls["verifiers"].append(kw)
        return (verifier_fn or default_verify)(**kw)

    monkeypatch.setattr(LS, "run_verifier_container", run_verify)
    monkeypatch.setattr(
        LS.LiveProductionService, "_kb_lookup",
        lambda self, tid, task, *, query, phase: {
            "query": query, "phase": phase, "status": {}, "hits": [],
            "log": ""})
    monkeypatch.setattr(
        LS.LiveProductionService, "_stage_kb_assets",
        lambda self, tid, hits, d: [])
    monkeypatch.setattr(
        LS.LiveProductionService, "notify_result",
        lambda self, tid: {"sent": False})
    return calls


def _service(cfg, contract=CONTRACT):
    return LS.LiveProductionService(
        cfg, contract=dict(contract), owner="prod-c2-test",
        evidence_root=Path(cfg.root) / "evidence")


def test_c_format_validation_precedes_publish_live(tmp_path, monkeypatch):
    """#1 格式校验与汇总在发布前执行；格式不过即使验收器 accepted 也不得 accepted。"""
    cfg = _cfg(tmp_path, max_repair_rounds=1, max_sessions=3)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "格式不过不得 accepted")
    _prefreeze(store, tid)
    calls = _wire(
        monkeypatch,
        lambda spec, c: _write_solve_ws(spec.workspace, valid=False) and
        _ok_result(spec))
    out = _service(cfg).run(tid)
    assert calls["verifiers"] == []  # 宿主格式校验先于验收器
    assert out["status"] != "accepted"
    assert store.get_task(tid)["result_status"] != "success"
    doc = store.read_result(tid)
    assert doc["status"] in ("not_accepted", "resource_exhausted")
    assert "result_summary.answer" in json.dumps(doc, ensure_ascii=False)
    assert len([s for s in calls["sessions"]
                if s.phase.startswith("solve")]) == 2
    assert len(calls["verifiers"]) == 0


def test_c_instrument_stop_and_legacy_stop_live(tmp_path, monkeypatch):
    """#2 instrument 停（零新会话/不耗轮/可读）+ 旧版在途不写 result、revision 续跑。"""
    cfg = _cfg(tmp_path, max_repair_rounds=2, max_sessions=4)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "仪器缺陷停")
    _prefreeze(store, tid)
    calls = _wire(
        monkeypatch,
        lambda spec, c: _write_solve_ws(spec.workspace) and _ok_result(spec),
        lambda **kw: {
            "accepted": False, "verdict": "fail", "rc": 0,
            "checks": [{"id": "C1", "ok": False, "category": "format",
                        "field": "analysis/undeclared_key",
                        "public_message": "bad"}]})
    out = _service(cfg).run(tid)
    assert out["status"] == "blocked"
    assert out["code"] == "INSTRUMENT_DEFECT"
    assert len([s for s in calls["sessions"]
                if s.phase.startswith("solve")]) == 1
    st = json.loads(store.task_path(
        tid, "state", "live_service_state.json").read_text(encoding="utf-8"))
    assert int(st.get("repairs_used", 0)) == 0
    doc = store.read_result(tid)
    assert doc["status"] == "blocked"
    assert doc["error_code"] == "INSTRUMENT_DEFECT"
    assert "format_field_not_declared" in doc["detail"] or \
        "undeclared" in doc["detail"]
    assert store.get_task(tid)["result_status"] != "success"

    # ---- 旧版在途任务（契约无 delivery_format_version）：只停，不重批 ----
    cfg2 = _cfg(tmp_path / "legacy", max_repair_rounds=1, max_sessions=4)
    store2 = TaskStore(cfg2.root)
    old_contract = {k: v for k, v in CONTRACT.items()
                    if k != "delivery_format_version"}
    tid2 = _new_task(store2, cfg2, "旧版在途", contract=old_contract)
    store2.task_path(tid2, "state", "contract.json").write_text(
        json.dumps(old_contract, ensure_ascii=False), encoding="utf-8")
    _prefreeze(store2, tid2)
    calls2 = _wire(monkeypatch, lambda spec, c: _ok_result(spec))
    old_decision = get_decision(store2, tid2)
    svc_old = _service(cfg2, old_contract)
    svc_old._load_state(tid2)
    out2 = svc_old.run(tid2)
    assert out2["status"] == "blocked"
    assert out2["code"] == "LEGACY_DELIVERY_FORMAT_BLOCKED"
    assert out2["action"] == "cli run"
    assert "重新 cli run 提交" in out2["detail"]
    assert out2["result_written"] is False
    assert store2.read_result(tid2) is None
    assert store2.get_task(tid2)["state"] == "blocked"
    assert any(e["kind"] == "blocked_for_reapproval"
               for e in store2.events(tid2))
    assert calls2["sessions"] == []
    # 旧格式任务不再走 cli revision 重批；无 result 的 blocked 任务不可重开
    with pytest.raises(ProductError) as ei:
        LS.open_task_revision(
            cfg2, tid2, evidence_root=Path(cfg2.root) / "evidence",
            reason="legacy-not-allowed")
    assert ei.value.code in ("RESULT_MISSING", "BAD_STATE")
    assert store2.read_result(tid2) is None
    assert get_decision(store2, tid2) == old_decision
    assert store2.task_path(tid2, "state", "l3_frozen").is_dir()


def test_c_solver_inputs_exclude_metrics_and_hidden_live(tmp_path, monkeypatch):
    """#3 求解者输入（含 PREVIOUS_FEEDBACK/selfcheck/kb）无 metrics/隐藏值；反馈脱敏。"""
    cfg = _cfg(tmp_path, max_repair_rounds=1, max_sessions=3)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "输入隔离")
    hidden = {"hidden_initial_state": {"state": {
                  "secret": "HIDDEN_STATE_SENTINEL_XYZ"}},
              "hidden_case": {"case_id": "hid_secret"},
              "host_run_protocol": {"command": "true"},
              "metrics_sentinel": "METRICS_SENTINEL_ABC"}
    _prefreeze(store, tid, hidden=hidden)
    verify_n = {"n": 0}

    def sess(spec, c):
        _write_solve_ws(spec.workspace)
        return _ok_result(spec)

    def verify(**kw):
        verify_n["n"] += 1
        if verify_n["n"] == 1:
            return {"accepted": False, "verdict": "fail", "rc": 0,
                    "checks": [{"id": "C_obs", "ok": False,
                                "category": "observation",
                                "public_message":
                                    "fail HIDDEN_STATE_SENTINEL_XYZ "
                                    "/host_run/hidden_state.json"}],
                    "public_feedback": ["leak HIDDEN_STATE_SENTINEL_XYZ"],
                    "metrics": {"secret": "METRICS_SENTINEL_ABC"}}
        return {"accepted": True, "verdict": "success", "checks": [], "rc": 0,
                "metrics": {"secret": "METRICS_SENTINEL_ABC"}}

    calls = _wire(monkeypatch, sess, verify)

    def stage_kb(self, tid_, hits, stage_dir):
        d = Path(stage_dir) / "kb_assets" / "kb1"
        d.mkdir(parents=True, exist_ok=True)
        (d / "note.md").write_text("KB_SAFE_CONTENT", encoding="utf-8")
        return [{"source": "public", "item_id": "kb1",
                 "source_id": "public:kb1", "title": "kb",
                 "version": "v1", "files": ["note.md"], "entry": "note.md",
                 "destination": "kb_assets/kb1"}]

    monkeypatch.setattr(LS.LiveProductionService, "_stage_kb_assets", stage_kb)
    out = _service(cfg).run(tid)
    assert out["status"] == "accepted", out
    solves = [s for s in calls["sessions"] if s.phase.startswith("solve")]
    assert len(solves) == 2
    for spec in solves:
        blob = json.dumps({k: v for k, v in spec.input_files.items()},
                          ensure_ascii=False) + spec.prompt
        for bad in ("HIDDEN_STATE_SENTINEL_XYZ", "METRICS_SENTINEL_ABC",
                    "/host_run", "hid_secret"):
            assert bad not in blob, (spec.phase, bad)
        assert "selfcheck.py" in spec.input_files
        assert DF.RESULT_SUMMARY_SCHEMA_V2 in spec.input_files["selfcheck.py"]
        assert spec.input_files["kb_assets/kb1/note.md"] == "KB_SAFE_CONTENT"
    prev = solves[1].input_files.get("PREVIOUS_FEEDBACK.md", "")
    assert prev and "C_obs" in prev and "[hidden]" in prev
    assert "METRICS_SENTINEL_ABC" not in prev
    assert "metrics" not in json.dumps(spec.input_files).lower()
    assert "metrics" not in solves[1].prompt.lower()


class _FakeProc:
    def __init__(self, rc, out):
        self.returncode, self.stdout, self.stderr = rc, out, ""


def test_c_hidden_aggregate_verifier_only_and_next_copy_clean(
        tmp_path, monkeypatch):
    """#3 aggregate 含隐藏回合只挂给验收器，不进求解工作区/下一轮复制。"""
    cfg = _cfg(tmp_path, max_repair_rounds=1, max_sessions=3)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "隐藏汇总隔离")
    hidden = {
        "hidden_initial_state": {"state": {
            "secret": "HIDDEN_STATE_SENTINEL_XYZ"}},
        "hidden_case": {"case_id": "hid_secret",
                        "run_dir_rel": "runs/<hidden_case.case_id>"},
        "host_run_protocol": {
            "command": "python /workspace/t.py --state "
                       "/host_run/hidden_state.json --case "
                       "<hidden_case.case_id>",
            "expected_hidden_run_dir_rel": "runs/<hidden_case.case_id>"}}
    _prefreeze(store, tid, hidden=hidden)

    def sess(spec, c):
        _write_solve_ws(spec.workspace)
        return _ok_result(spec)

    calls = _wire(monkeypatch, sess)
    monkeypatch.setattr(LS, "run_verifier_container", LX.run_verifier_container)
    captured = {"agg": [], "verify_calls": 0, "ws_ro": []}

    import subprocess as _sp
    real_run = _sp.run

    def fake_run(argv, **kw):
        if not argv or argv[0] != "docker":
            return real_run(argv, **kw)
        s = " ".join(argv)
        if "--entrypoint" in argv and "/bin/sh" in argv:
            vol = next(argv[i + 1] for i, a in enumerate(argv)
                       if a == "--volume" and argv[i + 1].endswith(
                           ":/workspace:rw"))
            ws_host = Path(vol.split(":")[0])
            out = ws_host / "runs" / "hid_secret"
            (out / "records").mkdir(parents=True, exist_ok=True)
            rec = {"episode_id": "h1",
                   "condition": {"mass_level": "light"},
                   "outcome": "success", "measurements": [],
                   "media": [], "sampled_at": "2026-12-23T00:00:00Z"}
            (out / "records" / "episodes.jsonl").write_text(
                json.dumps(rec) + "\n", encoding="utf-8")
            return _FakeProc(0, "host ok\n")
        assert ":/derived/aggregate.json:ro" in s
        captured["verify_calls"] += 1
        for i, a in enumerate(argv):
            if a == "--volume" and argv[i + 1].endswith(
                    ":/derived/aggregate.json:ro"):
                p = Path(argv[i + 1].split(":")[0])
                captured["agg"].append(json.loads(p.read_text(encoding="utf-8")))
            if a == "--volume" and argv[i + 1].endswith(":/workspace:ro"):
                captured["ws_ro"].append(Path(argv[i + 1].split(":")[0]))
        if captured["verify_calls"] == 1:
            return _FakeProc(0, json.dumps({
                "accepted": False, "verdict": "fail", "checks": [{
                    "id": "C_obs", "ok": False, "category": "observation",
                    "public_message": "retry"}]}) + "\n")
        return _FakeProc(0, json.dumps({
            "accepted": True, "verdict": "success", "checks": []}) + "\n")

    monkeypatch.setattr(LX.subprocess, "run", fake_run)
    out = _service(cfg).run(tid)
    assert out["status"] == "accepted", out
    assert captured["verify_calls"] == 2
    for agg in captured["agg"]:
        assert agg["roles"]["hidden"] == 1
        hid = [e for e in agg["episodes"] if e.get("role") == "hidden"]
        assert hid and hid[0]["episode_id"] == "h1"
    solves = [s for s in calls["sessions"] if s.phase.startswith("solve")]
    assert len(solves) == 2
    for spec in solves:
        ws = Path(spec.workspace)
        assert not (ws / "derived").exists()
        assert "HIDDEN_STATE_SENTINEL_XYZ" not in json.dumps(
            spec.input_files, ensure_ascii=False)
    for ws_ro in captured["ws_ro"]:
        assert not (ws_ro / "derived" / "aggregate.json").exists()
        if (ws_ro / "records").exists():
            assert "h1" not in (ws_ro / "records" /
                                "episodes.jsonl").read_text(encoding="utf-8")


def test_c_derived_rebuilt_no_session_no_repair_live(tmp_path, monkeypatch):
    """#4 派生件被改坏 → 宿主重建供验收器，不开会话、不耗修复轮。"""
    cfg = _cfg(tmp_path, max_repair_rounds=2, max_sessions=3)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "派生件重建")
    _prefreeze(store, tid)
    seen = []

    def sess(spec, c):
        _write_solve_ws(spec.workspace,
                        derived={"schema": "corrupted", "n": 999})
        return _ok_result(spec)

    def verify(**kw):
        seen.append(kw)
        assert kw.get("aggregate_rebuilt") is True
        agg = kw.get("aggregate_doc") or {}
        assert agg.get("schema") == DF.AGGREGATE_SCHEMA
        assert agg.get("roles", {}).get("main") == 1
        return {"accepted": True, "verdict": "success", "checks": [], "rc": 0}

    calls = _wire(monkeypatch, sess, verify)
    out = _service(cfg).run(tid)
    assert out["status"] == "accepted", out
    assert len([s for s in calls["sessions"]
                if s.phase.startswith("solve")]) == 1
    assert len(seen) == 1
    st = json.loads(store.task_path(
        tid, "state", "live_service_state.json").read_text(encoding="utf-8"))
    assert int(st.get("repairs_used", 0)) == 0
    assert any(e["kind"] == "derived_aggregate_rebuilt"
               for e in store.events(tid))
    assert store.get_task(tid)["result_status"] == "success"
    # 宿主重建只作用于验收器副本，不改写求解者工作区
    ws = Path(calls["sessions"][-1].workspace)
    assert json.loads((ws / "derived" / "aggregate.json").read_text(
        encoding="utf-8"))["schema"] == "corrupted"


def test_c_hidden_protocol_rejects_duplicate_and_expected_dir(tmp_path,
                                                             monkeypatch):
    def mk(cases_map, proto):
        vd = tmp_path / "verifier"
        vd.mkdir(exist_ok=True)
        (vd / "verify.py").write_text("print('{}')\n", encoding="utf-8")
        hidden = {"hidden_initial_state": {"cases": cases_map},
                  "hidden_case": {"case_id": "h_a"},
                  "host_run_protocol": proto}
        (vd / "hidden_inputs.json").write_text(
            json.dumps(hidden), encoding="utf-8")
        ws = tmp_path / "ws"
        ws.mkdir(exist_ok=True)
        return vd, ws

    cases = {"h_a": {"case_id": "h_a"}, "h_b": {"case_id": "h_b"}}
    vd, ws = mk(cases, {"command": "true",
                        "runs": [{"case_id": "h_a", "run_dir_rel": "r/a"},
                                 {"case_id": "h_a", "run_dir_rel": "r/b"}]})
    calls = []
    monkeypatch.setattr(LX.subprocess, "run",
                        lambda argv, **kw: (calls.append(argv),
                                            _FakeProc(0, "ok\n"))[1])
    rep = LX.run_verifier_container(
        verifier_dir=vd, workspace_dir=ws, image="synthetic:1")
    assert rep["accepted"] is False
    assert rep["verifier_error"] == "host_run_duplicate_case"
    assert calls == []
    vd2, ws2 = mk(cases, {
        "runs": [{"case_id": "h_a", "run_dir_rel": "r/same"},
                 {"case_id": "h_b", "run_dir_rel": "r/same"}],
        "command": "true"})
    (vd2 / "hidden_inputs.json").write_text(json.dumps({
        "hidden_initial_state": {"cases": cases},
        "hidden_case": {"case_id": "h_a"},
        "host_run_protocol": {
            "command": "true", "expected_hidden_run_dir_rel": "r/same",
            "runs": [{"case_id": "h_a"}, {"case_id": "h_b"}]}}),
        encoding="utf-8")
    calls2 = []

    def fake2(argv, **kw):
        calls2.append(argv)
        if "--entrypoint" in argv and "/bin/sh" in argv:
            vol = next(argv[i + 1] for i, a in enumerate(argv)
                       if a == "--volume" and argv[i + 1].endswith(
                           ":/workspace:rw"))
            out = Path(vol.split(":")[0]) / "r" / "same"
            out.mkdir(parents=True, exist_ok=True)
            return _FakeProc(0, "ok\n")
        return _FakeProc(0, '{"accepted": true, "checks": []}\n')

    monkeypatch.setattr(LX.subprocess, "run", fake2)
    rep2 = LX.run_verifier_container(
        verifier_dir=vd2, workspace_dir=ws2, image="synthetic:1")
    assert rep2["accepted"] is False
    assert rep2["verifier_error"] == "host_run_expected_dir_duplicate"
    assert len(calls2) == 1  # 拒绝后不运行 verify


def test_c_classify_verifier_checks_undeclared_format_is_instrument():
    body = {"public_contract": {
        "episode_plan": PLAN,
        "extra_fields": [{"path": "episodes.measurements[].torque",
                          "type": "number", "unit": "N*m", "required": True,
                          "example": 0.1, "formula": "tau=r x F"}]}}
    checks = [
        {"id": "declared_ok", "ok": False, "category": "format",
         "field": "episodes.measurements[].distance_m"},
        {"id": "extra_ok", "ok": False, "category": "format",
         "field": "episodes.measurements[].torque"},
        {"id": "undeclared", "ok": False, "category": "format",
         "field": "analysis/consistency_checks.json:relative_error"},
        {"id": "no_cat", "ok": False},
        {"id": "format_no_field", "ok": False, "category": "format"},
        {"id": "obs", "ok": False, "category": "observation"},
        {"id": "target", "ok": False, "category": "target"}]
    cls = DH.classify_verifier_checks(checks, body)
    by = {c["check_id"]: c for c in cls}
    assert by["declared_ok"]["class"] == "format"
    assert by["extra_ok"]["class"] == "format"
    assert by["undeclared"]["class"] == "instrument"
    assert by["undeclared"]["reason"] == "format_field_not_declared"
    assert by["no_cat"]["class"] == "instrument"
    assert by["format_no_field"]["class"] == "instrument"
    assert by["obs"]["class"] == "observation"
    assert by["target"]["class"] == "target"


def test_c_freeze_interface_selfcheck_blocks_format_undeclared_only(
        tmp_path, monkeypatch):
    """#9 冻结接口样例只拦标为 format 的未声明字段；标 target 拦不住（如实）。"""
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "冻结接口样例")
    svc = _service(cfg)
    dout = tmp_path / "design_out"
    for name in ("controls/positive", "controls/fake_success",
                 "controls/boundary_error"):
        (dout / name).mkdir(parents=True)
    (dout / "verify.py").write_text("print('{}')\n", encoding="utf-8")
    plan_obj = {
        "schema": "simpraxis.product.l3_acceptance_design.v1",
        "task_id": tid, "summary": "s",
        "public_contract": {"requirements": ["r"], "solver_outputs": {},
                            "episode_plan": PLAN},
        "criteria": [{"id": "c1", "requirement": "r", "observable": "o",
                      "unit": "u", "source": "user_requirement",
                      "boundary": "b", "method": "m"}],
        "hidden_inputs": {"hidden_initial_state": {"state": {"x": 1}}},
        "verifier_entry": "verify.py"}
    (dout / "acceptance_design.json").write_text(
        json.dumps(plan_obj), encoding="utf-8")
    (dout / "controls" / "controls.json").write_text(json.dumps([
        {"kind": "positive", "workspace": "controls/positive",
         "expected_accepted": True},
        {"kind": "fake_success", "workspace": "controls/fake_success",
         "expected_accepted": False},
        {"kind": "boundary_error", "workspace": "controls/boundary_error",
         "expected_accepted": False}]), encoding="utf-8")
    plan, _ = svc._design_schema_checks(tid, dout)

    def verify(**kw):
        name = Path(kw["workspace_dir"]).name
        if name == "host_interface_sample":
            return {"accepted": False, "verdict": "fail", "rc": 0,
                    "checks": [{
                        "id": "C_field", "ok": False,
                        "category": "format",
                        "field": "result_summary.undeclared_field",
                        "public_message": "undeclared field"}]}
        ok = name == "positive"
        return {"accepted": ok, "verdict": "success" if ok else "fail",
                "checks": [], "rc": 0}

    monkeypatch.setattr(LS, "run_verifier_container", verify)
    fr = svc._freeze_design(tid, {}, dout, plan)
    assert fr["controls_passed"] is False
    ic = fr["interface_check"]
    assert ic["passed"] is False
    assert any(x.get("reason") == "format_field_not_declared"
               or x.get("class") == "instrument" for x in ic["issues"])
    # 标 target 的未声明/缺字段失败不会被 interface sample 当作 format 拦下
    def verify_target(**kw):
        name = Path(kw["workspace_dir"]).name
        if name == "host_interface_sample":
            return {"accepted": False, "verdict": "fail", "rc": 0,
                    "checks": [{"id": "C_t", "ok": False,
                                "category": "target",
                                "public_message": "target miss"}]}
        ok = name == "positive"
        return {"accepted": ok, "verdict": "success" if ok else "fail",
                "checks": [], "rc": 0}

    monkeypatch.setattr(LS, "run_verifier_container", verify_target)
    dout2 = tmp_path / "design_out2"
    import shutil
    shutil.copytree(dout, dout2)
    plan2, _ = svc._design_schema_checks(tid, dout2)
    fr2 = svc._freeze_design(tid, {}, dout2, plan2)
    assert fr2["interface_check"]["passed"] is True
    assert fr2["controls_passed"] is True


def test_c_gate1_stale_card_digest_reconcile_and_same_digest_resume(
        tmp_path, monkeypatch):
    """已存 Gate1 卡摘要≠本次绑定摘要：旧 approve 回调不得批准新契约；
    0 批准 0 会话、不静默重发；同摘要重启续办仍通过。"""
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "旧卡摘要不符", approve=False)
    ev = tmp_path / "ev"
    ev.mkdir(parents=True, exist_ok=True)
    cstore = CallbackStore(tmp_path / "cb.sqlite")

    class GW:
        def __init__(self):
            self.cards = []

        def send_product_card(self, card, *, card_key, card_kind, task_id,
                              card_version, expires_at_ms, expected=None,
                              **kw):
            msg = "om-" + str(len(self.cards))
            cstore.register_card(
                card_key=card_key, card_kind=card_kind, task_id=task_id,
                card_version=card_version,
                recipient=cfg.human_approver_id, sent_at_ms=1,
                expires_at_ms=expires_at_ms,
                expected=dict(expected or {}), card=card, message_id=msg,
                open_chat_id="oc", schema_name="2.0")
            self.cards.append({"card_key": card_key, "message_id": msg,
                               "expected": dict(expected or {})})
            return {"message_id": msg, "chat_id": "oc", "schema": "2.0"}

    gw = GW()
    monkeypatch.setattr(LC, "open_card_channel", lambda d: (gw, cstore))
    r1 = LC.send_gate1_and_wait(
        cfg=cfg, store=store, task_id=tid,
        checklist=list(CONTRACT["checklist"]), contract=CONTRACT,
        evidence_dir=ev, timeout_s=0)
    assert r1["status"] == "waiting_gate1_callback"
    d1 = gw.cards[0]["expected"]["bound_digest"]
    # 真人点旧卡批准（其回调绑定 d1）
    hit = cstore.handle_callback(
        {"product": PRODUCT_MARKER, "card_kind": "gate1", "task_id": tid,
         "card_version": 1, "action": "approve",
         "callback_id": "old-click-1", "bound_digest": d1,
         "expires_at_ms": 10**15},
        "", cfg.human_approver_id, gw.cards[0]["message_id"], "oc",
        expected_operator=cfg.human_approver_id, now_ms=2000)
    assert hit["ok"] and not hit.get("duplicate")
    # 契约/绑定改变（新 checklist => 新 bound_digest）
    c2 = {**CONTRACT, "checklist": ["目标可测", "新增约束"]}
    sessions = []

    def fake_session(spec):
        sessions.append(spec)
        return _ok_result(spec)

    monkeypatch.setattr(LS, "run_live_session", fake_session)
    svc = LS.LiveProductionService(
        cfg, contract=c2, owner="prod-gate1-test", evidence_root=ev)
    out = svc.run(tid)
    assert sessions == [], (out, sessions)  # 0 次会话（不进入设计/求解）
    assert get_decision(store, tid) is None, out  # 0 次批准/决定
    assert out["status"] == "gate1_effect_reconcile_required", out
    g = out.get("gate1") or out
    assert g.get("reason") == "card_bound_digest_mismatch"
    assert g["card_bound_digest"] == d1
    assert g["bound_digest"] != d1
    assert "待对账" in g.get("detail", "")
    assert store.get_task(tid)["state"] == "awaiting_authorization"
    assert len(gw.cards) == 1      # 不静默重发新卡

    # 同摘要重启续办：新任务发卡、记录批准回调、再次调用仍通过
    tid2 = _new_task(store, cfg, "同摘要续办", approve=False)
    r2 = LC.send_gate1_and_wait(
        cfg=cfg, store=store, task_id=tid2,
        checklist=list(CONTRACT["checklist"]), contract=CONTRACT,
        evidence_dir=ev, timeout_s=0)
    assert r2["status"] == "waiting_gate1_callback"
    card2 = gw.cards[-1]
    d2 = card2["expected"]["bound_digest"]
    hit2 = cstore.handle_callback(
        {"product": PRODUCT_MARKER, "card_kind": "gate1", "task_id": tid2,
         "card_version": 1, "action": "approve",
         "callback_id": "click-ok-2", "bound_digest": d2,
         "expires_at_ms": 10**15},
        "", cfg.human_approver_id, card2["message_id"], "oc",
        expected_operator=cfg.human_approver_id, now_ms=3000)
    assert hit2["ok"]
    r3 = LC.send_gate1_and_wait(
        cfg=cfg, store=store, task_id=tid2,
        checklist=list(CONTRACT["checklist"]), contract=CONTRACT,
        evidence_dir=ev, timeout_s=0)
    assert r3["status"] == "gate1_approved", r3
    assert store.get_task(tid2)["state"] == "queued"
    dec = get_decision(store, tid2)
    assert dec and dec["decision"] == "approve" and dec["bound_digest"] == d2
    assert len([c for c in gw.cards if c["message_id"] == card2["message_id"]]) == 1


# ---------------------- 接口样例判据：expected_missing_custom_outputs ----------------------
def _iface_dout(base: Path, extra_fields: list[dict]):
    dout = base / "design_out"
    for name in ("controls/positive", "controls/fake_success",
                 "controls/boundary_error"):
        (dout / name).mkdir(parents=True, exist_ok=True)
    (dout / "verify.py").write_text("print('{}')\n", encoding="utf-8")
    plan_obj = {
        "schema": "simpraxis.product.l3_acceptance_design.v1",
        "task_id": "pt-c2-interface", "summary": "s",
        "public_contract": {
            "requirements": ["r"],
            "solver_outputs": {"cli": {"entry_rel": "tool/run.py"}},
            "episode_plan": PLAN,
            "extra_fields": extra_fields,
        },
        "criteria": [{"id": "c1", "requirement": "r", "observable": "o",
                      "unit": "u", "source": "user_requirement",
                      "boundary": "b", "method": "m"}],
        "hidden_inputs": {"hidden_initial_state": {"state": {"x": 1}}},
        "verifier_entry": "verify.py",
        "controls_manifest": "controls/controls.json",
    }
    (dout / "acceptance_design.json").write_text(
        json.dumps(plan_obj), encoding="utf-8")
    (dout / "controls" / "controls.json").write_text(json.dumps([
        {"kind": "positive", "workspace": "controls/positive",
         "expected_accepted": True},
        {"kind": "fake_success", "workspace": "controls/fake_success",
         "expected_accepted": False},
        {"kind": "boundary_error", "workspace": "controls/boundary_error",
         "expected_accepted": False}]), encoding="utf-8")
    return dout


def _iface_verifier(sample_checks, *, verifier_error=None, raise_exc=None):
    def verify(**kw):
        name = Path(kw["workspace_dir"]).name
        if name == "host_interface_sample":
            if raise_exc is not None:
                raise raise_exc
            rep = {"accepted": False, "verdict": "fail", "rc": 0,
                   "checks": list(sample_checks)}
            if verifier_error is not None:
                rep["verifier_error"] = verifier_error
            return rep
        ok = name == "positive"
        return {"accepted": ok, "verdict": "success" if ok else "fail",
                "checks": [], "rc": 0}
    return verify


IFACE_EXTRA = [
    {"path": "sim_meta.case_id", "type": "string", "unit": None,
     "required": True, "example": "public"},
    {"path": "sim_meta.world_rel", "type": "string", "unit": None,
     "required": True, "example": "world.sdf"},
    {"path": "episodes.measurements[].torque", "type": "number",
     "unit": "N*m", "required": True, "example": 0.1},
]


def test_interface_sample_expected_missing_custom_outputs_not_freeze_failure(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "接口样例 custom 字段")
    svc = _service(cfg)
    dout = _iface_dout(tmp_path, IFACE_EXTRA)
    plan, _ = svc._design_schema_checks(tid, dout)
    # 字段分类：基础/measurement 必须 ok；非 measurement extra_fields 允许 expected_missing
    must = DH.sample_format_must_ok_fields(plan["public_contract"])
    assert "result_summary.answer" in must
    assert "episodes.measurements[].distance_m" in must
    assert "episodes.measurements[].torque" in must
    assert "sim_meta.case_id" not in must
    monkeypatch.setattr(LS, "run_verifier_container", _iface_verifier([
        {"id": "F_sim", "ok": False, "category": "format",
         "field": "sim_meta.case_id", "public_message": "custom output missing"},
        {"id": "F_world", "ok": False, "category": "format",
         "field": "sim_meta.world_rel", "public_message": "missing"},
        {"id": "O_custom", "ok": False, "category": "observation",
         "field": "sim_meta.case_id", "public_message": "obs missing"},
    ]))
    fr = svc._freeze_design(tid, {}, dout, plan)
    assert fr["controls_passed"] is True, fr["interface_check"]
    ic = fr["interface_check"]
    assert ic["passed"] is True and ic["issues"] == []
    exp = ic["expected_missing_custom_outputs"]
    assert {e["check_id"] for e in exp} == {"F_sim", "F_world"}
    assert all(set(e) == {"check_id", "field"} for e in exp)
    assert fr["expected_missing_custom_outputs"] == exp
    # 进 freeze 与独立 interface_check 证据文件
    fz = json.loads((store.task_path(tid, "state", "l3_frozen/freeze.json")
                     .read_text(encoding="utf-8")))
    assert fz["expected_missing_custom_outputs"] == exp
    assert fz["interface_check"]["expected_missing_custom_outputs"] == exp
    icf = json.loads((store.task_path(tid, "state",
                                      "l3_frozen/interface_check.json")
                      .read_text(encoding="utf-8")))
    assert icf["passed"] is True and icf["expected_missing_custom_outputs"] == exp


@pytest.mark.parametrize("bad_checks,reason", [
    ([{"id": "F_base", "ok": False, "category": "format",
       "field": "result_summary.answer"}], "basic_format"),
    ([{"id": "F_meas", "ok": False, "category": "format",
       "field": "episodes.measurements[].torque"}], "measurement_extra"),
    ([{"id": "F_undeclared", "ok": False, "category": "format",
       "field": "result_summary.undeclared_field"}], "undeclared"),
    ([{"id": "F_no_cat", "ok": False, "field": "sim_meta.case_id"}], "no_cat"),
    ([{"id": "F_no_field", "ok": False, "category": "format"}], "no_field"),
])
def test_interface_sample_rejects_invalid_checks(tmp_path, monkeypatch,
                                                 bad_checks, reason):
    cfg = _cfg(tmp_path / reason)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "接口样例负控 " + reason)
    svc = _service(cfg)
    dout = _iface_dout(tmp_path / reason, IFACE_EXTRA)
    plan, _ = svc._design_schema_checks(tid, dout)
    monkeypatch.setattr(LS, "run_verifier_container",
                        _iface_verifier(bad_checks))
    fr = svc._freeze_design(tid, {}, dout, plan)
    assert fr["controls_passed"] is False, (reason, fr["interface_check"])
    assert fr["interface_check"]["passed"] is False
    assert fr["interface_check"]["issues"]


@pytest.mark.parametrize("mode", ["verifier_error", "crash"])
def test_interface_sample_rejects_verifier_error_or_crash(tmp_path,
                                                          monkeypatch, mode):
    cfg = _cfg(tmp_path / mode)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "接口样例崩溃 " + mode)
    svc = _service(cfg)
    dout = _iface_dout(tmp_path / mode, IFACE_EXTRA)
    plan, _ = svc._design_schema_checks(tid, dout)
    if mode == "verifier_error":
        fn = _iface_verifier([], verifier_error="verifier_output_invalid_json")
    else:
        fn = _iface_verifier([], raise_exc=RuntimeError("verify crashed"))
    monkeypatch.setattr(LS, "run_verifier_container", fn)
    fr = svc._freeze_design(tid, {}, dout, plan)
    assert fr["controls_passed"] is False
    assert fr["interface_check"]["passed"] is False
    assert fr["interface_check"]["verifier_error"]


def test_interface_sample_observation_target_fail_still_passes(tmp_path,
                                                               monkeypatch):
    cfg = _cfg(tmp_path / "obs")
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "接口样例 observation/target")
    svc = _service(cfg)
    dout = _iface_dout(tmp_path / "obs", IFACE_EXTRA)
    plan, _ = svc._design_schema_checks(tid, dout)
    monkeypatch.setattr(LS, "run_verifier_container", _iface_verifier([
        {"id": "O_missing", "ok": False, "category": "observation",
         "field": "sim_meta.case_id", "public_message": "missing custom"},
        {"id": "T_missing", "ok": False, "category": "target",
         "public_message": "target unmet on sample"},
    ]))
    fr = svc._freeze_design(tid, {}, dout, plan)
    assert fr["controls_passed"] is True
    assert fr["interface_check"]["passed"] is True
    assert fr["interface_check"]["issues"] == []
    assert fr["interface_check"]["expected_missing_custom_outputs"] == []


def test_design_prompt_interface_sample_contract_explained():
    p = LS.DESIGN_PROMPT
    for needle in (
            "接口样例说明", "只含基础格式表", "episode_plan",
            "episodes.measurements[]", "不包含 solver_outputs、runs、自定义 sim_meta",
            "不得崩溃/抛异常", "observation/target",
            "expected_missing_custom_outputs", "不作为冻结失败",
            "自定义 solver_outputs 路径若要做 format 校验，必须同时在其 extra_fields 中声明，否则按未声明字段计 instrument 失败",
            "未声明字段", "缺 category", "基础格式字段", "仍判设计接口失败"):
        assert needle in p, needle


def test_interface_sample_solver_outputs_only_field_requires_extra_fields_declaration(
        tmp_path, monkeypatch):
    # solver_outputs-only 且未列入 extra_fields 的 format field → instrument 拒绝
    cfg = _cfg(tmp_path / "undeclared")
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "solver_outputs 未声明")
    svc = _service(cfg)
    dout = _iface_dout(tmp_path / "undeclared", IFACE_EXTRA)
    plan, _ = svc._design_schema_checks(tid, dout)
    field = "solver_outputs.cli.entry_rel"
    assert field not in {f["path"] for f in IFACE_EXTRA}
    monkeypatch.setattr(LS, "run_verifier_container", _iface_verifier([
        {"id": "F_solver", "ok": False, "category": "format",
         "field": field, "public_message": "solver output missing"},
    ]))
    fr = svc._freeze_design(tid, {}, dout, plan)
    assert fr["controls_passed"] is False
    ic = fr["interface_check"]
    assert ic["passed"] is False
    assert any(x.get("class") == "instrument"
               and x.get("reason") == "format_field_not_declared"
               and x.get("field") == field for x in ic["issues"]), ic
    assert ic["expected_missing_custom_outputs"] == []
    # 同一路径列入 extra_fields 后 → expected_missing_custom_outputs，interface 通过
    cfg2 = _cfg(tmp_path / "declared")
    store2 = TaskStore(cfg2.root)
    tid2 = _new_task(store2, cfg2, "solver_outputs 已声明")
    svc2 = _service(cfg2)
    extra = IFACE_EXTRA + [{"path": field, "type": "string", "unit": None,
                            "required": True, "example": "tool/run.py"}]
    dout2 = _iface_dout(tmp_path / "declared", extra)
    plan2, _ = svc2._design_schema_checks(tid2, dout2)
    monkeypatch.setattr(LS, "run_verifier_container", _iface_verifier([
        {"id": "F_solver", "ok": False, "category": "format",
         "field": field, "public_message": "solver output missing"},
    ]))
    fr2 = svc2._freeze_design(tid2, {}, dout2, plan2)
    assert fr2["controls_passed"] is True, fr2["interface_check"]
    ic2 = fr2["interface_check"]
    assert ic2["passed"] is True and ic2["issues"] == []
    assert ic2["expected_missing_custom_outputs"] == [
        {"check_id": "F_solver", "field": field}]
