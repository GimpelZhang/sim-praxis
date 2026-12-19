"""产品会话适配（T3.1）：复用触点/回执解析，不继承旧容器假设。

* 复用 ``TrackSessionRunner._parse_stream``（stream-json 结果/usage 解析）与
  触点/回执形状；不 import 旧容器实现去跑（不继承 ``network="host"``、
  挂整仓/凭据透传、按名强删等旧假设）。
* 默认网络 ``none``；容器/命令规格只含工作区与只读投递资料；凭据环境变量
  永不入任务；本批离线全部走 mock responder（无真实 Claude 子会话）。
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.product.errors import ProductError
from orchestrator.track.session_runner import TrackSessionRunner

PRODUCT_TOUCHPOINTS = ("plan", "execute", "verify", "report")


@dataclass
class SessionReceipt:
    session_id: str
    touchpoint: str
    ok: bool
    rc: int
    response: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)
    text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"session_id": self.session_id, "touchpoint": self.touchpoint,
                "ok": self.ok, "rc": self.rc, "response": dict(self.response),
                "usage": dict(self.usage), "text": self.text}


class ProductSessionRunner:
    """薄适配：解析复用旧 runner，执行在受控隔离/离线 mock 内。"""

    @staticmethod
    def parse_stream(stdout: str) -> "tuple[str, dict[str, Any]]":
        return TrackSessionRunner._parse_stream(stdout)

    @staticmethod
    def container_launch_spec(*, workspace: "str | Path", image: str,
                              materials_dir: "str | Path | None" = None
                              ) -> list[str]:
        """返回隔离 launch argv（只挂 workspace 与只读资料；网络 none）。

        不含整仓/密钥目录/宿主套接字；不含按名强删；不传凭据环境变量。
        """
        ws = Path(workspace)
        argv = ["docker", "run", "--rm", "-i", "--network", "none",
                "--user", "1000:1000", "--workdir", "/work",
                "--volume", f"{ws}:/work:rw"]
        if materials_dir is not None:
            argv += ["--volume", f"{Path(materials_dir)}:/materials:ro"]
        argv += ["--name", f"simpraxis-product-{uuid.uuid4().hex[:10]}",
                 image]
        return argv

    @staticmethod
    def assert_no_legacy_assumptions(argv: list[str]) -> None:
        joined = " ".join(argv)
        for bad in ("network=host", "--network host", "--network=host",
                    "/var/run/docker.sock", "/home/vipuser/access",
                    "/home/vipuser/sim-praxis", "ANTHROPIC_AUTH_TOKEN",
                    "FEISHU_APP_SECRET", "docker rm -f", "docker kill"):
            if bad in joined:
                raise ProductError("LEGACY_CONTAINER_ASSUMPTION",
                                   f"出现旧容器假设：{bad}")

    def run_mock(self, *, touchpoint: str, request: Mapping[str, Any],
                 responder: "Callable[[str, Mapping[str, Any]], Mapping[str, Any]] | None" = None,
                 session_id: str | None = None,
                 stream_json: "str | None" = None) -> SessionReceipt:
        """离线 mock 会话：不启动真实 Claude/容器/网络。"""
        if touchpoint not in PRODUCT_TOUCHPOINTS:
            raise ProductError("UNKNOWN_TOUCHPOINT", touchpoint)
        sid = session_id or f"toy-{touchpoint}-{uuid.uuid4().hex[:8]}"
        if stream_json is not None:
            text, usage = self.parse_stream(stream_json)
            try:
                import json
                resp = json.loads(stream_json.strip().splitlines()[-1])
            except Exception:  # noqa: BLE001
                resp = {}
            return SessionReceipt(
                session_id=sid, touchpoint=touchpoint,
                ok=bool(isinstance(resp, dict) and resp.get("ok")) if isinstance(resp, dict) else True,
                rc=0, response=resp if isinstance(resp, dict) else {},
                usage=usage, text=text)
        if responder is None:
            raise ProductError("RESPONDER_REQUIRED",
                               "缺少 mock responder 且未给 stream_json")
        try:
            resp = dict(responder(touchpoint, request) or {})
            return SessionReceipt(session_id=sid, touchpoint=touchpoint,
                                  ok=bool(resp.get("ok", True)), rc=0,
                                  response=resp,
                                  usage=dict(resp.get("usage") or {}))
        except Exception as exc:  # noqa: BLE001
            return SessionReceipt(session_id=sid, touchpoint=touchpoint,
                                  ok=False, rc=1, response={},
                                  usage={}, text=f"{type(exc).__name__}: {exc}")
