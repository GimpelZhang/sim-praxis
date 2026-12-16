#!/usr/bin/env python3
"""RSI-S2-E1 阶段 0 预注册件生成与校验（计划 §3.0-0.2/0.3/0.4/0.5）。"""

from __future__ import annotations

import hashlib
import json
import random
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil
from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.runtime_paths import rsi_s2e1_prereg_dir

from scripts.track.s2e1 import spec as S

SCHEMA = S.SCHEMA_PREREG
SEED = S.BLIND_SEED


def blind_id(question: str, seed: int = SEED) -> str:
    h = hashlib.sha256(f"s2e1-blind:{seed}:{question}".encode()).hexdigest()
    return f"S2E1-{h[:8]}"


def run_order(seed: int = SEED) -> "list[str]":
    rng = random.Random(seed)
    ids = list(S.QUESTION_IDS)
    rng.shuffle(ids)
    return ids


def build_prereg() -> "dict[str, Any]":
    order = run_order()
    units = []
    for q in S.QUESTION_IDS:
        units.append({
            "unit_id": q,
            "question": q,
            "blind_id": blind_id(q),
            "order": order.index(q),
            "title": S.QUESTIONS[q]["title"],
            "tool_relpath": S.tool_relpath(q),
            "tool_kind": S.QUESTIONS[q]["tool_kind"],
            "required_classes": S.required_classes(q),
            "healthy_label": S.healthy_label(q),
            "thresholds": S.thresholds(q),
            "claims": list(S.QUESTIONS[q]["claims"]),
        })
    return {
        "schema": SCHEMA,
        "created_iso": utc_now_iso_z(),
        "seed": SEED,
        "seed_dev": S.SEED_DEV,
        "seed_hidden": S.SEED_HIDDEN,
        "seed_control": S.SEED_CONTROL,
        "questions": {q: {
            "title": S.QUESTIONS[q]["title"],
            "tool": S.QUESTIONS[q]["tool"],
            "tool_kind": S.QUESTIONS[q]["tool_kind"],
            "labels": S.QUESTIONS[q]["labels"],
            "required_classes": S.required_classes(q),
            "healthy_label": S.healthy_label(q),
            "thresholds": S.thresholds(q),
            "claims": list(S.QUESTIONS[q]["claims"]),
        } for q in S.QUESTION_IDS},
        "units": units,
        "run_order": order,
        "budget": dict(S.BUDGET),
        "failure_classes": list(S.FAILURE_CLASSES),
        "dedup_rule": S.DEDUP_RULE,
        "report_sections": list(S.REPORT_SECTIONS),
        "verdicts": list(S.VERDICTS),
        "endpoints": ["E1", "E2", "E3", "E4", "E5"],
    }


def validate_prereg(prereg: "dict[str, Any]") -> "list[str]":
    problems: "list[str]" = []
    units = prereg.get("units") or []
    if len(units) != 8:
        problems.append(f"units={len(units)} != 8")
    qids = [u.get("unit_id") for u in units]
    if qids != list(S.QUESTION_IDS):
        problems.append(f"units questions mismatch: {qids}")
    if len({u.get("blind_id") for u in units}) != len(units):
        problems.append("duplicate blind_id")
    if len(set(prereg.get("run_order") or [])) != len(units):
        problems.append("run_order incomplete")
    if set(prereg.get("run_order") or []) != set(S.QUESTION_IDS):
        problems.append("run_order mismatch")
    b = prereg.get("budget") or {}
    if b != dict(S.BUDGET):
        problems.append("budget != spec.BUDGET")
    if int(b.get("actor_session_cap", 0)) + int(b.get("review_sessions_budget", 0)) != int(b.get("session_cap", -1)):
        problems.append("actor_session_cap + review_sessions_budget != session_cap")
    for u in units:
        q = u["unit_id"]
        if u.get("thresholds") != S.thresholds(q):
            problems.append(f"{q}: thresholds != spec")
        if u.get("required_classes") != S.required_classes(q):
            problems.append(f"{q}: required_classes != spec")
    return problems


def write_prereg(prereg: "dict[str, Any]", path: Path) -> Path:
    problems = validate_prereg(prereg)
    if problems:
        raise ValueError("PREREG_INVALID: " + "; ".join(problems))
    fsutil.ensure_private_dir(Path(path).parent, mode=0o700)
    fsutil.atomic_write_text(
        Path(path), json.dumps(dict(prereg), ensure_ascii=False, indent=2,
                               sort_keys=True) + "\n", mode=0o600)
    return Path(path)


def load_prereg(path: Path) -> "dict[str, Any]":
    return json.loads(Path(path).read_text(encoding="utf-8"))


def blind_map(prereg: "dict[str, Any]") -> "dict[str, dict[str, Any]]":
    return {u["blind_id"]: dict(u) for u in prereg["units"]}


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="S2E1 预注册件生成")
    ap.add_argument("--out", default=str(
        Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG.json"))
    args = ap.parse_args(argv)
    prereg = build_prereg()
    write_prereg(prereg, Path(args.out))
    print(json.dumps({
        "prereg": args.out,
        "units": len(prereg["units"]),
        "run_order": prereg["run_order"],
        "blind_ids": {u["unit_id"]: u["blind_id"] for u in prereg["units"]},
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
