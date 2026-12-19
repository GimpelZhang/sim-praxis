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
from orchestrator.product.t5_verifier import HOST_XML, T5_CRITERIA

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


def create_b3_task(store: TaskStore, *, submission_key: str,
                   statement: str, track: int, title: str,
                   toolchain: str | None = None,
                   question_no: int | None = None) -> dict[str, Any]:
    task, created = store.create_task(
        submission_key=submission_key, statement=statement, track=track,
        question_no=question_no, toolchain=toolchain, title=title,
        question_snapshot=None,
        budget=b3_config().budget_dict,
        environment={"mode": "b3_live", "image": "simpraxis/track-base:t12-mujoco315",
                     "network": "internal+allowlist-proxy"},
        external_contact_scope=["model provider endpoint only"],
        media_scope=["frames", "video", "report"])
    return task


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


def t5_contract_text() -> str:
    return f"""# T5 工单 A 契约（冻结；宿主验收按此契约）

## 一、建议工单 A（用户一句话交办）
{T5_STATEMENT}

## 二、冻结物理模型契约（宿主独立重算逐字节同模型；可据此写 slide_scene.xml）
```xml
{HOST_XML.rstrip()}
```
- 每步协议（与宿主一致）：state[0]=(initial_pos_m, initial_vel_mps)；
  对 i=0..steps-1：`data.ctrl[0] = command_forces_n[i]`，
  `data.qfrc_applied[0] = sum(force_n for disturbances with start_step<=i<end_step)`，
  `mujoco.mj_step(model, data)`，记录 `applied_forces_n[i]=data.actuator_force[0]`，
  下一状态 `positions_m[i+1]=data.qpos[0]`, `velocities_mps[i+1]=data.qvel[0]`，
  随后 `data.qfrc_applied[0]=0`。
- 标准：mass 1 kg；直接驱动力上限 ±10 N（command 与 applied 均须有限且
  |·|≤10）；dt 2 ms；steps 1,500（共 3 s）；无重力轴向分量/无摩擦/阻尼；
  integrator Euler；目标 target_m 从场景 JSON 读取。
- 停稳判据（宿主用独立重算状态核验）：所有状态有限；末 0.2 s（最后 100 步，
  含终点共 101 个状态）持续满足 `|pos - target_m| <= 0.002 m` 且
  `|vel| <= 0.01 m/s`；实际力不越界。宿主独立重算位置/速度最大绝对差
  ≤1e-8（applied force 同）；任一不符即拒。

## 三、交付物（均在 /work 下）
1. `slide_scene.xml`（可由工具读取；与冻结契约一致）
2. `strategy.py`：可替换控制策略模块，暴露
   `compute_force(pos, vel, target, dt, step, params=None) -> float`；
   默认策略必须根据位置与速度反馈计算（不得固定指令回放）。
3. `slide_tool.py`：CLI 契约
   `python slide_tool.py run --scenario <scenario.json> --out <trajectory.json> [--strategy <strategy.py>]`
   - 读入场景 JSON：`target_m`, `initial_pos_m`, `initial_vel_mps`,
     `steps`(默认1500), `dt_s`(默认0.002), `disturbances`（可选，每项
     `start_step,end_step,force_n`）。
   - 输出轨迹 JSON 必须含：`schema="simpraxis.product.t5_trajectory.v1"`,
     `scenario`（回显场景）, `positions_m`(1501), `velocities_mps`(1501),
     `command_forces_n`(1500), `applied_forces_n`(1500)。
   - `--strategy` 可替换策略模块（默认读取同目录 strategy.py）。
4. `batch/group_00.json` … `batch/group_07.json`：你自己跑的 8 组不同初态轨迹
   （满足每组起点距目标 0.10–0.30 m、初速绝对值 ≤0.2 m/s；每份为上述
   轨迹 JSON，含 `scenario` 回显）。
5. `batch/video.mp4`：真实渲染的**可播放视频**（≥10 KB，MP4）；以及
   `batch/frames/*.png` ≥4 张真实渲染 PNG 帧（≥1 KB，真实图像，禁止占位/伪造）。
6. `README.md`（安装/复跑入口、版本指纹、时序状态、逐步控制与实际执行力说明；
   不写主机绝对路径/凭据）与 `reproduce.sh`（一键复跑/批量/渲染入口）。
7. 环境：容器内已预装 Python 3 + MuJoCo 3.15；网络仅模型供应商白名单；
   禁止外部下载；所有产物只写 /work；不得访问 /work 以外宿主路径。

## 四、验收
宿主独立 `mj_step` 重算 + 隐藏初态 8 组复跑 + 隐藏中途扰动对照（有/无扰动
均停稳且控制动作有响应差异）+ 8 组 batch 检查 + 视频/帧检查 + 负控。
若首轮未过，按验收报告做最多 2 轮修复；每轮 fresh 会话受会话/时间/磁盘硬帽约束。
"""


def prepare_workspace_text(task_id: str, contract: str) -> str:
    return (f"# 任务 {task_id}\n\n{contract}\n")
