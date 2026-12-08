"""grid_term_scanner 单元测试。"""

from __future__ import annotations

import unittest

from geotextile_spec_query.grid_term_scanner import (
    GridTermScannerService,
    TokenKind,
)


class TestGridTermScanner(unittest.TestCase):
    def setUp(self) -> None:
        self.scanner = GridTermScannerService()

    def test_fullwidth_zero_width_offset_preservation(self) -> None:
        raw = "🧱\u200b双项\u200c波纤格栅 ５０×５０ KN/米 café\u0301路基 延伸率<=３%"
        res = self.scanner.scan(raw)
        self.assertGreaterEqual(res.diagnostics.zero_width_removed, 2)
        self.assertGreaterEqual(res.diagnostics.nfkc_folded_clusters, 2)
        for tok in res.tokens:
            self.assertEqual(raw[tok.orig_start:tok.orig_end], tok.original_slice)
        pair_toks = [t for t in res.tokens if t.kind == TokenKind.STRENGTH_PAIR]
        self.assertEqual(len(pair_toks), 1)
        self.assertEqual(pair_toks[0].canonical_hint, "50x50")
        self.assertEqual(pair_toks[0].original_slice, "５０×５０")

    def test_combining_diacritic_and_emoji_alignment(self) -> None:
        raw = "e\u0301 🚧 经编涤纶 ８０×８０ kN/m"
        res = self.scanner.scan(raw)
        pair_toks = [t for t in res.tokens if t.kind == TokenKind.STRENGTH_PAIR]
        self.assertEqual(len(pair_toks), 1)
        self.assertEqual(raw[pair_toks[0].orig_start:pair_toks[0].orig_end], "８０×８０")
        poly_toks = [t for t in res.tokens if t.kind == TokenKind.POLYMER]
        self.assertEqual(poly_toks[0].canonical_hint, "PET")
        self.assertEqual(raw[poly_toks[0].orig_start:poly_toks[0].orig_end], "经编涤纶")

    def test_dialect_aliases_and_rewrites(self) -> None:
        raw = "双项玻璃丝格栅 120 千牛每米 伸长率<=4%"
        res = self.scanner.scan(raw)
        self.assertEqual(res.dialect_rewrites.get("双项"), "双向")
        self.assertEqual(res.dialect_rewrites.get("千牛每米"), "kN/m")
        poly = [t for t in res.tokens if t.kind == TokenKind.POLYMER]
        self.assertEqual(poly[0].canonical_hint, "EGA")
        elong = [t for t in res.tokens if t.kind == TokenKind.ELONGATION]
        self.assertEqual(elong[0].canonical_hint, "elongation<=4%")

    def test_axis_directional_pair_extraction(self) -> None:
        raw = "钢塑复合土工格栅 纵向120千牛每米，横向80 kN/m 湿陷性黄土"
        res = self.scanner.scan(raw)
        pairs = [t for t in res.tokens if t.kind == TokenKind.STRENGTH_PAIR]
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0].canonical_hint, "120x80")
        soil = [t for t in res.tokens if t.kind == TokenKind.SOIL_HINT]
        self.assertEqual(soil[0].canonical_hint, "湿陷性黄土")

    def test_empty_and_zero_width_only_query(self) -> None:
        res_empty = self.scanner.scan("")
        self.assertEqual(res_empty.normalized_query, "")
        self.assertEqual(res_empty.tokens, [])

        res_zw = self.scanner.scan("\u200b\u200c\ufeff   ")
        self.assertEqual(res_zw.normalized_query, "")
        self.assertGreaterEqual(res_zw.diagnostics.zero_width_removed, 3)

    def test_restore_slice_method_matches_raw(self) -> None:
        raw = "\ufeff聚丙烯格栅 厚度:2.4mm 100 N/mm"
        res = self.scanner.scan(raw)
        thick_tok = [t for t in res.tokens if t.kind == TokenKind.THICKNESS][0]
        s, e, frag = res.restore_slice(thick_tok.norm_start, thick_tok.norm_end)
        self.assertEqual(frag, raw[s:e])
        self.assertEqual(frag, "厚度:2.4mm")


if __name__ == "__main__":
    unittest.main()
