"""高碱/湿陷性土层错配阻断与灰度词典优先级仲裁子包。"""

from .contracts import (
    AlkaliBlockVoucher,
    AlkaliDecision,
    ConflictParty,
    ConflictRecord,
    GrayRoute,
    GrayRouteDecision,
    IntervalConflictRecord,
    PolicyAction,
    PolicyRule,
    PolicyTier,
    RESOLVED_BY_PRECISION,
    RESOLVED_BY_TIER,
    UNRESOLVED_SAME_LEVEL,
    SoilContext,
)
from .gray_router import DEFAULT_ROUTER_SALT, GrayRouter, QueryGrayRouter
from .service import (
    DEFAULT_ALKALI_RULES,
    INTERVAL_CONFLICT_HOLD_REASON,
    INTERVAL_CONFLICT_HOLD_WINNER,
    AlkaliGrayPolicyService,
    analyze_interval_conflicts,
)

__all__ = [
    "AlkaliBlockVoucher",
    "AlkaliDecision",
    "AlkaliGrayPolicyService",
    "ConflictParty",
    "ConflictRecord",
    "DEFAULT_ALKALI_RULES",
    "DEFAULT_ROUTER_SALT",
    "GrayRoute",
    "GrayRouteDecision",
    "GrayRouter",
    "INTERVAL_CONFLICT_HOLD_REASON",
    "INTERVAL_CONFLICT_HOLD_WINNER",
    "IntervalConflictRecord",
    "PolicyAction",
    "PolicyRule",
    "PolicyTier",
    "QueryGrayRouter",
    "RESOLVED_BY_PRECISION",
    "RESOLVED_BY_TIER",
    "UNRESOLVED_SAME_LEVEL",
    "SoilContext",
    "analyze_interval_conflicts",
]
