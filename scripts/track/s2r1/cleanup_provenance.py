#!/usr/bin/env python3
"""RSI-S2-R1 /mnt 清理：artifacts 权重副本 provenance 清单（design 2026-12-17 三条件）。

遍历 rsi_s2b1/weights 与 rsi_s2c_accum/weights，按 inode 去重计算 sha256，
并为每个文件归属 HF repo id / revision / path_in_repo / 下载来源。
未知来源文件单列 unknown（清理时必须保留）。输出 JSON 到 --out。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePosixPath

WEIGHT_ROOTS = [
    "/mnt/artifacts/simpraxis/rsi_s2b1/weights",
    "/mnt/artifacts/simpraxis/rsi_s2c_accum/weights",
]

HF_API_SHAS = {
    "openvla/openvla-7b": "47a0ec7fc4ec123775a391911046cf33cf9ed83f",
    "openvla/openvla-7b-finetuned-libero-spatial": "962318cec55ac10993ff0f5f43eda9a270b4c873",
    "nvidia/GR00T-N1.6-DROID": "ae3ebe8d288971ac53aa30c756ea5cba0f52611b",
    "rail-berkeley/octo-small-1.5": "dc9aa3019f764726c770814b27e4ab0fc6e32a58",
    "robocasa/robocasa365_checkpoints": "c484448aba1a9b60a04c9b0ca117241518ea69f3",
    "DAVIAN-Robotics/pi05_droid_jointpos": "66f1ce6e5d199eb7f8f266bc5ed9d67644fbb6f1",
    "google/paligemma-3b-pt-224": "35e4f46485b4d07967e7e9935bc3786aad50687c",
}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def hub_rev_from_dir(path: str) -> str | None:
    parts = PurePosixPath(path).parts
    if "snapshots" in parts:
        i = parts.index("snapshots")
        if i + 1 < len(parts):
            return parts[i + 1]
    return None


def classify(path: str) -> dict:
    rel = path[len("/mnt/artifacts/simpraxis/"):]
    parts = rel.split("/")
    # hub cache: rsi_*/weights/hf/hub/models--X--Y/...
    if "/hf/hub/models--" in path:
        seg = [p for p in path.split("/") if p.startswith("models--")][0]
        repo = seg[len("models--"):].replace("--", "/", 1)
        # revision: snapshots/<rev> else repo refs/main
        m = re.search(r"/models--[^/]+/(?:snapshots|\.no_exist)/([0-9a-f]{40})", path)
        rev = m.group(1) if m else HF_API_SHAS.get(repo)
        sub = path.split(f"/{seg}/", 1)[1] if f"/{seg}/" in path else ""
        if sub.startswith("snapshots/"):
            path_in_repo = sub.split("/", 2)[2] if len(sub.split("/", 2)) > 2 else ""
        elif sub.startswith("blobs/"):
            path_in_repo = "<blob>/" + sub.split("/", 1)[1]
        elif sub.startswith("refs/"):
            path_in_repo = sub
        elif sub.startswith("trees/"):
            path_in_repo = sub
        elif sub.startswith(".locks/"):
            path_in_repo = "<lock>"
        else:
            path_in_repo = sub
        return {"repo_id": repo, "revision": rev, "path_in_repo": path_in_repo,
                "source_kind": "hf_hub_cache",
                "source_url": f"https://huggingface.co/{repo}"}
    # pi05 lerobot port (README names DAVIAN-Robotics/pi05_droid_jointpos)
    for marker in ("/weights/pi05_droid_lerobot/",):
        if marker in path:
            sub = path.split(marker, 1)[1]
            if sub.startswith("model.safetensors.parts/"):
                path_in_repo = "model.safetensors"
                note = "download_chunk_temp_of_model.safetensors"
            else:
                path_in_repo = sub
                note = "direct_hf_download"
            return {"repo_id": "DAVIAN-Robotics/pi05_droid_jointpos",
                    "revision": HF_API_SHAS["DAVIAN-Robotics/pi05_droid_jointpos"],
                    "path_in_repo": path_in_repo, "source_kind": "hf_direct_download",
                    "source_url": "https://huggingface.co/DAVIAN-Robotics/pi05_droid_jointpos",
                    "note": note}
    # pi05 JAX orbax (OpenPI official release bucket per README)
    if "/weights/pi05_droid_jax/" in path:
        sub = path.split("/weights/pi05_droid_jax/", 1)[1]
        return {"repo_id": None, "revision": None, "path_in_repo": sub,
                "source_kind": "openpi_public_assets",
                "source_url": "gs://openpi-assets-simeval/pi05_droid_jointpos",
                "note": "OpenPI official JAX/orbax release (public GCS bucket, per README)"}
    # pi05 lerobot non-parts handled above; openvla standalone dirs
    if "/weights/openvla-7b/" in path:
        sub = path.split("/weights/openvla-7b/", 1)[1]
        return {"repo_id": "openvla/openvla-7b",
                "revision": HF_API_SHAS["openvla/openvla-7b"],
                "path_in_repo": sub, "source_kind": "hf_direct_download",
                "source_url": "https://huggingface.co/openvla/openvla-7b"}
    if "/weights/openvla-libero-spatial/" in path:
        sub = path.split("/weights/openvla-libero-spatial/", 1)[1]
        return {"repo_id": "openvla/openvla-7b-finetuned-libero-spatial",
                "revision": HF_API_SHAS["openvla/openvla-7b-finetuned-libero-spatial"],
                "path_in_repo": sub, "source_kind": "hf_direct_download",
                "source_url": "https://huggingface.co/openvla/openvla-7b-finetuned-libero-spatial"}
    # paligemma tokenizer standalone
    if "/weights/paligemma_tokenizer/" in path:
        sub = path.split("/weights/paligemma_tokenizer/", 1)[1]
        return {"repo_id": "google/paligemma-3b-pt-224",
                "revision": HF_API_SHAS["google/paligemma-3b-pt-224"],
                "path_in_repo": sub, "source_kind": "hf_direct_download",
                "source_url": "https://huggingface.co/google/paligemma-3b-pt-224"}
    # groot15 extracted ckpt + chunk parts
    if "/weights/groot15_ckpt/" in path:
        sub = path.split("/weights/groot15_ckpt/", 1)[1]
        return {"repo_id": "robocasa/robocasa365_checkpoints",
                "revision": HF_API_SHAS["robocasa/robocasa365_checkpoints"],
                "path_in_repo": "gr00t_n1-5/foundation_model_learning/pretraining/checkpoint-80000/" + sub,
                "source_kind": "hf_direct_download",
                "source_url": "https://huggingface.co/robocasa/robocasa365_checkpoints",
                "note": "extracted checkpoint dir from public repo"}
    for d in ("groot15_ckpt_parts", "groot15_parts2", "groot15_parts_f2"):
        marker = f"/weights/{d}/"
        if marker in path:
            sub = path.split(marker, 1)[1]
            # e.g. model-00001-of-00002.safetensors.<start>-<end>
            m = re.match(r"(model-\d+-of-\d+\.safetensors)\.(\d+)-(\d+)$", sub)
            base = m.group(1) if m else sub
            return {"repo_id": "robocasa/robocasa365_checkpoints",
                    "revision": HF_API_SHAS["robocasa/robocasa365_checkpoints"],
                    "path_in_repo": "gr00t_n1-5/foundation_model_learning/pretraining/checkpoint-80000/" + base,
                    "source_kind": "hf_direct_download_chunk_temp",
                    "source_url": "https://huggingface.co/robocasa/robocasa365_checkpoints",
                    "note": f"local chunked-download temp piece: {sub}"}
    if os.path.basename(path).startswith(".preflight-") and os.path.getsize(path) == 0:
        return {"repo_id": None, "revision": None, "path_in_repo": rel,
                "source_kind": "local_zero_byte_marker",
                "source_url": None, "note": "0-byte local preflight marker"}
    return {"unknown": True, "source_kind": "UNKNOWN"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args(argv)
    entries: dict[tuple[int, int], dict] = {}
    for root in WEIGHT_ROOTS:
        for dp, dn, fn in os.walk(root, followlinks=False):
            for f in fn:
                p = os.path.join(dp, f)
                if os.path.islink(p) or not os.path.isfile(p):
                    continue
                st = os.stat(p)
                key = (st.st_dev, st.st_ino)
                e = entries.setdefault(key, {"size": st.st_size, "paths": []})
                e["paths"].append(p)
    unique_paths = [sorted(e["paths"])[0] for e in entries.values()]
    print(f"unique inodes={len(entries)} bytes={sum(e['size'] for e in entries.values())}", flush=True)
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        shas = list(ex.map(sha256_file, unique_paths))
    files = []
    unknown = []
    for (key, e), sha in zip(entries.items(), shas):
        p = sorted(e["paths"])[0]
        c = classify(p)
        rec = {"sha256": sha, "size": e["size"], "paths": sorted(e["paths"]),
               "aliases": len(e["paths"]), **c}
        if c.get("unknown"):
            unknown.append(p)
        files.append(rec)
    doc = {
        "schema": "simpraxis.s2r1.prune_weights_provenance.v1",
        "weight_roots": WEIGHT_ROOTS,
        "unique_files": len(files),
        "unique_bytes": sum(f["size"] for f in files),
        "total_path_entries": sum(len(f["paths"]) for f in files),
        "unknown_files": unknown,
        "hf_repo_heads_at_probe_2026_12_17": HF_API_SHAS,
        "files": files,
    }
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1)
    print(f"wrote {args.out} files={len(files)} unknown={len(unknown)}", flush=True)
    return 0 if not unknown else 3


if __name__ == "__main__":
    sys.exit(main())
