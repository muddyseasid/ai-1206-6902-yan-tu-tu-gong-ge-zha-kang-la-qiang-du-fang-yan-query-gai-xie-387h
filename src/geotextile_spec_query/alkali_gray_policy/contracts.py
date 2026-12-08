"""耐碱策略优先级仲裁与高碱土层阻断凭证契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import List, Optional


class PolicyTier(IntEnum):
    """仲裁优先级：手动禁用(300) > 灰度生效(200) > 基线(100)。"""

    BASELINE = 100
    GRAY_CANARY = 200
    MANUAL_DISABLE = 300


class PolicyAction(str, Enum):
    ALLOW = "ALLOW"
    DOWNGRADE = "DOWNGRADE"
    BLOCK = "BLOCK"


@dataclass(frozen=True)
class SoilContext:
    """路基土层化学环境上下文。"""

    soil_env: str
    soil_ph: float
    gray_bucket: int = 0
    gray_threshold: int = 0


@dataclass(frozen=True)
class PolicyRule:
    """单条耐碱策略规则。"""

    rule_id: str
    tier: PolicyTier
    polymer: str
    soil_env: str
    min_ph: float
    max_ph: float
    action: PolicyAction
    reason_code: str
    detail: str
    enabled: bool = True


@dataclass(frozen=True)
class ConflictRecord:
    """多规则同时命中同一对象时的仲裁冲突明细。"""

    winning_rule_id: str
    winning_tier: str
    overridden_rule_id: str
    overridden_tier: str
    overridden_action: str


@dataclass(frozen=True)
class AlkaliBlockVoucher:
    """高碱或湿陷性土层错配阻断凭证。"""

    blocked_polymer: str
    soil_env: str
    soil_ph: float
    reason_code: str
    winning_rule_id: str
    recommended_substitutes: List[str]
    detail: str


@dataclass
class AlkaliDecision:
    """耐碱策略仲裁终裁结果。"""

    polymer: str
    action: PolicyAction
    winning_rule: Optional[PolicyRule]
    matched_rules: List[PolicyRule] = field(default_factory=list)
    conflicts: List[ConflictRecord] = field(default_factory=list)
    voucher: Optional[AlkaliBlockVoucher] = None
    recommended_substitutes: List[str] = field(default_factory=list)
    config_hash: str = "baseline"
    cache_hit: bool = False
