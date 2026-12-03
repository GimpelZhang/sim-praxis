#!/usr/bin/env python3
"""RSI-S2i 成本计量 方案 A2 正控（Plan §3.0.1；design 2026-12-03 裁 A2-first）。

目的：在**工程域实际执行路径**（内部隔离网络 + 链式出口，或 host 直连，见 ``--mode``）
上跑 **1 次小付费会话**，验证三判据齐备才采用 A2：

1. ``result.usage`` 实际进 SessionLedger（stream-json 的 result 事件可解析出
   input/output tokens，落 ``session_end.usage.status=REPORTED``）；
2. 300s 内零停滞（``rc`` 不在 {124,137,143}，wall_s < 300）；
3. egress 探测正常（链式模式下侧车出口探测 ok；host 模式下以「调用成功 + usage 在场」
   作为出口可达的反证）。

三判据全过 → A2 采用（成本轴 = input+output+review tokens）；任一不过 → rc=2 停报，
按 design 口径 A2 判失败、连 3 停滞则停手报 design 再议 A1（不自行动工 A1）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (ensure_private_dir,  # noqa: E402
                                               rsi_s2i_cost_metering_dir,
                                               rsi_s2i_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track.session_runner import (TrackContainer,  # noqa: E402
                                              TrackSessionRunner)

PC_INSTRUCTIONS = {
    "a2_pc": (
        "任务：这是一次探针。请**只回复**这一个 token：OK。不要使用任何工具，"
        "不要写文件，不要解释。"),
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write(path: Path, doc) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2i 成本计量 A2 正控")
    ap.add_argument("--mode", choices=("host", "chain"), default="host",
                    help="host=工程域实际执行路径直连；chain=内部隔离网络+链式出口")
    ap.add_argument("--timeout", type=int, default=300)
    args = ap.parse_args(argv)

    prov = urlparse(os.environ.get("ANTHROPIC_BASE_URL", "")).hostname or "api.anthropic.com"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    root = ensure_private_dir(rsi_s2i_cost_metering_dir() / f"a2_pc_{stamp}", mode=0o700)
    os.chmod(root, 0o777)

    sidecar = None
    network = "host"
    extra_env = {}
    egress_probe = {"mode": "host", "probe": "skipped(host 直连)"}
    if args.mode == "chain":
        from scripts.track.items.push.run_engineering_push import (
            _ensure_internal_network, _start_sidecar_proxy, _stop_sidecar,
            probe_sidecar_egress, sidecar_egress)
        network = _ensure_internal_network()
        log = root / "net" / "actor_proxy.jsonl"
        ensure_private_dir(log.parent, mode=0o700)
        ip, port = _start_sidecar_proxy(network=network, log_path=log,
                                        allow=[prov, "api.anthropic.com"],
                                        chain_host_proxy=True)
        sidecar = _stop_sidecar
        egress_probe = probe_sidecar_egress(prov)
        extra_env = {"HTTPS_PROXY": f"http://{ip}:{port}",
                     "HTTP_PROXY": f"http://{ip}:{port}", "NO_PROXY": "127.0.0.1"}

    led = SessionLedger(rsi_s2i_sessions_dir() / "sessions.jsonl",
                        hard_cap_sessions=260)
    result = {"schema": "simpraxis.rsi_s2i.a2_positive_control.v1", "ts": _now(),
              "mode": args.mode, "provider_host": prov,
              "egress_probe": egress_probe}
    try:
        c = TrackContainer(name=f"simpraxis-s2i-a2pc-{stamp}", project_root=root,
                           network=network, extra_env=extra_env).up()
        try:
            runner = TrackSessionRunner(container=c, ledger=led,
                                        timeout_s=args.timeout, max_turns=2,
                                        instructions=PC_INSTRUCTIONS,
                                        output_format="stream-json")
            sdir = root / "session"
            t0 = time.time()
            res = runner.run(touchpoint="a2_pc", session_dir=sdir,
                             request={"probe": True})
            wall = round(time.time() - t0, 1)
        finally:
            c.down()
    finally:
        if sidecar is not None:
            sidecar()

    usage = res.get("usage") or {}
    rc = int(res.get("rc", -1))
    stalled = rc in (124, 137, 143) or wall >= args.timeout
    tok_in = usage.get("input_tokens")
    tok_out = usage.get("output_tokens")
    usage_reported = (isinstance(tok_in, int) and tok_in > 0
                      and isinstance(tok_out, int) and tok_out >= 0)
    egress_ok = (bool(egress_probe.get("ok", True))
                 if args.mode == "chain" else (rc == 0 and usage_reported))
    criteria = {
        "usage_reported": usage_reported,
        "no_stall_300s": (not stalled) and wall < 300,
        "egress_ok": bool(egress_ok),
    }
    passed = all(criteria.values())
    result.update({
        "rc": rc, "wall_s": wall, "stalled": stalled,
        "usage": usage, "text_head": (res.get("text") or "")[:200],
        "criteria": criteria, "passed": passed,
        "cost_unit_note": "A2 成本口径=input+output+review tokens（价格 UNKNOWN 可并存）",
    })
    _write(root / "a2_positive_control.json", result)
    print(json.dumps({k: result[k] for k in
                      ("mode", "rc", "wall_s", "criteria", "passed", "usage")},
                     ensure_ascii=False))
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
