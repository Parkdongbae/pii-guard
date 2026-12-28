"""여러 조각(런)에 걸친 치환 적용 (설계 4.7)."""
from __future__ import annotations

from collections.abc import Iterable, Sequence

from .types import Span


def clean_spans(spans: Iterable[Span], length: int) -> list[Span]:
    """start 순으로 정렬하고, 빈 구간·범위를 벗어난 구간·앞 구간과 겹치는 구간을 버린다."""
    out: list[Span] = []
    pos = 0
    for s in sorted(spans, key=lambda s: (s.start, -s.end)):
        if s.start < pos or s.end <= s.start or s.end > length:
            continue
        out.append(s)
        pos = s.end
    return out


def apply_spans(text: str, spans: Iterable[Span]) -> str:
    return apply_spans_to_segments([text], list(spans))[0]


def apply_spans_to_segments(segments: Sequence[str], spans: Sequence[Span]) -> list[str]:
    """segments 를 이어붙인 문자열 기준의 spans 를 각 조각에 반영한다.

    한 구간이 여러 조각에 걸치면 새 문자열은 첫 조각(구간의 첫 글자가 있는 조각)에 넣고,
    나머지 조각에서는 해당 범위를 지운다. 조각 개수는 유지한다.
    """
    todo = clean_spans(spans, sum(len(s) for s in segments))
    result: list[str] = []
    offset = 0
    i = 0
    for seg in segments:
        seg_end = offset + len(seg)
        pos = offset
        out: list[str] = []
        while i < len(todo) and todo[i].start < seg_end:
            span = todo[i]
            if span.start >= offset:  # 구간이 이 조각에서 시작
                out.append(seg[pos - offset : span.start - offset])
                out.append(span.new)
            pos = min(span.end, seg_end)
            if span.end > seg_end:  # 다음 조각으로 이어짐
                break
            i += 1
        out.append(seg[pos - offset :])
        result.append("".join(out))
        offset = seg_end
    return result
