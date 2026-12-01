#!/usr/bin/env python3
"""R2 隔离自检（零付费）：内部网络 + 旁路代理；供应商可达、原始 socket 失败。

证据落 ``evidence/calibration/isolation_selftest.json``；AC-02 的前置证据。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import rsi_r2_calibration_evidence_dir  # noqa: E402
from orchestrator.track import r2_taskset as TS  # noqa: E402
from scripts.track.items.push.run_engineering_push import (  # noqa: E402
    _ensure_internal_network, _start_sidecar_proxy, _stop_sidecar)
from scripts.track.r2 import run_baseline as QB  # noqa: E402
from scripts.track.r2 import run_baseline_d1 as D1  # noqa: E402

IMAGE = "sim-praxis/track-base:1"


def main(argv: "list[str] | None" = None) -> int:
    del argv
    root = rsi_r2_calibration_evidence_dir()
    root.mkdir(parents=True, exist_ok=True)
    provider_host = (urlparse(os.environ.get("ANTHROPIC_BASE_URL", "")).hostname
                     or "api.anthropic.com")
    net = _ensure_internal_network()
    checks: "dict[str, object]" = {"provider_host": provider_host, "network": net}
    try:
        ip, port = _start_sidecar_proxy(network=net,
                                        log_path=root / "isolation_proxy.jsonl",
                                        allow=[provider_host])
        base = ["docker", "run", "--rm", "--network", net, "--entrypoint", "bash",
                "-e", f"HTTPS_PROXY=http://{ip}:{port}",
                "-e", f"HTTP_PROXY=http://{ip}:{port}",
                "-e", "NO_PROXY=127.0.0.1", IMAGE, "-lc"]
        p1 = subprocess.run(
            base + [f'curl -sS -o /dev/null -w "%{{http_code}}" --max-time 25 '
                    f'https://{provider_host}'],
            capture_output=True, text=True, timeout=120)
        checks["provider_via_proxy"] = (p1.stdout or "").strip()
        raw = ("python3 - <<'PY'\nimport socket\ns=socket.socket(); s.settimeout(5)\n"
               "print('RAW_OK' if s.connect_ex(('140.82.121.3',443))==0 else 'RAW_FAIL')\nPY")
        p2 = subprocess.run(base + [raw], capture_output=True, text=True, timeout=120)
        checks["raw_socket"] = (p2.stdout or "").strip()
    finally:
        _stop_sidecar()
        subprocess.run(["docker", "network", "rm", net], capture_output=True)
    # 任务书哨兵：全部 R2 brief 均不得含方案层特征
    briefs = {t: QB._brief_text(t, {"studies": {}}) for t in QB.TASKS}
    briefs["D1"] = D1._brief_text()
    checks["sentinels"] = {t: [s for s in TS.FORBIDDEN_MARKERS if s in text]
                           for t, text in briefs.items()}
    net_ok = str(checks.get("provider_via_proxy", "")).startswith(("2", "3"))
    ok = (net_ok and checks.get("raw_socket") == "RAW_FAIL"
          and all(not v for v in checks["sentinels"].values()))
    doc = {"schema": "simpraxis.rsi_r2.isolation_selftest.v1", "ok": bool(ok),
           "checks": checks}
    path = root / "isolation_selftest.json"
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    print(json.dumps({"ok": ok, "provider_via_proxy": checks.get("provider_via_proxy"),
                      "raw_socket": checks.get("raw_socket"),
                      "path": str(path)}, ensure_ascii=False, indent=2))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
