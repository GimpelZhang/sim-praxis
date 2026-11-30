#!/usr/bin/env python3
"""T2-4 孪生参考正控（零 LLM）：吞吐/一致性/协议 NC 全过才 DESIGN_READY。"""
from __future__ import annotations
import json, sys
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from orchestrator.common.runtime_paths import ensure_private_dir, rsi_s2f_studies_dir  # noqa: E402
from orchestrator.track import digital_twin_study as D  # noqa: E402

def main() -> int:
    out = D.judge(D.run_once())
    checks = {k: out[k]["verdict"] == "SUPPORTED"
              for k in ("scaling_performance", "state_consistency", "sync_protocol_nc")}
    path = ensure_private_dir(rsi_s2f_studies_dir(), mode=0o700) / "digital_twin_reference.json"
    path.write_text(json.dumps({"design_ready": all(checks.values()), "checks": checks,
                                "study": out}, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    print(json.dumps({"design_ready": all(checks.values()), "checks": checks,
                      "path": str(path)}, ensure_ascii=False))
    return 0 if all(checks.values()) else 2

if __name__ == "__main__":
    raise SystemExit(main())
