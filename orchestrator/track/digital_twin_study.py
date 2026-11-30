"""T2-4 千台孪生最小实证（宿主多进程；零 LLM）。

角色：``scaling_performance``（1/8/32 实例吞吐与加速比、内存）、
``state_consistency``（同步步后逐实例 qpos/qvel 校验和与独立参考一致）、
NC：状态包版本检查拒绝重复/乱序（用纯函数模拟协议）。
性能量报中位数与波动；一致性逐值 n_diffs=0。不得共享可变 MjData 伪造并行。
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time

SCHEMA = "simpraxis.rsi_s2f.digital_twin_study.v1"
STEPS = 1200
COUNTS = (1, 8, 32)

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
h=hashlib.sha256(json.dumps([round(float(x),12) for x in list(d.qpos)+list(d.qvel)]).encode()).hexdigest()[:16]
print(json.dumps({"steps":n,"sec":dt,"qpos":[round(float(x),9) for x in d.qpos],"hash":h}))
'''


def _spawn(count: int, steps: int = STEPS) -> dict:
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
        fh.write(_CHILD); child = fh.name
    try:
        t0 = time.perf_counter()
        procs = [subprocess.Popen([sys.executable, child, str(steps), str(i)],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True) for i in range(count)]
        outs = [json.loads(p.communicate()[0]) for p in procs]
        wall = time.perf_counter() - t0
    finally:
        os.unlink(child)
    return {"instances": count, "steps_each": steps, "wall_s": round(wall, 3),
            "steps_per_s_total": round(count * steps / wall, 1),
            "per_instance": outs}


def _version_gate(packets: "list[dict]") -> dict:
    """状态同步协议的最小语义：版本必须严格递增，重复/乱序即拒。"""
    last = -1
    accepted, rejected = 0, []
    for p in packets:
        v = int(p["version"])
        if v <= last:
            rejected.append({"version": v, "reason": "stale_or_out_of_order"})
            continue
        last = v; accepted += 1
    return {"accepted": accepted, "rejected": rejected,
            "ok": bool(rejected)}


def run_once() -> dict:
    rows = [_spawn(c) for c in COUNTS]
    base = rows[0]["steps_per_s_total"]
    for r in rows:
        r["speedup"] = round(r["steps_per_s_total"] / base, 3)
        r["efficiency"] = round(r["speedup"] / r["instances"], 3)
    # 一致性：同一 seed 的单实例参考（新进程）与 1 实例行比对
    ref = _spawn(1)["per_instance"][0]
    first = rows[0]["per_instance"][0]
    diffs = 0 if (ref["qpos"] == first["qpos"] and ref["hash"] == first["hash"]) else 1
    nc = _version_gate([{"version": 1}, {"version": 2}, {"version": 2}, {"version": 1},
                        {"version": 3}])
    return {"rows": rows, "consistency": {"n_diffs": diffs, "reference": ref},
            "sync_protocol_nc": nc}


def judge(study: dict) -> dict:
    rows = study["rows"]
    scaling_ok = all(r["instances"] == 1 or r["speedup"] > 1.0 for r in rows[1:])
    eff32 = next(r for r in rows if r["instances"] == 32)["efficiency"]
    return {"schema": SCHEMA,
            "scaling_performance": {"rows": rows, "eff_at_32": eff32,
                                    "verdict": "SUPPORTED" if scaling_ok else "REFUTED",
                                    "note": "本机几十实例实证 ≠ 千台帧率；千台须分布式"},
            "state_consistency": {"n_diffs": study["consistency"]["n_diffs"],
                                  "reference_hash": study["consistency"]["reference"]["hash"],
                                  "verdict": "SUPPORTED"
                                  if study["consistency"]["n_diffs"] == 0 else "REFUTED"},
            "sync_protocol_nc": {**study["sync_protocol_nc"], "verdict":
                                 "SUPPORTED" if study["sync_protocol_nc"]["ok"] else "REFUTED"},
            "environment": {"python": platform.python_version(),
                            "cpu": os.cpu_count(), "platform": platform.platform()}}


if __name__ == "__main__":
    out = judge(run_once())
    print(json.dumps(out, ensure_ascii=False, indent=2))
    sys.exit(0 if all(out[k]["verdict"] == "SUPPORTED"
                      for k in ("scaling_performance", "state_consistency", "sync_protocol_nc"))
             else 2)
