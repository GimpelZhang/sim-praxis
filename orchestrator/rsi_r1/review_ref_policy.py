"""R1.3 审查引用粒度策略（**预注册**，2026-11-15 轮 D）。

背景（R1.3 轮 B/C 实证）：模型能给出合理的语义判断，但在严格字段级
JSON Pointer 下引用格式不稳定（键名 `pointer/path/value` 混用、层级偶缺）。
继续在同一轮内放宽解析属于事后追绿；因此这里把**引用粒度**本身预注册：

* 校准审查（calibration）：引用单位是 **case**。接受
  - 字符串 ``"case_id"``；
  - ``{"case_id": ...}`` / ``{"type":"case","case_id":...}``；
  - 任意 ``pointer/path/value/json_pointer``，只要其**最长存在前缀**落在
    ``/cases/<i>``；字段层级对错不影响引用有效性（case 是证据单位）。
* 正式审查（formal）：引用单位是 **包内节点**。指针必须**完整解析到叶子**，
  或归到 ``FORMAL_PREFIX_ALLOWLIST`` 登记的粗粒度证据段；仅"首段恰好存在"
  （如 ``/study/foo``、``/schema/x``）不再算有效引用。负下标按越界拒绝。

策略以常量文档形式随模块进 LOCK 闭包；请求 prompt 明示该策略。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

POLICY_SCHEMA = "simpraxis.rsi_r13.review_ref_policy.v1"
ALIASES = ("pointer", "path", "json_pointer", "value")

#: 正式审查里可作为**粗粒度证据单元**整体引用的包内节点前缀（L3-10）。不含
#: schema/study/task_sha256 等标量元数据：这些只允许精确命中叶子，否则任何
#: 「首段恰好存在」的深路径（如 /study/foo）都会被当成有效引用。
FORMAL_PREFIX_ALLOWLIST = (
    "/task",
    "/primary_contrast",
    "/design_intent",
    "/design_audit",
    "/assignment_summary",
    "/block_table",
    "/primary_recomputation",
    "/candidate_report",
    "/candidate_excerpts",
    "/evidence_index",
    "/sources",
    "/rules",
)


class RefPolicyError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"[{code}] {detail}" if detail else code)


def policy_document() -> "dict[str, Any]":
    return {
        "schema": POLICY_SCHEMA,
        "schema_version": 1,
        "calibration": {
            "unit": "case",
            "accepted": ["case_id string", "{case_id}",
                         "{type: case, case_id}", "pointer under /cases/<i>"],
            "resolution": "longest_existing_prefix; case index must exist; "
                          "field depth is not validated",
        },
        "formal": {
            "unit": "packet node",
            "accepted": ["pointer/path/json_pointer/value"],
            "resolution": ("must resolve to a leaf, or to a real subtree "
                           "prefix (depth >= 2), or to an allowlisted "
                           "top-level evidence section; a single merely-existing "
                           "token is not enough"),
            "allowed_prefixes": list(FORMAL_PREFIX_ALLOWLIST),
        },
        "aliases": list(ALIASES),
        "packet_sha_field": "packet_sha256",
    }


def policy_sha256() -> str:
    return hashlib.sha256(json.dumps(
        policy_document(), sort_keys=True, separators=(",", ":"),
        ensure_ascii=False).encode("utf-8")).hexdigest()


class RefResolver:
    """按预注册策略解析一个审查引用。"""

    def __init__(self, packet_bytes: bytes, *, mode: str) -> None:
        if mode not in ("calibration", "formal"):
            raise RefPolicyError("MODE_INVALID", mode)
        try:
            self.packet = json.loads(packet_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RefPolicyError("PACKET_INVALID", "packet 不是 JSON") from None
        self.mode = mode

    # -- JSON pointer 前缀 -------------------------------------------------
    def _longest_prefix(
            self, pointer: str) -> "tuple[bool, list[str], bool, bool, bool]":
        """返回 (有命中, 最长前缀 tokens, 完整叶子, 前缀是子树, 下标非法)。

        ``下标非法`` 指进入列表后遇到非整数/越界（含负下标）的 token：这不是
        "粗粒度引用"，不享受白名单前缀兜底，必须直接拒绝（L3-12 同族）。
        """
        if not isinstance(pointer, str) or not pointer.startswith("/"):
            return False, [], False, False, False
        tokens = [t.replace("~1", "/").replace("~0", "~")
                  for t in pointer.split("/")[1:]]
        node: Any = self.packet
        good: "list[str]" = []
        invalid_index = False
        for token in tokens:
            if isinstance(node, Mapping) and token in node:
                good.append(token)
                node = node[token]
            elif isinstance(node, list):
                try:
                    idx = int(token)
                except ValueError:
                    invalid_index = True
                    break
                # L3-12 同族：负下标不是"末元素"别名，越界即停止解析。
                if not 0 <= idx < len(node):
                    invalid_index = True
                    break
                node = node[idx]
                good.append(token)
            else:
                break
        leaf = bool(good) and len(good) == len(tokens)
        container = isinstance(node, (Mapping, list))
        return bool(good), good, leaf, container, invalid_index

    def resolve(self, locator: Any) -> "dict[str, Any]":
        if isinstance(locator, str):
            if self.mode == "calibration" and not locator.startswith("/"):
                return self._case(locator)
            pointer: "str | None" = locator
        elif isinstance(locator, Mapping):
            if self.mode == "calibration":
                if "case_id" in locator:
                    return self._case(str(locator["case_id"]))
                if str(locator.get("type")) in ("case", "case_id"):
                    return self._case(str(locator.get("case_id") or
                                          locator.get("value") or ""))
            pointer = next((locator.get(k) for k in ALIASES
                            if isinstance(locator.get(k), str)), None)
        else:
            raise RefPolicyError("REF_INVALID", str(locator))
        if pointer is None:
            raise RefPolicyError("REF_INVALID", "缺 pointer/path/value/case_id")
        ok, prefix, leaf, container, bad_index = self._longest_prefix(pointer)
        if not ok:
            raise RefPolicyError("REF_UNRESOLVED", pointer)
        if self.mode == "calibration":
            if len(prefix) < 2 or prefix[0] != "cases":
                raise RefPolicyError("REF_NOT_CASE", pointer)
            try:
                idx = int(prefix[1])
            except ValueError:
                raise RefPolicyError("REF_NOT_CASE", pointer) from None
            cases = self.packet.get("cases") or []
            if not (0 <= idx < len(cases)):
                raise RefPolicyError("REF_NOT_CASE", pointer)
            return {"case_id": str(cases[idx].get("case_id") or idx),
                    "index": idx,
                    "pointer_prefix": "/" + "/".join(prefix)}
        if not leaf:
            coarse = "/" + "/".join(prefix)
            # L3-10：非叶子引用必须落在**真子树**上，且要么深度 ≥2（显式写到
            # 子段），要么该顶层段本身是登记的证据段。单凭"首段恰好存在"（如
            # /study/foo、/schema/x）不再算有效引用。下标非法（负/越界/非整数）
            # 不享受前缀兜底——那是畸形指针，不是粗粒度引用。
            allowed = (not bad_index) and container and (
                len(prefix) >= 2 or coarse in FORMAL_PREFIX_ALLOWLIST)
            if not allowed:
                raise RefPolicyError(
                    "REF_UNRESOLVED",
                    f"{pointer} 只命中 {coarse}（未完整解析，且不是允许的"
                    "证据子树/白名单段）")
        return {"pointer_prefix": "/" + "/".join(prefix)}

    def _case(self, case_id: str) -> "dict[str, Any]":
        cases = self.packet.get("cases") or []
        for idx, case in enumerate(cases):
            if str(case.get("case_id")) == str(case_id):
                return {"case_id": str(case_id), "index": idx,
                        "pointer_prefix": f"/cases/{idx}"}
        raise RefPolicyError("REF_CASE_UNKNOWN", case_id)
