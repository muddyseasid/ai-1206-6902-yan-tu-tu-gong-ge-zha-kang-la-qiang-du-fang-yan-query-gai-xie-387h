"""geogrid_score_cal 单元测试。"""

from __future__ import annotations

import math
import unittest

from geotextile_spec_query.geogrid_score_cal import (
    CalibrationSample,
    GeogridScoreCalService,
    ScoreCalibratorError,
)


class TestGeogridScoreCal(unittest.TestCase):
    def setUp(self) -> None:
        self.cal = GeogridScoreCalService(temperature=1.0, energy_threshold=-1.8, min_confidence=0.42)

    def test_extreme_logits_shifted_logsumexp_stability(self) -> None:
        logits = [500.0, 498.5, -500.0]
        lse = self.cal.shifted_logsumexp(logits, temperature=1.0)
        probs = self.cal.shifted_softmax(logits, temperature=1.0)
        self.assertTrue(math.isfinite(lse))
        self.assertAlmostEqual(sum(probs), 1.0, places=6)
        self.assertTrue(all(math.isfinite(p) and 0.0 <= p <= 1.0 for p in probs))
        # 验证与平移解析解 exp(0)/(exp(0)+exp(-1.5)) 一致
        ref_p0 = 1.0 / (1.0 + math.exp(-1.5))
        self.assertAlmostEqual(probs[0], ref_p0, places=6)

        neg_lse = self.cal.shifted_logsumexp([-500.0, -502.0], temperature=1.0)
        neg_probs = self.cal.shifted_softmax([-500.0, -502.0], temperature=1.0)
        self.assertTrue(math.isfinite(neg_lse))
        self.assertAlmostEqual(sum(neg_probs), 1.0, places=6)

    def test_temperature_fitting_reduces_nll_and_ece(self) -> None:
        # 过度自信的验证集 logits：通过增大温度 T 降低 NLL 与 ECE
        samples = [
            CalibrationSample([5.0, 1.0, 0.2], 0),
            CalibrationSample([4.5, 2.0, 0.1], 1),
            CalibrationSample([0.5, 4.8, 0.3], 1),
            CalibrationSample([4.2, 1.5, 0.2], 0),
            CalibrationSample([1.2, 4.4, 0.4], 0),
            CalibrationSample([0.3, 0.8, 4.6], 2),
        ]
        report = self.cal.fit_temperature(samples, update_self=True)
        self.assertGreater(report.optimal_temperature, 1.0)
        self.assertLessEqual(report.nll_after, report.nll_before)
        self.assertLess(report.ece_after, report.ece_before)

    def test_empty_bucket_ece_does_not_divide_by_zero(self) -> None:
        samples = [CalibrationSample([3.0, 0.0], 0)]
        ece = self.cal.compute_ece(samples, temperature=1.0, num_bins=15)
        self.assertTrue(math.isfinite(ece))
        self.assertGreaterEqual(ece, 0.0)

    def test_energy_ood_rejection_on_low_noise_logits(self) -> None:
        outcome = self.cal.calibrate_candidates(
            {"PP30-30": -2.4, "EGA30-30": -2.8, "GSB30-30": -3.1}
        )
        self.assertTrue(outcome.ood_rejected)
        self.assertEqual(outcome.status_code, "OOD_ENERGY_REJECTED")
        self.assertGreater(outcome.free_energy, outcome.energy_threshold)

    def test_low_confidence_ood_rejection_on_flat_logits(self) -> None:
        outcome = self.cal.calibrate_candidates(
            {"PP50-50": 1.0, "PET50-50": 0.99, "GSB50-50": 0.98, "EGA50-50": 0.97}
        )
        self.assertTrue(outcome.ood_rejected)
        self.assertEqual(outcome.status_code, "LOW_CONFIDENCE_OOD_REJECTED")

    def test_non_finite_and_empty_logits_raise_error(self) -> None:
        with self.assertRaises(ScoreCalibratorError):
            self.cal.shifted_softmax([float("nan"), 1.0])
        with self.assertRaises(ScoreCalibratorError):
            self.cal.shifted_logsumexp([])


if __name__ == "__main__":
    unittest.main()
