"""端到端编排、HTTP API 路由与 CLI 集成测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from geotextile_spec_query.cli import main as cli_main
from geotextile_spec_query.http_api import create_app
from geotextile_spec_query.orchestrator import GeogridQueryOrchestrator


class TestEndToEndWorkflow(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "e2e.sqlite3")
        self.ledger_path = str(Path(self.tmp.name) / "e2e_ledger.json")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_demo_and_degraded_end_to_end(self) -> None:
        orch = GeogridQueryOrchestrator(db_path=self.db_path, ledger_path=self.ledger_path)
        try:
            demo_out = orch.run_demo()
            self.assertEqual(demo_out["baseline_count"], 4)
            self.assertEqual(demo_out["canary_state"]["version_seq"], 2)
            self.assertEqual(demo_out["canary_probe_voucher"]["alkali_action"], "BLOCK")

            deg_out = orch.run_degraded()
            self.assertEqual(len(deg_out["degraded_cases"]), 4)
            self.assertEqual(deg_out["empty_eval_status"], "EMPTY_EVAL_SET")
            ood_case = [c for c in deg_out["degraded_cases"] if c["case_id"] == "DIRTY-OOD-NOISE-03"][0]
            self.assertTrue(ood_case["result"]["voucher"]["ood_rejected"])
        finally:
            orch.close()

    def test_http_api_routes_and_optimistic_conflict(self) -> None:
        app = create_app(db_path=self.db_path, ledger_path=self.ledger_path)
        try:
            code, health = app.dispatch("GET", "/healthz")
            self.assertEqual(code, 200)
            self.assertEqual(health["status"], "ok")

            code, routes = app.dispatch("GET", "/routes")
            self.assertEqual(code, 200)
            self.assertGreaterEqual(len(routes["routes"]), 10)

            code, rw = app.dispatch("POST", "/api/rewrite/execute", {
                "query": "双项波纤格栅 ５０×５０ kN/m 石灰土路基",
                "soil_env": "lime_subgrade",
                "soil_ph": 10.5,
                "gray_bucket": 5,
            })
            self.assertEqual(code, 200)
            self.assertEqual(rw["alkali_policy"]["action"], "BLOCK")
            self.assertTrue(rw["voucher"]["equivalent_specs"])

            code_ok, canary = app.dispatch("POST", "/api/dict/canary", {
                "version_tag": "v1.1-api",
                "expected_version": 1,
                "gray_pct": 25,
            })
            self.assertEqual(code_ok, 200)
            self.assertEqual(canary["active_version_seq"], 2)

            code_conflict, err = app.dispatch("POST", "/api/dict/canary", {
                "version_tag": "v1.1-stale",
                "expected_version": 1,
                "gray_pct": 50,
            })
            self.assertEqual(code_conflict, 409)
            self.assertEqual(err["error"], "STALE_VERSION_CONFLICT")
        finally:
            app.orchestrator.close()

    def test_cross_module_config_hash_invalidation_on_dict_change(self) -> None:
        orch = GeogridQueryOrchestrator(db_path=self.db_path, ledger_path=self.ledger_path)
        try:
            r1 = orch.rewrite_and_verify("双向涤纶格栅 80×80 kN/m", "lime_subgrade", 10.1, gray_bucket=10)
            h1 = r1["voucher"]["config_hash"]
            r1_cached = orch.rewrite_and_verify("双向涤纶格栅 80×80 kN/m", "lime_subgrade", 10.1, gray_bucket=10)
            self.assertTrue(r1_cached["ledger_cache_hit"])

            orch.publish_canary("v2.0-gray", expected_version=1, gray_pct=50)
            self.assertEqual(orch.ledger.cache_size(), 0)
            r2 = orch.rewrite_and_verify("双向涤纶格栅 80×80 kN/m", "lime_subgrade", 10.1, gray_bucket=10)
            self.assertFalse(r2["ledger_cache_hit"])
            self.assertNotEqual(r2["voucher"]["config_hash"], h1)
            self.assertEqual(r2["alkali_policy"]["action"], "BLOCK")
        finally:
            orch.close()

    def test_manual_override_beats_gray_and_baseline(self) -> None:
        orch = GeogridQueryOrchestrator(db_path=self.db_path, ledger_path=self.ledger_path)
        try:
            orch.publish_canary("v1.1-gray", expected_version=1, gray_pct=50)
            orch.set_manual_override(
                rule_id="MAN-ALLOW-PET-COATED",
                polymer="PET",
                soil_env="lime_subgrade",
                min_ph=9.0,
                max_ph=11.0,
                action="ALLOW",
                reason_code="MANUAL_COATED_PET_APPROVED",
                detail="特批高耐碱覆膜涤纶",
                expected_version=2,
            )
            res = orch.rewrite_and_verify("双向涤纶 80×80 kN/m", "lime_subgrade", 10.1, gray_bucket=10)
            self.assertEqual(res["alkali_policy"]["action"], "ALLOW")
            self.assertEqual(res["alkali_policy"]["winning_rule_id"], "MAN-ALLOW-PET-COATED")
        finally:
            orch.close()

    def test_cli_demo_and_rewrite_exit_zero(self) -> None:
        rc1 = cli_main(["--db-path", self.db_path, "--ledger-path", self.ledger_path, "demo"])
        self.assertEqual(rc1, 0)
        rc2 = cli_main([
            "--db-path", self.db_path, "--ledger-path", self.ledger_path,
            "rewrite", "--query", "双项波纤 50×50 kN/m", "--soil", "lime_subgrade", "--ph", "10.8",
        ])
        self.assertEqual(rc2, 0)
        self.assertTrue(Path(self.ledger_path).is_file())
        saved = json.loads(Path(self.ledger_path).read_text(encoding="utf-8"))
        self.assertGreaterEqual(saved["total_vouchers"], 5)

    def test_http_eval_and_ledger_endpoints(self) -> None:
        app = create_app(db_path=self.db_path, ledger_path=self.ledger_path)
        try:
            app.dispatch("POST", "/api/rewrite/execute", {"query": "PP 60×60 kN/m", "soil_env": "neutral_clay"})
            c1, ledger = app.dispatch("GET", "/api/ledger/vouchers?limit=10")
            self.assertEqual(c1, 200)
            self.assertEqual(ledger["summary"]["total_vouchers"], 1)

            c2, ev = app.dispatch("POST", "/api/eval/benchmark", {
                "k": 3,
                "cases": [
                    {"query_id": "E1", "predicted_specs": ["PP60-60"], "relevant_specs": ["PP60-60"]},
                ],
            })
            self.assertEqual(c2, 200)
            self.assertAlmostEqual(ev["macro_recall_at_k"], 1.0, places=6)
        finally:
            app.orchestrator.close()


if __name__ == "__main__":
    unittest.main()
