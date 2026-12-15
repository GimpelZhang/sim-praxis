#!/usr/bin/env python3
"""S2-C 单元完成后的大目录清理（磁盘守卫；保留行为证据）。

删除对象（按目录名白名单）：weights/venvs/wheels/third_party/pydeps/
gr00t_src/vendor/.cache/hf/models/checkpoints —— 这些是环境/模型安装物，
不是行为证据。删除前写入 ``prune_manifest.json``（目录→文件数/字节/顶层
条目/小配置文件 sha256），保留 frames/logs/runs/scripts/response.json/
telemetry/HANDOFF.md 等行为与交付证据。

安全：只允许 ``--root`` 位于 rsi_s2c_accum/sessions 之下；``--dry-run``
只统计不删除；默认阈值 3 GiB，小于阈值不动。
"""
from __future__ import annotations

import sys
import sys as _sys
from pathlib import Path as _Path
_REPO = _Path(__file__).resolve().parents[3]
if str(_REPO) not in _sys.path:
    _sys.path.insert(0, str(_REPO))

import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any

from orchestrator.common import fsutil
from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.runtime_paths import rsi_s2c_accum_sessions_dir

SCHEMA = "simpraxis.rsi_s2c.prune_manifest.v1"
#: 只删明确的安装/缓存目录；按**前缀**匹配以覆盖 actor 自命名变体
#: （venv_pi、wheelhouse_pi、weights_pi 等，robocasa-N3 实证）。
TARGET_PREFIXES = ("weights", "venv", "wheels", "wheelhouse", "pydeps",
                   "hf", ".cache")
#: 只统计、不删除（可能是适配/转换产物或证据）。
STAT_ONLY_PREFIXES = ("models", "checkpoints", "third_party", "vendor",
                      "gr00t_src")


def _is_target(name: str) -> bool:
    return any(name == p or name.startswith(p) for p in TARGET_PREFIXES)


def _is_stat_only(name: str) -> bool:
    return any(name == p or name.startswith(p) for p in STAT_ONLY_PREFIXES)
DEFAULT_THRESHOLD = 3 * 1024 ** 3


def _sha_small(path: Path, limit: int = 1 << 20) -> "str | None":
    try:
        if path.stat().st_size > limit:
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _dir_stats(path: Path) -> "dict[str, Any]":
    files = 0
    total = 0
    configs: "dict[str, str]" = {}
    for root, _dirs, names in os.walk(path):
        for name in names:
            p = Path(root) / name
            try:
                size = p.stat().st_size
            except OSError:
                continue
            files += 1
            total += size
            if (len(configs) < 200 and p.suffix.lower() in
                    (".json", ".yaml", ".yml", ".txt") and size <= 1 << 20):
                sha = _sha_small(p)
                if sha:
                    configs[str(p.relative_to(path))] = sha
    return {"files": files, "bytes": total, "config_sha256": configs}


def prune_root(root: Path, *, threshold: int = DEFAULT_THRESHOLD,
               dry_run: bool = False) -> "dict[str, Any]":
    sessions = Path(rsi_s2c_accum_sessions_dir()).resolve()
    root = Path(root).resolve()
    if not root.is_relative_to(sessions):
        raise ValueError(f"REFUSE_PRUNE_OUTSIDE_SESSIONS: {root}")
    targets = [p for p in root.iterdir()
               if p.is_dir() and _is_target(p.name)]
    stat_only = {p.name: _dir_stats(p) for p in root.iterdir()
                 if p.is_dir() and _is_stat_only(p.name)}
    stats = {p.name: _dir_stats(p) for p in targets}
    total = sum(v["bytes"] for v in stats.values())
    manifest = {
        "schema": SCHEMA, "created_iso": utc_now_iso_z(),
        "root": str(root), "threshold_bytes": threshold,
        "total_bytes": total, "dry_run": dry_run,
        "targets": stats, "stat_only": stat_only, "deleted": [],
    }
    if total >= threshold and not dry_run:
        for p in targets:
            shutil.rmtree(p)
            manifest["deleted"].append(p.name)
    fsutil.atomic_write_text(
        root / "prune_manifest.json",
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return manifest


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-C 工作区大目录清理")
    ap.add_argument("--root", required=True)
    ap.add_argument("--threshold-gib", type=float, default=3.0)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    m = prune_root(Path(args.root),
                   threshold=int(args.threshold_gib * 1024 ** 3),
                   dry_run=args.dry_run)
    print(json.dumps({k: m[k] for k in ("root", "total_bytes", "deleted",
                                        "dry_run")}, ensure_ascii=False,
                     indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
