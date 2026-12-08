"""kN/m、MPa、英制力/线密度单位换算与单双向经编模量物理归一服务。"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Optional, Sequence, Tuple

from .contracts import (
    DirectionType,
    ModulusEquivalent,
    NormalizedTensileSpec,
    TensileValidationError,
    UnitSpec,
)

_UNIT_TO_KN_M_DECIMAL: Dict[UnitSpec, Decimal] = {
    UnitSpec.KN_PER_M: Decimal("1.0"),
    UnitSpec.N_PER_MM: Decimal("1.0"),
    UnitSpec.TF_PER_M: Decimal("9.80665"),
    UnitSpec.LBF_PER_FT: Decimal("0.014593902937206365"),
    UnitSpec.KGF_PER_CM: Decimal("0.980665"),
}

_DEFAULT_THICKNESS_MM: Dict[str, float] = {
    "EGA": 1.2,
    "PET": 2.0,
    "PP": 2.4,
    "GSB": 1.6,
    "BGA": 1.3,
}

_DEFAULT_COVERAGE: Dict[str, float] = {
    "EGA": 0.65,
    "PET": 0.58,
    "PP": 0.52,
    "GSB": 0.72,
    "BGA": 0.64,
}

_MODULUS_RATIO_BY_POLYMER: Dict[str, Tuple[float, float]] = {
    "EGA": (0.72, 0.96),
    "BGA": (0.70, 0.95),
    "GSB": (0.62, 0.88),
    "PET": (0.34, 0.64),
    "PP": (0.28, 0.55),
}

_DEFAULT_GRADES: Tuple[int, ...] = (25, 30, 40, 50, 60, 80, 100, 120, 150, 200)


class TensileUnitNormService:
    """抗拉强度单位物理转换、标准档位对齐及经编模量计算器。"""

    def __init__(
        self,
        standard_grades: Optional[Sequence[int]] = None,
        thickness_defaults: Optional[Dict[str, float]] = None,
        coverage_defaults: Optional[Dict[str, float]] = None,
    ) -> None:
        self._grades = tuple(sorted(standard_grades or _DEFAULT_GRADES))
        self._thickness = dict(_DEFAULT_THICKNESS_MM)
        if thickness_defaults:
            self._thickness.update(thickness_defaults)
        self._coverage = dict(_DEFAULT_COVERAGE)
        if coverage_defaults:
            self._coverage.update(coverage_defaults)

    @staticmethod
    def parse_unit(unit_text: str) -> UnitSpec:
        cleaned = (unit_text or "").strip().lower()
        mapping = {
            "kn/m": UnitSpec.KN_PER_M,
            "kn/米": UnitSpec.KN_PER_M,
            "千牛每米": UnitSpec.KN_PER_M,
            "千牛": UnitSpec.KN_PER_M,
            "n/mm": UnitSpec.N_PER_MM,
            "mpa": UnitSpec.MPA,
            "兆帕": UnitSpec.MPA,
            "tf/m": UnitSpec.TF_PER_M,
            "lbf/ft": UnitSpec.LBF_PER_FT,
            "kgf/cm": UnitSpec.KGF_PER_CM,
        }
        if cleaned in mapping:
            return mapping[cleaned]
        raise TensileValidationError("UNSUPPORTED_UNIT", f"不支持的抗拉强度单位: {unit_text!r}")

    def convert_to_kn_m(
        self,
        value: float,
        unit: UnitSpec,
        polymer: str = "PET",
        thickness_mm: Optional[float] = None,
        coverage_ratio: Optional[float] = None,
    ) -> float:
        """将任意受支持抗拉单位精确转换为标准 kN/m。"""
        if value <= 0.0:
            raise TensileValidationError("NON_POSITIVE_STRENGTH", f"抗拉强度必须大于 0，当前为 {value}")
        dec_val = Decimal(str(value))
        if unit == UnitSpec.MPA:
            t_mm = thickness_mm if thickness_mm is not None else self._thickness.get(polymer.upper(), 2.0)
            cov = coverage_ratio if coverage_ratio is not None else self._coverage.get(polymer.upper(), 0.60)
            if t_mm <= 0.0 or cov <= 0.0 or cov > 1.0:
                raise TensileValidationError(
                    "INVALID_RIB_GEOMETRY",
                    f"MPa 换算需要正数肋厚与 (0, 1] 覆盖率，当前 thickness={t_mm}, coverage={cov}",
                )
            # 1 MPa = 1 N/mm^2；有效截面积每米宽 = t_mm * 1000 * cov (mm^2/m)，折算 1 N/m = 1e-3 kN/m -> * 1.0
            kn_m_dec = dec_val * Decimal(str(t_mm)) * Decimal(str(cov))
        else:
            factor = _UNIT_TO_KN_M_DECIMAL[unit]
            kn_m_dec = dec_val * factor
        quantized = kn_m_dec.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        return float(quantized)

    def snap_grade(self, kn_m: float) -> Tuple[int, float]:
        """对齐到最接近的标准抗拉等级，返回 (标准档位, 相对偏差比)。"""
        best = min(self._grades, key=lambda g: (abs(g - kn_m), -g))
        rel_diff = abs(kn_m - best) / max(float(best), 1e-9)
        return (best, round(rel_diff, 4))

    def compute_modulus_equivalent(
        self,
        polymer: str,
        direction: DirectionType,
        md_kn_m: float,
        td_kn_m: float,
    ) -> ModulusEquivalent:
        """依据聚合物应变特性推导 2% 与 5% 应变割线模量及等价标准型号。"""
        poly = polymer.upper() if polymer else "PET"
        r2, r5 = _MODULUS_RATIO_BY_POLYMER.get(poly, (0.34, 0.64))
        md_grade, _ = self.snap_grade(md_kn_m)
        td_grade, _ = self.snap_grade(td_kn_m if td_kn_m > 0 else md_kn_m)

        if direction == DirectionType.WARP_KNITTED_BIAXIAL:
            r2 = min(0.95, r2 + 0.06)
            r5 = min(0.99, r5 + 0.05)

        mod_2 = round(md_kn_m * r2, 3)
        mod_5 = round(md_kn_m * r5, 3)

        codes: List[str] = []
        if direction == DirectionType.UNIAXIAL:
            codes.append(f"TGDG{md_grade}")
            codes.append(f"{poly}{md_grade}")
        else:
            codes.append(f"{poly}{md_grade}-{td_grade}")
            codes.append(f"TGSG{md_grade}-{td_grade}")
            if poly in {"PET", "PP"} and direction == DirectionType.WARP_KNITTED_BIAXIAL:
                codes.append(f"GSW{md_grade}-{td_grade}")
        return ModulusEquivalent(
            standard_grade_kn_m=md_grade,
            md_kn_m=round(md_kn_m, 4),
            td_kn_m=round(td_kn_m, 4),
            modulus_2pct_kn_m=mod_2,
            modulus_5pct_kn_m=mod_5,
            direction=direction,
            equivalent_codes=codes,
        )

    def normalize(
        self,
        md_value: float,
        unit_text: str = "kN/m",
        td_value: Optional[float] = None,
        polymer: str = "PET",
        direction_hint: str = "双向",
        warp_knitted: bool = False,
        elongation_pct: Optional[float] = None,
        thickness_mm: Optional[float] = None,
        coverage_ratio: Optional[float] = None,
    ) -> NormalizedTensileSpec:
        """执行端到端物理单位归一、延伸率边界校验与经编模量等价推演。"""
        if elongation_pct is not None and (elongation_pct <= 0.0 or elongation_pct > 100.0):
            raise TensileValidationError(
                "INVALID_ELONGATION",
                f"断裂延伸率必须在 (0, 100]% 区间，当前为 {elongation_pct}",
            )

        unit = self.parse_unit(unit_text)
        poly = (polymer or "PET").upper()
        t_mm = thickness_mm if thickness_mm is not None else self._thickness.get(poly, 2.0)
        cov = coverage_ratio if coverage_ratio is not None else self._coverage.get(poly, 0.60)

        md_kn = self.convert_to_kn_m(md_value, unit, poly, t_mm, cov)
        if td_value is not None and td_value > 0.0:
            td_kn = self.convert_to_kn_m(td_value, unit, poly, t_mm, cov)
        elif direction_hint == "单向":
            td_kn = round(md_kn * 0.15, 4)
        else:
            td_kn = md_kn

        if direction_hint == "单向" and td_value is None:
            direction = DirectionType.UNIAXIAL
        elif warp_knitted or direction_hint == "经编" or poly == "PET":
            direction = DirectionType.WARP_KNITTED_BIAXIAL
        else:
            direction = DirectionType.BIAXIAL

        md_grade, md_diff = self.snap_grade(md_kn)
        td_grade, td_diff = self.snap_grade(td_kn)
        warnings: List[str] = []
        if md_diff > 0.15 or td_diff > 0.15:
            warnings.append("NON_STANDARD_STRENGTH_SNAPPED")
        if poly == "EGA" and elongation_pct is not None and elongation_pct > 5.0:
            warnings.append("EGA_ELONGATION_EXCEEDS_BRITTLE_LIMIT")

        mod_eq = self.compute_modulus_equivalent(poly, direction, md_kn, td_kn)
        return NormalizedTensileSpec(
            polymer_hint=poly,
            direction=direction,
            source_unit=unit,
            md_kn_m=md_kn,
            td_kn_m=td_kn,
            snapped_md_grade=md_grade,
            snapped_td_grade=td_grade,
            elongation_max_pct=elongation_pct,
            thickness_mm=t_mm,
            coverage_ratio=cov,
            modulus_equivalent=mod_eq,
            warnings=warnings,
        )
