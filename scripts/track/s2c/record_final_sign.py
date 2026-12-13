#!/usr/bin/env python3
"""记录 S2-C 结案三签（executor / reviewer / verifier），绑定终树与机判件。

用法：
```
python scripts/track/s2c/record_final_sign.py --role executor --signer ... \\
  --head $(git rev-parse HEAD) --closure closeout/closure_check.json --verdict APPROVE
```
写 ``closeout/signs.json``；签名绑定 head、closure report sha256、LOCK sha256。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2c_accum_closeout_dir, rsi_s2c_accum_prereg_dir)

from scripts.track.s2c import lock_s2c as LK  # noqa: E402

ROLES = ("executor", "reviewer", "verifier")


def _sha(path: Path) -> "str | None":
    return (hashlib.sha256(Path(path).read_bytes()).hexdigest()
            if Path(path).is_file() else None)


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-C 结案三签")
    ap.add_argument("--role", required=True, choices=ROLES)
    ap.add_argument("--signer", required=True)
    ap.add_argument("--head", required=True)
    ap.add_argument("--closure", default=str(
        Path(rsi_s2c_accum_closeout_dir()) / "closure_check.json"))
    ap.add_argument("--lock", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG-LOCK.json"))
    ap.add_argument("--verdict", default="APPROVE",
                    choices=("APPROVE", "APPROVE_WITH_COMMENTS", "REJECT"))
    ap.add_argument("--comment", default="")
    args = ap.parse_args(argv)
    closeout = fsutil.ensure_private_dir(Path(rsi_s2c_accum_closeout_dir()),
                                         mode=0o700)
    path = closeout / "signs.json"
    doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {
        "schema": "simpraxis.rsi_s2c.final_signs.v1", "signs": []}
    doc["signs"] = [s for s in doc.get("signs", []) if s.get("role") != args.role]
    doc["signs"].append({
        "role": args.role, "signer": args.signer, "verdict": args.verdict,
        "head": args.head, "comment": args.comment,
        "closure_sha256": _sha(Path(args.closure)),
        "lock_sha256": LK.lock_sha(Path(args.lock)),
        "signed_iso": utc_now_iso_z(),
    })
    fsutil.atomic_write_text(
        path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    print(json.dumps(doc, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
