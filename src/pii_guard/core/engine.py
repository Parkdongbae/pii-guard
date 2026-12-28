"""탐지(scan)와 치환(Replacer) (설계 4.2)."""
from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Iterable

from . import patterns
from .layout import Layout
from .masking import compile_custom_rules, mask
from .names import NameFinder, glue_words, name_starts_at
from .segments import apply_spans
from .settings import Settings
from .types import CONFIDENCE_RANK, KINDS, Candidate, Finding, Span, TextUnit
from .wordlists import AFTER_NAME

_PRIORITY = {
    k: i for i, k in enumerate(("rrn", "phone", "email", "student_no", "student_id", "custom", "name"))
}
_FORMAT_KINDS = {"rrn", "phone", "email", "student_no", "custom"}
_NAME_GAP = frozenset(" \u00a0\u3000" + "".join(map(chr, range(0x2000, 0x200B))))
_MAX_GAP = 12

normalize_value = patterns.normalize_value


def _is_hangul(ch: str) -> bool:
    return "가" <= ch <= "힣"


class _NameMatcher:
    """승인된 이름들을 글에서 찾는다. 이름 수와 무관하게 글 길이에 비례하는 시간."""

    def __init__(self, names: Iterable[str], settings: Settings):
        self.names = {n for n in names if n}
        self.glue, self.glue_strong = glue_words(settings)
        self.lengths: dict[str, list[int]] = {}
        for n in self.names:
            ls = self.lengths.setdefault(n[0], [])
            if len(n) not in ls:
                ls.append(len(n))
        for ls in self.lengths.values():
            ls.sort(reverse=True)

    def find(self, text: str) -> list[tuple[int, int, str]]:
        out = []
        i = 0
        while i < len(text):
            lengths = self.lengths.get(text[i])
            hit = None
            if lengths:
                if self._left_ok(text, i):
                    hit = self._at(text, i, lengths)
                elif _is_hangul(text[i]) and text.endswith(self.glue, 0, i):
                    hit = self._at(text, i, lengths)
                    if hit and not self._glued_ok(text, i, *hit):
                        hit = None
            if hit:
                out.append((i, *hit))
                i = hit[0]
            else:
                i += 1
        return out

    def _glued_ok(self, text: str, start: int, end: int, name: str) -> bool:
        """라벨·직함에 바로 붙은 이름. '학생이 수진…' 을 '이수진' 으로 보지 않도록 띄어쓰기를 제한한다."""
        if end - start == len(name):
            return True
        return len(text[start:end].split()) == len(name) and text.endswith(self.glue_strong, 0, start)

    @staticmethod
    def _left_ok(text: str, i: int) -> bool:
        if i == 0:
            return True
        prev, cur = text[i - 1], text[i]
        if _is_hangul(cur):
            return not _is_hangul(prev)
        return not (cur.isalnum() and prev.isalnum())

    def _at(self, text: str, i: int, lengths: list[int]) -> tuple[int, str] | None:
        chars: list[str] = []
        ends: list[int] = []
        gap = 0
        j = i
        while j < len(text) and len(chars) < lengths[0]:
            ch = text[j]
            j += 1
            if ch in _NAME_GAP:
                gap += 1
                if gap > _MAX_GAP:
                    break
                continue
            if ch.isspace():
                break
            gap = 0
            chars.append(ch)
            ends.append(j)
        for n in lengths:
            if n <= len(chars):
                name = "".join(chars[:n])
                if name in self.names and self._right_ok(text, ends[n - 1], name):
                    return ends[n - 1], name
        return None

    @staticmethod
    def _right_ok(text: str, end: int, name: str) -> bool:
        if end >= len(text):
            return True
        nxt = text[end]
        if not _is_hangul(name[-1]):
            return not (name[-1].isalnum() and nxt.isascii() and nxt.isalnum())
        if len(name) == 2 and _is_hangul(nxt):
            return text.startswith(AFTER_NAME, end)
        return True


def _resolve(findings: list[Finding]) -> list[Finding]:
    """겹치는 구간을 우선순위(항목 → 긴 것 → 앞선 것)로 정리해 start 순으로 돌려준다."""
    if len(findings) < 2:
        return findings
    taken: list[tuple[int, int]] = []
    kept = []
    for f in sorted(findings, key=lambda f: (_PRIORITY[f.kind], f.start - f.end, f.start)):
        i = bisect_left(taken, (f.start, f.end))
        if i < len(taken) and taken[i][0] < f.end or i and taken[i - 1][1] > f.start:
            continue
        taken.insert(i, (f.start, f.end))
        kept.append(f)
    return sorted(kept, key=lambda f: f.start)


class _Matcher:
    """값 기준으로 한 unit 안의 치환 대상을 찾는다. scan 의 횟수 계산과 Replacer 가 함께 쓴다."""

    def __init__(
        self,
        settings: Settings,
        values: dict[str, set[str]],
        student_ids: dict[int, list[Finding]],
        literal_custom: dict[str, str] | None = None,
    ):
        self.settings = settings
        self.values = values
        self.kinds = {k for k in _FORMAT_KINDS if values.get(k)}
        self.rules = compile_custom_rules(settings) if "custom" in self.kinds else []
        self.names = _NameMatcher(values.get("name", ()), settings)
        self.student_ids = student_ids
        self.literal_custom = literal_custom or {}

    def findings(self, unit: TextUnit) -> list[Finding]:
        text = unit.text
        if not text:
            return []
        out = [
            f
            for f in patterns.find_by_format(text, self.settings, self.kinds, self.rules)
            if f.value in self.values[f.kind]
        ]
        ids = self.values.get("student_id", ())
        for f in self.student_ids.get(unit.uid, ()):
            if f.value in ids and text[f.start : f.end] == f.value:
                out.append(f)
        for value, new in self.literal_custom.items():
            for m in re.finditer(re.escape(value), text):
                out.append(Finding("custom", m.start(), m.end(), value, value, new=new))
        for start, end, name in self.names.find(text):
            out.append(Finding("name", start, end, text[start:end], name))
        return _resolve(out)


def _sample(text: str, start: int, end: int) -> str:
    left, right = max(0, start - 15), min(len(text), end + 15)
    body = re.sub(r"\s+", " ", text[left:right]).strip()
    return ("…" if left else "") + body + ("…" if right < len(text) else "")


def _student_ids(layout: Layout, settings: Settings, anywhere: bool) -> dict[int, list[Finding]]:
    return patterns.find_student_ids(layout, settings, name_starts_at, anywhere)


def scan(units: Iterable[TextUnit], settings: Settings) -> list[Candidate]:
    """모든 단위를 훑어 후보 목록을 만든다. 표·좌표 문맥(성명 열, 학번 열 등)도 여기서 판단."""
    layout = Layout(units)
    info: dict[tuple[str, str], tuple[str, str]] = {}  # (kind, value) -> (confidence, reason)
    values: dict[str, set[str]] = {}

    def add(kind: str, value: str, conf: str, reason: str) -> None:
        old = info.get((kind, value))
        if old is None or CONFIDENCE_RANK[conf] > CONFIDENCE_RANK[old[0]]:
            info[kind, value] = (conf, reason)
        values.setdefault(kind, set()).add(value)

    kinds = {k for k in _FORMAT_KINDS if getattr(settings, f"enable_{k}")}
    rules = compile_custom_rules(settings) if "custom" in kinds else []
    for u in layout.units:
        for f in patterns.find_by_format(u.text, settings, kinds, rules):
            add(f.kind, f.value, f.confidence, f.reason)

    ids: dict[int, list[Finding]] = {}
    if settings.enable_student_id:
        ids = _student_ids(layout, settings, settings.student_id_anywhere)
        for found in ids.values():
            for f in found:
                add(f.kind, f.value, f.confidence, f.reason)

    if settings.enable_name:
        for name, hit in NameFinder(settings).find(layout).items():
            add("name", name, hit.confidence, hit.reason)

    # 횟수·예시·위치는 실제 치환과 같은 방법으로 센다
    matcher = _Matcher(settings, values, ids)
    result: dict[tuple[str, str], Candidate] = {}
    for u in layout.units:
        for f in matcher.findings(u):
            cand = result.get((f.kind, f.value))
            if cand is None:
                conf, reason = info[f.kind, f.value]
                cand = result[f.kind, f.value] = Candidate(
                    kind=f.kind,
                    value=f.value,
                    replacement=f.new if f.new is not None else mask(f.kind, f.value, settings),
                    confidence=conf,
                    reason=reason,
                    checked=conf != "low",
                )
                if f.kind == "student_id":
                    cand._occurrences = {}
            cand.count += 1
            if cand._occurrences is not None:
                cand._occurrences.setdefault(u.uid, []).append((f.start, f.end))
            if len(cand.samples) < 3:
                sample = _sample(u.text, f.start, f.end)
                if sample not in cand.samples:
                    cand.samples.append(sample)
            if u.location and len(cand.locations) < 5 and u.location not in cand.locations:
                cand.locations.append(u.location)

    # 다른 후보에 가려 한 번도 세지 못한 값도 보여 준다(가린 쪽을 해제하면 필요해진다)
    hidden = [k for k in info if k not in result]
    if hidden:
        for (kind, value), n in _count_alone(layout.units, settings, hidden, ids).items():
            conf, reason = info[kind, value]
            cand = Candidate(kind, value, mask(kind, value, settings), n, conf, reason, checked=conf != "low")
            if kind == "student_id":
                cand._occurrences = {
                    uid: [(f.start, f.end) for f in fs if f.value == value]
                    for uid, fs in ids.items()
                    if any(f.value == value for f in fs)
                }
            result[kind, value] = cand

    order = {k: i for i, k in enumerate(KINDS)}
    return sorted(result.values(), key=lambda c: (order[c.kind], -CONFIDENCE_RANK[c.confidence]))


def _count_alone(units, settings, keys, ids) -> dict[tuple[str, str], int]:
    counts: dict[tuple[str, str], int] = {}
    for key in keys:
        matcher = _Matcher(settings, {key[0]: {key[1]}}, ids)
        n = sum(len(matcher.findings(u)) for u in units)
        if n:
            counts[key] = n
    return counts


def merge_candidates(per_file: Iterable[list[Candidate]]) -> list[Candidate]:
    """여러 파일의 후보를 (kind, value) 기준으로 합친다.

    학번의 위치 정보는 파일마다 다르므로 버린다. 합친 후보로 Replacer 를 만들 때는
    반드시 all_units(그 파일의 extract() 결과)를 넘겨야 한다.
    """
    merged: dict[tuple[str, str], Candidate] = {}
    for cands in per_file:
        for c in cands:
            m = merged.get((c.kind, c.value))
            if m is None:
                merged[c.kind, c.value] = Candidate(
                    c.kind, c.value, c.replacement, c.count, c.confidence, c.reason,
                    list(c.samples), list(c.locations), c.checked,
                )
                continue
            m.count += c.count
            if CONFIDENCE_RANK[c.confidence] > CONFIDENCE_RANK[m.confidence]:
                m.confidence, m.reason = c.confidence, c.reason
            m.checked = m.checked or c.checked
            m.samples = list(dict.fromkeys(m.samples + c.samples))[:3]
            m.locations = list(dict.fromkeys(m.locations + c.locations))[:5]
    order = {k: i for i, k in enumerate(KINDS)}
    return sorted(merged.values(), key=lambda c: (order[c.kind], -CONFIDENCE_RANK[c.confidence]))


class Replacer:
    """승인된 후보(kind, value)만 치환한다.

    approved 에 든 것은 checked 값과 관계없이 모두 치환하므로, 부르는 쪽에서 선택된 것만 넘긴다.
    all_units 를 주면 학번 위치를 그 문서에서 다시 계산한다(여러 파일을 합친 후보에 필요).
    """

    def __init__(
        self,
        settings: Settings,
        approved: list[Candidate],
        all_units: Iterable[TextUnit] | None = None,
    ):
        self.settings = settings
        values: dict[str, set[str]] = {}
        for c in approved:
            # 학번을 뺀 값은 정규화해 손으로 만든 후보(공백 포함 이름 등)도 받아들인다
            values.setdefault(c.kind, set()).add(_safe_normalize(c.kind, c.value))
        id_cands = [c for c in approved if c.kind == "student_id"]
        ids: dict[int, list[Finding]] = {}
        if id_cands and all_units is not None:
            s = settings.copy()
            sizes = [len(c.value) for c in id_cands] + list(settings.student_id_range)
            s.student_id_digits = [min(sizes), max(sizes)]
            ids = _student_ids(Layout(all_units), s, any(c.confidence == "low" for c in id_cands))
        elif id_cands:
            for c in id_cands:
                if c._occurrences is None:
                    raise ValueError("학번 후보에 위치 정보가 없습니다. Replacer 에 all_units 를 넘기세요.")
                for uid, spans in c._occurrences.items():
                    ids.setdefault(uid, []).extend(
                        Finding("student_id", a, b, c.value, c.value) for a, b in spans
                    )
        self._matcher = _Matcher(settings, values, ids, self._literal_custom(approved))

    def _literal_custom(self, approved: list[Candidate]) -> dict[str, str]:
        """규칙과 무관하게 손으로 추가한 사용자 정의 값: 적힌 그대로 찾아 replacement 로 바꾼다."""
        rules = compile_custom_rules(self.settings)
        return {
            c.value: c.replacement
            for c in approved
            if c.kind == "custom" and c.value and not c.samples
            and not any(rx.search(c.value) for rx, _, _ in rules)
        }

    def spans(self, unit: TextUnit) -> list[Span]:
        """이 단위에 적용할 치환 구간들. 겹치지 않고 start 오름차순."""
        return [
            Span(
                f.start,
                f.end,
                f.new if f.new is not None else mask(f.kind, f.text, self.settings),
                f.kind,
                f.text,
            )
            for f in self._matcher.findings(unit)
        ]

    def apply(self, unit: TextUnit) -> str:
        """spans()를 적용한 새 문자열."""
        return apply_spans(unit.text, self.spans(unit))


def _safe_normalize(kind: str, value: str) -> str:
    if kind == "phone" and len(re.sub(r"\D", "", value)) < 8 or kind == "rrn" and len(value) < 13:
        return value
    return normalize_value(kind, value)
