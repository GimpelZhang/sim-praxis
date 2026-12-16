#!/usr/bin/env python3
"""S2E1 actor 网络隔离：Docker --internal 网络 + 白名单侧车代理（复用成熟实现）。

* actor 容器只接内部网络（无外网 NAT，原始 socket 无法外连）；
* 白名单 CONNECT 代理容器双接 internal + bridge，仅放行模型供应商主机；
* 宿主回环出口代理由 Unix 套接字中继链入（S2h 诊断：容器直连供应商路径降级）；
* 允许/拒绝逐条写 ``<log_dir>/<log_name>``（只记主机名，不记请求内容/凭据）。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
NET_NAME = "simpraxis-s2e1-int"
SUBNET = "172.31.243.0/24"
PROXY_NAME = "simpraxis-s2e1-proxy"
PROXY_PORT = 18998
SIDECAR_IMAGE = "sim-praxis/track-base:1"

_STATE: "dict[str, Any]" = {"relay": None, "relay_dir": "", "active": False}


def _upstream_proxy() -> str:
    for key in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
        val = os.environ.get(key) or ""
        if val.startswith("http://127.0.0.1:") or val.startswith("http://localhost:"):
            return val.split("//", 1)[1].rstrip("/")
    return ""


def ensure_internal_network() -> str:
    probe = subprocess.run(["docker", "network", "inspect", NET_NAME],
                           capture_output=True, text=True)
    if probe.returncode == 0:
        return NET_NAME
    made = subprocess.run(["docker", "network", "create", NET_NAME,
                           "--internal", "--subnet", SUBNET],
                          capture_output=True, text=True)
    if made.returncode != 0:
        raise RuntimeError(f"internal network create failed: {made.stderr[-300:]}")
    return NET_NAME


def start_sidecar_proxy(*, network: str, log_path: Path,
                        allow: "list[str]",
                        chain_host_proxy: bool = True) -> "tuple[str, int]":
    hostport = ""
    if chain_host_proxy:
        hostport = _upstream_proxy()
        if not hostport:
            raise RuntimeError("chain_host_proxy requested but no loopback host proxy configured")
    stop_sidecar()
    log_dir = Path(log_path).parent
    log_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(log_dir, 0o700)
    relay_mount: "list[str]" = []
    upstream_arg = ""
    if hostport:
        try:
            relay_dir = tempfile.mkdtemp(prefix="s2e1-relay-")
            os.chmod(relay_dir, 0o755)
            sock = Path(relay_dir) / "relay.sock"
            relay_err = log_dir / "relay.stderr"
            with open(relay_err, "wb") as err_fh:
                proc = subprocess.Popen(
                    [sys.executable, str(REPO / "scripts/track/net_relay.py"),
                     "--unix", str(sock), "--tcp", hostport],
                    stdout=subprocess.DEVNULL, stderr=err_fh)
            _STATE["relay"] = proc
            _STATE["relay_dir"] = relay_dir
            deadline = time.time() + 15
            while not sock.exists() and time.time() < deadline:
                if proc.poll() is not None:
                    break
                time.sleep(0.1)
            if not sock.exists():
                tail = relay_err.read_text()[-300:] if relay_err.is_file() else ""
                raise RuntimeError(f"host relay socket did not appear: {tail}")
            relay_mount = ["-v", f"{relay_dir}:/relay:ro"]
            upstream_arg = "unix:/relay/relay.sock"
        except Exception:
            stop_sidecar()
            raise
    try:
        up = subprocess.run(
            ["docker", "run", "-d", "--name", PROXY_NAME, "--network", network,
             "--entrypoint", "sleep",
             "-v", f"{REPO / 'scripts/track'}:/opt/track:ro",
             "-v", f"{log_dir}:/evidence:rw", *relay_mount,
             SIDECAR_IMAGE, "infinity"],
            capture_output=True, text=True)
    except (subprocess.SubprocessError, OSError):
        stop_sidecar()
        raise
    if up.returncode != 0:
        stop_sidecar()
        raise RuntimeError(f"sidecar up failed: {up.stderr[-300:]}")
    subprocess.run(["docker", "network", "connect", "bridge", PROXY_NAME],
                   capture_output=True)
    ex = subprocess.run(
        ["docker", "exec", "-d", PROXY_NAME, "python3",
         "/opt/track/net_whitelist_proxy.py",
         "--port", str(PROXY_PORT), "--bind", "0.0.0.0",
         "--log", f"/evidence/{Path(log_path).name}"]
        + (["--upstream", upstream_arg] if upstream_arg else [])
        + sum([["--allow", h] for h in allow], []),
        capture_output=True, text=True)
    if ex.returncode != 0:
        stop_sidecar()
        raise RuntimeError(f"sidecar proxy failed: {ex.stderr[-300:]}")
    time.sleep(1.5)
    ips = subprocess.run(
        ["docker", "inspect", "-f",
         "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}", PROXY_NAME],
        capture_output=True, text=True).stdout.split()
    internal = [ip for ip in ips if ip.startswith("172.31.243.")]
    if not internal:
        stop_sidecar()
        raise RuntimeError(f"sidecar has no internal-network IP: {ips}")
    _STATE["active"] = bool(upstream_arg)
    return internal[0], PROXY_PORT


def stop_sidecar() -> None:
    _STATE["active"] = False
    subprocess.run(["docker", "rm", "-f", PROXY_NAME], capture_output=True)
    proc = _STATE.get("relay")
    if proc is not None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        _STATE["relay"] = None
    relay_dir = _STATE.get("relay_dir")
    if relay_dir:
        shutil.rmtree(relay_dir, ignore_errors=True)
        _STATE["relay_dir"] = ""


def teardown_network() -> None:
    stop_sidecar()
    subprocess.run(["docker", "network", "rm", NET_NAME], capture_output=True)


def proxy_env(proxy_ip: str, proxy_port: int) -> "dict[str, str]":
    url = f"http://{proxy_ip}:{proxy_port}"
    return {
        "HTTPS_PROXY": url, "HTTP_PROXY": url,
        "https_proxy": url, "http_proxy": url,
        "ALL_PROXY": "", "NO_PROXY": "127.0.0.1,localhost",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
    }


def read_proxy_log(path: Path) -> "dict[str, Any]":
    p = Path(path)
    if not p.is_file():
        return {"lines": 0, "allow": 0, "deny": 0, "denied_hosts": []}
    import json
    allow = deny = 0
    denied = []
    lines = 0
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip():
            continue
        lines += 1
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if d.get("decision") == "allow":
            allow += 1
        else:
            deny += 1
            if d.get("host"):
                denied.append(d["host"])
    return {"lines": lines, "allow": allow, "deny": deny,
            "denied_hosts": sorted(set(denied))}
