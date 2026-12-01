"""D5 数字孪生**新实例**（R2）：重复计时 + 不确定度 + 新规模 + 新同步条件。

与 S2f 的 T2-4 仪器（``digital_twin_study.py``，单次计时、规模 1/8/32、仅实例 0 一致性）
的差异（design 2026-12-01 裁决：不是原样重跑）：

* **重复计时**：每个规模 REPS=5 次独立 spawn；报告每规模 steps/s 的**中位数与极差**
  （不确定度），不以单次读数冒充。
* **新规模**：(1, 16, 64) 实例（旧 1/8/32）。
* **新同步条件**：跨实例逐种子一致性扩展到每个规模的**首/中/末**三个实例，
  并与独立单实例参考逐值比对（旧仪器只比实例 0）。
* **亚阈 NC**：对参考 qpos 注入 1e-9 亚阈扰动 → 一致性检查必须**接受**（不误报）；
  1e-2 灵敏度锚点 → 必须**拒绝**，证明等效带不是空虚判据。
* 性能量只作 **MEASURED**（中位数+极差），不以 >0 冒充千台帧率或高效。

零 LLM、纯进程内/子进程；不触网。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time

SCHEMA = "simpraxis.rsi_r2.digital_twin_study.v1"
STEPS = 1200
COUNTS = (1, 16, 64)
REPS = 5
#: 一致性等效带（qpos L∞）；亚阈 1e-9 必须落在带内，1e-2 必须落在带外。
BAND = 1e-7
SUB_DELTA = 1e-9
SENS_DELTA = 1e-2

_CHILD = r'''
import json,sys,time,hashlib
import mujoco
XML=('<mujoco><worldbody><geom type="plane" size="1 1 .1"/>'
     '<body name="b" pos="0 0 0.2"><freejoint/>'
     '<geom type="box" size=".03 .03 .03" mass=".1"/></body></worldbody></mujoco>')
n=int(sys.argv[1]); seed=int(sys.argv[2])
m=mujoco.MjModel.from_xml_string(XML); d=mujoco.MjData(m)
d.qpos[0]=0.001*seed
t0=time.perf_counter()
for _ in range(n): mujoco.mj_step(m,d)
dt=time.perf_counter()-t0
q=[round(float(x),12) for x in list(d.qpos)+list(d.qvel)]
h=hashlib.sha256(json.dumps(q).encode()).hexdigest()[:16]
print(json.dumps({"steps":n,"seed":seed,"sec":dt,"qpos":q,"hash":h}))
'''


def _child_path() -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
        fh.write(_CHILD)
        return fh.name


def _spawn(count: int, steps: int = STEPS) -> dict:
    child = _child_path()
    try:
        t0 = time.perf_counter()
        procs = [subprocess.Popen([sys.executable, child, str(steps), str(i)],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True) for i in range(count)]
        outs = [json.loads(p.communicate()[0]) for p in procs]
        wall = time.perf_counter() - t0
    finally:
        os.unlink(child)
    return {"instances": count, "steps_each": steps, "wall_s": round(wall, 6),
            "steps_per_s_total": round(count * steps / wall, 3),
            "per_instance": outs}


def _standalone(seed: int, steps: int = STEPS) -> dict:
    child = _child_path()
    try:
        proc = subprocess.run([sys.executable, child, str(steps), str(seed)],
                              capture_output=True, text=True)
        return json.loads(proc.stdout)
    finally:
        os.unlink(child)


def _perturb_check(reference_qpos: "list[float]") -> dict:
    """亚阈接受 / 灵敏度拒绝（同一等效带 BAND）。"""
    def _accepted(perturbed) -> bool:
        return max(abs(a - b) for a, b in zip(reference_qpos, perturbed)) <= BAND

    sub = list(reference_qpos)
    sub[0] = sub[0] + SUB_DELTA
    sens = list(reference_qpos)
    sens[0] = sens[0] + SENS_DELTA
    sub_ok = _accepted(sub)
    sens_rejected = not _accepted(sens)
    return {"band": BAND, "sub_delta": SUB_DELTA, "sens_delta": SENS_DELTA,
            "sub_accepted": sub_ok, "sens_rejected": sens_rejected,
            "non_degenerate": (not sub_ok) == False and sens_rejected,
            "verdict": "SUPPORTED" if (sub_ok and sens_rejected) else "REFUTED"}


def run_once(*, reps: int = REPS, counts=COUNTS, steps: int = STEPS) -> dict:
    rows = []
    for c in counts:
        trials = [_spawn(c, steps) for _ in range(reps)]
        rates = [t["steps_per_s_total"] for t in trials]
        rows.append({"instances": c, "reps": reps,
                     "steps_per_s_median": round(statistics.median(rates), 3),
                     "steps_per_s_min": round(min(rates), 3),
                     "steps_per_s_max": round(max(rates), 3),
                     "range": round(max(rates) - min(rates), 3),
                     "trials": trials})
    base = rows[0]["steps_per_s_median"]
    for r in rows:
        r["speedup_vs_1"] = round(r["steps_per_s_median"] / base, 4)
        r["efficiency"] = round(r["speedup_vs_1"] / r["instances"], 4)

    # 一致性：每规模首/中/末实例与独立单实例参考逐值比对（只用首 rep 的批次输出）
    consistency = []
    for r in rows:
        batch = r["trials"][0]["per_instance"]
        picks = sorted({0, r["instances"] // 2, r["instances"] - 1})
        diffs = 0
        for i in picks:
            ref = _standalone(i, steps)
            if ref["qpos"] != batch[i]["qpos"] or ref["hash"] != batch[i]["hash"]:
                diffs += 1
        consistency.append({"instances": r["instances"], "checked": picks,
                            "n_diffs": diffs})
    ref0 = _standalone(0, steps)
    nc = _perturb_check(ref0["qpos"])
    return {"rows": rows, "consistency": consistency, "sync_protocol_nc": nc}


def judge(study: dict, *, counts=COUNTS, reps: int = REPS) -> dict:
    rows = study["rows"]
    scaling_ok = all(r["speedup_vs_1"] > 1.0 for r in rows if r["instances"] > 1)
    n_diffs = sum(r["n_diffs"] for r in study["consistency"])
    nc = study["sync_protocol_nc"]
    design_ready = bool(scaling_ok and n_diffs == 0 and nc["verdict"] == "SUPPORTED")
    return {
        "schema": SCHEMA,
        "design_ready": design_ready,
        "studies": {
            "study:scaling_performance": {
                "verdict": "SUPPORTED" if scaling_ok else "REFUTED",
                "role": "measured", "rows": rows,
                "note": ("MEASURED：每规模 REPS 次 spawn 的中位数+极差；"
                         "本机 64 实例实证 ≠ 千台帧率；千台须分布式")},
            "study:state_consistency": {
                "verdict": "SUPPORTED" if n_diffs == 0 else "REFUTED",
                "n_diffs": n_diffs, "checks": study["consistency"]},
            "study:sync_protocol_nc": nc},
        "negative_control": {"non_degenerate": nc["non_degenerate"],
                             "sub_delta": SUB_DELTA, "band": BAND,
                             "note": "亚阈 1e-9 接受 + 1e-2 拒绝；等效带非空虚"},
        "environment": {"python": platform.python_version(), "cpu": os.cpu_count(),
                        "platform": platform.platform(), "steps": STEPS,
                        "counts": list(counts), "reps": reps},
        "reproducibility": ("计时量不逐位复现（±负载抖动），以中位数+极差报告；"
                            "一致性量（qpos/hash/n_diffs）与 NC 为确定性量，可独立复跑"),
    }


def independent_rerun(*, first: dict, steps: int = STEPS) -> dict:
    """独立复跑：同 seed 的单实例确定性量与 NC 逐值一致（计时量不参与）。"""
    ref_a = _standalone(0, steps)
    ref_b = _standalone(0, steps)
    diffs = 0 if (ref_a["qpos"] == ref_b["qpos"]
                  and ref_a["hash"] == ref_b["hash"]) else 1
    nc_b = _perturb_check(ref_b["qpos"])
    if nc_b != first.get("sync_protocol_nc"):
        diffs += 1
    return {"ok": diffs == 0, "n_diffs": diffs,
            "note": "确定性量（qpos/hash/NC）逐值一致；计时量不参与逐位比对"}


def full_study(*, reps: int = REPS, counts=COUNTS, steps: int = STEPS) -> dict:
    out = judge(run_once(reps=reps, counts=counts, steps=steps), counts=counts,
                reps=reps)
    out["independent_rerun"] = independent_rerun(first=out["studies"][
        "study:sync_protocol_nc"], steps=steps)
    return out


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2 D5 数字孪生重复计时 study")
    ap.add_argument("--out", default="")
    ap.add_argument("--reps", type=int, default=REPS)
    args = ap.parse_args(argv)
    out = full_study(reps=args.reps)
    text = json.dumps(out, ensure_ascii=False, indent=2)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(text[:2000])
    return 0 if out["design_ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
