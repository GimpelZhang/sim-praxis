#!/usr/bin/env python3
"""记录 S2D1 阶段 0 LOCK 双通道评审：写 review/lock_review_<ch>.json + signs.json。

用法（stdin 传评审 JSON）：
```
python scripts/track/s2d1/record_lock_sign.py --channel A --signer s2d1-review-a \\
  --head $(git rev-parse HEAD) < review_a.json
```
评审 JSON 形状：{"channel":"A","verdict":"APPROVE|APPROVE_WITH_COMMENTS|REJECT",
"findings":[{"severity":"HIGH|MEDIUM|LOW","item":"..."}],"summary":"..."}
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2d1_prereg_dir, rsi_s2d1_review_dir)

from scripts.track.s2d1 import lock_s2d1 as LK  # noqa: E402


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="记录 S2D1 LOCK 评审签名")
    ap.add_argument("--channel", required=True, choices=("A", "B"))
    ap.add_argument("--signer", required=True)
    ap.add_argument("--head", default="")
    ap.add_argument("--allow-engine-mismatch", action="store_true")
    ap.add_argument("--lock", default=str(
        Path(rsi_s2d1_prereg_dir()) / "S2D1-PREREG-LOCK.json"))
    args = ap.parse_args(argv)
    doc = json.load(sys.stdin)
    lock_doc = json.loads(Path(args.lock).read_text(encoding="utf-8"))
    engine_head = lock_doc.get("engine_head")
    if not args.head:
        args.head = engine_head or ""
    if not args.head:
        raise SystemExit("SIGN_HEAD_MISSING: --head 为空且 LOCK 无 engine_head")
    if engine_head and args.head != engine_head and not args.allow_engine_mismatch:
        raise SystemExit(f"SIGN_HEAD_MISMATCH: sign={args.head} "
                         f"lock_engine={engine_head}")
    verdict = doc.get("verdict")
    if verdict not in ("APPROVE", "APPROVE_WITH_COMMENTS", "REJECT"):
        raise SystemExit(f"BAD_VERDICT:{verdict}")
    review_dir = fsutil.ensure_private_dir(Path(rsi_s2d1_review_dir()),
                                           mode=0o700)
    out = review_dir / f"lock_review_{args.channel}.json"
    fsutil.atomic_write_text(
        out, json.dumps(doc, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    comments = [f"[{f.get('severity')}] {f.get('item')}"
                for f in (doc.get("findings") or [])]
    signs = LK.append_sign(Path(args.lock), channel=args.channel,
                           signer=args.signer, verdict=verdict,
                           comments=comments, head=args.head)
    print(json.dumps({"review": str(out),
                      "signs": len(signs.get("signs") or []),
                      "lock_sha256": signs.get("lock_sha256")},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
