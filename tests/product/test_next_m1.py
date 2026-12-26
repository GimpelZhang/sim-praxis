"""Next-phase M1 回归：宿主复跑 HOME/log 归档、设计原地修、重判一次、P3 上限显示。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from orchestrator.product import contract_form as CF
from orchestrator.product import live_cards as LC
from orchestrator.product import live_service as LS
from orchestrator.product import live_session as LX
from orchestrator.product.errors import ProductError
from orchestrator.product.task_store import TaskStore
from tests.product import test_core_c_protocol as PC


# ---------------------------------------------------------------------------
# #1 宿主复跑：HOME 默认/清单优先 + 失败日志归档（非写死文件名，限量）
# ---------------------------------------------------------------------------
def _host_fixture(tmp_path, *, rc=1):
    vd = tmp_path / "verifier"
    vd.mkdir(parents=True)
    (vd / "verify.py").write_text("print('{}')\n", encoding="utf-8")
    hidden = {
        "hidden_case": {"case_id": "h1", "run_dir_rel": "runs/h1"},
        "hidden_initial_state": {"state": {"x": 1}},
        "host_run_protocol": {"command": "python run.py",
                              "expected_hidden_run_dir_rel": "runs/h1"}}
    (vd / "hidden_inputs.json").write_text(json.dumps(hidden),
                                           encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("x", encoding="utf-8")
    return vd, ws


def test_host_run_home_default_and_failure_log_archive(tmp_path, monkeypatch):
    vd, ws = _host_fixture(tmp_path)
    calls = []

    class R:
        def __init__(self, rc_, out="", err=""):
            self.returncode = rc_
            self.stdout = out
            self.stderr = err

    def fake_run(argv, **kw):
        calls.append(argv)
        assert "--entrypoint" in argv and "/bin/sh" in argv
        ws_host = None
        for i, a in enumerate(argv):
            if a == "--volume" and argv[i + 1].endswith(":/workspace:rw"):
                ws_host = Path(argv[i + 1].split(":")[0])
        assert ws_host is not None
        out = ws_host / "runs" / "h1"
        out.mkdir(parents=True, exist_ok=True)
        (out / "engine_server.log").write_text("engine crashed\n",
                                               encoding="utf-8")
        (out / "trace.log").write_text("other log\n", encoding="utf-8")
        return R(1, "stdout-text", "stderr-text")

    monkeypatch.setattr(LX.subprocess, "run", fake_run)
    hdir = tmp_path / "hidden_ev"
    rep = LX.run_verifier_container(
        verifier_dir=vd, workspace_dir=ws, image="fixture/image:1",
        host_run_evidence_dir=hdir)
    assert rep["accepted"] is False
    assert rep["verifier_error"] == "host_run_failed"
    h_argv = calls[0]
    assert "HOME=/tmp" in h_argv
    assert "HOME=/home/runner" not in h_argv
    logs = rep["host_run"]["logs"]
    names = {x["name"] for x in logs}
    assert {"engine_server.log", "trace.log", "host_run.stdout.txt",
            "host_run.stderr.txt"} <= names
    assert (hdir / "engine_server.log").read_text(encoding="utf-8") == \
        "engine crashed\n"
    assert (hdir / "host_run.stdout.txt").read_text(encoding="utf-8") == \
        "stdout-text"
    assert (hdir / "host_run.stderr.txt").read_text(encoding="utf-8") == \
        "stderr-text"
    # 非 gz_sim.log 名字的 *.log 也被归档
    assert any(x["name"] == "trace.log" for x in logs)

    # 平台清单显式设 HOME 时以清单为准（不再覆盖为 /tmp）
    prof = tmp_path / "pp.json"
    prof.write_text(json.dumps({
        "schema": "simpraxis.product.platform_profile.v1",
        "profile_id": "home-fix", "image": "fixture/image:1",
        "readonly_mounts": [], "writable_mounts": [],
        "symlink_mirrors": [], "env": {"HOME": "/home/runner"}}),
        encoding="utf-8")
    calls.clear()
    vd2, ws2 = _host_fixture(tmp_path / "b2")
    monkeypatch.setattr(
        LX.subprocess, "run",
        lambda argv, **kw: (calls.append(argv), R(2, "o", "e"))[1])
    rep2 = LX.run_verifier_container(
        verifier_dir=vd2, workspace_dir=ws2, image="fixture/image:1",
        platform_profile=str(prof))
    assert rep2["verifier_error"] == "host_run_failed"
    h_argv2 = calls[0]
    assert "HOME=/home/runner" in h_argv2
    assert "HOME=/tmp" not in h_argv2


def test_host_run_log_archive_size_limit(tmp_path):
    ws = tmp_path / "ws"
    (ws / "runs" / "h1").mkdir(parents=True)
    big = b"x" * (LX.HOST_RUN_LOG_ARCHIVE_MAX_BYTES + 12345)
    (ws / "runs" / "h1" / "huge.log").write_bytes(big)
    hdir = tmp_path / "ev"
    logs = LX._archive_host_run_logs(
        ws, "runs/h1", hdir, "h1", False, stdout="o", stderr="e")
    total = sum(x["archived_bytes"] for x in logs)
    assert total <= LX.HOST_RUN_LOG_ARCHIVE_MAX_BYTES
    huge = [x for x in logs if x["name"] == "huge.log"][0]
    assert huge["truncated"] is True
    assert huge["original_bytes"] == len(big)
    assert (hdir / "huge.log").stat().st_size == huge["archived_bytes"]


# ---------------------------------------------------------------------------
# #2 设计错误原地修（≤2 次；保留/复制原稿；反馈；计入会话/时间；耗尽即停）
# ---------------------------------------------------------------------------
def _write_valid_design_out(ws: Path, *, marker="v2"):
    d = ws / "design_out"
    for name in ("positive", "fake_success", "boundary_error"):
        (d / "controls" / name).mkdir(parents=True, exist_ok=True)
        (d / "controls" / name / "out.txt").write_text(name, encoding="utf-8")
    plan = {
        "schema": "simpraxis.product.l3_acceptance_design.v1",
        "task_id": "T1", "summary": "设计修复样",
        "public_contract": {
            "requirements": ["r1"],
            "solver_outputs": {"files": ["result_summary.json"]},
            "episode_plan": PC.PLAN},
        "criteria": [{"id": "c1", "requirement": "r1",
                      "observable": "o", "unit": "u",
                      "source": "user_requirement", "boundary": "b",
                      "method": "m"}],
        "hidden_inputs": {"secret_probe": "HIDDEN_X"},
        "verifier_entry": "verify.py"}
    (d / "acceptance_design.json").write_text(
        json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    (d / "verify.py").write_text("print('{}')\n", encoding="utf-8")
    controls = [
        {"kind": "positive", "workspace": "controls/positive",
         "expected_accepted": True},
        {"kind": "fake_success", "workspace": "controls/fake_success",
         "expected_accepted": False},
        {"kind": "boundary_error", "workspace": "controls/boundary_error",
         "expected_accepted": False}]
    (d / "controls" / "controls.json").write_text(
        json.dumps(controls), encoding="utf-8")
    (d / "marker.txt").write_text(marker, encoding="utf-8")


def _no_provisioning(monkeypatch):
    monkeypatch.setattr(LS.LiveProductionService, "_provisioning_preflight",
                        lambda self, *a, **k: {})


def _verifier_controls_ok(**kw):
    ws = Path(str(kw.get("workspace_dir")))
    ok = ws.name == "positive"
    return {"accepted": ok, "verdict": "success" if ok else "fail",
            "checks": []}


def test_design_error_in_place_repair_preserves_draft_and_counts_session(
        tmp_path, monkeypatch):
    _no_provisioning(monkeypatch)
    cfg = PC._cfg(tmp_path, max_repair_rounds=2, max_sessions=6)
    cfg.max_active_seconds = 23400
    store = TaskStore(cfg.root)
    tid = PC._new_task(store, cfg, "设计原地修通过")
    seen = []

    def sess(spec, calls):
        seen.append((spec.session_id, dict(spec.input_files),
                     (Path(spec.workspace) / "design_out")))
        if spec.phase == "design":
            d = Path(spec.workspace) / "design_out"
            if spec.session_id == "design-1":
                d.mkdir(parents=True, exist_ok=True)
                (d / "draft_marker.txt").write_text("original-draft")
                # 缺 acceptance_design.json → DESIGN_MISSING_PLAN
            else:
                assert (d / "draft_marker.txt").read_text() == "original-draft"
                _write_valid_design_out(Path(spec.workspace), marker="fixed")
            return PC._ok_result(spec)
        PC._write_solve_ws(Path(spec.workspace))
        return PC._ok_result(spec)

    def verifier(**kw):
        if kw.get("run_host_protocol") is False:
            return _verifier_controls_ok(**kw)
        return {"accepted": True, "verdict": "success", "checks": [],
                "metrics": {}}

    calls = PC._wire(monkeypatch, sess, verifier)
    out = PC._service(cfg).run(tid)
    assert out["status"] == "accepted", out
    design_sessions = [s for s in seen if s[0].startswith("design")]
    assert [s[0] for s in design_sessions] == ["design-1", "design-2"]
    # 第 2 次设计会话收到 PREVIOUS_FEEDBACK 且在原稿上改
    fb = design_sessions[1][1].get("PREVIOUS_FEEDBACK.md", "")
    assert "DESIGN_MISSING_PLAN" in fb
    assert "第 1 次提交未通过" in fb
    st = json.loads(store.task_path(
        tid, "state", "live_service_state.json").read_text(encoding="utf-8"))
    assert st["design_attempts"] == 2
    assert len(st["sessions"]) == 3  # design-1 + design-2 + solve-1
    assert st["active_seconds"] == pytest.approx(0.3, abs=0.01)
    assert (store.task_path(
        tid, "state",
        "design_attempts/attempt-1/design_out/draft_marker.txt").is_file())
    # solve 完成时写未改动产物清单（供 rejudge）
    assert store.task_path(
        tid, "evidence", "solve_1_workspace_manifest.json").is_file()


def test_design_controls_failure_feeds_check_text_then_fixes(
        tmp_path, monkeypatch):
    _no_provisioning(monkeypatch)
    cfg = PC._cfg(tmp_path, max_repair_rounds=2, max_sessions=6)
    store = TaskStore(cfg.root)
    tid = PC._new_task(store, cfg, "正控失败原地修")
    state = {"n": 0}
    feedbacks = []

    def sess(spec, calls):
        if spec.phase == "design":
            feedbacks.append(dict(spec.input_files))
            _write_valid_design_out(Path(spec.workspace),
                                    marker="v1" if spec.session_id ==
                                    "design-1" else "v2")
            return PC._ok_result(spec)
        PC._write_solve_ws(Path(spec.workspace))
        return PC._ok_result(spec)

    def verifier(**kw):
        if kw.get("run_host_protocol") is False:
            ws = Path(str(kw.get("workspace_dir")))
            if ws.name == "positive":
                state["n"] += 1
                if state["n"] == 1:
                    return {"accepted": False, "verdict": "fail",
                            "checks": [{"id": "C_POS", "ok": False,
                                        "public_message":
                                            "positive control failed XYZ"}],
                            "verifier_error": None}
            return _verifier_controls_ok(**kw)
        return {"accepted": True, "verdict": "success", "checks": []}

    PC._wire(monkeypatch, sess, verifier)
    out = PC._service(cfg).run(tid)
    assert out["status"] == "accepted", out
    assert len(feedbacks) == 2
    fb = feedbacks[1].get("PREVIOUS_FEEDBACK.md", "")
    assert "L3_CONTROL_FAILED" in fb
    assert "control:positive" in fb
    assert "positive control failed XYZ" in fb


def test_design_repair_exhausted_after_two_fixes_stops(tmp_path, monkeypatch):
    _no_provisioning(monkeypatch)
    cfg = PC._cfg(tmp_path, max_repair_rounds=2, max_sessions=6)
    store = TaskStore(cfg.root)
    tid = PC._new_task(store, cfg, "设计修复耗尽")
    design_sessions = []

    def sess(spec, calls):
        assert spec.phase == "design", "耗尽后不得进入 solve"
        design_sessions.append(spec.session_id)
        d = Path(spec.workspace) / "design_out"
        d.mkdir(parents=True, exist_ok=True)
        (d / "draft.txt").write_text(spec.session_id)
        return PC._ok_result(spec)

    PC._wire(monkeypatch, sess, None)
    out = PC._service(cfg).run(tid)
    assert out["status"] == "blocked"
    assert design_sessions == ["design-1", "design-2", "design-3"]
    doc = store.read_result(tid)
    assert doc["error_code"] == "DESIGN_INVALID"
    st = json.loads(store.task_path(
        tid, "state", "live_service_state.json").read_text(encoding="utf-8"))
    assert st["design_attempts"] == 3
    assert len(st["sessions"]) == 3
    assert st["sessions"][0]["phase"] == "design"


def test_gate1_card_lists_p3_session_and_time_caps(tmp_path):
    cfg = PC._cfg(tmp_path, max_repair_rounds=2, max_sessions=6)
    cfg.max_active_seconds = 23400
    store = TaskStore(cfg.root)
    tid = PC._new_task(store, cfg, "P3 上限显示", approve=False)
    contract = CF.build_contract(store.get_task(tid), cfg)["contract"]
    assert contract["environment"]["timeouts"]["design_timeout_s"] == 2400
    assert contract["environment"]["timeouts"]["solve_timeout_s"] == 5400
    card = LC.build_gate1_card(
        task=store.get_task(tid), bound_digest="a" * 64,
        checklist=contract["checklist"], contract=contract, cfg=cfg,
        expires_at_ms=123, callback_prefix="g")
    text = json.dumps(card, ensure_ascii=False)
    assert "单子上限（P3 语义）" in text
    assert "设计 40 分钟 × 最多 3 次会话" in text
    assert "90 分钟 × 最多 3 次" in text
    assert "最多 6 次会话 / 23400 秒" in text


# ---------------------------------------------------------------------------
# #3 rejudge：副本/旧任务无清单不补造；保留原判；单次；产物未改动校验
# ---------------------------------------------------------------------------
def _rejudge_task_fixture(tmp_path, *, with_manifest=False):
    cfg = PC._cfg(tmp_path, max_repair_rounds=2, max_sessions=6)
    store = TaskStore(cfg.root)
    tid = PC._new_task(store, cfg, "重判样例")
    lease = store.acquire_execution_slot(tid, "w", 60)
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "blocked", "error_code": "INSTRUMENT_DEFECT",
           "detail": "仪器缺陷：验收器 host_run_duplicate_case",
           "active_seconds": 10.0, "sessions": []}
    store.fenced_publish(tid, "w", int(lease["lease_generation"]), doc,
                         "external_blocked",
                         detail={"code": "INSTRUMENT_DEFECT"})
    frozen = store.task_path(tid, "state", "l3_frozen")
    vdir = frozen / "verifier"
    vdir.mkdir(parents=True)
    (vdir / "verify.py").write_text("print('{}')\n", encoding="utf-8")
    (vdir / "hidden_inputs.json").write_text(json.dumps({
        "hidden_initial_state": {"state": {"x": 1}}}), encoding="utf-8")
    (frozen / "public_contract.json").write_text(json.dumps({
        "schema": "simpraxis.product.public_contract.v1", "task_id": tid,
        "public_contract": {"requirements": ["r"], "episode_plan": PC.PLAN},
        "criteria": []}), encoding="utf-8")
    store.task_path(tid, "state", "contract.json").write_text(
        json.dumps({**PC.CONTRACT, "task_id": tid}, ensure_ascii=False),
        encoding="utf-8")
    store.task_path(tid, "state", "live_service_state.json").write_text(
        json.dumps({"solve_attempts": 1, "sessions": [],
                    "active_seconds": 10.0}), encoding="utf-8")
    ws = store.task_path(tid, "work", "solve-1")
    PC._write_solve_ws(ws)
    if with_manifest:
        LS._write_json(store.task_path(
            tid, "evidence", "solve_1_workspace_manifest.json"),
            LS._workspace_manifest(ws))
    return cfg, store, tid, ws


def test_rejudge_legacy_pt_bebf_like_copy_preserves_original_and_single_use(
        tmp_path, monkeypatch):
    cfg, store, tid, ws = _rejudge_task_fixture(tmp_path)
    orig_p = store.task_dir(tid) / "result" / "result.json"
    orig_bytes = orig_p.read_bytes()
    calls = []

    def fake_verify(**kw):
        calls.append(kw)
        return {"accepted": False, "verdict": "negative",
                "checks": [{"id": "O1", "ok": False,
                            "public_message": "still negative"}],
                "metrics": {"checks_total": 1, "checks_failed": 1},
                "public_feedback": ["still negative"], "rc": 0}

    monkeypatch.setattr(LS, "run_verifier_container", fake_verify)
    out = LS.rejudge_task(cfg, tid, reason="instrument fix replay")
    assert out["status"] == "rejudged_not_accepted"
    assert out["accepted"] is False and out["verdict"] == "negative"
    assert out["workspace_manifest_status"] == "LEGACY_NOT_RECORDED"
    assert orig_p.read_bytes() == orig_bytes  # 原判逐字节不变
    assert not store.task_path(
        tid, "evidence", "solve_1_workspace_manifest.json").exists()  # 不补造
    rd = json.loads((store.task_dir(tid) / "result" / "rejudge-1" /
                     "result.json").read_text(encoding="utf-8"))
    assert rd["rejudge"] is True
    assert rd["original_verdict_preserved"] is True
    assert rd["rejudge_of_result_sha256"] == hashlib.sha256(orig_bytes).hexdigest()
    assert rd["workspace_manifest"] == {"path": None,
                                        "status": "LEGACY_NOT_RECORDED"}
    assert rd["limits"] and "不发布不入库" in rd["limits"][0]
    assert len(calls) == 1
    assert Path(str(calls[0]["workspace_dir"])) == ws
    assert str(calls[0]["host_run_evidence_dir"]).endswith(
        "rejudge-1_host_runs")
    # 原任务状态/结果未改，只有新文件
    assert store.get_task(tid)["result_status"] == "external_blocked"
    with pytest.raises(ProductError) as ei:
        LS.rejudge_task(cfg, tid, reason="again")
    assert ei.value.code == "REJUDGE_LIMIT"


def test_rejudge_manifest_unchanged_and_changed_rejected(tmp_path, monkeypatch):
    cfg, store, tid, ws = _rejudge_task_fixture(tmp_path / "ok",
                                                with_manifest=True)
    monkeypatch.setattr(LS, "run_verifier_container", lambda **kw: {
        "accepted": True, "verdict": "success", "checks": [], "rc": 0})
    out = LS.rejudge_task(cfg, tid, reason="manifest ok")
    assert out["status"] == "rejudged_accepted"
    assert out["workspace_manifest_status"] == "verified_unchanged"

    cfg2, store2, tid2, ws2 = _rejudge_task_fixture(
        tmp_path / "changed", with_manifest=True)
    (ws2 / "result_summary.json").write_text("{}", encoding="utf-8")
    calls = []
    monkeypatch.setattr(LS, "run_verifier_container",
                        lambda **kw: (calls.append(kw), {})[1])
    with pytest.raises(ProductError) as ei:
        LS.rejudge_task(cfg2, tid2, reason="changed")
    assert ei.value.code == "REJUDGE_WORKSPACE_CHANGED"
    assert calls == []
    assert not (store2.task_dir(tid2) / "result" / "rejudge-1").exists()


def test_cli_rejudge_wires_to_service(tmp_path, monkeypatch):
    from orchestrator.product import cli as CLI
    cfg = PC._cfg(tmp_path)
    cfgp = tmp_path / "cfg.json"
    cfgp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False),
                    encoding="utf-8")
    monkeypatch.setattr(LS, "rejudge_task", lambda cfg_, tid, **kw: {
        "status": "rejudged_not_accepted", "task_id": tid,
        "reason": kw.get("reason")})
    assert CLI.main(["--config", str(cfgp), "rejudge", "pt-x",
                     "--reason", "instrument fix"]) == 0


def test_invalid_freeze_json_reenters_design_not_solve(tmp_path, monkeypatch):
    """controls_passed!=true 的 freeze.json 不得当作已冻结直接求解。"""
    _no_provisioning(monkeypatch)
    cfg = PC._cfg(tmp_path, max_repair_rounds=2, max_sessions=6)
    store = TaskStore(cfg.root)
    tid = PC._new_task(store, cfg, "坏 freeze 重进设计")
    fz = store.task_path(tid, "state", "l3_frozen/freeze.json")
    fz.parent.mkdir(parents=True, exist_ok=True)
    fz.write_text(json.dumps({
        "schema": "simpraxis.product.l3_freeze.v1",
        "task_id": tid, "controls_passed": False,
        "freeze_digest": "b" * 64}), encoding="utf-8")
    phases = []

    def sess(spec, calls):
        phases.append(spec.phase)
        if spec.phase == "design":
            _write_valid_design_out(Path(spec.workspace), marker="from-design")
            return PC._ok_result(spec)
        PC._write_solve_ws(Path(spec.workspace))
        return PC._ok_result(spec)

    def verifier(**kw):
        if kw.get("run_host_protocol") is False:
            return _verifier_controls_ok(**kw)
        return {"accepted": True, "verdict": "success", "checks": []}

    PC._wire(monkeypatch, sess, verifier)
    out = PC._service(cfg).run(tid)
    assert out["status"] == "accepted", out
    assert phases[0] == "design" and "solve-1" in phases
    assert phases.count("design") == 1

    # 中断恢复时 design_attempts 已达上限：不得跑第 4 次设计
    cfg2 = PC._cfg(tmp_path / "cap", max_repair_rounds=2, max_sessions=6)
    store2 = TaskStore(cfg2.root)
    tid2 = PC._new_task(store2, cfg2, "设计上限恢复")
    fz2 = store2.task_path(tid2, "state", "l3_frozen/freeze.json")
    fz2.parent.mkdir(parents=True, exist_ok=True)
    fz2.write_text(json.dumps({"controls_passed": False}), encoding="utf-8")
    st2 = {"schema": "simpraxis.product.live_service_state.v1",
           "task_id": tid2, "engine_version": "test", "sessions": [],
           "solve_attempts": 0, "repairs_used": 0, "active_seconds": 1.0,
           "start_task_bytes": 0, "design_attempts": 3,
           "design_failed": {"code": "DESIGN_INVALID",
                             "detail": "third failed"}}
    store2.task_path(tid2, "state", "live_service_state.json").write_text(
        json.dumps(st2), encoding="utf-8")
    seen2 = []
    PC._wire(monkeypatch, lambda spec, c: (seen2.append(spec.phase),
                                           PC._ok_result(spec))[1], None)
    out2 = PC._service(cfg2).run(tid2)
    assert out2["status"] == "blocked"
    assert seen2 == []
    assert store2.read_result(tid2)["error_code"] == "DESIGN_INVALID"


def test_rejudge_instrument_fault_does_not_consume_retry(tmp_path, monkeypatch):
    cfg, store, tid, ws = _rejudge_task_fixture(tmp_path)
    orig_p = store.task_dir(tid) / "result" / "result.json"
    orig_bytes = orig_p.read_bytes()
    seq = [
        {"accepted": False, "verifier_error": "host_run_failed",
         "host_run": {"rc": 1, "logs": []}},
        {"accepted": False, "verdict": "negative", "checks": [], "rc": 0},
    ]

    def fake_verify(**kw):
        return seq.pop(0)

    monkeypatch.setattr(LS, "run_verifier_container", fake_verify)
    out1 = LS.rejudge_task(cfg, tid, reason="first instrument fault")
    assert out1["status"] == "rejudge_instrument_fault"
    assert out1["instrument_defect"] is True
    assert out1["verifier_error"] == "host_run_failed"
    assert Path(out1["fault_evidence"]).is_file()
    assert not (store.task_dir(tid) / "result" / "rejudge-1").exists()
    assert not store.task_path(
        tid, "evidence", "rejudge-1_verify.json").exists()
    assert orig_p.read_bytes() == orig_bytes
    # 仪器故障不耗掉唯一一次重判：第二次得到判定
    out2 = LS.rejudge_task(cfg, tid, reason="second verdict")
    assert out2["status"] == "rejudged_not_accepted"
    assert (store.task_dir(tid) / "result" / "rejudge-1" /
            "result.json").is_file()
    with pytest.raises(ProductError) as ei:
        LS.rejudge_task(cfg, tid, reason="third")
    assert ei.value.code == "REJUDGE_LIMIT"
