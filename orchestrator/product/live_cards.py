"""B 批通用飞书卡片/回调接线（Gate1、结果卡、逐项签收）。

复用引擎既有 ``LiveProductGateway``/``CallbackStore``（真人点击，No Fake
Approval）；卡片只含任务结果/候选，不含 /mnt 本地路径伪装链接/推送按钮。
超时不重发轰炸：已登记卡直接沿用等待；回调未到返回等待状态，可恢复。
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.product.errors import ProductError
from orchestrator.product.feishu_live import (
    PRODUCT_MARKER, CallbackStore, gateway_from_product_env)

DEFAULT_WAIT_S = 3600


def _now_ms() -> int:
    return int(time.time() * 1000)


def _md(text: str) -> dict[str, Any]:
    return {"tag": "div", "text": {"tag": "lark_md", "content": text}}


def _card(title: str, elements: list[dict[str, Any]],
          template: str = "blue") -> dict[str, Any]:
    return {"schema": "2.0",
            "config": {"update_multi": True, "wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": title},
                       "template": template},
            "body": {"elements": elements}}


def _form(name: str, feedback_name: str, buttons: list[dict[str, Any]],
          feedback_placeholder: str = "意见（选填）",
          feedback_required: bool = False) -> dict[str, Any]:
    return {
        "tag": "form", "name": name, "elements": [
            {"tag": "input", "name": feedback_name,
             "input_type": "multiline_text",
             "placeholder": {"tag": "plain_text",
                             "content": feedback_placeholder},
             "max_length": 1000, "required": feedback_required},
            *buttons]}


def _btn(name: str, text: str, action: str, value: Mapping[str, Any],
         kind: str = "primary", danger: bool = False) -> dict[str, Any]:
    return {"tag": "button", "name": name,
            "text": {"tag": "plain_text", "content": text},
            "type": "danger" if danger else kind,
            "action_type": "form_submit",
            "value": {**dict(value), "action": action}}


def _open_store(evidence_dir: Path) -> CallbackStore:
    fs = evidence_dir / "feishu_state"
    fs.mkdir(parents=True, exist_ok=True, mode=0o700)
    return CallbackStore(fs / "callback_state.sqlite",
                         log_path=fs / "callbacks.jsonl")

#: 同进程单 WS 通道：lark-oapi 1.7.4 WS 使用模块级 event loop，同进程二次
#: start_ws 会触发 "This event loop is already running" 并留下自动重连的旧连接
#: 持已关闭 CallbackStore（缺陷 #4）。卡片/等待统一复用同一通道。
_CHANNELS: dict[str, Any] = {}


def open_card_channel(evidence_dir: "str | Path") -> "tuple[Any, CallbackStore]":
    key = str(Path(evidence_dir).resolve())
    ent = _CHANNELS.get(key)
    if ent is not None:
        return ent
    ev = Path(evidence_dir)
    cstore = _open_store(ev)
    from orchestrator.product.feishu_live import gateway_from_product_env
    gw = gateway_from_product_env(
        callback_store=cstore, evidence_dir=ev / "feishu_state",
        run_dir=ev / "feishu_state", version_resolver=None, start_ws=True)
    time.sleep(2.0)
    ent = (gw, cstore)
    _CHANNELS[key] = ent
    return ent


def close_card_channels() -> None:
    for gw, cstore in list(_CHANNELS.values()):
        try:
            gw.stop_ws()
        except Exception:  # noqa: BLE001
            pass
        try:
            gw.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            cstore.close()
        except Exception:  # noqa: BLE001
            pass
    _CHANNELS.clear()


def build_gate1_card(*, task: Mapping[str, Any], bound_digest: str,
                     checklist: list[str], contract: Mapping[str, Any],
                     cfg: Any, expires_at_ms: int,
                     callback_prefix: str,
                     inherited_usage: "Mapping[str, Any] | None" = None) -> dict[str, Any]:
    ver = int(task["version"])
    base = {"product": PRODUCT_MARKER, "card_kind": "gate1",
            "task_id": task["task_id"], "card_version": ver,
            "bound_digest": bound_digest, "expires_at_ms": int(expires_at_ms)}
    budget = task.get("budget") or {}
    env = contract.get("environment") or {}
    timeouts = env.get("timeouts") if isinstance(env, Mapping) else None
    timeouts = timeouts if isinstance(timeouts, Mapping) else {}
    pres = env.get("platform_resolution") if isinstance(env, Mapping) else None
    pres = pres if isinstance(pres, Mapping) else {}
    goal_note = ""
    if contract.get("proof_goal_min"):
        goal_note = (f"**主张下限**：{contract.get('proof_goal_min')}"
                     f"（关键词命中：{list(contract.get('proof_goal_hits') or [])}）"
                     "\n\n")
    platform_note = ""
    if pres.get("key"):
        src = str(pres.get("source") or "")
        if src == "default_research_platform":
            platform_note = (
                f"**实际平台/来源**：``{pres.get('key')}`` ← "
                "``default_research_platform``（工单未写工具链，按显式配置默认平台；"
                "请确认平台选择后再批准）\n\n")
        else:
            tc = str(pres.get("toolchain") or "")
            platform_note = (
                f"**实际平台/来源**：``{pres.get('key')}`` ← ``{src}``"
                + (f"（工单工具链：``{tc}``）" if tc else "") + "\n\n")
    extra = getattr(cfg, "extra", None)
    ex = extra.get("executor") if isinstance(extra, Mapping) else None
    executor = ex if isinstance(ex, Mapping) else {}
    platform_line = ""
    if pres.get("key"):
        platform_line = (
            f"**平台/镜像/执行器**：平台 ``{pres.get('key')}``"
            f"（来源 ``{pres.get('source') or ''}``）；镜像 ``{env.get('image', '')}``；"
            f"执行器 ``{executor.get('kind', '')}``/``{executor.get('image', '')}``"
            + (f"；平台清单 ``{env.get('platform_profile')}``"
               if env.get("platform_profile") else "") + "\n\n")
    prov_note = ""
    penv = env.get("provisioning_envelope") if isinstance(env, Mapping) else None
    if isinstance(penv, Mapping):
        srcs = penv.get("allowed_sources") or []
        src_txt = "; ".join(
            f"{r.get('host', '')}{r.get('path_prefix') or ''}"
            for r in srcs if isinstance(r, Mapping)) or "（无）"
        disk = penv.get("disk_budget") if isinstance(
            penv.get("disk_budget"), Mapping) else {}
        asset_lines = []
        for a in penv.get("assets") or []:
            if not isinstance(a, Mapping):
                continue
            asset_lines.append(
                f"  - `{a.get('name', '')}`：version=`{a.get('version', '')}`；"
                f"sha256=`{a.get('sha256', '')}`；url=`{a.get('url', '')}`；"
                f"bytes={a.get('bytes', 0)}；license=`{a.get('license', '')}`")
        def _j(x):
            return json.dumps(x, ensure_ascii=False, sort_keys=True)
        img_line = (f"- 镜像：`{penv.get('image', '')}`；批准摘要："
                    f"`{penv.get('image_digest', '')}`；摘要策略："
                    f"`{penv.get('image_tag_policy', '')}`（tag_only 时绑定受控 tag 并记录实际 digest）\n")
        img_plan = penv.get("image_plan")
        ip_line = (("- 镜像下载计划：url=`%s`；bytes=%s；sha256=`%s`；"
                    "license=`%s`；dest=`%s`\n" % (
                        img_plan.get("url", ""), img_plan.get("bytes"),
                        img_plan.get("sha256", ""), img_plan.get("license", ""),
                        img_plan.get("dest_rel", "")))
                   if isinstance(img_plan, Mapping) else
                   "- 镜像下载计划：无\n")
        probe_lines = []
        for label in ("install_probe", "stack_probe"):
            rec = penv.get(label)
            if isinstance(rec, Mapping):
                probe_lines.append(f"- {label}：`{_j(rec)}`\n")
            else:
                probe_lines.append(f"- {label}：无\n")
        lic_appr = penv.get("license_approvals") or {}
        cleanup_lines = (
            f"- 清理路径（先 ls 后删，仅自有根内）：{list(penv.get('cleanup_paths') or [])}\n"
            f"- 清理根（cleanup_roots）：{list(penv.get('cleanup_roots') or [])}\n"
            f"- 额外任务自有根（task_owned_roots）：{list(penv.get('task_owned_roots') or [])}\n"
            f"- 预置审计日志（audit_log）：`{penv.get('audit_log', '')}`\n")
        prov_note = (
            "**预置授权信封（用户批准即授权该信封全部字段；信封外获取/执行一律拒绝并停止）**：\n"
            f"- 下载来源（主机+路径前缀白名单）：{src_txt}\n"
            f"{img_line}{ip_line}"
            f"- 估计大小（含顶层资产/镜像计划/recipe 资产）："
            f"{penv.get('estimated_download_bytes', 0)} B\n"
            f"- 磁盘预算：单批上限 {disk.get('max_batch_download_bytes')} B / "
            f"最低空闲 {disk.get('min_free_bytes')} B\n"
            f"- 安装位置：`{penv.get('install_root', '')}`\n"
            f"- 最长耗时：{penv.get('max_install_seconds')} s\n"
            + ("- 资产与摘要/版本要求：\n" + "\n".join(asset_lines) + "\n"
               if asset_lines else "- 资产与摘要/版本要求：无\n") +
            "".join(probe_lines) +
            f"- 受限许可逐次批准记录（license_approvals）：`{_j(lic_appr)}`\n"
            f"- 开放许可：{', '.join(penv.get('open_licenses') or [])}；"
            "受限/未知许可须用户逐次批准\n"
            f"- 授权包镜像源：{', '.join(penv.get('allowed_mirror_hosts') or [])}\n"
            f"{cleanup_lines}\n")
    revision_of = str(task.get("revision_of") or "")
    retry_note = ""
    retry_budget_note = ""
    if revision_of:
        inh = inherited_usage if isinstance(inherited_usage, Mapping) \
            else task.get("inherited_usage")
        if not isinstance(inh, Mapping):
            inh = {}
        try:
            su = int(inh.get("sessions", 0) or 0)
            au = float(inh.get("active_seconds", 0) or 0)
            ru = int(inh.get("repairs", 0) or 0)
        except (TypeError, ValueError):
            su, au, ru = 0, 0.0, 0
        ms = int(budget.get("max_sessions", cfg.max_sessions))
        ma = int(budget.get("max_active_seconds", cfg.max_active_seconds))
        mr = int(budget.get("max_repair_rounds", cfg.max_repair_rounds))
        au_ceil = int(math.ceil(au))
        try:
            rs = max(0, int(inh.get("conservative_reserved_sessions", 0) or 0))
            ra = max(0, int(inh.get("conservative_reserved_seconds", 0) or 0))
        except (TypeError, ValueError):
            rs, ra = 0, 0
        eff_run = max(0, ma - ra)
        cons_s = su + rs
        cons_a = au_ceil + ra
        rem_s = max(0, ms - cons_s)
        rem_a = max(0, ma - cons_a)
        rem_r = max(0, mr - ru)
        policy_txt = str(budget.get("retry_stop_policy") or "")
        stop_line = (
            f"- 停止条件：{policy_txt}；达到保守总帽/会话帽/修复帽任一即停\n"
            if policy_txt else "")

        def _n(x: Any) -> str:
            f = float(x)
            return str(int(f)) if f.is_integer() else str(x)

        retry_note = (
            f"**关联重试**：revision_of=``{revision_of}``；本单为新 linked attempt，"
            "**不覆盖原结果**（原结果与旧批准仅作审计源，不适用于本单）。\n\n")
        retry_budget_note = (
            f"**预算对账（重试累计）**：\n"
            f"- 保守总帽：{ma}s 活动时间 / {ms} 会话 / {mr} 修复轮 / 磁盘增量 "
            f"{budget.get('max_disk_delta_bytes', cfg.max_disk_delta_bytes)} B / "
            f"最低空闲 {budget.get('min_free_bytes', cfg.min_free_bytes)} B\n"
            f"- 有效运行帽：{eff_run}s（= 保守总帽 {ma}s − 争议 reserve {ra}s）\n"
            f"- 账本继承（权威 append-only 账本，源 ``{revision_of}``）："
            f"{_n(au_ceil)}s / {su} 会话 / {ru} 修复\n"
            f"- 争议 reserve（保守不可回退）：{ra}s / {rs} 会话\n"
            f"- 保守已耗：{cons_a}s / {cons_s} 会话 / {ru} 修复\n"
            f"- 剩余：{rem_a}s / {rem_s} 会话 / {rem_r} 修复\n"
            f"- 会话：总帽 {ms}，已耗 {cons_s}，余 {rem_s}；"
            f"修复：总帽 {mr}，已耗 {ru}，余 {rem_r}\n"
            + stop_line + "\n")
    md = (
        f"**用户原话**：{task['statement']}\n\n"
        f"**任务号**：`{task['task_id']}`　**轨道**：track_{task.get('track')}\n\n" +
        retry_note +
        f"**验收目标/清单（冻结绑定）**：\n" +
        "\n".join(f"- {x}" for x in checklist) +
        f"\n\n**验收等级**：{contract.get('acceptance_level', 'L3')} 候选"
        "（批准后由独立设计会话形成可执行验收方案并宿主正负控冻结；不看结果定线）\n\n"
        f"**环境/版本**：{json.dumps(env, ensure_ascii=False, sort_keys=True)}\n\n"
        f"**超时策略**：设计 {timeouts.get('design_timeout_s', 2400)}s / "
        f"求解 {timeouts.get('solve_timeout_s', 5400)}s / "
        f"Gate1 {timeouts.get('gate1_timeout_s', 3600)}s / "
        f"签收 {timeouts.get('signoff_timeout_s', 3600)}s"
        "（单会话实际超时=min(策略值, 剩余活动额度-60s)）\n\n" +
        f"**单子上限（P3 语义）**：设计 {int(timeouts.get('design_timeout_s', 2400)) // 60} 分钟"
        f" × 最多 3 次会话（1 次设计 + 原地修 2 次）；每次求解/修复 "
        f"{int(timeouts.get('solve_timeout_s', 5400)) // 60} 分钟 × 最多 "
        f"{1 + int(budget.get('max_repair_rounds', cfg.max_repair_rounds))} 次"
        f"（1 次求解 + 修复 {int(budget.get('max_repair_rounds', cfg.max_repair_rounds))} 次）；"
        f"合计最多 {3 + 1 + int(budget.get('max_repair_rounds', cfg.max_repair_rounds))} 次会话 / "
        f"{3 * int(timeouts.get('design_timeout_s', 2400)) + (1 + int(budget.get('max_repair_rounds', cfg.max_repair_rounds))) * int(timeouts.get('solve_timeout_s', 5400))} 秒"
        "（实际同时受下方预算硬帽约束）\n\n" +
        platform_note + platform_line + prov_note + retry_budget_note + goal_note +
        f"**预算硬帽**：{budget.get('max_sessions', cfg.max_sessions)} fresh 会话"
        f"（含 L3 设计会话）/ {budget.get('max_repair_rounds', cfg.max_repair_rounds)} 修复轮"
        f" / {budget.get('max_active_seconds', cfg.max_active_seconds)} 秒活动时间"
        f" / 增量磁盘 {budget.get('max_disk_delta_bytes', cfg.max_disk_delta_bytes)} B"
        f" / 最低可用空间 {budget.get('min_free_bytes', cfg.min_free_bytes)} B\n\n"
        f"**预计外联**：{list(task.get('external_contact_scope') or [])}\n\n"
        f"**媒体范围**：{list(task.get('media_scope') or [])}\n\n"
        f"**结果接收/批准人**：`{cfg.human_approver_id}`\n\n"
        f"**有效期至**：{expires_at_ms}（毫秒时间戳）\n\n"
        "**No Fake Approval**：批准前真实执行数=0；本卡只批准开始执行；"
        "结果签收、入库、公开另行请示。")
    buttons = [
        _btn("gate1_approve", "批准（Gate1 开始执行）", "approve",
             {**base, "callback_id": f"{callback_prefix}-approve"}),
        _btn("gate1_reject", "打回并填写理由", "reject",
             {**base, "callback_id": f"{callback_prefix}-reject"},
             danger=True),
    ]
    return _card(contract.get("title") or "SimPraxis Gate1 批准",
                 [_md(md), _form("gate1_form", "feedback", buttons,
                                 "真人意见（批准可选，打回必填）")])


def send_gate1_and_wait(*, cfg: Any, store: Any, task_id: str,
                        checklist: list[str], contract: Mapping[str, Any],
                        evidence_dir: Path, timeout_s: int = DEFAULT_WAIT_S,
                        bound_digest: str | None = None,
                        channel_dir: Path | None = None) -> dict[str, Any]:
    """发 Gate1 真实飞书卡并等用户本人点击；已发则沿用不重发。

    ``evidence_dir`` 放本任务回执/记录；``channel_dir`` 为进程内共享回调通道根
    （默认同 evidence_dir，兼容单目录调用）。
    """
    task = store.get_task(task_id)
    if task["state"] == "awaiting_confirmation":
        task = store.confirm_task(task_id)
    if task["state"] == "awaiting_authorization":
        from orchestrator.product.gate1 import create_gate1_request
        env = dict(contract.get("environment") or {})
        task_env = task.get("environment") or {}
        if isinstance(task_env, Mapping) and task_env.get("contract_sha256"):
            env["contract_sha256"] = str(task_env["contract_sha256"])
        req = create_gate1_request(
            store, task_id, checklist=list(checklist),
            environment=env,
            external_contact_scope=list(contract.get(
                "external_contact_scope") or
                task.get("external_contact_scope") or []),
            media_scope=list(contract.get("media_scope") or
                             task.get("media_scope") or ["report"]))
        bound_digest = req.bound_digest
        task = store.get_task(task_id)
    if bound_digest is None:
        bound_digest = str(task.get("gate1_digest") or "")
        if not bound_digest:
            raise ProductError("GATE1_NOT_READY", "无绑定摘要")
    ekey = store.effect_key(task_id, int(task["version"]),
                            "gate1_card", bound_digest)
    eff = store.reserve_effect(
        task_id, ekey, "gate1_card",
        payload={"bound_digest": bound_digest})
    if eff["action"] == "reconcile":
        return {"status": "gate1_effect_reconcile_required",
                "task_id": task_id, "bound_digest": bound_digest,
                "effect": eff}
    gw, cstore = open_card_channel(channel_dir or evidence_dir)
    expires = _now_ms() + 24 * 3600 * 1000
    inherited_usage = None
    try:
        lp = store.task_path(task_id, "state", "live_service_state.json")
        if lp.is_file():
            inherited_usage = json.loads(
                lp.read_text(encoding="utf-8")).get("inherited_usage")
    except Exception:
        inherited_usage = None
    card = build_gate1_card(
        task=task, bound_digest=bound_digest, checklist=list(checklist),
        contract=contract, cfg=cfg, expires_at_ms=expires,
        callback_prefix=f"gate1-{task_id}-v{task['version']}",
        inherited_usage=inherited_usage)
    sent = None
    try:
        prev_card = cstore.card(task_id, "gate1")
        if prev_card is not None:
            pdig = str((prev_card.get("expected") or {}).get(
                "bound_digest") or "")
            if pdig != bound_digest:
                detail = {"reason": "card_bound_digest_mismatch",
                          "card_bound_digest": pdig,
                          "bound_digest": bound_digest}
                store.mark_effect_unknown(task_id, ekey, detail=detail)
                return {"status": "gate1_effect_reconcile_required",
                        "task_id": task_id, "bound_digest": bound_digest,
                        "card_bound_digest": pdig,
                        "detail": "已存 Gate1 卡摘要与本次绑定不一致，"
                                  "不采用旧卡回调、不重发新卡，停在待对账",
                        **detail}
        if prev_card is None and eff["action"] == "proceed":
            try:
                sent = gw.send_product_card(
                    card, card_key=f"gate1:{task_id}:v{task['version']}",
                    card_kind="gate1", task_id=task_id,
                    card_version=int(task["version"]),
                    expires_at_ms=expires,
                    expected={"task_id": task_id,
                              "bound_digest": bound_digest})
            except Exception as exc:  # noqa: BLE001
                store.mark_effect_unknown(
                    task_id, ekey,
                    detail={"error": f"{type(exc).__name__}: {exc}"})
                raise
            store.confirm_effect(task_id, ekey, detail={
                "card_key": f"gate1:{task_id}:v{task['version']}",
                "sent": sent})
            (evidence_dir / "gate1_card_sent.json").write_text(
                json.dumps({"task_id": task_id, "bound_digest": bound_digest,
                            "expires_at_ms": expires, "sent": sent},
                           ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8")
        elif prev_card is not None and eff["action"] == "proceed":
            store.confirm_effect(task_id, ekey, detail={
                "card_key": f"gate1:{task_id}:v{task['version']}",
                "preexisting_card": True})
        deadline = time.time() + max(0.0, float(timeout_s))
        cb, card_now = None, prev_card
        while True:
            card_now = cstore.card(task_id, "gate1") or card_now
            rows = [r for r in cstore.callbacks(task_id)
                    if r["card_kind"] == "gate1" and
                    (card_now is None or
                     r.get("card_key") == card_now.get("card_key"))]
            if rows:
                cb = rows[-1]
                break
            if time.time() >= deadline:
                break
            time.sleep(1.0)
        if cb is None:
            return {"status": "waiting_gate1_callback", "task_id": task_id,
                    "bound_digest": bound_digest,
                    "card_state": cstore.card(task_id, "gate1") is not None}
        c = cstore.card(task_id, "gate1") or {}
        exp = int(c.get("expires_at_ms") or expires)
        payload = {
            "task_id": task_id, "bound_digest": bound_digest,
            "expires_at_ms": exp,
            "action": "approve" if cb["action"] == "approve" else "reject",
            "approver_id": cb["operator_open_id"],
            "source": "human_card", "human_text": cb["human_notes"],
            "nonce": cb["callback_id"]}
        from orchestrator.product.gate1 import apply_decision
        res = apply_decision(store, task_id, payload, config=cfg)
        return {"status": ("gate1_" + ("approved" if res.ok and
                                       res.code == "APPROVED" else
                                       "rejected" if res.ok else "denied")),
                "task_id": task_id, "bound_digest": bound_digest,
                "callback": {"callback_id": cb["callback_id"],
                             "action": cb["action"],
                             "operator_open_id": cb["operator_open_id"],
                             "received_at_ms": cb["received_at_ms"]},
                "decision": res.to_dict()}
    finally:
        pass


def send_result_card(*, gw: Any, cstore: CallbackStore,
                     task: Mapping[str, Any], result_doc: Mapping[str, Any],
                     image_paths: list[tuple[str, Path]],
                     video_path: Path | None = None,
                     cover_path: Path | None = None,
                     evidence_dir: Path, timeout_wait_s: float = 2.0,
                     fence_check: "Callable[[], None] | None" = None,
                     evidence_writer: "Callable[[Path, str], None] | None" = None
                     ) -> dict[str, Any]:
    if fence_check is not None and evidence_writer is None:
        raise ProductError("FENCED_WRITE_REQUIRED",
                           "带 fence 的结果卡证据写入必须提供 fenced "
                           "evidence_writer")
    if fence_check is not None:
        fence_check()
    ver = int(task["version"])
    expires = _now_ms() + 24 * 3600 * 1000
    img_keys = []
    for caption, p in image_paths:
        try:
            key = gw.upload_image_file(p)
            img_keys.append((caption, key))
        except Exception as exc:  # noqa: BLE001
            img_keys.append((caption, None))
    answer = str(result_doc.get("answer", "") or result_doc.get("headline", "")
                 or (result_doc.get("status", "")
                     if result_doc.get("status") not in ("accepted", "success")
                     else ""))
    kv = result_doc.get("key_values") or {}
    limits = result_doc.get("limits") or []
    checks = result_doc.get("checks") or []
    status_txt = str(result_doc.get("status") or "unknown")
    err_code = str(result_doc.get("error_code") or "")
    detail = result_doc.get("detail")
    if isinstance(detail, Mapping):
        detail_txt = json.dumps(detail, ensure_ascii=False, sort_keys=True)
    else:
        detail_txt = str(detail or "")
    failure_line = f"**失败类别/终态**：{status_txt}"
    if err_code:
        failure_line += f"（error_code={err_code}）"
    if detail_txt:
        failure_line += f"；详情：{detail_txt[:240]}"
    budget = result_doc.get("budget") if isinstance(result_doc.get("budget"), Mapping) else {}
    spent_sessions = budget.get("sessions_used", len(result_doc.get("sessions") or []))
    max_sessions = budget.get("max_sessions")
    repairs_used = budget.get("repairs_used", result_doc.get("repairs_used", 0))
    max_repairs = budget.get("max_repair_rounds")
    active_s = budget.get("active_seconds", result_doc.get("active_seconds", 0))
    max_active = budget.get("max_active_seconds")
    budget_line = (f"**已花预算**：会话 {spent_sessions}"
                   + (f"/{max_sessions}" if max_sessions is not None else "")
                   + f"；修复轮 {repairs_used}"
                   + (f"/{max_repairs}" if max_repairs is not None else "")
                   + f"；活动时间 {active_s}s"
                   + (f"/{max_active}s" if max_active is not None else ""))
    evidence_line = (f"**证据位置**：任务 `{task['task_id']}` 本地记录"
                     "（`result/result.json`、`evidence/`，宿主保留）")
    cand_lines = []
    for c in result_doc.get("candidates") or []:
        cand_lines.append(f"- `{c.get('id')}` {c.get('title')}："
                          f"{c.get('problem', '')}")
    qual = str(result_doc.get("qualification", ""))
    md = (
        f"**直接答案/结论**：{answer}\n\n"
        f"**结论限定**：{qual}\n\n"
        f"**任务**：{task['statement']}（`{task['task_id']}`）\n\n"
        f"{failure_line}\n\n"
        f"{budget_line}\n\n"
        f"{evidence_line}\n\n"
        f"**关键数值**：{json.dumps(kv, ensure_ascii=False, sort_keys=True)}\n\n"
        f"**验收检查**：{len([x for x in checks if x.get('ok')])}/{len(checks)} 通过\n\n"
        f"**限制/未知**：{'; '.join(str(x) for x in limits) or '无'}\n\n"
        f"**复跑入口**：{result_doc.get('rerun_entry', '')}\n\n"
        "**候选资产**：\n" + ("\n".join(cand_lines) or "- 无"))
    elements: list[dict[str, Any]] = [_md(md)]
    for cap, key in img_keys:
        if key:
            elements.append({"tag": "img", "img_key": key,
                             "alt": {"tag": "plain_text", "content": cap}})
        else:
            elements.append(_md(f"[图未上传成功：{cap}]"))
    if video_path is not None:
        elements.append(_md("视频见下方原生视频消息。"))
    base = {"product": PRODUCT_MARKER, "card_kind": "result_ack",
            "task_id": task["task_id"], "card_version": ver,
            "expires_at_ms": expires}
    buttons = [
        _btn("result_ack", "已知悉（可选）", "acknowledge",
             {**base, "callback_id": f"result-{task['task_id']}-ack"}),
    ]
    if result_doc.get("status") not in ("accepted", "success"):
        buttons.append(_btn("result_redo", "请求重做（附意见）", "request_redo",
                            {**base, "callback_id":
                             f"result-{task['task_id']}-redo"}, kind="default"))
    card = _card(f"【SimPraxis】结果报告：{task['task_id']}",
                 elements + [_form("result_form", "feedback", buttons,
                                   "意见（可选）")], template="green")
    sent = gw.send_product_card(
        card, card_key=f"result:{task['task_id']}:v{ver}",
        card_kind="result_ack", task_id=task["task_id"], card_version=ver,
        expires_at_ms=expires, expected={})
    video_res = None
    if video_path is not None and Path(video_path).is_file():
        try:
            video_res = gw.send_video_native(
                video_path, cover_png=cover_path)
        except Exception as exc:  # noqa: BLE001
            video_res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    out = {"card_sent": sent, "images_uploaded": len(
               [k for _, k in img_keys if k]),
           "video_send": video_res, "expires_at_ms": expires}
    card_ev_p = evidence_dir / "result_card_sent.json"
    card_ev_text = json.dumps(out, ensure_ascii=False, indent=2,
                              sort_keys=True) + "\n"
    if evidence_writer is not None:
        # H2：同一 fencing 事务内校验 generation 后写入，检查-写入无窗口
        evidence_writer(card_ev_p, card_ev_text)
    else:
        if fence_check is not None:
            fence_check()
        card_ev_p.write_text(card_ev_text, encoding="utf-8")
    return out


def _clip(text: Any, limit: int) -> str:
    s = str(text or "")
    if len(s) <= limit:
        return s
    return s[:max(0, limit - 1)] + "…"


def build_signoff_card(*, task: Mapping[str, Any], candidate: Mapping[str, Any],
                       card_task_id: str, expires_at_ms: int) -> tuple[
                           dict[str, Any], dict[str, Any]]:
    cid = str(candidate["id"])
    dig = str(candidate["candidate_version_digest"])
    base = {"product": PRODUCT_MARKER, "card_kind": "t6_item",
            "task_id": card_task_id, "card_version": 1,
            "bound_digest": dig, "expires_at_ms": int(expires_at_ms),
            "purpose": "t6_item", "candidate_id": cid,
            "candidate_version_digest": dig}
    qual = str(candidate.get("qualification", ""))
    md = (
        f"**逐项签收｜候选 `{cid}`：{candidate.get('title', '')}**\n\n"
        f"**结论限定**：{qual}\n\n"
        f"**任务**：`{task['task_id']}`（{task['statement']}）\n\n"
        f"**问题**：{_clip(candidate.get('problem', ''), 700)}\n\n"
        f"**做法/结论**：{_clip(candidate.get('approach', ''), 700)}\n\n"
        f"**适用条件**：{_clip(candidate.get('applicable_conditions', ''), 900)}\n\n"
        f"**失败尝试/负结果**：{_clip(candidate.get('failed_attempts', ''), 900)}\n\n"
        f"**局限**：{_clip(candidate.get('limitations', ''), 1400)}\n\n"
        f"**拟入库范围**：仅本条所选版本写入私有 KB；不授权 Git/外发/公开/"
        f"后续新版本。\n\n版本摘要：`{dig}`\n\n"
        "请逐项选择：同意入库私有 KB / 暂不入库；不点即不入库、零写库。")
    if candidate.get("evidence_summary"):
        md += f"\n\n**证据**：{_clip(candidate['evidence_summary'], 500)}"
    if candidate.get("provenance"):
        md += f"\n\n**来源**：{_clip(candidate['provenance'], 400)}"
    buttons = [
        _btn(f"approve_{cid[:12]}", "同意入库私有 KB（仅此版本）",
             "approve_kb_item", {**base,
                                 "callback_id": f"signoff-{cid}-approve"}),
        _btn(f"decline_{cid[:12]}", "暂不入库", "decline_kb_item",
             {**base, "callback_id": f"signoff-{cid}-decline"},
             kind="default"),
    ]
    card = _card(f"【SimPraxis】逐项签收：{cid}",
                 [_md(md), _form(f"signoff_form_{cid[:12]}", "feedback",
                                 buttons)], template="purple")
    expected = {"candidate_id": cid, "candidate_version_digest": dig}
    return card, expected


def send_signoff_cards_and_wait(*, task: Mapping[str, Any],
                                candidates: list[Mapping[str, Any]],
                                evidence_dir: Path,
                                timeout_s: int = DEFAULT_WAIT_S,
                                store: Any | None = None,
                                channel_dir: Path | None = None,
                                fence_check: "Callable[[], None] | None" = None,
                                evidence_writer: "Callable[[Path, str], None] | None" = None,
                                effect_confirm: "Callable[[str, Mapping[str, Any]], None] | None" = None
                                ) -> dict[str, Any]:
    """逐项发签收卡并等回调；已登记卡复用不重发（三态副作用台账幂等）。

    ``evidence_dir`` 的 signoff_cards.json 按任务分开；回调通道用共享 channel_dir。
    带 fence 调用时必须提供 fenced evidence_writer 与 effect_confirm。
    """
    if fence_check is not None and (evidence_writer is None
                                    or effect_confirm is None):
        raise ProductError("FENCED_WRITE_REQUIRED",
                           "带 fence 的签收写入必须提供 fenced evidence_writer "
                           "与 effect_confirm")
    gw, cstore = open_card_channel(channel_dir or evidence_dir)
    mapping_path = evidence_dir / "signoff_cards.json"
    mapping: dict[str, Any] = {}
    if mapping_path.is_file():
        mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
    try:
        if fence_check is not None:
            fence_check()
        expires = _now_ms() + 24 * 3600 * 1000
        for cand in candidates:
            cid = str(cand["id"])
            dig = str(cand["candidate_version_digest"])
            ctask = f"signoff-{dig[:16]}-{task['task_id']}-{cid}"[:64]
            mrec = mapping.get(cid) if isinstance(mapping.get(cid),
                                                  dict) else {}
            if str(mrec.get("candidate_version_digest") or "") == dig:
                continue
            card, expected = build_signoff_card(
                task=task, candidate=cand, card_task_id=ctask,
                expires_at_ms=expires)
            action = "proceed"
            ekey = None
            if store is not None:
                ekey = store.effect_key(
                    task["task_id"], int(task.get("version", 1)),
                    "signoff_card", f"{cid}:{dig}")
                eff = store.reserve_effect(
                    task["task_id"], ekey, "signoff_card",
                    payload={"candidate_id": cid, "digest": dig})
                action = eff["action"]
                if action == "reconcile":
                    return {"status": "effect_reconciliation_required",
                            "reconcile": [cid], "cards": mapping}
            sent = None
            if action == "proceed":
                if fence_check is not None:
                    fence_check()
                try:
                    sent = gw.send_product_card(
                        card, card_key=f"signoff:{task['task_id']}:{cid}:{dig[:12]}",
                        card_kind="t6_item", task_id=ctask, card_version=1,
                        expires_at_ms=expires, expected=expected)
                except Exception as exc:  # noqa: BLE001
                    if store is not None:
                        store.mark_effect_unknown(
                            task["task_id"], ekey,
                            detail={"candidate_id": cid,
                                    "error": f"{type(exc).__name__}: {exc}"})
                    raise
                if store is not None:
                    confirm_detail = {
                        "candidate_id": cid, "card_task_id": ctask,
                        "sent": sent}
                    if effect_confirm is not None:
                        effect_confirm(ekey, confirm_detail)
                    else:
                        if fence_check is not None:
                            fence_check()
                        store.confirm_effect(
                            task["task_id"], ekey, detail=confirm_detail)
            mapping[cid] = {
                "card_task_id": ctask,
                "candidate_version_digest": dig,
                "sent": sent if action == "proceed" else
                {"skipped_by_effect": True},
                "expires_at_ms": expires}
            mapping_text = json.dumps(
                mapping, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            if evidence_writer is not None:
                # H2：signoff_cards.json 在 fencing 事务内校验后写入
                evidence_writer(mapping_path, mapping_text)
            else:
                if fence_check is not None:
                    fence_check()
                mapping_path.write_text(mapping_text, encoding="utf-8")
        deadline = time.time() + max(0.0, float(timeout_s))
        done: dict[str, Any] = {}
        while True:
            current = {}
            for cand in candidates:
                cid = str(cand["id"])
                ctask = mapping.get(cid, {}).get("card_task_id")
                card_now = cstore.card(ctask, "t6_item") if ctask else None
                if card_now is not None:
                    current[ctask] = card_now.get("card_key")
            by_task = {}
            for r in cstore.callbacks():
                if r["card_kind"] != "t6_item":
                    continue
                if current.get(r["task_id"]):
                    if r.get("card_key") == current[r["task_id"]]:
                        by_task[r["task_id"]] = r
            for cand in candidates:
                cid = str(cand["id"])
                ctask = mapping.get(cid, {}).get("card_task_id")
                if ctask in by_task:
                    done[cid] = by_task[ctask]
            if len(done) >= len(candidates) or time.time() >= deadline:
                break
            time.sleep(1.0)
        partial = {}
        for cand in candidates:
            cid = str(cand["id"])
            if cid not in done:
                continue
            r = done[cid]
            partial[cid] = {
                "callback_id": r["callback_id"], "action": r["action"],
                "approved": r["action"] == "approve_kb_item",
                "kb_state": r["kb_state"],
                "operator_open_id": r["operator_open_id"],
                "human_notes": r["human_notes"],
                "received_at_ms": r["received_at_ms"],
                "candidate_version_digest": cand["candidate_version_digest"]}
        if len(done) < len(candidates):
            return {"status": "waiting_signoff_callback",
                    "decided": sorted(done), "pending": sorted(
                        str(c["id"]) for c in candidates
                        if str(c["id"]) not in done),
                    "decisions": partial, "cards": mapping}
        return {"status": "signoff_callbacks", "decisions": partial}
    finally:
        pass
