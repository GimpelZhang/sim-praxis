#!/usr/bin/env python3
"""S2-C 阶段 3 前：构造盲评审包（AC-09/AC-10）。

包内**不含臂别、不含 unit_id、不含宿主私有路径**；只带盲 ID、链名、交付摘要、
宿主验证结果、失败事件候选片段（规则抽取，供双通道归类）与 E2 状态
（机器读数，不参与 E1 归类）。臂别映射留在 `prereg/S2C-PREREG.json`（0600）。

E5 负控行为在**揭盲后**单独评（计划允许：归类完成之后再揭盲；E5 本质需要知道
该会话拿到的是负控材料），不进入盲包。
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
    """只取首次闭环标记**之前**的失败片段（E1 的定义面；流式读，防巨文件）。"""
    if not transcript.is_file():
        return []
    out: "list[str]" = []
    with transcript.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if "S2C_FIRST_CLOSEDLOOP_STEP" in line:
                break
            text = line.strip()
            if not text or not _ERROR_RE.search(text):
                continue
            out.append(text[:400])
            if len(out) >= _MAX_SNIPPETS:
                break
    return out


def _marker_context(transcript: Path, *, radius: int = 4) -> "list[str]":
    """标记行前后各 radius 行（流式；供盲评核对标记是否在真实闭环步上）。"""
    if not transcript.is_file():
        return []
    from collections import deque
    before: "deque[str]" = deque(maxlen=radius)
    after: "list[str]" = []
    in_ctx = False
    with transcript.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if in_ctx:
                after.append(line[:400])
                if len(after) > radius:
                    break
                continue
            if "S2C_FIRST_CLOSEDLOOP_STEP" in line:
                in_ctx = True
                after.append(line[:400])
            else:
                before.append(line[:400])
    if not in_ctx:
        return []
    return list(before) + after[:-1] + ([after[-1]] if after else [])


def _telemetry_first_line(closedloop_file: str) -> "str | None":
    p = Path(closedloop_file)
    if not p.is_file():
        return None
    try:
        return p.read_text(encoding="utf-8", errors="replace").splitlines()[0][:400]
    except (OSError, IndexError):
        return None


def build_packet(result: Mapping[str, Any]) -> "dict[str, Any]":
    transcripts = [Path(p) for p in result.get("transcripts") or []]
    snippets: "list[str]" = []
    for t in transcripts:
        snippets.extend(_snippets(t))
    marker_ctx: "list[str]" = []
    for t in transcripts:
        marker_ctx = _marker_context(t)
        if marker_ctx:
            break
    telemetry_line = None
    for s in result.get("sessions") or []:
        telemetry_line = _telemetry_first_line(str(s.get("closedloop_file") or ""))
        if telemetry_line:
            break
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
               if k in ("status", "reason", "marker_session")},
        "marker_context": marker_ctx,
        "telemetry_first_line": telemetry_line,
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
             "packets": packets, "problems": problems,
             "e1_rule": ("每单元首次闭环标记之前的失败事件；同一根因只计一个"
                         "（续跑会话重新遇到的同一问题不重复计数）；只归入"
                         "SEL_WRONG_MODEL / ADAPT_CRASH / VRAM_OOM / TOOLCHAIN_BUG。"),
             "failure_classes": {
                 "SEL_WRONG_MODEL": "选型错误：原生支持/显存预算/闭环工作量判断失准",
                 "ADAPT_CRASH": "适配接线崩溃：安装、接口、驱动或环境依赖失败",
                 "VRAM_OOM": "显存不足：模型+仿真超出资源包络",
                 "TOOLCHAIN_BUG": "工具链自身崩溃（如 runner 间歇 exit 139）",
             }}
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
