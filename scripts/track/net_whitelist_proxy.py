#!/usr/bin/env python3
"""最小白名单 CONNECT 代理：只放行给定主机，其余一律拒绝并留痕。

用途（S2f rev5 / T1-2 fresh actor 隔离）：
* actor 容器需要访问**模型供应商端点**才能工作，但不能访问 GitHub / KB 仓等来源；
* 宿主机起本代理，容器设 ``HTTPS_PROXY=http://127.0.0.1:<port>``；
* 白名单来自 ``--allow``（可多次）或环境变量 ``TRACK_NET_ALLOW``（逗号分隔）；
* 每条拒绝写入 ``--log`` 文件（JSONL），作为"隔离生效"的证据（只记录主机名，
  不记录任何请求内容/凭据）。

仅处理 CONNECT（HTTPS 隧道）；明文 HTTP 一律拒绝。
"""
from __future__ import annotations

import argparse
import json
import os
import select
import socket
import socketserver
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path


class _State:
    allow: "set[str]" = set()
    log_path: "Path | None" = None
    #: ("tcp", host, port) | ("unix", path)；S2h 诊断修复起支持 Unix 套接字上游
    #: （容器 → 宿主回环被防火墙丢弃，经 bind mount 的套接字借用宿主出口代理）。
    upstream: "tuple | None" = None
    lock = threading.Lock()


def _log(entry: dict) -> None:
    if _State.log_path is None:
        return
    line = json.dumps({"ts_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                       **entry}, ensure_ascii=False)
    try:
        with _State.lock:
            with open(_State.log_path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except OSError:
        pass                     # 日志失败不得中断隧道（否则客户端看到 ECONNRESET）


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:  # noqa: C901
        data = b""
        self.request.settimeout(20)
        try:
            while b"\r\n\r\n" not in data and len(data) < 8192:
                chunk = self.request.recv(4096)
                if not chunk:
                    return
                data += chunk
        except OSError:
            return
        head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1", "replace")
        lines = head.split("\r\n")
        method, target, _ = (lines[0].split(" ") + ["", "", ""])[:3]
        if method != "CONNECT":
            _log({"decision": "deny", "reason": "non_connect", "method": method})
            self.request.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
            return
        host = target.rsplit(":", 1)[0].strip().lower()
        if host not in _State.allow:
            _log({"decision": "deny", "reason": "host_not_allowed", "host": host})
            self.request.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
            return
        upstream = None
        try:
            if _State.upstream is not None:
                if _State.upstream[0] == "unix":
                    upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    upstream.settimeout(20)
                    upstream.connect(_State.upstream[1])
                else:
                    upstream = socket.create_connection(
                        (_State.upstream[1], _State.upstream[2]), 20)
                req = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n"
                upstream.sendall(req.encode())
                resp = b""
                while b"\r\n\r\n" not in resp and len(resp) < 8192:
                    chunk = upstream.recv(4096)
                    if not chunk:
                        raise OSError("upstream closed")
                    resp += chunk
                status = resp.split(b"\r\n", 1)[0]
                if b" 200 " not in status:
                    # 上游策略拒绝与网络不可达分开留痕（隔离证据判读用）。
                    _log({"decision": "deny", "reason": "upstream_refused",
                          "host": host,
                          "status": status[:80].decode("latin-1", "replace")})
                    upstream.close()
                    self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
                    return
            else:
                upstream = socket.create_connection(
                    (host, int(target.rsplit(":", 1)[1])), 20)
        except OSError:
            if upstream is not None:
                try:
                    upstream.close()
                except OSError:
                    pass
            _log({"decision": "deny", "reason": "upstream_unreachable", "host": host})
            self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            return
        _log({"decision": "allow", "host": host,
              "upstream": _State.upstream[0] if _State.upstream else "direct"})
        self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        try:
            while True:
                r, _, _ = select.select([self.request, upstream], [], [], 300)
                if not r:
                    break
                for src in r:
                    dst = upstream if src is self.request else self.request
                    chunk = src.recv(65536)
                    if not chunk:
                        return
                    dst.sendall(chunk)
        finally:
            upstream.close()


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def serve(*, port: int, allow: "set[str]", log_path: "Path | None",
          bind: str = "127.0.0.1") -> "_Server":
    _State.allow = {a.lower() for a in allow}
    _State.log_path = log_path
    return _Server((bind, port), _Handler)


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="白名单 CONNECT 代理")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--allow", action="append", default=[])
    ap.add_argument("--log", default="")
    ap.add_argument("--print-port", action="store_true")
    ap.add_argument("--upstream", default="", help="上游代理 host:port（允许的主机经它转发）")
    ap.add_argument("--bind", default="127.0.0.1",
                    help="监听地址（内部网络探针用网桥网关地址）")
    args = ap.parse_args(argv)
    allow = set(args.allow) | {h for h in os.environ.get("TRACK_NET_ALLOW", "").split(",") if h}
    if not allow:
        print("需要至少一个 --allow 主机", file=sys.stderr)
        return 2
    log_path = Path(args.log) if args.log else None
    if args.upstream:
        if args.upstream.startswith("unix:"):
            path = args.upstream[len("unix:"):]
            if not path:
                print("--upstream unix:<path> 需要非空路径", file=sys.stderr)
                return 2
            _State.upstream = ("unix", path)
        else:
            uh, _, up = args.upstream.partition(":")
            _State.upstream = ("tcp", uh, int(up or "8080"))
    srv = serve(port=args.port, allow=allow, log_path=log_path, bind=args.bind)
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
