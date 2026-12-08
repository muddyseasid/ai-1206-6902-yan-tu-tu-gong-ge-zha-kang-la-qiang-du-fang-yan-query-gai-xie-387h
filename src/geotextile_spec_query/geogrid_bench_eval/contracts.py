"""离线召回与错配阻断评测探针契约定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import List


class EvalStatusCode(str, Enum):
    OK = "OK"
    EMPTY_EVAL_SET = "EMPTY_EVAL_SET"
    ZERO_POSITIVE_GROUND_TRUTH = "ZERO_POSITIVE_GROUND_TRUTH"
    PARTIAL_EMPTY_RELEVANT = "PARTIAL_EMPTY_RELEVANT"
    EMPTY_RELEVANT_SKIPPED = "EMPTY_RELEVANT_SKIPPED"


@dataclass(frozen=True)
class EvalQueryCase:
    """单条离线评测样本。"""

    query_id: str
    predicted_specs: List[str]
    relevant_specs: List[str]
    blocked_specs: List[str] = field(default_factory=list)
    forbidden_specs: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class QueryEvalResult:
    """单条样本的 Recall@k、MRR 与阻断核验明细。"""

    query_id: str
    status_code: EvalStatusCode
    recall_at_k: float
    reciprocal_rank: float
    hit_at_k: bool
    block_tp: int
    block_fp: int
    block_fn: int


@dataclass
class BenchEvalReport:
    """批级离线核验报告，显式区分空样本与零正样本桶状态。"""

    k: int
    status_code: EvalStatusCode
    total_queries: int
    evaluable_queries: int
    empty_relevant_count: int
    macro_recall_at_k: float
    mrr: float
    hit_rate_at_k: float
    block_precision: float
    block_recall: float
    block_f1: float
    per_query: List[QueryEvalResult] = field(default_factory=list)
