"""耐碱词典灰度发布/全量/回切、SQLite WAL 乐观锁事务及下游缓存失效传播服务。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from geotextile_spec_query.alkali_gray_policy.service import AlkaliGrayPolicyService
from geotextile_spec_query.grid_rewrite_ledger.service import GridRewriteLedgerService
from geotextile_spec_query.polymer_syngraph.service import PolymerSyngraphService

from .contracts import (
    DictHubState,
    DictReleaseMode,
    DictVersionRecord,
    InvalidationReceipt,
    PublishPayload,
    StaleVersionError,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_config_hash(payload: Dict[str, Any], mode: DictReleaseMode, gray_pct: int) -> str:
    """计算规范化词典与灰度策略的确定性 SHA-256 指纹。"""
    canonical = {
        "mode": mode.value,
        "gray_pct": int(gray_pct),
        "synonym_edges": sorted(
            payload.get("synonym_edges", []),
            key=lambda e: (str(e.get("src", "")), str(e.get("dst", ""))),
        ),
        "policy_rules": sorted(
            payload.get("policy_rules", []),
            key=lambda r: str(r.get("rule_id", "")),
        ),
        "manual_overrides": sorted(
            payload.get("manual_overrides", []),
            key=lambda r: str(r.get("rule_id", "")),
        ),
    }
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class GeogridDictHubService:
    """SQLite WAL 词典版本管理中心，支持乐观锁与下游三模块缓存失效传播。"""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        syngraph_service: Optional[PolymerSyngraphService] = None,
        policy_service: Optional[AlkaliGrayPolicyService] = None,
        ledger_service: Optional[GridRewriteLedgerService] = None,
        initial_payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._db_path = str(db_path)
        self._syngraph = syngraph_service
        self._policy = policy_service
        self._ledger = ledger_service
        self._extra_observers: Dict[str, Callable[[str], int]] = {}
        self._conn = self._open_wal_connection(self._db_path)
        self._init_schema(initial_payload or {
            "synonym_edges": [],
            "policy_rules": [],
            "manual_overrides": [],
        })

    def bind_downstream(
        self,
        syngraph_service: Optional[PolymerSyngraphService] = None,
        policy_service: Optional[AlkaliGrayPolicyService] = None,
        ledger_service: Optional[GridRewriteLedgerService] = None,
    ) -> None:
        if syngraph_service is not None:
            self._syngraph = syngraph_service
        if policy_service is not None:
            self._policy = policy_service
        if ledger_service is not None:
            self._ledger = ledger_service

    def register_observer(self, module_name: str, callback: Callable[[str], int]) -> None:
        self._extra_observers[module_name] = callback

    @staticmethod
    def _open_wal_connection(db_path: str) -> sqlite3.Connection:
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 3000")
        if db_path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self, initial_payload: Dict[str, Any]) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS dict_versions (
                version_seq INTEGER PRIMARY KEY,
                version_tag TEXT NOT NULL,
                mode TEXT NOT NULL,
                gray_pct INTEGER NOT NULL,
                config_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                operator TEXT NOT NULL,
                note TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS dict_active_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                active_version_seq INTEGER NOT NULL,
                baseline_version_seq INTEGER NOT NULL,
                config_hash TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS invalidation_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                prev_config_hash TEXT NOT NULL,
                new_config_hash TEXT NOT NULL,
                version_seq INTEGER NOT NULL,
                targets_json TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            )
            """
        )
        # 人工禁令是独立于词典发布版本的最高生效层：灰度发布/转正/回切只合并携带，
        # 绝不删除；进程重启后从该表恢复并重新叠加到当前生效规则集。
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS manual_bans (
                rule_id TEXT PRIMARY KEY,
                polymer TEXT NOT NULL,
                soil_env TEXT NOT NULL,
                min_ph REAL NOT NULL,
                max_ph REAL NOT NULL,
                action TEXT NOT NULL,
                reason_code TEXT NOT NULL,
                detail TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                effective_from TEXT,
                effective_to TEXT,
                source TEXT NOT NULL DEFAULT 'manual',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        cur = self._conn.execute("SELECT COUNT(*) AS cnt FROM dict_active_state")
        if cur.fetchone()["cnt"] == 0:
            now = _utc_now()
            cfg_hash = compute_config_hash(initial_payload, DictReleaseMode.BASELINE, 0)
            payload_json = json.dumps(initial_payload, ensure_ascii=False, sort_keys=True)
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    """
                    INSERT INTO dict_versions (
                        version_seq, version_tag, mode, gray_pct, config_hash,
                        payload_json, operator, note, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (1, "v1.0-baseline", DictReleaseMode.BASELINE.value, 0, cfg_hash, payload_json, "system", "初始基线词典", now),
                )
                self._conn.execute(
                    """
                    INSERT INTO dict_active_state (
                        id, active_version_seq, baseline_version_seq, config_hash, updated_at
                    ) VALUES (1, 1, 1, ?, ?)
                    """,
                    (cfg_hash, now),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def get_state(self) -> DictHubState:
        row = self._conn.execute(
            """
            SELECT s.active_version_seq, s.baseline_version_seq, s.config_hash, s.updated_at,
                   v.version_tag, v.mode, v.gray_pct
            FROM dict_active_state s
            JOIN dict_versions v ON v.version_seq = s.active_version_seq
            WHERE s.id = 1
            """
        ).fetchone()
        return DictHubState(
            active_version_seq=int(row["active_version_seq"]),
            active_version_tag=str(row["version_tag"]),
            baseline_version_seq=int(row["baseline_version_seq"]),
            mode=DictReleaseMode(str(row["mode"])),
            gray_pct=int(row["gray_pct"]),
            config_hash=str(row["config_hash"]),
            updated_at=str(row["updated_at"]),
        )

    def get_version(self, version_seq: int) -> Optional[DictVersionRecord]:
        row = self._conn.execute(
            "SELECT * FROM dict_versions WHERE version_seq = ?",
            (int(version_seq),),
        ).fetchone()
        if row is None:
            return None
        return DictVersionRecord(
            version_seq=int(row["version_seq"]),
            version_tag=str(row["version_tag"]),
            mode=DictReleaseMode(str(row["mode"])),
            gray_pct=int(row["gray_pct"]),
            config_hash=str(row["config_hash"]),
            created_at=str(row["created_at"]),
            operator=str(row["operator"]),
            note=str(row["note"]),
            payload=json.loads(str(row["payload_json"])),
        )

    def list_versions(self) -> List[DictVersionRecord]:
        rows = self._conn.execute("SELECT version_seq FROM dict_versions ORDER BY version_seq ASC").fetchall()
        records: List[DictVersionRecord] = []
        for r in rows:
            rec = self.get_version(int(r["version_seq"]))
            if rec is not None:
                records.append(rec)
        return records

    def _propagate_invalidation(self, prev_hash: str, new_hash: str, version_seq: int) -> InvalidationReceipt:
        counts: Dict[str, int] = {}
        if self._syngraph is not None:
            counts["polymer_syngraph"] = self._syngraph.invalidate_for_config(new_hash)
        if self._policy is not None:
            counts["alkali_gray_policy"] = self._policy.invalidate_for_config(new_hash)
        if self._ledger is not None:
            counts["grid_rewrite_ledger"] = self._ledger.invalidate_for_config(new_hash)
        for mod_name, cb in self._extra_observers.items():
            counts[mod_name] = int(cb(new_hash))

        now = _utc_now()
        self._conn.execute(
            """
            INSERT INTO invalidation_events (prev_config_hash, new_config_hash, version_seq, targets_json, recorded_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (prev_hash, new_hash, version_seq, json.dumps(counts, ensure_ascii=False, sort_keys=True), now),
        )
        return InvalidationReceipt(
            prev_config_hash=prev_hash,
            new_config_hash=new_hash,
            version_seq=version_seq,
            invalidated_modules=counts,
            recorded_at=now,
        )

    def _commit_transition(
        self,
        expected_version: int,
        version_tag: str,
        mode: DictReleaseMode,
        gray_pct: int,
        payload_dict: Dict[str, Any],
        operator: str,
        note: str,
        update_baseline: bool,
    ) -> DictHubState:
        now = _utc_now()
        clamped_pct = max(0, min(100, int(gray_pct)))
        new_hash = compute_config_hash(payload_dict, mode, clamped_pct)
        payload_json = json.dumps(payload_dict, ensure_ascii=False, sort_keys=True)

        self._conn.execute("BEGIN IMMEDIATE")
        try:
            cur_row = self._conn.execute(
                "SELECT active_version_seq, baseline_version_seq, config_hash FROM dict_active_state WHERE id = 1"
            ).fetchone()
            actual_ver = int(cur_row["active_version_seq"])
            if actual_ver != int(expected_version):
                self._conn.execute("ROLLBACK")
                raise StaleVersionError(int(expected_version), actual_ver)

            prev_hash = str(cur_row["config_hash"])
            next_ver = actual_ver + 1
            baseline_seq = next_ver if update_baseline else int(cur_row["baseline_version_seq"])

            self._conn.execute(
                """
                INSERT INTO dict_versions (
                    version_seq, version_tag, mode, gray_pct, config_hash,
                    payload_json, operator, note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (next_ver, version_tag, mode.value, clamped_pct, new_hash, payload_json, operator, note, now),
            )
            upd = self._conn.execute(
                """
                UPDATE dict_active_state
                SET active_version_seq = ?, baseline_version_seq = ?, config_hash = ?, updated_at = ?
                WHERE id = 1 AND active_version_seq = ?
                """,
                (next_ver, baseline_seq, new_hash, now, actual_ver),
            )
            if upd.rowcount != 1:
                self._conn.execute("ROLLBACK")
                raise StaleVersionError(int(expected_version), actual_ver)
            self._conn.execute("COMMIT")
        except Exception:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK")
            raise

        receipt = self._propagate_invalidation(prev_hash, new_hash, next_ver)
        state = self.get_state()
        state.last_invalidation = receipt
        return state

    def publish_canary(self, req: PublishPayload) -> DictHubState:
        """灰度发布新耐碱词典版本（需提供当前期望版本号以通过乐观锁）。"""
        payload_dict = {
            "synonym_edges": req.synonym_edges,
            "policy_rules": req.policy_rules,
            "manual_overrides": req.manual_overrides,
        }
        return self._commit_transition(
            expected_version=req.expected_version,
            version_tag=req.version_tag,
            mode=DictReleaseMode.CANARY,
            gray_pct=req.gray_pct,
            payload_dict=payload_dict,
            operator=req.operator,
            note=req.note or "灰度放量发布",
            update_baseline=False,
        )

    def promote_to_baseline(self, expected_version: int, operator: str = "subgrade_maintainer") -> DictHubState:
        """将当前灰度词典全量转正为新基线版本。"""
        cur_state = self.get_state()
        cur_rec = self.get_version(cur_state.active_version_seq)
        assert cur_rec is not None
        return self._commit_transition(
            expected_version=expected_version,
            version_tag=f"{cur_rec.version_tag}-baseline",
            mode=DictReleaseMode.BASELINE,
            gray_pct=100,
            payload_dict=cur_rec.payload,
            operator=operator,
            note="灰度全量转正为基线",
            update_baseline=True,
        )

    def rollback_to_baseline(
        self,
        expected_version: int,
        target_version_seq: Optional[int] = None,
        operator: str = "subgrade_maintainer",
        reason: str = "耐碱策略异常回切",
    ) -> DictHubState:
        """回切至上一稳定基线或指定历史版本，并同步失效下游三模块缓存。"""
        cur_state = self.get_state()
        target_seq = target_version_seq if target_version_seq is not None else cur_state.baseline_version_seq
        target_rec = self.get_version(target_seq)
        if target_rec is None:
            raise ValueError(f"回切目标版本不存在: {target_seq}")
        return self._commit_transition(
            expected_version=expected_version,
            version_tag=f"{target_rec.version_tag}-rollback",
            mode=DictReleaseMode.ROLLBACK,
            gray_pct=0,
            payload_dict=target_rec.payload,
            operator=operator,
            note=reason,
            update_baseline=False,
        )

    def list_invalidation_events(self) -> List[Dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM invalidation_events ORDER BY event_id ASC").fetchall()
        return [
            {
                "event_id": int(r["event_id"]),
                "prev_config_hash": str(r["prev_config_hash"]),
                "new_config_hash": str(r["new_config_hash"]),
                "version_seq": int(r["version_seq"]),
                "targets": json.loads(str(r["targets_json"])),
                "recorded_at": str(r["recorded_at"]),
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # 仍生效人工禁令的持久化治理层（跨灰度/转正/回切/重启存续）
    # ------------------------------------------------------------------
    def upsert_manual_ban(self, ban: Dict[str, Any]) -> Dict[str, Any]:
        """新增或更新一条人工禁令（按 rule_id 幂等），返回持久化后的禁令视图。"""
        now = _utc_now()
        rule_id = str(ban["rule_id"])
        existing = self._conn.execute(
            "SELECT created_at FROM manual_bans WHERE rule_id = ?", (rule_id,)
        ).fetchone()
        created_at = str(existing["created_at"]) if existing is not None else now
        self._conn.execute(
            """
            INSERT INTO manual_bans (
                rule_id, polymer, soil_env, min_ph, max_ph, action, reason_code, detail,
                enabled, effective_from, effective_to, source, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(rule_id) DO UPDATE SET
                polymer=excluded.polymer,
                soil_env=excluded.soil_env,
                min_ph=excluded.min_ph,
                max_ph=excluded.max_ph,
                action=excluded.action,
                reason_code=excluded.reason_code,
                detail=excluded.detail,
                enabled=excluded.enabled,
                effective_from=excluded.effective_from,
                effective_to=excluded.effective_to,
                source=excluded.source,
                updated_at=excluded.updated_at
            """,
            (
                rule_id,
                str(ban["polymer"]).upper(),
                str(ban["soil_env"]),
                float(ban.get("min_ph", 0.0)),
                float(ban.get("max_ph", 14.0)),
                str(ban.get("action", "BLOCK")).upper(),
                str(ban.get("reason_code", "MANUAL_OVERRIDE_TRIGGERED")),
                str(ban.get("detail", "")),
                1 if bool(ban.get("enabled", True)) else 0,
                ban.get("effective_from") or None,
                ban.get("effective_to") or None,
                str(ban.get("source", "manual")),
                created_at,
                now,
            ),
        )
        return self.get_manual_ban(rule_id)  # type: ignore[return-value]

    def get_manual_ban(self, rule_id: str) -> Optional[Dict[str, Any]]:
        row = self._conn.execute("SELECT * FROM manual_bans WHERE rule_id = ?", (str(rule_id),)).fetchone()
        return None if row is None else self._row_to_manual_ban(row)

    @staticmethod
    def _row_to_manual_ban(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "rule_id": str(row["rule_id"]),
            "tier": "MANUAL_DISABLE",
            "polymer": str(row["polymer"]),
            "soil_env": str(row["soil_env"]),
            "min_ph": float(row["min_ph"]),
            "max_ph": float(row["max_ph"]),
            "action": str(row["action"]),
            "reason_code": str(row["reason_code"]),
            "detail": str(row["detail"]),
            "enabled": bool(int(row["enabled"])),
            "effective_from": row["effective_from"],
            "effective_to": row["effective_to"],
            "source": str(row["source"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def list_manual_bans(
        self,
        active_only: bool = False,
        at: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """列出人工禁令；``active_only`` 时仅返回启用且在生效时间窗内的禁令。"""
        moment = at or _utc_now()
        sql = "SELECT * FROM manual_bans"
        params: List[Any] = []
        if active_only:
            sql += (
                " WHERE enabled = 1"
                " AND (effective_from IS NULL OR effective_from <= ?)"
                " AND (effective_to IS NULL OR effective_to >= ?)"
            )
            params.extend([moment, moment])
        sql += " ORDER BY rule_id ASC"
        rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_manual_ban(r) for r in rows]

    def set_manual_ban_enabled(self, rule_id: str, enabled: bool) -> bool:
        cur = self._conn.execute(
            "UPDATE manual_bans SET enabled = ?, updated_at = ? WHERE rule_id = ?",
            (1 if enabled else 0, _utc_now(), str(rule_id)),
        )
        return cur.rowcount == 1

    def delete_manual_ban(self, rule_id: str) -> bool:
        cur = self._conn.execute("DELETE FROM manual_bans WHERE rule_id = ?", (str(rule_id),))
        return cur.rowcount == 1

    def active_manual_override_dicts(self, at: Optional[str] = None) -> List[Dict[str, Any]]:
        """生成可写入版本 payload / 解析为 PolicyRule 的人工覆盖字典列表。"""
        return [
            {
                "rule_id": b["rule_id"],
                "tier": "MANUAL_DISABLE",
                "polymer": b["polymer"],
                "soil_env": b["soil_env"],
                "min_ph": b["min_ph"],
                "max_ph": b["max_ph"],
                "action": b["action"],
                "reason_code": b["reason_code"],
                "detail": b["detail"],
                "enabled": b["enabled"],
                "effective_from": b["effective_from"],
                "effective_to": b["effective_to"],
                "source": b["source"],
            }
            for b in self.list_manual_bans(active_only=True, at=at)
        ]
