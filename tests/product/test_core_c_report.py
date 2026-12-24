"""C 批 C3：报告/证据检查读 live_result、限定语、真实结果卡/签收卡与绑定。"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest

from orchestrator.product import delivery_format as DF
from orchestrator.product import delivery_host as DH
from orchestrator.product import evidence_check as EC
from orchestrator.product import live_cards as LC
from orchestrator.product import live_service as LS
from orchestrator.product import report_render as RR
from orchestrator.product.config import ProductConfig
from orchestrator.product.feishu_live import PRODUCT_MARKER, CallbackStore
from orchestrator.product.task_store import TaskStore


def _cfg(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    b1 = tmp_path / "b1.txt"
    b1.write_text("Track 1: tools\n1. mujoco\nmu\n", encoding="utf-8")
    b2 = tmp_path / "b2.txt"
    b2.write_text("Track 2: q\n1. q\n", encoding="utf-8")
    return ProductConfig(
        root=tmp_path / "prod", track1_bank=b1, track2_bank=b2,
        run_mode="production", human_approver_id="human:owner",
        external_contact_scope=["provider only"], max_sessions=4,
        max_repair_rounds=2, max_active_seconds=5400, min_free_bytes=1,
        extra={"data_root": str(tmp_path / "data"),
               "kb_root": str(tmp_path / "kb"),
               "data_product_root": str(tmp_path / "data" / "product")})


class _GW:
    def __init__(self, cfg, cstore):
        self.cfg, self.cstore, self.cards = cfg, cstore, []

    def send_product_card(self, card, **kw):
        msg = "om-" + str(len(self.cards))
        self.cstore.register_card(
            card_key=kw["card_key"], card_kind=kw["card_kind"],
            task_id=kw["task_id"], card_version=kw["card_version"],
            recipient=self.cfg.human_approver_id, sent_at_ms=1,
            expires_at_ms=kw["expires_at_ms"],
            expected=dict(kw.get("expected") or {}), card=card,
            message_id=msg, open_chat_id="oc", schema_name="2.0")
        self.cards.append({"card_key": kw["card_key"], "message_id": msg,
                           "expected": dict(kw.get("expected") or {}),
                           "card": card, "task_id": kw["task_id"],
                           "card_kind": kw["card_kind"]})
        return {"message_id": msg, "chat_id": "oc", "schema": "2.0"}

    def upload_image_file(self, path):
        return "img-key"

    def send_video_native(self, *a, **kw):
        return {"ok": True}


def _delivered_task(tmp_path, cfg, doc):
    store = TaskStore(cfg.root)
    task, _ = store.create_task(
        submission_key="k-" + str(time.time_ns()), statement="签收绑定测试",
        track=1, question_no=1, toolchain="mujoco", title="t",
        question_snapshot=None, budget=cfg.budget_dict,
        environment={"mode": "production", "run_mode": "production"},
        external_contact_scope=["provider only"], media_scope=["report"])
    tid = task["task_id"]
    store.confirm_task(tid)
    store.queue_task(tid)
    slot = store.acquire_execution_slot(tid, "w", 60)
    store.fenced_publish(tid, "w", int(slot["lease_generation"]), doc,
                         "success")
    return store, tid


def _seed_kb(tmp_path):
    from orchestrator.product.writer_core import (
        ProductionWriterAdapter, candidate_summary_digest)
    data = tmp_path / "data"
    prod = data / "product"
    prod.mkdir(parents=True, exist_ok=True)
    kb = tmp_path / "kb"
    ad = ProductionWriterAdapter(str(prod), private_kb_root=str(data),
                                 kb_source=str(kb))
    seed = {"id": "S1", "title": "seed", "problem": "p", "approach": "a",
            "applicable_conditions": "c", "failed_attempts": "无",
            "limitations": "l", "content": "# seed\n\nseed_unique\n",
            "entry": None, "files": [],
            "candidate_version_digest": "a" * 64}
    ad.deliver(seed, {
        "schema": "simpraxis.product.kb_approval.v1",
        "kb_state": "已签收，待入库", "candidate_digest": "a" * 64,
        "target_scope": "private_kb", "approver_id": "human:owner",
        "decision_id": "seed-cb",
        "signoff_receipt": {
            "schema": "simpraxis.product.signoff_receipt.v1",
            "decision_id": "seed-cb", "approver_id": "human:owner",
            "candidate_digest": "a" * 64,
            "candidate_summary_digest": candidate_summary_digest(seed),
            "purpose": "private_kb_signoff",
            "visibility_scope": "private"}})


def _click_signoff(cstore, cfg, card, cb_id):
    exp = card["expected"]
    out = cstore.handle_callback(
        {"product": PRODUCT_MARKER, "card_kind": "t6_item",
         "task_id": card["task_id"], "card_version": 1,
         "candidate_id": exp["candidate_id"],
         "candidate_version_digest": exp["candidate_version_digest"],
         "action": "approve_kb_item", "callback_id": cb_id,
         "expires_at_ms": 10**15},
        "", cfg.human_approver_id, card["message_id"], "oc",
        expected_operator=cfg.human_approver_id, now_ms=2000)
    assert out["ok"], out


def _poll_fenced(svc, store, tid, **kw):
    """测试专用：签发 fresh delivery fence 后调用 poll_signoff，结束后释放。"""
    owner = "test-delivery-fence"
    leased = store.acquire_delivery_fence(tid, owner, 60)
    assert leased is not None, "test delivery fence acquisition failed"
    gen = int(leased["lease_generation"])
    try:
        return svc.poll_signoff(tid, fence=("delivery", owner, gen), **kw)
    finally:
        store.release_delivery_fence(tid, owner, gen)


def _revision_signoff_flow(tmp_path, monkeypatch, *, complete_v1):
    from tests.product import test_core_c_protocol as PC
    monkeypatch.setattr(LS.LiveProductionService, "notify_result",
                        lambda self, tid: {"sent": False})
    cfg = PC._cfg(tmp_path, max_repair_rounds=1, max_sessions=4)
    _seed_kb(tmp_path)
    contract = {**PC.CONTRACT, "signoff_required": True}
    store = TaskStore(cfg.root)
    tid = PC._new_task(store, cfg, "签收版本返工", contract=contract)
    PC._prefreeze(store, tid)
    ev = tmp_path / "ev"
    ev.mkdir(exist_ok=True)
    cstore = CallbackStore(tmp_path / "cb.sqlite")
    gw = _GW(cfg, cstore)

    def sess(spec, c):
        ws = Path(spec.workspace)
        PC._write_solve_ws(ws)
        if spec.phase == "solve-2":
            sp = ws / "result_summary.json"
            d = json.loads(sp.read_text(encoding="utf-8"))
            d["candidates"][0]["content"] = "body-v2"
            sp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        return PC._ok_result(spec)

    def verify(**kw):
        return {"accepted": True, "verdict": "success", "checks": [], "rc": 0}

    PC._wire(monkeypatch, sess, verify)
    monkeypatch.setattr(LC, "open_card_channel", lambda d: (gw, cstore))
    monkeypatch.setattr(LS.LiveProductionService, "notify_result",
                        lambda self, tid: {"sent": False})
    svc = PC._service(cfg, contract)
    out1 = svc.run(tid)
    assert out1["status"] == "accepted_signoff_pending", out1
    t6 = [c for c in gw.cards if c["card_kind"] == "t6_item"]
    assert len(t6) == 1
    card_v1 = t6[0]
    d1 = card_v1["expected"]["candidate_version_digest"]
    mp = store.task_path(tid, "evidence", "signoff_cards.json")
    map_v1 = json.loads(mp.read_text(encoding="utf-8"))["C1"]
    assert map_v1["candidate_version_digest"] == d1
    assert d1[:16] in map_v1["card_task_id"]
    versions_dir = tmp_path / "data" / "product" / "versions"
    if complete_v1:
        _click_signoff(cstore, cfg, card_v1, "click-v1")
        r1 = _poll_fenced(svc, store, tid, timeout_s=0)
        assert r1["status"] == "accepted_signoff_done", r1
        assert sorted(p.name for p in versions_dir.iterdir()) == \
            ["v0001", "v0002"]
        b1 = r1["kb_write"]["backup"]
        assert b1["verified_restorable"] is True and "reused" not in b1
    else:
        assert sorted(p.name for p in versions_dir.iterdir()) == ["v0001"]
    version_names = sorted(p.name for p in versions_dir.iterdir())
    snap = {str(p.relative_to(versions_dir)): p.read_bytes()
            for p in versions_dir.rglob("*") if p.is_file()}
    # revision → 新结果 v2
    rev = LS.open_task_revision(cfg, tid, evidence_root=ev, reason="rev2")
    assert rev["prior_result_status"] == "success"
    svc2 = PC._service(cfg, contract)
    out2 = svc2.run(tid)
    assert out2["status"] == "accepted_signoff_pending", out2
    t6_2 = [c for c in gw.cards if c["card_kind"] == "t6_item"]
    assert len(t6_2) == 2, "revision 后必须发新一轮签收卡"
    card_v2 = t6_2[-1]
    d2 = card_v2["expected"]["candidate_version_digest"]
    assert d2 != d1
    map_v2 = json.loads(mp.read_text(encoding="utf-8"))["C1"]
    assert map_v2["candidate_version_digest"] == d2
    assert map_v2["card_task_id"] != map_v1["card_task_id"]
    assert d2[:16] in map_v2["card_task_id"]
    arch = store.task_path(tid, "state", "signoff_archives")
    archs = sorted(arch.glob("signoff_state_archive_*.json"))
    assert len(archs) == 1
    old_state = json.loads(archs[0].read_text(encoding="utf-8"))["state"]
    assert old_state["candidate_digests"]["C1"] == d1
    # 旧 v1 卡点击（无论已记录还是新到）对 v2 无效
    if not complete_v1:
        _click_signoff(cstore, cfg, card_v1, "late-v1-click")
    r_old = _poll_fenced(svc2, store, tid, timeout_s=0)
    assert r_old["status"] == "waiting_signoff_callback", r_old
    assert sorted(p.name for p in versions_dir.iterdir()) == version_names
    # v2 点击写入一次；旧版本字节不动
    _click_signoff(cstore, cfg, card_v2, "click-v2")
    r2 = _poll_fenced(svc2, store, tid, timeout_s=0)
    assert r2["status"] == "accepted_signoff_done", r2
    assert "error" not in r2["kb_write"], r2["kb_write"]
    new_names = sorted(p.name for p in versions_dir.iterdir())
    assert len(new_names) == len(version_names) + 1
    for name, raw in snap.items():
        assert (versions_dir / name).read_bytes() == raw
    # 重复轮询不重写
    r3 = _poll_fenced(svc2, store, tid, timeout_s=0)
    assert r3["status"] == "signoff_completed" and r3["already"] is True
    assert sorted(p.name for p in versions_dir.iterdir()) == new_names


def test_c_signoff_revision_completed_v1_new_card_old_click_ignored(
        tmp_path, monkeypatch):
    _revision_signoff_flow(tmp_path, monkeypatch, complete_v1=True)


def test_c_signoff_revision_pending_v1_new_card_old_click_ignored(
        tmp_path, monkeypatch):
    _revision_signoff_flow(tmp_path, monkeypatch, complete_v1=False)

PLAN = {"no_episodes": False,
        "conditions": [{"key": {"mass_level": "light"}, "n_main": 1}],
        "required_measurements": [{"name": "distance_m", "unit": "m"}]}


def _mk_doc(tmp_path, *, comparison, components, solver_comparison=None,
            solver_components=None, host_runs=None, proof_goal_min="paper_claim",
            candidate_content="body"):
    ws = tmp_path / "ws"
    (ws / "records").mkdir(parents=True, exist_ok=True)
    rec = {"episode_id": "e1", "condition": {"mass_level": "light"},
           "outcome": "success",
           "measurements": [{"name": "distance_m", "value": 0.1,
                             "unit": "m", "source": "sim"}],
           "media": [], "sampled_at": "2026-12-23T00:00:00Z"}
    (ws / "records" / "episodes.jsonl").write_text(json.dumps(rec) + "\n",
                                                   encoding="utf-8")
    claim = {"id": "c1", "statement": "复现结果", "proof_goal": "paper_claim",
             "work": ["implementation"], "source": "",
             "components": solver_components or [{"name": "policy",
                                                  "origin": "independent"}],
             "comparison": solver_comparison or {"data": "same",
                                                 "metric": "same",
                                                 "budget": "same"},
             "evidence": ["media/a.png"]}
    cand = {"id": "C1", "title": "候选", "problem": "p", "approach": "a",
            "applicable_conditions": "c", "failed_attempts": "f",
            "limitations": "l", "content": candidate_content}
    summ = {"schema": DF.RESULT_SUMMARY_SCHEMA_V2, "answer": "合成结论",
            "limits": [], "unknowns": [], "rerun_entry": "python run",
            "media": [], "candidates": [cand], "kb_usage": [],
            "claims": [claim]}
    (ws / "result_summary.json").write_text(json.dumps(summ, ensure_ascii=False),
                                            encoding="utf-8")
    body = {"requirements": ["r"], "episode_plan": PLAN,
            "claim_baseline": {"comparison": comparison,
                               "components": components},
            "proof_goal_min": proof_goal_min}
    agg = DH.build_aggregate(ws, task_id="t1", public_contract=body,
                             host_runs=host_runs, require_candidates=False)
    assert not [x for x in agg["issues"] if x["class"] == "format"], agg["issues"]
    qres = DH.qualify_claims(summ["claims"], proof_goal_min=proof_goal_min,
                             baseline=body["claim_baseline"], aggregate=agg)
    qual = qres["text"]
    cands = DH.qualify_candidates([
        {"id": cand["id"], "kind": "doc", "title": cand["title"],
         "problem": "p", "approach": "a", "applicable_conditions": "c",
         "failed_attempts": "f", "limitations": "l", "content": candidate_content,
         "entry": "", "files": [], "evidence_refs": [],
         "candidate_version_digest": ""}], qual)
    task_dir = tmp_path / "task"
    (task_dir / "evidence" / "media").mkdir(parents=True, exist_ok=True)
    media_bytes = b"\x89PNG\r\n\x1a\nframe"
    mp = task_dir / "evidence" / "media" / "a.png"
    mp.write_bytes(media_bytes)
    doc = {
        "schema": "simpraxis.product.live_result.v1", "task_id": "t1",
        "delivery_format_version": 2, "status": "accepted",
        "answer": "合成结论", "headline": "合成结论",
        "limits": ["n=3 小样本"], "unknowns": [], "rerun_entry": "python run",
        "qualification": qual, "claims": qres["claims"],
        "allowed_reproduction_claim": bool(
            qres["allowed_reproduction_claim"]),
        "qualification_tags": qres["tags"],
        "candidates": cands,
        "media": [{"id": "ev-media", "kind": "image",
                   "source_rel": "media/a.png",
                   "evidence_rel": "evidence/media/a.png",
                   "path": str(mp), "bytes": len(media_bytes),
                   "sha256": hashlib.sha256(media_bytes).hexdigest(),
                   "caption": "合成图", "what_it_shows": "帧"}],
        "aggregate_summary": {k: agg.get(k) for k in (
            "schema", "n_episodes_total", "conditions", "denominators")},
        "signoff": {"required": True, "status": "pending"}}
    return doc, task_dir, qres


def _same_cmp():
    return {"data": "same", "metric": "same", "budget": "same"}


def test_c_qualification_four_controls_and_artifacts_verbatim(tmp_path, monkeypatch):
    # a) 同分不同分布（comparison data=different）不得称复现
    da, _, _ = _mk_doc(tmp_path / "a",
                       comparison={"data": "different", "metric": "same",
                                   "budget": "same"},
                       components=[{"name": "policy", "origin": "upstream"}],
                       solver_comparison={"data": "same", "metric": "same",
                                          "budget": "same"},
                       solver_components=[{"name": "policy",
                                           "origin": "upstream"}])
    assert "对照条件不一致" in da["qualification"]
    assert "不构成复现" in da["qualification"]
    assert "可复现该项结果" not in da["qualification"]
    assert da["allowed_reproduction_claim"] is False
    # b) 独立实现+对照全 same+宿主复跑一致 → 可称并写明不等于源码
    rec = {"episode_id": "r1", "condition": {"mass_level": "light"},
           "outcome": "success", "measurements": [], "media": [],
           "sampled_at": "2026-12-23T00:00:00Z", "rerun_of": "e1"}
    db, task_dir, qb = _mk_doc(
        tmp_path / "b", comparison=_same_cmp(),
        components=[{"name": "policy", "origin": "independent"}],
        solver_components=[{"name": "policy", "origin": "independent"}],
        host_runs=[{"role": "independent_rerun", "records": [rec]}])
    assert "以独立实现复现了该项结果" in db["qualification"]
    assert "不等于恢复作者源码" in db["qualification"]
    assert db["allowed_reproduction_claim"] is True
    # c) solver 把 baseline different 报成 same 无效（宿主取较差）
    dc, _, qc = _mk_doc(
        tmp_path / "c", comparison={"data": "different", "metric": "same",
                                    "budget": "same"},
        components=[{"name": "policy", "origin": "upstream"}],
        solver_comparison=_same_cmp(),
        solver_components=[{"name": "policy", "origin": "upstream"}])
    eff = dc["claims"][0]["effective"]
    assert eff["comparison"]["data"] == "different"
    assert dc["qualification"] == da["qualification"]
    assert dc["allowed_reproduction_claim"] is False
    assert qc["warnings"]
    # d) 无宿主复跑不得写“独立复跑一致”
    dd, _, _ = _mk_doc(
        tmp_path / "d", comparison=_same_cmp(),
        components=[{"name": "policy", "origin": "independent"}],
        solver_components=[{"name": "policy", "origin": "independent"}])
    assert "独立复跑一致" not in dd["qualification"]
    assert "以独立实现复现了该项结果" not in dd["qualification"]
    assert "独立复跑未验证或不一致" in dd["qualification"]
    assert "不宣称复现" in dd["qualification"]
    # 报告 / 真实结果卡 / 签收卡候选三处逐字相同
    qual = db["qualification"]
    rr = RR.write_report(db, task_dir=task_dir,
                         out_path=task_dir / "result" / "report.html")
    report_html = Path(rr["report_path"]).read_text(encoding="utf-8")
    assert qual in report_html
    cstore = CallbackStore(tmp_path / "cb.sqlite")
    gw = _GW(_cfg(tmp_path / "cb"), cstore)
    task = {"task_id": "t1", "version": 1, "statement": "合成"}
    LC.send_result_card(gw=gw, cstore=cstore, task=task, result_doc=db,
                        image_paths=[], evidence_dir=task_dir / "evidence")
    result_card_text = json.dumps(gw.cards[-1]["card"], ensure_ascii=False)
    assert qual in result_card_text
    gw2 = _GW(_cfg(tmp_path / "cb2"), CallbackStore(tmp_path / "cb2.sqlite"))
    monkeypatch.setattr(LC, "open_card_channel", lambda d: (gw2, gw2.cstore))
    LC.send_signoff_cards_and_wait(
        task=task, candidates=db["candidates"],
        evidence_dir=task_dir / "evidence", timeout_s=0)
    sign_text = json.dumps(gw2.cards[-1]["card"], ensure_ascii=False)
    assert qual in sign_text
    assert db["candidates"][0]["qualification"] == qual
    assert db["candidates"][0]["candidate_version_digest"] == \
        DH.candidate_version_digest(db["candidates"][0])


def test_c_qualification_digest_changes_after_qualification(tmp_path):
    _, _, q1 = _mk_doc(tmp_path / "q1", comparison=_same_cmp(),
                       components=[{"name": "p", "origin": "upstream"}],
                       solver_components=[{"name": "p", "origin": "upstream"}])
    doc2, _, _ = _mk_doc(tmp_path / "q2", comparison=_same_cmp(),
                         components=[{"name": "p", "origin": "independent"}],
                         solver_components=[{"name": "p", "origin": "upstream"}])
    assert doc2["qualification"] != q1["text"]
    # 同内容不同限定语 → 不同候选摘要（限定语在摘要之后计算）
    c1 = DH.qualify_candidates([{"id": "C1", "kind": "doc",
                                 "title": "t", "problem": "p",
                                 "approach": "a", "applicable_conditions": "c",
                                 "failed_attempts": "f", "limitations": "l",
                                 "content": "body", "entry": "", "files": []}],
                               "限定A")[0]
    c2 = DH.qualify_candidates([c1], "限定B")[0]
    assert c1["candidate_version_digest"] != c2["candidate_version_digest"]


def test_c_report_evidence_states_tamper_escape_sanitize(tmp_path):
    doc, task_dir, _ = _mk_doc(tmp_path, comparison=_same_cmp(),
                               components=[{"name": "p", "origin": "upstream"}],
                               solver_components=[{"name": "p",
                                                   "origin": "upstream"}])
    out = task_dir / "result" / "report.html"
    rr = RR.write_report(doc, task_dir=task_dir, out_path=out,
                         extra_terms=("/secret-root",))
    html = out.read_text(encoding="utf-8")
    assert rr["evidence_ok"] is True and rr["downgraded"] is False
    assert 'id="first-screen"' in html
    assert "max-width:100%" in html and "overflow-x:hidden" in html
    assert 'loading="lazy"' in html and "结论限定" not in html
    assert doc["qualification"] in html
    assert rr["candidates"][0]["status"] == EC.STATUS_VERIFIED
    # 每项媒体被删：缺证、降级、不得标已验证、不显示为正面图
    mp = task_dir / "evidence" / "media" / "a.png"
    orig = mp.read_bytes()
    mp.unlink()
    rep = EC.verify_live_result(doc, task_dir)
    assert rep.ok is False and rep.downgraded is True
    assert "ev-media" in rep.missing_ids
    html2 = RR.render_report(doc, rep)
    assert "缺证" in html2 and "已验证" not in html2
    assert "不作为正面证据" in html2
    # 恢复后改坏内容：摘要不符
    mp.write_bytes(b"tampered")
    rep2 = EC.verify_live_result(doc, task_dir)
    assert "ev-media" in rep2.mismatch_ids
    disp = EC.verdict_display(doc, rep2)
    assert disp["downgraded"] is True and disp["label"] == EC.DOWNGRADED_LABEL
    assert "已验证" not in disp["label"]
    assert "摘要不符" in disp["notice"]
    # 绝对路径/越界 → 缺证（路径越界）
    bad = dict(doc, media=[dict(doc["media"][0], evidence_rel="../outside.png")])
    rep3 = EC.verify_live_result(bad, task_dir)
    assert rep3.by_id()["ev-media"].status == EC.STATUS_MISSING
    assert rep3.by_id()["ev-media"].detail.startswith("路径越界")
    # 候选限定语/摘要/内联文件改坏 → 候选摘要不符
    mp.write_bytes(orig)
    badc = json.loads(json.dumps(doc))
    badc["candidates"][0]["qualification"] = "旧限定语"
    cc = EC.check_candidates(badc, EC.verify_live_result(doc, task_dir))
    assert cc[0].status == EC.STATUS_MISMATCH
    badf = json.loads(json.dumps(doc))
    badf["candidates"][0]["files"] = [
        {"relpath": "x.py", "text": "tampered", "sha256": "0" * 64}]
    cc2 = EC.check_candidates(badf, EC.verify_live_result(doc, task_dir))
    assert cc2[0].status == EC.STATUS_MISMATCH
    # 脱敏外发版去掉主机/秘密路径，保留 digest，计数审计
    doc_s = json.loads(json.dumps(doc))
    doc_s["answer"] = "见 /mnt/artifacts/secret-root/profile and /home/vipuser/x"
    rs = RR.write_report(doc_s, task_dir=task_dir, out_path=out,
                         extra_terms=("/secret-root",))
    local_html = out.read_text(encoding="utf-8")
    ext_html = Path(rs["external_path"]).read_text(encoding="utf-8")
    assert "/mnt/artifacts/secret-root" in local_html
    assert "/mnt/artifacts" not in ext_html
    assert "/home/vipuser" not in ext_html
    assert "secret-root" not in ext_html
    assert "已脱敏" in ext_html and rs["sanitized_count"] > 0
    assert rs["result_digest"] in ext_html
    # 零网络零飞书：渲染不触网不发卡
    class _Boom:
        def __call__(self, *a, **kw):
            raise AssertionError("network used")
    import socket
    import urllib.request
    old_sock = socket.socket
    old_url = urllib.request.urlopen
    socket.socket = _Boom()
    urllib.request.urlopen = _Boom()
    try:
        RR.write_report(doc, task_dir=task_dir, out_path=out)
    finally:
        socket.socket = old_sock
        urllib.request.urlopen = old_url
    assert not hasattr(RR, "send_product_card")


def test_c_freeze_interface_sample_has_nonempty_claims_and_baseline(tmp_path):
    body = {"episode_plan": PLAN,
            "proof_goal_min": "paper_claim",
            "claim_baseline": {
                "comparison": {"data": "same", "metric": "same",
                               "budget": "same"},
                "components": [{"name": "policy", "origin": "independent"}]}}
    ws = tmp_path / "sample"
    info = DH.build_interface_sample(ws, body)
    summary = json.loads((ws / "result_summary.json").read_text(
        encoding="utf-8"))
    assert summary["claims"], "接口样例 claims 非空"
    c = summary["claims"][0]
    assert c["proof_goal"] == "paper_claim"
    assert c["components"] == [{"name": "policy", "origin": "independent"}]
    assert c["comparison"] == {"data": "same", "metric": "same",
                               "budget": "same"}
    assert info["n_episodes"] == 1


def test_c_live_service_qualification_candidate_digest_and_report(
        tmp_path, monkeypatch):
    from tests.product import test_core_c_protocol as PC
    monkeypatch.setattr(LS, "run_verifier_container",
                        lambda **kw: {"accepted": True, "verdict": "success",
                                      "checks": [], "rc": 0})
    cfg = PC._cfg(tmp_path, max_repair_rounds=1, max_sessions=3)
    contract = {**PC.CONTRACT, "proof_goal_min": "paper_claim"}
    store = TaskStore(cfg.root)
    tid = PC._new_task(store, cfg, "复现合成任务", contract=contract)
    PC._prefreeze(store, tid)
    fc = store.task_path(tid, "state", "l3_frozen") / "public_contract.json"
    fc.write_text(json.dumps({
        "schema": "simpraxis.product.public_contract.v1", "task_id": tid,
        "public_contract": {
            "requirements": ["r"], "episode_plan": PLAN,
            "claim_baseline": {
                "comparison": {"data": "different", "metric": "same",
                               "budget": "same"},
                "components": [{"name": "policy", "origin": "independent"}]}},
        "criteria": []}), encoding="utf-8")

    def sess(spec, calls):
        PC._write_solve_ws(spec.workspace)
        sp = Path(spec.workspace) / "result_summary.json"
        s = json.loads(sp.read_text(encoding="utf-8"))
        s["claims"] = [{
            "id": "c1", "statement": "复现", "proof_goal": "paper_claim",
            "work": ["implementation"], "source": "",
            "components": [{"name": "policy", "origin": "independent"}],
            "comparison": {"data": "same", "metric": "same",
                           "budget": "same"}, "evidence": []}]
        sp.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
        return PC._ok_result(spec)

    PC._wire(monkeypatch, sess,
             lambda **kw: {"accepted": True, "verdict": "success",
                           "checks": [], "rc": 0})
    out = PC._service(cfg, contract).run(tid)
    assert out["status"] == "accepted", out
    doc = store.read_result(tid)
    qual = doc["qualification"]
    assert "对照条件不一致" in qual and "不构成复现" in qual
    assert doc["allowed_reproduction_claim"] is False
    cand = doc["candidates"][0]
    assert cand["qualification"] == qual
    assert cand["candidate_version_digest"] == \
        DH.candidate_version_digest(cand)
    rpath = store.task_path(tid, "result", "report.html")
    assert rpath.is_file()
    html = rpath.read_text(encoding="utf-8")
    assert qual in html and doc["answer"] in html


def test_c_publish_report_failure_tolerant_and_cli_report(
        tmp_path, monkeypatch, capsys):
    from tests.product import test_core_c_protocol as PC
    from orchestrator.product import cli as CLI
    cfg = PC._cfg(tmp_path, max_repair_rounds=1, max_sessions=3)
    store = TaskStore(cfg.root)
    tid = PC._new_task(store, cfg, "报告失败补生成")
    PC._prefreeze(store, tid)
    PC._wire(monkeypatch, lambda spec, c: PC._write_solve_ws(spec.workspace)
             and PC._ok_result(spec),
             lambda **kw: {"accepted": True, "verdict": "success",
                           "checks": [], "rc": 0})
    real_write = RR.write_report
    monkeypatch.setattr(RR, "write_report",
                        lambda *a, **kw: (_ for _ in ()).throw(
                            RuntimeError("render boom")))
    out = PC._service(cfg).run(tid)
    assert out["status"] == "accepted", out
    doc = store.read_result(tid)
    assert doc["status"] == "accepted"
    assert not store.task_path(tid, "result", "report.html").exists()
    errp = store.task_path(tid, "evidence", "report_error.json")
    assert errp.is_file() and "render boom" in errp.read_text(encoding="utf-8")
    assert any(e["kind"] == "report_failed" for e in store.events(tid))
    # 补生成：cli report 在报告缺失时生成并打印结论/限定语/路径
    monkeypatch.setattr(RR, "write_report", real_write)
    cfgp = tmp_path / "cfg.json"
    cfgp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False),
                    encoding="utf-8")
    rc = CLI.main(["--config", str(cfgp), "report", tid])
    assert rc == 0
    captured = capsys.readouterr().out
    assert "结论：" in captured and "限定语：" in captured
    assert doc["qualification"] in captured
    assert str(store.task_path(tid, "result", "report.html")) in captured
    assert store.task_path(tid, "result", "report.html").is_file()
    # --json 保留原始结果 JSON
    rc2 = CLI.main(["--config", str(cfgp), "report", tid, "--json"])
    assert rc2 == 0
    raw = json.loads(capsys.readouterr().out)
    assert raw["status"] == "accepted" and raw["qualification"] == \
        doc["qualification"]
    # 旧 live_result.v1 结果仍可读，限定语写旧版声明
    old = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "accepted", "answer": "旧答案"}
    p = store.task_path(tid, "result", "result.json")
    p.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    rc3 = CLI.main(["--config", str(cfgp), "report", tid])
    assert rc3 == 0
    txt = capsys.readouterr().out
    assert "旧版结果，未按新口径核验" in txt and "旧答案" in txt


def test_c_backup_reuse_verified_restorable_from_receipt_only(
        tmp_path, monkeypatch):
    """复用 first_write_backup 时 verified_restorable 只沿用回执里核验结果。"""
    from tests.product import test_core_c_protocol as PC
    cfg = PC._cfg(tmp_path, max_repair_rounds=1, max_sessions=3)
    _seed_kb(tmp_path)
    contract = {**PC.CONTRACT, "signoff_required": True}
    store = TaskStore(cfg.root)
    tid = PC._new_task(store, cfg, "备份复用", contract=contract)
    PC._prefreeze(store, tid)
    PC._wire(monkeypatch, lambda spec, c: PC._write_solve_ws(spec.workspace)
             and PC._ok_result(spec),
             lambda **kw: {"accepted": True, "verdict": "success",
                           "checks": [], "rc": 0})
    cstore = CallbackStore(tmp_path / "cb.sqlite")
    gw = _GW(cfg, cstore)
    monkeypatch.setattr(LC, "open_card_channel", lambda d: (gw, cstore))
    monkeypatch.setattr(LS.LiveProductionService, "notify_result",
                        lambda self, tid: {"sent": False})
    svc = PC._service(cfg, contract)
    assert svc.run(tid)["status"] == "accepted_signoff_pending"
    card = [c for c in gw.cards if c["card_kind"] == "t6_item"][-1]
    _click_signoff(cstore, cfg, card, "click-c1")
    assert _poll_fenced(svc, store, tid, timeout_s=0)["status"] == \
        "accepted_signoff_done"
    brp = (store.task_path(tid, "evidence", "kb_write")
           / "backup_receipt.json")
    task = store.get_task(tid)

    def _cand(cid, dig):
        return {"id": cid, "title": cid, "problem": "p", "approach": "a",
                "applicable_conditions": "c", "failed_attempts": "无",
                "limitations": "l", "content": f"# {cid}\n",
                "entry": None, "files": [],
                "candidate_version_digest": dig}

    def _fenced_kb(cands, dec):
        leased = store.acquire_delivery_fence(tid, "test-kb-fence", 60)
        assert leased is not None
        gen = int(leased["lease_generation"])
        try:
            return svc._write_candidates_to_kb(
                tid, task, cands, dec,
                fence=("delivery", "test-kb-fence", gen))
        finally:
            store.release_delivery_fence(tid, "test-kb-fence", gen)

    def _write(cid, dig, cb):
        br = json.loads(brp.read_text(encoding="utf-8"))
        br["verified_restorable"] = False
        brp.write_text(json.dumps(br, ensure_ascii=False), encoding="utf-8")
        dec = {cid: {"approved": True,
                     "operator_open_id": cfg.human_approver_id,
                     "callback_id": cb}}
        return _fenced_kb([_cand(cid, dig)], dec)

    r_false = _write("C2", "b" * 64, "cb-c2")
    assert r_false["backup"]["reused"] is True
    assert r_false["backup"]["verified_restorable"] is False
    # 回执缺失时同样只能写 false
    brp.unlink()
    dec = {"C3": {"approved": True, "operator_open_id": cfg.human_approver_id,
                  "callback_id": "cb-c3"}}
    r_missing = _fenced_kb([_cand("C3", "c" * 64)], dec)
    assert r_missing["backup"]["reused"] is True
    assert r_missing["backup"]["verified_restorable"] is False
    # 回执字面为真才写 true
    br = {"schema": "simpraxis.product.pre_write_backup.v1",
          "verified_restorable": True, "files": 1}
    brp.write_text(json.dumps(br, ensure_ascii=False), encoding="utf-8")
    dec = {"C4": {"approved": True, "operator_open_id": cfg.human_approver_id,
                  "callback_id": "cb-c4"}}
    r_true = _fenced_kb([_cand("C4", "d" * 64)], dec)
    assert r_true["backup"]["reused"] is True
    assert r_true["backup"]["verified_restorable"] is True


def _single_pending_signoff(tmp_path, monkeypatch):
    from tests.product import test_core_c_protocol as PC
    cfg = PC._cfg(tmp_path, max_repair_rounds=1, max_sessions=3)
    _seed_kb(tmp_path)
    contract = {**PC.CONTRACT, "signoff_required": True}
    store = TaskStore(cfg.root)
    tid = PC._new_task(store, cfg, "签收写失败重试", contract=contract)
    PC._prefreeze(store, tid)
    PC._wire(monkeypatch, lambda spec, c: PC._write_solve_ws(spec.workspace)
             and PC._ok_result(spec),
             lambda **kw: {"accepted": True, "verdict": "success",
                           "checks": [], "rc": 0})
    cstore = CallbackStore(tmp_path / "cb.sqlite")
    gw = _GW(cfg, cstore)
    monkeypatch.setattr(LC, "open_card_channel", lambda d: (gw, cstore))
    monkeypatch.setattr(LS.LiveProductionService, "notify_result",
                        lambda self, tid: {"sent": False})
    svc = PC._service(cfg, contract)
    assert svc.run(tid)["status"] == "accepted_signoff_pending"
    card = [c for c in gw.cards if c["card_kind"] == "t6_item"][-1]
    _click_signoff(cstore, cfg, card, "click-c1")
    return cfg, store, svc, tid, gw, cstore


def test_c_signoff_write_failure_retryable_without_resend(
        tmp_path, monkeypatch):
    cfg, store, svc, tid, gw, cstore = _single_pending_signoff(
        tmp_path, monkeypatch)
    from orchestrator.product.errors import ProductError
    real = svc._write_candidates_to_kb
    calls = {"n": 0}

    def flaky(*a, **kw):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise ProductError("TRANSIENT_WRITE",
                               f"injected before write #{calls['n']}")
        return real(*a, **kw)

    monkeypatch.setattr(svc, "_write_candidates_to_kb", flaky)
    cards0 = len(gw.cards)
    r1 = _poll_fenced(svc, store, tid, timeout_s=0)
    assert r1["status"] == "write_failed", r1
    assert r1["error"]["code"] == "TRANSIENT_WRITE"
    assert r1["attempts"] == 1
    st1 = json.loads(store.task_path(
        tid, "state", "signoff_state.json").read_text(encoding="utf-8"))
    assert st1["status"] == "write_failed"
    assert st1["decisions"]["C1"]["approved"] is True
    assert st1["approved"] == ["C1"]
    assert len(gw.cards) == cards0
    versions_dir = tmp_path / "data" / "product" / "versions"
    assert sorted(p.name for p in versions_dir.iterdir()) == ["v0001"]
    r2 = _poll_fenced(svc, store, tid, timeout_s=0)
    assert r2["status"] == "write_failed", r2
    assert r2["error"]["code"] == "TRANSIENT_WRITE" and r2["attempts"] == 2
    assert len(gw.cards) == cards0
    assert sorted(p.name for p in versions_dir.iterdir()) == ["v0001"]
    evs = [e for e in store.events(tid)
           if e["kind"] == "signoff_write_failed"]
    assert len(evs) == 1, evs
    r3 = _poll_fenced(svc, store, tid, timeout_s=0)
    assert r3["status"] == "accepted_signoff_done", r3
    assert "error" not in r3["kb_write"]
    assert len(gw.cards) == cards0
    assert sorted(p.name for p in versions_dir.iterdir()) == \
        ["v0001", "v0002"]
    st3 = json.loads(store.task_path(
        tid, "state", "signoff_state.json").read_text(encoding="utf-8"))
    assert st3["status"] == "completed"
    assert _poll_fenced(svc, store, tid, timeout_s=0)["already"] is True


def test_c_signoff_verify_failure_effect_unknown_and_reconcile(
        tmp_path, monkeypatch):
    cfg, store, svc, tid, gw, cstore = _single_pending_signoff(
        tmp_path, monkeypatch)
    orig_inv = LS.read_only_inventory
    calls = {"n": 0}

    def fake_inv(*a, **kw):
        calls["n"] += 1
        r = orig_inv(*a, **kw)
        if calls["n"] >= 2:
            r = dict(r)
            r["consistent"] = False
            r["problems"] = ["injected_verify_mismatch"]
        return r

    monkeypatch.setattr(LS, "read_only_inventory", fake_inv)
    cards0 = len(gw.cards)
    versions_dir = tmp_path / "data" / "product" / "versions"
    r1 = _poll_fenced(svc, store, tid, timeout_s=0)
    assert r1["status"] == "write_failed", r1
    assert r1["error"]["code"] == "LIVE_WRITE_VERIFY_FAILED"
    kws = [e for e in store.list_effects(tid)
           if e["kind"] == "kb_write"]
    assert len(kws) == 1 and kws[0]["state"] == "unknown", kws
    assert sorted(p.name for p in versions_dir.iterdir()) == \
        ["v0001", "v0002"]
    monkeypatch.setattr(LS, "read_only_inventory", orig_inv)
    r2 = _poll_fenced(svc, store, tid, timeout_s=0)
    assert r2["status"] == "effect_reconciliation_required", r2
    assert r2["error"]["code"] == "EFFECT_RECONCILIATION_REQUIRED"
    assert sorted(p.name for p in versions_dir.iterdir()) == \
        ["v0001", "v0002"]
    assert len(gw.cards) == cards0
    st = json.loads(store.task_path(
        tid, "state", "signoff_state.json").read_text(encoding="utf-8"))
    assert st["status"] == "write_failed"
    assert st["decisions"]["C1"]["approved"] is True


def test_c_signoff_partial_success_retry_no_duplicate_write(
        tmp_path, monkeypatch):
    from orchestrator.product.errors import ProductError
    cfg = _cfg(tmp_path)
    _seed_kb(tmp_path)
    store = TaskStore(cfg.root)
    raws = [
        {"id": cid, "kind": "doc", "title": cid, "problem": "p",
         "approach": "a", "applicable_conditions": "c",
         "failed_attempts": "无", "limitations": "l",
         "content": f"# {cid}\n", "entry": "", "files": []}
        for cid in ("C1", "C2")]
    cands = DH.qualify_candidates(raws, "合成限定")
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": "t",
           "status": "accepted", "answer": "a", "qualification": "合成限定",
           "candidates": cands, "media": []}
    store, tid = _delivered_task(tmp_path, cfg, doc)
    cstore = CallbackStore(tmp_path / "cb.sqlite")
    gw = _GW(cfg, cstore)
    monkeypatch.setattr(LC, "open_card_channel", lambda d: (gw, cstore))
    svc = LS.LiveProductionService(
        cfg, contract={"signoff_required": True, "task_id": tid})
    p0 = _poll_fenced(svc, store, tid, timeout_s=0)
    assert p0["status"] == "waiting_signoff_callback", p0
    cards = [c for c in gw.cards if c["card_kind"] == "t6_item"]
    assert len(cards) == 2
    for i, c in enumerate(cards):
        _click_signoff(cstore, cfg, c, f"cb-{i}")
    cards0 = len(gw.cards)
    orig_deliver = LS.ProductionWriterAdapter.deliver
    dcalls = {"n": 0}

    def deliver_second_fails(self, *a, **kw):
        dcalls["n"] += 1
        if dcalls["n"] == 2:
            raise ProductError("DELIVER_SECOND_FAIL", "injected")
        return orig_deliver(self, *a, **kw)

    monkeypatch.setattr(LS.ProductionWriterAdapter, "deliver",
                        deliver_second_fails)
    versions_dir = tmp_path / "data" / "product" / "versions"
    r1 = _poll_fenced(svc, store, tid, timeout_s=0)
    assert r1["status"] == "write_failed", r1
    assert r1["error"]["code"] == "DELIVER_SECOND_FAIL"
    assert sorted(p.name for p in versions_dir.iterdir()) == \
        ["v0001", "v0002"]
    kw = {e["state"] for e in store.list_effects(tid)
          if e["kind"] == "kb_write"}
    assert kw == {"confirmed", "unknown"}, kw
    # 恢复写入器后重试：已成功的 C1 只 skip 不重写；C2 unknown 必须对账
    monkeypatch.setattr(LS.ProductionWriterAdapter, "deliver", orig_deliver)
    r2 = _poll_fenced(svc, store, tid, timeout_s=0)
    assert r2["status"] == "effect_reconciliation_required", r2
    assert r2["error"]["code"] == "EFFECT_RECONCILIATION_REQUIRED"
    assert sorted(p.name for p in versions_dir.iterdir()) == \
        ["v0001", "v0002"]
    assert len(gw.cards) == cards0
