"""tensile_unit_norm 单元测试。"""

from __future__ import annotations

import unittest

from geotextile_spec_query.tensile_unit_norm import (
    DirectionType,
    TensileUnitNormService,
    TensileValidationError,
    UnitSpec,
)


class TestTensileUnitNorm(unittest.TestCase):
    def setUp(self) -> None:
        self.norm = TensileUnitNormService()

    def test_kn_m_and_n_mm_equivalence(self) -> None:
        kn = self.norm.convert_to_kn_m(80.0, UnitSpec.KN_PER_M)
        nmm = self.norm.convert_to_kn_m(80.0, UnitSpec.N_PER_MM)
        self.assertEqual(kn, 80.0)
        self.assertEqual(nmm, 80.0)

    def test_mpa_and_imperial_conversion(self) -> None:
        # 45 MPa * 2.0 mm * 0.58 = 52.2 kN/m
        from_mpa = self.norm.convert_to_kn_m(
            45.0, UnitSpec.MPA, polymer="PET", thickness_mm=2.0, coverage_ratio=0.58
        )
        self.assertAlmostEqual(from_mpa, 52.2, places=4)

        from_tf = self.norm.convert_to_kn_m(5.0, UnitSpec.TF_PER_M)
        self.assertAlmostEqual(from_tf, 49.0333, places=4)

        from_lbf = self.norm.convert_to_kn_m(3426.0, UnitSpec.LBF_PER_FT)
        self.assertAlmostEqual(from_lbf, 49.9987, places=3)

    def test_warp_knitted_biaxial_modulus_calculation(self) -> None:
        spec = self.norm.normalize(
            md_value=80.0,
            td_value=80.0,
            unit_text="kN/m",
            polymer="PET",
            direction_hint="双向",
            warp_knitted=True,
            elongation_pct=9.5,
        )
        self.assertEqual(spec.direction, DirectionType.WARP_KNITTED_BIAXIAL)
        self.assertEqual(spec.snapped_md_grade, 80)
        self.assertEqual(spec.snapped_td_grade, 80)
        self.assertIn("PET80-80", spec.modulus_equivalent.equivalent_codes)
        self.assertIn("GSW80-80", spec.modulus_equivalent.equivalent_codes)
        self.assertGreater(spec.modulus_equivalent.modulus_5pct_kn_m, spec.modulus_equivalent.modulus_2pct_kn_m)

    def test_uniaxial_grade_and_codes(self) -> None:
        spec = self.norm.normalize(
            md_value=98.0,
            unit_text="N/mm",
            polymer="PP",
            direction_hint="单向",
        )
        self.assertEqual(spec.direction, DirectionType.UNIAXIAL)
        self.assertEqual(spec.snapped_md_grade, 100)
        self.assertIn("TGDG100", spec.modulus_equivalent.equivalent_codes)
        self.assertIn("PP100", spec.modulus_equivalent.equivalent_codes)

    def test_brittle_elongation_warning_for_fiberglass(self) -> None:
        spec = self.norm.normalize(
            md_value=50.0,
            td_value=50.0,
            unit_text="kN/m",
            polymer="EGA",
            elongation_pct=8.0,
        )
        self.assertIn("EGA_ELONGATION_EXCEEDS_BRITTLE_LIMIT", spec.warnings)

    def test_invalid_inputs_raise_validation_error(self) -> None:
        with self.assertRaises(TensileValidationError):
            self.norm.normalize(md_value=-10.0, unit_text="kN/m")
        with self.assertRaises(TensileValidationError):
            self.norm.normalize(md_value=50.0, unit_text="MPa", thickness_mm=0.0)
        with self.assertRaises(TensileValidationError):
            self.norm.normalize(md_value=50.0, unit_text="kN/m", elongation_pct=150.0)


if __name__ == "__main__":
    unittest.main()
