"""耐碱词典发版后的格栅检索凭证增强契约测试。

覆盖用户需求叙述中的四条硬约束：
1. 查询级灰度选流：系统按查询身份确定性决定哪些查询先用新版，未命中桶复现旧版；
2. 新灰度与转正都不能冲掉仍生效的人工禁令，重启后人工禁令依旧生效；
3. 回滚/重启后失效旧凭证按当前生效规则重算排序与拦截（谱系可审计）；
4. 酸碱(pH)区间重叠时凭证写清冲突双方与生效层级，效力无法认定的区间暂缓放行(HOLD)。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from geotextile_spec_query.alkali_gray_policy import (
    INTERVAL_CONFLICT_HOLD_REASON,
    AlkaliGrayPolicyService,
    GrayRoute,
    PolicyAction,
    PolicyRule,
    PolicyTier,
    QueryGrayRouter,
    SoilContext,
)
from geotextile_spec_query.cli import main as cli_main
from geotextile_spec_query.http_api import create_app
from geotextile_spec_query.orchestrator import GeogridQueryOrchestrator


def make_orch(tmp: Path, name: str = "flow") -> GeogridQueryOrchestrator:
    return GeogridQueryOrchestrator(
        db_path=str(tmp / f"{name}.sqlite3"),
        ledger_path=str(tmp / f"{name}_ledger.json"),
    )


class TestQueryGrayRouter(unittest.TestCase):
    def setUp(self) -> None:
        self.router = QueryGrayRouter()

    def test_bucket_is_deterministic_and_stable_across_calls(self) -> None:
        b1 = QueryGrayRouter.bucket_for_query("Q-101")
        b2 = QueryGrayRouter.bucket_for_query("Q-101")
        b3 = QueryGrayRouter.bucket_for_query("Q-102")
        self.assertEqual(b1, b2)
        self.assertTrue(0 <= b1 < 100)
        self.assertNotEqual(b1, b3)

    def test_canary_bucket_boundary_decides_new_vs_old(self) -> None:
        in_new = self.router.decide("q", gray_pct=30, mode="CANARY", gray_bucket=29)
        out_old = self.router.decide("q", gray_pct=30, mode="CANARY", gray_bucket=30)
        self.assertEqual(in_new.route, GrayRoute.NEW_CANARY)
        self.assertTrue(in_new.use_new_version)
        self.assertEqual(out_old.route, GrayRoute.BASELINE_FALLBACK)
        self.assertFalse(out_old.use_new_version)

    def test_missing_bucket_derives_from_query_identity(self) -> None:
        d1 = self.router.decide("same-query", gray_pct=100, mode="CANARY")
        d2 = self.router.decide("same-query", gray_pct=100, mode="CANARY")
        self.assertEqual(d1.bucket, d2.bucket)
        self.assertEqual(d1.route, GrayRoute.NEW_CANARY)

    def test_promote_full_release_and_rollback_routes(self) -> None:
        promoted = self.router.decide("q", gray_pct=100, mode="BASELINE", gray_bucket=99)
        self.assertEqual(promoted.route, GrayRoute.FULL_RELEASE)
        rollback = self.router.decide("q", gray_pct=0, mode="ROLLBACK")
        self.assertEqual(rollback.route, GrayRoute.ROLLBACK_CURRENT)
        stable = self.router.decide("q", gray_pct=0, mode="BASELINE")
        self.assertEqual(stable.route, GrayRoute.BASELINE_STABLE)

    def test_partition_batches_queries_in_input_order(self) -> None:
        queries = [
            {"query_id": "Q-A", "query": "a"},
            {"query_id": "Q-B", "query": "b", "gray_bucket": 5},
            "plain-query",
        ]
        plan = self.router.partition(queries, gray_pct=50, mode="CANARY")
        total = len(plan["new_version"]) + len(plan["baseline_reproduction"])
        self.assertEqual(total, 3)
        selected = self.router.select_new_version_queries(
            [{"query_id": "Q-IN", "gray_bucket": 1}, {"query_id": "Q-OUT", "gray_bucket": 90}],
            gray_pct=50,
        )
        self.assertEqual([d.query_key for d in selected], ["Q-IN"])


class TestIntervalOverlapHoldArbitration(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = AlkaliGrayPolicyService(gray_rollout_pct=0)

    def _manual_pair(self, action_a: PolicyAction, action_b: PolicyAction,
                     span_a=(9.0, 11.0), span_b=(9.0, 11.0)):
        return [
            PolicyRule(
                rule_id="MAN-A", tier=PolicyTier.MANUAL_DISABLE, polymer="PET",
                soil_env="lime_subgrade", min_ph=span_a[0], max_ph=span_a[1],
                action=action_a, reason_code="MAN_A", detail="人工A", source="manual_review",
            ),
            PolicyRule(
                rule_id="MAN-B", tier=PolicyTier.MANUAL_DISABLE, polymer="PET",
                soil_env="lime_subgrade", min_ph=span_b[0], max_ph=span_b[1],
                action=action_b, reason_code="MAN_B", detail="人工B", source="manual_review",
            ),
        ]

    def test_same_level_contradictory_overlap_holds(self) -> None:
        rules = self._manual_pair(PolicyAction.BLOCK, PolicyAction.ALLOW)
        ctx = SoilContext("lime_subgrade", 10.0, gray_bucket=0, gray_threshold=0)
        dec = self.svc.evaluate("PET", ctx, config_hash="h", rules_override=rules)
        self.assertEqual(dec.action, PolicyAction.HOLD)
        self.assertIsNone(dec.winning_rule)
        self.assertIsNotNone(dec.voucher)
        self.assertTrue(dec.voucher.hold)
        self.assertEqual(dec.voucher.reason_code, INTERVAL_CONFLICT_HOLD_REASON)
        self.assertEqual(len(dec.interval_conflicts), 1)
        conflict = dec.interval_conflicts[0]
        self.assertTrue(conflict.hold)
        self.assertEqual(conflict.resolution, "UNRESOLVED_SAME_LEVEL")
        self.assertEqual(
            sorted(p.rule_id for p in conflict.parties), ["MAN-A", "MAN-B"]
        )
        self.assertEqual({p.tier for p in conflict.parties}, {"MANUAL_DISABLE"})
        self.assertEqual({p.tier_level for p in conflict.parties}, {300})
        self.assertEqual(conflict.overlap_min_ph, 9.0)
        self.assertEqual(conflict.overlap_max_ph, 11.0)
        # 输入顺序反转不改变终裁与冲突双方。
        dec_rev = self.svc.evaluate(
            "PET", ctx, config_hash="h", rules_override=list(reversed(rules))
        )
        self.assertEqual(dec_rev.action, PolicyAction.HOLD)
        self.assertEqual(
            sorted(p.rule_id for p in dec_rev.interval_conflicts[0].parties),
            ["MAN-A", "MAN-B"],
        )

    def test_same_level_precision_break_still_arbitrates(self) -> None:
        # 一条精确窄区间禁令 vs 一条宽区间放行：精确度可分，不 HOLD。
        rules = self._manual_pair(
            PolicyAction.BLOCK, PolicyAction.ALLOW,
            span_a=(9.5, 10.5), span_b=(4.5, 13.0),
        )
        ctx = SoilContext("lime_subgrade", 10.0, gray_bucket=0)
        dec = self.svc.evaluate("PET", ctx, config_hash="h", rules_override=rules)
        self.assertNotEqual(dec.action, PolicyAction.HOLD)
        self.assertEqual(dec.winning_rule.rule_id, "MAN-A")
        self.assertEqual(dec.interval_conflicts[0].resolution, "RESOLVED_BY_PRECISION")

    def test_cross_tier_overlap_documents_parties_and_hierarchy(self) -> None:
        rules = [
            PolicyRule(
                rule_id="GRAY-BLOCK", tier=PolicyTier.GRAY_CANARY, polymer="PET",
                soil_env="lime_subgrade", min_ph=9.0, max_ph=14.0,
                action=PolicyAction.BLOCK, reason_code="G", detail="灰度",
            ),
            PolicyRule(
                rule_id="MAN-ALLOW", tier=PolicyTier.MANUAL_DISABLE, polymer="PET",
                soil_env="lime_subgrade", min_ph=9.0, max_ph=11.0,
                action=PolicyAction.ALLOW, reason_code="M", detail="人工特批",
            ),
        ]
        ctx = SoilContext("lime_subgrade", 10.1, gray_bucket=5, gray_threshold=50)
        dec = self.svc.evaluate("PET", ctx, config_hash="h", rules_override=rules)
        self.assertEqual(dec.action, PolicyAction.ALLOW)
        self.assertEqual(dec.winning_rule.rule_id, "MAN-ALLOW")
        conflict = dec.interval_conflicts[0]
        self.assertEqual(conflict.resolution, "RESOLVED_BY_TIER")
        self.assertEqual(conflict.winner_rule_id, "MAN-ALLOW")
        tiers = {p.rule_id: (p.tier, p.tier_level) for p in conflict.parties}
        self.assertEqual(tiers["MAN-ALLOW"], ("MANUAL_DISABLE", 300))
        self.assertEqual(tiers["GRAY-BLOCK"], ("GRAY_CANARY", 200))


class TestManualBansSurviveReleasesAndRestart(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_manual_allow_survives_new_canary_promote_and_restart(self) -> None:
        orch = make_orch(self.tmp_path, "manual")
        try:
            orch.publish_canary("v1.1-gray", expected_version=1, gray_pct=50)
            orch.set_manual_override(
                rule_id="MAN-ALLOW-PET-COATED", polymer="PET",
                soil_env="lime_subgrade", min_ph=9.0, max_ph=11.0,
                action="ALLOW", reason_code="MANUAL_COATED_PET_APPROVED",
                detail="特批高耐碱覆膜涤纶", expected_version=2,
            )
            r1 = orch.rewrite_and_verify(
                "双向涤纶 80×80 kN/m", "lime_subgrade", 10.1, gray_bucket=10
            )
            self.assertEqual(r1["alkali_policy"]["action"], "ALLOW")
            self.assertEqual(r1["alkali_policy"]["winning_rule_id"], "MAN-ALLOW-PET-COATED")

            # 新灰度携带更严的新版阻断词，不得冲掉仍生效的人工放行禁令。
            new_state = orch.publish_canary(
                "v2-new-words", expected_version=3, gray_pct=50,
                extra_rules=[{
                    "rule_id": "GRAY-NEW-PET-STRICT", "tier": "GRAY_CANARY",
                    "polymer": "PET", "soil_env": "lime_subgrade",
                    "min_ph": 9.0, "max_ph": 14.0, "action": "BLOCK",
                    "reason_code": "GRAY_NEW_PET_BLOCKED", "detail": "新版收紧",
                }],
            )
            self.assertEqual(new_state.active_version_seq, 4)
            carried = orch.dict_hub.get_version(4).payload["manual_overrides"]
            self.assertIn("MAN-ALLOW-PET-COATED", [r["rule_id"] for r in carried])

            r2 = orch.rewrite_and_verify(
                "双向涤纶 80×80 kN/m", "lime_subgrade", 10.1, gray_bucket=10
            )
            self.assertEqual(r2["alkali_policy"]["action"], "ALLOW")
            self.assertEqual(r2["alkali_policy"]["winning_rule_id"], "MAN-ALLOW-PET-COATED")

            # 转正同样不得冲掉人工禁令。
            prom = orch.promote_to_baseline(expected_version=4)
            self.assertEqual(prom.mode.value, "BASELINE")
            r3 = orch.rewrite_and_verify(
                "双向涤纶 80×80 kN/m", "lime_subgrade", 10.1, gray_bucket=10
            )
            self.assertEqual(r3["alkali_policy"]["action"], "ALLOW")
            self.assertEqual(r3["alkali_policy"]["winning_rule_id"], "MAN-ALLOW-PET-COATED")
            bans = orch.list_manual_bans(active_only=True)
            self.assertEqual([b["rule_id"] for b in bans], ["MAN-ALLOW-PET-COATED"])
            orch.close()

            # 重启：SQLite 人工禁令表 + 生效版本快照恢复，禁令依旧裁决。
            restarted = make_orch(self.tmp_path, "manual")
            try:
                self.assertIn(
                    "MAN-ALLOW-PET-COATED",
                    [b["rule_id"] for b in restarted.list_manual_bans(active_only=True)],
                )
                r4 = restarted.rewrite_and_verify(
                    "双向涤纶 80×80 kN/m", "lime_subgrade", 10.1, gray_bucket=10
                )
                self.assertEqual(r4["alkali_policy"]["action"], "ALLOW")
                self.assertEqual(r4["alkali_policy"]["winning_rule_id"], "MAN-ALLOW-PET-COATED")
            finally:
                restarted.close()
        finally:
            try:
                orch.close()
            except Exception:
                pass
            self.tmp.cleanup()

    def test_manual_block_survives_canary_that_relaxes_words(self) -> None:
        orch = make_orch(self.tmp_path, "ban")
        try:
            orch.set_manual_override(
                rule_id="MAN-BAN-EGA-SITE", polymer="EGA",
                soil_env="lime_subgrade", min_ph=9.0, max_ph=14.0,
                action="BLOCK", reason_code="MANUAL_EGA_SITE_BAN",
                detail="人工逐条核清的工地禁令", expected_version=1,
            )
            orch.publish_canary("v-relax", expected_version=2, gray_pct=100)
            r = orch.rewrite_and_verify(
                "双项波纤格栅 50×50 kN/m 石灰土", "lime_subgrade", 10.6, gray_bucket=0
            )
            self.assertEqual(r["alkali_policy"]["action"], "BLOCK")
            self.assertEqual(r["alkali_policy"]["winning_rule_id"], "MAN-BAN-EGA-SITE")
            self.assertEqual(r["voucher"]["alkali_voucher"]["winning_rule_id"], "MAN-BAN-EGA-SITE")
        finally:
            orch.close()


class TestQueryLevelGrayRoutingEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_out_of_bucket_reproduces_old_version_in_bucket_uses_new(self) -> None:
        orch = make_orch(self.tmp_path, "route")
        try:
            orch.publish_canary(
                "v-new-pet-ph93", expected_version=1, gray_pct=30,
                extra_rules=[{
                    "rule_id": "GRAY-NEW-PET-PH93", "tier": "GRAY_CANARY",
                    "polymer": "PET", "soil_env": "lime_subgrade",
                    "min_ph": 9.0, "max_ph": 14.0, "action": "BLOCK",
                    "reason_code": "GRAY_NEW_PET_PH93_BLOCKED", "detail": "新版 pH9.3 收紧",
                }],
            )
            active_hash = orch.dict_hub.get_state().config_hash
            baseline_hash = orch.dict_hub.get_version(1).config_hash

            old_route = orch.rewrite_and_verify(
                "双向涤纶格栅 80×80 kN/m", "lime_subgrade", 9.3, gray_bucket=50
            )
            self.assertEqual(old_route["gray_route"]["route"], "BASELINE_FALLBACK")
            self.assertEqual(old_route["gray_route"]["rule_config_hash"], baseline_hash)
            self.assertEqual(old_route["alkali_policy"]["action"], "ALLOW")

            new_route = orch.rewrite_and_verify(
                "双向涤纶格栅 80×80 kN/m", "lime_subgrade", 9.3, gray_bucket=10
            )
            self.assertEqual(new_route["gray_route"]["route"], "NEW_CANARY")
            self.assertEqual(new_route["gray_route"]["rule_config_hash"], active_hash)
            self.assertEqual(new_route["alkali_policy"]["action"], "BLOCK")
            self.assertEqual(
                new_route["alkali_policy"]["winning_rule_id"], "GRAY-NEW-PET-PH93"
            )

            # 不显式给桶时，系统按查询标识确定性选流，且结果可复现。
            auto1 = orch.rewrite_and_verify(
                "双向涤纶格栅 80×80 kN/m", "lime_subgrade", 7.0, query_id="Q-AUTO-1"
            )
            auto2 = orch.rewrite_and_verify(
                "双向涤纶格栅 80×80 kN/m", "lime_subgrade", 7.0, query_id="Q-AUTO-1"
            )
            self.assertEqual(
                auto1["gray_route"]["bucket"], auto2["gray_route"]["bucket"]
            )
            self.assertIn(auto1["gray_route"]["route"], {"NEW_CANARY", "BASELINE_FALLBACK"})
        finally:
            orch.close()

    def test_gray_plan_and_routes_exposed_over_http(self) -> None:
        app = create_app(
            db_path=str(self.tmp_path / "http_route.sqlite3"),
            ledger_path=str(self.tmp_path / "http_route_ledger.json"),
        )
        try:
            code, routes = app.dispatch("GET", "/routes")
            self.assertEqual(code, 200)
            paths = {r["path"] for r in routes["routes"]}
            self.assertIn("/api/dict/gray-plan", paths)
            self.assertIn("/api/ledger/reconcile", paths)
            self.assertIn("/api/dict/manual-bans", paths)

            code, plan = app.dispatch("POST", "/api/dict/gray-plan", {
                "queries": [
                    {"query_id": "Q1", "gray_bucket": 1},
                    {"query_id": "Q2", "gray_bucket": 80},
                ],
            })
            self.assertEqual(code, 200)
            self.assertEqual(plan["gray_pct"], 0)  # 初始 BASELINE 无灰度
            self.assertIn("new_version", plan)

            code, bans = app.dispatch("GET", "/api/dict/manual-bans")
            self.assertEqual(code, 200)
            self.assertEqual(bans["manual_bans"], [])
        finally:
            app.orchestrator.close()


class TestOverlapHoldCredentialEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_contradictory_manual_bans_hold_and_credential_lists_both_parties(self) -> None:
        ledger_path = self.tmp_path / "hold_ledger.json"
        orch = GeogridQueryOrchestrator(
            db_path=str(self.tmp_path / "hold.sqlite3"),
            ledger_path=str(ledger_path),
        )
        try:
            orch.publish_canary("v-gray-50", expected_version=1, gray_pct=50)
            orch.set_manual_override(
                rule_id="MAN-PET-BLOCK-OVERLAP", polymer="PET",
                soil_env="lime_subgrade", min_ph=9.0, max_ph=11.0,
                action="BLOCK", reason_code="MANUAL_PET_BLOCK_A",
                detail="人工禁令A：重叠区间禁涤纶", expected_version=2,
            )
            orch.set_manual_override(
                rule_id="MAN-PET-ALLOW-OVERLAP", polymer="PET",
                soil_env="lime_subgrade", min_ph=9.0, max_ph=11.0,
                action="ALLOW", reason_code="MANUAL_PET_ALLOW_B",
                detail="人工禁令B：同区间特批放行", expected_version=3,
            )
            res = orch.rewrite_and_verify(
                "双向涤纶格栅 80×80 kN/m", "lime_subgrade", 10.0, gray_bucket=10
            )
            self.assertEqual(res["alkali_policy"]["action"], "HOLD")
            self.assertTrue(res["alkali_policy"]["hold"])
            self.assertEqual(res["release_decision"], "HELD")
            self.assertEqual(res["voucher"]["equivalent_specs"], [])
            self.assertTrue(res["voucher"]["blocked_specs"])

            conflicts = res["alkali_policy"]["interval_conflicts"]
            unresolved = [c for c in conflicts if c["resolution"] == "UNRESOLVED_SAME_LEVEL"]
            self.assertEqual(len(unresolved), 1)
            conflict = unresolved[0]
            party_ids = {p["rule_id"] for p in conflict["parties"]}
            self.assertEqual(
                party_ids, {"MAN-PET-BLOCK-OVERLAP", "MAN-PET-ALLOW-OVERLAP"}
            )
            for party in conflict["parties"]:
                self.assertEqual(party["tier"], "MANUAL_DISABLE")
                self.assertEqual(party["tier_level"], 300)
                self.assertEqual(party["min_ph"], 9.0)
                self.assertEqual(party["max_ph"], 11.0)
            self.assertEqual(conflict["overlap_interval"], [9.0, 11.0])
            # 跨层级冲突（人工放行 vs 灰度阻断）也必须写清双方与生效层级。
            tier_records = [c for c in conflicts if c["resolution"] == "RESOLVED_BY_TIER"]
            self.assertTrue(tier_records)
            cross_parties = {p["rule_id"]: p["tier_level"] for c in tier_records for p in c["parties"]}
            self.assertEqual(cross_parties["MAN-PET-ALLOW-OVERLAP"], 300)
            self.assertEqual(cross_parties["GRAY-PET-LIME-GUARD"], 200)

            # 凭证台账（含原子落盘 JSON）同样写清冲突双方与层级。
            voucher_dict = res["voucher"]
            self.assertEqual(
                voucher_dict["alkali_voucher"]["reason_code"],
                INTERVAL_CONFLICT_HOLD_REASON,
            )
            ledger_conflicts = voucher_dict["alkali_voucher"]["conflicts"]
            ledger_unresolved = [
                c for c in ledger_conflicts if c["resolution"] == "UNRESOLVED_SAME_LEVEL"
            ]
            self.assertEqual(len(ledger_unresolved), 1)
            self.assertEqual(
                {p["rule_id"] for p in ledger_unresolved[0]["parties"]}, party_ids
            )
            saved = json.loads(ledger_path.read_text(encoding="utf-8"))
            held_rows = [
                v for v in saved["vouchers"] if v["alkali_action"] == "HOLD"
            ]
            self.assertEqual(len(held_rows), 1)
            self.assertEqual(held_rows[0]["release_decision"], "HELD")
            self.assertTrue(
                any(c["resolution"] == "UNRESOLVED_SAME_LEVEL" for c in held_rows[0]["interval_conflicts"])
            )
        finally:
            orch.close()

    def test_cross_tier_overlap_credential_carries_parties(self) -> None:
        orch = make_orch(self.tmp_path, "cross")
        try:
            orch.publish_canary("v-gray", expected_version=1, gray_pct=50, extra_rules=[{
                "rule_id": "GRAY-PET-BLOCK-X", "tier": "GRAY_CANARY",
                "polymer": "PET", "soil_env": "lime_subgrade",
                "min_ph": 9.0, "max_ph": 14.0, "action": "BLOCK",
                "reason_code": "GRAY_X", "detail": "灰度冲突方",
            }])
            orch.set_manual_override(
                rule_id="MAN-PET-ALLOW-X", polymer="PET",
                soil_env="lime_subgrade", min_ph=9.5, max_ph=10.5,
                action="ALLOW", reason_code="MAN_X_ALLOW", detail="人工高层级放行",
                expected_version=2,
            )
            res = orch.rewrite_and_verify(
                "双向涤纶格栅 80×80 kN/m", "lime_subgrade", 10.0, gray_bucket=10
            )
            self.assertEqual(res["alkali_policy"]["action"], "ALLOW")
            conflicts = res["voucher"]["interval_conflicts"]
            self.assertTrue(conflicts)
            parties = {p["rule_id"]: p["tier_level"] for c in conflicts for p in c["parties"]}
            self.assertEqual(parties["MAN-PET-ALLOW-X"], 300)
            self.assertEqual(parties["GRAY-PET-BLOCK-X"], 200)
        finally:
            orch.close()


class TestStaleVoucherRecompute(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.db = str(self.tmp_path / "recon.sqlite3")
        self.ledger = str(self.tmp_path / "recon_ledger.json")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_rollback_recomputes_stale_vouchers_with_lineage(self) -> None:
        orch = GeogridQueryOrchestrator(db_path=self.db, ledger_path=self.ledger)
        try:
            # 基线期：PET 石灰土 pH10.1 无基线阻断规则 -> ALLOW 凭证 V0(H1)。
            q0 = "双向涤纶格栅 80×80 kN/m"
            v0 = orch.rewrite_and_verify(
                q0, "lime_subgrade", 10.1, gray_bucket=10
            )
            self.assertEqual(v0["alkali_policy"]["action"], "ALLOW")
            h1 = v0["voucher"]["config_hash"]
            v0_id = v0["voucher"]["voucher_id"]

            # 灰度新版加入 pH>=9 的 PET 阻断（pct=100 全量灰度）-> BLOCK 凭证 Vc(H2)。
            canary = orch.publish_canary(
                "v-strict", expected_version=1, gray_pct=100, extra_rules=[{
                    "rule_id": "GRAY-STRICT-PET", "tier": "GRAY_CANARY",
                    "polymer": "PET", "soil_env": "lime_subgrade",
                    "min_ph": 9.0, "max_ph": 14.0, "action": "BLOCK",
                    "reason_code": "GRAY_STRICT_PET_BLOCKED", "detail": "严格新版",
                }],
            )
            h2 = canary.config_hash
            qc = "经编涤纶格栅 80×80 kN/m 石灰土路基"
            vc = orch.rewrite_and_verify(
                qc, "lime_subgrade", 10.1, gray_bucket=10
            )
            self.assertEqual(vc["alkali_policy"]["action"], "BLOCK")
            vc_id = vc["voucher"]["voucher_id"]

            # 回滚到 seq1 稳定基线：包装器自动按当前规则重算全部失效凭证。
            rb = orch.rollback_to_baseline(expected_version=2)
            rb_report = getattr(rb, "reconciliation")
            self.assertIsNotNone(rb_report)
            self.assertEqual(rb_report["scanned_stale"], 2)
            self.assertEqual(rb_report["recomputed"], 2)
            self.assertGreaterEqual(rb_report["action_changed"], 1)
            rb_hash = rb.config_hash

            ledger_rows = {v.voucher_id: v for v in orch.ledger.all_vouchers()}
            self.assertEqual(ledger_rows[v0_id].voucher_status, "SUPERSEDED")
            self.assertEqual(ledger_rows[vc_id].voucher_status, "SUPERSEDED")
            recomputed = [v for v in orch.ledger.all_vouchers() if v.voucher_status == "RECOMPUTED"]
            self.assertEqual(len(recomputed), 2)
            self.assertTrue(all(v.config_hash == rb_hash for v in recomputed))
            # 回滚后当前规则下同一查询恢复 ALLOW，排序结果也被重算。
            after = orch.rewrite_and_verify(
                "双向涤纶格栅 80×80 kN/m", "lime_subgrade", 10.1, gray_bucket=10
            )
            self.assertEqual(after["alkali_policy"]["action"], "ALLOW")
            orch.close()

            # 重启：台账与 SQLite 恢复，已重算凭证保持当前指纹，启动重算幂等无新增。
            restarted = GeogridQueryOrchestrator(db_path=self.db, ledger_path=self.ledger)
            try:
                self.assertEqual(restarted.startup_reconcile_report["scanned_stale"], 0)
                report = restarted.reconcile_stale_vouchers(reason="manual")
                self.assertEqual(report["scanned_stale"], 0)
                saved = json.loads(Path(self.ledger).read_text(encoding="utf-8"))
                statuses = [v["voucher_status"] for v in saved["vouchers"]]
                self.assertIn("RECOMPUTED", statuses)
                self.assertIn("SUPERSEDED", statuses)
            finally:
                restarted.close()
        finally:
            try:
                orch.close()
            except Exception:
                pass

    def test_restart_auto_reconciles_old_hash_voucher(self) -> None:
        orch1 = GeogridQueryOrchestrator(db_path=self.db, ledger_path=self.ledger)
        try:
            first = orch1.rewrite_and_verify(
                "双向涤纶格栅 80×80 kN/m", "lime_subgrade", 10.1, gray_bucket=10
            )
            old_id = first["voucher"]["voucher_id"]
            # 直接推进词典到严格灰度（模拟发版后未逐凭证重算的状态）。
            orch1.publish_canary(
                "v-strict-2", expected_version=1, gray_pct=100, extra_rules=[{
                    "rule_id": "GRAY-STRICT-PET-2", "tier": "GRAY_CANARY",
                    "polymer": "PET", "soil_env": "lime_subgrade",
                    "min_ph": 9.0, "max_ph": 14.0, "action": "BLOCK",
                    "reason_code": "GRAY_STRICT_PET_2", "detail": "严格新版2",
                }],
            )
            orch1.close()

            orch2 = GeogridQueryOrchestrator(db_path=self.db, ledger_path=self.ledger)
            try:
                report = orch2.startup_reconcile_report
                self.assertGreaterEqual(report["recomputed"], 1)
                old = orch2.ledger.get_voucher(old_id)
                self.assertEqual(old.voucher_status, "SUPERSEDED")
                new_rows = [v for v in orch2.ledger.all_vouchers() if v.voucher_status == "RECOMPUTED"]
                self.assertTrue(new_rows)
                changed = [it for it in report["items"] if it["old_voucher_id"] == old_id]
                self.assertTrue(changed)
                self.assertEqual(changed[0]["new_action"], "BLOCK")
                fresh = orch2.rewrite_and_verify(
                    "双向涤纶格栅 80×80 kN/m", "lime_subgrade", 10.1, gray_bucket=10
                )
                self.assertEqual(fresh["alkali_policy"]["action"], "BLOCK")
            finally:
                orch2.close()
        finally:
            try:
                orch1.close()
            except Exception:
                pass

    def test_http_reconcile_endpoint_and_dry_run(self) -> None:
        app = create_app(db_path=self.db, ledger_path=self.ledger)
        try:
            code, _ = app.dispatch("POST", "/api/rewrite/execute", {
                "query": "双向涤纶格栅 80×80 kN/m",
                "soil_env": "lime_subgrade", "soil_ph": 10.1, "gray_bucket": 10,
            })
            self.assertEqual(code, 200)
            code, canary = app.dispatch("POST", "/api/dict/canary", {
                "version_tag": "v-http-strict", "expected_version": 1, "gray_pct": 100,
                "extra_rules": [{
                    "rule_id": "GRAY-HTTP-STRICT", "tier": "GRAY_CANARY",
                    "polymer": "PET", "soil_env": "lime_subgrade",
                    "min_ph": 9.0, "max_ph": 14.0, "action": "BLOCK",
                    "reason_code": "GRAY_HTTP_STRICT", "detail": "HTTP严格",
                }],
            })
            self.assertEqual(code, 200, canary)
            code, recon_dry = app.dispatch("POST", "/api/ledger/reconcile", {"dry_run": True})
            self.assertEqual(code, 200)
            self.assertGreaterEqual(recon_dry["scanned_stale"], 1)
            self.assertTrue(recon_dry["dry_run"])
            # dry-run 不得产生 RECOMPUTED 落账。
            self.assertEqual(
                sum(1 for v in app.orchestrator.ledger.all_vouchers() if v.voucher_status == "RECOMPUTED"),
                0,
            )
            code, recon = app.dispatch("POST", "/api/ledger/reconcile", {"dry_run": False})
            self.assertEqual(code, 200)
            self.assertGreaterEqual(recon["recomputed"], 1)
        finally:
            app.orchestrator.close()


class TestCliReconcileCommand(unittest.TestCase):
    def test_cli_reconcile_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "cli.sqlite3")
            ledger = str(Path(tmp) / "cli_ledger.json")
            rc = cli_main([
                "--db-path", db, "--ledger-path", ledger,
                "rewrite", "--query", "PP 60×60 kN/m", "--soil", "neutral_clay", "--ph", "7.0",
            ])
            self.assertEqual(rc, 0)
            rc_recon = cli_main(["--db-path", db, "--ledger-path", ledger, "reconcile"])
            self.assertEqual(rc_recon, 0)


if __name__ == "__main__":
    unittest.main()
