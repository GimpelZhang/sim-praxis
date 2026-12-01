#!/usr/bin/env python3
"""D2 LIBERO 预检：环境/资产前置不满足，按 design 裁决记 FAIL（不下载、不建 venv）。

裁决原文（2026-12-01）：本轮不新建隔离 venv、不下载 ``.libero`` 资产；原因写
``ENV_ASSET_PREREQUISITE_NOT_MET``，然后按既定顺序尝试 D6 → D7 → D8。
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from scripts.track.r2.precheck_common import write_precheck  # noqa: E402


def main(argv: "list[str] | None" = None) -> int:
    del argv
    has_module = importlib.util.find_spec("libero") is not None
    cfg = os.environ.get("LIBERO_CONFIG_PATH", "")
    has_assets = bool(cfg) and (Path(cfg) / ".libero").is_dir()
    reasons = []
    if not has_module:
        reasons.append("LIBERO_PYTHON_PACKAGE_ABSENT")
    if not has_assets:
        reasons.append("LIBERO_ASSETS_ABSENT")
    reasons.append("ENV_ASSET_PREREQUISITE_NOT_MET")
    path = write_precheck(
        task_id="D2", kind="engineering", verdict="FAIL",
        evidence={"official_level": "A0", "hidden_discriminating": False,
                  "rerun_n_diffs": None, "fingerprint_ok": False},
        derivation={"kb_source": "kb/track1_tools/03_libero（只读技术参考）",
                    "modifications": "计划新场景/初始状态",
                    "new_verification_target": "LIBERO 新场景闭环（本轮未执行）"},
        instance={"id": "D2", "kind": "engineering",
                  "params": {"has_module": has_module, "libreo_config_env": bool(cfg)},
                  "expected": {}},
        reasons=reasons)
    print(json.dumps({"precheck": str(path), "verdict": "FAIL",
                      "reasons": reasons}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
