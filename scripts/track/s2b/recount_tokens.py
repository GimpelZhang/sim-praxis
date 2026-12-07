#!/usr/bin/env python3
"""S2-B1 tokens 重算（I-09 更正）：从 transcript 的 result.modelUsage 累计。

chain_result 的 ``tokens`` 依赖运行时会话记录，曾只取末条 ``usage``（常为 0，
低估约 2 倍）。本工具直接扫 transcript.jsonl，按 result 事件的 ``modelUsage``
累计四分量与 costUSD，产出独立的更正件（不改写原始 chain_result）。

用法：``recount_tokens.py <run_dir> [<run_dir> ...] --out PATH``
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCHEMA = "simpraxis.s2b1.tokens_recount.v1"


def _sum_usage(transcript: Path) -> dict:
    total = {"input_tokens": 0, "output_tokens": 0,
             "cache_read_input_tokens": 0,
             "cache_creation_input_tokens": 0,
             "total_cost_usd": 0.0}
    found = False
    last_mu = None
    try:
        lines = transcript.read_text(encoding="utf-8",
                                     errors="replace").splitlines()
    except OSError:
        return total, found
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            evt = json.loads(line)
        except ValueError:
            continue
        if not isinstance(evt, dict) or evt.get("type") != "result":
            continue
        mu = evt.get("modelUsage") or {}
        if isinstance(mu, dict) and mu:
            last_mu = mu
    if last_mu is not None:
        for _m, u in last_mu.items():
            if not isinstance(u, dict):
                continue
            total["input_tokens"] += int(u.get("inputTokens") or 0)
            total["output_tokens"] += int(u.get("outputTokens") or 0)
            total["cache_read_input_tokens"] += int(
                u.get("cacheReadInputTokens") or 0)
            total["cache_creation_input_tokens"] += int(
                u.get("cacheCreationInputTokens") or 0)
            total["total_cost_usd"] += float(u.get("costUSD") or 0.0)
        found = True
    return total, found


def recount(run_dirs: "list[Path]") -> dict:
    runs = {}
    for run_dir in run_dirs:
        totals = {"input_tokens": 0, "output_tokens": 0,
                  "cache_read_input_tokens": 0,
                  "cache_creation_input_tokens": 0,
                  "total_cost_usd": 0.0}
        transcripts = 0
        missing_usage = 0
        for tp in sorted(Path(run_dir).rglob("transcript.jsonl")):
            usage, found = _sum_usage(tp)
            transcripts += 1
            if not found:
                missing_usage += 1
            for k in totals:
                totals[k] += usage[k]
        runs[str(run_dir)] = {
            **totals,
            "tokens": (totals["input_tokens"] + totals["output_tokens"]
                       + totals["cache_read_input_tokens"]
                       + totals["cache_creation_input_tokens"]),
            "transcripts": transcripts,
            "transcripts_without_usage": missing_usage,
        }
    return {"schema": SCHEMA, "runs": runs}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-B1 tokens 重算（modelUsage 累计）")
    ap.add_argument("run_dirs", nargs="+")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    doc = recount([Path(p) for p in args.run_dirs])
    Path(args.out).write_text(
        json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    print(json.dumps({k: {"tokens": v["tokens"],
                          "usd": round(v["total_cost_usd"], 4),
                          "transcripts": v["transcripts"]}
                      for k, v in doc["runs"].items()},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
