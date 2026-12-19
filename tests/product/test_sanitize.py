"""外发脱敏测试：主机路径、/mnt、凭据名、隐藏材料与审计行。"""
from __future__ import annotations

from orchestrator.product.sanitize import (
    AUDIT_MARKER, PLACEHOLDER, sanitize_html, sanitize_text,
    write_external_report)


def test_sanitize_text_strips_host_paths_and_credentials():
    text = ("见 /home/vipuser/sim-praxis/x.py 与 /mnt/artifacts/simpraxis/q34c/"
            "closeout/REPORT.md；凭据 ANTHROPIC_AUTH_TOKEN、FEISHU_APP_SECRET "
            "与 GITHUB_TOKEN；相对路径 media/pic.png 保留。")
    out, n = sanitize_text(text)
    assert out.count(PLACEHOLDER) >= 4
    assert n >= 4
    for bad in ("/home/vipuser", "/mnt/artifacts", "ANTHROPIC_AUTH_TOKEN",
                "FEISHU_APP_SECRET", "GITHUB_TOKEN"):
        assert bad not in out
    assert "media/pic.png" in out


def test_sanitize_text_extra_terms_and_hidden_defaults():
    text = "主机 vipuser 访问 hidden/secret.txt 与 tokenhub 端点"
    out, n = sanitize_text(text, extra_terms=("vipuser", "tokenhub"))
    assert "vipuser" not in out and "tokenhub" not in out
    assert "hidden/" not in out and "secret.txt" not in out
    assert n == 4
    assert out.count(PLACEHOLDER) == 4


def test_sanitize_text_tilde_and_windows_paths():
    text = "~/sim-praxis/x 和 C:\\Users\\me\\file.txt"
    out, n = sanitize_text(text)
    assert "~/sim-praxis" not in out
    assert "C:\\Users" not in out
    assert n == 2


def test_sanitize_html_audit_line_without_originals():
    html_text = (
        "<html><body><p>/mnt/artifacts/secret/file.bin</p>"
        "<p>ANTHROPIC_AUTH_TOKEN</p>" + AUDIT_MARKER + "</body></html>")
    out, n = sanitize_html(html_text)
    assert n == 2
    assert "已脱敏 2 处" in out
    assert "/mnt/artifacts/secret" not in out
    assert "ANTHROPIC_AUTH_TOKEN" not in out
    assert AUDIT_MARKER not in out


def test_sanitize_html_without_marker_appends_audit():
    out, n = sanitize_html("<html><body>/home/u/x</body></html>")
    assert n == 1
    assert "已脱敏 1 处" in out
    assert out.index("已脱敏") < out.index("</body>")


def test_write_external_report(tmp_path):
    src = "<html><body>/mnt/x 和 btn</body>" + AUDIT_MARKER + "</html>"
    dst = tmp_path / "external.html"
    path, n = write_external_report(src, str(dst), extra_terms=("btn",))
    assert path == str(dst) and n == 2
    content = dst.read_text(encoding="utf-8")
    assert "已脱敏 2 处" in content
    assert "/mnt/x" not in content and "btn" not in content
