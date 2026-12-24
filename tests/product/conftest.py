"""tests/product 离线夹具：默认镜像检查替身（不触 docker/网络）。

仅用于未显式注入 provisioning hooks 的既有离线测试；Provisioning/A1 专项测试
自行显式注入 inspect/pull/fetch/install/probe 替身，不依赖本夹具。
"""
from __future__ import annotations

import pytest

from orchestrator.product import provisioning as PR


@pytest.fixture(autouse=True)
def _offline_default_image_inspect(monkeypatch):
    orig = PR._default_image_inspect

    def fake(name: str):
        n = str(name)
        if n.startswith("synthetic:") or n.startswith("sim-praxis/") or \
                n.startswith("fixture/"):
            return "sha256:" + "0" * 64
        return orig(name)

    monkeypatch.setattr(PR, "_default_image_inspect", fake)
