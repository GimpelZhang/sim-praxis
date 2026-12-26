"""从 live_result 渲染离线 report.html（仅本地零外发；不外发/卡片预览/候选页）。"""
from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.product.evidence_check import (
    STATUS_VERIFIED, check_candidates, verdict_display, verify_live_result)
from orchestrator.product.sanitize import sanitize_html

_CSS = """
:root{color-scheme:light dark;--fg:#1a1a1a;--bg:#fff;--muted:#5a5a5a;
--card:#f6f6f6;--line:#d8d8d8;--ok:#177245;--bad:#b3261e;--warn:#8a5a00;}
@media (prefers-color-scheme:dark){:root{--fg:#eee;--bg:#141414;
--muted:#b0b0b0;--card:#1e1e1e;--line:#3a3a3a;--ok:#6fcf97;--bad:#ff8a80;
--warn:#ffd166;}}
html,body{margin:0;padding:0;max-width:100%;overflow-x:hidden}
body{font-family:-apple-system,BlinkMacSystemFont,"Noto Sans CJK SC",
"Microsoft YaHei",sans-serif;color:var(--fg);background:var(--bg);
line-height:1.65;padding:16px;font-size:16px;word-break:break-word;
overflow-wrap:anywhere}
main{max-width:960px;margin:0 auto}
img{max-width:100%;height:auto;display:block;border-radius:6px}
.meta{font-size:.85rem;color:var(--muted)}
.card,.first-screen{border:1px solid var(--line);border-radius:10px;
padding:12px 14px;margin:12px 0;background:var(--card)}
.qualification{font-weight:700;border-left:4px solid var(--ok);
padding-left:10px}
.badge{display:inline-block;padding:2px 8px;border-radius:999px;
font-size:.82rem;font-weight:600;border:1px solid currentColor}
.badge.ok{color:var(--ok)}.badge.bad,.notice,.missing-media{color:var(--bad)}
.missing-media{border:1px dashed var(--bad);border-radius:8px;
padding:12px;margin:8px 0;font-weight:600}
figure{margin:14px 0}figcaption{font-size:.9rem;color:var(--muted)}
table{border-collapse:collapse;max-width:100%}td,th{border:1px solid
var(--line);padding:4px 8px;word-break:break-word}
.sanitize-audit{font-size:.85rem;color:var(--muted);margin-top:20px}
"""


def _esc(v: Any) -> str:
    return html.escape(str(v), quote=True)


def live_result_digest(doc: Mapping[str, Any]) -> str:
    raw = json.dumps(dict(doc), ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _ul(items: Any) -> str:
    vals = [str(x) for x in (items or [])]
    return "<ul>" + "".join(f"<li>{_esc(x)}</li>" for x in vals) + "</ul>" \
        if vals else "<p class=\"meta\">（无）</p>"


def _page(title: str, digest: str, body: str) -> str:
    return (
        "<!doctype html>\n<html lang=\"zh-CN\">\n<head>\n"
        "<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<meta name=\"result-digest\" content=\"{_esc(digest)}\">\n"
        f"<title>{_esc(title)}</title>\n<style>{_CSS}</style>\n"
        f"</head>\n<body>\n<main>\n{body}\n</main>\n</body>\n</html>\n")


def render_report(doc: Mapping[str, Any], report: Any, *,
                  external: bool = False) -> str:
    """渲染离线报告：第一屏/限定语/证据三态/汇总/主张/候选。"""
    digest = live_result_digest(doc)
    display = verdict_display(doc, report)
    qual = str(doc.get("qualification") or "")
    label = str(display.get("label") or "")
    badge_cls = "ok" if not report.downgraded else "bad"
    parts: list[str] = [
        "<section id=\"first-screen\" class=\"first-screen\">",
        f"<h1>{_esc(doc.get('headline') or doc.get('answer') or '结果报告')}</h1>",
        f"<p class=\"qualification\" id=\"qualification\">{_esc(qual)}</p>",
        f"<p><span class=\"badge {badge_cls}\" data-verdict-status="
        f"\"{'ok' if not report.downgraded else 'downgraded'}\">"
        f"{_esc(label)}</span></p>",
    ]
    if report.downgraded:
        parts.append(f"<p class=\"notice\">{_esc(report.notice())}</p>")
    parts += [
        f"<p class=\"checks-line\">证据核验：已核 {len(report.verified_ids)}"
        f" / 缺证 {len(report.missing_ids)} / 摘要不符 "
        f"{len(report.mismatch_ids)}</p>",
        f"<p><b>结论</b>：{_esc(doc.get('answer', ''))}</p>",
    ]
    _scope = doc.get("evidence_scope") if isinstance(
        doc.get("evidence_scope"), Mapping) else None
    if _scope:
        _v = ", ".join(str(x) for x in _scope.get(
            "host_rerun_verified") or []) or "（无）"
        parts.append(
            "<div class=\"card\"><h2>证据范围</h2>"
            f"<p>宿主复跑已核实（{_esc(_scope.get('host_rerun_label', '已核实'))}）："
            f"{_esc(_v)}；求解方自跑公开场景（"
            f"{_esc(_scope.get('solver_self_run_label', '求解方自测'))}）："
            "未经宿主工具复跑核实"
            + (f"；{_esc(_scope.get('tool_proof_note'))}"
               if _scope.get("tool_proof_note") else "")
            + "</p></div>")
    parts += [
        "<div class=\"card\"><h2>残余限制</h2>" + _ul(doc.get("limits"))
        + "</div>",
        "<div class=\"card\"><h2>未知项</h2>" + _ul(doc.get("unknowns"))
        + "</div>",
        f"<div class=\"card\"><h2>下一步 / 复跑入口</h2>"
        f"<p><code>{_esc(doc.get('rerun_entry', ''))}</code></p></div>",
    ]
    agg = doc.get("aggregate_summary") if isinstance(
        doc.get("aggregate_summary"), Mapping) else {}
    if agg:
        rows = "".join(
            f"<tr><td>{_esc(c.get('key'))}</td><td>{_esc(c.get('n'))}</td>"
            f"<td>{_esc(c.get('denominator'))}</td>"
            f"<td>{_esc(c.get('n_success'))}</td></tr>"
            for c in (agg.get("conditions") or []) if isinstance(c, Mapping))
        parts.append(
            "<div class=\"card\"><h2>回合与分母（宿主汇总）</h2>"
            f"<p>主回合总数 {_esc(agg.get('n_episodes_total'))}；分母 "
            f"{_esc((agg.get('denominators') or {}).get('overall_main'))}</p>"
            "<table><tr><th>条件</th><th>n</th><th>分母</th><th>成功</th>"
            f"</tr>{rows}</table></div>")
    claims = [c for c in (doc.get("claims") or []) if isinstance(c, Mapping)]
    if claims:
        rows = []
        for c in claims:
            eff = c.get("effective") or {}
            comps = ", ".join(
                f"{x.get('name')}:{x.get('origin')}"
                for x in (eff.get("components") or [])
                if isinstance(x, Mapping))
            rows.append(
                f"<tr><td>{_esc(c.get('id'))}</td>"
                f"<td>{_esc(c.get('statement'))}</td>"
                f"<td>{_esc(c.get('proof_goal'))}</td>"
                f"<td>{_esc(eff.get('comparison'))}</td>"
                f"<td>{_esc(comps)}</td></tr>")
        parts.append(
            "<div class=\"card\"><h2>主张与对照条件（设计声明+求解者降级）</h2>"
            "<table><tr><th>id</th><th>主张</th><th>proof_goal</th>"
            "<th>有效对照</th><th>有效组件</th></tr>"
            + "".join(rows) + "</table></div>")
    media_by_id = {}
    for m in doc.get("media") or []:
        if isinstance(m, Mapping):
            iid = str(m.get("id") or m.get("source_rel") or "")
            if iid:
                media_by_id[iid] = m
    ev_parts = ["<section class=\"card\"><h2>证据核验</h2>"]
    for it in report.items:
        if it.status == STATUS_VERIFIED:
            src = it.path if it.path.startswith("http") else "../" + it.path
            ev_parts.append(
                f"<figure><img loading=\"lazy\" src=\"{_esc(src)}\" "
                f"alt=\"{_esc(it.label)}\"><figcaption>{_esc(it.id)}："
                f"{_esc(it.status)}（sha256 {_esc(it.actual_sha256)}）"
                f"</figcaption></figure>")
        else:
            ev_parts.append(
                f"<div class=\"missing-media\" data-status=\"{_esc(it.status)}\">"
                f"{_esc(it.id)}：{_esc(it.status)} — {_esc(it.detail)}；"
                "不作为正面证据</div>")
    ev_parts.append("</section>")
    parts.append("".join(ev_parts))
    sel = doc.get("stack_selection")
    if isinstance(sel, Mapping):
        parts.append(
            "<section class=\"card\"><h2>开源被测栈选择</h2>"
            f"<p>名称：{_esc(sel.get('name', ''))}；来源：{_esc(sel.get('source', ''))}；"
            f"提交：{_esc(sel.get('commit', ''))}；版本：{_esc(sel.get('version', ''))}；"
            f"许可证：{_esc(sel.get('license', ''))}；理由：{_esc(sel.get('reason', ''))}</p>"
            "</section>")
    cand_checks = check_candidates(doc, report)
    if cand_checks:
        rows = []
        for cc in cand_checks:
            cand = next((c for c in (doc.get("candidates") or [])
                         if isinstance(c, Mapping) and
                         str(c.get("id")) == cc.id), {})
            rows.append(
                f"<tr><td>{_esc(cc.id)}</td><td>{_esc(cc.title)}</td>"
                f"<td>{_esc(cc.status)}</td>"
                f"<td>{_esc(cand.get('qualification', ''))}</td></tr>")
        parts.append(
            "<section class=\"card\"><h2>候选资产</h2><table>"
            "<tr><th>id</th><th>标题</th><th>证据状态</th><th>限定语</th></tr>"
            + "".join(rows) + "</table></section>")
    parts.append(
        f"<p class=\"meta\">result_digest: {_esc(digest)} · "
        f"schema: {_esc(doc.get('schema', ''))} · "
        f"{'外发版' if external else '本地版'}</p>")
    body = f"<div class=\"meta\">SimPraxis 结果报告</div>\n" + "\n".join(parts)
    return _page(f"SimPraxis 结果报告：{doc.get('task_id', '')}", digest, body)


def write_report(doc: Mapping[str, Any], *, task_dir: "str | Path",
                 out_path: "str | Path",
                 extra_terms: tuple[str, ...] = (),
                 file_writer: "Callable[[Path, str], None] | None" = None
                 ) -> dict[str, Any]:
    """写 report.html（及外发脱敏版 report_external.html）；返回核验/路径信息。

    ``file_writer`` 若提供则逐文件经其写入（W5：live_service 传入带代次
    fencing 的 writer，每个文件写入前独立校验 generation）。
    """
    root = Path(task_dir)
    out = Path(out_path)
    report = verify_live_result(doc, root)
    local = render_report(doc, report)
    external, sanitized_n = sanitize_html(local, extra_terms=extra_terms)
    out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _emit(path: Path, text: str) -> None:
        if file_writer is not None:
            file_writer(path, text)
            return
        path.write_text(text, encoding="utf-8")
        try:
            path.chmod(0o600)
        except OSError:
            pass

    _emit(out, local)
    ext_path = out.with_name("report_external.html")
    _emit(ext_path, external)
    cands = check_candidates(doc, report)
    return {"report_path": str(out), "external_path": str(ext_path),
            "result_digest": live_result_digest(doc), "evidence_ok": report.ok,
            "downgraded": report.downgraded,
            "missing_ids": report.missing_ids,
            "mismatch_ids": report.mismatch_ids,
            "sanitized_count": sanitized_n,
            "candidates": [c.to_dict() for c in cands]}
