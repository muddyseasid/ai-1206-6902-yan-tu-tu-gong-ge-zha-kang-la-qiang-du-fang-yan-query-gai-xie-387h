"""纯标准库 ThreadingHTTPServer JSON API 与无端口直测路由分发器。"""

from __future__ import annotations

import json
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from geotextile_spec_query.geogrid_dict_hub import StaleVersionError
from geotextile_spec_query.geogrid_score_cal import ScoreCalibratorError
from geotextile_spec_query.polymer_syngraph import SyngraphCycleError
from geotextile_spec_query.tensile_unit_norm import TensileValidationError

from .orchestrator import GeogridQueryOrchestrator

ROUTE_MANIFEST = [
    {"method": "GET", "path": "/healthz", "summary": "服务健康检查与当前词典配置指纹"},
    {"method": "GET", "path": "/routes", "summary": "API 路由清单"},
    {"method": "POST", "path": "/api/query/scan", "summary": "方言清理与原文字符偏移扫描"},
    {"method": "POST", "path": "/api/tensile/normalize", "summary": "抗拉强度物理单位归一与经编模量计算"},
    {"method": "POST", "path": "/api/rewrite/execute", "summary": "端到端等价改写、耐碱阻断、校准拒识与凭证记账"},
    {"method": "GET", "path": "/api/dict/state", "summary": "查询当前耐碱词典灰度版本状态"},
    {"method": "POST", "path": "/api/dict/canary", "summary": "发布耐碱词典灰度版本并广播失效下游缓存"},
    {"method": "POST", "path": "/api/dict/promote", "summary": "灰度版本全量转正"},
    {"method": "POST", "path": "/api/dict/rollback", "summary": "词典回切并失效下游缓存"},
    {"method": "POST", "path": "/api/dict/override", "summary": "下发手动最高优先级阻断/放行覆盖（跨发版存续）"},
    {"method": "GET", "path": "/api/dict/manual-bans", "summary": "查询仍生效的人工禁令台账"},
    {"method": "POST", "path": "/api/dict/gray-plan", "summary": "按确定性哈希分桶规划哪些查询先用新版"},
    {"method": "POST", "path": "/api/ledger/reconcile", "summary": "按当前生效规则重算失效旧凭证的排序与拦截"},
    {"method": "POST", "path": "/api/eval/benchmark", "summary": "离线 Recall@k / MRR 与阻断核验"},
    {"method": "GET", "path": "/api/ledger/vouchers", "summary": "查询改写与高碱阻断凭证台账"},
]


class GeogridHttpApp:
    """无端口依赖的 HTTP JSON 路由器，同时服务于单测与 ThreadingHTTPServer。"""

    def __init__(self, orchestrator: Optional[GeogridQueryOrchestrator] = None) -> None:
        self.orchestrator = orchestrator or GeogridQueryOrchestrator()

    def dispatch(
        self,
        method: str,
        raw_path: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        parsed = urlparse(raw_path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        body = payload or {}

        try:
            if method == "GET" and path == "/healthz":
                state = self.orchestrator.dict_hub.get_state()
                return (
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "service": "geotextile_spec_query",
                        "active_version_seq": state.active_version_seq,
                        "config_hash": state.config_hash,
                        "mode": state.mode.value,
                    },
                )

            if method == "GET" and path == "/routes":
                return (HTTPStatus.OK, {"routes": ROUTE_MANIFEST})

            if method == "POST" and path == "/api/query/scan":
                res = self.orchestrator.scanner.scan(str(body.get("query", "")))
                return (
                    HTTPStatus.OK,
                    {
                        "normalized_query": res.normalized_query,
                        "dialect_rewrites": res.dialect_rewrites,
                        "diagnostics": asdict(res.diagnostics) if res.diagnostics else None,
                        "tokens": [
                            {
                                "kind": t.kind.value,
                                "normalized_text": t.normalized_text,
                                "canonical_hint": t.canonical_hint,
                                "orig_start": t.orig_start,
                                "orig_end": t.orig_end,
                                "original_slice": t.original_slice,
                            }
                            for t in res.tokens
                        ],
                    },
                )

            if method == "POST" and path == "/api/tensile/normalize":
                norm = self.orchestrator.unit_norm.normalize(
                    md_value=float(body.get("md_value", 50.0)),
                    unit_text=str(body.get("unit", "kN/m")),
                    td_value=float(body["td_value"]) if body.get("td_value") is not None else None,
                    polymer=str(body.get("polymer", "PET")),
                    direction_hint=str(body.get("direction", "双向")),
                    warp_knitted=bool(body.get("warp_knitted", False)),
                    elongation_pct=float(body["elongation_pct"]) if body.get("elongation_pct") is not None else None,
                    thickness_mm=float(body["thickness_mm"]) if body.get("thickness_mm") is not None else None,
                )
                return (HTTPStatus.OK, asdict(norm))

            if method == "POST" and path == "/api/rewrite/execute":
                out = self.orchestrator.rewrite_and_verify(
                    raw_query=str(body.get("query", "")),
                    soil_env=str(body.get("soil_env", "neutral_clay")),
                    soil_ph=float(body.get("soil_ph", 7.0)),
                    gray_bucket=body.get("gray_bucket"),
                    candidate_logits=body.get("candidate_logits"),
                    query_id=body.get("query_id"),
                )
                return (HTTPStatus.OK, out)

            if method == "GET" and path == "/api/dict/state":
                state = self.orchestrator.dict_hub.get_state()
                return (
                    HTTPStatus.OK,
                    {
                        "active_version_seq": state.active_version_seq,
                        "active_version_tag": state.active_version_tag,
                        "baseline_version_seq": state.baseline_version_seq,
                        "mode": state.mode.value,
                        "gray_pct": state.gray_pct,
                        "config_hash": state.config_hash,
                        "updated_at": state.updated_at,
                    },
                )

            if method == "POST" and path == "/api/dict/canary":
                state = self.orchestrator.publish_canary(
                    version_tag=str(body.get("version_tag", "v1.1-canary")),
                    expected_version=int(body["expected_version"]),
                    gray_pct=int(body.get("gray_pct", 20)),
                    extra_edges=body.get("extra_edges"),
                    extra_rules=body.get("extra_rules"),
                    operator=str(body.get("operator", "api_client")),
                )
                return (
                    HTTPStatus.OK,
                    {
                        "active_version_seq": state.active_version_seq,
                        "config_hash": state.config_hash,
                        "mode": state.mode.value,
                        "gray_pct": state.gray_pct,
                        "invalidation": asdict(state.last_invalidation) if state.last_invalidation else None,
                    },
                )

            if method == "POST" and path == "/api/dict/promote":
                state = self.orchestrator.promote_to_baseline(
                    expected_version=int(body["expected_version"]),
                    operator=str(body.get("operator", "api_client")),
                )
                return (
                    HTTPStatus.OK,
                    {
                        "active_version_seq": state.active_version_seq,
                        "baseline_version_seq": state.baseline_version_seq,
                        "config_hash": state.config_hash,
                        "mode": state.mode.value,
                        "gray_pct": state.gray_pct,
                        "manual_ban_count": len(self.orchestrator.list_manual_bans(active_only=True)),
                    },
                )

            if method == "POST" and path == "/api/dict/rollback":
                state = self.orchestrator.rollback_to_baseline(
                    expected_version=int(body["expected_version"]),
                    target_version_seq=int(body["target_version_seq"]) if body.get("target_version_seq") is not None else None,
                    operator=str(body.get("operator", "api_client")),
                    reason=str(body.get("reason", "API 回切")),
                )
                return (
                    HTTPStatus.OK,
                    {
                        "active_version_seq": state.active_version_seq,
                        "config_hash": state.config_hash,
                        "mode": state.mode.value,
                        "gray_pct": state.gray_pct,
                        "reconciliation": getattr(state, "reconciliation", None),
                    },
                )

            if method == "POST" and path == "/api/dict/override":
                state = self.orchestrator.set_manual_override(
                    rule_id=str(body["rule_id"]),
                    polymer=str(body["polymer"]),
                    soil_env=str(body["soil_env"]),
                    min_ph=float(body.get("min_ph", 0.0)),
                    max_ph=float(body.get("max_ph", 14.0)),
                    action=str(body.get("action", "BLOCK")),
                    reason_code=str(body.get("reason_code", "MANUAL_OVERRIDE_TRIGGERED")),
                    detail=str(body.get("detail", "人工紧急阻断")),
                    expected_version=int(body["expected_version"]),
                    effective_from=body.get("effective_from"),
                    effective_to=body.get("effective_to"),
                )
                return (
                    HTTPStatus.OK,
                    {
                        "active_version_seq": state.active_version_seq,
                        "config_hash": state.config_hash,
                        "mode": state.mode.value,
                        "gray_pct": state.gray_pct,
                        "manual_ban_count": len(self.orchestrator.list_manual_bans(active_only=True)),
                    },
                )

            if method == "GET" and path == "/api/dict/manual-bans":
                active_only = qs.get("active_only", ["true"])[0].lower() not in {"0", "false", "no"}
                return (
                    HTTPStatus.OK,
                    {"manual_bans": self.orchestrator.list_manual_bans(active_only=active_only)},
                )

            if method == "POST" and path == "/api/dict/gray-plan":
                queries = list(body.get("queries", []))
                plan = self.orchestrator.plan_query_routes(queries)
                return (HTTPStatus.OK, plan)

            if method == "POST" and path in {"/api/ledger/reconcile", "/api/ledger/recompute"}:
                report = self.orchestrator.reconcile_stale_vouchers(
                    dry_run=bool(body.get("dry_run", False)),
                    reason=str(body.get("reason", "api_reconcile")),
                    limit=int(body["limit"]) if body.get("limit") is not None else None,
                )
                return (HTTPStatus.OK, report)

            if method == "POST" and path == "/api/eval/benchmark":
                rep = self.orchestrator.evaluate_benchmark_data(
                    raw_cases=list(body.get("cases", [])),
                    k=int(body.get("k", 3)),
                )
                return (HTTPStatus.OK, asdict(rep))

            if method == "GET" and path == "/api/ledger/vouchers":
                limit = int(qs.get("limit", ["50"])[0])
                vouchers = [v.to_dict() for v in self.orchestrator.ledger.list_vouchers(limit=limit)]
                return (
                    HTTPStatus.OK,
                    {
                        "summary": asdict(self.orchestrator.ledger.summarize()),
                        "vouchers": vouchers,
                    },
                )

            return (HTTPStatus.NOT_FOUND, {"error": "ROUTE_NOT_FOUND", "path": path})

        except StaleVersionError as exc:
            return (
                HTTPStatus.CONFLICT,
                {
                    "error": exc.code,
                    "message": str(exc),
                    "expected_version": exc.expected_version,
                    "actual_version": exc.actual_version,
                },
            )
        except (TensileValidationError, ScoreCalibratorError, SyngraphCycleError) as exc:
            return (HTTPStatus.BAD_REQUEST, {"error": getattr(exc, "code", "BAD_REQUEST"), "message": str(exc)})
        except (KeyError, ValueError, TypeError) as exc:
            return (HTTPStatus.BAD_REQUEST, {"error": "INVALID_PAYLOAD", "message": str(exc)})


def create_app(db_path: Optional[str] = None, ledger_path: Optional[str] = None) -> GeogridHttpApp:
    orchestrator = GeogridQueryOrchestrator(db_path=db_path, ledger_path=ledger_path)
    return GeogridHttpApp(orchestrator=orchestrator)


def make_http_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    app: Optional[GeogridHttpApp] = None,
) -> ThreadingHTTPServer:
    bound_app = app or create_app()

    class _Handler(BaseHTTPRequestHandler):
        def _send_json(self, status_code: int, body: Dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            status, body = bound_app.dispatch("GET", self.path)
            self._send_json(status, body)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw_bytes = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw_bytes.decode("utf-8"))
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "MALFORMED_JSON", "message": str(exc)})
                return
            status, body = bound_app.dispatch("POST", self.path, payload)
            self._send_json(status, body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    return ThreadingHTTPServer((host, port), _Handler)
