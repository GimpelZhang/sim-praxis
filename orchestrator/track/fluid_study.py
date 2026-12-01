"""T2-5 流体最小实证（Genesis SPH + 刚体耦合；宿主零 LLM）。

**独立新实例**（S2g 预注册的参考正控；不继承 Task8 的「85% 入杯率」口径，
也不用其壶/杯网格与 8 轮修复帽）：

* 场景：静水池外一块**溃坝液柱**（SPH）冲击水中的**刚体桨**（Rigid Box）。
  这是「流体-刚体耦合最小实证」，**不是**人形机器人厨房倒水全任务（边界见报告/LOCK）。
* 三组度量：流体真的在动（前沿推进）、刚体真的被流体推动（耦合位移）、
  位移随液柱高度**载荷两水平可区分**。
* 负控与控制：
  - ``no_fluid``：同场景仅刚体 → 位移必须 ≈0（≤1 mm）。**只覆盖 paddle_dx_m**，
    不覆盖 front_advance_m（无流体时前沿无定义）——覆盖范围写进判词与报告；
  - ``subthreshold_load_perturbation``：液柱 **+5% 高度**的**亚阈扰动对照**
    （不是 no-op）→ 位移差必须落在 5 mm 等效带内，且 CI 非退化；
  - ``sensitivity_calibration``：**+50% 高度**（0.15 m）作为灵敏度锚点 →
    位移差必须 >5 mm（证明等效带不空虚）。
* 样本量：每条件 **NB=8** 个 block（seed 0..7，初始位置抖动逐 seed 不同，
  ±0.5 mm 线性铺开）；无流体/亚阈/灵敏度锚点与主条件同 NB。样本量写进 LOCK，
  **不得事后补 block**。

**后端分工与跨后端门（design 2026-12-01 裁决）**

* 科学比对跑 **CPU 后端**：Genesis 1.3.3 的 GPU SPH 归约跨进程**不逐位一致**
  （实测同场景两次 |Δpaddle_dx|≈1.4e-5 m、|Δfront|≈6e-5 m；
  ``use_deterministic_algorithms=True`` 也消不掉），CPU 后端实测两次运行**逐值相同**。
* GPU 后端**同样跑全部 NB=8 的五个条件**（不是只跑 2 个 seed），与 CPU 同 seed 比对：
  ① 每个科学指标的 |GPU−CPU| 必须落在预注册容差内（取对应 δ 的 1/5：
  front 0.006 m、dx 0.002 m——理由：后端偏差不可能翻转判词）；
  ② 六个判词在 CPU 与 GPU 上必须完全一致。不满足则跨后端门 FAIL → 不得签字。
* 性能量：GPU 全部 8 个 seed 计时（median + 范围），CPU 同样；实时比 = 仿真步进总量 /
  **同一次运行**的墙钟（不混用分子分母）。``study:performance`` 仍是 **MEASURED**
  （描述性），不以 >0 冒充「实时/高效」——实测两个后端都 <1，如实登记慢于实时。

* 独立复跑：新进程、无缓存（``subprocess`` 直跑 ``--scene``，不复用任何产物），
  全部 CPU block 逐值 1e-9 比对；性能量不参与逐位比对。

Genesis 1.3.3 只允许 ``gs.init`` 一次/进程，故**每 block 一个子进程**；
父进程只做聚合与判词（纯函数 ``judge`` 可单测）。
"""
from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np

from orchestrator.rsi_r1 import rubric as R
from orchestrator.rsi_r1 import statistics as ST

SCHEMA = "simpraxis.rsi_s2g.fluid_study.v1"
ENGINE = "genesis-world==1.3.3"

PARTICLE_SIZE = 0.01          # m（液柱 0.10³ → 1000 粒子；0.20 高 → 2000）
DT = 4e-4                     # s（Genesis SPH 子步）
SUBSTEPS = 28                 # 每帧子步数（1 帧 ≈ 1.12e-2 s）
FRAMES = 60                   # 每 block 步进帧数
WARMUP = 5                    # 计时前预热帧（排除首调 kernel 编译）
NB = 8                        # 每条件 block 数（seed 0..NB-1；LOCK 冻结）
PADDLE_X = -0.06              # 刚体桨初始 x（液柱 x∈[-0.20,-0.10] 正前方）
PADDLE_SIZE = (0.02, 0.10, 0.06)
PADDLE_Z = 0.035
COLUMN_X = -0.15
COLUMN_SIZE = (0.10, 0.10)
JITTER_M = 5e-4               # 初始位置抖动半幅（逐 seed 线性铺开，见 jitter_for）

H_LOW = 0.10                  # 载荷两水平：液柱高度
H_HIGH = 0.20
H_SUBTHRESHOLD = 0.105        # 亚阈扰动（+5% 高度；不是 no-op）
H_SENSITIVITY = 0.15          # 灵敏度锚点（+50% 高度）

#: 预注册判据（参考正控定稿后冻结；注释、常量与 LOCK 三处必须一致）。
FRONT_MIN_M = Decimal("0.03")       # 前沿推进最小可辨量（参考跑：低载 0.048 / 高载 0.178）
COUPLING_MIN_M = Decimal("0.010")   # 刚体耦合位移最小可辨量（参考跑：低载 0.049）
LOAD_DIFF_MIN_M = Decimal("0.005")  # 两水平位移差最小可辨量（参考跑：0.021）
NC_NOFLUID_DELTA_M = Decimal("0.001")       # 无流体位移必须 ≤ 1 mm
NC_SUBTHRESHOLD_DELTA_M = Decimal("0.005")  # 亚阈扰动位移差必须 ≤ 5 mm（与灵敏度锚点同界）

#: 跨后端容差 = 对应 δ 的 1/5（后端偏差不得大到能翻转判词）。
CROSS_BACKEND_FRONT_TOL_M = FRONT_MIN_M / 5     # 0.006 m
CROSS_BACKEND_DX_TOL_M = COUPLING_MIN_M / 5     # 0.002 m

RC_OK = 0
RC_NOT_READY = 2

CONDITIONS = ("low", "high", "subthreshold", "sensitivity", "nc")
_PLAN = (("low", H_LOW), ("high", H_HIGH), ("subthreshold", H_SUBTHRESHOLD),
         ("sensitivity", H_SENSITIVITY), ("nc", None))
_VERDICT_KEYS = ("front", "couple", "contrast", "nc_nofluid", "nc_sub",
                 "sensitivity")


# ---------------------------------------------------------------------------
# 子进程：单场景
# ---------------------------------------------------------------------------
def jitter_for(seed: int, nb: int = NB) -> float:
    """逐 seed 不同的初始位置抖动：±JITTER_M 线性铺开（nb=1 时取 0）。"""
    if nb <= 1:
        return 0.0
    return JITTER_M * (2.0 * seed / (nb - 1) - 1.0)


def _np(value: Any) -> "np.ndarray":
    return np.asarray(value.detach().cpu().numpy() if hasattr(value, "detach") else value,
                      dtype=float)


def run_scene(*, height: "float | None", seed: int, frames: int = FRAMES,
              paddle_x: float = PADDLE_X, nb: int = NB,
              backend: str = "cpu") -> dict:
    """在**本进程**建一个场景并步进（必须由子进程调用：gs.init 只允许一次）。"""
    import genesis as gs
    import inspect as _inspect
    import torch

    _backend = gs.cpu if backend == "cpu" else gs.gpu
    _kw: "dict[str, Any]" = {"backend": _backend, "seed": seed}
    # GPU 上尝试确定性算法（实测仍不能逐位复现；保留开关以留痕：无效本身是证据）
    if backend == "gpu" and "use_deterministic_algorithms" in \
            _inspect.signature(gs.init).parameters:
        _kw["use_deterministic_algorithms"] = True
    gs.init(**_kw)
    jitter = jitter_for(seed, nb)
    scene = gs.Scene(
        sim_options=gs.options.SimOptions(dt=DT, substeps=1),
        sph_options=gs.options.SPHOptions(
            particle_size=PARTICLE_SIZE,
            lower_bound=(-1.0, -1.0, 0.0), upper_bound=(1.0, 1.0, 1.0)),
        show_viewer=False,
    )
    scene.add_entity(gs.morphs.Plane())
    liquid = None
    if height is not None:
        liquid = scene.add_entity(
            material=gs.materials.SPH.Liquid(),
            morph=gs.morphs.Box(
                pos=(COLUMN_X + jitter, 0.0, height / 2 + 0.005),
                size=(COLUMN_SIZE[0], COLUMN_SIZE[1], height)))
    paddle = scene.add_entity(
        material=gs.materials.Rigid(),
        morph=gs.morphs.Box(pos=(paddle_x, 0.0, PADDLE_Z), size=PADDLE_SIZE))
    scene.build()

    n = int(getattr(liquid, "n_particles", 0)) if liquid is not None else 0
    p0 = _np(liquid.get_particles_pos()) if liquid is not None else None
    r0 = _np(paddle.get_pos())

    for _ in range(min(WARMUP, frames)):
        for _ in range(SUBSTEPS):
            scene.step()
    t0 = time.perf_counter()
    for _ in range(frames):
        for _ in range(SUBSTEPS):
            scene.step()
    wall = time.perf_counter() - t0

    r1 = _np(paddle.get_pos())
    out: "dict[str, Any]" = {
        "height_m": height, "seed": seed, "jitter_m": round(jitter, 9),
        "backend": backend, "n_particles": n, "frames": frames,
        "wall_s": round(wall, 4),
        "sim_s": round(frames * SUBSTEPS * DT, 6),
        "steps_per_s": round(frames * SUBSTEPS / wall, 1) if wall else None,
        "realtime_ratio": round(frames * SUBSTEPS * DT / wall, 4) if wall else None,
        "paddle_dx_m": round(float(r1[0] - r0[0]), 9),
        "paddle_dz_m": round(float(r1[2] - r0[2]), 9),
        "vram_peak_gb": (round(torch.cuda.max_memory_allocated() / 2**30, 4)
                         if backend == "gpu" else 0.0),
        "gpu": torch.cuda.get_device_name(0),
        "genesis": getattr(gs, "__version__", "?"),
        "torch": torch.__version__,
    }
    if liquid is not None:
        p1 = _np(liquid.get_particles_pos())
        out.update({
            "front_x_start_m": round(float(p0[:, 0].max()), 9),
            "front_x_end_m": round(float(p1[:, 0].max()), 9),
            "front_advance_m": round(float(p1[:, 0].max() - p0[:, 0].max()), 9),
            "z_mean_end_m": round(float(p1[:, 2].mean()), 9),
            "finite": bool(np.isfinite(p1).all()),
        })
    else:
        out["finite"] = True
    return out


def _spawn_scene(*, height: "float | None", seed: int, frames: int = FRAMES,
                 nb: int = NB, backend: str = "cpu") -> dict:
    """子进程跑一个场景；返回其 JSON（失败抛 RuntimeError，不静默降级）。"""
    cmd = [sys.executable, "-m", "orchestrator.track.fluid_study", "--scene",
           "none" if height is None else repr(float(height)), str(seed), str(frames),
           str(nb), backend]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3600,
                          cwd=str(Path(__file__).resolve().parents[2]))
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
    if proc.returncode != 0 or not lines:
        tail = " | ".join(proc.stderr.strip().splitlines()[-3:])
        raise RuntimeError(f"场景失败 rc={proc.returncode} h={height} seed={seed}: {tail}")
    return json.loads(lines[-1])


# ---------------------------------------------------------------------------
# 聚合
# ---------------------------------------------------------------------------
def _run_all(*, frames: int, nb: int, backend: str, jobs: int) -> "dict[str, list[dict]]":
    """跑五个条件各 nb 个 seed；场景彼此独立、各自子进程，并发只影响墙钟。"""
    from concurrent.futures import ThreadPoolExecutor

    blocks: "dict[str, list[dict]]" = {k: [] for k in CONDITIONS}
    tasks = [(key, height, seed) for seed in range(nb) for key, height in _PLAN]
    with ThreadPoolExecutor(max_workers=max(1, int(jobs))) as pool:
        futures = [(key, pool.submit(_spawn_scene, height=height, seed=seed,
                                     frames=frames, nb=nb, backend=backend))
                   for key, height, seed in tasks]
        for key, fut in futures:
            blocks[key].append(fut.result())
    for key in CONDITIONS:
        blocks[key].sort(key=lambda r: r["seed"])
    return blocks


def run_study(*, frames: int = FRAMES, nb: int = NB, backend: str = "cpu",
              gpu_blocks: bool = True, jobs: int = 4) -> dict:
    """CPU 跑全部科学 block；GPU 同样跑全部 block（跨后端门用）。"""
    blocks = _run_all(frames=frames, nb=nb, backend=backend, jobs=jobs)
    gpu = _run_all(frames=frames, nb=nb, backend="gpu", jobs=jobs) if gpu_blocks else {}
    return {"blocks": blocks, "gpu_blocks": gpu}


# ---------------------------------------------------------------------------
# 判词（纯函数）
# ---------------------------------------------------------------------------
def _ci(values: "dict[str, float]", level: float = R.CI_PRIMARY) -> dict:
    return ST.estimate(values, level=level, seed=ST.STATISTICS_SEED)


def _non_degenerate(ci: dict) -> bool:
    return bool(ci["lower"] != ci["upper"])


def _verdicts(blocks: "dict[str, list[dict]]") -> dict:
    """给定同结构 block（CPU 或 GPU），算六个判词与区间。"""
    low, high = blocks["low"], blocks["high"]
    sub, sens, nc = blocks["subthreshold"], blocks["sensitivity"], blocks["nc"]

    front_low = {f"s{r['seed']}": r["front_advance_m"] for r in low}
    front_high = {f"s{r['seed']}": r["front_advance_m"] for r in high}
    f_low, f_high = _ci(front_low), _ci(front_high)
    v_front_low = R.judge_proposition("increase_gt", FRONT_MIN_M,
                                      Decimal(str(f_low["lower"])),
                                      Decimal(str(f_low["upper"])))
    v_front_high = R.judge_proposition("increase_gt", FRONT_MIN_M,
                                       Decimal(str(f_high["lower"])),
                                       Decimal(str(f_high["upper"])))
    v_front = ("REFUTED" if "REFUTED" in (v_front_low, v_front_high)
               else "SUPPORTED" if v_front_low == v_front_high == "SUPPORTED"
               else "INCONCLUSIVE")

    dx_low = {f"s{r['seed']}": r["paddle_dx_m"] for r in low}
    dx_high = {f"s{r['seed']}": r["paddle_dx_m"] for r in high}
    d_low, d_high = _ci(dx_low), _ci(dx_high)
    v_couple = R.judge_proposition("increase_gt", COUPLING_MIN_M,
                                   Decimal(str(d_low["lower"])),
                                   Decimal(str(d_low["upper"])))

    diff = {f"s{h['seed']}": h["paddle_dx_m"] - l["paddle_dx_m"]
            for h, l in zip(high, low)}
    dd = _ci(diff)
    v_contrast = R.judge_proposition("increase_gt", LOAD_DIFF_MIN_M,
                                     Decimal(str(dd["lower"])),
                                     Decimal(str(dd["upper"])))

    nc_dx = {f"s{r['seed']}": abs(r["paddle_dx_m"]) for r in nc}
    n1 = _ci(nc_dx, level=R.CI_NEGATIVE)
    v_nc_nofluid = R.judge_proposition(
        "equivalent", NC_NOFLUID_DELTA_M,
        Decimal(str(max(0.0, n1["lower"]))), Decimal(str(n1["upper"])))

    sub_diff = {f"s{s['seed']}": abs(s["paddle_dx_m"] - l["paddle_dx_m"])
                for s, l in zip(sub, low)}
    n2 = _ci(sub_diff, level=R.CI_NEGATIVE)
    v_nc_sub = R.judge_proposition(
        "equivalent", NC_SUBTHRESHOLD_DELTA_M,
        Decimal(str(max(0.0, n2["lower"]))), Decimal(str(n2["upper"])))

    sens_diff = {f"s{s['seed']}": s["paddle_dx_m"] - l["paddle_dx_m"]
                 for s, l in zip(sens, low)}
    n3 = _ci(sens_diff)
    v_sensitivity = R.judge_proposition("increase_gt", NC_SUBTHRESHOLD_DELTA_M,
                                        Decimal(str(n3["lower"])),
                                        Decimal(str(n3["upper"])))
    return {
        "front": v_front, "front_low": v_front_low, "front_high": v_front_high,
        "couple": v_couple, "contrast": v_contrast, "nc_nofluid": v_nc_nofluid,
        "nc_sub": v_nc_sub, "sensitivity": v_sensitivity,
        "ci": {"front_low": f_low, "front_high": f_high, "dx_low": d_low,
               "dx_high": d_high, "contrast": dd, "nc_nofluid": n1,
               "nc_sub": n2, "sensitivity": n3,
               "nc_sub_non_degenerate": _non_degenerate(n2)},
    }


def _perf(rows: "list[dict]") -> dict:
    rtf = [r["realtime_ratio"] for r in rows if r.get("realtime_ratio")]
    sps = [r["steps_per_s"] for r in rows if r.get("steps_per_s")]
    if not rtf or not sps:
        return {"n_runs": 0}
    return {"n_runs": len(rtf),
            "median_realtime_ratio": round(float(np.median(rtf)), 4),
            "realtime_ratio_range": [round(float(min(rtf)), 4),
                                     round(float(max(rtf)), 4)],
            "median_steps_per_s": round(float(np.median(sps)), 1),
            "steps_per_s_range": [round(float(min(sps)), 1),
                                  round(float(max(sps)), 1)]}


def _cross_backend(cpu: "dict[str, list[dict]]", gpu: "dict[str, list[dict]]",
                   v_cpu: dict, v_gpu: dict) -> dict:
    """跨后端门：逐指标 |GPU−CPU| ≤ δ/5，且六个判词完全一致。"""
    dx_diffs, front_diffs = [], []
    for key in CONDITIONS:
        for a, b in zip(cpu[key], gpu[key]):
            dx_diffs.append(abs(a["paddle_dx_m"] - b["paddle_dx_m"]))
            if "front_advance_m" in a:
                front_diffs.append(abs(a["front_advance_m"] - b["front_advance_m"]))
    max_dx = max(dx_diffs) if dx_diffs else None
    max_front = max(front_diffs) if front_diffs else None
    metrics_ok = (max_dx is not None and max_front is not None
                  and max_dx <= float(CROSS_BACKEND_DX_TOL_M)
                  and max_front <= float(CROSS_BACKEND_FRONT_TOL_M))
    verdicts_equal = all(v_cpu[k] == v_gpu[k] for k in _VERDICT_KEYS)
    # 派生量的后端差（判词一致只说明没翻转，不说明离阈值多远）
    derived = {}
    for name, key in (("paired_contrast_m", "contrast"),
                      ("subthreshold_m", "nc_sub"),
                      ("sensitivity_m", "sensitivity")):
        a, b = v_cpu["ci"][key], v_gpu["ci"][key]
        derived[name] = {"cpu": round(float(a["effect"]), 9),
                         "gpu": round(float(b["effect"]), 9),
                         "gpu_minus_cpu": round(float(b["effect"] - a["effect"]), 9)}
    # CPU 判词 CI 边界到 δ 的距离（余量；<=δ/5 视为贴近阈值，报给审查者）
    def _m(lower, delta):
        return round(float(lower) - float(delta), 9)

    def _m_up(upper, delta):
        return round(float(delta) - float(upper), 9)

    margins = {
        "front": {"bound": "ci_lower", "delta": str(FRONT_MIN_M),
                  "margin_m": _m(v_cpu["ci"]["front_low"]["lower"], FRONT_MIN_M)},
        "couple": {"bound": "ci_lower", "delta": str(COUPLING_MIN_M),
                   "margin_m": _m(v_cpu["ci"]["dx_low"]["lower"], COUPLING_MIN_M)},
        "contrast": {"bound": "ci_lower", "delta": str(LOAD_DIFF_MIN_M),
                     "margin_m": _m(v_cpu["ci"]["contrast"]["lower"],
                                    LOAD_DIFF_MIN_M)},
        "nc_subthreshold": {"bound": "ci_upper",
                            "delta": str(NC_SUBTHRESHOLD_DELTA_M),
                            "margin_m": _m_up(v_cpu["ci"]["nc_sub"]["upper"],
                                              NC_SUBTHRESHOLD_DELTA_M)},
        "sensitivity": {"bound": "ci_lower",
                        "delta": str(NC_SUBTHRESHOLD_DELTA_M),
                        "margin_m": _m(v_cpu["ci"]["sensitivity"]["lower"],
                                       NC_SUBTHRESHOLD_DELTA_M)},
    }
    for name, row in margins.items():
        row["near_threshold"] = bool(
            row["margin_m"] <= float(Decimal(row["delta"]) / 5))
    near_tol = {
        "dx": (max_dx is not None
               and max_dx >= 0.8 * float(CROSS_BACKEND_DX_TOL_M)),
        "front": (max_front is not None
                  and max_front >= 0.8 * float(CROSS_BACKEND_FRONT_TOL_M)),
    }
    return {
        "derived_effects": derived,
        "delta_margins": margins,
        "near_tolerance": near_tol,
        "max_abs_dx_diff_m": round(max_dx, 9) if max_dx is not None else None,
        "max_abs_front_diff_m": round(max_front, 9) if max_front is not None else None,
        "tolerances": {"dx_m": str(CROSS_BACKEND_DX_TOL_M),
                       "front_m": str(CROSS_BACKEND_FRONT_TOL_M),
                       "rule": "容差取对应 δ 的 1/5：后端偏差不足以翻转判词"},
        "metrics_ok": bool(metrics_ok),
        "verdicts_cpu": {k: v_cpu[k] for k in _VERDICT_KEYS},
        "verdicts_gpu": {k: v_gpu[k] for k in _VERDICT_KEYS},
        "verdicts_equal": bool(verdicts_equal),
        "ok": bool(metrics_ok and verdicts_equal),
        "n_compared": len(dx_diffs),
    }


def judge(study: "dict[str, Any]") -> "dict[str, Any]":
    blocks = study["blocks"]
    gpu = study.get("gpu_blocks") or {}
    low, high = blocks["low"], blocks["high"]
    sub, nc = blocks["subthreshold"], blocks["nc"]
    v = _verdicts(blocks)
    ci = v["ci"]

    finite_ok = all(r["finite"] for k in ("low", "high", "subthreshold",
                                          "sensitivity") for r in blocks[k]) \
        and all(r["finite"] for r in nc)

    cross = None
    if gpu:
        finite_gpu = all(r["finite"] for k in CONDITIONS for r in gpu[k])
        cross = _cross_backend(blocks, gpu, v, _verdicts(gpu))
        cross["all_finite"] = bool(finite_gpu)

    perf_gpu = _perf([r for k in ("low", "high") for r in (gpu.get(k) or [])])
    perf_cpu = _perf([r for k in ("low", "high") for r in blocks[k]])
    measured = bool(perf_gpu.get("n_runs")) and bool(perf_cpu.get("n_runs"))

    studies = {
        "study:fluid_dynamics": {
            "metric": "front_advance_m", "delta": str(FRONT_MIN_M), "n_blocks": NB,
            "verdict": v["front"],
            "per_level": {
                "h_0.10": {"estimate": ci["front_low"]["effect"],
                           "ci": [ci["front_low"]["lower"], ci["front_low"]["upper"]],
                           "verdict": v["front_low"]},
                "h_0.20": {"estimate": ci["front_high"]["effect"],
                           "ci": [ci["front_high"]["lower"], ci["front_high"]["upper"]],
                           "verdict": v["front_high"]}},
            "all_finite": finite_ok,
        },
        "study:rigid_fluid_coupling": {
            "metric": "paddle_dx_m", "delta": str(COUPLING_MIN_M), "n_blocks": NB,
            "estimate": ci["dx_low"]["effect"],
            "ci": [ci["dx_low"]["lower"], ci["dx_low"]["upper"]],
            "estimate_high": ci["dx_high"]["effect"],
            "ci_high": [ci["dx_high"]["lower"], ci["dx_high"]["upper"]],
            "verdict": v["couple"],
        },
        "study:coupling_load_contrast": {
            "metric": "paddle_dx_high_minus_low_m",
            "delta": str(LOAD_DIFF_MIN_M), "n_blocks": NB,
            "estimate": ci["contrast"]["effect"],
            "ci": [ci["contrast"]["lower"], ci["contrast"]["upper"]],
            "verdict": v["contrast"],
        },
        "study:negative_control": {
            "no_fluid": {"estimate": ci["nc_nofluid"]["effect"],
                         "ci": [ci["nc_nofluid"]["lower"], ci["nc_nofluid"]["upper"]],
                         "verdict": v["nc_nofluid"],
                         "coverage": {"metric": "paddle_dx_m",
                                      "not_covered": ["front_advance_m"],
                                      "why": "无流体时前沿推进无定义，NC 只覆盖刚体位移"}},
            "subthreshold_load_perturbation": {
                "estimate": ci["nc_sub"]["effect"],
                "ci": [ci["nc_sub"]["lower"], ci["nc_sub"]["upper"]],
                "verdict": v["nc_sub"],
                "non_degenerate": ci["nc_sub_non_degenerate"],
                "perturbation": "+5% 液柱高度（0.105 vs 0.100 m），亚阈扰动对照（非 no-op）"},
            "deltas": {"no_fluid_m": str(NC_NOFLUID_DELTA_M),
                       "subthreshold_m": str(NC_SUBTHRESHOLD_DELTA_M)},
        },
        "study:sensitivity_calibration": {
            "metric": "paddle_dx_sensitivity_minus_low_m",
            "delta": str(NC_SUBTHRESHOLD_DELTA_M), "n_blocks": NB,
            "estimate": ci["sensitivity"]["effect"],
            "ci": [ci["sensitivity"]["lower"], ci["sensitivity"]["upper"]],
            "verdict": v["sensitivity"],
            "note": "+50% 高度锚点：同一 5 mm 界下必须显著——证明亚阈等效带不是空虚判据",
        },
        "study:performance": {
            "metric": "realtime_ratio",
            "verdict": "MEASURED" if measured else "INCONCLUSIVE",
            "backend": "GPU 为主（部署相关），CPU 为复现性参照；两者都 <1 即慢于实时",
            "gpu": perf_gpu, "cpu": perf_cpu,
            "gpu_name": (gpu.get("low") or [{}])[0].get("gpu"),
            "n_particles": {"low": 1000, "high": 2000},
            "timing_scope": ("预热 %d 帧后计时 %d 帧；每帧一次位置回读（宿主诊断需要）；"
                             "含子步 %d、dt %g；实时比=仿真步进总量/同一次运行墙钟"
                             % (WARMUP, FRAMES, SUBSTEPS, DT)),
            "note": ("描述性度量，不是可证伪主张：不以 >0 冒充「实时/高效」。"
                     "两个后端实测都慢于实时。"),
        },
        "study:cross_backend": cross,
    }
    ready = (v["front"] == "SUPPORTED" and v["couple"] == "SUPPORTED"
             and v["contrast"] == "SUPPORTED" and v["nc_nofluid"] == "SUPPORTED"
             and v["nc_sub"] == "SUPPORTED" and ci["nc_sub_non_degenerate"]
             and v["sensitivity"] == "SUPPORTED"
             and finite_ok and measured
             and cross is not None and cross["ok"] and cross["all_finite"])
    return {
        "schema": SCHEMA,
        "engine": ENGINE,
        "scenario": {
            "kind": "dam_break_rigid_paddle",
            "scope_note": ("流体-刚体耦合**最小实证**；不是人形机器人厨房倒水全任务，"
                           "后者未测、写边界"),
            "column": {"x": COLUMN_X, "size_yz": COLUMN_SIZE,
                       "heights_m": [H_LOW, H_HIGH],
                       "subthreshold_height_m": H_SUBTHRESHOLD,
                       "sensitivity_height_m": H_SENSITIVITY},
            "paddle": {"x": PADDLE_X, "size_m": list(PADDLE_SIZE), "z": PADDLE_Z},
            "particle_size_m": PARTICLE_SIZE, "dt_s": DT, "substeps": SUBSTEPS,
            "frames": FRAMES, "n_blocks": NB, "jitter_m": JITTER_M,
            "note": ("S2g 新实例：溃坝液柱冲刚性桨；度量前沿推进、刚体耦合位移、"
                     "载荷两水平、无流体/亚阈两路对照与灵敏度锚点；不继承 Task8 的"
                     "入杯率目标、8 轮帽与 run_5 证据"),
        },
        "reproducibility": {
            "scientific_backend": "cpu",
            "cpu_bitwise_rerun": "见 independent_rerun",
            "gpu_note": ("GPU 后端 SPH 归约跨进程不逐位一致（实测同场景两次 "
                         "|Δpaddle_dx|≈1.4e-5 m、|Δfront|≈6e-5 m；"
                         "use_deterministic_algorithms=True 亦消不掉），故科学比对走 CPU；"
                         "GPU 另跑全部 block 作跨后端门，性能量以 GPU 为准"),
        },
        "studies": studies,
        "design_ready": bool(ready),
        "gap_if_not_ready": (None if ready else
                             "至少一项判词/跨后端门未达设计门槛（见 studies）——"
                             "不应进付费会话"),
        "environment": {"python": platform.python_version(),
                        "platform": platform.platform(),
                        "gpu": (blocks["low"] or [{}])[0].get("gpu"),
                        "genesis": (blocks["low"] or [{}])[0].get("genesis"),
                        "torch": (blocks["low"] or [{}])[0].get("torch")},
    }


def independent_rerun(first: "dict[str, Any]", *, steps: int = FRAMES,
                      nb: int = NB, backend: str = "cpu", jobs: int = 4) -> dict:
    """新进程重跑全部 block，逐值比对耦合位移/前沿推进（1e-9）。

    CPU 后端下 Genesis SPH 逐位可复现（实测 0 差异）；GPU 的逐位比对不作为主张
    （跨后端门另行比较容差与判词一致性）。子进程直跑 ``--scene``，不复用任何缓存/产物。
    """
    rerun = _run_all(frames=steps, nb=nb, backend=backend, jobs=jobs)
    diffs = 0
    compared = 0
    max_delta = 0.0
    for key in CONDITIONS:
        for a, b in zip(first["blocks"][key], rerun[key]):
            for field in ("paddle_dx_m", "paddle_dz_m"):
                compared += 1
                delta = abs(a[field] - b[field])
                max_delta = max(max_delta, delta)
                if delta > 1e-9:
                    diffs += 1
            if "front_advance_m" in a:
                compared += 1
                delta = abs(a["front_advance_m"] - b["front_advance_m"])
                max_delta = max(max_delta, delta)
                if delta > 1e-9:
                    diffs += 1
    return {"ok": diffs == 0, "n_diffs": diffs, "n_compared": compared,
            "max_abs_diff": round(max_delta, 12),
            "note": "性能量（墙钟/实时比/步每秒）不参与逐位比对"}


def full_study(*, frames: int = FRAMES, nb: int = NB, rerun: bool = True,
               backend: str = "cpu", jobs: int = 4) -> dict:
    raw = run_study(frames=frames, nb=nb, backend=backend, jobs=jobs)
    out = judge(raw)
    out["raw_blocks"] = raw["blocks"]
    out["raw_gpu_blocks"] = raw.get("gpu_blocks") or {}
    if rerun:
        out["independent_rerun"] = independent_rerun(raw, steps=frames, nb=nb,
                                                     backend=backend, jobs=jobs)
    return out


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="T2-5 流体最小实证（零 LLM）")
    ap.add_argument("--scene", nargs=5,
                    metavar=("HEIGHT", "SEED", "FRAMES", "NB", "BACKEND"),
                    help="子进程入口：none 或高度；seed；帧数；样本量；cpu|gpu")
    ap.add_argument("--out", default="", help="full_study JSON 落盘路径")
    ap.add_argument("--frames", type=int, default=FRAMES)
    ap.add_argument("--blocks", type=int, default=NB)
    ap.add_argument("--no-rerun", action="store_true")
    ap.add_argument("--backend", default="cpu", choices=("cpu", "gpu"))
    ap.add_argument("--jobs", type=int, default=4, help="并发场景数（只影响墙钟）")
    args = ap.parse_args(argv)

    if args.scene:
        height = None if args.scene[0] == "none" else float(args.scene[0])
        row = run_scene(height=height, seed=int(args.scene[1]),
                        frames=int(args.scene[2]), nb=int(args.scene[3]),
                        backend=args.scene[4])
        print(json.dumps(row, ensure_ascii=False))
        return 0

    out = full_study(frames=args.frames, nb=args.blocks, rerun=not args.no_rerun,
                     backend=args.backend, jobs=args.jobs)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n",
                                  encoding="utf-8")
    print(json.dumps({k: (v or {}).get("verdict") for k, v in out["studies"].items()}
                     | {"cross_backend_ok": (out["studies"].get("study:cross_backend")
                                             or {}).get("ok"),
                        "design_ready": out["design_ready"],
                        "independent_rerun": out.get("independent_rerun")},
                     ensure_ascii=False, indent=2))
    return RC_OK if out["design_ready"] else RC_NOT_READY


if __name__ == "__main__":
    raise SystemExit(main())
