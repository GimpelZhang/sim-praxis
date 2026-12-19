"""T6.2/AC17 离线部：写入器版本化/幂等/撤销/并发/中断 + 五级使用记录。"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from orchestrator.product.errors import ProductError
from orchestrator.product.usage import UsageLedger
from orchestrator.product.writer import WriterSandbox

KB = Path("/home/vipuser/embodied-ai-sim-knowledge-base")


def _approval(digest: str, decision_id: str = "cb-1"):
    return {"schema": "simpraxis.product.kb_approval.v1",
            "kb_state": "已签收，待入库", "candidate_digest": digest,
            "target_scope": "private_kb", "approver_id": "human:owner",
            "decision_id": decision_id}


def _cand(cid: str = "c1", content: str = "# 合成资产甲\n\nunique_term_alpha 核查清单\n"):
    digest = "d" + "1" * 63
    return {"id": cid, "title": f"合成资产 {cid}",
            "problem": "unique_term_alpha 问题",
            "approach": "核查清单法", "applicable_conditions": "sandbox",
            "failed_attempts": "无", "limitations": "合成",
            "content": content, "candidate_version_digest": digest}


def test_writer_rejects_live_paths_and_validates_approval(tmp_path):
    for bad in ("/mnt/artifacts/embodied-kb/data/product",
                "/home/vipuser/embodied-ai-sim-knowledge-base/x",
                "/mnt/artifacts/simpraxis/rsi_s2r2c/x"):
        with pytest.raises(ProductError) as ei:
            WriterSandbox(bad, kb_source=KB)
        assert ei.value.code in ("SANDBOX_LIVE_PATH_FORBIDDEN",
                                 "SANDBOX_OLD_PATH_FORBIDDEN")
    w = WriterSandbox(tmp_path / "store", kb_source=KB)
    c = _cand()
    bad_ap = _approval(c["candidate_version_digest"])
    bad_ap["kb_state"] = "none"
    with pytest.raises(ProductError) as ei2:
        w.deliver(c, bad_ap)
    assert ei2.value.code == "APPROVAL_NOT_PENDING"
    bad_ap2 = _approval(c["candidate_version_digest"])
    bad_ap2["target_scope"] = "public"
    with pytest.raises(ProductError) as ei3:
        w.deliver(c, bad_ap2)
    assert ei3.value.code == "APPROVAL_SCOPE_NOT_PRIVATE"


def test_deliver_version_index_lookup_and_idempotent(tmp_path):
    w = WriterSandbox(tmp_path / "store", kb_source=KB)
    c = _cand()
    ap = _approval(c["candidate_version_digest"])
    before = w.lookup("unique_term_alpha")
    assert before["status"] == "no_version"
    r = w.deliver(c, ap)
    assert r["version"] == "v0001"
    assert r["duplicate"] is False
    assert r["index_probe"]["hit_source_id"] == "signed:c1"
    # 幂等：同候选+同批准重试不产生新版本/新回执
    r2 = w.deliver(c, ap)
    assert r2["duplicate"] is True and r2["receipt_id"] == r["receipt_id"]
    assert len(w.receipts()) == 1
    assert w.current()["version"] == 1
    hit = w.lookup("unique_term_alpha")
    assert hit["status"] == "ok"
    assert hit["hits"][0]["source_id"] == "signed:c1"
    assert hit["hits"][0]["locator"].startswith("signed/c1.md:")
    # 第 2 项（不同内容/批准）→ v0002，含前项
    c2 = _cand("c2", "# 合成资产乙\n\nunique_term_beta 流程\n")
    c2["candidate_version_digest"] = "d" + "2" * 63
    r3 = w.deliver(c2, _approval(c2["candidate_version_digest"], "cb-2"))
    assert r3["version"] == "v0002"
    assert [x["id"] for x in w.current()["items"]] == ["c1", "c2"]
    assert (w.root / "versions").joinpath("v0001", "signed_manifest.json").is_file()


def test_revocation_blocks_new_and_filters_lookup(tmp_path):
    w = WriterSandbox(tmp_path / "store", kb_source=KB)
    c1 = _cand("c1")
    w.deliver(c1, _approval(c1["candidate_version_digest"]))
    w.revoke(candidate_id="c1", reason="用户撤销")
    # 撤销后同 id 新投递拒绝
    c1b = _cand("c1", "# 合成资产甲改\n\nunique_term_alpha 改版\n")
    c1b["candidate_version_digest"] = "d" + "9" * 63
    with pytest.raises(ProductError) as ei:
        w.deliver(c1b, _approval(c1b["candidate_version_digest"], "cb-9"))
    assert ei.value.code == "REVOKED_NO_DELIVERY"
    # 当前检索不再放出撤销项
    assert all(h["source_id"] != "signed:c1"
               for h in w.lookup("unique_term_alpha")["hits"])
    # 新版本自动过滤已撤销项（不把撤销项回滚放出）
    c2 = _cand("c2", "# 合成资产乙\n\nunique_term_beta 流程\n")
    c2["candidate_version_digest"] = "d" + "2" * 63
    w.deliver(c2, _approval(c2["candidate_version_digest"], "cb-2"))
    cur = w.current()
    assert [x["id"] for x in cur["items"]] == ["c2"]
    # 历史版本保留审计引用
    assert (w.root / "versions" / "v0001" / "signed_manifest.json").is_file()


def test_interruption_preserves_old_version_and_retry(tmp_path):
    w = WriterSandbox(tmp_path / "store", kb_source=KB)
    c1 = _cand("c1")
    w.deliver(c1, _approval(c1["candidate_version_digest"]))
    c2 = _cand("c2", "# 合成资产乙\n\nunique_term_beta 流程\n")
    c2["candidate_version_digest"] = "d" + "2" * 63

    def fault(phase):
        if phase == "during_index":
            raise RuntimeError("simulated power loss during index build")

    w._fault_inject = fault
    with pytest.raises(RuntimeError):
        w.deliver(c2, _approval(c2["candidate_version_digest"], "cb-2"))
    # 旧版本完整可读，当前指针未变
    assert w.current()["version"] == 1
    assert w.lookup("unique_term_alpha")["hits"][0]["source_id"] == "signed:c1"
    assert [p.name for p in (w.root / "staging").iterdir()] == []  # 清掉暂存
    # 重试成功（不做重复）
    w._fault_inject = None
    r = w.deliver(c2, _approval(c2["candidate_version_digest"], "cb-2"))
    assert r["version"] == "v0002" and r["duplicate"] is False
    assert len(w.receipts()) == 2


def test_concurrent_delivery_serialized(tmp_path):
    w = WriterSandbox(tmp_path / "store", kb_source=KB)
    c = _cand("c1")
    ap = _approval(c["candidate_version_digest"])
    results, errors = [], []

    def go():
        try:
            results.append(w.deliver(c, ap))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    ts = [threading.Thread(target=go) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors
    assert len(w.receipts()) == 1
    assert sum(1 for r in results if r["duplicate"] is False) == 1
    assert w.current()["version"] == 1


def test_usage_five_levels_and_unknown(tmp_path):
    u = UsageLedger(tmp_path / "usage.jsonl")
    rows = [
        u.record(asset_id="a", level="hit",
                 evidence={"query_id": "q1"}),
        u.record(asset_id="a", level="delivered",
                 evidence={"delivery_record": "p", "prompt_sha256": "a" * 64}),
        u.record(asset_id="a", level="observed_read",
                 evidence={"read_log": "r", "file_sha256": "b" * 64}),
        u.record(asset_id="a", level="actual_invoked_modified",
                 evidence={"script_sha256": "c" * 64, "run_record": "run1"}),
        u.record(asset_id="a", level="independently_verified",
                 evidence={"verify_report": "v", "report_sha256": "d" * 64}),
    ]
    assert all(r["status"] == "recorded" for r in rows)
    # 文字进 prompt（delivered）证据不足不能冒充实际调用
    bad = u.record(asset_id="a", level="actual_invoked_modified",
                   evidence={"prompt_sha256": "x"})
    assert bad["status"] == "unknown" and bad["level"] == "unknown"
    bad2 = u.record(asset_id="b", level="delivered", evidence={})
    assert bad2["status"] == "unknown"
    s = u.summary()
    assert s["levels"]["hit"]["count"] == 1
    assert s["levels"]["delivered"]["count"] == 1
    assert s["levels"]["observed_read"]["count"] == 1
    assert s["levels"]["actual_invoked_modified"]["count"] == 1
    assert s["levels"]["independently_verified"]["count"] == 1
    assert s["unknown"] == 2
    assert "不自动声称因果增益" in s["note"]
