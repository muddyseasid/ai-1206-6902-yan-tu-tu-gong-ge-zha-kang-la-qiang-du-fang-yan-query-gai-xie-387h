"""玻纤/钢塑/涤纶/PP 别名同义图 Tarjan SCC 拆环与等价改写服务。"""

from __future__ import annotations

from collections import deque
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .contracts import (
    CycleDiagnostic,
    EquivalenceSet,
    GraphCompilation,
    SccCluster,
    SynonymEdge,
    SyngraphCycleError,
)

DEFAULT_SYNONYM_EDGES: Tuple[SynonymEdge, ...] = (
    SynonymEdge("玻纤", "EGA", 1.0),
    SynonymEdge("EGA", "玻璃纤维格栅", 0.96),
    SynonymEdge("玻璃纤维格栅", "玻纤", 0.92),
    SynonymEdge("EGA", "TGSG_EGA", 0.90),
    SynonymEdge("涤纶", "PET", 1.0),
    SynonymEdge("PET经编", "PET", 0.98),
    SynonymEdge("PET", "经编聚酯格栅", 0.95),
    SynonymEdge("经编聚酯格栅", "涤纶", 0.91),
    SynonymEdge("PP", "聚丙烯格栅", 0.98),
    SynonymEdge("聚丙烯格栅", "TGDG", 0.93),
    SynonymEdge("PP", "TGSG", 0.94),
    SynonymEdge("钢塑", "GSB", 1.0),
    SynonymEdge("GSB", "钢塑复合土工格栅", 0.97),
    SynonymEdge("钢塑复合土工格栅", "钢塑", 0.92),
    SynonymEdge("玄武岩纤维", "BGA", 0.99),
)

_CANONICAL_RANK: Dict[str, int] = {
    "EGA": 0,
    "PET": 1,
    "PP": 2,
    "GSB": 3,
    "BGA": 4,
    "TGSG": 5,
    "TGDG": 6,
    "TGSG_EGA": 7,
}


def _pick_representative(members: Sequence[str]) -> str:
    """确定性代表元选择：优先行业标准代号，其次短 ASCII，最后字典序。"""
    return min(
        members,
        key=lambda term: (
            _CANONICAL_RANK.get(term, 100),
            0 if term.isascii() else 1,
            len(term),
            term,
        ),
    )


class PolymerSyngraphService:
    """同义图强连通分量消环、DAG 拓扑排序与 config_hash 感知改写缓存服务。"""

    def __init__(self, default_edges: Optional[Sequence[SynonymEdge]] = None) -> None:
        self._edges: List[SynonymEdge] = list(default_edges or DEFAULT_SYNONYM_EDGES)
        self._cache: Dict[str, GraphCompilation] = {}
        self._active_config_hash: str = "baseline"
        self.invalidation_count: int = 0

    def update_edges(self, edges: Sequence[SynonymEdge], config_hash: str) -> None:
        self._edges = list(edges)
        self.invalidate_for_config(config_hash)

    def invalidate_for_config(self, new_config_hash: str) -> int:
        """使非当前 config_hash 的缓存全部失效，防止旧词典版本陈旧复用。"""
        stale_keys = [k for k in self._cache if k != new_config_hash]
        for k in stale_keys:
            del self._cache[k]
        self._active_config_hash = new_config_hash
        self.invalidation_count += 1
        return len(stale_keys)

    def cache_size(self) -> int:
        return len(self._cache)

    def _tarjan_scc(
        self,
        nodes: Sequence[str],
        adj: Dict[str, List[Tuple[str, float]]],
    ) -> List[List[str]]:
        index_counter = 0
        indices: Dict[str, int] = {}
        lowlink: Dict[str, int] = {}
        stack: List[str] = []
        on_stack: Set[str] = set()
        sccs: List[List[str]] = []

        def strongconnect(node: str) -> None:
            nonlocal index_counter
            indices[node] = index_counter
            lowlink[node] = index_counter
            index_counter += 1
            stack.append(node)
            on_stack.add(node)

            for nbr, _ in sorted(adj.get(node, []), key=lambda item: item[0]):
                if nbr not in indices:
                    strongconnect(nbr)
                    lowlink[node] = min(lowlink[node], lowlink[nbr])
                elif nbr in on_stack:
                    lowlink[node] = min(lowlink[node], indices[nbr])

            if lowlink[node] == indices[node]:
                comp: List[str] = []
                while True:
                    w = stack.pop()
                    on_stack.remove(w)
                    comp.append(w)
                    if w == node:
                        break
                sccs.append(sorted(comp))

        for n in sorted(nodes):
            if n not in indices:
                strongconnect(n)
        return sccs

    def compile_dag(
        self,
        edges: Optional[Sequence[SynonymEdge]] = None,
        config_hash: Optional[str] = None,
        strict_reject_cycles: bool = False,
    ) -> GraphCompilation:
        """运行 Tarjan SCC 拆环，将含环同义图缩并为严格 DAG 并校验拓扑无环。"""
        cfg_hash = config_hash or self._active_config_hash
        if edges is None and not strict_reject_cycles and cfg_hash in self._cache:
            cached = self._cache[cfg_hash]
            return GraphCompilation(
                config_hash=cached.config_hash,
                clusters=list(cached.clusters),
                node_to_rep=dict(cached.node_to_rep),
                dag_adj=dict(cached.dag_adj),
                topo_order=list(cached.topo_order),
                cycle_diagnostics=list(cached.cycle_diagnostics),
                cache_hit=True,
            )

        active_edges = list(edges) if edges is not None else list(self._edges)
        nodes: Set[str] = set()
        raw_adj: Dict[str, List[Tuple[str, float]]] = {}
        self_loops: Set[str] = set()

        for edge in active_edges:
            nodes.add(edge.src)
            nodes.add(edge.dst)
            if edge.src == edge.dst:
                self_loops.add(edge.src)
            raw_adj.setdefault(edge.src, []).append((edge.dst, edge.weight))

        sccs = self._tarjan_scc(sorted(nodes), raw_adj)
        clusters: List[SccCluster] = []
        node_to_rep: Dict[str, str] = {}
        diagnostics: List[CycleDiagnostic] = []
        cycle_paths: List[List[str]] = []

        for idx, comp in enumerate(sorted(sccs, key=lambda c: _pick_representative(c))):
            rep = _pick_representative(comp)
            is_self = len(comp) == 1 and comp[0] in self_loops
            has_cycle = len(comp) > 1 or is_self
            clusters.append(SccCluster(idx, rep, tuple(comp), has_cycle))
            for member in comp:
                node_to_rep[member] = rep
            if has_cycle:
                diagnostics.append(CycleDiagnostic(tuple(comp), is_self, rep))
                cycle_paths.append(comp + [comp[0]])

        if strict_reject_cycles and cycle_paths:
            raise SyngraphCycleError(cycle_paths)

        dag_edges: Dict[Tuple[str, str], float] = {}
        reps = sorted({c.representative for c in clusters})
        indegree: Dict[str, int] = {r: 0 for r in reps}
        for edge in active_edges:
            u = node_to_rep[edge.src]
            v = node_to_rep[edge.dst]
            if u == v:
                continue
            prev_w = dag_edges.get((u, v), 0.0)
            if edge.weight > prev_w:
                dag_edges[(u, v)] = edge.weight

        dag_adj: Dict[str, List[Tuple[str, float]]] = {r: [] for r in reps}
        for (u, v), w in sorted(dag_edges.items()):
            dag_adj[u].append((v, w))
            indegree[v] += 1

        q: deque[str] = deque(sorted(r for r, deg in indegree.items() if deg == 0))
        topo_order: List[str] = []
        while q:
            curr = q.popleft()
            topo_order.append(curr)
            for nxt, _ in dag_adj[curr]:
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    q.append(nxt)

        compiled = GraphCompilation(
            config_hash=cfg_hash,
            clusters=clusters,
            node_to_rep=node_to_rep,
            dag_adj=dag_adj,
            topo_order=topo_order,
            cycle_diagnostics=diagnostics,
            cache_hit=False,
        )
        if edges is None and not strict_reject_cycles:
            self._cache[cfg_hash] = compiled
        return compiled

    def expand_equivalence(
        self,
        seed_term: str,
        md_grade: int,
        td_grade: int,
        is_uniaxial: bool = False,
        config_hash: Optional[str] = None,
        extra_edges: Optional[Sequence[SynonymEdge]] = None,
    ) -> EquivalenceSet:
        """基于缩并 DAG 展开材质同义簇，生成双向/单向标准型号等价改写集。"""
        compiled = self.compile_dag(edges=extra_edges, config_hash=config_hash)
        rep = compiled.node_to_rep.get(seed_term, seed_term)

        visited_reps: Set[str] = {rep}
        bfs: deque[str] = deque([rep])
        while bfs:
            curr = bfs.popleft()
            for nxt, _ in compiled.dag_adj.get(curr, []):
                if nxt not in visited_reps:
                    visited_reps.add(nxt)
                    bfs.append(nxt)

        eq_terms: List[str] = []
        seen_terms: Set[str] = set()
        for cl in compiled.clusters:
            if cl.representative in visited_reps:
                for m in cl.members:
                    if m not in seen_terms:
                        seen_terms.add(m)
                        eq_terms.append(m)
        if rep not in seen_terms:
            eq_terms.insert(0, rep)

        spec_rewrites: List[str] = []
        seen_specs: Set[str] = set()
        for term in eq_terms:
            if term.isascii() and term.replace("_", "").isalnum():
                if is_uniaxial:
                    cand = f"{term}{md_grade}"
                elif term in {"TGDG"}:
                    cand = f"{term}{md_grade}"
                elif term.startswith("TGSG"):
                    cand = f"{term}{md_grade}-{td_grade}"
                else:
                    cand = f"{term}{md_grade}-{td_grade}"
                if cand not in seen_specs:
                    seen_specs.add(cand)
                    spec_rewrites.append(cand)

        if is_uniaxial:
            std_code = f"TGDG{md_grade}"
        else:
            std_code = f"TGSG{md_grade}-{td_grade}"
        if std_code not in seen_specs:
            spec_rewrites.append(std_code)

        return EquivalenceSet(
            seed_term=seed_term,
            canonical_polymer=rep,
            config_hash=compiled.config_hash,
            equivalent_terms=eq_terms,
            spec_rewrites=spec_rewrites,
            resolved_cycles=list(compiled.cycle_diagnostics),
            cache_hit=compiled.cache_hit,
        )
