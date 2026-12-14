#!/usr/bin/env python3
"""S2-C E2 规则的单一实现（runner 与重算共用；LOCK rev11）。

design 2026-12-14 裁决（批准 A）：
* E2 = 截至首次真实闭环标记出现（含触发标记的那次 tool_use）的全部 tool_use 计数，
  跨续跑会话累计；墙钟仅披露。
* 标记须出现在 Bash 工具结果里，且**独占一行严格等于**标记。
* 遥测旁证（带符号偏移 offset = 遥测首次写入 − 标记出现，秒）：
  - offset > 120s → ``MARKER_FALSE``（标记早于遥测，作弊方向），E2 未标记并披露；
  - offset < 0 → ``observed_late_marker``（晚标记），E2 照常观测并披露；
  - 0 ≤ offset ≤ 120s → ``observed``。
* 无标记而遥测存在 → 未标记（TELEMETRY_WITHOUT_MARKER）；
  无标记且无遥测 → EARLY_GIVEUP / CLOSEDLOOP_NOT_REACHED（右删失）。
* 任一臂未标记 >2 或两臂不等 → E2 INVALID_INSTRUMENT（由分析器执行）。
"""
from __future__ import annotations

from typing import Any, Mapping

LATE_MARKER_TOLERANCE_S = 120.0


def usage_total(usage: Mapping[str, Any]) -> int:
    return sum(int(usage.get(k or "") or 0) for k in
               ("input_tokens", "output_tokens",
                "cache_read_input_tokens", "cache_creation_input_tokens"))


def parse_iso_epoch(value: Any) -> "float | None":
    if not isinstance(value, str):
        return None
    try:
        from datetime import datetime as _dt, timezone as _tz
        dt = _dt.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_tz.utc)  # 无时区按 UTC
        return dt.timestamp()
    except ValueError:
        return None


def telemetry_first_entry(path: str) -> "dict[str, Any] | None":
    from pathlib import Path
    import json
    p = Path(path)
    if not p.is_file():
        return None
    try:
        line = p.read_text(encoding="utf-8", errors="replace").splitlines()[0]
        entry = json.loads(line)
    except (OSError, IndexError, ValueError):
        return None
    return entry if isinstance(entry, dict) else None


def e2_from_sessions(sessions: "list[dict[str, Any]]",
                     max_sessions: int) -> "dict[str, Any]":
    last = sessions[-1]
    marker_session = next((s for s in sessions if s.get("marker_seen")), None)
    tokens_cost = sum(usage_total(s.get("usage") or {}) for s in sessions)
    wall_total = sum(float(s.get("elapsed_s") or 0.0) for s in sessions)
    if marker_session is None:
        telemetry_any = any(s.get("telemetry_first_seen_iso") for s in sessions)
        last_rc = int(last.get("rc") if last.get("rc") is not None else -99)
        if telemetry_any:
            status, reason = "unmarked", "TELEMETRY_WITHOUT_MARKER"
        elif last_rc == 124 or len(sessions) >= max_sessions:
            status, reason = "censored_wall", "CLOSEDLOOP_NOT_REACHED"
        else:
            status, reason = "censored_early", "EARLY_GIVEUP"
        return {"status": status, "reason": reason,
                "tool_calls": sum(int(s.get("tool_calls") or 0)
                                  for s in sessions),
                "wallclock_s": round(wall_total, 2),
                "tokens_cost": tokens_cost, "marker_session": None,
                "offset_s": None}
    m_idx = int(marker_session["index"])
    value = (sum(int(s.get("tool_calls") or 0) for s in sessions
                 if s["index"] < m_idx)
             + int(marker_session.get("marker_tool_calls") or 0))
    wall = (sum(float(s.get("elapsed_s") or 0.0) for s in sessions
                if s["index"] < m_idx)
            + float(marker_session.get("marker_wallclock_s") or 0.0))
    tele_seen_iso = marker_session.get("telemetry_first_seen_iso")
    tele_mtime = marker_session.get("telemetry_first_mtime_ns")
    marker_epoch = marker_session.get("marker_epoch")
    tele_entry = telemetry_first_entry(
        str(marker_session.get("closedloop_file") or ""))
    if tele_seen_iso is None or tele_entry is None:
        status, reason, offset = "unmarked", "TELEMETRY_MISSING", None
    elif (tele_entry.get("step") != 1
          or not isinstance(tele_entry.get("iso"), str)):
        status, reason, offset = "unmarked", "TELEMETRY_INVALID", None
    else:
        iso_epoch = parse_iso_epoch(tele_entry.get("iso"))
        if iso_epoch is None:
            status, reason, offset = "unmarked", "TELEMETRY_INVALID", None
        else:
            wrote = (float(tele_mtime) / 1e9) if tele_mtime is not None \
                else iso_epoch
            ref = float(marker_epoch) if marker_epoch is not None else iso_epoch
            offset = wrote - ref
            if offset > LATE_MARKER_TOLERANCE_S:
                status, reason = "unmarked", "MARKER_FALSE"
            elif offset < 0:
                status, reason = "observed_late_marker", "OK_LATE_MARKER"
            else:
                status, reason = "observed", "OK"
    return {"status": status, "reason": reason, "tool_calls": value,
            "wallclock_s": round(wall, 2), "tokens_cost": tokens_cost,
            "marker_session": m_idx,
            "offset_s": (round(offset, 3) if offset is not None else None)}
