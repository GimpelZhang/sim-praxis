#!/usr/bin/env python3
"""冷跑对账：当前分支 vs 基线（main 307d12f）失败节点集合差（AC-15 零新增红）。

用法同 S2C；只认 pytest 的 ``FAILED <nodeid>`` 汇总行与末尾计数行。
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

_FAILED_RE = re.compile(r"^FAILED\s+(\S+)", re.M)
_COUNTS = ("passed", "failed", "skipped", "deselected", "errors")


def parse(path: Path) -> "dict[str, object]":
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    failed = sorted(set(_FAILED_RE.findall(text)))
    counts: "dict[str, int]" = {}
    summary = None
    for line in reversed(text.splitlines()):
        if "passed" in line or "failed" in line:
            summary = line
            break
    if summary:
        for name in _COUNTS:
            m = re.search(rf"(\d+)\s+{name}", summary)
            if m:
                counts[name] = int(m.group(1))
    return {"path": str(path), "failed": failed, "counts": counts}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="冷跑失败集对账")
    ap.add_argument("--current", required=True)
    ap.add_argument("--baseline", required=True)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    cur = parse(Path(args.current))
    base = parse(Path(args.baseline))
    new = sorted(set(cur["failed"]) - set(base["failed"]))
    fixed = sorted(set(base["failed"]) - set(cur["failed"]))
    report = {"schema": "simpraxis.rsi_s2d1.cold_run_compare.v1",
              "current": cur, "baseline": base,
              "new_failures": new, "fixed": fixed,
              "zero_new_red": not new}
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0 if not new else 3


if __name__ == "__main__":
    raise SystemExit(main())
