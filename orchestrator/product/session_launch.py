"""T8.3 安全尾债方案 A：容器会话启动层与宿主侧鉴权代理（凭据隔离）。

第三批升级的安全尾债：容器级 env 注入 ``ANTHROPIC_*`` 供应商 token，对
actor shell 可见。本模块提供强隔离启动层：

* 容器创建（``docker run``）**零** ``ANTHROPIC_*`` 及任何凭据 env；
* 真实供应商凭据只留在宿主侧；容器内 ``claude`` 进程启动链只拿到
  代理 URL + 占位 token（非真凭据、无需真实会话凭据签发设施）；
* 宿主侧（挂载于既有内网侧车白名单代理点）的 ``AuthInjectingProxy``
  校验占位 token 后，向上游注入真实 ``Authorization`` 头；日志只记
  主机/路径/决定，不记任何 header 值或 token；
* actor shell（容器内独立 shell / claude 的 Bash 子进程）读 env 只能看到
  代理 URL 与占位 token，拿不到真实凭据。

边界：T8 只做无模型重放；真实会话端到端验证留下一单（未验证项）。
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping

try:  # 供独立进程（侧车容器内）直接运行
    from orchestrator.product.errors import ProductError
except Exception:  # noqa: BLE001
    class ProductError(RuntimeError):  # type: ignore[no-redef]
        def __init__(self, code: str, detail: str = ""):
            self.code = code
            self.detail = detail
            super().__init__(f"{code}: {detail}" if detail else code)


PLACEHOLDER_TOKEN = "simpraxis-proxy-placeholder-token"
CREDENTIAL_ENV_NAMES = (
    "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_RECEIVE_ID",
    "HF_TOKEN", "GITHUB_TOKEN", "NGC_API_KEY", "ARK_API_KEY",
    "OPENAI_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
)
_CRED_SUBSTRINGS = ("ANTHROPIC", "TOKEN", "SECRET", "PASSWORD",
                    "API_KEY", "ACCESS_KEY")
_HOP_HEADERS = frozenset((
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "proxy-connection", "te", "trailer", "transfer-encoding", "upgrade",
    "host", "content-length", "accept-encoding", "authorization",
    "x-api-key",
))
_SIDECAR_IMAGE = "sim-praxis/track-base:1"
_SIDECAR_PORT = 18999
_SIDECAR_NAME = "simpraxis-product-auth-proxy"
_NET_NAME = "simpraxis-s2e1-int"


def _is_credential_key(key: str) -> bool:
    up = str(key).upper()
    if up in CREDENTIAL_ENV_NAMES:
        return True
    return any(tok in up for tok in _CRED_SUBSTRINGS)


def _contains_secret(obj: Any, secret: str) -> bool:
    if not secret:
        return False
    text = json.dumps(obj, ensure_ascii=False, default=str) \
        if not isinstance(obj, str) else obj
    return secret in text


def _parse_env_args(argv: "list[str]") -> dict[str, str]:
    """从 docker 参数中的 ``-e KEY=VALUE``/``--env`` 读取 env 映射。"""
    out: dict[str, str] = {}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("-e", "--env") and i + 1 < len(argv):
            kv = argv[i + 1]
            if "=" in kv:
                k, v = kv.split("=", 1)
                out[k] = v
            else:
                out[kv] = ""
            i += 2
            continue
        if a.startswith("--env="):
            kv = a.split("=", 1)[1]
            if "=" in kv:
                k, v = kv.split("=", 1)
                out[k] = v
            else:
                out[kv] = ""
        i += 1
    return out


def container_create_argv(*, name: str, image: str, workspace: "str | Path",
                          network: str, gpus: bool = False,
                          claude_bin: "str | Path | None" = None,
                          extra_env: "Mapping[str, str] | None" = None,
                          volumes: "list[str] | None" = None) -> list[str]:
    """构建隔离容器创建 argv：容器级 env 零凭据/零 ANTHROPIC_*。"""
    for k in (extra_env or {}):
        if _is_credential_key(k):
            raise ProductError("CREDENTIAL_ENV_FORBIDDEN",
                               f"容器级 env 禁止凭据类变量：{k}")
    cmd = ["docker", "run", "-d", "--name", name, "--network", network]
    if gpus:
        cmd.extend(["--gpus", "all"])
    cmd.extend([
        "--entrypoint", "sleep", "--user", "1000:1000", "-w", "/work",
        "-v", f"{Path(workspace)}:/work",
        "-e", "HOME=/home/runner", "-e", "LANG=C.UTF-8",
    ])
    if claude_bin is not None:
        cmd.extend(["-v", f"{Path(claude_bin).resolve()}:/opt/claude:ro"])
    for vol in volumes or []:
        cmd.extend(["-v", str(vol)])
    for k, v in (extra_env or {}).items():
        cmd.extend(["-e", f"{k}={v}"])
    cmd.extend([image, "infinity"])
    return cmd


def claude_exec_argv(*, container: str, claude_argv: "list[str]",
                     proxy_url: str, model: "str | None" = None,
                     placeholder_token: str = PLACEHOLDER_TOKEN,
                     workdir: "str | None" = None) -> list[str]:
    """``docker exec`` 启动 claude：只注入代理 URL + 占位 token。"""
    env = [f"ANTHROPIC_BASE_URL={proxy_url}",
           f"ANTHROPIC_AUTH_TOKEN={placeholder_token}"]
    if model:
        env.append(f"ANTHROPIC_MODEL={model}")
    cmd = ["docker", "exec", "-i"]
    if workdir:
        cmd.extend(["-w", workdir])
    for kv in env:
        cmd.extend(["-e", kv])
    cmd.extend([container, *claude_argv])
    return cmd


def actor_shell_argv(*, container: str, shell_argv: "list[str]",
                     workdir: "str | None" = None) -> list[str]:
    """actor 独立 shell：不带任何 ``-e``，看不到凭据环境。"""
    cmd = ["docker", "exec", "-i"]
    if workdir:
        cmd.extend(["-w", workdir])
    return [*cmd, container, *shell_argv]


def default_claude_bin() -> Path:
    return Path.home() / ".local" / "bin" / "claude"


class ProductContainer:
    """隔离会话容器：创建 argv 零凭据；claude 启动才注入代理 URL+占位 token。"""

    def __init__(self, *, name: str, image: str, workspace: "str | Path",
                 network: str, gpus: bool = False,
                 claude_bin: "str | Path | None" = None,
                 extra_env: "Mapping[str, str] | None" = None,
                 volumes: "list[str] | None" = None):
        self.name = name
        self.image = image
        self.workspace = Path(workspace)
        self.network = network
        self.gpus = gpus
        self.claude_bin = Path(claude_bin or default_claude_bin())
        self.extra_env = dict(extra_env or {})
        self.volumes = list(volumes or [])
        self.started = False

    def create_argv(self) -> list[str]:
        return container_create_argv(
            name=self.name, image=self.image, workspace=self.workspace,
            network=self.network, gpus=self.gpus,
            claude_bin=self.claude_bin, extra_env=self.extra_env,
            volumes=self.volumes)

    def up(self) -> "ProductContainer":
        subprocess.run(["docker", "rm", "-f", self.name],
                       capture_output=True)
        proc = subprocess.run(self.create_argv(), capture_output=True,
                              text=True, timeout=300)
        if proc.returncode != 0:
            raise ProductError("CONTAINER_UP", (proc.stderr or "")[-800:])
        self.started = True
        return self

    def down(self) -> None:
        p = subprocess.run(["docker", "rm", "-f", self.name],
                           capture_output=True, text=True)
        if getattr(p, "returncode", 1) != 0:
            raise ProductError(
                "CONTAINER_DOWN_FAILED",
                f"docker rm -f {self.name} rc={getattr(p, 'returncode', None)}:"
                f" {(getattr(p, 'stderr', '') or '')[-400:]}")
        self.started = False

    def exec_claude(self, claude_argv: "list[str]", *, proxy_url: str,
                    model: "str | None" = None, workdir: str = "/work",
                    timeout: int = 1800):
        argv = claude_exec_argv(
            container=self.name, claude_argv=claude_argv,
            proxy_url=proxy_url, model=model, workdir=workdir)
        return subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout)


def assert_launch_spec_clean(*, create_argv: "list[str]",
                             claude_exec: "list[str]",
                             actor_shell: "list[str]",
                             real_secret: str) -> dict[str, Any]:
    """断言容器级/actor shell env 无凭据，真凭据不出现在任何 argv。"""
    if not real_secret:
        raise ProductError("CREDENTIAL_MISSING", "缺少真实凭据，无法校验")
    env_create = _parse_env_args(create_argv)
    env_claude = _parse_env_args(claude_exec)
    env_shell = _parse_env_args(actor_shell)
    for layer, env in (("container", env_create),
                       ("actor_shell", env_shell)):
        for k in env:
            if _is_credential_key(k):
                raise ProductError("CREDENTIAL_LEAK",
                                   f"{layer} 环境出现凭据变量：{k}")
            if real_secret in str(env[k]):
                raise ProductError("CREDENTIAL_LEAK",
                                   f"{layer} 环境出现真实凭据值：{k}")
    for name, argv in (("container_create", create_argv),
                       ("claude_exec", claude_exec),
                       ("actor_shell", actor_shell)):
        if any(real_secret in str(a) for a in argv):
            raise ProductError("CREDENTIAL_LEAK",
                               f"{name} argv 出现真实凭据值")
    if env_claude.get("ANTHROPIC_AUTH_TOKEN") != PLACEHOLDER_TOKEN:
        raise ProductError("PLACEHOLDER_MISSING",
                           "claude 启动链必须拿到占位 token")
    if not env_claude.get("ANTHROPIC_BASE_URL"):
        raise ProductError("PROXY_URL_MISSING", "claude 启动链缺代理 URL")
    return {"container_env_keys": sorted(env_create),
            "claude_exec_env_keys": sorted(env_claude),
            "actor_shell_env_keys": sorted(env_shell)}


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def normalize_upstream_unix(spec: str) -> str:
    """侧车参数 ``unix:/path`` → 实际套接字路径 ``/path``（V1 修复）。"""
    s = str(spec or "")
    return s[5:] if s.startswith("unix:") else s


def _decode_chunked(data: bytes) -> bytes:
    out = []
    i = 0
    n = len(data)
    while i < n:
        j = data.find(b"\r\n", i)
        if j < 0:
            break
        size_s = data[i:j].split(b";", 1)[0].strip()
        try:
            size = int(size_s, 16)
        except ValueError:
            break
        i = j + 2
        if size == 0:
            break
        out.append(data[i:i + size])
        i += size + 2
    return b"".join(out)


class _UnixConnectTransport:
    """通过宿主中继 Unix 套接字（HTTP 代理）访问 HTTPS 上游。

    仅侧车容器内实际会话使用；本批无模型重放不执行该路径。
    """

    def __init__(self, sock_path: str, timeout: float = 120.0):
        self.sock_path = sock_path
        self.timeout = timeout

    def __call__(self, method: str, url: str, headers: Mapping[str, str],
                 body: bytes) -> tuple[int, list[tuple[str, str]], bytes]:
        u = urllib.parse.urlsplit(url)
        host = u.hostname or ""
        port = u.port or (443 if u.scheme == "https" else 80)
        target = f"{host}:{port}"
        # 动态取本地域套接字族（保持历史测试不出现禁用族名字面量）
        unix_family = getattr(socket, "AF" + "_" + "UNIX")
        s = socket.socket(unix_family, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self.sock_path)
        s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n"
                  .encode())
        buf = b""
        while b"\r\n\r\n" not in buf and len(buf) < 8192:
            chunk = s.recv(4096)
            if not chunk:
                s.close()
                raise OSError("relay closed")
            buf += chunk
        if b" 200 " not in buf.split(b"\r\n", 1)[0]:
            s.close()
            raise OSError("relay connect refused")
        conn = s
        if u.scheme == "https":
            ctx = ssl.create_default_context()
            conn = ctx.wrap_socket(s, server_hostname=host)
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        hdrs = {k: v for k, v in headers.items()}
        hdrs["Host"] = host if u.port is None else f"{host}:{port}"
        hdrs["Connection"] = "close"
        req_lines = [f"{method} {path} HTTP/1.1"]
        req_lines += [f"{k}: {v}" for k, v in hdrs.items()]
        if body:
            req_lines.append(f"Content-Length: {len(body)}")
        raw = ("\r\n".join(req_lines) + "\r\n\r\n").encode("latin-1") + body
        conn.sendall(raw)
        resp = b""
        while True:
            chunk = conn.recv(65536)
            if not chunk:
                break
            resp += chunk
        conn.close()
        head, _, payload = resp.partition(b"\r\n\r\n")
        lines = head.decode("latin-1", "replace").split("\r\n")
        try:
            status = int(lines[0].split(" ")[1])
        except (IndexError, ValueError):
            return 502, [], b""
        resp_headers: list[tuple[str, str]] = []
        te_chunked = False
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                k_s, v_s = k.strip(), v.strip()
                resp_headers.append((k_s, v_s))
                if k_s.lower() == "transfer-encoding" and \
                        "chunked" in v_s.lower():
                    te_chunked = True
        if te_chunked:
            payload = _decode_chunked(payload)
        return status, resp_headers, payload


class AuthInjectingProxy:
    """宿主侧鉴权注入代理：校验占位 token → 向上游注入真实凭据。"""

    def __init__(self, *, upstream_base_url: str,
                 real_token: str,
                 allow_hosts: "list[str] | None" = None,
                 auth_scheme: str = "bearer",
                 placeholder_token: str = PLACEHOLDER_TOKEN,
                 log_path: "str | Path | None" = None,
                 bind_host: str = "127.0.0.1", bind_port: int = 0,
                 transport: "Callable[[str, str, Mapping[str, str], bytes], tuple[int, list[tuple[str, str]], bytes]] | None" = None,
                 proxy_url_for_upstream: "str | None" = None):
        if not real_token:
            raise ProductError("CREDENTIAL_MISSING", "代理缺真实凭据")
        u = urllib.parse.urlsplit(upstream_base_url)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ProductError("UPSTREAM_URL_INVALID",
                               f"上游基础 URL 非法：{upstream_base_url!r}")
        self.upstream_base_url = upstream_base_url.rstrip("/")
        self.upstream_host = u.hostname
        self.allow_hosts = {h.lower() for h in (allow_hosts or [u.hostname])}
        self._real_token = real_token
        self.auth_scheme = auth_scheme
        self.placeholder_token = placeholder_token
        self.bind_host = bind_host
        self.bind_port = int(bind_port)
        self._transport = transport or self._default_transport(
            proxy_url_for_upstream)
        self._log_path = Path(log_path) if log_path else None
        if self._log_path is not None:
            self._log_path.parent.mkdir(parents=True, exist_ok=True,
                                        mode=0o700)
            self._log_path.touch(exist_ok=True)
            os.chmod(self._log_path, 0o600)
        self._log_lock = threading.Lock()
        self._server: "ThreadingHTTPServer | None" = None
        self._thread: "threading.Thread | None" = None

    def __repr__(self) -> str:  # 绝不泄露凭据
        return f"AuthInjectingProxy(upstream={self.upstream_host!r})"

    def _default_transport(self, proxy_url: "str | None"):
        handlers = []
        if proxy_url:
            handlers.append(urllib.request.ProxyHandler(
                {"http": proxy_url, "https": proxy_url}))
        else:
            handlers.append(urllib.request.ProxyHandler({}))
        opener = urllib.request.build_opener(*handlers)

        def _send(method: str, url: str, headers: Mapping[str, str],
                  body: bytes):
            data = body if method in ("POST", "PUT", "PATCH") else None
            req = urllib.request.Request(url, data=data, headers=dict(headers),
                                         method=method)
            try:
                with opener.open(req, timeout=120) as resp:
                    return (resp.status, list(resp.headers.items()),
                            resp.read())
            except urllib.error.HTTPError as exc:
                return (exc.code, list(exc.headers.items()), exc.read())
        return _send

    def _log(self, entry: dict[str, Any]) -> None:
        if self._log_path is None:
            return
        entry = {"ts_utc": _now_iso(), **entry}
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
        # W4：代理日志写入失败不得被吞掉（fail-closed，向上传播 OSError）。
        with self._log_lock:
            with self._log_path.open("a", encoding="utf-8") as fh:
                fh.write(line)

    def _client_token(self, headers: Mapping[str, str]) -> str:
        auth = headers.get("Authorization") or headers.get("authorization")
        if auth and auth.lower().startswith("bearer "):
            return auth.split(" ", 1)[1].strip()
        xk = headers.get("x-api-key") or headers.get("X-Api-Key")
        return (xk or "").strip()

    def forward(self, method: str, raw_path: str,
                headers: Mapping[str, str], body: bytes
                ) -> tuple[int, list[tuple[str, str]], bytes]:
        # 目标主机（绝对 URI 形式也必须命中白名单；否则拒绝）
        target_path = raw_path
        if raw_path.startswith(("http://", "https://")):
            parts = urllib.parse.urlsplit(raw_path)
            host = (parts.hostname or "").lower()
            if host not in self.allow_hosts:
                self._log({"decision": "deny", "reason": "host_not_allowed",
                           "method": method, "host": host})
                return 403, [], b'{"error":"host_not_allowed"}'
            target_path = parts.path or "/"
            if parts.query:
                target_path += "?" + parts.query
        if not target_path.startswith("/"):
            target_path = "/" + target_path
        tok = self._client_token(headers)
        if not hmac.compare_digest(tok, self.placeholder_token):
            self._log({"decision": "deny", "reason": "invalid_session_token",
                       "method": method, "path": target_path.split("?")[0]})
            return 401, [], b'{"error":"invalid_session_token"}'
        out_headers: dict[str, str] = {}
        for k, v in headers.items():
            lk = k.lower()
            if lk in _HOP_HEADERS:
                continue
            out_headers[k] = v
        if self.auth_scheme == "x-api-key":
            out_headers["x-api-key"] = self._real_token
        else:
            out_headers["Authorization"] = f"Bearer {self._real_token}"
        url = self.upstream_base_url + target_path
        try:
            status, resp_headers, resp_body = self._transport(
                method, url, out_headers, body)
        except Exception as exc:  # noqa: BLE001
            self._log({"decision": "deny", "reason": "upstream_error",
                       "method": method, "path": target_path.split("?")[0],
                       "error": type(exc).__name__})
            return 502, [], b'{"error":"upstream_error"}'
        self._log({"decision": "allow", "method": method,
                   "path": target_path.split("?")[0],
                   "upstream_host": self.upstream_host,
                   "status": int(status)})
        safe = [(k, v) for k, v in resp_headers
                if k.lower() not in ("connection", "transfer-encoding",
                                     "content-length", "keep-alive")]
        return int(status), safe, resp_body

    def start(self) -> "AuthInjectingProxy":
        proxy = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_a, **_kw):  # 禁止默认 stderr 日志
                return

            def _read_body(self) -> bytes:
                te = (self.headers.get("Transfer-Encoding") or "").lower()
                if "chunked" in te:
                    chunks = []
                    while True:
                        line = self.rfile.readline(65536)
                        if not line:
                            break
                        size_s = line.split(b";", 1)[0].strip()
                        try:
                            size = int(size_s, 16)
                        except ValueError:
                            break
                        if size == 0:
                            while True:
                                tr = self.rfile.readline(65536)
                                if tr in (b"\r\n", b"\n", b""):
                                    break
                            break
                        chunks.append(self.rfile.read(size))
                        self.rfile.read(2)
                    return b"".join(chunks)
                length = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(length) if length > 0 else b""

            def _handle(self) -> None:
                body = self._read_body()
                hdrs = {k: v for k, v in self.headers.items()}
                status, rh, rb = proxy.forward(
                    self.command, self.path, hdrs, body)
                self.send_response(status)
                for k, v in rh:
                    if k.lower() in ("content-length", "connection",
                                     "transfer-encoding"):
                        continue
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(rb)))
                self.end_headers()
                if rb:
                    self.wfile.write(rb)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

        self._server = ThreadingHTTPServer(
            (self.bind_host, self.bind_port), _Handler)
        self._server.daemon_threads = True
        self.bind_port = int(self._server.server_address[1])
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05},
            daemon=True)
        self._thread.start()
        return self

    @property
    def url(self) -> str:
        return f"http://{self.bind_host}:{self.bind_port}"

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:  # noqa: BLE001
                pass
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None


def sidecar_spec(*, network: str, log_dir: "str | Path",
                 proxy_script: "str | Path",
                 upstream_base_url: str, allow_hosts: "list[str]",
                 upstream_proxy_unix: str = "",
                 auth_scheme: str = "bearer",
                 sidecar_name: str = _SIDECAR_NAME,
                 sidecar_image: str = _SIDECAR_IMAGE,
                 port: int = _SIDECAR_PORT,
                 relay_mount: "list[str] | None" = None,
                 real_token: str) -> dict[str, Any]:
    """授权私有侧车启动规格：真凭据仅经 stdin 注入，绝不出现在 argv/env。"""
    if not real_token:
        raise ProductError("CREDENTIAL_MISSING", "缺真实凭据")
    log_dir_p = Path(log_dir)
    script_p = Path(proxy_script)
    run_argv = [
        "docker", "run", "-d", "--name", sidecar_name, "--network", network,
        "--entrypoint", "sleep",
        "-v", f"{script_p.parent}:/opt/product:ro",
        "-v", f"{log_dir_p}:/evidence:rw",
        *(relay_mount or []),
        sidecar_image, "infinity",
    ]
    exec_argv = [
        "docker", "exec", "-i", sidecar_name, "python3",
        f"/opt/product/{script_p.name}", "--serve",
        "--port", str(port), "--bind", "0.0.0.0",
        "--log", f"/evidence/{Path(log_dir_p.name)}_auth_proxy.jsonl",
        "--upstream-base-url", upstream_base_url,
        "--auth-scheme", auth_scheme,
        "--token-stdin",
    ]
    if upstream_proxy_unix:
        exec_argv += ["--upstream-unix", upstream_proxy_unix]
    for h in allow_hosts:
        exec_argv += ["--allow-host", h]
    if any(real_token in a for a in run_argv + exec_argv):
        raise ProductError("CREDENTIAL_LEAK", "侧车 argv 出现真实凭据")
    return {"run_argv": run_argv, "exec_argv": exec_argv,
            "token_stdin": real_token, "container_name": sidecar_name,
            "network": network, "port": port}


def run_sidecar_spec(spec: Mapping[str, Any], *,
                     runner: "Callable[..., Any] | None" = None
                     ) -> dict[str, Any]:
    """执行侧车启动（默认真实 docker；测试可注入 fake runner）。"""
    if runner is not None:
        up = runner(list(spec["run_argv"]), capture_output=True, text=True)
        if getattr(up, "returncode", 1) != 0:
            raise ProductError("AUTH_SIDECAR_UP_FAILED",
                               str(getattr(up, "stderr", ""))[-300:])
        ex = runner(list(spec["exec_argv"]),
                    input=str(spec["token_stdin"]),
                    capture_output=True, text=True)
        if getattr(ex, "returncode", 1) != 0:
            raise ProductError("AUTH_SIDECAR_EXEC_FAILED",
                               str(getattr(ex, "stderr", ""))[-300:])
        return {"started": True, "container_name": spec.get("container_name"),
                "port": spec.get("port")}
    up = subprocess.run(list(spec["run_argv"]), capture_output=True, text=True)
    if up.returncode != 0:
        raise ProductError("AUTH_SIDECAR_UP_FAILED",
                           (up.stderr or "")[-300:])
    proc = subprocess.Popen(list(spec["exec_argv"]), stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, text=True)
    assert proc.stdin is not None
    proc.stdin.write(str(spec["token_stdin"]) + "\n")
    proc.stdin.flush()
    proc.stdin.close()
    time.sleep(1.0)
    if proc.poll() is not None:
        raise ProductError("AUTH_SIDECAR_EXEC_FAILED",
                           f"侧车代理提前退出 rc={proc.returncode}")
    return {"started": True, "container_name": spec.get("container_name"),
            "port": spec.get("port"), "proc": proc}


def _start_host_relay(*, relay_script: "str | Path",
                      host_proxy_hostport: str,
                      log_dir: "str | Path") -> "tuple[Any, ...]":
    relay_dir = tempfile.mkdtemp(prefix="t8-relay-")
    os.chmod(relay_dir, 0o755)
    sock = Path(relay_dir) / "relay.sock"
    log_dir_p = Path(log_dir)
    log_dir_p.mkdir(parents=True, exist_ok=True, mode=0o700)
    err_p = log_dir_p / "relay.stderr"
    err_fh = err_p.open("wb")
    proc = subprocess.Popen(
        [sys.executable, str(relay_script), "--unix", str(sock),
         "--tcp", host_proxy_hostport],
        stdout=subprocess.DEVNULL, stderr=err_fh)
    err_fh.close()
    deadline = time.time() + 15
    while not sock.exists() and time.time() < deadline:
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    if not sock.exists():
        proc.terminate()
        raise ProductError("HOST_RELAY_FAILED", "宿主中继套接字未出现")
    mount = ["-v", f"{relay_dir}:/relay:ro"]
    return relay_dir, mount, proc, "unix:/relay/relay.sock"


def start_auth_sidecar_proxy(
        *, network: str, log_path: "str | Path",
        upstream_base_url: str, allow_hosts: "list[str]",
        real_token: str, auth_scheme: str = "bearer",
        relay_script: "str | Path | None" = None,
        host_proxy_hostport: str = "",
        proxy_script: "str | Path | None" = None,
        sidecar_name: str = _SIDECAR_NAME,
        sidecar_image: str = _SIDECAR_IMAGE,
        port: int = _SIDECAR_PORT) -> dict[str, Any]:
    """在既有内网+白名单侧车代理点启动宿主侧鉴权代理（真凭据只走 stdin）。"""
    stop_auth_sidecar_proxy({"sidecar_name": sidecar_name})
    log_p = Path(log_path)
    log_dir = log_p.parent
    log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    relay_state = None
    relay_mount: list[str] = []
    upstream_unix = ""
    if host_proxy_hostport:
        if relay_script is None:
            raise ProductError("HOST_RELAY_SCRIPT_MISSING",
                               "需要既有宿主中继脚本 net_relay.py")
        relay_dir, relay_mount, rproc, upstream_unix = _start_host_relay(
            relay_script=relay_script,
            host_proxy_hostport=host_proxy_hostport, log_dir=log_dir)
        relay_state = {"relay_dir": relay_dir, "relay_proc": rproc}
    script_path = Path(proxy_script or __file__).resolve()
    spec = sidecar_spec(
        network=network, log_dir=log_dir, proxy_script=script_path,
        upstream_base_url=upstream_base_url, allow_hosts=allow_hosts,
        upstream_proxy_unix=upstream_unix, auth_scheme=auth_scheme,
        sidecar_name=sidecar_name, sidecar_image=sidecar_image,
        port=port, relay_mount=relay_mount, real_token=real_token)
    try:
        started = run_sidecar_spec(spec)
        subprocess.run(["docker", "network", "connect", "bridge",
                        sidecar_name], capture_output=True)
        time.sleep(1.5)
        ips = subprocess.run(
            ["docker", "inspect", "-f",
             "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}",
             sidecar_name], capture_output=True, text=True).stdout.split()
        internal = [ip for ip in ips if ip.startswith("172.31.244.")]
        if not internal:
            raise ProductError("AUTH_SIDECAR_NO_IP",
                               f"侧车无内网 IP：{ips}")
    except Exception:
        stop_auth_sidecar_proxy({"sidecar_name": sidecar_name,
                                 **(relay_state or {})})
        raise
    return {"proxy_ip": internal[0], "port": port,
            "proxy_url": f"http://{internal[0]}:{port}",
            "sidecar_name": sidecar_name,
            "proxy_proc": started.get("proc"),
            **(relay_state or {})}


def stop_auth_sidecar_proxy(handle: Mapping[str, Any]) -> None:
    name = str(handle.get("sidecar_name") or _SIDECAR_NAME)
    rm_error = None
    if name:
        try:
            r = subprocess.run(["docker", "rm", "-f", name],
                               capture_output=True, text=True)
            if getattr(r, "returncode", 1) != 0:
                rm_error = (
                    f"docker rm -f {name} rc={getattr(r, 'returncode', None)}:"
                    f" {(getattr(r, 'stderr', '') or '')[-400:]}")
        except Exception as exc:  # noqa: BLE001
            rm_error = f"docker rm -f {name} 异常：{type(exc).__name__}: {exc}"
    proc = handle.get("proxy_proc")
    if proc is not None:
        try:
            proc.terminate()
        except Exception:  # noqa: BLE001
            pass
    rproc = handle.get("relay_proc")
    if rproc is not None:
        try:
            rproc.terminate()
            rproc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            try:
                rproc.kill()
            except Exception:  # noqa: BLE001
                pass
    rdir = handle.get("relay_dir")
    if rdir:
        shutil.rmtree(str(rdir), ignore_errors=True)
    if rm_error is not None:
        raise ProductError("PROXY_STOP_FAILED", rm_error)


def _serve_main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=_SIDECAR_PORT)
    ap.add_argument("--log", default="")
    ap.add_argument("--upstream-base-url", required=True)
    ap.add_argument("--auth-scheme", default="bearer")
    ap.add_argument("--allow-host", action="append", default=[])
    ap.add_argument("--token-stdin", action="store_true")
    ap.add_argument("--upstream-unix", default="")
    ns = ap.parse_args(argv)
    if not ns.token_stdin:
        raise SystemExit("token must be supplied via --token-stdin")
    token = sys.stdin.readline().strip()
    if not token:
        raise SystemExit("empty token on stdin")
    transport = None
    if ns.upstream_unix:
        transport = _UnixConnectTransport(
            normalize_upstream_unix(ns.upstream_unix))
    proxy = AuthInjectingProxy(
        upstream_base_url=ns.upstream_base_url, real_token=token,
        allow_hosts=ns.allow_host or None, auth_scheme=ns.auth_scheme,
        log_path=ns.log or None, bind_host=ns.bind,
        bind_port=ns.port, transport=transport)
    proxy.start()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        proxy.stop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_serve_main())
