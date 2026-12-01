"""宿主侧真实步进探针（PYTHONPATH 注入；sitecustomize 自动加载）。

包住 ``sapien.Scene.step`` 与 ``mujoco.mj_step``，统计真实物理步数，并在退出时把
"被推/被提物体的末态位置"写入 ``$R2_SHIM_OUT``。宿主用它交叉核对 actor 的
``results.json``：**没有真实步进或位置对不上就拒收**（防假成功）。
"""
from __future__ import annotations

import atexit
import json
import os

_OUT = os.environ.get("R2_SHIM_OUT")
_STATE = {"steps": 0, "cube_last": None, "cube_first": None, "engines": []}
_INSTALLED = False


def _record(pos) -> None:
    try:
        v = [float(x) for x in pos]
    except Exception:                                    # noqa: BLE001
        return
    if _STATE["cube_first"] is None:
        _STATE["cube_first"] = v
    _STATE["cube_last"] = v


def _install() -> None:
    global _INSTALLED
    if _INSTALLED:
        return
    _INSTALLED = True
    try:
        import sapien

        orig = sapien.Scene.step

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
            except Exception:                            # noqa: BLE001
                pass
            return r

        sapien.Scene.step = step
        _STATE["engines"].append("sapien")
    except Exception:                                    # noqa: BLE001
        pass
    try:
        import mujoco

        orig_mj = mujoco.mj_step

        def mj_step(model, data, *a, **k):
            r = orig_mj(model, data, *a, **k)
            _STATE["steps"] += 1
            try:
                for b in range(model.nbody):
                    name = (mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_BODY, b)
                            or "").lower()
                    if "cube" in name or "obj" in name:
                        _record(data.xpos[b])
            except Exception:                            # noqa: BLE001
                pass
            return r

        mujoco.mj_step = mj_step
        _STATE["engines"].append("mujoco")
    except Exception:                                    # noqa: BLE001
        pass


def _dump() -> None:
    if not _OUT:
        return
    try:
        with open(_OUT, "w", encoding="utf-8") as fh:
            json.dump(_STATE, fh, ensure_ascii=False)
    except OSError:
        pass


_install()
atexit.register(_dump)
