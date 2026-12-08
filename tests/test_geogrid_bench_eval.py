"""geogrid_bench_eval 单元测试。"""

from __future__ import annotations

import unittest

from geotextile_spec_query.geogrid_bench_eval import (
    EvalQueryCase,
    EvalStatusCode,
    GeogridBenchEvalService,
)


class TestGeogridBenchEval(unittest.TestCase):
    def setUp(self) -> None:
        self.eval_svc = GeogridBenchEvalService()

    def test_recall_at_k_and_mrr_calculation(self) -> None:
        cases = [
            EvalQueryCase("Q1", ["PET80-80", "GSB80-80", "PP80-80"], ["PET80-80", "GSB80-80"]),
            EvalQueryCase("Q2", ["PP50-50", "GSB50-50", "TGSG50-50"], ["GSB50-50"]),
        ]
        rep = self.eval_svc.evaluate_batch(cases, k=3)
        self.assertEqual(rep.status_code, EvalStatusCode.OK)
        self.assertAlmostEqual(rep.macro_recall_at_k, 1.0, places=6)
        self.assertAlmostEqual(rep.mrr, 0.75, places=6)
        self.assertAlmostEqual(rep.hit_rate_at_k, 1.0, places=6)

    def test_alkali_block_precision_recall_f1(self) -> None:
        cases = [
            EvalQueryCase(
                "Q1", ["PP50-50"], ["PP50-50"],
                blocked_specs=["EGA50-50"], forbidden_specs=["EGA50-50"],
            ),
            EvalQueryCase(
                "Q2", ["GSB80-80"], ["GSB80-80"],
                blocked_specs=["EGA80-80", "PET80-80"], forbidden_specs=["EGA80-80"],
            ),
        ]
        rep = self.eval_svc.evaluate_batch(cases, k=3)
        self.assertAlmostEqual(rep.block_precision, 2.0 / 3.0, places=5)
        self.assertAlmostEqual(rep.block_recall, 1.0, places=6)
        self.assertGreater(rep.block_f1, 0.79)

    def test_empty_and_zero_positive_safety(self) -> None:
        empty_rep = self.eval_svc.evaluate_batch([], k=3)
        self.assertEqual(empty_rep.status_code, EvalStatusCode.EMPTY_EVAL_SET)
        self.assertEqual(empty_rep.macro_recall_at_k, 0.0)

        zero_pos_rep = self.eval_svc.evaluate_batch([
            EvalQueryCase("Z1", ["PP40-40"], [], blocked_specs=["EGA40-40"], forbidden_specs=["EGA40-40"]),
            EvalQueryCase("Z2", ["GSB40-40"], [], blocked_specs=[], forbidden_specs=[]),
        ], k=3)
        self.assertEqual(zero_pos_rep.status_code, EvalStatusCode.ZERO_POSITIVE_GROUND_TRUTH)
        self.assertEqual(zero_pos_rep.evaluable_queries, 0)
        self.assertEqual(zero_pos_rep.empty_relevant_count, 2)
        self.assertEqual(zero_pos_rep.macro_recall_at_k, 0.0)

    def test_partial_empty_relevant_excludes_empty_from_denominator(self) -> None:
        cases = [
            EvalQueryCase("Q-HIT", ["PET80-80"], ["PET80-80"]),
            EvalQueryCase("Q-EMPTY", ["PP50-50"], []),
        ]
        rep = self.eval_svc.evaluate_batch(cases, k=3)
        self.assertEqual(rep.status_code, EvalStatusCode.PARTIAL_EMPTY_RELEVANT)
        self.assertEqual(rep.evaluable_queries, 1)
        self.assertEqual(rep.empty_relevant_count, 1)
        self.assertAlmostEqual(rep.macro_recall_at_k, 1.0, places=6)

    def test_duplicate_predictions_do_not_inflate_recall(self) -> None:
        cases = [
            EvalQueryCase("DUP", ["PET50-50", "PET50-50", "GSB50-50"], ["PET50-50", "TGSG50-50"]),
        ]
        rep = self.eval_svc.evaluate_batch(cases, k=3)
        self.assertAlmostEqual(rep.macro_recall_at_k, 0.5, places=6)

    def test_invalid_k_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            self.eval_svc.evaluate_batch([], k=0)


if __name__ == "__main__":
    unittest.main()
