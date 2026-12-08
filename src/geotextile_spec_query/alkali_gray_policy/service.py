"""高碱/湿陷性土层阻断与灰度词典优先级仲裁服务。"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .contracts import (
    AlkaliBlockVoucher,
    AlkaliDecision,
    ConflictParty,
    ConflictRecord,
    IntervalConflictRecord,
    PolicyAction,
    PolicyRule,
    PolicyTier,
    RESOLVED_BY_PRECISION,
    RESOLVED_BY_TIER,
    UNRESOLVED_SAME_LEVEL,
    SoilContext,
)

#: 酸碱区间重叠且同层级禁令效力无法认定时的暂缓放行原因码。
INTERVAL_CONFLICT_HOLD_REASON = "ACID_ALKALI_INTERVAL_CONFLICT_HOLD"
INTERVAL_CONFLICT_HOLD_WINNER = "UNRESOLVED_SAME_LEVEL_CONFLICT"

DEFAULT_ALKALI_RULES: Tuple[PolicyRule, ...] = (
    PolicyRule(
        rule_id="BASE-EGA-HIGH-ALKALI",
        tier=PolicyTier.BASELINE,
        polymer="EGA",
        soil_env="lime_subgrade",
        min_ph=9.0,
        max_ph=14.0,
        action=PolicyAction.BLOCK,
        reason_code="HIGH_ALKALI_GLASS_BLOCKED",
        detail="无耐碱涂覆常规玻纤格栅在高碱石灰土层存在硅氧键溶蚀风险",
    ),
    PolicyRule(
        rule_id="BASE-EGA-CEMENT",
        tier=PolicyTier.BASELINE,
        polymer="EGA",
        soil_env="cement_stabilized",
        min_ph=9.5,
        max_ph=14.0,
        action=PolicyAction.BLOCK,
        reason_code="CEMENT_ALKALI_GLASS_BLOCKED",
        detail="水泥稳定层强碱环境阻断常规玻纤格栅",
    ),
    PolicyRule(
        rule_id="BASE-EGA-SALINE",
        tier=PolicyTier.BASELINE,
        polymer="EGA",
        soil_env="saline_alkali",
        min_ph=8.8,
        max_ph=14.0,
        action=PolicyAction.BLOCK,
        reason_code="SALINE_ALKALI_GLASS_BLOCKED",
        detail="盐渍碱土层禁止未覆膜玻纤格栅",
    ),
    PolicyRule(
        rule_id="BASE-PET-STRONG-ALKALI",
        tier=PolicyTier.BASELINE,
        polymer="PET",
        soil_env="cement_stabilized",
        min_ph=10.5,
        max_ph=14.0,
        action=PolicyAction.BLOCK,
        reason_code="PET_HYDROLYSIS_RISK",
        detail="强碱水泥土层(pH>=10.5)下聚酯涤纶存在酯键水解风险",
    ),
    PolicyRule(
        rule_id="BASE-EGA-LOESS",
        tier=PolicyTier.BASELINE,
        polymer="EGA",
        soil_env="collapsible_loess",
        min_ph=7.5,
        max_ph=10.0,
        action=PolicyAction.DOWNGRADE,
        reason_code="COLLAPSIBLE_LOESS_MODULUS_GUARD",
        detail="湿陷性黄土沉降变形较大，低延伸率玻纤易脆断，优先改写至经编PET或钢塑GSB",
    ),
    PolicyRule(
        rule_id="BASE-PP-ALKALI-ALLOW",
        tier=PolicyTier.BASELINE,
        polymer="PP",
        soil_env="*",
        min_ph=4.5,
        max_ph=12.8,
        action=PolicyAction.ALLOW,
        reason_code="PP_ALKALI_COMPATIBLE",
        detail="聚丙烯单双向格栅具备耐碱稳定性",
    ),
    PolicyRule(
        rule_id="BASE-GSB-ALKALI-ALLOW",
        tier=PolicyTier.BASELINE,
        polymer="GSB",
        soil_env="*",
        min_ph=4.5,
        max_ph=12.5,
        action=PolicyAction.ALLOW,
        reason_code="GSB_ALKALI_COMPATIBLE",
        detail="聚乙烯包覆钢塑复合格栅耐受常规石灰改良土碱度",
    ),
)

_ACTION_SEVERITY: Dict[PolicyAction, int] = {
    PolicyAction.HOLD: 4,
    PolicyAction.BLOCK: 3,
    PolicyAction.DOWNGRADE: 2,
    PolicyAction.ALLOW: 1,
}

_RESTRICTIVE_ACTIONS = {PolicyAction.BLOCK, PolicyAction.DOWNGRADE, PolicyAction.HOLD}


def _rule_scope_precision(rule: PolicyRule) -> Tuple[int, float]:
    """同层级内的精确度键：精确土层优先、pH 区间越窄越精确。"""
    soil_exact = 1 if rule.soil_env != "*" else 0
    ph_span = max(0.0, rule.max_ph - rule.min_ph)
    return soil_exact, ph_span


def analyze_interval_conflicts(
    matched: Sequence[PolicyRule],
    polymer: str,
    soil_env: str,
    soil_ph: float,
) -> List[IntervalConflictRecord]:
    """对同时命中的规则做酸碱（pH）区间两两重叠分析。

    每条冲突记录写清冲突双方（规则 ID、生效层级数值与名称、动作、pH 区间）、
    重叠区间、裁决依据；同层级同范围且动作相反时标记
    ``UNRESOLVED_SAME_LEVEL``（禁令效力无法认定）。
    """
    records: List[IntervalConflictRecord] = []
    for i, left in enumerate(matched):
        for right in matched[i + 1 :]:
            if left.action == right.action:
                continue
            overlap_lo = max(float(left.min_ph), float(right.min_ph))
            overlap_hi = min(float(left.max_ph), float(right.max_ph))
            if overlap_lo > overlap_hi:
                continue

            party_left = ConflictParty(
                rule_id=left.rule_id,
                tier=left.tier.name,
                tier_level=int(left.tier),
                action=left.action.value,
                min_ph=float(left.min_ph),
                max_ph=float(left.max_ph),
                soil_env=left.soil_env,
                polymer=left.polymer,
                source=getattr(left, "source", "policy"),
            )
            party_right = ConflictParty(
                rule_id=right.rule_id,
                tier=right.tier.name,
                tier_level=int(right.tier),
                action=right.action.value,
                min_ph=float(right.min_ph),
                max_ph=float(right.max_ph),
                soil_env=right.soil_env,
                polymer=right.polymer,
                source=getattr(right, "source", "policy"),
            )

            if left.tier != right.tier:
                winner = left if left.tier > right.tier else right
                resolution = RESOLVED_BY_TIER
                winner_id = winner.rule_id
                hold = False
            else:
                exact_l, span_l = _rule_scope_precision(left)
                exact_r, span_r = _rule_scope_precision(right)
                key_l = (exact_l, -span_l)
                key_r = (exact_r, -span_r)
                if key_l != key_r:
                    winner = left if key_l > key_r else right
                    resolution = RESOLVED_BY_PRECISION
                    winner_id = winner.rule_id
                    hold = False
                else:
                    resolution = UNRESOLVED_SAME_LEVEL
                    winner_id = None
                    hold = True

            records.append(
                IntervalConflictRecord(
                    polymer=polymer,
                    soil_env=soil_env,
                    query_ph=float(soil_ph),
                    overlap_min_ph=overlap_lo,
                    overlap_max_ph=overlap_hi,
                    parties=[party_left, party_right],
                    resolution=resolution,
                    winner_rule_id=winner_id,
                    hold=hold,
                )
            )
    return records

_SAFE_SUBSTITUTES: Dict[str, List[str]] = {
    "lime_subgrade": ["PP", "GSB", "BGA"],
    "cement_stabilized": ["PP", "GSB"],
    "saline_alkali": ["PP", "GSB", "BGA"],
    "collapsible_loess": ["PET", "GSB", "PP"],
    "neutral_clay": ["PET", "PP", "GSB", "EGA"],
}


class AlkaliGrayPolicyService:
    """确定性优先级仲裁、高碱阻断凭证签发与配置指纹缓存服务。"""

    def __init__(
        self,
        rules: Optional[Sequence[PolicyRule]] = None,
        gray_rollout_pct: int = 0,
    ) -> None:
        self._rules: List[PolicyRule] = list(rules or DEFAULT_ALKALI_RULES)
        self._gray_rollout_pct: int = max(0, min(100, int(gray_rollout_pct)))
        self._active_config_hash: str = "baseline"
        self._decision_cache: Dict[Tuple[str, str, str, float, bool], AlkaliDecision] = {}
        self.invalidation_count: int = 0

    def set_rules(
        self,
        rules: Sequence[PolicyRule],
        gray_rollout_pct: int,
        config_hash: str,
    ) -> None:
        self._rules = list(rules)
        self._gray_rollout_pct = max(0, min(100, int(gray_rollout_pct)))
        self.invalidate_for_config(config_hash)

    def add_rule(self, rule: PolicyRule, config_hash: Optional[str] = None) -> None:
        self._rules = [r for r in self._rules if r.rule_id != rule.rule_id] + [rule]
        self.invalidate_for_config(config_hash or self._active_config_hash)

    def invalidate_for_config(self, new_config_hash: str) -> int:
        """清除所有旧配置指纹下的仲裁缓存条目。"""
        cleared = len(self._decision_cache)
        self._decision_cache.clear()
        self._active_config_hash = new_config_hash
        self.invalidation_count += 1
        return cleared

    def cache_size(self) -> int:
        return len(self._decision_cache)

    def is_gray_active(self, ctx: SoilContext) -> bool:
        # gray_threshold < 0 表示路由层显式关闭灰度层（例如复现旧基线版本）。
        if ctx.gray_threshold < 0:
            return False
        threshold = ctx.gray_threshold if ctx.gray_threshold > 0 else self._gray_rollout_pct
        return threshold > 0 and (ctx.gray_bucket % 100) < threshold

    @staticmethod
    def _specificity_key(rule: PolicyRule) -> Tuple[int, int, int, float, str]:
        """完全与输入列表顺序无关的确定性排序键：层级 > 严格禁令 > 精确土层 > pH 窄度 > 规则ID。"""
        soil_exact = 1 if rule.soil_env != "*" else 0
        ph_span = max(0.0, rule.max_ph - rule.min_ph)
        return (
            int(rule.tier),
            _ACTION_SEVERITY[rule.action],
            soil_exact,
            -ph_span,
            rule.rule_id,
        )

    def evaluate(
        self,
        polymer: str,
        soil_ctx: SoilContext,
        config_hash: Optional[str] = None,
        rules_override: Optional[Sequence[PolicyRule]] = None,
    ) -> AlkaliDecision:
        """执行优先级仲裁（手动禁用 > 灰度生效 > 基线），返回阻断凭证与冲突审计。"""
        poly = polymer.upper()
        cfg_hash = config_hash or self._active_config_hash
        if cfg_hash != self._active_config_hash and rules_override is None:
            self.invalidate_for_config(cfg_hash)

        gray_on = self.is_gray_active(soil_ctx)
        cache_key = (cfg_hash, poly, soil_ctx.soil_env, round(soil_ctx.soil_ph, 3), gray_on)
        if rules_override is None and cache_key in self._decision_cache:
            cached = self._decision_cache[cache_key]
            return AlkaliDecision(
                polymer=cached.polymer,
                action=cached.action,
                winning_rule=cached.winning_rule,
                matched_rules=list(cached.matched_rules),
                conflicts=list(cached.conflicts),
                interval_conflicts=list(cached.interval_conflicts),
                voucher=cached.voucher,
                recommended_substitutes=list(cached.recommended_substitutes),
                config_hash=cached.config_hash,
                cache_hit=True,
                hold_reason=cached.hold_reason,
            )

        pool: Iterable[PolicyRule] = rules_override if rules_override is not None else self._rules
        matched: List[PolicyRule] = []
        for rule in pool:
            if not rule.enabled:
                continue
            if rule.tier == PolicyTier.GRAY_CANARY and not gray_on:
                continue
            if rule.polymer.upper() not in {poly, "*"}:
                continue
            if rule.soil_env not in {soil_ctx.soil_env, "*"}:
                continue
            if not (rule.min_ph <= soil_ctx.soil_ph <= rule.max_ph):
                continue
            matched.append(rule)

        matched_sorted = sorted(matched, key=self._specificity_key, reverse=True)
        substitutes = list(_SAFE_SUBSTITUTES.get(soil_ctx.soil_env, ["PP", "GSB"]))
        if poly in substitutes and matched_sorted and matched_sorted[0].action != PolicyAction.ALLOW:
            substitutes = [s for s in substitutes if s != poly]

        if not matched_sorted:
            decision = AlkaliDecision(
                polymer=poly,
                action=PolicyAction.ALLOW,
                winning_rule=None,
                matched_rules=[],
                conflicts=[],
                voucher=None,
                recommended_substitutes=[poly] + [s for s in substitutes if s != poly],
                config_hash=cfg_hash,
                cache_hit=False,
            )
            if rules_override is None:
                self._decision_cache[cache_key] = decision
            return decision

        winner = matched_sorted[0]
        interval_conflicts = analyze_interval_conflicts(
            matched_sorted, poly, soil_ctx.soil_env, soil_ctx.soil_ph
        )
        top_tier_level = max(int(r.tier) for r in matched_sorted)
        unresolved_top = [
            rec
            for rec in interval_conflicts
            if rec.resolution == UNRESOLVED_SAME_LEVEL
            and rec.parties
            and max(p.tier_level for p in rec.parties) == top_tier_level
        ]

        # 同一最高生效层级内出现范围等价、动作相反的重叠禁令/放行规则，
        # 层级与精确度都无法认定禁令效力 -> 暂缓放行并签发冲突审计凭证。
        if unresolved_top or winner.action == PolicyAction.HOLD:
            if unresolved_top:
                hold_reason = (
                    "同一生效层级内酸碱(pH)区间重叠且禁令/放行动作冲突，"
                    "无法认定禁令效力，暂缓放行并转人工逐条核验"
                )
                hold_winner_id = INTERVAL_CONFLICT_HOLD_WINNER
                hold_reason_code = INTERVAL_CONFLICT_HOLD_REASON
                hold_winning_rule: Optional[PolicyRule] = None
                hold_detail = hold_reason
            else:
                hold_reason = f"规则 {winner.rule_id} 要求暂缓放行（HOLD）"
                hold_winner_id = winner.rule_id
                hold_reason_code = winner.reason_code
                hold_winning_rule = winner
                hold_detail = winner.detail

            hold_voucher = AlkaliBlockVoucher(
                blocked_polymer=poly,
                soil_env=soil_ctx.soil_env,
                soil_ph=soil_ctx.soil_ph,
                reason_code=hold_reason_code,
                winning_rule_id=hold_winner_id,
                recommended_substitutes=[],
                detail=hold_detail,
                conflicts=interval_conflicts,
                hold=True,
            )
            decision = AlkaliDecision(
                polymer=poly,
                action=PolicyAction.HOLD,
                winning_rule=hold_winning_rule,
                matched_rules=matched_sorted,
                conflicts=[],
                interval_conflicts=interval_conflicts,
                voucher=hold_voucher,
                recommended_substitutes=[],
                config_hash=cfg_hash,
                cache_hit=False,
                hold_reason=hold_reason,
            )
            if rules_override is None:
                self._decision_cache[cache_key] = decision
            return decision

        conflicts: List[ConflictRecord] = []
        for other in matched_sorted[1:]:
            if other.action != winner.action or other.tier != winner.tier:
                conflicts.append(
                    ConflictRecord(
                        winning_rule_id=winner.rule_id,
                        winning_tier=winner.tier.name,
                        overridden_rule_id=other.rule_id,
                        overridden_tier=other.tier.name,
                        overridden_action=other.action.value,
                    )
                )

        voucher: Optional[AlkaliBlockVoucher] = None
        if winner.action in {PolicyAction.BLOCK, PolicyAction.DOWNGRADE}:
            voucher = AlkaliBlockVoucher(
                blocked_polymer=poly,
                soil_env=soil_ctx.soil_env,
                soil_ph=soil_ctx.soil_ph,
                reason_code=winner.reason_code,
                winning_rule_id=winner.rule_id,
                recommended_substitutes=substitutes,
                detail=winner.detail,
                conflicts=interval_conflicts,
                hold=False,
            )

        decision = AlkaliDecision(
            polymer=poly,
            action=winner.action,
            winning_rule=winner,
            matched_rules=matched_sorted,
            conflicts=conflicts,
            interval_conflicts=interval_conflicts,
            voucher=voucher,
            recommended_substitutes=substitutes if winner.action != PolicyAction.ALLOW else [poly],
            config_hash=cfg_hash,
            cache_hit=False,
        )
        if rules_override is None:
            self._decision_cache[cache_key] = decision
        return decision
