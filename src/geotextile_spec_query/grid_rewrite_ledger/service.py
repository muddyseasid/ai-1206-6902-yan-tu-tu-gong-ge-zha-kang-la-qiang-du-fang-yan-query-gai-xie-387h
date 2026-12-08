"""改写与高碱阻断凭证台账、原子 JSON 替换落盘及配置指纹缓存服务。"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .contracts import (
    AlkaliVoucherRecord,
    LedgerQueryResult,
    LedgerSummary,
    RewriteVoucher,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class GridRewriteLedgerService:
    """改写凭证台账：绑定 config_hash 的缓存控制与原子 JSON 文件替换持久化。"""

    def __init__(self, ledger_path: Optional[str | Path] = None) -> None:
        self._ledger_path: Optional[Path] = Path(ledger_path) if ledger_path is not None else None
        self._vouchers: List[RewriteVoucher] = []
        self._cache: Dict[str, RewriteVoucher] = {}
        self._active_config_hash: str = "baseline"
        self._disk_degraded: bool = False
        self._seq: int = 0
        self.invalidation_count: int = 0
        if self._ledger_path is not None and self._ledger_path.is_file():
            self._load_existing()

    def _load_existing(self) -> None:
        assert self._ledger_path is not None
        try:
            raw = self._ledger_path.read_text(encoding="utf-8")
            data = json.loads(raw)
            rows = data.get("vouchers", []) if isinstance(data, dict) else []
            for item in rows:
                av = item.get("alkali_voucher")
                voucher_rec = (
                    AlkaliVoucherRecord(
                        blocked_polymer=str(av["blocked_polymer"]),
                        soil_env=str(av["soil_env"]),
                        soil_ph=float(av["soil_ph"]),
                        reason_code=str(av["reason_code"]),
                        winning_rule_id=str(av["winning_rule_id"]),
                        recommended_substitutes=list(av.get("recommended_substitutes", [])),
                        detail=str(av["detail"]),
                    )
                    if isinstance(av, dict)
                    else None
                )
                v = RewriteVoucher(
                    voucher_id=str(item["voucher_id"]),
                    query_raw=str(item["query_raw"]),
                    normalized_query=str(item["normalized_query"]),
                    canonical_polymer=str(item["canonical_polymer"]),
                    md_kn_m=float(item["md_kn_m"]),
                    td_kn_m=float(item["td_kn_m"]),
                    equivalent_specs=list(item.get("equivalent_specs", [])),
                    blocked_specs=list(item.get("blocked_specs", [])),
                    alkali_action=str(item["alkali_action"]),
                    alkali_voucher=voucher_rec,
                    calibration_status=str(item["calibration_status"]),
                    ood_rejected=bool(item["ood_rejected"]),
                    config_hash=str(item["config_hash"]),
                    dict_version=int(item["dict_version"]),
                    created_at=str(item["created_at"]),
                    disk_degraded=bool(item.get("disk_degraded", False)),
                    warnings=list(item.get("warnings", [])),
                )
                self._vouchers.append(v)
                self._seq += 1
        except (OSError, ValueError, KeyError, TypeError):
            self._disk_degraded = True

    @staticmethod
    def build_cache_key(
        query_raw: str,
        soil_env: str,
        soil_ph: float,
        gray_bucket: int,
        config_hash: str,
    ) -> str:
        payload = f"{config_hash}|{soil_env}|{round(soil_ph, 3)}|{gray_bucket}|{query_raw}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]

    def invalidate_for_config(self, new_config_hash: str) -> int:
        """清除所有旧 config_hash 下的改写缓存，避免词典换版后继续复用旧凭证。"""
        cleared = len(self._cache)
        self._cache.clear()
        self._active_config_hash = new_config_hash
        self.invalidation_count += 1
        return cleared

    def cache_size(self) -> int:
        return len(self._cache)

    def lookup_cached(self, cache_key: str, expected_config_hash: str) -> Optional[RewriteVoucher]:
        entry = self._cache.get(cache_key)
        if entry is None:
            return None
        if entry.config_hash != expected_config_hash:
            del self._cache[cache_key]
            return None
        return entry

    def _atomic_write_json(self) -> bool:
        """原子 JSON 替换落盘：写入临时文件 + fsync + os.replace；遇只读路径则安全降级。"""
        if self._ledger_path is None:
            return True
        tmp_path: Optional[Path] = None
        try:
            self._ledger_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_name = f".{self._ledger_path.name}.tmp.{os.getpid()}.{self._seq}"
            tmp_path = self._ledger_path.parent / tmp_name
            snapshot = {
                "schema": "geogrid-rewrite-ledger-v1",
                "active_config_hash": self._active_config_hash,
                "updated_at": _utc_now(),
                "total_vouchers": len(self._vouchers),
                "vouchers": [v.to_dict() for v in self._vouchers],
            }
            content = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
            with open(tmp_path, "w", encoding="utf-8") as fh:
                fh.write(content)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self._ledger_path)
            self._disk_degraded = False
            return True
        except OSError:
            self._disk_degraded = True
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            return False

    def record_voucher(
        self,
        query_raw: str,
        normalized_query: str,
        canonical_polymer: str,
        md_kn_m: float,
        td_kn_m: float,
        equivalent_specs: List[str],
        blocked_specs: List[str],
        alkali_action: str,
        alkali_voucher: Optional[AlkaliVoucherRecord],
        calibration_status: str,
        ood_rejected: bool,
        config_hash: str,
        dict_version: int,
        cache_key: Optional[str] = None,
        warnings: Optional[List[str]] = None,
    ) -> LedgerQueryResult:
        """签发改写/阻断凭证并原子落盘，同时写入绑定 config_hash 的查询缓存。"""
        if config_hash != self._active_config_hash:
            self.invalidate_for_config(config_hash)

        if cache_key is not None:
            hit = self.lookup_cached(cache_key, config_hash)
            if hit is not None:
                return LedgerQueryResult(voucher=hit, cache_hit=True)

        self._seq += 1
        voucher_id = f"GV-{dict_version:03d}-{self._seq:05d}"
        warn_list = list(warnings or [])
        voucher = RewriteVoucher(
            voucher_id=voucher_id,
            query_raw=query_raw,
            normalized_query=normalized_query,
            canonical_polymer=canonical_polymer,
            md_kn_m=round(md_kn_m, 4),
            td_kn_m=round(td_kn_m, 4),
            equivalent_specs=list(equivalent_specs),
            blocked_specs=list(blocked_specs),
            alkali_action=alkali_action,
            alkali_voucher=alkali_voucher,
            calibration_status=calibration_status,
            ood_rejected=ood_rejected,
            config_hash=config_hash,
            dict_version=dict_version,
            created_at=_utc_now(),
            disk_degraded=False,
            warnings=warn_list,
        )
        self._vouchers.append(voucher)
        disk_ok = self._atomic_write_json()
        if not disk_ok:
            warn_list_with_disk = warn_list + ["LEDGER_DISK_DEGRADED"]
            voucher = RewriteVoucher(
                voucher_id=voucher.voucher_id,
                query_raw=voucher.query_raw,
                normalized_query=voucher.normalized_query,
                canonical_polymer=voucher.canonical_polymer,
                md_kn_m=voucher.md_kn_m,
                td_kn_m=voucher.td_kn_m,
                equivalent_specs=voucher.equivalent_specs,
                blocked_specs=voucher.blocked_specs,
                alkali_action=voucher.alkali_action,
                alkali_voucher=voucher.alkali_voucher,
                calibration_status=voucher.calibration_status,
                ood_rejected=voucher.ood_rejected,
                config_hash=voucher.config_hash,
                dict_version=voucher.dict_version,
                created_at=voucher.created_at,
                disk_degraded=True,
                warnings=warn_list_with_disk,
            )
            self._vouchers[-1] = voucher

        if cache_key is not None:
            self._cache[cache_key] = voucher

        return LedgerQueryResult(voucher=voucher, cache_hit=False)

    def list_vouchers(self, limit: int = 50) -> List[RewriteVoucher]:
        if limit <= 0:
            return []
        return list(self._vouchers[-limit:])

    def summarize(self) -> LedgerSummary:
        blocked = sum(1 for v in self._vouchers if v.alkali_action != "ALLOW")
        ood = sum(1 for v in self._vouchers if v.ood_rejected)
        return LedgerSummary(
            total_vouchers=len(self._vouchers),
            blocked_count=blocked,
            ood_rejected_count=ood,
            active_config_hash=self._active_config_hash,
            cached_entries=len(self._cache),
            disk_degraded=self._disk_degraded,
            ledger_path=str(self._ledger_path) if self._ledger_path is not None else None,
        )
