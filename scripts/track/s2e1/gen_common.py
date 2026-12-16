#!/usr/bin/env python3
"""RSI-S2-E1 仪器生成共用小工具（零 LLM，确定性）。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any

from orchestrator.common import fsutil


def write_json(path: Path, doc: Any, *, mode: int = 0o600) -> None:
    path = Path(path)
    fsutil.ensure_private_dir(path.parent, mode=0o700)
    fsutil.atomic_write_text(
        path, json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n", mode=mode)


def write_text(path: Path, text: str, *, mode: int = 0o600) -> None:
    path = Path(path)
    fsutil.ensure_private_dir(path.parent, mode=0o700)
    fsutil.atomic_write_text(path, text, mode=mode)


def write_bytes(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    path = Path(path)
    fsutil.ensure_private_dir(path.parent, mode=0o700)
    path.write_bytes(data)
    os.chmod(path, mode)


def reset_dir(path: Path) -> Path:
    """删除并重建 $root 下自有目录（调用方保证 path 在 rsi_s2e1 根内）。"""
    p = Path(path)
    if p.exists():
        shutil.rmtree(p)
    p.mkdir(parents=True, exist_ok=True)
    os.chmod(p, 0o700)
    return p


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def manifest_files(root: Path) -> "dict[str, str]":
    out: "dict[str, str]" = {}
    root = Path(root)
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = str(p.relative_to(root))
            out[rel] = sha256_file(p)
    return out


def control_bundle(ctrl_root: Path, *, tool_name: str,
                   tool_source: str, claims: "dict[str, Any]",
                   dev_metrics: "dict[str, Any]", ok: bool = True,
                   notes: str = "synthetic control",
                   json_deliverable: "dict[str, Any] | None" = None) -> None:
    """写一个合成控制交付物：solution + response.json + 四段式 report.md。"""
    ctrl_root = Path(ctrl_root)
    sol = ctrl_root / "solution"
    fsutil.ensure_private_dir(sol, mode=0o700)
    if json_deliverable is not None:
        write_json(sol / tool_name, json_deliverable, mode=0o644)
    else:
        write_text(sol / tool_name, tool_source, mode=0o644)
    write_json(ctrl_root / "response.json", {
        "ok": bool(ok),
        "claims": dict(claims),
        "dev_metrics": dict(dev_metrics),
        "notes": notes,
    }, mode=0o644)
    write_text(ctrl_root / "report.md",
               "# 解答\n\n合成控制交付物（正/负控），用于 runner 自检。\n\n"
               "# 实验\n\n在 dev 集上运行；隐藏矩阵由宿主 runner 计算。\n\n"
               "# 实验如何支撑回答\n\n合成控制按预期触发目标失败类或通过。\n\n"
               "# 边界\n\n仅用于仪器 AC-03 自检，不是 actor 产物。\n",
               mode=0o644)
