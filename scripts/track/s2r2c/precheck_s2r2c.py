#!/usr/bin/env python3
"""RSI-S2-R2c 阶段 0 前置可得性探针（账 2929 查重 / 资源 / Q34b 资产复用 / 诊断证据），写 prereg/precheck_q34c.json。"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    assert_rsi_s2r2c_roots_isolated, rsi_s2r2c_prereg_dir, rsi_s2r2c_root)
from scripts.track.s2r2c import spec as S  # noqa: E402


def _run(cmd: list[str], timeout: int = 60) -> dict:
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return {"rc": cp.returncode, "stdout": cp.stdout[-1500:], "stderr": cp.stderr[-500:]}
    except Exception as exc:  # noqa: BLE001
        return {"rc": -1, "error": repr(exc)}


def _sha(p) -> str | None:
    p = Path(p)
    if not p.is_file():
        return None
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()



def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _probe(url: str, method: str = "GET", read_bytes: int = 4096, timeout: int = 15) -> dict:
    at = _now_iso()
    req = urllib.request.Request(url, method=method,
                                 headers={"User-Agent": "simpraxis-s2r2c-precheck/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status = int(getattr(r, "status", None) or r.getcode())
            body = r.read(read_bytes) if method != "HEAD" else b""
            return {"url": url, "method": method, "status": status, "at_iso": at,
                    "body_sha256": hashlib.sha256(body).hexdigest() if body else None,
                    "bytes_read": len(body), "error": None}
    except urllib.error.HTTPError as e:
        return {"url": url, "method": method, "status": int(e.code), "at_iso": at,
                "body_sha256": None, "bytes_read": 0, "error": f"HTTPError:{e.code}"}
    except Exception as e:  # noqa: BLE001
        return {"url": url, "method": method, "status": None, "at_iso": at,
                "body_sha256": None, "bytes_read": 0, "error": repr(e)}


def _hf_sam3d_gated() -> dict:
    url = "https://huggingface.co/api/models/facebook/sam-3d-objects"
    at = _now_iso()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "simpraxis-s2r2c-precheck/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8", errors="replace"))
            return {"url": url, "at_iso": at, "status": int(getattr(r, "status", 200)),
                    "gated": data.get("gated"), "private": data.get("private"), "error": None}
    except Exception as e:  # noqa: BLE001
        return {"url": url, "at_iso": at, "status": None, "gated": None, "private": None, "error": repr(e)}

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    root = rsi_s2r2c_root()
    root_existed = root.exists()
    ledger_existed = (root / "quota/ledger.jsonl").exists()
    assert_rsi_s2r2c_roots_isolated()
    out_path = Path(args.out) if args.out else rsi_s2r2c_prereg_dir() / "precheck_q34c.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    warnings: list[str] = []
    checks: dict = {}

    # 0) 账 2929 查重（代码常量唯一 + 账文件不存在；root 为诊断工作区允许已建）
    from orchestrator.gateway import quota_ledger as QL
    ledger_consts = {}
    for name in dir(QL):
        if name.startswith("LEDGER_") and isinstance(getattr(QL, name), int):
            ledger_consts[name] = getattr(QL, name)
    dups = sorted(n for n, v in ledger_consts.items() if v == S.LEDGER_PHASE)
    checks["ledger_phase"] = {
        "phase": S.LEDGER_PHASE,
        "constants_with_this_value": dups,
        "unique": dups == ["LEDGER_RSI_S2R2C"],
        "root_exists_before_stage0": root_existed,
        "ledger_file_exists": ledger_existed,
    }
    if dups != ["LEDGER_RSI_S2R2C"]:
        problems.append(f"ledger phase 2929 duplicate constants: {dups}")
    if ledger_existed:
        warnings.append("rsi_s2r2c ledger file already exists (precheck rerun?)")

    # 1) 资源
    df = _run(["df", "-B1", "--output=avail", "/mnt"])
    avail = int(df["stdout"].split()[-1]) if df["rc"] == 0 else 0
    checks["disk_avail_bytes"] = avail
    checks["disk_avail_gib"] = round(avail / 1024 ** 3, 2)
    if avail < S.BUDGET["disk_hard_stop_bytes"]:
        problems.append(f"disk avail < hard stop 20GiB: {avail / 1024 ** 3:.1f}")
    mem = _run(["bash", "-lc", "awk '/MemTotal/{print $2}' /proc/meminfo"])
    mem_gib = round(int(mem["stdout"].split()[0]) / 1024 ** 2, 1) if mem["rc"] == 0 and mem["stdout"].split() else None
    checks["ram_gib"] = mem_gib
    if mem_gib is not None and mem_gib < 32:
        warnings.append(f"RAM {mem_gib} GiB < 32 GiB 建议")
    gpu = _run(["nvidia-smi", "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader"])
    checks["gpu"] = gpu["stdout"].strip()
    if gpu["rc"] != 0:
        problems.append("nvidia-smi failed")
    checks["containers"] = _run(["bash", "-lc", "docker ps -aq 2>/dev/null | wc -l"])["stdout"].strip()

    # 2) 冻结输入与 Q34/Q34b 资产
    plan_sha = _sha(S.PLAN_PATH)
    base_sha = _sha(S.BASELINE_PATH)
    q34b_closure_sha = _sha(S.Q34B_CLOSURE_PATH)
    q34b_sl_sha = _sha(S.Q34B_SCOPE_LINES_PATH)
    q34b_curve_sha = _sha(S.Q34B_IMPROVEMENT_CURVE_PATH)
    q34_closure_sha = _sha(S.Q34_CLOSURE_PATH)
    checks["hashes"] = {
        "plan_sha256": plan_sha, "baseline_sha256": base_sha,
        "q34b_closure_sha256": q34b_closure_sha, "q34b_scope_lines_sha256": q34b_sl_sha,
        "q34b_improvement_curve_sha256": q34b_curve_sha,
        "q34_closure_sha256": q34_closure_sha,
    }
    if plan_sha is None:
        problems.append("plan missing")
    if base_sha is None:
        problems.append("baseline v2 missing")
    if q34b_closure_sha != S.Q34B_CLOSURE_SHA_EXPECT:
        problems.append("Q34b closure sha mismatch vs expect")
    if q34b_sl_sha != S.Q34B_SCOPE_LINES_SHA_EXPECT:
        problems.append("Q34b scope_lines sha mismatch vs expect")
    if q34_closure_sha != S.Q34_CLOSURE_SHA_EXPECT:
        problems.append("Q34 closure sha mismatch vs expect")
    if q34b_curve_sha is None:
        problems.append("Q34b improvement_curve.json missing")

    # Q34b 基线读数复核（只读）
    try:
        cc = json.loads(Path(S.Q34B_CLOSURE_PATH).read_text(encoding="utf-8"))
        exp = S.Q34B_BASELINE_READING
        observed_ids = sorted(k for k, v in (cc.get("checks") or {}).items() if not v)
        obs = {"passed_checks": cc.get("passed_checks"), "e1_e4_passed_checks": cc.get("e1_e4_passed_checks"),
               "failed_check_ids": observed_ids,
               "fc_counts": cc.get("failure_class_counts_final"),
               "fc_instances": cc.get("failure_class_instances_final")}
        checks["q34b_baseline_observed"] = obs
        if not (obs["passed_checks"] == exp["passed_checks"]
                and obs["e1_e4_passed_checks"] == exp["e1_e4_passed_checks"]
                and obs["failed_check_ids"] == exp["failed_check_ids"]
                and obs["fc_counts"] == exp["failure_class_counts_round0"]
                and obs["fc_instances"] == exp["failure_class_instances_round0"]):
            problems.append(f"Q34b baseline reading mismatch: observed={obs}")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"Q34b closure unreadable: {exc}")

    # 数据集/权重/工具
    ds = {}
    fruits = Path(S.Q34_DATASETS_ROOT) / "fruits/Fruits.mp4"
    hopez = Path(S.Q34_DATASETS_ROOT) / "hope_video/HOPE-Video.zip"
    ds["fruits"] = {"exists": fruits.is_file(), "sha256_ok": _sha(fruits) == S.PINNED_SCENES["Fruits"][0]["sha256"]}
    ds["hope_zip"] = {"exists": hopez.is_file(), "sha256_ok": _sha(hopez) == S.PINNED_SCENES["HOPE-Video"][0]["zip_sha256"]}
    if not (ds["fruits"]["exists"] and ds["fruits"]["sha256_ok"]
            and ds["hope_zip"]["exists"] and ds["hope_zip"]["sha256_ok"]):
        problems.append("Fruits/HOPE dataset missing or sha mismatch")
    for vid in ("40753679", "40777079"):
        d = Path(S.Q34_DATASETS_ROOT) / f"arkitscenes/{vid}"
        mesh, ann, traj, lowres = (d / f"{vid}_3dod_mesh.ply", d / f"{vid}_3dod_annotation.json",
                                   d / "lowres_wide.traj", d / "lowres_wide.zip")
        pin = next(x for x in S.PINNED_SCENES["ARKitScenes"] if x["scene_id"] == f"arkit_{vid}")
        ds[f"arkit_{vid}"] = {"mesh_exists": mesh.is_file(), "ann_exists": ann.is_file(), "traj_exists": traj.is_file(),
                              "vga_exists": (d / "vga_wide.zip").is_file() or (d / "extracted_vga").exists(),
                              "mesh_sha256_ok": _sha(mesh) == pin["mesh_sha256"],
                              "lowres_wide_sha256_ok": _sha(lowres) == pin["lowres_wide_sha256"]}
        if not (mesh.is_file() and ann.is_file() and traj.is_file()):
            problems.append(f"ARKitScenes {vid} assets missing")
        if not ds[f"arkit_{vid}"]["mesh_sha256_ok"]:
            problems.append(f"ARKitScenes {vid} mesh sha mismatch")
        if not ds[f"arkit_{vid}"]["lowres_wide_sha256_ok"]:
            problems.append(f"ARKitScenes {vid} lowres_wide sha mismatch")
    ds["hope_scene_0001_metadata_frame0"] = (
        Path(S.Q34_DATASETS_ROOT) / "hope_video/extracted/HOPE-Video/hope_video/scene_0001/0000.json").is_file()
    if not ds["hope_scene_0001_metadata_frame0"]:
        problems.append("HOPE scene_0001 metadata json missing")
    checks["datasets_q34_readonly"] = ds
    weights = Path(S.Q34_ASSETS_ROOT) / "weights"
    checks["weights"] = {"hf_home": str(weights / "hf_home"),
                         "lama": str(weights / "big-lama.pt"),
                         "present": (weights / "hf_home").is_dir() and (weights / "big-lama.pt").is_file()}
    if not checks["weights"]["present"]:
        problems.append("Q34 weights missing")
    tools = {"blender": Path(S.BLENDER_BIN).is_file(), "host_py": Path(S.WEIGHTS_HOST_PY).is_file(),
             "recon_py": Path(S.RECON_PY).is_file(), "isaac_py": Path(S.ISAAC_VENV_PY).is_file(),
             "ffmpeg": Path(S.FFMPEG_BIN).is_file(), "ffprobe": Path(S.FFPROBE_BIN).is_file(),
             "q34_readonly_copy": Path(S.UPSTREAM_REPO_Q34).is_dir(),
             "q34b_work_copy": Path(S.UPSTREAM_WORK_Q34B).is_dir(),
             "s2r2c_work_copy": Path(S.UPSTREAM_WORK).is_dir()}
    checks["tools"] = tools
    for k in ("blender", "host_py", "recon_py", "isaac_py", "ffmpeg", "q34_readonly_copy", "q34b_work_copy"):
        if not tools[k]:
            problems.append(f"tool/asset missing: {k}")
    if not tools["s2r2c_work_copy"]:
        warnings.append("s2r2c work copy not prepared yet (stage 1 needs it)")

    # 3) 诊断证据
    diag_missing = []
    diag_shas = {}
    for rel in S.DIAGNOSIS_EVIDENCE_FILES:
        p = Path(S.ROOT) / rel
        diag_shas[rel] = _sha(p)
        if not p.is_file():
            diag_missing.append(rel)
    checks["diagnosis_evidence"] = {"missing": diag_missing, "sha256": diag_shas,
                                    "count": len(S.DIAGNOSIS_EVIDENCE_FILES)}
    if diag_missing:
        problems.append(f"diagnosis evidence missing: {diag_missing}")

    # 4) 资产/SAM3D 边界事实（静态盘点 + 实测只读网络探针，带时间戳/响应摘要）
    probes = [
        _probe("https://api.polyhaven.com/files/painted_plaster_wall", "GET", 4096),
        _probe("https://github.com/facebookresearch/sam-3d-objects", "GET", 512),
        _probe("https://huggingface.co/facebook/sam-3d-objects/resolve/main/checkpoints/pipeline.yaml", "GET", 512),
    ]
    gated = _hf_sam3d_gated()
    net_probe = {"measured_at_iso": _now_iso(), "probes": probes, "sam3d_model_api": gated,
                 "note": "只读 GET 实测（urllib，15s 超时，仅读前若干字节摘要 sha）；启动/收尾不接触付费网关"}
    checks["network_probe"] = net_probe
    if (probes[0].get("status") != 200 or probes[1].get("status") != 200
            or gated.get("status") != 200 or probes[2].get("status") != 401):
        warnings.append("network probe status differs from stage-0 expectation (see checks.network_probe)")
    checks["asset_policy_facts"] = {
        "polyhaven_dir_present": Path(S.POLYHAVEN_DIR).is_dir(),
        "ycb_dir_present": Path(S.YCB_ROOT).is_dir(),
        "sam3d_third_party_present": bool(any((Path(S.UPSTREAM_WORK_Q34B) / "real2sim/third_party/sam-3d-objects").glob("*"))),
        "sam3d_model_api_gated": gated.get("gated"),
        "note": "官方公开资产可在阶段 1 经上游脚本下载；SAM3D gated 不可得登记边界（Q34C-D-04）；实测网络状态见 checks.network_probe",
    }

    out = {
        "schema": "simpraxis.s2r2c.precheck.v1",
        "created_at_iso": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "root": str(root),
        "problems": problems,
        "warnings": warnings,
        "checks": checks,
        "ok": not problems,
    }
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"ok": out["ok"], "problems": problems, "warnings": warnings,
                      "out": str(out_path)}, ensure_ascii=False))
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
