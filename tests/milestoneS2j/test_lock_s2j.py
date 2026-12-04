"""R2'''-BASELINE-LOCK 预注册与冻结锚点（AC-08）。"""
from __future__ import annotations

import json

from scripts.track.s2j import lock_s2j as L


def _env(tmp_path, monkeypatch):
    root = tmp_path / "s2j"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2J_ROOT", str(root))
    return root


def test_build_and_verify_executor_only(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    out = L.build(rev=1)
    assert out["rules_sha256"]
    base = L.rsi_s2j_baseline_prereg_dir()
    assert (base / "d_set.json").is_file()
    h = base / "h_set.json"
    assert h.is_file()
    assert oct(h.stat().st_mode & 0o777) == "0o600"
    v = L.verify()
    assert v["problems"] == []
    assert v["reviewer_signed"] is False
    assert v["ready_for_paid"] is False


def test_d_set_is_visible_but_hidden_variant_is_sealed(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    L.build(rev=1)
    base = L.rsi_s2j_baseline_prereg_dir()
    d_text = (base / "d_set.json").read_text(encoding="utf-8")
    assert "hidden_variant" not in d_text
    h = json.loads((base / "h_set.json").read_text(encoding="utf-8"))
    for cid, row in h["campaigns"].items():
        assert "hidden_variant" in row, cid
        for stage in L.C.STAGE_ORDER:
            assert len(row["stage_brief_sha256"][stage]) == 64


def test_reviewer_signature_unlocks_paid(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    L.build(rev=1)
    base = L.rsi_s2j_baseline_prereg_dir()
    lock = json.loads((base / "lock.json").read_text(encoding="utf-8"))
    lock["signatures"].append({"role": "reviewer",
                               "rules_sha256": lock["rules_sha256"],
                               "signed_at_utc": "2026-12-04T00:00:00Z",
                               "signer": "design"})
    (base / "lock.json").write_text(json.dumps(lock, ensure_ascii=False) + "\n")
    v = L.verify()
    assert v["problems"] == []
    assert v["reviewer_signed"] is True
    assert v["ready_for_paid"] is True


def test_tampered_h_set_fails_closed(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    L.build(rev=1)
    base = L.rsi_s2j_baseline_prereg_dir()
    h = json.loads((base / "h_set.json").read_text(encoding="utf-8"))
    h["campaigns"]["MS1"]["hidden_variant"]["value"] = 999
    (base / "h_set.json").write_text(json.dumps(h, ensure_ascii=False) + "\n")
    v = L.verify()
    assert v["problems"]
    assert any("h_set" in p for p in v["problems"])
    assert v["ready_for_paid"] is False
