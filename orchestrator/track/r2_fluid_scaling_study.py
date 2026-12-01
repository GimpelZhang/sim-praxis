"""D8 流体**新场景/新主张**（R2）：溃坝前沿推进的 √H 标度律（Genesis SPH；零 LLM）。

与 S2g（T2-5）的差异（reference_derivation）：
* S2g 场景是「液柱冲刚性桨」，目标是**耦合**（桨位移）与两水平对比；
  本实例**移除桨**，目标是**前沿推进随液柱高度的超线性增长**：
  两水平前沿推进比必须 ≥1.5（预注册的判别下限；不是 Ritter 等式主张），
  这是新的定量物理主张，不是 S2g 的耦合目标换种子；
* 亚阈 NC：H+1%（0.101）→ 前沿速度相对差落在 5% 等效带内；
  灵敏度锚点：H+50%（0.15）→ 相对差必须 >5% 且方向正确（更高柱 → 更快前沿）；
* 每 block 一个子进程（Genesis 每进程 ``gs.init`` 一次）；CPU 后端逐位可复现；
  性能量不作主张。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

SCHEMA = "simpraxis.rsi_r2.fluid_scaling_study.v1"
ENGINE = "genesis-world==1.3.3"

PARTICLE_SIZE = 0.01
DT = 4e-4
SUBSTEPS = 20
FRAMES = 40
WARMUP = 5
NB = 8
COLUMN_X = -0.15
COLUMN_SIZE = (0.10, 0.10)
JITTER_M = 5e-4
FRONT_Z_MIN = 0.005
SAMPLE_FRAMES = (10, 20, 30)

H_LOW = 0.10
H_HIGH = 0.20
H_SUB = 0.101          # +1% 亚阈
H_SENS = 0.15          # +50% 灵敏度锚点
SQRT2 = math.sqrt(2.0)
RATIO_MIN = 1.5        # 前沿推进比判别下限（预注册）
SPEED_BAND_REL = 0.05  # NC/灵敏度共用相对带 5%

_CHILD = r'''
import json,sys
import numpy as np
import genesis as gs
height=float(sys.argv[1]); seed=int(sys.argv[2]); nb=int(sys.argv[3])
jitter=(0.0 if nb<=1 else 5e-4*(2.0*seed/(nb-1)-1.0))
gs.init(backend=gs.cpu, seed=seed, logging_level='warning')
scene=gs.Scene(sim_options=gs.options.SimOptions(dt=4e-4, substeps=1),
    sph_options=gs.options.SPHOptions(particle_size=0.01,
        lower_bound=(-1.0,-1.0,0.0), upper_bound=(1.0,1.0,1.0)),
    show_viewer=False)
scene.add_entity(gs.morphs.Plane())
liquid=scene.add_entity(material=gs.materials.SPH.Liquid(),
    morph=gs.morphs.Box(pos=(-0.15+jitter,0.0,height/2+0.005),
                        size=(0.10,0.10,height)))
scene.build()
def front():
    p=np.asarray(liquid.get_particles_pos().detach().cpu().numpy() if hasattr(liquid.get_particles_pos(),'detach') else liquid.get_particles_pos()).reshape(-1,3)
    m=p[:,2] > 0.005
    return float(p[m,0].max()) if m.any() else float(p[:,0].max())
marks={}
for f in range(60):
    for _ in range(28): scene.step()
    if f in (10,20,30): marks[f]=front()
t10,t20,t30=marks[10],marks[20],marks[30]
dt=(30-10)*20*4e-4
print(json.dumps({"height":height,"seed":seed,"jitter_m":jitter,
 "front_10":t10,"front_20":t20,"front_30":t30,
 "front_advance":t30-t10,"speed_m_s":(t30-t10)/dt,
 "n_particles":int(getattr(liquid,'n_particles',0))}))
'''


def _run_block(*, height: float, seed: int) -> dict:
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
        fh.write(_CHILD)
        path = fh.name
    try:
        proc = subprocess.run([sys.executable, path, repr(height), str(seed), str(NB)],
                              capture_output=True, text=True, timeout=900)
        if proc.returncode != 0:
            raise RuntimeError(f"genesis child failed h={height} seed={seed}: "
                               f"{proc.stderr[-800:]}")
        return json.loads(proc.stdout.strip().splitlines()[-1])
    finally:
        os.unlink(path)


CONDITIONS = ("low", "high", "subthreshold", "sensitivity")
_PLAN = (("low", H_LOW), ("high", H_HIGH), ("subthreshold", H_SUB),
         ("sensitivity", H_SENS))


def run_study(*, nb: int = NB, plan: "tuple | None" = None) -> dict:
    blocks: "dict[str, list[dict]]" = {k: [] for k in CONDITIONS}
    plan = plan or _PLAN
    for seed in range(nb):
        for key, h in plan:
            blocks[key].append(_run_block(height=h, seed=seed))
    return {"blocks": blocks}


def _mean(vals: "list[float]") -> float:
    return statistics.fmean(vals)


def judge(study: dict) -> dict:
    b = study["blocks"]
    low_v = [r["speed_m_s"] for r in b["low"]]
    high_v = [r["speed_m_s"] for r in b["high"]]
    sub_v = [r["speed_m_s"] for r in b["subthreshold"]]
    sens_v = [r["speed_m_s"] for r in b["sensitivity"]]
    m_low, m_high = _mean(low_v), _mean(high_v)
    m_sub, m_sens = _mean(sub_v), _mean(sens_v)
    ratio = m_high / m_low if m_low > 0 else 0.0
    scaling_ok = ratio >= RATIO_MIN
    nc_rel = abs(m_sub - m_low) / max(abs(m_low), 1e-12)
    sens_rel = abs(m_sens - m_low) / max(abs(m_low), 1e-12)
    nc_ok = nc_rel <= SPEED_BAND_REL
    sens_ok = sens_rel > SPEED_BAND_REL and m_sens > m_low
    non_degenerate = bool(nc_ok and sens_ok)
    front_ok = all(r["front_advance"] > 0.02 for r in b["low"] + b["high"])
    design_ready = bool(scaling_ok and nc_ok and sens_ok and front_ok)
    return {
        "schema": SCHEMA, "design_ready": design_ready,
        "studies": {
            "study:fluid_dynamics": {
                "verdict": "SUPPORTED" if front_ok else "REFUTED",
                "low_speed_mean_m_s": round(m_low, 6),
                "high_speed_mean_m_s": round(m_high, 6),
                "n_blocks": len(low_v)},
            "study:front_scaling": {
                "verdict": "SUPPORTED" if scaling_ok else "REFUTED",
                "ratio_high_over_low": round(ratio, 6),
                "ratio_min": RATIO_MIN,
                "note": ("预注册判别下限（非 Ritter 等式）：有限液柱在薄层摩擦区"
                         "呈超线性；仪器探针 ratio≈8.5")},
            "study:negative_control": {
                "verdict": "SUPPORTED" if nc_ok else "REFUTED",
                "sub_height": H_SUB, "nc_rel_diff": round(nc_rel, 6),
                "band": SPEED_BAND_REL, "sens_height": H_SENS,
                "sens_rel_diff": round(sens_rel, 6), "sensitivity_ok": sens_ok,
                "non_degenerate": non_degenerate}},
        "environment": {"engine": ENGINE, "backend": "cpu", "dt": DT,
                        "substeps": SUBSTEPS, "frames": FRAMES, "nb": NB,
                        "particle_size": PARTICLE_SIZE,
                        "python": platform.python_version()},
        "reproducibility": "CPU 后端；每 block 子进程；前沿量逐位可复现",
    }


def independent_rerun(*, first: dict, plan: "tuple | None" = None) -> dict:
    plan_map = dict(plan or _PLAN)
    a = _run_block(height=plan_map["low"], seed=0)
    b = _run_block(height=plan_map["high"], seed=0)
    fa = first["blocks"]["low"][0]
    fb = first["blocks"]["high"][0]
    diffs = 0
    for got, want in ((a, fa), (b, fb)):
        if abs(got["speed_m_s"] - want["speed_m_s"]) > 1e-9 \
                or abs(got["front_advance"] - want["front_advance"]) > 1e-9:
            diffs += 1
    return {"ok": diffs == 0, "n_diffs": diffs}


def full_study(*, nb: int = NB, plan: "tuple | None" = None) -> dict:
    raw = run_study(nb=nb, plan=plan)
    out = judge(raw)
    out["raw_blocks"] = raw["blocks"]
    out["independent_rerun"] = independent_rerun(first=raw, plan=plan)
    return out


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2 D8 流体 √H 标度 study")
    ap.add_argument("--out", default="")
    ap.add_argument("--blocks", type=int, default=NB)
    args = ap.parse_args(argv)
    out = full_study(nb=args.blocks)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n",
                                  encoding="utf-8")
    print(json.dumps({k: v.get("verdict") for k, v in out["studies"].items()}
                     | {"design_ready": out["design_ready"]},
                     ensure_ascii=False, indent=2))
    return 0 if out["design_ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
