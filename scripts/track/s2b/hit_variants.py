"""S2-B1 验收四层之③：隐藏变体统计（计划 §0.2/§3.1）。

- 场景扰动：物体位姿/尺寸/摩擦 ±band，seeded 确定性生成；变体件 sealed 0600，
  actor 不可见（AC-10）。
- 成功率：逐场景布尔 → rate + Wilson 95% 区间（n 小也不给点估计冒充）。
- 噪声底：复用 S2h 方差分量式 ``floor = sqrt(mean_b(disp_b^2)+var_b(median_b))``
  （``scripts/track/r2p/register_noise_floors.py`` 单一真值口径；相对量，
  disp 用 MAD/|median|）。
"""
from __future__ import annotations

import json
import math
import random
import statistics
from pathlib import Path
from typing import Any, Iterable, Mapping

from orchestrator.common import fsutil

SCHEMA = "simpraxis.s2b1.hit_variants.v1"

#: 默认扰动带（校准期；LOCK 后冻结）。键名对应场景参数字段。
DEFAULT_BAND: "dict[str, float]" = {
    "xy_m": 0.02,        # 物体平面位置 ±2 cm
    "yaw_rad": 0.2,      # 朝向 ±0.2 rad
    "size_scale": 0.05,  # 尺寸 ±5%
    "friction": 0.10,    # 摩擦 ±10%（相对）
}


class VariantError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def generate_variants(base_scene: Mapping[str, Any],
                      band: "Mapping[str, float] | None" = None,
                      *, n: int = 20, seed: int = 0) -> "list[dict[str, Any]]":
    """确定性生成 n 个扰动场景；base_scene 数值字段按 band 逐项采样。

    band 键只有出现在 base_scene 里才生效（缺省字段不注入）。采样用
    ``random.Random(seed)``，同 seed 逐字节可复现。
    """
    if n <= 0:
        raise VariantError("BAD_N", str(n))
    if not isinstance(seed, int) or seed < 0:
        raise VariantError("BAD_SEED", str(seed))
    bands = dict(DEFAULT_BAND if band is None else band)
    for key, value in bands.items():
        if not isinstance(value, (int, float)) or value < 0:
            raise VariantError("BAD_BAND", f"{key}={value!r}")
    rng = random.Random(seed)
    variants = []
    for i in range(n):
        scene = json.loads(json.dumps(base_scene, sort_keys=True))
        for key, width in bands.items():
            if key not in scene:
                continue
            base = scene[key]
            if isinstance(base, bool) or not isinstance(base, (int, float)):
                raise VariantError("NON_NUMERIC_BASE", f"{key}={base!r}")
            if key == "friction":          # 相对带
                scene[key] = round(base * (1.0 + rng.uniform(-width, width)), 9)
            else:                          # 绝对带
                scene[key] = round(base + rng.uniform(-width, width), 9)
        variants.append({"variant_id": f"v{i:03d}", "seed": seed + i,
                         "scene": scene})
    return variants


def seal_variants(variants: "list[Mapping[str, Any]]", path: Path) -> Path:
    """sealed 写盘（0600）；内容排序稳定，便于 sha 冻结。"""
    doc = {"schema": SCHEMA, "n": len(variants), "variants": list(variants)}
    return fsutil.atomic_write_text(
        path, json.dumps(doc, ensure_ascii=False, indent=2,
                         sort_keys=True) + "\n", mode=0o600)


def load_sealed(path: Path) -> "dict[str, Any]":
    """读 sealed 变体件；权限必须 0600（owner read/write only）。"""
    p = Path(path)
    mode = p.stat().st_mode & 0o777
    if mode != 0o600:
        raise VariantError("SEALED_MODE", oct(mode))
    doc = json.loads(p.read_text(encoding="utf-8"))
    if doc.get("schema") != SCHEMA:
        raise VariantError("SEALED_SCHEMA", str(doc.get("schema")))
    return doc


def success_rate(successes: Iterable[bool], *, z: float = 1.96) -> "dict[str, Any]":
    """成功率 + Wilson 95% 区间（n=0 时 rate=None，不补零）。"""
    values = [bool(x) for x in successes]
    n = len(values)
    k = sum(values)
    if n == 0:
        return {"schema": SCHEMA, "n": 0, "successes": 0,
                "rate": None, "wilson_low": None, "wilson_high": None}
    p = k / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = (z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / denom
    return {"schema": SCHEMA, "n": n, "successes": k, "rate": p,
            "wilson_low": max(0.0, center - half),
            "wilson_high": min(1.0, center + half)}


def _disp(samples: "list[float]") -> "tuple[float, float]":
    med = statistics.median(samples)
    mad = 1.4826 * statistics.median([abs(x - med) for x in samples])
    return med, (mad / abs(med) if med else float("inf"))


def noise_floor(batches: "list[list[float]]") -> "dict[str, Any]":
    """S2h 方差分量噪声底：floor = sqrt(mean_b(disp_b^2)+var_b(median_b))。

    相对量；每批 >=3 个样本、至少 1 批。批间方差用样本方差（statistics.variance，
    单批时取 0.0 并显式标注）。
    """
    if not batches or any(len(b) < 3 for b in batches):
        raise VariantError("BATCH_TOO_SMALL", "每批需 >=3 个样本且至少 1 批")
    disps, medians = [], []
    for b in batches:
        med, disp = _disp([float(x) for x in b])
        if not math.isfinite(disp):
            raise VariantError("DEGENERATE_MEDIAN", "批中位数非有限/为 0")
        disps.append(disp)
        medians.append(med)
    within = sum(d * d for d in disps) / len(disps)
    between = statistics.variance(medians) if len(medians) > 1 else 0.0
    floor = math.sqrt(within + between)
    return {"schema": SCHEMA, "n_batches": len(batches),
            "within_ms": within, "between_ms": between,
            "floor_rel": floor,
            "formula": "sqrt(mean_batch_dispersion^2 + variance_of_batch_medians)"}
