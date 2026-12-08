"""改写召回 Recall@k / MRR 与高碱阻断精确率/召回率离线核验探针服务。"""

from __future__ import annotations

from typing import List, Sequence, Set

from .contracts import (
    BenchEvalReport,
    EvalQueryCase,
    EvalStatusCode,
    QueryEvalResult,
)


class GeogridBenchEvalService:
    """空相关集与零正样本安全状态码保护的离线检索评测引擎。"""

    @staticmethod
    def _norm_set(items: Sequence[str]) -> Set[str]:
        return {str(item).strip().upper() for item in items if str(item).strip()}

    def evaluate_case(self, case: EvalQueryCase, k: int) -> QueryEvalResult:
        top_k_raw = [str(s).strip().upper() for s in case.predicted_specs[: max(1, k)] if str(s).strip()]
        dedup_top_k: List[str] = []
        seen: Set[str] = set()
        for spec in top_k_raw:
            if spec not in seen:
                seen.add(spec)
                dedup_top_k.append(spec)

        rel_set = self._norm_set(case.relevant_specs)
        pred_blocked = self._norm_set(case.blocked_specs)
        gold_forbidden = self._norm_set(case.forbidden_specs)

        block_tp = len(pred_blocked & gold_forbidden)
        block_fp = len(pred_blocked - gold_forbidden)
        block_fn = len(gold_forbidden - pred_blocked)

        if not rel_set:
            return QueryEvalResult(
                query_id=case.query_id,
                status_code=EvalStatusCode.EMPTY_RELEVANT_SKIPPED,
                recall_at_k=0.0,
                reciprocal_rank=0.0,
                hit_at_k=False,
                block_tp=block_tp,
                block_fp=block_fp,
                block_fn=block_fn,
            )

        hits = sum(1 for spec in dedup_top_k if spec in rel_set)
        recall = hits / float(len(rel_set))
        rr = 0.0
        for rank, spec in enumerate(dedup_top_k, start=1):
            if spec in rel_set:
                rr = 1.0 / float(rank)
                break

        return QueryEvalResult(
            query_id=case.query_id,
            status_code=EvalStatusCode.OK,
            recall_at_k=round(recall, 6),
            reciprocal_rank=round(rr, 6),
            hit_at_k=hits > 0,
            block_tp=block_tp,
            block_fp=block_fp,
            block_fn=block_fn,
        )

    def evaluate_batch(self, cases: Sequence[EvalQueryCase], k: int = 3) -> BenchEvalReport:
        """执行批级离线评测；对空评测集、空相关集与零正样本桶给出显式安全状态码。"""
        if k <= 0:
            raise ValueError(f"k 必须为正整数，当前为 {k}")

        if not cases:
            return BenchEvalReport(
                k=k,
                status_code=EvalStatusCode.EMPTY_EVAL_SET,
                total_queries=0,
                evaluable_queries=0,
                empty_relevant_count=0,
                macro_recall_at_k=0.0,
                mrr=0.0,
                hit_rate_at_k=0.0,
                block_precision=0.0,
                block_recall=0.0,
                block_f1=0.0,
                per_query=[],
            )

        per_query: List[QueryEvalResult] = [self.evaluate_case(c, k) for c in cases]
        evaluable = [r for r in per_query if r.status_code != EvalStatusCode.EMPTY_RELEVANT_SKIPPED]
        empty_rel_cnt = len(per_query) - len(evaluable)

        total_tp = sum(r.block_tp for r in per_query)
        total_fp = sum(r.block_fp for r in per_query)
        total_fn = sum(r.block_fn for r in per_query)

        block_prec = total_tp / float(total_tp + total_fp) if (total_tp + total_fp) > 0 else 0.0
        block_rec = total_tp / float(total_tp + total_fn) if (total_tp + total_fn) > 0 else 0.0
        block_f1 = (
            (2.0 * block_prec * block_rec) / (block_prec + block_rec)
            if (block_prec + block_rec) > 0.0
            else 0.0
        )

        if not evaluable:
            return BenchEvalReport(
                k=k,
                status_code=EvalStatusCode.ZERO_POSITIVE_GROUND_TRUTH,
                total_queries=len(cases),
                evaluable_queries=0,
                empty_relevant_count=empty_rel_cnt,
                macro_recall_at_k=0.0,
                mrr=0.0,
                hit_rate_at_k=0.0,
                block_precision=round(block_prec, 6),
                block_recall=round(block_rec, 6),
                block_f1=round(block_f1, 6),
                per_query=per_query,
            )

        macro_recall = sum(r.recall_at_k for r in evaluable) / float(len(evaluable))
        mrr = sum(r.reciprocal_rank for r in evaluable) / float(len(evaluable))
        hit_rate = sum(1.0 for r in evaluable if r.hit_at_k) / float(len(evaluable))

        batch_status = (
            EvalStatusCode.PARTIAL_EMPTY_RELEVANT
            if empty_rel_cnt > 0
            else EvalStatusCode.OK
        )

        return BenchEvalReport(
            k=k,
            status_code=batch_status,
            total_queries=len(cases),
            evaluable_queries=len(evaluable),
            empty_relevant_count=empty_rel_cnt,
            macro_recall_at_k=round(macro_recall, 6),
            mrr=round(mrr, 6),
            hit_rate_at_k=round(hit_rate, 6),
            block_precision=round(block_prec, 6),
            block_recall=round(block_rec, 6),
            block_f1=round(block_f1, 6),
            per_query=per_query,
        )
