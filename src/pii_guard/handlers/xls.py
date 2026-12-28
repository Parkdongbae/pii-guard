"""xls(BIFF) 처리기 (설계 5.3): 값·병합·열 너비 등만 옮겨 새 xlsx 로 저장한다."""
from __future__ import annotations

import os
import re

import openpyxl
import xlrd
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font

from pii_guard.core.segments import apply_spans_to_segments, clean_spans
from pii_guard.core.types import TextUnit

from .base import Handler, HandlerError, WriteReport
from .xlsx import XlsxHandler, col_letters, is_date_format, number_text

LOST_WARNING = (
    "구형 엑셀(xls)은 xlsx로 바꿔 저장합니다. 값·병합·열 너비·글꼴 굵기 정도만 옮겨지며, "
    "테두리·색·수식·차트·도형·그림·머리글/바닥글은 유지되지 않습니다."
)
_H_ALIGN = {1: "left", 2: "center", 3: "right"}


class XlsHandler(Handler):
    extensions = (".xls",)

    def __init__(self, path, settings, progress=None):
        super().__init__(path, settings, progress)
        self._units: list[TextUnit] | None = None
        self._slots: list[tuple] = []  # unit 과 같은 순서의 (종류, 시트, 행, 열)
        self._book = None
        self._delegate: XlsxHandler | None = None

    def _load(self):
        try:
            with open(self.path, "rb") as f:
                head = f.read(4096)
        except OSError as e:
            raise HandlerError(f"파일을 읽을 수 없습니다: {e}") from e
        if head.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"<"):
            raise HandlerError("이 파일은 엑셀 형식이 아닌 웹 문서(HTML/XML)입니다. 엑셀에서 xlsx로 다시 저장해 주세요.")
        try:
            return xlrd.open_workbook(self.path, formatting_info=True)
        except xlrd.XLRDError as e:
            if "encrypt" in str(e).lower():
                raise HandlerError("암호가 걸린 문서입니다. 암호를 해제하고 다시 저장해 주세요.") from e
            raise HandlerError("손상되었거나 지원하지 않는 엑셀 파일입니다.") from e
        except Exception as e:  # xlrd 는 손상 파일에서 다양한 예외를 낸다
            raise HandlerError("손상되었거나 지원하지 않는 엑셀 파일입니다.") from e

    def extract(self) -> list[TextUnit]:
        if self._units is not None:
            return self._units
        with open(self.path, "rb") as f:
            is_zip = f.read(2) == b"PK"
        if is_zip:  # 확장자만 xls 인 xlsx
            self._delegate = XlsxHandler(self.path, self.settings, self.progress)
            self._units = self._delegate.extract()
            self.warnings = self._delegate.warnings
            return self._units

        book = self._book = self._load()
        units: list[TextUnit] = []
        slots: list[tuple] = []
        min_digits = min(4, self.settings.student_id_range[0])

        def add(text, location, table, slot):
            if text and text.strip():
                units.append(TextUnit(len(units), text, location, table))
                slots.append(slot)

        for si, sheet in enumerate(book.sheets()):
            self.report_progress(f"시트 읽는 중: {sheet.name}", si / max(book.nsheets, 1))
            add(sheet.name, f"{sheet.name} (시트 이름)", None, ("sheet", si, 0, 0))
            merged = {}
            for r0, r1, c0, c1 in sheet.merged_cells:
                for r in range(r0, r1):
                    for c in range(c0, c1):
                        merged[r, c] = (r0, c0)
            for r in range(sheet.nrows):
                for c in range(sheet.row_len(r)):
                    text = self._cell_text(book, sheet, r, c, min_digits)
                    top, left = merged.get((r, c), (r, c))
                    add(text, f"{sheet.name}!{col_letters(c + 1)}{r + 1}", (si, top + 1, left + 1), ("cell", si, r, c))
            for (r, c), note in sorted(sheet.cell_note_map.items()):
                text = note.text
                if self.settings.clear_metadata and note.author and text.startswith(note.author + ":"):
                    text = text[len(note.author) + 1 :].lstrip("\n")
                add(text, f"{sheet.name}!{col_letters(c + 1)}{r + 1} 메모", None, ("note", si, r, c))
        self._units, self._slots = units, slots
        self.warnings.append(LOST_WARNING)
        self.report_progress("읽기 완료", 1.0)
        return units

    @staticmethod
    def _format_code(book, sheet, r, c) -> tuple[int, str | None]:
        xf = book.xf_list[sheet.cell_xf_index(r, c)]
        fmt = book.format_map.get(xf.format_key)
        key = xf.format_key
        # 0~163 은 기본 서식: 코드 문자열 대신 번호로 판정
        return key, fmt.format_str if fmt is not None and key >= 164 else None

    def _cell_text(self, book, sheet, r, c, min_digits) -> str:
        kind, value = sheet.cell_type(r, c), sheet.cell_value(r, c)
        if kind == xlrd.XL_CELL_TEXT:
            return value
        if kind == xlrd.XL_CELL_NUMBER:
            fmt_id, code = self._format_code(book, sheet, r, c)
            if not is_date_format(fmt_id, code):
                return number_text(repr(value), code, min_digits) or ""
        return ""

    def write(self, replacer, out_path: str) -> WriteReport:
        units = self.extract()
        if self._delegate is not None:
            return self._delegate.write(replacer, out_path)
        if os.path.exists(out_path) and os.path.samefile(out_path, self.path):
            raise HandlerError("원본 파일에는 저장할 수 없습니다.")

        counts: dict[str, int] = {}
        changed: dict[tuple, str] = {}
        for unit, slot in zip(units, self._slots):
            spans = clean_spans(replacer.spans(unit), len(unit.text))
            spans = [s for s in spans if s.new != unit.text[s.start : s.end]]
            if spans:
                changed[slot] = apply_spans_to_segments([unit.text], spans)[0]
                for s in spans:
                    counts[s.kind] = counts.get(s.kind, 0) + 1

        out = self._build(changed, {slot: u.text for u, slot in zip(units, self._slots)})
        temp = out_path + ".tmp"
        try:
            os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
            out.save(temp)
            os.replace(temp, out_path)
        except OSError as e:
            if os.path.exists(temp):
                os.remove(temp)
            raise HandlerError(f"결과 파일을 저장할 수 없습니다(열려 있는지 확인하세요): {e}") from e
        self.report_progress("저장 완료", 1.0)
        return WriteReport(out_path, counts, list(self.warnings))

    def _build(self, changed: dict, texts: dict):
        book = self._book
        out = openpyxl.Workbook()
        out.remove(out.active)
        out.properties.creator = ""
        titles: set[str] = set()
        for si, sheet in enumerate(book.sheets()):
            title = changed.get(("sheet", si, 0, 0), sheet.name)
            title = re.sub(r"[\\/?*\[\]:]", "○", title)[:31] or "Sheet"
            base, n = title, 2
            while title.casefold() in titles:
                title = f"{base[:27]}({n})"
                n += 1
            titles.add(title.casefold())
            ws = out.create_sheet(title)
            ws.sheet_state = {1: "hidden", 2: "veryHidden"}.get(sheet.visibility, "visible")

            for r in range(sheet.nrows):
                for c in range(sheet.row_len(r)):
                    self._copy_cell(book, sheet, ws, r, c, changed.get(("cell", si, r, c)))
            for r0, r1, c0, c1 in sheet.merged_cells:
                ws.merge_cells(start_row=r0 + 1, end_row=r1, start_column=c0 + 1, end_column=c1)
            for c, info in sheet.colinfo_map.items():
                if c < 16384:
                    dim = ws.column_dimensions[col_letters(c + 1)]
                    dim.width = info.width / 256
                    dim.hidden = bool(info.hidden)
            for r, info in sheet.rowinfo_map.items():
                if info.has_default_height and not info.hidden:
                    continue
                dim = ws.row_dimensions[r + 1]
                dim.height = info.height / 20
                dim.hidden = bool(info.hidden)
            for (r, c) in sheet.cell_note_map:
                slot = ("note", si, r, c)
                text = changed.get(slot, texts.get(slot))
                if text:
                    ws.cell(r + 1, c + 1).comment = Comment(ILLEGAL_CHARACTERS_RE.sub("", text), "")
        if not any(ws.sheet_state == "visible" for ws in out.worksheets):
            out.worksheets[0].sheet_state = "visible"
        return out

    def _copy_cell(self, book, sheet, ws, r, c, new) -> None:
        kind, value = sheet.cell_type(r, c), sheet.cell_value(r, c)
        xf = book.xf_list[sheet.cell_xf_index(r, c)]
        font = book.font_list[xf.font_index]
        bold = font.weight >= 600
        size = font.height / 20
        align = _H_ALIGN.get(xf.alignment.hor_align)
        wrap = bool(xf.alignment.text_wrapped)
        if kind in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
            return
        cell = ws.cell(r + 1, c + 1)
        if new is not None:
            self._put_text(cell, new)
        elif kind == xlrd.XL_CELL_TEXT:
            self._put_text(cell, value)
        elif kind == xlrd.XL_CELL_BOOLEAN:
            cell.value = bool(value)
        elif kind == xlrd.XL_CELL_ERROR:
            self._put_text(cell, xlrd.error_text_from_code.get(value, "#N/A"))
        else:
            number = int(value) if float(value).is_integer() else value
            cell.value = number
            fmt = book.format_map.get(xf.format_key)
            if fmt is not None and fmt.format_str != "General":
                cell.number_format = fmt.format_str
        if bold or size != 11:
            cell.font = Font(name=font.name, size=size, bold=bold)
        if align or wrap:
            cell.alignment = Alignment(horizontal=align, wrap_text=wrap, vertical="center")

    @staticmethod
    def _put_text(cell, text: str) -> None:
        cell.value = ILLEGAL_CHARACTERS_RE.sub("", text)
        cell.data_type = "s"  # '=' 로 시작해도 수식이 되지 않게
