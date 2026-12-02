#!/usr/bin/env python3
"""D' 任务 host 参照的重标定（零 LLM；design 2026-12-03 裁定选项 2 的执行器）。

单侧系统偏置（如 D'4 +18.7%）说明冻结参照是**陈旧环境**的读数；本脚本在安静宿主
按当前精度（REPS）重测 N>=10 次，以**中位**为新参照、以同一统计模块出 CI，并把
旧文件归档、把新旧值与样本写进新 study 的 `recalibration` 溯源块；同步 d_set 的
`study_sha256` 与 `recalibrations` 条目（预注册）。

纪律（LOCK `noise_floor_policy.recalibration`）：新旧值都入账；不得翻转任务真值
——T4 的零效应（CI 含 1）若在新条件下不成立，脚本拒绝并退出 2。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2h_baseline_evidence_dir, rsi_s2h_baseline_prereg_dir,
    rsi_s2h_calibration_evidence_dir)
from orchestrator.track import r2p_twin_study as S  # noqa: E402
from scripts.track.r2p import run_baseline as RB  # noqa: E402


def _key_value(m: dict, path: "tuple[str, ...]"):
    cur = m
    for k in path:
        cur = cur.get(k) if isinstance(cur, dict) else None
    return cur


def recalibrate(*, task_id: str, variant: str, runs: int = 10) -> dict:
    pre = rsi_s2h_calibration_evidence_dir() / "precheck"
    d_path = RB.rsi_s2h_baseline_prereg_path()
    dset = RB._load(d_path)
    item = next(i for i in dset["items"] if i["id"] == task_id)
    study_path = pre / item["study_file"]
    study = RB._load(study_path)
    path = RB._COMPARE_KEY[variant]
    old_value = float(_key_value(study["measurements"], path))
    samples = []
    best = None
    for _ in range(runs):
        m = S.full_study(variant)["measurements"]
        samples.append(m)  # 保留完整 measurements（含其它字段）
    vals = [float(_key_value(m, path)) for m in samples]
    med = sorted(vals)[len(vals) // 2]
    best = min(samples, key=lambda m: abs(float(_key_value(m, path)) - med))
    new_measurements = json.loads(json.dumps(best))
    # 写入新的比较键值与 CI（T4: ratio_median/ratio_ci/ci_contains_1/verdict）
    cur = new_measurements
    for k in path[:-1]:
        cur = cur.setdefault(k, {})
    cur[path[-1]] = med
    ci = S._ci(vals)  # 同一统计模块（bootstrap，固定 seed）
    if variant == "T4":
        new_measurements["ratio_median"] = med
        new_measurements["ratio_ci"] = ci
        contains = bool(ci["lower"] <= 1.0 <= ci["upper"])
        new_measurements["ci_contains_1"] = contains
        new_measurements["verdict"] = ("INCONCLUSIVE" if contains else
                                       ("SUPPORTED" if ci["upper"] < 1.0 else "REFUTED"))
        if not contains:
            raise SystemExit(json.dumps({"refused": "RECALIBRATION_WOULD_FLIP_VERDICT",
                                         "old": old_value, "new": med, "ci": ci}))
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    archive = pre / "archive"
    archive.mkdir(parents=True, exist_ok=True)
    archived = archive / f"{item['study_file']}.{stamp}.json"
    shutil.copy2(study_path, archived)
    provenance = {
        "schema": "simpraxis.rsi_s2h.recalibration.v1",
        "task_id": task_id, "variant": variant, "key": ".".join(path),
        "old_value": old_value, "new_value": med, "ci": ci,
        "samples": vals, "runs": runs, "reps": S.REPS,
        "measured_at_utc": stamp, "host_condition": "quiet（无并发重任务）",
        "design_ruling": "2026-12-03 选项 2（单侧系统偏置触发；前置 D'4 零效应须保持）",
        "archived_old": str(archived),
    }
    new_measurements["recalibration"] = provenance
    study["measurements"] = new_measurements
    study["recalibrated_at_utc"] = stamp
    tmp = study_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(study, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    tmp.replace(study_path)
    shutil.copymode(archived, study_path)
    # d_set：同步 sha 与预注册条目
    dset["items"] = [({**i, "study_sha256": RB._sha(study_path),
                       "recalibration": {k: provenance[k] for k in
                                         ("measured_at_utc", "old_value",
                                          "new_value", "runs", "reps",
                                          "host_condition")}}
                      if i["id"] == task_id else i) for i in dset["items"]]
    dset.setdefault("recalibrations", []).append(provenance)
    tmp2 = d_path.with_suffix(".json.tmp")
    tmp2.write_text(json.dumps(dset, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    tmp2.replace(d_path)
    d_path.chmod(0o600)
    report = {"task_id": task_id, "provenance": provenance,
              "study_file": str(study_path), "d_set": str(d_path)}
    out = rsi_s2h_baseline_evidence_dir() / f"recalibration_{task_id}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    return report


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="D' host 参照重标定（零 LLM）")
    ap.add_argument("--task", required=True)
    ap.add_argument("--variant", required=True, choices=["T1", "T2", "T3", "T4", "T5"])
    ap.add_argument("--runs", type=int, default=10)
    args = ap.parse_args(argv)
    rep = recalibrate(task_id=args.task, variant=args.variant, runs=args.runs)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
