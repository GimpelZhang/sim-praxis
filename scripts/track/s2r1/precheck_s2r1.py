#!/usr/bin/env python3
"""RSI-S2-R1 阶段 0 可行性探针（磁盘/显存/依赖/数据集/清理核对），写 prereg/precheck_s2r1.json。"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata as md
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    assert_rsi_s2r1_roots_isolated, rsi_s2r1_instruments_dir,
    rsi_s2r1_prereg_dir, rsi_s2r1_root)
from scripts.track.s2r1 import spec as S  # noqa: E402


def _run(cmd: list[str], **kw) -> dict:
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=kw.pop("timeout", 60), **kw)
        return {"rc": cp.returncode, "stdout": cp.stdout[-2000:], "stderr": cp.stderr[-1000:]}
    except Exception as exc:  # noqa: BLE001
        return {"rc": -1, "error": repr(exc)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    assert_rsi_s2r1_roots_isolated()
    out_path = Path(args.out) if args.out else rsi_s2r1_prereg_dir() / "precheck_s2r1.json"
    root = rsi_s2r1_root()
    problems: list[str] = []
    checks: dict = {}

    # 1. 磁盘 / 清理核对
    df = _run(["df", "-B1", "--output=avail", "/mnt"])
    avail = int(df["stdout"].split()[-1]) if df["rc"] == 0 else 0
    checks["disk_avail_bytes"] = avail
    if avail < 200 * 1024 ** 3:
        problems.append(f"disk avail < 200GiB: {avail}")
    manifest_p = rsi_s2r1_prereg_dir() / "prune_manifest.json"
    m = json.loads(manifest_p.read_text(encoding="utf-8"))
    addendum_p = rsi_s2r1_prereg_dir() / "prune_manifest_archives_addendum.json"
    checks["cleanup_manifest"] = {
        "sha256": hashlib.sha256(manifest_p.read_bytes()).hexdigest(),
        "addendum_sha256": hashlib.sha256(addendum_p.read_bytes()).hexdigest() if addendum_p.is_file() else None,
        "expected_freed_bytes": m["expected_freed_bytes"],
        "batches": m["batches"],
    }
    logs = {}
    for b in (1, 2, 3):
        lp = rsi_s2r1_root() / "closeout" / f"cleanup_batch{b}_log.json"
        if lp.is_file():
            lj = json.loads(lp.read_text(encoding="utf-8"))
            logs[f"batch{b}"] = {"targets": len(lj["targets"]), "failures": lj.get("failures", []),
                                 "df_before": lj.get("df_before"), "df_after": lj.get("df_after")}
            if lj.get("failures"):
                problems.append(f"cleanup batch{b} failures={lj['failures']}")
        else:
            problems.append(f"missing cleanup batch{b} log")
    checks["cleanup_logs"] = logs
    protected = ["/mnt/artifacts/embodied-kb", "/mnt/venvs/simpraxis", "/mnt/venvs/isaac-arena",
                 "/mnt/venvs/isaac", "/mnt/venvs/robocasa", "/mnt/venvs/robocasa02",
                 "/mnt/venvs/physicalrsi", "/mnt/venvs/simpraxis-vla",
                 "/mnt/assets", "/mnt/caches", "/mnt/cache", "/mnt/containerd-data",
                 "/mnt/docker-data", "/mnt/artifacts/simpraxis/phase1",
                 "/mnt/artifacts/simpraxis/phase2", "/mnt/artifacts/simpraxis/phase25",
                 "/mnt/artifacts/simpraxis/phase26", "/mnt/artifacts/simpraxis/phase27",
                 "/mnt/artifacts/simpraxis/rsi_s2d1/closeout",
                 "/mnt/artifacts/simpraxis/rsi_s2d1/review"]
    checks["protected_present"] = {p: os.path.exists(p) for p in protected}
    for p, ok in checks["protected_present"].items():
        if not ok:
            problems.append(f"protected root missing {p}")
    checks["legacy_venvs_removed"] = {v: (not os.path.exists(v))
                                      for v in ["/mnt/venvs/alpamayo", "/mnt/venvs/alpasim", "/mnt/venvs/flashdreams"]}
    if not all(checks["legacy_venvs_removed"].values()):
        problems.append("legacy venv still present")

    # 2. 版本 / 依赖
    gpu = _run(["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader"])
    checks["gpu"] = gpu["stdout"].strip()
    if "A800" not in gpu["stdout"]:
        problems.append("unexpected GPU")
    checks["upstream"] = {
        "path": S.UPSTREAM_REPO, "exists": Path(S.UPSTREAM_REPO).is_dir(),
        "head": _run(["git", "-C", S.UPSTREAM_REPO, "rev-parse", "HEAD"])["stdout"].strip(),
    }
    if not checks["upstream"]["exists"]:
        problems.append("upstream repo missing")
    host_imports = _run([
        S.WEIGHTS_HOST_PY, "-c",
        "import real2sim_harness, astra_station, astra_e2e, numpy, cv2, pxr, torch; "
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
        "print(json.dumps({p:m.version(p) for p in "
        "['isaacsim','isaaclab','isaaclab_newton','newton','warp-lang','torch']}))"], timeout=120)
    checks["isaac_env"] = {"python": S.ISAAC_VENV_PY, "versions": isaac.get("stdout", "").strip(),
                           "rc": isaac["rc"]}
    if isaac["rc"] != 0:
        problems.append("isaac env probe failed")
    probe_log = rsi_s2r1_instruments_dir() / "isaac_physx_probe.log"
    probe_text = probe_log.read_text(encoding="utf-8", errors="replace") if probe_log.is_file() else ""
    checks["isaac_physx_probe"] = {
        "log": str(probe_log), "passed": "PHYSX_SMOKE_OK" in probe_text,
        "line": next((ln for ln in probe_text.splitlines() if "PHYSX_SMOKE_OK" in ln), None),
    }
    if not checks["isaac_physx_probe"]["passed"]:
        problems.append("isaac physx smoke not recorded")

    # 3. HF 可达性快照（阶段 0 探针留档）
    for name in ("hf_models_probe.json", "hf_datasets_probe.json"):
        p = rsi_s2r1_instruments_dir() / name
        checks[name] = {"present": p.is_file(), "sha256": hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None}
        if not p.is_file():
            problems.append(f"missing {name}")

    # 4. A3 依赖仓库
    deps = {}
    for name in ("BODex", "ENPIRE", "curobo"):
        p = Path("/mnt/assets/simpraxis/rsi_s2r1") / name
        deps[name] = {"path": str(p), "exists": p.is_dir()}
    enpire_instr = Path("/mnt/assets/simpraxis/rsi_s2r1/ENPIRE/enpire/policy/autoresearch_instruction.md")
    checks["a3_repos"] = deps
    checks["enpire_instruction"] = {"path": str(enpire_instr), "exists": enpire_instr.is_file()}
    if not all(v["exists"] for v in deps.values()):
        problems.append("A3 dependency clone missing")

    # 4b. A2 四大拦路虎逐模块探针（A800 40G 边界）+ 轻量路线裁决
    hf_models = {}
    hm = rsi_s2r1_instruments_dir() / "hf_models_probe.json"
    if hm.is_file():
        hf_models = json.loads(hm.read_text(encoding="utf-8"))
    checks["a2_blockers"] = {
        "isaac_sim": {"status": "smoke_pass",
                      "version": "isaacsim 6.2.0.0 / isaaclab 28.0.0 / newton 1.6.1 / warp 1.17.0",
                      "evidence": "instruments/isaac_physx_probe.log (PHYSX_SMOKE_OK lab=3)",
                      "vram_gpu": "A800-SXM4-40GB (40960 MiB; 40GiB)",
                      "boundary": "headless PhysX 通过；无 RT 核心，重渲染/VLM 并发未验证"},
        "blender": {"status": "installed", "version": "Blender 4.5.15 LTS", "path": S.BLENDER_BIN},
        "sam3_sam3d": {"status": "not_provisioned_lightweight_route",
                       "evidence": "HF API gated=manual；论文 A2 标 SAM3D >=32GB VRAM/3DGRUT 16-24GB；本战役取 proposal A1-三-1/A2 轻量 Agent-Blender+mesh 路线并登记 D-04/D-06"},
        "da3_vggt_3dgrut_moge": {"status": "not_provisioned_lightweight_route",
                                 "note": "可选视觉重建权重未下载；D-04 已登记"},
        "host_venv": {"status": "installed", "python": "3.12.14", "torch": "2.16.0+cpu",
                      "packages": "real2sim_harness/astra_station/astra_e2e/usd-core/cv2"},
        "decision": "轻量路线（Blender 4.5.15 + Isaac Sim 6.2 PhysX + host Python 3.12）；重型视觉重建栈（SAM3D/DA3/3DGRUT）不启用，Table 2 外部锚不判分（D-04）",
    }

    # 5. 账 2926 与根
    from orchestrator.gateway.quota_ledger import LEDGER_RSI_S2R1, QuotaLedger, RSI_S2R1_SESSION_CAP
    led = QuotaLedger.rsi_s2r1()
    checks["ledger"] = {"phase": LEDGER_RSI_S2R1, "ns_phase": led.ns.phase,
                        "hard_cap": led.ns.hard_cap, "session_cap": RSI_S2R1_SESSION_CAP,
                        "rows": len(led._read_rows())}
    if LEDGER_RSI_S2R1 != 2926 or led.ns.phase != 2926:
        problems.append("ledger namespace mismatch")

    doc = {"schema": "simpraxis.s2r1.precheck.v1", "checks": checks,
           "problems": problems, "ok": not problems}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"ok": doc["ok"], "problems": problems,
                      "disk_avail_gb": round(avail / 1e9, 2)}, ensure_ascii=False))
    return 0 if doc["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
