"""T4a/AC12-13 离线部：卡片构造、独立状态库、回调校验/幂等/版本、通知重试对账。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from orchestrator.product.errors import ProductError
from orchestrator.product.feishu_offline import (
    MockFeishuTransport, NotificationManager, OfflineGateStore,
    build_result_card, sign_payload)


def _card(**over):
    kw = dict(
        task_id="pt-aaaaaaaaaaaa", card_version=1,
        result_summary={
            "verdict": "Q34C_ESTABLISHED（在 SL-01 范围内）",
            "scope": "按已约定范围完成五场景物理孪生检查",
            "checks": "25/25 项约定检查",
            "limitations": ["FC-03 已知限制", "视频未留存"],
            "rerun_entry": "evidence/closeup/REPORT.md §六",
            "key_values": {"检查通过": "25/25"},
        },
        candidates=[{"id": "C1", "title": "候选一",
                     "candidate_version_digest": "a" * 64}],
        media=[{"name": "fig1.png", "caption": "真实诊断图"}],
        report_url="/mnt/artifacts/simpraxis/product/x/report.html",
        attachments=[{"name": "report.html"}],
        video={"available": False},
        authorized_link_hosts=["reports.example.com"],
    )
    kw.update(over)
    return build_result_card(**kw)


def test_card_structure_links_attachments_and_decisions():
    card = _card()
    assert card["schema"] == "2.0"
    assert card["header"]["title"]["tag"] == "plain_text"
    assert card["link_check"]["reachable"] is False
    assert card["link_check"]["reason"] == "local_path_not_a_link"
    assert card["attachments"] == [{"name": "report.html",
                                    "kind": "authorized_attachment"}]
    text = json.dumps(card, ensure_ascii=False)
    assert "/mnt/artifacts" not in text  # 不把 /mnt 路径伪装为链接
    assert "视频未留存" in text
    # 三决定分离 + 无推送按钮
    ds = card["decision_schema"]
    assert set(ds) == {"decision_1_findings", "decision_2_kb_items",
                       "decision_3_public_request", "no_push_buttons"}
    assert ds["decision_2_kb_items"]["selected_only"][0]["candidate_id"] == "C1"
    assert "不含 Git/外发/公开/后续版本" in \
        ds["decision_2_kb_items"]["grant_scope"]
    assert ds["no_push_buttons"] is True
    flat = json.dumps(card, ensure_ascii=False)
    assert '"tag": "button"' not in flat
    assert "form_submit" not in flat
    # 授权可达链接
    c2 = _card(report_url="https://reports.example.com/r/1")
    assert c2["link_check"]["reachable"] is True
    c3 = _card(report_url="https://evil.example/r/1")
    assert c3["link_check"]["reachable"] is False
    assert "host_not_authorized" in c3["link_check"]["reason"]
    # 视频可用时附视频位
    c4 = _card(video={"available": True, "name": "run.mp4", "caption": "实跑"})
    assert any(e.get("tag") == "video" for e in c4["body"]["elements"])


def test_gate_store_requires_explicit_independent_db(tmp_path):
    with pytest.raises(ProductError) as ei:
        OfflineGateStore(None)
    assert ei.value.code == "GATE_DB_REQUIRED"
    for bad in ("/mnt/artifacts/simpraxis/phase1/state/pending_gates.db",
                "/mnt/artifacts/simpraxis/phase2/state/x.db"):
        with pytest.raises(ProductError) as ei2:
            OfflineGateStore(bad)
        assert ei2.value.code == "GATE_DB_FORBIDDEN"
    s = OfflineGateStore(tmp_path / "gate.sqlite")
    assert s.row_count() == 0


def _payload(**over):
    p = {
        "callback_id": "cb-1", "task_id": "t1", "card_version": 2,
        "approver_id": "human:owner", "action": "approve_kb_items",
        "human_notes": "同意", "expires_at_ms": 10_000_000_000_000,
        "selections": [{"candidate_id": "C1",
                        "candidate_version_digest": "a" * 64}],
        "source": "card_form",
    }
    p.update(over)
    return p


def _apply(store, p, **over):
    sign_secret = over.pop("_sign_secret", "sec")
    kw = dict(secret="sec", expected_task_id="t1", current_card_version=2,
              allowed_approver_id="human:owner",
              expected_candidates={"C1": "a" * 64}, now_ms=1000)
    kw.update(over)
    p = dict(p)
    p["signature"] = sign_payload(p, sign_secret)
    return store.apply_callback(p, **kw)


def test_callback_validation_rejections_zero_writes(tmp_path):
    store = OfflineGateStore(tmp_path / "g.sqlite")
    bads = [
        (_payload(), {"secret": "wrong", "_sign_secret": "sec"},
         "BAD_SIGNATURE"),
        (_payload(approver_id="human:other"), {}, "UNAUTHORIZED_APPROVER"),
        (_payload(expires_at_ms=999), {}, "CALLBACK_EXPIRED"),
        (_payload(card_version=1), {}, "CARD_VERSION_STALE"),
        (_payload(card_version=3), {}, "CARD_VERSION_UNKNOWN"),
        (_payload(action="unknown_action"), {}, "UNKNOWN_DECISION"),
        (_payload(task_id="other"), {}, "TASK_MISMATCH"),
        (_payload(selections=[{"candidate_id": "C1",
                               "candidate_version_digest": "b" * 64}]),
         {}, "CANDIDATE_DIGEST_MISMATCH"),
        (_payload(selections=[{"candidate_id": "C9",
                               "candidate_version_digest": "a" * 64}]),
         {}, "CANDIDATE_NOT_SELECTABLE"),
        (_payload(selections=[]), {}, "NO_ITEMS_SELECTED"),
        (_payload(action="reject", human_notes=""), {}, "REJECT_NOTES_REQUIRED"),
    ]
    for p, over, code in bads:
        r = _apply(store, p, **over)
        assert r["accepted"] is False and r["code"] == code, (code, r)
    assert store.row_count("decisions") == 0
    assert store.kb_approvals() == []


def test_callback_accept_only_reject_and_duplicate_idempotent(tmp_path):
    store = OfflineGateStore(tmp_path / "g.sqlite")
    # 仅认可成果：不写 KB
    r_acc = _apply(store, _payload(callback_id="cb-acc",
                                   action="accept_findings",
                                   selections=[]))
    assert r_acc["accepted"] and r_acc["kb_state"] == "none"
    # 拒绝
    r_rej = _apply(store, _payload(callback_id="cb-rej", action="reject",
                                   human_notes="不达标", selections=[]))
    assert r_rej["accepted"] and r_rej["decision"] == "rejected"
    assert r_rej["kb_state"] == "none"
    # 逐项同意：只授权所选版本，待入库
    r_ok = _apply(store, _payload(callback_id="cb-ok"))
    assert r_ok["accepted"] and r_ok["kb_state"] == "已签收，待入库"
    assert r_ok["selections"] == [{"candidate_id": "C1",
                                   "candidate_version_digest": "a" * 64}]
    # 重复回调只产生一次决定
    r_dup = _apply(store, _payload(callback_id="cb-ok"))
    assert r_dup["accepted"] and r_dup["duplicate"] is True
    assert store.row_count("decisions") == 3
    assert len(store.kb_approvals()) == 1
    # 补做请求：新建关联修订，原判不改
    r_redo = _apply(store, _payload(callback_id="cb-redo",
                                    action="request_redo",
                                    human_notes="请补做×", selections=[]))
    assert r_redo["accepted"] and r_redo["revision_id"].startswith("rev-")
    assert store.row_count("decisions") == 4
    assert store.row_count("revisions") == 1


def test_notification_failure_retry_and_unknown_reconcile(tmp_path):
    store = OfflineGateStore(tmp_path / "g.sqlite")
    tr = MockFeishuTransport("fail")
    mgr = NotificationManager(store, tr)
    card = _card()
    r1 = mgr.send(task_id="t1", notification_key="n1", recipient="owner",
                  card=card)
    assert r1["status"] == "failed" and r1["attempts"] == 1
    assert r1["local_report_readable"] is True
    r2 = mgr.send(task_id="t1", notification_key="n1", recipient="owner",
                  card=card)
    assert r2["status"] == "failed" and r2["attempts"] == 2
    # 结果不明：先对账才允许重试
    tr.mode = "unknown"
    r3 = mgr.send(task_id="t1", notification_key="n1", recipient="owner",
                  card=card)
    assert r3["status"] == "unknown"
    with pytest.raises(ProductError) as ei:
        mgr.send(task_id="t1", notification_key="n1", recipient="owner",
                 card=card)
    assert ei.value.code == "SEND_OUTCOME_UNKNOWN"
    # 对账：确认未送达 → 允许重试并送达
    rec = mgr.reconcile(task_id="t1", notification_key="n1",
                        confirmed_delivered=False)
    assert rec["status"] == "failed"
    tr.mode = "ok"
    r4 = mgr.send(task_id="t1", notification_key="n1", recipient="owner",
                  card=card)
    assert r4["status"] == "sent"
    # 已送达不再重发
    r5 = mgr.send(task_id="t1", notification_key="n1", recipient="owner",
                  card=card)
    assert r5["status"] == "sent" and r5["skipped"] is True
