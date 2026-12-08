"""温度缩放校准、LogSumExp 稳健计算与能量门限 OOD 拒识契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List


class ScoreCalibratorError(ValueError):
    """打分校准输入非法错误。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class CalibrationSample:
    """温度拟合验证样本。"""

    logits: List[float]
    label_index: int


@dataclass(frozen=True)
class CalibrationFitReport:
    """温度缩放拟合与 ECE 对比报告。"""

    optimal_temperature: float
    nll_before: float
    nll_after: float
    ece_before: float
    ece_after: float
    num_samples: int


@dataclass(frozen=True)
class CalibratedCandidate:
    """单条规格候选校准概率结果。"""

    spec_code: str
    raw_logit: float
    calibrated_prob: float


@dataclass
class CalibrationOutcome:
    """候选排序校准与 OOD 能量门限裁决结果。"""

    temperature: float
    free_energy: float
    energy_threshold: float
    max_prob: float
    ood_rejected: bool
    status_code: str
    candidates: List[CalibratedCandidate] = field(default_factory=list)
