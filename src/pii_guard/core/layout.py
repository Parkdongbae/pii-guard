"""표와 좌표(bbox) 문맥: 어떤 칸의 오른쪽·아래쪽에 무엇이 있는지."""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator

from .types import TextUnit

_SQUASH = re.compile(r"[\s\u200b]+")


def squash(text: str) -> str:
    return _SQUASH.sub("", text)


class _Table:
    def __init__(self) -> None:
        self.cells: dict[tuple[int, int], list[TextUnit]] = {}
        self.row_cols: dict[int, list[int]] = {}
        self.col_rows: dict[int, list[int]] = {}

    def finish(self) -> None:
        for r, c in sorted(self.cells):
            self.row_cols.setdefault(r, []).append(c)
            self.col_rows.setdefault(c, []).append(r)
        # 정렬된 (r, c) 순서로 넣었으므로 두 목록 모두 오름차순이다.


class TableCell:
    """빈 칸은 없는 것으로 친다(병합·누락 칸을 건너뛰기 위해)."""

    def __init__(self, table: _Table, row: int, col: int):
        self._t, self.row, self.col = table, row, col
        self.units = table.cells[row, col]
        self.text = "\n".join(u.text for u in self.units)

    def right(self) -> Iterator["TableCell"]:
        cols = self._t.row_cols[self.row]
        for c in cols[bisect_right(cols, self.col):]:
            yield TableCell(self._t, self.row, c)

    def below(self, col: int | None = None) -> Iterator["TableCell"]:
        col = self.col if col is None else col
        rows = self._t.col_rows.get(col, [])
        for r in rows[bisect_right(rows, self.row):]:
            yield TableCell(self._t, r, col)

    def next_col(self) -> int | None:
        cols = self._t.row_cols[self.row]
        i = bisect_right(cols, self.col)
        return cols[i] if i < len(cols) else None


def header_columns(cell) -> list[int | None]:
    """머리글이 차지하는 열들. 같은 줄의 다음 머리글 직전까지(병합으로 비어 있는 열 포함)."""
    if not isinstance(cell, TableCell):
        return [None]
    nxt = cell.next_col()
    last = cell.col if nxt is None else min(nxt - 1, cell.col + 5)
    return list(range(cell.col, last + 1))


class BoxCell:
    """좌표만 있는 unit (PDF 한 줄, OCR 한 줄)."""

    def __init__(self, unit: TextUnit, page: "_Page"):
        self.units = [unit]
        self.text = unit.text
        self.box = unit.bbox
        self._page = page

    def right(self) -> Iterator["BoxCell"]:
        x0, y0, x1, y1 = self.box
        h = max(y1 - y0, 1e-6)
        hits = []
        for u in self._page.near(y0, y1):
            ux0, uy0, ux1, uy1 = u.bbox
            overlap = min(y1, uy1) - max(y0, uy0)
            if ux0 >= x1 - 0.3 * h and overlap >= 0.5 * min(h, uy1 - uy0) and ux1 > x1:
                hits.append((ux0, u.uid, u))
        edge = x1
        for ux0, _, u in sorted(hits):
            if ux0 - edge > 15 * h:  # 너무 먼 칸은 관계없는 글
                return
            edge = u.bbox[2]
            yield BoxCell(u, self._page)

    def below(self, col: int | None = None) -> Iterator["BoxCell"]:
        x0, y0, x1, y1 = self.box
        h = max(y1 - y0, 1e-6)
        prev = y1
        for u in self._page.after(y0 + 0.5 * h):
            ux0, uy0, ux1, uy1 = u.bbox
            overlap = min(x1, ux1) - max(x0, ux0)
            if uy0 < y1 - 0.3 * h or overlap < 0.3 * min(x1 - x0, ux1 - ux0):
                continue
            if uy0 - prev > 4 * h:
                return
            prev = max(prev, uy1)
            yield BoxCell(u, self._page)


class _Page:
    def __init__(self, units: list[TextUnit]):
        self.units = sorted(units, key=lambda u: (u.bbox[1], u.bbox[0]))
        self.tops = [u.bbox[1] for u in self.units]
        self.max_h = max(u.bbox[3] - u.bbox[1] for u in units)

    def near(self, y0: float, y1: float) -> list[TextUnit]:
        return self.units[bisect_left(self.tops, y0 - self.max_h) : bisect_right(self.tops, y1)]

    def after(self, y: float) -> Iterator[TextUnit]:
        for i in range(bisect_left(self.tops, y), len(self.units)):
            yield self.units[i]


class Layout:
    def __init__(self, units: Iterable[TextUnit]):
        self.units = list(units)
        self._tables: dict[int, _Table] = {}
        boxes: dict[int | None, list[TextUnit]] = {}
        for u in self.units:
            if not u.text.strip():
                continue
            if u.table is not None:
                tid, row, col = u.table
                self._tables.setdefault(tid, _Table()).cells.setdefault((row, col), []).append(u)
            elif u.bbox is not None:
                boxes.setdefault(u.page, []).append(u)
        for t in self._tables.values():
            t.finish()
        self._pages = {p: _Page(us) for p, us in boxes.items()}

    def cells(self) -> Iterator[TableCell | BoxCell]:
        for t in self._tables.values():
            for row, col in t.cells:
                yield TableCell(t, row, col)
        for p in self._pages.values():
            for u in p.units:
                yield BoxCell(u, p)
