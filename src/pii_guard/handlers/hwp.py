"""한글 5.x 바이너리(.hwp) 처리기 (설계 5.5). 한글이 설치되어 있지 않아도 동작한다."""
from __future__ import annotations

import os
import re
import struct
import tempfile
import zlib
from collections import Counter
from dataclasses import dataclass

import olefile

from pii_guard.core.segments import apply_spans, clean_spans
from pii_guard.core.types import Span, TextUnit

from . import hwp_ole as ole
from . import hwp_records as rec
from .base import Handler, HandlerError, WriteReport

_COMPRESSED, _PASSWORD, _DISTRIBUTION, _DRM = 1 << 0, 1 << 1, 1 << 2, 1 << 4
_HISTORY, _SIGNED, _CERT_ENCRYPTED, _CERT_DRM = 1 << 6, 1 << 7, 1 << 8, 1 << 10
_LITERAL_KINDS = {"rrn", "phone", "email", "student_no"}
_SECTION = re.compile(r"bodytext/section(\d+)$", re.I)
_DAMAGED = "손상되었거나 올바르지 않은 한글(HWP) 문서입니다."


@dataclass
class _Stream:
    node: ole.Node
    records: list[rec.Record]
    tail: bytes  # 압축 뒤에 붙어 있던 바이트
    original: bytes  # 푼 내용


class HwpHandler(Handler):
    extensions = (".hwp",)

    def __init__(self, path, settings, progress=None):
        super().__init__(path, settings, progress)
        self._units: list[TextUnit] | None = None

    # ------------------------------------------------------------ 읽기

    def _load(self) -> None:
        """파일을 새로 읽어 해석한다. write 가 고친 내용이 다음 호출에 남지 않도록 매번 새로 만든다."""
        try:
            with open(self.path, "rb") as f:
                head = f.read(32)
        except OSError as e:
            raise HandlerError(f"파일을 열 수 없습니다: {e.strerror or e}") from e
        if head[:4] == b"PK\x03\x04":
            raise HandlerError("확장자는 hwp 이지만 실제로는 hwpx 문서입니다. 확장자를 .hwpx 로 바꾼 뒤 다시 추가하세요.")
        if head.startswith(b"HWP Document File V"):
            raise HandlerError("한글 3.x 이하의 옛 문서입니다. 한글에서 새 형식(hwp 또는 hwpx)으로 저장한 뒤 다시 시도하세요.")
        if head[:8] != olefile.MAGIC:
            raise HandlerError(_DAMAGED)
        try:
            self._box = ole.Container.read(self.path)
            self._parse()
        except HandlerError:
            raise
        except Exception as e:  # 손상 문서는 어디서든 깨질 수 있다
            raise HandlerError(f"{_DAMAGED} ({e})") from e

    def _parse(self) -> None:
        box = self._box
        header = box.find("FileHeader")
        if header is None or not (header.data or b"").startswith(b"HWP Document File") or len(header.data) < 40:
            raise HandlerError(_DAMAGED)
        version, flags = struct.unpack_from("<II", header.data, 32)
        if flags & (_PASSWORD | _CERT_ENCRYPTED):
            raise HandlerError("암호가 걸린 한글 문서입니다. 한글에서 암호를 해제한 뒤 다시 시도하세요.")
        if flags & _DISTRIBUTION or box.find("ViewText") is not None:
            raise HandlerError("배포용 한글 문서는 내용을 고칠 수 없습니다. 배포용으로 만들기 전의 원본 문서를 사용하세요.")
        if flags & (_DRM | _CERT_DRM):
            raise HandlerError("보안(DRM)이 적용된 한글 문서입니다. 보안을 해제한 뒤 다시 시도하세요.")
        if version >> 24 != 5:
            raise HandlerError("지원하지 않는 버전의 한글 문서입니다.")
        self._flags = flags

        found = []
        for name, node in box.streams():
            m = _SECTION.match(name)
            if m:
                found.append((int(m[1]), node))
        if not found:
            raise HandlerError(_DAMAGED)
        self._sections = [self._read(n) for _, n in sorted(found, key=lambda x: x[0])]
        info = box.find("DocInfo")
        self._docinfo = self._read(info) if info is not None else None

        self._paras: list[rec.Paragraph] = []
        self._hidden: list[rec.HiddenText] = []
        table = 0
        for s in self._sections:
            paras, table = rec.walk_paragraphs(s.records, table)
            self._paras += paras
            self._hidden += rec.hidden_texts(s.records)

        self._props: dict[int, str] = {}
        self._summary = box.find(ole.SUMMARY)
        self._summary_ok = self._summary is None
        if self._summary is not None:
            try:
                self._props = ole.summary_texts(self._summary.data)
                self._summary_ok = True
            except (ValueError, struct.error, StopIteration):
                pass

    def _read(self, node: ole.Node) -> _Stream:
        data, tail = ole.inflate(node.data) if self._flags & _COMPRESSED else (node.data, b"")
        return _Stream(node, rec.parse_records(data), tail, data)

    def extract(self) -> list[TextUnit]:
        if self._units is None:
            self.report_progress("한글 문서 읽는 중", 0.0)
            self._load()
            self._units = [u for _, u in self._make_units()]
            self.report_progress("한글 문서 읽기 완료", 1.0)
        return self._units

    def _make_units(self) -> list[tuple[object, TextUnit]]:
        """(출처, unit) 목록. 출처는 Paragraph | HiddenText | 속성 번호(int)."""
        out: list[tuple[object, TextUnit]] = []

        def add(source, text, location, table=None):
            out.append((source, TextUnit(len(out), text, location, table)))

        numbers: Counter = Counter()
        for p in self._paras:
            numbers[p.region] += 1
            text = p.plain
            if not text.strip():
                continue
            if p.table:
                t, r, c = p.table
                where = f"표{t + 1} {r + 1}행 {c + 1}열"
                if p.region:
                    where = f"{p.region} {where}"
            else:
                where = p.region or f"본문 {numbers['']}번째 문단"
            add(p, text, where, p.table)

        # 화면에 바로 보이지 않는 글: 본문에 이미 있는 내용이면 목록에 겹쳐 넣지 않는다(치환은 항상 한다)
        body = "\n".join(u.text for _, u in out)
        for h in self._hidden:
            text = _expose(h)
            if text and text not in body and _mail(text) not in body:
                add(h, text, h.what)
        for pid, text in self._props.items():
            if pid in (ole.PID_AUTHOR, ole.PID_LAST_AUTHOR) or pid not in (2, 3, 5, 6) or text.strip() in body:
                continue
            add(pid, text, "문서 속성")
        return out

    # ------------------------------------------------------------ 쓰기

    def write(self, replacer, out_path: str) -> WriteReport:
        out_path = os.path.abspath(os.fspath(out_path))
        if os.path.normcase(out_path) == os.path.normcase(os.path.abspath(self.path)) or (
            os.path.exists(out_path) and os.path.samefile(out_path, self.path)
        ):
            raise HandlerError("원본 파일에는 덮어쓸 수 없습니다. 다른 이름이나 폴더를 지정하세요.")
        self.extract()
        self.report_progress("개인정보 치환 중", 0.1)
        self._load()
        warnings = list(self.warnings)
        replaced: Counter = Counter()
        literals: dict[str, str] = {}  # 원래 표기 -> 치환 (형식만으로 확실한 항목)
        names: set[str] = set()
        dropped = 0

        handled: set[int] = set()
        prop_new: dict[int, str] = {}
        for source, unit in self._make_units():
            spans = clean_spans(replacer.spans(unit), len(unit.text))
            spans = [s for s in spans if s.new != unit.text[s.start : s.end]]
            if isinstance(source, rec.Paragraph):
                kept = []
                for s in spans:
                    edits, bad = rec.plan_edits(source.segments, [s])
                    dropped += bad
                    if edits:
                        kept.append((s, edits))
                source.apply([e for _, es in kept for e in es])
                spans = [s for s, _ in kept]
            for s in spans:
                old = unit.text[s.start : s.end]
                replaced[s.kind] += 1
                if s.kind in _LITERAL_KINDS:
                    literals[old] = s.new
                elif s.kind == "name" and len(old) >= 3:
                    names.add(old)
            if isinstance(source, rec.HiddenText):
                handled.add(id(source))
                if spans:
                    source.replace(apply_spans(source.text, spans))
            elif isinstance(source, int):
                prop_new[source] = apply_spans(unit.text, spans)

        def scrub(text: str) -> str:
            spans = [s for s in replacer.spans(TextUnit(-1, text)) if s.new != text[s.start : s.end]]
            text = apply_spans(text, spans)
            for old in sorted(literals, key=len, reverse=True):
                text = text.replace(old, literals[old])
            return text

        def scrub_hidden(items) -> None:
            for h in items:
                new = scrub(h.text)
                if new != h.text:
                    h.replace(new)

        scrub_hidden(self._hidden)
        if self._docinfo:
            for h in rec.hidden_texts(self._docinfo.records, section=False):
                if h.record.tag == rec.TRACK_CHANGE_AUTHOR and self.settings.clear_metadata:
                    h.replace("O" * rec.units_len(h.text))
                elif (new := scrub(h.text)) != h.text:
                    h.replace(new)

        for s in [*self._sections, *([self._docinfo] if self._docinfo else [])]:
            data = rec.serialize_records(s.records)
            if data != s.original:
                s.node.data = ole.deflate(data, s.tail) if self._flags & _COMPRESSED else data

        self._write_summary(prop_new, scrub, literals, warnings)
        self._write_preview()
        self._clean_other_streams(literals, names, warnings)
        if dropped:
            warnings.append(f"탭이나 줄바꿈에 걸친 {dropped}건은 치환하지 못했습니다. 결과를 확인하세요.")

        self.report_progress("파일 저장 중", 0.7)
        self._save(out_path)
        self.report_progress("결과 확인 중", 0.9)
        left = ole.find_traces(out_path, [*literals, *names])
        if left:
            where = ", ".join(dict.fromkeys(w for w, _ in left))
            warnings.append(f"치환한 값과 같은 글자가 결과 파일의 일부({where})에 남아 있을 수 있습니다. 배포 전에 확인하세요.")
        self.report_progress("완료", 1.0)
        return WriteReport(out_path, dict(replaced), warnings)

    def _write_summary(self, prop_new, scrub, literals, warnings) -> None:
        node = self._summary
        if node is None:
            return
        if not self._summary_ok:
            node.data = _scrub_binary(node.data, literals)
            if self.settings.clear_metadata:
                warnings.append("문서 속성(작성자 등)을 해석하지 못해 지우지 못했습니다. 한글의 [문서 정보]에서 확인하세요.")
            return
        new = {}
        for pid, text in self._props.items():
            if self.settings.clear_metadata and pid in (ole.PID_AUTHOR, ole.PID_LAST_AUTHOR):
                new[pid] = ""
            else:
                new[pid] = scrub(prop_new.get(pid, text))
        new = {pid: t for pid, t in new.items() if t != self._props[pid]}
        if new:
            node.data = ole.summary_replace(node.data, new)

    def _write_preview(self) -> None:
        """미리보기 글은 치환된 본문으로 새로 쓰고, 첫 쪽 그림은 흰 그림으로 바꾼다."""
        node = self._box.find("PrvText")
        if node is not None and node.data is not None:
            size = len(node.data) // 2
            parts: list[str] = []
            row = None
            total = 0
            for p in self._paras:
                if p.region:
                    continue
                text = p.plain.replace("\n", " ").replace("\t", " ")
                if p.segments and not text.strip():  # 표·그림 자리만 있는 문단
                    continue
                if p.table:
                    if row is not None and row != p.table[:2]:
                        parts.append("\r\n")
                    parts.append(f"<{text}>")
                    row = p.table[:2]
                else:
                    parts.append(("\r\n" if row is not None else "") + text + "\r\n")
                    row = None
                total += len(parts[-1])
                if total > size:
                    break
            cut = "".join(parts).encode("utf-16-le", "surrogatepass")[: size * 2]
            node.data = cut.decode("utf-16-le", "ignore").encode("utf-16-le")
        node = self._box.find("PrvImage")
        if node is not None and node.data:
            node.data = ole.blank_preview(node.data)

    def _clean_other_streams(self, literals, names, warnings) -> None:
        box = self._box
        history = box.find("DocHistory")
        if history is not None:  # 예전 판의 본문이 통째로 들어 있다
            box.root.children.remove(history)
            header = box.find("FileHeader")
            flags = struct.pack("<I", self._flags & ~_HISTORY)
            header.data = header.data[:36] + flags + header.data[40:]
            warnings.append("문서 이력(이전 버전)에 원래 내용이 들어 있어 이력을 삭제했습니다.")
        if self._flags & _SIGNED:
            warnings.append("전자 서명이 있는 문서입니다. 내용이 바뀌어 서명은 더 이상 유효하지 않습니다.")
        values = {**literals, **{n: "O" * len(n) for n in names}}
        embedded = False
        for name, node in box.streams():
            top = name.split("/")[0].lower()
            if top in ("bodytext", "docinfo", "fileheader", "prvtext", "prvimage") or node is self._summary:
                continue
            if top == "bindata":
                embedded = embedded or name.lower().endswith(".ole")
                continue
            new = _scrub_binary(node.data, values)
            if new == node.data and node.data:  # 스크립트 등은 압축되어 있다
                try:
                    body, tail = ole.inflate(node.data)
                except zlib.error:
                    continue
                clean = _scrub_binary(body, values)
                if clean != body:
                    new = ole.deflate(clean, tail)
            node.data = new
        if embedded:
            warnings.append("문서에 포함된 개체(엑셀 표, 차트 등) 안의 글은 검사·치환하지 않았습니다. 직접 확인하세요.")

    def _save(self, out_path: str) -> None:
        folder = os.path.dirname(out_path)
        tmp = None
        try:
            os.makedirs(folder, exist_ok=True)
            fd, tmp = tempfile.mkstemp(suffix=".tmp", prefix="~hwp", dir=folder)
            os.close(fd)
            self._box.write(tmp)
            os.replace(tmp, out_path)
        except Exception as e:  # pythoncom.com_error 는 OSError 가 아니다
            if tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            raise HandlerError(f"결과 파일을 저장할 수 없습니다: {out_path} ({e})") from e


def _expose(h: rec.HiddenText) -> str:
    """검사 목록에 보일 글(원래와 글자 위치가 같아야 한다). 보일 필요가 없으면 빈 문자열."""
    if not h.what:
        return ""
    if h.what in ("하이퍼링크 주소", "필드 정보") and not re.search(r"@|\d{3}", h.text):
        return ""
    # "원본 그림의 이름: 로고.jpg" 의 '이름:' 이 사람 이름 라벨로 읽히지 않게 한다
    return h.text.replace("그림의 이름:", "그림의 파일:")


def _mail(text: str) -> str:
    m = re.match(r"mailto:([^;?]+)", text, re.I)
    return m[1] if m else text


def _scrub_binary(data: bytes, values: dict[str, str]) -> bytes:
    """구조를 모르는 스트림: UTF-16LE 로 적힌 값을 같은 길이로 덮어쓴다."""
    for old in sorted(values, key=len, reverse=True):
        new = rec.fit(values[old], rec.units_len(old))
        data = data.replace(old.encode("utf-16-le"), new.encode("utf-16-le"))
    return data
