"""产品配置（一次显式配置提供受控根路径与预算上限，T2.1/T2.2）。

不使用旧期环境变量作为默认根；所有持久化只落 ``config.root`` 之下。
题库根必须显式配置；样例模式（``inputs/tracks/*``）与私有题库不混用。
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from orchestrator.product.errors import ProductError

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_BANKS = {
    1: REPO_ROOT / "inputs" / "tracks" / "track_1_samples.txt",
    2: REPO_ROOT / "inputs" / "tracks" / "track_2_samples.txt",
}
#: 旧封存/数据层/旧战役路径前缀：产品根绝不允许落在其内
FORBIDDEN_ROOT_PREFIXES = (
    "/mnt/artifacts/embodied-kb/data",
    "/mnt/artifacts/simpraxis/phase1",
    "/mnt/artifacts/simpraxis/phase2",
    "/mnt/artifacts/simpraxis/phase25",
    "/mnt/artifacts/simpraxis/phase26",
    "/mnt/artifacts/simpraxis/phase27",
    "/mnt/artifacts/simpraxis/phase281",
)


@dataclass
class ProductConfig:
    root: Path
    bank_mode: str = "private"          # private | sample
    track1_bank: "Path | None" = None
    track2_bank: "Path | None" = None
    max_sessions: int = 6
    max_repair_rounds: int = 2
    max_active_seconds: int = 23400  # P3 单子上限：3×(设计40m+求解/修复90m)
    # D 重跑受控扩额：争议 reserved effect 的保守不可回退 reserve（只注入新建
    # linked retry 快照与预算，不改变旧任务/旧记录；默认 0）。
    conservative_reserved_sessions: int = 0
    conservative_reserved_seconds: int = 0
    max_disk_delta_bytes: int = 5 * 1024 ** 3
    min_free_bytes: int = 20 * 1024 ** 3
    external_contact_scope: list[str] = field(default_factory=list)
    authorized_link_hosts: list[str] = field(default_factory=list)
    human_approver_id: str = "human:owner"
    run_mode: str = "preview"           # production | demo | preview（缺省=旧配置只读/预览）
    provisioning: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["root"] = str(self.root)
        d["track1_bank"] = str(self.track1_bank) if self.track1_bank else None
        d["track2_bank"] = str(self.track2_bank) if self.track2_bank else None
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ProductConfig":
        return cls(
            root=Path(d["root"]),
            bank_mode=str(d.get("bank_mode", "private")),
            track1_bank=(Path(d["track1_bank"])
                         if d.get("track1_bank") else None),
            track2_bank=(Path(d["track2_bank"])
                         if d.get("track2_bank") else None),
            max_sessions=int(d.get("max_sessions", 6)),
            max_repair_rounds=int(d.get("max_repair_rounds", 2)),
            max_active_seconds=int(d.get("max_active_seconds", 23400)),
            conservative_reserved_sessions=int(d.get(
                "conservative_reserved_sessions", 0)),
            conservative_reserved_seconds=int(d.get(
                "conservative_reserved_seconds", 0)),
            max_disk_delta_bytes=int(d.get("max_disk_delta_bytes",
                                          5 * 1024 ** 3)),
            min_free_bytes=int(d.get("min_free_bytes", 20 * 1024 ** 3)),
            external_contact_scope=list(d.get("external_contact_scope") or []),
            authorized_link_hosts=list(d.get("authorized_link_hosts") or []),
            human_approver_id=str(d.get("human_approver_id", "human:owner")),
            run_mode=str(d.get("run_mode", "preview") or "preview"),
            provisioning=dict(d.get("provisioning") or {}),
            extra=dict(d.get("extra") or {}),
        )

    @classmethod
    def from_file(cls, path: "str | Path") -> "ProductConfig":
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        cfg = cls.from_dict(d)
        cfg.validate()
        return cfg

    def validate(self) -> None:
        if self.bank_mode not in ("private", "sample"):
            raise ProductError("CONFIG_BANK_MODE",
                               f"bank_mode 必须 private|sample，收到 {self.bank_mode!r}")
        from orchestrator.product.modes import normalize_run_mode
        mode = normalize_run_mode(self.run_mode)
        if mode == "production" and self.bank_mode == "sample":
            raise ProductError("PRODUCTION_REJECTS_SAMPLE_BANK",
                               "生产配置不得使用 bank_mode=sample（样例仅演示）")
        if mode == "production" and not str(self.human_approver_id or "").strip():
            raise ProductError("CONFIG_APPROVER_REQUIRED",
                               "生产配置必须显式指定 human_approver_id")
        root = self.root.resolve()
        for pref in FORBIDDEN_ROOT_PREFIXES:
            if str(root) == pref or str(root).startswith(pref + "/"):
                raise ProductError("CONFIG_ROOT_FORBIDDEN",
                                   f"产品根不得落在旧封存/数据层：{root}")
        if self.bank_mode == "sample":
            # 样例模式强制仓库样例文件；不读取私有题库
            pass
        else:
            for label, p in (("track1", self.track1_bank),
                             ("track2", self.track2_bank)):
                if p is None:
                    continue
                rp = Path(p).resolve()
                for sample in SAMPLE_BANKS.values():
                    if rp == sample.resolve():
                        raise ProductError(
                            "SAMPLE_BANK_IN_PRIVATE_MODE",
                            f"{label} 私有题库不得指向样例文件：{rp}（样例仅显式 "
                            "bank_mode=sample 模式可用）")
                if rp.is_dir():
                    raise ProductError("CONFIG_BANK_FILE",
                                       f"{label} 题库必须是文件：{rp}")
        for name in ("max_sessions", "max_repair_rounds", "max_active_seconds",
                     "max_disk_delta_bytes", "min_free_bytes"):
            val = getattr(self, name)
            if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
                raise ProductError("CONFIG_BUDGET_INVALID",
                                   f"{name} 必须为正整数，收到 {val!r}")
        for name in ("conservative_reserved_sessions",
                     "conservative_reserved_seconds"):
            val = getattr(self, name)
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise ProductError("CONFIG_BUDGET_INVALID",
                                   f"{name} 必须为非负整数，收到 {val!r}")
        from orchestrator.product.provisioning import \
            validate_provisioning_config
        validate_provisioning_config(root, self.provisioning)

    def bank_path(self, track: int) -> Path:
        if track not in (1, 2):
            raise ProductError("BAD_TRACK", f"track 必须为 1|2，收到 {track!r}")
        if self.bank_mode == "sample":
            return SAMPLE_BANKS[track]
        p = self.track1_bank if track == 1 else self.track2_bank
        if p is None:
            raise ProductError("BANK_NOT_CONFIGURED",
                               f"track_{track} 题库根未显式配置")
        return Path(p)

    @property
    def allowed_gate1_sources(self) -> "tuple[str, ...]":
        """生产配置只接受真实真人卡回调；演示/预览允许离线 fixture。"""
        from orchestrator.product.modes import normalize_run_mode
        if normalize_run_mode(self.run_mode) == "production":
            return ("human_card",)
        return ("fixture_human", "human_card")

    def require_run_mode(self, expected: "str | tuple[str, ...]") -> str:
        from orchestrator.product.modes import normalize_run_mode
        mode = normalize_run_mode(self.run_mode)
        allowed = (expected,) if isinstance(expected, str) else tuple(expected)
        if mode not in allowed:
            raise ProductError(
                "RUN_MODE_MISMATCH",
                f"当前配置 run_mode={mode}，该命令要求 {list(allowed)}")
        return mode

    @property
    def tasks_root(self) -> Path:
        return self.root / "tasks"

    @property
    def state_db_path(self) -> Path:
        return self.root / "state" / "product_queue.sqlite"

    @property
    def budget_dict(self) -> dict[str, int]:
        return {
            "max_sessions": self.max_sessions,
            "max_repair_rounds": self.max_repair_rounds,
            "max_active_seconds": self.max_active_seconds,
            "max_disk_delta_bytes": self.max_disk_delta_bytes,
            "min_free_bytes": self.min_free_bytes,
        }
