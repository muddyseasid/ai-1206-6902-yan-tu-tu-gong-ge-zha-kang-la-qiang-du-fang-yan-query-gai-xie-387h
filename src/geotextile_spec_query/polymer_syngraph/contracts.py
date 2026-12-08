"""聚合物别名同义图与 DAG 等价改写集契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Tuple


class SyngraphCycleError(ValueError):
    """严格模式下的别名同义环路异常，携带完整环路节点路径。"""

    def __init__(self, cycle_paths: List[List[str]]) -> None:
        summary = " ; ".join(" -> ".join(path) for path in cycle_paths)
        super().__init__(f"同义图检测到环路: {summary}")
        self.cycle_paths = cycle_paths


@dataclass(frozen=True)
class SynonymEdge:
    """带权有向别名同义边。"""

    src: str
    dst: str
    weight: float = 1.0


@dataclass(frozen=True)
class SccCluster:
    """Tarjan 强连通分量缩并后的等价节点簇。"""

    cluster_id: int
    representative: str
    members: Tuple[str, ...]
    had_cycle: bool


@dataclass(frozen=True)
class CycleDiagnostic:
    """环路消解诊断信息。"""

    members: Tuple[str, ...]
    is_self_loop: bool
    chosen_representative: str


@dataclass
class GraphCompilation:
    """缩并后的无环有向同义图快照，绑定 config_hash。"""

    config_hash: str
    clusters: List[SccCluster]
    node_to_rep: Dict[str, str]
    dag_adj: Dict[str, List[Tuple[str, float]]]
    topo_order: List[str]
    cycle_diagnostics: List[CycleDiagnostic] = field(default_factory=list)
    cache_hit: bool = False


@dataclass
class EquivalenceSet:
    """给定查询词根与强度档位生成的双向经编模量等价改写集。"""

    seed_term: str
    canonical_polymer: str
    config_hash: str
    equivalent_terms: List[str]
    spec_rewrites: List[str]
    resolved_cycles: List[CycleDiagnostic] = field(default_factory=list)
    cache_hit: bool = False
