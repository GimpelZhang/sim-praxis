#!/usr/bin/env python3
"""Track 1 既有包补验（零 LLM）：`02_mujoco_contact_push` 按当前验收口径复核。

只做**列表推进**，不计入 R2 的 actor 基线（design 2026-12-01 口径）；不写 KB、不 push。

流程：
1. 经内容层 manifest v1 解析（sha256/C4 fail-closed）→ 私有目录暂存；
2. 官方样例：宿主跑 entrypoint，落 raw log（含 sha256）、真实步进与功能指标；
3. 隐藏变体（宿主自建、异世界）：块质量 ×2、挡块/目标盒 +5 cm，
   期望 `obj_end_x = WALL_X − CUBE_HALF = 0.355`，且与官方值有区分度（相对 5%）；
4. 独立复跑：新目录重跑官方样例，指标逐值 1e-9；
5. 指纹：mujoco 版本与 manifest ``sim_engine`` 对齐；README/manifest 齐备；
6. `accept_engineering` 机判 → 证据落 ``rsi_s2f/evidence/<item>/``。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import ensure_private_dir, rsi_s2f_evidence_root  # noqa: E402
from orchestrator.solutions.resolver import SCHEMA_ID, resolve_solution  # noqa: E402
from orchestrator.track import acceptance as A  # noqa: E402

SOLUTION_ID = "track1_tools/02_mujoco_contact_push"
ITEM = "T1-2"
VARIANTS = {
    "CUBE_MASS = 0.1": "CUBE_MASS = 0.2",
    "WALL_X = 0.33": "WALL_X = 0.38",
    "X_END = 0.276": "X_END = 0.326",
    "GOAL_CENTER = [0.30, 0.0, CUBE_HALF]": "GOAL_CENTER = [0.35, 0.0, CUBE_HALF]",
}
EXPECTED_VARIANT_END_X = 0.355     # WALL_X − CUBE_HALF
METRIC_KEYS = ("obj_end_x", "contact_force_mean_n", "max_penetration_m")


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _stage(manifest, dest: Path) -> Path:
    """经内容层 stage（逐件 sha256 复核、0700 目录、入口 0700 其余 0600）。"""
    return manifest.stage(dest).workdir


def _run(entry: Path, work: Path, run_id: str) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "MUJOCO_GL": "egl"}
    proc = subprocess.run(
        [sys.executable, str(entry), "--out-dir", str(work), "--run-id", run_id],
        capture_output=True, text=True, timeout=1800, env=env)
    log = work / f"{run_id}.log"
    log.write_text(proc.stdout + "\n---STDERR---\n" + proc.stderr, encoding="utf-8")
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
    telemetry = json.loads(lines[-1]) if lines else {}
    xyz = telemetry.get("object_xyz_end") or [None, None, None]
    return {
        "exit_code": proc.returncode,
        "steps": int(telemetry.get("n_frames") or 0),
        "metrics": {"obj_end_x": xyz[0],
                    "contact_force_mean_n": telemetry.get("contact_force_mean_n"),
                    "max_penetration_m": telemetry.get("max_penetration_m")},
        "raw_logs": [{"path": str(log), "sha256": _sha(log)}],
        "telemetry": telemetry,
    }


def _fingerprint(manifest) -> dict:
    import mujoco
    import numpy
    want = manifest.sim_min_version
    return {"mujoco": mujoco.__version__, "mujoco_min_version": want,
            "numpy": numpy.__version__, "python": platform.python_version(),
            "platform": platform.platform()}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="T1-2 既有包补验（零 LLM）")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

    manifest = resolve_solution(SOLUTION_ID)
    root = ensure_private_dir(rsi_s2f_evidence_root() / ITEM, mode=0o700)
    stage_root = Path(tempfile.mkdtemp(prefix="t12-stage-"))
    official_dir = _stage(manifest, stage_root / "official")
    rerun_dir = _stage(manifest, stage_root / "rerun")

    entry = official_dir / manifest.entrypoint
    official = _run(entry, root / "official", "official")
    rerun = _run(rerun_dir / manifest.entrypoint, root / "rerun", "rerun")

    # 隐藏变体：宿主自建异世界（块更重、挡块与目标盒 +5 cm）
    variant_src = (official_dir / manifest.entrypoint).read_text(encoding="utf-8")
    missing = [old for old in VARIANTS if old not in variant_src]
    if missing:
        print(json.dumps({"refused": "VARIANT_PATCH_FAILED", "missing": missing},
                         ensure_ascii=False))
        return 3
    for old, new in VARIANTS.items():
        variant_src = variant_src.replace(old, new)
    variant_dir = stage_root / "variant"
    variant_dir.mkdir(parents=True, exist_ok=True)
    variant_entry = variant_dir / manifest.entrypoint
    variant_entry.write_text(variant_src, encoding="utf-8")
    hidden = _run(variant_entry, root / "hidden", "hidden")

    diffs = 0
    compared = 0
    for k in METRIC_KEYS:
        a, b = official["metrics"].get(k), rerun["metrics"].get(k)
        compared += 1
        if a is None or b is None or abs(float(a) - float(b)) > 1e-9:
            diffs += 1
    rerun_doc = {"ok": diffs == 0, "n_diffs": diffs, "n_compared": compared,
                 "note": "新目录、新进程重跑官方样例；逐值 1e-9"}

    fp = _fingerprint(manifest)
    fp_mismatches = ([] if fp["mujoco"] == fp["mujoco_min_version"]
                     else [f"mujoco {fp['mujoco']} != {fp['mujoco_min_version']}"])
    manifest_doc = {"schema": SCHEMA_ID, "solution_id": manifest.solution_id,
                    "files": {f.relpath: f.sha256 for f in manifest.files}}

    evidence = A.engineering_evidence(
        task_id=ITEM,
        official={"exit_code": official["exit_code"], "steps": official["steps"],
                  "metrics": official["metrics"], "raw_logs": official["raw_logs"]},
        hidden_variant={"exit_code": hidden["exit_code"], "metrics": hidden["metrics"],
                        "raw_logs": hidden["raw_logs"]},
        rerun=rerun_doc,
        fingerprint=fp,
        readme=(official_dir / "README.md").is_file(),
        manifest=manifest_doc)
    verdict = A.accept_engineering(
        evidence, fingerprint_mismatches=fp_mismatches, check_pack=True,
        variant_expectations={"obj_end_x": EXPECTED_VARIANT_END_X},
        require_variant_discriminating=True)

    doc = {"schema": "simpraxis.track.verify_existing_package.v1",
           "item": ITEM, "solution_id": SOLUTION_ID,
           "official": official, "rerun": rerun_doc, "hidden_variant": hidden,
           "fingerprint": fp, "verdict": verdict.to_dict(),
           "variant_expectations": {"obj_end_x": EXPECTED_VARIANT_END_X},
           "note": "零 LLM 补验（列表推进）；不计入 R2 的 actor 基线"}
    path = root / "verify_result.json"
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    if args.out:
        Path(args.out).write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                                  encoding="utf-8")
    print(json.dumps({"verdict": verdict.verdict, "level": verdict.level,
                      "reasons": list(verdict.reasons),
                      "official_end_x": official["metrics"]["obj_end_x"],
                      "hidden_end_x": hidden["metrics"]["obj_end_x"],
                      "expected_hidden_end_x": EXPECTED_VARIANT_END_X,
                      "rerun": rerun_doc, "path": str(path)},
                     ensure_ascii=False, indent=1))
    return 0 if verdict.accepted else 2


if __name__ == "__main__":
    raise SystemExit(main())
