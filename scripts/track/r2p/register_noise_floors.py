#!/usr/bin/env python3
"""R2' 噪声底登记：总量测噪声 = 批内离散 ⊕ 批间漂移（design 2026-12-03 裁）。

- 来源：**已登记安静批**——有效的安静 gate 批（N=20，loadavg 留证）与安静重标定批
  （N>=10，provenance host_condition=quiet）。批内离散 disp_b = 1.4826*MAD/|median|
  （gate 批取构件已算值；重标定批由 samples 现算）。
- 漂移 drift = (max_b median_b - min_b median_b) / median_b(median_b)（批中位散布）。
- floor = sqrt(max_b(disp_b)^2 + drift^2)；floor>=0.5 → 拒绝登记（BLOCKED 报 design）。
- 有效容差仍为 max(CI 容差, 2*floor)（只放宽不收窄）；本件随 LOCK 冻结。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2h_baseline_evidence_dir, rsi_s2h_baseline_prereg_dir)

FLOOR_CAP = 0.5


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _disp(samples: "list[float]") -> "tuple[float, float]":
    med = statistics.median(samples)
    mad = 1.4826 * statistics.median([abs(x - med) for x in samples])
    return med, (mad / abs(med) if med else float("inf"))


def _gate_sources(path: Path) -> dict:
    """安静 gate 批 → {task_id: {median, disp, n, source}}。"""
    doc = json.loads(path.read_text(encoding="utf-8"))
    out = {}
    for t in doc.get("tasks") or []:
        if t.get("samples") and t.get("error") is None:
            med, disp = _disp([float(x) for x in t["samples"]])
            out[t["id"]] = {"median": med, "disp": disp, "n": len(t["samples"]),
                            "source": str(path), "sha256": _sha(path)}
    return out


def _recal_sources(path: Path) -> dict:
    doc = json.loads(path.read_text(encoding="utf-8"))
    pr = doc.get("provenance") or {}
    samples = [float(x) for x in pr.get("samples") or []]
    if not samples:
        return {}
    med, disp = _disp(samples)
    return {pr["task_id"]: {"median": med, "disp": disp, "n": len(samples),
                            "source": str(path), "sha256": _sha(path)}}


def _task_to_variant() -> "dict[str, str]":
    from scripts.track.r2p import run_baseline as RB
    dset = RB._load(RB.rsi_s2h_baseline_prereg_path())
    return {it["id"]: it["variant"] for it in dset["items"]}


def register(*, gate_paths: "list[Path]", recal_paths: "list[Path]"):
    by_task: "dict[str, list[dict]]" = {}
    for p in gate_paths:
        for tid, rec in _gate_sources(p).items():
            by_task.setdefault(tid, []).append(rec)
    for p in recal_paths:
        for tid, rec in _recal_sources(p).items():
            by_task.setdefault(tid, []).append(rec)
    # gate 按 variant 查登记噪声底（T1..T5）；本件按 task id（D'x）来源统计，
    # 输出时映射到 variant（rev16：与 noise_gate._evaluate_all 的 keys 对齐）。
    dset = json.loads((rsi_s2h_baseline_prereg_dir() / "d_set.json")
                      .read_text(encoding="utf-8"))
    tid2var = {i["id"]: i["variant"] for i in dset.get("items") or []}
    vmap = _task_to_variant()
    floors, refused = {}, {}
    for tid, srcs in by_task.items():
        variant = vmap.get(tid, tid)   # 判件按 variant 键消费
        disp_max = max(s["disp"] for s in srcs)
        meds = [s["median"] for s in srcs]
        med_of_med = statistics.median(meds)
        drift = (max(meds) - min(meds)) / abs(med_of_med) if med_of_med else float("inf")
        floor = math.sqrt(disp_max ** 2 + drift ** 2)
        rec = {"rel": round(floor, 6), "task_id": tid,
               "source": "archive_total_noise",
               "task_id": tid,
               "formula": "sqrt(max_batch_dispersion^2 + inter_batch_drift^2)",
               "max_batch_dispersion": round(disp_max, 6),
               "inter_batch_drift": round(drift, 6),
               "sources": srcs}
        key = tid2var.get(tid, tid)
        if floor >= FLOOR_CAP:
            refused[key] = rec
        else:
            floors[key] = rec
    return floors, refused


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2' 噪声底登记（零测量）")
    ap.add_argument("--out", default="")
    ap.add_argument("--since", default="20261203T043000Z",
                    help="只纳入该时刻之后测得的重标定批（卫生口径生效后）")
    args = ap.parse_args(argv)
    ev = rsi_s2h_baseline_evidence_dir()
    # 已登记安静批（有效性见 noise_recharacterization.protocol_v2 / loadavg 留证）
    gate_paths = [ev / "noise_gate.rev16_run3_try1.json",
                  ev / "noise_gate.rev16_run4_try1.json"]
    recal_paths = []
    # rev16（design 2026-12-03 裁）：**superseded-as-reference ≠ invalid-as-noise-source**。
    # interim 重标定批是合法安静测量，仍作为噪声观测纳入总量测噪声估计（保守方向）；
    # superseded 仅指其不再充当参照。
    cand = (sorted(ev.glob("recalibration_D'*.json"))
            + sorted(ev.glob("reference_measurement_D'*.json")))
    for p in cand:
        try:
            at = str((json.loads(p.read_text(encoding="utf-8")).get("provenance") or {})
                     .get("measured_at_utc") or "")
        except Exception:  # noqa: BLE001
            continue
        if at >= args.since:
            recal_paths.append(p)
    gate_paths = [p for p in gate_paths if p.is_file()]
    floors, refused = register(gate_paths=gate_paths, recal_paths=recal_paths)
    doc = {"schema": "simpraxis.rsi_s2h.noise_floors.v2",
           "policy": ("total measurement noise = sqrt(max within-batch dispersion^2 + "
                      "inter-batch drift^2)；sources=registered quiet batches；"
                      "floor>=0.5 → BLOCKED"),
           "gate_sources": [str(p) for p in gate_paths],
           "recal_sources": [str(p) for p in recal_paths],
           "floors": floors, "refused": refused}
    out = Path(args.out) if args.out else (rsi_s2h_baseline_prereg_dir()
                                           / "noise_floors.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    out.chmod(0o600)
    print(json.dumps({"floors": {k: v["rel"] for k, v in floors.items()},
                      "refused": list(refused), "out": str(out)}, ensure_ascii=False))
    return 0 if not refused else 2


if __name__ == "__main__":
    raise SystemExit(main())
