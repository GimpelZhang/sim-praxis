"""T4b 真人飞书联调（授权一轮；联调，不入库；回调只记日志）。

授权白名单（用户 2026-12-19 逐字）：接收人=用户本人（FEISHU_RECEIVE_ID）；
内容=第一批 Q34c 报告第一屏文字（已完成/25/25 限定语/限制/下一步）、
q34c_m1/media/ 12 张真实图、关键数值、复现入口、「联调，不入库」醒目标注；
有效期至 2026-12-19 24:00 +08:00；失败可重试同卡；回调只记日志不作正式批准。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from orchestrator.product.errors import ProductError
from orchestrator.product.feishu_live import (
    PRODUCT_MARKER, CallbackStore, gateway_from_product_env)
from orchestrator.product.sanitize import sanitize_text

T4B_TASK_ID = "t4b-replay"
T4B_CARD_VERSION = 1
#: 2026-12-19 24:00 +08:00 == 2026-12-19T16:00:00Z
T4B_EXPIRES_AT_MS = int(datetime(2026, 12, 19, 16, 0, 0,
                                 tzinfo=timezone.utc).timestamp() * 1000)
MASK_CAPTIONS = {
    "round_0_mask.png": ("闭环 round 0 掩码（与 round_0_rgb 配对）", "掩码图：与 round_0_rgb 同轮渲染对应。"),
    "round_5_mask.png": ("闭环 round 5 掩码（与 round_5_rgb 配对）", "掩码图：与 round_5_rgb 同轮渲染对应。"),
    "round_10_mask.png": ("闭环 round 10 掩码（与 round_10_rgb 配对）", "掩码图：与 round_10_rgb 同轮渲染对应。"),
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_t4b_card(summary: Mapping[str, Any],
                   images: list[dict[str, Any]],
                   *,
                   expires_at_ms: int = T4B_EXPIRES_AT_MS,
                   sent_iso: str | None = None,
                   card_version: int = T4B_CARD_VERSION) -> dict[str, Any]:
    """构造 T4b 联调卡（schema 2.0；仅白名单内容；无推送按钮）。"""
    res = summary.get("result") or {}
    ts = sent_iso or _now_iso()
    raw_texts = [
        str(res.get("headline", "")),
        str(res.get("scope_statement", "")),
        str(res.get("checks_statement", "")),
        str(res.get("history_note", "")),
        "已完成：" + "；".join(str(x) for x in res.get("what_done") or []),
        "限制/未完成：" + "；".join(str(x) for x in res.get("what_not_done") or []),
        "下一步：" + "；".join(str(x) for x in res.get("what_next") or []),
    ]
    safe = []
    for t in raw_texts:
        s, _ = sanitize_text(t, extra_terms=("vipuser",))
        safe.append(s)
    key_numbers = (
        "**关键数值**：25/25 项约定检查（E1–E4 23/23 + E5 报告轴 2 项；"
        "checks 计数，不表述为五个场景全部指标测过）；五个场景物理孪生检查完成，"
        "其中一个场景生成两个变体（cousins 2 表亲）；改进曲线 r0 24/25 → r1 25/25；"
        "FC-05 实例 1→0；FC-03 2 实例（已知限制）；判词 Q34C_ESTABLISHED（在 SL-01 范围内）"
        "；历史回放，Q34c 结案于 2026-12-18")
    sign_note = (
        "**联调，不入库**（T4b 真人联调，仅此一轮；有效期至 2026-12-19 24:00 +08:00；"
        "本卡决定只记日志，**绝不作任何正式批准**，不授权入库/Git/外发/公开/后续版本）")
    elements: list[dict[str, Any]] = [
        {"tag": "div", "text": {"tag": "lark_md", "content": sign_note}},
        {"tag": "div", "text": {"tag": "lark_md", "content":
            f"**{safe[0]}**\n\n{safe[1]}\n\n"
            f"**已完成（{safe[2]}）**：{safe[4].replace('已完成：', '')}\n\n"
            f"**限制（哪些没做）**：{safe[5].replace('限制/未完成：', '')}\n\n"
            f"{safe[3]}\n\n**下一步**：{safe[6].replace('下一步：', '')}"}},
        {"tag": "div", "text": {"tag": "lark_md", "content": key_numbers}},
        {"tag": "div", "text": {"tag": "lark_md",
            "content": "**真实实图（q34c_m1/media 的 12 张真实图副本）**"}},
    ]
    for img in images:
        elements.append({
            "tag": "img",
            "img_key": str(img["img_key"]),
            "alt": {"tag": "plain_text",
                    "content": str(img.get("caption", img.get("name", "")))},
        })
        elements.append({
            "tag": "div",
            "text": {"tag": "lark_md",
                     "content": f"_{img.get('caption', img.get('name', ''))}"
                                f"：{img.get('what_it_shows', '')}_"},
        })
    elements.append({
        "tag": "div",
        "text": {"tag": "lark_md",
                 "content": "**复现入口**：`evidence/closeout/REPORT.md` §六"
                            "（历史证据回放；本卡不附主机路径；复跑说明见该副本）"},
    })
    base_value = {
        "product": PRODUCT_MARKER,
        "card_kind": "t4b_replay",
        "task_id": T4B_TASK_ID,
        "card_version": int(card_version),
        "expires_at_ms": int(expires_at_ms),
        "purpose": "t4b_replay",
    }
    elements.append({
        "tag": "form",
        "name": "t4b_replay_form",
        "elements": [
            {"tag": "input", "name": "feedback",
             "input_type": "multiline_text",
             "placeholder": {"tag": "plain_text",
                             "content": "联调意见（选填；仅记日志，不入库）"},
             "max_length": 1000, "required": False},
            {"tag": "button", "name": "t4b_ack",
             "text": {"tag": "plain_text",
                      "content": "联调确认（仅记日志，不作正式批准）"},
             "type": "primary", "action_type": "form_submit",
             "value": {**base_value, "callback_id": "t4b-replay-ack",
                       "action": "accept_findings"}},
            {"tag": "button", "name": "t4b_reject",
             "text": {"tag": "plain_text", "content": "联调打回（仅记日志）"},
             "type": "danger", "action_type": "form_submit",
             "value": {**base_value, "callback_id": "t4b-replay-reject",
                       "action": "reject"}},
        ],
    })
    return {
        "schema": "2.0",
        "config": {"update_multi": True, "wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text",
                             "content": "【SimPraxis】T4b 联调，不入库｜Q34c 结果报告预览"},
                   "template": "orange"},
        "body": {"elements": elements},
    }


def _media_list(summary: Mapping[str, Any], media_dir: Path) -> list[dict[str, Any]]:
    res = summary.get("result") or {}
    by_name: dict[str, dict[str, Any]] = {}
    for m in res.get("media") or []:
        by_name[Path(str(m.get("path", ""))).name] = {
            "caption": str(m.get("caption", "")),
            "what_it_shows": str(m.get("what_it_shows", "")),
        }
    names = sorted(p.name for p in media_dir.iterdir()
                   if p.is_file() and not p.is_symlink())
    out = []
    for name in names:
        meta = by_name.get(name)
        if meta is None and name in MASK_CAPTIONS:
            cap, shows = MASK_CAPTIONS[name]
            meta = {"caption": cap, "what_it_shows": shows}
        if meta is None:
            meta = {"caption": name, "what_it_shows": "真实图副本"}
        out.append({"name": name, "path": str(media_dir / name),
                    "caption": meta["caption"],
                    "what_it_shows": meta["what_it_shows"]})
    return out


def send_t4b(*, evidence_dir: "str | Path", summary_path: "str | Path",
             media_dir: "str | Path", timeout_s: float = 0.0,
             start_ws: bool = True, dry_run: bool = False) -> dict[str, Any]:
    ev = Path(evidence_dir)
    ev.mkdir(parents=True, exist_ok=True, mode=0o700)
    summary = json.loads(Path(summary_path).read_text(encoding="utf-8"))
    media = _media_list(summary, Path(media_dir))
    if len(media) != 12:
        raise ProductError("T4B_MEDIA_COUNT", f"授权 12 张图，实得 {len(media)}")
    receipt_path = ev / "t4b_receipt.json"
    if dry_run:
        card = build_t4b_card(summary, [
            {"img_key": f"<dry-{m['name']}>", "name": m["name"],
             "caption": m["caption"], "what_it_shows": m["what_it_shows"]}
            for m in media])
        return {"dry_run": True, "card": card, "media": [
            {k: v for k, v in m.items() if k != "path"} for m in media]}
    store = CallbackStore(ev / "callback_state.sqlite", log_path=ev / "callbacks.jsonl")
    gw = gateway_from_product_env(
        callback_store=store, evidence_dir=ev, run_dir=ev,
        version_resolver=lambda _v: T4B_CARD_VERSION, start_ws=start_ws)
    try:
        if start_ws:
            time.sleep(2.0)  # 等长连接建立后再发卡，避免立即点击漏回调
        images = []
        for m in media:
            img_key = gw.upload_image_file(m["path"])
            sha = hashlib.sha256(Path(m["path"]).read_bytes()).hexdigest()
            images.append({"name": m["name"], "sha256": sha,
                           "caption": m["caption"],
                           "what_it_shows": m["what_it_shows"],
                           "img_key": img_key})
        now_iso = _now_iso()
        card = build_t4b_card(summary, images, sent_iso=now_iso)
        (ev / "t4b_card_sent.json").write_text(
            json.dumps(card, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8")
        sent = gw.send_product_card(
            card, card_key="t4b-replay:v1", card_kind="t4b_replay",
            task_id=T4B_TASK_ID, card_version=T4B_CARD_VERSION,
            expires_at_ms=T4B_EXPIRES_AT_MS,
            expected={"task_id": T4B_TASK_ID})
        receipt = {
            "schema": "simpraxis.product.t4b_receipt.v1",
            "sent_at_iso": now_iso,
            "expires_at_iso": "2026-12-19T16:00:00Z",
            "authorization": "T4b 联调一轮（联调，不入库；回调只记日志不作正式批准）",
            "message_id": sent.get("message_id"),
            "open_chat_id": sent.get("chat_id"),
            "schema_used": sent.get("schema"),
            "images": [{k: v for k, v in im.items() if k != "img_key"}
                       for im in images],
            "image_count": len(images),
            "formal_approval": False,
        }
        receipt_path.write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8")
        try:
            os.chmod(receipt_path, 0o600)
        except OSError:
            pass
        callbacks: list[dict[str, Any]] = []
        if timeout_s > 0 and start_ws:
            deadline = time.time() + timeout_s
            while time.time() < deadline:
                callbacks = store.callbacks(T4B_TASK_ID)
                if callbacks:
                    break
                time.sleep(1.0)
        return {"receipt": receipt, "callbacks": callbacks,
                "store": str(store.path), "log": str(store.log_path)}
    finally:
        if start_ws:
            try:
                gw.stop_ws()
            except Exception:  # noqa: BLE001
                pass
        gw.close()
        store.close()



def listen_t4b(*, evidence_dir: "str | Path", timeout_s: float = 120.0
               ) -> dict[str, Any]:
    """启动 WS 监听 T4b 回调（联调；只记日志，不发送新卡）。"""
    ev = Path(evidence_dir)
    store = CallbackStore(ev / "callback_state.sqlite",
                          log_path=ev / "callbacks.jsonl")
    gw = gateway_from_product_env(
        callback_store=store, evidence_dir=ev, run_dir=ev,
        version_resolver=lambda _v: T4B_CARD_VERSION, start_ws=True)
    try:
        time.sleep(2.0)
        deadline = time.time() + max(0.0, float(timeout_s))
        while True:
            cbs = store.callbacks(T4B_TASK_ID)
            if cbs:
                return {"callbacks": cbs, "status": "received"}
            if time.time() >= deadline:
                return {"callbacks": [], "status": "timeout",
                        "receipt_exists": (ev / "t4b_receipt.json").is_file()}
            time.sleep(1.0)
    finally:
        try:
            gw.stop_ws()
        except Exception:  # noqa: BLE001
            pass
        gw.close()
        store.close()


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(prog="orchestrator.product.t4b_live")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("send")
    s.add_argument("--evidence-dir", required=True)
    s.add_argument("--summary", required=True)
    s.add_argument("--media-dir", required=True)
    s.add_argument("--timeout", type=float, default=0.0)
    s.add_argument("--no-ws", action="store_true")
    s.add_argument("--dry-run", action="store_true")
    ls = sub.add_parser("listen")
    ls.add_argument("--evidence-dir", required=True)
    ls.add_argument("--timeout", type=float, default=120.0)
    ns = ap.parse_args(argv)
    try:
        if ns.cmd == "listen":
            out = listen_t4b(evidence_dir=ns.evidence_dir,
                             timeout_s=ns.timeout)
        else:
            out = send_t4b(
                evidence_dir=ns.evidence_dir, summary_path=ns.summary,
                media_dir=ns.media_dir, timeout_s=ns.timeout,
                start_ws=not ns.no_ws, dry_run=ns.dry_run)
    except ProductError as exc:
        json.dump({"error": exc.code, "detail": exc.detail}, sys.stdout,
                  ensure_ascii=False)
        print()
        return 2
    json.dump(out, sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
