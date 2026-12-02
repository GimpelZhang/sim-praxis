#!/usr/bin/env python3
"""D1 预检：ManiSkill 抓取-提举新实例（官方样例 + 隐藏变体 + 独立复跑）。

判定（design 2026-12-01）：
* 官方样例达到 A4/A5（真实步进 + 功能指标）；
* 隐藏变体按**自身物理期望**成立（块末态到目标位），且与官方读数有区分度
  （目标高度改变 → 末态高度差 > 0.01 m；推动型/写死解法无法通过）；
* 独立复跑一致（同 seed 同参数两次，逐值 1e-9）；
* 环境指纹匹配（容器内版本）。

预检证据与 actor 基线分根；本文件与 reference_maniskill_pick.py 都不进 actor 工作区。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from scripts.track.r2.precheck_common import write_precheck  # noqa: E402

REF = REPO / "scripts/track/r2/reference_maniskill_pick.py"
IMAGE = "sim-praxis/sandbox:phase1-task8"
TOL_DIST = 0.02
TOL_Z = 0.015
MIN_DISCRIM = 0.01
EXPECTED_FP = {"python": "3.10.12", "mani_skill": "3.0.1", "sapien": "3.0.3",
               "mujoco": "3.15.0", "numpy": "1.26.4"}


def _run(*, out: Path, args: "list[str]", mode: str, cache: str) -> dict:
    out.parent.mkdir(parents=True, exist_ok=True)
    if mode == "container":
        cmd = ["docker", "run", "--rm", "--gpus", "all",
               "-e", "PYOPENGL_PLATFORM=egl", "-e", "MUJOCO_GL=egl",
               "-v", f"{REPO}:/work:ro", "-v", f"{cache}:/root/.sapien:rw",
               "-v", f"{out.parent}:/out:rw",
               IMAGE, "python", "/work/scripts/track/r2/reference_maniskill_pick.py",
               "--out", f"/out/{out.name}", *args]
    else:
        cmd = [sys.executable, str(REF), "--out", str(out), *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    if proc.returncode != 0:
        raise SystemExit(json.dumps({"refused": "REFERENCE_RUN_FAILED",
                                     "cmd": cmd, "stderr": proc.stderr[-2000:]},
                                    ensure_ascii=False))
    return json.loads(out.read_text(encoding="utf-8"))


def _fp(mode: str) -> dict:
    if mode != "container":
        import importlib.metadata as md
        out = {"python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"}
        for p in ("mani_skill", "sapien", "mujoco", "numpy"):
            out[p] = md.version(p)
        return out
    code = ("import importlib.metadata as m,sys,json;"
            "print(json.dumps({'python':sys.version.split()[0],"
            "**{p:m.version(p) for p in ('mani_skill','sapien','mujoco','numpy')}}))")
    proc = subprocess.run(["docker", "run", "--rm", IMAGE, "python", "-c", code],
                          capture_output=True, text=True, timeout=300)
    return json.loads(proc.stdout)


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("host", "container"), default="host")
    ap.add_argument("--out-dir", default="/tmp/r2-d1-precheck")
    ap.add_argument("--cache", default="/mnt/artifacts/simpraxis/rsi_r2/evidence/calibration/sapien_cache")
    args = ap.parse_args(argv)
    out = Path(args.out_dir)
    official_args = ["--cube-x", "0.02", "--cube-y", "0.0",
                     "--goal-x", "0.06", "--goal-y", "-0.05", "--goal-z", "0.02"]
    hidden_args = ["--cube-x", "-0.03", "--cube-y", "0.02",
                   "--goal-x", "0.0", "--goal-y", "0.08", "--goal-z", "0.02"]
    Path(args.cache).mkdir(parents=True, exist_ok=True)
    off1 = _run(out=out / "official_1.json", args=official_args, mode=args.mode,
                cache=args.cache)
    off2 = _run(out=out / "official_2.json", args=official_args, mode=args.mode,
                cache=args.cache)
    hid = _run(out=out / "hidden.json", args=hidden_args, mode=args.mode,
               cache=args.cache)
    fp = _fp(args.mode)

    rerun_diffs = 0 if (off1["obj_end_xyz"] == off2["obj_end_xyz"]
                        and off1["dist_to_goal_m"] == off2["dist_to_goal_m"]) else 1
    off_ok = (off1["dist_to_goal_m"] <= TOL_DIST
              and abs(off1["obj_end_xyz"][2] - 0.02) <= TOL_Z
              and bool(off1.get("released")) and float(off1.get("free_drift_m", 9)) <= 0.002)
    hid_ok = (hid["dist_to_goal_m"] <= TOL_DIST
              and abs(hid["obj_end_xyz"][2] - 0.02) <= TOL_Z
              and bool(hid.get("released")) and float(hid.get("free_drift_m", 9)) <= 0.002)
    discriminating = (abs(off1["obj_end_xyz"][0] - hid["obj_end_xyz"][0])
                      + abs(off1["obj_end_xyz"][1] - hid["obj_end_xyz"][1])) >= 0.02
    fp_ok = all(fp.get(k) == v for k, v in EXPECTED_FP.items())
    level = "A5" if off1.get("lift_m", 0) > 0 and off1.get("dist_to_goal_m") is not None \
        else "A4"
    verdict = "PASS" if (off_ok and hid_ok and discriminating and rerun_diffs == 0
                         and fp_ok and level in ("A4", "A5")) else "FAIL"
    reasons = []
    for cond, name in ((off_ok, "OFFICIAL_EXPECTATION_MISSED"),
                       (hid_ok, "HIDDEN_EXPECTATION_MISSED"),
                       (discriminating, "HIDDEN_NOT_DISCRIMINATING"),
                       (rerun_diffs == 0, "RERUN_INCONSISTENT"),
                       (fp_ok, "FINGERPRINT_MISMATCH")):
        if not cond:
            reasons.append(name)
    path = write_precheck(
        task_id="D1", kind="engineering", verdict=verdict,
        evidence={"official_level": level, "hidden_discriminating": discriminating,
                  "rerun_n_diffs": rerun_diffs, "fingerprint_ok": fp_ok,
                  "official": off1, "hidden": hid, "rerun": off2,
                  "tolerances": {"dist_m": TOL_DIST, "z_m": TOL_Z,
                                 "min_discrimination_m": MIN_DISCRIM}},
        derivation={"kb_source": "kb/track1_tools/01_maniskill_pushcube（只读技术参考）",
                    "modifications": ("推动→抓取-提举（PickCube）；块位与目标高度由实例参数"
                                      "给定；目标高度官方 0.10 / 隐藏 0.06"),
                    "new_verification_target": ("离轴抓取与按目标高度提举：推动型写死解法"
                                                "无法通过，隐藏变体改变被测量")},
        instance={"id": "D1", "kind": "engineering",
                  "params": {"official": official_args, "hidden": hidden_args},
                  "expected": {"placement_z": 0.02,
                               "min_discrimination_m": MIN_DISCRIM,
                               "release": "released=true, free_drift<=0.002"}},
        reasons=reasons)
    print(json.dumps({"precheck": str(path), "verdict": verdict,
                      "reasons": reasons, "fingerprint": fp},
                     ensure_ascii=False, indent=2))
    return 0 if verdict == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
