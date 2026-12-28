"""탐지·치환 엔진. 표준 라이브러리만 사용한다."""
from .engine import Replacer, merge_candidates, normalize_value, scan
from .masking import mask
from .segments import apply_spans, apply_spans_to_segments
from .settings import Settings, load_default_settings, save_default_settings
from .types import KIND_LABELS, KINDS, Candidate, Finding, Span, TextUnit

__all__ = [
    "Candidate",
    "Finding",
    "KINDS",
    "KIND_LABELS",
    "Replacer",
    "Settings",
    "Span",
    "TextUnit",
    "apply_spans",
    "apply_spans_to_segments",
    "load_default_settings",
    "mask",
    "merge_candidates",
    "normalize_value",
    "save_default_settings",
    "scan",
]
