"""B3 离线可测部分：T4b 卡构造/白名单/脱敏 + 真实回调状态库校验（不触网）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from orchestrator.product.feishu_live import PRODUCT_MARKER, CallbackStore
from orchestrator.product.t4b_live import (
    T4B_CARD_VERSION, T4B_EXPIRES_AT_MS, T4B_TASK_ID, _media_list,
    build_t4b_card)

SUMMARY = Path("/mnt/artifacts/simpraxis/product/preview/q34c_m1/result_summary.json")
MEDIA = Path("/mnt/artifacts/simpraxis/product/preview/q34c_m1/media")


def _value(action="accept_findings", **over):
    v = {
        "product": PRODUCT_MARKER, "card_kind": "t4b_replay",
        "task_id": T4B_TASK_ID, "card_version": T4B_CARD_VERSION,
        "expires_at_ms": T4B_EXPIRES_AT_MS, "action": action,
        "callback_id": "t4b-cb-1", "purpose": "t4b_replay",
    }
    v.update(over)
    return v


def _store_with_card(tmp_path):
    st = CallbackStore(tmp_path / "state.sqlite",
                       log_path=tmp_path / "callbacks.jsonl")
    st.register_card(
        card_key="t4b-replay:v1", card_kind="t4b_replay",
        task_id=T4B_TASK_ID, card_version=T4B_CARD_VERSION,
        recipient="ou_owner", sent_at_ms=1000,
        expires_at_ms=T4B_EXPIRES_AT_MS,
        expected={"task_id": T4B_TASK_ID}, card={"schema": "2.0"},
        message_id="om_1", open_chat_id="oc_1", schema_name="2.0")
    return st


def test_t4b_card_builder_12_images_and_whitelist_dry_run(tmp_path):
    summary = json.loads(SUMMARY.read_text(encoding="utf-8"))
    media = _media_list(summary, MEDIA)
    assert len(media) == 12
    images = [{"img_key": f"img_{i}", "name": m["name"],
               "caption": m["caption"], "what_it_shows": m["what_it_shows"]}
              for i, m in enumerate(media)]
    card = build_t4b_card(summary, images)
    assert card["schema"] == "2.0"
    text = json.dumps(card, ensure_ascii=False)
    # 重要授权标注 / 必保事实
    assert "联调，不入库" in text
    assert "25/25 项约定检查" in text
    assert "按已约定的范围完成了五个场景的物理孪生检查" in text
    assert "真实视频物理参数校准不在本次完成范围" in text
    assert "Q34C_ESTABLISHED（在 SL-01 范围内）" in text
    assert "视频未留存" in text or "证据包内无视频文件" in text
    assert "不作任何正式批准" in text
    assert "2026-12-19 24:00 +08:00" in text
    # 12 张图都在卡内
    imgs = [e for e in card["body"]["elements"] if e.get("tag") == "img"]
    assert len(imgs) == 12
    # 不含主机路径/凭据名
    for bad in ("/mnt/", "/home/", "vipuser", "ANTHROPIC_", "FEISHU_"):
        assert bad not in text, bad
    # 两个联调动作按钮（仅记日志，不作正式批准），无公开/Git 推送按钮
    buttons = [e for e in card["body"]["elements"]
               if e.get("tag") == "form"][0]["elements"]
    vals = [b["value"]["action"] for b in buttons if b.get("tag") == "button"]
    assert vals == ["accept_findings", "reject"]
    assert all(b["value"]["product"] == PRODUCT_MARKER for b in buttons
               if b.get("tag") == "button")


def test_callback_store_t4b_rules_and_duplicate(tmp_path):
    st = _store_with_card(tmp_path)
    # 非本人点击 → 拒绝且零落库
    r = st.handle_callback(_value(), "hi", "ou_other", "om_1", "oc_1",
                           expected_operator="ou_owner", now_ms=2000)
    assert not r["ok"] and r["code"] == "UNAUTHORIZED_OPERATOR"
    assert st.callbacks() == []
    # 过期 → 拒绝零落库
    r2 = st.handle_callback(_value(), "hi", "ou_owner", "om_1", "oc_1",
                            expected_operator="ou_owner",
                            now_ms=T4B_EXPIRES_AT_MS + 1)
    assert not r2["ok"] and r2["code"] == "CALLBACK_EXPIRED"
    assert st.callbacks() == []
    # 未知动作 / 旧版 / 旧卡 message mismatch
    r3 = st.handle_callback(_value(action="approve"), "", "ou_owner", "om_1",
                            "oc_1", expected_operator="ou_owner", now_ms=2000)
    assert not r3["ok"] and r3["code"] == "UNKNOWN_DECISION"
    r4 = st.handle_callback(_value(card_version=0), "", "ou_owner", "om_1",
                            "oc_1", expected_operator="ou_owner", now_ms=2000)
    assert not r4["ok"] and r4["code"] == "CARD_VERSION_STALE"
    r5 = st.handle_callback(_value(), "", "ou_owner", "om_other", "oc_1",
                            expected_operator="ou_owner", now_ms=2000)
    assert not r5["ok"] and r5["code"] == "MESSAGE_MISMATCH"
    assert st.callbacks() == []
    # 合法联调回调：持久化但 formal_approval=0, kb_state=none，标注联调
    ok = st.handle_callback(_value(), "联调收到，图清晰", "ou_owner", "om_1",
                            "oc_1", expected_operator="ou_owner", now_ms=3000)
    assert ok["ok"] and ok["code"] == "RECORDED"
    assert ok["formal_approval"] is False
    assert ok["kb_state"] == "none" and ok["purpose"] == "t4b_replay"
    rows = st.callbacks(T4B_TASK_ID)
    assert len(rows) == 1
    # 重复回调：同 callback_id 不产生第二条决定，仅重复计数
    dup = st.handle_callback(_value(), "再次点击", "ou_owner", "om_1",
                             "oc_1", expected_operator="ou_owner", now_ms=4000)
    assert dup["ok"] and dup["duplicate"] is True
    assert dup["code"] == "DUPLICATE_IDEMPOTENT"
    rows2 = st.callbacks(T4B_TASK_ID)
    assert len(rows2) == 1 and rows2[0]["duplicate_count"] == 1
    log_lines = (tmp_path / "callbacks.jsonl").read_text().splitlines()
    assert len(log_lines) == 1
    st.close()


def test_callback_store_gate1_and_t6_version_rules(tmp_path):
    st = CallbackStore(tmp_path / "s.sqlite")
    st.register_card(card_key="g1", card_kind="gate1", task_id="pt-1",
                     card_version=2, recipient="ou_owner", sent_at_ms=1000,
                     expires_at_ms=10**15, expected={},
                     card={"schema": "2.0"}, message_id="om_g1",
                     open_chat_id="oc", schema_name="2.0")
    # 旧版卡不可覆盖新版（current_version=2 时 version=1 拒）
    v = {"product": PRODUCT_MARKER, "card_kind": "gate1",
         "task_id": "pt-1", "card_version": 1, "action": "approve",
         "callback_id": "g1-old", "expires_at_ms": 10**15}
    r = st.handle_callback(v, "x", "ou_owner", "om_g1", "oc",
                           expected_operator="ou_owner", current_version=2,
                           now_ms=5000)
    assert not r["ok"] and r["code"] == "CARD_VERSION_STALE"
    assert st.callbacks() == []
    # 拒绝缺意见
    v2 = dict(v, card_version=2, action="reject", callback_id="g1-rej")
    r2 = st.handle_callback(v2, "  ", "ou_owner", "om_g1", "oc",
                            expected_operator="ou_owner", current_version=2,
                            now_ms=5000)
    assert not r2["ok"] and r2["code"] == "REJECT_NOTES_REQUIRED"
    # 合法批准 → formal_approval=1
    v3 = dict(v, card_version=2, action="approve", callback_id="g1-ok")
    r3 = st.handle_callback(v3, "同意", "ou_owner", "om_g1", "oc",
                            expected_operator="ou_owner", current_version=2,
                            now_ms=5000)
    assert r3["ok"] and r3["formal_approval"] is True
    # T6 逐项卡：候选摘要不匹配拒；匹配 approve → 已签收待入库
    cid, cdig = "C1", "a" * 64
    st.register_card(card_key="t6-C1", card_kind="t6_item", task_id="pt-2",
                     card_version=1, recipient="ou_owner", sent_at_ms=1000,
                     expires_at_ms=10**15,
                     expected={"candidate_id": cid,
                               "candidate_version_digest": cdig},
                     card={"schema": "2.0"}, message_id="om_t6",
                     open_chat_id="oc", schema_name="2.0")
    tv = {"product": PRODUCT_MARKER, "card_kind": "t6_item",
          "task_id": "pt-2", "card_version": 1,
          "candidate_id": cid, "candidate_version_digest": "b" * 64,
          "action": "approve_kb_item", "callback_id": "t6-bad",
          "expires_at_ms": 10**15}
    rt = st.handle_callback(tv, "", "ou_owner", "om_t6", "oc",
                            expected_operator="ou_owner", now_ms=6000)
    assert not rt["ok"] and rt["code"] == "CANDIDATE_DIGEST_MISMATCH"
    tv2 = dict(tv, candidate_version_digest=cdig, callback_id="t6-ok")
    rt2 = st.handle_callback(tv2, "", "ou_owner", "om_t6", "oc",
                             expected_operator="ou_owner", now_ms=6000)
    assert rt2["ok"] and rt2["kb_state"] == "已签收，待入库"
    assert rt2["selection"] == {"candidate_id": cid,
                                "candidate_version_digest": cdig}
    st.close()
