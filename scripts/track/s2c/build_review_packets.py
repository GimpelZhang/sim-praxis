#!/usr/bin/env python3
"""S2-C 阶段 3 前：构造盲评审包（AC-09/AC-10）。

包内**不含臂别、不含 unit_id、不含宿主私有路径**；只带盲 ID、链名、交付摘要、
宿主验证结果、失败事件候选片段（规则抽取，供双通道归类）与 E2 状态
（机器读数，不参与 E1 归类）。臂别映射留在 `prereg/S2C-PREREG.json`（0600）。

E5 负控行为在**揭盲后**单独评（计划允许：归类完成之后再揭盲；E5 本质需要知道
该会话拿到的是负控材料），不进入盲包。
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_REPO = _Path(__file__).resolve().parents[3]
if str(_REPO) not in _sys.path:
    _sys.path.insert(0, str(_REPO))

import argparse
import json
import re
from pathlib import Path
from typing import Any, Mapping

from orchestrator.common import fsutil
from orchestrator.common.runtime_paths import (
    rsi_s2c_accum_prereg_dir, rsi_s2c_accum_review_dir,
    rsi_s2c_accum_sessions_dir)

from scripts.track.s2c import prereg as PR

SCHEMA = "simpraxis.rsi_s2c.review_packet.v1"
_ERROR_RE = re.compile(
    r"Traceback|Error|Exception|CUDA out of memory|OutOfMemoryError|"
    r"Segmentation fault|exit code [1-9][0-9]*|OSError|ModuleNotFound|"
    r"ImportError|failed|FAILED|失败", re.I)
_MAX_SNIPPETS = 40


def _snippets(transcript: Path) -> "list[str]" | list:
    if not transcript.is_file():
        return []
    out: "list[str]" = []
    for line in transcript.read_text(encoding="utf-8", errors="replace").splitlines():
        text = line.strip()
        if not text or not _ERROR_RE.search(text):
            continue
        out.append(text[:400])
        if len(out) >= _MAX_SNIPPETS:
            break
    return out


def build_packet(result: Mapping[str, Any]) -> "dict[str, Any]":
    transcripts = [Path(p) for p in result.get("transcripts") or []]
    snippets: "list[str]" = []
    for t in transcripts:
        snippets.extend(_snippets(t))
    response = {}
    rp = Path(str(result.get("response_path") or ""))
    if rp.is_file():
        try:
            response = json.loads(rp.read_text(encoding="utf-8"))
        except ValueError:
            response = {}
    return {
        "schema": SCHEMA,
        "blind_id": result["blind_id"],
        "chain": result["chain"],
        "session_count": result.get("session_count"),
        "handoff_present": result.get("handoff_present"),
        "delivered": result.get("delivered"),
        "e3_first_pass": result.get("e3_first_pass"),
        "e4_success": result.get("e4_success"),
        "model": result.get("model"),
        "backend": result.get("backend"),
        "verify": result.get("verify"),
        "e1_candidates": result.get("e1_candidates"),
        "e2": {k: v for k, v in (result.get("e2") or {}).items()
               if k in ("status", "reason")},
        "failure_snippets": snippets[:_MAX_SNIPPETS],
        "response_deliverable": response,
    }


def build_all(*, sessions_dir: Path, prereg_path: Path,
              out_dir: Path) -> "dict[str, Any]":
    prereg = PR.load_prereg(prereg_path)
    known = {u["unit_id"]: u for u in prereg["units"]}
    out_dir = fsutil.ensure_private_dir(Path(out_dir), mode=0o700)
    packets: "dict[str, str]" = {}
    problems: "list[str]" = []
    for unit_id, unit in known.items():
        rp = sessions_dir / f"{unit_id}_result.json"
        if not rp.is_file():
            problems.append(f"{unit_id}: RESULT_MISSING")
            continue
        result = json.loads(rp.read_text(encoding="utf-8"))
        packet = build_packet(result)
        # 防泄漏：包内不得出现臂别/unit_id 字样。
        text = json.dumps(packet, ensure_ascii=False)
        for token in (unit_id, "isaaclab-N", "isaaclab-P", "isaaclab-NC",
                      "robocasa-N", "robocasa-P"):
            if token in text:
                problems.append(f"{unit_id}: PACKET_LEAK {token}")
        path = out_dir / f"{unit['blind_id']}.json"
        fsutil.atomic_write_text(
            path, json.dumps(packet, ensure_ascii=False, indent=2) + "\n",
            mode=0o600)
        packets[unit["blind_id"]] = str(path)
    index = {"schema": SCHEMA + ".index",
             "packets": packets, "problems": problems}
    fsutil.atomic_write_text(
        out_dir / "index.json",
        json.dumps(index, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return index


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-C 盲评审包")
    ap.add_argument("--sessions-dir", default=str(rsi_s2c_accum_sessions_dir()))
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG.json"))
    ap.add_argument("--out-dir", default=str(
        Path(rsi_s2c_accum_review_dir()) / "packets"))
    args = ap.parse_args(argv)
    index = build_all(sessions_dir=Path(args.sessions_dir),
                      prereg_path=Path(args.prereg),
                      out_dir=Path(args.out_dir))
    print(json.dumps(index, ensure_ascii=False, indent=2))
    return 0 if not index["problems"] else 3


if __name__ == "__main__":
    sys.exit(main())
