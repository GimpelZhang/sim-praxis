#!/usr/bin/env python3
"""记录 S2-R1 终签（executor/reviewer/verifier，绑终树 HEAD + closure presign sha）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import rsi_s2r1_closeout_dir  # noqa: E402


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", required=True, choices=("executor", "reviewer", "verifier"))
    ap.add_argument("--signer", required=True)
    ap.add_argument("--head", required=True)
    ap.add_argument("--closure-sha", required=True)
    args = ap.parse_args(argv)
    doc = json.load(sys.stdin)
    verdict = doc.get("verdict")
    if verdict not in ("APPROVE", "APPROVE_WITH_COMMENTS", "REJECT"):
        raise SystemExit(f"BAD_VERDICT:{verdict}")
    closeout = Path(rsi_s2r1_closeout_dir())
    out = closeout / "signs.json"
    if out.is_file():
        cur = json.loads(out.read_text(encoding="utf-8"))
    else:
        cur = {"schema": "simpraxis.s2r1.final_signs.v1", "signs": []}
    entry = {"role": args.role, "signer": args.signer, "verdict": verdict,
             "head": args.head, "closure_sha256": args.closure_sha,
             "signed_at_iso": utc_now_iso_z(), "summary": str(doc.get("summary", "")),
             "findings": doc.get("findings") or []}
    cur["signs"] = [s for s in cur.get("signs", []) if s.get("role") != args.role] + [entry]
    fsutil.atomic_write_text(out, json.dumps(cur, ensure_ascii=False, indent=1) + "\n", mode=0o600)
    print(json.dumps({"recorded": str(out), "role": args.role, "verdict": verdict}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
