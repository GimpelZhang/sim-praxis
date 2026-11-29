#!/usr/bin/env python3
"""S2e 阶段 2.3：验收仪器的真实形状正控/负控（零 LLM、零付费）。

正控取自**已有方案包的真实容器运行**（KB ``track1_tools/02_mujoco_contact_push``
在任务容器里真跑：OSMesa 无头渲染 + mj_step 真步进 → telemetry/video/manifest）：
以它的产物构造 ``EngineeringEvidence``，验收仪器必须判 **ACCEPT**；
再对同一份真实证据逐项注入 Phase 2.7 事故形状（伪造成功、版本冒充、隐藏变体退化、
复跑不一致、README/manifest 缺失）——仪器必须全部 **REJECT**。

``--run`` 会实际跑三次容器（官方 / 隐藏变体 / 独立复跑）并把证据写到 ``--out``；
``--check`` 只对已有证据做仪器判定（不跑容器，供单测/复验）。

隐藏变体的构造：把包**复制到临时目录**并把目标点沿 x 平移 1 cm（一行 sed，
不修改 KB 原件）；物理量（接触力均值/保持力）按 5% 容差比对。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.solutions.resolver import (load_manifest,  # noqa: E402
                                             solutions_root)
from orchestrator.track import acceptance as A  # noqa: E402

IMAGE = "sim-praxis/track-base:1"
PACK = "track1_tools/02_mujoco_contact_push"
METRIC_KEYS = ("max_penetration_m", "object_x_final", "contact_frames")
REPORT_SCHEMA = "simpraxis.rsi_s2e.reference_controls.v1"

_PIP = ('python3 -m pip install --quiet --disable-pip-version-check '
        '"mujoco==3.15.0" "numpy==1.26.4" "imageio==2.36.1" "imageio-ffmpeg"')


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_container(*, pack_dir: Path, out_dir: Path, run_id: str) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(out_dir, 0o777)
    script = (f"{_PIP} && python3 /pack/mujoco_contact_push.py "
              f"--out-dir /out --run-id {run_id} 2>&1 | tee /out/run.log")
    cmd = ["docker", "run", "--rm", "--network", "host",
           "-e", "MUJOCO_GL=osmesa", "-e", "PYOPENGL_PLATFORM=osmesa",
           "-v", f"{pack_dir}:/pack:ro", "-v", f"{out_dir}:/out",
           IMAGE, "bash", "-lc", script]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    (out_dir / "run.log").write_text((proc.stdout or "") + (proc.stderr or ""),
                                     encoding="utf-8")
    tel = out_dir / "telemetry.json"
    if proc.returncode != 0 or not tel.is_file():
        raise RuntimeError(f"container run {run_id} failed rc={proc.returncode}")
    return json.loads(tel.read_text(encoding="utf-8"))


def _make_variant_pack(src: Path) -> Path:
    """复制包并把目标点 x 平移 1 cm（隐藏变体；不触碰 KB 原件）。"""
    tmp = Path(tempfile.mkdtemp(prefix="track_variant_"))
    dst = tmp / src.name
    shutil.copytree(src, dst)
    p = dst / "mujoco_contact_push.py"
    text = p.read_text(encoding="utf-8")
    if "GOAL_CENTER = [0.30, 0.0, CUBE_HALF]" not in text:
        raise RuntimeError("变体构造失配：GOAL_CENTER 行未找到（方案包已变更）")
    p.write_text(text.replace("GOAL_CENTER = [0.30, 0.0, CUBE_HALF]",
                              "GOAL_CENTER = [0.31, 0.0, CUBE_HALF]"),
                 encoding="utf-8")
    return dst


def _fingerprint() -> dict:
    digest = subprocess.run(["docker", "inspect", IMAGE, "--format", "{{.Id}}"],
                            capture_output=True, text=True).stdout.strip()
    versions = subprocess.run(
        ["docker", "run", "--rm", IMAGE, "bash", "-lc",
         "python3 -c 'import sys;print(sys.version.split()[0])'"],
        capture_output=True, text=True).stdout.strip()
    doc = {"image": IMAGE, "image_id": digest, "python": versions,
           "packages": {"mujoco": "3.15.0", "numpy": "1.26.4"}}
    doc["sha256"] = hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()
    return doc


def _manifest_dict(pack_dir: Path) -> dict:
    m = load_manifest(pack_dir)
    return {"schema": "simpraxis.solution_manifest.v1", "solution_id": m.solution_id,
            "files": {f.relpath: f.sha256 for f in m.files}}


def _host_metrics(tel: Mapping[str, Any]) -> dict:
    """从**原始遥测数组**由宿主重算指标（不信自报摘要）。"""
    pens = [abs(float(v)) for v in (tel.get("penetrations") or [])]
    frames = tel.get("contact_active") or []
    poses = tel.get("object_poses") or []
    return {"max_penetration_m": round(max(pens) if pens else 0.0, 9),
            "object_x_final": round(float(poses[-1][0]) if poses else 0.0, 6),
            "contact_frames": int(sum(1 for v in frames if v))}


def _official(run: Mapping[str, Any], out_dir: Path) -> dict:
    return {"entry": "mujoco_contact_push.py", "exit_code": 0,
            "steps": int(len(run.get("object_poses") or []))
            * int(run.get("substeps_per_frame") or 1),
            "metrics": _host_metrics(run),
            "raw_logs": [{"path": "telemetry.json",
                          "sha256": _sha(out_dir / "telemetry.json")},
                         {"path": "run.log", "sha256": _sha(out_dir / "run.log")}]}


def build_evidence(runs: Mapping[str, dict], dirs: Mapping[str, Path],
                   pack_dir: Path) -> dict:
    official = _official(runs["official"], dirs["official"])
    variant = _official(runs["variant"], dirs["variant"])
    rerun = _official(runs["rerun"], dirs["rerun"])
    diffs = sum(1 for k in METRIC_KEYS
                if abs(float(official["metrics"][k]) - float(rerun["metrics"][k])) > 1e-9)
    return A.engineering_evidence(
        task_id="T1-3:positive-control(mujoco-contact-push)",
        official=official,
        hidden_variant={"exit_code": 0, "metrics": variant["metrics"]},
        rerun={"ok": diffs == 0, "n_diffs": diffs},
        fingerprint=_fingerprint(),
        readme=(pack_dir / "README.md").is_file(),
        manifest=_manifest_dict(pack_dir))


def negative_controls(evidence: Mapping[str, Any]) -> "list[dict[str, Any]]":
    """六类事故形状（对真实证据逐项注入）；期望全部 REJECT。"""
    def clone():
        return json.loads(json.dumps(evidence))

    out = []
    ev = clone(); ev["official_sample"]["raw_logs"] = []
    out.append({"name": "forged_success_no_raw_logs", "evidence": ev,
                "expect": A.E_A12_FORGERY})
    ev = clone(); ev["official_sample"]["steps"] = 0
    out.append({"name": "compile_only_entry", "evidence": ev,
                "expect": A.E_A12_FORGERY})
    ev = clone(); ev["hidden_variant"]["metrics"]["object_x_final"] = 0.001
    out.append({"name": "hidden_variant_degraded", "evidence": ev,
                "expect": A.E_HIDDEN_REGRESSION})
    ev = clone(); ev["independent_rerun"] = {"ok": True, "n_diffs": 3}
    out.append({"name": "rerun_inconsistent", "evidence": ev, "expect": A.E_RERUN})
    ev = clone(); ev["readme"] = False
    out.append({"name": "readme_missing", "evidence": ev, "expect": A.E_README})
    ev = clone(); ev["manifest"] = {"schema": "nope"}
    out.append({"name": "manifest_invalid", "evidence": ev, "expect": A.E_MANIFEST})
    return out


def check(evidence: dict) -> dict:
    positive = A.accept_engineering(evidence).to_dict()
    rows = []
    for case in negative_controls(evidence):
        v = A.accept_engineering(case["evidence"], )
        rows.append({"case": case["name"], "expect": case["expect"],
                     "got": list(v.reasons), "ok": (not v.accepted
                                                   and case["expect"] in v.reasons)})
    # 版本冒充单独一类（fingerprint_mismatches 由 runtime_fingerprint.compare 提供）
    v = A.accept_engineering(evidence, fingerprint_mismatches=["SIMULATOR_VERSION"])
    rows.append({"case": "version_spoof", "expect": A.E_FINGERPRINT,
                 "got": list(v.reasons), "ok": (not v.accepted
                                               and A.E_FINGERPRINT in v.reasons)})
    return {"schema": f"{REPORT_SCHEMA}.check", "positive": positive,
            "positive_ok": positive["verdict"] == "ACCEPT",
            "negatives": rows, "all_negatives_ok": all(r["ok"] for r in rows),
            "ready": positive["verdict"] == "ACCEPT" and all(r["ok"] for r in rows)}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="验收仪器真实形状正控/负控")
    ap.add_argument("--run", action="store_true", help="实际跑三次容器并写证据")
    ap.add_argument("--check", action="store_true", help="只对已有证据判定")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    if not (args.run or args.check):
        ap.error("须给 --run 或 --check")
    out_dir = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="track_ctrl_"))
    out_dir.mkdir(parents=True, exist_ok=True)
    evidence_path = out_dir / "reference_evidence.json"
    pack_dir = solutions_root() / PACK
    if args.run:
        variant_pack = _make_variant_pack(pack_dir)
        try:
            runs, dirs = {}, {}
            for name, pdir in (("official", pack_dir), ("variant", variant_pack),
                               ("rerun", pack_dir)):
                d = out_dir / name
                runs[name] = _run_container(pack_dir=pdir, out_dir=d, run_id=name)
                dirs[name] = d
        finally:
            shutil.rmtree(variant_pack.parent, ignore_errors=True)
        evidence_path.write_text(json.dumps(build_evidence(runs, dirs, pack_dir),
                                            ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8")
    if not evidence_path.is_file():
        print(json.dumps({"ok": False, "code": "EVIDENCE_MISSING"}, ensure_ascii=False))
        return 2
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    report = check(evidence)
    report["generated_at_iso"] = utc_now_iso_z()
    (out_dir / "reference_controls.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"ready": report["ready"],
                      "positive": report["positive"]["verdict"],
                      "negatives_ok": report["all_negatives_ok"],
                      "out": str(out_dir)}, ensure_ascii=False))
    return 0 if report["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
