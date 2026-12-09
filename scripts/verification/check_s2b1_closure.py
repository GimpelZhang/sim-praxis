#!/usr/bin/env python3
"""RSI-S2-B1 闭包机判（计划 §4 AC 面；零 LLM，fail-closed）。

检查项：
* LOCK：build/verify ok（rules sha 绑定、冻结模块无漂移、双签）；
* 校准先行：calibration.json 存在且 d_set.calibration_sha256 与之一致；
* D 集：≥5 任务、每任务四触点、状态判据阈值齐全；
* H 集：sealed 0600、任务覆盖 d_set；
* 基线：5 任务 loop_result 齐全，四元组 + 失败类 + 判断准确率字段在场；
* 归因：每 attempt 失败类合法；HARNESS_BUG 是唯一仪器类；
* 预算：2921 ledger 实呼行 ≤152、会话 ≤380；
* 签名：executor/reviewer/verifier 三签（缺一即 problems）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2b1_baseline_prereg_dir, rsi_s2b1_calibration_evidence_dir,
    rsi_s2b1_baseline_evidence_dir, rsi_s2b1_ledger_path,
    rsi_s2b1_sessions_dir)
from scripts.track.s2b import failure_taxonomy as FT  # noqa: E402
from scripts.track.s2b import lock_s2b as LOCK  # noqa: E402

SCHEMA = "simpraxis.s2b1.closure_check.v1"
EXPECTED_TASKS = 5
STAGES = ("T1-SEL", "T1-ADAPT", "T1-RUN", "T1-BATCH")
GATEWAY_CAP = 152
SESSION_CAP = 380


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _count_jsonl(path: Path, *, predicate=None) -> int:
    if not path.is_file():
        return 0
    n = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if predicate is None or predicate(row):
            n += 1
    return n


def check() -> dict:
    problems: "list[str]" = []
    gaps: "list[str]" = []
    base = rsi_s2b1_baseline_prereg_dir()

    # LOCK
    v = LOCK.verify()
    if v.get("problems"):
        problems.extend(f"LOCK:{p}" for p in v["problems"])
    if not v.get("reviewer_signed"):
        problems.append("LOCK:reviewer 未签")

    # 校准先行
    calib = rsi_s2b1_calibration_evidence_dir() / "calibration.json"
    if not calib.is_file():
        problems.append("缺校准件 calibration.json（难度校准先行）")
    try:
        d_doc = json.loads((base / "d_set.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"d_set 不可读：{exc}")
        d_doc = {}
    if calib.is_file() and d_doc:
        if d_doc.get("calibration_sha256") != _sha(calib):
            problems.append("d_set.calibration_sha256 与 calibration.json 不一致")
    tasks = d_doc.get("tasks") or []
    if len(tasks) < EXPECTED_TASKS:
        problems.append(f"D 集任务数 {len(tasks)} < {EXPECTED_TASKS}")
    for task in tasks:
        tid = task.get("task_id")
        if list(task.get("stages") or []) != list(STAGES):
            problems.append(f"{tid}:阶段集不符")
        if not task.get("state_thresholds"):
            problems.append(f"{tid}:缺状态判据阈值")

    # H 集
    h_path = base / "h_set.json"
    if not h_path.is_file():
        problems.append("缺 h_set.json")
    else:
        if oct(h_path.stat().st_mode & 0o777) != "0o600":
            problems.append("h_set 权限非 0600")
        h_doc = json.loads(h_path.read_text(encoding="utf-8"))
        for task in tasks:
            if task.get("task_id") not in (h_doc.get("tasks") or {}):
                problems.append(f"H 集缺任务 {task.get('task_id')}")

    # 基线 loop_result
    base_ev = rsi_s2b1_baseline_evidence_dir()
    results = {}
    for p in sorted(base_ev.glob("*/loop_result.json")):
        try:
            results[p.parent.name] = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            problems.append(f"{p.parent.name}:loop_result 不可解析")
    if len(results) < EXPECTED_TASKS:
        problems.append(f"基线 loop_result {len(results)} < {EXPECTED_TASKS}")
    required = ("task_id", "first_attempt", "stage_first_failure", "sessions",
                "tokens", "failure_summary", "judge_accuracy")
    for tid, res in results.items():
        for key in required:
            if key not in res:
                problems.append(f"{tid}:loop_result 缺 {key}")
        for attempt in res.get("attempts") or []:
            try:
                FT.validate_attempt(attempt)
            except FT.TaxonomyError as exc:
                problems.append(f"{tid}:归因非法 {exc}")

    # 预算
    gw = _count_jsonl(rsi_s2b1_ledger_path(),
                      predicate=lambda r: r.get("event", "call") == "call")
    if gw > GATEWAY_CAP:
        problems.append(f"网关实呼 {gw} > 硬帽 {GATEWAY_CAP}")
    sessions = _count_jsonl(rsi_s2b1_sessions_dir() / "sessions.jsonl",
                            predicate=lambda r: r.get("kind")
                            in ("session_start", "start")
                            or r.get("event") == "start")
    if sessions > SESSION_CAP:
        problems.append(f"会话数 {sessions} > 帽 {SESSION_CAP}")

    # 三签
    signs_path = base / "signs.json"
    roles = set()
    if signs_path.is_file():
        try:
            roles = {s.get("role") for s in
                     json.loads(signs_path.read_text(encoding="utf-8")).get("signs") or []}
        except ValueError:
            problems.append("signs.json 不可解析")
    for role in ("executor", "reviewer", "verifier"):
        if role not in roles:
            problems.append(f"缺 {role} 签")
    if not signs_path.is_file() and not problems:
        gaps.append("signs.json 未生成（三签待签）")

    return {
        "schema": SCHEMA,
        "ok": not problems,
        "problems": problems,
        "gaps": gaps,
        "counts": {"tasks": len(tasks), "results": len(results),
                   "gateway_calls": gw, "sessions": sessions},
        "lock_rules_sha256": v.get("rules_sha256"),
    }


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="RSI-S2-B1 闭包机判")
    ap.add_argument("--report", default="")
    args = ap.parse_args(argv)
    res = check()
    text = json.dumps(res, ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
