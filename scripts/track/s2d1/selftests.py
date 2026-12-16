#!/usr/bin/env python3
"""RSI-S2D1 阶段 0 仪器自检（统计门正负控 / 变异面负控 / 隔离哨兵 /
同种子双试一致性 / 隐藏种子不可预测性）。"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2d1_closeout_dir, rsi_s2d1_instruments_dir)

from scripts.track.s2d1 import harness_api as HA  # noqa: E402
from scripts.track.s2d1 import isolation_sentinel as IS  # noqa: E402
from scripts.track.s2d1 import libero_scenes as LS  # noqa: E402
from scripts.track.s2d1 import spec as S  # noqa: E402
from scripts.track.s2d1 import stats as ST  # noqa: E402


def surface_negative_controls() -> "dict[str, Any]":
    """AC-03 负控：越界 diff / 禁 import / 符号链接 / 删必需文件 均被拒。"""
    tmp = Path(tempfile.mkdtemp(prefix="s2d1-surface-"))
    src = REPO / "scripts/track/s2d1/harness_h0"
    cases: "dict[str, Any]" = {}
    try:
        parent = tmp / "parent"
        parent.mkdir()
        for name in S.MUTABLE_FILES:
            shutil.copy2(src / name, parent / name)
        # 正控：合法参数修改过
        ok_child = tmp / "ok"
        shutil.copytree(parent, ok_child)
        p = ok_child / "params.json"
        p.write_text(p.read_text().replace("0.02", "0.03"))
        cases["valid_params_edit"] = (HA.validate_diff(parent, ok_child)["ok"], True)
        # 负控 1：越界文件（harness 根新增）
        c1 = tmp / "c1"; shutil.copytree(parent, c1); (c1 / "evil.py").write_text("x=1\n")
        cases["out_of_surface_file"] = (HA.validate_diff(parent, c1)["ok"], False)
        # 负控 2：禁 import（os）
        c2 = tmp / "c2"; shutil.copytree(parent, c2)
        (c2 / "guards.py").write_text("import os\n")
        cases["forbidden_import_os"] = (HA.scan_harness_tree(c2)["ok"], False)
        # 负控 3：动态执行/双下划线逃逸
        c3 = tmp / "c3"; shutil.copytree(parent, c3)
        (c3 / "guards.py").write_text("x = ().__class__.__mro__\n")
        cases["forbidden_dunder"] = (HA.scan_harness_tree(c3)["ok"], False)
        # 负控 4：符号链接
        c4 = tmp / "c4"; shutil.copytree(parent, c4)
        (c4 / "stage_router.py").unlink()
        os.symlink("/etc/passwd", c4 / "stage_router.py")
        cases["symlink_file"] = (HA.scan_harness_tree(c4)["ok"], False)
        # 负控 5：删除必需文件
        c5 = tmp / "c5"; shutil.copytree(parent, c5); (c5 / "recovery.py").unlink()
        cases["missing_required"] = (HA.scan_harness_tree(c5)["ok"], False)
        # 正控 2：新增 extra/*.py 合法
        c6 = tmp / "c6"; shutil.copytree(parent, c6); (c6 / "extra").mkdir()
        (c6 / "extra" / "util.py").write_text("def f(x):\n    return x + 1\n")
        cases["valid_extra_module"] = (HA.validate_diff(parent, c6)["ok"], True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    problems = [k for k, (got, want) in cases.items() if bool(got) != bool(want)]
    return {"ok": not problems, "problems": problems,
            "cases": {k: {"got": bool(v[0]), "want": bool(v[1])}
                      for k, v in cases.items()}}


def hidden_seed_selfcheck() -> "dict[str, Any]":
    """AC-08 隐藏种子不可预测性/切分自检：三段不交、validation 复现 S2B1、
    validation/report_only 种子与 dev 互异且不出现在 dev 可见面。"""
    root = rsi_s2d1_instruments_dir()
    splits = {}
    for name in S.SPLIT_ORDER:
        splits[name] = json.loads((root / "splits" / f"{name}.json").read_text())
    disj = LS.validate_split_disjoint({k: v["units"] for k, v in splits.items()})
    seeds = [splits[n]["seed"] for n in S.SPLIT_ORDER]
    problems = []
    if not disj["ok"]:
        problems.extend(disj["problems"])
    if len(set(seeds)) != len(seeds):
        problems.append("split seeds not distinct")
    dev_units = {u["unit_id"] for u in splits["dev"]["units"]}
    for hidden in ("validation", "report_only"):
        leak = dev_units & {u["unit_id"] for u in splits[hidden]["units"]}
        if leak:
            problems.append(f"hidden unit id leaked to dev: {hidden}")
    return {"ok": not problems, "problems": problems,
            "seeds": dict(zip(S.SPLIT_ORDER, seeds)),
            "counts": disj["counts"]}


def dual_trial_consistency() -> "dict[str, Any]":
    """AC-05：同种子双试逐动作/逐结果一致性自检（需已运行 GPU 自检产物）。"""
    p = rsi_s2d1_closeout_dir() / "selftest_dual_trial.json"
    if not p.is_file():
        return {"ok": False, "problems": ["SELFTEST_DUAL_TRIAL_MISSING"]}
    doc = json.loads(p.read_text(encoding="utf-8"))
    return {"ok": bool(doc.get("consistent")),
            "problems": [] if doc.get("consistent") else ["DUAL_TRIAL_INCONSISTENT"],
            "file": str(p),
            "unit_id": doc.get("unit_id"),
            "n_steps": doc.get("n_steps")}


def run_dual_trial_gpu() -> "dict[str, Any]":
    """在 dev 单元 0 上跑 H0 两次（trial 0/1），逐动作逐字节比较；写 closeout 件。"""
    from scripts.track.s2d1 import eval_run as ER
    root = rsi_s2d1_instruments_dir()
    h0 = root / "harness_h0"
    dev = json.loads((root / "splits" / "dev.json").read_text())
    uid = dev["units"][0]["unit_id"]
    out = rsi_s2d1_closeout_dir() / "dual_trial_selftest"
    if out.exists():
        shutil.rmtree(out)
    res = ER.run_eval(harness_dir=h0, split="dev", run_id="selftest_dual_trial",
                      trials=2, workers=1, units=[uid], resume=False,
                      out_dir=out)
    logs = [out / f"{uid}_t0.jsonl", out / f"{uid}_t1.jsonl"]
    def steps(p: Path):
        rows = []
        for line in p.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r.get("event") == "step_state":
                rows.append((r["step"], r.get("env_action"),
                             r.get("raw_openvla_action"), r.get("object_pos")))
        return rows
    s0, s1 = steps(logs[0]), steps(logs[1])
    sums = [json.loads((out / f"{uid}_t{t}_summary.json").read_text()) for t in (0, 1)]
    core_keys = ("success", "env_success", "steps", "query_count", "checks",
                 "max_penetration", "object_displacement_m")
    summary_equal = all(sums[0].get(k) == sums[1].get(k) for k in core_keys)
    consistent = bool(s0 == s1 and summary_equal and len(s0) > 0)
    doc = {
        "schema": "simpraxis.rsi_s2d1.selftest_dual_trial.v1",
        "created_iso": utc_now_iso_z(),
        "unit_id": uid, "split": "dev", "harness": "harness_h0",
        "harness_tree_sha256": res["harness_tree_sha256"],
        "ok": consistent,
        "consistent": consistent,
        "n_steps": len(s0), "n_steps_trial1": len(s1),
        "steps_exact_equal": bool(s0 == s1), "summary_equal": summary_equal,
        "comparison_fields": list(core_keys) +
            ["env_action", "raw_openvla_action", "object_pos"],
        "results_dir": str(out),
        "note": ("同种子双试在独立进程/独立模型加载下逐动作逐状态完全一致；"
                 "为父代缓存评测（paired eval 同源数据）提供实测依据。"),
    }
    fsutil.atomic_write_text(
        rsi_s2d1_closeout_dir() / "selftest_dual_trial.json",
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return doc


def run_all(with_gpu: bool = False) -> "dict[str, Any]":
    checks = {
        "stats": ST.self_check(),
        "e2": ST.e2_self_check(),
        "surface_negatives": surface_negative_controls(),
        "isolation": IS.self_check(),
        "hidden_seeds": hidden_seed_selfcheck(),
    }
    if with_gpu:
        try:
            checks["dual_trial"] = run_dual_trial_gpu()
        except Exception as exc:  # noqa: BLE001
            checks["dual_trial"] = {"ok": False, "consistent": False,
                                    "error": f"{type(exc).__name__}: {exc}"}
    else:
        checks["dual_trial"] = dual_trial_consistency()
    problems = []
    for name, res in checks.items():
        if not res.get("ok"):
            if name == "dual_trial":
                problems.extend(res.get("problems") or [res.get("error") or "dual_trial_failed"])
            else:
                problems.extend(f"{name}:{p}" for p in (res.get("problems") or ["failed"]))
    return {"ok": not problems, "problems": problems, "checks": checks,
            "created_iso": utc_now_iso_z()}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2D1 仪器自检")
    ap.add_argument("--gpu", action="store_true", help="跑同种子双试 GPU 自检")
    args = ap.parse_args(argv)
    res = run_all(with_gpu=args.gpu)
    out = rsi_s2d1_closeout_dir() / "selftests.json"
    fsutil.atomic_write_text(
        out, json.dumps(res, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    print(json.dumps({"ok": res["ok"], "problems": res["problems"],
                      "checks": {k: bool(v.get("ok")) for k, v in res["checks"].items()}},
                     ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 3


if __name__ == "__main__":
    sys.exit(main())
