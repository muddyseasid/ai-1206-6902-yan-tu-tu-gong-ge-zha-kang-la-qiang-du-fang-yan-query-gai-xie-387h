"""工地土工格栅方言、全角字符与零宽字符清理及精确字符偏移还原实现。"""

from __future__ import annotations

import re
import unicodedata
from typing import Dict, List, Optional, Tuple

from .contracts import (
    CharSpan,
    ScannerDiagnostics,
    ScannedToken,
    ScanResult,
    TokenKind,
)

ZERO_WIDTH_CODEPOINTS = frozenset({
    "\u200b",
    "\u200c",
    "\u200d",
    "\u200e",
    "\u200f",
    "\u2060",
    "\ufeff",
    "\u00ad",
})

DEFAULT_DIALECT_MAP: Dict[str, str] = {
    "双项": "双向",
    "单项": "单向",
    "波纤": "玻纤",
    "玻璃纤维": "玻纤",
    "玻璃丝": "玻纤",
    "聚丙烯": "PP",
    "聚酯": "涤纶",
    "钢丝塑料": "钢塑",
    "钢塑复合": "钢塑",
    "玄武岩": "玄武岩纤维",
    "千牛每米": "kN/m",
    "千牛": "kN/m",
    "kn/米": "kN/m",
    "兆帕": "MPa",
    "伸长率": "延伸率",
    "经编涤纶": "PET经编",
}

_POLYMER_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:玻璃纤维|波纤|玻纤|玻璃丝|EGA|TGSG_EGA)", re.I), "EGA"),
    (re.compile(r"(?:钢塑复合|钢丝塑料|钢塑|GSB)", re.I), "GSB"),
    (re.compile(r"(?:PET经编|经编聚酯|经编涤纶|涤纶|聚酯|PET)", re.I), "PET"),
    (re.compile(r"(?:聚丙烯|PP|HDPE|TGDG|TGSG)", re.I), "PP"),
    (re.compile(r"(?:玄武岩纤维|玄武岩|BGA)", re.I), "BGA"),
)

_DIRECTION_PATTERN = re.compile(r"(双[向项]|单[向项]|经编|biaxial|uniaxial)", re.I)
_PAIR_PATTERN = re.compile(
    r"(\d+(?:\.\d+)?)\s*[×xX*/\\-]\s*(\d+(?:\.\d+)?)",
    re.I,
)
_AXIS_PAIR_PATTERN = re.compile(
    r"纵向\s*(\d+(?:\.\d+)?)\s*(?:kN/m|kN/米|N/mm|千牛每米|千牛)?\s*[，,/\s]*横向\s*(\d+(?:\.\d+)?)",
    re.I,
)
_ELONG_PATTERN = re.compile(r"(?:延伸率|伸长率|断裂伸长率)\s*(?:<=|≤|<|=)?\s*(\d+(?:\.\d+)?)\s*%?", re.I)
_THICKNESS_PATTERN = re.compile(r"(?:厚度|壁厚|肋厚)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*mm", re.I)
_UNIT_PATTERN = re.compile(r"(kN/m|kN/米|N/mm|MPa|兆帕|千牛每米|千牛|tf/m|lbf/ft|kgf/cm)", re.I)
_SINGLE_NUM_UNIT = re.compile(r"(\d+(?:\.\d+)?)\s*(kN/m|kN/米|N/mm|MPa|兆帕|千牛每米|千牛|tf/m|lbf/ft|kgf/cm)", re.I)
_SOIL_PATTERN = re.compile(r"(石灰土路基|石灰土|水泥稳定层|水泥土|盐渍碱土|盐渍土|湿陷性黄土|黄土|中性黏性土|黏性土)", re.I)


def _iter_grapheme_clusters(raw_text: str) -> List[Tuple[int, int, str]]:
    """将原始字符串切分为基字符+组合音标簇，确保组合变音符不丢区间。"""
    clusters: List[Tuple[int, int, str]] = []
    idx = 0
    length = len(raw_text)
    while idx < length:
        start = idx
        idx += 1
        while idx < length and unicodedata.category(raw_text[idx]) in {"Mn", "Mc"}:
            idx += 1
        clusters.append((start, idx, raw_text[start:idx]))
    return clusters


class GridTermScannerService:
    """工地检索词方言清洗、NFKC 对齐与词元抽取服务。"""

    def __init__(self, dialect_map: Optional[Dict[str, str]] = None) -> None:
        self._dialect_map: Dict[str, str] = dict(DEFAULT_DIALECT_MAP)
        if dialect_map:
            self._dialect_map.update(dialect_map)

    def normalize_with_offsets(self, raw_query: str) -> Tuple[str, List[CharSpan], ScannerDiagnostics]:
        """执行零宽字符清理、NFKC 折叠与空白归并，同时逐字符保留原始切片偏移。"""
        if not raw_query:
            empty_diag = ScannerDiagnostics(0, 0, 0, 0, 0)
            return ("", [], empty_diag)

        clusters = _iter_grapheme_clusters(raw_query)
        spans: List[CharSpan] = []
        norm_chars: List[str] = []
        zero_width_removed = 0
        nfkc_folded = 0
        ws_collapsed = 0
        prev_space = True

        for orig_start, orig_end, cluster in clusters:
            if all(ch in ZERO_WIDTH_CODEPOINTS for ch in cluster):
                zero_width_removed += len(cluster)
                continue

            cleaned = "".join(ch for ch in cluster if ch not in ZERO_WIDTH_CODEPOINTS)
            zero_width_removed += len(cluster) - len(cleaned)
            if not cleaned:
                continue

            if cleaned.isspace():
                if prev_space:
                    ws_collapsed += 1
                    continue
                norm_chars.append(" ")
                spans.append(CharSpan(len(norm_chars) - 1, orig_start, orig_end, " "))
                prev_space = True
                continue

            prev_space = False
            folded = unicodedata.normalize("NFKC", cleaned)
            if folded != cleaned:
                nfkc_folded += 1
            for ch in folded:
                if ch in ZERO_WIDTH_CODEPOINTS:
                    zero_width_removed += 1
                    continue
                if ch.isspace():
                    if prev_space:
                        ws_collapsed += 1
                        continue
                    prev_space = True
                    out_ch = " "
                else:
                    prev_space = False
                    out_ch = ch
                norm_chars.append(out_ch)
                spans.append(CharSpan(len(norm_chars) - 1, orig_start, orig_end, out_ch))

        while norm_chars and norm_chars[-1] == " ":
            norm_chars.pop()
            spans.pop()
            ws_collapsed += 1

        reindexed = [
            CharSpan(i, s.orig_start, s.orig_end, s.char)
            for i, s in enumerate(spans)
        ]
        normalized_text = "".join(norm_chars)
        diagnostics = ScannerDiagnostics(
            zero_width_removed=zero_width_removed,
            nfkc_folded_clusters=nfkc_folded,
            whitespace_collapsed=ws_collapsed,
            original_length=len(raw_query),
            normalized_length=len(normalized_text),
        )
        return (normalized_text, reindexed, diagnostics)

    def _map_span(
        self,
        raw_query: str,
        char_spans: List[CharSpan],
        norm_start: int,
        norm_end: int,
    ) -> Tuple[int, int, str]:
        if not char_spans or norm_start >= norm_end:
            return (0, 0, "")
        left = max(0, min(norm_start, len(char_spans) - 1))
        right = max(left + 1, min(norm_end, len(char_spans)))
        orig_start = char_spans[left].orig_start
        orig_end = char_spans[right - 1].orig_end
        return (orig_start, orig_end, raw_query[orig_start:orig_end])

    def _canonical_for_dialect(self, fragment: str) -> str:
        low = fragment.lower()
        for src, dst in self._dialect_map.items():
            if src.lower() == low:
                return dst
        return fragment

    def scan(self, raw_query: str) -> ScanResult:
        """扫描土工格栅检索串，生成规范化词元与可追溯原字切片的偏移清单。"""
        normalized, spans, diag = self.normalize_with_offsets(raw_query)
        result = ScanResult(
            raw_query=raw_query,
            normalized_query=normalized,
            char_spans=spans,
            diagnostics=diag,
        )
        if not normalized:
            return result

        tokens: List[ScannedToken] = []
        used_ranges: List[Tuple[int, int]] = []

        def _overlaps(start: int, end: int) -> bool:
            return any(not (end <= a or start >= b) for a, b in used_ranges)

        def _emit(kind: TokenKind, start: int, end: int, canonical: str) -> None:
            orig_s, orig_e, orig_slice = self._map_span(raw_query, spans, start, end)
            tokens.append(
                ScannedToken(
                    kind=kind,
                    normalized_text=normalized[start:end],
                    canonical_hint=canonical,
                    norm_start=start,
                    norm_end=end,
                    orig_start=orig_s,
                    orig_end=orig_e,
                    original_slice=orig_slice,
                )
            )
            used_ranges.append((start, end))

        for pat, canon in _POLYMER_PATTERNS:
            for m in pat.finditer(normalized):
                if not _overlaps(m.start(), m.end()):
                    _emit(TokenKind.POLYMER, m.start(), m.end(), canon)
                    if m.group(0) != canon:
                        result.dialect_rewrites[m.group(0)] = canon

        for m in _DIRECTION_PATTERN.finditer(normalized):
            if not _overlaps(m.start(), m.end()):
                val = m.group(1)
                canon = "双向" if val.startswith("双") or val.lower() == "biaxial" else (
                    "单向" if val.startswith("单") or val.lower() == "uniaxial" else "经编"
                )
                _emit(TokenKind.DIRECTION, m.start(), m.end(), canon)
                if val != canon:
                    result.dialect_rewrites[val] = canon

        for m in _AXIS_PAIR_PATTERN.finditer(normalized):
            if not _overlaps(m.start(), m.end()):
                _emit(TokenKind.STRENGTH_PAIR, m.start(), m.end(), f"{m.group(1)}x{m.group(2)}")

        for m in _PAIR_PATTERN.finditer(normalized):
            if not _overlaps(m.start(), m.end()):
                _emit(TokenKind.STRENGTH_PAIR, m.start(), m.end(), f"{m.group(1)}x{m.group(2)}")

        for m in _ELONG_PATTERN.finditer(normalized):
            if not _overlaps(m.start(), m.end()):
                _emit(TokenKind.ELONGATION, m.start(), m.end(), f"elongation<={m.group(1)}%")

        for m in _THICKNESS_PATTERN.finditer(normalized):
            if not _overlaps(m.start(), m.end()):
                _emit(TokenKind.THICKNESS, m.start(), m.end(), f"thickness={m.group(1)}mm")

        for m in _SINGLE_NUM_UNIT.finditer(normalized):
            if not _overlaps(m.start(), m.end()):
                unit_canon = self._canonical_for_dialect(m.group(2))
                _emit(TokenKind.STRENGTH_SINGLE, m.start(), m.end(), f"{m.group(1)} {unit_canon}")
                if m.group(2) != unit_canon:
                    result.dialect_rewrites[m.group(2)] = unit_canon

        for m in _UNIT_PATTERN.finditer(normalized):
            if not _overlaps(m.start(), m.end()):
                unit_canon = self._canonical_for_dialect(m.group(1))
                _emit(TokenKind.UNIT, m.start(), m.end(), unit_canon)
                if m.group(1) != unit_canon:
                    result.dialect_rewrites[m.group(1)] = unit_canon

        for m in _SOIL_PATTERN.finditer(normalized):
            if not _overlaps(m.start(), m.end()):
                _emit(TokenKind.SOIL_HINT, m.start(), m.end(), m.group(1))

        tokens.sort(key=lambda t: (t.norm_start, t.norm_end))
        result.tokens = tokens
        return result
