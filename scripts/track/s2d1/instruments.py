#!/usr/bin/env python3
"""RSI-S2D1 仪器生成/校验（零 LLM，确定性）。

生成 $root/instruments/：
  splits/{dev,validation,report_only}.json   三段切分（0600；各 20 单元）
  harness_h0/                                H_0 透传 harness（变异面父代）
  instruments_manifest.json                  逐件 sha256 + tree_sha256
验证集必须复现 S2B1 公开 seed 20261209 的 20 场景配置（逐字段比对）。"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import rsi_s2d1_instruments_dir  # noqa: E402

from scripts.track.s2d1 import harness_api as HA  # noqa: E402
from scripts.track.s2d1 import libero_scenes as LS  # noqa: E402
from scripts.track.s2d1 import spec as S  # noqa: E402

S2B1_VAL_SCENES = ("/mnt/artifacts/simpraxis/rsi_s2b1/evidence/baseline/"
                   "libero_variant/sessions/T1-BATCH/a1-05ede3/scenes/scenes.json")
H0_SRC = REPO / "scripts/track/s2d1/harness_h0"


def tree_sha(files: "dict[str, str]") -> str:
    h = hashlib.sha256()
    for rel in sorted(files):
        h.update(rel.encode("utf-8") + b"\0")
        h.update(files[rel].encode("ascii") + b"\n")
    return h.hexdigest()


def sha_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _check_validation_reproduces_s2b1(units: list[dict]) -> "dict[str, Any]":
    try:
        ref = json.loads(Path(S2B1_VAL_SCENES).read_text(encoding="utf-8"))
        ref_scenes = ref["scenes"]
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "problems": [f"S2B1 reference unreadable: {exc}"]}
    problems = []
    if len(ref_scenes) != len(units):
        problems.append(f"count {len(units)} != S2B1 {len(ref_scenes)}")
    keys = ("task_id", "init_state_index", "friction", "size_scale",
            "xy_m", "yaw_rad", "scene_seed")
    for a, b in zip(units, ref_scenes):
        for k in keys:
            if a.get(k) != b.get(k):
                problems.append(f"unit {a.get('index')} {k}: {a.get(k)} != {b.get(k)}")
    return {"ok": not problems, "problems": problems,
            "reference": S2B1_VAL_SCENES,
            "reference_sha256": sha_file(Path(S2B1_VAL_SCENES)),
            "provenance": S.SPLITS["validation"]["provenance"]}


def build_all(root: "Path | None" = None) -> "dict[str, Any]":
    root = Path(root) if root else rsi_s2d1_instruments_dir()
    fsutil.ensure_private_dir(root, mode=0o700)
    splits_dir = root / "splits"
    fsutil.ensure_private_dir(splits_dir, mode=0o700)
    h0_dir = root / "harness_h0"
    fsutil.ensure_private_dir(h0_dir, mode=0o700)
    for name in S.MUTABLE_FILES:
        fsutil.atomic_write_text(h0_dir / name,
                                 (H0_SRC / name).read_text(encoding="utf-8"),
                                 mode=0o600)

    split_units = {name: LS.make_split_units(name) for name in S.SPLIT_ORDER}
    disj = LS.validate_split_disjoint(split_units)
    if not disj["ok"]:
        raise ValueError("SPLIT_DISJOINT_FAILED: " + "; ".join(disj["problems"]))
    val_repro = _check_validation_reproduces_s2b1(split_units["validation"])
    if not val_repro["ok"]:
        raise ValueError("VALIDATION_REPRO_FAILED: " + "; ".join(val_repro["problems"]))
    for name in S.SPLIT_ORDER:
        cfg = S.SPLITS[name]
        doc = {
            "schema": S.SCHEMA_SPLIT,
            "split": name,
            "seed": int(cfg["seed"]),
            "n": int(cfg["n"]),
            "provenance": cfg.get("provenance", "new seed"),
            "randomisation": S.RANDOMISATION,
            "units": split_units[name],
            "validation_reproduction": (val_repro if name == "validation" else None),
        }
        fsutil.atomic_write_text(
            splits_dir / f"{name}.json",
            json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            mode=0o600)

    # H0 树扫描确认可加载形状
    scan = HA.scan_harness_tree(h0_dir)
    if not scan["ok"]:
        raise ValueError("H0_SCAN_FAILED: " + "; ".join(scan["problems"]))

    files: "dict[str, str]" = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.name != "instruments_manifest.json":
            files[str(p.relative_to(root))] = sha_file(p)
    manifest = {
        "schema": "simpraxis.rsi_s2d1.instruments.v1",
        "created_iso": utc_now_iso_z(),
        "splits": {name: {"seed": S.SPLITS[name]["seed"], "n": S.SPLITS[name]["n"]}
                   for name in S.SPLIT_ORDER},
        "validation_reproduction": val_repro,
        "disjoint": disj,
        "files": files,
        "tree_sha256": tree_sha(files),
    }
    fsutil.atomic_write_text(
        root / "instruments_manifest.json",
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        mode=0o600)
    return manifest


def verify_manifest(root: "Path | None" = None,
                    manifest_path: "Path | None" = None) -> "dict[str, Any]":
    root = Path(root) if root else rsi_s2d1_instruments_dir()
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
            on_disk[str(p.relative_to(root))] = sha_file(p)
    for rel, sha in files.items():
        if rel not in on_disk:
            problems.append(f"MISSING:{rel}")
        elif on_disk[rel] != sha:
            problems.append(f"SHA_MISMATCH:{rel}")
    for rel in on_disk:
        if rel not in files:
            problems.append(f"UNBOUND:{rel}")
    # 重新验证分段与验证集复现
    for name in S.SPLIT_ORDER:
        sp = root / "splits" / f"{name}.json"
        if not sp.is_file():
            problems.append(f"MISSING_SPLIT:{name}")
            continue
        doc = json.loads(sp.read_text(encoding="utf-8"))
        if len(doc.get("units") or []) != int(S.SPLITS[name]["n"]):
            problems.append(f"SPLIT_COUNT:{name}")
        if int(doc.get("seed", -1)) != int(S.SPLITS[name]["seed"]):
            problems.append(f"SPLIT_SEED:{name}")
    return {"ok": not problems, "problems": problems,
            "tree_sha256": manifest.get("tree_sha256"),
            "files": len(files),
            "manifest_sha256": sha_file(mp)}


def load_split(split: str, root: "Path | None" = None) -> dict:
    root = Path(root) if root else rsi_s2d1_instruments_dir()
    return json.loads((root / "splits" / f"{split}.json").read_text(encoding="utf-8"))


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="生成/校验 S2D1 仪器")
    ap.add_argument("--root", default="")
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args(argv)
    root = Path(args.root) if args.root else None
    if args.verify:
        res = verify_manifest(root)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 3
    m = build_all(root)
    print(json.dumps({"root": str(root or rsi_s2d1_instruments_dir()),
                      "files": len(m["files"]),
                      "tree_sha256": m["tree_sha256"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
