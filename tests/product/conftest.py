"""tests/product 共享夹具：合成一份最小结果摘要 + 真实临时证据/媒体文件。"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from orchestrator.product.result_schema import (
    Candidate, EvidenceItem, MediaItem, ResultBody, ResultSummary, TaskSpec,
    compute_candidate_digest, finalize_digest)

SCOPE_TEXT = (
    "按已约定的范围完成了五个场景的物理孪生检查；其中一个场景生成两个变体。"
    "真实视频物理参数校准不在本次完成范围。")
CHECKS_TEXT = "25/25 项约定检查"


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture
def sample(tmp_path: Path):
    """返回 dict：out_dir/root/summary/文件路径；所有证据与媒体真实落盘。"""
    root = tmp_path / "pkg"
    (root / "evidence").mkdir(parents=True)
    (root / "media").mkdir(parents=True)
    ev = root / "evidence" / "record.json"
    ev.write_text('{"ok": true}\n', encoding="utf-8")
    med = root / "media" / "pic.png"
    med.write_bytes(b"\x89PNG\r\n\x1a\nfake-image-bytes")
    script = root / "evidence" / "glue.py"
    script.write_text("print('glue')\n", encoding="utf-8")

    task = TaskSpec(
        task_id="T0001",
        statement="用合成样本验证结果包与报告渲染",
        question_bank_version="sample-v1",
        track="track_2",
        success_criteria=["约定检查全过"],
        required_answers=["结论成立的证据"],
        verification_method="逐件 sha256 核验 + 隔离副本篡改负控",
        authorized_resources=["本地合成样例（0 付费 0 外发）"],
        environment="离线本地",
        visibility="private",
        gate1_binding_digest="g1-" + "0" * 16,
    )
    evidence = [
        EvidenceItem(id="ev-record", label="闭包记录", kind="record",
                     path="evidence/record.json", sha256=_sha(ev),
                     source_locator="/mnt/artifacts/secret-root/record.json",
                     date="2026-12-18", note="合成样例"),
        EvidenceItem(id="ev-media", label="实图", kind="image",
                     path="media/pic.png", sha256=_sha(med),
                     source_locator="/mnt/artifacts/secret-root/pic.png",
                     date="2026-12-18"),
    ]
    media = [
        MediaItem(id="ev-media", anchor="media-pic", path="media/pic.png",
                  sha256=_sha(med), caption="合成实图",
                  what_it_shows="仅示意合成样例的渲染",
                  source_locator="/home/vipuser/secret/pic.png",
                  date="2026-12-18", kind="image"),
    ]
    result = ResultBody(
        task_digest="td-" + "1" * 12,
        experiment_version={"engine": "test", "replay": True},
        environment={"python": "3.10", "offline": True},
        evidence=evidence,
        verdict={"text": "SAMPLE_ESTABLISHED（在合成范围内）",
                 "scope_qualifier": "在合成范围内", "positive": True},
        boundaries=["仅合成样例，不代表真实实验"],
        limitations=["视频未留存"],
        failures=[{"id": "FC-99", "title": "合成已知限制",
                   "detail": "2 实例，如实登记", "status": "known"}],
        media=media,
        rerun={"entry": "bash scripts/reproduce.sh",
               "commands": ["python -m sample.run"],
               "note": "本地离线复跑"},
        cost=[{"item": "网关实呼", "value": "0", "status": "known"},
              {"item": "美元成本", "value": "UNKNOWN", "status": "unknown"}],
        unknowns=["美元成本未知；无视频留存"],
        headline="合成结果报告",
        scope_statement=SCOPE_TEXT,
        checks_statement=CHECKS_TEXT,
        what_done=["完成了 25 项约定检查"],
        what_not_done=["视频未留存", "真实视频物理参数校准不在本次范围"],
        what_next=["由用户确认报告是否想要的纸浅形态"],
        history_note="历史回放，合成样例结案于 2026-12-18",
        improvements=[{"round": 0, "passed": 24, "total": 25},
                      {"round": 1, "passed": 25, "total": 25}],
    )
    cand = Candidate(
        id="C1",
        title="合成候选：坏帧诊断法",
        problem="某帧残差偏高",
        approach="逐帧自由拟合定位坏帧",
        applicable_conditions="适用版本 v1；适用条件：逐帧缓存可得",
        failed_attempts="单帧平移/缩放无效",
        limitations="尚未在上游合法 exclusion 策略验证",
        source_evidence=["ev-record", "ev-media"],
        scripts=[{"path": "evidence/glue.py", "sha256": _sha(script),
                  "note": "合成 glue"}],
        rights_visibility={"rights": "私有，需逐项授权",
                           "visibility": "私有", "scope": "未授权（需逐项选择）"},
    )
    cand.candidate_version_digest = compute_candidate_digest(cand)
    summary = ResultSummary(
        task=task, result=result, candidates=[cand])
    finalize_digest(summary)
    return {
        "root": root,
        "out_dir": tmp_path / "out",
        "summary": summary,
        "files": {"record": ev, "media": med, "script": script},
    }
