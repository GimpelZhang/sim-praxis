#!/usr/bin/env python3
"""S2i 工程域出口过滤代理（design 2026-12-03 控制 #1 落地）。

设计：工程域 actor 需要**外部互联网可达**（pip/apt/git/hf/供应商——「做更多」的
安装本体需求 + incumbent 真实能力面），但**宿主本机服务必须不可达**（账本/KB 数据层/
网关配置都在宿主上——「真正的危险面」）。

实现：本代理跑在**双栖**侧车里（挂着 ``--internal`` 隔离网 + 默认 bridge）。actor
容器在 ``--internal`` 网上，**除了侧车没有别的路由**——宿主方向由内核隔离天然封死；
外网方向只能经本代理。本代理对每个目标做 **公网判定**：解析目标主机，任一解析 IP
落私网/环回/链路本地/保留/组播/未指定 → 拒绝（并留痕）；全部公网 → 放行。

既支持 HTTPS（CONNECT 隧道）也支持明文 HTTP（apt 老镜像）转发。每条决策落 JSONL
（供 design 控制 #3「逐会话外联审计」核对目的地，评审时扫 KB/凭据模式）。

安全边界：本代理是 actor 无法绕过的唯一出口（侧车在 actor 的 netns 之外、actor 无
宿主访问）。DNS 在代理侧解析再连**已校验的 IP**，规避 DNS rebinding 到私网。
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import select
import socket
import socketserver
import sys
import threading
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

_HEAD_LIMIT = 32768


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_public(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return not (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified)


def _resolve_public(host: str, port: int) -> "tuple[str | None, list[str]]":
    """把 host 解析成 IP；返回 (可连的公网 IP 或 None, 拒绝的私有 IP 列表).

    只要出现任一私有/环回 IP 即整体拒绝（防 rebinding/混杂解析）。
    """
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        return None, [f"dns_fail:{exc}"]
    ips = []
    for info in infos:
        ip = info[4][0]
        if ip not in ips:
            ips.append(ip)
    bad = [ip for ip in ips if not _is_public(ip)]
    if bad:
        return None, bad
    return (ips[0] if ips else None), []


class _State:
    log_path: "Path | None" = None
    lock = threading.Lock()


def _log(entry: dict) -> None:
    if _State.log_path is None:
        return
    line = json.dumps({"ts_utc": _now(), **entry}, ensure_ascii=False)
    try:
        with _State.lock:
            with open(_State.log_path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except OSError:
        pass


def _read_head(sock: socket.socket) -> "tuple[bytes, bytes]":
    data = b""
    sock.settimeout(20)
    while b"\r\n\r\n" not in data and len(data) < _HEAD_LIMIT:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    return head, rest


def _pipe(a: socket.socket, b: socket.socket) -> None:
    try:
        while True:
            r, _, _ = select.select([a, b], [], [], 300)
            if not r:
                return
            for src in r:
                dst = b if src is a else a
                chunk = src.recv(65536)
                if not chunk:
                    return
                dst.sendall(chunk)
    except OSError:
        return


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:  # noqa: C901
        head, rest = _read_head(self.request)
        if not head:
            return
        lines = head.decode("latin-1", "replace").split("\r\n")
        try:
            method, target, _ = (lines[0].split(" ") + ["", "", ""])[:3]
        except ValueError:
            _log({"decision": "deny", "reason": "bad_request_line"})
            self.request.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
            return
        if method.upper() == "CONNECT":
            self._do_connect(target)
        elif method.upper() in ("GET", "POST", "HEAD", "PUT", "DELETE", "OPTIONS", "PATCH"):
            self._do_http(method, target, head, rest)
        else:
            _log({"decision": "deny", "reason": "unsupported_method", "method": method})
            self.request.sendall(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")

    def _deny(self, reason: str, host: str, bad: list[str]) -> None:
        _log({"decision": "deny", "reason": reason, "host": host,
              "resolved_private": bad})
        self.request.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")

    def _do_connect(self, target: str) -> None:
        host, _, port_s = target.rpartition(":")
        host = host.strip().lower()
        try:
            port = int(port_s)
        except ValueError:
            self._deny("bad_port", target, [])
            return
        ip, bad = _resolve_public(host, port)
        if ip is None:
            self._deny("non_public_or_unresolvable", host, bad)
            return
        try:
            up = socket.create_connection((ip, port), 20)
        except OSError:
            _log({"decision": "deny", "reason": "upstream_unreachable", "host": host})
            self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            return
        _log({"decision": "allow", "kind": "connect", "host": host, "ip": ip})
        self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        try:
            _pipe(self.request, up)
        finally:
            up.close()

    def _do_http(self, method: str, target: str, head: bytes, rest: bytes) -> None:
        parsed = urllib.parse.urlsplit(target)
        host = (parsed.hostname or "").strip().lower()
        if not parsed.scheme or not host:
            # 无绝对 URI（非代理式请求）：拒绝，避免被当普通 web server 滥用
            self._deny("not_proxy_style", target[:80], [])
            return
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        ip, bad = _resolve_public(host, port)
        if ip is None:
            self._deny("non_public_or_unresolvable", host, bad)
            return
        try:
            up = socket.create_connection((ip, port), 20)
        except OSError:
            _log({"decision": "deny", "reason": "upstream_unreachable", "host": host})
            self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            return
        _log({"decision": "allow", "kind": "http", "method": method,
              "host": host, "ip": ip})
        # 改写请求行为 origin-form（去掉绝对 URI 的 scheme://host），转发并回传
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        crlf = b"\r\n"
        first_line = head.split(crlf, 1)[0].decode("latin-1")
        parts = first_line.split(" ")
        version = parts[2] if len(parts) > 2 else "HTTP/1.1"
        req_line = "{} {} {}".format(method, path, version)
        rest_headers = crlf.join(head.split(crlf)[1:])
        forwarded = req_line.encode("latin-1") + crlf + rest_headers
        try:
            up.sendall(forwarded + crlf + crlf + rest)
            _pipe(self.request, up)
        finally:
            up.close()


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2i 出口过滤代理（放公网，拒私网）")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--log", default="")
    ap.add_argument("--print-port", action="store_true")
    ap.add_argument("--bind", default="0.0.0.0")
    args = ap.parse_args(argv)
    _State.log_path = Path(args.log) if args.log else None
    srv = _Server((args.bind, args.port), _Handler)
    port = srv.server_address[1]
    if args.print_port:
        print(port, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
