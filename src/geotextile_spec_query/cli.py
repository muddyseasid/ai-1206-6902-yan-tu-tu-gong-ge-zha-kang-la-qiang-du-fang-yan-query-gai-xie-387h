"""土工格栅抗拉强度方言改写与耐碱词典灰度引擎命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from typing import Any, List, Optional

from .http_api import GeogridHttpApp, make_http_server
from .orchestrator import GeogridQueryOrchestrator


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="geotextile-spec-query",
        description="岩土工程土工格栅抗拉强度方言查询改写与耐碱词典灰度服务",
    )
    parser.add_argument("--db-path", default=":memory:", help="SQLite WAL 状态库路径")
    parser.add_argument("--ledger-path", default=":memory:", help="改写凭证台账 JSON 路径")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="运行常规路基查询与灰度发布示例")
    sub.add_parser("degraded", help="运行脏数据偏移/极值logits/OOD拒识/空集评测退化场景")

    p_rw = sub.add_parser("rewrite", help="执行单条查询改写与高碱阻断核验")
    p_rw.add_argument("--query", required=True, help="施工员检索词")
    p_rw.add_argument("--query-id", default=None, help="查询稳定标识，用于确定性灰度分桶")
    p_rw.add_argument("--soil", default="neutral_clay", help="路基土层类型")
    p_rw.add_argument("--ph", type=float, default=7.0, help="土层 pH 值")
    p_rw.add_argument("--gray-bucket", type=int, default=None, help="灰度分桶值 0-99；缺省按查询标识哈希派生")

    p_dict = sub.add_parser("dict", help="耐碱词典灰度发布与回切控制")
    dict_sub = p_dict.add_subparsers(dest="dict_action", required=True)
    dict_sub.add_parser("status", help="查看当前词典版本与配置指纹")
    dict_sub.add_parser("manual-bans", help="列出仍生效的人工禁令")
    p_canary = dict_sub.add_parser("canary", help="灰度发布")
    p_canary.add_argument("--tag", required=True)
    p_canary.add_argument("--expected-version", type=int, required=True)
    p_canary.add_argument("--gray-pct", type=int, default=20)
    p_prom = dict_sub.add_parser("promote", help="全量转正")
    p_prom.add_argument("--expected-version", type=int, required=True)
    p_rb = dict_sub.add_parser("rollback", help="回切基线")
    p_rb.add_argument("--expected-version", type=int, required=True)

    p_recon = sub.add_parser("reconcile", help="按当前生效规则重算失效旧凭证的排序与拦截")
    p_recon.add_argument("--dry-run", action="store_true", help="只预览重算对比，不写台账")

    p_eval = sub.add_parser("eval", help="运行离线 Recall@k / MRR 核验")
    p_eval.add_argument("--sample", default="eval_benchmark.json", help="sample_data 下评测文件")

    p_srv = sub.add_parser("serve", help="启动标准库 HTTP JSON 服务")
    p_srv.add_argument("--host", default="0.0.0.0")
    p_srv.add_argument("--port", type=int, default=8000)

    return parser


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    db_arg = None if args.db_path == "" else args.db_path
    ledger_arg = None if args.ledger_path == "" else args.ledger_path
    orch = GeogridQueryOrchestrator(db_path=db_arg, ledger_path=ledger_arg)

    try:
        if args.command == "demo":
            _print_json(orch.run_demo())
            return 0

        if args.command == "degraded":
            _print_json(orch.run_degraded())
            return 0

        if args.command == "rewrite":
            out = orch.rewrite_and_verify(
                raw_query=args.query,
                query_id=args.query_id,
                soil_env=args.soil,
                soil_ph=args.ph,
                gray_bucket=args.gray_bucket,
            )
            _print_json(out)
            return 0

        if args.command == "reconcile":
            report = orch.reconcile_stale_vouchers(dry_run=args.dry_run, reason="cli_reconcile")
            _print_json(report)
            return 0

        if args.command == "dict":
            if args.dict_action == "status":
                st = orch.dict_hub.get_state()
                _print_json({
                    "active_version_seq": st.active_version_seq,
                    "active_version_tag": st.active_version_tag,
                    "mode": st.mode.value,
                    "gray_pct": st.gray_pct,
                    "config_hash": st.config_hash,
                    "manual_ban_count": len(orch.list_manual_bans(active_only=True)),
                })
                return 0
            if args.dict_action == "manual-bans":
                _print_json({"manual_bans": orch.list_manual_bans(active_only=False)})
                return 0
            if args.dict_action == "canary":
                st = orch.publish_canary(args.tag, args.expected_version, args.gray_pct)
                _print_json({"active_version_seq": st.active_version_seq, "config_hash": st.config_hash})
                return 0
            if args.dict_action == "promote":
                st = orch.promote_to_baseline(args.expected_version)
                _print_json({"active_version_seq": st.active_version_seq, "config_hash": st.config_hash})
                return 0
            if args.dict_action == "rollback":
                st = orch.rollback_to_baseline(args.expected_version)
                _print_json({
                    "active_version_seq": st.active_version_seq,
                    "config_hash": st.config_hash,
                    "mode": st.mode.value,
                    "gray_pct": st.gray_pct,
                    "reconciliation": getattr(st, "reconciliation", None),
                })
                return 0

        if args.command == "eval":
            eval_data = orch.storage.load_sample_json(args.sample)
            rep = orch.evaluate_benchmark_data(eval_data["cases"], k=int(eval_data.get("k", 3)))
            _print_json(asdict(rep))
            return 0

        if args.command == "serve":
            app = GeogridHttpApp(orchestrator=orch)
            srv = make_http_server(host=args.host, port=args.port, app=app)
            try:
                srv.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                srv.server_close()
            return 0

        return 1
    finally:
        if args.command != "serve":
            orch.close()


if __name__ == "__main__":
    sys.exit(main())
