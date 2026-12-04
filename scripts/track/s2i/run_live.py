#!/usr/bin/env python3
"""S2i 付费基线执行器（Phase 3）。载体：内部网+侧车隔离 + stream-json 成本 + 熔断。

流程（每 D'' 任务）：
1. fresh 容器挂 ``--internal`` 网；apt/pip 经侧车出口过滤代理（放公网/拒私网）；
2. actor 会话（TrackSessionRunner, output_format=stream-json）执行工程任务：装 mujoco →
   自建场景 solution.py（CLI 接 --out-dir + 任务参数）→ 跑出 telemetry.json → 写 README；
3. 宿主验收（harness.accept 三关）：跑 actor solution.py official → vs 参照；variant →
   vs 参照变体；同参数复跑 → 确定性；
4. 不通过且 repairs<2 → 诊断修复会话；记录 sessions / tokens（成本轴）/ first_attempt。
熔断：单任务 stall（rc∈{124,137,143}）连 3 → BLOCKED_SUPPLIER；≥2 任务停滞 → 停基线。

``--smoke``（零付费）：只验证**昂贵管线**——容器起在内部网→经侧车 pip 装 mujoco→宿主在
容器内跑 ref_physics→解析；不发起 actor 会话、不计费。LOCK 未双签时 ``--task`` 拒绝。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (ensure_private_dir,  # noqa: E402
                                               rsi_s2i_baseline_evidence_dir,
                                               rsi_s2i_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track.session_runner import (TrackContainer,  # noqa: E402
                                              TrackSessionRunner)
from scripts.track.s2i import dset, eng_net, harness  # noqa: E402
from scripts.track.s2i import lock_s2i as LOCK  # noqa: E402
from orchestrator.track import s2i_admission as ADM  # noqa: E402

REF_GEN = REPO / "scripts/track/s2i/items/ref_physics.py"

STALL_RC = {124, 137, 143}
MAX_REPAIRS = 2
SESSION_CAP = 260

BRIEF = """任务：你是 MuJoCo 工程复现的执行者（fresh 会话）。在**任务容器**内完成：
1. 安装：`pip install mujoco==3.15.0 numpy==1.26.4`（经环境代理，可用）；记录到 artifacts/install_log.txt。
2. 自建场景：按题面物理写 `solution.py`，命令行接 `--out-dir <dir>` 及参数 {params}，
   模拟并输出**恰好一行 JSON**到 stdout（含键 {metric} 与 params），并写 <out-dir>/telemetry.json（同内容）。
3. 物理规格：{objective}
   参照/机制（设计原文）：{reference_derivation}
   难度机制（设计原文）：{difficulty_increment}
   变体说明：{variant}
4. 写 README.md（安装/运行/产物）。不得联网抄现成方案，只能查 MuJoCo 官方文档。
不要写 KB、不要 push。response.json 写 {{"ok": true|false, "entry": "solution.py", "notes": "..."}}。
"""


def _brief(task: dict) -> str:
    # 投递保真：把 d_set 设计者明写的机制（reference_derivation / difficulty_increment）
    # **原文透传**给 actor（此前只渲染 objective，丢弃机制描述 → E5 靠参数名猜机制而失败）。
    # 透传不等于加戏：只搬 d_set 字段原文，不自行扩写。
    keys = sorted(task["official_params"].keys())
    params = " ".join(f"--{k.replace('_','-')} <v>" for k in keys)
    return BRIEF.format(params=params or "(无)", metric=task["metric"],
                        objective=task["objective"],
                        reference_derivation=task.get("reference_derivation", "(无)"),
                        difficulty_increment=task.get("difficulty_increment", "(无)"),
                        variant="宿主会用不同参数值重跑你的 solution.py，须自行处理参数、不得写死")


def _install_apt_proxy(container: str, proxy: str) -> None:
    conf = (f'Acquire::http::Proxy "{proxy}";\nAcquire::https::Proxy "{proxy}";\n')
    subprocess.run(["docker", "exec", "-i", container, "bash", "-lc",
                    "sudo tee /etc/apt/apt.conf.d/99s2i >/dev/null"],
                   input=conf, text=True, capture_output=True)


def _host_run(container: str, session_dir: Path, params: dict) -> "dict | None":
    """宿主在容器内跑 actor 的 solution.py（给定时参数），解析 telemetry.json。"""
    rel = session_dir.resolve().relative_to(container_root(container).resolve()).as_posix() \
        if False else None
    # 会话目录已挂进 /work（TrackContainer project_root=workroot）。用容器内路径。
    entry = "/work/" + session_dir.relative_to(_WORKROOT[0]).as_posix() + "/solution.py"
    out = "/work/" + session_dir.relative_to(_WORKROOT[0]).as_posix() + "/host_out"
    argv = ["docker", "exec", container, "python3", entry, "--out-dir", out]
    for k, v in params.items():
        argv += [f"--{k.replace('_','-')}", str(v)]
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=600)
    tel = session_dir / "host_out" / "telemetry.json"
    if tel.is_file():
        try:
            return json.loads(tel.read_text(encoding="utf-8"))
        except ValueError:
            return None
    # 退回 stdout 末行 JSON
    for line in reversed((proc.stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return None


_WORKROOT: "list[Path]" = [Path(".")]


def container_root(_c: str) -> Path:  # 占位（未用）
    return _WORKROOT[0]


def run_task(task: dict, *, dry_host: bool = False) -> dict:
    tid = task["id"]
    root = ensure_private_dir(rsi_s2i_baseline_evidence_dir() / tid, mode=0o700)
    iso = eng_net.start_egress_isolation(root / "net")
    proxy = f"http://{iso['ip']}:{iso['port']}"
    _WORKROOT[0] = root
    led = SessionLedger(rsi_s2i_sessions_dir() / "sessions.jsonl", hard_cap_sessions=SESSION_CAP)
    res = {"task": tid, "kind": task["kind"], "sessions": 0, "tokens": 0,
           "stalls": 0, "repairs": 0, "first_attempt_accepted": False,
           "accepted": False, "attempts": []}
    # 准入项③ batch_id 修根：构造处断言（非法即 ValueError，绝不流到落盘）
    res["batch_id"] = ADM.make_batch_id("s2i-baseline", tid)
    # 准入项④ blocked 余量：批次按实呼+每轮 blocked 预留规划
    res["blocked_reserved"] = ADM.plan_blocked_margin(8).blocked_reserved
    stalls = 0
    repairs = 0
    accepted = False
    attempt = 0
    try:
        while True:
            attempt += 1
            cname = f"s2i-{tid.lower()}-a{attempt}"
            c = TrackContainer(name=cname, project_root=root, network=iso["network"],
                               extra_env={"HTTPS_PROXY": proxy, "HTTP_PROXY": proxy,
                                          "NO_PROXY": "127.0.0.1"}).up()
            try:
                _install_apt_proxy(cname, proxy)
                sdir = root / "sessions" / f"attempt-{attempt:02d}"
                runner = TrackSessionRunner(container=c, ledger=led,
                                            timeout_s=1500, max_turns=60,
                                            output_format="stream-json",
                                            instructions={"engineering_build": _brief(task)})
                res["sessions"] += 1
                sres = runner.run(touchpoint="engineering_build", session_dir=sdir,
                                  request={"task_id": task["id"], "kind": task["kind"]})
                usage = sres.get("usage") or {}
                res["tokens"] += int((usage.get("input_tokens") or 0)
                                     + (usage.get("output_tokens") or 0))
                rc = int(sres.get("rc", 0))
                stalled = rc in STALL_RC
                res["attempts"].append({"attempt": attempt, "rc": rc, "stall": stalled,
                                        "tokens": usage})
                if stalled:
                    stalls += 1
                    res["stalls"] = stalls
                    if stalls >= 3:
                        res["state"] = "BLOCKED_SUPPLIER"
                        break
                    continue
                # 宿主验收
                if dry_host:
                    acc = {"accepted": True, "note": "smoke(dry_host)"}
                else:
                    actor_off = _host_run(cname, sdir, task["official_params"])
                    var = _host_run(cname, sdir, task["variant_params"])
                    rer = _host_run(cname, sdir, task["official_params"])
                    if not actor_off or not var or not rer:
                        acc = {"accepted": False, "reason": "HOST_RUN_NO_TELEMETRY"}
                    else:
                        acc = harness.accept(task,
                                             actor_official=float(actor_off[task["metric"]]),
                                             host_variant=float(var[task["metric"]]),
                                             rerun_official=float(rer[task["metric"]]))
                res["attempts"][-1]["accept"] = acc
                if acc.get("accepted"):
                    if attempt == 1:
                        res["first_attempt_accepted"] = True
                    accepted = True
                    break
                if repairs >= MAX_REPAIRS:
                    break
                repairs += 1
                res["repairs"] = repairs
            finally:
                c.down()
        res["accepted"] = accepted
        res["state"] = res.get("state") or ("DONE" if accepted else "FAILED")
    finally:
        eng_net.stop_egress_isolation()
    # 准入项②：参照件 stamp + 读验（生成器受保护）
    ref_doc = ADM.stamp_reference({"task": tid, "metric": task["metric"],
                                   "ref_official": harness._ref(task, task["official_params"]),
                                   "ref_variant": harness._ref(task, task["variant_params"])},
                                  generator_path=REF_GEN, params=task["official_params"])
    (root / "ref_stamped.json").write_text(
        json.dumps(ref_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ADM.verify_reference_stamp(ref_doc, generator_path=REF_GEN)
    # 准入项①：判据写盘守卫——loop_result 的判定值首次锚定，防重跑取优静默翻转
    ADM.write_criteria_guarded(root / "loop_result.json", res,
                               anchor_path=root / ".loop_anchor.json",
                               anchored_keys=("accepted", "first_attempt_accepted", "state"))
    return res


def smoke() -> dict:
    """零付费验证容器管线：起内部网+侧车→容器→pip 装 mujoco→宿主容器内跑 ref_physics。"""
    root = ensure_private_dir(rsi_s2i_baseline_evidence_dir() / "_smoke", mode=0o700)
    os.chmod(root, 0o777)
    iso = eng_net.start_egress_isolation(root / "net")
    proxy = f"http://{iso['ip']}:{iso['port']}"
    out = {"schema": "simpraxis.rsi_s2i.pipeline_smoke.v1"}
    cname = "s2i-smoke"
    try:
        c = TrackContainer(name=cname, project_root=root, network=iso["network"],
                           extra_env={"HTTPS_PROXY": proxy, "HTTP_PROXY": proxy,
                                      "NO_PROXY": "127.0.0.1"}).up()
        try:
            _install_apt_proxy(cname, proxy)
            inst = subprocess.run(["docker", "exec", cname, "bash", "-lc",
                                   "pip install --quiet mujoco==3.15.0 numpy==1.26.4 2>&1 | tail -3"],
                                  capture_output=True, text=True, timeout=600)
            out["pip_rc"] = inst.returncode
            out["pip_tail"] = (inst.stdout or inst.stderr or "")[-200:]
            # 宿主把 ref_physics.py 拷进容器并跑（用 actor 装的 mujoco）
            subprocess.run(["docker", "exec", cname, "mkdir", "-p", "/work/hostref"],
                           capture_output=True)
            subprocess.run(["docker", "cp",
                            str(REPO / "scripts/track/s2i/items/ref_physics.py"),
                            f"{cname}:/work/hostref/ref_physics.py"], capture_output=True)
            run = subprocess.run(["docker", "exec", cname, "python3",
                                  "/work/hostref/ref_physics.py", "--kind", "pendulum",
                                  "--out-dir", "/work/hostref/o"], capture_output=True,
                                 text=True, timeout=300)
            out["ref_rc"] = run.returncode
            try:
                out["ref"] = json.loads((run.stdout or "").strip().splitlines()[-1])
            except (ValueError, IndexError):
                out["ref"] = None
            out["ok"] = bool(inst.returncode == 0 and run.returncode == 0
                             and out["ref"] and abs(out["ref"].get("rel_error", 1)) < 0.02)
        finally:
            c.down()
    finally:
        eng_net.stop_egress_isolation()
    print(json.dumps(out, ensure_ascii=False))
    return out


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2i 付费基线执行器")
    ap.add_argument("--smoke", action="store_true", help="零付费管线验证")
    ap.add_argument("--task", action="append", default=[], help="任务 id（E1..E5）")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args(argv)
    if args.smoke:
        return 0 if smoke().get("ok") else 2
    v = LOCK.verify()
    if not v["ready_for_paid"]:
        print(json.dumps({"refused": "LOCK_NOT_READY", "verify": v}, ensure_ascii=False),
              file=sys.stderr)
        return 3
    ids = dset.DSET_IDS if args.all else tuple(args.task)
    if not ids:
        print("需 --task E1 .. 或 --all", file=sys.stderr)
        return 2
    results = []
    supplier_stall_tasks = 0
    for tid in ids:
        task = dset.get(tid)
        r = run_task(task)
        results.append(r)
        if r.get("state") == "BLOCKED_SUPPLIER":
            supplier_stall_tasks += 1
        if supplier_stall_tasks >= 2:
            print(json.dumps({"stopped": "TWO_TASKS_SUPPLIER_STALL",
                              "done": [x["task"] for x in results]}, ensure_ascii=False))
            break
    print(json.dumps({"results": [{k: r.get(k) for k in
                                   ("task", "state", "sessions", "tokens", "stalls",
                                    "repairs", "first_attempt_accepted", "accepted")}
                                  for r in results]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
