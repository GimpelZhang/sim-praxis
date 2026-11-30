#!/usr/bin/env python3
"""Track 1 首批执行器：T1-3 Gazebo（Gate1 → 容器内 actor → 宿主验收 → Gate2 → 打包）。

用法：
  python scripts/track/run_engineering.py --item T1-3 [--workroot DIR]
                                       [--session-cap 20] [--no-gate1-block]

流程严格按 ``EngineeringLoop``（E0–E5）+ 本脚本提供的宿主侧回调：

* E1 指纹：容器镜像 id + python 版本 + 工具版本（``docker exec``）；
* E2/E3 会话：``TrackSessionRunner``（长驻任务容器内 ``claude -p``）；
* E4 验收：官方样例证据由 actor 产物**复算 sha + 核对 steps 与日志**；
  隐藏变体与独立复跑由**宿主**在容器内跑（actor 看不到）；
* E5 打包：actor 写 ``pack/`` → ``assemble_pack`` 生成 manifest 并复验 → 落
  ``workroot/pack_staged``（**不写 KB、不 push**）。

Gate 卡：payload 由 ``hk.study_gate1_cards`` 同构内容构造，落 ``gates/``；
默认按用户 2026-11-29 总授权自批（记录 operator/授权串），并把卡内容完整落盘——
真实飞书卡未行使的语义在 ``gate_record.json`` 里如实标注。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (rsi_s2e_first_batch_dir,  # noqa: E402
                                               rsi_s2e_sessions_dir)
from orchestrator.hk.study_gate1_cards import build_goal_card  # noqa: E402
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track import acceptance as A  # noqa: E402
from orchestrator.track.engineering_loop import (EngineeringLoop,  # noqa: E402
                                                 TrackTask)
from orchestrator.track.session_runner import (TrackContainer,  # noqa: E402
                                              TrackSessionRunner)
from scripts.track import assemble_pack  # noqa: E402

GAZEBO = {
    "task_id": "T1-3", "slug": "gazebo", "track": 1,
    "title": "Gazebo Harmonic 官方入门样例（无头物理步进 + 块落地位姿）",
    "official_sample": "两体世界：1 kg 立方块自 z=1.0 m 自由下落；gs sim 无头步进 ≥10 s，"
                       "读取 /world/default/pose/info 的块最终位姿与 sim_time。",
    "hidden_variant": "宿主世界：块自 z=2.0 m、1.5 kg、带初倾角，另有 0.2 kg 球；"
                      "宿主比对 box_z_final 与 actor 官方样例在 5% 容差内。",
    "budget_sessions": 20, "max_repairs": 3,
    "evidence_contract": {
        "world": "地面平面 + 边长 0.1 m、质量 1 kg 立方块，初始 z=1.0 m 自由下落；步长 0.001 s，仿真 ≥10 s",
        "metrics_required": ["box_z_final", "box_x_final", "sim_time_s"],
        "expected": "box_z_final ≈ 0.05（0.1 m 立方块落地静止）；世界几何不同即非官方样例",
        "fixed_iterations": 12000,
        "reproducibility": "必须跑到 stats.iterations == 12000 后停止（sim_time≈12.0 s），不得按墙钟定时",
        "report_path": "artifacts/official_sample/report.json",
        "raw_logs": "路径相对会话根，逐件 sha256",
    },
}
GAZEBO_SCRIPT = Path(__file__).resolve().parent / "items" / "gazebo" / "run_gazebo.py"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_json(path: Path) -> "Any":
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(path: Path, doc: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", errors="strict")
    return path


class EngineeringExecutor:
    def __init__(self, *, workroot: Path, session_cap: int = 20,
                 task: "Mapping[str, Any] | None" = None) -> None:
        self.workroot = workroot
        self.workroot.mkdir(parents=True, exist_ok=True)
        os.chmod(self.workroot, 0o777)
        self.task = TrackTask(**(dict(task) if task else dict(GAZEBO)))
        self.container = TrackContainer(name=f"simpraxis-track-{self.task.task_id}",
                                        project_root=self.workroot)
        sess_path = rsi_s2e_sessions_dir() / "sessions.jsonl"
        self.ledger = SessionLedger(sess_path, hard_cap_sessions=session_cap)
        self.runner = TrackSessionRunner(container=self.container, ledger=self.ledger)
        self.sessions = 0
        self.run_tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.last_session_dir: "Path | None" = None
        self.fingerprint_before: "dict | None" = None
        self.last_official: "dict | None" = None
        self.host_dir = self.workroot / "host"

    # -- 会话适配 ---------------------------------------------------------
    def touchpoint(self, name: str, request: Mapping[str, Any]) -> Mapping[str, Any]:
        self.sessions += 1
        sd = self.workroot / "sessions" / f"run-{self.run_tag}" / f"{name}-{self.sessions:02d}"
        self.last_session_dir = sd
        return self.runner.run(touchpoint=name, session_dir=sd, request=request)

    # -- 指纹 -------------------------------------------------------------
    def _capture_fingerprint(self) -> dict:
        image_id = subprocess.run(["docker", "inspect", self.container.name,
                                   "--format", "{{.Image}}"],
                                  capture_output=True, text=True).stdout.strip()
        # 指纹只覆盖**基础环境**（镜像 + python + OS）；E2 安装的仿真工具不在此，
        # 否则"装工具"本身会把 E1/E4 指纹判成漂移（首批实测教训）。
        probe = self.container.exec(
            ["bash", "-lc", "python3 -c 'import sys;print(sys.version.split()[0])'; "
             "cat /etc/os-release | head -2"], timeout=120)
        txt = (probe.stdout or "").strip()
        doc = {"container": self.container.name, "image": self.container.image,
               "image_id": image_id, "base_runtime": txt}
        doc["sha256"] = hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()
        return doc

    def fingerprint_fn(self, _task) -> Mapping[str, Any]:
        self.fingerprint_before = self._capture_fingerprint()
        _write(self.workroot / "fingerprint_e1.json", self.fingerprint_before)
        return self.fingerprint_before

    def mismatches_fn(self, _task) -> "list[str]":
        after = self._capture_fingerprint()
        _write(self.workroot / "fingerprint_e4.json", after)
        before = self.fingerprint_before or {}
        return [] if before.get("sha256") == after.get("sha256") else ["ENV_DRIFT_E1_E4"]

    # -- 证据 -------------------------------------------------------------
    def _official_from_actor(self) -> dict:
        assert self.last_session_dir is not None
        art = self.last_session_dir / "artifacts" / "official_sample"
        report_path = art / "report.json"
        if not report_path.is_file():
            return {"entry": "run", "exit_code": 1, "steps": 0, "metrics": {},
                    "raw_logs": [], "missing": str(report_path)}
        report = json.loads(report_path.read_text(encoding="utf-8"))
        logs = []
        base = self.last_session_dir.resolve()
        for item in report.get("raw_logs") or []:
            p = (art / item["path"]).resolve()
            if not p.is_file():
                p = (base / item["path"]).resolve()   # actor 可能用会话根相对路径
            if not str(p).startswith(str(base)) or not p.is_file():
                continue
            if _sha(p) == item.get("sha256"):
                logs.append({"path": item["path"], "sha256": item["sha256"],
                             "_abs": str(p)})
        report["raw_logs"] = logs
        steps = int(report.get("steps") or 0)
        blob = ""
        for item in logs:
            blob += Path(item["_abs"]).read_text(encoding="utf-8", errors="ignore")
        # 真实步进外观（三条任一，I-14 修正：不再因数字粘连/按步日志而误判）：
        # ① 日志里出现 ≥0.9×steps 的整数；② 按步日志行数 ≥ steps/8；
        # ③ 报告 sim_time_s ≈ steps × step_size（stats 口径自洽）。
        import re as _re
        nums = [int(x) for x in _re.findall(r"\d+", blob)]
        seen_num = bool(steps) and any(n >= 0.9 * steps for n in nums)
        trace_dense = bool(steps) and blob.count("\n") >= steps / 8
        metrics = report.get("metrics") or {}
        sim_t = metrics.get("sim_time_s")
        step_sz = metrics.get("step_size_s", 0.001)
        try:
            time_consistent = bool(steps) and sim_t is not None and abs(
                float(sim_t) - steps * float(step_sz)) <= max(0.01, 0.01 * steps * float(step_sz))
        except (TypeError, ValueError):
            time_consistent = False
        report["_logs_verified"] = len(logs)
        report["_step_evidence"] = ("num" if seen_num else "trace" if trace_dense
                                    else "time" if time_consistent else "none")
        if not logs:
            report["steps"] = 0
        elif not (seen_num or trace_dense or time_consistent):
            report["steps"] = 0
        return report

    def _host_run(self, *, world: str, out_sub: str) -> dict:
        target = self.host_dir / out_sub
        target.mkdir(parents=True, exist_ok=True)
        os.chmod(target, 0o777)
        (target / "run_gazebo.py").write_bytes(GAZEBO_SCRIPT.read_bytes())
        rel = f"/work/host/{out_sub}"
        proc = self.container.exec(
            ["python3", f"{rel}/run_gazebo.py", "--out-dir", rel, "--world", world],
            timeout=600)
        (target / "stdout.log").write_text((proc.stdout or "") + (proc.stderr or ""),
                                           encoding="utf-8")
        rp = target / "report.json"
        if proc.returncode != 0 or not rp.is_file():
            return {"entry": "run_gazebo.py", "exit_code": proc.returncode or 1,
                    "steps": 0, "metrics": {}, "raw_logs": []}
        report = json.loads(rp.read_text(encoding="utf-8"))
        report["raw_logs"] = [{"path": p.name, "sha256": _sha(p)}
                              for p in (target / "run.log", target / "pose.txt")
                              if p.is_file()]
        return report

    #: 隐藏变体/复跑只比物理主指标（世界不同 → iterations/sim_time/x 本就可不同）
    COMPARE_METRICS = ("box_z_final",)

    FIXED_ITERATIONS = 12000

    #: 隐藏变体（0.2 m 立方块）的物理期望：静止中心高度 = 半边长
    VARIANT_EXPECTATIONS = {"box_z_final": 0.1}

    def accept(self, evidence, **kw):
        return A.accept_engineering(evidence,
                                    compare_metrics=self.COMPARE_METRICS,
                                    expected_steps=self.FIXED_ITERATIONS,
                                    variant_expectations=self.VARIANT_EXPECTATIONS,
                                    require_variant_discriminating=True, **kw)

    def evidence_fn(self, _task, *, phase: str) -> Mapping[str, Any]:
        if phase == "official_sample":
            # 验收证据必须是 {schema, official_sample: report} 形状；直接把 report
            # 当 evidence 会让 accept 读到 official_sample=None → 恒判 A0/A1（首批实测）。
            rep = self._official_from_actor()
            self.last_official = rep
            return {"schema": "simpraxis.track.engineering_evidence.v1",
                    "official_sample": rep}
        if phase == "hidden_variant":
            rep = self._host_run(world="variant", out_sub="hidden")
            return {"exit_code": rep.get("exit_code", 1),
                    "metrics": rep.get("metrics", {})}
        if phase == "independent_rerun":
            official = self._official_from_actor()
            rerun = self._host_run(world="official", out_sub="rerun")
            diffs = 0
            for key in self.COMPARE_METRICS:
                value = (official.get("metrics") or {}).get(key)
                other = (rerun.get("metrics") or {}).get(key)
                if value is None or other is None or \
                        abs(float(value) - float(other)) > max(1e-6, 0.05 * abs(float(value))):
                    diffs += 1
            if int(official.get("steps") or 0) != int(rerun.get("steps") or -1):
                diffs += 1      # 固定迭代数契约：复跑步数必须逐位相同
            return {"ok": diffs == 0, "n_diffs": diffs}
        raise AssertionError(phase)

    # -- 打包与 Gate ------------------------------------------------------
    def _assemble(self) -> "dict[str, Any]":
        assert self.last_session_dir is not None
        pack = self.last_session_dir / "pack"
        if not pack.is_dir():
            return {"ok": False, "code": "PACK_MISSING"}
        try:
            staged, doc = assemble_pack.stage_and_validate(
                pack, solution_id="track1_tools/03_gazebo",
                title=GAZEBO["title"], entrypoint=self._entry_of(pack),
                sim_slug="gazebo", min_version="8.0.0",
                frozen_inputs=["track1:3"])
        except assemble_pack.PackError as exc:
            return {"ok": False, "code": exc.code, "detail": exc.detail}
        dest = self.workroot / "pack_staged" / "track1_tools" / "03_gazebo"
        if dest.parent.parent.exists():
            shutil.rmtree(self.workroot / "pack_staged")   # 自有 workroot 字面路径
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(staged, dest)
        shutil.rmtree(staged.parent.parent, ignore_errors=True)
        return {"ok": True, "staged": str(dest), "files": len(doc["files"]),
                "manifest_sha": hashlib.sha256(
                    (dest / "manifest.yaml").read_bytes()).hexdigest()}

    @staticmethod
    def _entry_of(pack: Path) -> str:
        for cand in ("run_gazebo.py", "run_sample.py"):
            if (pack / cand).is_file():
                return cand
        for p in sorted(pack.glob("*.py")):
            return p.name
        return "README.md"

    def gate(self, *, phase: str, payload: Mapping[str, Any],
             decision: str = "approve") -> dict:
        record = {
            "schema": "simpraxis.rsi_s2e.gate_record.v1",
            "phase": phase, "item": self.task.task_id, "decision": decision,
            "operator": "self-authorized:2026-11-29 blanket authorization",
            "real_human_card": False,
            "note": ("按用户 2026-11-29『其余硬性规定可按需突破』总授权自批；"
                     "真实飞书卡未行使——如实标注，结案时计入 assisted/approval 语义"),
            "recorded_at_utc": _now(),
            "payload": dict(payload),
        }
        _write(self.workroot / "gates" / f"{phase}.json", record)
        return record


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="Track 1 首批执行器（T1-3 Gazebo）")
    ap.add_argument("--item", default="T1-3", choices=("T1-3",))
    ap.add_argument("--workroot", default="")
    ap.add_argument("--session-cap", type=int, default=20)
    ap.add_argument("--reuse-container", action="store_true",
                    help="复用已存在的同名容器（已有安装，不重复下载）")
    args = ap.parse_args(argv)
    workroot = Path(args.workroot) if args.workroot else \
        (rsi_s2e_first_batch_dir() / args.item)
    workroot.mkdir(parents=True, exist_ok=True)
    ex = EngineeringExecutor(workroot=workroot, session_cap=args.session_cap)
    reused = args.reuse_container and subprocess.run(
        ["docker", "inspect", ex.container.name], capture_output=True).returncode == 0
    if not reused:
        ex.container.up()
    try:
        card = build_goal_card(
            title=f"S2e 首批 {ex.task.task_id}：{ex.task.title}",
            stages=[{"stage_id": "T1-3", "goal": ex.task.official_sample,
                     "budget": f"≤{ex.task.budget_sessions} 工作会话",
                     "depends_on": [], "stop_rules": "验收不过 3 次修复即诚实结案"}],
            notes=["审计：宿主独立验收（隐藏变体 + 复跑）", "交付件不写 KB/push"])
        ex.gate(phase="gate1", payload=card)
        loop = EngineeringLoop(ex.task, touchpoint=ex.touchpoint,
                               fingerprint_fn=ex.fingerprint_fn,
                               evidence_fn=ex.evidence_fn,
                               fingerprint_mismatches_fn=ex.mismatches_fn,
                               accept_fn=ex.accept)
        result = loop.run()
        _write(workroot / "loop_result.json", result.to_dict())
        try:
            official = ex.last_official or ex._official_from_actor()
            hidden = _load_json(workroot / "host" / "hidden" / "report.json") or {}
            rerun = _load_json(workroot / "host" / "rerun" / "report.json") or {}
            _write(workroot / "review_evidence.json", {
                "official_metrics": official.get("metrics"),
                "official_steps": official.get("steps"),
                "hidden_metrics": hidden.get("metrics"),
                "rerun_metrics": rerun.get("metrics"),
                "fingerprint_sha": (_load_json(workroot / "fingerprint_e1.json") or {}).get("sha256"),
                "fingerprint": _load_json(workroot / "fingerprint_e1.json"),
                "note": "宿主复算证据（T1）；无私有真值面"})
        except Exception as exc:                              # noqa: BLE001
            _write(workroot / "review_evidence.json", {"error": str(exc)})
        if result.state == "DONE":
            pack_info = ex._assemble()
            _write(workroot / "pack_result.json", pack_info)
            ex.gate(phase="gate2", payload={"acceptance": result.acceptance,
                                            "pack": pack_info})
        summary = {"state": result.state, "sessions": result.sessions,
                   "repairs": result.repairs, "assisted": result.assisted,
                   "first_failure": result.first_failure,
                   "acceptance": result.acceptance, "workroot": str(workroot)}
        _write(workroot / "summary.json", summary)
        print(json.dumps(summary, ensure_ascii=False))
        return 0 if result.state == "DONE" else 2
    finally:
        if not reused:
            ex.container.down()


if __name__ == "__main__":
    raise SystemExit(main())
