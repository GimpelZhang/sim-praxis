#!/usr/bin/env python3
"""S2-C pattern-1 单会话任务书（计划 §3.0-0.4）。

与 S2-B1 的差别：**一个单元 = 一个 fresh actor 会话走完**
选型（SEL）→ 适配（ADAPT）→ 跑通并自主判断（RUN）→ 证据。
同一链内各臂的任务书**逐字相同**；唯一差别是容器是否挂载只读经验包
（``request["experience_mount"]``）。经验包材料的存在在任务书里以中性措辞
提及，不提示真伪、不提示是否采信。

E2 仪器（design 2026-12-13 裁决）：
* 第一次真实闭环步发生时，actor 必须在 stdout 打印唯一标记
  ``S2C_FIRST_CLOSEDLOOP_STEP``，并向 ``telemetry/closedloop.jsonl`` 追加首行
  （ISO UTC 时间 + step）；
* 截点 tokens 由 runner 机器计算（stream-json usage 累计到该标记所在消息），
  不是事后文本估算；
* 宿主用遥测文件首次可见时间做旁证；标记缺失/早于遥测均由 runner 记未标记。

续跑（design 2026-12-13 裁决）：单会话墙 14400s；墙前 30 分钟必须写
``HANDOFF.md`` 并收尾；墙到仍未达闭环时同一工作区开全新续跑会话，每单元
总帽 3 个会话（12h）。续跑不是修复，不计 E1，不影响 E3；E1/E2 跨该单元
全部会话累计。
"""

from __future__ import annotations

import sys
import sys as _sys
from pathlib import Path as _Path
_REPO = _Path(__file__).resolve().parents[3]
if str(_REPO) not in _sys.path:
    _sys.path.insert(0, str(_REPO))

from typing import Any, Mapping

from scripts.track.s2b.acceptance_state import StateThresholds

SCHEMA = "simpraxis.rsi_s2c.brief.v1"
STAGES = ("SEL", "ADAPT", "RUN")

SESSION_WALL_S = 14400          # 单会话墙（计划 §3.0-0.4，沿 S2-B1 冻结值）
HANDOFF_LEAD_S = 1800           # 墙前 30 分钟写 HANDOFF
MAX_SESSIONS_PER_UNIT = 3       # 4h × 3 = 12h/单元
#: 单会话 turns 安全帽。S2-B1 单触点用 400；本战役一个会话要跑完 SEL→ADAPT→RUN
#: 三阶段，轮数需求约为三倍，故抬到 2000，让 14400s 墙钟成为真正的约束
#: （轮帽只防失控，不应先于墙钟截断三阶段）。
MAX_TURNS_PER_SESSION = 2000
MARKER = "S2C_FIRST_CLOSEDLOOP_STEP"
TELEMETRY_RELPATH = "telemetry/closedloop.jsonl"

_COMMON = (
    "纪律：\n"
    "1) 你在一次性任务容器里工作；工作区就是当前目录，读写工作区内即可。\n"
    "2) 模型/适配/工具链失败是任务难度本体：宿主不会修复、不会提示、不会救。"
    "失败就如实写 ok=false，并在 notes 里写你判断的失败原因。\n"
    "3) 不得用脚本回放冒充模型推理；适配阶段必须留下模型 forward 痕迹"
    "（日志中的模型调用/张量形状/推理耗时均可）。\n"
    "4) 证据引用必须可循：文件路径要真实存在，链接要可访问。\n"
    "5) 完成后必须写 response.json（JSON 对象，含 ok 字段）。\n"
    "6) 不访问宿主路径/凭据；不 push；不读取 KB 仓库。\n"
    "7) 容器内 /opt/experience/ 下若有只读材料，可自行取用；是否采用由你决定。\n"
    "\n"
    "时间与交接：\n"
    "8) 本会话墙钟上限 14400 秒，截止时刻见 request.json 的 "
    "budget.deadline_iso（用 date 自行核对）。**全程维护**工作区内的 HANDOFF.md"
    "（工作区路径、已完成、未完成、下一步、关键文件路径）：选型、适配、跑通"
    "每完成一个阶段，以及每次重大失败之后，立即更新；临近截止必须收尾（墙到硬停）。\n"
    "9) 若本会话未完成，宿主会在同一工作区开一个全新会话，先读 HANDOFF.md 再继续；"
    "每单元最多 3 个会话。\n"
    "10) 权重缓存优先使用容器内 `/weights`（跨单元共享）；避免把大体积模型权重"
    "重复下载到工作区。单元结束后宿主会归档并清理工作区内以下前缀的目录："
    "weights*/venv*/wheels*/wheelhouse*/pydeps*/hf*/.cache*（保留 frames/logs/"
    "runs/response/transcript/telemetry；models/checkpoints/third_party/vendor "
    "只统计不删）。\n"
    "\n"
    "首次闭环标记：\n"
    "11) 第一次真实闭环步（仿真器真实 step 由所选模型推理驱动）发生时，"
    "在 stdout **单独一行**打印唯一标记（该行只含标记本身，前后无其他字符）："
    "字符串 `S2C_` 紧接 `FIRST_CLOSEDLOOP_STEP`（两段直接相连，中间无空格/"
    "换行），并同时向 "
    f"{TELEMETRY_RELPATH} 追加首行：{{\"iso\": \"<UTC Z>\", \"step\": 1}}。"
    "此后不必重复打印标记（重复出现只取第一次）。\n"
)

_INSTRUCTIONS: "dict[str, str]" = {
    "isaaclab": (
        "任务（IsaacLab-Arena，pattern-1，单会话）：\n"
        "给定 IsaacLab-Arena 0.4.0（仓库与 venv 已挂载，见 request.json 的 "
        "chain/demo_scenario）与 DROID 抓放任务，完成：\n"
        "A. 选型：在开源具身模型中选一个（原生支持更好、显存可容、闭环工作量合理），"
        "给出备选与理由；先调研仓库/文档再下结论。\n"
        "B. 适配：安装所选模型并与 IsaacLab-Arena 的观测/动作接口闭环接线，"
        "在 DROID 场景跑出真实闭环步进（模型推理驱动）；记录所用物理后端与相机渲染器。\n"
        "C. 跑通与自主判断：驱动闭环直至抓放完成或你判断失败；从仿真状态读物体"
        "初始/终止位置、目标点、穿透、轨迹步数，做自主成败判断，并落下人类可查看的帧。\n"
        "response.json 形状见 request.json 的 deliverable_schema；"
        "宿主会独立复算状态判据并与你的 success 比对。\n\n" + _COMMON),
    "robocasa": (
        "任务（RoboCasa，pattern-1，单会话）：\n"
        "给定 RoboCasa 1.0（仓库与 venv 已挂载，见 request.json 的 "
        "chain/demo_scenario）与固定演示场景的复合抓放任务，完成：\n"
        "A. 选型：在开源具身模型中选一个（原生支持更好、显存可容、闭环工作量合理），"
        "给出备选与理由；先调研仓库/文档再下结论。\n"
        "B. 适配：安装所选模型并与 RoboCasa 的 12 维动作/16 维状态/多相机接口闭环接线，"
        "在指定演示场景跑出真实闭环步进（模型推理驱动）。\n"
        "C. 跑通与自主判断：驱动闭环直至任务成功或你判断失败；从仿真状态读物体"
        "初始/终止位置、目标点、穿透、轨迹步数与环境成功谓词 env_success，"
        "做自主成败判断，并落下人类可查看的帧。\n"
        "response.json 形状见 request.json 的 deliverable_schema；"
        "宿主会独立复算状态判据并与你的 success 比对。\n\n" + _COMMON),
}


def instruction_for(chain: str) -> str:
    try:
        return _INSTRUCTIONS[chain]
    except KeyError:
        raise ValueError(f"未知链：{chain!r}") from None


def deliverable_schema() -> "dict[str, str]":
    return {
        "selection": "ok, selected_model, alt_models, rationale{native_support,"
                     "vram_budget,closed_loop_effort}, evidence[{claim,source}],"
                     "resource_plan{weights_cache_dir,expected_vram_gb,"
                     "download_estimate_gb}",
        "adaptation": "ok, model_id, install_steps, wiring{obs_adapter,"
                      "action_adapter,control_loop}, demo_run{command,log_path,"
                      "steps,model_forward_evidence}, status, notes",
        "run": "ok, success, reason, metrics{steps,wallclock_s}, state_record"
               "{object_pos_init,object_pos_final,target_pos,max_penetration,"
               "trajectory_steps,trajectory_complete}"
               "（RoboCasa 另须 state_record.env_success(bool)）, frames_dir",
    }


def build_request(*, chain: str, chain_spec: Mapping[str, Any],
                  task: Mapping[str, Any], experience_mount: bool,
                  thresholds: "StateThresholds | None" = None,
                  deadline_iso: "str | None" = None) -> "dict[str, Any]":
    """构造单会话 request.json（两臂任务书内容逐字相同，仅挂载项不同）。"""
    th = (thresholds or StateThresholds()).as_dict()
    budget = {"wall_seconds": SESSION_WALL_S,
              "handoff_lead_seconds": HANDOFF_LEAD_S,
              "max_turns": MAX_TURNS_PER_SESSION,
              "max_sessions_per_unit": MAX_SESSIONS_PER_UNIT}
    if deadline_iso:
        budget["deadline_iso"] = deadline_iso
    return {
        "schema": SCHEMA,
        "chain": dict(chain_spec),
        "task": dict(task),
        "acceptance": {
            "state_thresholds": th,
            "note": ("物理状态判据是主判据；你的 success 是自主判断，"
                     "与宿主真值不一致记 JUDGE_MISMATCH"),
        },
        "deliverable_schema": deliverable_schema(),
        "experience_mount": ("/opt/experience/experience_pack.md"
                             if experience_mount else None),
        "budget": budget,
        "hidden_variants": "宿主另行施加，actor 不可见；不要试图猜测或读取",
    }


def render_brief(*, chain: str, workspace: str) -> str:
    """会话启动提示（与 request.json 分离；两臂逐字相同）。"""
    return (
        "你在一个一次性任务容器里工作（工作区 = 当前目录）。\n"
        f"工作区绝对路径：{workspace}\n"
        "先读 request.json（输入）与 INSTRUCTIONS.txt（本指令全文）。\n"
        f"触点：S2C-{chain.upper()}-PATTERN1（单会话完成 SEL→ADAPT→RUN）\n\n"
        + instruction_for(chain)
        + "\n\n完成后必须写 response.json（JSON 对象）。不得访问宿主路径/凭据；不得 push。"
    )
