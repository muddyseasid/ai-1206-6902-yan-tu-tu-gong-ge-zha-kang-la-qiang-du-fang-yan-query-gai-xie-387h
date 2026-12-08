"""耐碱策略优先级仲裁与高碱土层阻断凭证契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import List, Optional, Tuple


class PolicyTier(IntEnum):
    """仲裁优先级：手动禁用(300) > 灰度生效(200) > 基线(100)。"""

    BASELINE = 100
    GRAY_CANARY = 200
    MANUAL_DISABLE = 300


class PolicyAction(str, Enum):
    ALLOW = "ALLOW"
    DOWNGRADE = "DOWNGRADE"
    BLOCK = "BLOCK"
    # 酸碱（pH）区间重叠且同层级禁令效力无法认定时，暂缓放行、转人工核验。
    HOLD = "HOLD"


class GrayRoute(str, Enum):
    """查询级灰度选流结果：决定本次查询使用哪一版词典。"""

    BASELINE_STABLE = "BASELINE_STABLE"   # 当前即稳定基线（无灰度）
    NEW_CANARY = "NEW_CANARY"             # 命中灰度桶，使用新版灰度词典
    BASELINE_FALLBACK = "BASELINE_FALLBACK"  # 未命中灰度桶，复现上一稳定基线旧版
    FULL_RELEASE = "FULL_RELEASE"         # 新版已全量转正，全部查询使用新版
    ROLLBACK_CURRENT = "ROLLBACK_CURRENT"  # 已回滚，全部查询使用回切后的当前生效版


@dataclass(frozen=True)
class GrayRouteDecision:
    """单条查询的灰度选流凭证要素（确定性、可复现、与输入顺序无关）。"""

    query_key: str
    bucket: int
    gray_pct: int
    route: GrayRoute
    use_new_version: bool
    reason: str
    threshold: int

    def to_dict(self) -> dict:
        return {
            "query_key": self.query_key,
            "bucket": int(self.bucket),
            "gray_pct": int(self.gray_pct),
            "threshold": int(self.threshold),
            "route": self.route.value,
            "use_new_version": bool(self.use_new_version),
            "reason": self.reason,
        }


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
    source: str = "policy"


@dataclass(frozen=True)
class ConflictRecord:
    """多规则同时命中同一对象时的仲裁冲突明细。"""

    winning_rule_id: str
    winning_tier: str
    overridden_rule_id: str
    overridden_tier: str
    overridden_action: str


@dataclass(frozen=True)
class ConflictParty:
    """酸碱（pH）区间重叠冲突中的一方规则及其生效层级。"""

    rule_id: str
    tier: str
    tier_level: int
    action: str
    min_ph: float
    max_ph: float
    soil_env: str
    polymer: str
    source: str = "policy"

    def ph_interval(self) -> Tuple[float, float]:
        return (float(self.min_ph), float(self.max_ph))

    def to_dict(self) -> dict:
        return {
            "rule_id": self.rule_id,
            "tier": self.tier,
            "tier_level": int(self.tier_level),
            "action": self.action,
            "min_ph": float(self.min_ph),
            "max_ph": float(self.max_ph),
            "soil_env": self.soil_env,
            "polymer": self.polymer,
            "source": self.source,
        }


# 区间冲突的裁决依据
RESOLVED_BY_TIER = "RESOLVED_BY_TIER"            # 生效层级不同：高层级优先
RESOLVED_BY_PRECISION = "RESOLVED_BY_PRECISION"  # 同层级但精确度可分：精确键裁决
UNRESOLVED_SAME_LEVEL = "UNRESOLVED_SAME_LEVEL"   # 同层级同范围且动作相反：效力无法认定


@dataclass(frozen=True)
class IntervalConflictRecord:
    """酸碱区间重叠冲突审计：写清冲突双方、各自生效层级、重叠区间与裁决依据。"""

    polymer: str
    soil_env: str
    query_ph: float
    overlap_min_ph: float
    overlap_max_ph: float
    parties: List[ConflictParty]
    resolution: str
    winner_rule_id: Optional[str]
    hold: bool

    def to_dict(self) -> dict:
        return {
            "polymer": self.polymer,
            "soil_env": self.soil_env,
            "query_ph": float(self.query_ph),
            "overlap_interval": [float(self.overlap_min_ph), float(self.overlap_max_ph)],
            "resolution": self.resolution,
            "winner_rule_id": self.winner_rule_id,
            "hold": bool(self.hold),
            "parties": [p.to_dict() for p in self.parties],
        }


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
    conflicts: List[IntervalConflictRecord] = field(default_factory=list)
    hold: bool = False


@dataclass
class AlkaliDecision:
    """耐碱策略仲裁终裁结果。"""

    polymer: str
    action: PolicyAction
    winning_rule: Optional[PolicyRule]
    matched_rules: List[PolicyRule] = field(default_factory=list)
    conflicts: List[ConflictRecord] = field(default_factory=list)
    interval_conflicts: List[IntervalConflictRecord] = field(default_factory=list)
    voucher: Optional[AlkaliBlockVoucher] = None
    recommended_substitutes: List[str] = field(default_factory=list)
    config_hash: str = "baseline"
    cache_hit: bool = False
    hold_reason: Optional[str] = None
