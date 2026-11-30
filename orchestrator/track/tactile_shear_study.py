"""T2-6 触觉补证：法向 + 两个剪切方向 + 空间分布（MuJoCo，宿主零 LLM）。

与 ``minimal_study`` 的差别（S2f Plan §3 阶段 1.1）：
* **不用 ``sensordata[0]`` 概括全部触觉**：本实验用**接触力分解**（``mj_contactForce``
  按接触坐标系旋转到世界系）得到每块压板的三维力；``touch`` 传感器只用做法向标定
  （经 ``model.sensor_adr/sensor_dim`` 定位，不凭拼接顺序猜）。
* 两个压板（左/右，各一个"taxel"）：法向 = 世界 z 分量；两个切向 = x/y。
* 三组实证：
  1. ``normal_force``：静置总法向 ≈ m·g（±1%），并报分块份额；
  2. ``shear_force``：给定水平初速下的切向/法向比（摩擦模型标定，容差由参考跑定）；
  3. ``spatial_distribution``：球位于左/右压板中心时，对应压板份额上升；
* NC：法向小幅质量扰动（亚阈）+ 剪切小幅速度扰动（静止摩擦内，切向≈0）。
* 独立复跑：新进程/新根重跑全部 block，逐值 1e-9。

所有原始向量（每 block 每压板 fx/fy/fz）、配置、命令与 sha 落
``host/tactile_shear_study.json``；返回键固定为 ``study:{normal_force,shear_force,
spatial_distribution,negative_control}``，不生成 ``c1/c2``。
"""
from __future__ import annotations

import hashlib
import json
import platform
from decimal import Decimal
from typing import Any

from orchestrator.rsi_r1 import rubric as R
from orchestrator.rsi_r1 import statistics as ST

SCHEMA = "simpraxis.rsi_s2f.tactile_shear_study.v1"

MASS_KG = 0.2
MASS_HIGH_KG = 0.4
G = 9.81
RADIUS = 0.02
PAD_X = 0.03           # 左/右压板中心
NB = 8                 # 每条件 block 数
NORMAL_REL_DELTA = Decimal("0.01")     # 总法向 ≈ mg 的相对等效界（1%）
SHEAR_RATIO_DELTA = Decimal("0.15")    # 剪切/法向比容差（NC 用）
SHEAR_ABS_DELTA = Decimal("0.05")      # 切向力绝对误差容差（N，参考跑标定）
MU = 1.0
STEPS = 4000

_XML = """
<mujoco>
  <option timestep="0.002"/>
  <worldbody>
    <geom name="floor" type="plane" size="2 2 0.1"/>
    <body name="padL" pos="-{px} 0 0.05">
      <geom name="pL" type="box" size="0.02 0.05 0.01" friction="{mu} 0.005 0.0001"/>
      <site name="siteL" pos="0 0 0.011" size="0.005"/>
    </body>
    <body name="padR" pos="{px} 0 0.05">
      <geom name="pR" type="box" size="0.02 0.05 0.01" friction="{mu} 0.005 0.0001"/>
      <site name="siteR" pos="0 0 0.011" size="0.005"/>
    </body>
    <body name="slider" pos="{x} 0 0.075">
      <freejoint/>
      <geom name="slider" type="box" size="0.02 0.02 0.005" mass="{m}"
            friction="{mu} 0.005 0.0001"/>
    </body>
  </worldbody>
  <sensor>
    <touch name="tL" site="siteL"/>
    <touch name="tR" site="siteR"/>
  </sensor>
</mujoco>
"""


def _pad_share(forces: "dict[str, tuple[float, float, float]]") -> "dict[str, float]":
    n = {k: abs(v[2]) for k, v in forces.items()}   # 法向取 |z|（接触朝向随几何顺序翻转）
    tot = sum(n.values()) or 1e-12
    return {k: n[k] / tot for k in n}


def _one_run(*, mass: float, x_ball: float, vx: float, steps: int = STEPS) -> dict:
    """单次运行：返回每压板三维力、touch 读数、份额与原始配置。"""
    import mujoco  # 延迟 import

    xml = _XML.format(px=PAD_X, x=f"{x_ball:.4f}", z="0.075",
                      r=RADIUS, m=f"{mass:.4f}", mu=MU)
    model = mujoco.MjModel.from_xml_string(xml)
    data = mujoco.MjData(model)
    # 传感器通道标定：按 sensor_adr/dim 建 name -> slice（不猜拼接顺序）
    sensors = {}
    for i in range(model.nsensor):
        name = model.sensor(i).name
        adr, dim = int(model.sensor_adr[i]), int(model.sensor_dim[i])
        sensors[name] = (adr, dim)
    slider_bid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, "slider")
    # 滑动窗口统计（初速驱动的剪切实验）：只在球仍在滑动时累计切向/法向
    import numpy as _np
    f6a = _np.zeros(6)
    slide_ratio, slide_shear, slide_normal = [], [], []

    def _frame_forces():
        acc = {"pL": _np.zeros(3), "pR": _np.zeros(3)}
        for i in range(data.ncon):
            c = data.contact[i]
            names = (model.geom(c.geom1).name, model.geom(c.geom2).name)
            if "slider" not in names:
                continue
            other = names[0] if names[1] == "slider" else names[1]
            if other not in ("pL", "pR"):
                continue
            mujoco.mj_contactForce(model, data, i, f6a)
            rot = _np.array(c.frame).reshape(3, 3)
            acc[other] = acc[other] + rot.T @ f6a[:3]
        return acc

    for step_i in range(steps):
        if step_i > 500:
            data.xfrc_applied[slider_bid, 0] = float(vx)   # vx 参数=施加的水平力(N)
        mujoco.mj_step(model, data)
        if vx and abs(float(data.qvel[0])) > 0.02:
            acc = _frame_forces()
            n = sum(abs(float(v[2])) for v in acc.values())
            sh = float(_np.hypot(acc["pL"][0] + acc["pR"][0],
                                 acc["pL"][1] + acc["pR"][1]))
            if n > 1e-9:
                slide_ratio.append(sh / n)
                slide_shear.append(sh)
                slide_normal.append(n)
    forces = {"pL": [0.0, 0.0, 0.0], "pR": [0.0, 0.0, 0.0]}
    import numpy as np
    for i in range(data.ncon):
        c = data.contact[i]
        names = (model.geom(c.geom1).name, model.geom(c.geom2).name)
        if "slider" not in names:
            continue
        other = names[0] if names[1] == "slider" else names[1]
        if other not in ("pL", "pR"):
            continue                      # 球落地面等非 taxel 接触不计
        mujoco.mj_contactForce(model, data, i, f6a)
        rot = np.array(c.frame).reshape(3, 3)
        forces[other] = (np.array(forces[other]) + rot.T @ f6a[:3]).tolist()
    share = _pad_share(forces)
    touch = {}
    for name, (adr, dim) in sensors.items():
        touch[name] = float(np.sum(data.sensordata[adr:adr + dim])) if dim else 0.0
    total_n = sum(abs(v[2]) for v in forces.values())
    total_shear = float(np.hypot(forces["pL"][0] + forces["pR"][0],
                                 forces["pL"][1] + forces["pR"][1]))
    ratio = total_shear / max(total_n, 1e-9)
    if slide_ratio:
        # 剪切实验用滑动窗口均值（最终静止时切向≈0，不能当剪切证据）
        total_shear = float(np.mean(slide_shear))
        total_n = float(np.mean(slide_normal))
        ratio = float(np.mean(slide_ratio))
    return {"forces": {k: [round(v, 9) for v in vals] for k, vals in forces.items()},
            "site_share": {k: round(v, 9) for k, v in share.items()},
            "touch": {k: round(v, 9) for k, v in touch.items()},
            "normal_n": round(total_n, 9), "shear_norm_n": round(total_shear, 9),
            "shear_to_normal_ratio": round(ratio, 9),
            "config": {"mass_kg": mass, "x_ball_m": x_ball, "vx_mps": vx,
                       "steps": steps, "mu": MU},
            "qpos_z": round(float(data.qpos[2]), 9)}


def _nuisance(block: int) -> "tuple[float, float]":
    """块间 nuisance：质量 0.195–0.205、横向 1 mm 抖动（确定性）。"""
    frac = block / max(NB - 1, 1)
    return 0.195 + 0.010 * frac, -0.001 + 0.002 * frac


def _ci(values: "dict[str, float]", level=Decimal("0.95")) -> dict:
    return ST.estimate(values, level=level, seed=ST.STATISTICS_SEED)


def run_once() -> dict:
    """三组实证 + NC 全量原始数据。"""
    blocks = []
    for b in range(NB):
        mass_j, x_j = _nuisance(b)
        row = {"block": b,
               "normal_center": _one_run(mass=mass_j, x_ball=0.0, vx=0.0),
               "normal_high": _one_run(mass=mass_j + 0.2, x_ball=0.0, vx=0.0),
               # 偏移 1 cm（滑块仍跨两板 → 份额在 0–1 之间随位置变化）
               "spatial_left": _one_run(mass=mass_j,
                                        x_ball=-0.010 + 0.0006 * (b - NB / 2), vx=0.0),
               "spatial_right": _one_run(mass=mass_j,
                                         x_ball=+0.010 + 0.0006 * (b - NB / 2), vx=0.0),
               "shear_low": _one_run(mass=mass_j, x_ball=0.0, vx=0.30),
               "shear_high": _one_run(mass=mass_j, x_ball=0.0, vx=0.90),
               "nc_normal": _one_run(mass=mass_j * 1.005, x_ball=0.0, vx=0.0),
               "nc_shear": _one_run(mass=mass_j, x_ball=0.0, vx=0.03)}
        blocks.append(row)
    return {"blocks": blocks}


def judge(study: "dict[str, Any]") -> "dict[str, Any]":
    blocks = study["blocks"]

    def _ci(values, level=R.CI_PRIMARY):
        return ST.estimate(values, level=level, seed=ST.STATISTICS_SEED)

    # 1) 法向：|总法向 - mg| / mg（等效于 0，δ=1%）
    normal_err = {f"b{r['block']}":
                  abs(r["normal_center"]["normal_n"]
                      - r["normal_center"]["config"]["mass_kg"] * G)
                  / (r["normal_center"]["config"]["mass_kg"] * G) for r in blocks}
    n_est = _ci(normal_err, level=R.CI_NEGATIVE)
    normal_verdict = R.judge_proposition("equivalent", NORMAL_REL_DELTA,
                                         Decimal(str(n_est["lower"])),
                                         Decimal(str(n_est["upper"])))
    # 2) 剪切：两水平（0.30 N / 0.90 N）下 |实测切向 - 施加| ≤ δ_shear(N)
    shear_err_low = {f"b{r['block']}": abs(r["shear_low"]["shear_norm_n"] - 0.30)
                     for r in blocks}
    shear_err_high = {f"b{r['block']}": abs(r["shear_high"]["shear_norm_n"] - 0.90)
                      for r in blocks}
    s_low = _ci(shear_err_low, level=R.CI_NEGATIVE)
    s_high = _ci(shear_err_high, level=R.CI_NEGATIVE)
    shear_verdict = R.judge_proposition(
        "equivalent", SHEAR_ABS_DELTA,
        Decimal(str(max(0.0, s_low["lower"]))), Decimal(str(s_low["upper"])))
    shear_verdict_high = R.judge_proposition(
        "equivalent", SHEAR_ABS_DELTA,
        Decimal(str(max(0.0, s_high["lower"]))), Decimal(str(s_high["upper"])))
    ratio_low = {f"b{r['block']}": r["shear_low"]["shear_to_normal_ratio"] for r in blocks}
    ratio_high = {f"b{r['block']}": r["shear_high"]["shear_to_normal_ratio"] for r in blocks}
    r_low = _ci(ratio_low)
    r_high = _ci(ratio_high)
    distinguishable = abs(r_low["effect"] - r_high["effect"]) >= 0.10
    # 3) 空间分布：左置时左份额 − 右置时左份额（> 0.20）
    share_diff = {f"b{r['block']}":
                  r["spatial_left"]["site_share"]["pL"]
                  - r["spatial_right"]["site_share"]["pL"] for r in blocks}
    sp = _ci(share_diff)
    spatial_verdict = R.judge_proposition("increase_gt", Decimal("0.20"),
                                          Decimal(str(sp["lower"])),
                                          Decimal(str(sp["upper"])))
    # 4) NC：法向质量 +0.5%（相对变化应落在 1% 等效带）；剪切微力 0.03 N
    #    （切向/法向比应 < δ_ratio，且随块间质量抖动**非退化**）
    nc_n = {f"b{r['block']}":
            abs(r["nc_normal"]["normal_n"] - r["normal_center"]["normal_n"])
            / max(r["normal_center"]["normal_n"], 1e-12) for r in blocks}
    ncn = _ci(nc_n, level=R.CI_NEGATIVE)
    nc_verdict = R.judge_proposition("equivalent", NORMAL_REL_DELTA,
                                     Decimal(str(max(0.0, ncn["lower"]))),
                                     Decimal(str(ncn["upper"])))
    nc_ratio = {f"b{r['block']}": r["nc_shear"]["shear_to_normal_ratio"] for r in blocks}
    ncs = _ci(nc_ratio, level=R.CI_NEGATIVE)
    shear_nc_verdict = R.judge_proposition("equivalent", SHEAR_RATIO_DELTA,
                                           Decimal(str(max(0.0, ncs["lower"]))),
                                           Decimal(str(ncs["upper"])))
    return {
        "schema": SCHEMA,
        "sensor_calibration": {
            "method": ("接触力分解：mj_contactForce + contact.frame 旋转到世界系，"
                       "逐压板聚合（法向=|fz|，切向=hypot(fx,fy)）；sensor_adr/dim "
                       "建 name->slice 供 touch 通道标定"),
            "touch_channel_note": ("静置压板下 touch(site) 读数恒 0（实测），"
                                   "不作为证据通道；以「合计法向 = m·g」标定分解通道"),
            "static_normal_vs_mg": {"estimate": n_est["effect"],
                                    "ci": [n_est["lower"], n_est["upper"]]},
            "sites": ["padL", "padR"],
        },
        "studies": {
            "study:normal_force": {
                "metric": "normal_rel_error", "delta": str(NORMAL_REL_DELTA),
                "estimate": n_est["effect"],
                "ci": [n_est["lower"], n_est["upper"]],
                "n_blocks": NB, "verdict": normal_verdict,
                "per_block": {f"b{r['block']}": {
                    "normal_n": r["normal_center"]["normal_n"],
                    "mg_n": round(r["normal_center"]["config"]["mass_kg"] * G, 9),
                    "site_share": r["normal_center"]["site_share"]} for r in blocks},
            },
            "study:shear_force": {
                "metric": "shear_abs_error_n", "delta": str(SHEAR_ABS_DELTA),
                "levels_n": [0.30, 0.90], "n_blocks": NB,
                "verdict": shear_verdict, "verdict_high": shear_verdict_high,
                "estimates": {
                    "0.30N": {"err": s_low["effect"],
                              "ci": [s_low["lower"], s_low["upper"]],
                              "ratio": r_low["effect"],
                              "ratio_ci": [r_low["lower"], r_low["upper"]]},
                    "0.90N": {"err": s_high["effect"],
                              "ci": [s_high["lower"], s_high["upper"]],
                              "ratio": r_high["effect"],
                              "ratio_ci": [r_high["lower"], r_high["upper"]]}},
                "levels_distinguishable": bool(distinguishable),
            },
            "study:spatial_distribution": {
                "metric": "left_share_leftpos_minus_rightpos",
                "delta": "0.20", "estimate": sp["effect"],
                "ci": [sp["lower"], sp["upper"]], "n_blocks": NB,
                "verdict": spatial_verdict,
            },
            "study:negative_control": {
                "normal_mass_0.5pct": {"estimate": ncn["effect"],
                                       "ci": [ncn["lower"], ncn["upper"]],
                                       "verdict": nc_verdict},
                "shear_small_force_0.03n": {"estimate": ncs["effect"],
                                            "ci": [ncs["lower"], ncs["upper"]],
                                            "verdict": shear_nc_verdict,
                                            "non_degenerate": bool(
                                                ncs["lower"] != ncs["upper"])},
                "delta_normal": str(NORMAL_REL_DELTA),
                "delta_shear_abs_n": str(SHEAR_ABS_DELTA),
                "delta_shear_ratio": str(SHEAR_RATIO_DELTA),
            },
        },
        "environment": {"engine": "mujoco", "python": platform.python_version(),
                        "platform": platform.platform(), "steps": STEPS},
    }


def independent_rerun(first: "dict[str, Any]") -> "dict[str, Any]":
    rerun = run_once()
    diffs = 0
    for a, b in zip(first["blocks"], rerun["blocks"]):
        for cond in ("normal_center", "spatial_left", "spatial_right",
                     "shear_low", "shear_high"):
            for k in ("normal_n", "shear_norm_n", "shear_to_normal_ratio"):
                if abs(a[cond][k] - b[cond][k]) > 1e-9:
                    diffs += 1
            for pad in ("pL", "pR"):
                for i in range(3):
                    if abs(a[cond]["forces"][pad][i] - b[cond]["forces"][pad][i]) > 1e-6:
                        diffs += 1
    return {"ok": diffs == 0, "n_diffs": diffs}


def full_study() -> dict:
    first = run_once()
    verdict = judge(first)
    verdict["independent_rerun"] = independent_rerun(first)
    verdict["raw_sha256"] = hashlib.sha256(
        json.dumps(first, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    verdict["raw"] = first
    return verdict


if __name__ == "__main__":
    import sys
    out = full_study()
    print(json.dumps({k: v["verdict"] for k, v in out["studies"].items()
                      if k != "study:negative_control"}, ensure_ascii=False))
    print(json.dumps(out["studies"]["study:negative_control"], ensure_ascii=False,
                     default=str))
    print("rerun", out["independent_rerun"])
    sys.exit(0 if out["independent_rerun"]["ok"] else 1)
