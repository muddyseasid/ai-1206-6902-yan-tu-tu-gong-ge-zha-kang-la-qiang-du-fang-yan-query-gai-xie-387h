"""grid_rewrite_ledger 单元测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from geotextile_spec_query.grid_rewrite_ledger import (
    AlkaliVoucherRecord,
    GridRewriteLedgerService,
)


class TestGridRewriteLedger(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger_path = Path(self.tmp.name) / "vouchers.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_atomic_json_write_and_reload(self) -> None:
        svc = GridRewriteLedgerService(self.ledger_path)
        av = AlkaliVoucherRecord(
            blocked_polymer="EGA",
            soil_env="lime_subgrade",
            soil_ph=10.6,
            reason_code="HIGH_ALKALI_GLASS_BLOCKED",
            winning_rule_id="BASE-EGA-HIGH-ALKALI",
            recommended_substitutes=["PP", "GSB"],
            detail="高碱土层阻断",
        )
        svc.record_voucher(
            "双项波纤 50x50", "双向玻纤 50x50", "EGA", 50.0, 50.0,
            ["PP50-50", "GSB50-50"], ["EGA50-50"], "BLOCK", av,
            "CALIBRATED_ACCEPTED", False, "hash-v1", 1,
        )
        self.assertTrue(self.ledger_path.is_file())
        leftover_temps = [p for p in Path(self.tmp.name).iterdir() if ".tmp." in p.name]
        self.assertEqual(leftover_temps, [])

        reloaded = GridRewriteLedgerService(self.ledger_path)
        vouchers = reloaded.list_vouchers()
        self.assertEqual(len(vouchers), 1)
        self.assertEqual(vouchers[0].config_hash, "hash-v1")
        self.assertEqual(vouchers[0].alkali_voucher.reason_code, "HIGH_ALKALI_GLASS_BLOCKED")

    def test_config_hash_mismatch_rejects_stale_cached_voucher(self) -> None:
        svc = GridRewriteLedgerService(self.ledger_path)
        ck = svc.build_cache_key("PET 80x80", "neutral_clay", 7.1, 0, "hash-1")
        r1 = svc.record_voucher(
            "PET 80x80", "PET 80x80", "PET", 80.0, 80.0, ["PET80-80"], [],
            "ALLOW", None, "CALIBRATED_ACCEPTED", False, "hash-1", 1, cache_key=ck,
        )
        self.assertFalse(r1.cache_hit)
        r2 = svc.record_voucher(
            "PET 80x80", "PET 80x80", "PET", 80.0, 80.0, ["PET80-80"], [],
            "ALLOW", None, "CALIBRATED_ACCEPTED", False, "hash-1", 1, cache_key=ck,
        )
        self.assertTrue(r2.cache_hit)
        self.assertIsNone(svc.lookup_cached(ck, "hash-2"))

    def test_invalidate_for_config_clears_cache(self) -> None:
        svc = GridRewriteLedgerService(self.ledger_path)
        ck = svc.build_cache_key("PP 50x50", "neutral_clay", 7.0, 2, "h1")
        svc.record_voucher(
            "PP 50x50", "PP 50x50", "PP", 50.0, 50.0, ["PP50-50"], [],
            "ALLOW", None, "CALIBRATED_ACCEPTED", False, "h1", 1, cache_key=ck,
        )
        self.assertEqual(svc.cache_size(), 1)
        cleared = svc.invalidate_for_config("h2")
        self.assertEqual(cleared, 1)
        self.assertEqual(svc.cache_size(), 0)

    def test_unwritable_parent_path_degrades_gracefully(self) -> None:
        blocker_file = Path(self.tmp.name) / "regular_file_blocker"
        blocker_file.write_text("not a directory", encoding="utf-8")
        bad_ledger_path = blocker_file / "nested_ledger.json"

        svc = GridRewriteLedgerService(bad_ledger_path)
        res = svc.record_voucher(
            "GSB 120x120", "GSB 120x120", "GSB", 120.0, 120.0, ["GSB120-120"], [],
            "ALLOW", None, "CALIBRATED_ACCEPTED", False, "h1", 1,
        )
        self.assertTrue(res.voucher.disk_degraded)
        self.assertIn("LEDGER_DISK_DEGRADED", res.voucher.warnings)
        self.assertTrue(svc.summarize().disk_degraded)

    def test_summarize_counts_blocked_and_ood(self) -> None:
        svc = GridRewriteLedgerService(self.ledger_path)
        svc.record_voucher(
            "q1", "q1", "EGA", 50.0, 50.0, [], ["EGA50-50"],
            "BLOCK", None, "CALIBRATED_ACCEPTED", False, "h1", 1,
        )
        svc.record_voucher(
            "q2", "q2", "PET", 50.0, 50.0, [], [],
            "ALLOW", None, "OOD_ENERGY_REJECTED", True, "h1", 1,
        )
        summary = svc.summarize()
        self.assertEqual(summary.total_vouchers, 2)
        self.assertEqual(summary.blocked_count, 1)
        self.assertEqual(summary.ood_rejected_count, 1)

    def test_json_snapshot_contains_schema_and_hash(self) -> None:
        svc = GridRewriteLedgerService(self.ledger_path)
        svc.record_voucher(
            "q", "q", "PP", 40.0, 40.0, ["PP40-40"], [],
            "ALLOW", None, "CALIBRATED_ACCEPTED", False, "cfg-xyz", 2,
        )
        data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], "geogrid-rewrite-ledger-v1")
        self.assertEqual(data["active_config_hash"], "cfg-xyz")
        self.assertEqual(data["total_vouchers"], 1)


if __name__ == "__main__":
    unittest.main()
