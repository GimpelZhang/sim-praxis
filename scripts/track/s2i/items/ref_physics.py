#!/usr/bin/env python3
"""S2i D'' 宿主参照（MuJoCo 平台，5 类「自建场景 + 真实步进 + 功能指标」）。

单文件覆盖 D'' E1–E5 五类**物理 regime 实质不同**的任务，宿主用 ``--kind`` 选择，在
变体参数下重跑，核验 actor 入口（非 actor 自述）。纯 MuJoCo；无网络；stdout 恰好一行
JSON；``--out-dir`` 写 telemetry.json。

五类（regime 标注，design 2026-12-03 条件 1「物理多样性防模板坍缩」）：
- ``pendulum``   单摆周期 T=2π√(L/g)            —— regime: 简谐/重力摆（L 变体：T∝√L）
- ``spring``     弹簧振子 T=2π√(m/k)            —— regime: 线性振子（k 变体：T∝1/√k）
- ``incline``    无摩擦斜面 a=g·sinθ            —— regime: 常力运动学（θ 变体：a∝sinθ）
- ``beam``       (已弃用：RK4 数值不稳) → E4 改用 ``projectile``
- ``projectile`` 无接触抛体射程 R=2·vx·vz/g    —— regime: 2D 弹道运动学（vx/vz 变体）
- ``coupled``    双振子能量传递（二自由度耦合）   —— regime: 模态耦合/能量传递（k 变体改变耦合比）

判据：E1–E4 用解析关系卡（actor 报告 vs 解析）；E5 用「host 参照 vs actor 入口复跑」
一致 + 变体标度（耦合无简洁闭式，以受保护参照互证）。
注（D-05）：计划 §3.1 候选 4「软体 MjSpec 变形」本会话实测——flex 重且脆、柔顺梁 RK4
NaN 不稳——故**变形 regime 本轮缺位**，E4 以 2D 弹道替代；如实登记为仪器限制，转后续。
"""
from __future__ import annotations

import argparse
import json
import math
import sys

STEP_SIZE = 0.001


def _mj():
    import mujoco
    return mujoco


# --------------------------- E1 pendulum（简谐/重力摆） ---------------------------

def _xml_pendulum(length: float, mass: float, g: float) -> str:
    return f"""
<mujoco model="e1_pendulum">
  <option timestep="{STEP_SIZE}" integrator="RK4" gravity="0 0 -{g}"/>
  <worldbody>
    <body name="bob" pos="0 0 0">
      <joint name="hinge" type="hinge" axis="0 1 0" frictionloss="0" damping="0"/>
      <geom type="capsule" fromto="0 0 0 0 0 -{length}" size="0.002" mass="0"/>
      <geom type="sphere" pos="0 0 -{length}" size="0.02" mass="{mass}"/>
    </body>
  </worldbody>
</mujoco>
"""


# --------------------------- E2 spring（线性振子） ---------------------------

def _xml_spring(mass: float, k: float) -> str:
    return f"""
<mujoco model="e2_spring">
  <option timestep="{STEP_SIZE}" integrator="RK4" gravity="0 0 0"/>
  <worldbody>
    <body name="slider" pos="0 0 0">
      <joint name="slide" type="slide" axis="1 0 0" frictionloss="0" damping="0"/>
      <geom type="box" size="0.02 0.02 0.02" mass="{mass}"/>
    </body>
  </worldbody>
  <actuator>
    <position name="spring" joint="slide" kp="{k}" kv="0" forcerange="-1e6 1e6"/>
  </actuator>
</mujoco>
"""


# --------------------------- E3 incline（常力运动学） ---------------------------

def _xml_incline(angle_deg: float, g: float) -> str:
    th = math.radians(angle_deg)
    ax = math.cos(th)
    az = -math.sin(th)
    return f"""
<mujoco model="e3_incline">
  <option timestep="{STEP_SIZE}" integrator="RK4" gravity="0 0 -{g}"/>
  <worldbody>
    <body name="blk" pos="0 0 1.0">
      <joint name="slide" type="slide" axis="{ax:.6f} 0 {az:.6f}"
             frictionloss="0" damping="0" limited="true" range="0 5"/>
      <geom type="box" size="0.02 0.02 0.02" mass="0.1"/>
    </body>
  </worldbody>
</mujoco>
"""


# --------------------------- E4 projectile（2D 弹道运动学） ---------------------------

def _xml_projectile(g: float) -> str:
    # 无接触抛体：球以初速 (vx,0,vz) 抛出，仅受重力。射程 R=2·vx·vz/g（同高度回落）。
    return f"""
<mujoco model="e4_projectile">
  <option timestep="{STEP_SIZE}" integrator="RK4" gravity="0 0 -{g}"/>
  <worldbody>
    <body name="ball" pos="0 0 0">
      <freejoint name="f"/>
      <geom type="sphere" size="0.02" mass="0.1" contype="0" conaffinity="0"/>
    </body>
  </worldbody>
</mujoco>
"""


# --------------------------- E5 coupled（模态耦合/能量传递） ---------------------------

def _xml_coupled(mass: float, k: float, kc_solref: float) -> str:
    return f"""
<mujoco model="e5_coupled">
  <option timestep="0.0005" integrator="RK4" gravity="0 0 0"/>
  <worldbody>
    <body name="m1" pos="0 0 0"><joint name="j1" type="slide" axis="1 0 0"
          frictionloss="0" damping="0"/><geom type="box" size=".02 .02 .02" mass="{mass}"/></body>
    <body name="m2" pos="0.1 0 0"><joint name="j2" type="slide" axis="1 0 0"
          frictionloss="0" damping="0"/><geom type="box" size=".02 .02 .02" mass="{mass}"/></body>
  </worldbody>
  <actuator>
    <position name="s1" joint="j1" kp="{k}" kv="0"/>
    <position name="s2" joint="j2" kp="{k}" kv="0"/>
  </actuator>
  <equality>
    <connect name="c" body1="m1" body2="m2" anchor="0.05 0 0" solref="{kc_solref} 1"/>
  </equality>
</mujoco>
"""


# --------------------------- 测量 ---------------------------

def _zero_cross_period(data, dof_index: int, dt: float, n_periods: int):
    mujoco = _mj()
    crossings = []
    prev = None
    steps = 0
    while steps < 200000:
        mujoco.mj_step(data.model, data)
        steps += 1
        cur = float(data.qpos[dof_index])
        if prev is not None and prev > 0.0 >= cur:
            crossings.append(steps * dt)
        prev = cur
        if len(crossings) >= n_periods + 1:
            break
    if len(crossings) >= 2:
        periods = [crossings[i + 1] - crossings[i] for i in range(len(crossings) - 1)]
        return sum(periods) / len(periods), steps
    return 0.0, steps


def run_pendulum(*, length, mass, g, **_):
    mujoco = _mj()
    model = mujoco.MjModel.from_xml_string(_xml_pendulum(length, mass, g))
    data = mujoco.MjData(model)
    data.qpos[0] = 0.15
    mujoco.mj_forward(model, data)
    period, steps = _zero_cross_period(data, 0, STEP_SIZE, 4)
    analytic = 2 * math.pi * math.sqrt(length / g)
    return {"period_s": round(period, 6), "analytic": round(analytic, 6),
            "rel_error": round(abs(period - analytic) / analytic, 6),
            "n_frames": steps, "params": {"length": length, "mass": mass, "gravity": g},
            "regime": "shm_gravity_pendulum"}


def run_spring(*, mass, k, **_):
    mujoco = _mj()
    model = mujoco.MjModel.from_xml_string(_xml_spring(mass, k))
    data = mujoco.MjData(model)
    data.qpos[0] = 0.1
    mujoco.mj_forward(model, data)
    period, steps = _zero_cross_period(data, 0, STEP_SIZE, 4)
    analytic = 2 * math.pi * math.sqrt(mass / k)
    return {"period_s": round(period, 6), "analytic": round(analytic, 6),
            "rel_error": round(abs(period - analytic) / analytic, 6),
            "n_frames": steps, "params": {"mass": mass, "k": k},
            "regime": "linear_oscillator"}


def run_incline(*, angle_deg, g, **_):
    mujoco = _mj()
    model = mujoco.MjModel.from_xml_string(_xml_incline(angle_deg, g))
    data = mujoco.MjData(model)
    steps = 1000
    for _ in range(steps):
        mujoco.mj_step(model, data)
    t = steps * STEP_SIZE
    dist = float(data.qpos[0])
    accel = 2 * dist / (t * t) if t else 0.0
    analytic = g * math.sin(math.radians(angle_deg))
    return {"accel_m_s2": round(accel, 6), "analytic": round(analytic, 6),
            "rel_error": round(abs(accel - analytic) / analytic, 6) if analytic else None,
            "dist_m": round(dist, 6), "n_frames": steps,
            "params": {"angle_deg": angle_deg, "gravity": g},
            "regime": "constant_force_kinematics"}


def run_projectile(*, vx=3.0, vz=4.0, g, **_):
    mujoco = _mj()
    model = mujoco.MjModel.from_xml_string(_xml_projectile(g))
    data = mujoco.MjData(model)
    data.qvel[0] = vx
    data.qvel[2] = vz
    mujoco.mj_forward(model, data)
    steps = 0
    while steps < 200000:
        mujoco.mj_step(model, data)
        steps += 1
        if data.qpos[2] <= 0.0 and steps > 1:
            break
    t_flight = steps * STEP_SIZE
    range_m = float(data.qpos[0])
    analytic = 2 * vx * vz / g
    return {"range_m": round(range_m, 6), "analytic": round(analytic, 6),
            "rel_error": round(abs(range_m - analytic) / analytic, 6),
            "flight_s": round(t_flight, 6), "n_frames": steps,
            "params": {"vx": vx, "vz": vz, "gravity": g},
            "regime": "ballistic_2d"}


def run_coupled(*, mass, k, kc_solref=0.02, **_):
    mujoco = _mj()
    model = mujoco.MjModel.from_xml_string(_xml_coupled(mass, k, kc_solref))
    data = mujoco.MjData(model)
    data.qpos[0] = 0.1
    mujoco.mj_forward(model, data)
    a1 = a2 = 0.0
    for _ in range(4000):
        mujoco.mj_step(model, data)
        a1 = max(a1, abs(float(data.qpos[0])))
        a2 = max(a2, abs(float(data.qpos[1])))
    ratio = a2 / a1 if a1 else 0.0
    return {"m1_amp": round(a1, 6), "m2_amp": round(a2, 6),
            "energy_transfer_ratio": round(ratio, 6),
            "params": {"mass": mass, "k": k, "kc_solref": kc_solref},
            "regime": "coupled_energy_transfer"}


# --------------------------- E2b damped（耗散振子，替代与 E1 同模板的 spring） ---------------------------

def _xml_damped(mass: float, k: float, c: float) -> str:
    return f"""
<mujoco model="e2_damped">
  <option timestep="{STEP_SIZE}" integrator="RK4" gravity="0 0 0"/>
  <worldbody>
    <body name="slider" pos="0 0 0">
      <joint name="slide" type="slide" axis="1 0 0" frictionloss="0" damping="{c}"/>
      <geom type="box" size="0.02 0.02 0.02" mass="{mass}"/>
    </body>
  </worldbody>
  <actuator>
    <position name="spring" joint="slide" kp="{k}" kv="0"/>
  </actuator>
</mujoco>
"""


def run_damped(*, mass, k, c, **_):
    mujoco = _mj()
    model = mujoco.MjModel.from_xml_string(_xml_damped(mass, k, c))
    data = mujoco.MjData(model)
    data.qpos[0] = 0.1
    mujoco.mj_forward(model, data)
    peaks = []
    prev = prev2 = None
    steps = 0
    while steps < 200000 and len(peaks) < 8:
        mujoco.mj_step(model, data)
        steps += 1
        cur = float(data.qpos[0])
        if prev is not None and prev2 is not None:
            if (prev - prev2 > 0 and prev - cur > 0) or (prev - prev2 < 0 and prev - cur < 0):
                peaks.append(abs(prev))
        prev2, prev = prev, cur
    # 对数减量（隔一个峰 = 整周期）：δ=ln(A_n/A_{n+2})
    if len(peaks) >= 5:
        ratios = [peaks[i] / peaks[i + 2] for i in range(len(peaks) - 2) if peaks[i + 2] > 0]
        delta_meas = sum(math.log(r) for r in ratios) / len(ratios) if ratios else 0.0
    else:
        delta_meas = 0.0
    zeta = c / (2 * math.sqrt(k * mass))
    delta_analytic = 2 * math.pi * zeta / math.sqrt(max(1e-12, 1 - zeta * zeta))
    return {"log_decrement": round(delta_meas, 6), "analytic": round(delta_analytic, 6),
            "rel_error": round(abs(delta_meas - delta_analytic) / delta_analytic, 6)
            if delta_analytic else None,
            "n_peaks": len(peaks), "n_frames": steps,
            "params": {"mass": mass, "k": k, "c": c},
            "regime": "underdamped_dissipative"}


KINDS = {"pendulum": run_pendulum, "spring": run_spring, "damped": run_damped,
         "incline": run_incline, "projectile": run_projectile, "coupled": run_coupled}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2i D'' 宿主参照（MuJoCo 5 类 regime）")
    ap.add_argument("--kind", required=True, choices=sorted(KINDS))
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--run-id", default="ref")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--length", type=float, default=0.5)
    ap.add_argument("--mass", type=float, default=0.05)
    ap.add_argument("--gravity", type=float, default=9.81)
    ap.add_argument("--k", type=float, default=50.0)
    ap.add_argument("--angle-deg", type=float, default=20.0)
    ap.add_argument("--n-seg", type=int, default=4)
    ap.add_argument("--seg-len", type=float, default=0.1)
    ap.add_argument("--kp", type=float, default=8.0)
    ap.add_argument("--kc-solref", type=float, default=0.02)
    ap.add_argument("--vx", type=float, default=3.0)
    ap.add_argument("--vz", type=float, default=4.0)
    ap.add_argument("--c", type=float, default=0.05)
    args = ap.parse_args(argv)
    fn = KINDS[args.kind]
    res = fn(length=args.length, mass=args.mass, g=args.gravity, k=args.k,
             angle_deg=args.angle_deg, n_seg=args.n_seg, seg_len=args.seg_len,
             kp=args.kp, kc_solref=args.kc_solref, vx=args.vx, vz=args.vz, c=args.c)
    out = {"status": "ok", "kind": args.kind, "run_id": args.run_id, **res}
    from pathlib import Path
    Path(args.out_dir).mkdir(parents=True, exist_ok=True)
    (Path(args.out_dir) / "telemetry.json").write_text(
        json.dumps(out, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
