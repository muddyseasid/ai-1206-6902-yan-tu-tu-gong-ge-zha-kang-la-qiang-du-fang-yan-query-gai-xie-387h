"""geogrid_dict_hub 单元测试。"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from geotextile_spec_query.alkali_gray_policy import AlkaliGrayPolicyService, SoilContext
from geotextile_spec_query.geogrid_dict_hub import (
    DictReleaseMode,
    GeogridDictHubService,
    PublishPayload,
    StaleVersionError,
)
from geotextile_spec_query.grid_rewrite_ledger import GridRewriteLedgerService
from geotextile_spec_query.polymer_syngraph import PolymerSyngraphService


class TestGeogridDictHub(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "dict_hub.sqlite3"
        self.syngraph = PolymerSyngraphService()
        self.policy = AlkaliGrayPolicyService(gray_rollout_pct=0)
        self.ledger = GridRewriteLedgerService(Path(self.tmp.name) / "ledger.json")
        self.hub = GeogridDictHubService(
            db_path=self.db_path,
            syngraph_service=self.syngraph,
            policy_service=self.policy,
            ledger_service=self.ledger,
        )

    def tearDown(self) -> None:
        self.hub.close()
        self.tmp.cleanup()

    def test_sqlite_wal_mode_enabled(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        conn.close()
        self.assertEqual(mode.lower(), "wal")

    def test_optimistic_lock_rejects_stale_version(self) -> None:
        st1 = self.hub.get_state()
        self.assertEqual(st1.active_version_seq, 1)
        st2 = self.hub.publish_canary(
            PublishPayload(version_tag="v1.1-gray", expected_version=1, gray_pct=20)
        )
        self.assertEqual(st2.active_version_seq, 2)
        with self.assertRaises(StaleVersionError) as ctx:
            self.hub.publish_canary(
                PublishPayload(version_tag="v1.1-stale", expected_version=1, gray_pct=50)
            )
        self.assertEqual(ctx.exception.actual_version, 2)
        self.assertEqual(ctx.exception.expected_version, 1)

    def test_canary_promote_rollback_lifecycle(self) -> None:
        st_canary = self.hub.publish_canary(
            PublishPayload(version_tag="v1.2-gray", expected_version=1, gray_pct=25)
        )
        self.assertEqual(st_canary.mode, DictReleaseMode.CANARY)
        st_prom = self.hub.promote_to_baseline(expected_version=2)
        self.assertEqual(st_prom.mode, DictReleaseMode.BASELINE)
        self.assertEqual(st_prom.baseline_version_seq, 3)

        st_c2 = self.hub.publish_canary(
            PublishPayload(version_tag="v1.3-bad", expected_version=3, gray_pct=15)
        )
        self.assertEqual(st_c2.active_version_seq, 4)
        st_rb = self.hub.rollback_to_baseline(expected_version=4)
        self.assertEqual(st_rb.mode, DictReleaseMode.ROLLBACK)
        self.assertEqual(st_rb.gray_pct, 0)

    def test_version_change_propagates_cache_invalidation(self) -> None:
        init_hash = self.hub.get_state().config_hash
        self.syngraph.invalidate_for_config(init_hash)
        self.policy.invalidate_for_config(init_hash)
        self.ledger.invalidate_for_config(init_hash)

        self.syngraph.expand_equivalence("EGA", 50, 50, config_hash=init_hash)
        self.policy.evaluate("EGA", SoilContext("lime_subgrade", 10.5, 5), config_hash=init_hash)
        ck = self.ledger.build_cache_key("q1", "lime_subgrade", 10.5, 5, init_hash)
        self.ledger.record_voucher(
            "q1", "q1", "EGA", 50.0, 50.0, ["PP50-50"], ["EGA50-50"],
            "BLOCK", None, "CALIBRATED_ACCEPTED", False, init_hash, 1, cache_key=ck,
        )
        self.assertGreater(self.syngraph.cache_size(), 0)
        self.assertGreater(self.policy.cache_size(), 0)
        self.assertGreater(self.ledger.cache_size(), 0)

        new_state = self.hub.publish_canary(
            PublishPayload(
                version_tag="v2.0-gray",
                expected_version=1,
                gray_pct=40,
                synonym_edges=[{"src": "玻纤", "dst": "EGA", "weight": 1.0}],
            )
        )
        self.assertNotEqual(new_state.config_hash, init_hash)
        self.assertEqual(self.syngraph.cache_size(), 0)
        self.assertEqual(self.policy.cache_size(), 0)
        self.assertEqual(self.ledger.cache_size(), 0)
        self.assertIsNotNone(new_state.last_invalidation)
        self.assertEqual(
            set(new_state.last_invalidation.invalidated_modules.keys()),
            {"polymer_syngraph", "alkali_gray_policy", "grid_rewrite_ledger"},
        )

    def test_invalidation_events_persisted_in_sqlite(self) -> None:
        self.hub.publish_canary(
            PublishPayload(version_tag="v1.1", expected_version=1, gray_pct=10)
        )
        events = self.hub.list_invalidation_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["version_seq"], 2)

    def test_list_versions_tracks_full_history(self) -> None:
        self.hub.publish_canary(PublishPayload(version_tag="v1.1", expected_version=1, gray_pct=15))
        self.hub.promote_to_baseline(expected_version=2)
        versions = self.hub.list_versions()
        self.assertEqual([v.version_seq for v in versions], [1, 2, 3])


if __name__ == "__main__":
    unittest.main()
