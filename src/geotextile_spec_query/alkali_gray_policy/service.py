"""高碱/湿陷性土层阻断与灰度词典优先级仲裁服务。"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .contracts import (
    AlkaliBlockVoucher,
    AlkaliDecision,
    ConflictRecord,
    PolicyAction,
    PolicyRule,
    PolicyTier,
    SoilContext,
)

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
    PolicyAction.BLOCK: 3,
    PolicyAction.DOWNGRADE: 2,
    PolicyAction.ALLOW: 1,
}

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
                voucher=cached.voucher,
                recommended_substitutes=list(cached.recommended_substitutes),
                config_hash=cached.config_hash,
                cache_hit=True,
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
            )

        decision = AlkaliDecision(
            polymer=poly,
            action=winner.action,
            winning_rule=winner,
            matched_rules=matched_sorted,
            conflicts=conflicts,
            voucher=voucher,
            recommended_substitutes=substitutes if winner.action != PolicyAction.ALLOW else [poly],
            config_hash=cfg_hash,
            cache_hit=False,
        )
        if rules_override is None:
            self._decision_cache[cache_key] = decision
        return decision
