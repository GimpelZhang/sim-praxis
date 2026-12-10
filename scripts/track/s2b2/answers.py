#!/usr/bin/env python3
"""S2-B2：track_2_answer.md 人类可读交付（计划 §3.0.7，AC-20）。

每题每轮迭代后产出答案文档：
* 人类阅读优先位置：``~/文档/track_2_answers/Q<N>/<slug>_round<M>.md``（版本化不覆盖）；
* 证据根同步归档：``$rsi_s2b2_root/answers/Q<N>/<slug>_round<M>.md``（判据复算/Gate 审输入）。

文档必含四段（失败轮也写，边界段为主体）：解答 / 做了什么实验 / 结果如何支撑回答 / 边界。
本模块是宿主侧工具：actor 在其工作区写 ``track_2_answer.md``，宿主收集后调用
``write_answer`` 落到两处并校验段完整性；终版经用户签收走 KB 回收。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from orchestrator.common.runtime_paths import rsi_s2b2_answers_dir

#: 四段标题（校验与模板单一真值）。
SECTIONS = (
    ("解答", "对问题的解答"),
    ("实验", "针对该问题做了什么实验"),
    ("支撑", "实验结果如何支撑回答"),
    ("边界", "边界"),
)


def human_answers_root() -> Path:
    return Path(os.path.expanduser("~/文档/track_2_answers"))


def human_answer_path(qid: str, slug: str, round_no: int) -> Path:
    return human_answers_root() / qid / f"{slug}_round{round_no}.md"


def evidence_answer_path(qid: str, slug: str, round_no: int) -> Path:
    return rsi_s2b2_answers_dir() / qid / f"{slug}_round{round_no}.md"


def render_template(qid: str, slug: str, round_no: int, question_text: str) -> str:
    return (
        f"# {qid} {slug} — round {round_no}\n\n"
        f"## 题面\n{question_text}\n\n"
        f"## 1) 对问题的解答\n（直答，技术口径但可读）\n\n"
        f"## 2) 针对该问题做了什么实验\n（设计 / 工具链 / 参数 / 命令）\n\n"
        f"## 3) 实验结果如何支撑回答\n（数据 → 主张对齐，含图表 / 日志引用）\n\n"
        f"## 4) 边界\n（未测 / 失败项如实写；失败轮本段为主体）\n"
    )


def validate_answer_md(text: str) -> "list[str]":
    """检查四段是否齐（按标题关键词匹配，空=通过）。"""
    problems = []
    for key, long_name in SECTIONS:
        if key not in text and long_name not in text:
            problems.append(f"缺段落：{long_name}（关键词 {key!r}）")
    return problems


def write_answer(qid: str, slug: str, round_no: int, body_md: str, *,
                 archive: bool = True, overwrite: bool = False,
                 validate: bool = True) -> "dict[str, Any]":
    """落人类可读位置 + 证据归档。版本化路径默认不覆盖（重跑=新 round）。"""
    problems = validate_answer_md(body_md) if validate else []
    if problems:
        raise ValueError(f"track_2_answer 段不完整：{problems}")
    hp = human_answer_path(qid, slug, round_no)
    hp.parent.mkdir(parents=True, exist_ok=True)
    if hp.exists() and not overwrite:
        raise FileExistsError(f"人类可读答案已存在（版本化不覆盖）：{hp}")
    hp.write_text(body_md, encoding="utf-8")
    out: "dict[str, Any]" = {"human_path": str(hp)}
    if archive:
        ep = evidence_answer_path(qid, slug, round_no)
        ep.parent.mkdir(parents=True, exist_ok=True)
        ep.write_text(body_md, encoding="utf-8")
        out["evidence_path"] = str(ep)
    return out


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="track_2_answer 模板/校验")
    ap.add_argument("--qid", default="Q7")
    ap.add_argument("--slug", default="rl_cicd_gait_diagnosis")
    ap.add_argument("--round", type=int, default=1)
    ap.add_argument("--question-text", default="（题面见 inputs/tracks/track_2_samples.txt）")
    ap.add_argument("--print-template", action="store_true")
    args = ap.parse_args(argv)
    if args.print_template:
        print(render_template(args.qid, args.slug, args.round, args.question_text))
    else:
        print(f"human path:    {human_answer_path(args.qid, args.slug, args.round)}")
        print(f"evidence path: {evidence_answer_path(args.qid, args.slug, args.round)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
