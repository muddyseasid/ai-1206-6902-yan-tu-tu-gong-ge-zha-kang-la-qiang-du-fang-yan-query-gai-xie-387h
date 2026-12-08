"""polymer_syngraph 单元测试。"""

from __future__ import annotations

import unittest

from geotextile_spec_query.polymer_syngraph import (
    PolymerSyngraphService,
    SyngraphCycleError,
    SynonymEdge,
)


class TestPolymerSyngraph(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = PolymerSyngraphService()

    def test_tarjan_scc_collapses_cyclic_aliases(self) -> None:
        cyclic_edges = [
            SynonymEdge("玻纤", "EGA", 1.0),
            SynonymEdge("EGA", "玻璃纤维格栅", 0.96),
            SynonymEdge("玻璃纤维格栅", "玻纤", 0.92),
            SynonymEdge("PP", "PP", 1.0),
        ]
        compiled = self.svc.compile_dag(edges=cyclic_edges, config_hash="h1")
        self.assertEqual(len(compiled.topo_order), len({c.representative for c in compiled.clusters}))
        self.assertGreaterEqual(len(compiled.cycle_diagnostics), 2)
        self.assertEqual(compiled.node_to_rep["玻璃纤维格栅"], "EGA")
        self.assertEqual(compiled.node_to_rep["玻纤"], "EGA")

    def test_strict_cycle_mode_raises_with_cycle_path(self) -> None:
        cyclic_edges = [
            SynonymEdge("钢塑", "GSB", 1.0),
            SynonymEdge("GSB", "钢塑复合", 0.95),
            SynonymEdge("钢塑复合", "钢塑", 0.90),
        ]
        with self.assertRaises(SyngraphCycleError) as ctx:
            self.svc.compile_dag(edges=cyclic_edges, strict_reject_cycles=True)
        self.assertTrue(ctx.exception.cycle_paths)

    def test_representative_selection_order_invariant(self) -> None:
        edges_a = [
            SynonymEdge("涤纶", "PET", 1.0),
            SynonymEdge("PET", "经编聚酯格栅", 0.95),
            SynonymEdge("经编聚酯格栅", "涤纶", 0.91),
        ]
        edges_b = list(reversed(edges_a))
        comp_a = self.svc.compile_dag(edges=edges_a, config_hash="a")
        comp_b = self.svc.compile_dag(edges=edges_b, config_hash="b")
        self.assertEqual(comp_a.node_to_rep, comp_b.node_to_rep)
        self.assertEqual(comp_a.topo_order, comp_b.topo_order)

    def test_equivalence_expansion_biaxial_and_uniaxial(self) -> None:
        eq_bi = self.svc.expand_equivalence("玻纤", md_grade=50, td_grade=50, is_uniaxial=False, config_hash="v1")
        self.assertEqual(eq_bi.canonical_polymer, "EGA")
        self.assertIn("EGA50-50", eq_bi.spec_rewrites)
        self.assertIn("TGSG50-50", eq_bi.spec_rewrites)

        eq_uni = self.svc.expand_equivalence("PP", md_grade=100, td_grade=15, is_uniaxial=True, config_hash="v1")
        self.assertIn("TGDG100", eq_uni.spec_rewrites)
        self.assertIn("PP100", eq_uni.spec_rewrites)

    def test_cache_hit_and_config_hash_invalidation(self) -> None:
        first = self.svc.expand_equivalence("PET", 80, 80, config_hash="baseline")
        self.assertFalse(first.cache_hit)
        second = self.svc.expand_equivalence("PET", 80, 80, config_hash="baseline")
        self.assertTrue(second.cache_hit)
        evicted = self.svc.invalidate_for_config("canary-v2")
        self.assertGreaterEqual(evicted, 1)
        third = self.svc.expand_equivalence("PET", 80, 80, config_hash="canary-v2")
        self.assertFalse(third.cache_hit)

    def test_dag_topo_order_respects_directed_edges(self) -> None:
        edges = [
            SynonymEdge("聚丙烯格栅", "PP", 0.98),
            SynonymEdge("PP", "TGSG", 0.94),
        ]
        compiled = self.svc.compile_dag(edges=edges, config_hash="dag")
        self.assertLess(compiled.topo_order.index("PP"), compiled.topo_order.index("TGSG"))


if __name__ == "__main__":
    unittest.main()
