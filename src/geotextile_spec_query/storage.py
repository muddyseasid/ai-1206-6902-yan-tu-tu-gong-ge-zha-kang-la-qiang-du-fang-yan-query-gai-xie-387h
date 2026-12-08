"""配置加载与 SQLite WAL 持久化路径引导模块。"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from geotextile_spec_query.alkali_gray_policy.contracts import (
    PolicyAction,
    PolicyRule,
    PolicyTier,
)
from geotextile_spec_query.geogrid_score_cal.contracts import CalibrationSample
from geotextile_spec_query.polymer_syngraph.contracts import SynonymEdge


@dataclass(frozen=True)
class RuntimePaths:
    """运行期路径配置（支持环境变量覆盖与只读降级）。"""

    project_root: Path
    rules_config_path: Path
    soil_catalog_path: Path
    db_path: str
    ledger_path: Optional[Path]
    sample_data_dir: Path


def resolve_project_root() -> Path:
    """定位项目根目录（含 configs/ 与 sample_data/）。"""
    here = Path(__file__).resolve()
    for candidate in (here.parent.parent.parent, Path.cwd()):
        if (candidate / "configs" / "geogrid_rules.json").is_file():
            return candidate
    return here.parent.parent.parent


def load_runtime_paths(
    db_path: Optional[str] = None,
    ledger_path: Optional[str | Path] = None,
    rules_config_path: Optional[str | Path] = None,
    soil_catalog_path: Optional[str | Path] = None,
) -> RuntimePaths:
    root = resolve_project_root()
    cfg_path = Path(
        rules_config_path
        or os.environ.get("GEOGRID_CONFIG_PATH")
        or (root / "configs" / "geogrid_rules.json")
    )
    soil_path = Path(
        soil_catalog_path
        or os.environ.get("GEOGRID_SOIL_CATALOG_PATH")
        or (root / "configs" / "soil_alkali_catalog.json")
    )
    resolved_db = db_path or os.environ.get("GEOGRID_DB_PATH") or str(root / "var" / "geogrid_hub.sqlite3")
    resolved_ledger_raw = ledger_path or os.environ.get("GEOGRID_LEDGER_PATH") or str(root / "var" / "rewrite_ledger.json")
    resolved_ledger = Path(resolved_ledger_raw) if resolved_ledger_raw != ":memory:" else None

    return RuntimePaths(
        project_root=root,
        rules_config_path=cfg_path,
        soil_catalog_path=soil_path,
        db_path=resolved_db,
        ledger_path=resolved_ledger,
        sample_data_dir=root / "sample_data",
    )


class GeogridStorage:
    """加载领域规则 JSON、土层目录并验证 SQLite WAL 可写性。"""

    def __init__(self, paths: Optional[RuntimePaths] = None) -> None:
        self.paths = paths or load_runtime_paths()
        self.db_degraded = False
        self.effective_db_path = self._prepare_db_path(self.paths.db_path)

    def _prepare_db_path(self, target: str) -> str:
        if target == ":memory:":
            return ":memory:"
        try:
            p = Path(target)
            p.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(p), timeout=2.0)
            conn.execute("PRAGMA journal_mode = WAL")
            conn.close()
            return str(p)
        except (OSError, sqlite3.Error):
            self.db_degraded = True
            return ":memory:"

    def load_rules_config(self) -> Dict[str, Any]:
        if self.paths.rules_config_path.is_file():
            return json.loads(self.paths.rules_config_path.read_text(encoding="utf-8"))
        return {}

    def load_soil_catalog(self) -> Dict[str, Any]:
        if self.paths.soil_catalog_path.is_file():
            return json.loads(self.paths.soil_catalog_path.read_text(encoding="utf-8"))
        return {}

    def parse_synonym_edges(self, rules_cfg: Dict[str, Any]) -> List[SynonymEdge]:
        raw_edges = rules_cfg.get("synonym_edges", [])
        return [
            SynonymEdge(src=str(item["src"]), dst=str(item["dst"]), weight=float(item.get("weight", 1.0)))
            for item in raw_edges
        ]

    def parse_calibration_samples(self, rules_cfg: Dict[str, Any]) -> List[CalibrationSample]:
        raw_pairs = rules_cfg.get("calibration_validation_pairs", [])
        return [
            CalibrationSample(logits=[float(v) for v in item["logits"]], label_index=int(item["label"]))
            for item in raw_pairs
        ]

    def parse_policy_rules(self, soil_cfg: Dict[str, Any]) -> List[PolicyRule]:
        rules: List[PolicyRule] = []
        for bucket_name in ("baseline_rules", "gray_canary_rules", "manual_overrides"):
            for item in soil_cfg.get(bucket_name, []):
                tier_raw = str(item.get("tier", "BASELINE")).upper()
                tier = PolicyTier[tier_raw] if tier_raw in PolicyTier.__members__ else PolicyTier.BASELINE
                action_raw = str(item.get("action", "ALLOW")).upper()
                action = PolicyAction(action_raw)
                rules.append(
                    PolicyRule(
                        rule_id=str(item["rule_id"]),
                        tier=tier,
                        polymer=str(item["polymer"]),
                        soil_env=str(item["soil_env"]),
                        min_ph=float(item.get("min_ph", 0.0)),
                        max_ph=float(item.get("max_ph", 14.0)),
                        action=action,
                        reason_code=str(item["reason_code"]),
                        detail=str(item.get("detail", "")),
                        enabled=bool(item.get("enabled", True)),
                    )
                )
        return rules

    def load_sample_json(self, filename: str) -> Dict[str, Any]:
        target = self.paths.sample_data_dir / filename
        if not target.is_file():
            raise FileNotFoundError(f"样例数据文件不存在: {target}")
        return json.loads(target.read_text(encoding="utf-8"))
