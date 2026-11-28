"""S2d R2 成本计量：只计**本 attempt** 的会话（历史崩溃 attempt 不得计费）。

事故背景：v3 臂首实例在驱动层崩溃（harness 校验），若按 label 全量计数，
v3 会被自己的仪器失败"计费"，成本比较失真。
"""
from __future__ import annotations

import json

import pytest

from orchestrator.common import runtime_paths as rp
import scripts.s2d.select_s2d as S


def test_sessions_used_from_report(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "rsi_s2d_evidence_root", lambda: tmp_path)
    trial = tmp_path / "confirm" / "trial" / "X-v3"
    trial.mkdir(parents=True)
    (trial / "study_report.json").write_text(json.dumps({"sessions_used": 3}))
    assert S._sessions_for_trial("X", "v3") == 3


def test_old_attempts_excluded_via_archive_name(tmp_path, monkeypatch):
    """起点 = 归档目录名里的时刻（权威），不是目录 mtime/最早文件 mtime。"""
    from datetime import datetime, timezone, timedelta
    monkeypatch.setattr(S, "rsi_s2d_evidence_root", lambda: tmp_path)
    monkeypatch.setattr(S, "rsi_s2d_sessions_dir", lambda: tmp_path / "sessions")
    root = tmp_path / "confirm" / "trial"
    trial = root / "Y-v3"
    trial.mkdir(parents=True)
    (trial / "runs" / "C_N_run001").mkdir(parents=True)
    (trial / "runs" / "C_N_run001" / "K1.json").write_text("{}")
    now = datetime.now(timezone.utc)
    archive = root / ("Y-v3.attempt-"
                      + (now - timedelta(seconds=120)).strftime("%Y%m%dT%H%M%SZ"))
    archive.mkdir()
    rows = [
        # 旧 attempt（1 小时前）——必须被排除
        {"kind": "session_start", "task": "Y-v3",
         "ts_iso": (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")},
        # 本 attempt（刚发生）——计入 2 次
        {"kind": "session_start", "task": "Y-v3",
         "ts_iso": (now - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ")},
        {"kind": "session_start", "task": "Y-v3",
         "ts_iso": now.strftime("%Y-%m-%dT%H:%M:%SZ")},
        # 别的实例——不计
        {"kind": "session_start", "task": "Y-v2",
         "ts_iso": now.strftime("%Y-%m-%dT%H:%M:%SZ")},
    ]
    d = tmp_path / "sessions"
    d.mkdir()
    (d / "sessions.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    assert S._sessions_for_trial("Y", "v3") == 2
