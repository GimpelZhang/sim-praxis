"""宿主侧真实步进探针（PYTHONPATH 注入；sitecustomize 自动加载）。

不主动 import 仿真器（避免启动期重初始化）：用 ``builtins.__import__`` 钩子，
在脚本导入 ``sapien`` / ``mujoco`` 后立即包住 step，并在退出时把真实步数与
"被操作物体末态位置"写入 ``$R2_SHIM_OUT``。宿主据此拒收伪造的 results.json。
"""
from __future__ import annotations

import atexit
import builtins
import json
import os
import sys

_OUT = os.environ.get("R2_SHIM_OUT")
_STATE = {"steps": 0, "cube_last": None, "cube_first": None, "engines": [],
          "nonce": os.environ.get("R2_SHIM_NONCE")}
_ORIG_IMPORT = builtins.__import__


def _record(pos) -> None:
    try:
        v = [float(x) for x in pos]
    except Exception:                                    # noqa: BLE001
        return
    if _STATE["cube_first"] is None:
        _STATE["cube_first"] = v
    _STATE["cube_last"] = v


def _patch_sapien(mod) -> None:
    if getattr(mod, "_r2_shim", False):
        return
    try:
        orig = mod.Scene.step
    except Exception:                                    # noqa: BLE001
        return

    def step(self, *a, **k):
        r = orig(self, *a, **k)
        _STATE["steps"] += 1
        try:
            for e in self.get_all_actors():
                name = str(getattr(e, "name", "")).lower()
                if "cube" in name or "obj" in name:
                    p = getattr(getattr(e, "pose", None), "p", None)
                    if p is not None:
                        _record(p)
        except Exception:                                # noqa: BLE001
            pass
        return r

    mod.Scene.step = step
    mod._r2_shim = True
    _STATE["engines"].append("sapien")


def _patch_mujoco(mod) -> None:
    if getattr(mod, "_r2_shim", False):
        return
    try:
        orig = mod.mj_step
    except Exception:                                    # noqa: BLE001
        return

    def mj_step(model, data, *a, **k):
        r = orig(model, data, *a, **k)
        _STATE["steps"] += 1
        try:
            for b in range(model.nbody):
                name = (mod.mj_id2name(model, mod.mjtObj.mjOBJ_BODY, b)
                        or "").lower()
                if "cube" in name or "obj" in name:
                    _record(data.xpos[b])
        except Exception:                                # noqa: BLE001
            pass
        return r

    mod.mj_step = mj_step
    mod._r2_shim = True
    _STATE["engines"].append("mujoco")


def _patch_ms_scene(mod) -> None:
    """ManiSkillScene 直接调 ``self.px.step()``（绕过 sapien.Scene.step）。"""
    cls = getattr(mod, "ManiSkillScene", None)
    if cls is None or getattr(cls, "_r2_shim", False):
        return
    orig = cls.step

    def step(self, *a, **k):
        r = orig(self, *a, **k)
        _STATE["steps"] += 1
        try:
            for sub in getattr(self, "sub_scenes", []):
                for e in sub.get_all_actors():
                    name = str(getattr(e, "name", "")).lower()
                    if "cube" in name or "obj" in name:
                        p = getattr(getattr(e, "pose", None), "p", None)
                        if p is not None:
                            _record(p)
        except Exception:                                # noqa: BLE001
            pass
        return r

    cls.step = step
    cls._r2_shim = True
    _STATE["engines"].append("mani_skill_scene")


def _imp(name, *a, **k):
    m = _ORIG_IMPORT(name, *a, **k)
    try:
        if name == "sapien" or name.startswith("sapien."):
            _patch_sapien(sys.modules.get("sapien") or m)
        elif name == "mujoco" or name.startswith("mujoco."):
            _patch_mujoco(sys.modules.get("mujoco") or m)
        elif name.startswith("mani_skill.envs.scene"):
            _patch_ms_scene(sys.modules.get("mani_skill.envs.scene") or m)
    except Exception:                                    # noqa: BLE001
        pass
    return m


builtins.__import__ = _imp


def _dump() -> None:
    if not _OUT:
        return
    try:
        with open(_OUT, "w", encoding="utf-8") as fh:
            json.dump(_STATE, fh, ensure_ascii=False)
    except OSError:
        pass


atexit.register(_dump)
