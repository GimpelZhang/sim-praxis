#!/usr/bin/env python3
"""交付件 → solution_manifest.v1 → KB 落位（S2e Plan §阶段 3 末）。

纪律：
* 只写 manifest 与落件副本；**KB push 仍是人工 STOP 门**（本脚本永不 push）；
* 逐件 sha256、C4 相对路径（无绝对路径/``..``/符号链接）、单文件 ≤10 MB；
* 生成后立即用引擎仓唯一解析器 ``orchestrator.solutions.resolver.load_manifest``
  复验（fail-closed）——解析器不过即不写 KB。
* ``--apply`` 才写 KB；目标已存在即拒绝（不覆盖历史方案）；KB 目录守卫用
  ``case`` 限定在 ``solutions/track{1,2}_{tools,questions}/``。

用法（干跑）：
  python scripts/track/assemble_pack.py --pack-dir /tmp/pack --solution-id \
      track1_tools/03_gazebo --title "Gazebo Harmonic 官方样例复现" \
      --entrypoint run_gazebo.py --sim-slug gazebo --min-version 8.0.0 \
      --frozen track1:3
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable, Mapping

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from orchestrator.solutions.resolver import (DEFAULT_KB_ROOT, SolutionError,  # noqa: E402
                                             load_manifest, validate_solution_id)

MANIFEST_NAME = "manifest.yaml"
MAX_BYTES = 10 * 1024 * 1024
_IGNORE = frozenset({".DS_Store", "__pycache__", ".git"})


class PackError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _walk_files(root: Path) -> "list[Path]":
    out: "list[Path]" = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _IGNORE
                             and not d.startswith("."))
        for name in sorted(filenames):
            if name == MANIFEST_NAME or name.startswith("."):
                continue
            out.append(Path(dirpath) / name)
    return out


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_manifest(pack_dir: "Path | str", *, solution_id: str, title: str,
                   entrypoint: str, sim_slug: str, min_version: str,
                   frozen_inputs: "Iterable[str]", args: "Iterable[str]" = (),
                   rung_ref: str = "orchestrator/judge/thresholds.py",
                   rung_constants: "Iterable[str]" = (),
                   notes: str = "") -> "dict[str, Any]":
    """构造 manifest dict（不写盘）。``frozen_inputs`` 形如 ``["track1:3"]``。"""
    validate_solution_id(solution_id)
    root = Path(pack_dir)
    if not root.is_dir():
        raise PackError("PACK_MISSING", str(root))
    files = []
    for path in _walk_files(root):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise PackError("SYMLINK_FORBIDDEN", rel)
        if not path.is_file():
            raise PackError("NOT_REGULAR_FILE", rel)
        size = path.stat().st_size
        if size > MAX_BYTES:
            raise PackError("FILE_TOO_LARGE", f"{rel} ({size} B)")
        if any(seg in (".", "..") for seg in rel.split("/")):
            raise PackError("C4_VIOLATION", rel)
        files.append({"relpath": rel, "sha256": _sha256(path)})
    if not files:
        raise PackError("PACK_EMPTY", str(root))
    if entrypoint not in {f["relpath"] for f in files}:
        raise PackError("ENTRYPOINT_MISSING", entrypoint)
    frozen = []
    for item in frozen_inputs:
        track, _, idx = item.partition(":")
        if track not in ("track1", "track2") or not idx.isdigit() or int(idx) < 1:
            raise PackError("FROZEN_INPUT_INVALID", item)
        frozen.append({"track": track, "index": int(idx)})
    if not frozen:
        raise PackError("FROZEN_INPUT_INVALID", "empty")
    return {
        "schema": "simpraxis.solution_manifest.v1",
        "solution_id": solution_id,
        "title": title,
        "entrypoint": entrypoint,
        "args": list(args),
        "sim_engine": {"slug": sim_slug, "min_version": min_version},
        "dependencies": {"python": ">=3.10", "pip": [], "notes": notes},
        "rung_thresholds": {"ref": rung_ref, "constants": list(rung_constants)},
        "frozen_inputs": frozen,
        "files": files,
        "v1_run_relpath": None,
    }


def _yaml_dump(doc: Mapping[str, Any]) -> str:
    import yaml  # 引擎仓已有依赖（templates 解析同源）

    class _Dumper(yaml.SafeDumper):
        pass

    def _str_rep(dumper, data):
        if "\n" in data:
            return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
        return dumper.represent_scalar("tag:yaml.org,2002:str", data)

    _Dumper.add_representer(str, _str_rep)
    return yaml.dump(doc, Dumper=_Dumper, allow_unicode=True, sort_keys=False,
                     default_flow_style=False)


def stage_and_validate(pack_dir: "Path | str", *, solution_id: str,
                       **manifest_kw: Any) -> "tuple[Path, dict[str, Any]]":
    """复制到符合 resolver 目录形状的临时根，写 manifest 并全量复验。"""
    doc = build_manifest(pack_dir, solution_id=solution_id, **manifest_kw)
    track, slug = solution_id.split("/")
    tmp = Path(tempfile.mkdtemp(prefix="track_pack_"))
    try:
        target = tmp / track / slug
        shutil.copytree(pack_dir, target)
        (target / MANIFEST_NAME).write_text(_yaml_dump(doc), encoding="utf-8")
        try:
            load_manifest(target)
        except SolutionError as exc:
            raise PackError("RESOLVER_REJECT", str(exc)) from None
        return target, doc
    finally:
        pass  # 调用方决定保留/回收；失败时由调用方清理


def apply_to_kb(staged_dir: Path, *, solution_id: str,
                kb_root: "Path | str" = DEFAULT_KB_ROOT) -> Path:
    """把已验通过的方案目录落 KB（不 push）。目标已存在即拒绝。"""
    track, slug = solution_id.split("/")
    kb = Path(kb_root).resolve()
    if track not in ("track1_tools", "track2_questions"):
        raise PackError("KB_TRACK_FORBIDDEN", track)
    target = kb / "solutions" / track / slug
    if target.exists():
        raise PackError("KB_TARGET_EXISTS", str(target))
    parent = kb / "solutions" / track
    if not parent.is_dir():
        raise PackError("KB_PARENT_MISSING", str(parent))
    shutil.copytree(staged_dir, target)
    load_manifest(target)      # 落位后复验（防复制过程损坏）
    return target


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="交付件 → manifest v1 → KB（不 push）")
    ap.add_argument("--pack-dir", required=True)
    ap.add_argument("--solution-id", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--entrypoint", required=True)
    ap.add_argument("--sim-slug", required=True)
    ap.add_argument("--min-version", required=True)
    ap.add_argument("--frozen", action="append", default=[],
                    help="frozen input，形如 track1:3（可重复）")
    ap.add_argument("--apply", action="store_true", help="写 KB（默认干跑）")
    ap.add_argument("--kb-root", default=DEFAULT_KB_ROOT)
    args = ap.parse_args(argv)
    try:
        staged, doc = stage_and_validate(
            args.pack_dir, solution_id=args.solution_id, title=args.title,
            entrypoint=args.entrypoint, sim_slug=args.sim_slug,
            min_version=args.min_version, frozen_inputs=args.frozen)
    except PackError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail},
                         ensure_ascii=False))
        return 2
    result: "dict[str, Any]" = {"ok": True, "solution_id": args.solution_id,
                                "files": len(doc["files"]),
                                "staged": str(staged), "applied": None}
    if args.apply:
        try:
            result["applied"] = str(apply_to_kb(staged, solution_id=args.solution_id,
                                                kb_root=args.kb_root))
        except PackError as exc:
            print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail},
                             ensure_ascii=False))
            return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
