"""PDF 처리기 (설계 5.6).

쪽마다 두 방식 중 하나로 처리한다.

* 텍스트 모드: 글자 자체를 내용 스트림에서 지우고(redaction) 같은 자리에 새 글자를 쓴다.
* 이미지 모드: 글자를 OCR 로 읽고, 치환할 것이 있는 쪽은 가린 이미지 한 장으로 바꾼다.
  글자 층이 보이지 않게 깔린 '검색 가능한 스캔'도 그림 속 글자까지 지워야 하므로 이쪽이다.

좌표는 모두 '보이는 방향'의 쪽 좌표(pt, 회전 적용 후)이고, 글자를 지우고 쓸 때만 회전 전 좌표를 쓴다.
"""
from __future__ import annotations

import io
import os
import re
import unicodedata
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING
from urllib.parse import unquote

import pymupdf

from pii_guard.core import patterns
from pii_guard.core.masking import compile_custom_rules
from pii_guard.core.types import Span, TextUnit

from .base import Handler, HandlerError, WriteReport

if TYPE_CHECKING:
    from pii_guard.core.engine import Replacer

Box = tuple[float, float, float, float]

MIN_TEXT_CHARS = 20            # 이보다 글자가 적고 그림이 있으면 스캔한 쪽으로 본다
MAX_PIXELS = 40_000_000        # 큰 도면이 메모리를 다 쓰지 않도록
JPEG_QUALITY = 85
OVERLAY_FONT = r"C:\Windows\Fonts\malgun.ttf"
JOIN_REACH = 40                # 줄바꿈에 걸친 값을 찾을 때 앞뒤 줄에서 보는 글자 수

OCR_WARNING = "스캔 문서는 글자 인식(OCR) 결과에 의존하므로 반드시 결과를 눈으로 확인하세요. 인식하지 못한 개인정보는 그대로 남습니다. 손글씨·서명·도장은 처리하지 않습니다."

_TEXT_FLAGS = (
    pymupdf.TEXT_PRESERVE_WHITESPACE
    | pymupdf.TEXT_CID_FOR_UNKNOWN_UNICODE
    | pymupdf.TEXT_IGNORE_ACTUALTEXT
    | pymupdf.TEXT_INHIBIT_SPACES           # 자간이 넓은 글이 글자마다 끊기지 않게, 띄어쓰기는 직접 판단한다
)
_FORMAT_KINDS = ("rrn", "phone", "email", "student_no")


@dataclass
class _Char:
    c: str
    box: Box                                  # 보이는 방향 좌표
    raw: Box | None = None                    # 회전 전 좌표 (텍스트 층 글자만)
    origin: tuple[float, float] | None = None
    size: float = 0.0
    color: int = 0
    dir: tuple[float, float] = (1.0, 0.0)     # 회전 전 좌표에서의 글줄 방향
    hidden: bool = False                      # 화면에 보이지 않는 글자 (OCR 이 깔아 둔 층)


@dataclass
class _Line:
    chars: list[_Char]
    em: float
    ocr: bool = False
    horizontal: bool = True

    @property
    def text(self) -> str:
        return "".join(c.c for c in self.chars)

    @property
    def box(self) -> Box:
        return _union(c.box for c in self.chars)


@dataclass
class _PageInfo:
    raster: bool = False                      # 치환이 있으면 이미지로 바꿀 쪽
    lines: list[_Line] = field(default_factory=list)
    h_rules: list[Box] = field(default_factory=list)


@dataclass
class _Edit:
    chars: list[_Char]
    new: str
    span: Span


class PdfHandler(Handler):
    extensions = (".pdf",)

    def __init__(self, path, settings, progress=None):
        super().__init__(path, settings, progress)
        self._data: bytes | None = None
        self._units: list[TextUnit] | None = None
        self._pages: list[_PageInfo] = []
        self._line_units: list[tuple[int, _Line, TextUnit]] = []
        self._toc_units: list[tuple[int, TextUnit]] = []

    # ------------------------------------------------------------------ 열기

    def _load(self) -> bytes:
        """원본을 읽는다. 양식·메모는 겉모습 그대로 본문으로 합쳐 본문과 같은 방법으로 지워지게 한다."""
        if self._data is not None:
            return self._data
        try:
            with open(self.path, "rb") as f:
                data = f.read()
        except OSError as e:
            raise HandlerError(f"PDF 파일을 열 수 없습니다: {e.strerror or e}") from e
        with self._open(data) as doc:
            if doc.needs_pass:
                raise HandlerError("암호가 걸린 PDF입니다. 암호를 해제한 뒤 다시 시도하세요.")
            if doc.page_count == 0:
                raise HandlerError("쪽이 없는 PDF입니다.")
            if doc.embfile_count():
                self._warn("PDF에 첨부된 파일은 검사하지 않으므로 결과 파일에서 제거합니다.")
            try:
                if any(_has_annots(doc, page) for page in doc):
                    doc.bake()
                    data = doc.tobytes(garbage=3, encryption=pymupdf.PDF_ENCRYPT_KEEP)
                    self._warn("PDF의 메모와 입력 양식은 본문에 합쳐져 결과 파일에서는 편집할 수 없습니다. "
                               "접혀 있는 메모의 내용은 제거됩니다.")
            except Exception as e:
                raise HandlerError("손상된 PDF라서 처리할 수 없습니다.") from e
        self._data = data
        return data

    @staticmethod
    def _open(data: bytes) -> pymupdf.Document:
        try:
            return pymupdf.open(stream=data, filetype="pdf")
        except Exception as e:
            raise HandlerError("손상되었거나 PDF 형식이 아닌 파일입니다.") from e

    def _warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)

    # ------------------------------------------------------------------ 추출

    def extract(self) -> list[TextUnit]:
        if self._units is not None:
            return self._units
        pages: list[_PageInfo] = []
        unread: list[int] = []
        with self._open(self._load()) as doc:
            total = doc.page_count
            for pno in range(total):
                self.report_progress(f"{pno + 1}/{total}쪽 읽는 중", pno / total)
                try:
                    pages.append(self._read_page(doc[pno], unread))
                except HandlerError:
                    raise
                except Exception as e:
                    raise HandlerError(f"{pno + 1}쪽을 읽을 수 없습니다. 손상된 PDF일 수 있습니다.") from e
            toc = doc.get_toc(simple=True)
            links = [(p.number, uri) for p in doc for uri in _link_texts(p)]
        if any(line.ocr for p in pages for line in p.lines):
            self._warn(OCR_WARNING)
        if unread:
            self._warn(f"글자 정보가 없는 스캔 쪽을 읽지 못해 검사하지 않았습니다: {_page_list(unread)}")

        units: list[TextUnit] = []

        def add(text: str, location: str, page=None, box=None) -> TextUnit:
            units.append(TextUnit(len(units), text, location, bbox=box, page=page))
            return units[-1]

        self._line_units, self._toc_units = [], []
        for pno, info in enumerate(pages):
            where = f"{pno + 1}쪽"
            for line in info.lines:
                self._line_units.append((pno, line, add(line.text, where, pno, line.box)))
            # 두 줄에 걸친 번호·주소도 후보에 오르도록 값만 따로 알려 준다
            for tail, head in _wraps(info):
                for a, b in self._wrapped_values(tail, head):
                    add((tail.text + head.text)[a:b], where + " (줄바꿈)")
        for i, (_, title, *_rest) in enumerate(toc):
            self._toc_units.append((i, add(title, "책갈피")))
        seen = "\n".join(u.text for u in units)
        for pno, text in links:
            if text not in seen:
                add(text, f"{pno + 1}쪽 링크")
                seen += "\n" + text
        self._pages, self._units = pages, units
        self.report_progress("읽기 완료", 1.0)
        return units

    def _wrapped_values(self, tail: _Line, head: _Line) -> list[tuple[int, int]]:
        kinds = {k for k in _FORMAT_KINDS if getattr(self.settings, f"enable_{k}")}
        rules = compile_custom_rules(self.settings) if self.settings.enable_custom else []
        if rules:
            kinds.add("custom")
        return [(f.start, f.end) for f in _crossing(
            tail.text, head.text, lambda t: patterns.find_by_format(t, self.settings, kinds, rules))]

    def _read_page(self, page: pymupdf.Page, unread: list[int]) -> _PageInfo:
        fragments = _text_lines(page)
        solid = [c for line in fragments for c in line.chars if not c.c.isspace()]
        good = [c for c in solid if _readable(c.c)]
        visible = [c for c in good if not c.hidden]
        coverage = _image_coverage(page)
        info = _PageInfo()

        garbled = len(solid) >= MIN_TEXT_CHARS and len(good) < 0.7 * len(solid)
        layered_scan = len(good) > len(visible) * 2 and coverage > 0.3
        # 스캔 위에 문서번호나 쪽번호만 글자로 얹힌 쪽
        stamped_scan = coverage > 0.7 and len(visible) < 200
        if len(visible) < MIN_TEXT_CHARS:
            drawn = coverage > 0.02 or _has_shapes(page)
        else:
            drawn = False
        info.raster = bool(drawn or garbled or layered_scan or stamped_scan)

        if solid and not garbled:
            v_rules, info.h_rules = _rules(page)
            info.lines = _regroup(fragments, v_rules)
        if info.raster:
            ocr_lines = self._ocr(page)
            if ocr_lines is None:
                if not good or garbled or stamped_scan or drawn:
                    unread.append(page.number)
            else:
                info.lines += ocr_lines
        return info

    def _ocr(self, page: pymupdf.Page) -> list[_Line] | None:
        """쪽 그림에서 읽은 글줄. 쓸 수 없으면 None."""
        if not self.settings.pdf_ocr:
            return None
        try:
            from pii_guard.ocr import engine
        except ImportError:
            return None
        if not engine.is_available():
            return None
        image, scale = _render(page, self.settings.pdf_ocr_dpi)
        lines = []
        for found in engine.recognize(image):
            if not found.text.strip():
                continue
            boxes = found.char_boxes
            if not boxes or len(boxes) != len(found.text):
                boxes = _estimate_boxes(found.text, found.bbox)
            em = min(found.bbox[3] - found.bbox[1], found.bbox[2] - found.bbox[0]) / scale
            chars = [_Char(c, tuple(v / scale for v in b)) for c, b in zip(found.text, boxes)]
            lines.append(_Line(chars, max(em, 1.0), ocr=True))
        return lines

    # ------------------------------------------------------------------ 저장

    def write(self, replacer: "Replacer", out_path: str) -> WriteReport:
        self.extract()
        if os.path.exists(out_path) and os.path.samefile(out_path, self.path):
            raise HandlerError("원본 파일에는 저장할 수 없습니다. 다른 이름을 지정하세요.")
        report = WriteReport(out_path)
        counts: Counter[str] = Counter()
        edits = self._collect_edits(replacer, counts)
        originals = {e.span.original for es in edits.values() for e in es}

        with self._open(self._load()) as doc:
            candidates = _xobjects_of(doc, edits)
            total = doc.page_count
            for n, pno in enumerate(sorted(edits)):
                self.report_progress(f"{pno + 1}쪽 치환 중", n / max(1, len(edits)) * 0.9)
                try:
                    self._edit_page(doc, pno, edits[pno])
                except Exception as e:
                    raise HandlerError(f"{pno + 1}/{total}쪽을 치환하는 중 오류가 났습니다.") from e
            self.report_progress("저장 중", 0.92)

            def clean(text: str) -> str:
                return replacer.apply(TextUnit(-1, text))

            for i, unit in self._toc_units:
                spans = [s for s in replacer.spans(unit) if s.new != unit.text[s.start:s.end]]
                if spans:
                    counts.update(s.kind for s in spans)
                    originals.update(s.original for s in spans)
                    doc.set_toc_item(i, title=replacer.apply(unit))
            _clean_links(doc, clean)
            _clean_metadata(doc, clean, self.settings.clear_metadata)
            _clean_structure(doc, clean, originals)
            if edits:
                _blank_unused(doc, candidates)
            doc.scrub(
                attached_files=True, embedded_files=True, javascript=True, thumbnails=True,
                clean_pages=False, hidden_text=False, metadata=False, redactions=False,
                remove_links=False, reset_fields=False, reset_responses=False, xml_metadata=False,
            )
            data = doc.tobytes(garbage=4, deflate=True, encryption=pymupdf.PDF_ENCRYPT_KEEP)
        _save_bytes(data, out_path)
        report.replaced = dict(counts)
        report.warnings = list(self.warnings)
        self.report_progress("완료", 1.0)
        return report

    def _collect_edits(self, replacer: "Replacer", counts: Counter) -> dict[int, list[_Edit]]:
        edits: dict[int, list[_Edit]] = {}

        def add(pno: int, chars: list[_Char], new: str, span: Span) -> bool:
            page_edits = edits.setdefault(pno, [])
            box = _union(c.box for c in chars)
            # 같은 글자가 두 번 그려졌거나(굵은 글씨 흉내) 글자 층과 OCR 이 같은 곳을 가리키는 경우
            again = any(_covers(_union(c.box for c in e.chars), box) for e in page_edits)
            page_edits.append(_Edit(chars, "" if again else new, span))
            return not again

        for pno, line, unit in self._line_units:
            for s in replacer.spans(unit):
                if s.new != unit.text[s.start:s.end] and add(pno, line.chars[s.start:s.end], s.new, s):
                    counts[s.kind] += 1
        for pno, info in enumerate(self._pages):
            for tail, head in _wraps(info):
                cut = len(tail.chars)
                for s in _crossing(tail.text, head.text, lambda t: replacer.spans(TextUnit(-1, t))):
                    old = (tail.text + head.text)[s.start:s.end]
                    if s.new == old:
                        continue
                    k = cut - s.start
                    first, second = (s.new[:k], s.new[k:]) if len(s.new) == len(old) else (s.new, "")
                    if add(pno, tail.chars[s.start:], first, s):
                        counts[s.kind] += 1
                    add(pno, head.chars[: s.end - cut], second, s)
        return edits

    def _edit_page(self, doc: pymupdf.Document, pno: int, edits: list[_Edit]) -> None:
        page = doc[pno]
        raster = self._pages[pno].raster or any(c.hidden for e in edits for c in e.chars)
        if not raster:
            jobs = [_trim(e) for e in edits]
            if self._erase_text(doc, page, jobs):
                page = doc[pno]
                _strip_actual_text(doc, page)
                _write_text(doc.reload_page(page), jobs)
                return
            # 특수한 구조라 글자만 깨끗이 지울 수 없다 → 쪽 전체를 이미지로
            page = doc[pno]
        self._flatten(doc, page, edits)

    @staticmethod
    def _erase_text(doc: pymupdf.Document, page: pymupdf.Page, jobs: list[tuple[list[_Char], str]]) -> bool:
        """글자를 실제로 지운다. 덜 지워졌거나 나머지 글자가 제자리에 있지 않으면 False."""
        targets = [c for chars, _ in jobs for c in chars if c.raw is not None]
        if not targets:
            return True
        before = _glyphs(page)
        for c in targets:
            if c.c.isspace():
                continue
            page.add_redact_annot(_ink_area(c), fill=False, cross_out=False)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                              text=pymupdf.PDF_REDACT_TEXT_REMOVE)
        return _restore_positions(doc, doc.reload_page(page), before, targets)

    def _flatten(self, doc: pymupdf.Document, page: pymupdf.Page, edits: list[_Edit]) -> None:
        """가린 이미지 한 장으로 쪽 내용을 바꾼다. 쪽 객체는 유지해 책갈피·링크가 살아 있게 한다."""
        with self._open(self._load()) as source:     # 글자를 지우다 만 쪽이 아니라 원래 쪽을 그린다
            image, scale = _render(source[page.number], self.settings.pdf_ocr_dpi)
        jpeg = _paint(image, scale, edits)
        rotation = page.rotation
        rect = page.rect * page.derotation_matrix
        for key in ("Contents", "Thumb", "PieceInfo", "Metadata", "StructParents", "Group", "AA", "B"):
            if doc.xref_get_key(page.xref, key)[0] != "null":
                doc.xref_set_key(page.xref, key, "null")
        doc.xref_set_key(page.xref, "Resources", "<<>>")
        page = doc.reload_page(page)
        page.insert_image(rect, stream=jpeg, keep_proportion=False, rotate=rotation)


# ---------------------------------------------------------------------- 글자 층 읽기

def _text_lines(page: pymupdf.Page) -> list[_Line]:
    """텍스트 층의 글줄(MuPDF 가 나눈 그대로). 쪽 밖이나 숨은 레이어의 글자도 포함한다."""
    tp = page.get_textpage(clip=pymupdf.INFINITE_RECT(), flags=_TEXT_FLAGS)
    matrix = page.rotation_matrix
    rotated = page.rotation != 0
    lines = []
    for block in tp.extractRAWDICT()["blocks"]:
        for ln in block.get("lines", ()):
            chars = []
            for span in ln["spans"]:
                hidden = not span.get("char_flags", 16) & 48 or span.get("alpha", 255) == 0
                for ch in span["chars"]:
                    raw = tuple(ch["bbox"])
                    box = tuple((pymupdf.Rect(raw) * matrix).normalize()) if rotated else raw
                    chars.append(_Char(ch["c"], box, raw, tuple(ch["origin"]), span["size"],
                                       span["color"], tuple(ln["dir"]), hidden))
            if chars:
                d = pymupdf.Point(ln["dir"]) * pymupdf.Matrix(matrix.a, matrix.b, matrix.c, matrix.d, 0, 0)
                lines.append(_Line(_compose(chars), max(c.size for c in chars) or 1.0,
                                   horizontal=d.x > 0.99))
    return lines


def _compose(chars: list[_Char]) -> list[_Char]:
    """자모로 풀어 쓴 한글(맥에서 만든 PDF)을 음절로 합친다."""
    if not any("\u1100" <= c.c <= "\u11ff" for c in chars):
        return chars
    out: list[_Char] = []
    for c in chars:
        if out and "\u1161" <= c.c <= "\u11ff":
            merged = unicodedata.normalize("NFC", out[-1].c + c.c)
            if len(merged) == 1:
                p = out[-1]
                out[-1] = _Char(merged, _union((p.box, c.box)), _union((p.raw, c.raw)), p.origin,
                                p.size, p.color, p.dir, p.hidden)
                continue
        out.append(c)
    return out


def _readable(ch: str) -> bool:
    return ch != "\ufffd" and unicodedata.category(ch[0]) not in ("Co", "Cc", "Cn")


def _regroup(fragments: list[_Line], v_rules: list[Box]) -> list[_Line]:
    """같은 줄의 조각은 잇고, 표의 칸처럼 떨어진 글은 나눈다."""
    out = [line for line in fragments if not line.horizontal]
    rows: list[list[_Line]] = []
    for line in sorted((x for x in fragments if x.horizontal), key=lambda x: (x.box[1], x.box[0])):
        _, y0, _, y1 = line.box
        for row in reversed(rows[-12:]):
            _, ry0, _, ry1 = row[0].box
            if min(y1, ry1) - max(y0, ry0) > 0.6 * max(y1 - y0, ry1 - ry0):
                row.append(line)
                break
        else:
            rows.append([line])
    for row in rows:
        tracks: list[list[_Line]] = []
        for line in sorted(row, key=lambda x: x.box[0]):
            for track in tracks:           # 겹쳐 그린 글은 섞지 않는다
                if line.box[0] >= track[-1].box[2] - 0.3 * line.em:
                    track.append(line)
                    break
            else:
                tracks.append([line])
        for track in tracks:
            out.extend(_split(track, v_rules))
    out = [line for line in out if line.text.strip()]
    out.sort(key=lambda x: (round(x.box[1]), x.box[0]))
    return out


def _split(track: list[_Line], v_rules: list[Box]) -> Iterator[_Line]:
    chars: list[_Char] = []
    starts = set()                         # MuPDF 가 따로 떼어 놓은 조각의 첫 글자
    for line in track:
        starts.add(len(chars))
        chars.extend(line.chars)
    em = max(line.em for line in track)
    solid = [i for i, c in enumerate(chars) if not c.c.isspace()]
    if not solid:
        return
    gaps = [chars[b].box[0] - chars[a].box[2] for a, b in zip(solid, solid[1:])]
    usual = max(0.0, sorted(gaps)[len(gaps) // 4]) if len(gaps) >= 3 else 0.0   # 자간
    # '성    명' 처럼 벌려 쓴 글: 앞뒤가 모두 외따로 떨어진 한글 한 자
    lone = [
        "가" <= chars[i].c <= "힣"
        and (n == 0 or gaps[n - 1] > 0.2 * em)
        and (n == len(gaps) or gaps[n] > 0.2 * em)
        for n, i in enumerate(solid)
    ]
    piece = [chars[solid[0]]]
    for n, (a, b) in enumerate(zip(solid, solid[1:])):
        left, right = chars[a], chars[b]
        apart = any(a < s <= b for s in starts)
        limit = 5.0 if lone[n] and lone[n + 1] else 1.0 if apart else 2.0
        if gaps[n] > limit * em or gaps[n] > 0.1 * em and _rule_between(v_rules, left.box, right.box):
            yield _Line(piece, em)
            piece = [right]
            continue
        between = chars[a + 1:b]
        if not between and gaps[n] > 0.25 * em and gaps[n] - usual > 0.15 * em:
            between = [_Char(" ", (left.box[2], left.box[1], right.box[0], left.box[3]))]
        piece += [*between, right]
    yield _Line(piece, em)


def _rules(page: pymupdf.Page) -> tuple[list[Box], list[Box]]:
    """표의 세로선·가로선."""
    vertical, horizontal = [], []
    matrix = page.rotation_matrix

    def add(x0, y0, x1, y1):
        r = (pymupdf.Rect(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)) * matrix).normalize()
        w, h = r.x1 - r.x0, r.y1 - r.y0
        if w <= 3 and h >= 6:
            vertical.append(tuple(r))
        elif h <= 3 and w >= 6:
            horizontal.append(tuple(r))

    for path in page.get_cdrawings():
        for item in path["items"]:
            if item[0] == "l":
                add(*item[1], *item[2])
            elif item[0] == "re":
                x0, y0, x1, y1 = item[1]
                if min(abs(x1 - x0), abs(y1 - y0)) <= 3:
                    add(x0, y0, x1, y1)
                else:
                    for edge in ((x0, y0, x0, y1), (x1, y0, x1, y1), (x0, y0, x1, y0), (x0, y1, x1, y1)):
                        add(*edge)
    vertical.sort()
    return vertical, horizontal


def _rule_between(rules: list[Box], left: Box, right: Box) -> bool:
    y = (left[1] + left[3]) / 2
    x0, x1 = left[2] - 1, right[0] + 1
    return any(x0 <= (r[0] + r[2]) / 2 <= x1 and r[1] <= y <= r[3] for r in rules)


def _wraps(info: _PageInfo) -> Iterator[tuple[_Line, _Line]]:
    """줄바꿈으로 이어지는 (앞줄 끝부분, 다음 줄 앞부분)."""
    lines = [(line, line.box) for line in info.lines if line.horizontal]
    lines.sort(key=lambda t: t[1][1])
    for i, (a, abox) in enumerate(lines):
        height = max(abox[3] - abox[1], a.em)
        for b, bbox in lines[i + 1:]:
            if bbox[1] - abox[1] > 2.5 * height:
                break
            overlap = min(abox[2], bbox[2]) - max(abox[0], bbox[0])
            if (
                b.ocr == a.ocr
                and bbox[1] >= abox[1] + 0.6 * height
                and 0.7 < b.em / a.em < 1.4
                and overlap >= 0.5 * min(abox[2] - abox[0], bbox[2] - bbox[0])
                and abox[2] >= bbox[2] - 2 * a.em
                and not any(
                    r[0] <= max(abox[0], bbox[0]) + a.em and r[2] >= min(abox[2], bbox[2]) - a.em
                    and (abox[1] + abox[3]) / 2 < (r[1] + r[3]) / 2 < (bbox[1] + bbox[3]) / 2
                    for r in info.h_rules
                )
            ):
                ea, sb = len(a.text.rstrip()), len(b.text) - len(b.text.lstrip())
                yield (_Line(a.chars[max(0, ea - JOIN_REACH):ea], a.em, a.ocr),
                       _Line(b.chars[sb:sb + JOIN_REACH], b.em, b.ocr))
                break


def _crossing(tail: str, head: str, find) -> list:
    """이어 붙였을 때만 나타나는, 경계에 걸친 결과."""
    cut = len(tail)
    hits = [f for f in find(tail + head) if f.start < cut < f.end]
    if hits:
        alone = [(f.start, f.end) for f in find(tail)]
        alone += [(f.start + cut, f.end + cut) for f in find(head)]
        # 위아래 칸에 따로 적힌 이메일 두 개가 붙어 하나로 보이는 경우 등
        hits = [f for f in hits if not any(a < f.end and f.start < b for a, b in alone)]
    return hits


# ---------------------------------------------------------------------- 쪽 판별

def _image_coverage(page: pymupdf.Page) -> float:
    """쪽에서 가장 큰 그림들이 차지하는 비율(띠로 잘린 스캔을 위해 합계)."""
    rect = page.rect * page.derotation_matrix
    area = abs(rect) or 1.0
    total = 0.0
    for img in page.get_image_info():
        r = pymupdf.Rect(img["bbox"]) & rect
        if not r.is_empty:
            total += abs(r)
    return min(1.0, total / area)


def _has_shapes(page: pymupdf.Page) -> bool:
    """글자를 곡선으로 바꿔 놓은 쪽인지(도형이 아주 많음)."""
    n = 0
    for path in page.get_cdrawings():
        n += sum(item[0] == "c" for item in path["items"])
        if n > 200:
            return True
    return False


def _has_annots(doc: pymupdf.Document, page: pymupdf.Page) -> bool:
    return any(kind != pymupdf.PDF_ANNOT_LINK for _, kind, _ in page.annot_xrefs())


def _link_texts(page: pymupdf.Page) -> list[str]:
    out = []
    for link in page.get_links():
        uri = link.get("uri") or link.get("file") or ""
        if uri:
            text = unquote(uri)
            if text.lower().startswith("mailto:"):
                text = text[7:].split("?")[0]
            elif text.lower().startswith("tel:"):
                text = text[4:]
            out.append(text)
    return out


def _page_list(pages: list[int]) -> str:
    shown = ", ".join(str(p + 1) for p in pages[:10])
    return shown + ("쪽" if len(pages) <= 10 else f" … (모두 {len(pages)}쪽)")


# ---------------------------------------------------------------------- 텍스트 모드 쓰기

def _trim(edit: _Edit) -> tuple[list[_Char], str]:
    """길이가 같으면 바뀐 글자만 다시 쓴다(010- 같은 앞부분은 원래 글꼴 그대로)."""
    chars, new = edit.chars, edit.new
    if len(new) == len(chars):
        a, b = 0, len(new)
        while a < b and chars[a].c == new[a]:
            a += 1
        while b > a and chars[b - 1].c == new[b - 1]:
            b -= 1
        return chars[a:b], new[a:b]
    return chars, new


def _write_text(page: pymupdf.Page, jobs: list[tuple[list[_Char], str]]) -> None:
    shape = page.new_shape()
    for chars, new in jobs:
        placed = [c for c in chars if c.raw is not None]
        if not new.strip() or not placed:
            continue
        if len(new) == len(chars):
            # 글자마다 원래 글자가 있던 자리에 놓으면 앞뒤 글과 겹치거나 벌어지지 않는다
            for c, ch in zip(chars, new):
                if c.raw is not None and not ch.isspace():
                    _put(shape, c, ch, *_extent([c]), center=True)
        else:
            _put(shape, placed[0], new, *_extent(placed), center=False)
    shape.commit()


# 획이 지나는 높이 (기준선 위쪽, 글자 크기 대비)
_INK_HEIGHT = {
    ".": (0.0, 0.1), ",": (0.0, 0.1), "_": (-0.25, 0.0),
    "'": (0.45, 0.8), '"': (0.45, 0.8), "^": (0.4, 0.8), "*": (0.4, 0.7),
}


def _ink_area(c: _Char) -> pymupdf.Rect:
    """글자를 지울 때 지정할 네모.

    MuPDF 는 이 네모에 획이 닿는 글자를 지운다. 글자 상자 전체를 쓰면 줄 간격이 좁을 때
    윗줄·아랫줄까지 지워지므로 획이 반드시 지나는 높이만 잡는다.
    """
    low, high = _INK_HEIGHT.get(c.c, (0.2, 0.5))
    start, end = _extent([c])
    inset = 0.08 * (end - start)
    (ox, oy), (dx, dy) = c.origin, c.dir
    corners = [(ox + a * dx + u * c.size * dy, oy + a * dy - u * c.size * dx)
               for a in (start + inset, end - inset) for u in (low, high)]
    xs, ys = zip(*corners)
    return pymupdf.Rect(min(xs), min(ys), max(xs), max(ys))


def _extent(chars: list[_Char]) -> tuple[float, float]:
    """첫 글자의 기준점에서 글줄 방향으로 잰 (시작, 끝)."""
    ox, oy = chars[0].origin
    dx, dy = chars[0].dir
    along = [(x - ox) * dx + (y - oy) * dy
             for c in chars for x in (c.raw[0], c.raw[2]) for y in (c.raw[1], c.raw[3])]
    return min(along), max(along)


def _put(shape, at: _Char, text: str, start: float, end: float, center: bool) -> None:
    dx, dy = at.dir
    size = at.size or 10.0
    # 내장 CJK 글꼴은 영문·숫자도 한글 폭으로 그려 벌어지므로 그 글자들은 Helvetica 로 쓴다
    runs = [("helv" if m.group().isascii() else "korea", m.group())
            for m in re.finditer(r"[\x00-\x7f]+|[^\x00-\x7f]+", text)]
    widths = [_width(font, run) for font, run in runs]
    room = end - start
    size = min(size, room * (1.1 if center else 1.0) / sum(widths)) if room > 0 else size
    pos = start + (room - sum(widths) * size) / 2 if center else start
    color = tuple(v / 255 for v in pymupdf.sRGB_to_rgb(at.color))
    for (font, run), width in zip(runs, widths):
        origin = pymupdf.Point(at.origin[0] + pos * dx, at.origin[1] + pos * dy)
        kwargs = {}
        if (dx, dy) != (1.0, 0.0):
            kwargs["morph"] = (origin, pymupdf.Matrix(dx, -dy, dy, dx, 0, 0))
        shape.insert_text(origin, run, fontname=font, fontsize=size, color=color, fill=color, **kwargs)
        pos += width * size


def _width(font: str, text: str) -> float:
    """글자 크기 1 일 때의 폭."""
    return pymupdf.get_text_length(text, "helv", 1) if font == "helv" else float(len(text))


_ACTUAL_TEXT = re.compile(rb"/ActualText\s*(?:<[0-9A-Fa-f\s]*>|\((?:\\.|[^\\()]|\([^()]*\))*\))", re.S)


def _strip_actual_text(doc: pymupdf.Document, page: pymupdf.Page) -> None:
    """글자와 별도로 적힌 '대체 텍스트'에 원래 값이 남지 않게 한다."""
    for xref in [*page.get_contents(), *(x[0] for x in page.get_xobjects())]:
        data = doc.xref_stream(xref)
        if data and b"/ActualText" in data:
            doc.update_stream(xref, _ACTUAL_TEXT.sub(b"", data))


# ---------------------------------------------------------------------- 지운 뒤 글자 위치 되돌리기
#
# MuPDF 1.28 의 redaction 은 줄 중간의 글자를 지울 때 지운 구간 첫 글자의 폭을 빠뜨려, 뒤따르는 글이
# 왼쪽으로 밀린다. 지우기 전후의 글자 위치를 견줘 내용 스트림의 TJ 간격 숫자로 되돌린다.

@dataclass
class _Glyph:
    code: tuple                 # (유니코드, 글꼴)
    x: float
    y: float
    size: float
    dir: tuple[float, float]


@dataclass
class _Slot:
    """내용 스트림에서 글자 하나가 적힌 자리."""
    stream: int                 # 스트림 xref
    pos: int                    # 간격 숫자를 끼워 넣을 위치
    wrap: tuple[bytes, bytes]   # 문자열 중간이면 닫고 다시 여는 괄호
    absolute: bool              # 앞 글자와 무관하게 새로 자리를 잡은 글자


def _glyphs(page: pymupdf.Page) -> list[_Glyph]:
    """그리는 순서대로의 모든 글자."""
    return [
        _Glyph((ch[0], span["font"]), *ch[2], span["size"], tuple(span["dir"]))
        for span in page.get_texttrace() for ch in span["chars"] if ch[1] >= 0
    ]


def _restore_positions(doc, page, before: list[_Glyph], targets: list[_Char]) -> bool:
    erased = {(ord(c.c[0]), round(c.origin[0]), round(c.origin[1])) for c in targets}

    def is_target(g: _Glyph) -> bool:
        return any((g.code[0], round(g.x + a), round(g.y + b)) in erased
                   for a in (0, 0.3, -0.3) for b in (0, 0.3, -0.3))

    after = _glyphs(page)
    kept: list[_Glyph] = []
    for g in before:
        if is_target(g):
            # 공백은 지정하지 않으므로 남아 있을 수 있다
            if not (chr(max(g.code[0], 0)).isspace() and len(kept) < len(after)
                    and after[len(kept)].code == g.code):
                continue
        elif len(kept) >= len(after) or after[len(kept)].code != g.code:
            return False                    # 지정하지 않은 글자가 지워졌다
        kept.append(g)
    if len(kept) != len(after):
        return False

    for _ in range(8):                      # 장평이 있으면 몇 번에 나눠 수렴한다
        moves = [(k.x - n.x, k.y - n.y) for k, n in zip(kept, after)]
        if all(abs(x) < 0.05 and abs(y) < 0.05 for x, y in moves):
            return True
        slots = _slots(doc, page)
        if slots is None or len(slots) != len(after):
            return False
        patches: dict[int, dict[int, bytes]] = {}
        last = (0.0, 0.0)
        for slot, g, move in zip(slots, after, moves):
            base = (0.0, 0.0) if slot.absolute else last
            last = move
            along = (move[0] - base[0]) * g.dir[0] + (move[1] - base[1]) * g.dir[1]
            if abs(along) < 0.005 or g.size <= 0:
                continue
            number = b" %.3f " % (-1000 * along / g.size)
            patches.setdefault(slot.stream, {})[slot.pos] = slot.wrap[0] + number + slot.wrap[1]
        if not patches:
            return False
        for xref, inserts in patches.items():
            data = doc.xref_stream(xref)
            for pos in sorted(inserts, reverse=True):
                data = data[:pos] + inserts[pos] + data[pos:]
            doc.update_stream(xref, data)
        page = doc.reload_page(page)
        after = _glyphs(page)
        if len(after) != len(kept):
            return False
    return False


_TOKEN = re.compile(
    rb"(?P<space>[\x00\t\n\f\r ]+|%[^\r\n]*)"
    rb"|(?P<dict><<|>>)"
    rb"|(?P<hex><[0-9A-Fa-f\s]*>)"
    rb"|(?P<open>\()"
    rb"|(?P<punct>[\[\]{}])"
    rb"|(?P<name>/[^\x00\t\n\f\r ()<>\[\]{}/%]*)"
    rb"|(?P<word>[^\x00\t\n\f\r ()<>\[\]{}/%]+)"
)
_ESCAPE = re.compile(rb"\\(?:[0-7]{1,3}|\r\n|.)|[^\\]", re.S)


def _slots(doc, page) -> list[_Slot] | None:
    """내용 스트림에 적힌 글자들을 그리는 순서대로. 해석할 수 없는 구조면 None."""
    contents = page.get_contents()
    if len(contents) != 1:
        return None
    out: list[_Slot] = []
    forms: set[int] = set()
    try:
        _walk(doc, contents[0], page.xref, page.xref, out, forms)
    except (ValueError, IndexError):
        return None
    return out


def _walk(doc, stream: int, owner: int, page_xref: int, out: list[_Slot], forms: set[int]) -> None:
    data = doc.xref_stream(stream) or b""
    fonts: dict[bytes, str] = {}
    font, saved, args = None, [], []
    absolute = True
    pos = 0
    while pos < len(data):
        m = _TOKEN.match(data, pos)
        if m is None:
            raise ValueError("token")
        start, pos, kind = pos, m.end(), m.lastgroup
        if kind == "space":
            continue
        if kind == "open":
            pos = _string_end(data, start)
            args.append((start, pos))
            continue
        if kind != "word":
            args.append((start, pos) if kind == "hex" else m.group())
            continue
        word = m.group()
        if re.fullmatch(rb"[-+.\d]+", word) or word in (b"true", b"false", b"null"):
            args.append(word)
            continue
        if word == b"q":
            saved.append(font)
        elif word == b"Q":
            font = saved.pop() if saved else None
        elif word == b"Tf":
            font = args[-2]
            if font not in fonts:
                fonts[font] = _code_kind(doc, owner, page_xref, font)
        elif word in (b"BT", b"Td", b"TD", b"Tm", b"T*"):
            absolute = True
        elif word == b"TJ":
            for arg in args:
                if isinstance(arg, tuple):
                    for slot in _string_slots(data, *arg, fonts[font], stream):
                        slot.absolute = absolute
                        absolute = False
                        out.append(slot)
        elif word in (b"Tj", b"'", b'"'):
            raise ValueError("plain Tj")    # MuPDF 가 다시 쓴 스트림에는 나오지 않는다
        elif word == b"ID":
            end = re.compile(rb"\sEI(?=\s|$)").search(data, pos)
            if end is None:
                raise ValueError("inline image")
            pos = end.end()
        elif word == b"Do":
            name = _pdf_name(args[-1][1:].decode("latin-1"))
            xref = (_form_names(doc, owner) or _form_names(doc, page_xref)).get(name)
            if xref and doc.xref_get_key(xref, "Subtype")[1] == "/Form":
                if xref in forms:
                    raise ValueError("form used twice")
                forms.add(xref)
                _walk(doc, xref, xref, page_xref, out, forms)
        args = []


def _string_end(data: bytes, start: int) -> int:
    depth, i = 0, start
    while True:
        ch = data[i]                        # 닫히지 않으면 IndexError
        if ch == 0x5C:
            i += 1
        elif ch == 0x28:
            depth += 1
        elif ch == 0x29:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1


def _code_kind(doc, owner: int, page_xref: int, name: bytes) -> str:
    """글꼴이 글자 하나를 몇 바이트로 적는지: "1", "2", "ksc"(1~2바이트)."""
    key = "Resources/Font/" + name[1:].decode("latin-1")
    for xref in (owner, page_xref):
        kind, value = doc.xref_get_key(xref, key)
        if kind == "xref":
            font = int(value.split()[0])
            if doc.xref_get_key(font, "Subtype")[1] != "/Type0":
                return "1"
            encoding = doc.xref_get_key(font, "Encoding")
            if encoding[0] == "name" and re.search(r"KSC(?!.*UCS2)|EUC|UHC|RKSJ|GBK|B5", encoding[1]) \
                    and "Uni" not in encoding[1]:
                return "ksc"
            return "2"
    raise ValueError("font")


def _string_slots(data: bytes, start: int, end: int, kind: str, stream: int) -> Iterator[_Slot]:
    if data[start:start + 1] == b"<":
        units = [(m.start(), int(m.group().translate(None, b"\x00\t\n\f\r "), 16))
                 for m in re.compile(rb"[0-9A-Fa-f]\s*[0-9A-Fa-f]").finditer(data, start + 1, end - 1)]
        wrap = (b">", b"<")
    else:
        units = []
        for m in _ESCAPE.finditer(data, start + 1, end - 1):
            token = m.group()
            if token in (b"\\\n", b"\\\r", b"\\\r\n"):
                continue
            if token[:1] != b"\\":
                value = token[0]
            elif token[1:2].isdigit():
                value = int(token[1:], 8) & 255
            else:
                value = {b"n": 10, b"r": 13, b"t": 9, b"b": 8, b"f": 12}.get(token[1:], token[1])
            units.append((m.start(), value))
        wrap = (b")", b"(")
    i = 0
    while i < len(units):
        pos = units[i][0]
        yield _Slot(stream, start, (b"", b""), False) if i == 0 else _Slot(stream, pos, wrap, False)
        i += 2 if kind == "2" or kind == "ksc" and units[i][1] >= 0x81 else 1


# ---------------------------------------------------------------------- 이미지 모드

def _render(page: pymupdf.Page, dpi: int):
    """쪽을 RGB 배열로. (이미지, 1pt 당 픽셀 수)"""
    import numpy as np

    scale = max(72, dpi) / 72
    area = page.rect.width * page.rect.height * scale * scale
    if area > MAX_PIXELS:
        scale *= (MAX_PIXELS / area) ** 0.5
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)
    image = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, : pix.width * 3]
    return image.reshape(pix.height, pix.width, 3).copy(), scale


def _estimate_boxes(text: str, bbox: Box) -> list[Box]:
    """글자별 상자가 없을 때 글자 폭 비례로 추정한다."""
    weights = [0.3 if c.isspace() else 0.55 if ord(c) < 0x1100 else 1.0 for c in text]
    x0, y0, x1, y1 = bbox
    unit = (x1 - x0) / sum(weights)
    pad = 0.15 * (y1 - y0)                  # 추정 오차만큼 넉넉히
    out, x = [], x0
    for w in weights:
        out.append((max(x0, x - pad), y0, min(x1, x + w * unit + pad), y1))
        x += w * unit
    return out


def _paint(image, scale: float, edits: list[_Edit]) -> bytes:
    from PIL import Image, ImageDraw

    gray = int((image.max(axis=2) - image.min(axis=2)).max()) <= 12
    img = Image.fromarray(image)
    draw = ImageDraw.Draw(img)
    spots = []
    for e in edits:
        x0, y0, x1, y1 = (v * scale for v in _union(c.box for c in e.chars))
        pad = max(2.0, 0.06 * min(x1 - x0, y1 - y0))
        box = (max(0, int(x0 - pad)), max(0, int(y0 - pad)),
               min(img.width - 1, int(x1 + pad) + 1), min(img.height - 1, int(y1 + pad) + 1))
        if box[2] > box[0] and box[3] > box[1]:
            draw.rectangle(box, fill="white")
            spots.append((box, e))
    for box, e in spots:                    # 가림이 모두 끝난 뒤에 써야 옆 칸 가림에 덮이지 않는다
        if e.new.strip():
            _draw_label(img, box, e)
    if gray:
        img = img.convert("L")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=JPEG_QUALITY)
    return buf.getvalue()


def _draw_label(img, box, edit: _Edit) -> None:
    from PIL import Image, ImageDraw

    w, h = box[2] - box[0], box[3] - box[1]
    first, last = edit.chars[0].box, edit.chars[-1].box
    vertical = len(edit.chars) > 1 and abs(last[1] - first[1]) > abs(last[0] - first[0])
    if vertical:
        w, h = h, w
    size = int(h * 0.72)
    font = _overlay_font(size)
    if font is None:
        return
    length = font.getlength(edit.new)
    if length > w - 2:
        size = int(size * (w - 2) / length)
        if size < 6:
            return
        font = _overlay_font(size)
    if not vertical:
        ImageDraw.Draw(img).text((box[0] + 2, box[1] + h / 2), edit.new, font=font, fill=(20, 20, 20), anchor="lm")
        return
    label = Image.new("RGB", (w, h), "white")
    ImageDraw.Draw(label).text((2, h / 2), edit.new, font=font, fill=(20, 20, 20), anchor="lm")
    img.paste(label.rotate(90 if last[1] < first[1] else -90, expand=True), box[:2])


@lru_cache(maxsize=64)
def _overlay_font(size: int):
    from PIL import ImageFont

    try:
        return ImageFont.truetype(OVERLAY_FONT, max(1, size))
    except OSError:
        return None


# ---------------------------------------------------------------------- 본문 밖의 흔적

def _clean_links(doc: pymupdf.Document, clean) -> None:
    for page in doc:
        for link in page.get_links():
            uri = link.get("uri") or link.get("file") or ""
            text = unquote(uri)
            if uri and clean(text) != text:
                page.delete_link(link)


def _clean_metadata(doc: pymupdf.Document, clean, clear: bool) -> None:
    kind, ref = doc.xref_get_key(-1, "Info")
    if kind == "xref":
        info = int(ref.split()[0])
        personal = {"Author", "Creator", "Producer"}
        standard = {"Title", "Subject", "Keywords", "CreationDate", "ModDate", "Trapped"}
        for key in doc.xref_get_keys(info):
            vtype, value = doc.xref_get_key(info, key)
            if vtype != "string":
                continue
            if clear and (key in personal or key not in standard):
                doc.xref_set_key(info, key, "null")
            elif (new := clean(value)) != value:
                doc.xref_set_key(info, key, pymupdf.get_pdf_str(new))
    xmp = doc.get_xml_metadata()
    if xmp and (clear or clean(xmp) != xmp):
        doc.del_xml_metadata()


def _clean_structure(doc: pymupdf.Document, clean, originals: set[str]) -> None:
    """태그 PDF 의 구조 정보에 복사된 글(대체 텍스트 등)."""
    if doc.xref_get_key(doc.pdf_catalog(), "StructTreeRoot")[0] == "null":
        return
    for xref in range(1, doc.xref_length()):
        try:
            keys = doc.xref_get_keys(xref)
        except Exception:
            continue
        for key in ("ActualText", "Alt", "E", "T"):
            if key in keys:
                vtype, value = doc.xref_get_key(xref, key)
                if vtype == "string" and (clean(value) != value or any(o in value for o in originals)):
                    doc.xref_set_key(xref, key, "null")


_INVOKE = re.compile(rb"/([^\s/<>\[\]()%{}]+)\s+Do\b")
_RESOURCE = re.compile(r"/([^\s/<>\[\]()%{}]+)\s+(\d+)\s+0\s+R")


def _drawn_xobjects(doc: pymupdf.Document, page: pymupdf.Page) -> set[int]:
    """이 쪽의 내용이 실제로 그리는 그림·양식 객체(안에 든 것까지)."""
    page_names = {name: x for x, name in _page_xobjects(page)}
    found: set[int] = set()
    todo = [(page.read_contents(), page_names)]
    while todo:
        data, names = todo.pop()
        for m in _INVOKE.finditer(data or b""):
            xref = names.get(_pdf_name(m.group(1).decode("latin-1")))
            if xref and xref not in found:
                found.add(xref)
                if doc.xref_get_key(xref, "Subtype")[1] == "/Form":
                    todo.append((doc.xref_stream(xref), _form_names(doc, xref) or page_names))
                for key in ("SMask", "Mask"):
                    kind, ref = doc.xref_get_key(xref, key)
                    if kind == "xref":
                        found.add(int(ref.split()[0]))
    found.update(i["xref"] for i in page.get_image_info(xrefs=True) if i["xref"])
    return found


def _page_xobjects(page: pymupdf.Page) -> Iterator[tuple[int, str]]:
    for xref, name, invoker, _ in page.get_xobjects():
        if not invoker:
            yield xref, _pdf_name(name)
    for img in page.get_images(full=True):
        if not img[9]:
            yield img[0], _pdf_name(img[7])


def _form_names(doc: pymupdf.Document, xref: int) -> dict[str, int]:
    kind, value = doc.xref_get_key(xref, "Resources/XObject")
    if kind == "xref":
        value = doc.xref_object(int(value.split()[0]))
    elif kind != "dict":
        return {}
    return {_pdf_name(n): int(x) for n, x in _RESOURCE.findall(value)}


def _pdf_name(name: str) -> str:
    return re.sub(r"#([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), name)


def _xobjects_of(doc: pymupdf.Document, pages: Iterable[int]) -> set[int]:
    return set().union(*(_drawn_xobjects(doc, doc[p]) for p in pages))


def _blank_unused(doc: pymupdf.Document, candidates: set[int]) -> None:
    """고친 쪽이 쓰던 그림·양식 중 이제 아무 쪽도 그리지 않는 것을 비운다.

    여러 쪽이 자원 목록 하나를 함께 쓰는 PDF 에서는, 쪽 내용에서 빼도 목록에 이름이 남아 있어
    저장할 때 정리되지 않고 원래 스캔 그림이 파일에 그대로 남는다.
    """
    if not candidates:
        return
    unused = candidates - _xobjects_of(doc, range(doc.page_count))
    for xref in unused:
        doc.update_object(xref, "<</Type/XObject/Subtype/Form/BBox[0 0 1 1]>>")
        doc.update_stream(xref, b" ", new=True)


def _save_bytes(data: bytes, out_path: str) -> None:
    tmp = f"{out_path}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, out_path)
    except OSError as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise HandlerError(f"결과 파일을 저장할 수 없습니다: {e.strerror or e}") from e


# ---------------------------------------------------------------------- 좌표

def _union(boxes: Iterable[Box]) -> Box:
    bs = list(boxes)
    return (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))


def _covers(a: Box, b: Box) -> bool:
    """b 의 대부분이 a 와 겹치는가."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return False
    return w * h > 0.6 * min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
