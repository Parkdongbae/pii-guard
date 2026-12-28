"""항목별 치환 문자열 생성 (설계 4.5, 1장 표)."""
from __future__ import annotations

import re

from .settings import Settings

_WS = re.compile(r"\s")


def mask(kind: str, original: str, settings: Settings) -> str:
    """original(문서에 적힌 그대로)을 설정대로 가린 문자열. 구분자·공백 위치는 유지한다."""
    return _MASKERS[kind](original, settings)


def _mask_name(text: str, s: Settings) -> str:
    ch = s.name_mask_char or "O"
    n = len(_WS.sub("", text))
    keep: set[int] = set()
    if s.name_mode != "all" and n > 1:
        keep.add(0)
        if s.name_mode == "middle" and n > 2:
            keep.add(n - 1)
    out = []
    i = 0
    for c in text:
        if c.isspace():
            out.append(c)
        else:
            out.append(c if i in keep else ch)
            i += 1
    return "".join(out)


def split_phone(digits: str) -> tuple[str, str, str]:
    """숫자만 남긴 전화번호 → (앞, 가운데, 끝 4자리). 앞에는 82 국가번호가 포함될 수 있다."""
    head = 0
    if digits.startswith("82"):
        head = 2
    rest = digits[head:]
    if not head or rest.startswith("0"):
        area = 2 if rest.startswith("02") else 4 if rest.startswith("050") else 3
    else:
        area = 1 if rest.startswith("2") else 3 if rest.startswith("50") else 2
    cut = head + area
    return digits[:cut], digits[cut:-4], digits[-4:]


def _mask_phone(text: str, s: Settings) -> str:
    ch = s.phone_mask_char or "*"
    digits = re.sub(r"\D", "", text)
    head, mid, last = split_phone(digits)
    if s.phone_mode == "mid":
        new = [*head, *(ch for _ in mid), *last]
    elif s.phone_mode == "last":
        new = [*head, *mid, *(ch for _ in last)]
    else:
        c = "0" if s.phone_mode == "zero" else ch
        new = [*head, *(c for _ in mid + last)]
    it = iter(new)
    return "".join(next(it) if c.isdigit() else c for c in text)


def _mask_student_id(text: str, s: Settings) -> str:
    ch = s.student_id_mask_char or "*"
    if s.student_id_mode == "all":
        return ch * len(text)
    if s.student_id_mode == "mask_prefix":
        return ch * (len(text) - 2) + text[-2:]
    return text[-2:]


def _mask_student_no(text: str, s: Settings) -> str:
    return (s.student_id_mask_char or "*") * len(text)


def _mask_rrn(text: str, s: Settings) -> str:
    """이미 가려진 자리는 숫자로 되살리지 않고 가림 문자만 통일한다."""
    ch = s.rrn_mask_char or "*"
    sep = text[6:-7]
    front, back = text[:6], text[-7:]
    if s.rrn_mode == "all":
        return ch * 6 + sep + ch * 7
    if s.rrn_mode == "back6" and back[0].isdigit():
        return front + sep + back[0] + ch * 6
    return front + sep + ch * 7


def _mask_email(text: str, s: Settings) -> str:
    ch = s.email_mask_char or "*"
    local, at, domain = text.rpartition("@")
    if s.email_mode == "all" or not at:
        return ch * len(text)
    if s.email_mode == "partial" and len(local) > 1:
        return local[0] + ch * (len(local) - 1) + at + domain
    return ch * len(local) + at + domain


def compile_custom_rules(settings: Settings) -> list[tuple[re.Pattern[str], str, bool]]:
    """(패턴, 치환 문자열, 정규식 여부) 목록. 빈 규칙과 잘못된 정규식은 건너뛴다."""
    rules = []
    for r in settings.custom_rules:
        pat = r.get("pattern")
        if not isinstance(pat, str) or not pat:
            continue
        is_regex = bool(r.get("is_regex"))
        try:
            rx = re.compile(pat if is_regex else re.escape(pat))
        except re.error:
            continue
        rules.append((rx, str(r.get("replacement") or ""), is_regex))
    return rules


def expand_custom(m: re.Match[str], replacement: str, is_regex: bool) -> str:
    """정규식 규칙이면 \\1 같은 그룹 참조를 지원하고, 해석할 수 없으면 적힌 그대로 쓴다."""
    if is_regex and "\\" in replacement:
        try:
            return m.expand(replacement)
        except (re.error, IndexError):
            pass
    return replacement


def _mask_custom(text: str, s: Settings) -> str:
    rules = compile_custom_rules(s)
    for method in ("fullmatch", "search"):
        for rx, repl, is_regex in rules:
            m = getattr(rx, method)(text)
            if m and m.end() > m.start():
                return expand_custom(m, repl, is_regex)
    return text


_MASKERS = {
    "name": _mask_name,
    "phone": _mask_phone,
    "student_id": _mask_student_id,
    "student_no": _mask_student_no,
    "rrn": _mask_rrn,
    "email": _mask_email,
    "custom": _mask_custom,
}
