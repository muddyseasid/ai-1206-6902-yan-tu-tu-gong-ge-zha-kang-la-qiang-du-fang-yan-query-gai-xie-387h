"""土工格栅抗拉强度方言改写与耐碱词典灰度多模块编排引擎。"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Dict, List, Optional, Sequence

from geotextile_spec_query.alkali_gray_policy import (
    AlkaliGrayPolicyService,
    PolicyAction,
    PolicyRule,
    PolicyTier,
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
        state = self.dict_hub.get_state()
        self.syngraph.invalidate_for_config(state.config_hash)
        self.policy.invalidate_for_config(state.config_hash)
        self.ledger.invalidate_for_config(state.config_hash)

        self.bench_eval = GeogridBenchEvalService()

    def close(self) -> None:
        self.dict_hub.close()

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
        gray_bucket: int = 0,
        candidate_logits: Optional[Dict[str, float]] = None,
    ) -> Dict[str, Any]:
        """执行扫描、量纲归一、同义拆环改写、耐碱仲裁、概率校准/OOD 拒识及凭证落盘。"""
        dict_state = self.dict_hub.get_state()
        cfg_hash = dict_state.config_hash
        cache_key = self.ledger.build_cache_key(
            raw_query, soil_env, soil_ph, gray_bucket, cfg_hash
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
        eq_set = self.syngraph.expand_equivalence(
            seed_term=extracted["polymer"],
            md_grade=norm_spec.snapped_md_grade,
            td_grade=norm_spec.snapped_td_grade,
            is_uniaxial=is_uniaxial,
            config_hash=cfg_hash,
        )

        soil_ctx = SoilContext(
            soil_env=soil_env,
            soil_ph=float(soil_ph),
            gray_bucket=int(gray_bucket),
            gray_threshold=dict_state.gray_pct,
        )
        alkali_decision = self.policy.evaluate(
            polymer=eq_set.canonical_polymer,
            soil_ctx=soil_ctx,
            config_hash=cfg_hash,
        )

        logits_in = candidate_logits
        if logits_in is None:
            logits_in = {
                spec: round(3.4 - idx * 0.65, 3)
                for idx, spec in enumerate(eq_set.spec_rewrites[:4])
            }
        cal_outcome = self.calibrator.calibrate_candidates(logits_in)

        blocked_specs: List[str] = []
        filtered_rewrites: List[str] = []
        if alkali_decision.action in {PolicyAction.BLOCK, PolicyAction.DOWNGRADE}:
            blocked_specs = [
                spec for spec in eq_set.spec_rewrites
                if spec.startswith(eq_set.canonical_polymer) or eq_set.canonical_polymer in spec
            ]
            for sub_poly in alkali_decision.recommended_substitutes:
                sub_eq = self.syngraph.expand_equivalence(
                    seed_term=sub_poly,
                    md_grade=norm_spec.snapped_md_grade,
                    td_grade=norm_spec.snapped_td_grade,
                    is_uniaxial=is_uniaxial,
                    config_hash=cfg_hash,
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
            )
            if alkali_decision.voucher is not None
            else None
        )

        warnings = list(norm_spec.warnings)
        if self.storage.db_degraded:
            warnings.append("SQLITE_MEMORY_FALLBACK")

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
        )

        return {
            "voucher": ledger_res.voucher.to_dict(),
            "ledger_cache_hit": ledger_res.cache_hit,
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
        """发布耐碱词典灰度版本，并刷新下游策略/同义图配置与缓存失效。"""
        base_edges = list(self._rules_cfg.get("synonym_edges", [])) + list(extra_edges or [])
        base_rules = (
            list(self._soil_cfg.get("baseline_rules", []))
            + list(self._soil_cfg.get("gray_canary_rules", []))
            + list(extra_rules or [])
        )
        req = PublishPayload(
            version_tag=version_tag,
            expected_version=expected_version,
            gray_pct=gray_pct,
            synonym_edges=base_edges,
            policy_rules=base_rules,
            operator=operator,
        )
        state = self.dict_hub.publish_canary(req)
        self.syngraph.update_edges(
            [SynonymEdge(e["src"], e["dst"], float(e.get("weight", 1.0))) for e in base_edges],
            state.config_hash,
        )
        parsed_rules = self.storage.parse_policy_rules({"baseline_rules": base_rules})
        self.policy.set_rules(parsed_rules, gray_rollout_pct=state.gray_pct, config_hash=state.config_hash)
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
    ) -> DictHubState:
        """下发手动最高优先级阻断/放行规则并提交词典版本变更。"""
        cur_state = self.dict_hub.get_state()
        cur_rec = self.dict_hub.get_version(cur_state.active_version_seq)
        assert cur_rec is not None
        overrides = [
            r for r in cur_rec.payload.get("manual_overrides", [])
            if r.get("rule_id") != rule_id
        ]
        overrides.append({
            "rule_id": rule_id,
            "tier": PolicyTier.MANUAL_DISABLE.name,
            "polymer": polymer.upper(),
            "soil_env": soil_env,
            "min_ph": min_ph,
            "max_ph": max_ph,
            "action": PolicyAction(action.upper()).value,
            "reason_code": reason_code,
            "detail": detail,
            "enabled": True,
        })
        req = PublishPayload(
            version_tag=f"{cur_rec.version_tag}-override",
            expected_version=expected_version,
            gray_pct=cur_rec.gray_pct,
            synonym_edges=cur_rec.payload.get("synonym_edges", []),
            policy_rules=cur_rec.payload.get("policy_rules", []),
            manual_overrides=overrides,
            note=f"手动覆盖规则 {rule_id}",
        )
        state = self.dict_hub.publish_canary(req)
        updated_rec = self.dict_hub.get_version(state.active_version_seq)
        assert updated_rec is not None
        parsed_rules = self.storage.parse_policy_rules({
            "baseline_rules": updated_rec.payload.get("policy_rules", []),
            "manual_overrides": updated_rec.payload.get("manual_overrides", []),
        })
        self.policy.set_rules(parsed_rules, gray_rollout_pct=state.gray_pct, config_hash=state.config_hash)
        return state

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
