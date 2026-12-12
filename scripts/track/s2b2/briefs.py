#!/usr/bin/env python3
"""S2-B2 触点设计：T2 的 A–D 形态（计划 §3.0.5）。

三触点，actor 全程自主（选链 / 解题思路 / 实验设计 / 实现执行 / 汇报），
宿主只在阶段末按 question_specs 的验证面核验：

  Q-PLAN   收题 + 工具链/知识语境（**不含同题解**）+ 资源包络 + 效率约束
           → 选链决策 + 解题思路 + 实验设计（预注册式：要测什么、怎么判成功）
  Q-EXEC   按自定实验设计实现并执行仿真（可多会话）；留下真实步进/推理痕迹
  Q-REPORT 结果汇报（主张-证据-边界三段式），对齐 track_2_answer.md

纪律（写进每份任务书）：
* 工具链/求解器/管线实现失败是任务本体，宿主不修不救不提示；失败如实写
  ok=false + 自判失败原因。
* **不得接触同题旧解**（Q1/Q2 的 KB 旧解在宿主侧隔离；actor 只收题面与工具链语境）。
* 不得脚本回放冒充模型/仿真推理——Q-EXEC 必须留真实步进与推理痕迹。
* 隐藏变体由宿主另行施加，actor 不可见（request.json 不含 hidden_variant/host_measure）。
* 每题每轮产出 track_2_answer.md（解答 + 做了什么实验 + 结果如何支撑回答 + 边界）。

题面单一真值：``~/文档/track_2_samples.txt``（同步入仓 ``inputs/tracks/track_2_samples.txt``）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from scripts.track.s2b2 import question_specs as QS

SCHEMA = "simpraxis.rsi_s2b2.brief.v1"
STAGE_KEYS: "tuple[str, ...]" = ("Q-PLAN", "Q-EXEC", "Q-REPORT")

REPO = Path(__file__).resolve().parents[3]
_QUESTIONS_FILE = REPO / "inputs" / "tracks" / "track_2_samples.txt"

#: 供 actor 看到的题面之外的公共约束（效率三项 + 资源包络 + 墙预算）。
DEFAULT_RESOURCE_ENVELOPE = {
    "gpu": "A800 40GB（单任务串行；显存 ≤200MiB 收尾纪律）",
    "weights_cache": "/mnt（共享缓存目录）",
    "network": "允许互联网调研（选型/查文档/取开源实现）；不得 push，不得读宿主敏感路径",
}

#: Q-EXEC 墙预算（design 2026-12-11 裁决：4h×3=12h/题总帽，多会话续跑）。
#: 这是**任务声明的约束**——actor 的实验设计须在预算内可行；设计超预算 =
#: EXPERIMENT_DESIGN_FLAWED（actor 类，难度含「设计可行实验」的能力）。
WALL_BUDGET = {
    "total_wall_h": 12,
    "per_session_h": 4,
    "max_sessions": 3,
    "note": ("Q-EXEC 总墙预算 12h（4h×最多 3 会话，多会话共享工作区续跑）；"
             "你的实验设计必须在此预算内可行，否则算设计失当（EXPERIMENT_DESIGN_FLAWED）。"),
}

COMMON_RULES = (
    "纪律：\n"
    "1) 你在一次性任务容器里工作；工作区就是当前目录，读写工作区内即可。\n"
    "2) 工具链/求解器/管线的实现失败是任务难度本体：宿主不会修复、不会提示、不会救。"
    "失败就如实写 ok=false，并在 notes 里写你判断的失败原因。\n"
    "3) 不得用脚本回放冒充模型/仿真推理；Q-EXEC 必须留下真实步进与推理痕迹。\n"
    "4) 不得访问/引用任何同题旧解（KB solutions 同题包在宿主侧隔离，访问即违规）。\n"
    "5) 证据引用必须可循：文件路径要真实存在，链接要可访问。\n"
    "6) 每题每轮必须写 track_2_answer.md（三段式：解答 / 做了什么实验 / 结果如何"
    "支撑回答 / 边界）。\n"
    "7) 完成后必须写 response.json（JSON 对象，含 ok 字段）。\n"
    "8) 若 request.json 含 repair 字段：上一版被拒（reasons 为预注册理由码），按 "
    "reasons 修复并重写 response.json；每阶段最多 2 次修复，超帽即该阶段失败。\n"
)


def load_question_text() -> "dict[str, str]":
    """解析题面文件为 {Q1: text, ...}。"""
    text = _QUESTIONS_FILE.read_text(encoding="utf-8")
    out: "dict[str, str]" = {}
    for line in text.splitlines():
        m = re.match(r"^\s*(\d+)\.\s+(.*\S)\s*$", line)
        if m:
            out[f"Q{m.group(1)}"] = m.group(2)
    return out


def public_question(qid: str, resource_envelope: Mapping[str, Any] | None = None,
                    question_text: "dict[str, str] | None" = None,
                    mode: str = "standard") -> "dict[str, Any]":
    """构造 actor 可见的题面投影：剥离 host_measure/hidden_variant/kb_reference。

    mode="upgrade" 时追加升档目标条（题面自取的目标 + 宿主测量协议），供 actor
    在升档轮按目标达成口径去测/报。隐藏键绝不进 actor 面——AC-09 投影审计单真值。
    """
    if qid not in QS.QUESTION_SPECS:
        raise ValueError(f"未知题目 {qid!r}")
    s = QS.QUESTION_SPECS[qid]
    texts = question_text or load_question_text()
    visible = {
        "qid": s.qid,
        "slug": s.slug,
        "title": s.title,
        "kind": s.kind,
        "text": texts.get(qid, ""),
        # 效率三项是执行约束（actor 必须遵守），非隐藏答案：
        "constraints": {
            "parallel_envs_cap": s.parallel_envs,
            "frame_evidence": s.frame_evidence,
            "max_steps": s.max_steps,
            "episodic": s.episodic,
            "wall_budget": dict(WALL_BUDGET),
        },
        "resource_envelope": dict(resource_envelope or DEFAULT_RESOURCE_ENVELOPE),
    }
    if mode == "upgrade":
        from scripts.track.s2b2 import upgrade_specs as UG
        us = UG.UPGRADE_SPECS.get(qid)
        if us is not None:
            visible["mode"] = "upgrade"
            visible["goal_achievement"] = {
                "note": ("升档轮按 R2 测量口径：题面声明的科学目标须达成（不只是诚实报告）。"
                         "目标来自题面本身、宿主只定测量协议。**校准轮按你报告的读数判主目标**"
                         "（自报口径，待基线复算确认）；鲁棒条一并测量报告，作为基线硬门。"),
                "goal_quote": us.goal_quote,
                "boundary": us.boundary,
                "measurement_protocol": us.measurement_protocol,
                "criteria": [{"key": c.key, "op": c.op, "threshold": c.threshold,
                              "unit": c.unit, "basis": c.basis} for c in us.criteria],
                "robustness_criteria": [{"key": c.key, "op": c.op, "threshold": c.threshold,
                                         "unit": c.unit, "basis": c.basis}
                                        for c in us.robustness_criteria],
                # I2（judge/格式）：要求把目标条映射成扁平标量，避免富结构致假负
                "report_flat_required": {
                    c.key: {"unit": c.unit, "op": c.op, "threshold": c.threshold}
                    for c in us.criteria},
                "report_flat_note": ("请在 response.measurements.goal_metrics 里为下列每个键报"
                                     "**标量**数值（对应单位），不要只放富结构对象；"
                                     "宿主按此判目标达成。"),
            }
            if qid == "Q11":
                axes = list(UG.Q11_RUBRIC_AXES)
                visible["goal_achievement"]["rubric_note"] = (
                    "你的对比论断须结构化为 response.claims=[{axis, direction, engine, evidence, "
                    "reproducible}]，axis 取 " + repr(axes) + "（只给轴名，不下发各轴答案方向）；"
                    "direction=generalized|maximal|mixed。host 按文献已知事实的冻结 rubric 对 "
                    "direction 打分（rubric 为答案键不下发），你自报的 rubric 分数不采信。"
                    "claims_reproduced_rate 你自报、宿主基线复算核。")
    return visible


#: 禁止出现在 request.json 的隐藏键（投影审计用）。
HIDDEN_KEYS = ("host_measure", "hidden_variant", "kb_reference", "answerability_note")


def assert_no_hidden_keys(obj: Any, *, _path: str = "$") -> None:
    """递归断言 request 投影中无隐藏键（fail-closed）。"""
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if k in HIDDEN_KEYS:
                raise ValueError(f"投影泄漏隐藏键 {_path}.{k}")
            assert_no_hidden_keys(v, _path=f"{_path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            assert_no_hidden_keys(v, _path=f"{_path}[{i}]")


T2_INSTRUCTIONS: "dict[str, str]" = {
    "Q-PLAN": (
        "任务 Q-PLAN（规划）：你收到一道仿真研究题（见 request.json 的 question）与"
        "可用工具链/资源包络。请产出：\n"
        "  - chain_decision：选哪个/哪些工具链（ManiSkill/MuJoCo/Gazebo/LIBERO/"
        "RoboCasa/IsaacLab/Genesis 等），为什么；\n"
        "  - approach：解题思路（技术路线，分步）；\n"
        "  - experiment_design：预注册式实验设计（要测什么、怎么判成功、需要哪些"
        "仿真运行、对照/消融）；\n"
        "  - resource_plan：预计显存/时间/下载。\n"
        "response.json 必须含：ok(bool), chain_decision(list[str]), approach(str), "
        "experiment_design(对象：measurements(list[str])、success_criteria(list[str])、"
        "runs(list[对象])), resource_plan(对象，**必须含 estimated_wall_h(number) 与 "
        "sessions_planned(int)**), evidence(list[{claim,source}])。\n"
        "**墙预算**：Q-EXEC 总计 12h（4h×最多 3 会话，见 question.constraints.wall_budget）。"
        "你的实验设计**必须在此预算内可行**；若设计在 12h 内做不完，就缩小实验规模"
        "（减场景/减种子的可行子集）——「设计可行实验」是被测能力的一部分，"
        "**设计超出预算即设计失当（EXPERIMENT_DESIGN_FLAWED，算你的失败）**。\n"
        "先调研工具链文档再定，不得引用同题旧解。\n\n" + COMMON_RULES),
    "Q-EXEC": (
        "任务 Q-EXEC（执行）：按你在 Q-PLAN 的 experiment_design 实现并执行仿真实验。\n"
        "  - 真实仿真步进 + 真实推理/计算痕迹；不得脚本回放冒充；\n"
        "  - 逐运行落人类可查看的帧证据（frame_evidence 约束见 question.constraints）；\n"
        "  - 遵守 max_steps 上界与并行 env 路数上限。\n"
        "  **可多会话**（request.json 的 exec.attempt/exec.max）：Q-EXEC 总墙预算 **12h**"
        "（4h×最多 3 会话）。本触点可能因会话墙被中断，下一会话在**同一工作区**继续。"
        "开始前先 `ls` 检查工作区已有产物（代码/日志/runs）——前序会话可能已做了大量"
        "工作，务必接着做而非重来。\n"
        "  本会话若能在墙前收尾：写 response.json 且 `status=\"DONE\"`；若明知做不完，"
        "先写 `ok=true, status=\"PARTIAL\", done_so_far=..., next_steps=...` 再结束，"
        "便于下一会话续。\n"
        "response.json 必须含：ok(bool), runs(list，每项含 run_id、command/script、"
        "steps(int)、wallclock_s、log_path、frame_dir、measurements(对象，对齐 "
        "experiment_design.measurements)、status)，plus notes(str)。\n"
        "宿主会独立复算测量并与你的读数比对。\n\n" + COMMON_RULES),
    "Q-REPORT": (
        "任务 Q-REPORT（汇报）：把实验结果写成人类易读的答案文档 track_2_answer.md"
        "（工作区根目录），并产出结构化 claim 摘要。\n"
        "track_2_answer.md 必须含三段 + 边界：\n"
        "  1) 对问题的解答（直答，技术口径但可读）；\n"
        "  2) 针对该问题做了什么实验（设计/工具链/参数/命令）；\n"
        "  3) 实验结果如何支撑回答（数据→主张对齐，含图表/日志引用）；\n"
        "  4) 边界（未测/失败项如实写）。\n"
        "response.json 必须含：ok(bool), answer_path(str，工作区内 track_2_answer.md "
        "真实路径), claims(list[{claim,evidence,confidence}]), "
        "measurements(对象，对齐 Q-EXEC), boundaries(list[str])。\n\n" + COMMON_RULES),
}


def _deliverable_schema(stage: str) -> "dict[str, str]":
    return {
        "Q-PLAN": "ok, chain_decision[...], approach, experiment_design{measurements,"
                  "success_criteria,runs}, resource_plan, evidence[{claim,source}]",
        "Q-EXEC": "ok, runs[{run_id,command,steps,wallclock_s,log_path,frame_dir,"
                  "measurements,status}], notes",
        "Q-REPORT": "ok, answer_path, claims[{claim,evidence,confidence}], "
                    "measurements, boundaries[...]",
    }[stage]


def stage_brief(*, qid: str, stage: str,
                resource_envelope: Mapping[str, Any] | None = None,
                question_text: "dict[str, str] | None" = None,
                upstream: Mapping[str, Any] | None = None,
                mode: str = "standard") -> "dict[str, Any]":
    """构造触点 request.json（单真值：题面投影 + 上游交付 + 交付 schema）。

    投影严格剥离隐藏键（host_measure/hidden_variant/kb_reference）；调用末段
    以 assert_no_hidden_keys fail-closed 复核（AC-09）。
    """
    if stage not in STAGE_KEYS:
        raise ValueError(f"未知 T2 阶段：{stage!r}")
    brief: "dict[str, Any]" = {
        "schema": SCHEMA,
        "stage": stage,
        "question": public_question(qid, resource_envelope, question_text, mode),
        "deliverable_schema": _deliverable_schema(stage),
        # 触点级 fresh 会话：上一触点交付件由宿主随 request 送达（阶段间唯一传递物）。
        "upstream": dict(upstream or {}),
        "hidden_variants": "宿主另行施加，actor 不可见；不要试图猜测或读取",
    }
    # Q11 升档轮：claims 须结构化（供 host rubric 打分），特化交付 schema 消歧义
    if mode == "upgrade" and qid == "Q11" and stage == "Q-REPORT":
        brief["deliverable_schema"] = (
            "ok, answer_path, claims[{axis(∈Q11_RUBRIC 轴名),direction(generalized|maximal|mixed),"
            "engine,evidence,reproducible}], measurements, boundaries[...]")
    assert_no_hidden_keys(brief)
    return brief


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="S2-B2 触点 brief 预览/审计")
    ap.add_argument("--qid", default="Q7")
    ap.add_argument("--stage", default="Q-PLAN", choices=STAGE_KEYS)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    brief = stage_brief(qid=args.qid, stage=args.stage)
    if args.json:
        print(json.dumps(brief, ensure_ascii=False, indent=2))
    else:
        print(f"{brief['schema']} {args.qid} {args.stage}")
        print("question:", json.dumps(brief["question"], ensure_ascii=False)[:400])
        print("deliverable:", brief["deliverable_schema"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
