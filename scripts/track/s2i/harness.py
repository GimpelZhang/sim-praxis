#!/usr/bin/env python3
"""S2i 基线验收骨架 + 零付费干跑（AC-09/AC-10 前身）。

验收语义（每 D'' 任务）：
* **official**：actor 报告的 metric vs 宿主参照 analytic/参照（容差内即 actor 实现正确）；
* **hidden_variant**：宿主用**变体参数**重跑 **actor 的入口**，其 metric vs 宿主参照变体
  值（容差内即 actor 代码泛化、非硬编码）；
* **independent_rerun**：宿主同参数重跑 actor 入口，遥测须逐值一致（确定性）。
三关全过 = ACCEPT。

``--dry-run``（零付费）：用宿主参照输出冒充「actor 输出」跑通 accept/reject 双路径
（正控必过、扰动必拒），证明验收逻辑自洽——不开任何付费会话、不起容器。
``--live``（付费，需 LOCK 双签后）才是真跑 actor 会话的入口（本骨架给出结构，真跑由
执行轮接线容器 + TrackSessionRunner + 侧车隔离 + stream-json 成本）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from scripts.track.s2i import dset  # noqa: E402
from scripts.track.s2i.items import ref_physics as R  # noqa: E402

ANALYTIC_TOL = 0.02
COUPLED_TOL = 0.10


def _tol(task: dict) -> float:
    return ANALYTIC_TOL if task["kind"] != "coupled" else COUPLED_TOL


def _ref(task: dict, params: dict) -> float:
    fn = R.KINDS[task["kind"]]
    res = fn(mass=params.get("mass", 0.05), g=params.get("gravity", 9.81),
             k=params.get("k", 50.0), length=params.get("length", 0.5),
             angle_deg=params.get("angle_deg", 20.0), vx=params.get("vx", 3.0),
             vz=params.get("vz", 4.0), kc_solref=params.get("kc_solref", 0.02), c=params.get("c", 0.05))
    return float(res[task["metric"]])


def _close(a: float, b: float, tol: float) -> bool:
    return b != 0 and abs(a - b) / abs(b) <= tol


def accept(task: dict, *, actor_official: float, host_variant: float,
           rerun_official: float) -> dict:
    """三关验收。返回 {accepted, official_ok, variant_ok, rerun_ok, detail}。"""
    tol = _tol(task)
    ref_official = _ref(task, task["official_params"])
    ref_variant = _ref(task, task["variant_params"])
    official_ok = _close(actor_official, ref_official, tol)
    variant_ok = _close(host_variant, ref_variant, tol)
    rerun_ok = _close(rerun_official, actor_official, 1e-3)
    accepted = bool(official_ok and variant_ok and rerun_ok)
    return {"accepted": accepted, "official_ok": official_ok,
            "variant_ok": variant_ok, "rerun_ok": rerun_ok,
            "ref_official": round(ref_official, 6),
            "ref_variant": round(ref_variant, 6), "tol": tol}


def dry_run() -> dict:
    """零付费：用参照输出冒充 actor，验证 accept/reject 双路径。"""
    out = {"schema": "simpraxis.rsi_s2i.accept_dryrun.v1", "tasks": {}, "ok": True}
    for task in dset.DSET:
        tid = task["id"]
        ref_official = _ref(task, task["official_params"])
        ref_variant = _ref(task, task["variant_params"])
        # 正控：actor 输出 == 参照（三关应全过）
        pos = accept(task, actor_official=ref_official, host_variant=ref_variant,
                     rerun_official=ref_official)
        # 负控：official 偏离 5×tol（应拒）
        bad = ref_official * (1 + 5 * _tol(task))
        neg = accept(task, actor_official=bad, host_variant=ref_variant,
                     rerun_official=bad)
        ok = pos["accepted"] and not neg["accepted"]
        out["tasks"][tid] = {"positive": pos, "negative": neg, "ok": ok}
        out["ok"] = out["ok"] and ok
    return out


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2i 基线验收骨架")
    ap.add_argument("--dry-run", action="store_true", help="零付费验证验收逻辑")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    if not args.dry_run:
        print("live 模式需 LOCK 双签后由执行轮接线（本骨架先只提供 dry-run）",
              file=sys.stderr)
        return 2
    res = dry_run()
    if args.out:
        Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n",
                                  encoding="utf-8")
    print(json.dumps({"ok": res["ok"],
                      "tasks": {k: v["ok"] for k, v in res["tasks"].items()}},
                     ensure_ascii=False))
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
