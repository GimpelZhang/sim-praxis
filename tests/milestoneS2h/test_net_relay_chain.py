"""旁路代理 Unix 上游链路（S2h 诊断修复）：net_relay + net_whitelist_proxy。

容器→宿主回环被防火墙丢弃；宿主出口代理只监听 127.0.0.1。修复路径为
宿主 ``net_relay.py``（unix→tcp）+ 容器内代理 ``--upstream unix:<sock>``。
本测试用假上游代理（自己完成 CONNECT 200）端到端验证链路与拒绝面。
"""
from __future__ import annotations

import importlib.util
import socketserver
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


class _FakeProxy(socketserver.BaseRequestHandler):
    def handle(self) -> None:  # pragma: no cover - 线程内
        data = b""
        self.request.settimeout(10)
        while b"\r\n\r\n" not in data:
            chunk = self.request.recv(4096)
            if not chunk:
                return
            data += chunk
        self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        while True:
            chunk = self.request.recv(65536)
            if not chunk:
                return
            self.request.sendall(chunk)


@pytest.fixture()
def chain(tmp_path):
    upstream = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _FakeProxy)
    upstream.daemon_threads = True
    t1 = threading.Thread(target=upstream.serve_forever, daemon=True)
    t1.start()
    up_port = upstream.server_address[1]

    sock = tmp_path / "relay.sock"
    relay = None
    srv = None
    try:
        relay = subprocess.Popen(
            [sys.executable, str(REPO / "scripts/track/net_relay.py"),
             "--unix", str(sock), "--tcp", f"127.0.0.1:{up_port}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 15
        while not sock.exists() and time.time() < deadline:
            time.sleep(0.05)
        assert sock.exists(), "relay socket not created"

        spec = importlib.util.spec_from_file_location(
            "net_whitelist_proxy", REPO / "scripts/track/net_whitelist_proxy.py")
        proxy_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(proxy_mod)
        proxy_mod._State.upstream = ("unix", str(sock))
        log = tmp_path / "proxy.jsonl"
        srv = proxy_mod.serve(port=0, allow={"test.local"}, log_path=log,
                              bind="127.0.0.1")
        t2 = threading.Thread(target=srv.serve_forever, daemon=True)
        t2.start()
        yield {"port": srv.server_address[1], "log": log, "sock": str(sock),
               "upstream_port": up_port}
    finally:
        if srv is not None:
            srv.shutdown()
        upstream.shutdown()
        if relay is not None:
            relay.terminate()
            try:
                relay.wait(timeout=10)
            except subprocess.TimeoutExpired:
                relay.kill()


def _connect(port: int, host: str) -> "tuple[object, bytes]":
    import socket
    s = socket.create_connection(("127.0.0.1", port), 10)
    s.settimeout(10)
    s.sendall(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode())
    return s, s.recv(4096)


def test_chain_allows_and_echoes(chain):
    s, resp = _connect(chain["port"], "test.local")
    assert b" 200 " in resp
    s.sendall(b"ping-1mb")
    assert s.recv(4096) == b"ping-1mb"
    s.close()
    log = chain["log"].read_bytes()
    assert b'"allow"' in log and b'"upstream": "unix"' in log


def test_chain_denies_unlisted(chain):
    s, resp = _connect(chain["port"], "evil.example")
    assert b" 403 " in resp
    s.close()
    log = chain["log"].read_bytes()
    assert b"host_not_allowed" in log and b"evil.example" in log


def test_chain_large_payload_no_deadlock(chain):
    payload = b"x" * (1024 * 1024)
    s, resp = _connect(chain["port"], "test.local")
    assert b" 200 " in resp
    s.sendall(payload)
    got = b""
    while len(got) < len(payload):
        chunk = s.recv(65536)
        if not chunk:
            break
        got += chunk
    s.close()
    assert got == payload


def test_chain_requires_host_proxy(monkeypatch, tmp_path):
    """chain 请求但无宿主回环代理 → fail-closed（不得静默回退直连）。"""
    from scripts.track.items.push import run_engineering_push as EP
    monkeypatch.setattr(EP, "_upstream_proxy", lambda: "")
    with pytest.raises(RuntimeError, match="no loopback host proxy"):
        EP._start_sidecar_proxy(network="unused", log_path=tmp_path / "p.jsonl",
                                allow=["a.example"], chain_host_proxy=True)


def test_cli_upstream_unix_end_to_end(chain, tmp_path):
    """生产 CLI 路径 `--upstream unix:<sock>`（评审 M1：不绕过 main() 解析）。"""
    import socket
    log = tmp_path / "cli.jsonl"
    proc = subprocess.Popen(
        [sys.executable, str(REPO / "scripts/track/net_whitelist_proxy.py"),
         "--port", "0", "--print-port", "--bind", "127.0.0.1",
         "--upstream", f"unix:{chain['sock']}", "--allow", "test.local",
         "--log", str(log)],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        port = int(proc.stdout.readline().strip())
        s = socket.create_connection(("127.0.0.1", port), 10)
        s.settimeout(10)
        s.sendall(b"CONNECT test.local:443 HTTP/1.1\r\nHost: test.local:443\r\n\r\n")
        assert b" 200 " in s.recv(4096)
        s.sendall(b"cli-path")
        assert s.recv(4096) == b"cli-path"
        s.close()
    finally:
        proc.terminate()
        proc.wait(timeout=10)
    assert b'"upstream": "unix"' in log.read_bytes()
