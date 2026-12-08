"""土工格栅方言扫描器输入输出契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Tuple


class TokenKind(str, Enum):
    POLYMER = "POLYMER"
    DIRECTION = "DIRECTION"
    STRENGTH_PAIR = "STRENGTH_PAIR"
    STRENGTH_SINGLE = "STRENGTH_SINGLE"
    UNIT = "UNIT"
    ELONGATION = "ELONGATION"
    THICKNESS = "THICKNESS"
    SOIL_HINT = "SOIL_HINT"
    TERM = "TERM"


@dataclass(frozen=True)
class CharSpan:
    """规范化文本单个字符在原始输入字符串中的半开区间映射。"""

    norm_index: int
    orig_start: int
    orig_end: int
    char: str


@dataclass(frozen=True)
class ScannedToken:
    """扫描出的土工格栅检索词元及精确原文偏移。"""

    kind: TokenKind
    normalized_text: str
    canonical_hint: str
    norm_start: int
    norm_end: int
    orig_start: int
    orig_end: int
    original_slice: str


@dataclass(frozen=True)
class ScannerDiagnostics:
    """字符清洗诊断摘要，记录零宽剔除数与全角/组合字符折叠数。"""

    zero_width_removed: int
    nfkc_folded_clusters: int
    whitespace_collapsed: int
    original_length: int
    normalized_length: int


@dataclass
class ScanResult:
    """方言扫描与规范化结果。"""

    raw_query: str
    normalized_query: str
    tokens: List[ScannedToken] = field(default_factory=list)
    char_spans: List[CharSpan] = field(default_factory=list)
    dialect_rewrites: Dict[str, str] = field(default_factory=dict)
    diagnostics: ScannerDiagnostics | None = None

    def restore_slice(self, norm_start: int, norm_end: int) -> Tuple[int, int, str]:
        """根据规范化字符串半开区间 [norm_start, norm_end) 还原原始切片。"""
        if not self.char_spans or norm_start >= norm_end:
            return (0, 0, "")
        clamped_start = max(0, min(norm_start, len(self.char_spans) - 1))
        clamped_end = max(clamped_start + 1, min(norm_end, len(self.char_spans)))
        orig_start = self.char_spans[clamped_start].orig_start
        orig_end = self.char_spans[clamped_end - 1].orig_end
        return (orig_start, orig_end, self.raw_query[orig_start:orig_end])
