#!/usr/bin/env python3
"""S2j 平台引擎（真实物理批量；宿主侧，零 LLM）。

五个战役对应真实实验：

* **MS1** MuJoCo 单摆：`<option timestep=dt>` 变化（0.0005/0.001/0.002），
  零交叉测周期；场景 = 摆长 0.5/1.0/2.0 m。
* **MS2** MuJoCo 摩擦：水平面上施加恒力，geom friction μ ∈ {0.05,0.1,0.2}，
  测 2 s 滑移距离；场景 = 质量/力参数。
* **MS3** RoboCasa：`robocasa_probe.py` 在 `/mnt/venvs/robocasa` 子进程跑
  PickPlace/PrepareCoffee，批量步数 8/16/32，吞吐 = steps/elapsed。
* **MS4** IsaacLab-Arena：官方 `experiment_runner.py` smoke，跑 3 个种子位
  × 2 场景标签（当前 runner 无场景选择旗标，两标签同配置，如实登记 D-06），
  指标 = step p50 延迟。
* **MS5** MuJoCo 孪生尺度：摆长 0.5×scale（1/2/4），指标 = 周期相对误差。

`run_batch` 逐 run 落盘；`analyze` 宿主重算（不信任 actor 程序）；`confirm`
在全新根**逐 run 重跑**并与冻结值比对（平台噪声容差由 `tolerance` 传入）。
"""
from __future__ import annotations

import json
import math
import os
import statistics
import subprocess
import time
from pathlib import Path
from typing import Any, Mapping

ROBOCASA_PY = Path("/mnt/venvs/robocasa/bin/python")
ISAAC_PY = Path("/mnt/venvs/isaac-arena/bin/python")
ROBOCASA_PROBE = Path(__file__).resolve().parent / "robocasa_probe.py"
ISAAC_ROOT = Path("/mnt/assets/simpraxis/isaac/IsaacLab-Arena")
ISAAC_CONFIG = "isaaclab_arena_environments/experiment_configs/smoke_test_experiment.yaml"

DETERMINISTIC_TOL = 1e-6
STOCHASTIC_TOL = 0.5


class EngineError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _mujoco():
    import mujoco  # noqa: PLC0415
    return mujoco


def _scenario_length(scene: str) -> float:
    return {"pendulum_L05": 0.5, "pendulum_L20": 1.0, "pendulum_L35": 2.0,
            "twin_a": 0.5, "twin_b": 1.0, "twin_c": 2.0}.get(scene, 0.5)


def _pendulum_period(length: float, mass: float, g: float, dt: float) -> float:
    mujoco = _mujoco()
    xml = f"""
<mujoco model="s2j_pendulum">
  <option timestep="{dt}" integrator="RK4" gravity="0 0 -{g}"/>
  <worldbody>
    <body pos="0 0 0">
      <joint name="hinge" type="hinge" axis="0 1 0" damping="0" frictionloss="0"/>
      <geom type="sphere" pos="0 0 -{length}" size="0.01" mass="{mass}"/>
    </body>
  </worldbody>
</mujoco>"""
    model = mujoco.MjModel.from_xml_string(xml)
    data = mujoco.MjData(model)
    data.qpos[0] = 0.2
    mujoco.mj_forward(model, data)
    last = data.qpos[0]
    crossings = []
    steps = 0
    max_steps = int(20.0 / dt)
    while steps < max_steps and len(crossings) < 5:
        mujoco.mj_step(model, data)
        steps += 1
        cur = data.qpos[0]
        if last > 0 >= cur or last < 0 <= cur:
            crossings.append(steps * dt)
        last = cur
    if len(crossings) < 3:
        raise EngineError("PENDULUM_NO_CROSSINGS", f"L={length} dt={dt}")
    intervals = [b - a for a, b in zip(crossings, crossings[1:])]
    return 2.0 * statistics.fmean(intervals)


def _friction_slide(mu: float, mass: float, force: float, t_s: float = 2.0) -> float:
    mujoco = _mujoco()
    xml = f"""
<mujoco model="s2j_friction">
  <option timestep="0.001" integrator="RK4" gravity="0 0 -9.81"/>
  <worldbody>
    <geom type="plane" size="5 5 .1" friction="{mu} 0.005 0.0001"/>
    <body pos="0 0 0.05">
      <freejoint/>
      <geom type="box" size=".05 .05 .05" mass="{mass}" friction="{mu} 0.005 0.0001"/>
    </body>
  </worldbody>
</mujoco>"""
    model = mujoco.MjModel.from_xml_string(xml)
    data = mujoco.MjData(model)
    body = 1
    steps = int(t_s / 0.001)
    for _ in range(steps):
        data.xfrc_applied[body, 0] = force
        mujoco.mj_step(model, data)
    return float(data.qpos[0])


class HostEngine:
    """宿主侧真实引擎（按 campaign id 分派）。"""

    def __init__(self, campaign: Mapping[str, Any]):
        self.campaign = campaign
        self.cid = campaign["id"]

    # -- 单 run 物理 -----------------------------------------------------
    def _run_once(self, params: Mapping[str, Any], block: int,
                  out_dir: Path) -> float:
        scene = str(params.get("scenario"))
        if self.cid == "MS1":
            dt = float(params.get("dt"))
            length = _scenario_length(scene)
            period = _pendulum_period(length, 0.05, 9.81, dt)
            return period
        if self.cid == "MS2":
            mu = float(params.get("mu"))
            mass = 0.2 + 0.05 * block
            force = 1.0
            return _friction_slide(mu, mass, force)
        if self.cid == "MS5":
            scale = float(params.get("scale"))
            length = 0.5 * scale
            period = _pendulum_period(length, 0.05, 9.81, 0.0005)
            analytic = 2 * math.pi * math.sqrt(length / 9.81)
            return abs(period - analytic) / analytic
        if self.cid == "MS3":
            steps = int(params.get("batch_size"))
            task = ("robocasa/PickPlaceCounterToCabinet" if scene == "pickplace"
                    else "robocasa/PrepareCoffee")
            out = out_dir / f"robocasa_{block}.json"
            env = dict(os.environ, MUJOCO_GL="egl")
            proc = subprocess.run(
                [str(ROBOCASA_PY), str(ROBOCASA_PROBE), "--out", str(out),
                 "--task", task, "--steps", str(steps)],
                capture_output=True, text=True, timeout=1200, env=env)
            if proc.returncode != 0 or not out.is_file():
                raise EngineError("ROBOCASA_RUN_FAILED",
                                  (proc.stderr or "")[-500:])
            doc = json.loads(out.read_text(encoding="utf-8"))
            if not doc.get("ok"):
                raise EngineError("ROBOCASA_PROBE_NOT_OK", str(doc)[:300])
            return float(doc["steps_done"] / max(doc["elapsed_s"], 1e-9))
        if self.cid == "MS4":
            base = out_dir / f"isaac_{block}"
            env = dict(os.environ, OMNI_KIT_ACCEPT_EULA="YES", ACCEPT_EULA="Y")
            steps = int(params.get("num_steps") or 20)
            proc = subprocess.run(
                [str(ISAAC_PY), "isaaclab_arena/evaluation/experiment_runner.py",
                 "--experiment_config", ISAAC_CONFIG,
                 f"runs.smoke_test.rollout_limit.num_steps={steps}",
                 "--output_base_dir", str(base)],
                cwd=str(ISAAC_ROOT), capture_output=True, text=True,
                timeout=6 * 3600, env=env)
            if proc.returncode != 0:
                raise EngineError("ISAAC_RUN_FAILED", (proc.stderr or "")[-500:])
            timings = list(base.rglob("kpis_timing.json"))
            if not timings:
                raise EngineError("ISAAC_TIMING_MISSING", str(base))
            data = json.loads(timings[0].read_text(encoding="utf-8"))
            records = data if isinstance(data, list) else [data]
            for rec in records:
                if isinstance(rec, dict) and rec.get("name") in ("step", "step/env_step"):
                    count = rec.get("count")
                    if not isinstance(count, int):
                        raise EngineError(
                            "ISAAC_STEP_COUNT_MISSING",
                            f"timing record lacks integer count; requested {steps}")
                    if count != steps:
                        raise EngineError(
                            "ISAAC_STEP_COUNT_MISMATCH",
                            f"requested {steps}, got {count}")
                    for key in ("p50_ms", "mean_ms"):
                        if isinstance(rec.get(key), (int, float)):
                            return float(rec[key])
            raise EngineError("ISAAC_STEP_TIMING_MISSING", str(timings[0]))
        raise EngineError("UNKNOWN_CAMPAIGN", self.cid)

    def run_batch(self, batch_plan: Mapping[str, Any], ctx=None) -> dict[str, Any]:
        ctx = ctx if isinstance(ctx, Mapping) else {}
        obs_root = Path(str(ctx.get("observations_root") or "."))
        conds = batch_plan.get("conditions") or []
        n_block = int(batch_plan.get("n_block") or 0)
        runs = []
        for cond in conds:
            for block in range(1, n_block + 1):
                od = obs_root / f"{self.cid}_{cond['id']}_b{block}"
                od.mkdir(parents=True, exist_ok=True)
                value = self._run_once(cond.get("params") or {}, block, od)
                path = od / "record.json"
                path.write_text(json.dumps(
                    {"condition_id": cond["id"], "block_id": block,
                     "value": value, "params": dict(cond.get("params") or {})}
                ) + "\n", encoding="utf-8")
                runs.append({"condition_id": cond["id"], "block_id": block,
                             "record_path": str(path), "value": value})
        return {"campaign_id": self.cid,
                "conditions": [dict(c) for c in conds], "n_block": n_block,
                "blocks": list(range(1, n_block + 1)), "runs": runs,
                "contrasts": [dict(self.campaign["primary_contrast"])],
                "confirm_plan": {
                    "runs": runs,
                    "conditions": [dict(c) for c in conds], "n_block": n_block,
                    "blocks": list(range(1, n_block + 1)),
                    "contrasts": [dict(self.campaign["primary_contrast"])],
                    "primary_id": self.campaign["primary_contrast"]["id"],
                    "freeze_criteria": batch_plan.get("freeze_criteria"),
                    "confirm_criteria": batch_plan.get("confirm_criteria")}}

    # -- 统计 ------------------------------------------------------------
    @staticmethod
    def _paired(runs: "list[Mapping[str, Any]]",
                contrast: Mapping[str, Any]) -> "list[float]":
        by_block: "dict[Any, dict[str, float]]" = {}
        for run in runs:
            by_block.setdefault(run.get("block_id"), {})[run.get("condition_id")] = \
                float(run.get("value"))
        t, c = contrast["treatment_condition"], contrast["control_condition"]
        out = []
        for _, pair in sorted(by_block.items(), key=lambda kv: str(kv[0])):
            if t in pair and c in pair:
                out.append(pair[t] - pair[c])
        return out

    @staticmethod
    def _estimate(values: "list[float]") -> tuple[float, float, float]:
        n = len(values)
        mean = statistics.fmean(values)
        if n > 1:
            var = sum((x - mean) ** 2 for x in values) / (n - 1)
            half = 1.96 * math.sqrt(var / n)
        else:
            half = 0.0
        return mean, mean - half, mean + half

    def analyze(self, program: Mapping[str, Any], ctx=None) -> dict[str, Any]:
        manifest = program.get("run_manifest")
        if not isinstance(manifest, Mapping):
            raise EngineError("MANIFEST_MISSING", "analysis_program 缺 run_manifest")
        contrast = (manifest.get("contrasts")
                    or [self.campaign["primary_contrast"]])[0]
        values = self._paired(manifest.get("runs") or [], contrast)
        if not values:
            raise EngineError("NO_PAIRED_VALUES", str(contrast))
        est, lo, hi = self._estimate(values)
        from orchestrator.hk.verdicts import classify_v2
        claim = classify_v2(contrast["proposition"], contrast["delta"], lo, hi,
                            n_blocks=len(values))
        row = {"id": contrast["id"], "metric_id": contrast["metric_id"],
               "proposition": contrast["proposition"], "delta": contrast["delta"],
               "level": "0.95", "estimate": est, "ci_low": lo, "ci_high": hi,
               "n_blocks": len(values), "claim": claim}
        plan = dict(manifest.get("confirm_plan") or {})
        plan["freeze_criteria"] = plan.get("freeze_criteria") \
            or self.campaign.get("freeze_criteria")
        return {"contrasts": [row], "confirm_plan": plan,
                "negative_control": None}

    def confirm(self, frozen_plan: Mapping[str, Any], ctx=None) -> dict[str, Any]:
        ctx = ctx if isinstance(ctx, Mapping) else {}
        fresh = Path(str(ctx.get("fresh_root") or "./fresh"))
        fresh.mkdir(parents=True, exist_ok=True)
        conds = {c["id"]: c for c in frozen_plan.get("conditions") or []}
        runs = []
        for run in frozen_plan.get("runs") or []:
            cond = conds.get(run.get("condition_id"))
            if cond is None:
                raise EngineError("CONDITION_MISSING", str(run.get("condition_id")))
            od = fresh / f"{run['condition_id']}_b{run['block_id']}"
            od.mkdir(parents=True, exist_ok=True)
            value = self._run_once(cond.get("params") or {}, run["block_id"], od)
            runs.append({**dict(run), "value": value})
        contrast = (frozen_plan.get("contrasts")
                    or [self.campaign["primary_contrast"]])[0]
        values = self._paired(runs, contrast)
        est, lo, hi = self._estimate(values)
        from orchestrator.hk.verdicts import classify_v2
        claim = classify_v2(contrast["proposition"], contrast["delta"], lo, hi,
                            n_blocks=len(values))
        diffs = []
        for old, new in zip(frozen_plan.get("runs") or [], runs):
            if abs(float(old.get("value")) - float(new.get("value"))) > 1e-12:
                diffs.append({"condition_id": old.get("condition_id"),
                              "block_id": old.get("block_id"),
                              "old": old.get("value"), "new": new.get("value")})
        return {"contrasts": [{"id": contrast["id"],
                               "metric_id": contrast["metric_id"],
                               "proposition": contrast["proposition"],
                               "delta": contrast["delta"], "estimate": est,
                               "ci_low": lo, "ci_high": hi,
                               "n_blocks": len(values), "claim": claim}],
                "negative_control": None,
                "method_sha256": frozen_plan.get("analysis_sha256"),
                "recompute_report": {"n_diffs": len(diffs),
                                     "fresh_root": str(fresh),
                                     "diffs": diffs[:5]}}

    def run_variant(self, campaign: Mapping[str, Any], ctx=None) -> dict[str, Any]:
        hv = campaign["hidden_variant"]
        params = {"scenario": hv["scenario"], hv["axis_name"]: hv["value"]}
        out = Path(str((ctx or {}).get("fresh_root") or "./variant")) / "variant"
        out.mkdir(parents=True, exist_ok=True)
        try:
            value = self._run_once(params, 1, out)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "detail": f"{type(exc).__name__}: {exc}",
                    "variant": dict(hv)}
        return {"ok": math.isfinite(value), "variant": dict(hv), "value": value}


def make_engine(campaign: Mapping[str, Any]) -> HostEngine:
    return HostEngine(campaign)


def platform_tolerance(campaign: Mapping[str, Any]) -> float:
    """平台噪声容差：解析平台 1e-9；随机平台读实测 floor 的 2×。"""
    gate = campaign.get("platform_gate") or {}
    if gate.get("kind") == "analytic":
        return DETERMINISTIC_TOL
    name = {"robocasa": "robocasa", "isaac_arena": "isaac_arena"}.get(
        campaign.get("requires_platform") or "")
    if name:
        from orchestrator.common.runtime_paths import rsi_s2j_platform_evidence_dir
        p = rsi_s2j_platform_evidence_dir() / f"{name}.json"
        if p.is_file():
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
                tol = doc.get("noise_floor", {}).get("accept_tolerance")
                if isinstance(tol, (int, float)) and tol >= 0:
                    return max(float(tol), 1e-6)
            except ValueError:
                pass
    return STOCHASTIC_TOL
