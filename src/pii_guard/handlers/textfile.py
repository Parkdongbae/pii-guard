"""txt / csv 처리기 (설계 5.4).

- 인코딩: utf-8-sig(→ BOM 유무 기억) → cp949 → utf-16(BOM 있을 때만) 순으로 판별한다.
  utf-8 은 utf-8-sig 로 읽은 뒤 BOM 이 있었는지만 따로 기억한다.
- 줄바꿈(\\r\\n, \\n, \\r)과 마지막 줄바꿈 유무는 원문 문자열을 그대로 잘라 붙여서 보존한다.
- csv: 구분자(, \\t ;)를 추정해 필드 단위로 TextUnit 을 만든다. 바뀐 필드만 다시 쓰고
  나머지 바이트(따옴표, 공백, 구분자)는 원래대로 둔다. 해석할 수 없으면 줄 단위 처리로 대신한다.
"""
from __future__ import annotations

import codecs
import os
import re
from collections import Counter
from dataclasses import dataclass, field

from pii_guard.core.segments import apply_spans, clean_spans
from pii_guard.core.types import TextUnit

from .base import Handler, HandlerError, WriteReport

_BOM8 = codecs.BOM_UTF8
_BOM16LE = codecs.BOM_UTF16_LE
_BOM16BE = codecs.BOM_UTF16_BE
_EOL_RE = re.compile(r"\r\n|\n|\r")
_CSV_DELIMITERS = (",", "\t", ";")
_GUESS_MIN_FIELDS = 2
_GUESS_MIN_SHARE = 0.7


class _CsvError(Exception):
    """CSV 로 해석할 수 없음 (줄 단위 처리로 대신한다)."""


@dataclass
class _Field:
    start: int  # 원문(text) 안의 시작 위치 (따옴표 포함)
    end: int  # 원문 안의 끝 위치 (따옴표 포함, exclusive)
    value: str  # 따옴표를 벗긴 값(""는 "로 되돌린 값)
    quoted: bool = False
    uid: int | None = None


@dataclass
class _Record:
    fields: list[_Field]
    eol: str  # 이 줄(레코드)의 줄바꿈 문자열. 마지막 줄이 줄바꿈 없이 끝나면 ""


@dataclass
class _Doc:
    text: str  # 디코딩된 원문 (BOM 제외)
    enc: str  # "utf-8" | "cp949" | "utf-16-le" | "utf-16-be"
    bom: bytes
    delim: str | None  # None 이면 줄 단위 처리
    records: list[_Record] = field(default_factory=list)


def _decode(data: bytes) -> tuple[str, str, bytes]:
    """(원문, 인코딩 이름, BOM 바이트)."""
    try:
        text = data.decode("utf-8-sig")
        return text, "utf-8", _BOM8 if data.startswith(_BOM8) else b""
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp949"), "cp949", b""
    except UnicodeDecodeError:
        pass
    for bom, enc in ((_BOM16LE, "utf-16-le"), (_BOM16BE, "utf-16-be")):
        if data.startswith(bom):
            try:
                return data[len(bom) :].decode(enc), enc, bom
            except UnicodeDecodeError:
                break
    raise HandlerError(
        "텍스트 인코딩을 알 수 없어 열 수 없습니다. UTF-8, CP949, UTF-16(BOM 포함) 중 하나로 저장된 파일만 처리할 수 있습니다."
    )


def _encode(text: str, enc: str, bom: bytes) -> bytes:
    if enc == "cp949":
        return text.encode("cp949")
    return bom + text.encode(enc)


def _split_lines(text: str) -> list[_Record]:
    records: list[_Record] = []
    pos = 0
    for m in _EOL_RE.finditer(text):
        records.append(_Record([_Field(pos, m.start(), text[pos : m.start()])], m.group()))
        pos = m.end()
    if pos < len(text):
        records.append(_Record([_Field(pos, len(text), text[pos:])], ""))
    return records


def _tokenize_csv(text: str, delim: str) -> list[_Record]:
    """RFC 4180 식 따옴표 규칙으로 레코드·필드 위치를 기록한다. 이상하면 _CsvError."""
    unquoted = re.compile("[^%s\r\n]*" % re.escape(delim))
    n = len(text)
    records: list[_Record] = []
    pos = 0
    while pos < n:
        fields: list[_Field] = []
        while True:
            if pos < n and text[pos] == '"':
                parts: list[str] = []
                i = pos + 1
                while True:
                    j = text.find('"', i)
                    if j < 0:
                        raise _CsvError("닫히지 않은 따옴표")
                    parts.append(text[i:j])
                    if text.startswith('"', j + 1):  # "" → "
                        parts.append('"')
                        i = j + 2
                    else:
                        break
                end = j + 1
                if end < n and text[end] not in (delim, "\r", "\n"):
                    raise _CsvError("따옴표 뒤의 잘못된 글자")
                fields.append(_Field(pos, end, "".join(parts), quoted=True))
            else:
                end = unquoted.match(text, pos).end()
                raw = text[pos:end]
                if '"' in raw:
                    raise _CsvError("필드 중간의 따옴표")
                fields.append(_Field(pos, end, raw))
            if end < n and text[end] == delim:
                pos = end + 1
                continue
            eol = ""
            if end < n:
                eol = "\r\n" if text.startswith("\r\n", end) else text[end]
            pos = end + len(eol)
            records.append(_Record(fields, eol))
            break
    return records


def _guess_csv(text: str) -> tuple[str, list[_Record]] | None:
    """구분자 후보 중 필드 수가 가장 일정한 것을 고른다. 없으면 None."""
    best = None
    for delim in _CSV_DELIMITERS:
        try:
            records = _tokenize_csv(text, delim)
        except _CsvError:
            continue
        counts = Counter(len(r.fields) for r in records if not (len(r.fields) == 1 and not r.fields[0].value.strip()))
        if not counts:
            continue
        mode, freq = counts.most_common(1)[0]
        total = sum(counts.values())
        if mode < _GUESS_MIN_FIELDS or freq < _GUESS_MIN_SHARE * total:
            continue
        score = (freq / total, mode)
        if best is None or score > best[0]:
            best = (score, delim, records)
    if best is None:
        return None
    return best[1], best[2]


def _quote_csv(new: str, delim: str, was_quoted: bool) -> str:
    if was_quoted or any(ch in new for ch in (delim, '"', "\r", "\n")):
        return '"' + new.replace('"', '""') + '"'
    return new


class TextFileHandler(Handler):
    extensions = (".txt", ".csv")

    def __init__(self, path, settings, progress=None):
        super().__init__(path, settings, progress)
        self._doc: _Doc | None = None
        self._units: list[TextUnit] | None = None

    # ---- 읽기 ----

    def _load(self) -> _Doc:
        if self._doc is not None:
            return self._doc
        try:
            with open(self.path, "rb") as fh:
                data = fh.read()
        except OSError as e:
            raise HandlerError(f"파일을 읽을 수 없습니다: {os.path.basename(self.path)}") from e

        text, enc, bom = _decode(data)
        try:
            if _encode(text, enc, bom) != data:
                self.warnings.append("일부 글자가 원본과 다르게 저장될 수 있습니다.")
        except UnicodeEncodeError:
            self.warnings.append("일부 글자가 원본과 다르게 저장될 수 있습니다.")

        delim: str | None = None
        records: list[_Record] | None = None
        if os.path.splitext(self.path)[1].lower() == ".csv":
            guessed = _guess_csv(text)
            if guessed is not None:
                delim, records = guessed
            else:
                self.warnings.append("CSV 형식으로 해석하지 못해 줄 단위로 처리했습니다.")
        if records is None:
            records = _split_lines(text)

        self._doc = _Doc(text, enc, bom, delim, records)
        return self._doc

    def extract(self) -> list[TextUnit]:
        if self._units is None:
            doc = self._load()
            self.report_progress("텍스트를 읽는 중", 0.0)
            units: list[TextUnit] = []
            for r, rec in enumerate(doc.records):
                for c, f in enumerate(rec.fields):
                    if not f.value.strip():
                        continue
                    if doc.delim is None:
                        loc, table = f"{r + 1}행", None
                    else:
                        loc, table = f"{r + 1}행 {c + 1}열", (0, r, c)
                    f.uid = len(units)
                    units.append(TextUnit(uid=f.uid, text=f.value, location=loc, table=table))
            self._units = units
            self.report_progress("텍스트를 읽었습니다", 1.0)
        return list(self._units)

    # ---- 쓰기 ----

    def write(self, replacer, out_path: str) -> WriteReport:
        doc = self._load()
        self.extract()  # uid 부여 (캐시됨)
        units = self._units
        if os.path.abspath(out_path) == os.path.abspath(self.path):
            raise HandlerError("원본 파일에는 저장할 수 없습니다. 다른 이름으로 저장하세요.")

        report = WriteReport(out_path=out_path, warnings=list(self.warnings))
        edits: list[tuple[int, int, str]] = []  # (start, end, 새 원문 조각)
        for rec in doc.records:
            for f in rec.fields:
                if f.uid is None:
                    continue
                spans = clean_spans(replacer.spans(units[f.uid]), len(f.value))
                if not spans:
                    continue
                new = apply_spans(f.value, spans)
                if new == f.value:
                    continue
                for s in spans:
                    if s.new != f.value[s.start : s.end]:
                        report.replaced[s.kind] = report.replaced.get(s.kind, 0) + 1
                raw = new if doc.delim is None else _quote_csv(new, doc.delim, f.quoted)
                edits.append((f.start, f.end, raw))

        parts: list[str] = []
        last = 0
        for start, end, raw in edits:
            parts.append(doc.text[last:start])
            parts.append(raw)
            last = end
        parts.append(doc.text[last:])
        try:
            data = _encode("".join(parts), doc.enc, doc.bom)
        except UnicodeEncodeError as e:
            raise HandlerError(
                f"치환 결과에 {doc.enc} 인코딩으로 표현할 수 없는 글자가 있습니다. 치환 문자열을 확인하세요."
            ) from e
        try:
            with open(out_path, "wb") as fh:
                fh.write(data)
        except OSError as e:
            raise HandlerError(f"결과 파일을 저장할 수 없습니다: {os.path.basename(out_path)}") from e
        self.report_progress("저장했습니다", 1.0)
        return report
