"""zip + XML 문서(hwpx / docx / pptx) 공통 처리기 (설계 5.1).

문단 하나를 TextUnit 하나로 만들되, 문단 안의 글 조각(런)이 나뉘어 있어도 이어 붙여 본다.
글이 아닌 곳(하이퍼링크 주소, 그림 설명, 필드 명령 등)에 숨은 값도 '덧단위'로 꺼내고,
그 밖의 모든 XML 문자열은 쓰기 단계에서 승인된 값만 훑어 지운다.
"""
from __future__ import annotations

import io
import os
import re
import struct
import tempfile
import zipfile
import zlib
from collections import Counter
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING

from lxml import etree

from pii_guard.core.segments import apply_spans, apply_spans_to_segments
from pii_guard.core.types import Span, TextUnit

from .base import Handler, HandlerError, WriteReport

if TYPE_CHECKING:
    from pii_guard.core.engine import Replacer

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_DECL = re.compile(rb"^(?:\xef\xbb\xbf)?\s*<\?xml[^>]*\?>\s*")
_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_NUMBER = re.compile(r"\s*[-+]?(?:0|[1-9]\d*)?(?:\.\d+)?%?\s*")
_DATE = re.compile(r"\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[-+]\d\d:?\d\d)?")
# 사람이 읽는 값일 가능성이 있는 문자열 (그 밖의 속성은 구조 정보로 보고 건드리지 않는다)
_HUMAN = re.compile(r"[가-힣@]|\d[-. )]\d{3,4}[-. ]\d{4}|(?<!\d)0\d{8,10}(?!\d)|\d{6}-\d")
# 한글이 자동으로 붙이는 그림 설명: '이름:' 이 사람 이름 라벨로 오인되지 않게 파일 이름만 본다
_PICTURE_NOTE = re.compile(r"원본 그림의 이름\s*:[ \t]*([^\r\n]*)")

HARD, SOFT = "hard", "soft"  # 가상 문자: 넘을 수 없는 것(탭·줄바꿈) / 공백·붙임표처럼 글의 일부인 것


def local(el) -> str:
    tag = el.tag
    return tag.rpartition("}")[2] if isinstance(tag, str) else ""


class Seg:
    """이어 붙일 글 조각. name 이 'text'/'tail' 이면 그 글, 아니면 속성 이름, None 이면 가상 문자."""

    __slots__ = ("el", "name", "text", "virtual")

    def __init__(self, el, name: str | None, text: str, virtual: str | None = None):
        self.el, self.name, self.text, self.virtual = el, name, text, virtual

    def store(self, value: str) -> None:
        value = _BAD_XML.sub("", value)
        if self.name == "text":
            self.el.text = value
            if local(self.el) in ("t", "delText", "instrText", "delInstrText") and value != value.strip():
                if self.el.tag.startswith("{http://schemas.openxmlformats.org/wordprocessingml/") or (
                    self.el.tag.startswith("{http://purl.oclc.org/ooxml/wordprocessingml/")
                ):
                    self.el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        elif self.name == "tail":
            self.el.tail = value
        else:
            self.el.set(self.name, value)
        self.text = value


class Block:
    """TextUnit 하나에 대응하는 조각 묶음."""

    __slots__ = ("segs", "location", "table", "para", "text")

    def __init__(self, segs: list[Seg], location: str, table=None, para=None):
        self.segs, self.location, self.table, self.para = segs, location, table, para
        self.text = "".join(s.text for s in segs)

    def apply(self, spans: list[Span]) -> tuple[list[Span], int]:
        """치환을 XML 에 반영한다. (적용한 구간, 탭·줄바꿈에 걸려 버린 수)"""
        virtual = {}
        pos = 0
        for s in self.segs:
            if s.virtual:
                virtual[pos] = s
            pos += len(s.text)
        work: list[Span] = []
        done: list[Span] = []
        remove: list[Seg] = []
        dropped = 0
        for sp in spans:
            if sp.new == self.text[sp.start : sp.end]:
                continue
            inside = [i for i in range(sp.start, sp.end) if i in virtual]
            if any(virtual[i].virtual == HARD for i in inside):
                dropped += 1
                continue
            done.append(sp)
            if not inside:
                work.append(sp)
            elif len(sp.new) == sp.end - sp.start and all(
                sp.new[i - sp.start] == self.text[i] for i in inside
            ):  # 공백 위치가 그대로면 공백 요소를 남기고 사이사이만 바꾼다
                a = sp.start
                for i in [*inside, sp.end]:
                    if i > a:
                        work.append(Span(a, i, sp.new[a - sp.start : i - sp.start], sp.kind))
                    a = i + 1
            else:
                first = next(i for i in range(sp.start, sp.end + 1) if i not in virtual)
                if first >= sp.end:
                    done.pop()
                    continue
                remove += [virtual[i] for i in inside]
                work.append(Span(first, sp.end, sp.new, sp.kind))
        if not work:
            return done, dropped
        for seg, new in zip(self.segs, apply_spans_to_segments([s.text for s in self.segs], work)):
            if not seg.virtual and new != seg.text:
                seg.store(new)
        for seg in remove:
            _remove_keep_tail(seg.el)
        return done, dropped


def _remove_keep_tail(el) -> None:
    parent = el.getparent()
    if parent is None:
        return
    if el.tail:
        prev = el.getprevious()
        if prev is not None:
            prev.tail = (prev.tail or "") + el.tail
        else:
            parent.text = (parent.text or "") + el.tail
    parent.remove(el)


class _Para:
    def __init__(self, el, location: str, table):
        self.el, self.location, self.table = el, location, table
        self.streams: dict[str, list[Seg]] = {}
        self.mode = "body"

    def add(self, seg: Seg, stream: str | None = None) -> None:
        if seg.text:
            self.streams.setdefault(stream or self.mode, []).append(seg)

    def barrier(self, stream: str | None = None) -> None:
        segs = self.streams.get(stream or self.mode)
        if segs and segs[-1].virtual != HARD:
            segs.append(Seg(None, None, "\n", HARD))


# 글 안의 특수 요소 → (대신 넣을 문자, 성격)
_VIRTUAL = {
    "tab": ("\t", HARD), "ptab": ("\t", HARD),
    "br": ("\n", HARD), "cr": ("\n", HARD), "lineBreak": ("\n", HARD),
    "noBreakHyphen": ("-", SOFT), "hyphen": ("-", SOFT),
    "nbSpace": ("\u00a0", SOFT), "fwSpace": ("\u3000", SOFT),
}
_SKIP = {"pPr", "rPr", "endParaRPr", "tabs", "tabLst", "linesegarray"}
# 문단 중간에 끼어드는 개체: 앞뒤 글을 한 낱말로 잇지 않는다
_OBJECTS = {
    "drawing", "pict", "object", "tbl", "pic", "container", "rect", "ellipse", "line", "arc",
    "polygon", "curve", "connectLine", "equation", "ole", "chart", "textart", "video", "dutmal", "compose",
}
_STREAM_NOTE = {"body": "", "deleted": " (삭제 표시된 글)", "field": " (필드)"}

# 문단 밖에서 사람이 읽는 글을 담는 자리
_EXTRA_TEXT = {
    "stringParam": "필드·링크 정보", "shapeComment": "그림 설명", "mainText": "덧말", "subText": "덧말",
    "script": "수식", "text": "메모·입력칸", "v": "차트", "t": "글",
}
_EXTRA_ATTR = {
    ("docPr", "descr"): "그림 설명", ("docPr", "title"): "그림 설명",
    ("cNvPr", "descr"): "그림 설명", ("cNvPr", "title"): "그림 설명",
    ("shape", "alt"): "그림 설명", ("textpath", "string"): "워드아트",
    ("compose", "composeText"): "글자 겹침", ("textart", "text"): "글맵시",
    ("fldSimple", "instr"): "필드", ("hyperlink", "tooltip"): "링크 설명",
    ("hlinkClick", "tooltip"): "링크 설명", ("hlinkHover", "tooltip"): "링크 설명",
    ("listItem", "displayText"): "목록 상자", ("Relationship", "Target"): "하이퍼링크 주소",
}
_FONT_ELEMENTS = {"rFonts", "font", "substFont", "latin", "ea", "cs", "sym", "buFont", "altName", "fontface"}


class _Walker:
    """한 XML 파트를 돌며 문단 → Block 을 만든다."""

    def __init__(self, part_label: str, table_base: int):
        self.label = part_label
        self.tables = table_base
        self.count = 0  # 표 밖 문단 수
        self.paras: list[_Para] = []

    def walk(self, el, para: _Para | None = None, table=None) -> None:
        tag = local(el)
        if not tag or tag in _SKIP:
            return
        if tag == "p":
            if table is None and para is None:
                self.count += 1
            para = _Para(el, self._where(table), table)
            self.paras.append(para)
        elif tag == "tbl":
            if para is not None:
                para.barrier()
            self.tables += 1
            self._table(el, self.tables)
            if para is not None:
                para.barrier()
            return
        elif para is not None:
            if tag == "t":
                self._text(el, para)
                return
            if tag == "delText":
                para.add(Seg(el, "text", el.text or ""), "deleted")
                return
            if tag in ("instrText", "delInstrText"):
                para.add(Seg(el, "text", el.text or ""), "field")
                return
            if tag == "fldChar":
                para.barrier("field")
                return
            if tag in _VIRTUAL:
                para.add(Seg(el, None, *_VIRTUAL[tag]))
                return
            if tag == "moveFrom":
                old, para.mode = para.mode, "deleted"
                for child in el:
                    self.walk(child, para, table)
                para.mode = old
                return
            if tag in _OBJECTS:
                para.barrier()
                for child in el:
                    self.walk(child, para, table)
                para.barrier()
                return
        for child in el:
            self.walk(child, para, table)

    def _text(self, el, para: _Para) -> None:
        para.add(Seg(el, "text", el.text or ""))
        for child in el:
            tag = local(child)
            if tag in _VIRTUAL:
                para.add(Seg(child, None, *_VIRTUAL[tag]))
            elif tag == "deleteBegin":
                para.mode = "deleted"
            elif tag == "deleteEnd":
                para.mode = "body"
            para.add(Seg(child, "tail", child.tail or ""))

    def _table(self, tbl, tid: int) -> None:
        row = 0
        for tr in _nearest(tbl, "tr", self):
            col = _grid_before(tr)
            for tc in _nearest(tr, "tc", self):
                addr = tc.find("{*}cellAddr")
                if addr is not None:
                    pos = (tid, _int(addr.get("rowAddr"), row), _int(addr.get("colAddr"), col))
                else:
                    pos = (tid, row, col)
                for child in tc:
                    self.walk(child, None, pos)
                col += _grid_span(tc)
            row += 1

    def _where(self, table) -> str:
        if table is not None:
            return f"{self.label} 표{table[0]} {table[1] + 1}행 {table[2] + 1}열"
        return f"{self.label} {self.count}번째 문단"

    def blocks(self) -> list[Block]:
        out = []
        for p in self.paras:
            for stream, segs in p.streams.items():
                b = Block(segs, p.location + _STREAM_NOTE[stream], p.table if stream == "body" else None, p.el)
                if b.text.strip():
                    out.append(b)
        return out


def _nearest(el, tag: str, walker: _Walker) -> Iterator:
    """감싸는 요소(sdt, ins 등)를 지나 바로 아래 단계의 행/칸. 표 제목(caption) 등은 일반 글로 돈다."""
    for child in el:
        name = local(child)
        if name == tag:
            yield child
        elif name in ("sdt", "sdtContent", "ins", "del", "moveTo", "moveFrom", "customXml", "smartTag"):
            yield from _nearest(child, tag, walker)
        elif name:
            walker.walk(child, None)


def _int(value: str | None, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _val(el, path: str, default: int) -> int:
    found = el.find(path)
    if found is None:
        return default
    return next((_int(v, default) for k, v in found.attrib.items() if k.rpartition("}")[2] == "val"), default)


def _grid_before(tr) -> int:
    return max(0, _val(tr, "{*}trPr/{*}gridBefore", 0))


def _grid_span(tc) -> int:
    return max(1, _val(tc, "{*}tcPr/{*}gridSpan", 1))


def _is_link_or_text(value: str) -> bool:
    return bool(_HUMAN.search(value)) and not (
        value.lower().startswith(("http:", "https:", "http\\:", "https\\:")) and "@" not in value
    )


def _slots(root) -> Iterator[tuple]:
    """모든 글·속성 자리 (요소, 자리 이름, 값)."""
    for el in root.iter():
        if not isinstance(el.tag, str):
            if el.text and el.tag is not etree.Entity:
                yield el, "text", el.text
        else:
            if el.text and not el.text.isspace():
                yield el, "text", el.text
            for name, value in el.attrib.items():
                if value:
                    yield el, name, value
        if el.tail and not el.tail.isspace():
            yield el, "tail", el.tail


def _is_internal_target(el, name: str) -> bool:
    return local(el) == "Relationship" and name == "Target" and el.get("TargetMode") != "External"


class Package:
    """zip 내용. XML 파트는 처음 쓸 때 해석한다."""

    def __init__(self, path: str, kind: str):
        self.kind = kind
        try:
            with open(path, "rb") as f:
                if f.read(8) == _OLE_MAGIC:
                    raise HandlerError(
                        f"암호가 걸려 있거나 {kind} 형식이 아닌 파일입니다. 암호를 풀고 다시 저장한 뒤 시도하세요."
                    )
            self.zip = zipfile.ZipFile(path)
        except zipfile.BadZipFile as e:
            raise HandlerError(f"손상되었거나 {kind} 형식이 아닌 파일입니다.") from e
        except OSError as e:
            raise HandlerError("파일을 열 수 없습니다. 다른 프로그램에서 사용 중인지 확인하세요.") from e
        self.infos = self.zip.infolist()
        self.names = [i.filename for i in self.infos]
        if any(i.flag_bits & 1 for i in self.infos):
            self.close()
            raise HandlerError("암호가 걸린 파일입니다. 암호를 풀고 다시 저장한 뒤 시도하세요.")
        self._trees: dict[str, etree._ElementTree | None] = {}
        self._decl: dict[str, bytes | None] = {}

    def close(self) -> None:
        self.zip.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def read(self, item) -> bytes:
        try:
            return self.zip.read(item)
        except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, OSError, RuntimeError) as e:
            raise HandlerError(f"파일이 손상되어 {self.kind} 내용을 읽을 수 없습니다.") from e

    def tree(self, name: str, required: bool = False):
        """해석한 XML. XML 이 아니거나 깨졌으면 None(필수 파트면 HandlerError)."""
        if name not in self._trees:
            data = self.read(name)
            parser = etree.XMLParser(
                resolve_entities=False, no_network=True, huge_tree=True, remove_blank_text=False, strip_cdata=False
            )
            try:
                tree = etree.parse(io.BytesIO(data), parser)
            except etree.XMLSyntaxError:
                tree = None
            self._trees[name] = tree
            m = _DECL.match(data)
            self._decl[name] = m.group() if m else None
        tree = self._trees[name]
        if tree is None and required:
            raise HandlerError(f"파일이 손상되어 {self.kind} 내용을 읽을 수 없습니다.")
        return tree

    def serialize(self, name: str) -> bytes:
        tree = self._trees[name]
        encoding = tree.docinfo.encoding or "UTF-8"
        if encoding.upper() not in ("UTF-8", "UTF8", "US-ASCII", "ASCII"):
            return etree.tostring(tree, encoding=encoding, xml_declaration=True, standalone=tree.docinfo.standalone)
        # XML 선언은 원본에 적힌 그대로 둔다
        return (self._decl[name] or b"") + etree.tostring(tree, encoding="UTF-8", xml_declaration=False)


def is_xml_name(name: str) -> bool:
    return name.lower().endswith((".xml", ".rels", ".hpf", ".rdf", ".vml"))


def white_png(width: int = 1, height: int = 1) -> bytes:
    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))

    rows = (b"\0" + b"\xff" * width) * height
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows, 9))
        + chunk(b"IEND", b"")
    )


def blank_image(data: bytes) -> bytes | None:
    """같은 크기·같은 형식의 흰 그림. 해석할 수 없는 그림이면 None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        width, height = struct.unpack(">II", data[16:24])
        if 0 < width <= 10000 and 0 < height <= 10000:
            return white_png(width, height)
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            size, fmt = im.size, im.format
        out = io.BytesIO()
        Image.new("RGB", size, "white").save(out, fmt)
        return out.getvalue()
    except Exception:  # 알 수 없는 형식(EMF 등)·손상 그림
        return None


class XmlPackageHandler(Handler):
    """하위 클래스는 parts() 와 metadata() 등만 정한다."""

    kind = "문서"
    main_part = ""  # 없으면 이 형식이 아니다
    human_parts: tuple[str, ...] = ("docProps/core.xml", "docProps/app.xml", "docProps/custom.xml")

    def __init__(self, path, settings, progress=None):
        super().__init__(path, settings, progress)
        self._units: list[TextUnit] | None = None

    # ── 하위 클래스가 정하는 것 ─────────────────────────────
    def parts(self, pkg: Package) -> list[tuple[str, str]]:
        """(파트 이름, 사람이 읽는 위치) 목록. 순서대로 문단을 꺼낸다."""
        raise NotImplementedError

    def check(self, pkg: Package) -> None:
        """암호 여부 확인과 주의사항 추가."""

    def paragraph_changed(self, para) -> None:
        """글이 바뀐 문단의 뒷정리."""

    def clear_people(self, pkg: Package) -> set[str]:
        """문서 속성의 사람 이름을 지우고, 바뀐 파트 이름을 돌려준다."""
        return set()

    def finish(self, pkg: Package, replacer: "Replacer", changed: bool) -> dict[str, bytes | None]:
        """미리보기 등 XML 이 아닌 항목의 새 내용. None 이면 항목을 뺀다."""
        return {}

    # ── 공통 처리 ───────────────────────────────────────────
    def _open(self) -> Package:
        pkg = Package(self.path, self.kind)
        try:
            self.check(pkg)
            if self.main_part not in pkg.names:
                raise HandlerError(f"손상되었거나 {self.kind} 형식이 아닌 파일입니다.")
        except BaseException:
            pkg.close()
            raise
        return pkg

    def warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)

    def _collect(self, pkg: Package) -> list[tuple[str, Block]]:
        """모든 글 자리를 정해진 순서로. extract 와 write 가 똑같이 부른다."""
        out: list[tuple[str, Block]] = []
        parts = self.parts(pkg)
        seen: set[str] = set()
        tables = 0
        try:
            for i, (name, label) in enumerate(parts):
                if name in seen:
                    continue
                seen.add(name)
                self.report_progress("글을 읽는 중", 0.8 * i / max(1, len(parts)))
                tree = pkg.tree(name, required=name == self.main_part)
                if tree is None:
                    self.warn(f"문서의 일부({name})가 손상되어 검사하지 못했습니다.")
                    continue
                walker = _Walker(label, tables)
                walker.walk(tree.getroot())
                tables = walker.tables
                blocks = walker.blocks()
                used = {(s.el, s.name) for b in blocks for s in b.segs if s.name}
                out += [(name, b) for b in blocks]
                out += [(name, b) for b in self._extras(tree, label, used)]
        except RecursionError as e:
            raise HandlerError("문서 구조가 너무 복잡해 처리할 수 없습니다.") from e
        for name in pkg.names:
            if name.endswith(".rels"):
                tree = pkg.tree(name)
                if tree is not None:
                    out += [(name, b) for b in self._extras(tree, "문서", set())]
        return out

    def _extras(self, tree, label: str, used: set) -> Iterable[Block]:
        for el, name, value in _slots(tree.getroot()):
            if (el, name) in used:
                continue
            tag = local(el)
            what = _EXTRA_TEXT.get(tag) if name == "text" else _EXTRA_ATTR.get((tag, name.rpartition("}")[2]))
            if not what or _is_internal_target(el, name) or not _is_link_or_text(value):
                continue
            seg = Seg(el, name, value)
            note = _PICTURE_NOTE.search(value) if what == "그림 설명" else None
            if note:
                if note.group(1).strip():
                    yield _NoteBlock(seg, note.start(1), note.end(1), f"{label} {what}")
                continue
            yield Block([seg], f"{label} {what}")

    def extract(self) -> list[TextUnit]:
        if self._units is None:
            with self._open() as pkg:
                self._units = [
                    TextUnit(uid, b.text, b.location, b.table) for uid, (_, b) in enumerate(self._collect(pkg))
                ]
            self.report_progress("글 읽기 완료", 1.0)
        return self._units

    def write(self, replacer: "Replacer", out_path: str) -> WriteReport:
        out_path = os.fspath(out_path)
        if os.path.exists(out_path) and os.path.samefile(out_path, self.path):
            raise HandlerError("원본 파일에는 덮어쓸 수 없습니다. 다른 이름을 지정하세요.")
        units = self.extract()
        counts: Counter[str] = Counter()
        with self._open() as pkg:
            blocks = self._collect(pkg)
            if [b.text for _, b in blocks] != [u.text for u in units]:
                raise HandlerError("검사한 뒤에 원본 파일이 바뀌었습니다. 다시 검사하세요.")
            dirty: set[str] = set()
            handled: dict[str, set] = {}
            same_text: dict[str, str] = {}
            dropped = 0
            for unit, (name, block) in zip(units, blocks):
                if not isinstance(block, _NoteBlock):  # 일부만 본 설명은 나머지도 훑어야 한다
                    handled.setdefault(name, set()).update((s.el, s.name) for s in block.segs if s.name)
                spans = replacer.spans(unit)
                if not spans:
                    continue
                done, lost = block.apply(spans)
                dropped += lost
                if not done:
                    continue
                dirty.add(name)
                counts.update(s.kind for s in done)
                same_text[unit.text.strip()] = apply_spans(unit.text, done).strip()
                if block.para is not None:
                    self.paragraph_changed(block.para)
            if dropped:
                self.warn(f"탭이나 줄바꿈에 걸쳐 있는 값 {dropped}건은 치환하지 못했습니다. 결과를 확인하세요.")
            self.report_progress("숨은 정보를 정리하는 중", 0.6)
            if self.settings.clear_metadata:
                dirty |= self.clear_people(pkg)
            scrubbed = self._scrub(pkg, replacer, handled, same_text)
            dirty |= scrubbed
            if any(n.startswith(("_xmlsignatures/", "META-INF/signatures")) for n in pkg.names) and dirty:
                self.warn("전자 서명이 있는 문서입니다. 내용이 바뀌어 서명은 더 이상 유효하지 않습니다.")
            self._check_names(pkg, replacer)
            override = self.finish(pkg, replacer, bool(counts or scrubbed))
            for name in dirty:
                if name not in override:
                    override[name] = pkg.serialize(name)
            self.report_progress("저장하는 중", 0.8)
            self._save(pkg, override, out_path)
        self.report_progress("저장 완료", 1.0)
        return WriteReport(out_path, dict(counts), list(self.warnings))

    def _scrub(self, pkg: Package, replacer, handled: dict[str, set], same_text: dict[str, str]) -> set[str]:
        """검토 목록에 없던 자리(속성, 문서 제목, 메타데이터 등)에 남은 승인된 값을 지운다."""
        dirty = set()
        cache: dict[tuple[str, bool], str] = {}

        def clean(text: str, human: bool) -> str:
            key = (text, human)
            if key not in cache:
                new = same_text.get(text.strip()) if human else None
                if new is None:
                    spans = replacer.spans(TextUnit(-1, text))
                    if not human:
                        spans = [s for s in spans if s.kind != "custom" or _HUMAN.search(s.original)]
                    new = apply_spans(text, spans)
                cache[key] = _BAD_XML.sub("", new)
            return cache[key]

        for name in pkg.names:
            if not is_xml_name(name) or name == "[Content_Types].xml":
                continue
            tree = pkg.tree(name)
            if tree is None:
                self.warn(f"문서의 일부({name})를 해석할 수 없어 그대로 두었습니다. 개인정보가 남아 있을 수 있습니다.")
                continue
            used = handled.get(name, ())
            for el, slot, value in list(_slots(tree.getroot())):
                if (el, slot) in used or _NUMBER.fullmatch(value) or _DATE.fullmatch(value):
                    continue
                tag = local(el)
                if tag in _FONT_ELEMENTS and slot != "text" or _is_internal_target(el, slot):
                    continue
                key = slot.rpartition("}")[2]
                if slot == "text":
                    human = tag in _EXTRA_TEXT or name in self.human_parts
                else:
                    human = (tag, key) in _EXTRA_ATTR
                if not human and not _HUMAN.search(value):
                    continue
                new = clean(value, human)
                if new != value:
                    if slot in ("text", "tail"):
                        setattr(el, slot, new)
                    else:
                        el.set(slot, new)
                    dirty.add(name)
        return dirty

    def _check_names(self, pkg: Package, replacer) -> None:
        if any(s.new != s.original for n in pkg.names for s in replacer.spans(TextUnit(-1, n)) if s.kind != "custom"):
            self.warn("문서 안에 들어 있는 파일의 이름에 개인정보가 남아 있습니다.")

    def _save(self, pkg: Package, override: dict[str, bytes | None], out_path: str) -> None:
        folder = os.path.dirname(os.path.abspath(out_path))
        tmp = None
        try:
            os.makedirs(folder, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix="~pii", suffix=".tmp", dir=folder)
            with os.fdopen(fd, "wb") as f, zipfile.ZipFile(f, "w") as out:
                out.comment = pkg.zip.comment
                for info in self.order(pkg.infos):
                    data = override[info.filename] if info.filename in override else pkg.read(info)
                    if data is not None:
                        out.writestr(_copy_info(info), data)
            os.replace(tmp, out_path)
            tmp = None
        except OSError as e:
            raise HandlerError("결과 파일을 저장할 수 없습니다. 폴더 권한이나 남은 용량을 확인하세요.") from e
        finally:
            if tmp and os.path.exists(tmp):
                os.unlink(tmp)

    def order(self, infos: list[zipfile.ZipInfo]) -> list[zipfile.ZipInfo]:
        return infos


def _copy_info(info: zipfile.ZipInfo) -> zipfile.ZipInfo:
    new = zipfile.ZipInfo(info.filename, info.date_time)
    new.compress_type = info.compress_type
    new.external_attr = info.external_attr
    new.internal_attr = info.internal_attr
    new.create_system = info.create_system
    new.comment = info.comment
    return new


class _NoteBlock(Block):
    """긴 설명 중 일부 구간만 검토 대상으로 삼는 묶음."""

    __slots__ = ("full", "a", "b")

    def __init__(self, seg: Seg, a: int, b: int, location: str):
        super().__init__([seg], location)
        self.full, self.a, self.b = seg.text, a, b
        self.text = seg.text[a:b]

    def apply(self, spans: list[Span]) -> tuple[list[Span], int]:
        done = [s for s in spans if s.new != self.text[s.start : s.end]]
        if done:
            self.segs[0].store(self.full[: self.a] + apply_spans(self.text, done) + self.full[self.b :])
        return done, 0


# ── OOXML(docx/pptx) 공통 ────────────────────────────────────

_PEOPLE_ATTRS = {"author", "initials", "userId"}


class OoxmlHandler(XmlPackageHandler):
    _embedded = re.compile(r"^(?:word|ppt)/(?:embeddings|charts/embeddings)/|/afchunk", re.I)
    thumbnail = re.compile(r"^docProps/thumbnail\.", re.I)

    def check(self, pkg: Package) -> None:
        if any(self._embedded.search(n) for n in pkg.names):
            self.warn(
                "문서 안에 삽입된 파일(차트 원본 표, 엑셀 개체 등)의 내용은 검사·치환하지 않았습니다. 직접 확인하세요."
            )

    def clear_people(self, pkg: Package) -> set[str]:
        dirty = set()
        for name, tags in (
            ("docProps/core.xml", {"creator", "lastModifiedBy"}),
            ("docProps/app.xml", {"Company", "Manager"}),
        ):
            tree = pkg.tree(name) if name in pkg.names else None
            for el in tree.iter() if tree is not None else ():
                if local(el) in tags and el.text:
                    el.text = ""
                    dirty.add(name)
        # 메모·변경 내용의 작성자: 필수 속성이라 지우지 않고 가명으로 바꾼다(같은 사람은 같은 가명)
        alias: dict[str, str] = {}
        for name in pkg.names:
            if not name.endswith(".xml") or not name.startswith(("word/", "ppt/")):
                continue
            tree = pkg.tree(name)
            for el in tree.iter(etree.Element) if tree is not None else ():
                tag = local(el)
                for key, value in list(el.attrib.items()):
                    k = key.rpartition("}")[2]
                    if tag in ("cmAuthor", "author") and k == "name":
                        k = "author"
                    if k not in _PEOPLE_ATTRS or not value:
                        continue
                    if k == "initials":
                        new = "A"
                    elif value in alias.values():
                        continue
                    else:
                        new = alias.setdefault(value, f"작성자{len(alias) + 1}")
                    if new != value:
                        el.set(key, new)
                        dirty.add(name)
        return dirty

    def finish(self, pkg, replacer, changed) -> dict[str, bytes | None]:
        out: dict[str, bytes | None] = {}
        for name in pkg.names if changed else ():
            if not self.thumbnail.match(name):
                continue
            out[name] = blank_image(pkg.read(name))
            if out[name] is None:  # EMF 등: 항목과 연결을 함께 뺀다
                tree = pkg.tree("_rels/.rels") if "_rels/.rels" in pkg.names else None
                for rel in list(tree.getroot()) if tree is not None else ():
                    if (rel.get("Target") or "").lstrip("/") == name:
                        tree.getroot().remove(rel)
                        out["_rels/.rels"] = pkg.serialize("_rels/.rels")
        return out


def natural(name: str) -> list:
    return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", name)]


def matching(pkg: Package, pattern: str) -> list[str]:
    rx = re.compile(pattern)
    return sorted((n for n in pkg.names if rx.fullmatch(n)), key=natural)
