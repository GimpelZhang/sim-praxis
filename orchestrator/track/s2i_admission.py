"""RSI-S2i 尾债准入四项（LOCK 准入项，Plan §3.0.2 / AC-02）。

S2h 判词件的四条尾债红旗，本战役开工前必须落地并进 LOCK 冻结面。本模块把它们
实现为**域无关**的纯函数工具，供 S2i 工程搭建域的宿主侧参照件生成、判据写盘、
批次规划共同调用：

1. **study 判据写盘守卫**（H2）：任何会改 verdict / reference 的写路径先过
   :func:`write_criteria_guarded`。已冻结的判据键首次写建立锚点，此后写值必须与
  锚点逐位相等，翻转即 :class:`CriterionDriftError`（fail-closed，不静默）。
2. **参照件生成器 sha 钉定**（H3）：:func:`stamp_reference` 在参照件写入生成器
   source 的 sha256 与生成参数；:func:`verify_reference_stamp` 读侧复算，不符即拒。
3. **batch_id 修根**（H4）：:func:`make_batch_id` 在**构造处**即断言
   ``validate_batch_id`` 合法（``[A-Za-z0-9_-]``），杜绝 S2h 的「D'1 引号」绕行——
   带引号/空格的 task 标识在这里就 fail-fast，绝不流到批准件落盘。
4. **blocked 余量批次规划**（H1）：:func:`plan_blocked_margin` 按 S2h 实测
   ~13 行/轮预留批次余量（blocked 行占批次不占实呼）。

一切函数零模型字面量、零联网，可在 hermetic 测试中直接调用。
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from orchestrator.common.validators import validate_batch_id

__all__ = [
    "CriterionDriftError",
    "ReferenceStampError",
    "write_criteria_guarded",
    "stamp_reference",
    "verify_reference_stamp",
    "make_batch_id",
    "plan_blocked_margin",
    "BLOCKED_ROWS_PER_ROUND",
]

#: S2h 实测：2918 每轮基线约 13 行 preflight_blocked（占批次不占实呼），批次规划
#: 必须预留该余量，否则「撞满帽再走一轮 LOCK 变更」（S2h rev17 三次批次摩擦教训）。
BLOCKED_ROWS_PER_ROUND = 13


class CriterionDriftError(RuntimeError):
    """判据值写盘会翻转已冻结锚点——拒绝写入（防真值静默翻转）。"""


class ReferenceStampError(RuntimeError):
    """参照件生成器 sha 或参数不符——拒绝（参照件必须由受保护生成器产出）。"""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_json(path: Path, doc: Mapping[str, Any], *, mode: int = 0o600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, path)
    return path


# ---------------------------------------------------------------------------
# 1. study 判据写盘守卫
# ---------------------------------------------------------------------------

def write_criteria_guarded(doc_path: "str | Path", doc: Mapping[str, Any], *,
                           anchor_path: "str | Path", anchored_keys: Iterable[str]
                           ) -> Path:
    """写判据件，并对 ``anchored_keys`` 做冻结锚点守卫。

    语义：
    * ``anchor_path`` 不存在：本次写**建立**锚点——把 ``doc`` 中 anchored_keys 的
      现值（缺失键记 ``None``）冻结进锚点件（0600），然后写 doc。
    * ``anchor_path`` 已存在：从锚点读冻结值，``doc`` 中同名键现值必须**逐位相等**；
      任一不等 → :class:`CriterionDriftError`，doc 不写（锚点保持原样）。

    这是一种「首次写锚定、此后只读校验」的 fail-closed 守卫：判据阈值/参照值一经
    冻结，后续任何写路径都不可能静默改值——要改必须显式删锚点并留痕（由调用方在
    预注册变更链里做，绝不发生在基线测量期）。
    """
    doc_path = Path(doc_path)
    anchor_path = Path(anchor_path)
    keys = tuple(anchored_keys)
    if not keys:
        raise ValueError("anchored_keys 不能为空（守卫必须锚定至少一个判据键）")
    current = {k: doc.get(k) for k in keys}
    if not anchor_path.exists():
        _atomic_write_json(anchor_path, {"anchored_keys": list(keys),
                                         "values": current}, mode=0o600)
        return _atomic_write_json(doc_path, doc, mode=0o644)
    try:
        frozen = json.loads(anchor_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CriterionDriftError(f"冻结锚点不可解析，拒绝写判据件：{anchor_path}（{exc}）")
    fvals = (frozen or {}).get("values") or {}
    drift = {k: {"frozen": fvals.get(k), "now": current[k]}
             for k in keys if fvals.get(k) != current[k]}
    if drift:
        raise CriterionDriftError(
            f"判据值将被翻转，拒绝写入 {doc_path}：{drift}（冻结锚点 {anchor_path}）")
    return _atomic_write_json(doc_path, doc, mode=0o644)


# ---------------------------------------------------------------------------
# 2. 参照件生成器 sha 钉定
# ---------------------------------------------------------------------------

def _generator_digest(generator_path: "str | Path") -> str:
    p = Path(generator_path)
    if not p.is_file():
        raise ReferenceStampError(f"生成器不存在：{p}")
    return _sha256_bytes(p.read_bytes())


def stamp_reference(doc: Mapping[str, Any], *, generator_path: "str | Path",
                    params: Mapping[str, Any]) -> dict[str, Any]:
    """给参照件盖上生成器指纹：``_reference_generator`` 记录 source sha256、
    生成参数 sha256 与参数本体；``doc`` 原键保持不变（返回新 dict）。"""
    gp = Path(generator_path)
    gen_sha = _generator_digest(gp)
    params_canon = json.dumps(params, ensure_ascii=False, sort_keys=True)
    out = dict(doc)
    out["_reference_generator"] = {
        "generator": gp.name,
        "generator_sha256": gen_sha,
        "params": dict(params),
        "params_sha256": _sha256_bytes(params_canon.encode("utf-8")),
    }
    return out


def verify_reference_stamp(doc: Mapping[str, Any], *, generator_path: "str | Path"
                           ) -> None:
    """读侧复算：参照件里的生成器 sha256/参数 sha256 必须与当前生成器一致。"""
    stamp = doc.get("_reference_generator")
    if not isinstance(stamp, dict):
        raise ReferenceStampError("参照件缺 _reference_generator 戳记（未经受保护生成器产出）")
    gp = Path(generator_path)
    gen_sha = _generator_digest(gp)
    if stamp.get("generator_sha256") != gen_sha:
        raise ReferenceStampError(
            f"参照件生成器 sha 不符：记录 {stamp.get('generator_sha256')} vs 当前 {gen_sha}"
            f"（{gp.name}）")
    params_canon = json.dumps(stamp.get("params") or {}, ensure_ascii=False,
                              sort_keys=True)
    if stamp.get("params_sha256") != _sha256_bytes(params_canon.encode("utf-8")):
        raise ReferenceStampError("参照件参数 sha256 与参数本体不符（参数被篡改）")


# ---------------------------------------------------------------------------
# 3. batch_id 修根
# ---------------------------------------------------------------------------

def make_batch_id(prefix: str, task_id: str) -> str:
    """在**构造处**即断言 batch_id 合法，杜绝引号/空格绕行。

    ``prefix`` 与 ``task_id`` 以 ``-`` 拼接后必须通过 ``validate_batch_id``；不合法
    （如 S2h 的 ``D'1``）→ 立即 ValueError，绝不流到批准件落盘才发现。这是「修根
    不绕行」：不在下游用别名掩盖，而在源头把非法标识挡掉，并逼调用方改用合法标识。
    """
    bid = f"{prefix}-{task_id}"
    try:
        return validate_batch_id(bid)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"batch_id 构造非法（{bid!r}）：{exc}；task_id 只允许 [A-Za-z0-9_-]，"
            f"不要用引号（如 D'1 → 请改 D1）") from exc


# ---------------------------------------------------------------------------
# 4. blocked 余量批次规划
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class BatchPlan:
    """一个批次的规划量：实呼预算 + blocked 预留 + 合计占批次。"""

    calls: int
    blocked_reserved: int

    @property
    def total_rows(self) -> int:
        return self.calls + self.blocked_reserved

    def approved_for(self, *, reserve_blocked: bool = True) -> int:
        """写入批准件时 applied 的 approved 数：含 blocked 余量则给 total_rows。"""
        return self.total_rows if reserve_blocked else self.calls


def plan_blocked_margin(calls: int, *,
                        blocked_per_round: int = BLOCKED_ROWS_PER_ROUND,
                        rounds: int = 1) -> BatchPlan:
    """按「实呼 calls + 每轮 blocked 余量」规划一个批次。

    blocked 行占批次不占实呼；若批次的 ``approved``（批次占位上限）不给这层余量，
    一旦出现 preflight_blocked 行就会「批次预算已满」把后续合法实呼挡在门外——
    正是 S2h 三次批次摩擦的根因。故默认按 ``blocked_per_round × rounds`` 预留。
    """
    if not isinstance(calls, int) or isinstance(calls, bool) or calls < 0:
        raise ValueError(f"calls 必须是非负整数：{calls!r}")
    if not isinstance(rounds, int) or isinstance(rounds, bool) or rounds < 1:
        raise ValueError(f"rounds 必须是 >=1 的整数：{rounds!r}")
    if not isinstance(blocked_per_round, int) or isinstance(blocked_per_round, bool) \
            or blocked_per_round < 0:
        raise ValueError(f"blocked_per_round 必须是非负整数：{blocked_per_round!r}")
    return BatchPlan(calls=calls, blocked_reserved=blocked_per_round * rounds)
