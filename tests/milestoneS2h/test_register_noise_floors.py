"""噪声底登记器（rev16：总量测噪声 = 批内离散 ⊕ 批间漂移）。"""
from __future__ import annotations

import json
import math
import statistics

from scripts.track.r2p import register_noise_floors as RF


def _gate(tmp, task_id, key, samples, name):
    p = tmp / name
    p.write_text(json.dumps({"schema": "x", "tasks": [
        {"id": task_id, "key": key, "samples": samples, "error": None}]}),
        encoding="utf-8")
    return p


def _recal(tmp, task_id, samples, at, name):
    p = tmp / name
    p.write_text(json.dumps({"provenance": {
        "task_id": task_id, "samples": samples, "measured_at_utc": at}}),
        encoding="utf-8")
    return p


def test_register_combines_dispersion_and_drift(tmp_path, monkeypatch):
    monkeypatch.setattr(RF, "_task_to_variant", lambda: {"D'1": "T1"})
    g1 = _gate(tmp_path, "D'1", "k", [0.98, 1.00, 1.02, 0.99, 1.01], "g1.json")
    g2 = _gate(tmp_path, "D'1", "k", [1.04, 1.06, 1.05, 1.03, 1.07], "g2.json")
    r1 = _recal(tmp_path, "D'1", [0.99, 1.01, 1.00, 1.02, 0.98],
                "20261203T050000Z", "r1.json")
    floors, refused = RF.register(gate_paths=[g1, g2], recal_paths=[r1])
    assert list(floors) == ["T1"] and not refused
    rec = floors["T1"]
    sets = [[0.98, 1.00, 1.02, 0.99, 1.01],
            [1.04, 1.06, 1.05, 1.03, 1.07],
            [0.99, 1.01, 1.00, 1.02, 0.98]]

    def _mad_rel(xs):
        med = statistics.median(xs)
        return 1.4826 * statistics.median([abs(x - med) for x in xs]) / abs(med)

    mean_d2 = sum(_mad_rel(x) ** 2 for x in sets) / len(sets)
    var_m = statistics.pvariance([statistics.median(x) for x in sets])
    assert rec["mean_batch_dispersion_sq"] == round(mean_d2, 8)
    assert rec["variance_of_batch_medians"] == round(var_m, 8)
    assert rec["rel"] == round(math.sqrt(mean_d2 + var_m), 6)
    assert rec["resolution_2x"] == round(2 * math.sqrt(mean_d2 + var_m), 6)
    assert rec["source"] == "archive_total_noise"
    assert all(s.get("sha256") for s in rec["sources"])


def test_register_refuses_floor_over_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(RF, "_task_to_variant", lambda: {"D'5": "T5"})
    g1 = _gate(tmp_path, "D'5", "k", [0.1, 0.5, 0.9, 1.4, 2.0], "g1.json")
    g2 = _gate(tmp_path, "D'5", "k", [3.0, 3.2, 3.4, 3.6, 3.8], "g2.json")
    floors, refused = RF.register(gate_paths=[g1, g2], recal_paths=[])
    assert "T5" in refused and "T5" not in floors
