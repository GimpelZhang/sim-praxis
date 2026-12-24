"""1.1 B 批通用接线离线单测（不触网/不起容器/不发飞书/不写活库）。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.live_cards import build_gate1_card, build_signoff_card
from orchestrator.product import live_service as LS
from orchestrator.product import live_session as LX
from orchestrator.product.task_store import TaskStore
from orchestrator.product.writer_core import (
    ProductionWriterAdapter, candidate_summary_digest)


def _cfg(tmp_path: Path, extra=None) -> ProductConfig:
    tmp_path.mkdir(parents=True, exist_ok=True)
    b1 = tmp_path / "b1.txt"
    b1.write_text("Track 1: tools\n1. mujoco\nmu\n", encoding="utf-8")
    b2 = tmp_path / "b2.txt"
    b2.write_text("Track 2: q\n1. q\n", encoding="utf-8")
    return ProductConfig(root=tmp_path / "prod", track1_bank=b1,
                         track2_bank=b2, run_mode="production",
                         human_approver_id="ou_owner",
                         extra=dict(extra or {}))


def _service(tmp_path, *, extra=None, **contract):
    cfg = _cfg(tmp_path, extra=extra)
    base = {"title": "Gate1：合成任务", "checklist": ["目标可测"],
            "environment": {"mode": "production",
                            "image": LX.DEFAULT_IMAGE},
            "external_contact_scope": ["provider only"],
            "media_scope": ["report", "video"],
            "design_constraints": "仅依据用户目标；不看结果定界。",
            "acceptance_level": "L3", "signoff_required": True,
            "require_candidates": True}
    base.update(contract)
    svc = LS.LiveProductionService(
        cfg, evidence_root=tmp_path / "ev", contract=base,
        feishu_dir=tmp_path / "ev" / "feishu_state")
    store = TaskStore(cfg.root)
    task, _ = store.create_task(
        submission_key="k1", statement="用 mujoco 做合成任务",
        track=1, question_no=1, toolchain="mujoco", title="合成",
        budget=cfg.budget_dict, question_snapshot=None,
        environment={"mode": "production", "run_mode": "production"},
        external_contact_scope=["provider only"], media_scope=["report"])
    return svc, cfg, store, task


def test_gate1_result_signoff_card_bindings(tmp_path):
    svc, cfg, store, task = _service(tmp_path)
    card = build_gate1_card(
        task=task, bound_digest="b" * 64, checklist=["目标可测"],
        contract=svc.contract, cfg=cfg, expires_at_ms=123456,
        callback_prefix="gate1-x")
    text = json.dumps(card, ensure_ascii=False)
    assert card["schema"] == "2.0"
    assert "simpraxis.product.b3" in text and "bound_digest" in text
    assert '"action": "approve"' in text or '"action":"approve"' in text
    assert "reject" in text and "123456" in text
    assert "最终解释权" not in text
    cand = {"id": "A1-C1", "title": "合成控制工具包",
            "problem": "合成问题", "approach": "合成做法",
            "applicable_conditions": "合成条件", "failed_attempts": "无",
            "limitations": "合成局限", "candidate_version_digest": "d" * 64}
    c2, exp = build_signoff_card(task=task, candidate=cand,
                                 card_task_id="signoff-x-A1-C1",
                                 expires_at_ms=999)
    t2 = json.dumps(c2, ensure_ascii=False)
    assert exp == {"candidate_id": "A1-C1",
                   "candidate_version_digest": "d" * 64}
    assert "approve_kb_item" in t2 and "decline_kb_item" in t2
    assert "暂不入库" in t2 and "不授权 Git/外发/公开" in t2


def test_sanitize_workspace_rejects_symlink_and_verifier_isolation(
        tmp_path, monkeypatch):
    src = tmp_path / "ws"
    src.mkdir()
    (src / "ok.txt").write_text("hello", encoding="utf-8")
    bad = tmp_path / "ws_bad"
    bad.mkdir()
    (bad / "link").symlink_to("/etc/hostname")
    with pytest.raises(ProductError) as ei:
        LX.sanitize_copy_workspace(bad, tmp_path / "dst_bad")
    assert ei.value.code == "WORKSPACE_UNSAFE"
    out = LX.sanitize_copy_workspace(src, tmp_path / "dst_ok")
    assert out["files"][0]["relpath"] == "ok.txt"

    vd = tmp_path / "verifier"
    vd.mkdir()
    (vd / "verify.py").write_text("print('{}')\n", encoding="utf-8")
    (vd / "hidden_inputs.json").write_text("{}\n", encoding="utf-8")
    captured = {}

    class _R:
        returncode = 0
        stdout = 'log line\n{"accepted": true, "verdict": "success", "checks": []}\n'
        stderr = ""

    def fake_run(argv, **kw):
        captured["argv"] = argv
        return _R()

    monkeypatch.setattr(LX.subprocess, "run", fake_run)
    rep = LX.run_verifier_container(
        verifier_dir=vd, workspace_dir=src, hidden_inputs=None)
    assert rep["accepted"] is True and rep["rc"] == 0
    argv = captured["argv"]
    s = " ".join(argv)
    assert "--network none" in s and "--read-only" in s
    assert "--cap-drop ALL" in s and "no-new-privileges" in s
    assert f"{vd.resolve()}:/verify:ro" in s
    assert ":/workspace:ro" in s
    assert "/workspace" in argv and "/verify/verify.py" in argv
    # 非法输出不得当作成功
    class _Bad(_R):
        stdout = "not json\n"
    monkeypatch.setattr(LX.subprocess, "run", lambda *a, **k: _Bad())
    rep2 = LX.run_verifier_container(
        verifier_dir=vd, workspace_dir=src, hidden_inputs=None)
    assert rep2["accepted"] is False
    assert rep2["verifier_error"] == "verifier_output_invalid_json"


def _design_out(tmp_path: Path) -> Path:
    d = tmp_path / "design_out"
    d.mkdir()
    for name in ("positive", "fake_success", "boundary_error"):
        (d / "controls" / name).mkdir(parents=True)
    plan = {
        "schema": "simpraxis.product.l3_acceptance_design.v1",
        "task_id": "pt-000000000001",
        "summary": "合成验收设计",
        "public_contract": {"requirements": ["r1"],
                            "solver_outputs": {"files": ["out.json"]},
                            "episode_plan": {"no_episodes": True,
                                             "reason": "fixture"}},
        "criteria": [{"id": "c1", "requirement": "r1",
                      "observable": "o", "unit": "u", "source":
                      "user_requirement", "boundary": "b",
                      "method": "m"}],
        "hidden_inputs": {"secret_probe": "HIDDEN_VALUE_XYZ_42"},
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
    return d


def test_freeze_design_controls_gate_and_hidden_separation(tmp_path,
                                                            monkeypatch):
    svc, cfg, store, task = _service(tmp_path)
    dout = _design_out(tmp_path)
    plan, _ = svc._design_schema_checks(task["task_id"], dout)
    seen = []

    def fake_verifier(**kw):
        ws = str(kw["workspace_dir"])
        seen.append(Path(ws).name)
        ok = Path(ws).name == "positive"
        return {"accepted": ok, "verdict": "success" if ok else "fail",
                "checks": []}

    monkeypatch.setattr(LS, "run_verifier_container", fake_verifier)
    fr = svc._freeze_design(task["task_id"], {}, dout, plan)
    assert fr["controls_passed"] is True
    assert "positive" in seen and "fake_success" in seen and \
        "boundary_error" in seen
    pub = svc.store.task_path(task["task_id"], "state",
                              "l3_frozen/public_contract.json").read_text(
                                  encoding="utf-8")
    assert "HIDDEN_VALUE_XYZ_42" not in pub
    hid = svc.store.task_path(task["task_id"], "state",
                              "l3_frozen/verifier/hidden_inputs.json").read_text(
                                  encoding="utf-8")
    assert "HIDDEN_VALUE_XYZ_42" in hid
    # 正控不过 → 冻结不通过（不得启动求解）
    svc2, cfg2, store2, task2 = _service(tmp_path / "b2")
    dout2 = _design_out(tmp_path / "b2")
    plan2, _ = svc2._design_schema_checks(task2["task_id"], dout2)
    monkeypatch.setattr(LS, "run_verifier_container",
                        lambda **kw: {"accepted": False, "verdict": "fail"})
    fr2 = svc2._freeze_design(task2["task_id"], {}, dout2, plan2)
    assert fr2["controls_passed"] is False


def test_result_summary_media_candidate_and_live_adapter_tmp(tmp_path,
                                                             monkeypatch):
    svc, cfg, store, task = _service(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "tool.py").write_text("print('tool')\n", encoding="utf-8")
    (ws / "README.md").write_text("# readme\n", encoding="utf-8")
    (ws / "frame.png").write_bytes(b"\x89PNG\r\n\x1a\nframe")
    summary = {
        "schema": "simpraxis.product.result_summary.v2",
        "answer": "合成答案（范围限定）",
        "limits": ["合成局限"], "unknowns": [], "rerun_entry": "python out",
        "media": [{"kind": "image", "path": "frame.png",
                   "caption": "合成图", "what_it_shows": "合成"}],
        "candidates": [{"id": "A1-C1", "title": "合成工具包",
                        "problem": "合成问题", "approach": "合成做法",
                        "applicable_conditions": "合成条件",
                        "failed_attempts": "无", "limitations": "合成局限",
                        "content": "# 合成候选正文\n\n可检索。\n",
                        "entry": "tool.py", "files": ["tool.py"]}]}
    (ws / "result_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    rs = svc._validate_result_summary(task["task_id"], ws, svc.contract)
    assert rs["media"][0]["kind"] == "image" and \
        rs["media"][0]["sha256"]
    cand = rs["candidates"][0]
    assert cand["kind"] == "solution_package" and cand["entry"] == "tool.py"
    assert len(cand["candidate_version_digest"]) == 64
    # 新增显式授权活根适配器（tmp 模拟 live 子树；默认仍拒真路径）
    live_root = tmp_path / "live_data" / "product"
    live_root.mkdir(parents=True)
    monkeypatch.setattr(ProductionWriterAdapter, "LIVE_PRIVATE_PRODUCT_ROOT",
                        str(tmp_path / "live_data"))
    ad = ProductionWriterAdapter(str(live_root),
                                 private_kb_root=str(tmp_path / "live_data"),
                                 kb_source=None,
                                 allow_live_private_root=True)
    dig = cand["candidate_version_digest"]
    ap = {"schema": "simpraxis.product.kb_approval.v1",
          "kb_state": "已签收，待入库", "candidate_digest": dig,
          "target_scope": "private_kb", "approver_id": "ou_owner",
          "decision_id": "cb-1",
          "signoff_receipt": {
              "schema": "simpraxis.product.signoff_receipt.v1",
              "decision_id": "cb-1", "approver_id": "ou_owner",
              "candidate_digest": dig,
              "candidate_summary_digest": candidate_summary_digest(cand),
              "purpose": "private_kb_signoff",
              "visibility_scope": "private"}}
    r = ad.deliver(cand, ap)
    assert r["version"] == "v0001" and r["duplicate"] is False
    man = json.loads((live_root / "versions" / "v0001" /
                      "signed_manifest.json").read_text(encoding="utf-8"))
    assert man["items"][0]["kind"] == "solution_package"
    assert any(f["relpath"].endswith("tool.py")
               for f in man["items"][0]["files"])
    # 未授权标志仍拒绝真实活根
    with pytest.raises(ProductError):
        ProductionWriterAdapter(
            "/mnt/artifacts/embodied-kb/data/product",
            private_kb_root="/mnt/artifacts/embodied-kb/data")


def test_budget_stop_and_design_schema_errors(tmp_path):
    svc, cfg, store, task = _service(tmp_path)
    st = {"sessions": [], "repairs_used": 0, "active_seconds": 1e9,
          "start_task_bytes": 1}
    with pytest.raises(ProductError) as ei:
        svc._check_budget(task["task_id"], st)
    assert ei.value.code == "BUDGET_STOP"
    d = tmp_path / "bad_design"
    d.mkdir()
    (d / "acceptance_design.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ProductError) as e2:
        svc._design_schema_checks(task["task_id"], d)
    assert e2.value.code in ("DESIGN_MISSING_PLAN", "DESIGN_SCHEMA",
                             "DESIGN_INCOMPLETE", "DESIGN_MISSING_VERIFIER",
                             "DESIGN_MISSING_CONTROLS")


def test_untriggered_track1_toolchain_quote_parses_with_goal(tmp_path):
    """无触发词但点题 track_1 工具链且带功能目标：按 track_1 接受（不代猜）。"""
    from orchestrator.product.question_bank import parse_request
    cfg = _cfg(tmp_path)
    cfg.validate()
    d = parse_request(
        "请用 mujoco 做一个有力限和执行延迟的倒立摆闭环稳定 demo", cfg)
    assert d.status == "ok" and d.track == 1 and d.toolchain == "mujoco"
    d2 = parse_request("请用 mujoco", cfg)
    assert d2.status == "needs_clarification"


def test_open_revision_preserves_byte_identical_prior_result(tmp_path):
    svc, cfg, store, task = _service(tmp_path)
    tid = task["task_id"]
    store.confirm_task(tid)
    store.queue_task(tid)
    leased = store.acquire_execution_slot(tid, "w", 60)
    assert leased is not None
    old_doc = {"schema": "x", "status": "resource_exhausted"}
    store.fenced_publish(tid, "w", int(leased["lease_generation"]),
                         old_doc, "resource_exhausted")
    old_sha = __import__("hashlib").sha256(
        (store.task_dir(tid) / "result" / "result.json").read_bytes()
    ).hexdigest()
    out = LS.open_task_revision(cfg, tid, evidence_root=tmp_path / "ev",
                                reason="接线缺陷 revision-2")
    assert out["prior_result_status"] == "resource_exhausted"
    assert out["prior_result_sha256"] == old_sha
    arch = store.task_dir(tid) / "result" / "revisions" / "r1_result.json"
    assert arch.is_file()
    assert __import__("hashlib").sha256(arch.read_bytes()).hexdigest() == old_sha
    assert store.get_task(tid)["state"] == "queued"
    st = json.loads(store.task_path(
        tid, "evidence",
        "revisions/revision-2_opened.json").read_text(encoding="utf-8"))
    assert st["frozen_design_reused"] is False
    assert st["budget_cumulative"]["sessions_used"] == 0


def test_candidate_binary_files_are_evidence_refs_not_reject(tmp_path):
    svc, cfg, store, task = _service(tmp_path)
    ws = tmp_path / "ws_bin"
    ws.mkdir()
    (ws / "tool.py").write_text("print('ok')\n", encoding="utf-8")
    (ws / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n\xff\xfe")
    (ws / "result_summary.json").write_text(json.dumps({
        "schema": "simpraxis.product.result_summary.v2",
        "answer": "a", "limits": [], "unknowns": [], "rerun_entry": "",
        "candidates": [{"id": "C1", "title": "t", "problem": "p",
                        "approach": "a", "applicable_conditions": "c",
                        "failed_attempts": "f", "limitations": "l",
                        "content": "# c\n", "entry": "tool.py",
                        "files": ["tool.py", "pic.png"]}],
        "media": [], "kb_usage": [], "claims": []}, ensure_ascii=False),
        encoding="utf-8")
    rs = svc._validate_result_summary(task["task_id"], ws, svc.contract)
    c = rs["candidates"][0]
    assert c["kind"] == "solution_package" and c["entry"] == "tool.py"
    assert [f["relpath"] for f in c["files"]] == ["tool.py"]
    assert any(e["relpath"] == "pic.png" for e in c["evidence_refs"])
    assert len(c["candidate_version_digest"]) == 64


def test_budget_repair_cap_checked_by_caller_not_inner_session(tmp_path):
    svc, cfg, store, task = _service(tmp_path)
    st = {"sessions": [], "repairs_used": 2, "active_seconds": 1.0,
          "start_task_bytes": 1}
    with pytest.raises(ProductError) as ei:
        svc._check_budget(task["task_id"], st)
    assert "REPAIR_ROUND_CAP" in ei.value.detail
    # 第 2 修复轮已经调用方授权：内层会话检查不得再以 repairs_used>=max 拒绝
    svc._check_budget(task["task_id"], st, check_repair=False)


def test_card_channel_singleton_reused_across_cards(tmp_path, monkeypatch):
    from orchestrator.product import live_cards as LC
    calls = []

    class FakeGw:
        def __init__(self):
            self.stopped = False
            self.closed = False

        def stop_ws(self):
            self.stopped = True

        def close(self):
            self.closed = True

    class FakeStore:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    fake_gw = FakeGw()
    fake_cs = FakeStore()

    def fake_factory(**kw):
        calls.append(kw)
        return fake_gw

    from orchestrator.product import feishu_live as FL
    monkeypatch.setattr(FL, "gateway_from_product_env", fake_factory)
    monkeypatch.setattr(LC.time, "sleep", lambda _s: None)
    monkeypatch.setattr(LC, "_open_store", lambda _ev: fake_cs)
    LC._CHANNELS.clear()
    ev = tmp_path / "ev"
    g1, c1 = LC.open_card_channel(ev)
    g2, c2 = LC.open_card_channel(ev)
    assert g1 is g2 is fake_gw and c1 is c2 is fake_cs
    assert len(calls) == 1 and calls[0]["start_ws"] is True
    assert fake_gw.stopped is False and fake_gw.closed is False
    LC.close_card_channels()
    assert fake_gw.stopped and fake_gw.closed and fake_cs.closed


def test_multi_candidate_write_refreshes_current_binding(tmp_path,
                                                         monkeypatch):
    live = tmp_path / "live_data"
    prod = live / "product"
    prod.mkdir(parents=True)
    svc, cfg, store, task = _service(
        tmp_path, extra={"data_root": str(live),
                         "data_product_root": str(prod)})
    monkeypatch.setattr(ProductionWriterAdapter,
                        "LIVE_PRIVATE_PRODUCT_ROOT", str(live))
    ad = ProductionWriterAdapter(str(prod), private_kb_root=str(live),
                                 kb_source=None,
                                 allow_live_private_root=True)
    seed = {"id": "S1", "title": "seed", "problem": "p", "approach": "a",
            "applicable_conditions": "c", "failed_attempts": "无",
            "limitations": "l", "content": "# seed\n\nseed_unique\n",
            "entry": None, "files": [],
            "candidate_version_digest": "a" * 64}
    ad.deliver(seed, {
        "schema": "simpraxis.product.kb_approval.v1",
        "kb_state": "已签收，待入库", "candidate_digest": "a" * 64,
        "target_scope": "private_kb", "approver_id": "ou_owner",
        "decision_id": "seed-cb",
        "signoff_receipt": {
            "schema": "simpraxis.product.signoff_receipt.v1",
            "decision_id": "seed-cb", "approver_id": "ou_owner",
            "candidate_digest": "a" * 64,
            "candidate_summary_digest": candidate_summary_digest(seed),
            "purpose": "private_kb_signoff",
            "visibility_scope": "private"}})
    cands = []
    decs = {}
    for i in (1, 2):
        c = {"id": f"C{i}", "title": f"c{i}", "problem": "p",
             "approach": "a", "applicable_conditions": "cond",
             "failed_attempts": "无", "limitations": "l",
             "content": f"# c{i}\n\nuniq_{i}\n", "entry": None,
             "files": [], "candidate_version_digest": str(i) * 64}
        cands.append(c)
        decs[c["id"]] = {"operator_open_id": "ou_owner",
                         "callback_id": f"cb-{i}"}
    tid_kb = task["task_id"]
    store.confirm_task(tid_kb)
    store.queue_task(tid_kb)
    lease_kb = store.acquire_execution_slot(tid_kb, "kb-owner", 60)
    assert lease_kb is not None
    store.fenced_publish(tid_kb, "kb-owner",
                         int(lease_kb["lease_generation"]),
                         {"schema": "simpraxis.product.live_result.v1",
                          "task_id": tid_kb, "status": "accepted"},
                         "success", release_slot=False)
    df_kb = store.delivery_fence(tid_kb)
    assert df_kb is not None
    res = svc._write_candidates_to_kb(
        task["task_id"], task, cands, decs,
        fence=("delivery", "kb-owner", int(df_kb["generation"])))
    versions = [r["version"] for r in res["receipts"]]
    assert versions == ["v0002", "v0003"]
    assert res["current_version_before"] == "v0001"
    assert res["current_version_after"] == "v0003"
    assert res["prior_items_unchanged"] is True
    assert res["prior_versions_unchanged"] is True


def test_kb_summary_doc_for_design_is_metadata_only():
    kb = {"query": "pendulum", "status": {"status": "ok"},
          "hits": [{"source_id": "signed:x", "item_id": "x"}]}
    staged = [{"source_id": "signed:x", "item_id": "x",
               "version": "v0001", "files": ["a.py"], "entry": "a.py",
               "destination": "kb_assets/x", "internal_content": "SECRET"}]
    doc = LS.LiveProductionService._kb_summary_doc(kb, staged)
    assert doc["schema"] == "simpraxis.product.kb_summary.v1"
    assert doc["staged_assets"][0]["item_id"] == "x"
    assert "internal_content" not in doc["staged_assets"][0]
    assert "KB_SUMMARY.json" in LS.DESIGN_PROMPT or "KB 资产摘要" in \
        LS.DESIGN_PROMPT


def test_budget_closeout_bypasses_expired_lease_and_is_recoverable(tmp_path):
    svc, cfg, store, task = _service(tmp_path)
    tid = task["task_id"]
    store.confirm_task(tid)
    store.queue_task(tid)
    leased = store.acquire_execution_slot(tid, "w", 1, now_ms=1)
    assert leased is not None
    # 租约早已过期/槽已失效，仍走宿主确定性结案（不经 fenced publish）
    doc = {"schema": "simpraxis.product.live_result.v1",
           "task_id": tid, "status": "resource_exhausted",
           "detail": "budget exhausted"}
    st = {"sessions": [], "active_seconds": 7200.0, "repairs_used": 2}
    out = svc._deterministic_closeout(
        tid, st, doc, "resource_exhausted",
        detail={"code": "BUDGET_STOP", "detail": "ACTIVE_TIME_CAP"},
        owner="w", generation=int(leased["lease_generation"]))
    assert out["published"] is True and out["deterministic"] is True
    assert out["state"] == "blocked" and out["result_status"] == "resource_exhausted"
    t = store.get_task(tid)
    assert t["state"] == "blocked" and t["result_status"] == "resource_exhausted"
    assert store.read_result(tid)["status"] == "resource_exhausted"
    slot = store.global_slot()
    assert slot["task_id"] is None and slot["owner"] is None
    evs = [e for e in store.events(tid)
           if e["kind"] == "task_closeout_blocked"]
    assert evs
    ev = evs[-1]
    assert ev["detail"]["deterministic"] is True and ev["detail"]["fenced"] is True
    # 不覆盖已有 result；写第二遍拒绝
    with pytest.raises(ProductError) as ei:
        svc._deterministic_closeout(tid, st, doc)
    assert ei.value.code == "ALREADY_BLOCKED"
    # blocked 终态可经显式 revision 恢复（原 result 逐字节归档）
    old_sha = __import__("hashlib").sha256(
        (store.task_dir(tid) / "result" / "result.json").read_bytes()).hexdigest()
    rev = LS.open_task_revision(cfg, tid, evidence_root=tmp_path / "ev",
                                reason="test recovery")
    assert rev["prior_result_status"] == "resource_exhausted"
    assert rev["prior_result_sha256"] == old_sha
    assert store.get_task(tid)["state"] == "queued"


def test_session_timeout_single_margin_and_active_cap(tmp_path, monkeypatch):
    svc, cfg, store, task = _service(tmp_path)
    tid = task["task_id"]
    svc.cfg.max_active_seconds = 200
    assert svc._lease_ttl_s() == 120  # 缺省短租约 + 独立心跳（不再超长兜底）
    assert svc._session_timeout_s(20.0, 2700) == 120
    with pytest.raises(ProductError) as ei:
        svc._session_timeout_s(150.0, 2700)
    assert "ACTIVE_TIME_CAP" in ei.value.detail
    st = {"sessions": [], "active_seconds": 20.0, "repairs_used": 0,
          "start_task_bytes": 1}
    ws = tmp_path / "ws_sess"
    ws.mkdir()
    seen = {}

    def fake_live(spec):
        seen["timeout_s"] = spec.timeout_s
        return LX.LiveSessionResult(
            session_id=spec.session_id, task_id=spec.task_id,
            phase=spec.phase, ok=True, rc=0, timed_out=False,
            elapsed_s=float(spec.timeout_s) + 5.0,
            stdout_path="", stderr_path="", transcript="",
            cleanup={"container_down": True, "proxy_stopped": True, "container_absent_after": True})
    monkeypatch.setattr(LS, "run_live_session", fake_live)
    store.confirm_task(tid)
    store.queue_task(tid)
    lease_v = store.acquire_execution_slot(tid, "v11-session-owner", 60)
    assert lease_v is not None
    res = svc._run_session(
        tid, st, phase="solve-x", session_id="solve-x", workspace=ws,
        prompt="p", input_files={}, timeout_s=2700, task=task,
        owner="v11-session-owner",
        generation=int(lease_v["lease_generation"]))
    assert seen["timeout_s"] == 120
    assert res["ok"] is True
    assert st["active_seconds"] <= 200.0


def test_public_kb_solution_staged_to_solver_input(tmp_path, monkeypatch):
    import shutil
    kb = tmp_path / "kb"
    src_fixture = Path("/home/vipuser/sim-praxis/tests/fixtures/solutions")
    shutil.copytree(src_fixture, kb / "solutions")
    svc, cfg, store, task = _service(tmp_path, extra={"kb_root": str(kb)})
    hits = [{"source": "public",
             "source_id": "solution:track1_tools/01_maniskill_pushcube",
             "kind": "solution", "relpath": "solutions/track1_tools/01_maniskill_pushcube/manifest.yaml",
             "title": "Fixture PushCube", "version": "sapien >= 3.0.3",
             "sha256": "0" * 64, "locator": "x", "snippet": "x"}]
    inp = tmp_path / "kb_stage_tmp"
    inp.mkdir()
    staged = svc._stage_kb_assets(task["task_id"], hits, inp)
    assert len(staged) == 1 and "error" not in staged[0]
    a = staged[0]
    assert a["source"] == "public"
    assert a["solution_id"] == "track1_tools/01_maniskill_pushcube"
    assert a["item_id"] == "public__track1_tools__01_maniskill_pushcube"
    assert "maniskill_pushcube.py" in a["files"]
    assert "README.md" in a["files"]
    dest = inp / "kb_assets" / a["item_id"]
    assert (dest / "maniskill_pushcube.py").is_file()
    assert (dest / "README.md").is_file()
    assert a["entry"] == "maniskill_pushcube.py"
    doc = svc._kb_summary_doc({"query": "q", "status": {}, "hits": hits}, staged)
    assert doc["staged_assets"][0]["solution_id"].startswith("track1_tools/")


def test_prompts_are_platform_neutral_and_injected_from_profile(tmp_path):
    assert "mujoco 3.15" not in LS.DESIGN_PROMPT
    assert "mujoco 3.15" not in LS.SOLVE_PROMPT
    assert "{ENVIRONMENT_FACTS}" in LS.DESIGN_PROMPT
    assert "{ENVIRONMENT_FACTS}" in LS.SOLVE_PROMPT
    pp = tmp_path / "profile.json"
    pp.write_text(json.dumps({
        "schema": "simpraxis.product.platform_profile.v1",
        "profile_id": "fixture",
        "image": "fixture/image:1",
        "environment_description": "平台注入事实：ManiSkill-X + SAPIEN-Y + GPU",
        "readonly_mounts": [], "writable_mounts": [], "env": {}}),
        encoding="utf-8")
    svc, cfg, store, task = _service(
        tmp_path, environment={"mode": "production",
                               "image": "fixture/image:1",
                               "platform_profile": str(pp)})
    assert svc._environment_facts_text() == \
        "平台注入事实：ManiSkill-X + SAPIEN-Y + GPU"
    # 无 profile 时为中性事实，不硬编码 MuJoCo
    svc2, _, _, _ = _service(tmp_path / "b2")
    txt = svc2._environment_facts_text()
    assert "MuJoCo" not in txt and "mujoco" not in txt


def test_multiple_revisions_archive_without_overwrite(tmp_path):
    svc, cfg, store, task = _service(tmp_path)
    tid = task["task_id"]
    store.confirm_task(tid)
    store.queue_task(tid)
    l1 = store.acquire_execution_slot(tid, "w", 60)
    store.fenced_publish(tid, "w", int(l1["lease_generation"]),
                         {"n": 1}, "resource_exhausted")
    assert store.read_result(tid)["n"] == 1
    r1 = LS.open_task_revision(cfg, tid, evidence_root=tmp_path / "ev",
                               reason="rev-2")
    a1 = store.task_dir(tid) / "result" / "revisions" / "r1_result.json"
    assert a1.is_file() and json.loads(a1.read_text())["n"] == 1
    assert r1["prior_result_sha256"] == __import__("hashlib").sha256(
        a1.read_bytes()).hexdigest()
    l2 = store.acquire_execution_slot(tid, "w", 60)
    assert l2 is not None
    store.fenced_publish(tid, "w", int(l2["lease_generation"]),
                         {"n": 2}, "negative")
    r2 = LS.open_task_revision(cfg, tid, evidence_root=tmp_path / "ev",
                               reason="rev-3")
    a2 = store.task_dir(tid) / "result" / "revisions" / "r2_result.json"
    assert a2.is_file() and json.loads(a2.read_text())["n"] == 2
    assert json.loads(a1.read_text())["n"] == 1  # 旧归档不覆盖
    assert r2["prior_result_status"] == "negative"
    assert store.get_task(tid)["state"] == "queued"


def test_result_schema_text_v2_states_schema_id_and_path_bases():
    from orchestrator.product import delivery_format as DF
    t = LS.RESULT_SCHEMA_TEXT
    assert DF.RESULT_SUMMARY_SCHEMA_V2 in t
    assert "1–48" in t and "48" in t
    assert "episode_plan" in t and "extra_fields" in t
    assert "rerun_of" in t and "claim_baseline" in t
    assert "越界" in t and "相对 /work" in t
    assert t == DF.render_result_schema_text()


def test_retrieve_kb_keeps_signed_hits_after_public_ranking(tmp_path,
                                                           monkeypatch):
    cur = tmp_path / "live" / "product"
    (cur / "versions" / "v0001").mkdir(parents=True)
    (cur / "current.json").write_text(json.dumps({
        "version_dir": "versions/v0001", "version_name": "v0001",
        "items": [{"id": "s1", "candidate_digest": "d" * 64,
                   "version": "v0001"}]}), encoding="utf-8")
    svc, cfg, store, task = _service(
        tmp_path, extra={"data_root": str(tmp_path / "live"),
                         "data_product_root": str(cur)})
    calls = {"signed_top_k": None}

    class FakeIdx:
        def __init__(self, kb_root, *, signed_root=None,
                     semantic_index_dir=False):
            self.signed = signed_root is not None
        def search(self, query, *, top_k=10, phase="startup", log_path=None):
            if not self.signed:
                return {"status": "ok", "mode": "lexical_fallback",
                        "hits": [{"source_id": "knowledge:x.md",
                                  "kind": "knowledge", "relpath": "k.md",
                                  "title": "k", "version": "v",
                                  "sha256": "0" * 64, "locator": "k:1",
                                  "snippet": "s"}]}
            calls["signed_top_k"] = top_k
            pub = [{"source_id": f"knowledge:k{i}.md", "kind": "knowledge",
                    "relpath": f"k{i}.md", "title": f"k{i}", "version": "v",
                    "sha256": "0" * 64, "locator": f"k{i}:1",
                    "snippet": "s"} for i in range(30)]
            sig = [{"source_id": "signed:s1", "kind": "signed_asset",
                    "relpath": "signed/s1.md", "title": "B1 asset",
                    "version": "v0001", "sha256": "1" * 64,
                    "locator": "signed/s1.md:1", "snippet": "s",
                    "score": 1.0}]
            return {"status": "ok", "mode": "lexical_fallback",
                    "hits": (pub + sig)[:top_k]}
    from orchestrator.product import retrieval as RT
    monkeypatch.setattr(RT, "RetrievalIndex", FakeIdx)
    kb = svc._retrieve_kb(task["task_id"], task)
    assert calls["signed_top_k"] >= 31
    assert any(h.get("source_id") == "signed:s1" for h in kb["hits"])


def test_host_run_protocol_executes_tool_and_injects_hidden_run(tmp_path,
                                                               monkeypatch):
    vd = tmp_path / "verifier"
    vd.mkdir()
    (vd / "verify.py").write_text("print('{}')\n", encoding="utf-8")
    hidden = {
        "hidden_case": {"case_id": "hidden_x_01", "seed": 777},
        "hidden_initial_state": {"state": {"door_qpos": 1.18, "seed": 777}},
        "host_run_protocol": {
            "expected_hidden_run_dir_rel": "runs/hidden_x_01",
            "steps": [
                "materialize hidden_initial_state.state as JSON file",
                "run: python /workspace/tools/collect.py --initial-state "
                "<hidden_state.json> --case-id <hidden_case.case_id> "
                "--out-root /workspace/runs",
                "verify: python verify.py"]}}
    (vd / "hidden_inputs.json").write_text(json.dumps(hidden),
                                           encoding="utf-8")
    ws = tmp_path / "ws"
    (ws / "tools").mkdir(parents=True)
    (ws / "tools" / "collect.py").write_text("# stub\n", encoding="utf-8")
    calls = []

    class R:
        def __init__(self, out):
            self.returncode = 0
            self.stdout = out
            self.stderr = ""

    def fake_run(argv, **kw):
        calls.append(argv)
        if "--entrypoint" in argv and "/bin/sh" in argv:
            # host-run container: find workspace bind and create hidden run dir
            ws_host = None
            for i, a in enumerate(argv):
                if a == "--volume" and i + 1 < len(argv) and \
                        argv[i + 1].endswith(":/workspace:rw"):
                    ws_host = Path(argv[i + 1].split(":")[0])
            assert ws_host is not None
            out = ws_host / "runs" / "hidden_x_01"
            out.mkdir(parents=True)
            (out / "traj.jsonl").write_text('{"t":0}\n', encoding="utf-8")
            return R("host run ok\n")
        return R('{"accepted": true, "verdict": "success",'
                 ' "checks": [], "metrics": {}}\n')

    monkeypatch.setattr(LX.subprocess, "run", fake_run)
    hdir = tmp_path / "hidden_evidence"
    rep = LX.run_verifier_container(
        verifier_dir=vd, workspace_dir=ws, image="fixture/image:1",
        host_run_evidence_dir=hdir)
    assert rep["accepted"] is True
    assert len(calls) == 2
    h_argv = calls[0]
    s = " ".join(h_argv)
    assert "--network none" in s and "--read-only" in s
    assert "--cap-drop ALL" in s and "--user 1000:1000" in s
    assert "/workspace:rw" in s and "/host_run:ro" in s
    # placeholders substituted from hidden_case / hidden_state path
    assert "--initial-state /host_run/hidden_state.json" in s
    assert "--case-id hidden_x_01" in s
    assert "--out-root /workspace/runs" in s
    # hidden state only written inside temp mount, never into source workspace
    assert not (ws / "runs").exists()
    assert (hdir / "traj.jsonl").is_file()
    assert rep["host_run"]["rc"] == 0 and \
        rep["host_run"]["expected_rel"] == "runs/hidden_x_01"
    # second container is verifier with workspace ro
    assert ":/workspace:ro" in " ".join(calls[1])
    # missing output dir -> fail-closed, no verifier call
    calls.clear()

    def fake_fail(argv, **kw):
        calls.append(argv)
        return R("ok\n")
    ws2 = tmp_path / "ws2"
    ws2.mkdir()
    monkeypatch.setattr(LX.subprocess, "run", fake_fail)
    rep2 = LX.run_verifier_container(
        verifier_dir=vd, workspace_dir=ws2, image="fixture/image:1")
    assert rep2["accepted"] is False
    assert rep2["verifier_error"] == "host_run_output_missing"
    assert len(calls) == 1


def test_host_run_protocol_disabled_for_control_checks(tmp_path, monkeypatch):
    vd = tmp_path / "verifier"
    vd.mkdir()
    (vd / "verify.py").write_text("print('{}')\n", encoding="utf-8")
    (vd / "hidden_inputs.json").write_text(json.dumps({
        "hidden_initial_state": {"state": {"x": 1}},
        "host_run_protocol": {"steps": ["run: false"]}}), encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    calls = []

    class R:
        returncode = 0
        stdout = '{"accepted": true, "verdict": "success", "checks": []}\n'
        stderr = ""

    monkeypatch.setattr(LX.subprocess, "run",
                        lambda argv, **kw: (calls.append(argv), R())[1])
    rep = LX.run_verifier_container(
        verifier_dir=vd, workspace_dir=ws, image="fixture/image:1",
        run_host_protocol=False)
    assert rep["accepted"] is True and len(calls) == 1
    assert "host_run" not in rep


def test_prompt_states_gain_grade_enum():
    p = LS.DESIGN_PROMPT
    assert "adopted_not_reproduced" in p and "reproduced" in p
    assert "gain_grade" in p and "none|matched" in p


def _host_proto_fixture(tmp_path, proto, hidden_case, create_rel):
    vd = tmp_path / "verifier"
    vd.mkdir(parents=True, exist_ok=True)
    (vd / "verify.py").write_text("print('{}')\n", encoding="utf-8")
    hidden = {"hidden_case": hidden_case,
              "hidden_initial_state": {"state": {"x": 1}},
              "host_run_protocol": proto}
    (vd / "hidden_inputs.json").write_text(json.dumps(hidden), encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    calls = []

    class R:
        def __init__(self, out):
            self.returncode = 0
            self.stdout = out
            self.stderr = ""

    def fake_run(argv, **kw):
        calls.append(argv)
        if "--entrypoint" in argv and "/bin/sh" in argv:
            ws_host = None
            for i, a in enumerate(argv):
                if a == "--volume" and i + 1 < len(argv) and argv[i + 1].endswith(":/workspace:rw"):
                    ws_host = Path(argv[i + 1].split(":")[0])
            if ws_host is not None and create_rel:
                out = ws_host / create_rel
                out.mkdir(parents=True, exist_ok=True)
                (out / "traj.jsonl").write_text("{}\n", encoding="utf-8")
            return R("host ok\n")
        return R('{"accepted": true, "verdict": "success", "checks": []}\n')

    return vd, ws, calls, fake_run


def test_host_run_expected_dir_template_substitution(tmp_path, monkeypatch):
    proto = {"expected_hidden_run_dir_rel": "runs/<hidden_case.case_id>",
             "steps": ["run: python /workspace/t.py --case <hidden_case.case_id>"]}
    vd, ws, calls, fake = _host_proto_fixture(
        tmp_path, proto, {"case_id": "hidden_ok_01"}, "runs/hidden_ok_01")
    monkeypatch.setattr(LX.subprocess, "run", fake)
    rep = LX.run_verifier_container(verifier_dir=vd, workspace_dir=ws,
                                    image="fixture/image:1")
    assert rep["accepted"] is True and rep.get("verifier_error") is None
    assert rep["host_run"]["expected_rel"] == "runs/hidden_ok_01"
    assert len(calls) == 2


def test_host_run_expected_dir_unresolved_and_traversal_rejected(
        tmp_path, monkeypatch):
    proto = {"expected_hidden_run_dir_rel": "runs/<unknown_missing>",
             "steps": ["run: true"]}
    vd, ws, calls, fake = _host_proto_fixture(tmp_path, proto, {"case_id": "h"}, None)
    monkeypatch.setattr(LX.subprocess, "run", fake)
    rep = LX.run_verifier_container(verifier_dir=vd, workspace_dir=ws,
                                    image="fixture/image:1")
    assert rep["accepted"] is False
    assert rep["verifier_error"] == "host_run_expected_dir_unresolved"
    assert len(calls) == 0
    for bad in ("../escape", "/abs/path"):
        proto2 = {"expected_hidden_run_dir_rel": bad, "steps": ["run: true"]}
        vd2, ws2, calls2, fake2 = _host_proto_fixture(
            tmp_path / bad.replace("/", "_"), proto2, {"case_id": "h"}, None)
        monkeypatch.setattr(LX.subprocess, "run", fake2)
        r2 = LX.run_verifier_container(verifier_dir=vd2, workspace_dir=ws2,
                                       image="fixture/image:1")
        assert r2["accepted"] is False
        assert r2["verifier_error"] == "host_run_expected_dir_invalid"
        assert len(calls2) == 0


def test_host_run_expected_dir_fallback_to_hidden_case(tmp_path, monkeypatch):
    proto = {"steps": ["run: true"]}
    vd, ws, calls, fake = _host_proto_fixture(
        tmp_path, proto, {"case_id": "hidden_fb_01",
                          "run_dir_rel": "runs/hidden_fb_01"}, "runs/hidden_fb_01")
    monkeypatch.setattr(LX.subprocess, "run", fake)
    rep = LX.run_verifier_container(verifier_dir=vd, workspace_dir=ws,
                                    image="fixture/image:1")
    assert rep["accepted"] is True
    assert rep["host_run"]["expected_rel"] == "runs/hidden_fb_01"


class _HostFakeRun:
    """多例 host-run/verify 假子进程：按 /host_run 挂载读取当前例状态并按命令写 expected 目录。"""

    def __init__(self, created_cases, *, record_states=False):
        self.created = set(created_cases)
        self.mounted = {}
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append(argv)

        class R:
            def __init__(self, out):
                self.returncode = 0
                self.stdout = out
                self.stderr = ""
        if "--entrypoint" in argv and "/bin/sh" in argv:
            hs = None
            ws = None
            for i, a in enumerate(argv):
                if a == "--volume" and i + 1 < len(argv):
                    spec = argv[i + 1]
                    if spec.endswith(":/host_run:ro"):
                        hs = Path(spec.split(":")[0])
                    elif spec.endswith(":/workspace:rw"):
                        ws = Path(spec.split(":")[0])
            assert hs is not None and ws is not None
            st = json.loads((hs / "hidden_state.json").read_text())
            cid = st["case_id"]
            self.mounted[cid] = st
            if cid in self.created:
                out = ws / "runs" / cid
                out.mkdir(parents=True, exist_ok=True)
                (out / "traj.jsonl").write_text("{}\n", encoding="utf-8")
            return R("host ok\n")
        return R('{"accepted": true, "verdict": "success", "checks": []}\n')


def _multi_doc(tmp_path, meta_format):
    vd = tmp_path / "verifier"
    vd.mkdir(parents=True, exist_ok=True)
    (vd / "verify.py").write_text("print('{}')\n", encoding="utf-8")
    cases = {"h_a": {"case_id": "h_a", "seed": 11},
             "h_b": {"case_id": "h_b", "seed": 22}}
    proto = {"command": "python /workspace/t.py --state /host_run/hidden_state.json "
                         "--case <hidden_case.case_id> --out /workspace/runs/<hidden_case.case_id>",
             "expected_hidden_run_dir_rel": "runs/<hidden_case.case_id>"}
    hidden = {"hidden_initial_state": {"cases": cases, "state": cases["h_a"]},
              "hidden_case": {"case_id": "h_a", "run_dir_rel": "runs/h_a"}}
    if meta_format in ("runs", "hidden_cases"):
        meta = [{"case_id": "h_a", "run_dir_rel": "runs/h_a"},
                {"case_id": "h_b", "run_dir_rel": "runs/h_b"}]
        if meta_format == "runs":
            proto["runs"] = meta
        else:
            hidden["hidden_cases"] = meta
    hidden["host_run_protocol"] = proto
    (vd / "hidden_inputs.json").write_text(json.dumps(hidden), encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return vd, ws


@pytest.mark.parametrize("meta_format", ["runs", "hidden_cases", "cases_only"])
def test_host_run_multi_case_matrix_and_templates(tmp_path, monkeypatch,
                                                  meta_format):
    vd, ws = _multi_doc(tmp_path, meta_format)
    fake = _HostFakeRun(["h_a", "h_b"])
    monkeypatch.setattr(LX.subprocess, "run", fake)
    hdir = tmp_path / "hidden_ev"
    rep = LX.run_verifier_container(verifier_dir=vd, workspace_dir=ws,
                                    image="fixture/image:1",
                                    host_run_evidence_dir=hdir)
    assert rep["accepted"] is True, rep
    assert len(fake.calls) == 3
    hr = rep["host_run"]
    assert len(hr["runs"]) == 2 and hr["rc"] == 0
    assert hr["expected_rels"] == ["runs/h_a", "runs/h_b"]
    assert [r["case_id"] for r in hr["runs"]] == ["h_a", "h_b"]
    assert fake.mounted["h_a"]["seed"] == 11 and fake.mounted["h_b"]["seed"] == 22
    for cid in ("h_a", "h_b"):
        assert (hdir / cid / "traj.jsonl").is_file()
    joined = " ".join(" ".join(c) for c in fake.calls[:2])
    assert "--case h_a" in joined and "--case h_b" in joined


def test_host_run_multi_case_second_output_missing_rejected(tmp_path,
                                                             monkeypatch):
    vd, ws = _multi_doc(tmp_path, "runs")
    fake = _HostFakeRun(["h_a"])
    monkeypatch.setattr(LX.subprocess, "run", fake)
    rep = LX.run_verifier_container(verifier_dir=vd, workspace_dir=ws,
                                    image="fixture/image:1")
    assert rep["accepted"] is False
    assert rep["verifier_error"] == "host_run_output_missing"
    assert rep["case_id"] == "h_b"
    assert len(fake.calls) == 2  # 两个 host run；未跑 verify


def test_host_run_multi_case_missing_case_state_rejected(tmp_path,
                                                         monkeypatch):
    vd, ws = _multi_doc(tmp_path, "runs")
    hp = vd / "hidden_inputs.json"
    doc = json.loads(hp.read_text())
    doc["host_run_protocol"]["runs"].append(
        {"case_id": "h_missing", "run_dir_rel": "runs/h_missing"})
    hp.write_text(json.dumps(doc), encoding="utf-8")
    fake = _HostFakeRun(["h_a", "h_b"])
    monkeypatch.setattr(LX.subprocess, "run", fake)
    rep = LX.run_verifier_container(verifier_dir=vd, workspace_dir=ws,
                                    image="fixture/image:1")
    assert rep["accepted"] is False
    assert rep["verifier_error"] == "host_run_hidden_state_missing"
    assert len(fake.calls) == 0


def test_host_run_multi_case_unresolved_variants_rejected(tmp_path,
                                                           monkeypatch):
    # command 未解析占位符 → 拒（不执行任何容器）
    vd, ws = _multi_doc(tmp_path / "cmd", "runs")
    hp = vd / "hidden_inputs.json"
    doc = json.loads(hp.read_text())
    doc["host_run_protocol"]["command"] = "echo <unknown_placeholder>"
    hp.write_text(json.dumps(doc), encoding="utf-8")
    fake = _HostFakeRun([])
    monkeypatch.setattr(LX.subprocess, "run", fake)
    rep = LX.run_verifier_container(verifier_dir=vd, workspace_dir=ws,
                                    image="fixture/image:1")
    assert rep["accepted"] is False
    assert rep["verifier_error"] == "host_run_unresolved_placeholder"
    assert len(fake.calls) == 0
    # expected_rel 未解析占位符 → 拒（不执行）
    vd2, ws2 = _multi_doc(tmp_path / "exp", "runs")
    hp2 = vd2 / "hidden_inputs.json"
    doc2 = json.loads(hp2.read_text())
    doc2["host_run_protocol"]["expected_hidden_run_dir_rel"] = "runs/<bad_tok>"
    hp2.write_text(json.dumps(doc2), encoding="utf-8")
    fake2 = _HostFakeRun([])
    monkeypatch.setattr(LX.subprocess, "run", fake2)
    rep2 = LX.run_verifier_container(verifier_dir=vd2, workspace_dir=ws2,
                                     image="fixture/image:1")
    assert rep2["accepted"] is False
    assert rep2["verifier_error"] == "host_run_expected_dir_unresolved"
    assert len(fake2.calls) == 0


def _design_dir(tmp_path, hidden, source_files=None):
    dout = tmp_path / "design_out"
    (dout / "controls" / "positive").mkdir(parents=True, exist_ok=True)
    (dout / "controls" / "fake").mkdir(parents=True, exist_ok=True)
    (dout / "controls" / "boundary").mkdir(parents=True, exist_ok=True)
    (dout / "verify.py").write_text("print('{}')\n", encoding="utf-8")
    controls = [
        {"kind": "positive", "workspace": "controls/positive",
         "expected_accepted": True},
        {"kind": "fake_success", "workspace": "controls/fake",
         "expected_accepted": False},
        {"kind": "boundary_error", "workspace": "controls/boundary",
         "expected_accepted": False},
    ]
    (dout / "controls" / "controls.json").write_text(
        json.dumps(controls), encoding="utf-8")
    for name, obj in (source_files or {}).items():
        (dout / name).write_text(json.dumps(obj), encoding="utf-8")
    plan = {"schema": "simpraxis.product.l3_acceptance_design.v1",
            "task_id": "T1", "summary": "s",
            "public_contract": {"requirements": ["r"],
                                "episode_plan": {"no_episodes": True,
                                                 "reason": "fixture"}},
            "criteria": [{"id": "c"}], "hidden_inputs": hidden,
            "verifier_entry": "verify.py",
            "controls_manifest": "controls/controls.json"}
    (dout / "acceptance_design.json").write_text(
        json.dumps(plan), encoding="utf-8")
    return dout


def test_design_hidden_inputs_inline_and_pointer_resolution(tmp_path):
    actual = {"hidden_initial_state": {"cases": {"h1": {"x": 1}}},
              "hidden_case": {"case_id": "h1"},
              "host_run_protocol": {"command": "python tools/run.py"}}
    dout = _design_dir(tmp_path / "inline", dict(actual))
    plan, _meta = LS.LiveProductionService._design_schema_checks(
        None, "T1", dout)
    assert plan["hidden_inputs"] == actual
    # pointer：只写 source_file 元数据，解析 design_out 下真实对象
    stub = {"held_by_host": True, "source_file": "hidden_inputs.json",
            "contains": ["hidden_initial_state.cases"],
            "delivered_to_solver": False}
    dout2 = _design_dir(tmp_path / "pointer", stub,
                        source_files={"hidden_inputs.json": actual})
    plan2, _ = LS.LiveProductionService._design_schema_checks(None, "T1", dout2)
    assert plan2["hidden_inputs"] == actual


def test_design_hidden_inputs_pointer_fail_closed(tmp_path):
    stub = {"source_file": "hidden_inputs.json"}
    for case, code in [
        ("missing", "DESIGN_HIDDEN_INPUTS_MISSING"),
        ("empty_json", "DESIGN_HIDDEN_INPUTS_INVALID"),
        ("bad_json", "DESIGN_HIDDEN_INPUTS_INVALID"),
        ("empty_obj", "DESIGN_HIDDEN_INPUTS_INVALID"),
        ("traversal", "DESIGN_HIDDEN_INPUTS_INVALID"),
        ("absolute", "DESIGN_HIDDEN_INPUTS_INVALID"),
        ("symlink", "DESIGN_HIDDEN_INPUTS_INVALID"),
    ]:
        base = tmp_path / case
        dout = _design_dir(base, dict(stub))
        if case == "empty_json":
            (dout / "hidden_inputs.json").write_text("", encoding="utf-8")
        elif case == "bad_json":
            (dout / "hidden_inputs.json").write_text("{bad", encoding="utf-8")
        elif case == "empty_obj":
            (dout / "hidden_inputs.json").write_text("{}", encoding="utf-8")
        elif case == "traversal":
            (base / "secret.json").write_text('{"x":1}', encoding="utf-8")
            plan = json.loads((dout / "acceptance_design.json").read_text())
            plan["hidden_inputs"] = {"source_file": "../secret.json"}
            (dout / "acceptance_design.json").write_text(json.dumps(plan))
        elif case == "absolute":
            plan = json.loads((dout / "acceptance_design.json").read_text())
            plan["hidden_inputs"] = {"source_file": str(base / "secret.json")}
            (dout / "acceptance_design.json").write_text(json.dumps(plan))
        elif case == "symlink":
            (base / "real.json").write_text('{"x":1}', encoding="utf-8")
            (dout / "hidden_inputs.json").symlink_to(base / "real.json")
        with pytest.raises(ProductError) as ei:
            LS.LiveProductionService._design_schema_checks(None, "T1", dout)
        assert ei.value.code == code, (case, ei.value.code, ei.value.detail)
    # 仅元数据 stub（无 source_file、无真实隐藏键）拒绝
    dout = _design_dir(tmp_path / "stub", {"contains": [], "held_by_host": True})
    with pytest.raises(ProductError) as ei:
        LS.LiveProductionService._design_schema_checks(None, "T1", dout)
    assert ei.value.code == "DESIGN_HIDDEN_INPUTS_INVALID"


def test_freeze_design_pointer_writes_real_hidden_and_hash(tmp_path,
                                                            monkeypatch):
    svc, _cfg, _store, task = _service(tmp_path)
    actual = {"hidden_initial_state": {"cases": {"h1": {"x": 2}}},
              "hidden_case": {"case_id": "h1"},
              "host_run_protocol": {"command": "python tools/run.py"}}
    stub = {"held_by_host": True, "source_file": "hidden_inputs.json"}
    dout = _design_dir(tmp_path / "ptr", stub,
                       source_files={"hidden_inputs.json": actual})
    plan, _ = svc._design_schema_checks(task["task_id"], dout)
    assert plan["hidden_inputs"] == actual

    calls = []

    class _FakeR:
        pass

    def fake_vc(*, verifier_dir, workspace_dir, **kw):
        calls.append(str(workspace_dir))
        return {"accepted": "positive" in str(workspace_dir),
                "verdict": "success" if "positive" in str(workspace_dir)
                else "negative", "checks": []}

    monkeypatch.setattr(LS, "run_verifier_container", fake_vc)
    freeze = svc._freeze_design(task["task_id"], {}, dout, plan)
    assert freeze["controls_passed"] is True
    fdir = svc.store.task_path(task["task_id"], "state", "l3_frozen")
    vdir = fdir / "verifier"
    frozen_hidden = json.loads((vdir / "hidden_inputs.json").read_text())
    assert frozen_hidden == actual
    assert freeze["hidden_inputs_sha256"] == LS._sha_text(LS._canon(actual))
    assert freeze["hidden_inputs_sha256"] != LS._sha_text(LS._canon(stub))
