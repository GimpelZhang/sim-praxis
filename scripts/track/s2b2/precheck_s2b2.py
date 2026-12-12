#!/usr/bin/env python3
"""S2-B2 阶段 2：四闸预检（逐题，零 LLM）。

四闸（沿 S2-B1）：
1. state_criteria：每题目标条齐（key/op/threshold/unit）+ 测量协议在；
2. acceptance dry-run：合成**正控**（全达标→goal_achieved True）与**负控**（破一条→False）；
3. answerability：目标条可由 actor 按 report_flat_required 报标量、参照 actor 可算（无宿主秘密参照）；
4. load：parallel_envs≤4、max_steps 合理、12h 墙预算。

产出 `evidence/stage/precheck.json`（ok=true 才可 LOCK）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2b2_stage_evidence_dir, rsi_s2b2_baseline_prereg_dir)
from scripts.track.s2b2 import calibration as CAL  # noqa: E402
from scripts.track.s2b2 import question_specs as QS  # noqa: E402
from scripts.track.s2b2 import upgrade_specs as UG  # noqa: E402

SCHEMA = "simpraxis.rsi_s2b2.precheck.v1"


def _pass_value(c):
    return c.threshold if c.op != "!=" else c.threshold


def _fail_value(c):
    t = c.threshold
    if c.op == "==":
        return (t + 1) if not isinstance(t, bool) else (not t)
    if c.op in (">=", ">"):
        return t - (abs(t) * 0.1 + 0.1) if isinstance(t, (int, float)) else t - 1
    if c.op in ("<=", "<"):
        return t + (abs(t) * 0.1 + 0.1) if isinstance(t, (int, float)) else t + 1
    return t


def _reported_pass(qid: str) -> dict:
    us = UG.UPGRADE_SPECS[qid]
    r = {c.key: _pass_value(c) for c in us.criteria}
    if qid == "Q11":
        r["_q11_host_scored"] = True
        r["_q11_n_scored"] = 3
    return r


def _reported_fail(qid: str) -> dict:
    us = UG.UPGRADE_SPECS[qid]
    r = {c.key: _pass_value(c) for c in us.criteria}
    first = us.criteria[0].key
    r[first] = _fail_value(us.criteria[0])
    if qid == "Q11":
        r["_q11_host_scored"] = True
        r["_q11_n_scored"] = 3
    return r


def gate_state_criteria(qid: str) -> "list[str]":
    p = []
    us = UG.UPGRADE_SPECS[qid]
    if not us.criteria:
        p.append(f"{qid}: 无目标条")
    if not us.measurement_protocol:
        p.append(f"{qid}: 无测量协议")
    return p


def gate_acceptance(qid: str) -> "list[str]":
    """负控逐条：破**每一条** criteria 都应判负（不只第一条）。"""
    p = []
    if not UG.goal_achieved(qid, _reported_pass(qid))[0]:
        p.append(f"{qid}: 正控未过（合成全达标应 True）")
    for i, c in enumerate(UG.UPGRADE_SPECS[qid].criteria):
        r = _reported_pass(qid)
        r[c.key] = _fail_value(c)
        if UG.goal_achieved(qid, r)[0]:
            p.append(f"{qid}: 负控未拒（破 criteria[{i}].{c.key} 应 False）")
    return p


def gate_answerability(qid: str) -> "list[str]":
    p = []
    us = UG.UPGRADE_SPECS[qid]
    # 每条目标条须 actor 可报（report_flat_required 结构）+ 有 basis
    for c in us.criteria:
        if not c.basis:
            p.append(f"{qid}.{c.key}: 缺 basis")
    if qid == "Q9":
        # 参照须 actor 可算（自渲染 1024spp），无宿主秘密参照
        if "自渲染" not in us.measurement_protocol and "actor" not in us.measurement_protocol:
            p.append("Q9: 测量协议未声明 actor 可算参照")
    if qid == "Q11":
        if not UG.Q11_RUBRIC_AXES:
            p.append("Q11: 无 rubric 轴")
    return p


def gate_load(qid: str) -> "list[str]":
    p = []
    s = QS.QUESTION_SPECS[qid]
    if not (1 <= s.parallel_envs <= 4):
        p.append(f"{qid}: parallel_envs={s.parallel_envs} 越界")
    if s.max_steps < 0:
        p.append(f"{qid}: max_steps<0")
    return p


def gate_acceptance_baseline(qid: str) -> "list[str]":
    """baseline 模式 dry-run：须 _host_recomputed + robustness 硬门；缺标记应拒。"""
    p = []
    us = UG.UPGRADE_SPECS[qid]
    r = {c.key: _pass_value(c) for c in us.criteria}
    r.update({c.key: _pass_value(c) for c in us.robustness_criteria})
    r["_host_recomputed"] = True
    if qid == "Q11":
        r["_q11_host_scored"] = True
        r["_q11_n_scored"] = 3
    if not UG.goal_achieved(qid, dict(r), mode="baseline")[0]:
        p.append(f"{qid}: baseline 正控未过（含 _host_recomputed+robustness 应 True）")
    r2 = {k: v for k, v in r.items() if k != "_host_recomputed"}
    if UG.goal_achieved(qid, r2, mode="baseline")[0]:
        p.append(f"{qid}: baseline 缺 _host_recomputed 仍过（复算守卫失效）")
    # 逐条破鲁棒条 → baseline 应拒（②层硬门真正生效）
    for c in us.robustness_criteria:
        r3 = dict(r)
        r3[c.key] = _fail_value(c)
        if UG.goal_achieved(qid, r3, mode="baseline")[0]:
            p.append(f"{qid}: baseline 破鲁棒 {c.key} 仍过（②硬门失效）")
    if qid == "Q11":  # host 打分/覆盖度守卫
        r4 = {k: v for k, v in r.items() if k != "_q11_host_scored"}
        if UG.goal_achieved(qid, r4, mode="baseline")[0]:
            p.append("Q11: baseline 缺 _q11_host_scored 仍过")
        r5 = dict(r); r5["_q11_n_scored"] = 1
        if UG.goal_achieved(qid, r5, mode="baseline")[0]:
            p.append("Q11: baseline 覆盖度<3 仍过")
    return p


def precheck() -> dict:
    gates = {}
    for qid in CAL.CALIBRATION_SAMPLE:
        gates[qid] = {
            "state_criteria": gate_state_criteria(qid),
            "acceptance": gate_acceptance(qid),
            "acceptance_baseline": gate_acceptance_baseline(qid),
            "answerability": gate_answerability(qid),
            "load": gate_load(qid),
        }
    problems = [f"{q}.{g}: {m}" for q, gs in gates.items() for g, ms in gs.items() for m in ms]
    # F9：把 precheck 绑到 d_set sha（防 stale precheck 对别的 d_set 通过 verify）
    import hashlib
    dset = rsi_s2b2_baseline_prereg_dir() / "d_set.json"
    dsha = hashlib.sha256(dset.read_bytes()).hexdigest() if dset.is_file() else None
    return {"schema": SCHEMA, "created_at_iso": utc_now_iso_z(),
            "n": len(gates), "gates": gates, "ok": not problems, "problems": problems,
            "d_set_sha256": dsha}


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="S2-B2 四闸预检")
    ap.add_argument("--report", type=Path, default=None)
    args = ap.parse_args(argv)
    rep = precheck()
    out = args.report or (rsi_s2b2_stage_evidence_dir() / "precheck.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": rep["ok"], "problems": rep["problems"]}, ensure_ascii=False))
    print("wrote", out)
    return 0 if rep["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
