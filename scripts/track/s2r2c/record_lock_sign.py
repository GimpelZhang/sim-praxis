#!/usr/bin/env python3
"""记录 S2-R2c 阶段 0 LOCK 双通道评审：写 review/lock_review_<ch>.json + signs.json。"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.runtime_paths import rsi_s2r2c_prereg_dir, rsi_s2r2c_review_dir  # noqa: E402
from scripts.track.s2r2c import lock_s2r2c as LK  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", required=True, choices=("A", "B", "D"))
    ap.add_argument("--signer", required=True)
    ap.add_argument("--head", default="")
    ap.add_argument("--lock", default=str(Path(rsi_s2r2c_prereg_dir()) / LK.LOCK_NAME))
    args = ap.parse_args(argv)
    doc = json.load(sys.stdin)
    lock = json.loads(Path(args.lock).read_text(encoding="utf-8"))
    head = args.head or lock.get("engine_head", "")
    if not head:
        raise SystemExit("SIGN_HEAD_MISSING")
    verdict = doc.get("verdict")
    if verdict not in ("APPROVE", "APPROVE_WITH_COMMENTS", "REJECT"):
        raise SystemExit(f"BAD_VERDICT:{verdict}")
    review_dir = fsutil.ensure_private_dir(Path(rsi_s2r2c_review_dir()), mode=0o700)
    out = review_dir / ("lock_review_design.json" if args.channel == "D" else f"lock_review_{args.channel}.json")
    if isinstance(doc, dict):
        doc = {**doc, "_lock_sha256": lock.get("lock_sha256"), "_rules_sha256": lock.get("rules_sha256"),
               "_head": head, "_channel": args.channel}
    if out.is_file():
        from datetime import datetime, timezone
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        sup = fsutil.ensure_private_dir(review_dir / "superseded", mode=0o700) / ts
        fsutil.ensure_private_dir(sup, mode=0o700)
        shutil.copyfile(out, sup / out.name)
    fsutil.atomic_write_text(out, json.dumps(doc, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    entry = LK.append_sign(Path(args.lock), channel=args.channel, signer=args.signer,
                           verdict=verdict, head=head, summary=str(doc.get("summary", "")),
                           findings=doc.get("findings") or [])
    print(json.dumps({"recorded": str(out), "entry": entry}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
