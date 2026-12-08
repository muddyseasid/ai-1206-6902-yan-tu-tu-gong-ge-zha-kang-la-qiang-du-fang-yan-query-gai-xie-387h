"""改写与阻断凭证台账、原子落盘及配置指纹缓存契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class AlkaliVoucherRecord:
    """高碱土层错配阻断凭证快照。"""

    blocked_polymer: str
    soil_env: str
    soil_ph: float
    reason_code: str
    winning_rule_id: str
    recommended_substitutes: List[str]
    detail: str
    conflicts: List[Dict[str, Any]] = field(default_factory=list)
    resolution: str = "ARBITRATED"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "blocked_polymer": self.blocked_polymer,
            "soil_env": self.soil_env,
            "soil_ph": self.soil_ph,
            "reason_code": self.reason_code,
            "winning_rule_id": self.winning_rule_id,
            "recommended_substitutes": list(self.recommended_substitutes),
            "detail": self.detail,
            "conflicts": [dict(c) for c in self.conflicts],
            "resolution": self.resolution,
        }


@dataclass(frozen=True)
class RewriteVoucher:
    """单次检索改写与耐碱仲裁凭证条目。"""

    voucher_id: str
    query_raw: str
    normalized_query: str
    canonical_polymer: str
    md_kn_m: float
    td_kn_m: float
    equivalent_specs: List[str]
    blocked_specs: List[str]
    alkali_action: str
    alkali_voucher: Optional[AlkaliVoucherRecord]
    calibration_status: str
    ood_rejected: bool
    config_hash: str
    dict_version: int
    created_at: str
    disk_degraded: bool = False
    warnings: List[str] = field(default_factory=list)
    # --- 发版选流、上下文与重算谱系（旧台账文件缺省可安全回退） ---
    query_id: Optional[str] = None
    soil_env_ctx: str = ""
    soil_ph_ctx: Optional[float] = None
    gray_bucket: int = 0
    route: str = "ACTIVE"
    rule_config_hash: Optional[str] = None
    voucher_status: str = "ACTIVE"  # ACTIVE / RECOMPUTED / SUPERSEDED
    release_decision: str = "RELEASED"  # RELEASED / HELD
    interval_conflicts: List[Dict[str, Any]] = field(default_factory=list)
    lineage: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "voucher_id": self.voucher_id,
            "query_raw": self.query_raw,
            "normalized_query": self.normalized_query,
            "canonical_polymer": self.canonical_polymer,
            "md_kn_m": self.md_kn_m,
            "td_kn_m": self.td_kn_m,
            "equivalent_specs": list(self.equivalent_specs),
            "blocked_specs": list(self.blocked_specs),
            "alkali_action": self.alkali_action,
            "alkali_voucher": None if self.alkali_voucher is None else self.alkali_voucher.to_dict(),
            "calibration_status": self.calibration_status,
            "ood_rejected": self.ood_rejected,
            "config_hash": self.config_hash,
            "dict_version": self.dict_version,
            "created_at": self.created_at,
            "disk_degraded": self.disk_degraded,
            "warnings": list(self.warnings),
            "query_id": self.query_id,
            "soil_env_ctx": self.soil_env_ctx,
            "soil_ph_ctx": self.soil_ph_ctx,
            "gray_bucket": int(self.gray_bucket),
            "route": self.route,
            "rule_config_hash": self.rule_config_hash,
            "voucher_status": self.voucher_status,
            "release_decision": self.release_decision,
            "interval_conflicts": [dict(c) for c in self.interval_conflicts],
            "lineage": dict(self.lineage),
        }


@dataclass(frozen=True)
class LedgerQueryResult:
    """台账缓存命中或新记账结果。"""

    voucher: RewriteVoucher
    cache_hit: bool


@dataclass(frozen=True)
class LedgerSummary:
    """台账统计摘要。"""

    total_vouchers: int
    blocked_count: int
    ood_rejected_count: int
    active_config_hash: str
    cached_entries: int
    disk_degraded: bool
    ledger_path: Optional[str]
    held_count: int = 0
    superseded_count: int = 0
    recomputed_count: int = 0
