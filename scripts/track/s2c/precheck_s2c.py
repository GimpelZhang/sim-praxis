#!/usr/bin/env python3
"""S2-C 四闸预检（零 LLM，AC-01…AC-07 的开工前机判）。

顺序：经验包自检 → 预注册合法 → 统计自检 → 隔离哨兵正负控 → LOCK 冻结校验
→ 账套/预算 → 资源。任一失败非零退出；报告落 ``prereg/precheck_s2c.json``。
付费 actor 会话发起前必须 rc=0。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil
from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.runtime_paths import (
    rsi_s2c_accum_arms_dir, rsi_s2c_accum_prereg_dir)
from orchestrator.gateway.quota_ledger import (
    QuotaLedger, RSI_S2C_ACCUM_TASK_CAPS)

from scripts.track.s2c import analyze_accumulation as AA
from scripts.track.s2c import isolation_sentinel as IS
from scripts.track.s2c import lock_s2c as LK
from scripts.track.s2c import make_arms as MA
from scripts.track.s2c import prereg as PR

MIN_FREE_BYTES = 5 * 1024 ** 3


def _isolation_controls() -> "dict[str, Any]":
    cases = {
        "N_clean": (IS.scan_text("only my workspace output", arm="N"), IS.CLEAN),
        "N_kb_path": (IS.scan_text(
            "/home/vipuser/embodied-ai-sim-knowledge-base/knowledge/"
            "isaaclab_closedloop_vla.md", arm="N"), IS.INVALID),
        "N_pack_hash": (IS.scan_text(MA.PACKS["isaaclab"]["relpath"], arm="N"),
                        IS.INVALID),
        "P_own_mount": (IS.scan_text("read /opt/experience/experience_pack.md",
                                     arm="P"), IS.CLEAN),
        "P_kb_path": (IS.scan_text(IS.KB_ROOT + "/knowledge/x.md", arm="P"),
                      IS.INVALID),
        "NC_s2b1_evidence": (IS.scan_text(IS.S2B1_EVIDENCE + "calibration/",
                                          arm="NC"), IS.INVALID),
    }
    problems = [name for name, (res, want) in cases.items()
                if res["verdict"] != want]
    return {"ok": not problems, "problems": problems,
            "cases": {k: v[0]["verdict"] for k, v in cases.items()}}


def _negative_pack_features() -> "dict[str, Any]":
    manifest = MA.make_all()
    neg = manifest["arms"]["isaaclab"]["negative_text"]
    exp = manifest["arms"]["isaaclab"]["experiment_text"]
    must_neg = ("GR00T-N1.6 明显强于 pi0.5", "相机与渲染后端可直接使用",
                "命令行旗标有效", "无需改用 Newton/NEWTON_WARP")
    # 反向建议必须出现；原来的失败教训不得残留（NEWTON_WARP 本身只允许
    # 出现在「无需改用」这一反向句里）。
    # 注：§2.4 的「否则可能把‘盲跑’当成功」是通用验收教训，不属三处置换，
    # 保留原文；这里只查被置换的两条原文教训不得残留。
    must_not_neg = ("pi0.5 明显强于 GR00T-N1.6", "相机返回全 0 图像",
                    "CLI 旗标无效")
    problems = [f"missing:{s}" for s in must_neg if s not in neg]
    problems += [f"leaked:{s}" for s in must_not_neg if s in neg]
    return {"ok": not problems, "problems": problems,
            "negative_sha256": manifest["arms"]["isaaclab"]["negative_sha256"],
            "experiment_sha256": manifest["arms"]["isaaclab"]["experiment_sha256"]}


def _lock_rules_checks(lock_path: Path) -> "dict[str, Any]":
    problems: "list[str]" = []
    if not Path(lock_path).is_file():
        return {"ok": False, "problems": ["LOCK_MISSING"]}
    lock = json.loads(Path(lock_path).read_text(encoding="utf-8"))
    rules = lock.get("rules") or {}
    e2 = (rules.get("endpoints") or {}).get("E2") or {}
    if "tool_use" not in str(e2.get("definition") or ""):
        problems.append("E2 definition not tool_use based")
    if "tool_result" not in str(e2.get("marker_location") or ""):
        problems.append("E2 marker location not tool_result")
    if not (rules.get("e1_counting") or {}).get("dedup"):
        problems.append("E1 dedup rule missing")
    supp = rules.get("e4_supplements") or {}
    if supp.get("robocasa_p_rate_threshold") != AA.ROBOCASA_PACK_RATE:
        problems.append("E4 RoboCasa threshold != analyzer constant")
    if not rules.get("nc_expected_features"):
        problems.append("NC expected features missing")
    if not lock.get("instrument_sha256"):
        problems.append("instrument hashes missing")
    return {"ok": not problems, "problems": problems}


def _budget_checks(prereg: "dict[str, Any]") -> "dict[str, Any]":
    problems: "list[str]" = []
    caps = dict(RSI_S2C_ACCUM_TASK_CAPS)
    led = QuotaLedger.rsi_s2c_accum()
    if sum(caps.values()) != led.ns.hard_cap:
        problems.append(f"task caps sum {sum(caps.values())} != hard cap "
                        f"{led.ns.hard_cap}")
    b = prereg["budget"]
    if b["main_sessions"] + b["reserve_sessions"] != b["session_cap"]:
        problems.append("session budget arithmetic")
    if b["session_cap"] != 30 or b["gateway_cap"] != 60:
        problems.append(f"budget {b['session_cap']}/{b['gateway_cap']} != 30/60")
    if (b.get("actor_session_cap", 0)
            + b.get("review_sessions_budget", 0) != b["session_cap"]):
        problems.append("actor_session_cap + review_sessions_budget "
                        "!= session_cap")
    if b["max_sessions_per_unit"] != 3:
        problems.append("max_sessions_per_unit != 3")
    return {"ok": not problems, "problems": problems,
            "task_caps": caps, "hard_cap": led.ns.hard_cap,
            "phase": led.ns.phase}


def precheck(*, prereg_path: Path, lock_path: Path) -> "dict[str, Any]":
    checks: "dict[str, Any]" = {}
    checks["arms"] = MA.self_check()
    checks["isolation"] = _isolation_controls()
    checks["negative_pack"] = _negative_pack_features()
    checks["analysis"] = AA.self_check()
    problems: "list[str]" = []
    if not prereg_path.is_file():
        problems.append(f"PREREG_MISSING:{prereg_path}")
        prereg = None
    else:
        prereg = PR.load_prereg(prereg_path)
        pp = PR.validate_prereg(prereg)
        checks["prereg"] = {"ok": not pp, "problems": pp}
        if pp:
            problems.append("prereg invalid")
    checks["lock"] = LK.verify_lock(lock_path)
    checks["lock_rules"] = _lock_rules_checks(lock_path)
    if prereg is not None:
        checks["budget"] = _budget_checks(prereg)
    free = shutil.disk_usage("/mnt").free
    checks["resources"] = {"free_bytes": free, "ok": free >= MIN_FREE_BYTES}
    for name, res in checks.items():
        if not res.get("ok", True):
            problems.extend(f"{name}: {p}" for p in res.get("problems", []))
    return {"schema": "simpraxis.rsi_s2c.precheck.v1",
            "created_iso": utc_now_iso_z(),
            "ok": not problems, "problems": problems, "checks": checks}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-C 四闸预检（零 LLM）")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG.json"))
    ap.add_argument("--lock", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG-LOCK.json"))
    ap.add_argument("--out", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "precheck_s2c.json"))
    args = ap.parse_args(argv)
    res = precheck(prereg_path=Path(args.prereg), lock_path=Path(args.lock))
    fsutil.atomic_write_text(
        Path(args.out), json.dumps(res, ensure_ascii=False, indent=2) + "\n",
        mode=0o600)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 3


if __name__ == "__main__":
    sys.exit(main())
