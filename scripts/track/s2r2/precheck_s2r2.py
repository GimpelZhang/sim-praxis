#!/usr/bin/env python3
"""RSI-S2-R2 阶段 0 前置可得性探针（资源/依赖/数据集/视觉权重/路线），写 prereg/precheck_q34.json。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    assert_rsi_s2r2_roots_isolated, rsi_s2r2_prereg_dir, rsi_s2r2_root)
from scripts.track.s2r2 import spec as S  # noqa: E402


def _run(cmd: list[str], timeout: int = 60) -> dict:
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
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


def _http_probe(url: str, *, auth: bool = False, method: str = "HEAD", timeout: int = 30,
                rng: str | None = None) -> dict:
    req = urllib.request.Request(url, method=method, headers={"User-Agent": "simpraxis-probe/1.0"})
    if rng:
        req.add_header("Range", rng)
    if auth:
        tok = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")
        if tok:
            req.add_header("Authorization", f"Bearer {tok}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            sz = r.headers.get("X-Linked-Size") or r.headers.get("Content-Length")
            return {"ok": True, "status": r.status, "size": int(sz) if sz and str(sz).isdigit() else None}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": getattr(exc, "code", -1), "error": str(exc)[:160]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    assert_rsi_s2r2_roots_isolated()
    out_path = Path(args.out) if args.out else rsi_s2r2_prereg_dir() / "precheck_q34.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    root = rsi_s2r2_root()
    problems: list[str] = []
    warnings: list[str] = []
    checks: dict = {}

    # 1) 资源
    df = _run(["df", "-B1", "--output=avail", "/mnt"])
    avail = int(df["stdout"].split()[-1]) if df["rc"] == 0 else 0
    checks["disk_avail_bytes"] = avail
    checks["disk_avail_gib"] = round(avail / 1024 ** 3, 2)
    if avail < S.BUDGET["disk_hard_stop_bytes"]:
        problems.append(f"disk avail < hard stop 20GiB: {avail / 1024 ** 3:.1f}")
    if avail < S.BUDGET["disk_budget_warn_bytes"]:
        warnings.append(f"disk avail < budget target 80GiB: {avail / 1024 ** 3:.1f}")
    mem_total = None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                mem_total = int(line.split()[1]) * 1024
                break
    except Exception:  # noqa: BLE001
        mem = _run(["free", "-b"])
        for line in mem.get("stdout", "").splitlines():
            if line.startswith("Mem:"):
                mem_total = int(line.split()[1])
    checks["ram_total_bytes"] = mem_total
    checks["ram_total_gib"] = round(mem_total / 1024 ** 3, 1) if mem_total else None
    if mem_total and mem_total < 64 * 1024 ** 3:
        warnings.append("RAM < 64GiB（基准 §3 建议 64GB；登记为边界，重建大场景谨慎）")
    gpu = _run(["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader"])
    checks["gpu"] = gpu["stdout"].strip()
    if "A800" not in gpu["stdout"]:
        problems.append("unexpected GPU")
    cont = _run(["bash", "-c", "docker ps -aq 2>/dev/null | wc -l"])
    checks["containers"] = cont["stdout"].strip()

    # 2) 软件/仓库/工具
    up = Path(S.UPSTREAM_REPO)
    head = _run(["git", "-C", S.UPSTREAM_REPO, "rev-parse", "--short", "HEAD"]) if up.is_dir() else {"rc": -1}
    checks["upstream"] = {
        "path": S.UPSTREAM_REPO, "exists": up.is_dir(),
        "head": head.get("stdout", "").strip(), "expected_head": S.UPSTREAM_HEAD_EXPECT,
        "submodules_populated": {p.name: any(p.iterdir()) for p in (up / "real2sim" / "third_party").glob("*")
                                 if p.is_dir()} if up.is_dir() else {},
    }
    if not up.is_dir():
        problems.append("upstream repo missing")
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
        "print(json.dumps({p: (m.version(p) if True else None) for p in "
        "['isaacsim','isaaclab','newton','warp-lang','torch']}))"], timeout=180)
    checks["isaac_env"] = {"python": S.ISAAC_VENV_PY, "versions": (isaac.get("stdout") or "").strip(),
                           "rc": isaac["rc"]}
    if isaac["rc"] != 0:
        problems.append("isaac env probe failed")
    ff = _run([S.FFMPEG_BIN, "-version"])
    checks["ffmpeg"] = {"path": S.FFMPEG_BIN, "rc": ff["rc"],
                        "version": (ff.get("stdout") or "").splitlines()[:1]}
    checks["uv"] = _run(["bash", "-c", "command -v uv || true"])["stdout"].strip()
    checks["conda"] = _run(["bash", "-c", "command -v conda || true"])["stdout"].strip()
    checks["python3"] = _run(["python3", "--version"])["stdout"].strip()
    checks["python311"] = _run(["bash", "-c", "ls /usr/bin/python3.11 2>/dev/null || command -v python3.11 || true"])["stdout"].strip()
    checks["docker"] = _run(["bash", "-c", "command -v docker || true"])["stdout"].strip()

    # 3) 数据集可得性（本地优先；否则远程探针）
    ds: dict = {}
    for name, spec in S.DATASETS.items():
        if name == "Fruits":
            p = Path(spec["local_path"])
            entry = {"local_path": str(p), "local_exists": p.is_file(),
                     "expected_bytes": spec["expected_bytes"], "sha256": _sha_file(p)}
            if not p.is_file():
                pr = _http_probe(spec["url"])
                entry["remote_probe"] = pr
                if not pr.get("ok"):
                    problems.append(f"Fruits unavailable: {pr}")
            else:
                if p.stat().st_size != spec["expected_bytes"]:
                    problems.append(f"Fruits size mismatch: {p.stat().st_size}")
                if entry["sha256"] != spec["sha256"]:
                    problems.append("Fruits sha256 mismatch")
                meta = _run(["/mnt/assets/simpraxis/rsi_s2r1/ffmpeg/ffprobe",
                             "-v", "error", "-show_entries",
                             "format=duration:stream=codec_name,width,height,r_frame_rate",
                             "-of", "json", str(p)])
                entry["ffprobe"] = meta.get("stdout", "")[:600]
            entry["available"] = entry["local_exists"] or bool(entry.get("remote_probe", {}).get("ok"))
            entry["license"] = spec["license"]
            entry["sampling_plan"] = spec["sampling_plan"]
        elif name == "HOPE-Video":
            p = Path(spec["local_path"])
            entry = {"local_path": str(p), "local_exists": p.is_file(),
                     "expected_bytes": spec["expected_bytes"], "sha256": _sha_file(p) if p.is_file() else None}
            if p.is_file():
                entry["local_bytes"] = p.stat().st_size
                entry["local_sha256_ok"] = (entry["sha256"] == spec["sha256"]) if spec.get("sha256") else None
                if entry["local_sha256_ok"] is False:
                    problems.append("HOPE-Video sha256 mismatch")
                entry["available"] = True
            else:
                pr = _http_probe(spec["url"], auth=False, method="GET")
                entry["remote_probe"] = pr
                entry["available"] = bool(pr.get("ok"))
            entry["license"] = spec["license"]
            entry["sampling_plan"] = spec["sampling_plan"]
        else:  # ARKitScenes
            assets = []
            for vid in spec["scene_ids"]:
                for fn in spec["assets_per_scene"]:
                    fn2 = fn.format(vid=vid)
                    lp = Path(spec["local_root"]) / vid / fn2
                    if lp.is_file():
                        got_sha = _sha_file(lp)
                        exp_sha = (spec.get("sha256") or {}).get(f"{vid}/{fn2}")
                        ok = (got_sha == exp_sha) if exp_sha else None
                        if ok is False:
                            problems.append(f"ARKitScenes sha mismatch {vid}/{fn2}")
                        assets.append({"scene": vid, "asset": fn2, "local": True,
                                       "bytes": lp.stat().st_size, "sha256": got_sha,
                                       "sha256_ok": ok})
                    else:
                        url = f"{spec['url']}/raw/Training/{vid}/{fn2}"
                        pr = _http_probe(url)
                        assets.append({"scene": vid, "asset": fn2, "local": False,
                                       "remote_status": pr.get("status"), "remote_size": pr.get("size"),
                                       "available": bool(pr.get("ok"))})
            entry = {"local_root": spec["local_root"], "scene_ids": spec["scene_ids"],
                     "assets": assets,
                     "available": all(a.get("local") or a.get("available") for a in assets),
                     "license": spec["license"], "sampling_plan": spec["sampling_plan"]}
            if not entry["available"]:
                problems.append("ARKitScenes some assets unavailable")
        if not entry.get("available"):
            problems.append(f"dataset unavailable: {name}")
        ds[name] = entry
    checks["datasets"] = ds

    # 4) 视觉权重探针
    w: dict = {}
    for name, ws in S.WEIGHTS.items():
        if name == "3DGRUT":
            pr = _http_probe(f"https://github.com/{ws['repo']}")
            w[name] = {**ws, "probe": pr, "available": bool(pr.get("ok"))}
            continue
        files = {}
        for fn, size in ws.get("files", {}).items():
            url = f"https://huggingface.co/{ws['repo']}/resolve/main/{fn}"
            pr = _http_probe(url, auth=True, method="GET", rng="bytes=0-1023")
            files[fn] = {"expected_bytes": size, "probe": pr}
            if not pr.get("ok"):
                problems.append(f"weight unavailable: {name}/{fn} status={pr.get('status')}")
        w[name] = {**ws, "files_probe": files,
                   "available": all(v["probe"].get("ok") for v in files.values()) if files else None}
    checks["weights"] = w

    # 5) 路线与边界
    checks["vr_route"] = S.BUDGET["vr_route"]
    checks["ram_boundary"] = {
        "recommended_gib": 64, "actual_gib": checks["ram_total_gib"],
        "note": "基准 §3：RAM 建议 64GB，本机 47GB → 登记边界；重建大场景谨慎，必要时降低帧数/并发",
    }
    checks["disk_budget"] = {
        "plan_disk_estimate_gb": [80, 150], "repro_disk_budget": S.BUDGET["repro_disk_budget"],
        "hard_stop_bytes": S.BUDGET["disk_hard_stop_bytes"],
        "hard_stop_gib": S.BUDGET["disk_hard_stop_bytes"] / 1024 ** 3,
        "warn_bytes": S.BUDGET["disk_budget_warn_bytes"],
    }
    checks["sample_slices"] = {
        "Fruits": ["fruits_00 (datasets/fruits/Fruits.mp4)"],
        "HOPE-Video": ["hope_scene_0000", "hope_scene_0001"],
        "ARKitScenes": ["arkit_40753679", "arkit_40777079"],
        "pinned_scenes": S.PINNED_SCENES,
        "note": "D-08：Fruits 公开仅 1 段 capture；5 场景原配比 1+2+2，不凑数不换源",
    }
    checks["paper_files"] = {
        rel: {"path": str(Path(S.ROOT) / "instruments" / rel),
              "sha256": _sha_file(Path(S.ROOT) / "instruments" / rel)}
        for rel in (S.PAPER_TXT, S.PAPER_PDF)
    }
    checks["baseline"] = {"path": S.BASELINE_PATH, "sha256": _sha_file(S.BASELINE_PATH)}
    checks["plan"] = {"path": S.PLAN_PATH, "sha256": _sha_file(S.PLAN_PATH)}
    checks["upstream_head_expected"] = S.UPSTREAM_HEAD_EXPECT
    if checks["baseline"]["sha256"] is None:
        problems.append("baseline file missing")

    doc = {
        "schema": "simpraxis.s2r2.precheck.v1",
        "phase": S.LEDGER_PHASE,
        "branch": S.BRANCH,
        "root": str(root),
        "ok": not problems,
        "problems": problems,
        "warnings": warnings,
        "checks": checks,
    }
    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"out": str(out_path), "ok": not problems, "problems": problems,
                      "warnings": warnings, "sha256": _sha_file(out_path)}, ensure_ascii=False))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
