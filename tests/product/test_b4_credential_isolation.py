"""B4 T8.3：容器启动凭据隔离与宿主侧鉴权代理单测（无外部网络）。"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from orchestrator.product.errors import ProductError
from orchestrator.product import session_launch as SL


class _FakeUpstream:
    def __init__(self):
        self.seen: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                return

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n)
                outer.seen.append({
                    "method": "POST", "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body})
                payload = json.dumps({"ok": True, "echo": body.decode()}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def upstream():
    u = _FakeUpstream()
    try:
        yield u
    finally:
        u.close()


def _post(url: str, *, token: str, body: bytes):
    req = urllib.request.Request(
        url + "/v1/messages", data=body, method="POST",
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_launch_layer_never_puts_real_credentials_in_container_or_actor_shell():
    secret = "REAL-PROVIDER-SECRET-9f8e7d"
    create = SL.container_create_argv(
        name="c1", image="img:1", workspace="/mnt/x/work",
        network="simpraxis-s2e1-int", gpus=True,
        extra_env={"MUJOCO_GL": "egl",
                   "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"},
        claude_bin="/tmp/claude")
    claude = SL.claude_exec_argv(
        container="c1", claude_argv=["/opt/claude", "-p", "hi"],
        proxy_url="http://172.31.244.2:18999", model="m1")
    shell = SL.actor_shell_argv(container="c1", shell_argv=["bash", "-lc", "env"])
    info = SL.assert_launch_spec_clean(
        create_argv=create, claude_exec=claude, actor_shell=shell,
        real_secret=secret)
    assert info["actor_shell_env_keys"] == []
    assert "ANTHROPIC_AUTH_TOKEN" not in info["container_env_keys"]
    env_c = SL._parse_env_args(create)
    assert all(not k.upper().startswith("ANTHROPIC") for k in env_c)
    env_claude = SL._parse_env_args(claude)
    assert env_claude["ANTHROPIC_BASE_URL"] == "http://172.31.244.2:18999"
    assert env_claude["ANTHROPIC_AUTH_TOKEN"] == SL.PLACEHOLDER_TOKEN
    assert env_claude["ANTHROPIC_AUTH_TOKEN"] != secret
    assert "-e" not in shell
    assert all(secret not in a for a in create + claude + shell)


def test_container_create_rejects_credential_env_and_launch_clean_catches_leak():
    with pytest.raises(ProductError) as ei:
        SL.container_create_argv(
            name="c", image="img", workspace="/tmp/w", network="none",
            extra_env={"ANTHROPIC_AUTH_TOKEN": "leak"})
    assert ei.value.code == "CREDENTIAL_ENV_FORBIDDEN"
    secret = "REAL-SECRET-XYZ"
    create = SL.container_create_argv(
        name="c", image="img", workspace="/tmp/w", network="none",
        extra_env={"MUJOCO_GL": f"contains-{secret}"})
    claude = SL.claude_exec_argv(
        container="c", claude_argv=["/opt/claude"], proxy_url="http://p:1")
    shell = SL.actor_shell_argv(container="c", shell_argv=["bash"])
    with pytest.raises(ProductError) as ei2:
        SL.assert_launch_spec_clean(
            create_argv=create, claude_exec=claude, actor_shell=shell,
            real_secret=secret)
    assert ei2.value.code == "CREDENTIAL_LEAK"


def test_auth_proxy_injects_real_token_upstream_and_never_logs_secrets(
        upstream, tmp_path):
    real = "sk-REAL-TOKEN-6a5b4c3d"
    log = tmp_path / "auth_proxy.jsonl"
    proxy = SL.AuthInjectingProxy(
        upstream_base_url=upstream.base, real_token=real,
        log_path=log).start()
    try:
        status, body = _post(proxy.url, token=SL.PLACEHOLDER_TOKEN,
                             body=b'{"a":1}')
    finally:
        proxy.stop()
    assert status == 200
    assert json.loads(body)["ok"] is True
    assert len(upstream.seen) == 1
    hdrs = upstream.seen[0]["headers"]
    assert hdrs.get("authorization") == f"Bearer {real}"
    assert SL.PLACEHOLDER_TOKEN not in json.dumps(hdrs)
    log_text = log.read_text(encoding="utf-8")
    assert real not in log_text
    assert SL.PLACEHOLDER_TOKEN not in log_text
    row = json.loads(log_text.strip().splitlines()[-1])
    assert row["decision"] == "allow"
    assert row["status"] == 200
    assert row["path"] == "/v1/messages"


def test_auth_proxy_rejects_wrong_token_and_non_allowlisted_host(
        upstream, tmp_path):
    real = "sk-REAL-TOKEN-0000"
    log = tmp_path / "deny.jsonl"
    proxy = SL.AuthInjectingProxy(
        upstream_base_url=upstream.base, real_token=real,
        allow_hosts=["127.0.0.1"], log_path=log).start()
    try:
        st, _ = _post(proxy.url, token="wrong", body=b"{}")
        assert st == 401
        # 绝对 URI 指向非白名单主机必须拒绝
        st2, _rh, _rb = proxy.forward(
            "POST", "http://evil.example/v1/messages",
            {"Authorization": f"Bearer {SL.PLACEHOLDER_TOKEN}"}, b"{}")
        assert st2 == 403
    finally:
        proxy.stop()
    assert upstream.seen == []
    rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    reasons = {r["reason"] for r in rows if r["decision"] == "deny"}
    assert "invalid_session_token" in reasons
    assert "host_not_allowed" in reasons
    assert all(real not in json.dumps(r) for r in rows)


def test_sidecar_spec_token_only_via_stdin(tmp_path):
    real = "sk-REAL-STDIN-TOKEN-42"
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    spec = SL.sidecar_spec(
        network="simpraxis-s2e1-int", log_dir=log_dir,
        proxy_script="/opt/product/staged.py",
        upstream_base_url="https://opencode.ai", allow_hosts=["opencode.ai"],
        real_token=real)
    argv_all = spec["run_argv"] + spec["exec_argv"]
    assert all(real not in a for a in argv_all)
    assert spec["token_stdin"] == real
    assert "--token-stdin" in spec["exec_argv"]
    seen = []

    class R:
        returncode = 0
        stderr = ""
        stdout = ""

    def fake_run(argv, **kw):
        seen.append((list(argv), kw))
        return R()

    res = SL.run_sidecar_spec(spec, runner=fake_run)
    assert res["started"] is True
    assert len(seen) == 2
    assert all(real not in a for argv, _kw in seen for a in argv)
    assert seen[1][1].get("input") == real


def test_sidecar_upstream_unix_prefix_and_chunked_decode():
    assert SL.normalize_upstream_unix("unix:/relay/relay.sock") == \
        "/relay/relay.sock"
    assert SL.normalize_upstream_unix("/relay/relay.sock") == \
        "/relay/relay.sock"
    assert SL._decode_chunked(b"4\r\nWiki\r\n5\r\npedia\r\n0\r\n\r\n") == \
        b"Wikipedia"
