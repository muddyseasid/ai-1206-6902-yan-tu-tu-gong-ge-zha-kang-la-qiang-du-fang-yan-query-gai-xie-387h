"""抗拉强度与经编模量物理归一契约定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional


class DirectionType(str, Enum):
    BIAXIAL = "BIAXIAL"
    UNIAXIAL = "UNIAXIAL"
    WARP_KNITTED_BIAXIAL = "WARP_KNITTED_BIAXIAL"


class UnitSpec(str, Enum):
    KN_PER_M = "kN/m"
    N_PER_MM = "N/mm"
    MPA = "MPa"
    TF_PER_M = "tf/m"
    LBF_PER_FT = "lbf/ft"
    KGF_PER_CM = "kgf/cm"


class TensileValidationError(ValueError):
    """物理量纲不合法或越界错误。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ModulusEquivalent:
    """经编模量等价规格表达。"""

    standard_grade_kn_m: int
    md_kn_m: float
    td_kn_m: float
    modulus_2pct_kn_m: float
    modulus_5pct_kn_m: float
    direction: DirectionType
    equivalent_codes: List[str] = field(default_factory=list)


@dataclass
class NormalizedTensileSpec:
    """物理归一后的土工格栅抗拉强度与延伸率规格。"""

    polymer_hint: str
    direction: DirectionType
    source_unit: UnitSpec
    md_kn_m: float
    td_kn_m: float
    snapped_md_grade: int
    snapped_td_grade: int
    elongation_max_pct: Optional[float]
    thickness_mm: float
    coverage_ratio: float
    modulus_equivalent: ModulusEquivalent
    warnings: List[str] = field(default_factory=list)
