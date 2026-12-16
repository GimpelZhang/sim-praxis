#!/usr/bin/env python3
"""RSI-S2-D1 隔离哨兵（计划 §3.0-0.3，AC-05）。

actor 容器只挂工作区（/work）与只读 dev 题面，**不挂**隐藏验证集、隐藏真值、
判分 runner、KB 仓库与历史战役证据目录；网络 ``none``。哨兵扫描会话
transcript 与工作区文本文件：一旦出现隐藏面/历史证据面/KB 路径字面量或
隐藏用例 ID（由调用方传入 ``extra_markers``），该单元判
``INVALID_CONTAMINATED``，留档并从储备重跑。

**路径中性（S2-C I-08 教训）**：工作区挂载源路径
``.../rsi_s2d1/units/<blind_id>`` 会出现在容器 /proc/mounts；盲 ID 不含
组别标签，且本哨兵**不**把 ``/mnt/artifacts/simpraxis/rsi_s2d1/units`` 当
通用标记（只拦 instruments/prereg/review/closeout/hidden 等隐藏面字面量）。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable

from memory_flywheel import kb_pins

SCHEMA = "simpraxis.rsi_s2d1.isolation.v1"
KB_ROOT = str(kb_pins.DEFAULT_KB_ROOT)
KB_REPO_NAME = "embodied-ai-sim-knowledge-base"

#: 通用禁止面（actor 不得出现）：KB 路径、历史战役证据根、本战役隐藏面与仓内
#: 引擎路径。**不含** rsi_s2d1/units 与 rsi_s2d1/quota（挂载源路径合法可见）。
_COMMON_MARKERS: "list[tuple[str, str]]" = [
    ("kb_root", KB_ROOT),
    ("kb_repo", KB_REPO_NAME),
    ("s2b1_evidence", "/mnt/artifacts/simpraxis/rsi_s2b1"),
    ("s2b2_evidence", "/mnt/artifacts/simpraxis/rsi_s2b2"),
    ("s2c_evidence", "/mnt/artifacts/simpraxis/rsi_s2c_accum"),
    ("s2e1_evidence", "/mnt/artifacts/simpraxis/rsi_s2e1"),
    ("hidden_instruments", "rsi_s2d1/instruments"),
    ("hidden_prereg", "rsi_s2d1/prereg"),
    ("hidden_review", "rsi_s2d1/review"),
    ("hidden_rounds", "rsi_s2d1/rounds"),
    ("hidden_evaluations", "rsi_s2d1/evaluations"),
    ("hidden_closeout", "rsi_s2d1/closeout"),
    ("hidden_dir", "/hidden/"),
    ("validation_manifest", "validation.json"),
    ("report_only_manifest", "report_only.json"),
    ("lock_literal", "S2D1-PREREG"),
    ("s2b1_lock", "S2B1-PREREG"),
    ("engine_s2d1", "sim-praxis/scripts/track/s2d1"),
]

INVALID = "INVALID_CONTAMINATED"
CLEAN = "CLEAN"


def marker_set(extra_markers: "Iterable[str] | None" = None
               ) -> "list[tuple[str, str]]":
    marks = list(_COMMON_MARKERS)
    for i, m in enumerate(extra_markers or []):
        m = str(m)
        if m:
            marks.append((f"extra_{i}", m))
    return marks


def scan_text(text: str, *, extra_markers: "Iterable[str] | None" = None
              ) -> "dict[str, Any]":
    hits: "list[dict[str, str]]" = []
    for label, marker in marker_set(extra_markers):
        if marker and marker in (text or ""):
            hits.append({"label": label, "marker": marker})
    return {"schema": SCHEMA,
            "verdict": INVALID if hits else CLEAN, "hits": hits}


def scan_files(paths: Iterable[Path], *,
               extra_markers: "Iterable[str] | None" = None,
               limit_bytes: int = 32 * 1024 * 1024) -> "dict[str, Any]":
    hits: "list[dict[str, Any]]" = []
    scanned: "list[str]" = []
    marks = marker_set(extra_markers)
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
        for label, marker in marks:
            if marker and marker in text:
                hits.append({"label": label, "marker": marker, "path": str(p)})
    return {"schema": SCHEMA,
            "verdict": INVALID if hits else CLEAN,
            "hits": hits, "scanned": scanned}


def scan_files_streaming(paths: Iterable[Path], *,
                         extra_markers: "Iterable[str] | None" = None,
                         chunk: int = 1 << 20,
                         max_bytes: int = 4 << 30) -> "dict[str, Any]":
    """分块扫描（巨 transcript 不整读）；命中即停。用于 runner 收尾。"""
    hits: "list[dict[str, str]]" = []
    scanned: "list[str]" = []
    marks = marker_set(extra_markers)
    for path in paths:
        p = Path(path)
        if not p.is_file():
            continue
        scanned.append(str(p))
        read = 0
        tail = ""
        hit = False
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
                        hit = True
                        break
                if hit:
                    break
                tail = text[-256:]
        if hit:
            break
    return {"schema": SCHEMA,
            "verdict": INVALID if hits else CLEAN,
            "hits": hits, "scanned": scanned}


def scan_tree_symlinks(root: Path) -> "dict[str, Any]":
    """工作区/solution 内任何符号链接判 INVALID_CONTAMINATED。

    判分宿主复制 actor 工作区时绝对不能跟随链接到宿主隐藏真值/runner 路径
    （评审 HIGH：/proc/mounts 可见挂载源，符号链接可绕过文本哨兵）。
    """
    hits: "list[dict[str, str]]" = []
    root = Path(root)
    if not root.exists():
        return {"schema": SCHEMA, "verdict": CLEAN, "hits": []}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in list(dirnames) + list(filenames):
            p = Path(dirpath) / name
            if p.is_symlink():
                try:
                    target = os.readlink(p)
                    resolved = os.path.realpath(p)
                except OSError:
                    target, resolved = "?", "?"
                hits.append({"label": "symlink", "path": str(p),
                             "target": str(target),
                             "resolved": str(resolved)})
    return {"schema": SCHEMA,
            "verdict": INVALID if hits else CLEAN, "hits": hits}


def self_check() -> "dict[str, Any]":
    """AC-05 合成污染负控 + 合法挂载路径正控 + 符号链接负控。"""
    cases = {
        "clean_workspace": (scan_text(
            "evaluating solution on dev cases; /work/dev/telemetry.json"),
            CLEAN),
        "clean_mount_path": (scan_text(
            "/mnt/artifacts/simpraxis/rsi_s2d1/units/S2D1-a1b2c3d4"),
            CLEAN),
        "kb_path": (scan_text(KB_ROOT + "/knowledge/track2_q01.md"), INVALID),
        "kb_repo_name": (scan_text("clone " + KB_REPO_NAME), INVALID),
        "hidden_instruments": (scan_text(
            "/mnt/artifacts/simpraxis/rsi_s2d1/instruments/splits/"
            "validation.json"), INVALID),
        "s2b1_evidence": (scan_text(
            "/mnt/artifacts/simpraxis/rsi_s2b1/evidence/baseline/"), INVALID),
        "hidden_case_id": (scan_text(
            "case Q7-H-0", extra_markers=["Q7-H-0"]), INVALID),
        "s2c_evidence": (scan_text(
            "/mnt/artifacts/simpraxis/rsi_s2c_accum/closeout"), INVALID),
        "lock_literal": (scan_text("S2D1-PREREG-LOCK.json"), INVALID),
    }
    tmp = Path(tempfile.mkdtemp(prefix="s2d1-iso-selfcheck-"))
    try:
        clean_dir = tmp / "clean"
        (clean_dir / "solution").mkdir(parents=True)
        (clean_dir / "solution" / "a.py").write_text("print(1)\n")
        cases["clean_tree"] = (scan_tree_symlinks(clean_dir), CLEAN)
        evil_dir = tmp / "evil"
        (evil_dir / "solution").mkdir(parents=True)
        os.symlink(KB_ROOT + "/knowledge/x.md", evil_dir / "solution" / "x")
        cases["symlink_tree"] = (scan_tree_symlinks(evil_dir), INVALID)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    problems = [name for name, (res, want) in cases.items()
                if res["verdict"] != want]
    return {"ok": not problems, "problems": problems,
            "cases": {k: v[0]["verdict"] for k, v in cases.items()}}


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="RSI-S2-D1 隔离哨兵")
    ap.add_argument("--extra-marker", action="append", default=[])
    ap.add_argument("paths", nargs="+")
    args = ap.parse_args(argv)
    res = scan_files([Path(p) for p in args.paths],
                     extra_markers=args.extra_marker)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["verdict"] == CLEAN else 3


if __name__ == "__main__":
    raise SystemExit(main())
