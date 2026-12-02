"""S2h D-03：ingest_solutions 文本扩展名切块（T1-3 Gazebo 资产包回写）。"""
from __future__ import annotations

import pytest

from memory_flywheel.scripts.ingest_solutions import _chunks_for_file


def test_sdf_and_cc_and_json_become_code_chunks():
    for rel in ("solutions/track1_tools/05_gazebo/world/falling_box.sdf",
                "solutions/track1_tools/05_gazebo/plugin/StepLogger.cc",
                "solutions/track1_tools/05_gazebo/config/expected.json",
                "solutions/track1_tools/05_gazebo/config/env.sh"):
        chunks = _chunks_for_file(rel, b"line1\nline2\n")
        assert chunks and all(kind == "code" for _, kind, _ in chunks)


def test_unknown_binary_extension_still_rejected():
    assert _chunks_for_file("solutions/x/asset.bin", b"\x00\x01") == []
    assert _chunks_for_file("solutions/x/libStepLogger.so", b"\x7fELF") == []


def test_manifest_and_readme_kinds_unchanged():
    manifest = _chunks_for_file("solutions/a/manifest.yaml",
                                b"schema: simpraxis.solution_manifest.v1\n")
    assert manifest[0][1] == "manifest"
    readme = _chunks_for_file("solutions/a/README.md", b"# t\n\nbody\n")
    assert readme[0][1] == "readme"
