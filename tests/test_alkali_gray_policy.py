"""alkali_gray_policy 单元测试。"""

from __future__ import annotations

import unittest

from geotextile_spec_query.alkali_gray_policy import (
    AlkaliGrayPolicyService,
    PolicyAction,
    PolicyRule,
    PolicyTier,
    SoilContext,
)


class TestAlkaliGrayPolicy(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = AlkaliGrayPolicyService(gray_rollout_pct=30)

    def test_high_alkali_fiberglass_blocked_with_voucher(self) -> None:
        ctx = SoilContext(soil_env="lime_subgrade", soil_ph=10.6, gray_bucket=10)
        dec = self.svc.evaluate("EGA", ctx, config_hash="v1")
        self.assertEqual(dec.action, PolicyAction.BLOCK)
        self.assertIsNotNone(dec.voucher)
        self.assertEqual(dec.voucher.reason_code, "HIGH_ALKALI_GLASS_BLOCKED")
        self.assertNotIn("EGA", dec.recommended_substitutes)
        self.assertIn("PP", dec.recommended_substitutes)

    def test_priority_arbitration_order_invariant(self) -> None:
        rules = [
            PolicyRule(
                rule_id="BASE-ALLOW",
                tier=PolicyTier.BASELINE,
                polymer="PET",
                soil_env="lime_subgrade",
                min_ph=8.0,
                max_ph=13.0,
                action=PolicyAction.ALLOW,
                reason_code="BASE_PET_ALLOW",
                detail="基线放行",
            ),
            PolicyRule(
                rule_id="GRAY-BLOCK",
                tier=PolicyTier.GRAY_CANARY,
                polymer="PET",
                soil_env="lime_subgrade",
                min_ph=9.5,
                max_ph=13.0,
                action=PolicyAction.BLOCK,
                reason_code="GRAY_PET_BLOCK",
                detail="灰度阻断",
            ),
            PolicyRule(
                rule_id="MANUAL-ALLOW",
                tier=PolicyTier.MANUAL_DISABLE,
                polymer="PET",
                soil_env="lime_subgrade",
                min_ph=9.5,
                max_ph=13.0,
                action=PolicyAction.ALLOW,
                reason_code="MANUAL_SPECIAL_COATED_ALLOW",
                detail="人工特批涂层涤纶放行",
            ),
        ]
        ctx = SoilContext(soil_env="lime_subgrade", soil_ph=10.2, gray_bucket=5, gray_threshold=50)
        dec_forward = self.svc.evaluate("PET", ctx, rules_override=rules)
        dec_reversed = self.svc.evaluate("PET", ctx, rules_override=list(reversed(rules)))
        self.assertEqual(dec_forward.action, PolicyAction.ALLOW)
        self.assertEqual(dec_forward.winning_rule.rule_id, "MANUAL-ALLOW")
        self.assertEqual(dec_reversed.winning_rule.rule_id, "MANUAL-ALLOW")
        self.assertEqual(len(dec_forward.conflicts), len(dec_reversed.conflicts))
        self.assertGreaterEqual(len(dec_forward.conflicts), 1)

    def test_gray_canary_bucket_boundary(self) -> None:
        gray_rule = PolicyRule(
            rule_id="GRAY-PET-LIME",
            tier=PolicyTier.GRAY_CANARY,
            polymer="PET",
            soil_env="lime_subgrade",
            min_ph=9.8,
            max_ph=14.0,
            action=PolicyAction.BLOCK,
            reason_code="GRAY_PET_HYDROLYSIS",
            detail="灰度收紧",
        )
        self.svc.add_rule(gray_rule, config_hash="v2")
        in_gray = self.svc.evaluate("PET", SoilContext("lime_subgrade", 10.1, gray_bucket=29), config_hash="v2")
        out_gray = self.svc.evaluate("PET", SoilContext("lime_subgrade", 10.1, gray_bucket=30), config_hash="v2")
        self.assertEqual(in_gray.action, PolicyAction.BLOCK)
        self.assertEqual(out_gray.action, PolicyAction.ALLOW)

    def test_collapsible_loess_downgrades_fiberglass(self) -> None:
        ctx = SoilContext(soil_env="collapsible_loess", soil_ph=8.2, gray_bucket=0)
        dec = self.svc.evaluate("EGA", ctx, config_hash="v1")
        self.assertEqual(dec.action, PolicyAction.DOWNGRADE)
        self.assertEqual(dec.voucher.reason_code, "COLLAPSIBLE_LOESS_MODULUS_GUARD")
        self.assertIn("PET", dec.recommended_substitutes)

    def test_cement_stabilized_pet_hydrolysis_block(self) -> None:
        ctx = SoilContext(soil_env="cement_stabilized", soil_ph=11.5, gray_bucket=0)
        dec = self.svc.evaluate("PET", ctx, config_hash="v1")
        self.assertEqual(dec.action, PolicyAction.BLOCK)
        self.assertEqual(dec.voucher.reason_code, "PET_HYDROLYSIS_RISK")

    def test_cache_hit_and_config_hash_invalidation(self) -> None:
        ctx = SoilContext(soil_env="lime_subgrade", soil_ph=10.6, gray_bucket=5)
        d1 = self.svc.evaluate("EGA", ctx, config_hash="cfg-a")
        self.assertFalse(d1.cache_hit)
        d2 = self.svc.evaluate("EGA", ctx, config_hash="cfg-a")
        self.assertTrue(d2.cache_hit)
        cleared = self.svc.invalidate_for_config("cfg-b")
        self.assertGreaterEqual(cleared, 1)
        d3 = self.svc.evaluate("EGA", ctx, config_hash="cfg-b")
        self.assertFalse(d3.cache_hit)


if __name__ == "__main__":
    unittest.main()
