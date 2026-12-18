#!/usr/bin/env python3
"""RSI-S2-R2b 阶段 0 前置可得性探针（账 2928 查重 / 资源 / Q34 资产复用 / 基线），写 prereg/precheck_q34b.json。"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    assert_rsi_s2r2b_roots_isolated, rsi_s2r2b_prereg_dir, rsi_s2r2b_root)
from scripts.track.s2r2b import spec as S  # noqa: E402


def _run(cmd: list[str], timeout: int = 90, env: dict | None = None) -> dict:
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return {"rc": cp.returncode, "stdout": cp.stdout[-2000:], "stderr": cp.stderr[-800:]}
    except Exception as exc:  # noqa: BLE001
        return {"rc": -1, "error": repr(exc)}


def _sha_file(p: str | Path) -> str | None:
    p = Path(p)
    if not p.is_file():
        return None
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    root = rsi_s2r2b_root()
    root_existed_before = root.exists()
    ledger_existed = (root / "quota/ledger.jsonl").exists()
    assert_rsi_s2r2b_roots_isolated()
    out_path = Path(args.out) if args.out else rsi_s2r2b_prereg_dir() / "precheck_q34b.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    warnings: list[str] = []
    checks: dict = {}

    # 0) 账 2928 查重（代码常量唯一 + 根/账文件不存在；review A-09 在 mkdir 之前采样）
    from orchestrator.gateway import quota_ledger as QL
    ledger_consts = {}
    for name in dir(QL):
        if name.startswith("LEDGER_") and isinstance(getattr(QL, name), int):
            ledger_consts[name] = getattr(QL, name)
    dups = [n for n, v in ledger_consts.items() if v == S.LEDGER_PHASE]
    checks["ledger_phase"] = {
        "phase": S.LEDGER_PHASE,
        "constants_with_this_value": dups,
        "unique": dups == ["LEDGER_RSI_S2R2B"],
        "root_exists_before_work": root_existed_before,
        "ledger_file_exists": ledger_existed,
    }
    if dups != ["LEDGER_RSI_S2R2B"]:
        problems.append(f"ledger phase 2928 duplicate constants: {dups}")
    if (Path(S.ROOT) / "quota/ledger.jsonl").exists():
        warnings.append("rsi_s2r2b ledger file already exists (precheck rerun?)")

    # 1) 资源
    df = _run(["df", "-B1", "--output=avail", "/mnt"])
    avail = int(df["stdout"].split()[-1]) if df["rc"] == 0 else 0
    checks["disk_avail_bytes"] = avail
    checks["disk_avail_gib"] = round(avail / 1024 ** 3, 2)
    if avail < S.BUDGET["disk_hard_stop_bytes"]:
        problems.append(f"disk avail < hard stop 20GiB: {avail / 1024 ** 3:.1f}")
    mem_total = None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                mem_total = int(line.split()[1]) * 1024
                break
    except Exception:  # noqa: BLE001
        pass
    checks["ram_total_bytes"] = mem_total
    checks["ram_total_gib"] = round(mem_total / 1024 ** 3, 1) if mem_total else None
    if mem_total and mem_total < 64 * 1024 ** 3:
        warnings.append("RAM < 64GiB（基准 §3 建议 64GB；登记为边界）")
    gpu = _run(["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader"])
    checks["gpu"] = gpu["stdout"].strip()
    if "A800" not in gpu["stdout"]:
        problems.append("unexpected GPU")
    checks["containers"] = _run(["bash", "-c", "docker ps -aq 2>/dev/null | wc -l"]).get("stdout", "").strip()

    # 2) Q34 结案材料与基线
    q34c = Path(S.Q34_CLOSURE_PATH)
    q34_sha = _sha_file(q34c)
    checks["q34_closeout"] = {
        "closure_path": S.Q34_CLOSURE_PATH, "closure_sha256": q34_sha,
        "closure_sha256_expect": S.Q34_CLOSURE_SHA_EXPECT,
        "scope_lines_path": S.Q34_SCOPE_LINES_PATH,
        "scope_lines_sha256": _sha_file(S.Q34_SCOPE_LINES_PATH),
        "basis_files": {p: Path(p).exists() for p in S.Q34_FAILURE_ANALYSIS_BASIS},
    }
    if q34_sha != S.Q34_CLOSURE_SHA_EXPECT:
        problems.append("Q34 closure_check.json sha mismatch")
    if not Path(S.Q34_SCOPE_LINES_PATH).is_file():
        problems.append("Q34 scope_lines.json missing")
    checks["baseline"] = {"path": S.BASELINE_PATH, "sha256": _sha_file(S.BASELINE_PATH)}
    checks["plan"] = {"path": S.PLAN_PATH, "sha256": _sha_file(S.PLAN_PATH)}
    if checks["baseline"]["sha256"] is None:
        problems.append("baseline file missing")
    if checks["plan"]["sha256"] is None:
        problems.append("plan file missing")
    # Q34 基线读数一致性
    q34 = json.loads(q34c.read_text(encoding="utf-8")) if q34c.is_file() else {}
    qch = q34.get("checks", {})
    passed = sum(1 for v in qch.values() if v)
    checks["q34_baseline_reading"] = {
        "checks_total": len(qch), "passed": passed, "failed": len(qch) - passed,
        "failed_ids": sorted(k for k, v in qch.items() if not v),
        "verdicts": q34.get("verdicts"),
    }
    if (len(qch) != S.Q34_BASELINE_READING["checks_total"]
            or passed != S.Q34_BASELINE_READING["passed_checks"]):
        problems.append("Q34 baseline reading inconsistent with spec")

    # 3) Q34 只读资产复用（数据集/权重/上游副本/工具）
    ds_checks = {}
    fruits = Path(S.Q34_DATASETS_ROOT) / "fruits/Fruits.mp4"
    ds_checks["fruits"] = {"path": str(fruits), "exists": fruits.is_file(),
                           "bytes": fruits.stat().st_size if fruits.is_file() else None,
                           "sha256_ok": _sha_file(fruits) == S.PINNED_SCENES["Fruits"][0]["sha256"]}
    hopez = Path(S.Q34_DATASETS_ROOT) / "hope_video/HOPE-Video.zip"
    ds_checks["hope_zip"] = {"path": str(hopez), "exists": hopez.is_file(),
                             "bytes": hopez.stat().st_size if hopez.is_file() else None,
                             "sha256_ok": _sha_file(hopez) == S.PINNED_SCENES["HOPE-Video"][0]["zip_sha256"]}
    for vid in ("40753679", "40777079"):
        d = Path(S.Q34_DATASETS_ROOT) / f"arkitscenes/{vid}"
        mesh = d / f"{vid}_3dod_mesh.ply"
        ann = d / f"{vid}_3dod_annotation.json"
        traj = d / "lowres_wide.traj"
        lowres = d / "lowres_wide.zip"
        pin = next(x for x in S.PINNED_SCENES["ARKitScenes"] if x["scene_id"] == f"arkit_{vid}")
        mesh_sha = _sha_file(mesh)
        lowres_sha = _sha_file(lowres)
        ds_checks[f"arkit_{vid}"] = {
            "mesh_exists": mesh.is_file(), "ann_exists": ann.is_file(), "traj_exists": traj.is_file(),
            "vga_exists": (d / "vga_wide.zip").is_file() or (d / "extracted_vga").exists(),
            "mesh_sha256": mesh_sha, "mesh_sha256_ok": mesh_sha == pin["mesh_sha256"],
            "lowres_wide_sha256": lowres_sha, "lowres_wide_sha256_ok": lowres_sha == pin["lowres_wide_sha256"],
        }
        if not (mesh.is_file() and ann.is_file() and traj.is_file()):
            problems.append(f"ARKitScenes {vid} assets missing")
        if mesh_sha != pin["mesh_sha256"]:
            problems.append(f"ARKitScenes {vid} mesh sha mismatch")
        if lowres_sha != pin["lowres_wide_sha256"]:
            problems.append(f"ARKitScenes {vid} lowres_wide sha mismatch")
    if not (ds_checks["fruits"]["exists"] and ds_checks["hope_zip"]["exists"]):
        problems.append("datasets missing under Q34 assets")
    ds_checks["hope_scene_0001_metadata_frame0"] = (
        Path(S.Q34_DATASETS_ROOT) / "hope_video/extracted/HOPE-Video/hope_video/scene_0001/0000.json").is_file()
    if not ds_checks["hope_scene_0001_metadata_frame0"]:
        problems.append("HOPE scene_0001 metadata json missing")
    checks["datasets_q34_readonly"] = ds_checks
    wroot = Path(S.Q34_ASSETS_ROOT) / "weights"
    checks["weights_q34"] = {
        "root": str(wroot), "exists": wroot.is_dir(),
        "big_lama_pt": (wroot / "big-lama.pt").is_file(),
        "hf_home": (wroot / "hf_home").is_dir(),
    }
    if not (wroot / "big-lama.pt").is_file():
        warnings.append("big-lama.pt not found in Q34 weights")

    up = Path(S.UPSTREAM_REPO_Q34)
    head = _run(["git", "-C", str(up), "rev-parse", "--short", "HEAD"]) if up.is_dir() else {"rc": -1}
    checks["upstream_q34"] = {
        "path": S.UPSTREAM_REPO_Q34, "exists": up.is_dir(),
        "head": head.get("stdout", "").strip(), "expected_head": S.UPSTREAM_HEAD_EXPECT,
    }
    if not up.is_dir():
        problems.append("Q34 upstream repo missing")
    if head.get("stdout", "").strip() != S.UPSTREAM_HEAD_EXPECT:
        warnings.append(f"upstream head {head.get('stdout', '').strip()} != expect {S.UPSTREAM_HEAD_EXPECT}")
    checks["work_assets_root"] = {"path": S.ASSETS_ROOT, "exists": Path(S.ASSETS_ROOT).exists()}

    # 4) 工具
    host_imports = _run([
        S.WEIGHTS_HOST_PY, "-c",
        "import real2sim_harness, astra_station, astra_e2e, numpy, pxr, torch; "
        "print('HOST_IMPORTS_OK', numpy.__version__, torch.__version__)"], timeout=120)
    checks["host_venv"] = {"python": S.WEIGHTS_HOST_PY, "import_check": host_imports}
    if host_imports.get("rc") != 0 or "HOST_IMPORTS_OK" not in host_imports.get("stdout", ""):
        problems.append("host venv imports failed")
    blender = _run([S.BLENDER_BIN, "--version"])
    checks["blender"] = {"path": S.BLENDER_BIN, "rc": blender["rc"],
                         "version": (blender.get("stdout") or "").splitlines()[:1]}
    if blender["rc"] != 0 or "Blender 4.5.15" not in blender.get("stdout", ""):
        problems.append("Blender 4.5.15 missing")
    isaac = _run([
        S.ISAAC_VENV_PY, "-c",
        "import importlib.metadata as m, json;"
        "print(json.dumps({p: m.version(p) for p in ['isaacsim','isaaclab','newton','warp-lang','torch']}))"],
        timeout=180)
    checks["isaac_env"] = {"python": S.ISAAC_VENV_PY, "versions": (isaac.get("stdout") or "").strip(),
                           "rc": isaac["rc"]}
    if isaac["rc"] != 0:
        problems.append("isaac env probe failed")
    recon_py = Path(S.UPSTREAM_REPO_Q34) / "real2sim/envs/recon/bin/python"
    recon = _run([str(recon_py), "-c", "import pycolmap, numpy, cv2; print('RECON_OK', pycolmap.__version__, numpy.__version__)"],
                 timeout=120)
    checks["recon_env"] = {"python": str(recon_py), "probe": recon}
    if recon.get("rc") != 0:
        problems.append("recon env probe failed")
    ff = _run([S.FFMPEG_BIN, "-version"])
    checks["ffmpeg"] = {"path": S.FFMPEG_BIN, "rc": ff["rc"],
                        "version": (ff.get("stdout") or "").splitlines()[:1]}
    if ff["rc"] != 0:
        problems.append("ffmpeg missing")

    doc = {
        "schema": "simpraxis.s2r2b.precheck.v1",
        "phase": S.LEDGER_PHASE,
        "branch": S.BRANCH,
        "root": str(root),
        "ok": not problems,
        "problems": problems,
        "warnings": warnings,
        "checks": checks,
    }
    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(out_path), "ok": not problems, "problems": problems,
                      "warnings": warnings, "sha256": _sha_file(out_path)}, ensure_ascii=False))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
