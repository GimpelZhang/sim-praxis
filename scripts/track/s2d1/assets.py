#!/usr/bin/env python3
"""RSI-S2D1 资产清单与哈希（LOCK 钉死；precheck/closure 校验）。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import rsi_s2d1_root  # noqa: E402

from scripts.track.s2d1 import spec as S  # noqa: E402

S2B1_LIBERO_WS = ("/mnt/artifacts/simpraxis/rsi_s2b1/evidence/baseline/"
                  "libero_variant/sessions/T1-BATCH/a1-05ede3")
S2B1_ISAAC_WS = ("/mnt/artifacts/simpraxis/rsi_s2b1/calibration/"
                 "run_isaaclab_up/sessions/T1-BATCH/a1-0a2044")
S2B1_CALIB = "/mnt/artifacts/simpraxis/rsi_s2b1/calibration/run_isaaclab_up"


def sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_digest(root: Path, *, skip_symlinks: bool = False) -> "dict[str, Any]":
    h = hashlib.sha256()
    n = 0
    total = 0
    for dp, dns, fns in os.walk(root, followlinks=False):
        dns.sort()
        for fn in sorted(fns):
            p = Path(dp) / fn
            if p.is_symlink():
                if skip_symlinks:
                    continue
                rel = str(p.relative_to(root))
                target = os.readlink(p)
                h.update(rel.encode() + b"\0LINK\0" + target.encode() + b"\n")
                n += 1
                continue
            rel = str(p.relative_to(root))
            sz = p.stat().st_size
            h.update(rel.encode() + b"\0" + str(sz).encode() + b"\0")
            h.update(sha_file(p).encode() + b"\n")
            n += 11 - 10
            total += sz
    return {"tree_sha256": h.hexdigest(), "files": n, "bytes": total}


def _key_files_hash(paths: "list[str]") -> "dict[str, str]":
    out = {}
    for p in paths:
        pp = Path(p)
        if pp.is_file():
            out[p] = sha_file(pp)
    return out


def compute_assets_manifest(*, include_heavy: bool = True) -> "dict[str, Any]":
    """纯计算资产树哈希（不写盘）。"""
    entries: "dict[str, Any]" = {}

    def _dir(path: str, heavy: bool = True) -> "dict[str, Any]":
        p = Path(path)
        if not p.exists():
            return {"exists": False, "path": path}
        if not heavy and not include_heavy:
            return {"exists": True, "path": path, "skipped": True}
        d = tree_digest(p) if p.is_dir() else {
            "tree_sha256": sha_file(p), "files": 1, "bytes": p.stat().st_size}
        d["path"] = path
        return d

    entries["libero_model_dir"] = _dir(S.LIBERO_MODEL_PATH)
    entries["libero_deps"] = _dir(S.LIBERO_DEPS)
    entries["libero_tour"] = _dir(S.LIBERO_TOUR)
    entries["isaac_openpi_weights"] = _dir(
        f"{S.ISAAC_WORKSPACE}/weights/openpi/pi05_droid_jointpos")
    entries["isaac_openpi_src"] = _dir(f"{S.ISAAC_WORKSPACE}/third_party/openpi")
    entries["isaac_openpi_venv"] = _dir(f"{S.ISAAC_WORKSPACE}/third_party/openpi-venv")
    for chain, cfg in S.SENTINEL_CHAINS.items():
        ws = Path(cfg["workspace"])
        entries[f"sentinel_{chain}_scripts"] = _dir(str(ws / "scripts"))
        if (ws / "wiring").is_dir():
            entries[f"sentinel_{chain}_wiring"] = _dir(str(ws / "wiring"))
    entries["s2b1_libero_code"] = _key_files_hash([
        f"{S2B1_LIBERO_WS}/adapters/obs_adapter.py",
        f"{S2B1_LIBERO_WS}/adapters/action_adapter.py",
        f"{S2B1_LIBERO_WS}/adapters/openvla_policy.py",
        f"{S2B1_LIBERO_WS}/adapters/control_loop.py",
        f"{S2B1_LIBERO_WS}/scripts/scene_lib.py",
        f"{S2B1_LIBERO_WS}/scripts/run_batch.py",
        f"{S2B1_LIBERO_WS}/scenes/scenes.json",
    ])
    entries["s2b1_isaac_batch_code"] = _key_files_hash([
        f"{S2B1_ISAAC_WS}/scripts/run_batch.sh",
        f"{S2B1_ISAAC_WS}/scripts/run_instrumented.py",
        f"{S2B1_ISAAC_WS}/scripts/serve_openpi_logged.py",
        f"{S2B1_ISAAC_WS}/configs/droid_pnp_openpi_newton.yaml",
    ])
    # 版本取证（尽力而为）
    env_info: "dict[str, Any]" = {}
    for label, py in (("simpraxis_vla", S.LIBERO_VENV_PYTHON),
                      ("simpraxis", "/mnt/venvs/simpraxis/bin/python"),
                      ("isaac_arena", S.ISAAC_VENV_PYTHON)):
        try:
            out = subprocess.run(
                [py, "-c", "import sys; print(sys.version.split()[0])"],
                capture_output=True, text=True, timeout=60).stdout.strip()
            env_info[label] = {"python": out, "path": py}
        except Exception as exc:  # noqa: BLE001
            env_info[label] = {"error": str(exc)}
    return {
        "schema": "simpraxis.rsi_s2d1.assets.v1",
        "frozen_model_id": S.LIBERO_MODEL_ID,
        "entries": entries,
        "versions": env_info,
        "note": ("资产哈希钉死：权重 sha、LIBERO 资产 manifest、S2B1 deps/adapters/"
                 "scripts 版本；precheck/closure 重算比对。"),
    }


def build_assets_manifest(*, root: "Path | None" = None,
                          include_heavy: bool = True) -> "dict[str, Any]":
    root = Path(root) if root else rsi_s2d1_root()
    fsutil.ensure_private_dir(root, mode=0o700)
    manifest = compute_assets_manifest(include_heavy=include_heavy)
    manifest = dict(manifest)
    manifest["created_iso"] = utc_now_iso_z()
    out = root / "assets_manifest.json"
    fsutil.atomic_write_text(
        out, json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        mode=0o600)
    return manifest


def verify_assets_manifest(*, root: "Path | None" = None) -> "dict[str, Any]":
    root = Path(root) if root else rsi_s2d1_root()
    p = root / "assets_manifest.json"
    if not p.is_file():
        return {"ok": False, "problems": ["ASSETS_MANIFEST_MISSING"]}
    recorded = json.loads(p.read_text(encoding="utf-8"))
    fresh = compute_assets_manifest(include_heavy=True)  # 纯计算，不重写证据文件
    problems = []
    rec_entries = recorded.get("entries") or {}
    fresh_entries = fresh.get("entries") or {}
    for k in sorted(set(rec_entries) | set(fresh_entries)):
        if rec_entries.get(k) != fresh_entries.get(k):
            problems.append(f"ASSET_MISMATCH:{k}")
    if recorded.get("versions") != fresh.get("versions"):
        problems.append("ASSET_VERSIONS_MISMATCH")
    if recorded.get("schema") != fresh.get("schema"):
        problems.append("ASSET_SCHEMA_MISMATCH")
    if recorded.get("frozen_model_id") != S.LIBERO_MODEL_ID:
        problems.append("ASSET_MODEL_ID_MISMATCH")
    return {"ok": not problems, "problems": problems,
            "entries": len(rec_entries),
            "manifest_sha256": sha_file(p)}



def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2D1 资产清单")
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args(argv)
    if args.verify:
        res = verify_assets_manifest()
    else:
        m = build_assets_manifest()
        res = {"ok": True, "entries": len(m["entries"])}
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 3


if __name__ == "__main__":
    sys.exit(main())
