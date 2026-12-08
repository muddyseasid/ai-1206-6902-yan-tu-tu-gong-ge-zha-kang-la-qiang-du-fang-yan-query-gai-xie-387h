"""土工格栅抗拉强度方言改写与耐碱词典灰度多模块编排引擎。"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Dict, List, Optional, Sequence

from geotextile_spec_query.alkali_gray_policy import (
    AlkaliGrayPolicyService,
    GrayRoute,
    PolicyAction,
    PolicyRule,
    QueryGrayRouter,
    SoilContext,
)
from geotextile_spec_query.geogrid_bench_eval import (
    BenchEvalReport,
    EvalQueryCase,
    GeogridBenchEvalService,
)
from geotextile_spec_query.geogrid_dict_hub import (
    DictHubState,
    GeogridDictHubService,
    PublishPayload,
)
from geotextile_spec_query.geogrid_score_cal import GeogridScoreCalService
from geotextile_spec_query.grid_rewrite_ledger import (
    AlkaliVoucherRecord,
    GridRewriteLedgerService,
)
from geotextile_spec_query.grid_term_scanner import GridTermScannerService, TokenKind
from geotextile_spec_query.polymer_syngraph import PolymerSyngraphService, SynonymEdge
from geotextile_spec_query.tensile_unit_norm import TensileUnitNormService

from .storage import GeogridStorage, load_runtime_paths


class GeogridQueryOrchestrator:
    """串联 8 个独立业务子包的端到端查询改写、耐碱仲裁、灰度控制与评测门面。"""

    def __init__(
        self,
        db_path: Optional[str] = None,
        ledger_path: Optional[str] = None,
        storage: Optional[GeogridStorage] = None,
    ) -> None:
        if storage is None:
            paths = load_runtime_paths(db_path=db_path, ledger_path=ledger_path)
            storage = GeogridStorage(paths)
        self.storage = storage
        self._rules_cfg = self.storage.load_rules_config()
        self._soil_cfg = self.storage.load_soil_catalog()

        self.scanner = GridTermScannerService(
            dialect_map=self._rules_cfg.get("dialect_aliases"),
        )
        self.unit_norm = TensileUnitNormService(
            standard_grades=self._rules_cfg.get("standard_strength_grades_kn_m"),
            thickness_defaults=self._rules_cfg.get("polymer_thickness_defaults_mm"),
            coverage_defaults=self._rules_cfg.get("polymer_coverage_ratio"),
        )
        edges = self.storage.parse_synonym_edges(self._rules_cfg) or None
        self.syngraph = PolymerSyngraphService(default_edges=edges)

        policy_rules = self.storage.parse_policy_rules(self._soil_cfg) or None
        self.policy = AlkaliGrayPolicyService(rules=policy_rules, gray_rollout_pct=0)

        self.calibrator = GeogridScoreCalService(
            temperature=float(self._rules_cfg.get("default_temperature", 1.35)),
            energy_threshold=float(self._rules_cfg.get("energy_threshold", -1.8)),
            min_confidence=float(self._rules_cfg.get("min_confidence", 0.42)),
        )
        cal_samples = self.storage.parse_calibration_samples(self._rules_cfg)
        if cal_samples:
            self.fit_report = self.calibrator.fit_temperature(cal_samples, update_self=True)
        else:
            self.fit_report = None

        self.ledger = GridRewriteLedgerService(ledger_path=self.storage.paths.ledger_path)
        initial_payload = {
            "synonym_edges": self._rules_cfg.get("synonym_edges", []),
            "policy_rules": (
                self._soil_cfg.get("baseline_rules", [])
                + self._soil_cfg.get("gray_canary_rules", [])
            ),
            "manual_overrides": [],
        }
        self.dict_hub = GeogridDictHubService(
            db_path=self.storage.effective_db_path,
            syngraph_service=self.syngraph,
            policy_service=self.policy,
            ledger_service=self.ledger,
            initial_payload=initial_payload,
        )
        self.gray_router = QueryGrayRouter()
        # 同义图边仅来自版本载荷、按哈希不可变，可缓存；策略规则还会叠加独立的
        # 持久化人工禁令层（其变更不改变旧版本哈希），因此规则每次按当前人工层重解析。
        self._route_edges_cache: Dict[str, List[SynonymEdge]] = {}

        state = self.dict_hub.get_state()
        self.ledger.invalidate_for_config(state.config_hash)
        # 重启后按 SQLite 中当前生效版本快照 + 持久化人工禁令恢复运行时规则，
        # 而不是仅依赖随仓库的静态配置文件。
        self._restore_active_release(state)

        self.bench_eval = GeogridBenchEvalService()

        # 重启后台账中绑定旧 config_hash 的失效凭证按当前生效规则重算排序与拦截。
        try:
            self.startup_reconcile_report: Dict[str, Any] = self.reconcile_stale_vouchers(
                reason="restart"
            )
        except Exception as exc:  # noqa: BLE001 - 重算失败不得阻断服务启动
            self.startup_reconcile_report = {"reason": "restart", "error": str(exc)}

    def close(self) -> None:
        self.dict_hub.close()

    # ------------------------------------------------------------------
    # 生效版本恢复、人工禁令叠加与查询级灰度选流
    # ------------------------------------------------------------------
    def _manual_override_dicts(self, payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        """合并持久化人工禁令表（权威）与版本载荷内的人工覆盖快照。"""
        durable = self.dict_hub.active_manual_override_dicts()
        durable_ids = {str(r["rule_id"]) for r in durable}
        carried = [
            dict(r)
            for r in payload.get("manual_overrides", [])
            if str(r.get("rule_id")) not in durable_ids and bool(r.get("enabled", True))
        ]
        return durable + carried

    def _rules_for_payload(self, payload: Dict[str, Any], cache_hash: Optional[str] = None) -> List[PolicyRule]:
        # cache_hash 仅用于调用方可读性；人工禁令层独立于版本载荷，故不做跨次缓存。
        rule_dicts = list(payload.get("policy_rules", [])) + self._manual_override_dicts(payload)
        return self.storage.parse_policy_rules({"baseline_rules": rule_dicts})

    def _edges_for_payload(self, payload: Dict[str, Any], cache_hash: Optional[str] = None) -> List[SynonymEdge]:
        if cache_hash is not None and cache_hash in self._route_edges_cache:
            return self._route_edges_cache[cache_hash]
        raw_edges = payload.get("synonym_edges", []) or self._rules_cfg.get("synonym_edges", [])
        edges = [
            SynonymEdge(str(e["src"]), str(e["dst"]), float(e.get("weight", 1.0)))
            for e in raw_edges
        ]
        if cache_hash is not None:
            self._route_edges_cache[cache_hash] = edges
        return edges

    def _seed_manual_bans_from_payload(self, payload: Dict[str, Any]) -> None:
        """旧版本库重启迁移：把当前生效载荷内的人工禁令补登到持久化禁令表。"""
        for raw in payload.get("manual_overrides", []):
            try:
                self.dict_hub.upsert_manual_ban({
                    "rule_id": str(raw["rule_id"]),
                    "polymer": str(raw.get("polymer", "")),
                    "soil_env": str(raw.get("soil_env", "*")),
                    "min_ph": float(raw.get("min_ph", 0.0)),
                    "max_ph": float(raw.get("max_ph", 14.0)),
                    "action": str(raw.get("action", "BLOCK")),
                    "reason_code": str(raw.get("reason_code", "MANUAL_OVERRIDE_TRIGGERED")),
                    "detail": str(raw.get("detail", "")),
                    "enabled": bool(raw.get("enabled", True)),
                    "effective_from": raw.get("effective_from"),
                    "effective_to": raw.get("effective_to"),
                    "source": str(raw.get("source", "payload_carryforward")),
                })
            except (KeyError, ValueError, TypeError):
                continue

    def _apply_release_state(self, state: DictHubState) -> None:
        """把某个发布状态对应的版本快照（同义图 + 策略规则 + 人工禁令）装载到运行时。"""
        rec = self.dict_hub.get_version(state.active_version_seq)
        if rec is None:
            return
        self._seed_manual_bans_from_payload(rec.payload)
        edges = self._edges_for_payload(rec.payload, cache_hash=state.config_hash)
        self.syngraph.update_edges(edges, state.config_hash)
        rules = self._rules_for_payload(rec.payload, cache_hash=state.config_hash)
        self.policy.set_rules(
            rules,
            gray_rollout_pct=state.gray_pct,
            config_hash=state.config_hash,
        )

    def _restore_active_release(self, state: DictHubState) -> None:
        self._apply_release_state(state)

    def _resolve_route(
        self,
        raw_query: str,
        query_id: Optional[str],
        gray_bucket: Optional[int],
        state: DictHubState,
    ) -> Dict[str, Any]:
        """决定本次查询使用新版灰度还是复现上一稳定基线，并定位对应版本快照。"""
        route_decision = self.gray_router.decide(
            query_key=query_id or raw_query,
            gray_pct=state.gray_pct,
            mode=state.mode.value,
            gray_bucket=gray_bucket,
        )
        active_rec = self.dict_hub.get_version(state.active_version_seq)
        assert active_rec is not None
        if route_decision.route == GrayRoute.BASELINE_FALLBACK:
            target_seq = state.baseline_version_seq or state.active_version_seq
            target_rec = self.dict_hub.get_version(target_seq) or active_rec
            return {
                "decision": route_decision,
                "record": target_rec,
                "config_hash": target_rec.config_hash,
                "payload": target_rec.payload,
                "runtime_active": False,
                "ctx_threshold": -1,
                "bucket": route_decision.bucket,
            }
        return {
            "decision": route_decision,
            "record": active_rec,
            "config_hash": state.config_hash,
            "payload": active_rec.payload,
            "runtime_active": True,
            "ctx_threshold": state.gray_pct,
            "bucket": route_decision.bucket,
        }

    def _expand_route_equivalence(
        self,
        seed_term: str,
        md_grade: int,
        td_grade: int,
        is_uniaxial: bool,
        route_ctx: Dict[str, Any],
    ):
        if route_ctx["runtime_active"]:
            return self.syngraph.expand_equivalence(
                seed_term=seed_term,
                md_grade=md_grade,
                td_grade=td_grade,
                is_uniaxial=is_uniaxial,
                config_hash=route_ctx["config_hash"],
            )
        return self.syngraph.expand_equivalence(
            seed_term=seed_term,
            md_grade=md_grade,
            td_grade=td_grade,
            is_uniaxial=is_uniaxial,
            config_hash=route_ctx["config_hash"],
            extra_edges=self._edges_for_payload(route_ctx["payload"], cache_hash=route_ctx["config_hash"]),
        )

    def _extract_numeric_spec(
        self,
        tokens: Sequence[Any],
        default_polymer: str = "PET",
    ) -> Dict[str, Any]:
        polymer = default_polymer
        direction_hint = "双向"
        warp_knitted = False
        md_val = 50.0
        td_val: Optional[float] = None
        unit_text = "kN/m"
        elongation: Optional[float] = None
        thickness: Optional[float] = None

        for tok in tokens:
            if tok.kind == TokenKind.POLYMER and polymer == default_polymer:
                polymer = tok.canonical_hint
            elif tok.kind == TokenKind.DIRECTION:
                if tok.canonical_hint == "经编":
                    warp_knitted = True
                else:
                    direction_hint = tok.canonical_hint
            elif tok.kind == TokenKind.STRENGTH_PAIR:
                parts = tok.canonical_hint.split("x")
                md_val = float(parts[0])
                td_val = float(parts[1])
            elif tok.kind == TokenKind.STRENGTH_SINGLE:
                parts = tok.canonical_hint.split(" ", 1)
                md_val = float(parts[0])
                unit_text = parts[1]
            elif tok.kind == TokenKind.UNIT:
                unit_text = tok.canonical_hint
            elif tok.kind == TokenKind.ELONGATION:
                elongation = float(tok.canonical_hint.split("<=")[-1].rstrip("%"))
            elif tok.kind == TokenKind.THICKNESS:
                thickness = float(tok.canonical_hint.split("=")[-1].rstrip("mm"))

        return {
            "polymer": polymer,
            "direction_hint": direction_hint,
            "warp_knitted": warp_knitted,
            "md_val": md_val,
            "td_val": td_val,
            "unit_text": unit_text,
            "elongation": elongation,
            "thickness": thickness,
        }

    def rewrite_and_verify(
        self,
        raw_query: str,
        soil_env: str = "neutral_clay",
        soil_ph: float = 7.0,
        gray_bucket: Optional[int] = None,
        candidate_logits: Optional[Dict[str, float]] = None,
        query_id: Optional[str] = None,
        lineage: Optional[Dict[str, Any]] = None,
        voucher_status: str = "ACTIVE",
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """执行扫描、量纲归一、同义拆环改写、查询级灰度选流、耐碱仲裁、校准/OOD 拒识及凭证落盘。"""
        dict_state = self.dict_hub.get_state()
        cfg_hash = dict_state.config_hash
        route_ctx = self._resolve_route(raw_query, query_id, gray_bucket, dict_state)
        route_decision = route_ctx["decision"]
        effective_rule_hash = route_ctx["config_hash"]
        cache_key = self.ledger.build_cache_key(
            raw_query, soil_env, soil_ph, route_ctx["bucket"], cfg_hash
        )

        scan_res = self.scanner.scan(raw_query)
        extracted = self._extract_numeric_spec(scan_res.tokens)
        norm_spec = self.unit_norm.normalize(
            md_value=extracted["md_val"],
            unit_text=extracted["unit_text"],
            td_value=extracted["td_val"],
            polymer=extracted["polymer"],
            direction_hint=extracted["direction_hint"],
            warp_knitted=extracted["warp_knitted"],
            elongation_pct=extracted["elongation"],
            thickness_mm=extracted["thickness"],
        )

        is_uniaxial = norm_spec.direction.value == "UNIAXIAL"
        eq_set = self._expand_route_equivalence(
            seed_term=extracted["polymer"],
            md_grade=norm_spec.snapped_md_grade,
            td_grade=norm_spec.snapped_td_grade,
            is_uniaxial=is_uniaxial,
            route_ctx=route_ctx,
        )

        soil_ctx = SoilContext(
            soil_env=soil_env,
            soil_ph=float(soil_ph),
            gray_bucket=int(route_ctx["bucket"]),
            gray_threshold=int(route_ctx["ctx_threshold"]),
        )
        if route_ctx["runtime_active"]:
            alkali_decision = self.policy.evaluate(
                polymer=eq_set.canonical_polymer,
                soil_ctx=soil_ctx,
                config_hash=cfg_hash,
            )
        else:
            route_rules = self._rules_for_payload(
                route_ctx["payload"], cache_hash=effective_rule_hash
            )
            alkali_decision = self.policy.evaluate(
                polymer=eq_set.canonical_polymer,
                soil_ctx=soil_ctx,
                config_hash=effective_rule_hash,
                rules_override=route_rules,
            )

        interval_conflict_dicts = [c.to_dict() for c in alkali_decision.interval_conflicts]
        if alkali_decision.action == PolicyAction.HOLD:
            conflict_resolution = (
                "UNRESOLVED_SAME_LEVEL"
                if any(c.hold for c in alkali_decision.interval_conflicts)
                else "RULE_HOLD"
            )
        elif interval_conflict_dicts:
            conflict_resolution = "PRIORITY_ARBITRATED"
        else:
            conflict_resolution = "ARBITRATED"

        logits_in = candidate_logits
        if logits_in is None:
            logits_in = {
                spec: round(3.4 - idx * 0.65, 3)
                for idx, spec in enumerate(eq_set.spec_rewrites[:4])
            }
        cal_outcome = self.calibrator.calibrate_candidates(logits_in)

        blocked_specs: List[str] = []
        filtered_rewrites: List[str] = []
        if alkali_decision.action == PolicyAction.HOLD:
            # 效力无法认定的区间：暂缓放行，仅登记被拦截的原材质候选，不输出任何改写。
            blocked_specs = [
                spec for spec in eq_set.spec_rewrites
                if spec.startswith(eq_set.canonical_polymer) or eq_set.canonical_polymer in spec
            ]
            filtered_rewrites = []
        elif alkali_decision.action in {PolicyAction.BLOCK, PolicyAction.DOWNGRADE}:
            blocked_specs = [
                spec for spec in eq_set.spec_rewrites
                if spec.startswith(eq_set.canonical_polymer) or eq_set.canonical_polymer in spec
            ]
            for sub_poly in alkali_decision.recommended_substitutes:
                sub_eq = self._expand_route_equivalence(
                    seed_term=sub_poly,
                    md_grade=norm_spec.snapped_md_grade,
                    td_grade=norm_spec.snapped_td_grade,
                    is_uniaxial=is_uniaxial,
                    route_ctx=route_ctx,
                )
                for s in sub_eq.spec_rewrites:
                    if s not in filtered_rewrites and s not in blocked_specs:
                        filtered_rewrites.append(s)
        else:
            filtered_rewrites = list(eq_set.spec_rewrites)

        if cal_outcome.ood_rejected:
            filtered_rewrites = []

        voucher_rec = (
            AlkaliVoucherRecord(
                blocked_polymer=alkali_decision.voucher.blocked_polymer,
                soil_env=alkali_decision.voucher.soil_env,
                soil_ph=alkali_decision.voucher.soil_ph,
                reason_code=alkali_decision.voucher.reason_code,
                winning_rule_id=alkali_decision.voucher.winning_rule_id,
                recommended_substitutes=list(alkali_decision.voucher.recommended_substitutes),
                detail=alkali_decision.voucher.detail,
                conflicts=[c.to_dict() for c in alkali_decision.voucher.conflicts]
                or interval_conflict_dicts,
                resolution=conflict_resolution,
            )
            if alkali_decision.voucher is not None
            else None
        )

        warnings = list(norm_spec.warnings)
        if self.storage.db_degraded:
            warnings.append("SQLITE_MEMORY_FALLBACK")
        if alkali_decision.action == PolicyAction.HOLD:
            warnings.append("ACID_ALKALI_INTERVAL_CONFLICT_HOLD")
        if route_decision.route == GrayRoute.BASELINE_FALLBACK:
            warnings.append("GRAY_ROUTE_BASELINE_REPRODUCTION")

        release_decision = "HELD" if alkali_decision.action == PolicyAction.HOLD else "RELEASED"
        ledger_res = self.ledger.record_voucher(
            query_raw=raw_query,
            normalized_query=scan_res.normalized_query,
            canonical_polymer=eq_set.canonical_polymer,
            md_kn_m=norm_spec.md_kn_m,
            td_kn_m=norm_spec.td_kn_m,
            equivalent_specs=filtered_rewrites,
            blocked_specs=blocked_specs,
            alkali_action=alkali_decision.action.value,
            alkali_voucher=voucher_rec,
            calibration_status=cal_outcome.status_code,
            ood_rejected=cal_outcome.ood_rejected,
            config_hash=cfg_hash,
            dict_version=dict_state.active_version_seq,
            cache_key=cache_key,
            warnings=warnings,
            query_id=query_id,
            soil_env_ctx=soil_env,
            soil_ph_ctx=float(soil_ph),
            gray_bucket=int(route_ctx["bucket"]),
            route=route_decision.route.value,
            rule_config_hash=effective_rule_hash,
            voucher_status=voucher_status,
            release_decision=release_decision,
            interval_conflicts=interval_conflict_dicts,
            lineage=lineage or {},
            dry_run=dry_run,
        )

        route_info = route_decision.to_dict()
        route_info["active_config_hash"] = cfg_hash
        route_info["rule_config_hash"] = effective_rule_hash
        return {
            "voucher": ledger_res.voucher.to_dict(),
            "ledger_cache_hit": ledger_res.cache_hit,
            "release_decision": release_decision,
            "gray_route": route_info,
            "scanner": {
                "normalized_query": scan_res.normalized_query,
                "dialect_rewrites": scan_res.dialect_rewrites,
                "diagnostics": asdict(scan_res.diagnostics) if scan_res.diagnostics else None,
                "tokens": [
                    {
                        "kind": t.kind.value,
                        "normalized_text": t.normalized_text,
                        "canonical_hint": t.canonical_hint,
                        "orig_span": [t.orig_start, t.orig_end],
                        "original_slice": t.original_slice,
                    }
                    for t in scan_res.tokens
                ],
            },
            "tensile_norm": {
                "direction": norm_spec.direction.value,
                "source_unit": norm_spec.source_unit.value,
                "md_kn_m": norm_spec.md_kn_m,
                "td_kn_m": norm_spec.td_kn_m,
                "snapped_grade": f"{norm_spec.snapped_md_grade}-{norm_spec.snapped_td_grade}",
                "modulus_2pct_kn_m": norm_spec.modulus_equivalent.modulus_2pct_kn_m,
                "modulus_5pct_kn_m": norm_spec.modulus_equivalent.modulus_5pct_kn_m,
                "modulus_codes": norm_spec.modulus_equivalent.equivalent_codes,
            },
            "syngraph": {
                "canonical_polymer": eq_set.canonical_polymer,
                "equivalent_terms": eq_set.equivalent_terms,
                "resolved_cycles": [asdict(c) for c in eq_set.resolved_cycles],
                "cache_hit": eq_set.cache_hit,
            },
            "alkali_policy": {
                "action": alkali_decision.action.value,
                "winning_rule_id": alkali_decision.winning_rule.rule_id if alkali_decision.winning_rule else None,
                "conflicts": [asdict(c) for c in alkali_decision.conflicts],
                "interval_conflicts": interval_conflict_dicts,
                "hold": alkali_decision.action == PolicyAction.HOLD,
                "hold_reason": alkali_decision.hold_reason,
                "resolution": conflict_resolution,
                "cache_hit": alkali_decision.cache_hit,
            },
            "calibration": {
                "temperature": cal_outcome.temperature,
                "free_energy": cal_outcome.free_energy,
                "max_prob": cal_outcome.max_prob,
                "ood_rejected": cal_outcome.ood_rejected,
                "status_code": cal_outcome.status_code,
                "candidates": [asdict(c) for c in cal_outcome.candidates],
            },
            "dict_state": {
                "version_seq": dict_state.active_version_seq,
                "version_tag": dict_state.active_version_tag,
                "mode": dict_state.mode.value,
                "gray_pct": dict_state.gray_pct,
                "config_hash": dict_state.config_hash,
            },
        }

    def publish_canary(
        self,
        version_tag: str,
        expected_version: int,
        gray_pct: int,
        extra_edges: Optional[List[Dict[str, Any]]] = None,
        extra_rules: Optional[List[Dict[str, Any]]] = None,
        operator: str = "subgrade_maintainer",
    ) -> DictHubState:
        """发布耐碱词典灰度版本。

        新版本载荷会全量携带仍生效的人工禁令（持久化禁令表为准），
        因此新灰度发布绝不会冲掉人工禁令；发布后装载对应版本快照到运行时。
        """
        base_edges = list(self._rules_cfg.get("synonym_edges", [])) + list(extra_edges or [])
        base_rules = (
            list(self._soil_cfg.get("baseline_rules", []))
            + list(self._soil_cfg.get("gray_canary_rules", []))
            + list(extra_rules or [])
        )
        manual_dicts = self.dict_hub.active_manual_override_dicts()
        req = PublishPayload(
            version_tag=version_tag,
            expected_version=expected_version,
            gray_pct=gray_pct,
            synonym_edges=base_edges,
            policy_rules=base_rules,
            manual_overrides=manual_dicts,
            operator=operator,
        )
        state = self.dict_hub.publish_canary(req)
        self._route_edges_cache.pop(state.config_hash, None)
        self._apply_release_state(state)
        return state

    def promote_to_baseline(
        self,
        expected_version: int,
        operator: str = "subgrade_maintainer",
    ) -> DictHubState:
        """灰度全量转正：装载转正版本，并保证人工禁令层继续叠加生效。"""
        state = self.dict_hub.promote_to_baseline(expected_version=expected_version, operator=operator)
        self._apply_release_state(state)
        return state

    def rollback_to_baseline(
        self,
        expected_version: int,
        target_version_seq: Optional[int] = None,
        operator: str = "subgrade_maintainer",
        reason: str = "耐碱策略异常回切",
    ) -> DictHubState:
        """回切稳定基线：装载回切版本规则，并按当前生效规则重算失效旧凭证。"""
        state = self.dict_hub.rollback_to_baseline(
            expected_version=expected_version,
            target_version_seq=target_version_seq,
            operator=operator,
            reason=reason,
        )
        self._apply_release_state(state)
        state.reconciliation = self.reconcile_stale_vouchers(reason="rollback")  # type: ignore[attr-defined]
        return state

    def set_manual_override(
        self,
        rule_id: str,
        polymer: str,
        soil_env: str,
        min_ph: float,
        max_ph: float,
        action: str,
        reason_code: str,
        detail: str,
        expected_version: int,
        effective_from: Optional[str] = None,
        effective_to: Optional[str] = None,
    ) -> DictHubState:
        """下发手动最高优先级禁令/放行：持久化到人工禁令表并提交词典版本变更。

        人工禁令独立于后续灰度/转正/回切存续；版本载荷同时保存全量人工层快照，
        供审计与重启恢复。
        """
        action_value = PolicyAction(action.upper()).value
        self.dict_hub.upsert_manual_ban({
            "rule_id": rule_id,
            "polymer": polymer.upper(),
            "soil_env": soil_env,
            "min_ph": min_ph,
            "max_ph": max_ph,
            "action": action_value,
            "reason_code": reason_code,
            "detail": detail,
            "enabled": True,
            "effective_from": effective_from,
            "effective_to": effective_to,
            "source": "manual_review",
        })

        cur_state = self.dict_hub.get_state()
        cur_rec = self.dict_hub.get_version(cur_state.active_version_seq)
        assert cur_rec is not None
        manual_dicts = self.dict_hub.active_manual_override_dicts()
        req = PublishPayload(
            version_tag=f"{cur_rec.version_tag}-override",
            expected_version=expected_version,
            gray_pct=cur_rec.gray_pct,
            synonym_edges=cur_rec.payload.get("synonym_edges", []),
            policy_rules=cur_rec.payload.get("policy_rules", []),
            manual_overrides=manual_dicts,
            note=f"手动覆盖规则 {rule_id}",
        )
        state = self.dict_hub.publish_canary(req)
        self._route_edges_cache.pop(state.config_hash, None)
        self._apply_release_state(state)
        return state

    def list_manual_bans(self, active_only: bool = False) -> List[Dict[str, Any]]:
        return self.dict_hub.list_manual_bans(active_only=active_only)

    def plan_query_routes(self, queries: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        """按当前灰度状态批量决定哪些查询先用新版（确定性哈希分桶）。"""
        state = self.dict_hub.get_state()
        partition = self.gray_router.partition(
            queries, gray_pct=state.gray_pct, mode=state.mode.value
        )
        return {
            "mode": state.mode.value,
            "gray_pct": state.gray_pct,
            "config_hash": state.config_hash,
            "new_version_count": len(partition["new_version"]),
            "baseline_reproduction_count": len(partition["baseline_reproduction"]),
            **partition,
        }

    def reconcile_stale_vouchers(
        self,
        dry_run: bool = False,
        reason: str = "manual",
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        """对绑定旧 config_hash 的失效凭证按当前生效规则重算排序与拦截。

        每条旧凭证会用其留存的查询上下文重新走改写-仲裁-校准流水线，
        签发 ``RECOMPUTED`` 新凭证并把旧凭证标记为 ``SUPERSEDED``（保留审计谱系）。
        ``dry_run=True`` 只返回重算前后对比，不写台账。
        """
        state = self.dict_hub.get_state()
        active_hash = state.config_hash
        stale = self.ledger.stale_vouchers(active_hash)
        if limit is not None:
            stale = stale[: max(0, int(limit))]

        items: List[Dict[str, Any]] = []
        recomputed = 0
        failed = 0
        action_changed = 0
        ranking_changed = 0
        held = 0

        for old in stale:
            item: Dict[str, Any] = {
                "old_voucher_id": old.voucher_id,
                "query_raw": old.query_raw,
                "old_config_hash": old.config_hash,
                "old_action": old.alkali_action,
                "old_ranking": list(old.equivalent_specs),
                "old_blocked_specs": list(old.blocked_specs),
            }
            try:
                soil_env = (
                    old.soil_env_ctx
                    or (old.alkali_voucher.soil_env if old.alkali_voucher is not None else "")
                    or "neutral_clay"
                )
                soil_ph = (
                    old.soil_ph_ctx
                    if old.soil_ph_ctx is not None
                    else (old.alkali_voucher.soil_ph if old.alkali_voucher is not None else 7.0)
                )
                bucket = old.gray_bucket or self.gray_router.bucket_for_query(
                    old.query_id or old.query_raw
                )
                result = self.rewrite_and_verify(
                    raw_query=old.query_raw,
                    soil_env=soil_env,
                    soil_ph=float(soil_ph),
                    gray_bucket=int(bucket),
                    query_id=old.query_id,
                    voucher_status="RECOMPUTED",
                    lineage={
                        "recomputed_from": old.voucher_id,
                        "reason": reason,
                        "old_config_hash": old.config_hash,
                        "old_action": old.alkali_action,
                    },
                    dry_run=dry_run,
                )
                new_voucher = result["voucher"]
                item.update({
                    "new_voucher_id": new_voucher.get("voucher_id"),
                    "new_config_hash": new_voucher.get("config_hash"),
                    "new_action": new_voucher.get("alkali_action"),
                    "new_ranking": list(new_voucher.get("equivalent_specs", [])),
                    "new_blocked_specs": list(new_voucher.get("blocked_specs", [])),
                    "route": new_voucher.get("route"),
                    "release_decision": new_voucher.get("release_decision"),
                    "interval_conflicts": new_voucher.get("interval_conflicts", []),
                    "cache_hit": result.get("ledger_cache_hit"),
                })
                if old.alkali_action != new_voucher.get("alkali_action"):
                    action_changed += 1
                    item["action_changed"] = True
                if list(old.equivalent_specs) != list(new_voucher.get("equivalent_specs", [])):
                    ranking_changed += 1
                    item["ranking_changed"] = True
                if new_voucher.get("release_decision") == "HELD" or new_voucher.get("alkali_action") == "HOLD":
                    held += 1
                if not dry_run and not result.get("ledger_cache_hit"):
                    self.ledger.mark_superseded(old.voucher_id, str(new_voucher.get("voucher_id")))
                recomputed += 1
            except Exception as exc:  # noqa: BLE001 - 单条失败不影响其余凭证重算
                failed += 1
                item["error"] = f"{type(exc).__name__}: {exc}"
            items.append(item)

        return {
            "reason": reason,
            "dry_run": bool(dry_run),
            "active_config_hash": active_hash,
            "active_version_seq": state.active_version_seq,
            "scanned_stale": len(stale),
            "recomputed": recomputed,
            "failed": failed,
            "action_changed": action_changed,
            "ranking_changed": ranking_changed,
            "held": held,
            "items": items,
        }

    # 语义别名：不同入口文档/调用方可能使用 reconcile / recompute 命名。
    def reconcile_vouchers(
        self,
        dry_run: bool = False,
        reason: str = "manual",
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self.reconcile_stale_vouchers(dry_run=dry_run, reason=reason, limit=limit)

    def recompute_stale_vouchers(
        self,
        dry_run: bool = False,
        reason: str = "manual",
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self.reconcile_stale_vouchers(dry_run=dry_run, reason=reason, limit=limit)

    def evaluate_benchmark_data(self, raw_cases: Sequence[Dict[str, Any]], k: int = 3) -> BenchEvalReport:
        cases = [
            EvalQueryCase(
                query_id=str(c["query_id"]),
                predicted_specs=list(c.get("predicted_specs", [])),
                relevant_specs=list(c.get("relevant_specs", [])),
                blocked_specs=list(c.get("blocked_specs", [])),
                forbidden_specs=list(c.get("forbidden_specs", [])),
            )
            for c in raw_cases
        ]
        return self.bench_eval.evaluate_batch(cases, k=k)

    def run_demo(self) -> Dict[str, Any]:
        """运行常规样本流：基线执行 -> 灰度发布 -> 高碱土层阻断与凭证落盘。"""
        data = self.storage.load_sample_json("site_queries.json")
        baseline_results = [
            self.rewrite_and_verify(
                raw_query=rec["raw_query"],
                soil_env=rec["soil_env"],
                soil_ph=float(rec["soil_ph"]),
                gray_bucket=int(rec["gray_bucket"]),
                candidate_logits=rec.get("candidate_logits"),
                query_id=rec.get("query_id"),
            )
            for rec in data["records"]
        ]
        cur = self.dict_hub.get_state()
        canary_state = self.publish_canary(
            version_tag="v1.1-alkali-gray-30",
            expected_version=cur.active_version_seq,
            gray_pct=30,
        )
        canary_probe = self.rewrite_and_verify(
            raw_query="经编涤纶格栅 80×80 kN/m 石灰土路基",
            soil_env="lime_subgrade",
            soil_ph=10.1,
            gray_bucket=15,
        )
        return {
            "baseline_count": len(baseline_results),
            "baseline_results": baseline_results,
            "canary_state": {
                "version_seq": canary_state.active_version_seq,
                "config_hash": canary_state.config_hash,
                "invalidated": canary_state.last_invalidation.invalidated_modules
                if canary_state.last_invalidation else {},
            },
            "canary_probe_voucher": canary_probe["voucher"],
            "ledger_summary": asdict(self.ledger.summarize()),
        }

    def run_degraded(self) -> Dict[str, Any]:
        """运行退化与脏数据对抗场景，验证偏移还原、极值稳定、OOD拒识与空集评测。"""
        dirty = self.storage.load_sample_json("degraded_inputs.json")
        dirty_outputs = [
            {
                "case_id": item["case_id"],
                "result": self.rewrite_and_verify(
                    raw_query=item["raw_query"],
                    soil_env=item["soil_env"],
                    soil_ph=float(item["soil_ph"]),
                    gray_bucket=int(item["gray_bucket"]),
                    candidate_logits=item.get("candidate_logits"),
                ),
            }
            for item in dirty["cases"]
        ]
        eval_data = self.storage.load_sample_json("eval_benchmark.json")
        eval_report = self.evaluate_benchmark_data(eval_data["cases"], k=int(eval_data.get("k", 3)))
        empty_eval = self.bench_eval.evaluate_batch([], k=3)
        return {
            "degraded_cases": dirty_outputs,
            "benchmark_report": asdict(eval_report),
            "empty_eval_status": empty_eval.status_code.value,
        }
