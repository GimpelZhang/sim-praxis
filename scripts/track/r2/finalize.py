#!/usr/bin/env python3
"""R2 结案三签：绑定 rev11 HEAD 与 closure_check 报告 sha。

用法：
  python scripts/track/r2/finalize.py sign --signer <name> --role executor|reviewer|verifier
  python scripts/track/r2/finalize.py verify
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import rsi_r2_closeout_dir  # noqa: E402

SCHEMA = "simpraxis.rsi_r2.final_signs.v1"
REPORT = "closure_check_rev11.json"
OUT = "r2_signs.json"


def _head() -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO,
                          capture_output=True, text=True).stdout.strip()


def _report_sha() -> str:
    p = rsi_r2_closeout_dir() / REPORT
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sign(*, signer: str, role: str) -> dict:
    if role not in ("executor", "reviewer", "verifier"):
        raise SystemExit(json.dumps({"refused": "ROLE_INVALID"}))
    p = rsi_r2_closeout_dir() / OUT
    doc = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {
        "schema": SCHEMA, "head": _head(), "closure_report": REPORT,
        "closure_report_sha256": _report_sha(), "signatures": []}
    entry = {"signer": signer, "role": role, "head": _head(),
             "closure_report_sha256": _report_sha(), "signed_at_utc": _now()}
    sigs = [s for s in doc.get("signatures", []) if s.get("signer") != signer]
    sigs.append(entry)
    doc["signatures"] = sigs
    doc["head"] = entry["head"]
    doc["closure_report_sha256"] = entry["closure_report_sha256"]
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8")
    return entry


def verify() -> dict:
    p = rsi_r2_closeout_dir() / OUT
    if not p.is_file():
        return {"ok": False, "problems": ["SIGNS_MISSING"]}
    doc = json.loads(p.read_text(encoding="utf-8"))
    problems = []
    head, rep = _head(), _report_sha()
    if doc.get("head") != head:
        problems.append("HEAD_MISMATCH")
    if doc.get("closure_report_sha256") != rep:
        problems.append("REPORT_CHANGED")
    sigs = doc.get("signatures") or []
    roles = {s.get("role") for s in sigs}
    for need in ("executor", "reviewer", "verifier"):
        if need not in roles:
            problems.append(f"MISSING_ROLE:{need}")
    if len({s.get("signer") for s in sigs}) != len(sigs):
        problems.append("SAME_SIGNER")
    for s in sigs:
        if s.get("head") != head or s.get("closure_report_sha256") != rep:
            problems.append(f"SIG_STALE:{s.get('signer')}")
    return {"ok": not problems, "problems": problems, "head": head,
            "closure_report_sha256": rep,
            "signers": [s.get("signer") for s in sigs]}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("sign")
    p.add_argument("--signer", required=True); p.add_argument("--role", required=True)
    sub.add_parser("verify")
    a = ap.parse_args(argv)
    if a.cmd == "sign":
        print(json.dumps(sign(signer=a.signer, role=a.role), ensure_ascii=False,
                         indent=2)); return 0
    r = verify()
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0 if r["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
