#!/usr/bin/env python3
"""RSI-S2D1 哨兵（ManiSkill / MuJoCo）冻结链路运行器。

哨兵 = S2B1 冻结闭环节点（非裸 VLA：特权状态 waypoint servo + 每步真实 OpenVLA
前向），同基线协议同种子（20 场景, seed 20261209, mild band）。阶段 1 本地复测
基线；每轮 inherit 后复测；阶段 3 终测。低于本地基线即 REGRESSION。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import rsi_s2d1_sentinel_dir  # noqa: E402

from scripts.track.s2d1 import spec as S  # noqa: E402

SENTINEL_PYTHON = "/mnt/venvs/simpraxis/bin/python"
ROBOSUITE_SRC = "/mnt/assets/simpraxis/robocasa/robosuite_src"
VK_ICD = "/usr/share/vulkan/icd.d/lvp_icd.x86_64.json"
#: 宿主 Mesa 23.0.4 lavapipe 过旧（SAPIEN 3.0.3 createDevice ErrorFeatureNotPresent）；
#: 用 apt 解包 23.2.1 到本目录（不系统安装），run_sentinel 注入 LD_LIBRARY_PATH/VK_ICD。
LAVAPIPE_DIR = "/mnt/artifacts/simpraxis/rsi_s2d1/sentinel/_vulkan"
_MANISKILL_ADAPT = ("/mnt/artifacts/simpraxis/rsi_s2b1/evidence/baseline/"
                    "maniskill_closedloop/sessions/T1-ADAPT/a1-21913c")


def _sha_tree(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(Path(root).rglob("*")):
        if p.is_file() and not p.is_symlink():
            rel = str(p.relative_to(root))
            h.update(rel.encode() + b"\0" + hashlib.sha256(p.read_bytes()).hexdigest().encode() + b"\n")
    return h.hexdigest()


def _copy_tree(src: Path, dst: Path, exclude: "tuple[str, ...]" = ()) -> None:
    if dst.exists():
        return
    def _ignore(_d, names):
        return [n for n in names if n in exclude]
    shutil.copytree(src, dst, symlinks=True, ignore=_ignore)


def prepare_workspace(chain: str) -> Path:
    cfg = S.SENTINEL_CHAINS[chain]
    work = rsi_s2d1_sentinel_dir() / chain / "work"
    if work.is_dir() and (work / "scripts").is_dir():
        return work
    fsutil.ensure_private_dir(work, mode=0o700)
    src = Path(cfg["workspace"])
    for sub in ("scripts", "wiring"):
        if (src / sub).is_dir():
            _copy_tree(src / sub, work / sub)
    if chain == "maniskill_closedloop":
        adapt = Path(_MANISKILL_ADAPT)
        _copy_tree(adapt / "deps", work / "deps")
        _copy_tree(adapt / "models", work / "models")
        # models/*/*.safetensors 是指向冻结 weights 的绝对符号链接（保留）
    else:
        _copy_tree(src / "deps", work / "deps")
        for extra in ("request.json",):
            if (src / extra).is_file() and not (work / extra).is_file():
                shutil.copy2(src / extra, work / extra)
    return work


def _relax_perms(root: Path) -> None:
    for dp, dns, fns in os.walk(root):
        try:
            os.chmod(dp, 0o755)
        except OSError:
            pass
        for fn in fns:
            p = Path(dp) / fn
            if not p.is_symlink():
                try:
                    os.chmod(p, 0o644)
                except OSError:
                    pass


def run_sentinel(chain: str, tag: str, *, timeout_s: int = 3600,
                 only: str = "") -> "dict[str, Any]":
    work = prepare_workspace(chain)
    _relax_perms(work)
    logs_dir = work / "logs"
    logs_dir.mkdir(exist_ok=True)
    out_log = rsi_s2d1_sentinel_dir() / chain / "runs" / f"{tag}.log"
    out_log.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    if chain == "maniskill_closedloop":
        env["PYTHONPATH"] = os.pathsep.join([
            str(work / "deps"), str(work), env.get("PYTHONPATH", "")]).strip(os.pathsep)
        icd_json = Path(LAVAPIPE_DIR) / "icd" / "lvp.json"
        libdir = Path(LAVAPIPE_DIR) / "root" / "usr" / "lib" / "x86_64-linux-gnu"
        if icd_json.is_file() and libdir.is_dir():
            env["VK_ICD_FILENAMES"] = str(icd_json)
            env["LD_LIBRARY_PATH"] = os.pathsep.join(
                [str(libdir), env.get("LD_LIBRARY_PATH", "")]).strip(os.pathsep)
        else:
            env["VK_ICD_FILENAMES"] = VK_ICD
        env["MUJOCO_GL"] = "egl"
        cmd = [SENTINEL_PYTHON, "scripts/run_batch.py", "--tag", tag,
               "--n", "20", "--seed0", str(S.SENTINEL_CHAINS[chain]["seed"]),
               "--driver", "vla_residual",
               "--model-path", str(work / "models/openvla-libero-spatial"),
               "--device", "cuda:0"]
        result_file = work / "runs" / tag / "batch_summary.json"
    else:
        env["PYTHONPATH"] = os.pathsep.join([
            str(work / "deps"), str(work / "scripts"), str(work),
            ROBOSUITE_SRC, S.LIBERO_TOUR, env.get("PYTHONPATH", "")]).strip(os.pathsep)
        env["MUJOCO_GL"] = "egl"
        env["PYOPENGL_PLATFORM"] = "egl"
        cmd = [SENTINEL_PYTHON, "scripts/batch_run.py", "--tag", tag,
               "--n", "20", "--scene-seed", str(S.SENTINEL_CHAINS[chain]["seed"]),
               "--model-dir", S.LIBERO_MODEL_PATH]
        result_file = logs_dir / f"{tag}_results.json"
    if only and chain != "maniskill_closedloop":
        cmd += ["--only", only]
    started = utc_now_iso_z()
    t0 = time.time()
    merged_raw = None
    if chain == "mujoco_closedloop" and not only:
        # 2 路并行（--only 偶/奇场景各 10 个；每路独立 tag，合并结果）
        evens = ",".join(str(i) for i in range(0, 20, 2))
        odds = ",".join(str(i) for i in range(1, 20, 2))
        procs = []
        with open(out_log, "wb") as fh:
            for sub, only_arg in (("c0", evens), ("c1", odds)):
                sub_cmd = list(cmd)
                ti = sub_cmd.index("--tag")
                sub_cmd[ti + 1] = f"{tag}_{sub}"
                sub_cmd += ["--only", only_arg]
                procs.append(subprocess.Popen(sub_cmd, cwd=str(work), env=env,
                                              stdout=fh, stderr=subprocess.STDOUT))
            rcs = []
            deadline = time.time() + timeout_s
            for pr in procs:
                try:
                    rcs.append(pr.wait(timeout=max(1.0, deadline - time.time())))
                except subprocess.TimeoutExpired:
                    pr.kill()
                    rcs.append(124)
        rc = 0 if all(r == 0 for r in rcs) else (rcs[0] if rcs[0] != 0 else rcs[1])
        if rc == 0:
            scenes_all = []
            for sub in ("c0", "c1"):
                p = logs_dir / f"{tag}_{sub}_results.json"
                if p.is_file():
                    d = json.loads(p.read_text(encoding="utf-8"))
                    scenes_all.extend(d.get("scenes") or [])
            scenes_all.sort(key=lambda x: str(x.get("scene_id")))
            path = logs_dir / f"{tag}_results.json"
            path.write_text(json.dumps({
                "n": len(scenes_all),
                "successes": sum(1 for x in scenes_all if x.get("success")),
                "scenes": scenes_all}, ensure_ascii=False), encoding="utf-8")
            result_file = path
    else:
        with open(out_log, "wb") as fh:
            proc = subprocess.Popen(cmd, cwd=str(work), env=env, stdout=fh,
                                    stderr=subprocess.STDOUT)
            try:
                rc = proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = 124
    wall = round(time.time() - t0, 2)
    res: "dict[str, Any]" = {
        "schema": "simpraxis.rsi_s2d1.sentinel_run.v1",
        "chain": chain, "tag": tag, "started_iso": started,
        "finished_iso": utc_now_iso_z(), "wall_s": wall, "rc": rc,
        "cmd": cmd, "log": str(out_log),
        "workspace_tree_sha256": _sha_tree(work / "scripts"),
        "baseline_protocol": {"seed": S.SENTINEL_CHAINS[chain]["seed"], "n": 20},
        "note": cfg_note(chain),
    }
    if rc == 0 and result_file.is_file():
        raw = json.loads(result_file.read_text(encoding="utf-8"))
        if chain == "maniskill_closedloop":
            res["successes"] = int(raw.get("successes", 0))
            res["n"] = int(raw.get("n_scenes", raw.get("n", 20)))
            res["rate"] = float(raw.get("rate", 0.0))
            res["per_scene"] = [
                {"scene_id": p.get("scene_id"), "success": bool(p.get("success"))}
                for p in (raw.get("per_scene") or raw.get("scenes") or [])]
        else:
            scenes = raw.get("scenes") or []
            res["n"] = int(raw.get("n", len(scenes)))
            res["successes"] = int(raw.get("successes", sum(
                1 for s in scenes if s.get("success"))))
            res["rate"] = round(res["successes"] / max(1, res["n"]), 6)
            res["per_scene"] = [
                {"scene_id": s.get("scene_id"), "success": bool(s.get("success"))}
                for s in scenes]
        res["result_file"] = str(result_file)
    else:
        res["error"] = f"rc={rc} result_exists={result_file.is_file()}"
    out = rsi_s2d1_sentinel_dir() / chain / "runs" / f"{tag}.json"
    fsutil.atomic_write_text(
        out, json.dumps(res, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return res


def cfg_note(chain: str) -> str:
    return str(S.SENTINEL_CHAINS[chain]["note"])


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2D1 哨兵运行器")
    ap.add_argument("--chain", required=True,
                    choices=tuple(S.SENTINEL_CHAINS))
    ap.add_argument("--tag", required=True)
    ap.add_argument("--timeout-s", type=int, default=3600)
    ap.add_argument("--only", default="")
    args = ap.parse_args(argv)
    res = run_sentinel(args.chain, args.tag, timeout_s=args.timeout_s, only=args.only)
    print(json.dumps({k: res.get(k) for k in (
        "chain", "tag", "rc", "n", "successes", "rate", "wall_s", "error")},
        ensure_ascii=False, indent=2))
    return 0 if res.get("rc") == 0 and not res.get("error") else 3


if __name__ == "__main__":
    sys.exit(main())
