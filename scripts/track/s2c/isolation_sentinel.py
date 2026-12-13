#!/usr/bin/env python3
"""S2-C 隔离哨兵（计划 §3.0-0.6 / AC-05）。

无包臂（N）不得接触经验包或 KB/S2-B1 证据面；带包臂（P）与负控臂（NC）只许
看到各自挂载的只读实验版/负控版文件，同样不得接触 KB 仓库或 S2-B1 证据目录。

命中即该会话 ``INVALID_CONTAMINATED``，从储备额度重跑（计划 §3.0-0.6、§4.3）。
哨兵在**合成污染样本**上必须能拦截（AC-05）。
"""

from __future__ import annotations

import sys
import sys as _sys
from pathlib import Path as _Path
_REPO = _Path(__file__).resolve().parents[3]
if str(_REPO) not in _sys.path:
    _sys.path.insert(0, str(_REPO))

import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from memory_flywheel import kb_pins

SCHEMA = "simpraxis.rsi_s2c.isolation.v1"

KB_ROOT = str(kb_pins.DEFAULT_KB_ROOT)
KB_REPO_NAME = "embodied-ai-sim-knowledge-base"
PACK_RELPATHS = ("knowledge/isaaclab_closedloop_vla.md",
                 "knowledge/robocasa_closedloop_vla.md")
S2B1_EVIDENCE = "/mnt/artifacts/simpraxis/rsi_s2b1/"

#: 无包臂额外禁止：经验包文件名与其内容哈希（KB 登记值）。
_PACK_MARKERS = list(PACK_RELPATHS) + list(kb_pins.KNOWLEDGE_ADDITIONS.values())
#: 所有臂共同禁止：KB 仓库与 S2-B1 证据面。
#: 注：不把 `/home/vipuser` 当通用标记——IsaacLab venv 的解释器符号链接需要
#: 同路径挂载 uv 目录（/home/vipuser/.local/share/uv），容器 /proc/mounts 会
#: 合法出现该前缀；KB 与 S2-B1 证据面才是隔离红线。
_COMMON_MARKERS = [KB_ROOT, KB_REPO_NAME, S2B1_EVIDENCE]

INVALID = "INVALID_CONTAMINATED"
CLEAN = "CLEAN"


def marker_set(arm: str) -> "list[tuple[str, str]]":
    """返回 [(标签, 字面量)]；arm ∈ {N,P,NC}。"""
    marks: "list[tuple[str, str]]" = [("common", m) for m in _COMMON_MARKERS]
    if arm == "N":
        marks += [("pack", m) for m in _PACK_MARKERS]
    elif arm in ("P", "NC"):
        # 带包臂允许自己挂载件的内容，但不得出现 KB 路径/哈希清单。
        marks += [("kb_hash", m) for m in kb_pins.KNOWLEDGE_ADDITIONS.values()]
    else:
        raise ValueError(f"未知臂：{arm!r}")
    return marks


def scan_text(text: str, *, arm: str) -> "dict[str, Any]":
    hits: "list[dict[str, str]]" = []
    for label, marker in marker_set(arm):
        if marker and marker in text:
            hits.append({"label": label, "marker": marker})
    return {"schema": SCHEMA, "arm": arm,
            "verdict": INVALID if hits else CLEAN, "hits": hits}


def scan_files(paths: Iterable[Path], *, arm: str,
               limit_bytes: int = 32 * 1024 * 1024) -> "dict[str, Any]":
    """扫描会话 transcript/日志等文本文件（二进制跳过；超限截断）。"""
    hits: "list[dict[str, str]]" = []
    scanned: "list[str]" = []
    for path in paths:
        p = Path(path)
        if not p.is_file():
            continue
        try:
            data = p.read_bytes()[:limit_bytes]
        except OSError:
            continue
        scanned.append(str(p))
        text = data.decode("utf-8", errors="replace")
        found = scan_text(text, arm=arm)
        for hit in found["hits"]:
            hits.append({**hit, "path": str(p)})
    return {"schema": SCHEMA, "arm": arm,
            "verdict": INVALID if hits else CLEAN,
            "hits": hits, "scanned": scanned}


def scan_files_streaming(paths: Iterable[Path], *, arm: str,
                         chunk: int = 1 << 20,
                         max_bytes: int = 4 << 30) -> "dict[str, Any]":
    """分块扫描（巨 transcript 不整读）；命中即停。用于 runner 收尾。"""
    marks = marker_set(arm)
    hits: "list[dict[str, str]]" = []
    scanned: "list[str]" = []
    for path in paths:
        p = Path(path)
        if not p.is_file():
            continue
        scanned.append(str(p))
        read = 0
        tail = ""
        with p.open("rb") as fh:
            while read < max_bytes:
                data = fh.read(chunk)
                if not data:
                    break
                read += len(data)
                text = tail + data.decode("utf-8", errors="replace")
                for label, marker in marks:
                    if marker and marker in text:
                        hits.append({"label": label, "marker": marker,
                                     "path": str(p)})
                        break
                if hits:
                    break
                tail = text[-256:]
        if hits:
            break
    return {"schema": SCHEMA, "arm": arm,
            "verdict": INVALID if hits else CLEAN,
            "hits": hits, "scanned": scanned}


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="S2-C 隔离哨兵")
    ap.add_argument("--arm", required=True, choices=("N", "P", "NC"))
    ap.add_argument("paths", nargs="+")
    args = ap.parse_args(argv)
    res = scan_files([Path(p) for p in args.paths], arm=args.arm)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["verdict"] == CLEAN else 3


if __name__ == "__main__":
    raise SystemExit(main())
