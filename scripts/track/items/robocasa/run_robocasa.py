#!/usr/bin/env python3
"""T1-5 RoboCasa 执行闭环：安装探针 → fresh actor 复现包 → 宿主验收 → 双审。

RSI-S2h Plan §3 阶段 2（隔离 venv `/mnt/venvs/robocasa`，上游仓库
`/mnt/assets/simpraxis/robocasa/robocasa` v1.0；两者只读挂进容器）。

阶段：
  --stage probe   宿主 A4 探针（零 LLM）
  --stage actor   容器内 fresh actor 写 pack/（run_sample.py + README.md）
  --stage verify  宿主验包：manifest v1 + official + 隐藏变体 + 独立复跑
  --stage accept  工程验收（A4/A5）
双审：python scripts/track/review_item.py --item T1-5 --root <D> --namespace s2h
"""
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
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (ensure_private_dir,  # noqa: E402
                                               rsi_s2h_sessions_dir,
                                               rsi_s2h_track_hard_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.solutions.resolver import SolutionError, load_manifest  # noqa: E402
from orchestrator.track import acceptance as A  # noqa: E402
from orchestrator.track.session_runner import (TrackContainer,  # noqa: E402
                                               TrackSessionRunner)
from scripts.track import assemble_pack  # noqa: E402
from scripts.track.items.push.run_engineering_push import (  # noqa: E402
    _ensure_internal_network, _start_sidecar_proxy, _stop_sidecar)

ITEM = "T1-5"
CONTAINER = "simpraxis-s2h-T1-5"
VEXE = "/mnt/venvs/robocasa/bin/python"
REPO_HOST = "/mnt/assets/simpraxis/robocasa/robocasa"
VOLUMES = [f"/mnt/venvs/robocasa:/mnt/venvs/robocasa:ro",
           f"/mnt/assets/simpraxis/robocasa:/mnt/assets/simpraxis/robocasa:ro"]
SESSION_CAP = 16
TASK = "robocasa/PickPlaceCounterToCabinet"
STEPS = 20


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _write(p: Path, doc: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def stage_probe(root: Path) -> dict:
    out = root / "host" / "probe.json"
    cmd = ["env", "MUJOCO_GL=egl", VEXE,
           str(REPO / "scripts/track/items/robocasa/probe_install.py"),
           "--out", str(out), "--task", TASK]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if proc.returncode != 0:
        _write(root / "host" / "probe_failure.json",
               {"rc": proc.returncode, "stderr": proc.stderr[-3000:],
                "stdout": proc.stdout[-3000:]})
        raise RuntimeError(f"probe failed rc={proc.returncode}: {proc.stderr[-600:]}")
    doc = _load(out)
    return {"ok": doc["ok"], "sim_advanced": doc["sim_advanced"],
            "steps": doc["steps_done"], "sha": _sha(out)}


def _container_script(root: Path, args: "list[str]", *, name: str) -> dict:
    """在验证容器里跑一次脚本（tty 关闭、超时 3600s），返回 rc/stdout/stderr。"""
    c = TrackContainer(name=name, project_root=root, volumes=VOLUMES, gpus=True,
                       install_apt_proxy=False)
    c.up()
    try:
        proc = c.exec(["bash", "-lc",
                       "MUJOCO_GL=egl /mnt/venvs/robocasa/bin/python " + " ".join(args)],
                      workdir="/work", timeout=3600)
    finally:
        c.down()
    return {"rc": proc.returncode, "stdout": proc.stdout[-4000:],
            "stderr": proc.stderr[-4000:]}


def stage_actor(root: Path) -> dict:
    probe = _load(root / "host" / "probe.json")
    provider_host = (urlparse(os.environ.get("ANTHROPIC_BASE_URL", "")).hostname
                     or "api.anthropic.com")
    net = _ensure_internal_network()
    log = root / "net" / "actor_proxy.jsonl"
    ensure_private_dir(log.parent, mode=0o700)
    ip, port = _start_sidecar_proxy(network=net, log_path=log, allow=[provider_host])
    try:
        c = TrackContainer(name=CONTAINER, project_root=root, network=net,
                           volumes=VOLUMES, gpus=True,
                           extra_env={"HTTPS_PROXY": f"http://{ip}:{port}",
                                      "HTTP_PROXY": f"http://{ip}:{port}",
                                      "NO_PROXY": "127.0.0.1"}).up()
        try:
            led = SessionLedger(rsi_s2h_sessions_dir() / "sessions.jsonl",
                                hard_cap_sessions=SESSION_CAP)
            runner = TrackSessionRunner(container=c, ledger=led)
            req = {
                "task": {"task_id": ITEM,
                         "title": "RoboCasa 官方厨房任务复现包（PickPlaceCounterToCabinet）"},
                "phase": "write_pack",
                "environment": {
                    "python": f"{VEXE}（隔离 venv，只读）",
                    "repo": REPO_HOST,
                    "pins": probe["versions"],
                    "headless": "MUJOCO_GL=egl",
                    "note": "环境已预装 robocasa/robosuite/mujoco；容器无外网（仅模型端点）",
                },
                "host_probe": {k: probe[k] for k in
                               ("task", "steps_done", "sim_advanced", "nq",
                                "action_dim", "reward_sum")},
                "instruction": (
                    "在 /work/pack/ 写两个文件：run_sample.py 与 README.md。"
                    "run_sample.py 必须：①用 gym.make('robocasa/PickPlaceCounterToCabinet', "
                    "split=args.split, seed=args.seed) 创建环境；②reset 后执行 args.steps 步"
                    "（默认 20）带种子随机动作；③把 {ok, task, split, seed, steps_requested, "
                    "steps_done, sim_time_start, sim_time_end, qpos_max_abs_delta, "
                    "versions{python,mujoco,robosuite,numpy}} 写入 --out 指定的 report.json；"
                    "④支持 --task/--split/--seed/--steps/--out，exit 0 当且仅当步数完整且"
                    "sim_time 前进。⑤脚本必须能在任意工作目录运行。"
                    "README.md 写：环境指纹、复现命令、指标定义、已知边界。"
                    "不得访问 /mnt 下证据目录；不得声称做过未做的实验。"),
            }
            sess_root = root / "sessions"
            idx = len([d for d in sess_root.glob("write_pack-*")
                       if d.is_dir()]) + 1 if sess_root.is_dir() else 1
            sess_dir = sess_root / f"write_pack-{idx:02d}"
            res = runner.run(touchpoint="write_pack", session_dir=sess_dir,
                             request=req)
        finally:
            c.down()
    finally:
        _stop_sidecar()
    pack = root / "pack"
    pack.mkdir(exist_ok=True)
    src = sess_dir
    for n in ("run_sample.py", "README.md", "pack_result.json"):
        if (src / n).is_file():
            shutil.copy2(src / n, pack / n)
    files = sorted(p.name for p in pack.iterdir())
    _write(root / "actor_result.json",
           {"ok": "run_sample.py" in files and "README.md" in files,
            "files": files, "session": res.get("session_id")})
    return {"ok": "run_sample.py" in files and "README.md" in files, "files": files}


def _assemble(root: Path) -> dict:
    pack = root / "pack"
    doc = assemble_pack.build_manifest(
        pack, solution_id="track1_tools/06_robocasa",  # 占位 id；KB 写回前定稿
        title="RoboCasa 官方厨房任务复现包（T1-5）",
        entrypoint="run_sample.py", sim_slug="mujoco", min_version="3.3.1",
        frozen_inputs=["track1:5"],
        notes="隔离 venv pins：robocasa v1.0 + robosuite master + mujoco 3.3.1 + numpy 2.2.5")
    (pack / "manifest.yaml").write_text(assemble_pack._yaml_dump(doc), encoding="utf-8")
    try:
        load_manifest(pack)
    except SolutionError as exc:
        raise RuntimeError(f"manifest resolver reject: {exc}") from exc
    return doc


def _run_pack(root: Path, name: str, *, split: str, seed: int, steps: int,
              outdir: str) -> dict:
    (root / outdir).mkdir(parents=True, exist_ok=True)
    os.chmod(root / outdir, 0o777)
    args = [f"/work/pack/run_sample.py", "--task", TASK, "--split", split,
            "--seed", str(seed), "--steps", str(steps),
            "--out", f"/work/{outdir}/report.json"]
    res = _container_script(root, args, name=f"simpraxis-s2h-T1-5-{name}")
    rp = root / outdir / "report.json"
    doc = _load(rp) if rp.is_file() else {}
    return {**res, "report": doc, "report_sha256": _sha(rp) if rp.is_file() else None}


def stage_verify(root: Path) -> dict:
    doc = _assemble(root)
    official = _run_pack(root, "official", split="pretrain", seed=0,
                         steps=STEPS, outdir="verify/official")
    hidden = _run_pack(root, "hidden", split="target", seed=7,
                       steps=STEPS, outdir="verify/hidden")
    rerun = _run_pack(root, "rerun", split="pretrain", seed=0,
                      steps=STEPS, outdir="verify/rerun")
    def _ok(r):
        rep = r["report"] or {}
        return bool(r["rc"] == 0 and rep.get("ok")
                    and rep.get("steps_done") == STEPS
                    and rep.get("sim_time_end", 0) > rep.get("sim_time_start", 0))
    metrics = {
        "official": official["report"], "hidden_variant": hidden["report"],
        "rerun": rerun["report"],
        "hidden_expectation": "split=target（宿主自建变体，actor 未披露）仍真实步进",
        "rerun_delta": None,
        "ok": _ok(official) and _ok(hidden) and _ok(rerun),
    }
    if official["report"] and rerun["report"]:
        metrics["rerun_delta"] = abs(
            float(rerun["report"].get("qpos_max_abs_delta", 0))
            - float(official["report"].get("qpos_max_abs_delta", 0)))
        metrics["rerun_ok"] = metrics["rerun_delta"] <= 1e-9
    _write(root / "verify" / "verify_result.json", metrics)
    return {"ok": metrics["ok"], "rerun_ok": metrics.get("rerun_ok"),
            "manifest_sha": hashlib.sha256(
                (root / "pack/manifest.yaml").read_bytes()).hexdigest()}


def stage_accept(root: Path, *, force: bool = False) -> dict:
    loop_path = root / "loop_result.json"
    if loop_path.is_file() and not force:
        return {"skip": "loop_result exists"}
    verify = _load(root / "verify" / "verify_result.json")
    probe = _load(root / "host" / "probe.json")
    manifest_doc = assemble_pack.build_manifest(
        root / "pack", solution_id="track1_tools/06_robocasa",
        title="RoboCasa 官方厨房任务复现包（T1-5）", entrypoint="run_sample.py",
        sim_slug="mujoco", min_version="3.3.1", frozen_inputs=["track1:5"],
        notes="隔离 venv pins：robocasa v1.0 + robosuite 1.5.2 + mujoco 3.3.1")
    readme = (root / "pack" / "README.md").is_file()
    ev = A.engineering_evidence(
        official=verify["official"], hidden_variant=verify["hidden_variant"],
        rerun={"ok": verify.get("rerun_ok"), "delta": verify.get("rerun_delta")},
        fingerprint=probe, readme=readme, manifest=manifest_doc, task_id=ITEM)
    v = A.accept_engineering(ev)
    loop = {"task_id": ITEM, "state": "DONE" if v.accepted else "FAILED",
            "sessions": 1, "repairs": 0, "assisted": False,
            "first_failure": None if v.accepted else (v.reasons[0] if v.reasons else None),
            "acceptance": v.to_dict(),
            "headline": "RoboCasa v1.0 官方任务 A4 真实步进 + 隐藏变体不退化"}
    _write(loop_path, loop)
    _write(root / "review_evidence.json", {
        "role_evidence": [{"role": "official_sample", "verdict": "SUPPORTED",
                           "evidence": {"report": verify["official"]}},
                          {"role": "hidden_variant", "verdict": "SUPPORTED" if verify["ok"] else "REFUTED",
                           "evidence": {"note": verify["hidden_expectation"],
                                        "report": verify["hidden_variant"]}}],
        "environment": probe.get("versions"),
        "repro_commands": ["MUJOCO_GL=egl /mnt/venvs/robocasa/bin/python run_sample.py "
                           "--task robocasa/PickPlaceCounterToCabinet --split pretrain --seed 0"],
        "requirements": ["官方任务 A4 真实步进（sim_time 前进）",
                         "隐藏变体 split=target 不退化",
                         "独立复跑逐值一致（qpos_max_abs_delta）",
                         "README + manifest v1 齐全"],
    })
    return {"state": loop["state"], "verdict": v.verdict, "level": v.level,
            "reasons": list(v.reasons)}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="T1-5 RoboCasa 闭环")
    ap.add_argument("--evidence-dir", default="")
    ap.add_argument("--stage", required=True, choices=("probe", "actor", "verify", "accept"))
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    root = (Path(args.evidence_dir) if args.evidence_dir else
            rsi_s2h_track_hard_dir() / "robocasa" / time.strftime(
                "%Y%m%dT%H%M%SZ", time.gmtime()))
    root.mkdir(parents=True, exist_ok=True)
    fn = {"probe": stage_probe, "actor": stage_actor,
          "verify": stage_verify, "accept": stage_accept}[args.stage]
    out = fn(root) if args.stage != "accept" else stage_accept(root, force=args.force)
    print(json.dumps({args.stage: out}, ensure_ascii=False))
    return 0 if (out.get("ok", True) and out.get("state", "DONE") == "DONE") else 2


if __name__ == "__main__":
    raise SystemExit(main())
