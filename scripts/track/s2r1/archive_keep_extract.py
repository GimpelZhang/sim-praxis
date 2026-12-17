#!/usr/bin/env python3
"""删 archives/*.tar.zst 前甄别提取：文档/判件/签名/视觉资料入保留区。

流式解压每个 tar.zst（不落整树），仅写出匹配保留模式的成员到
--out（默认本轮证据根 closeout/evidence_keep/archives/），并写清单 JSON。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
from pathlib import Path

KEEP_EXT = (".md", ".txt", ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".mp4",
            ".webm", ".svg", ".csv")
KEEP_JSON_RE = re.compile(r"(verdict|sign|signs|readout|report|eval_result|closure|"
                          r"manifest|prereg|lock|summary)", re.I)
MAX_DOC = 5 * 1024 * 1024
MAX_MEDIA = 500 * 1024 * 1024


def sha256_file(p: str) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def keep_member(name: str, size: int) -> bool:
    low = name.lower()
    base = os.path.basename(low)
    if low.endswith(KEEP_EXT):
        lim = MAX_MEDIA if low.endswith((".mp4", ".webm", ".png", ".jpg", ".jpeg", ".gif")) else MAX_DOC
        return size <= lim
    if low.endswith(".json"):
        if any(seg in low for seg in ("/closeout/", "/prereg/", "/review/")) or KEEP_JSON_RE.search(base):
            return size <= MAX_DOC
    if any(seg in low for seg in ("/closeout/", "/prereg/", "/review/")):
        return size <= MAX_DOC
    return False


def extract(archive: str, out_root: Path) -> dict:
    arc = Path(archive)
    stem = arc.name.split(".")[0]
    out_dir = out_root / stem
    out_dir.mkdir(parents=True, exist_ok=True)
    kept = []
    skipped_big = []
    proc = subprocess.Popen(["zstd", "-dc", str(arc)], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tf:
            for m in tf:
                if not m.isfile():
                    continue
                name = m.name.lstrip("./")
                if ".." in Path(name).parts or name.startswith("/"):
                    continue
                if not keep_member(name, m.size):
                    continue
                if m.size > 500 * 1024 * 1024:
                    skipped_big.append(name)
                    continue
                data = tf.extractfile(m).read()
                dst = out_dir / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
                kept.append({"member": name, "size": len(data), "out": str(dst),
                             "sha256": hashlib.sha256(data).hexdigest()})
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
        proc.wait()
    return {"archive": str(arc), "archive_bytes": arc.stat().st_size,
            "archive_sha256": sha256_file(str(arc)),
            "kept_count": len(kept), "kept_bytes": sum(k["size"] for k in kept),
            "kept": kept, "skipped_big": skipped_big}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--archives", default="/mnt/artifacts/simpraxis/archives")
    ap.add_argument("--out", default="/mnt/artifacts/simpraxis/rsi_s2r1/closeout/evidence_keep/archives")
    ap.add_argument("--manifest", default="/mnt/artifacts/simpraxis/rsi_s2r1/closeout/evidence_keep/archives_keep_manifest.json")
    args = ap.parse_args(argv)
    out_root = Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)
    results = []
    for p in sorted(Path(args.archives).glob("*.tar.zst")):
        print("extracting", p, flush=True)
        r = extract(str(p), out_root)
        print(f"  kept {r['kept_count']} files {r['kept_bytes']} bytes", flush=True)
        results.append(r)
    doc = {"schema": "simpraxis.s2r1.archives_keep_manifest.v1",
           "archives": results,
           "total_kept_count": sum(r["kept_count"] for r in results),
           "total_kept_bytes": sum(r["kept_bytes"] for r in results)}
    Path(args.manifest).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print("done", doc["total_kept_count"], doc["total_kept_bytes"], flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
