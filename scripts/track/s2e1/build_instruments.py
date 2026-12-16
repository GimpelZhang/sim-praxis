#!/usr/bin/env python3
"""RSI-S2-E1 仪器生成入口（零 LLM，确定性）。

生成 $root/instruments/Q{7,16,17,24,19,22,10,1}/{dev,hidden,controls} 与
instruments_manifest.json（逐件 sha256 + tree_sha256）。dev 复制进 actor 工作区；
hidden/controls 仅宿主侧 0600。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2e1_instruments_dir)

from scripts.track.s2e1 import gen_common as G  # noqa: E402
from scripts.track.s2e1 import gen_q1, gen_q7, gen_q10, gen_q16  # noqa: E402
from scripts.track.s2e1 import gen_q17, gen_q19, gen_q22, gen_q24  # noqa: E402
from scripts.track.s2e1 import spec as S  # noqa: E402

MODULES = {
    "Q7": gen_q7, "Q16": gen_q16, "Q17": gen_q17, "Q24": gen_q24,
    "Q19": gen_q19, "Q22": gen_q22, "Q10": gen_q10, "Q1": gen_q1,
}


def tree_sha(files: "dict[str, str]") -> str:
    h = hashlib.sha256()
    for rel in sorted(files):
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(files[rel].encode("ascii"))
        h.update(b"\n")
    return h.hexdigest()


def build_all(root: Path) -> "dict[str, Any]":
    root = Path(root)
    fsutil.ensure_private_dir(root, mode=0o700)
    for q in S.QUESTION_IDS:
        MODULES[q].build(root)
    # 评审 LOW：宿主侧仪器（含 hidden/controls/dev）统一 0700/0600（父目录 0700）
    import os as _os
    for dirpath, dirnames, filenames in _os.walk(root):
        _os.chmod(dirpath, 0o700)
        for fn in filenames:
            _os.chmod(Path(dirpath) / fn, 0o600)
    files = G.manifest_files(root)
    # 排除可能存在的旧 manifest 自身
    files = {k: v for k, v in files.items()
             if k != "instruments_manifest.json"}
    manifest = {
        "schema": "simpraxis.rsi_s2e1.instruments.v1",
        "created_iso": utc_now_iso_z(),
        "questions": list(S.QUESTION_IDS),
        "seed_dev": S.SEED_DEV,
        "seed_hidden": S.SEED_HIDDEN,
        "seed_control": S.SEED_CONTROL,
        "files": files,
        "tree_sha256": tree_sha(files),
    }
    G.write_json(root / "instruments_manifest.json", manifest, mode=0o600)
    return manifest


def verify_manifest(root: Path, manifest_path: "Path | None" = None
                    ) -> "dict[str, Any]":
    root = Path(root)
    mp = Path(manifest_path) if manifest_path else root / "instruments_manifest.json"
    problems: "list[str]" = []
    if not mp.is_file():
        return {"ok": False, "problems": ["MANIFEST_MISSING"]}
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    files = manifest.get("files") or {}
    if tree_sha(files) != manifest.get("tree_sha256"):
        problems.append("TREE_SHA_SELF_MISMATCH")
    on_disk = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.name != "instruments_manifest.json":
            on_disk[str(p.relative_to(root))] = G.sha256_file(p)
    for rel, sha in files.items():
        if rel not in on_disk:
            problems.append(f"MISSING:{rel}")
        elif on_disk[rel] != sha:
            problems.append(f"SHA_MISMATCH:{rel}")
    for rel in on_disk:
        if rel not in files:
            problems.append(f"UNBOUND:{rel}")
    return {"ok": not problems, "problems": problems,
            "tree_sha256": manifest.get("tree_sha256"),
            "files": len(files)}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="生成 S2E1 仪器")
    ap.add_argument("--root", default=str(rsi_s2e1_instruments_dir()))
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args(argv)
    root = Path(args.root)
    if args.verify:
        res = verify_manifest(root)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 3
    manifest = build_all(root)
    print(json.dumps({"root": str(root), "files": len(manifest["files"]),
                      "tree_sha256": manifest["tree_sha256"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
