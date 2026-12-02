#!/usr/bin/env python3
"""Unix 套接字 ↔ TCP 中继（宿主侧；S2h 诊断修复，2026-12-02）。

用途：任务容器在 ``--internal`` 网络里无法访问宿主回环（容器→宿主被防火墙丢弃），
而宿主既有出口代理只监听 ``127.0.0.1:<port>``。容器内旁路代理因此只能**直连**
供应商端点——实测该直连路径对 opencode.ai 大幅降级（125 KB 静态页 40 s 收不完；
LLM 流每 15–60 s 空档），而经宿主代理 <3 s。本中继把宿主环回面以 **Unix 套接字**
（bind mount 进容器）暴露给容器内旁路代理，使其得以 ``--upstream`` 到健康出口。

安全面：中继只做字节搬运，不放行任何主机；白名单判断仍在容器内
``net_whitelist_proxy``（``--upstream unix:/relay/relay.sock``）。
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, OSError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.close()
        except Exception:  # noqa: BLE001 —— 关闭失败不影响另一端
            pass


async def _handle(unix_reader: asyncio.StreamReader,
                  unix_writer: asyncio.StreamWriter, host: str, port: int) -> None:
    try:
        tcp_reader, tcp_writer = await asyncio.open_connection(host, port)
    except OSError:
        unix_writer.close()
        return
    await asyncio.gather(_pipe(unix_reader, tcp_writer), _pipe(tcp_reader, unix_writer))


async def _serve(sock_path: Path, host: str, port: int) -> None:
    server = await asyncio.start_unix_server(
        lambda r, w: _handle(r, w, host, port), path=str(sock_path))
    # 0666：容器内旁路代理（root）与可能的非 root 用户都要能连。上游是宿主
    # **回环**出口代理，本机用户本就可直连 127.0.0.1:<port>，故不扩大暴露面；
    # 若未来把上游改为非回环地址，须同步重估此权限。
    os.chmod(sock_path, 0o666)
    async with server:
        await server.serve_forever()


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="Unix 套接字 → TCP 中继（宿主侧）")
    ap.add_argument("--unix", required=True, help="监听 Unix 套接字路径")
    ap.add_argument("--tcp", required=True, help="上游 TCP host:port（如宿主出口代理）")
    args = ap.parse_args(argv)
    host, _, port = args.tcp.rpartition(":")
    sock = Path(args.unix)
    if sock.exists():
        sock.unlink()
    try:
        asyncio.run(_serve(sock, host or "127.0.0.1", int(port)))
    except KeyboardInterrupt:
        pass
    finally:
        try:
            sock.unlink()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
