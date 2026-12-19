"""从同一份结果摘要 JSON 渲染三份产物（T1.2）。

1. ``report.html``：离线可开（相对引用媒体副本、文字版、媒体来源定位、
   复跑说明、成本未知项）；第一屏放结论/约定检查数/残余限制/下一步；
   媒体 ``max-width:100%``、图片懒加载、无固定宽表格、390px 与桌面均无
   横向滚动（纯 CSS 约束；若本机实测无头浏览器则另行留证）。
2. 飞书卡片预览（``card_preview.html`` + ``card_preview.json``）：仿
   ``feishu_gateway`` 卡片 schema 2.0 字段结构，**本地预览、绝不发送**
   （不 import client、无发送按钮）。
3. ``candidates.html``：经验候选清单页（可单选，逐条六字段 + 证据状态）。

三份产物头部带同一 ``result_digest``。另由 :func:`render_all` 调
:mod:`orchestrator.product.sanitize` 生成外发版 ``report_external.html``。

本模块不联网、不写旧目录/旧账/活 KB；输出只落调用方给定目录。
"""
from __future__ import annotations

import argparse
import html
import json
import sys
from pathlib import Path
from typing import Any

from orchestrator.product.evidence_check import (
    STATUS_MISMATCH, STATUS_MISSING, STATUS_VERIFIED, CandidateCheck,
    EvidenceReport, check_candidates, verdict_display, verify_summary)
from orchestrator.product.result_schema import (
    Candidate, ResultSummary, load_summary)
from orchestrator.product.sanitize import sanitize_html

_CSS = """
:root { color-scheme: light dark; --fg:#1a1a1a; --bg:#ffffff; --muted:#5a5a5a;
  --card:#f6f6f6; --line:#d8d8d8; --ok:#177245; --bad:#b3261e; --warn:#8a5a00; }
@media (prefers-color-scheme: dark) {
  :root { --fg:#eeeeee; --bg:#141414; --muted:#b0b0b0; --card:#1e1e1e;
    --line:#3a3a3a; --ok:#6fcf97; --bad:#ff8a80; --warn:#ffd166; }
}
html, body { margin:0; padding:0; max-width:100%; overflow-x:hidden; }
* { box-sizing:border-box; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
  "Noto Sans CJK SC", "PingFang SC", "Microsoft YaHei", sans-serif;
  color:var(--fg); background:var(--bg); line-height:1.65;
  padding:16px; font-size:16px; word-break:break-word;
  overflow-wrap:anywhere; }
main { max-width:960px; margin:0 auto; }
h1 { font-size:1.35rem; line-height:1.3; margin:.2em 0 .4em; }
h2 { font-size:1.12rem; margin:1.4em 0 .5em; }
p { margin:.45em 0; }
ul, ol { padding-left:1.25em; margin:.4em 0; }
li { margin:.25em 0; }
pre { white-space:pre-wrap; overflow-wrap:anywhere; word-break:break-word;
  background:var(--card); padding:10px; border-radius:8px; max-width:100%;
  border:1px solid var(--line); font-size:.85rem; }
code { overflow-wrap:anywhere; word-break:break-word; }
img { max-width:100%; height:auto; display:block; border-radius:6px; }
.meta { font-size:.85rem; color:var(--muted); }
.header { border-bottom:1px solid var(--line); padding-bottom:10px;
  margin-bottom:14px; }
.card { border:1px solid var(--line); border-radius:10px; padding:12px 14px;
  margin:12px 0; background:var(--card); }
.first-screen { border:2px solid var(--line); border-radius:12px;
  padding:14px; margin:12px 0; background:var(--card); }
.scope-statement { font-size:1.03rem; font-weight:600; }
.checks-line { font-weight:600; }
.history-note { color:var(--warn); font-weight:600; }
.badge { display:inline-block; padding:2px 8px; border-radius:999px;
  font-size:.82rem; font-weight:600; border:1px solid currentColor; }
.badge.ok { color:var(--ok); }
.badge.bad { color:var(--bad); }
.badge.warn { color:var(--warn); }
.notice { color:var(--bad); font-weight:600; }
figure { margin:14px 0; padding:0; }
figcaption { font-size:.9rem; color:var(--muted); margin-top:6px; }
.missing-media { border:1px dashed var(--bad); color:var(--bad);
  border-radius:8px; padding:14px; margin:8px 0; font-weight:600; }
.card-grid { display:grid; grid-template-columns:minmax(0,1fr); gap:10px; }
.evidence-item { border:1px solid var(--line); border-radius:8px;
  padding:8px 10px; background:var(--bg); }
.evidence-item .sha { font-family:ui-monospace, SFMono-Regular, Menlo,
  Consolas, monospace; font-size:.78rem; }
.fields dt { font-weight:700; margin-top:.55em; }
.fields dd { margin:.15em 0 .35em 0; }
.radio-row { display:flex; align-items:center; gap:8px; margin:.3em 0; }
.candidate-missing { border:2px dashed var(--bad); }
.sanitize-audit { font-size:.85rem; color:var(--muted);
  border-top:1px solid var(--line); margin-top:20px; padding-top:8px; }
.text-version { font-size:.95rem; }
details { margin:.5em 0; }
summary { cursor:pointer; font-weight:600; }
"""


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _list_ul(items: list[str]) -> str:
    if not items:
        return "<p class=\"meta\">（无）</p>"
    return "<ul>" + "".join(f"<li>{_esc(x)}</li>" for x in items) + "</ul>"


def _page(title: str, digest: str, body: str,
          extra_meta: str = "") -> str:
    return (
        "<!doctype html>\n<html lang=\"zh-CN\">\n<head>\n"
        "<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<meta name=\"result-digest\" content=\"{_esc(digest)}\">\n"
        f"{extra_meta}\n"
        f"<title>{_esc(title)}</title>\n"
        f"<style>{_CSS}</style>\n"
        "</head>\n<body>\n<main>\n"
        f"{body}\n"
        "</main>\n</body>\n</html>\n"
    )


def _digest_header(digest: str, extra: str = "") -> str:
    return (
        "<header class=\"header\">\n"
        f"<div class=\"meta\">result_digest: <code id=\"result-digest\">{_esc(digest)}</code></div>\n"
        f"{extra}\n"
        "</header>"
    )


def _verdict_block(display: dict[str, Any]) -> str:
    label = display.get("label", "")
    text = display.get("verdict_text", "")
    qual = display.get("scope_qualifier", "")
    verdict_line = _esc(text)
    if qual and qual not in text:
        verdict_line = f"{verdict_line}（{_esc(qual)}）"
    if display.get("downgraded"):
        notice = _esc(display.get("notice") or "证据核验未通过")
        return (
            "<div class=\"verdict-block\">\n"
            f"<div><span class=\"badge bad\" data-verdict-status=\"downgraded\">{_esc(label)}</span></div>\n"
            f"<p class=\"notice\" id=\"evidence-notice\">{notice}</p>\n"
            f"<p>判定原文：{verdict_line}</p>\n"
            "</div>"
        )
    return (
        "<div class=\"verdict-block\">\n"
        f"<div><span class=\"badge ok\" data-verdict-status=\"ok\">{_esc(label)}</span></div>\n"
        f"<p>判定：{verdict_line}</p>\n"
        "</div>"
    )


def render_report(summary: "ResultSummary | dict[str, Any]",
                  report: EvidenceReport, *,
                  external: bool = False) -> str:
    """渲染离线本地报告 HTML（``external`` 只影响提示文案，脱敏走 sanitize）。"""
    s = (summary if isinstance(summary, ResultSummary)
         else ResultSummary.from_dict(summary))
    res = s.result
    if res is None:
        raise ValueError("结果摘要缺 result 对象")
    digest = s.result_digest
    display = verdict_display(s, report)
    checks = report.by_id()

    # ---- 第一屏 ----
    fs: list[str] = [
        "<section id=\"first-screen\" class=\"first-screen\">",
        f"<h1>{_esc(res.headline or '结果报告')}</h1>",
        f"<p class=\"scope-statement\">{_esc(res.scope_statement)}</p>",
        f"<p class=\"checks-line\">{_esc(res.checks_statement)}</p>",
        _verdict_block(display),
        f"<p class=\"history-note\">{_esc(res.history_note)}</p>",
        "<div class=\"card-grid\">",
        "<div class=\"card\"><h2>做了什么</h2>" + _list_ul(res.what_done)
        + "</div>",
        "<div class=\"card\"><h2>哪些没做 / 残余限制</h2>"
        + _list_ul(res.what_not_done) + "</div>",
        "<div class=\"card\"><h2>下一步</h2>" + _list_ul(res.what_next)
        + "</div>",
        "</div>",
        "</section>",
    ]

    # ---- 凭什么：证据与核验 ----
    ev_cards: list[str] = []
    for it in report.items:
        cls = "ok" if it.status == STATUS_VERIFIED else "bad"
        actual = it.actual_sha256 or "-"
        ev_cards.append(
            "<div class=\"evidence-item\" "
            f"data-evidence-id=\"{_esc(it.id)}\" "
            f"data-status=\"{_esc(it.status)}\">"
            f"<div><span class=\"badge {cls}\">{_esc(it.status)}</span> "
            f"<strong>{_esc(it.id)}</strong> · {_esc(it.label)}</div>"
            f"<div class=\"meta\">kind={_esc(it.kind)} · path=<code>{_esc(it.path)}</code></div>"
            f"<div class=\"meta sha\">expected={_esc(it.expected_sha256)}</div>"
            f"<div class=\"meta sha\">actual={_esc(actual)}</div>"
            + (f"<div class=\"meta\">detail={_esc(it.detail)}</div>"
               if it.detail else "")
            + "</div>")
    ev_map = {e.id: e for e in res.evidence}
    media_map = {m.id: m for m in res.media}
    merged: dict[str, Any] = {}
    merged.update(ev_map)
    merged.update(media_map)
    for it in report.items:
        src = merged.get(it.id)
        locator = getattr(src, "source_locator", "") if src else ""
        date = getattr(src, "date", "") if src else ""
        note = getattr(src, "note", "") if src else ""
        if locator or date or note:
            ev_cards.append(
                f"<div class=\"meta\" data-provenance-for=\"{_esc(it.id)}\">"
                f"来源定位：<code>{_esc(locator)}</code> · 日期：{_esc(date)}"
                + (f" · {_esc(note)}" if note else "") + "</div>")

    trust_section = [
        "<section id=\"why-trust\">",
        "<h2>凭什么（证据清单与逐件核验）</h2>",
    ]
    if display.get("downgraded"):
        trust_section.append(
            f"<p class=\"notice\" id=\"trust-notice\">{_esc(display.get('notice'))}</p>")
    trust_section.append("<div class=\"card-grid\">" + "".join(ev_cards)
                         + "</div>")
    trust_section.append("</section>")

    # ---- 媒体 ----
    media_blocks: list[str] = []
    for med in res.media:
        it = checks.get(med.id)
        status = it.status if it else STATUS_MISSING
        if status == STATUS_VERIFIED:
            media_blocks.append(
                f"<figure id=\"{_esc(med.anchor)}\" "
                f"data-media-id=\"{_esc(med.id)}\" "
                f"data-status=\"{_esc(status)}\">"
                f"<img loading=\"lazy\" src=\"{_esc(med.path)}\" "
                f"alt=\"{_esc(med.caption)}\">"
                f"<figcaption>"
                f"<div><span class=\"badge ok\">{_esc(status)}</span> "
                f"<strong>{_esc(med.caption)}</strong></div>"
                f"<div>{_esc(med.what_it_shows)}</div>"
                f"<div class=\"meta\">路径：<code>{_esc(med.path)}</code> · "
                f"sha256：<code>{_esc(med.sha256)}</code></div>"
                f"<div class=\"meta\">来源定位：<code>{_esc(med.source_locator)}</code> · "
                f"日期：{_esc(med.date)}</div>"
                f"</figcaption></figure>")
        else:
            media_blocks.append(
                f"<figure id=\"{_esc(med.anchor)}\" class=\"media-missing\" "
                f"data-media-id=\"{_esc(med.id)}\" "
                f"data-status=\"{_esc(status)}\">"
                f"<div class=\"missing-media\">"
                f"{_esc(status)}：媒体未通过核验，不作为正面证据"
                f"（{_esc(med.caption)}）</div>"
                f"<figcaption class=\"meta\">路径：<code>{_esc(med.path)}</code> · "
                f"sha256：<code>{_esc(med.sha256)}</code></figcaption>"
                f"</figure>")
    media_section = [
        "<section id=\"media\">",
        "<h2>实图与媒体（真实素材副本，不是示意图）</h2>",
        *media_blocks,
        "</section>",
    ]

    # ---- 边界 / 限制 / 失败与未知 ----
    bounds = [
        "<section id=\"limits\">",
        "<h2>边界与限制</h2>",
        _list_ul(res.boundaries),
        _list_ul(res.limitations),
    ]
    if res.failures:
        bounds.append("<h2>残余失败/已知限制</h2>")
        for f in res.failures:
            bounds.append(
                "<div class=\"card\">"
                f"<strong>{_esc(f.get('id', ''))} {_esc(f.get('title', ''))}</strong>"
                f"<div>{_esc(f.get('detail', ''))}</div>"
                f"<div class=\"meta\">状态：{_esc(f.get('status', ''))}</div>"
                "</div>")
    bounds.append("</section>")

    # ---- 复跑 ----
    rerun = res.rerun or {}
    rerun_lines: list[str] = []
    if rerun.get("entry"):
        rerun_lines.append(f"<p>入口：<code>{_esc(rerun['entry'])}</code></p>")
    cmds = rerun.get("commands") or []
    if cmds:
        rerun_lines.append("<pre>" + _esc("\n".join(map(str, cmds)))
                           + "</pre>")
    if rerun.get("note"):
        rerun_lines.append(f"<p class=\"meta\">{_esc(rerun['note'])}</p>")
    rerun_section = ["<section id=\"rerun\"><h2>复跑说明</h2>",
                     *(rerun_lines or ["<p class=\"meta\">（未提供）</p>"]),
                     "</section>"]

    # ---- 成本 ----
    cost_rows: list[str] = []
    for c in res.cost:
        cost_rows.append(
            "<div class=\"card\">"
            f"<strong>{_esc(c.get('item', ''))}</strong>："
            f"{_esc(c.get('value', ''))} "
            f"<span class=\"meta\">({_esc(c.get('status', ''))})</span>"
            + (f" <span class=\"meta\">{_esc(c.get('note', ''))}</span>"
               if c.get("note") else "")
            + "</div>")
    unknown_rows = ["<h2>未知项</h2>", _list_ul(res.unknowns)]
    cost_section = [
        "<section id=\"cost\">",
        "<h2>成本</h2>",
        *(cost_rows or ["<p class=\"meta\">（无）</p>"]),
        *unknown_rows,
        "</section>",
    ]

    # ---- 文字版 ----
    text_lines = [
        res.scope_statement, res.checks_statement,
        f"判定：{display.get('verdict_text', '')}"
        + (f"（{display.get('scope_qualifier', '')}）"
           if display.get("scope_qualifier")
           and display.get("scope_qualifier") not in display.get("verdict_text", "")
           else ""),
        f"状态：{display.get('label')}"
        + (f"；{display.get('notice')}" if display.get("notice") else ""),
        res.history_note,
        "做了什么：" + "；".join(res.what_done),
        "哪些没做：" + "；".join(res.what_not_done),
        "下一步：" + "；".join(res.what_next),
    ]
    text_version = (
        "<section id=\"text-version\"><h2>文字版</h2>"
        "<details open><summary>纯文字摘要</summary><pre class=\"text-version\">"
        + _esc("\n".join(x for x in text_lines if x))
        + "</pre></details></section>")

    # ---- 改进曲线（如有） ----
    improvements_section: list[str] = []
    if res.improvements:
        items_html: list[str] = []
        for row in res.improvements:
            parts: list[str] = []
            for k in sorted(row):
                v = row[k]
                if isinstance(v, (dict, list)):
                    v = json.dumps(v, ensure_ascii=False, sort_keys=True)
                parts.append(f"{k}: {v}")
            items_html.append("<li>" + _esc("；".join(parts)) + "</li>")
        improvements_section = [
            "<section id=\"improvements\"><h2>改进曲线</h2><ul>"
            + "".join(items_html) + "</ul></section>"]

    # ---- 实验版本 / 环境 / 候选摘要 ----
    version_block = (
        "<section id=\"version\"><h2>实验版本与环境</h2>"
        "<pre>" + _esc(json.dumps({
            "experiment_version": res.experiment_version,
            "environment": res.environment,
            "task_digest": res.task_digest,
        }, ensure_ascii=False, indent=2, sort_keys=True)) + "</pre></section>")

    cand_summary = (
        "<section id=\"candidates-summary\"><h2>打算留下什么（经验候选）</h2>"
        "<p>共 "
        f"{len(s.candidates)} 条候选，可单选；详见 <code>candidates.html</code>；"
        "默认私有、需逐项授权，本批不发送、不入库。</p>"
        "<ul>" + "".join(
            f"<li><strong>{_esc(c.id)}</strong> {_esc(c.title)}</li>"
            for c in s.candidates) + "</ul></section>")

    body = "\n".join([
        _digest_header(
            digest,
            f"<div class=\"meta\">版本：{_esc(s.schema)}"
            + (" · 外发脱敏版" if external else " · 本地离线报告")
            + "</div>"),
        *fs,
        *trust_section,
        text_version,
        *improvements_section,
        *media_section,
        *bounds,
        *rerun_section,
        *cost_section,
        version_block,
        cand_summary,
        "<!-- SANITIZE_AUDIT -->",
    ])
    return _page(f"{res.headline or '结果报告'} · SimPraxis 预览", digest,
                 body)


def _candidate_evidence_lines(c: Candidate, s: ResultSummary,
                              report: EvidenceReport) -> str:
    merged: dict[str, Any] = {}
    if s.result:
        merged.update({e.id: e for e in s.result.evidence})
        merged.update({m.id: m for m in s.result.media})
    by_id = report.by_id()
    rows: list[str] = []
    for eid in c.source_evidence:
        it = by_id.get(eid)
        status = it.status if it else STATUS_MISSING
        cls = "ok" if status == STATUS_VERIFIED else "bad"
        src = merged.get(eid)
        locator = getattr(src, "source_locator", "") if src else ""
        date = getattr(src, "date", "") if src else ""
        sha = getattr(src, "sha256", "") if src else ""
        label = getattr(src, "label", "") if src else ""
        if not label and src is not None:
            label = getattr(src, "caption", "")
        rows.append(
            "<div class=\"evidence-item\" "
            f"data-cand-evidence=\"{_esc(eid)}\" "
            f"data-status=\"{_esc(status)}\">"
            f"<span class=\"badge {cls}\">{_esc(status)}</span> "
            f"<code>{_esc(eid)}</code> {_esc(label)}"
            f"<div class=\"meta\">文件：<code>{_esc(locator)}</code> · "
            f"sha256：<code>{_esc(sha)}</code> · 日期：{_esc(date)}</div>"
            "</div>")
    if not rows:
        rows.append("<div class=\"notice\">缺证：未登记来源证据</div>")
    return "".join(rows)


def render_candidates(summary: "ResultSummary | dict[str, Any]",
                      report: EvidenceReport,
                      cand_checks: "list[CandidateCheck] | None" = None
                      ) -> str:
    """渲染经验候选清单页（可单选；本地预览，不发送、不入库）。"""
    s = (summary if isinstance(summary, ResultSummary)
         else ResultSummary.from_dict(summary))
    digest = s.result_digest
    checks = cand_checks if cand_checks is not None else check_candidates(
        s, report, report.root)
    chk_map = {c.id: c for c in checks}
    blocks: list[str] = []
    for c in s.candidates:
        cc = chk_map.get(c.id)
        status = cc.status if cc else STATUS_MISSING
        cls = "ok" if status == STATUS_VERIFIED else "bad"
        card_cls = "card candidate" + (
            " candidate-missing" if status != STATUS_VERIFIED else "")
        script_lines = []
        for sc in c.scripts:
            sp = str(sc.get("path", ""))
            sst = cc.script_statuses.get(sp, STATUS_MISSING) if cc else STATUS_MISSING
            scls = "ok" if sst == STATUS_VERIFIED else "bad"
            script_lines.append(
                "<li><code>" + _esc(sp) + "</code> "
                f"<span class=\"badge {scls}\">{_esc(sst)}</span> "
                f"<span class=\"meta\">sha256: {_esc(sc.get('sha256', ''))}"
                + (f" · {_esc(sc.get('note', ''))}" if sc.get("note") else "")
                + "</span></li>")
        scripts_html = ("<ul>" + "".join(script_lines) + "</ul>"
                        if script_lines else "<p class=\"meta\">（无脚本）</p>")
        rv = c.rights_visibility or {}
        blocks.append(
            f"<article class=\"{card_cls}\" id=\"cand-{_esc(c.id)}\" "
            f"data-candidate-id=\"{_esc(c.id)}\" "
            f"data-candidate-status=\"{_esc(status)}\">"
            "<div class=\"radio-row\">"
            f"<input type=\"radio\" name=\"candidate_select\" "
            f"id=\"select-{_esc(c.id)}\" value=\"{_esc(c.id)}\">"
            f"<label for=\"select-{_esc(c.id)}\"><strong>"
            f"{_esc(c.id)} · {_esc(c.title)}</strong></label> "
            f"<span class=\"badge {cls}\">{_esc(status)}</span>"
            "</div>"
            + (f"<p class=\"notice\">{_esc(cc.detail)}</p>"
               if cc and cc.detail else "")
            + "<dl class=\"fields\">"
            f"<dt>问题</dt><dd>{_esc(c.problem)}</dd>"
            f"<dt>做法</dt><dd>{_esc(c.approach)}</dd>"
            f"<dt>适用条件</dt><dd>{_esc(c.applicable_conditions)}</dd>"
            f"<dt>失败尝试</dt><dd>{_esc(c.failed_attempts)}</dd>"
            f"<dt>局限</dt><dd>{_esc(c.limitations)}</dd>"
            "<dt>证据（文件+哈希+日期）</dt><dd>"
            + _candidate_evidence_lines(c, s, report) + "</dd>"
            f"<dt>脚本清单</dt><dd>{scripts_html}</dd>"
            f"<dt>拟入库范围 / 权利与可见范围</dt><dd>"
            f"权利：{_esc(rv.get('rights', '私有'))} · "
            f"可见范围：{_esc(rv.get('visibility', '需逐项授权'))} · "
            f"拟入库范围：{_esc(rv.get('scope', '未授权（需逐项选择）'))}</dd>"
            "</dl>"
            f"<div class=\"meta\">候选版本摘要：<code>"
            f"{_esc(c.candidate_version_digest)}</code></div>"
            "</article>")

    body = "\n".join([
        _digest_header(
            digest,
            "<div class=\"meta\">经验候选清单 · 可单选 · 本地预览</div>"),
        "<section id=\"candidates\">",
        "<h1>经验候选清单（可单选，逐条溯源）</h1>",
        "<p class=\"meta\">本地预览页：仅展示，不发送飞书、不入库（不写知识库）。"
        "默认私有，需逐项授权；候选版本摘要为本条候选正文字段的 "
        "sha256。</p>",
        "<form id=\"candidate-select-form\" onsubmit=\"return false;\">"
        + "\n".join(blocks) + "</form>",
        "</section>",
    ])
    return _page("经验候选清单 · SimPraxis 预览", digest, body)


def build_card_payload(summary: "ResultSummary | dict[str, Any]",
                       report: EvidenceReport) -> dict[str, Any]:
    """飞书卡片 schema 2.0 字段结构的本地预览载荷（无发送按钮、不发送）。"""
    s = (summary if isinstance(summary, ResultSummary)
         else ResultSummary.from_dict(summary))
    res = s.result
    if res is None:
        raise ValueError("结果摘要缺 result 对象")
    digest = s.result_digest
    display = verdict_display(s, report)
    checks = report.by_id()
    elements: list[dict[str, Any]] = []
    elements.append({"tag": "div", "text": {"tag": "lark_md",
        "content": f"**result_digest**：`{digest}`\n{res.history_note}"}})
    verdict_line = display.get("verdict_text", "")
    if display.get("scope_qualifier") and display["scope_qualifier"] not in verdict_line:
        verdict_line += f"（{display['scope_qualifier']}）"
    md = (f"**{res.scope_statement}**\n\n"
          f"- 约定检查：{res.checks_statement}\n"
          f"- 判定：{verdict_line}\n"
          f"- 状态：{display.get('label')}")
    if display.get("notice"):
        md += f"\n- 核验提示：{display['notice']}"
    elements.append({"tag": "div", "text": {"tag": "lark_md",
                                            "content": md}})
    for med in res.media:
        it = checks.get(med.id)
        status = it.status if it else STATUS_MISSING
        if status == STATUS_VERIFIED:
            elements.append({
                "tag": "img",
                "img_key": med.path,
                "alt": {"tag": "plain_text", "content": med.caption},
            })
            elements.append({"tag": "div", "text": {
                "tag": "lark_md",
                "content": f"_{med.caption}：{med.what_it_shows}_"}})
        else:
            elements.append({"tag": "div", "text": {
                "tag": "lark_md",
                "content": f"**{status}**：{med.caption}（媒体未通过核验）"}})
    limits = "；".join(res.what_not_done[:4]) or "（见报告）"
    elements.append({"tag": "div", "text": {
        "tag": "lark_md",
        "content": f"**残余限制**：{limits}\n**下一步**："
                   + "；".join(res.what_next[:3])}})
    elements.append({"tag": "div", "text": {
        "tag": "lark_md",
        "content": "**经验候选**：" + "、".join(
            f"{c.id} {c.title}" for c in s.candidates)
        + "\n本地预览：不发送、不入库；默认私有，需逐项授权。"}})
    return {
        "schema": "2.0",
        "config": {"update_multi": True, "wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text",
                      "content": f"【SimPraxis】结果预览：{res.headline}"},
            "template": "blue" if not display.get("downgraded") else "red",
        },
        "body": {"elements": elements},
        "result_digest": digest,
        "preview_only": True,
        "not_sent": True,
    }


def render_card_preview(summary: "ResultSummary | dict[str, Any]",
                        report: EvidenceReport) -> tuple[str, dict[str, Any]]:
    """渲染本地卡片预览 HTML 与 JSON 载荷（不调用飞书 client）。"""
    s = (summary if isinstance(summary, ResultSummary)
         else ResultSummary.from_dict(summary))
    payload = build_card_payload(s, report)
    digest = s.result_digest
    res = s.result
    display = verdict_display(s, report)
    checks = report.by_id()
    blocks: list[str] = [
        "<section id=\"card-preview\">",
        "<h1>飞书卡片预览（本地，schema 2.0）</h1>",
        "<p class=\"meta\">本页仅本地渲染仿飞书卡片 2.0 字段结构，"
        "<strong>不调用 client、不发送消息</strong>，不含直接推送按钮。</p>",
        "<div class=\"card\">",
        f"<h2>【SimPraxis】结果预览：{_esc(res.headline)}</h2>",
        f"<p class=\"scope-statement\">{_esc(res.scope_statement)}</p>",
        f"<p class=\"checks-line\">{_esc(res.checks_statement)}</p>",
        _verdict_block(display),
        f"<p class=\"history-note\">{_esc(res.history_note)}</p>",
    ]
    for med in res.media:
        it = checks.get(med.id)
        status = it.status if it else STATUS_MISSING
        if status == STATUS_VERIFIED:
            blocks.append(
                f"<figure data-media-id=\"{_esc(med.id)}\" "
                f"data-status=\"{_esc(status)}\">"
                f"<img loading=\"lazy\" src=\"{_esc(med.path)}\" "
                f"alt=\"{_esc(med.caption)}\">"
                f"<figcaption><span class=\"badge ok\">{_esc(status)}</span> "
                f"{_esc(med.caption)}：{_esc(med.what_it_shows)}</figcaption>"
                "</figure>")
        else:
            blocks.append(
                f"<div class=\"missing-media\" data-media-id=\"{_esc(med.id)}\" "
                f"data-status=\"{_esc(status)}\">{_esc(status)}："
                f"{_esc(med.caption)}（媒体未通过核验）</div>")
    blocks.append("<h3>残余限制</h3>" + _list_ul(res.what_not_done[:4]))
    blocks.append("<h3>下一步</h3>" + _list_ul(res.what_next))
    blocks.append(
        "<h3>经验候选</h3><ul>" + "".join(
            f"<li>{_esc(c.id)} · {_esc(c.title)}</li>"
            for c in s.candidates) + "</ul>")
    blocks.append("</div>")
    blocks.append(
        "<details open><summary>卡片 JSON 载荷（schema 2.0 字段结构）</summary>"
        "<pre>" + _esc(json.dumps(payload, ensure_ascii=False, indent=2))
        + "</pre></details>")
    blocks.append("</section>")
    body = "\n".join([
        _digest_header(digest,
                       "<div class=\"meta\">飞书卡片预览（本地）</div>"),
        *blocks,
    ])
    html_text = _page("飞书卡片预览 · SimPraxis", digest, body)
    return html_text, payload


def render_all(summary_path: "str | Path", out_dir: "str | Path", *,
               root: "str | Path | None" = None,
               extra_terms: tuple[str, ...] = ()
               ) -> dict[str, Any]:
    """从一份结果摘要 JSON 渲染全部产物到 ``out_dir``。

    产物：``report.html``、``report_external.html``、``card_preview.html``、
    ``card_preview.json``、``candidates.html``、``evidence_check.json``。
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    summary = load_summary(summary_path)
    check_root = Path(root) if root is not None else out
    report = verify_summary(summary, check_root)
    cand_checks = check_candidates(summary, report, check_root)

    report_html = render_report(summary, report)
    external_html, sanitized_n = sanitize_html(
        report_html, extra_terms=extra_terms)
    card_html, card_payload = render_card_preview(summary, report)
    candidates_html = render_candidates(summary, report, cand_checks)

    outputs = {
        "report.html": report_html,
        "report_external.html": external_html,
        "card_preview.html": card_html,
        "candidates.html": candidates_html,
    }
    for name, text in outputs.items():
        p = out / name
        p.write_text(text, encoding="utf-8")
        try:
            p.chmod(0o600)
        except OSError:
            pass
    card_json = out / "card_preview.json"
    card_json.write_text(json.dumps(card_payload, ensure_ascii=False,
                                    indent=2, sort_keys=True) + "\n",
                         encoding="utf-8")
    try:
        card_json.chmod(0o600)
    except OSError:
        pass
    display = verdict_display(summary, report)
    check_doc = {
        "schema": "simpraxis.product.evidence_check.v1",
        "result_digest": summary.result_digest,
        "evidence": report.to_dict(),
        "verdict_display": display,
        "candidates": [c.to_dict() for c in cand_checks],
        "sanitized_count": sanitized_n,
    }
    ec = out / "evidence_check.json"
    ec.write_text(json.dumps(check_doc, ensure_ascii=False, indent=2,
                             sort_keys=True) + "\n", encoding="utf-8")
    try:
        ec.chmod(0o600)
    except OSError:
        pass
    return {
        "out_dir": str(out),
        "result_digest": summary.result_digest,
        "evidence_ok": report.ok,
        "downgraded": report.downgraded,
        "missing_ids": report.missing_ids,
        "mismatch_ids": report.mismatch_ids,
        "candidates": [c.to_dict() for c in cand_checks],
        "sanitized_count": sanitized_n,
        "files": sorted(list(outputs) + ["card_preview.json",
                                         "evidence_check.json"]),
        "verdict_display": display,
    }


def main(argv: "list[str] | None" = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m orchestrator.product.report_render",
        description="从结果摘要 JSON 渲染离线报告/卡片预览/候选页")
    p.add_argument("--summary", required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--root", default=None,
                   help="证据核验根（默认 out-dir）")
    p.add_argument("--extra-term", action="append", default=[],
                   help="外发版额外脱敏词（可重复）")
    ns = p.parse_args(argv)
    res = render_all(ns.summary, ns.out_dir, root=ns.root,
                     extra_terms=tuple(ns.extra_term))
    json.dump(res, sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0 if res["evidence_ok"] else 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
