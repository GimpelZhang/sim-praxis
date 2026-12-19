"""外发版脱敏：剥离主机路径、/mnt 绝对路径、凭据名、隐藏材料与未授权数据。

T1.2：由本地报告生成 ``report_external.html``；剥离项只留审计行
「已脱敏 N 处」，**不含原文**。默认规则：

* 主机绝对路径：``/home/...``、``/mnt/...``、``/root/...``、``/tmp/...``、
  ``/opt/...``、``/var/...``、``/etc/...``、``/srv/...``、``/data/...``、
  ``~/...``、Windows 盘符路径；
* 凭据名：``ANTHROPIC_*``、``FEISHU_*``、``HF_TOKEN``、``GITHUB_TOKEN``、
  ``NGC_API_KEY``、``ARK_API_KEY``、``OPENAI_API_KEY``、``AUTH_TOKEN``、
  ``APP_SECRET``；
* 隐藏材料 / 未授权数据：默认 ``hidden/``、``hidden_material``、``secret.txt``
  字面量 + 调用方 ``extra_terms``（如主机用户名、内部端点等）。

本模块纯函数，不读写旧目录/旧账、不联网。
"""
from __future__ import annotations

import re
from typing import Iterable, Sequence

PLACEHOLDER = "[已脱敏]"
AUDIT_MARKER = "<!-- SANITIZE_AUDIT -->"

_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?<![\w:/])/(?:home|mnt|root|tmp|opt|var|etc|srv|data|Users)"
        r"/[^\s\"'<>()\[\]{}，。；、]*"),
    re.compile(r"~/[^\s\"'<>()\[\]{}，。；、]*"),
    re.compile(r"[A-Za-z]:\\[^\s\"'<>()]*"),
)

_CREDENTIAL_RE = re.compile(
    r"\b(?:ANTHROPIC_[A-Z0-9_]+|FEISHU_[A-Z0-9_]+|HF_TOKEN|GITHUB_TOKEN|"
    r"NGC_API_KEY|ARK_API_KEY|OPENAI_API_KEY|AUTH_TOKEN|APP_SECRET)\b")

DEFAULT_DENY_TERMS: tuple[str, ...] = (
    "hidden/", "hidden_material", "secret.txt")


def _term_pattern(term: str) -> re.Pattern[str]:
    return re.compile(re.escape(term))


def sanitize_text(text: str, *,
                  extra_terms: Sequence[str] = (),
                  include_default_terms: bool = True
                  ) -> tuple[str, int]:
    """剥离敏感内容；返回 (脱敏后文本, 剥离处数)。

    每处命中替换为 ``[已脱敏]`` 并计数 1；不保留原文、不输出对照表。
    """
    if not isinstance(text, str):
        raise TypeError("sanitize_text 的 text 必须是字符串")
    count = 0

    def _sub(_m: "re.Match[str]") -> str:
        nonlocal count
        count += 1
        return PLACEHOLDER

    out = text
    for pat in _PATH_PATTERNS:
        out = pat.sub(_sub, out)
    out = _CREDENTIAL_RE.sub(_sub, out)
    terms: list[str] = []
    if include_default_terms:
        terms.extend(DEFAULT_DENY_TERMS)
    terms.extend(str(t) for t in extra_terms if str(t))
    for term in terms:
        out = _term_pattern(term).sub(_sub, out)
    return out, count


def sanitize_html(html_text: str, *,
                  extra_terms: Sequence[str] = (),
                  include_default_terms: bool = True,
                  audit_marker: str | None = AUDIT_MARKER) -> tuple[str, int]:
    """脱敏 HTML 并插入审计行「已脱敏 N 处」（不含原文）。"""
    out, n = sanitize_text(
        html_text, extra_terms=extra_terms,
        include_default_terms=include_default_terms)
    audit = f'<p class="sanitize-audit">已脱敏 {n} 处</p>'
    if audit_marker and audit_marker in out:
        out = out.replace(audit_marker, audit, 1)
    elif "</body>" in out:
        out = out.replace("</body>", audit + "\n</body>", 1)
    else:
        out = out + "\n" + audit
    return out, n


def write_external_report(html_text: str, out_path: "str",
                          *, extra_terms: Iterable[str] = ()
                          ) -> tuple[str, int]:
    """写外发版 HTML 文件（0600）；返回 (路径, 脱敏处数)。"""
    from pathlib import Path
    sanitized, n = sanitize_html(html_text, extra_terms=tuple(extra_terms))
    p = Path(out_path)
    p.write_text(sanitized, encoding="utf-8")
    try:
        p.chmod(0o600)
    except OSError:
        pass
    return str(p), n
