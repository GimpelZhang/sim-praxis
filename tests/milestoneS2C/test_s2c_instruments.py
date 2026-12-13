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
        assert B.MARKER in text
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
                                                    "output_tokens": 2}}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "content": B.MARKER}]}},
        {"type": "assistant", "message": {"usage": {"input_tokens": 30,
                                                    "output_tokens": 3}}},
    ]
    # 写出前两行 + 标记行，再启动 watcher；最后一行在标记后，不计入 E2。
    path.write_text("\n".join(json.dumps(e) for e in events[:3]) + "\n")
    w = RS._TranscriptWatcher(path)
    w._consume()
    assert w.marker_seen is True
    assert w.marker_tokens == 33  # 10+1+20+2
    with path.open("a") as fh:
        fh.write(json.dumps(events[3]) + "\n")
    w._consume()
    assert w.marker_tokens == 33
    assert sum(w.usage.values()) == 66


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
