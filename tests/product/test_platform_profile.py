"""1.1 C 批平台配置卷挂载离线测试（不触网/不起真实容器/不写活库）。"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from orchestrator.product import live_session as LX
from orchestrator.product import session_launch as SL
from orchestrator.product.errors import ProductError
from orchestrator.product.platform_profile import (
    CACHE_MANIFEST_SCHEMA, PROFILE_SCHEMA, prepare_platform_runtime)


def _fixture(tmp_path: Path, *, tamper: str | None = None):
    cache = tmp_path / "cache"
    (cache / "physx").mkdir(parents=True)
    f = cache / "physx" / "libPhysXGpu_64.so"
    data = b"FAKE_PHYSX_LIBRARY_FIXTURE"
    f.write_bytes(data)
    import hashlib
    man = {
        "schema": CACHE_MANIFEST_SCHEMA,
        "files": [{"relpath": "physx/libPhysXGpu_64.so",
                   "bytes": len(data),
                   "sha256": hashlib.sha256(data).hexdigest()}]}
    mp = tmp_path / "manifest.json"
    mp.write_text(json.dumps(man), encoding="utf-8")
    prof = {
        "schema": PROFILE_SCHEMA, "profile_id": "fixture_platform",
        "image": "fixture/image:1",
        "readonly_mounts": [{"source": str(cache),
                             "target": "/home/runner/.sapien",
                             "manifest": str(mp)}],
        "writable_mounts": [{"key": "home", "target": "/home/runner"}],
        "env": {"HOME": "/home/runner",
                "XDG_CACHE_HOME": "/home/runner/.cache"}}
    pp = tmp_path / "profile.json"
    pp.write_text(json.dumps(prof), encoding="utf-8")
    if tamper == "delete":
        f.unlink()
    elif tamper == "sha":
        f.write_bytes(b"TAMPERED")
    return pp, cache


def test_platform_profile_prepares_ro_cache_and_writable_home(tmp_path):
    pp, cache = _fixture(tmp_path)
    rt = prepare_platform_runtime(
        pp, writable_root=tmp_path / "wr", expected_image="fixture/image:1")
    assert rt.profile_id == "fixture_platform"
    home = tmp_path / "wr" / "home"
    assert home.is_dir() and stat.S_IMODE(home.stat().st_mode) == 0o700
    assert f"{home.resolve()}:/home/runner:rw" in rt.volumes
    assert f"{cache.resolve()}:/home/runner/.sapien:ro" in rt.volumes
    assert rt.volumes.index(
        f"{home.resolve()}:/home/runner:rw") < rt.volumes.index(
        f"{cache.resolve()}:/home/runner/.sapien:ro")
    assert rt.env["HOME"] == "/home/runner"
    assert rt.readonly_verified[0]["files"][0]["sha256"]


def test_platform_profile_missing_or_tampered_cache_blocks(tmp_path):
    pp, _ = _fixture(tmp_path / "a", tamper="delete")
    with pytest.raises(ProductError) as ei:
        prepare_platform_runtime(pp, writable_root=tmp_path / "w1")
    assert ei.value.code == "PLATFORM_CACHE_MISSING"
    pp2, _ = _fixture(tmp_path / "b", tamper="sha")
    with pytest.raises(ProductError) as ei2:
        prepare_platform_runtime(pp2, writable_root=tmp_path / "w2")
    assert ei2.value.code == "PLATFORM_CACHE_SHA_MISMATCH"
    pp3, _ = _fixture(tmp_path / "c")
    with pytest.raises(ProductError) as ei3:
        prepare_platform_runtime(
            pp3, writable_root=tmp_path / "w3",
            expected_image="other/image")
    assert ei3.value.code == "PLATFORM_PROFILE_IMAGE_MISMATCH"


def test_verifier_container_includes_platform_mounts_and_blocks_missing(
        tmp_path, monkeypatch):
    pp, cache = _fixture(tmp_path)
    vd = tmp_path / "verifier"
    vd.mkdir()
    (vd / "verify.py").write_text("print('{}')\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("x", encoding="utf-8")
    captured = {}

    class _R:
        returncode = 0
        stdout = '{"accepted": true, "verdict": "success", "checks": []}\n'
        stderr = ""

    def fake_run(argv, **kw):
        captured["argv"] = argv
        return _R()

    monkeypatch.setattr(LX.subprocess, "run", fake_run)
    rep = LX.run_verifier_container(
        verifier_dir=vd, workspace_dir=ws, hidden_inputs=None,
        image="fixture/image:1", platform_profile=str(pp))
    assert rep["accepted"] is True
    s = " ".join(captured["argv"])
    assert "--read-only" in captured["argv"]
    assert ":/home/runner:rw" in s
    assert f"{cache.resolve()}:/home/runner/.sapien:ro" in s
    assert "HOME=/home/runner" in s
    assert "XDG_CACHE_HOME=/home/runner/.cache" in s
    # 清单文件被删 → 阻塞，不跑容器/不静默通过
    (cache / "physx" / "libPhysXGpu_64.so").unlink()
    monkeypatch.setattr(LX.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("must not run docker")))
    with pytest.raises(ProductError) as ei:
        LX.run_verifier_container(
            verifier_dir=vd, workspace_dir=ws, hidden_inputs=None,
            image="fixture/image:1", platform_profile=str(pp))
    assert ei.value.code == "PLATFORM_CACHE_MISSING"


def test_run_live_session_passes_platform_volumes_and_env(
        tmp_path, monkeypatch):
    pp, cache = _fixture(tmp_path)
    monkeypatch.setenv("ANTHROPIC_MODEL", "fixture-model")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://provider.invalid")
    monkeypatch.setattr(LX, "_creds", lambda: ("fixture-token", "bearer"))
    monkeypatch.setattr(LX, "ensure_internal_network", lambda: "fixture-net")
    monkeypatch.setattr(SL, "start_auth_sidecar_proxy",
                        lambda **kw: {"proxy_url": "http://127.0.0.1:1",
                                      "name": kw.get("sidecar_name")})
    monkeypatch.setattr(SL, "stop_auth_sidecar_proxy", lambda h: None)
    wd_calls = []
    def fake_watched(**kw):
        wd_calls.append(kw)
        return {"exit_code": 0}
    monkeypatch.setattr(LX, "run_watched_command", fake_watched)
    captured = []

    def fake_up(self):
        captured.append(self.create_argv())
        self.started = True
        return self

    monkeypatch.setattr(SL.ProductContainer, "up", fake_up)
    monkeypatch.setattr(SL.ProductContainer, "down",
                        lambda self: setattr(self, "started", False))
    monkeypatch.setattr(
        LX.subprocess, "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    ws = tmp_path / "ws"
    ws.mkdir()
    spec = LX.LiveSessionSpec(
        session_id="s1", task_id="pt-000000000001", phase="solve-1",
        workspace=ws, prompt="p", input_files={},
        evidence_root=tmp_path / "ev", timeout_s=10,
        image="fixture/image:1", platform_profile=str(pp))
    res = LX.run_live_session(spec)
    assert len(captured) == 1
    assert wd_calls and wd_calls[0]["timeout_s"] == 10.0
    exec_cmd = " ".join(wd_calls[0]["cmd"])
    assert "--max-turns 120" in exec_cmd
    assert "--settings" in exec_cmd
    lim = json.loads((tmp_path / "ev" / "sessions" /
                      "s1_session_limits.json").read_text(encoding="utf-8"))
    assert lim["max_turns"] == 120 and lim["wrapup_reserve_turns"] == 6
    assert lim["wrapup_threshold"] == 114
    assert "2026-12-20" in lim["turn_cap_authorization"]
    argv = captured[0]
    s = "\n".join(argv)
    home = tmp_path / "ev" / "platform_homes" / "s1" / "home"
    assert home.is_dir()
    assert f"{home.resolve()}:/home/runner:rw" in argv
    assert f"{cache.resolve()}:/home/runner/.sapien:ro" in argv
    assert any(a.startswith("HOME=/home/runner") for a in argv)
    assert any(a == "XDG_CACHE_HOME=/home/runner/.cache" for a in argv)
    assert not any("ANTHROPIC_" in a for a in argv)
    rt = (tmp_path / "ev" / "sessions" /
          "s1_platform_runtime.json").read_text(encoding="utf-8")
    assert "fixture_platform" in rt and "libPhysXGpu_64.so" in rt


def test_wrapup_hook_injects_packaging_instruction_near_cap(tmp_path):
    import os
    import subprocess
    from orchestrator.product import live_session as LX
    assert LX.LiveSessionSpec(session_id="x", task_id="t", phase="p",
                              workspace=tmp_path, prompt="p",
                              input_files={}, evidence_root=tmp_path).max_turns == 120
    settings, script = LX.build_wrapup_hook_settings(
        max_turns=120, reserve_turns=6)
    assert "result_summary.json" in script
    cmd = settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
    home = tmp_path / "home"
    home.mkdir()
    tr = tmp_path / "transcript.jsonl"

    def write_turns(n):
        with tr.open("w", encoding="utf-8") as fh:
            for i in range(n):
                fh.write(json.dumps({"type": "assistant",
                                     "message": {"id": f"msg_{i}"}}) + "\n")
                # duplicate assistant block for same turn must count once
                fh.write(json.dumps({"type": "assistant",
                                     "message": {"id": f"msg_{i}"}}) + "\n")

    env = {**os.environ, "HOME": str(home)}
    payload = json.dumps({"session_id": "sess1", "transcript_path": str(tr),
                          "hook_event_name": "PostToolUse",
                          "tool_name": "Bash"})
    write_turns(113)
    r0 = subprocess.run(cmd, shell=True, input=payload, text=True,
                        capture_output=True, env=env)
    assert r0.returncode == 0 and r0.stdout.strip() == ""
    write_turns(114)
    r1 = subprocess.run(cmd, shell=True, input=payload, text=True,
                        capture_output=True, env=env)
    assert r1.returncode == 0
    out = json.loads(r1.stdout)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert "114/120" in ctx and "剩余 6 轮" in ctx
    assert "result_summary.json" in ctx and "收尾打包" in ctx
    assert (home / ".simpraxis_wrapup_journal.jsonl").is_file()
    # 同轮重复调用不重复注入；到达硬帽后不再注入
    r2 = subprocess.run(cmd, shell=True, input=payload, text=True,
                        capture_output=True, env=env)
    assert r2.returncode == 0 and r2.stdout.strip() == ""
    write_turns(120)
    r3 = subprocess.run(cmd, shell=True, input=payload, text=True,
                        capture_output=True, env=env)
    assert r3.returncode == 0 and r3.stdout.strip() == ""


def test_platform_symlink_mirror_gives_writable_dirs_with_ro_files(tmp_path):
    from orchestrator.product.platform_profile import (
        PROFILE_SCHEMA, prepare_platform_runtime)
    src = tmp_path / "assets_ro"
    (src / "objects" / "A").mkdir(parents=True)
    (src / "objects" / "A" / "model.xml").write_text("<m/>", encoding="utf-8")
    (src / "top.txt").write_text("x", encoding="utf-8")
    prof = {
        "schema": PROFILE_SCHEMA, "profile_id": "mirror_fixture",
        "image": "fixture/image:1",
        "readonly_mounts": [
            {"source": str(src), "target": "/opt/ro/assets"},
            {"source": str(src), "target": "/mnt/assets_pkg"}],
        "symlink_mirrors": [{
            "key": "assets", "source_host": str(src),
            "container_source": "/opt/ro/assets",
            "target": "/mnt/assets_pkg/objects"}],
        "writable_mounts": [{"key": "home", "target": "/home/runner"}],
        "env": {"HOME": "/home/runner"}}
    pp = tmp_path / "profile.json"
    pp.write_text(json.dumps(prof), encoding="utf-8")
    rt = prepare_platform_runtime(pp, writable_root=tmp_path / "wr",
                                  expected_image="fixture/image:1")
    assert len(rt.mirrors) == 1 and rt.mirrors[0]["files"] == 2
    mdir = Path(rt.mirrors[0]["host_dir"])
    link = mdir / "objects" / "A" / "model.xml"
    assert link.is_symlink()
    assert link.readlink() == Path("/opt/ro/assets/objects/A/model.xml")
    assert (mdir / "objects").is_dir() and not (mdir / "objects").is_symlink()
    # 可写目录可新建临时文件（RoboCasa MJCF 重定向），源只读树不变
    newf = mdir / "objects" / "A" / "tmp_1.xml"
    newf.write_text("<tmp/>", encoding="utf-8")
    assert newf.is_file() and not (src / "objects" / "A" / "tmp_1.xml").exists()
    # 父级只读挂载必须先于嵌套镜像挂载
    vols = rt.volumes
    assert vols.index(f"{src.resolve()}:/mnt/assets_pkg:ro") < \
        vols.index(f"{mdir.resolve()}:/mnt/assets_pkg/objects:rw")
    # container_source 不在只有只读挂载之下 → 拒绝
    prof["symlink_mirrors"][0]["container_source"] = "/not/mounted/ro"
    pp.write_text(json.dumps(prof), encoding="utf-8")
    with pytest.raises(ProductError) as ei:
        prepare_platform_runtime(pp, writable_root=tmp_path / "wr2",
                                 expected_image="fixture/image:1")
    assert ei.value.code == "PLATFORM_PROFILE_INVALID"
