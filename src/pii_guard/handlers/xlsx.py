"""xlsx / xlsm 처리기 (설계 5.2).

openpyxl 로 다시 저장하지 않고 zip 안의 XML 을 직접 고친다(차트·도형·서식 보존).
고치지 않은 항목은 내용 그대로 옮긴다.

extract 와 write 는 같은 `_Book.collect()` 를 돌기 때문에 unit 의 순서와 번호가 같다.
글의 '사본'(차트 캐시, 피벗 캐시, 외부 참조 캐시, 수식 결과 캐시)은 unit 으로 내지 않고
write 때 셀과 같은 내용이 되도록 다시 쓰거나 지운다.
"""
from __future__ import annotations

import html
import io
import os
import posixpath
import re
import zipfile
from bisect import bisect_left
from collections.abc import Callable
from copy import deepcopy
from urllib.parse import quote, unquote

from lxml import etree

from pii_guard.core.segments import apply_spans_to_segments, clean_spans
from pii_guard.core.types import Span, TextUnit

from .base import Handler, HandlerError, WriteReport

_REL_NS_MARK = "relationships"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"

_DATE_FMT_IDS = frozenset([*range(14, 23), *range(27, 37), *range(45, 48), *range(50, 59)])
_XESC = re.compile(r"_x([0-9A-Fa-f]{4})_")
_BAD_XML = re.compile(r"[\x00-\x08\x0b-\x1f\ud800-\udfff\ufffe\uffff]")
_LITERAL = re.compile(r'"((?:[^"]|"")*)"')
_WORTH = re.compile(r"[가-힣\d@]")
_SHEET_PREFIX = re.compile(r"'((?:[^']|'')+)'!|([^\s'\"!(),:;=+\-*/&<>^{}\[\]]+)!")
_REF = re.compile(
    r"(?:(?:'((?:[^']|'')+)'|([^\s'\"!(),:;=+\-*/&<>^{}\[\]]+))!)?"
    r"(?<![A-Za-z_\d.])"
    r"(\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?|\$?[A-Z]{1,3}:\$?[A-Z]{1,3}|\$?\d+:\$?\d+)"
    r"(?![A-Za-z_\d(!])"
)
_MAXROW, _MAXCOL = 1048576, 16384


# ---------------------------------------------------------------- 작은 도우미

def _local(el) -> str:
    tag = el.tag
    return tag.rpartition("}")[2] if isinstance(tag, str) else ""


def _ns(el) -> str:
    tag = el.tag
    return tag[: tag.index("}") + 1] if tag.startswith("{") else ""


def _rid(el) -> list[str]:
    """요소에 달린 관계 id(r:id 등)."""
    return [v for k, v in el.attrib.items() if k.startswith("{") and _REL_NS_MARK in k]


def _unescape(text: str) -> str:
    return _XESC.sub(lambda m: chr(int(m[1], 16)), text) if "_x" in text else text


def _escape(text: str) -> str:
    text = re.sub(r"_(?=x[0-9A-Fa-f]{4}_)", "_x005F_", text)
    return _BAD_XML.sub(lambda m: f"_x{ord(m[0]):04X}_", text)


def _set_text(el, text: str) -> None:
    el.text = text
    if text != text.strip() or "\n" in text:
        el.set(_XML_SPACE, "preserve")


def col_number(letters: str) -> int:
    n = 0
    for c in letters:
        n = n * 26 + ord(c) - 64
    return n


def col_letters(n: int) -> str:
    out = ""
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def parse_cell_ref(ref: str) -> tuple[int, int] | None:
    m = re.fullmatch(r"\$?([A-Z]{1,3})\$?(\d+)", ref or "")
    return (int(m[2]), col_number(m[1])) if m else None


def parse_area(ref: str) -> tuple[int, int, int, int] | None:
    """'B4:B8', 'B4', 'B:B', '4:8' → (r0, c0, r1, c1)."""
    a, _, b = ref.replace("$", "").partition(":")
    b = b or a
    ma, mb = re.fullmatch(r"([A-Z]{0,3})(\d*)", a), re.fullmatch(r"([A-Z]{0,3})(\d*)", b)
    if not ma or not mb or not (ma[0] and mb[0]):
        return None
    r0, r1 = int(ma[2] or 1), int(mb[2] or _MAXROW)
    c0 = col_number(ma[1]) if ma[1] else 1
    c1 = col_number(mb[1]) if mb[1] else _MAXCOL
    return min(r0, r1), min(c0, c1), max(r0, r1), max(c0, c1)


def is_date_format(fmt_id: int, code: str | None) -> bool:
    if code is None:
        return fmt_id in _DATE_FMT_IDS
    bare = re.sub(r'"[^"]*"|\\.|_.|\*.|\[[^\]]*\]', "", code.split(";")[0])
    return bool(re.search(r"[ymdhsYMDHS]", bare)) and "General" not in code


def number_text(raw: str, code: str | None, min_digits: int) -> str | None:
    """숫자 셀 값 → 탐지용 문자열. 정수가 아니거나 너무 짧으면 None."""
    raw = raw.strip()
    if re.fullmatch(r"-?\d+", raw):
        n = int(raw)
    else:
        try:
            f = float(raw)
        except ValueError:
            return None
        if not f.is_integer() or abs(f) >= 1e16:
            return None
        n = int(f)
    if n < 0:
        return None
    text = str(n)
    # 000-0000-0000, 000000-0000000 처럼 0과 구분자만으로 된 표시 형식은 화면 모양대로 읽는다
    if code:
        mask = re.sub(r'\\(.)|"([^"]*)"', lambda m: m[1] or m[2], code.split(";")[0])
        if re.fullmatch(r"[0 ()\-.]*0[0 ()\-.]*", mask) and "." not in mask and len(text) <= mask.count("0"):
            digits = iter(text.zfill(mask.count("0")))
            text = "".join(next(digits) if c == "0" else c for c in mask)
    return text if sum(c.isdigit() for c in text) >= min_digits else None


class _Segmented:
    """여러 XML 조각으로 나뉜 하나의 글. 요소가 None 이면 가상 구분 문자."""

    def __init__(self, parts: list[tuple[object, str]]):
        self.parts = parts
        self.text = "".join(t for _, t in parts)

    def apply(self, spans: list[Span]) -> bool:
        virtual = []
        pos = 0
        for el, t in self.parts:
            if el is None:
                virtual.append((pos, pos + len(t)))
            pos += len(t)
        spans = [
            s for s in spans
            if s.new != self.text[s.start : s.end]
            and not any(s.start < b and s.end > a for a, b in virtual)
        ]
        if not spans:
            return False
        for (el, old), new in zip(self.parts, apply_spans_to_segments([t for _, t in self.parts], spans)):
            if el is not None and new != old:
                _set_text(el, _escape(new))
        return True


def _rich(container) -> _Segmented:
    """<si>, <is>, <text>(메모) 의 글. 윗주(rPh)는 제외."""
    parts = []
    for child in container:
        name = _local(child)
        if name == "t":
            parts.append((child, _unescape(child.text or "")))
        elif name == "r":
            parts += [(t, _unescape(t.text or "")) for t in child if _local(t) == "t"]
    return _Segmented(parts)


def _tidy_rich(container) -> None:
    """고친 글에서 윗주(원래 글의 사본)와 비게 된 런을 없앤다."""
    for child in list(container):
        if _local(child) in ("rPh", "phoneticPr"):
            container.remove(child)
    runs = [c for c in container if _local(c) == "r"]
    for r in runs:
        if not any((t.text or "") for t in r if _local(t) == "t"):
            if sum(1 for c in container if _local(c) in ("r", "t")) > 1:
                container.remove(r)


class _Cell:
    __slots__ = ("sheet", "row", "col", "el", "kind", "text", "si", "formula", "new", "spans")

    def __init__(self, sheet, row, col, el):
        self.sheet, self.row, self.col, self.el = sheet, row, col, el
        self.kind = ""          # s | inline | str | num
        self.text = ""          # 지금 값(글)
        self.si = -1
        self.formula = None     # <f> 요소
        self.new = None         # 치환된 값(수식 결과를 지운 셀은 "")
        self.spans: list[Span] = []


class _Sheet:
    def __init__(self, index: int, name: str, part: str, entry):
        self.index, self.name, self.part, self.entry = index, name, part, entry
        self.cells: dict[tuple[int, int], _Cell] = {}
        self.new_name = name


class _Slot:
    __slots__ = ("unit", "apply")

    def __init__(self, unit: TextUnit, apply: Callable[[list[Span]], bool]):
        self.unit, self.apply = unit, apply


# ---------------------------------------------------------------- 문서

class _Book:
    def __init__(self, path: str, settings):
        self.settings = settings
        try:
            with open(path, "rb") as f:
                head = f.read(8)
            if head.startswith(b"\xd0\xcf\x11\xe0"):
                raise HandlerError("암호가 걸린 문서이거나 구형 형식입니다. 암호를 해제하고 다시 저장해 주세요.")
            with zipfile.ZipFile(path) as z:
                self.infos = {i.filename: i for i in z.infolist() if not i.is_dir()}
                self.data = {n: z.read(i) for n, i in self.infos.items()}
        except HandlerError:
            raise
        except OSError as e:
            raise HandlerError(f"파일을 읽을 수 없습니다: {e}") from e
        except Exception as e:  # BadZipFile, zlib.error, NotImplementedError …
            raise HandlerError("손상되었거나 올바른 엑셀 파일이 아닙니다.") from e
        self.roots: dict[str, object] = {}
        self.dirty: set[str] = set()
        self.warnings: list[str] = []
        self.sheets: list[_Sheet] = []
        self.sst_items: list = []
        self.sst_part = ""
        self.sst_refs: dict[int, list[_Cell]] = {}
        self.slots: list[_Slot] = []
        self.counts: dict[str, int] = {}

    # ---- XML / 관계
    def root(self, part: str):
        r = self.roots.get(part)
        if r is None:
            parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)
            try:
                r = etree.fromstring(self.data[part], parser)
            except (etree.XMLSyntaxError, KeyError) as e:
                raise HandlerError(f"손상된 엑셀 파일입니다({part}).") from e
            self.roots[part] = r
        return r

    @staticmethod
    def rels_name(part: str) -> str:
        d, b = posixpath.split(part)
        return posixpath.join(d, "_rels", b + ".rels")

    def rels(self, part: str) -> dict[str, tuple[str, str, bool, object]]:
        """rId -> (유형 끝 이름, 대상 파트 또는 외부 주소, 외부 여부, 요소)."""
        name = self.rels_name(part)
        if name not in self.data:
            return {}
        out = {}
        for el in self.root(name):
            if _local(el) != "Relationship":
                continue
            target, external = el.get("Target", ""), el.get("TargetMode") == "External"
            if not external:
                if target.startswith("/"):
                    target = target[1:]
                else:
                    target = posixpath.normpath(posixpath.join(posixpath.dirname(part), target))
            out[el.get("Id")] = (el.get("Type", "").rpartition("/")[2], target, external, el)
        return out

    def parts(self, pattern: str) -> list[str]:
        rx = re.compile(pattern, re.I)
        return sorted(
            (n for n in self.data if rx.fullmatch(n)),
            key=lambda n: (len(n), n),
        )

    # ---- unit 만들기
    def add(self, text: str, location: str, apply, table=None) -> None:
        if text and text.strip():
            self.slots.append(_Slot(TextUnit(len(self.slots), text, location, table), apply))

    def add_attr(self, part: str, el, attr: str, location: str) -> None:
        value = el.get(attr)
        if not value or not value.strip():
            return

        def apply(spans, el=el, attr=attr, value=value):
            new = apply_spans_to_segments([value], spans)[0]
            if new == value:
                return False
            el.set(attr, new)
            self.dirty.add(part)
            return True

        self.add(value, location, apply)

    def add_element_text(self, part: str, el, location: str) -> None:
        value = el.text
        if not value or not value.strip():
            return

        def apply(spans):
            new = apply_spans_to_segments([value], spans)[0]
            if new == value:
                return False
            el.text = new
            self.dirty.add(part)
            return True

        self.add(value, location, apply)

    def add_literals(self, part: str, el, location: str) -> None:
        """수식 속 따옴표 문자열."""
        formula = el.text
        if not formula or '"' not in formula:
            return
        for index, m in enumerate(_LITERAL.finditer(formula)):
            literal = m[1].replace('""', '"')
            if not _WORTH.search(literal):
                continue

            def apply(spans, el=el, index=index, literal=literal):
                new = apply_spans_to_segments([literal], spans)[0]
                if new == literal:
                    return False
                target = list(_LITERAL.finditer(el.text))[index]
                el.text = el.text[: target.start(1)] + new.replace('"', '""') + el.text[target.end(1) :]
                self.dirty.add(part)
                self.recalc = True
                return True

            self.add(literal, location, apply)

    recalc = False

    # ---- 모으기
    def collect(self, progress=None) -> list[_Slot]:
        self._load_workbook()
        self._load_shared_strings()
        self._load_styles()
        total = max(len(self.sheets), 1)
        for sheet in self.sheets:
            if progress:
                progress(f"시트 읽는 중: {sheet.name}", 0.1 + 0.8 * sheet.index / total)
            self._collect_sheet_name(sheet)
            self._collect_cells(sheet)
            self._collect_sheet_extras(sheet)
        self._collect_defined_names()
        self._collect_drawings()
        self._collect_threaded()
        self._collect_tables()
        self._collect_properties()
        return self.slots

    def _load_workbook(self) -> None:
        root_rels = self.rels("")
        self.wb_part = next(
            (t for kind, t, ext, _ in root_rels.values() if kind == "officeDocument" and not ext),
            "xl/workbook.xml",
        )
        if self.wb_part.endswith(".bin") or self.wb_part not in self.data:
            raise HandlerError("지원하지 않거나 손상된 엑셀 파일입니다.")
        wb = self.root(self.wb_part)
        self.wb_rels = self.rels(self.wb_part)
        for entry in wb.iter(_ns(wb) + "sheet"):
            rid = _rid(entry)
            if not rid or rid[0] not in self.wb_rels:
                continue
            part = self.wb_rels[rid[0]][1]
            if part in self.data:
                self.sheets.append(_Sheet(len(self.sheets), entry.get("name", ""), part, entry))
        self.by_name = {s.name.casefold(): s for s in self.sheets}

    def _load_shared_strings(self) -> None:
        for kind, target, _, _ in self.wb_rels.values():
            if kind == "sharedStrings" and target in self.data:
                self.sst_part = target
                root = self.root(target)
                self.sst_items = root.findall(_ns(root) + "si")
        self.sst_text = [_rich(si).text for si in self.sst_items]

    def _load_styles(self) -> None:
        self.formats: list[tuple[int, str | None]] = []
        for kind, target, _, _ in self.wb_rels.values():
            if kind == "styles" and target in self.data:
                root = self.root(target)
                ns = _ns(root)
                codes = {
                    int(f.get("numFmtId")): f.get("formatCode")
                    for f in root.iter(ns + "numFmt")
                }
                xfs = root.find(ns + "cellXfs")
                if xfs is not None:
                    for xf in xfs.findall(ns + "xf"):
                        i = int(xf.get("numFmtId", "0"))
                        self.formats.append((i, codes.get(i)))

    def _collect_sheet_name(self, sheet: _Sheet) -> None:
        def apply(spans):
            new = apply_spans_to_segments([sheet.name], spans)[0]
            if new == sheet.name:
                return False
            new = re.sub(r"[\\/?*\[\]:]", "○", new)[:31].strip("'") or "Sheet"
            taken = {s.new_name.casefold() for s in self.sheets if s is not sheet}
            base, n = new, 2
            while new.casefold() in taken:
                new = f"{base[:27]}({n})"
                n += 1
            sheet.new_name = new
            sheet.entry.set("name", new)
            self.dirty.add(self.wb_part)
            return True

        self.add(sheet.name, f"{sheet.name} (시트 이름)", apply)

    def _collect_cells(self, sheet: _Sheet) -> None:
        root = self.root(sheet.part)
        ns = _ns(root)
        data = root.find(ns + "sheetData")
        if data is None:
            return
        merged: dict[int, list[tuple[int, int, int, int]]] = {}
        for m in root.iter(ns + "mergeCell"):
            area = parse_area(m.get("ref", ""))
            if area:
                for r in range(area[0], min(area[2], area[0] + 5000) + 1):
                    merged.setdefault(r, []).append(area)
        min_digits = min(4, self.settings.student_id_range[0])
        row_no = 0
        for row in data.findall(ns + "row"):
            row_no = int(row.get("r") or row_no + 1)
            col_no = 0
            for c in row.findall(ns + "c"):
                pos = parse_cell_ref(c.get("r", ""))
                col_no = pos[1] if pos else col_no + 1
                cell = _Cell(sheet, row_no, col_no, c)
                cell.formula = c.find(ns + "f")
                kind = c.get("t", "n")
                v = c.find(ns + "v")
                raw = v.text if v is not None and v.text is not None else ""
                if kind == "s":
                    try:
                        cell.si = int(raw)
                        cell.text = self.sst_text[cell.si]
                    except (ValueError, IndexError):
                        continue
                    cell.kind = "s"
                    self.sst_refs.setdefault(cell.si, []).append(cell)
                elif kind == "inlineStr":
                    inline = c.find(ns + "is")
                    if inline is None:
                        continue
                    cell.kind, cell.text = "inline", _rich(inline).text
                elif kind == "str":
                    cell.kind, cell.text = "str", _unescape(raw)
                elif kind == "n":
                    cell.kind = "num"
                    style = int(c.get("s", "0"))
                    fmt_id, code = self.formats[style] if style < len(self.formats) else (0, None)
                    if raw and not is_date_format(fmt_id, code):
                        cell.text = number_text(raw, code, min_digits) or ""
                sheet.cells[row_no, col_no] = cell
                at = f"{sheet.name}!{col_letters(col_no)}{row_no}"
                if cell.text.strip():
                    top, left = next(
                        (
                            (a[0], a[1]) for a in merged.get(row_no, ())
                            if a[1] <= col_no <= a[3]
                        ),
                        (row_no, col_no),
                    )
                    self.add(cell.text, at, self._cell_apply(cell), (sheet.index, top, left))
                if cell.formula is not None:
                    self.add_literals(sheet.part, cell.formula, at + " (수식)")

    def _cell_apply(self, cell: _Cell):
        def apply(spans):
            spans = [s for s in spans if s.new != cell.text[s.start : s.end]]
            if not spans:
                return False
            cell.new = apply_spans_to_segments([cell.text], spans)[0]
            cell.spans = spans
            self.changed.append(cell)
            return True

        return apply

    def _collect_sheet_extras(self, sheet: _Sheet) -> None:
        part, name = sheet.part, sheet.name
        root = self.root(part)
        for el in root.iter():
            local = _local(el)
            if local in ("oddHeader", "oddFooter", "evenHeader", "evenFooter", "firstHeader", "firstFooter"):
                self.add_element_text(part, el, f"{name} (머리글/바닥글)")
            elif local == "dataValidation":
                for attr in ("promptTitle", "prompt", "errorTitle", "error"):
                    self.add_attr(part, el, attr, f"{name} (입력 안내)")
            elif local in ("formula1", "formula2", "formula"):
                if len(el):
                    for f in el:
                        self.add_literals(part, f, f"{name} (유효성/조건부 서식)")
                else:
                    self.add_literals(part, el, f"{name} (유효성/조건부 서식)")
            elif local == "hyperlink":
                for attr in ("display", "tooltip"):
                    self.add_attr(part, el, attr, f"{name} (링크)")
            elif local in ("filter", "customFilter", "inputCells"):
                self.add_attr(part, el, "val", f"{name} (필터/시나리오)")
        self._collect_links(part, name)
        for kind, target, external, _ in self.rels(part).values():
            if kind == "comments" and not external and target in self.data:
                self._collect_comments(sheet, target)

    def _collect_links(self, part: str, name: str) -> None:
        for kind, target, external, el in self.rels(part).values():
            if not external:
                continue
            decoded = unquote(target)

            def apply(spans, el=el, decoded=decoded, part=part):
                new = apply_spans_to_segments([decoded], spans)[0]
                if new == decoded:
                    return False
                el.set("Target", quote(new, safe=":/\\@?&=#%*.,;+-_~!$'()"))
                self.dirty.add(self.rels_name(part))
                return True

            self.add(decoded, f"{name} (링크 주소)", apply)

    def _collect_comments(self, sheet: _Sheet, part: str) -> None:
        root = self.root(part)
        ns = _ns(root)
        authors = [a.text or "" for a in root.iter(ns + "author")]
        if self.settings.clear_metadata:
            for a in root.iter(ns + "author"):
                if a.text:
                    a.text = None
                    self.dirty.add(part)
        for comment in root.iter(ns + "comment"):
            body = comment.find(ns + "text")
            if body is None:
                continue
            if self.settings.clear_metadata:
                self._drop_author_prefix(part, body, authors)

            def apply(spans, body=body, part=part):
                if not _rich(body).apply(spans):
                    return False
                _tidy_rich(body)
                self.dirty.add(part)
                return True

            self.add(_rich(body).text, f"{sheet.name}!{comment.get('ref', '')} 메모", apply)

    def _drop_author_prefix(self, part, body, authors) -> None:
        """메모 첫 줄에 자동으로 붙는 '작성자:' 를 지운다(작성자 이름은 문서 속성과 같다)."""
        rich = _rich(body)
        for author in authors:
            if author and rich.text.startswith(author + ":"):
                if rich.apply([Span(0, len(author) + 1, "", "custom")]):
                    _tidy_rich(body)
                    self.dirty.add(part)
                return

    def _collect_defined_names(self) -> None:
        wb = self.root(self.wb_part)
        for el in wb.iter(_ns(wb) + "definedName"):
            self.add_literals(self.wb_part, el, f"이름 정의 {el.get('name', '')}")
            self.add_attr(self.wb_part, el, "comment", "이름 정의 설명")

    def _paragraphs(self, part: str, location: str) -> None:
        root = self.root(part)
        for p in root.iter():
            if _local(p) != "p" or "drawingml" not in p.tag:
                continue
            parts = []
            for el in p.iter():
                local = _local(el)
                if local == "t":
                    parts.append((el, el.text or ""))
                elif local == "br":
                    parts.append((None, "\n"))

            def apply(spans, parts=parts):
                if not _Segmented(parts).apply(spans):
                    return False
                self.dirty.add(part)
                return True

            self.add(_Segmented(parts).text, location, apply)

    def _collect_drawings(self) -> None:
        for part in self.parts(r"xl/drawings/[^/]+\.xml"):
            self._paragraphs(part, "도형")
            for el in self.root(part).iter():
                if _local(el) == "cNvPr":
                    for attr in ("descr", "title", "name"):
                        self.add_attr(part, el, attr, "도형 설명")
            self._collect_links(part, "도형")
        for part in self.parts(r"xl/(charts|diagrams)/(chart|chartEx|data|drawing)\d*\.xml"):
            self._paragraphs(part, "차트/다이어그램")
        for part in self.parts(r"xl/drawings/[^/]+\.vml"):
            try:
                root = self.root(part)
            except HandlerError:
                self.warnings.append("일부 메모/컨트롤 모양(VML)을 읽지 못했습니다. 버튼 글자 등을 확인하세요.")
                continue
            for box in root.iter("{urn:schemas-microsoft-com:vml}textbox"):
                for el in box.iter():
                    for attr in ("text", "tail"):
                        value = getattr(el, attr)
                        if attr == "tail" and el is box or not value or not value.strip():
                            continue

                        def apply(spans, el=el, attr=attr, value=value, part=part):
                            new = apply_spans_to_segments([value], spans)[0]
                            if new == value:
                                return False
                            setattr(el, attr, new)
                            self.dirty.add(part)
                            return True

                        self.add(value, "컨트롤 글자", apply)

    def _collect_threaded(self) -> None:
        for part in self.parts(r"xl/threadedComments/[^/]+\.xml"):
            root = self.root(part)
            for el in root.iter(_ns(root) + "text"):
                self.add_element_text(part, el, "댓글")

    def _collect_tables(self) -> None:
        for part in self.parts(r"xl/tables/[^/]+\.xml"):
            for el in self.root(part).iter():
                local = _local(el)
                if local == "tableColumn":
                    self.add_attr(part, el, "totalsRowLabel", "표 요약 행")
                elif local in ("calculatedColumnFormula", "totalsRowFormula"):
                    self.add_literals(part, el, "표 수식")
                elif local in ("filter", "customFilter"):
                    self.add_attr(part, el, "val", "표 필터")

    def _collect_properties(self) -> None:
        wanted = ("title", "subject", "description", "keywords", "category", "contentStatus")
        if "docProps/core.xml" in self.data:
            for el in self.root("docProps/core.xml"):
                if _local(el) in wanted:
                    self.add_element_text("docProps/core.xml", el, "문서 속성")
        if "docProps/custom.xml" in self.data and not self.settings.clear_metadata:
            for el in self.root("docProps/custom.xml").iter():
                if _local(el) in ("lpwstr", "lpstr"):
                    self.add_element_text("docProps/custom.xml", el, "사용자 속성")

    # ---------------------------------------------------------------- 적용

    def apply(self, replacer) -> None:
        self.replacer = replacer
        self.changed: list[_Cell] = []
        self.originals: set[str] = set()
        for slot in self.slots:
            spans = clean_spans(replacer.spans(slot.unit), len(slot.unit.text))
            spans = [s for s in spans if s.new != slot.unit.text[s.start : s.end]]
            if spans and slot.apply(spans):
                for s in spans:
                    self.counts[s.kind] = self.counts.get(s.kind, 0) + 1
                    # 학번 같은 짧은 숫자나 두 글자 이름은 다른 뜻으로 남는 것이 정상이라 확인 대상에서 뺀다
                    if s.kind not in ("student_id", "custom") and (s.kind != "name" or len(s.original) >= 3):
                        self.originals.add(s.original)

        # 원래 값 → 새 값 (캐시 정리에 사용. 같은 값이 다르게 바뀐 경우는 뺀다)
        table: dict[str, set[str]] = {}
        for cell in self.changed:
            table.setdefault(cell.text, set()).add(cell.new)
        self.value_map = {k: next(iter(v)) for k, v in table.items() if len(v) == 1}

        self._write_shared_strings()
        self._write_cells()
        self._clear_dependent_formulas()
        self._sync_table_headers()
        self._scrub_charts()
        self._scrub_pivots()
        self._scrub_external_links()
        self._rename_references()
        self._scrub_metadata()
        if self.recalc:
            self._full_calc_on_load()

    def scrub(self, text: str) -> str:
        """unit 이 아닌 사본 문자열에 같은 치환을 적용."""
        if text in self.value_map:
            return self.value_map[text]
        return self.replacer.apply(TextUnit(-1, text))

    def _write_shared_strings(self) -> None:
        if not self.sst_part:
            return
        root = self.root(self.sst_part)
        next_index = len(self.sst_items)
        for index, si in enumerate(self.sst_items):
            refs = self.sst_refs.get(index, [])
            if not refs:
                # 아무 셀도 쓰지 않는 항목은 원래 글이 남지 않게 비운다
                if self.sst_text[index]:
                    for child in list(si):
                        si.remove(child)
                    etree.SubElement(si, _ns(si) + "t")
                    self.dirty.add(self.sst_part)
                continue
            groups: dict[tuple, list[_Cell]] = {}
            spans_of: dict[tuple, list[Span]] = {}
            for cell in refs:
                key = tuple((s.start, s.end, s.new) for s in cell.spans)
                if key:
                    spans_of[key] = cell.spans
                groups.setdefault(key, []).append(cell)
            changed = [k for k in groups if k]
            if not changed:
                continue
            pristine = deepcopy(si)
            in_place = None if () in groups else changed[0]
            for key in changed:
                target = si
                if key != in_place:
                    target = deepcopy(pristine)
                    target.tail = None
                    root.append(target)
                    for cell in groups[key]:
                        cell.el.find(_ns(cell.el) + "v").text = str(next_index)
                    next_index += 1
                _rich(target).apply(spans_of[key])
                _tidy_rich(target)
            self.dirty.add(self.sst_part)
        if self.sst_part in self.dirty and root.get("uniqueCount") is not None:
            root.set("uniqueCount", str(len(root.findall(_ns(root) + "si"))))

    def _write_cells(self) -> None:
        stripped_shared: set[tuple[int, str]] = set()
        stripped_arrays: list[tuple[int, tuple]] = []
        for cell in self.changed:
            el, ns = cell.el, _ns(cell.el)
            self.dirty.add(cell.sheet.part)
            f = cell.formula
            if f is not None:
                if f.get("t") == "shared" and f.get("ref"):
                    stripped_shared.add((cell.sheet.index, f.get("si")))
                elif f.get("t") == "array" and f.get("ref"):
                    stripped_arrays.append((cell.sheet.index, parse_area(f.get("ref"))))
                self._remove_formula(cell)
            if cell.kind == "s":
                continue  # 공유 문자열 쪽에서 처리
            if cell.kind == "inline":
                inline = el.find(ns + "is")
                _rich(inline).apply(cell.spans)
                _tidy_rich(inline)
                continue
            for child in list(el):
                if _local(child) in ("v", "is"):
                    el.remove(child)
            el.set("t", "inlineStr")
            inline = etree.Element(ns + "is")
            _set_text(etree.SubElement(inline, ns + "t"), _escape(cell.new))
            el.insert(0, inline)

        # 기준 수식을 지운 공유/배열 수식은 나머지 셀도 값으로 남긴다
        if stripped_shared or stripped_arrays:
            for sheet in self.sheets:
                for cell in sheet.cells.values():
                    f = cell.formula
                    if f is None:
                        continue
                    shared = f.get("t") == "shared" and (sheet.index, f.get("si")) in stripped_shared
                    arrayed = any(
                        i == sheet.index and a and a[0] <= cell.row <= a[2] and a[1] <= cell.col <= a[3]
                        for i, a in stripped_arrays
                    )
                    if shared or arrayed:
                        self._remove_formula(cell)
                        self.dirty.add(sheet.part)

    def _remove_formula(self, cell: _Cell) -> None:
        cell.el.remove(cell.formula)
        cell.formula = None
        for attr in ("cm", "vm"):
            cell.el.attrib.pop(attr, None)
        self.formulas_removed = True

    formulas_removed = False

    def _clear_dependent_formulas(self) -> None:
        """치환된 셀을 참조하는 수식의 저장된 결과는 원래 값에서 만든 것이므로 지운다."""
        changed: dict[int, dict[int, list[int]]] = {}

        def mark(sheet: int, row: int, col: int) -> None:
            rows = changed.setdefault(sheet, {}).setdefault(col, [])
            i = bisect_left(rows, row)
            if i == len(rows) or rows[i] != row:
                rows.insert(i, row)

        for cell in self.changed:
            mark(cell.sheet.index, cell.row, cell.col)
        if not changed:
            return

        def touches(sheet: int, area) -> bool:
            r0, c0, r1, c1 = area
            for col, rows in changed.get(sheet, {}).items():
                if c0 <= col <= c1:
                    i = bisect_left(rows, r0)
                    if i < len(rows) and rows[i] <= r1:
                        return True
            return False

        wb = self.root(self.wb_part)
        names = [d.get("name", "") for d in wb.iter(_ns(wb) + "definedName")]
        name_rx = re.compile("|".join(rf"(?<![\w.]){re.escape(n)}(?![\w.(])" for n in names if n)) if names else None

        pending: list[tuple[_Cell, list, bool]] = []
        masters: dict[tuple[int, str], tuple] = {}
        for sheet in self.sheets:
            for cell in sheet.cells.values():
                f = cell.formula
                if f is None:
                    continue
                grow = (0, 0)
                formula = f.text or ""
                if f.get("t") == "shared":
                    key = (sheet.index, f.get("si"))
                    if f.get("ref"):
                        area = parse_area(f.get("ref"))
                        masters[key] = (formula, (area[2] - area[0], area[3] - area[1]) if area else (0, 0))
                    formula, grow = masters.get(key, (formula, grow))
                bare = _LITERAL.sub('""', formula)
                areas = []
                for m in _REF.finditer(bare):
                    prefix = m[1] or m[2]
                    target = self.by_name.get(prefix.replace("''", "'").casefold()) if prefix else sheet
                    area = parse_area(m[3])
                    if target is not None and area:
                        areas.append(
                            (target.index, (area[0], area[1], area[2] + grow[0], area[3] + grow[1]))
                        )
                unknown = "[" in bare or bool(name_rx and name_rx.search(bare)) or "INDIRECT(" in bare.upper()
                pending.append((cell, areas, unknown))

        again = True
        while again:
            again = False
            rest = []
            for cell, areas, unknown in pending:
                if not (unknown or any(touches(s, a) for s, a in areas)):
                    rest.append((cell, areas, unknown))
                    continue
                v = cell.el.find(_ns(cell.el) + "v")
                if v is None or cell.el.get("t") not in ("str",) and len(v.text or "") < 4:
                    continue
                cell.el.remove(v)
                if cell.el.get("t") == "str":
                    del cell.el.attrib["t"]
                self.dirty.add(cell.sheet.part)
                self.recalc = True
                cell.new = ""
                mark(cell.sheet.index, cell.row, cell.col)
                again = True
            pending = rest

    def _sync_table_headers(self) -> None:
        """표(ListObject)의 열 이름은 머리글 셀과 같고 서로 달라야 엑셀이 연다."""
        for sheet in self.sheets:
            for kind, part, external, _ in self.rels(sheet.part).values():
                if kind != "table" or external or part not in self.data:
                    continue
                table = self.root(part)
                area = parse_area(table.get("ref", ""))
                if not area or table.get("headerRowCount") == "0":
                    continue
                columns = list(table.iter(_ns(table) + "tableColumn"))
                taken: set[str] = set()
                for offset, column in enumerate(columns):
                    cell = sheet.cells.get((area[0], area[1] + offset))
                    name = column.get("name", "")
                    if cell is not None and cell.new is not None:
                        name = cell.new
                    else:
                        name = self.scrub(name)
                    base, n = name, 2
                    while name.casefold() in taken:
                        name = f"{base}{n}"
                        n += 1
                    taken.add(name.casefold())
                    if name != column.get("name"):
                        column.set("name", name)
                        self.dirty.add(part)
                    if cell is not None and name != (cell.new if cell.new is not None else cell.text):
                        self._force_text(cell, name)

    def _force_text(self, cell: _Cell, text: str) -> None:
        el, ns = cell.el, _ns(cell.el)
        for child in list(el):
            if _local(child) in ("v", "is", "f"):
                el.remove(child)
        el.set("t", "inlineStr")
        inline = etree.SubElement(el, ns + "is")
        _set_text(etree.SubElement(inline, ns + "t"), _escape(text))
        cell.new, cell.kind, cell.formula = text, "inline", None
        self.dirty.add(cell.sheet.part)

    # ---- 차트
    def _ref_cells(self, formula: str):
        """'시트'!$B$4:$B$8 → 셀 목록(순서대로). 해석할 수 없으면 None."""
        m = re.fullmatch(r"(?:'((?:[^']|'')+)'|([^'!(),\[\]]+))!([$A-Z0-9:]+)", (formula or "").strip())
        if not m:
            return None
        sheet = self.by_name.get((m[1] or m[2]).replace("''", "'").casefold())
        area = parse_area(m[3])
        if sheet is None or not area:
            return None
        r0, c0, r1, c1 = area
        if (r1 - r0 + 1) * (c1 - c0 + 1) > 100000 or (r0 != r1 and c0 != c1):
            return None
        return [sheet.cells.get((r, c)) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)]

    def _scrub_charts(self) -> None:
        for part in self.parts(r"xl/(charts|diagrams)/[^/]+\.xml"):
            root = self.root(part)
            handled = set()
            for cache in [e for e in root.iter() if _local(e).endswith("Cache")]:
                ref = cache.getparent()
                f = next((e for e in ref if _local(e) == "f"), None)
                cells = self._ref_cells(f.text) if f is not None else None
                points = [e for e in cache.iter() if _local(e) == "pt"]
                handled.update(points)
                multi = _local(cache).startswith("multiLvl")
                if cells is None or multi:
                    # 셀과 맞춰 볼 수 없는 캐시: 바뀔 내용이 있거나 확인이 불가능하면 지운다(엑셀이 다시 만든다)
                    if f is not None and (
                        any(self.scrub(v.text or "") != (v.text or "") for p in points for v in p)
                        or self.changed
                    ):
                        ref.remove(cache)
                        self.dirty.add(part)
                    else:
                        handled.difference_update(points)
                    continue
                numeric = _local(cache) == "numCache"
                existing = {}
                for p in points:
                    existing[int(p.get("idx", "0"))] = p
                for idx, cell in enumerate(cells):
                    point = existing.pop(idx, None)
                    value = None if cell is None else (cell.new if cell.new is not None else cell.text)
                    if cell is not None and cell.new is None and cell.kind == "num":
                        continue  # 바뀌지 않은 숫자 셀은 원래 캐시 유지
                    if point is None:
                        continue
                    v = next((e for e in point if _local(e) == "v"), None)
                    if v is None:
                        continue
                    if not value or numeric:
                        if numeric and cell is not None and cell.new is None:
                            continue
                        cache.remove(point) if point.getparent() is cache else point.getparent().remove(point)
                        self.dirty.add(part)
                    elif v.text != value:
                        v.text = value
                        self.dirty.add(part)
                for point in existing.values():
                    point.getparent().remove(point)
                    self.dirty.add(part)
            # 참조 없는 글(계열 이름, 리터럴, chartEx 값)
            for el in root.iter():
                local = _local(el)
                if local == "v" and el.getparent() is not None and el.getparent() not in handled:
                    holder = el.getparent()
                    if _local(holder) not in ("tx", "pt") or not el.text:
                        continue
                elif not (local == "pt" and el not in handled and el.text and not len(el)):
                    continue
                new = self.scrub(el.text)
                if new != el.text:
                    el.text = new
                    self.dirty.add(part)

    # ---- 피벗 / 외부 참조
    def _scrub_pivots(self) -> None:
        caches = self.parts(r"xl/pivotCache/[^/]+\.xml")
        if not caches:
            return
        numbers = {k for k in self.value_map if k.isdigit()}

        def sensitive(part: str) -> bool:
            for el in self.root(part).iter():
                v = el.get("v")
                if v is None:
                    continue
                if _local(el) == "s" and self.scrub(v) != v:
                    return True
                if _local(el) == "n" and v.removesuffix(".0") in numbers:
                    return True
            return False

        if not any(sensitive(p) for p in caches):
            return
        self.remove_parts(
            self.parts(r"xl/(pivotCache|pivotTables|slicers|slicerCaches|timelines|timelineCaches)/[^/]+\.xml")
        )
        self.warnings.append(
            "피벗 테이블(슬라이서 포함)에 원래 값이 저장되어 있어 일반 셀 값으로 바꿨습니다."
        )

    def _scrub_external_links(self) -> None:
        for part in self.parts(r"xl/externalLinks/[^/]+\.xml"):
            root = self.root(part)
            removed = False
            for el in [e for e in root.iter() if _local(e) == "sheetDataSet"]:
                el.getparent().remove(el)
                self.dirty.add(part)
                removed = True
            if removed:
                self.warnings.append("다른 통합 문서를 참조하며 저장해 둔 값(캐시)은 지웠습니다.")
            for kind, target, external, el in self.rels(part).values():
                if external:
                    decoded = unquote(target)
                    new = self.scrub(decoded)
                    if new != decoded:
                        el.set("Target", quote(new, safe=":/\\@?&=#%*.,;+-_~!$'()"))
                        self.dirty.add(self.rels_name(part))

    # ---- 시트 이름 변경 반영
    def _rename_references(self) -> None:
        renames = {s.name.casefold(): s.new_name for s in self.sheets if s.new_name != s.name}
        if not renames:
            return

        def sub(text: str) -> str:
            def repl(m):
                old = (m[1].replace("''", "'") if m[1] else m[2]).casefold()
                if old not in renames:
                    return m[0]
                return "'" + renames[old].replace("'", "''") + "'!"

            return _SHEET_PREFIX.sub(repl, text)

        for part in self.parts(r"xl/.*\.xml"):
            if "sharedStrings" in part or "styles" in part or "theme" in part:
                continue
            for el in self.root(part).iter(tag=etree.Element):
                if _local(el) in ("f", "definedName", "formula", "formula1", "formula2") and el.text:
                    new = sub(el.text)
                    if new != el.text:
                        el.text = new
                        self.dirty.add(part)
                for attr in ("location", "sheet"):
                    value = el.get(attr)
                    if not value:
                        continue
                    if attr == "sheet" and value.casefold() in renames:
                        new = renames[value.casefold()]
                    else:
                        new = sub(value)
                    if new != value:
                        el.set(attr, new)
                        self.dirty.add(part)
        if "docProps/app.xml" in self.data:
            for el in self.root("docProps/app.xml").iter():
                if _local(el) == "lpstr" and (el.text or "").casefold() in renames:
                    el.text = renames[el.text.casefold()]
                    self.dirty.add("docProps/app.xml")

    # ---- 속성·흔적
    def _scrub_metadata(self) -> None:
        # 미리보기 그림은 원래 내용이 보이므로 항상 제거
        drop = self.parts(r"docProps/thumbnail\.[a-z]+") + self.parts(r"xl/revisions/.+")
        if self.parts(r"xl/revisions/.+"):
            self.warnings.append("변경 내용 추적 기록은 삭제했습니다.")
        if self.formulas_removed:
            drop += self.parts(r"xl/calcChain\.xml")
        if self.settings.clear_metadata:
            drop += self.parts(r"docProps/custom\.xml")
            self._clear_properties()
        if drop:
            self.remove_parts(drop)
        if "docProps/app.xml" in self.data:
            for el in self.root("docProps/app.xml").iter():
                if _local(el) == "lpstr" and el.text:
                    new = self.scrub(el.text)
                    if new != el.text and el.text.casefold() not in self.by_name:
                        el.text = new
                        self.dirty.add("docProps/app.xml")

    def _clear_properties(self) -> None:
        for part, names in (
            ("docProps/core.xml", ("creator", "lastModifiedBy")),
            ("docProps/app.xml", ("Company", "Manager", "HyperlinkBase")),
        ):
            if part not in self.data:
                continue
            for el in self.root(part):
                if _local(el) in names and el.text:
                    el.text = None
                    self.dirty.add(part)
        for part in self.parts(r"xl/persons/[^/]+\.xml"):
            for el in self.root(part).iter():
                if _local(el) == "person":
                    for attr in ("displayName", "userId"):
                        if el.get(attr):
                            el.set(attr, "")
                            self.dirty.add(part)
        wb = self.root(self.wb_part)
        for el in list(wb.iter()):
            local = _local(el)
            if local == "absPath":  # 저장 폴더 경로(사용자 이름이 들어가기 쉽다)
                node = el
                while node.getparent() is not None and node.getparent() is not wb:
                    node = node.getparent()
                wb.remove(node)
                self.dirty.add(self.wb_part)
            elif local == "fileSharing" and el.get("userName"):
                el.set("userName", " ")
                self.dirty.add(self.wb_part)

    def _full_calc_on_load(self) -> None:
        wb = self.root(self.wb_part)
        ns = _ns(wb)
        calc = wb.find(ns + "calcPr")
        if calc is None:
            calc = etree.Element(ns + "calcPr")
            anchor = wb.find(ns + "definedNames")
            if anchor is None:
                anchor = wb.find(ns + "sheets")
            anchor.addnext(calc)
        calc.set("fullCalcOnLoad", "1")
        self.dirty.add(self.wb_part)

    def remove_parts(self, parts: list[str]) -> None:
        """파트를 지우고 관계·콘텐츠 형식·참조 요소까지 정리한다."""
        gone = {p for p in parts if p in self.data}
        if not gone:
            return
        rel_parts = [n for n in self.data if n.endswith(".rels")]
        for rel_part in rel_parts:
            source = posixpath.join(
                posixpath.dirname(posixpath.dirname(rel_part)), posixpath.basename(rel_part)[:-5]
            )
            if source in gone:
                continue
            dead = []
            for rid, (_, target, external, el) in self.rels(source).items():
                if not external and target in gone:
                    el.getparent().remove(el)
                    dead.append(rid)
                    self.dirty.add(rel_part)
            if not dead or source not in self.data:
                continue
            root = self.root(source)
            for el in list(root.iter(tag=etree.Element)):
                if not any(r in dead for r in _rid(el)):
                    continue
                node = el
                while node.getparent() is not None and _local(node) != "ext":
                    node = node.getparent()
                if node.getparent() is None:
                    node = el
                parent = node.getparent()
                if parent is None:
                    continue
                parent.remove(node)
                while parent is not root and not len(parent) and _local(parent) in (
                    "pivotCaches", "tableParts", "extLst"
                ):
                    parent.getparent().remove(parent)
                    parent = parent.getparent() if parent.getparent() is not None else root
                if _local(parent) == "tableParts":
                    parent.set("count", str(len(parent)))
                self.dirty.add(source)
        types = "[Content_Types].xml"
        for el in list(self.root(types)):
            if _local(el) == "Override" and el.get("PartName", "").lstrip("/") in gone:
                el.getparent().remove(el)
                self.dirty.add(types)
        for part in gone:
            for name in (part, self.rels_name(part)):
                self.data.pop(name, None)
                self.roots.pop(name, None)
                self.dirty.discard(name)

    # ---- 저장
    def leftovers(self, data: bytes) -> list[str]:
        """바꾼 값이 남아 있는 파트 이름(안전 확인).

        시트와 공유 문자열은 셀 단위로 직접 고치므로, 그 밖의 파트(사용자 XML, 매크로 등)만 본다.
        """
        originals = self.originals
        if not originals:
            return []
        rx = re.compile("|".join(map(re.escape, sorted(originals, key=len, reverse=True))))
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return [
                name for name in z.namelist()
                if not re.match(r"xl/(worksheets/[^/]+\.xml|sharedStrings\.xml)", name)
                and rx.search(html.unescape(z.read(name).decode("utf-8", "ignore")))
            ]

    def serialize(self) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as out:
            for name, info in self.infos.items():
                if name not in self.data:
                    continue
                data = self.data[name]
                if name in self.dirty:
                    data = etree.tostring(
                        self.roots[name], xml_declaration=True, encoding="UTF-8", standalone=True
                    )
                new = zipfile.ZipInfo(name, info.date_time)
                new.compress_type = info.compress_type
                new.external_attr = info.external_attr
                out.writestr(new, data)
        return buffer.getvalue()


# ---------------------------------------------------------------- 처리기

class XlsxHandler(Handler):
    extensions = (".xlsx", ".xlsm")

    def __init__(self, path, settings, progress=None):
        super().__init__(path, settings, progress)
        self._units: list[TextUnit] | None = None

    def _warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)

    def _open(self) -> _Book:
        book = _Book(self.path, self.settings)
        try:
            book.collect(self.report_progress)
        except HandlerError:
            raise
        except (ValueError, IndexError, KeyError, AttributeError, TypeError) as e:
            raise HandlerError("엑셀 파일 구조를 해석할 수 없습니다(손상되었을 수 있음).") from e
        return book

    def extract(self) -> list[TextUnit]:
        if self._units is None:
            book = self._open()
            self._units = [s.unit for s in book.slots]
            if any(n.lower().endswith("vbaproject.bin") for n in book.data):
                self._warn("매크로(VBA) 코드 안의 글자는 검사하지 않습니다.")
            if book.parts(r"xl/media/.+"):
                self._warn("그림 속 글자와 사진은 처리하지 않습니다.")
            if book.parts(r"xl/embeddings/.+"):
                self._warn("삽입된 개체(다른 문서)의 내용은 처리하지 않습니다. 직접 확인하세요.")
            if book.parts(r"customXml/item\d+\.xml"):
                self._warn("문서에 포함된 사용자 XML 데이터는 검사하지 않습니다.")
            for w in book.warnings:
                self._warn(w)
            self.report_progress("읽기 완료", 1.0)
        return self._units

    def write(self, replacer, out_path: str) -> WriteReport:
        units = self.extract()
        if os.path.exists(out_path) and os.path.samefile(out_path, self.path):
            raise HandlerError("원본 파일에는 저장할 수 없습니다.")
        book = self._open()
        if [s.unit.text for s in book.slots] != [u.text for u in units]:
            raise HandlerError("검사한 뒤에 원본 파일이 바뀌었습니다. 다시 검사해 주세요.")
        book.apply(replacer)
        for w in book.warnings:
            self._warn(w)
        data = book.serialize()
        left = book.leftovers(data)
        if left:
            self._warn(f"바꾼 값이 파일 내부에 남아 있을 수 있습니다. 직접 확인하세요: {', '.join(left[:5])}")
        temp = out_path + ".tmp"
        try:
            os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
            with open(temp, "wb") as f:
                f.write(data)
            os.replace(temp, out_path)
        except OSError as e:
            if os.path.exists(temp):
                os.remove(temp)
            raise HandlerError(f"결과 파일을 저장할 수 없습니다(열려 있는지 확인하세요): {e}") from e
        self.report_progress("저장 완료", 1.0)
        return WriteReport(out_path, book.counts, list(self.warnings))
