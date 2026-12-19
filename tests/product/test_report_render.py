"""报告/卡片预览/候选页渲染与三类篡改负控测试（AC03–AC05）。"""
from __future__ import annotations

import json
import re
import shutil

from orchestrator.product.report_render import (
    build_card_payload, render_all, render_candidates, render_report)
from orchestrator.product.evidence_check import (
    check_candidates, verify_summary)
from orchestrator.product.result_schema import dump_summary
from orchestrator.product.sanitize import sanitize_html
from tests.product.conftest import CHECKS_TEXT, SCOPE_TEXT


def _write_summary(sample, path):
    dump_summary(sample["summary"], path)
    return path


def test_render_all_three_products_share_same_digest(sample, tmp_path):
    sp = _write_summary(sample, tmp_path / "summary.json")
    out = tmp_path / "out"
    res = render_all(sp, out, root=sample["root"])
    digest = sample["summary"].result_digest
    assert res["result_digest"] == digest
    assert res["evidence_ok"] is True
    for name in ("report.html", "candidates.html", "card_preview.html"):
        text = (out / name).read_text(encoding="utf-8")
        assert digest in text
        assert f'<meta name="result-digest" content="{digest}">' in text
    card = json.loads((out / "card_preview.json").read_text(encoding="utf-8"))
    assert card["result_digest"] == digest
    ec = json.loads((out / "evidence_check.json").read_text(encoding="utf-8"))
    assert ec["result_digest"] == digest
    assert ec["evidence"]["ok"] is True
    assert len(ec["candidates"]) == 1
    assert (out / "report_external.html").is_file()


def test_first_screen_and_responsive_constraints(sample, tmp_path):
    sp = _write_summary(sample, tmp_path / "summary.json")
    out = tmp_path / "out"
    render_all(sp, out, root=sample["root"])
    html = (out / "report.html").read_text(encoding="utf-8")
    first = html.split('id="first-screen"', 1)[1].split("</section>", 1)[0]
    assert SCOPE_TEXT in first
    assert CHECKS_TEXT in first
    assert "25/25 项约定检查" in first
    assert "残余限制" in first
    assert "下一步" in first
    assert "历史回放" in first
    # 四问可答
    for q in ("做了什么", "凭什么", "哪些没做", "打算留下什么"):
        assert q in html
    # 响应式约束
    assert "max-width:100%" in html
    assert 'loading="lazy"' in html
    assert "<table" not in html
    assert "overflow-x:hidden" in html
    assert "复跑说明" in html
    assert "成本" in html and "UNKNOWN" in html
    assert "视频未留存" in html


def test_card_preview_mimics_schema_2_0_without_sending(sample):
    summary = sample["summary"]
    rep = verify_summary(summary, sample["root"])
    payload = build_card_payload(summary, rep)
    assert payload["schema"] == "2.0"
    assert payload["config"]["wide_screen_mode"] is True
    assert payload["header"]["title"]["tag"] == "plain_text"
    assert "【SimPraxis】" in payload["header"]["title"]["content"]
    elems = payload["body"]["elements"]
    assert any(e.get("tag") == "img" and e.get("img_key") == "media/pic.png"
               for e in elems)
    assert any(e.get("tag") == "div" and e["text"]["tag"] == "lark_md"
               for e in elems)
    assert payload["preview_only"] is True and payload["not_sent"] is True
    # 不含直接推送按钮/动作元素
    flat = json.dumps(payload, ensure_ascii=False)
    assert '"tag": "button"' not in flat
    assert '"action_type"' not in flat
    assert "form_submit" not in flat


def test_candidates_page_single_select_and_six_fields(sample, tmp_path):
    sp = _write_summary(sample, tmp_path / "summary.json")
    out = tmp_path / "out"
    render_all(sp, out, root=sample["root"])
    html = (out / "candidates.html").read_text(encoding="utf-8")
    assert html.count('type="radio" name="candidate_select"') == 1
    for label in ("问题", "做法", "适用条件", "局限", "证据（文件+哈希+日期）",
                  "拟入库范围"):
        assert label in html
    assert 'data-candidate-id="C1"' in html
    assert 'data-candidate-status="已核"' in html
    assert "私有，需逐项授权" in html
    assert "不发送" in html and "不入库" in html


def _block(html: str, marker: str, tag: str) -> str:
    m = re.search(rf"<{tag}[^>]*{re.escape(marker)}[^>]*>.*?</{tag}>",
                  html, re.S)
    assert m, f"block not found: {marker}"
    return m.group(0)


def test_tamper_delete_media_copy_marks_missing(sample, tmp_path):
    root2 = tmp_path / "copy"
    shutil.copytree(sample["root"], root2)
    (root2 / "media" / "pic.png").unlink()
    sp = _write_summary(sample, tmp_path / "summary.json")
    out = tmp_path / "out_tamper1"
    res = render_all(sp, out, root=root2)
    assert res["evidence_ok"] is False
    assert "ev-media" in res["missing_ids"]
    html = (out / "report.html").read_text(encoding="utf-8")
    assert "缺证" in html
    fig = _block(html, 'data-media-id="ev-media"', "figure")
    assert "已验证" not in fig
    assert 'data-status="缺证"' in fig
    assert "不作为正面证据" in fig
    # 降级后的整份报告不应再出现「已验证」
    assert "已验证" not in html
    ec = json.loads((out / "evidence_check.json").read_text(encoding="utf-8"))
    assert ec["verdict_display"]["downgraded"] is True
    assert ec["verdict_display"]["allowed"] is False


def test_tamper_corrupt_sha_rejects_positive_conclusion(sample, tmp_path):
    root2 = tmp_path / "copy"
    shutil.copytree(sample["root"], root2)
    (root2 / "evidence" / "record.json").write_text("{}\n", encoding="utf-8")
    sp = _write_summary(sample, tmp_path / "summary.json")
    out = tmp_path / "out_tamper2"
    res = render_all(sp, out, root=root2)
    assert res["evidence_ok"] is False
    assert "ev-record" in res["mismatch_ids"]
    html = (out / "report.html").read_text(encoding="utf-8")
    assert "摘要不符" in html
    assert "证据核验未通过" in html
    assert "已验证" not in html
    assert 'data-verdict-status="downgraded"' in html


def test_tamper_delete_candidate_record_marks_candidate_missing(sample,
                                                              tmp_path):
    root2 = tmp_path / "copy"
    shutil.copytree(sample["root"], root2)
    (root2 / "evidence" / "record.json").unlink()
    sp = _write_summary(sample, tmp_path / "summary.json")
    out = tmp_path / "out_tamper3"
    res = render_all(sp, out, root=root2)
    assert res["candidates"][0]["status"] == "缺证"
    html = (out / "candidates.html").read_text(encoding="utf-8")
    art = _block(html, 'data-candidate-id="C1"', "article")
    assert 'data-candidate-status="缺证"' in art
    assert "ev-record" in art
    assert "已验证" not in html


def test_report_shows_verified_badge_when_ok(sample):
    summary = sample["summary"]
    rep = verify_summary(summary, sample["root"])
    html = render_report(summary, rep)
    assert "已验证" in html
    assert 'data-verdict-status="ok"' in html
    assert SCOPE_TEXT in html and CHECKS_TEXT in html


def test_external_report_is_sanitized_with_audit(sample, tmp_path):
    sp = _write_summary(sample, tmp_path / "summary.json")
    out = tmp_path / "out_ext"
    res = render_all(sp, out, root=sample["root"],
                     extra_terms=("vipuser", "secret-root"))
    assert res["sanitized_count"] > 0
    ext = (out / "report_external.html").read_text(encoding="utf-8")
    assert "/mnt/artifacts" not in ext
    assert "/home/vipuser" not in ext
    assert "secret-root" not in ext
    assert "/home/" not in ext
    assert "已脱敏" in ext and " 处" in ext
    assert sample["summary"].result_digest in ext
    assert 'src="media/pic.png"' in ext  # 相对媒体引用保留
    # 本地版仍保留来源定位（对照：外发版才脱敏）
    local = (out / "report.html").read_text(encoding="utf-8")
    assert "/mnt/artifacts/secret-root/record.json" in local


def test_sanitize_keeps_digest_unchanged(sample):
    summary = sample["summary"]
    rep = verify_summary(summary, sample["root"])
    local = render_report(summary, rep)
    ext, n = sanitize_html(local, extra_terms=("vipuser",))
    assert n > 0
    assert summary.result_digest in ext
    assert summary.result_digest in local
    assert "已验证" in ext  # 脱敏不改证据核验状态
