"""温度缩放概率校准（降低 ECE）、平移 LogSumExp（±500 稳定）与自由能 OOD 拒识服务。"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence

from .contracts import (
    CalibratedCandidate,
    CalibrationFitReport,
    CalibrationOutcome,
    CalibrationSample,
    ScoreCalibratorError,
)


class GeogridScoreCalService:
    """平移对数求和指数、温度拟合与能量门限分布外拒识引擎。"""

    def __init__(
        self,
        temperature: float = 1.35,
        energy_threshold: float = -1.8,
        min_confidence: float = 0.42,
    ) -> None:
        if temperature <= 0.0:
            raise ScoreCalibratorError("INVALID_TEMPERATURE", "校准温度必须大于 0")
        self._temperature = float(temperature)
        self._energy_threshold = float(energy_threshold)
        self._min_confidence = float(min_confidence)

    @property
    def temperature(self) -> float:
        return self._temperature

    @staticmethod
    def _validate_logits(logits: Sequence[float]) -> List[float]:
        if not logits:
            raise ScoreCalibratorError("EMPTY_LOGITS", "候选 logits 序列不能为空")
        vals: List[float] = []
        for idx, x in enumerate(logits):
            fx = float(x)
            if not math.isfinite(fx):
                raise ScoreCalibratorError("NON_FINITE_LOGIT", f"第 {idx} 项 logit 非有限数值: {x}")
            vals.append(fx)
        return vals

    @classmethod
    def shifted_logsumexp(cls, logits: Sequence[float], temperature: float = 1.0) -> float:
        """减去局部最大值的平移 LogSumExp，避免 ±500 等极端输入上溢/下溢。"""
        if temperature <= 0.0:
            raise ScoreCalibratorError("INVALID_TEMPERATURE", "温度参数必须大于 0")
        vals = cls._validate_logits(logits)
        scaled = [v / temperature for v in vals]
        max_val = max(scaled)
        sum_exp = 0.0
        for s in scaled:
            diff = s - max_val
            if diff >= -745.0:
                sum_exp += math.exp(diff)
        return max_val + math.log(max(sum_exp, 1e-300))

    @classmethod
    def shifted_softmax(cls, logits: Sequence[float], temperature: float = 1.0) -> List[float]:
        """平移温度缩放 Softmax，严格保证概率非负、有限且总和为 1。"""
        if temperature <= 0.0:
            raise ScoreCalibratorError("INVALID_TEMPERATURE", "温度参数必须大于 0")
        vals = cls._validate_logits(logits)
        scaled = [v / temperature for v in vals]
        max_val = max(scaled)
        exps: List[float] = []
        for s in scaled:
            diff = s - max_val
            exps.append(math.exp(diff) if diff >= -745.0 else 0.0)
        denom = sum(exps)
        if denom <= 0.0 or not math.isfinite(denom):
            n = len(vals)
            return [1.0 / n] * n
        return [e / denom for e in exps]

    @classmethod
    def compute_free_energy(cls, logits: Sequence[float], temperature: float = 1.0) -> float:
        """Helmholtz 自由能 E(x) = -T * LogSumExp(logits / T)，越高越接近分布外噪声。"""
        lse = cls.shifted_logsumexp(logits, temperature=temperature)
        return -float(temperature) * lse

    @classmethod
    def compute_nll(cls, samples: Sequence[CalibrationSample], temperature: float) -> float:
        if not samples:
            return 0.0
        total = 0.0
        for sample in samples:
            if not (0 <= sample.label_index < len(sample.logits)):
                raise ScoreCalibratorError("INVALID_LABEL_INDEX", f"标签下标越界: {sample.label_index}")
            lse = cls.shifted_logsumexp(sample.logits, temperature=temperature)
            target_scaled = float(sample.logits[sample.label_index]) / temperature
            total += lse - target_scaled
        return total / len(samples)

    @classmethod
    def compute_ece(
        cls,
        samples: Sequence[CalibrationSample],
        temperature: float = 1.0,
        num_bins: int = 10,
    ) -> float:
        """计算期望校准误差 (ECE)，空分桶自动跳过防止 0/0。"""
        if not samples:
            return 0.0
        bins_conf: List[List[float]] = [[] for _ in range(num_bins)]
        bins_acc: List[List[float]] = [[] for _ in range(num_bins)]

        for sample in samples:
            probs = cls.shifted_softmax(sample.logits, temperature=temperature)
            pred_idx = max(range(len(probs)), key=lambda i: probs[i])
            conf = probs[pred_idx]
            acc = 1.0 if pred_idx == sample.label_index else 0.0
            bin_idx = min(num_bins - 1, max(0, int(conf * num_bins)))
            bins_conf[bin_idx].append(conf)
            bins_acc[bin_idx].append(acc)

        ece = 0.0
        n_total = float(len(samples))
        for b in range(num_bins):
            cnt = len(bins_conf[b])
            if cnt == 0:
                continue
            avg_conf = sum(bins_conf[b]) / cnt
            avg_acc = sum(bins_acc[b]) / cnt
            ece += (cnt / n_total) * abs(avg_acc - avg_conf)
        return round(ece, 6)

    def fit_temperature(
        self,
        samples: Sequence[CalibrationSample],
        min_temp: float = 0.25,
        max_temp: float = 6.0,
        update_self: bool = True,
    ) -> CalibrationFitReport:
        """基于验证集网格+黄金分割搜寻最优温度 T，降低 NLL 与 ECE。"""
        if not samples:
            raise ScoreCalibratorError("EMPTY_FIT_SAMPLES", "拟合温度需要至少 1 条验证样本")

        nll_before = self.compute_nll(samples, 1.0)
        ece_before = self.compute_ece(samples, 1.0)

        grid_steps = 48
        step = (max_temp - min_temp) / grid_steps
        best_t = 1.0
        best_nll = float("inf")
        for i in range(grid_steps + 1):
            t_cand = min_temp + i * step
            nll = self.compute_nll(samples, t_cand)
            if nll < best_nll:
                best_nll = nll
                best_t = t_cand

        left = max(min_temp, best_t - step)
        right = min(max_temp, best_t + step)
        phi = (math.sqrt(5.0) - 1.0) / 2.0
        c = right - phi * (right - left)
        d = left + phi * (right - left)
        fc = self.compute_nll(samples, c)
        fd = self.compute_nll(samples, d)
        for _ in range(36):
            if fc < fd:
                right = d
                d = c
                fd = fc
                c = right - phi * (right - left)
                fc = self.compute_nll(samples, c)
            else:
                left = c
                c = d
                fc = fd
                d = left + phi * (right - left)
                fd = self.compute_nll(samples, d)

        opt_t = round((left + right) / 2.0, 6)
        nll_after = self.compute_nll(samples, opt_t)
        ece_after = self.compute_ece(samples, opt_t)
        if update_self:
            self._temperature = opt_t

        return CalibrationFitReport(
            optimal_temperature=opt_t,
            nll_before=round(nll_before, 6),
            nll_after=round(nll_after, 6),
            ece_before=ece_before,
            ece_after=ece_after,
            num_samples=len(samples),
        )

    def calibrate_candidates(
        self,
        candidate_logits: Dict[str, float],
        temperature_override: Optional[float] = None,
        energy_threshold_override: Optional[float] = None,
    ) -> CalibrationOutcome:
        """对候选规格 logits 执行温度校准与自由能 OOD 拒识门控。"""
        if not candidate_logits:
            return CalibrationOutcome(
                temperature=self._temperature,
                free_energy=0.0,
                energy_threshold=self._energy_threshold,
                max_prob=0.0,
                ood_rejected=True,
                status_code="OOD_EMPTY_CANDIDATES",
                candidates=[],
            )

        temp = temperature_override if temperature_override is not None else self._temperature
        e_thresh = energy_threshold_override if energy_threshold_override is not None else self._energy_threshold

        ordered_items = sorted(candidate_logits.items(), key=lambda kv: (-kv[1], kv[0]))
        names = [k for k, _ in ordered_items]
        logits = [float(v) for _, v in ordered_items]

        probs = self.shifted_softmax(logits, temperature=temp)
        energy = self.compute_free_energy(logits, temperature=temp)

        candidates = [
            CalibratedCandidate(
                spec_code=names[i],
                raw_logit=round(logits[i], 6),
                calibrated_prob=round(probs[i], 6),
            )
            for i in range(len(names))
        ]
        max_prob = max(probs)

        if energy > e_thresh:
            ood_rejected = True
            status_code = "OOD_ENERGY_REJECTED"
        elif max_prob < self._min_confidence:
            ood_rejected = True
            status_code = "LOW_CONFIDENCE_OOD_REJECTED"
        else:
            ood_rejected = False
            status_code = "CALIBRATED_ACCEPTED"

        return CalibrationOutcome(
            temperature=round(temp, 6),
            free_energy=round(energy, 6),
            energy_threshold=round(e_thresh, 6),
            max_prob=round(max_prob, 6),
            ood_rejected=ood_rejected,
            status_code=status_code,
            candidates=candidates,
        )
