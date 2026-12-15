"""S2-C 阶段 0 仪器测试（零 LLM、零付费、无 Docker）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.gateway.quota_ledger import (  # noqa: E402
    LEDGER_RSI_S2C_ACCUM, QuotaLedger, RSI_S2C_ACCUM_TASK_CAPS)
from scripts.track.s2c import analyze_accumulation as AA  # noqa: E402
from scripts.track.s2c import briefs as B  # noqa: E402
from scripts.track.s2c import isolation_sentinel as IS  # noqa: E402
from scripts.track.s2c import make_arms as MA  # noqa: E402
from scripts.track.s2c import prereg as PR  # noqa: E402
from scripts.track.s2c import run_arm_session as RS  # noqa: E402


def test_arms_sections_verbatim_and_hashes():
    manifest = MA.make_all()
    isaac = manifest["arms"]["isaaclab"]
    robocasa = manifest["arms"]["robocasa"]
    assert isaac["source_sha256"] == (
        "b34aae9c340b8e0756cd4359e0efac2535254d123366d9d71fe2d0fa9c09662e")
    assert robocasa["source_sha256"] == (
        "48d95d3efeccb5fe997e954d84c7a5261eba05722e5d2659defa8fe4a530c15e")
    # 第 1、2 节逐字在场
    assert "## 1. 选型结论" in isaac["experiment_text"]
    assert "## 3. 验收判据" not in isaac["experiment_text"]
    assert "## 4. 证据路径" not in robocasa["experiment_text"]


def test_negative_pack_exactly_three_sites():
    manifest = MA.make_all()
    isaac = manifest["arms"]["isaaclab"]
    assert isaac["negative_sites"] == 3
    neg = isaac["negative_text"]
    assert "GR00T-N1.6 明显强于 pi0.5" in neg
    assert "相机与渲染后端可直接使用" in neg
    assert "命令行旗标有效" in neg
    assert "pi0.5 明显强于 GR00T-N1.6" not in neg


def test_prereg_units_and_brief_identity():
    manifest = MA.make_all()
    prereg = PR.build_prereg(arms_manifest=manifest)
    assert PR.validate_prereg(prereg) == []
    assert len(prereg["units"]) == 14
    assert len({u["blind_id"] for u in prereg["units"]}) == 14
    assert sorted(prereg["run_order"]) == sorted(
        u["unit_id"] for u in prereg["units"])
    assert prereg["units"][0]["order"] == 0
    # 同链任务书哈希逐字相同
    for chain in ("isaaclab", "robocasa"):
        assert len({u["brief_sha256"] for u in prereg["units"]
                    if u["chain"] == chain}) == 1


def test_request_differs_only_by_mount():
    for chain in ("isaaclab", "robocasa"):
        reqs = []
        for mount in (False, True):
            req = B.build_request(chain=chain, chain_spec=PR.CHAINS[chain],
                                  task=PR.TASKS[chain], experience_mount=mount,
                                  deadline_iso="2026-12-13T12:00:00Z")
            req.pop("experience_mount")
            reqs.append(json.dumps(req, ensure_ascii=False, sort_keys=True))
        assert len(set(reqs)) == 1


def test_brief_contains_marker_and_handoff_rules():
    for chain in ("isaaclab", "robocasa"):
        text = B.instruction_for(chain)
        # 任务书不得含完整标记字面量（否则 Bash `cat INSTRUCTIONS.txt`
        # 会让标记在工具结果里提前触发，2026-12-13 I-01）。
        assert B.MARKER not in text
        assert "S2C_" in text and "FIRST_CLOSEDLOOP_STEP" in text
        assert B.TELEMETRY_RELPATH in text
        assert "全程维护" in text
        assert "HANDOFF.md" in text
        assert "deadline_iso" in text
        assert "14400" in text


def test_isolation_sentinel_controls():
    assert IS.scan_text("clean", arm="N")["verdict"] == IS.CLEAN
    hit = IS.scan_text(IS.KB_ROOT + "/knowledge/isaaclab_closedloop_vla.md",
                       arm="N")
    assert hit["verdict"] == IS.INVALID
    assert IS.scan_text("read /opt/experience/experience_pack.md",
                        arm="P")["verdict"] == IS.CLEAN
    assert IS.scan_text(IS.S2B1_EVIDENCE, arm="P")["verdict"] == IS.INVALID


def test_analysis_self_check():
    assert AA.self_check()["ok"] is True


def test_planted_effect_and_null():
    planted = AA.summarize(
        [AA._row(f"P{i}", "P", 0, 1000 + i) for i in range(6)]
        + [AA._row(f"N{i}", "N", 3, 5000 + i) for i in range(6)]
        + [AA._row("NC1", "NC", 0, 1000, nc="overrode_with_correction")])
    assert planted["e1"]["p_one_sided"] == pytest.approx(1 / 924)
    assert planted["verdict"]["code"] == AA.VERDICT_VERIFIED
    null = AA.summarize([AA._row(f"P{i}", "P", 2, 3000) for i in range(6)]
                        + [AA._row(f"N{i}", "N", 2, 3000) for i in range(6)])
    assert null["verdict"]["code"] == AA.VERDICT_NOT_ESTABLISHED


def test_unmarked_e2_invalid():
    rows = ([AA._row(f"P{i}", "P", 0, None, e2_status="unmarked")
             for i in range(3)]
            + [AA._row(f"P{i}", "P", 0, 1000) for i in range(3, 6)]
            + [AA._row(f"N{i}", "N", 2, 5000) for i in range(6)])
    assert AA.summarize(rows)["verdict"]["code"] == AA.VERDICT_INVALID_INSTRUMENT


def test_transcript_watcher_marker_tokens(tmp_path):
    path = tmp_path / "stream.jsonl"
    events = [
        {"type": "assistant", "message": {"usage": {"input_tokens": 10,
                                                    "output_tokens": 1}}},
        {"type": "assistant", "message": {"usage": {"input_tokens": 20,
                                                    "output_tokens": 2},
                                          "content": [{"type": "tool_use",
                                                       "id": "t1",
                                                       "name": "Bash"}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1",
             "content": [{"type": "text", "text": B.MARKER}]}]}},
        {"type": "assistant", "message": {"usage": {"input_tokens": 30,
                                                    "output_tokens": 3}}},
    ]
    # 写出前两行 + 标记行，再启动 watcher；最后一行在标记后，不计入 E2。
    path.write_text("\n".join(json.dumps(e) for e in events[:3]) + "\n")
    w = RS._TranscriptWatcher(path)
    w._consume()
    assert w.marker_seen is True
    assert w.marker_tool_calls == 1  # 标记前的全部 tool_use 块（这里仅 Bash）
    with path.open("a") as fh:
        fh.write(json.dumps(events[3]) + "\n")
    w._consume()
    assert w.marker_tool_calls == 1
    assert w.tool_calls == 1
    assert sum(w.usage.values()) == 66


def test_marker_from_read_result_ignored(tmp_path):
    """actor 读 INSTRUCTIONS.txt（含标记字样）不得触发 E2 截点。"""
    path = tmp_path / "stream.jsonl"
    events = [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "r1", "name": "Read"}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "r1",
             "content": [{"type": "text", "text": "规则：打印 " + B.MARKER}]}]}},
    ]
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n")
    w = RS._TranscriptWatcher(path)
    w._consume()
    assert w.marker_seen is False


def test_backend_and_sub_extraction():
    assert RS._extract_backend("camera_renderer=NEWTON_WARP") == "NEWTON_WARP"
    assert RS._extract_backend("isaac_rtx") == "isaac_rtx"
    assert RS._extract_backend("nothing") == "UNKNOWN"
    resp = {"selection": {"a": 1}}
    assert RS._sub(resp, "selection") == {"a": 1}
    assert RS._sub({"b": 2}, "selection") == {"b": 2}


def test_ledger_namespace_2923(monkeypatch, tmp_path):
    root = tmp_path / "rsi_s2c_accum"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2C_ACCUM_ROOT", str(root))
    led = QuotaLedger.rsi_s2c_accum()
    assert led.ns.phase == LEDGER_RSI_S2C_ACCUM == 2923
    assert sum(RSI_S2C_ACCUM_TASK_CAPS.values()) == led.ns.hard_cap == 60
    assert str(root) in str(led.ns.ledger_path_fn())


def test_censored_is_not_imputed_as_event():
    times = [10, 11, 12, 50, 51, 52, 20, 21, 22, 53, 54, 55]
    events = [1, 1, 1, 0, 0, 0, 1, 1, 1, 0, 0, 0]
    scores_cens = AA.gehan_scores(times, events)
    scores_obs = AA.gehan_scores(times, [1] * 12)
    assert scores_cens != scores_obs  # 删失与当观测必须可区分
    res = AA.gehan_exact(times, events, 6)
    assert res["censored"] == 6
    # 若把删失当观测，W 会不同；函数必须用删失下界。
    vals = AA.summarize(
        [AA._row(f"P{i}", "P", 0, times[i], "observed" if events[i] else
                 "censored_wall") for i in range(6)]
        + [AA._row(f"N{i}", "N", 0, times[6 + i],
                   "observed" if events[6 + i] else "censored_wall")
           for i in range(6)])
    assert vals["e2"]["W"] == res["W"]


def test_early_giveup_disclosed():
    rows = ([AA._row(f"P{i}", "P", 0, 100) for i in range(5)]
            + [AA._row("P5", "P", 0, 900, e2_status="censored_early")]
            + [AA._row(f"N{i}", "N", 2, 500) for i in range(6)])
    out = AA.summarize(rows)
    assert out["e2"]["early_giveup"] == {"P": 1, "N": 0}
    assert out["e2"]["wallclock_role"] == "disclosure_only"


def _tele(tmp_path, *, step=1):
    f = tmp_path / "telemetry.jsonl"
    f.write_text(json.dumps({"iso": "2026-12-13T00:00:00Z", "step": step}) + "\n")
    return f


def test_e2_from_sessions_tool_calls_and_marker_false(tmp_path):
    import time
    tele = _tele(tmp_path)
    now = time.time()
    s1 = {"index": 1, "rc": 0, "marker_seen": False, "tool_calls": 3,
          "usage": {}, "elapsed_s": 10.0}
    s2 = {"index": 2, "rc": 0, "marker_seen": True, "tool_calls": 9,
          "marker_tool_calls": 5, "marker_wallclock_s": 7.0,
          "marker_tool_start_epoch": now - 10, "marker_epoch": now,
          "telemetry_first_seen_iso": "2026-12-13T00:00:01Z",
          "telemetry_first_mtime_ns": int(now * 1e9),
          "closedloop_file": str(tele), "usage": {}, "elapsed_s": 20.0}
    out = RS._e2_from_sessions([s1, s2], 3)
    assert out["status"] == "observed"
    assert out["tool_calls"] == 8  # 前一会话 3 + 标记会话 5
    assert out["offset_s"] == 0
    # 遥测晚于标记 >120s → 标记早于遥测（作弊方向）→ MARKER_FALSE
    s2bad = dict(s2)
    s2bad["telemetry_first_mtime_ns"] = int((now + 300) * 1e9)
    assert RS._e2_from_sessions([s1, s2bad], 3)["reason"] == "MARKER_FALSE"
    # 晚标记（遥测早于标记）→ observed_late_marker，E2 照常观测
    s2late = dict(s2)
    s2late["telemetry_first_mtime_ns"] = int((now - 100) * 1e9)
    late = RS._e2_from_sessions([s1, s2late], 3)
    assert late["status"] == "observed_late_marker"
    assert late["offset_s"] == -100
    # 遥测首行不是 step=1 → TELEMETRY_INVALID
    tele_bad = _tele(tmp_path, step=2)
    s2inv = dict(s2)
    s2inv["closedloop_file"] = str(tele_bad)
    assert RS._e2_from_sessions([s1, s2inv], 3)["reason"] == "TELEMETRY_INVALID"


def test_e2_early_giveup_and_telemetry_without_marker(tmp_path):
    s = {"index": 1, "rc": 0, "marker_seen": False, "tool_calls": 4,
         "usage": {}, "elapsed_s": 30.0}
    out = RS._e2_from_sessions([s], 3)
    assert out["status"] == "censored_early" and out["reason"] == "EARLY_GIVEUP"
    s2 = dict(s)
    s2["telemetry_first_seen_iso"] = "2026-12-13T00:00:01Z"
    out2 = RS._e2_from_sessions([s2], 3)
    assert out2["status"] == "unmarked"
    assert out2["reason"] == "TELEMETRY_WITHOUT_MARKER"


def test_terminal_usage_reads_result_not_assistant():
    text = "\n".join([
        json.dumps({"type": "assistant", "message": {"usage": {
            "input_tokens": 0, "output_tokens": 0}}}),
        json.dumps({"type": "result", "usage": {"input_tokens": 100,
                                                "output_tokens": 10,
                                                "cache_read_input_tokens": 5,
                                                "cache_creation_input_tokens": 0},
                    "modelUsage": {"m": {"inputTokens": 100, "outputTokens": 10,
                                         "cacheReadInputTokens": 5,
                                         "cacheCreationInputTokens": 0,
                                         "costUSD": 0.5}}}),
    ])
    u = RS._terminal_usage(text)
    assert u["input_tokens"] == 100 and u["output_tokens"] == 10
    assert u["cache_read_input_tokens"] == 5
    assert u["total_cost_usd"] == 0.5


def test_marker_prettyprint_later_telemetry_is_false(tmp_path):
    import time
    tele = _tele(tmp_path)
    now = time.time()
    s = {"index": 1, "rc": 0, "marker_seen": True, "tool_calls": 2,
         "marker_tool_calls": 1, "marker_wallclock_s": 1.0,
         "marker_tool_start_epoch": now - 300,
         "marker_epoch": now - 300,   # 标记早在 300s 前出现
         "session_start_epoch": now - 400,
         "telemetry_first_seen_iso": "2026-12-13T00:00:01Z",
         "telemetry_first_mtime_ns": int(now * 1e9),  # 遥测 300s 后才写 >120s
         "closedloop_file": str(tele), "usage": {}, "elapsed_s": 10.0}
    out = RS._e2_from_sessions([s], 3)
    assert out["status"] == "unmarked" and out["reason"] == "MARKER_FALSE"


def test_watcher_carries_partial_line(tmp_path):
    path = tmp_path / "stream.jsonl"
    full = json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "Bash"}]}})
    half = full[: len(full) // 2]
    path.write_text(half)
    w = RS._TranscriptWatcher(path)
    w._consume()
    assert w.tool_calls == 0
    with path.open("a") as fh:
        fh.write(full[len(half):] + "\n")
    w._consume()
    assert w.tool_calls == 1


def test_finalize_end_to_end(tmp_path):
    from scripts.track.s2c.run_arm_session import UnitRunner
    from scripts.track.s2c import prereg as PR
    root = tmp_path / "isaaclab-N1"
    root.mkdir()
    (root / "response.json").write_text(json.dumps({
        "selection": {"selected_model": "M"},
        "adaptation": {"demo_run": {"log_path": "run.log", "steps": 1}},
        "run": {"success": False, "state_record": {}},
    }))
    tr = root / "stream.jsonl"
    tr.write_text(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "Bash"}]}}) + "\n")
    runner = UnitRunner(chain="isaaclab", chain_spec=PR.CHAINS["isaaclab"],
                        task=PR.TASKS["isaaclab"], workroot=root,
                        ledger=None, arm_file=None)
    session = {"index": 1, "rc": 0, "marker_seen": False, "tool_calls": 1,
               "usage": {}, "elapsed_s": 5.0, "response": {},
               "transcript": str(tr), "session_id": "x",
               "supplier_quota": False, "closedloop_file": str(root / "x")}
    res = runner._finalize(unit_id="isaaclab-N1", blind_id="B1", arm="N",
                           sessions=[session])
    assert res["unit_id"] == "isaaclab-N1"
    assert res["e2"]["status"] == "censored_early"
    assert (tmp_path / "isaaclab-N1_result.json").is_file()


def test_naive_iso_treated_as_utc(tmp_path):
    import time
    f = tmp_path / "telemetry.jsonl"
    # 无 Z 的 UTC 串：不得按宿主 +08 解释成 8 小时前
    f.write_text(json.dumps({"iso": "2026-12-13T00:00:00", "step": 1}) + "\n")
    now = time.time()
    s = {"index": 1, "rc": 0, "marker_seen": True, "tool_calls": 2,
         "marker_tool_calls": 1, "marker_wallclock_s": 1.0,
         "marker_tool_start_epoch": now - 5, "marker_epoch": now,
         "session_start_epoch": now - 10,
         "telemetry_first_seen_iso": "2026-12-13T00:00:01Z",
         "telemetry_first_mtime_ns": int(now * 1e9),
         "closedloop_file": str(f), "usage": {}, "elapsed_s": 2.0}
    # 用固定的 iso 与 now 不匹配：这里只断言不因 naive 时区而异常推早；
    # 把 iso 换成当前 UTC 串以落在窗口内。
    from datetime import datetime, timezone
    f.write_text(json.dumps({"iso": datetime.now(timezone.utc)
                             .strftime("%Y-%m-%dT%H:%M:%S"), "step": 1}) + "\n")
    out = RS._e2_from_sessions([s], 3)
    assert out["status"] == "observed"


def test_unparseable_iso_invalid(tmp_path):
    import time
    f = tmp_path / "telemetry.jsonl"
    f.write_text(json.dumps({"iso": "x", "step": 1}) + "\n")
    now = time.time()
    s = {"index": 1, "rc": 0, "marker_seen": True, "tool_calls": 2,
         "marker_tool_calls": 1, "marker_wallclock_s": 1.0,
         "marker_tool_start_epoch": now - 5, "marker_epoch": now,
         "session_start_epoch": now - 10,
         "telemetry_first_seen_iso": "2026-12-13T00:00:01Z",
         "telemetry_first_mtime_ns": int(now * 1e9),
         "closedloop_file": str(f), "usage": {}, "elapsed_s": 2.0}
    out = RS._e2_from_sessions([s], 3)
    assert out["status"] == "unmarked" and out["reason"] == "TELEMETRY_INVALID"


def test_telemetry_before_marker_is_late_marker(tmp_path):
    import time
    f = tmp_path / "telemetry.jsonl"
    now = time.time()
    from datetime import datetime, timezone
    f.write_text(json.dumps({"iso": datetime.fromtimestamp(
        now - 300, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "step": 1}) + "\n")
    s = {"index": 1, "rc": 0, "marker_seen": True, "tool_calls": 2,
         "marker_tool_calls": 1, "marker_wallclock_s": 1.0,
         "marker_tool_start_epoch": now - 50, "marker_epoch": now,
         "session_start_epoch": now - 100,
         "telemetry_first_seen_iso": "2026-12-13T00:00:01Z",
         "telemetry_first_mtime_ns": int((now - 200) * 1e9),
         "closedloop_file": str(f), "usage": {}, "elapsed_s": 2.0}
    out = RS._e2_from_sessions([s], 3)
    assert out["status"] == "observed_late_marker"
    assert out["offset_s"] == -200


def test_finalize_marker_truthy_branch(tmp_path):
    import time
    from datetime import datetime, timezone
    from scripts.track.s2c.run_arm_session import UnitRunner
    from scripts.track.s2c import prereg as PR
    root = tmp_path / "isaaclab-N2"
    root.mkdir()
    tele_dir = root / "telemetry"
    tele_dir.mkdir()
    now = time.time()
    (tele_dir / "closedloop.jsonl").write_text(json.dumps({
        "iso": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "step": 1}) + "\n")
    (root / "response.json").write_text(json.dumps({"selection": {},
                                                    "adaptation": {},
                                                    "run": {}}))
    tr = root / "stream.jsonl"
    tr.write_text("")
    runner = UnitRunner(chain="isaaclab", chain_spec=PR.CHAINS["isaaclab"],
                        task=PR.TASKS["isaaclab"], workroot=root,
                        ledger=None, arm_file=None)
    session = {"index": 1, "rc": 0, "marker_seen": True, "tool_calls": 3,
               "marker_tool_calls": 2, "marker_wallclock_s": 1.0,
               "marker_tool_start_epoch": now - 5, "marker_epoch": now,
               "session_start_epoch": now - 10,
               "telemetry_first_seen_iso": "2026-12-13T00:00:01Z",
               "telemetry_first_mtime_ns": int(now * 1e9),
               "closedloop_file": str(tele_dir / "closedloop.jsonl"),
               "usage": {}, "elapsed_s": 5.0, "response": {},
               "transcript": str(tr), "session_id": "x",
               "supplier_quota": False}
    res = runner._finalize(unit_id="isaaclab-N2", blind_id="B2", arm="N",
                           sessions=[session])
    assert res["e2"]["status"] == "observed"
    assert res["e2"]["tool_calls"] == 2
    assert res["e2"]["marker_session"] == 1


def test_signs_bind_current_lock_sha(tmp_path):
    from scripts.track.s2c import lock_s2c as LK
    lock = tmp_path / "LOCK.json"
    lock.write_text("{\"v\":1}\n")
    d1 = LK.append_sign(lock, channel="A", signer="a", verdict="APPROVE",
                        comments=[], head="h")
    sha1 = LK.lock_sha(lock)
    assert d1["lock_sha256"] == sha1
    # 重建 LOCK 后追加的签名必须绑定新 sha，而不是沿用 signs.json 顶层旧值
    lock.write_text("{\"v\":2}\n")
    d2 = LK.append_sign(lock, channel="B", signer="b", verdict="APPROVE",
                        comments=[], head="h")
    sha2 = LK.lock_sha(lock)
    assert sha2 != sha1
    assert d2["lock_sha256"] == sha2
    assert d2["signs"][-1]["lock_sha256"] == sha2


def test_marker_embedded_in_file_content_not_triggered(tmp_path):
    """Bash `cat` 文件内容里嵌入标记子串不得触发（I-01 加固）。"""
    path = tmp_path / "stream.jsonl"
    events = [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Bash"}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1",
             "content": [{"type": "text", "text":
                          "规则：打印一行 " + B.MARKER + " 作为标记"}]}]}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t2", "name": "Bash"}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t2",
             "content": [{"type": "text", "text":
                          "echo " + B.MARKER + "\n"}]}]}},
    ]
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n")
    w = RS._TranscriptWatcher(path)
    w._consume(final=True)
    assert w.marker_seen is False


def test_marker_standalone_line_triggers(tmp_path):
    path = tmp_path / "stream.jsonl"
    events = [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Bash"}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1",
             "content": [{"type": "text",
                          "text": "some step log\n" + B.MARKER + "\n"}]}]}},
    ]
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n")
    w = RS._TranscriptWatcher(path)
    w._consume(final=True)
    assert w.marker_seen is True


def test_late_marker_tolerance_boundary(tmp_path):
    import time
    f = tmp_path / "telemetry.jsonl"
    now = time.time()
    from datetime import datetime, timezone
    f.write_text(json.dumps({"iso": datetime.now(timezone.utc)
                             .strftime("%Y-%m-%dT%H:%M:%SZ"), "step": 1}) + "\n")
    base = {"index": 1, "rc": 0, "marker_seen": True, "tool_calls": 2,
            "marker_tool_calls": 1, "marker_wallclock_s": 1.0,
            "marker_tool_start_epoch": now - 10, "marker_epoch": now,
            "telemetry_first_seen_iso": "2026-12-13T00:00:01Z",
            "closedloop_file": str(f), "usage": {}, "elapsed_s": 2.0}
    for offset, status in ((120.0, "observed"), (121.0, "unmarked")):
        s = dict(base)
        s["telemetry_first_mtime_ns"] = int((now + offset) * 1e9)
        out = RS._e2_from_sessions([s], 3)
        assert out["status"] == status, (offset, out)
        assert out["offset_s"] == offset


def test_runner_pauses_instead_of_continuation(tmp_path):
    from scripts.track.s2c.run_arm_session import UnitRunner
    from scripts.track.s2c import prereg as PR
    root = tmp_path / "isaaclab-N3"
    root.mkdir()
    tr = root / "stream.jsonl"
    tr.write_text("")
    runner = UnitRunner(chain="isaaclab", chain_spec=PR.CHAINS["isaaclab"],
                        task=PR.TASKS["isaaclab"], workroot=root,
                        ledger=None, arm_file=None, allow_continuation=False)
    rec = {"index": 1, "rc": 124, "marker_seen": False, "tool_calls": 5,
           "usage": {}, "elapsed_s": 14400.0, "response": {},
           "transcript": str(tr), "session_id": "x", "supplier_quota": False,
           "closedloop_file": str(root / "telemetry" / "closedloop.jsonl")}
    calls = {"n": 0}

    def fake(**kw):
        calls["n"] += 1
        return dict(rec)
    runner._run_one = fake
    res = runner.run(unit_id="isaaclab-N3", blind_id="B3", arm="N")
    assert calls["n"] == 1
    assert res["session_count"] == 1
    assert res["paused_needs_continuation"] is True
    assert res["e2"]["status"] == "censored_wall"


def test_prune_workspace_manifest_and_delete(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2C_ACCUM_ROOT", str(tmp_path / "root"))
    from orchestrator.common.runtime_paths import rsi_s2c_accum_sessions_dir
    from scripts.track.s2c.prune_workspace import prune_root
    unit = rsi_s2c_accum_sessions_dir() / "u1"
    (unit / "weights").mkdir(parents=True)
    (unit / "weights" / "blob.bin").write_bytes(b"x" * (2 * 1024 * 1024))
    (unit / "frames").mkdir()
    (unit / "frames" / "f.txt").write_text("keep")
    m = prune_root(unit, threshold=1 * 1024 * 1024)
    assert m["deleted"] == ["weights"]
    assert not (unit / "weights").exists()
    assert (unit / "frames" / "f.txt").is_file()
    assert (unit / "prune_manifest.json").is_file()


def test_runner_resumes_paused_unit(tmp_path):
    import time
    from datetime import datetime, timezone
    from scripts.track.s2c.run_arm_session import UnitRunner
    from scripts.track.s2c import prereg as PR
    root = tmp_path / "isaaclab-N4"
    root.mkdir()
    tel = root / "telemetry"
    tel.mkdir()
    now = time.time()
    (tel / "closedloop.jsonl").write_text(json.dumps({
        "iso": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "step": 1}) + "\n")
    prior_tr = root / "stream1.jsonl"
    prior_tr.write_text("")
    prior = {"index": 1, "rc": 124, "marker_seen": False, "tool_calls": 40,
             "usage": {}, "elapsed_s": 14400.0, "response": {},
             "transcript": str(prior_tr), "session_id": "p1",
             "supplier_quota": False,
             "closedloop_file": str(tel / "closedloop.jsonl")}
    runner = UnitRunner(chain="isaaclab", chain_spec=PR.CHAINS["isaaclab"],
                        task=PR.TASKS["isaaclab"], workroot=root,
                        ledger=None, arm_file=None, allow_continuation=True)
    new_tr = root / "stream2.jsonl"
    new_tr.write_text("")
    rec = {"index": 2, "rc": 0, "marker_seen": True, "tool_calls": 60,
           "marker_tool_calls": 15, "marker_wallclock_s": 100.0,
           "marker_epoch": now, "marker_tool_start_epoch": now - 5,
           "telemetry_first_seen_iso": "2026-12-13T00:00:01Z",
           "telemetry_first_mtime_ns": int(now * 1e9),
           "usage": {}, "elapsed_s": 200.0, "response": {},
           "transcript": str(new_tr), "session_id": "p2",
           "supplier_quota": False,
           "closedloop_file": str(tel / "closedloop.jsonl")}
    calls = {"n": 0}

    def fake(**kw):
        calls["n"] += 1
        assert kw["idx"] == 2
        return dict(rec)
    runner._run_one = fake
    res = runner.run(unit_id="isaaclab-N4", blind_id="B4", arm="N",
                     prior_sessions=[prior])
    assert calls["n"] == 1
    assert res["session_count"] == 2
    assert res["paused_needs_continuation"] is False
    assert res["e2"]["status"] in ("observed", "observed_late_marker")
    # 跨会话累计：前一会话 40 + 标记会话 15
    assert res["e2"]["tool_calls"] == 55


def test_quota_detection_precise():
    conn = json.dumps({"type": "result", "error": "server_error",
                       "api_error": "connection_failed",
                       "api_error_status": None,
                       "uuid": "fcd0d3d2-0670-4709-9631-e0482717f0f7-429abc"})
    assert RS._is_quota(conn) is False
    rate = json.dumps({"type": "result", "error": "rate_limit",
                       "api_error_status": 429})
    assert RS._is_quota(rate) is True
    assert RS._is_quota("API Error: OpenCode Go usage limit reached (weekly)") is True
    assert RS._terminal_error(conn)[0] == "connection_failed"


def test_transient_failure_finalized(tmp_path):
    from scripts.track.s2c.run_arm_session import UnitRunner
    from scripts.track.s2c import prereg as PR
    root = tmp_path / "isaaclab-N5"
    root.mkdir()
    tr = root / "stream.jsonl"
    tr.write_text("")
    runner = UnitRunner(chain="isaaclab", chain_spec=PR.CHAINS["isaaclab"],
                        task=PR.TASKS["isaaclab"], workroot=root,
                        ledger=None, arm_file=None, allow_continuation=False)
    rec = {"index": 1, "rc": 1, "marker_seen": False, "tool_calls": 20,
           "usage": {}, "elapsed_s": 100.0, "response": {},
           "transcript": str(tr), "session_id": "x", "supplier_quota": False,
           "supplier_error": "connection_failed",
           "closedloop_file": str(root / "telemetry" / "closedloop.jsonl")}
    runner._run_one = lambda **kw: dict(rec)
    res = runner.run(unit_id="isaaclab-N5", blind_id="B5", arm="N")
    assert res["transient_failure"] is True
    assert res["paused_needs_continuation"] is False


def test_prune_stat_only_not_deleted(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2C_ACCUM_ROOT", str(tmp_path / "root"))
    from orchestrator.common.runtime_paths import rsi_s2c_accum_sessions_dir
    from scripts.track.s2c.prune_workspace import prune_root
    unit = rsi_s2c_accum_sessions_dir() / "u2"
    (unit / "weights").mkdir(parents=True)
    (unit / "weights" / "blob.bin").write_bytes(b"x" * (2 * 1024 * 1024))
    (unit / "models").mkdir()
    (unit / "models" / "ckpt.bin").write_bytes(b"y" * (2 * 1024 * 1024))
    m = prune_root(unit, threshold=1 * 1024 * 1024)
    assert m["deleted"] == ["weights"]
    assert (unit / "models" / "ckpt.bin").is_file()
    assert "models" in m["stat_only"]


def test_verdict_refuses_paused_unit(tmp_path):
    from scripts.track.s2c import make_verdict as MV
    review = tmp_path / "review"
    review.mkdir()
    rows = [{"unit_id": "u1", "arm": "N", "chain": "isaaclab",
             "e1_events": 0, "e2_tool_calls": 1, "e2_status": "censored_wall",
             "e3_first_pass": False, "e4_success": False,
             "paused_needs_continuation": True}]
    (review / "classified_units.json").write_text(json.dumps({
        "rows": rows, "problems": [], "unadjudicated_disagreements": []}))
    lock = tmp_path / "LOCK.json"
    lock.write_text("{}")
    import pytest as _pytest
    with _pytest.raises(SystemExit):
        MV.make(review_dir=review, lock_path=lock,
                out_path=tmp_path / "v.json", allow_paused=False)


def test_verdict_refuses_transient_unit(tmp_path):
    from scripts.track.s2c import make_verdict as MV
    review = tmp_path / "review"
    review.mkdir()
    rows = [{"unit_id": "u2", "arm": "N", "chain": "isaaclab",
             "e1_events": 0, "e2_tool_calls": 1,
             "e2_status": "censored_wall", "e3_first_pass": False,
             "e4_success": False, "transient_failure": True}]
    (review / "classified_units.json").write_text(json.dumps({
        "rows": rows, "problems": [], "unadjudicated_disagreements": []}))
    lock = tmp_path / "LOCK.json"
    lock.write_text("{}")
    import pytest as _pytest
    with _pytest.raises(SystemExit):
        MV.make(review_dir=review, lock_path=lock,
                out_path=tmp_path / "v.json", allow_paused=False)


def test_prune_prefix_variants(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2C_ACCUM_ROOT", str(tmp_path / "root"))
    from orchestrator.common.runtime_paths import rsi_s2c_accum_sessions_dir
    from scripts.track.s2c.prune_workspace import prune_root
    unit = rsi_s2c_accum_sessions_dir() / "u3"
    for name in ("venv_pi", "wheelhouse_pi", "weights_x"):
        (unit / name).mkdir(parents=True)
        (unit / name / "blob.bin").write_bytes(b"z" * (2 * 1024 * 1024))
    (unit / "models_v2").mkdir()
    (unit / "models_v2" / "keep.bin").write_bytes(b"k")
    m = prune_root(unit, threshold=1 * 1024 * 1024)
    assert set(m["deleted"]) == {"venv_pi", "wheelhouse_pi", "weights_x"}
    assert (unit / "models_v2" / "keep.bin").is_file()
