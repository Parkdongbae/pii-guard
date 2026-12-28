"""형식으로 찾는 항목: 주민번호·전화·이메일·학생개인번호·사용자 정의·학번 (설계 4.3)."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterator

from .layout import Layout, header_columns, squash
from .masking import compile_custom_rules, expand_custom, split_phone
from .settings import Settings
from .types import Finding, TextUnit

MASKED = "*＊●○◯Xx•"
_DAYS = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)

_RRN = re.compile(
    rf"(?<!\d)\d{{2}}(\d{{2}})(\d{{2}})[-–—‑− \u00a0]?"
    rf"(?:[1-8](?:\d{{6}}|[{re.escape(MASKED)}]{{6}})|[{re.escape(MASKED)}]{{7}})"
    rf"(?![\d{re.escape(MASKED)}])"
)

_DASH = r"[ \u00a0]?[-–—‑−.][ \u00a0]?"
_SEP = rf"(?:{_DASH}|\)[ \u00a0]?|[ \u00a0]|)"
_LSEP = rf"(?:{_DASH}|\)[ \u00a0]?)"
_MOBILE = re.compile(
    rf"(?<!\d)(?:01[016789]|\+?82{_SEP}\(?0?\)?1[016789]){_SEP}\d{{3,4}}{_SEP}\d{{4}}(?!\d)"
)
# 앞뒤로 '숫자-' 가 이어지면 계좌번호 등이므로 제외
_LANDLINE = re.compile(
    rf"(?<!\d)(?<!\d[-.])(?:0(?:2|[3-8]\d|50\d)|\+82{_DASH}(?:2|[3-7]\d))"
    rf"{_LSEP}\d{{3,4}}{_DASH}\d{{4}}(?!\d)(?!-\d)"
)
_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9_%+\-][A-Za-z0-9._%+\-]*"
    r"@(?:[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,}(?![A-Za-z0-9])"
)
_STUDENT_NO = re.compile(r"(?<!\d)(?:19|20)\d{8}(?!\d)")

_ID_IN_TEXT = re.compile(r"학\s*번")
_ID5 = re.compile(r"[1-6](?:0[1-9]|1\d|20)(?:0[1-9]|[1-4]\d)")
_ID4 = re.compile(r"[1-6][1-9](?:0[1-9]|[1-4]\d)")


def normalize_value(kind: str, text: str) -> str:
    """같은 값끼리 묶기 위한 정규화. Candidate.value 는 항상 이 형태이다."""
    if kind == "name":
        return re.sub(r"\s", "", text)
    if kind == "phone":
        head, mid, last = split_phone(re.sub(r"\D", "", text))
        if head.startswith("82"):
            head = "0" + head[2:].lstrip("0")
        return f"{head}-{mid}-{last}"
    if kind == "rrn":
        front, back = text[:6], text[-7:]
        return f"{front}-" + "".join(c if c.isdigit() else "*" for c in back)
    if kind == "email":
        return text.lower()
    if kind in ("student_id", "student_no"):
        return text.strip()
    return text


def _finding(kind: str, m: re.Match[str], reason: str) -> Finding:
    text = m.group()
    return Finding(kind, m.start(), m.end(), text, normalize_value(kind, text), "high", reason)


def find_rrn(text: str) -> Iterator[Finding]:
    for m in _RRN.finditer(text):
        month, day = int(m[1]), int(m[2])
        if 1 <= month <= 12 and 1 <= day <= _DAYS[month - 1]:
            yield _finding("rrn", m, "주민등록번호 형식")


def find_phone(text: str, landline: bool = True) -> Iterator[Finding]:
    for m in _MOBILE.finditer(text):
        yield _finding("phone", m, "휴대전화 형식")
    if landline:
        for m in _LANDLINE.finditer(text):
            yield _finding("phone", m, "유선전화 형식")


def find_email(text: str) -> Iterator[Finding]:
    for m in _EMAIL.finditer(text):
        yield _finding("email", m, "이메일 형식")


def find_student_no(text: str) -> Iterator[Finding]:
    for m in _STUDENT_NO.finditer(text):
        yield _finding("student_no", m, "학생개인번호 형식(10자리)")


def find_custom(text: str, rules: list) -> Iterator[Finding]:
    for rx, repl, is_regex in rules:
        for m in rx.finditer(text):
            if m.end() > m.start():
                f = _finding("custom", m, f"사용자 정의 규칙: {rx.pattern if is_regex else m.group()}")
                f.new = expand_custom(m, repl, is_regex)
                yield f


def find_by_format(text: str, settings: Settings, kinds: set[str], rules: list) -> list[Finding]:
    """문맥 없이 형식만으로 판정되는 항목 전부."""
    out: list[Finding] = []
    if any(c.isdigit() for c in text):
        if "rrn" in kinds:
            out += find_rrn(text)
        if "phone" in kinds:
            out += find_phone(text, settings.phone_include_landline)
        if "student_no" in kinds:
            out += find_student_no(text)
    if "email" in kinds and "@" in text:
        out += find_email(text)
    if "custom" in kinds and rules:
        out += find_custom(text, rules)
    return out


def looks_like_student_id(digits: str) -> bool:
    """학년·반·번호로 풀이되는 숫자인가 (2026 같은 연도나 10000 은 아님)."""
    if len(digits) == 5:
        return bool(_ID5.fullmatch(digits))
    if len(digits) == 4:
        return bool(_ID4.fullmatch(digits))
    return True


def _is_id_label(text: str) -> bool:
    s = squash(text)
    return "학번" in s and len(s) <= 15 and not any(c.isdigit() for c in s)


def find_student_ids(
    layout: Layout,
    settings: Settings,
    name_after: Callable[[str, int], bool],
    anywhere: bool = False,
) -> dict[int, list[Finding]]:
    """문맥으로 판정한 학번. uid -> 찾은 구간들. name_after(text, pos): pos 에서 이름이 시작하는가."""
    lo, hi = settings.student_id_range
    alone = re.compile(rf"(?<![\d.,\-/:A-Za-z])\d{{{lo},{hi}}}(?![\d%:A-Za-z]|[.,\-/]\d|\s?[원년명개쪽점월일회차건권매층호])")
    listed = re.compile(rf"[\s,、·/]*(?<!\d)(\d{{{lo},{hi}}})(?!\d|[.,]\d)")
    after_label = re.compile(rf"[\s:：()\[\]은는\-=]{{0,8}}(?<!\d)(\d{{{lo},{hi}}})(?!\d|[.,]\d)")
    found: dict[int, dict[tuple[int, int], Finding]] = {}

    def add(unit: TextUnit, start: int, end: int, conf: str, reason: str) -> None:
        text = unit.text[start:end]
        found.setdefault(unit.uid, {}).setdefault(
            (start, end), Finding("student_id", start, end, text, text, conf, reason)
        )

    def add_cell(units: list[TextUnit], reason: str) -> bool:
        hit = False
        for u in units:
            for m in alone.finditer(u.text):
                add(u, m.start(), m.end(), "high", reason)
                hit = True
        return hit

    # 1. 표·좌표에서 학번 머리글의 아래/오른쪽
    for cell in layout.cells():
        if not _is_id_label(cell.text):
            continue
        below = 0
        for col in header_columns(cell):
            misses = 0
            for c in cell.below(col):
                if _is_id_label(c.text):
                    break
                if add_cell(c.units, "'학번' 열"):
                    misses, below = 0, below + 1
                else:
                    misses += 1
                    if misses >= 3:
                        break
        if not below:
            right = next(iter(cell.right()), None)
            if right is not None and re.fullmatch(rf"\s*\d{{{lo},{hi}}}\s*", right.text):
                add_cell(right.units, "'학번' 옆 칸")

    for u in layout.units:
        text = u.text
        if not any(ch.isdigit() for ch in text):
            continue
        # 2. 같은 글 안의 '학번: 30101'
        for lab in _ID_IN_TEXT.finditer(text):
            m = after_label.match(text, lab.end())
            while m:
                add(u, m.start(1), m.end(1), "high", "'학번' 표시 뒤")
                m = listed.match(text, m.end())
        # 3. '30101 홍길동'
        for m in re.finditer(rf"(?<![\d.,\-/])\d{{{lo},{hi}}}(?=[ \u00a0]?[가-힣])", text):
            pos = m.end() + (not "가" <= text[m.end()] <= "힣")
            if looks_like_student_id(m.group()) and name_after(text, pos):
                add(u, m.start(), m.end(), "medium", "이름 앞 번호")
        # 4. 설정에서 켰을 때만: 학번 모양의 모든 숫자
        if anywhere:
            for m in alone.finditer(text):
                if len(m.group()) in (4, 5) and looks_like_student_id(m.group()):
                    add(u, m.start(), m.end(), "low", "학번 모양의 숫자")
    return {uid: list(d.values()) for uid, d in found.items()}
