"""B3 实时工作流：T5/T7 任务书、Gate1 真人飞书卡与等待、会话工作区准备。"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.feishu_live import (
    PRODUCT_MARKER, CallbackStore, gateway_from_product_env)
from orchestrator.product.gate1 import (
    apply_decision, create_gate1_request)
from orchestrator.product.task_store import TaskStore

B3_ROOT = Path("/mnt/artifacts/simpraxis/product/b3_workflow")
B3_EVIDENCE = Path("/mnt/artifacts/simpraxis/product/b3_evidence")
FEISHU_STATE_DIR = B3_EVIDENCE / "feishu_state"


def b3_config() -> ProductConfig:
    owner = os.environ.get("FEISHU_RECEIVE_ID", "")
    return ProductConfig(
        root=B3_ROOT,
        track1_bank=Path("/home/vipuser/文档/track_1_samples.txt"),
        track2_bank=Path("/home/vipuser/文档/track_2_samples.txt"),
        external_contact_scope=["model provider endpoint only (allowlist proxy)"],
        human_approver_id=owner or "human:owner",
    )


def callback_store(evidence_dir: "str | Path | None" = None) -> CallbackStore:
    ev = Path(evidence_dir) if evidence_dir else FEISHU_STATE_DIR
    ev.mkdir(parents=True, exist_ok=True, mode=0o700)
    return CallbackStore(ev / "callback_state.sqlite",
                         log_path=ev / "callbacks.jsonl")


def build_gate1_card(*, task: Mapping[str, Any], req, title: str,
                     checklist: list[str], budget: Mapping[str, Any],
                     environment: Mapping[str, Any],
                     external_scope: list[str], media_scope: list[str],
                     expires_at_ms: int, callback_prefix: str) -> dict[str, Any]:
    base = {
        "product": PRODUCT_MARKER, "card_kind": "gate1",
        "task_id": task["task_id"], "card_version": int(task["version"]),
        "bound_digest": req.bound_digest, "expires_at_ms": int(expires_at_ms),
    }
    md = (
        f"**任务**：{task['statement']}\n\n"
        f"**轨道**：track_{task['track']}　**任务号**：`{task['task_id']}`\n\n"
        "**验收清单（冻结）**：\n" + "\n".join(f"- {x}" for x in checklist)
        + "\n\n**预算硬帽**：≤6 fresh 会话（含修复与恢复新启）/ 2 轮修复 / "
        "90 分钟活动时间 / 增量磁盘 5 GiB；/mnt 可用 <20 GiB 即停并交付。\n\n"
        "**执行环境**：容器 `simpraxis/track-base:t12-mujoco315`（隔离内网 + "
        "白名单代理），新工作区 `/work`；只读投递任务书/契约。\n\n"
        "**预计外联**：仅模型供应商端点（白名单代理）；无其他外网。\n\n"
        "**结果去向**：用户本人；本卡**只批准开始执行**（Gate1）；结果卡/"
        "入库/公开另行请示，本批准不授权入库、Git 或公开。\n\n"
        "**No Fake Approval**：批准前启动数=0；批准绑定本摘要，任何目标/"
        "范围/预算改变须重新批准。")
    elements = [
        {"tag": "div", "text": {"tag": "lark_md", "content": md}},
        {"tag": "form", "name": "gate1_b3_form", "elements": [
            {"tag": "input", "name": "feedback",
             "input_type": "multiline_text",
             "placeholder": {"tag": "plain_text",
                             "content": "真人意见（批准可选，打回必填）"},
             "max_length": 1000, "required": False},
            {"tag": "button", "name": "gate1_approve",
             "text": {"tag": "plain_text", "content": "批准（Gate1 开始执行）"},
             "type": "primary", "action_type": "form_submit",
             "value": {**base, "action": "approve",
                       "callback_id": f"{callback_prefix}-approve"}},
            {"tag": "button", "name": "gate1_reject",
             "text": {"tag": "plain_text", "content": "打回并填写理由"},
             "type": "danger", "action_type": "form_submit",
             "value": {**base, "action": "reject",
                       "callback_id": f"{callback_prefix}-reject"}},
        ]},
    ]
    return {"schema": "2.0",
            "config": {"update_multi": True, "wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": title},
                       "template": "blue"},
            "body": {"elements": elements}}


def send_gate1_and_wait(store: TaskStore, task_id: str, *,
                        title: str, checklist: list[str],
                        environment: Mapping[str, Any],
                        timeout_s: float = 240.0,
                        evidence_dir: "str | Path | None" = None
                        ) -> dict[str, Any]:
    """发真实 Gate1 飞书卡并等待真人回调（绝不代批）。"""
    cfg = b3_config()
    req = create_gate1_request(
        store, task_id, checklist=checklist, environment=environment,
        external_contact_scope=list(cfg.external_contact_scope),
        media_scope=["frames", "video", "report"])
    task = store.get_task(task_id)
    expires = int(datetime.now(timezone.utc).timestamp() * 1000) + 24 * 3600 * 1000
    card = build_gate1_card(
        task=task, req=req, title=title, checklist=checklist,
        budget=task.get("budget") or {}, environment=environment,
        external_scope=list(cfg.external_contact_scope),
        media_scope=["frames", "video", "report"], expires_at_ms=expires,
        callback_prefix=f"gate1-{task_id}-v{task['version']}")
    cstore = callback_store(evidence_dir)
    gw = gateway_from_product_env(
        callback_store=cstore,
        evidence_dir=Path(evidence_dir or FEISHU_STATE_DIR),
        run_dir=Path(evidence_dir or FEISHU_STATE_DIR),
        version_resolver=lambda _v: int(task["version"]), start_ws=True)
    try:
        time.sleep(2.0)
        sent = gw.send_product_card(
            card, card_key=f"gate1:{task_id}:v{task['version']}",
            card_kind="gate1", task_id=task_id,
            card_version=int(task["version"]), expires_at_ms=expires,
            expected={"task_id": task_id,
                      "bound_digest": req.bound_digest})
        deadline = time.time() + max(0.0, float(timeout_s))
        cb = None
        while time.time() < deadline:
            rows = [r for r in cstore.callbacks(task_id)
                    if r["card_kind"] == "gate1"]
            if rows:
                cb = rows[-1]
                break
            time.sleep(1.0)
        if cb is None:
            return {"status": "timeout_waiting_callback",
                    "task_id": task_id, "message_id": sent.get("message_id"),
                    "bound_digest": req.bound_digest}
        payload = {
            "task_id": task_id,
            "bound_digest": req.bound_digest,
            "expires_at_ms": expires,
            "action": "approve" if cb["action"] == "approve" else "reject",
            "approver_id": cb["operator_open_id"],
            "source": "human_card",
            "human_text": cb["human_notes"],
            "nonce": cb["callback_id"],
        }
        res = apply_decision(store, task_id, payload, config=cfg)
        return {"status": "callback",
                "callback": cb, "decision": res.to_dict(),
                "message_id": sent.get("message_id"),
                "bound_digest": req.bound_digest}
    finally:
        try:
            gw.stop_ws()
        except Exception:  # noqa: BLE001
            pass
        gw.close()
        cstore.close()


T5_STATEMENT = (
    "用 MuJoCo 做一台能根据位置和速度反馈停到目标点的直线滑台。"
    "批量跑不同初态，给我视频和可复用的轨迹工具。")

T5_CHECKLIST = [
    "冻结物理契约：水平单轴/SI/无重力轴向分量/无摩擦阻尼/质量 1 kg/驱动力 ±10 N/"
    "步长 2 ms/每组 1,500 步",
    "可复用轨迹工具 slide_tool.py（场景 JSON→轨迹 JSON；可替换策略 strategy.py）",
    "自交 8 组初态（距目标 0.10–0.30 m、|v0|≤0.2 m/s）轨迹全有限、末 0.2 s 持续 "
    "|x-target|≤2 mm 且 |v|≤0.01 m/s 且力不越界",
    "宿主独立 mj_step 重算同输入位置/速度最大绝对差 ≤1e-8；宿主隐藏初态与中途扰动复跑通过且反馈响应有差异",
    "真实渲染帧 + 可播放视频 + 安装/复跑入口/README/版本指纹/时序状态/逐步控制与实际执行力",
    "负控：打乱控制-轨迹对应/禁用反馈/伪造成功标志均被拒绝（仪器先于正式单正负控通过并冻结）",
]


