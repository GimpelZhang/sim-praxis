"""D3 冰面/油污 DR **新实例**（R2）：摩擦参数域随机化与外推（零 LLM，Genesis）。

与 KB ``track2_questions/01_ice_floor_humanoid_dr`` 的差异（reference_derivation）：
* 旧件是人类足式 locomotion 的 3 臂 DR；本实例把 **DR 机制**移到最小可测系统
  （方块在平面上的初速滑行），新验证目标是**剂量-响应与外推**：
  - ``dr_effect``：μ 越小滑行距离越大，档间 CI 不重叠；
  - ``dr_extrapolation``：只在 μ∈[0.4,0.8] 采样拟合 d=k/μ，外推到未见油污档
    μ=0.2，要求相对误差 ≤ 阈值——这是新物理/泛化主张，不是原场景换种子；
  - 亚阈 NC：+2% μ（0.816 vs 0.800）距离差落在 5% 等效带内；
  - 灵敏度锚点：−50% μ（0.40）距离差必须超出等效带（证明带不空虚）。
* 每 block 独立子进程（Genesis 每进程 ``gs.init`` 一次）；CPU 后端逐位可复现。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile

SCHEMA = "simpraxis.rsi_r2.ice_dr_study.v1"
V0 = 1.0
DT = 0.01
SUBSTEPS = 1
MAX_STEPS = 900
STOP_V = 1e-3
NB = 8
MU_NOMINAL = 0.8
MU_ICE = 0.05
MU_OIL = 0.2
DR_RANGE = (0.4, 0.8)
NC_SUB_MU = 0.816         # +2% 于 nominal（亚阈扰动，低于 5% 等效带）
SENS_MU = 0.40            # −50% 于 nominal（灵敏度锚点）
NC_BAND_REL = 0.05        # 等效带：相对距离差 ≤5%
EXTRAP_MAX_REL_ERR = 0.20

_CHILD = r'''
import json,sys
import numpy as np
import genesis as gs
mus=json.loads(sys.argv[1]); seed=int(sys.argv[2]); v0=float(sys.argv[3])
gs.init(backend=gs.cpu, seed=seed, logging_level='warning')
rows=[]
for mu in mus:
    scene=gs.Scene(sim_options=gs.options.SimOptions(dt=0.01, substeps=1))
    scene.add_entity(gs.morphs.Plane(), material=gs.materials.Rigid(friction=mu))
    box=scene.add_entity(gs.morphs.Box(size=(0.1,0.1,0.1), pos=(0,0,0.05)),
                         material=gs.materials.Rigid(friction=mu))
    scene.build()
    box.set_dofs_velocity(np.array([v0,0,0,0,0,0]))
    v=v0; t=0
    for i in range(900):
        scene.step(); t+=1
        vel=box.get_vel().cpu().numpy().reshape(-1)
        v=float(np.linalg.norm(vel[:2]))
        if v < 1e-3: break
    pos=box.get_pos().cpu().numpy().reshape(-1)
    rows.append({"mu":mu,"seed":seed,"v0":v0,"dist_m":float(pos[0]),
                 "y_m":float(pos[1]),"z_m":float(pos[2]),"steps":t,"v_end":v})
    try:
        scene.destroy()
    except Exception:
        pass
print(json.dumps(rows))
'''


def _all_mus(params: "dict | None" = None) -> "list[float]":
    if params:
        lo, hi = params["dr_range"]
        dr = [round(lo + (hi - lo) * (i + 0.5) / NB, 6) for i in range(NB)]
        return [params["mu_nominal"], params["mu_ice"], params["mu_oil"],
                params["nc_sub_mu"], params["sens_mu"], *dr]
    return [MU_NOMINAL, MU_ICE, MU_OIL, NC_SUB_MU, SENS_MU, *_dr_samples()]


def _seed_rows(seed: int, params: "dict | None" = None) -> "list[dict]":
    v0 = V0 * (1.0 + 0.005 * ((seed % 5) - 2) / 2.0)  # 逐 seed 初速抖动 ±0.5%
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
        fh.write(_CHILD)
        path = fh.name
    try:
        proc = subprocess.run([sys.executable, path, json.dumps(_all_mus(params)),
                               str(seed), repr(v0)],
                              capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            raise RuntimeError(f"genesis child failed seed={seed}: "
                               f"{proc.stderr[-800:]}")
        return json.loads(proc.stdout.strip().splitlines()[-1])
    finally:
        os.unlink(path)


def run_once(params: "dict | None" = None) -> dict:
    """全部 seed 并行（每 seed 一个进程，进程内按 μ 顺序重建场景）。"""
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
        fh.write(_CHILD)
        path = fh.name
    try:
        procs = []
        for seed in range(NB):
            v0 = V0 * (1.0 + 0.005 * ((seed % 5) - 2) / 2.0)
            procs.append(subprocess.Popen(
                [sys.executable, path, json.dumps(_all_mus(params)), str(seed), repr(v0)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        outs = []
        for p in procs:
            out, err = p.communicate(timeout=900)
            if p.returncode != 0:
                raise RuntimeError(f"genesis child failed: {err[-800:]}")
            outs.append(json.loads(out.strip().splitlines()[-1]))
    finally:
        os.unlink(path)
    by_mu: "dict[float, list[dict]]" = {}
    for rows in outs:
        for r in rows:
            by_mu.setdefault(float(r["mu"]), []).append(r)
    p = params or {}
    cond = {"nominal": _cond_from(by_mu[p.get("mu_nominal", MU_NOMINAL)]),
            "ice": _cond_from(by_mu[p.get("mu_ice", MU_ICE)]),
            "oil": _cond_from(by_mu[p.get("mu_oil", MU_OIL)]),
            "nc_sub": _cond_from(by_mu[p.get("nc_sub_mu", NC_SUB_MU)]),
            "sensitivity": _cond_from(by_mu[p.get("sens_mu", SENS_MU)])}
    if params:
        lo, hi = p["dr_range"]
        dr = [_cond_from(by_mu[round(lo + (hi - lo) * (i + 0.5) / NB, 6)])
              for i in range(NB)]
    else:
        dr = [_cond_from(by_mu[mu]) for mu in _dr_samples()]
    return {"conditions": cond, "dr_samples": dr}


def _cond_from(rows: "list[dict]") -> dict:
    ds = [r["dist_m"] for r in rows]
    mean = statistics.fmean(ds)
    sd = statistics.stdev(ds) if len(ds) > 1 else 0.0
    half = 1.96 * sd / math.sqrt(len(ds)) if len(ds) > 1 else 0.0
    return {"mu": rows[0]["mu"], "n": len(ds), "dist_mean_m": round(mean, 6),
            "dist_ci95_m": [round(mean - half, 6), round(mean + half, 6)],
            "dist_sd_m": round(sd, 8), "rows": sorted(rows, key=lambda r: r["seed"])}


def _dr_samples() -> "list[float]":
    lo, hi = DR_RANGE
    return [round(lo + (hi - lo) * (i + 0.5) / NB, 6) for i in range(NB)]


def _rel_diff(a: dict, b: dict) -> float:
    denom = max(abs(a["dist_mean_m"]), 1e-12)
    return abs(a["dist_mean_m"] - b["dist_mean_m"]) / denom


def judge(study: dict) -> dict:
    c = study["conditions"]
    nominal, ice, oil = c["nominal"], c["ice"], c["oil"]
    order_ok = (ice["dist_ci95_m"][0] > oil["dist_ci95_m"][1] > nominal["dist_ci95_m"][1])
    # 外推：d = k/μ，最小二乘拟合 DR 样本后预测 oil
    xs = [1.0 / s["mu"] for s in study["dr_samples"]]
    ys = [s["dist_mean_m"] for s in study["dr_samples"]]
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    var = sum((x - mx) ** 2 for x in xs)
    k = cov / var if var else 0.0
    pred_oil = k / MU_OIL
    rel_err = abs(pred_oil - oil["dist_mean_m"]) / max(abs(oil["dist_mean_m"]), 1e-12)
    extrapolation_ok = rel_err <= EXTRAP_MAX_REL_ERR
    # NC：+5% μ 距离差落在等效带内；灵敏度锚点必须超出带且方向正确（μ 小 → 距离大）
    nc_rel = _rel_diff(nominal, c["nc_sub"])
    sens_rel = _rel_diff(nominal, c["sensitivity"])
    nc_ok = nc_rel <= NC_BAND_REL
    sens_ok = sens_rel > NC_BAND_REL and c["sensitivity"]["dist_mean_m"] > nominal["dist_mean_m"]
    non_degenerate = bool(nc_ok and sens_ok)
    design_ready = bool(order_ok and extrapolation_ok and nc_ok and sens_ok)
    return {
        "schema": SCHEMA, "design_ready": design_ready,
        "studies": {
            "study:dr_effect": {
                "verdict": "SUPPORTED" if order_ok else "REFUTED",
                "conditions": {k: c[k] for k in ("nominal", "ice", "oil")}},
            "study:dr_extrapolation": {
                "verdict": "SUPPORTED" if extrapolation_ok else "REFUTED",
                "fit_k": round(k, 6), "pred_oil_m": round(pred_oil, 6),
                "obs_oil_m": oil["dist_mean_m"],
                "rel_err": round(rel_err, 6),
                "threshold": EXTRAP_MAX_REL_ERR},
            "study:negative_control": {
                "verdict": "SUPPORTED" if nc_ok else "REFUTED",
                "sub_mu": NC_SUB_MU, "nc_rel_diff": round(nc_rel, 6),
                "band": NC_BAND_REL, "sens_mu": SENS_MU,
                "sens_rel_diff": round(sens_rel, 6),
                "sensitivity_ok": sens_ok, "non_degenerate": non_degenerate}},
        "environment": {"engine": "genesis", "backend": "cpu", "dt": DT,
                        "substeps": SUBSTEPS, "v0": V0, "nb": NB,
                        "python": f"{sys.version_info.major}.{sys.version_info.minor}"},
        "reproducibility": "CPU 后端；逐 block 子进程；距离逐位可复现",
    }


def independent_rerun(*, first: dict, params: "dict | None" = None) -> dict:
    """独立复跑：重跑 seed 0 的全部 μ，逐值比对 nominal/oil（1e-9）。"""
    rows = {float(r["mu"]): r for r in _seed_rows(0, params)}
    conds = first["studies"]["study:dr_effect"]["conditions"]
    p = params or {}
    diffs = 0
    checked = {}
    for key, mu in (("nominal", p.get("mu_nominal", MU_NOMINAL)),
                    ("oil", p.get("mu_oil", MU_OIL))):
        first_seed0 = next(r for r in conds[key]["rows"] if int(r["seed"]) == 0)
        a, b = float(rows[mu]["dist_m"]), float(first_seed0["dist_m"])
        checked[key] = {"rerun": a, "first": b}
        if abs(a - b) > 1e-9:
            diffs += 1
    return {"ok": diffs == 0, "n_diffs": diffs, "checked": checked}


def full_study(params: "dict | None" = None) -> dict:
    out = judge(run_once(params))
    out["independent_rerun"] = independent_rerun(first=out, params=params)
    return out


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2 D3 冰面/油污 DR 新实例 study")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    out = full_study()
    text = json.dumps(out, ensure_ascii=False, indent=2)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(text[:2500])
    return 0 if out["design_ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
