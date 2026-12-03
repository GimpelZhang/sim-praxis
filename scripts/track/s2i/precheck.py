#!/usr/bin/env python3
"""S2i D'' 四闸预检（零付费；计划 §3.1 + AC-06）。

对 D'' 五任务逐项跑四闸：
1. **噪声表征**：宿主参照计量本身的稳定性——同参数重跑 3 次，离散须为 0（确定性仿真）
   或低于 1e-6（浮点），否则判不稳定仪器；
2. **验收干跑**：accept 逻辑的 accept/reject 双路径——正控（=参照值）必过，负控（偏离
   >容差）必拒；
3. **可答性**：任务规格的 metric 键必须由参照产出（actor 可建可报）；
4. **负载门**：单项参照墙钟须 < 上限（默认 20s），不过重。

输出 `$DATA_ROOT/rsi_s2i/evidence/dprime/precheck.json`（含逐项证据）。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import rsi_s2i_dprime_dir  # noqa: E402
from scripts.track.s2i import dset  # noqa: E402
from scripts.track.s2i.items import ref_physics as R  # noqa: E402

#: 解析类 rel_error 容差（actor 报告 vs 解析）；耦合类用参照互证容差
ANALYTIC_TOL = 0.02
COUPLED_TOL = 0.10
LOAD_LIMIT_S = 20.0


def _run(task: dict) -> dict:
    kp = dict(task["official_params"])
    fn = R.KINDS[task["kind"]]
    return fn(mass=kp.get("mass", 0.05), g=kp.get("gravity", 9.81),
              k=kp.get("k", 50.0), length=kp.get("length", 0.5),
              angle_deg=kp.get("angle_deg", 20.0), vx=kp.get("vx", 3.0),
              vz=kp.get("vz", 4.0), kc_solref=kp.get("kc_solref", 0.02),
              c=kp.get("c", 0.05))


def _metric(res: dict, task: dict) -> "float | None":
    return res.get(task["metric"])


def _accept(task: dict, actor_val: float, ref_val: float) -> bool:
    tol = ANALYTIC_TOL if task["kind"] != "coupled" else COUPLED_TOL
    if ref_val == 0:
        return False
    return abs(actor_val - ref_val) / abs(ref_val) <= tol


def precheck() -> dict:
    gate = {"schema": "simpraxis.rsi_s2i.precheck.v1", "analytic_tol": ANALYTIC_TOL,
            "coupled_tol": COUPLED_TOL, "load_limit_s": LOAD_LIMIT_S, "tasks": {}}
    all_ok = True
    for task in dset.DSET:
        tid = task["id"]
        entry = {"kind": task["kind"], "regime": task["regime"], "gates": {}}
        # 闸1 噪声表征：3 次重跑
        t0 = time.time()
        runs = [_run(task) for _ in range(3)]
        load = round((time.time() - t0) / 3, 3)
        vals = [_metric(r, task) for r in runs]
        if any(v is None for v in vals):
            entry["gates"]["noise"] = {"ok": False, "reason": "metric_missing"}
            all_ok = False
        else:
            spread = max(vals) - min(vals)
            rel = spread / abs(vals[0]) if vals[0] else 0.0
            noise_ok = rel < 1e-6
            entry["gates"]["noise"] = {"ok": noise_ok, "values": [round(v, 6) for v in vals],
                                       "rel_spread": rel}
            all_ok = all_ok and noise_ok
        ref = _metric(runs[0], task)
        # 闸2 验收干跑：正控（=ref）过，负控（偏离 5×tol）拒
        tol = ANALYTIC_TOL if task["kind"] != "coupled" else COUPLED_TOL
        pos_ok = _accept(task, ref, ref)
        neg_val = ref * (1 + 5 * tol) if ref else 1.0
        neg_rej = not _accept(task, neg_val, ref)
        dry_ok = pos_ok and neg_rej
        entry["gates"]["accept_dryrun"] = {"ok": dry_ok, "pos_accept": pos_ok,
                                           "neg_reject": neg_rej}
        all_ok = all_ok and dry_ok
        # 闸3 可答性：metric 键存在
        ans_ok = ref is not None
        entry["gates"]["answerability"] = {"ok": ans_ok, "metric": task["metric"],
                                           "value": ref}
        all_ok = all_ok and ans_ok
        # 闸4 负载门
        load_ok = load < LOAD_LIMIT_S
        entry["gates"]["load"] = {"ok": load_ok, "wall_s_per_run": load}
        all_ok = all_ok and load_ok
        entry["all_ok"] = all(
            g["ok"] for g in entry["gates"].values())
        gate["tasks"][tid] = entry
    gate["ok"] = all_ok
    return gate


def main() -> int:
    res = precheck()
    out = rsi_s2i_dprime_dir() / "precheck.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"ok": res["ok"],
                      "tasks": {k: v["all_ok"] for k, v in res["tasks"].items()}},
                     ensure_ascii=False))
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
