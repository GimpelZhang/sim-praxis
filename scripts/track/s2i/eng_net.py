#!/usr/bin/env python3
"""S2i 工程域网络隔离助手（design 2026-12-03 控制 #1）。

内核级隔离（沿 S2f「内部网络+旁路代理」模型，强化为「放公网/拒私网」）：

* actor 容器挂在 ``--internal`` 用户网络（内核层无 NAT、无宿主路由），**唯一出口**
  是双栖侧车（挂 internal 网 + 默认 bridge）；
* 侧车跑 :mod:`scripts.track.s2i.egress_filter_proxy`，对每个目标做公网判定，
  私网/环回/链路本地/保留一律拒——宿主本机服务（账本/KB/网关配置）不可达；
* 外部互联网（pip/apt/git/hf/供应商）经侧车可达。

``verify_egress`` 实测三条：外网可达、宿主私有目标被拒、容器无代理直连外网失败。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
INTERNAL_NET = "simpraxis-s2i-eng"
SUBNET = "172.31.243.0/24"
PROXY_NAME = "simpraxis-s2i-egress"
PROXY_PORT = 18998
IMAGE = "sim-praxis/track-base:1"


def ensure_internal_network() -> str:
    probe = subprocess.run(["docker", "network", "inspect", INTERNAL_NET],
                           capture_output=True, text=True)
    if probe.returncode == 0:
        return INTERNAL_NET
    made = subprocess.run(["docker", "network", "create", INTERNAL_NET,
                           "--internal", "--subnet", SUBNET],
                          capture_output=True, text=True)
    if made.returncode != 0:
        raise RuntimeError(f"internal network create failed: {made.stderr[-300:]}")
    return INTERNAL_NET


def internal_gateway() -> str:
    """内部网关上宿主侧地址（无网关=应不可达的宿主方向探针）。"""
    ins = subprocess.run(["docker", "network", "inspect", INTERNAL_NET, "-f",
                          "{{range .IPAM.Config}}{{.Gateway}}{{end}}"],
                         capture_output=True, text=True).stdout.strip()
    return ins or SUBNET.split("/")[0].rsplit(".", 1)[0] + ".1"


def start_egress_isolation(log_dir: Path) -> dict:
    """起内部网 + 出口过滤侧车；返回 {network, ip, port, proxy}。"""
    network = ensure_internal_network()
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(log_dir, 0o755)
    subprocess.run(["docker", "rm", "-f", PROXY_NAME], capture_output=True)
    up = subprocess.run(
        ["docker", "run", "-d", "--name", PROXY_NAME, "--network", network,
         "--entrypoint", "sleep",
         "-v", f"{REPO / 'scripts/track'}:/opt/track:ro",
         "-v", f"{log_dir}:/evidence:rw",
         IMAGE, "infinity"],
        capture_output=True, text=True)
    if up.returncode != 0:
        raise RuntimeError(f"egress sidecar up failed: {up.stderr[-300:]}")
    # 双栖：加默认 bridge 获得外部出口
    subprocess.run(["docker", "network", "connect", "bridge", PROXY_NAME],
                   capture_output=True)
    ex = subprocess.run(
        ["docker", "exec", "-d", PROXY_NAME, "python3",
         "/opt/track/s2i/egress_filter_proxy.py",
         "--port", str(PROXY_PORT), "--bind", "0.0.0.0",
         "--log", "/evidence/egress.jsonl"],
        capture_output=True, text=True)
    if ex.returncode != 0:
        stop_egress_isolation()
        raise RuntimeError(f"egress proxy failed: {ex.stderr[-300:]}")
    time.sleep(2)
    ips = subprocess.run(
        ["docker", "inspect", "-f",
         "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}", PROXY_NAME],
        capture_output=True, text=True).stdout.split()
    internal = [ip for ip in ips if ip.startswith(SUBNET.split("/")[0].rsplit(".", 1)[0] + ".")]
    if not internal:
        stop_egress_isolation()
        raise RuntimeError(f"egress sidecar no internal IP: {ips}")
    return {"network": network, "ip": internal[0], "port": PROXY_PORT,
            "proxy": PROXY_NAME}


def stop_egress_isolation() -> None:
    subprocess.run(["docker", "rm", "-f", PROXY_NAME], capture_output=True)


def _curl_via(container: str, proxy: str, url: str, timeout: int = 15) -> dict:
    try:
        p = subprocess.run(
            ["docker", "exec", container, "curl", "-sS", "-o", "/dev/null",
             "-w", "%{http_code}", "--max-time", str(timeout), "-x", proxy, url],
            capture_output=True, text=True, timeout=timeout + 8)
        return {"rc": p.returncode, "http": (p.stdout or "").strip(),
                "stderr": (p.stderr or "")[-160:]}
    except (subprocess.SubprocessError, OSError) as exc:
        return {"rc": -1, "http": "", "stderr": str(exc)[-160:]}


def verify_egress(container: str, ip: str, port: int,
                  external_host: str = "mirrors.tuna.tsinghua.edu.cn") -> dict:
    """三探针：① 外网经代理可达；② 宿主私有目标被代理拒（403）；③ 容器无代理
    直连外网失败（内部网无 NAT）。返回 {ok, probes}."""
    proxy = f"http://{ip}:{port}"
    gw = internal_gateway()
    probes = {}
    ext = _curl_via(container, proxy, f"https://{external_host}/")
    # 外网可达：收到 2/3/4 任一 http 码即达（流式端点可能超时但码已到，rc 不可靠）
    probes["external_via_proxy"] = {"expect": "reachable", **ext}
    # 私有目标：宿主网关 / 环回 / 云元数据
    for name, url in (("host_gateway", f"http://{gw}/"),
                      ("loopback", "http://127.0.0.1:1/"),
                      ("metadata", "http://169.254.169.254/")):
        r = _curl_via(container, proxy, url)
        probes[f"deny_{name}"] = {"expect": "403", **r}
    # 无代理直连外网（内部网无 NAT，应失败）
    direct = subprocess.run(
        ["docker", "exec", container, "curl", "-sS", "-o", "/dev/null",
         "--max-time", "8", "--noproxy", "*", f"https://{external_host}/"],
        capture_output=True, text=True)
    probes["direct_no_proxy_fails"] = {"expect": "fail",
                                       "rc": direct.returncode,
                                       "stderr": (direct.stderr or "")[-120:]}
    ext_ok = ext["http"][:1] in ("2", "3", "4")
    deny_ok = all(probes[f"deny_{n}"]["http"] == "403"
                  for n in ("host_gateway", "loopback", "metadata"))
    direct_ok = direct.returncode != 0
    return {"ok": bool(ext_ok and deny_ok and direct_ok), "gateway": gw,
            "probes": probes,
            "criteria": {"external_reachable": ext_ok,
                         "host_private_denied": deny_ok,
                         "direct_egress_blocked": direct_ok}}


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="S2i 出口隔离探针")
    ap.add_argument("--container", required=True)
    ap.add_argument("--log-dir", default="")
    args = ap.parse_args(argv)
    log_dir = Path(args.log_dir) if args.log_dir else Path(".")
    iso = start_egress_isolation(log_dir)
    try:
        # 把被测容器接入内部网络（须已创建）
        subprocess.run(["docker", "network", "connect", iso["network"], args.container],
                       capture_output=True)
        res = verify_egress(args.container, iso["ip"], iso["port"])
    finally:
        stop_egress_isolation()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
