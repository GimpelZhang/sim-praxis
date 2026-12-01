#!/usr/bin/env python3
"""D6 RoboCasa 预检：环境/资产/包参考复现未成立，按顺序记 FAIL。

计划原文：RoboCasa 仅当「包与最小资产参考复现已成立」才可用；本轮宿主 venv 无
robocasa 模块，也无已验证的包与最小资产，且不通过大下载强行补齐（计划 §0.3）。
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from scripts.track.r2.precheck_common import write_precheck  # noqa: E402


def main(argv: "list[str] | None" = None) -> int:
    del argv
    has_module = importlib.util.find_spec("robocasa") is not None
    reasons = ["ROBOCASA_ENV_ASSET_PREREQUISITE_NOT_MET"]
    if not has_module:
        reasons.append("ROBOCASA_PYTHON_PACKAGE_ABSENT")
    path = write_precheck(
        task_id="D6", kind="engineering", verdict="FAIL",
        evidence={"official_level": "A0", "hidden_discriminating": False,
                  "rerun_n_diffs": None, "fingerprint_ok": False,
                  "has_module": has_module},
        derivation={"kb_source": "无（KB 无 RoboCasa 包）",
                    "modifications": "计划最小资产参考复现",
                    "new_verification_target": "RoboCasa 新场景闭环（本轮未执行）"},
        instance={"id": "D6", "kind": "engineering",
                  "params": {"has_module": has_module}, "expected": {}},
        reasons=reasons)
    print(json.dumps({"precheck": str(path), "verdict": "FAIL",
                      "reasons": reasons}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
