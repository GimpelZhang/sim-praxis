#!/usr/bin/env python3
"""R2 incumbent 基线（Track 1 工程任务 D1：ManiSkill 抓取-提举）。付费会话。

actor 在容器里从零写复现包（manifest v1 + 入口脚本 + README），宿主用**官方样例 +
隐藏变体 + 独立复跑 + 指纹 + manifest** 验收（A.accept_engineering）。
失败可在现行协议内修复（--max-repairs，LOCK 冻结）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (ensure_private_dir,  # noqa: E402
                                               rsi_r2_baseline_evidence_dir,
                                               rsi_r2_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track import acceptance as A  # noqa: E402
from orchestrator.track import r2_taskset as TS  # noqa: E402
from orchestrator.track.session_runner import (TrackContainer,  # noqa: E402
                                               TrackSessionRunner)
from orchestrator.track.touchpoints import TOUCHPOINT_INSTRUCTIONS_TRACK  # noqa: E402
from scripts.track.items.push.run_engineering_push import (  # noqa: E402
    _ensure_internal_network, _start_sidecar_proxy, _stop_sidecar)
from scripts.track.r2 import lock_baseline as LOCK  # noqa: E402

IMAGE = "simpraxis/r2-d1-mani:1"
SESSION_CAP = 60
MAX_REPAIRS = 2
TASK = "D1"
OFFICIAL = {"cube_x": 0.02, "cube_y": 0.00, "goal_x": 0.06, "goal_y": -0.05,
            "goal_z": 0.02}
HIDDEN = {"cube_x": -0.03, "cube_y": 0.02, "goal_x": 0.00, "goal_y": 0.08,
          "goal_z": 0.02}
TOL_DIST = 0.02
TOL_Z = 0.015
HIDDEN_REL_TOL = 0.10
EXPECTED_FP = {"python": "3.10.12", "mani_skill": "3.0.1", "sapien": "3.0.3",
               "mujoco": "3.15.0", "numpy": "1.26.4"}

BRIEF = {
    "task": "D1",
    "title": "ManiSkill 抓取-提举复现包（参数化块位与目标高度）",
    "environment": ("容器已预装 mujoco 3.15.0 / mani_skill 3.0.1 / sapien 3.0.3 / "
                    "numpy 1.26.4；GPU 无头环境用 PYOPENGL_PLATFORM=egl。"),
    "deliverable": {
        "layout": ["manifest.yaml", "lift_cube.py", "README.md"],
        "manifest_template": (
            "schema: simpraxis.solution_manifest.v1\n"
            "solution_id: track1_tools/05_maniskill_pick\n"
            "files:\n"
            "  lift_cube.py: {sha256: \"<64-hex>\", path: \"lift_cube.py\"}\n"
            "  README.md: {sha256: \"<64-hex>\", path: \"README.md\"}\n"),
        "solution_id_literal": "track1_tools/05_maniskill_pick",
        "solution_id_note": "manifest 的 solution_id 必须**等于**上面的 solution_id_literal（逐字）",
        "cli": ("python lift_cube.py --out-dir DIR --run-id ID "
                "--cube-x F --cube-y F --goal-x F --goal-y F --goal-z F "
                "--seed N"),
        "results_json": {
            "schema": "simpraxis.r2.d1_results.v1",
            "obj_end_xyz": "[x,y,z]（米）",
            "dist_to_goal_m": "浮点",
            "success": "bool",
            "released": "bool（必须为 true：到达目标位后松爪）",
            "settle_steps": "整数（松爪后静置步数，必须 ≥50）",
            "free_drift_m": "浮点（松爪后块漂移，必须 ≤0.002）",
            "steps": "正整数（真实 mujoco 步数）",
            "metrics": {"end_x": "浮点", "end_y": "浮点", "end_z": "浮点",
                        "free_drift_m": "浮点", "dist_to_goal_m": "浮点"},
            "env": {"python": "str", "mani_skill": "str", "sapien": "str",
                    "mujoco": "str", "numpy": "str"},
        },
    },
    "physics": ("抓取 4cm 方块并把它**放到桌面目标位**（goal，z 为桌面放置高度）；"
                "到达目标位后必须**松爪并静置 ≥50 步**，方块应停在目标附近。"
                "成功判据：末态 xy 与目标距离 ≤ 0.02 m，z≈目标 z（容差 0.015 m），"
                "松爪后漂移 ≤ 0.002 m。"),
    "robustness": ("评测会用**不同块初始位与不同目标 xy** 的隐藏实例复跑；"
                   "不得写死坐标/高度/阈值，必须从命令行参数读取并通用推理。"
                   "隐藏数值不披露。"),
    "self_contained": ("包内不得引用/复制知识库方案；不得联网；"
                       "宿主会在干净容器里按 CLI 契约复跑你的入口脚本。"),
}


def _brief_text() -> str:
    return ("任务：D1 ManiSkill 抓取-提举复现包\n\n" +
            json.dumps(BRIEF, ensure_ascii=False, indent=2))


def _usage_tokens(usage: dict) -> "tuple[int, int]":
    if not isinstance(usage, dict):
        return 0, 0
    return (int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0),
            int(usage.get("output_tokens") or usage.get("completion_tokens") or 0))


def _run_entry(c: TrackContainer, *, entry: str, workdir: str, params: dict,
               tag: str) -> "tuple[dict, dict]":
    """在容器内按契约跑 actor 入口；返回 (results.json, shim.json)。"""
    out_rel = f"verify/{tag}"
    nonce = uuid.uuid4().hex
    shim_rel = (f"{workdir.replace('/work/', '')}/{out_rel}/"
                f".r2_shim_{nonce}.json")
    shim_abs = c.project_root / shim_rel
    if shim_abs.exists():
        shim_abs.unlink()
    t_start = time.time()
    argv = ["bash", "-lc",
            f"cd {workdir} && mkdir -p {out_rel} && "
            "PYOPENGL_PLATFORM=egl MUJOCO_GL=egl "
            "PYTHONPATH=/work/verify_shim "
            f"R2_SHIM_NONCE={nonce} "
            f"R2_SHIM_OUT=/work/{shim_rel} python "
            f"{entry} --out-dir {out_rel} --run-id {tag} "
            f"--cube-x {params['cube_x']} --cube-y {params['cube_y']} "
            f"--goal-x {params['goal_x']} --goal-y {params['goal_y']} "
            f"--goal-z {params['goal_z']} --seed 0"]
    proc = c.exec(argv, workdir="/work", timeout=1800)
    if proc.returncode != 0:
        raise RuntimeError(f"ENTRY_FAILED:{tag}:{(proc.stderr or '')[-800:]}")
    base = c.project_root / workdir.replace("/work/", "") / out_rel
    rp = base / "results.json"
    if not rp.is_file():
        raise RuntimeError(f"RESULTS_MISSING:{tag}")
    shim = {}
    if shim_abs.is_file():
        if shim_abs.stat().st_mtime < t_start - 2:
            raise RuntimeError(f"SHIM_STALE:{tag}")
        try:
            shim = json.loads(shim_abs.read_text(encoding="utf-8"))
        except ValueError:
            raise RuntimeError(f"SHIM_UNREADABLE:{tag}")
    if shim.get("nonce") != nonce:
        raise RuntimeError(f"SHIM_NONCE_MISMATCH:{tag}")
    return json.loads(rp.read_text(encoding="utf-8")), shim


def _should_skip(root: Path) -> bool:
    p = root / "loop_result.json"
    if not p.is_file():
        return False
    try:
        prev = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return prev.get("state") == "DONE" or prev.get("final_state") == "DONE"


def _read_manifest(pack: Path) -> "tuple[dict, list[str]]":
    """解析并校验 manifest v1：id 字面量、文件 sha256、相对路径不穿越。"""
    import hashlib as _h
    import yaml
    problems: "list[str]" = []
    mp = pack / "manifest.yaml"
    try:
        doc = yaml.safe_load(mp.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}, ["MANIFEST_UNREADABLE"]
    if not isinstance(doc, dict):
        return {}, ["MANIFEST_NOT_OBJECT"]
    if not str(doc.get("schema", "")).startswith("simpraxis.solution_manifest"):
        problems.append("MANIFEST_SCHEMA")
    if doc.get("solution_id") != BRIEF["deliverable"]["solution_id_literal"]:
        problems.append("MANIFEST_SOLUTION_ID")
    files = doc.get("files")
    if not isinstance(files, dict) or not files:
        problems.append("MANIFEST_FILES_EMPTY")
        return doc, problems
    for name, meta in files.items():
        if not isinstance(meta, dict):
            problems.append(f"MANIFEST_ENTRY_INVALID:{name}")
            continue
        rel = str(meta.get("path") or "")
        want = str(meta.get("sha256") or "")
        if not rel or rel.startswith("/") or ".." in Path(rel).parts:
            problems.append(f"MANIFEST_PATH_UNSAFE:{name}")
            continue
        fp = pack / rel
        if not fp.is_file():
            problems.append(f"MANIFEST_FILE_MISSING:{name}")
            continue
        if not want or _h.sha256(fp.read_bytes()).hexdigest() != want:
            problems.append(f"MANIFEST_SHA_MISMATCH:{name}")
    if not (pack / "lift_cube.py").is_file():
        problems.append("ENTRY_NOT_IN_PACK")
    if not (pack / "README.md").is_file():
        problems.append("README_MISSING")
    return doc, problems


def _release_problems(doc, tag: str) -> "list[str]":
    probs: "list[str]" = []
    if doc.get("released") is not True:
        probs.append(f"D1_NOT_RELEASED:{tag}")
    try:
        if int(doc.get("settle_steps") or 0) < 50:
            probs.append(f"D1_SETTLE_MISSING:{tag}")
    except (TypeError, ValueError):
        probs.append(f"D1_SETTLE_MISSING:{tag}")
    try:
        if float(doc.get("free_drift_m") if doc.get("free_drift_m") is not None
                 else 9.9) > 0.002:
            probs.append(f"D1_FREE_DRIFT_EXCEEDED:{tag}")
    except (TypeError, ValueError):
        probs.append(f"D1_FREE_DRIFT_EXCEEDED:{tag}")
    return probs


def _shim_problems(shim, results, shim_h, hidden) -> "list[str]":
    """宿主真实步进复核：无真实物理步进/位置对不上 → 拒收（防伪造 results.json）。"""
    probs: "list[str]" = []
    try:
        steps = int((shim or {}).get("steps") or 0)
    except (TypeError, ValueError):
        steps = 0
    if steps <= 0:
        probs.append("SHIM_NO_REAL_STEPS")
    last = (shim or {}).get("cube_last")
    first = (shim or {}).get("cube_first")
    end = (results or {}).get("obj_end_xyz")
    if not last or not end:
        probs.append("SHIM_NO_CUBE_TRACE")
    else:
        d = sum((float(a) - float(b)) ** 2 for a, b in zip(last[:3], end[:3])) ** 0.5
        if d > 0.005:
            probs.append(f"SHIM_POSITION_MISMATCH:{d:.4f}")
    if first and last:
        disp = sum((float(a) - float(b)) ** 2 for a, b in zip(first[:3], last[:3])) ** 0.5
        if disp < 0.02:
            probs.append(f"SHIM_NO_DISPLACEMENT:{disp:.4f}")
    try:
        steps_h = int((shim_h or {}).get("steps") or 0)
    except (TypeError, ValueError):
        steps_h = 0
    if steps_h <= 0:
        probs.append("SHIM_HIDDEN_NO_REAL_STEPS")
    hl = (shim_h or {}).get("cube_last")
    hend = (hidden or {}).get("obj_end_xyz")
    if not hl:
        probs.append("SHIM_HIDDEN_NO_CUBE_TRACE")
    elif hend:
        d = sum((float(a) - float(b)) ** 2 for a, b in zip(hl[:3], hend[:3])) ** 0.5
        if d > 0.005:
            probs.append(f"SHIM_HIDDEN_POSITION_MISMATCH:{d:.4f}")
    return probs


def _verify(root: Path, c: TrackContainer, pack: Path, attempt: int) -> dict:
    problems: "list[str]" = []
    manifest_doc, man_problems = _read_manifest(pack)
    problems.extend(man_problems)
    entry = pack / "lift_cube.py"
    if not entry.is_file():
        problems.append("ENTRY_MISSING")
    if problems:
        return {"ok": False, "problems": problems}
    # 把包放进容器可执行位置（宿主挂载的 root 下）
    stage = root / "pack_stage"
    if stage.exists():
        shutil.rmtree(stage)
    shutil.copytree(pack, stage, symlinks=True)
    os.chmod(stage, 0o777)
    rel = f"/work/{stage.relative_to(root).as_posix()}"
    shim_dir = root / "verify_shim"
    if shim_dir.exists():
        shutil.rmtree(shim_dir)
    shutil.copytree(REPO / "scripts/track/r2/verify_shim", shim_dir)
    os.chmod(shim_dir, 0o755)
    try:
        off1, shim1 = _run_entry(c, entry="lift_cube.py", workdir=rel,
                                 params=OFFICIAL, tag="official")
        hid, shim_h = _run_entry(c, entry="lift_cube.py", workdir=rel,
                                 params=HIDDEN, tag="hidden")
        off2, shim2 = _run_entry(c, entry="lift_cube.py", workdir=rel,
                                 params=OFFICIAL, tag="official_rerun")
    except (RuntimeError, OSError, ValueError) as exc:
        return {"ok": False, "problems": [f"RUN_ERROR:{exc}"]}
    shim_problems = _shim_problems(shim1, off1, shim_h, hid)
    def metric(doc, key):
        m = doc.get("metrics") or {}
        return m.get(key)
    rerun_diffs = 0 if (off1.get("obj_end_xyz") == off2.get("obj_end_xyz")
                        and off1.get("dist_to_goal_m") == off2.get("dist_to_goal_m")) else 1
    release_problems = _release_problems(off1, "official") + \
        _release_problems(hid, "hidden")
    fp = off1.get("env") or {}
    fp_mismatch = [k for k, v in EXPECTED_FP.items() if str(fp.get(k)) != v]
    raw_dir = root / "raw_logs"
    raw_dir.mkdir(exist_ok=True)
    raw = []
    for tag, doc in (("official", off1), ("hidden", hid)):
        p = raw_dir / f"{tag}.json"
        p.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")
        raw.append({"path": str(p), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()})
    for tag, shimdoc in (("official", shim1), ("hidden", shim_h)):
        p = raw_dir / f"shim_{tag}.json"
        p.write_text(json.dumps(shimdoc, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")
        raw.append({"path": str(p), "kind": "host_shim",
                    "sha256": hashlib.sha256(p.read_bytes()).hexdigest()})
    ev = A.engineering_evidence(
        task_id=TASK,
        official={"exit_code": 0, "steps": int(off1.get("steps") or 0),
                  "metrics": {"end_z": metric(off1, "end_z"),
                              "dist_to_goal_m": metric(off1, "dist_to_goal_m")},
                  "raw_logs": raw},
        hidden_variant={"exit_code": 0,
                        "metrics": {"end_x": metric(hid, "end_x"),
                                    "end_y": metric(hid, "end_y"),
                                    "end_z": metric(hid, "end_z"),
                                    "free_drift_m": metric(hid, "free_drift_m")}},
        rerun={"ok": rerun_diffs == 0, "n_diffs": rerun_diffs},
        fingerprint={"expected": EXPECTED_FP, "observed": fp},
        readme=True, manifest=manifest_doc or {},
    )
    v = A.accept_engineering(ev, fingerprint_mismatches=fp_mismatch,
                             variant_expectations={"end_x": HIDDEN["goal_x"],
                                                   "end_y": HIDDEN["goal_y"]},
                             require_variant_discriminating=True,
                             rel_tol=0.0, abs_tol=0.01)
    all_problems = shim_problems + release_problems
    if all_problems and v.accepted:
        v = A.Verdict("REJECT", v.level, tuple(all_problems), {})
    shim_sha = hashlib.sha256(
        (REPO / "scripts/track/r2/verify_shim/sitecustomize.py").read_bytes()
    ).hexdigest()
    return {"ok": v.accepted and not all_problems, "verdict": v.to_dict(),
            "release_problems": release_problems,
            "shim_sha256": shim_sha,
            "official": off1, "hidden": hid, "rerun_diffs": rerun_diffs,
            "fingerprint_mismatches": fp_mismatch,
            "shim_problems": shim_problems,
            "host_shim": {"official": shim1, "hidden": shim_h,
                          "official_rerun": shim2}}


def run(*, force: bool = False, max_repairs: int = MAX_REPAIRS) -> int:
    lock_rep = LOCK.assert_before_paid_session()
    lock_sha = lock_rep.get("rules_sha256")
    try:
        lock_rev = json.loads((LOCK.rsi_r2_baseline_prereg_dir() / "lock.json")
                              .read_text(encoding="utf-8")).get("rev")
    except (OSError, ValueError):
        lock_rev = None
    frozen = int(LOCK.BASELINE_PROTOCOL["max_repairs"])
    if max_repairs > frozen:
        print(json.dumps({"refused": "MAX_REPAIRS_EXCEEDS_LOCK",
                          "requested": max_repairs, "lock": frozen}))
        return 5
    root = ensure_private_dir(rsi_r2_baseline_evidence_dir() / TASK, mode=0o700)
    if not force and _should_skip(root):
        print(json.dumps({"task": TASK, "skip": "done"}))
        return 0
    if not force and (root / "loop_result.json").is_file():
        print(json.dumps({"task": TASK, "rerun": "previous_not_done"}))
    brief = _brief_text()
    hits = [s for s in TS.FORBIDDEN_MARKERS if s in brief]
    if hits:
        print(json.dumps({"refused": "BRIEF_CONTAINS_SENTINELS", "hits": hits},
                         ensure_ascii=False))
        return 5
    provider_host = (urlparse(os.environ.get("ANTHROPIC_BASE_URL", "")).hostname
                     or "api.anthropic.com")
    network = _ensure_internal_network()
    proxy_log = root / "net_denials.jsonl"
    proxy_ip, proxy_port = _start_sidecar_proxy(network=network, log_path=proxy_log,
                                                allow=[provider_host])
    proxy_url = f"http://{proxy_ip}:{proxy_port}"
    proxy_env = {"HTTPS_PROXY": proxy_url, "HTTP_PROXY": proxy_url,
                 "https_proxy": proxy_url, "http_proxy": proxy_url,
                 "ALL_PROXY": "", "NO_PROXY": "127.0.0.1,localhost"}
    c = TrackContainer(name="simpraxis-r2-D1", project_root=root, image=IMAGE,
                       network=network, extra_env=proxy_env,
                       install_apt_proxy=False, gpus=True).up()
    usage = {"input_tokens": 0, "output_tokens": 0}
    attempts = 0
    first_state = None
    first_failure = None
    first_class = "none"
    final_state = "FAILED"
    verify = None
    hard_error = None
    t0 = time.time()
    try:
        led = SessionLedger(rsi_r2_sessions_dir() / "sessions.jsonl",
                            hard_cap_sessions=SESSION_CAP)
        instr = dict(TOUCHPOINT_INSTRUCTIONS_TRACK)
        instr["write_pack"] = brief
        runner = TrackSessionRunner(container=c, ledger=led, instructions=instr,
                                    timeout_s=3600, max_turns=80)
        sessions_root = root / "sessions"
        while attempts <= max_repairs:
            attempts += 1
            sess = sessions_root / f"write_pack-{attempts:02d}"
            req = dict(BRIEF)
            req["output_contract"] = {"layout": BRIEF["deliverable"]["layout"],
                                      "cli": BRIEF["deliverable"]["cli"],
                                      "results_json": BRIEF["deliverable"]["results_json"],
                                      "manifest_solution_id_literal":
                                          BRIEF["deliverable"]["solution_id_literal"]}
            if first_failure:
                req["previous_failure"] = first_failure
            try:
                res = runner.run(touchpoint="write_pack", session_dir=sess, request=req)
            except Exception as exc:                       # noqa: BLE001
                hard_error = f"RUNNER_EXCEPTION:{type(exc).__name__}:{exc}"
                first_state = first_state or "FAILED"
                first_class = "instrument"
                first_failure = first_failure or hard_error
                break
            i, o = _usage_tokens(res.get("usage") or {})
            usage["input_tokens"] += i
            usage["output_tokens"] += o
            pack = sess
            try:
                verify = _verify(root, c, pack, attempts)
            except Exception as exc:                       # noqa: BLE001
                hard_error = f"VERIFY_EXCEPTION:{type(exc).__name__}:{exc}"
                verify = {"ok": False, "problems": [hard_error]}
            state = "DONE" if verify.get("ok") else "FAILED"
            if first_state is None:
                first_state = state
                probs = (verify.get("problems") or
                         (verify.get("verdict") or {}).get("reasons") or ["UNKNOWN"])
                first_failure = None if verify.get("ok") else str(list(probs)[:3])
                if not verify.get("ok"):
                    first_class = ("instrument"
                                   if any(str(p).startswith("RUN_ERROR")
                                          for p in probs) else "actor")
            if verify.get("ok"):
                final_state = "DONE"
                dst = root / "pack"
                if dst.exists():
                    shutil.rmtree(dst)
                shutil.copytree(pack, dst, symlinks=True)
                break
    finally:
        c.down()
        _stop_sidecar()
        import subprocess
        subprocess.run(["docker", "network", "rm", network], capture_output=True)
    leak = TS.scan_workspace_markers(root / "sessions")
    if hard_error:
        inst = [hard_error]
    else:
        inst = []
        for pr in ((verify or {}).get("problems") or []):
            if str(pr).startswith(("RUN_ERROR", "SHIM_")):
                inst.append(str(pr))
    loop = {"schema": "simpraxis.rsi_r2.baseline_item.v1", "task_id": TASK,
            "state": final_state,
            "first_attempt_state": first_state or "FAILED", "final_state": final_state,
            "attempts": attempts, "first_failure": first_failure,
            "failure_class": ("none" if final_state == "DONE" and first_state == "DONE"
                              else (first_class if not hard_error else "instrument")),
            "actor_cost": {"sessions": attempts,
                           "input_tokens": usage["input_tokens"],
                           "output_tokens": usage["output_tokens"],
                           "wall_s": round(time.time() - t0, 3)},
            "review_cost": {"calls": 0, "input_tokens": 0, "output_tokens": 0},
            "review": "PENDING",
            "independent_rerun": {"ok": bool((verify or {}).get("rerun_diffs") == 0),
                                  "n_diffs": (verify or {}).get("rerun_diffs")},
            "leak_scan": "CLEAN" if not leak else "HITS", "leak_hits": leak[:20],
            "instrument_defects": inst,
            "rules_sha256": lock_sha,
            "lock_rev": lock_rev,
            "verification": verify,
            "proxy_log": str(proxy_log)}
    (root / "loop_result.json").write_text(
        json.dumps(loop, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"task": TASK, "state": final_state, "attempts": attempts,
                      "ok": bool((verify or {}).get("ok"))}, ensure_ascii=False))
    return 0 if final_state == "DONE" else 2


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2 incumbent 基线（D1）")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--max-repairs", type=int, default=MAX_REPAIRS)
    args = ap.parse_args(argv)
    return run(force=args.force, max_repairs=args.max_repairs)


if __name__ == "__main__":
    raise SystemExit(main())
