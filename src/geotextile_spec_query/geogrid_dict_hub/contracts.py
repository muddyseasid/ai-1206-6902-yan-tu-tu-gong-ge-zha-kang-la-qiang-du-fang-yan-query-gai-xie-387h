"""耐碱词典灰度发布、乐观锁版本号与跨模块缓存失效契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class DictReleaseMode(str, Enum):
    BASELINE = "BASELINE"
    CANARY = "CANARY"
    ROLLBACK = "ROLLBACK"


class StaleVersionError(RuntimeError):
    """乐观锁版本号冲突异常，拒绝陈旧提交覆盖当前生效词典版本。"""

    def __init__(self, expected_version: int, actual_version: int) -> None:
        super().__init__(
            f"STALE_VERSION_CONFLICT: 期望版本号 {expected_version}，当前最新版本号 {actual_version}"
        )
        self.code = "STALE_VERSION_CONFLICT"
        self.expected_version = expected_version
        self.actual_version = actual_version


@dataclass(frozen=True)
class PublishPayload:
    """词典灰度或全量发布请求载荷。"""

    version_tag: str
    expected_version: int
    gray_pct: int
    synonym_edges: List[Dict[str, Any]] = field(default_factory=list)
    policy_rules: List[Dict[str, Any]] = field(default_factory=list)
    manual_overrides: List[Dict[str, Any]] = field(default_factory=list)
    operator: str = "subgrade_maintainer"
    note: str = ""


@dataclass(frozen=True)
class DictVersionRecord:
    """词典版本快照记录。"""

    version_seq: int
    version_tag: str
    mode: DictReleaseMode
    gray_pct: int
    config_hash: str
    created_at: str
    operator: str
    note: str
    payload: Dict[str, Any]


@dataclass(frozen=True)
class InvalidationReceipt:
    """配置变更后向下游三模块传播缓存失效的回执。"""

    prev_config_hash: str
    new_config_hash: str
    version_seq: int
    invalidated_modules: Dict[str, int]
    recorded_at: str


@dataclass
class DictHubState:
    """当前耐碱词典生效视图状态。"""

    active_version_seq: int
    active_version_tag: str
    baseline_version_seq: int
    mode: DictReleaseMode
    gray_pct: int
    config_hash: str
    updated_at: str
    last_invalidation: Optional[InvalidationReceipt] = None
