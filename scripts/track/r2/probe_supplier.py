#!/usr/bin/env python3
"""R2 供应商流式健康探针（付费但极小）：Claude Code 流式链路是否能在限定时间内完成。

与 D3 的失败模式一致：容器 + 内部网络 + 旁路代理 + `claude -p` 流式请求。
判定：rc=0 且文本含 OK，且在 --timeout 秒内完成。结果写
``evidence/calibration/supplier_probe.json``。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (ensure_private_dir,  # noqa: E402
                                               rsi_r2_calibration_evidence_dir,
                                               rsi_r2_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track.session_runner import (TrackContainer,  # noqa: E402
                                               TrackSessionRunner)
from scripts.track.items.push.run_engineering_push import (  # noqa: E402
    _ensure_internal_network, _start_sidecar_proxy, _stop_sidecar)


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--timeout", type=int, default=900)
    args = ap.parse_args(argv)
    root = ensure_private_dir(rsi_r2_calibration_evidence_dir() / "supplier_probe",
                              mode=0o700)
    provider_host = (urlparse(__import__("os").environ.get("ANTHROPIC_BASE_URL", "")).hostname
                     or "api.anthropic.com")
    net = _ensure_internal_network()
    proxy_log = root / "proxy.jsonl"
    ip, port = _start_sidecar_proxy(network=net, log_path=proxy_log,
                                    allow=[provider_host])
    proxy_url = f"http://{ip}:{port}"
    env = {"HTTPS_PROXY": proxy_url, "HTTP_PROXY": proxy_url,
           "https_proxy": proxy_url, "http_proxy": proxy_url,
           "ALL_PROXY": "", "NO_PROXY": "127.0.0.1,localhost"}
    c = TrackContainer(name="simpraxis-r2-probe", project_root=root,
                       network=net, extra_env=env, install_apt_proxy=False).up()
    t0 = time.time()
    ok = False
    detail = {}
    try:
        # design 口径：同模式长流式探针——用 D3 同规模任务书作上下文，
        # 但只要求回复 OK（不写文件），检验流式链路能否在 15 分钟内完成。
        from scripts.track.r2 import run_baseline as RB
        study = RB._study("D3")
        brief = RB._brief_text("D3", study)
        led = SessionLedger(root / "probe_sessions.jsonl", hard_cap_sessions=2)
        runner = TrackSessionRunner(
            container=c, ledger=led,
            instructions={"probe": "以下为任务书上下文；本轮只回复 OK，不要调用任何工具。\n\n"
                                   + brief},
            timeout_s=args.timeout, max_turns=2)
        res = runner.run(touchpoint="probe", session_dir=root / "p01",
                         request={"instruction": "只回复 OK",
                                  "host_study": {"studies": RB._compact(study["studies"]),
                                                 "environment": study.get("environment")}})
        text = str(res.get("text") or "")
        ok = bool(res.get("rc") == 0 and "OK" in text)
        detail = {"rc": res.get("rc"), "text_head": text[:200],
                  "usage": res.get("usage")}
    except Exception as exc:                               # noqa: BLE001
        detail = {"error": f"{type(exc).__name__}:{exc}"}
    finally:
        c.down(); _stop_sidecar()
        import subprocess
        subprocess.run(["docker", "network", "rm", net], capture_output=True)
    doc = {"schema": "simpraxis.rsi_r2.supplier_probe.v1", "ok": ok,
           "elapsed_s": round(time.time() - t0, 2), "timeout_s": args.timeout,
           "detail": detail, "proxy_log": str(proxy_log)}
    out = rsi_r2_calibration_evidence_dir() / "supplier_probe.json"
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: doc[k] for k in ("ok", "elapsed_s", "detail")},
                     ensure_ascii=False))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
