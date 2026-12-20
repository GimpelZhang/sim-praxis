"""SimPraxis 1.1 A 批 T2 离线验收：连续签收、完整快照继承、版本绑定索引、
撤销优先与使用证据（AC07–AC10）。"""
from __future__ import annotations

import hashlib
import json
import shutil
import threading
from pathlib import Path

import pytest

from orchestrator.product.errors import ProductError
from orchestrator.product.usage import UsageLedger
from orchestrator.product.writer import WriterSandbox
from orchestrator.product.writer_core import (
    ProductionWriterAdapter, SnapshotCore, backup_before_first_write,
    candidate_summary_digest, read_only_inventory)


def _sha_text(t: str) -> str:
    return hashlib.sha256(t.encode("utf-8")).hexdigest()


def _sha_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _kb(tmp: Path) -> Path:
    kb = tmp / "_kb"
    (kb / "knowledge").mkdir(parents=True, exist_ok=True)
    (kb / "knowledge" / "doc.md").write_text(
        "# 合成公开知识\n\n公开说明文本，不含私有资产词。\n", encoding="utf-8")
    return kb


def _doc_cand(cid: str, term: str, *, content: str | None = None) -> dict:
    body = content or f"# 合成资产 {cid}\n\n{term} 唯一词正文与流程。\n"
    c = {
        "id": cid, "title": f"合成资产 {cid} {term}",
        "problem": f"{term} 问题", "approach": "核查流程",
        "applicable_conditions": "合成沙盒", "failed_attempts": "无",
        "limitations": "合成样本", "content": body,
    }
    body_for_digest = json.dumps({
        "id": c["id"], "title": c["title"], "problem": c["problem"],
        "approach": c["approach"],
        "applicable_conditions": c["applicable_conditions"],
        "failed_attempts": c["failed_attempts"],
        "limitations": c["limitations"], "content": body,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    c["candidate_version_digest"] = _sha_text(body_for_digest)
    return c


def _pkg_cand(cid: str, term: str) -> dict:
    files = [
        {"relpath": "tool.py",
         "text": f"# {term} 可执行入口\nprint('{term}')\n"},
        {"relpath": "lib/util.py", "text": f"# helper for {term}\nVALUE = 1\n"},
    ]
    for f in files:
        f["sha256"] = _sha_text(f["text"])
    c = {
        "id": cid, "kind": "solution_package",
        "title": f"合成可执行包 {cid} {term}",
        "problem": f"{term} 包问题", "approach": "多文件工具包",
        "applicable_conditions": "合成沙盒", "failed_attempts": "无",
        "limitations": "合成包",
        "content": f"# 包说明 {cid}\n\n{term} 说明文档。\n",
        "entry": "tool.py", "files": files,
    }
    body_for_digest = json.dumps({
        "id": c["id"], "title": c["title"], "problem": c["problem"],
        "approach": c["approach"],
        "applicable_conditions": c["applicable_conditions"],
        "failed_attempts": c["failed_attempts"],
        "limitations": c["limitations"], "content": c["content"],
        "entry": "tool.py",
        "files": [{"relpath": f["relpath"], "sha256": f["sha256"],
                   "text_sha256": _sha_text(f["text"])} for f in files],
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    c["candidate_version_digest"] = _sha_text(body_for_digest)
    return c


def _approval(c: dict, decision_id: str = "dec-1", *,
              expected_current: str | None = None,
              purpose: str = "private_kb_signoff",
              visibility: str = "private",
              with_receipt: bool = True) -> dict:
    ap = {
        "schema": "simpraxis.product.kb_approval.v1",
        "kb_state": "已签收，待入库",
        "candidate_digest": c["candidate_version_digest"],
        "target_scope": "private_kb", "approver_id": "human:owner",
        "decision_id": decision_id,
    }
    if with_receipt:
        receipt = {
            "schema": "simpraxis.product.signoff_receipt.v1",
            "decision_id": decision_id, "approver_id": "human:owner",
            "candidate_digest": c["candidate_version_digest"],
            "candidate_summary_digest": candidate_summary_digest(c),
            "purpose": purpose, "visibility_scope": visibility,
        }
        if expected_current is not None:
            receipt["expected_current_version"] = expected_current
        ap["signoff_receipt"] = receipt
    return ap


def _adapter(tmp: Path) -> ProductionWriterAdapter:
    priv = tmp / "private"
    priv.mkdir(parents=True, exist_ok=True)
    return ProductionWriterAdapter(priv / "store",
                                   private_kb_root=priv,
                                   kb_source=_kb(tmp))


def test_ac07_ten_items_snapshot_inheritance_revision_and_audit(tmp_path):
    ad = _adapter(tmp_path)
    core = ad.core
    cands = []
    for i in range(1, 11):
        c = (_pkg_cand(f"c{i}", f"term_c{i}") if i == 5
             else _doc_cand(f"c{i}", f"term_c{i}"))
        cands.append(c)
        rec = ad.deliver(c, _approval(c, f"dec-{i}"))
        assert rec["version"] == f"v{i:04d}"
        assert rec["duplicate"] is False
        cur = ad.current()
        assert cur["version"] == i and len(cur["items"]) == i
        vdir = core.versions_dir / f"v{i:04d}"
        core.validate_version_dir(vdir, expected_manifest_sha=cur["manifest_sha256"])
        # 逐版核实前 n 个原件可查回、逐件校验与取用
        for j, prev in enumerate(cands, 1):
            term = f"term_c{j}"
            res = ad.search(term, top_k=5)
            hit = next((h for h in res["hits"]
                        if h["source_id"] == f"signed:{prev['id']}"), None)
            assert hit is not None, (i, j, res["status"])
            raw = core.deliver_hit(hit)
            assert _sha_text(raw.decode("utf-8")) == hit["sha256"]
            assert term in raw.decode("utf-8") or prev["kind"] == \
                "solution_package"
        # 多文件可执行包在新工作区可 stage（c5 写入后）
        if i >= 5:
            ws = tmp_path / f"ws-{i}"
            pkg = ad.stage_package("c5", ws,
                                   expected_version=ad.current()["version_name"])
            assert pkg["kind"] == "solution_package"
            assert (ws / "tool.py").is_file() and \
                (ws / "lib" / "util.py").is_file()
            assert (ws / "tool.py").stat().st_mode & 0o777 == 0o700
            assert _sha_file(ws / "lib" / "util.py") == _sha_text(
                "# helper for term_c5\nVALUE = 1\n")
    # 更新中间项 c5：显式替换；其他九项不变；旧版本可审计
    old_c5 = cands[4]
    new_c5 = _pkg_cand("c5", "term_c5_new")
    rec11 = ad.deliver(new_c5, _approval(new_c5, "dec-11"))
    assert rec11["version"] == "v0011"
    cur = ad.current()
    ids = [it["id"] for it in cur["items"]]
    assert sorted(ids) == sorted([f"c{i}" for i in range(1, 11)])
    by_id = {it["id"]: it for it in cur["items"]}
    for i in range(1, 11):
        cid = f"c{i}"
        if cid == "c5":
            continue
        assert by_id[cid]["sha256"] == _sha_text(cands[i - 1]["content"])
    # 旧版本 v0010 目录保留且完整可审计（含旧 c5）
    v10 = core.versions_dir / "v0010"
    m10, _ = core.validate_version_dir(v10)
    it5_old = next(it for it in m10["items"] if it["id"] == "c5")
    assert (v10 / it5_old["relpath"]).is_file()
    assert "term_c5_new" not in (v10 / it5_old["relpath"]).read_text(
        encoding="utf-8")
    # 新检索：新正文命中、旧正文不在当前版本；旧版仍可按目录取用审计
    r_new = ad.search("term_c5_new", top_k=5)
    assert r_new["hits"][0]["source_id"] == "signed:c5"
    r_old = ad.search("term_c5", top_k=5)
    c5_hits = [h for h in r_old["hits"] if h["source_id"] == "signed:c5"]
    assert len(c5_hits) == 1 and c5_hits[0]["sha256"] == by_id["c5"]["sha256"]


def test_ac08_concurrent_duplicate_conflict_and_interruptions(tmp_path):
    ad = _adapter(tmp_path)
    core = ad.core
    # 并发不同 ID
    cands = [_doc_cand(f"t{i}", f"conc_term_{i}") for i in range(3)]
    out, errs = [], []

    def go(c):
        try:
            out.append(ad.deliver(c, _approval(c, f"d-{c['id']}")))
        except Exception as exc:  # noqa: BLE001
            errs.append(exc)

    threads = [threading.Thread(target=go, args=(c,)) for c in cands]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errs
    cur = ad.current()
    assert sorted(it["id"] for it in cur["items"]) == sorted(
        c["id"] for c in cands)
    assert len(ad.receipts()) == 3
    assert sorted(p.name for p in core.versions_dir.iterdir()) == [
        "v0001", "v0002", "v0003"]
    # 相同决定重复 → 幂等不重复生效
    c = cands[0]
    dup = ad.deliver(c, _approval(c, "d-t0"))
    assert dup["duplicate"] is True and len(ad.receipts()) == 3
    assert ad.current()["version"] == 3
    # 同 ID 冲突：审批摘要不符 / 当前版本绑定不符 / 无回执
    cbad = dict(cands[1])
    bad_ap = _approval(cbad, "d-bad")
    bad_ap["candidate_digest"] = "0" * 64
    with pytest.raises(ProductError) as e1:
        ad.deliver(cbad, bad_ap)
    assert e1.value.code == "APPROVAL_DIGEST_MISMATCH"
    with pytest.raises(ProductError) as e2:
        ad.deliver(cands[2], _approval(cands[2], "d-ver",
                                       expected_current="v0001"))
    assert e2.value.code == "CURRENT_VERSION_MISMATCH"
    with pytest.raises(ProductError) as e3:
        ad.deliver(cands[2], _approval(cands[2], "d-noreceipt",
                                       with_receipt=False))
    assert e3.value.code == "SIGNOFF_RECEIPT_REQUIRED"
    assert ad.current()["version"] == 3
    # 同 ID 二次修订：显式替换，清单中仍只有一个该 ID
    cX1 = _doc_cand("dup1", "dup_term_v1")
    ad.deliver(cX1, _approval(cX1, "d-x1"))
    cX2 = _doc_cand("dup1", "dup_term_v2")
    ad.deliver(cX2, _approval(cX2, "d-x2"))
    items = ad.current()["items"]
    assert sum(1 for it in items if it["id"] == "dup1") == 1
    # 中断：暂存/建索引/切换前中断均无丢项，恢复后仅完整版本可见
    cfg_base = ad.current()["version"]
    for phase in ("during_staging", "during_index", "before_switch"):
        cF = _doc_cand(f"f-{phase}", f"fault_{phase}_term")
        core._fault_inject = (lambda p, want=phase: (_ for _ in ()).throw(
            RuntimeError("simulated power loss")) if p == want else None)
        with pytest.raises(RuntimeError):
            ad.deliver(cF, _approval(cF, f"d-{phase}"))
        core._fault_inject = None
        assert ad.current()["version"] == cfg_base
        rec = core.recover()
        assert list(core.staging_dir.iterdir()) == []
        # 旧正文仍可查，新项不可见
        assert ad.search(f"fault_{phase}_term")["hits"] == [] or all(
            h["source_id"] != f"signed:{cF['id']}"
            for h in ad.search(f"fault_{phase}_term")["hits"])
        rec2 = ad.deliver(cF, _approval(cF, f"d-{phase}"))
        assert rec2["version"] == f"v{cfg_base + 1:04d}"
        assert rec2["duplicate"] is False
        cfg_base = ad.current()["version"]
    # 切换后回执前中断：日志恢复持久回执，不丢项不重复生效
    cG = _doc_cand("g-after-switch", "after_switch_term")
    core._fault_inject = (lambda p: (_ for _ in ()).throw(
        RuntimeError("simulated crash after switch")) if p ==
        "after_switch_before_receipt" else None)
    with pytest.raises(RuntimeError):
        ad.deliver(cG, _approval(cG, "d-g"))
    core._fault_inject = None
    rec_rep = core.recover()
    assert rec_rep["completed_receipts"], rec_rep
    cur = ad.current()
    assert any(it["id"] == "g-after-switch" for it in cur["items"])
    receipts = ad.receipts()
    g_r = [r for r in receipts if r["candidate_id"] == "g-after-switch"]
    assert len(g_r) == 1
    core.validate_version_dir(core.versions_dir / cur["version_name"],
                              expected_manifest_sha=cur["manifest_sha256"])
    dup2 = ad.deliver(cG, _approval(cG, "d-g"))
    assert dup2["duplicate"] is True and len(ad.receipts()) == len(receipts)
    assert ad.current()["version"] == cur["version"]


def test_ac09_revocation_priority_old_snapshots_rollback_and_no_real_touch(
        tmp_path):
    ad = _adapter(tmp_path)
    core = ad.core
    c1 = _doc_cand("r1", "revoke_term_r1")
    c2 = _pkg_cand("r2", "keep_term_r2")
    c3 = _doc_cand("r3", "keep_term_r3")
    for c, did in ((c1, "d-r1"), (c2, "d-r2"), (c3, "d-r3")):
        ad.deliver(c, _approval(c, did))
    # 保存撤销前检索快照与旧 current 指针
    pre_hit = next(h for h in ad.search("revoke_term_r1", top_k=5)["hits"]
                   if h["source_id"] == "signed:r1")
    old_pointer = (core.current_path).read_bytes()
    old_version_name = ad.current()["version_name"]
    # 登记运行中会话已投递 c1（用于暴露范围报告）
    core.register_session_input(
        "sess-active",
        [{"id": "r1", "asset_id": "r1",
          "candidate_digest": c1["candidate_version_digest"],
          "version": old_version_name}], snapshot_id="snap-001")
    entry = ad.revoke(candidate_id="r1", reason="用户撤销")
    assert entry["exposed_sessions"] and entry["exposed_sessions"][0][
        "session_id"] == "sess-active"
    assert entry["exposed_sessions"][0]["snapshot_id"] == "snap-001"
    assert entry["subsequent_delivery_blocked"] is True
    assert core.exposure_report()[0]["session_id"] == "sess-active"
    assert len(ad.revocations()) == 1  # 不自动撤销其他资产
    # 撤销项零新投递；其他有效项可用
    r = ad.search("revoke_term_r1", top_k=5)
    assert all(h["source_id"] != "signed:r1" for h in r["hits"])
    assert r["revoked_filtered"] >= 1
    assert ad.search("keep_term_r3", top_k=5)["hits"][0]["source_id"] == \
        "signed:r3"
    # 已有检索快照/旧 current 指针/旧版本快照都不能复活撤销项
    with pytest.raises(ProductError) as e1:
        core.deliver_hit(pre_hit)
    assert e1.value.code == "REVOKED_NO_DELIVERY"
    with pytest.raises(ProductError) as e2:
        ad.stage_package("r1", tmp_path / "ws-r1",
                         expected_version=ad.current()["version_name"])
    assert e2.value.code == "REVOKED_NO_DELIVERY"
    c1b = _doc_cand("r1", "revoke_term_r1_again")
    with pytest.raises(ProductError) as e3:
        ad.deliver(c1b, _approval(c1b, "d-r1b"))
    assert e3.value.code == "REVOKED_NO_DELIVERY"
    # 新版本不继承撤销项
    c4 = _doc_cand("r4", "new_term_r4")
    ad.deliver(c4, _approval(c4, "d-r4"))
    cur = ad.current()
    assert all(it["id"] != "r1" for it in cur["items"])
    assert {"r2", "r3", "r4"} <= {it["id"] for it in cur["items"]}
    # 退回旧 current（仍含 r1 的历史版本）：撤销在检索/取用前仍生效
    core.current_path.write_bytes(old_pointer)
    r_back = core.search("revoke_term_r1", top_k=5, phase="lookup")
    assert all(h["source_id"] != "signed:r1" for h in r_back["hits"])
    assert r_back["revoked_filtered"] >= 1
    with pytest.raises(ProductError) as e4:
        core.stage_package("r1", tmp_path / "ws-old")
    assert e4.value.code == "REVOKED_NO_DELIVERY"
    assert core.stage_package("r2", tmp_path / "ws-r2")["kind"] == \
        "solution_package"
    # 失败恢复后撤销仍生效（恢复不复活）
    ad.deliver(c4, _approval(c4, "d-r4"))  # 幂等/恢复检查
    assert all(rev.get("candidate_id") in ("r1", "")
               for rev in ad.revocations())
    # 真库/活库边界：拒绝写真实数据层（不产生任何写/撤销）
    with pytest.raises(ProductError) as e5:
        WriterSandbox("/mnt/artifacts/embodied-kb/data/product",
                      kb_source=_kb(tmp_path))
    assert e5.value.code == "SANDBOX_LIVE_PATH_FORBIDDEN"
    with pytest.raises(ProductError) as e6:
        ProductionWriterAdapter(
            "/mnt/artifacts/embodied-kb/data/product",
            private_kb_root="/mnt/artifacts/embodied-kb/data")
    assert e6.value.code == "WRITE_ROOT_FORBIDDEN"


def test_ac10_new_tool_topic_retrieval_stage_version_and_usage(tmp_path):
    ad = _adapter(tmp_path)
    core = ad.core
    tool = _pkg_cand("tool-x", "torque_clamp_calibration")
    ad.deliver(tool, _approval(tool, "d-tool"))
    # 新工作区 stage（新适配器实例模拟新进程）
    ad2 = ProductionWriterAdapter(ad.root, private_kb_root=tmp_path / "private",
                                  kb_source=_kb(tmp_path))
    q = "合成可执行包 tool-x torque_clamp_calibration"
    res = ad2.search(q, top_k=5)
    assert res["status"] == "ok"
    hit = next(h for h in res["hits"] if h["source_id"] == "signed:tool-x")
    assert res["mode"] == "lexical_fallback" and \
        res["semantic_status"] == "unavailable"
    ws = tmp_path / "new_ws"
    audit = tmp_path / "audit" / "stage.jsonl"
    staged = ad2.stage_package("tool-x", ws,
                               expected_version=res["version"],
                               audit_log=audit)
    assert staged["entry"] == "tool.py"
    assert (ws / "tool.py").is_file() and (ws / "lib" / "util.py").is_file()
    assert audit.is_file()
    # 版本不符 / 摘要不符 → 拒用且不记实际复用
    with pytest.raises(ProductError) as e1:
        ad2.stage_package("tool-x", tmp_path / "ws_bad",
                          expected_version="v9999")
    assert e1.value.code == "VERSION_MISMATCH"
    with pytest.raises(ProductError) as e2:
        ad2.stage_package("tool-x", tmp_path / "ws_bad2",
                          expected_digest="0" * 64)
    assert e2.value.code == "DIGEST_MISMATCH"
    assert not (tmp_path / "ws_bad").exists()
    # 使用证据：五级 + 引用必须指向真实文件 + 四类复用分开
    usage_path = tmp_path / "usage.jsonl"
    log_path = tmp_path / "retrieval.jsonl"
    log_path.write_text('{"phase":"startup"}\n', encoding="utf-8")
    run_log = tmp_path / "run.log"
    run_log.write_text("run ok\n", encoding="utf-8")
    ver_rep = tmp_path / "verify.json"
    ver_rep.write_text('{"ok": true}\n', encoding="utf-8")
    tool_sha = _sha_file(ws / "tool.py")
    u = UsageLedger(usage_path, verify_files=True)
    rows = [
        u.record(asset_id="tool-x", level="hit",
                 evidence={"query_id": "q-topic-1"}, reuse_kind="code"),
        u.record(asset_id="tool-x", level="delivered",
                 evidence={"delivery_record": str(log_path),
                           "prompt_sha256": _sha_text("prompt")},
                 reuse_kind="code"),
        u.record(asset_id="tool-x", level="observed_read",
                 evidence={"read_log": str(log_path),
                           "file_sha256": tool_sha}, reuse_kind="code"),
        u.record(asset_id="tool-x", level="actual_invoked_modified",
                 evidence={"script_sha256": tool_sha,
                           "run_record": str(run_log)}, reuse_kind="code"),
        u.record(asset_id="tool-x", level="independently_verified",
                 evidence={"verify_report": str(ver_rep),
                           "report_sha256": _sha_file(ver_rep)},
                 reuse_kind="environment"),
        u.record(asset_id="tool-x", level="actual_invoked_modified",
                 evidence={"script_sha256": tool_sha}, reuse_kind="code"),
        u.record(asset_id="tool-x", level="actual_invoked_modified",
                 evidence={"script_sha256": tool_sha,
                           "run_record": str(tmp_path / "missing.log")},
                 reuse_kind="code"),
    ]
    assert all(r["status"] == "recorded" for r in rows[:5])
    assert rows[5]["status"] == "unknown" and rows[5]["level"] == "unknown"
    assert rows[6]["status"] == "unknown"
    d1 = u.record_decision(asset_id="tool-x", decision="adopted_with_basis",
                           rationale="主题与版本相符",
                           evidence={"delivery_record": str(log_path)},
                           reuse_kind="decision")
    d2 = u.record_decision(asset_id="other", decision="rejected",
                           rationale="版本不符",
                           evidence={"version_note": str(log_path)},
                           reuse_kind="decision")
    assert d1["status"] == "recorded" and d2["status"] == "recorded"
    assert d1["actual_invocation"] is False
    summ = u.summary()
    assert summ["levels"]["actual_invoked_modified"]["count"] == 1
    assert summ["unknown"] == 2
    assert summ["reuse_kinds"]["code"] == 4
    assert summ["reuse_kinds"]["environment"] == 1
    assert summ["reuse_kinds"]["decision"] == 2
    assert summ["decisions"] == {"adopted_with_basis": 1, "rejected": 1}
    # 语义 / 词法降级 / 空命中 / 不可达可区分
    sem_calls = {"n": 0}

    def sem_backend(query, sources, k):
        sem_calls["n"] += 1
        return [(s.source_id, 1.0) for s in sources[:k]]

    r_sem = core.search(q, top_k=5, semantic_backend=sem_backend)
    assert r_sem["mode"] == "semantic_hybrid_r4"
    assert r_sem["semantic_status"] == "ok" and sem_calls["n"] == 1
    r_zero = core.search("zzzz_no_such_term_qqq", top_k=5)
    assert r_zero["status"] == "zero_hits" and r_zero["hits"] == []
    # 陈旧索引：显式词法降级且不调用语义后端
    vdir = core.current_version_dir()
    idxp = vdir / "index.json"
    doc = json.loads(idxp.read_text(encoding="utf-8"))
    doc["manifest_sha256"] = "0" * 64
    idxp.write_text(json.dumps(doc), encoding="utf-8")
    calls_before = sem_calls["n"]
    r_stale = core.search(q, top_k=5, semantic_backend=sem_backend)
    assert sem_calls["n"] == calls_before  # 陈旧索引不跨版本冒用
    assert r_stale["mode"] == "lexical_fallback"
    assert "stale" in str(r_stale["fallback_reason"])
    assert r_stale["hits"]
    # 不可达（KB 根不存在）：与零命中分开
    ad3 = ProductionWriterAdapter(tmp_path / "private2" / "store",
                                  private_kb_root=tmp_path / "private2",
                                  kb_source=tmp_path / "no_such_kb")
    c = _doc_cand("u1", "unreachable_term")
    ad3.deliver(c, _approval(c, "d-u1"))
    r_un = ad3.search("unreachable_term", top_k=5)
    assert r_un["status"] == "index_unreachable"


def test_ac07_pre_write_inventory_and_backup_only_on_synthetic_copy(tmp_path):
    ad = _adapter(tmp_path)
    c1 = _doc_cand("i1", "inventory_term_1")
    c2 = _pkg_cand("i2", "inventory_term_2")
    ad.deliver(c1, _approval(c1, "d-i1"))
    ad.deliver(c2, _approval(c2, "d-i2"))
    inv = read_only_inventory(ad.root)
    assert inv["read_only"] is True and inv["consistent"] is True
    assert inv["requires_stop"] is False and inv["problems"] == []
    assert inv["current_version"] == "v0002"
    assert len(inv["versions"]) == 2 and all(v["complete"]
                                             for v in inv["versions"])
    assert inv["receipts_count"] == 2 and inv["revocations_count"] == 0
    assert inv["total_bytes"] > 0
    # 备份到授权私有根并核验可恢复（源不改）
    backup = tmp_path / "backup_copy"
    b = backup_before_first_write(ad.root, backup)
    assert b["verified_restorable"] is True and b["files"] >= 3
    assert (backup / "current.json").is_file()
    # 合成副本损坏 → 不一致即停，不自动修复/不覆盖
    corrupt = tmp_path / "corrupt_copy"
    shutil.copytree(ad.root, corrupt)
    v2 = corrupt / "versions" / "v0002"
    victim = v2 / "signed" / "i1.md"
    victim.unlink()
    bad = read_only_inventory(corrupt)
    assert bad["consistent"] is False and bad["requires_stop"] is True
    assert any("missing_file" in x for x in bad["problems"])
    with pytest.raises(ProductError) as ei:
        backup_before_first_write(corrupt, tmp_path / "backup_bad")
    assert ei.value.code == "BACKUP_SOURCE_INCONSISTENT"
    # 真实数据层拒绝盘点（未读目录、未写入）
    with pytest.raises(ProductError) as e2:
        read_only_inventory("/mnt/artifacts/embodied-kb/data/product")
    assert e2.value.code == "INVENTORY_LIVE_FORBIDDEN"
