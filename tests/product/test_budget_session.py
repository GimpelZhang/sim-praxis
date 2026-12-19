"""T3.1：试用上限硬帽 + 会话分账计量（UNKNOWN 不补零；0 网关≠零成本）。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from orchestrator.product.budget import BudgetExceeded, BudgetGuard
from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.session_meter import SessionMeter

BANK1 = Path("/home/vipuser/文档/track_1_samples.txt")
BANK2 = Path("/home/vipuser/文档/track_2_samples.txt")


def _cfg(tmp_path, **kw):
    return ProductConfig(root=tmp_path / "p", track1_bank=BANK1,
                         track2_bank=BANK2, **kw)


def test_budget_caps_and_gate_wait_excluded(tmp_path):
    cfg = _cfg(tmp_path, max_sessions=2, max_repair_rounds=1,
               max_active_seconds=10, max_disk_delta_bytes=100,
               min_free_bytes=5)
    now = [0.0]
    guard = BudgetGuard(cfg, tmp_path / "task", clock=lambda: now[0],
                        disk_usage=lambda p: SimpleNamespace(free=1000))
    guard.add_gate_wait(9999)          # Gate 等待不计活动时间
    guard.begin_active()
    now[0] = 5.0
    guard.end_active()
    assert guard.snapshot()["active_seconds"] == 5.0
    assert guard.snapshot()["gate_wait_seconds"] == 9999
    guard.before_session()
    guard.note_session_started()
    guard.note_session_started()
    with pytest.raises(BudgetExceeded) as ei:
        guard.before_session()
    assert ei.value.code == "SESSION_CAP"
    # 修复轮帽
    g2 = BudgetGuard(cfg, tmp_path / "t2", clock=lambda: 0.0,
                     disk_usage=lambda p: SimpleNamespace(free=1000))
    g2.note_repair_round()
    with pytest.raises(BudgetExceeded) as ei2:
        g2.note_repair_round()
    assert ei2.value.code == "REPAIR_ROUND_CAP"
    # 活动时间帽
    cfg_a = _cfg(tmp_path, max_sessions=10, max_repair_rounds=5,
                 max_active_seconds=10, min_free_bytes=5, max_disk_delta_bytes=10**6)
    ga = BudgetGuard(cfg_a, tmp_path / "ta", clock=lambda: now[0],
                     disk_usage=lambda p: SimpleNamespace(free=1000))
    ga.begin_active()
    now[0] = 999.0
    with pytest.raises(BudgetExceeded) as ei3:
        ga.check()
    assert ei3.value.code == "ACTIVE_TIME_CAP"
    # 可用空间 <20GiB 下限 → DISK_LOW
    g3 = BudgetGuard(cfg, tmp_path / "t3",
                     disk_usage=lambda p: SimpleNamespace(free=4))
    with pytest.raises(BudgetExceeded) as ei4:
        g3.check()
    assert ei4.value.code == "DISK_LOW"
    # 增量磁盘帽
    t4 = tmp_path / "t4"
    t4.mkdir()
    cfg4 = _cfg(tmp_path, max_disk_delta_bytes=10, min_free_bytes=5)
    g4 = BudgetGuard(cfg4, t4,
                     disk_usage=lambda p: SimpleNamespace(free=1000))
    (t4 / "big.bin").write_bytes(b"x" * 20)
    with pytest.raises(BudgetExceeded) as ei5:
        g4.check()
    assert ei5.value.code == "DISK_DELTA_CAP"


def test_session_meter_unknown_usage_and_separate_faces(tmp_path):
    meter = SessionMeter(tmp_path / "task" / "sessions.jsonl",
                         hard_cap_sessions=2)
    meter.start_session(session_id="s1", touchpoint="toy", model="mock")
    meter.finish_session(session_id="s1", usage=None, exit_status="OK")
    meter.start_session(session_id="s2", touchpoint="toy", model="mock")
    meter.finish_session(session_id="s2", usage=None, exit_status="TIMEOUT")
    s = meter.summary()
    assert s["session_face"]["sessions_started"] == 2
    assert s["session_face"]["sessions_finished"] == 2
    assert s["session_face"]["usage_unknown"] == 2
    assert s["session_face"]["price"] == "UNKNOWN"
    assert s["gateway_face"]["calls"] == 0
    disp = meter.total_cost_display()
    assert disp["price"] == "UNKNOWN" and disp["usage_unknown"] == 2
    assert "不能用网关 0 呼宣称零成本" in s["cost_statement"]
    # 会话帽
    with pytest.raises(ProductError) as ei:
        meter.start_session(session_id="s3", touchpoint="toy")
    assert ei.value.code == "SESSION_CAP"
    # 缺省 usage 不补零
    rows = meter.ledger.read()
    ends = [r for r in rows if r.get("kind") == "session_end"]
    assert all(r["usage"]["status"] == "UNKNOWN" for r in ends)
