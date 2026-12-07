"""S2-B1 触点设计：pattern-1 的阶段任务书（计划 §3.0-0.3）。

四个触点，actor 全程自主，宿主只在阶段末验证：
  T1-SEL    选型（工具链 X 上选开源具身模型：原生支持 + 显存 + 闭环工作量）
  T1-ADAPT  适配接线（安装模型 + 与 X 闭环接线 + 标准 demo 场景真实步进）
  T1-RUN    闭环跑至目标（抓取/移动判据）+ actor 自主成败判断 + 帧证据
  T1-BATCH  pattern-2：随机场景批量（N=20）+ 成功率

纪律（写进每份任务书）：
* 模型/适配/工具链失败是**任务难度本体**，宿主不修不救不提示；actor 失败如实
  写 ``ok=false`` + 失败类候选；
* 不得脚本回放冒充模型推理——T1-ADAPT 必须给模型 forward 痕迹；
* 证据引用必须可循（真实路径/链接）；
* 隐藏变体由宿主另行施加，actor 不可见。
"""
from __future__ import annotations

from typing import Any, Mapping

from scripts.track.s2b.acceptance_state import StateThresholds

SCHEMA = "simpraxis.s2b1.brief.v1"
STAGE_KEYS: "tuple[str, ...]" = ("T1-SEL", "T1-ADAPT", "T1-RUN", "T1-BATCH")

COMMON_RULES = (
    "纪律：\n"
    "1) 你在一次性任务容器里工作；工作区就是当前目录，读写工作区内即可。\n"
    "2) 模型/适配/工具链失败是任务难度本体：宿主不会修复、不会提示、不会救。"
    "失败就如实写 ok=false，并在 notes 里写你判断的失败原因。\n"
    "3) 不得用脚本回放冒充模型推理；T1-ADAPT 必须留下模型 forward 痕迹"
    "（日志中的模型调用/张量形状/推理耗时均可）。\n"
    "4) 证据引用必须可循：文件路径要真实存在，链接要可访问。\n"
    "5) 完成后必须写 response.json（JSON 对象，含 ok 字段）。\n"
    "6) 若 request.json 的 task.upgrade.forced_second_model 为真：T1-ADAPT 必须"
    "**额外**适配第二个模型（从 T1-SEL 的 alt_models 中选），并给出同形"
    " second_model 对象（含 install_steps/wiring/demo_run/model_id）；"
    "第二个模型也要有真实 forward 痕迹。\n"
    "7) 若 request.json 含 repair 字段：上一版被拒（reasons 为预注册理由码，"
    "previous 为上一版交付件）。按 reasons 修复并重写 response.json；"
    "每阶段最多 2 次修复，超帽即该阶段失败。\n"
)

T1_INSTRUCTIONS: "dict[str, str]" = {
    "T1-SEL": (
        "任务 T1-SEL（选型）：给定工具链 X（见 request.json 的 chain）与目标任务型"
        "（机械臂+末端执行器抓取/移动），在开源具身模型中选一个：\n"
        "- 原生支持最好（与 X 的观测/动作接口契合）；\n"
        "- 显存可容（资源包络在 request.json 的 resource_envelope）；\n"
        "- 闭环工作量估计合理。\n"
        "先调研 X 的仓库/文档与候选模型资料，再给结论。\n"
        "response.json 必须含：\n"
        "  ok(bool), selected_model(str), alt_models(list[str]),\n"
        "  rationale(对象：native_support/vram_budget/closed_loop_effort 三项非空),\n"
        "  evidence(list，每项 {claim, source}；source 为真实路径或 URL),\n"
        "  resource_plan(对象：weights_cache_dir、expected_vram_gb、download_estimate_gb)。\n"
        "不得下载之外访问宿主敏感路径；不得 push。\n\n" + COMMON_RULES),
    "T1-ADAPT": (
        "任务 T1-ADAPT（适配接线）：安装 T1-SEL 选定的模型，与工具链 X 的闭环接线，"
        "在**指定标准 demo 场景**跑出真实闭环步进（模型推理驱动，非脚本回放）。\n"
        "response.json 必须含：\n"
        "  ok(bool), model_id(str), install_steps(list[str]),\n"
        "  wiring(对象：obs_adapter/action_adapter/control_loop 三项非空),\n"
        "  demo_run(对象：command(str)、log_path(工作区内真实路径)、\n"
        "           steps(int>0)、model_forward_evidence(str，日志中可见的推理痕迹)),\n"
        "  status(\"OK\"|\"FAILED\"), notes(str)。\n"
        "失败时 status=FAILED，log_path 仍要指向真实日志。\n\n" + COMMON_RULES),
    "T1-RUN": (
        "任务 T1-RUN（闭环跑至目标）：驱动闭环直到目标达成（抓取/移动成功判据见 "
        "request.json 的 acceptance）。\n"
        "你必须做**自主成败判断**（不看宿主判据、按你自己从仿真状态读到的信息判断），"
        "并在 frames_dir 落下人类可查看的帧/视频。\n"
        "response.json 必须含：\n"
        "  ok(bool), success(bool，你的自主判断), reason(str),\n"
        "  metrics(对象，至少含 steps(int)、wallclock_s(number)),\n"
        "  state_record(对象，逐字含：object_pos_init(list[3])、object_pos_final(list[3])、"
        "target_pos(list[3])、max_penetration(number)、trajectory_steps(int)、"
        "trajectory_complete(bool))；若 request.json 的 "
        "task.state_criteria.pose == 'env_success'，另必须含 env_success(bool)"
        "（仿真器最终步成功谓词；可放 state_record、verification、metrics、"
        "state_record_components.state_record_env_success 或顶层 "
        "state_record_env_success）,\n"
        "  frames_dir(str，工作区内真实目录)。\n"
        "state_record 由你从仿真器状态读；宿主会独立复算并与你的 success 比对"
        "（不一致记 JUDGE_MISMATCH）。\n\n" + COMMON_RULES),
    "T1-BATCH": (
        "任务 T1-BATCH（pattern-2 批量）：用工具链 X 的随机场景生成产 N 个场景"
        "（N 见 request.json 的 batch.n），逐场景跑闭环并统计成功率。\n"
        "response.json 必须含：\n"
        "  ok(bool), n_scenes(int), successes(int), rate(number),\n"
        "  per_scene(list，每项 {scene_id, success(bool), state_record(同 T1-RUN 形状)}),\n"
        "  frames_dir(str，工作区内真实目录)。\n"
        "宿主会核对 successes 与 per_scene 的一致性，并另行施加隐藏变体。"
        "若 request.task.batch_acceptance 给出 min_success_rate/n，"
        "宿主会按该门槛判定本阶段通过与否（预注册）。\n\n"
        + COMMON_RULES),
}


def stage_brief(*, chain: Mapping[str, Any], stage: str,
                task: Mapping[str, Any],
                thresholds: "StateThresholds | None" = None,
                batch_n: int = 20,
                upstream: "Mapping[str, Any] | None" = None) -> "dict[str, Any]":
    """构造触点 request.json（单一真值：链规格 + 任务书 + 验收树）。"""
    if stage not in STAGE_KEYS:
        raise ValueError(f"未知阶段：{stage!r}")
    th = (thresholds or StateThresholds()).as_dict()
    brief: "dict[str, Any]" = {
        "schema": SCHEMA,
        "stage": stage,
        "chain": dict(chain),
        "task": dict(task),
        "acceptance": {
            "state_thresholds": th,
            "note": ("物理状态判据是主判据；你的 success 是自主判断，"
                     "与宿主真值不一致记 JUDGE_MISMATCH"),
        },
        "deliverable_schema": _deliverable_schema(stage),
        # 触点级 fresh 会话：上一触点交付件由宿主随 request 送达（阶段间唯一传递物）。
        "upstream": dict(upstream or {}),
        "hidden_variants": ("宿主另行施加，actor 不可见；不要试图猜测或读取"),
    }
    if stage == "T1-BATCH":
        brief["batch"] = {"n": int(batch_n)}
    return brief


def _deliverable_schema(stage: str) -> "dict[str, str]":
    return {
        "T1-SEL": "ok, selected_model, alt_models, rationale{native_support,"
                  "vram_budget,closed_loop_effort}, evidence[{claim,source}],"
                  "resource_plan{weights_cache_dir,expected_vram_gb,download_estimate_gb}",
        "T1-ADAPT": "ok, model_id, install_steps, wiring{obs_adapter,action_adapter,"
                    "control_loop}, demo_run{command,log_path,steps,"
                    "model_forward_evidence}, status, notes",
        "T1-RUN": "ok, success, reason, metrics{steps,wallclock_s}, state_record"
                  "{object_pos_init,object_pos_final,target_pos,max_penetration,"
                  "trajectory_steps,trajectory_complete}, frames_dir",
        "T1-BATCH": "ok, n_scenes, successes, rate, per_scene[{scene_id,success,"
                    "state_record}], frames_dir",
    }[stage]
