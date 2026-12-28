"""HWP 5.x 레코드 스트림의 해석·편집. 파일 입출력은 하지 않는다."""
from __future__ import annotations

import struct
from bisect import bisect_right
from dataclasses import dataclass, field

PARA_HEADER, PARA_TEXT, PARA_CHAR_SHAPE, PARA_LINE_SEG, PARA_RANGE_TAG = 66, 67, 68, 69, 70
CTRL_HEADER, LIST_HEADER, TABLE = 71, 72, 77
CTRL_DATA, EQEDIT, TEXTART, FORM_OBJECT = 87, 88, 90, 91
TRACK_CHANGE_AUTHOR = 97

_WIDE = frozenset([*range(1, 10), 11, 12, *range(14, 24)])  # 8 코드 단위를 차지하는 제어 문자
# 화면에 보이지 않는 제어 문자(구역 정의, 필드 시작/끝, 책갈피, 머리말·각주 자리 등)는 글을 나누지 않는다
_INVISIBLE = frozenset([1, 2, 3, 4, 5, 6, 7, 8, 12, 14, 15, 16, 17, 19, 20, 21, 22])
_NARROW = {10: "\n", 24: "-", 30: "\u00a0", 31: " "}  # 줄 나눔, 하이픈, 묶음 빈칸, 고정폭 빈칸


class RecordError(ValueError):
    pass


@dataclass
class Record:
    tag: int
    level: int
    data: bytes
    raw_header: bytes | None = None  # 손대지 않은 레코드는 원래 머리를 그대로 쓴다
    removed: bool = False

    def set_data(self, data: bytes) -> None:
        if data != self.data:
            if len(data) != len(self.data):
                self.raw_header = None
            self.data = data

    def header(self) -> bytes:
        if self.raw_header is not None:
            return self.raw_header
        n = len(self.data)
        base = self.tag | self.level << 10
        if n >= 0xFFF:
            return struct.pack("<II", base | 0xFFF << 20, n)
        return struct.pack("<I", base | n << 20)


def parse_records(buf: bytes) -> list[Record]:
    out = []
    pos, end = 0, len(buf)
    while pos < end:
        start = pos
        if end - pos < 4:
            raise RecordError("레코드 머리가 잘려 있음")
        (h,) = struct.unpack_from("<I", buf, pos)
        pos += 4
        size = h >> 20
        if size == 0xFFF:
            if end - pos < 4:
                raise RecordError("확장 크기가 잘려 있음")
            (size,) = struct.unpack_from("<I", buf, pos)
            pos += 4
        if pos + size > end:
            raise RecordError("레코드 내용이 잘려 있음")
        out.append(Record(h & 0x3FF, h >> 10 & 0x3FF, buf[pos : pos + size], buf[start:pos]))
        pos += size
    return out


def serialize_records(records: list[Record]) -> bytes:
    return b"".join(part for r in records if not r.removed for part in (r.header(), r.data))


def units_len(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


# ---------------------------------------------------------------- 문단

@dataclass
class Segment:
    pos: int  # PARA_TEXT 안의 시작 위치(코드 단위)
    text: str
    virtual: bool = False  # 제어 문자를 대신하는 가상 구분 문자


def split_text(data: bytes) -> list[Segment]:
    """PARA_TEXT 를 제어 문자 사이의 글 조각으로 나눈다. 문단 끝(13)은 포함하지 않는다."""
    n = len(data) // 2
    codes = struct.unpack(f"<{n}H", data[: n * 2])
    segs: list[Segment] = []
    run = i = 0

    def flush(end: int) -> None:
        if end > run:
            segs.append(Segment(run, data[run * 2 : end * 2].decode("utf-16-le", "surrogatepass")))

    while i < n:
        c = codes[i]
        if c >= 32:
            i += 1
            continue
        flush(i)
        width = 8 if c in _WIDE else 1
        if i + width > n:
            raise RecordError("제어 문자가 잘려 있음")
        if c == 9:
            segs.append(Segment(i, "\t", True))
        elif c in _NARROW:
            segs.append(Segment(i, _NARROW[c], c == 10))
        elif c == 13 and i == n - 1:
            pass
        elif c not in _INVISIBLE:
            segs.append(Segment(i, "\n", True))
        i += width
        run = i
    flush(n)
    return segs


@dataclass
class Edit:
    start: int  # 코드 단위
    end: int
    new: str


def plan_edits(segs: list[Segment], spans) -> tuple[list[Edit], int]:
    """이어붙인 글 기준의 치환 구간을 코드 단위 편집 목록으로. (편집, 버린 구간 수)"""
    edits: list[Edit] = []
    dropped = 0
    for sp in spans:
        parts = []
        offset = 0
        virtual = False
        for seg in segs:
            a, b = max(sp.start, offset), min(sp.end, offset + len(seg.text))
            if a < b:
                virtual = virtual or seg.virtual
                parts.append((seg, a - offset, b - offset))
            offset += len(seg.text)
        if virtual or not parts:
            dropped += 1
            continue
        same = len(sp.new) == sp.end - sp.start
        used = 0
        for k, (seg, a, b) in enumerate(parts):
            if same:  # 길이가 같으면 글자별 자리를 지켜 서식·제어 문자의 위치가 바뀌지 않게 한다
                new = sp.new[used : used + b - a]
                used += b - a
            else:
                new = sp.new if k == 0 else ""
            start = seg.pos + units_len(seg.text[:a])
            edits.append(Edit(start, start + units_len(seg.text[a:b]), new))
    edits.sort(key=lambda e: e.start)
    return edits, dropped


class _PosMap:
    def __init__(self, edits: list[Edit]):
        self.edits = edits
        self.starts = [e.start for e in edits]
        self.before = []  # 각 편집 앞까지 누적된 길이 변화
        delta = 0
        for e in edits:
            self.before.append(delta)
            delta += units_len(e.new) - (e.end - e.start)

    def __call__(self, p: int) -> int:
        i = bisect_right(self.starts, p) - 1
        if i < 0:
            return p
        e, base, size = self.edits[i], self.before[i], units_len(self.edits[i].new)
        if p >= e.end:
            return p + base + size - (e.end - e.start)
        return e.start + base + min(p - e.start, size)


@dataclass
class Paragraph:
    header: Record
    text: Record | None = None
    char_shape: Record | None = None
    line_seg: Record | None = None
    range_tag: Record | None = None
    table: tuple[int, int, int] | None = None
    region: str = ""  # 본문이면 "", 아니면 머리말/꼬리말/각주…
    segments: list[Segment] = field(default_factory=list)

    @property
    def plain(self) -> str:
        return "".join(s.text for s in self.segments)

    def apply(self, edits: list[Edit]) -> None:
        if not edits or self.text is None:
            return
        old = self.text.data
        out, pos = [], 0
        for e in edits:
            out += [old[pos * 2 : e.start * 2], e.new.encode("utf-16-le", "surrogatepass")]
            pos = e.end
        out.append(old[pos * 2 :])
        new = b"".join(out)
        self.text.set_data(new)
        self.segments = split_text(new)
        if all(units_len(e.new) == e.end - e.start for e in edits):
            return
        move = _PosMap(edits)
        head = bytearray(self.header.data)
        (count,) = struct.unpack_from("<I", head, 0)
        struct.pack_into("<I", head, 0, count & 0x80000000 | len(new) // 2)

        def fix(rec: Record | None, size: int, count_off: int, change) -> None:
            if rec is None:
                return
            rows = [rec.data[i : i + size] for i in range(0, len(rec.data) - size + 1, size)]
            rows = change(rows)
            rec.set_data(b"".join(rows))
            struct.pack_into("<H", head, count_off, len(rows))

        def starts(keep_last: bool):
            def change(rows):
                kept: dict[int, bytes] = {}
                for r in rows:
                    p = move(struct.unpack_from("<I", r)[0])
                    if keep_last or p not in kept:
                        kept[p] = struct.pack("<I", p) + r[4:]
                return [kept[p] for p in sorted(kept)]
            return change

        def ranges(rows):
            res = []
            for r in rows:
                a, b = struct.unpack_from("<II", r)
                na, nb = move(a), move(b)
                if nb > na or a == b:
                    res.append(struct.pack("<II", na, nb) + r[8:])
            return res

        # 같은 위치로 모이면 글자 모양은 뒤엣것(실제로 적용될 모양), 줄은 앞엣것을 남긴다
        fix(self.char_shape, 8, 12, starts(True))
        fix(self.range_tag, 12, 14, ranges)
        fix(self.line_seg, 36, 16, starts(False))
        if self.line_seg and (len(self.line_seg.data) > 36 or len(new) > len(old)):
            # 한글은 저장된 줄 나눔을 그대로 믿고, 없을 때만 다시 계산한다(한글 2022 로 확인).
            # 길이가 달라진 여러 줄 문단에 옛 줄 나눔을 남기면 글이 넘치거나 줄이 들쭉날쭉해진다.
            self.line_seg.removed = True
            self.line_seg = None
            struct.pack_into("<H", head, 16, 0)
        self.header.set_data(bytes(head))


REGIONS = {
    b"head": "머리말", b"foot": "꼬리말", b"fn  ": "각주", b"en  ": "미주",
    b"gso ": "글상자", b"tcmt": "숨은 설명", b"tbl ": "표 제목",
}


@dataclass
class _Ctrl:
    level: int
    kind: bytes
    table_id: int = -1
    has_table: bool = False
    cell: tuple[int, int] | None = None


def walk_paragraphs(records: list[Record], first_table_id: int = 0) -> tuple[list[Paragraph], int]:
    """모든 문단(표·머리말·각주·글상자 안 포함)을 문서 순서대로. (문단들, 다음 표 번호)"""
    paras: list[Paragraph] = []
    stack: list[_Ctrl] = []
    open_paras: dict[int, Paragraph] = {}
    next_table = first_table_id
    slots = {PARA_TEXT: "text", PARA_CHAR_SHAPE: "char_shape", PARA_LINE_SEG: "line_seg", PARA_RANGE_TAG: "range_tag"}
    for r in records:
        if r.tag in slots:
            p = open_paras.get(r.level - 1)
            if p is None:
                raise RecordError("문단 머리 없는 문단 내용")
            setattr(p, slots[r.tag], r)
            if r.tag == PARA_TEXT:
                p.segments = split_text(r.data)
            continue
        if r.tag not in (PARA_HEADER, CTRL_HEADER, LIST_HEADER, TABLE):
            continue
        while stack and stack[-1].level >= r.level:
            stack.pop()
        top = stack[-1] if stack else None
        if r.tag == CTRL_HEADER:
            c = _Ctrl(r.level, r.data[:4][::-1])
            if c.kind == b"tbl ":
                c.table_id = next_table
                next_table += 1
            stack.append(c)
        elif r.tag == TABLE:
            if top and top.kind == b"tbl ":
                top.has_table = True
        elif r.tag == LIST_HEADER:
            if top and top.has_table and len(r.data) >= 12:
                col, row = struct.unpack_from("<HH", r.data, 8)
                top.cell = (row, col)
        else:
            if len(r.data) < 18:
                raise RecordError("문단 머리가 짧음")
            p = Paragraph(r)
            if top and top.cell:
                p.table = (top.table_id, *top.cell)
            outer = [REGIONS[c.kind] for c in stack if c.kind in REGIONS and not c.cell]
            p.region = outer[0] if outer else ""
            open_paras = {k: v for k, v in open_paras.items() if k < r.level}
            open_paras[r.level] = p
            paras.append(p)
    return paras, next_table


def check_paragraphs(records: list[Record]) -> list[str]:
    """구조 불변식 위반 목록(정상이면 빈 목록)."""
    bad = []
    for i, p in enumerate(walk_paragraphs(records)[0]):
        count, _, _, _, _, n_shape, n_range, n_line = struct.unpack_from("<IIHBBHHH", p.header.data)
        count &= 0x7FFFFFFF
        size = len(p.text.data) // 2 if p.text else 1
        if count != size:
            bad.append(f"문단 {i}: 글자 수 {count} != {size}")
        for rec, width, n, name in (
            (p.char_shape, 8, n_shape, "글자 모양"), (p.line_seg, 36, n_line, "줄"), (p.range_tag, 12, n_range, "범위"),
        ):
            data = rec.data if rec else b""
            if len(data) != width * n:
                bad.append(f"문단 {i}: {name} 개수 {n} 과 길이 {len(data)} 불일치")
            pos = [struct.unpack_from("<I", data, k)[0] for k in range(0, len(data) - 3, width)]
            if name == "범위":
                if any(struct.unpack_from("<I", data, k + 4)[0] > size for k in range(0, len(data) - 7, width)):
                    bad.append(f"문단 {i}: 범위 끝이 글을 벗어남")
            elif pos and (pos[0] != 0 or any(a >= b for a, b in zip(pos, pos[1:])) or pos[-1] >= size):
                bad.append(f"문단 {i}: {name} 위치 오류 {pos} (길이 {size})")
    return bad


# ---------------------------------------------------------------- 문단 밖의 문자열

@dataclass
class HiddenText:
    """레코드 안에 길이(WORD)와 함께 저장된 문자열 (필드 명령, 개체 설명 등)."""

    record: Record
    len_off: int
    text: str
    what: str
    resizable: bool

    def replace(self, new: str) -> None:
        size = units_len(self.text)
        if not self.resizable:
            new = fit(new, size)
        a = self.len_off
        d = self.record.data
        self.record.set_data(
            d[:a] + struct.pack("<H", units_len(new)) + new.encode("utf-16-le", "surrogatepass") + d[a + 2 + size * 2 :]
        )
        self.text = new


def fit(text: str, size: int) -> str:
    """코드 단위 길이를 size 로 맞춘다(모자라면 빈칸)."""
    while units_len(text) > size:
        text = text[:-1]
    return text + " " * (size - units_len(text))


def _string_at(data: bytes, off: int) -> str | None:
    if off + 2 > len(data):
        return None
    (n,) = struct.unpack_from("<H", data, off)
    if not n or off + 2 + n * 2 > len(data):
        return None
    try:
        s = data[off + 2 : off + 2 + n * 2].decode("utf-16-le")
    except UnicodeDecodeError:
        return None
    return s


def _printable(s: str) -> bool:
    return all(" " <= c <= "~" or "가" <= c <= "힣" or c in "\r\n\t\u00a0○●·※" for c in s)


def _guess_strings(data: bytes) -> list[tuple[int, str]]:
    """구조를 다 알지 못하는 레코드에서 '길이+글자' 꼴의 문자열을 찾는다."""
    out = []
    i = 0
    while i + 4 <= len(data):
        s = _string_at(data, i)
        if s is not None and len(s) >= 2 and _printable(s):
            out.append((i, s))
            i += 2 + units_len(s) * 2
        else:
            i += 1
    return out


def hidden_texts(records: list[Record], section: bool = True) -> list[HiddenText]:
    out = []
    for r in records:
        if section and r.tag == CTRL_HEADER:
            kind = r.data[:4][::-1]
            if kind[:1] == b"%":  # 필드: 속성 4, 기타 1, 명령 길이 2, 명령
                s = _string_at(r.data, 9)
                if s:
                    what = "하이퍼링크 주소" if kind == b"%hlk" else "필드 정보"
                    # 누름틀 등은 명령 안에 또 길이가 적혀 있어 전체 길이를 바꾸지 않는다
                    out.append(HiddenText(r, 9, s, what, ":wstring:" not in s))
            elif kind in (b"gso ", b"tbl ", b"eqed", b"form"):
                s = _string_at(r.data, 44)
                if s:
                    out.append(HiddenText(r, 44, s, "개체 설명", True))
        elif not section or r.tag in (CTRL_DATA, EQEDIT, TEXTART, FORM_OBJECT):
            if section or r.tag not in (19, 20, 21, 22, 25):  # 글꼴·테두리·모양 정의 제외
                what = {TEXTART: "글맵시", EQEDIT: "수식", FORM_OBJECT: "양식 개체"}.get(r.tag, "")
                out += [HiddenText(r, i, s, what if section else "", False) for i, s in _guess_strings(r.data)]
    return out
