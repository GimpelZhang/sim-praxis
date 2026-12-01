#!/usr/bin/env python3
"""宿主参考预检件写入/自检（R2 阶段 0）。

所有预检脚本共用：写 ``evidence/calibration/precheck/<task_id>.json``，形状由
``orchestrator.track.r2_taskset.precheck_doc_ok`` 校验；PASS 件若有任何问题直接拒写。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import rsi_r2_calibration_evidence_dir  # noqa: E402
from orchestrator.track import r2_taskset as TS  # noqa: E402


def _sha(doc) -> str:
    return hashlib.sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def write_precheck(*, task_id: str, kind: str, verdict: str, evidence: dict,
                   derivation: dict, instance: dict, reasons: "list[str]" = (),
                   out_dir: "Path | None" = None) -> Path:
    root = Path(out_dir) if out_dir is not None else rsi_r2_calibration_evidence_dir() / "precheck"
    root.mkdir(parents=True, exist_ok=True)
    doc = {"schema": TS.PRECHECK_SCHEMA, "task_id": task_id, "kind": kind,
           "verdict": verdict, "evidence": evidence,
           "reference_derivation": derivation,
           "instance": instance, "instance_sha256": _sha(instance),
           "reasons": list(reasons),
           "checked_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "zero_llm": True,
           "not_actor_baseline": True}
    problems = TS.precheck_doc_ok(doc)
    if verdict == "PASS" and problems:
        raise SystemExit(json.dumps({"refused": "PRECHECK_INVALID", "problems": problems},
                                    ensure_ascii=False))
    path = root / f"{task_id}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                   encoding="utf-8")
    tmp.replace(path)
    os.chmod(path, 0o600)
    return path
