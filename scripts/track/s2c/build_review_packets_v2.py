#!/usr/bin/env python3
"""S2-C 阶段 3：补充盲包 v2（design 2026-12-16 要求）。

每个盲包给出首次真实闭环标记之前**全部**候选（不设 40 条上限），每条带：
候选编号(1..N 顺序)、工具名、命令原文前 300 字符、退出码、是否后台任务及最终
状态、结果前 200 字符与末 500 字符、所属会话序号（多会话时）。

仍然只带盲编号与链名；不含臂别/unit_id/宿主路径。E2 元数据采用 rev11 统一
重算口径（review/e2_rev11.json 优先），不沿用旧 result 的过时状态。
"""
from __future__ import annotations

import sys
import sys as _sys
from pathlib import Path as _Path
_REPO = _Path(__file__).resolve().parents[3]
if str(_REPO) not in _sys.path:
    _sys.path.insert(0, str(_REPO))

import argparse
import json
import re
from pathlib import Path
from typing import Any

from orchestrator.common import fsutil
from orchestrator.common.runtime_paths import (
    rsi_s2c_accum_prereg_dir, rsi_s2c_accum_review_dir,
    rsi_s2c_accum_sessions_dir)

from scripts.track.s2c import marker_scan as MS
from scripts.track.s2c import prereg as PR

SCHEMA = "simpraxis.rsi_s2c.review_packet.v2"
_FAIL_RE = re.compile(
    r"Traceback|Error|Exception|No module named|No matching distribution|"
    r"command not found|No such file|Could not find|failed|FAILED|"
    r"Exit code [1-9][0-9]*|HTTP/[0-9.]+ [45][0-9][0-9]|timed out|timeout|"
    r"truncat|refused|401|403|404", re.I)
ARM_HINTS = ("/opt/experience", "experience_pack", "经验包", "S2-B1",
             "rsi_s2b1")


def _redact(text: str, unit_id: "str | None" = None) -> str:
    out = text or ""
    if unit_id:
        out = out.replace(f"sessions/{unit_id}", "sessions/[UNIT]")
        out = out.replace(unit_id, "[UNIT]")
    out = out.replace("/mnt/artifacts/simpraxis/rsi_s2c_accum/sessions",
                      "[SESSIONS]")
    out = out.replace("rsi_s2c_accum/sessions", "[SESSIONS]")
    for h in ARM_HINTS:
        out = out.replace(h, "[REDACTED_ARM_HINT]")
    return out


def _result_text(block: dict) -> str:
    c = block.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts = []
        for x in c:
            if isinstance(x, dict) and x.get("type") == "text":
                parts.append(str(x.get("text") or ""))
            elif isinstance(x, str):
                parts.append(x)
        return "\n".join(parts)
    return ""


def _cmd_of(name: str, inp: Any) -> str:
    if isinstance(inp, dict):
        for key in ("command", "file_path", "pattern", "description", "prompt"):
            if isinstance(inp.get(key), str) and inp[key]:
                return inp[key]
        return json.dumps(inp, ensure_ascii=False)
    return str(inp)


def _exit_code(text: str, is_error: bool) -> "int | None":
    m = re.search(r"[Ee]xit code (\d+)", text or "")
    if m:
        return int(m.group(1))
    return None


def collect_candidates(transcripts: "list[Path]",
                       unit_id: "str | None" = None) -> "dict[str, Any]":
    cands: "list[dict[str, Any]]" = []
    no_intent = 0
    for s_idx, path in enumerate(transcripts, start=1):
        if not Path(path).is_file():
            continue
        marker_idx = MS.marker_line_index(Path(path))
        tools: "dict[str, dict[str, Any]]" = {}
        with Path(path).open("r", encoding="utf-8", errors="replace") as fh:
            for line_no, line in enumerate(fh):
                if marker_idx is not None and line_no >= marker_idx:
                    break
                s = line.strip()
                if not s.startswith("{"):
                    continue
                try:
                    evt = json.loads(s)
                except ValueError:
                    continue
                if not isinstance(evt, dict):
                    continue
                msg = evt.get("message")
                if not isinstance(msg, dict):
                    continue
                blocks = msg.get("content")
                if not isinstance(blocks, list):
                    continue
                if evt.get("type") == "assistant":
                    for b in blocks:
                        if not isinstance(b, dict) or b.get("type") != "tool_use":
                            continue
                        inp = b.get("input")
                        tools[str(b.get("id"))] = {
                            "name": str(b.get("name") or ""),
                            "input": inp,
                            "background": bool(isinstance(inp, dict)
                                               and inp.get("run_in_background")),
                        }
                    continue
                if evt.get("type") != "user":
                    continue
                for b in blocks:
                    if not isinstance(b, dict) or b.get("type") != "tool_result":
                        continue
                    tid = str(b.get("tool_use_id"))
                    tool = tools.get(tid)
                    text = _result_text(b)
                    is_error = bool(b.get("is_error"))
                    if tool is None:
                        if is_error or _FAIL_RE.search(text):
                            no_intent += 1
                        continue
                    background = bool(tool.get("background"))
                    failure = (is_error or bool(_FAIL_RE.search(text))
                               or bool(re.search(r"Exit code [1-9]", text)))
                    if not failure and not background:
                        continue
                    cmd = _cmd_of(tool["name"], tool.get("input"))
                    intent_visible = bool(
                        isinstance(tool.get("input"), dict)
                        and any(isinstance(tool["input"].get(k), str)
                                and tool["input"].get(k)
                                for k in ("command", "file_path", "pattern",
                                          "description")))
                    if not intent_visible:
                        no_intent += 1
                    bg_status = ""
                    if background:
                        if re.search(r"status[=:]\s*failed|failed", text, re.I):
                            bg_status = "failed"
                        elif re.search(r"running|background", text, re.I):
                            bg_status = "running"
                    cands.append({
                        "candidate": len(cands) + 1,
                        "session": s_idx,
                        "tool": tool["name"],
                        "command": _redact(cmd, unit_id)[:300],
                        "exit_code": _exit_code(text, is_error),
                        "is_error": is_error,
                        "background": background,
                        "background_status": bg_status,
                        "intent_visible": intent_visible,
                        "result_head": _redact(text, unit_id)[:200],
                        "result_tail": _redact(text, unit_id)[-500:],
                    })
    return {"candidates": cands, "no_intent_count": no_intent}


def build(*, prereg_path: Path, sessions_dir: Path, out_dir: Path,
          review_dir: Path) -> "dict[str, Any]":
    prereg = PR.load_prereg(prereg_path)
    rev11 = {}
    rp = review_dir / "e2_rev11.json"
    if rp.is_file():
        rev11 = json.loads(rp.read_text(encoding="utf-8")).get("units") or {}
    out_dir = fsutil.ensure_private_dir(Path(out_dir), mode=0o700)
    packets: "dict[str, str]" = {}
    problems: "list[str]" = []
    for unit in prereg["units"]:
        res_path = sessions_dir / f"{unit['unit_id']}_result.json"
        if not res_path.is_file():
            problems.append(f"{unit['unit_id']}: RESULT_MISSING")
            continue
        res = json.loads(res_path.read_text(encoding="utf-8"))
        transcripts = [Path(p) for p in (res.get("transcripts") or [])]
        col = collect_candidates(transcripts, unit["unit_id"])
        e2 = rev11.get(unit["unit_id"]) or res.get("e2") or {}
        packet = {
            "schema": SCHEMA,
            "blind_id": unit["blind_id"],
            "chain": unit["chain"],
            "session_count": res.get("session_count"),
            "candidates_total": len(col["candidates"]),
            "no_intent_count": col["no_intent_count"],
            "e2_rev11": {k: e2.get(k) for k in
                         ("status", "reason", "tool_calls", "offset_s")},
            "candidates": col["candidates"],
        }
        text = json.dumps(packet, ensure_ascii=False)
        for token in (unit["unit_id"], "isaaclab-N", "isaaclab-P",
                      "robocasa-N", "robocasa-P", "/opt/experience",
                      "experience_pack", "经验包"):
            if token in text:
                problems.append(f"{unit['unit_id']}: PACKET_LEAK {token}")
        path = out_dir / f"{unit['blind_id']}.json"
        fsutil.atomic_write_text(
            path, json.dumps(packet, ensure_ascii=False, indent=2) + "\n",
            mode=0o600)
        packets[unit["blind_id"]] = str(path)
    index = {"schema": SCHEMA + ".index", "packets": packets,
             "problems": problems}
    fsutil.atomic_write_text(
        out_dir / "index.json",
        json.dumps(index, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return index


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-C 补充盲包 v2")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG.json"))
    ap.add_argument("--sessions-dir", default=str(rsi_s2c_accum_sessions_dir()))
    ap.add_argument("--review-dir", default=str(rsi_s2c_accum_review_dir()))
    ap.add_argument("--out-dir", default=str(
        Path(rsi_s2c_accum_review_dir()) / "packets_v2"))
    args = ap.parse_args(argv)
    idx = build(prereg_path=Path(args.prereg),
                sessions_dir=Path(args.sessions_dir),
                out_dir=Path(args.out_dir),
                review_dir=Path(args.review_dir))
    print(json.dumps(idx, ensure_ascii=False, indent=2))
    return 0 if not idx["problems"] else 3


if __name__ == "__main__":
    sys.exit(main())
