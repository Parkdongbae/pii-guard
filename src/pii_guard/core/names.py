"""이름 후보 탐지 (설계 4.4): 라벨 문맥, 직함 문맥, 성씨 규칙."""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from .layout import BoxCell, Layout, header_columns, squash
from .settings import Settings
from .types import CONFIDENCE_RANK, TextUnit
from .wordlists import (
    ALL_SURNAMES,
    COMMON_SURNAMES,
    COMPOUND_SURNAMES,
    FIELD_WORDS,
    GIVEN_SYLLABLES,
    GIVEN_SYLLABLES_WIDE,
    JOSA,
    JOSA_1,
    NONPERSON_BEFORE_NAME,
    NOUN_SUFFIXES,
    SINGLE_GIVEN,
    STOPWORDS,
    STRONG_LABELS,
    TITLE_LIKE,
    TOP_SURNAMES,
    TITLES_AFTER,
    WEAK_LABELS,
)

SP = r"[ \u00a0\u2000-\u200a\u3000]"
_RUN = re.compile(r"[가-힣]+")
_SPACED = re.compile(rf"[가-힣](?:{SP}+[가-힣](?![가-힣])){{1,4}}")
_SPLIT_SURNAME = re.compile(rf"([가-힣]{{1,2}}){SP}+([가-힣]{{1,}})")
_PAREN = re.compile(r"[(（\[<〔]([^()（）\[\]<>〔〕]{0,30})[)）\]>〕]")
_SPACE = re.compile(r"\s+")
_AFTER_LABEL = re.compile(r"(?:은|는)?\s*(?P<sep>[:：=\-–])?\s*")
_SIGNED = re.compile(r"\s*(?:[(（\[]\s*)?(?:인|서명|날인|직인)(?![가-힣])|\s*(?:선생님|선생|님|씨)")
_NEXT_NAME = re.compile(r"\s*(?P<sep>[,、·ㆍ/&]|(?:및|와|과)(?=\s))?\s*")
_NUM_UNIT = re.compile(r"외\s*\d+\s*[명인]|\d+\s*(?:학년도|학년|반|번|명|년|월|일|세|호)?")
_NAME_PAREN = re.compile(
    r"\s?[(（]\s*(?:\d{1,6}\b|\d\s*학년|\d+\s*반|\d+\s*세|남\b|여\b|학번|학생|교사|교장|교감|강사|위원|학부모|담임|반장|부반장)"
)
_NUMBERED = re.compile(rf"(?:(?<![\d.,\-/])\d{{3,6}}|\d\s*-\s*\d{{1,2}}|\d+\s*[번반]){SP}?(?=[가-힣])")
_NOISE = frozenset("인 서명 날인 직인 도장 생략 외 및 또는 귀하 귀중 님께 정 부 주 남 여".split())
# '학생이라고', '교사이기도' 의 서술격 조사
_COPULA = ("이라", "이기도", "이기는", "이지만", "이거나", "이므로", "이면서")
_VERBISH = re.compile(
    r"(?:하는|하여|하고|하며|하기|하게|하면|하지|했다|한다|하다|되는|되어|된다|되고|되며|있는|있다|있어|없는|없이|에서|에게|으로|"
    r"까지|부터|보다|처럼|이다|이며|이고|이나|들이|들의|들은|들을|들과|적인|적으|지만|면서|습니|니다|해서|해야|시켜|시키|스런|로운)$"
)


@dataclass(frozen=True)
class NameHit:
    confidence: str
    reason: str


# ---------------------------------------------------------------- 낱말 판정


def is_stopword(word: str, prose: bool = True) -> bool:
    """일반 명사인가. prose=True 이면 조사가 붙은 꼴과 합성어까지 걸러 낸다."""
    if word in STOPWORDS:
        return True
    if len(word) >= 3:
        if word[:-1] in STOPWORDS and (word[-1] in NOUN_SUFFIXES or prose and word[-1] in JOSA_1 | {"한", "된", "할"}):
            return True
        if len(word) >= 4 and word[:2] in STOPWORDS and (word[2:] in STOPWORDS or word[2:] in JOSA):
            return True
        if prose and word[-1] == "을" and word[-2:] not in ("노을", "가을"):  # 목적격 조사
            return True
        if prose and _VERBISH.search(word):
            return True
    return False


def _surname_len(name: str, surnames: frozenset[str]) -> int:
    if len(name) >= 3 and name[:2] in COMPOUND_SURNAMES:
        return 2
    return 1 if name[0] in surnames else 0


def plausible(name: str, prose: bool = True, surnames: frozenset[str] = ALL_SURNAMES) -> bool:
    """성씨 + 이름에 쓰이는 음절 + 일반 명사 아님."""
    n = _surname_len(name, surnames)
    given = name[n:]
    if not n or not 1 <= len(given) <= 2 or is_stopword(name, prose):
        return False
    if len(name) == 2:
        return given in SINGLE_GIVEN
    return all(c in GIVEN_SYLLABLES for c in given)


_LISTED = FIELD_WORDS | frozenset(STRONG_LABELS) | frozenset(WEAK_LABELS) | (frozenset(TITLES_AFTER) - {"양", "군"})


def rate(name: str) -> str | None:
    """이름 문맥 안에 있는 낱말이 이름일 가능성.

    good: 성씨 + 이름 음절, odd: 성씨는 맞지만 음절이 낯섦, derived: '변화비'처럼 일반 명사에 접미사가 붙은 꼴과 같음,
    word: 일반 낱말 목록에 있음('한결'), stranger: 성씨로 시작하지 않음, None: 이름일 수 없음(항목명·라벨·꼴이 다름).
    문맥이 분명할 때는 None 만 버리고 나머지는 신뢰도를 낮춰서라도 목록에 올린다.
    """
    if not 2 <= len(name) <= 4 or name in _LISTED:
        return None
    n = _surname_len(name, ALL_SURNAMES)
    if not n:
        return None if is_stopword(name) else "stranger"
    given = name[n:]
    if name in STOPWORDS:
        fits = len(given) <= 2 and all(c in GIVEN_SYLLABLES_WIDE for c in given)
        return "word" if fits and _surname_len(name, COMMON_SURNAMES) else None
    if len(given) > 2:
        return None if is_stopword(name) else "stranger"
    if is_stopword(name, prose=False):
        return "derived"
    return "good" if all(c in GIVEN_SYLLABLES_WIDE for c in given) else "odd"


def context_confidence(name: str, strong: bool) -> str | None:
    """구분 기호나 칸으로 분명히 가리킨 자리에 있는 낱말의 신뢰도. strong: '성명' 계열 라벨."""
    r = rate(name)
    if r is None or r == "stranger" and not strong:
        return None
    if r in ("word", "stranger"):
        return "low"
    if strong:
        return "medium" if r == "derived" else "high"
    if r == "derived" or not _surname_len(name, COMMON_SURNAMES):
        return "low"
    return "medium"


def _name_in_run(run: str, prose: bool, surnames=ALL_SURNAMES) -> str | None:
    """'홍길동', '홍길동은', '홍길동교사', '남궁민수' 같은 한글 덩어리 앞쪽의 이름."""
    sizes = (4, 3, 2) if run[:2] in COMPOUND_SURNAMES else (3, 2)
    for n in sizes:
        if n > len(run):
            continue
        name, rest = run[:n], run[n:]
        if rest and not _is_tail(rest):
            continue
        if rest and prose and (is_stopword(run) or name[:2] in STOPWORDS):
            continue
        if plausible(name, prose, surnames):
            return name
    return None


def _is_tail(rest: str) -> bool:
    if rest in JOSA or rest == "인":
        return True
    for t in TITLES_AFTER:
        if rest.startswith(t) and (len(rest) == len(t) or rest[len(t):] in JOSA):
            return True
    return False


def _join_spaced(text: str) -> str | None:
    """'홍 길 동', '홍 길 동 인' → 홍길동."""
    s = _SPACE.sub("", text)
    if len(s) >= 3 and s[-1] == "인" and (len(s) == 4 or s[:-1] in STOPWORDS):
        s = s[:-1]
    if len(s) == 4 and s[:2] not in COMPOUND_SURNAMES or len(s) > 4:
        s = s[:3]
    return s if s[0] in ALL_SURNAMES and not is_stopword(s, False) else None


def _token_at(text: str, pos: int) -> tuple[str, int, str] | None:
    """이름 검사 없이 text[pos:] 의 이름꼴 낱말: (낱말, 끝 위치, 뒤에 붙어 있던 직함·조사)."""
    m = _SPACED.match(text, pos)
    if m:
        name = _SPACE.sub("", m.group())
        if name[-1] == "인" and len(name) >= 3:
            name = name[:-1]
        end, seen = pos, 0
        while seen < len(name):
            seen += not text[end].isspace()
            end += 1
        return name, end, ""
    m = _RUN.match(text, pos)
    if not m:
        return None
    run = m.group()
    if len(run) == 1:
        m2 = _SPLIT_SURNAME.match(text, pos)
        return (m2[1] + m2[2], m2.end(), "") if m2 and len(m2[2]) == 2 else None
    base = 4 if run[:2] in COMPOUND_SURNAMES else 3
    if len(run) <= base and not (len(run) > 2 and run[-1] in "님씨"):
        return run, m.end(), ""
    for n in (base, base - 1, 2):
        if n < len(run) and run[n - 1] != "으" and _is_tail(run[n:]):
            return run[:n], pos + n, run[n:]
    return (run, m.end(), "") if len(run) <= 4 else None


def _read_name(text: str, pos: int, *, prose: bool, loose: bool = False) -> tuple[str, int] | None:
    """text[pos:] 가 이름으로 시작하면 (이름, 끝 위치). loose: 라벨이 확실할 때 음절 검사를 생략."""
    m = _SPACED.match(text, pos)
    if m:
        name = _join_spaced(m.group())
        if name and (loose or len(name) > 2):
            end, seen = pos, 0
            while seen < len(name):
                seen += not text[end].isspace()
                end += 1
            return name, end
    m = _SPLIT_SURNAME.match(text, pos)
    if m and (len(m[1]) == 1 or m[1] in COMPOUND_SURNAMES) and not (prose and m[2][:2] in STOPWORDS):
        name = _name_in_run(m[1] + m[2], prose)
        if name and len(name) == len(m[1]) + 2:
            return name, m.start(2) + 2
    m = _RUN.match(text, pos)
    if not m:
        return None
    run = m.group()
    name = _name_in_run(run, prose)
    if name:
        return name, pos + len(name)
    if loose and 2 <= len(run) <= 4 and _surname_len(run, ALL_SURNAMES) and not is_stopword(run, False):
        return run, m.end()
    return None


# ---------------------------------------------------------------- 라벨


@lru_cache(maxsize=32)
def _glue_words(extra: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    strong = {*STRONG_LABELS, *(e for e in map(squash, extra) if len(e) >= 2)}
    every = strong | set(WEAK_LABELS) | {t for t in TITLES_AFTER if len(t) >= 2}
    return tuple(sorted(every, key=len, reverse=True)), tuple(strong)


def glue_words(settings: Settings) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """이름이 띄어쓰기 없이 바로 붙을 수 있는 앞말: (모든 라벨·직함(긴 것부터), 확실한 라벨)."""
    return _glue_words(tuple(settings.extra_name_labels))


class Labels:
    def __init__(self, extra: list[str]):
        extra = [e for e in (squash(x) for x in extra) if e]
        self.strong = frozenset(STRONG_LABELS) | frozenset(extra)
        self.ordered = sorted(self.strong | frozenset(WEAK_LABELS), key=len, reverse=True)
        alts = "|".join(r"\s?".join(map(re.escape, lab)) for lab in self.ordered)
        # '성   명' 처럼 벌려 쓴 두 글자 라벨
        wide = "|".join(rf"{a}\s{{2,8}}{b}" for a, b in ("성명", "이름", "성함", "담임"))
        self.in_text = re.compile(rf"(?:{alts}|{wide})")

    def of_cell(self, text: str) -> tuple[str, bool] | None:
        """칸 전체가 라벨이면 (라벨, 확실한 라벨인가)."""
        if len(text) > 60:
            return None
        s = squash(_PAREN.sub("", text)) or squash(text)
        if re.search(r"[가-힣]\W*\d+\W*[가-힣]", s):
            return None  # '참석자:5명' 이 '참석자명' 으로 읽히지 않게
        for part in reversed(re.split(r"[/|,·ㆍ&]", s)):
            part = re.sub(r"[^가-힣A-Za-z]", "", part)
            for lab in self.ordered:
                if part.endswith(lab):
                    before = part[: -len(lab)]
                    if len(before) <= 8 and not _names_a_thing(lab, before):
                        return lab, lab in self.strong
                    break
        return None


def _names_a_thing(label: str, before: str) -> bool:
    """'학교 이름', '프로그램 이름' 처럼 사람이 아닌 것의 이름."""
    return label in ("이름", "성명") and before.endswith(NONPERSON_BEFORE_NAME)


# ---------------------------------------------------------------- 칸 해석


def parse_name_cell(text: str) -> tuple[list[str], list[str]]:
    """라벨이 가리키는 칸의 내용 → (이름으로 확실한 것, 성씨·음절로는 확인되지 않는 이름꼴).

    '홍길동, 김철수', '1. 홍길동 (인)', '30101 홍길동', '홍길동 교사 외 2명' 등을 처리한다.
    이름이 아닌 글이 섞여 있으면 뚜렷한 이름만 골라낸다.
    """
    if len(text) > 300:
        return [], []
    outside = _PAREN.sub(" ", text)
    if not _RUN.search(outside):
        outside = " ".join(_PAREN.findall(text))
    outside = _NUM_UNIT.sub(" ", outside)
    sure: list[str] = []
    maybe: list[str] = []
    for piece in re.split(r"[,、·ㆍ/;|\n\r\t&~\-:：.]", outside):
        tokens = [t for t in re.findall(r"[가-힣]+", piece)]
        while len(tokens) > 1 and tokens[-1] in _NOISE | set(TITLES_AFTER):
            tokens.pop()
        while len(tokens) > 1 and (tokens[0] in TITLES_AFTER or tokens[0] in WEAK_LABELS):
            tokens.pop(0)
        if not tokens:
            continue
        if len(tokens) > 1 and all(len(t) == 1 for t in tokens):
            name = _join_spaced("".join(tokens)) if len(tokens) <= 5 else None
            if name:
                sure.append(name)
            elif len(tokens) <= 4:
                maybe.append("".join(tokens))
            continue
        if len(tokens) == 2 and len(tokens[1]) <= 2 and (
            len(tokens[0]) == 1 or tokens[0] in COMPOUND_SURNAMES
        ):
            tokens = ["".join(tokens)]
        single = len(tokens) == 1
        for t in tokens:
            name = _name_in_run(t, prose=not single)
            if name and (single or len(name) > 2 or all(len(x) <= 3 for x in tokens)):
                sure.append(name)
            elif single and 2 <= len(t) <= 4 and re.fullmatch(r"[가-힣\s]+", piece):
                maybe.append(t)
    return sure, maybe


@dataclass
class _CellNames:
    """이름 자리로 지목된 칸 하나를 읽은 결과."""

    sure: list[str]
    maybe: list[str]
    shape: str  # whole: 칸 전체가 이름, partial: 이름 + 짧은 덧붙임, sentence: 이름 칸이 아닌 글

    @property
    def weight(self) -> int:
        return len(self.sure) + sum(map(_likely, self.maybe))

    @property
    def nameish(self) -> bool:
        """칸 전체가 이름꼴 낱말 하나이고 항목명·상태값이 아님."""
        return self.shape == "whole" and len(self.maybe) == 1 and self.maybe[0] not in _LISTED


def _read_cell(text: str) -> _CellNames:
    sure, maybe = parse_name_cell(text)
    body = _PAREN.sub(" ", text) if _RUN.search(_PAREN.sub(" ", text)) else text
    if "@" in body:
        body = re.sub(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]*…?", " ", body)
    for m in re.finditer(r"([가-힣]+)\s*[:：]", body):
        if m[1] not in _LISTED and not m[1].endswith(tuple(STRONG_LABELS)):
            return _CellNames(sure, [], "sentence")
    rest = _NUM_UNIT.sub(" ", body)
    if squash(rest) in sure or squash(rest) in maybe:  # 이름 하나만 있는 흔한 경우
        return _CellNames(sure, maybe, "whole")
    for name in sorted(set(sure + maybe), key=len, reverse=True):
        spaced = f"{SP}*".join(map(re.escape, name))
        rest = re.sub(
            rf"(?<![가-힣]){spaced}([가-힣]*)", lambda m: " " if not m[1] or _is_tail(m[1]) else m[0], rest
        )
    left = [w for w in re.findall(r"[가-힣]+|[A-Za-z]{2,}", rest) if w not in _LISTED and w not in _NOISE]
    if not left:
        return _CellNames(sure, maybe, "whole")
    if sure and len(left) <= 2 and len(text) <= 40:
        return _CellNames(sure, [], "partial")
    return _CellNames(sure, [], "sentence")


def _school_shaped(name: str) -> bool:
    return name[-1] in "초중고대"


# 약칭 바로 뒤에 붙어 학교·기관임을 보이는 말
_SCHOOL_GLUED = re.compile(r"학교|등학교|학년|학생회(?!장)|교육청|학생들|병설|부설|유치원")
_SCHOOL_NEAR = re.compile(r"\s?(?:\d\s*학년|학교|학생회(?!장)|교육청|\d{1,2}\s*회)")
# 이름 뒤에 붙을 수 있는 말
_KIN = ("어머니", "아버지", "어머님", "아버님", "부모", "모친", "부친", "가족", "님", "씨", "외")


# ---------------------------------------------------------------- 탐지


class NameFinder:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.labels = Labels(settings.extra_name_labels)
        self.glue, self.glue_strong = glue_words(settings)
        self.never = {squash(n) for n in settings.never_names}
        self.hits: dict[str, NameHit] = {}
        self.always = {n for n in map(squash, settings.always_names) if n} - self.never
        self.roster: set[str] = set()  # 이름이 대부분인 열에 있던 값

    def add(self, name: str, confidence: str, reason: str) -> None:
        s = self.settings
        if name in self.never or not s.name_min_len <= len(name) <= s.name_max_len:
            return
        if confidence == "low" and not s.name_low_confidence:
            return
        old = self.hits.get(name)
        if old is None or CONFIDENCE_RANK[confidence] > CONFIDENCE_RANK[old.confidence]:
            self.hits[name] = NameHit(confidence, reason)

    def find(self, layout: Layout) -> dict[str, NameHit]:
        for name in self.always:
            self.hits[name] = NameHit("high", "항상 치환할 이름")
        for cell in layout.cells():
            label = self.labels.of_cell(cell.text)
            if label:
                self._around_label(cell, *label)
        for u in layout.units:
            if _RUN.search(u.text):
                self._after_label_in_text(u.text)
                self._glued_to_label(u.text)
                self._by_title(u.text)
                if self.settings.name_low_confidence:
                    self._by_surname(u.text)
        self._review(layout)
        return self.hits

    # 1. 라벨 문맥 — 표·좌표
    def _around_label(self, cell, label: str, strong: bool) -> None:
        right: list[_CellNames] = []
        for c in cell.right():
            if self.labels.of_cell(c.text):
                break
            got = _read_cell(c.text)
            if got.shape == "sentence":
                break
            if not got.sure and (right or not any(context_confidence(n, strong) for n in got.maybe)):
                break
            right.append(got)

        columns = [self._column(cell, col, strong) for col in header_columns(cell)]
        for i, col in enumerate(columns):
            if i:  # 병합된 머리글의 둘째 열부터는 뚜렷한 이름만
                col[:] = [c for c in col if c.sure]
        down = [c for col in columns for c in col]
        n_right, n_down = sum(c.weight for c in right), sum(c.weight for c in down)
        # 머리글(아래로 이어짐)인지 양식 칸(오른쪽에 값)인지는 이름이 더 많은 쪽으로 정한다
        if n_right >= n_down:
            for c in right:
                for n in c.sure:
                    self.add(n, "high" if c.shape == "whole" else "medium", f"'{label}' 옆 칸")
                for n in c.maybe if n_right or not n_down else ():
                    conf = context_confidence(n, strong)
                    if conf:
                        self.add(n, "medium" if conf == "high" else conf, f"'{label}' 옆 칸(이름인지 확인 필요)")
        if n_down >= n_right and (n_down or strong):
            for col in columns:
                self._add_column(col, label, strong, n_down)

    def _column(self, cell, col: int | None, strong: bool) -> list["_CellNames"]:
        """머리글 아래 칸들. 다른 라벨을 만나거나 이름 아닌 칸이 이어지면 끝."""
        out: list[_CellNames] = []
        misses = 0
        for c in cell.below(col):
            got = _read_cell(c.text)
            if self.labels.of_cell(c.text) and not got.sure:
                break
            if got.shape == "sentence":
                if isinstance(c, BoxCell):
                    break  # 좌표만으로 이은 열은 문장을 만나면 표가 끝난 것으로 본다
                got = _CellNames([], [], "sentence")
            out.append(got)
            misses = 0 if got.weight else misses + 1
            if misses > (4 if strong else 2):
                break
        while out and not out[-1].sure and not out[-1].nameish:
            out.pop()
        return out

    def _add_column(self, col: list["_CellNames"], label: str, strong: bool, n_down: int) -> None:
        solid = sum(c.shape == "whole" and any(not _school_shaped(n) for n in c.sure) for c in col)
        dominated = len(col) >= 3 and solid >= 0.7 * len(col)
        mostly = sum(c.weight for c in col) * 2 >= sum(len(c.sure) + len(c.maybe) for c in col)
        for c in col:
            for n in c.sure:
                self.add(n, "high" if c.shape == "whole" else "medium", f"'{label}' 열")
                if dominated:
                    self.roster.add(n)
            for n in c.maybe:
                conf, kind = context_confidence(n, strong), rate(n)
                if dominated and c.nameish:
                    if kind == "stranger" and strong or conf == "high":
                        self.add(n, "high", f"'{label}' 열")
                    else:
                        self.add(n, "medium", f"'{label}' 열(대부분 이름)")
                    self.roster.add(n)
                    continue
                if conf is None or kind == "word" and not strong and n_down < 2:
                    continue
                if kind == "stranger" and mostly and n_down:
                    conf = "high"  # 이름이 이어지는 열 가운데의 드문 성·외국 이름
                elif not mostly:
                    conf = "low"
                note = "(일반 낱말과 같음)" if kind == "word" else ""
                self.add(n, conf, f"'{label}' 열{note}")

    # 문서 전체에서 다시 보기
    def _review(self, layout: Layout) -> None:
        """학교 약칭('한빛중')이나 더 긴 낱말의 앞부분은 문맥만으로 자동 선택되지 않게 낮춘다."""
        targets = {n for n, h in self.hits.items() if h.confidence != "low"} - self.always
        if not targets:
            return
        stats = self._followers(layout, targets)
        for name in targets:
            hit = self.hits[name]
            total, headed, school, near_school = stats.get(name, (0, 0, 0, 0))
            if _school_shaped(name):
                if school or name[0] not in TOP_SURNAMES and (near_school or name not in self.roster):
                    self._demote(name, "low", "학교 이름일 수 있음")
            elif len(name) > 2 and headed * 2 > total and total >= 2:
                lower = "medium" if hit.confidence == "high" else "low"
                self._demote(name, lower, "대부분 더 긴 낱말의 일부로 쓰임")

    def _demote(self, name: str, confidence: str, why: str) -> None:
        if confidence == "low" and not self.settings.name_low_confidence:
            del self.hits[name]
            return
        self.hits[name] = NameHit(confidence, f"{self.hits[name].reason}, {why}")

    def _followers(self, layout: Layout, targets: set[str]) -> dict[str, tuple[int, int, int, int]]:
        """이름 -> (나온 횟수, 뒤에 이름과 무관한 한글이 이어진 횟수, 학교 표현이 붙은 횟수, 띄어쓴 학교 표현 횟수)."""
        sizes: dict[str, set[int]] = {}
        for n in self.hits:
            sizes.setdefault(n[0], set()).add(len(n))
        out: dict[str, list[int]] = {}
        for u in layout.units:
            for m in _RUN.finditer(u.text):
                run = m.group()
                for size in sorted(sizes.get(run[0], ()), reverse=True):
                    name, rest = run[:size], run[size:]
                    if len(name) < size or name not in self.hits:
                        continue
                    if name in targets:
                        st = out.setdefault(name, [0, 0, 0, 0])
                        st[0] += 1
                        st[1] += bool(rest) and not self._may_follow_name(rest)
                        st[2] += bool(_SCHOOL_GLUED.match(rest))
                        st[3] += not rest and bool(_SCHOOL_NEAR.match(u.text, m.end()))
                    break
        return {n: tuple(st) for n, st in out.items()}

    def _may_follow_name(self, rest: str) -> bool:
        return _is_tail(rest) or rest.startswith(self.glue + _KIN) or _name_in_run(rest, prose=True) is not None

    # 1. 라벨 문맥 — 같은 글 안
    def _after_label_in_text(self, text: str) -> None:
        for m in self.labels.in_text.finditer(text):
            label = squash(m.group())
            strong = label in self.labels.strong
            before = squash(text[max(0, m.start() - 8) : m.start()])
            if _names_a_thing(label, before):
                continue
            pos = m.end()
            # '(인)', '(한글)' 처럼 이름이 아닌 괄호는 건너뛰고, 괄호 안이 이름이면 거둔다
            paren_name = False
            while p := re.compile(r"\s*" + _PAREN.pattern).match(text, pos):
                sure, maybe = parse_name_cell(p[1])
                for n in sure:
                    self.add(n, "high", f"'{label}' 뒤 괄호")
                    paren_name = True
                for n in maybe:
                    if _likely(n):
                        self.add(n, "medium", f"'{label}' 뒤 괄호")
                        paren_name = True
                pos = p.end()
            if paren_name:
                continue
            sep = _AFTER_LABEL.match(text, pos)
            marked = bool(sep["sep"])
            if not marked and sep.end() == m.end():
                continue  # '학생회', '교사용' 처럼 다른 낱말의 일부
            if marked or strong:
                conf = "high"
            else:
                conf = "medium" if label in TITLE_LIKE else "high"
            pos = sep.end()
            prose = not marked
            got = _read_name(text, pos, prose=prose, loose=marked and strong)
            if got and prose and len(got[0]) == 2 and label in TITLE_LIKE:
                got = None  # '학생 이동' 류: 두 글자는 구분 기호가 있을 때만
            elif got and strong and not marked and not _surname_len(got[0], COMMON_SURNAMES):
                # '이름 형태인 것' 류. 서명란이나 줄 끝이 아니면 확인 대상으로만
                if not _SIGNED.match(text, got[1]) and text[got[1]:].strip():
                    conf = "low"
            if not got:
                got = self._guess_after_label(text, pos, label, strong, marked)
                if got:
                    got = self._next_in_list(text, got[1])
                    conf = "medium" if conf == "high" else conf
            while got:
                if conf == "high":
                    self.add(got[0], conf, f"'{label}' 표시 뒤")
                else:
                    self._add_titled(got[0], f"직함 문맥({label})")
                got = self._next_in_list(text, got[1])

    def _guess_after_label(self, text: str, pos: int, label: str, strong: bool, marked: bool):
        """라벨 뒤에 있지만 이름 검사를 통과하지 못한 낱말. 버리지 않고 신뢰도를 낮춰 올린다."""
        token = _token_at(text, pos)
        if not token:
            return None
        name, end, tail = token
        kind = rate(name)
        signed = bool(_SIGNED.match(text, end)) or tail.startswith(("님", "씨", "선생"))
        closed = signed or strong and not text[end:].strip()
        if marked:
            conf = context_confidence(name, strong)
        elif kind in ("word", "stranger"):
            conf = "low" if closed and (kind == "word" or strong) else None
        elif kind and (strong or not is_stopword(name)):
            conf = context_confidence(name, False)
            if strong and not closed and is_stopword(name):
                conf = "low"
            if not strong and not signed and conf:
                conf = "low" if len(name) > 2 or label not in TITLE_LIKE else None
        else:
            conf = None
        if not conf:
            return None
        self.add(name, conf, f"'{label}' 표시 뒤(이름인지 확인 필요)")
        return name, end

    @staticmethod
    def _next_in_list(text: str, pos: int) -> tuple[str, int] | None:
        """'홍길동(교사), 김철수' 에서 다음 이름."""
        tail = _RUN.match(text, pos)
        if tail:
            pos = tail.end()
        while p := re.compile(r"\s*" + _PAREN.pattern).match(text, pos):
            pos = p.end()
        nxt = _NEXT_NAME.match(text, pos)
        got = _read_name(text, nxt.end(), prose=True)
        return None if got and not nxt["sep"] and len(got[0]) < 3 else got

    # 1. 라벨 문맥 — '성명홍길동', '담당교사성명홍길동' (OCR 에서 띄어쓰기가 사라진 경우)
    def _glued_to_label(self, text: str) -> None:
        for m in _RUN.finditer(text):
            run, pos, label = m.group(), 0, ""
            if run in STOPWORDS:
                continue
            # 라벨은 한글 덩어리의 맨 앞에서 시작해야 하고, 가장 긴 라벨로만 끊는다
            while word := next((w for w in self.glue if run.startswith(w, pos)), None):
                label, pos = word, pos + len(word)
            rest = run[pos:]
            if not label or not rest or rest in JOSA or rest.startswith(_COPULA):
                continue
            start = m.start() + pos
            if len(rest) == 1:
                # '성명홍 길 동'. '학생이 수 …' 와 헷갈리지 않게 확실한 라벨에서만
                spaced = _SPACED.match(text, start) if label in self.glue_strong else None
                got = _read_name(text, start, prose=True) if spaced else None
            else:
                name = _name_in_run(rest, prose=True)
                got = (name, start + len(name)) if name else None
            if not got or len(got[0]) < 3:
                token = _token_at(text, start)
                if token and token[1] - start == len(token[0]) and token[2] not in JOSA:
                    self._guess_glued(token[0], label)
                continue
            common = _surname_len(got[0], COMMON_SURNAMES) > 0
            conf = "high" if common else "low"
            while got:
                self.add(got[0], conf, f"'{label}' 바로 뒤")
                got = self._next_in_list(text, got[1])

    def _add_titled(self, name: str, reason: str) -> None:
        """드문 성(동·기·위·인…)은 '동아리 학생'처럼 일반 낱말일 때가 많아 확인 대상(low)으로 둔다."""
        common = _surname_len(name, COMMON_SURNAMES) > 0
        self.add(name, "medium" if common else "low", reason)

    def _guess_glued(self, name: str, label: str) -> None:
        if rate(name) not in ("good", "odd") or is_stopword(name) or not _surname_len(name, COMMON_SURNAMES):
            return
        if len(name) == 2 and (label not in self.glue_strong or name[1] not in SINGLE_GIVEN):
            return
        self.add(name, "low", f"'{label}' 바로 뒤(이름인지 확인 필요)")

    def _guess_before_title(self, text: str, runs: list[re.Match[str]], i: int) -> None:
        """'김사순 선생님' 처럼 음절이 낯선 이름."""
        run, end = runs[i].group(), runs[i].end()
        name, title = run, None
        if i + 1 < len(runs) and text[end : runs[i + 1].start()].strip(" \u00a0") == "" and runs[i + 1].start() > end:
            title = self._title(runs[i + 1].group())
        if not title:
            for n in (4, 3, 2):
                if n < len(run) and self._title(run[n:]):
                    name, title = run[:n], self._title(run[n:])
                    break
        if not title or len(title) < 2 and len(name) < 3:
            return
        if rate(name) in ("good", "odd") and not is_stopword(name) and _surname_len(name, COMMON_SURNAMES):
            if len(name) > 2 or name[1] in GIVEN_SYLLABLES:
                self.add(name, "low", f"직함 문맥({title}, 이름인지 확인 필요)")

    # 2. 직함 문맥
    def _by_title(self, text: str) -> None:
        runs = list(_RUN.finditer(text))
        for i, m in enumerate(runs):
            run = m.group()
            name = _name_in_run(run, prose=True)
            if not name:
                self._guess_before_title(text, runs, i)
            if name:
                rest = run[len(name):]
                if rest and rest not in JOSA and rest != "인":
                    self._add_titled(name, f"직함 문맥({rest})")
                    continue
                if not rest and i + 1 < len(runs):
                    gap = text[m.end() : runs[i + 1].start()]
                    title = self._title(runs[i + 1].group())
                    if title and gap and not gap.strip(" \u00a0") and (len(name) > 2 or len(title) > 1):
                        self._add_titled(name, f"직함 문맥({title})")
                        continue
                if not rest and len(name) > 2 and _NAME_PAREN.match(text, m.end()):
                    self._add_titled(name, "이름 뒤 괄호 문맥")
        # '홍 길 동 교사', '홍 길동 선생님'
        for m in re.finditer(rf"(?<![가-힣])[가-힣](?:{SP}+[가-힣]){{2}}(?={SP}+([가-힣]+))|"
                             rf"(?<![가-힣])[가-힣]{SP}[가-힣]{{2}}(?={SP}+([가-힣]+))", text):
            name = squash(m.group())
            if self._title(m[1] or m[2]) and plausible(name) and (m[1] or name[1:] not in STOPWORDS):
                self._add_titled(name, f"직함 문맥({self._title(m[1] or m[2])})")
        # '30101 홍길동', '3-1 홍길동', '5번 홍길동'
        for m in _NUMBERED.finditer(text):
            got = _read_name(text, m.end(), prose=True)
            if got and len(got[0]) > 2:
                self._add_titled(got[0], "번호 뒤 이름")

    @staticmethod
    def _title(run: str) -> str | None:
        for t in TITLES_AFTER:
            if run == t or run.startswith(t) and run[len(t):] in JOSA:
                return t
        return None

    # 3. 성씨 규칙
    def _by_surname(self, text: str) -> None:
        for m in _RUN.finditer(text):
            run = m.group()
            if not 2 <= len(run) <= 6:
                continue
            before, after = text[m.start() - 1 : m.start()], text[m.end() : m.end() + 1]
            if before.isalnum() or after.isalnum() or run.startswith(self.glue_strong):
                continue
            name = _name_in_run(run, True, COMMON_SURNAMES)
            if name:
                self.add(name, "low", "성씨 규칙")
        whole = text.strip()
        if len(whole) <= 20 and re.fullmatch(rf"[가-힣](?:{SP}+[가-힣]){{2,3}}|[가-힣]{SP}+[가-힣]{{2}}", whole):
            name = _join_spaced(whole)
            if name and len(name) > 2 and plausible(name, True, COMMON_SURNAMES):
                self.add(name, "low", "성씨 규칙(띄어 쓴 이름)")


def _likely(name: str) -> bool:
    return rate(name) in ("good", "odd") and _surname_len(name, COMMON_SURNAMES) > 0 and not is_stopword(name)


def find_names(units: list[TextUnit] | Layout, settings: Settings) -> dict[str, NameHit]:
    """이름 → 가장 높은 신뢰도의 근거."""
    layout = units if isinstance(units, Layout) else Layout(units)
    return NameFinder(settings).find(layout)


def name_starts_at(text: str, pos: int) -> bool:
    """학번 뒤에 이름이 오는지 확인할 때 쓴다."""
    got = _read_name(text, pos, prose=True)
    return bool(got and len(got[0]) > 2)
