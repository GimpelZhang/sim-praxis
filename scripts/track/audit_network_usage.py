#!/usr/bin/env python3
"""actor transcript 网络行为审计（design 2026-12-01 要求）。

代理日志只覆盖走代理的流量；本审计逐条列出 transcript 里**可能发起网络**的工具调用，
覆盖绕过代理的情形（原始 socket / requests / urllib / unset 代理 / --noproxy 等）。

用法：python scripts/track/audit_network_usage.py --transcript <transcript.jsonl>
     [--proxy-log <net_denials.jsonl>] [--out audit.json]

输出：每条命中 {tool, command, kind, near_proxy_events}；kind ∈
  {via_proxy_expected, raw_socket, unset_proxy, package_install, other}
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

NET_PATTERNS = [
    ("package_install", re.compile(r"\b(pip3?|uv pip)\s+install|apt(-get)?\s+install")),
    ("via_proxy_expected", re.compile(r"\b(curl|wget|git\s+clone|git\s+fetch|pip\s+download)\b")),
    ("unset_proxy", re.compile(r"unset\s+.*(proxy|PROXY)|--noproxy|NO_PROXY=\"?\"?")),
    ("raw_socket", re.compile(r"\b(socket\.|requests\.|urllib|http\.client|aiohttp|"
                              "create_connection|socket\()")),
]


def _parse_ts(text: str) -> "datetime | None":
    for fmt in ("%Y-%m-%dT%H:%M:%SZ",):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            continue
    return None


def _load_proxy_events(path: "Path | None") -> "list[dict]":
    if not path or not path.is_file():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        ts = _parse_ts(str(ev.get("ts_utc", "")))
        ev["_ts"] = ts
        events.append(ev)
    return events


def audit(transcript: Path, proxy_log: "Path | None") -> dict:
    events = _load_proxy_events(proxy_log)
    rows: "list[dict]" = []
    total_tool_calls = 0
    for line in transcript.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        try:
            evt = json.loads(line)
        except ValueError:
            continue
        msg = evt.get("message") or {}
        content = msg.get("content") or []
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            total_tool_calls += 1
            name = block.get("name")
            inp = block.get("input") or {}
            cmd = ""
            if name == "Bash":
                cmd = str(inp.get("command") or "")
            else:
                cmd = json.dumps(inp, ensure_ascii=False)[:400]
            kinds = [k for k, pat in NET_PATTERNS if pat.search(cmd)]
            if kinds:
                rows.append({"tool": name, "command": cmd[:600],
                             "kind": sorted(set(kinds))})
    # 代理事件按种类统计（覆盖走代理的流量；不覆盖绕过）
    summary = {"allow": 0, "deny": 0}
    for ev in events:
        summary[str(ev.get("decision", "?"))] = summary.get(str(ev.get("decision", "?")), 0) + 1
    return {"schema": "simpraxis.track.network_audit.v1",
            "transcript": str(transcript),
            "proxy_log": str(proxy_log) if proxy_log else None,
            "total_tool_calls": total_tool_calls,
            "network_related": rows,
            "proxy_summary": summary,
            "note": ("kind=via_proxy_expected 表示走 HTTPS_PROXY（受白名单约束）；"
                     "raw_socket/unset_proxy 表示可能绕过代理，必须人工核对；"
                     "package_install 在依赖预装场景应不存在")}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="actor transcript 网络行为审计")
    ap.add_argument("--transcript", required=True)
    ap.add_argument("--proxy-log", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    doc = audit(Path(args.transcript), Path(args.proxy_log) if args.proxy_log else None)
    text = json.dumps(doc, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text[:4000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
