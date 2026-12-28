"""HWP 복합 파일(OLE) 읽기·새로 만들기, 문서 요약 정보, 미리보기, 잔존 문자열 검사."""
from __future__ import annotations

import os
import struct
import zlib
from collections.abc import Iterable
from dataclasses import dataclass, field

import olefile

NULL_CLSID = "00000000-0000-0000-0000-000000000000"


# ---------------------------------------------------------------- 복합 파일

@dataclass
class Node:
    name: str
    data: bytes | None = None  # None 이면 저장소(폴더)
    clsid: str = ""
    state: int = 0
    children: list["Node"] = field(default_factory=list)


class Container:
    """복합 파일 전체를 메모리로 읽어 둔 것. 스트림 경로는 'BodyText/Section0' 꼴."""

    def __init__(self, root: Node):
        self.root = root

    @classmethod
    def read(cls, path: str) -> "Container":
        with olefile.OleFileIO(path) as ole:
            def load(entry, prefix):
                node = Node(entry.name, None, entry.clsid or "", entry.dwUserFlags)
                for kid in sorted(entry.kids, key=lambda e: e.sid):
                    if kid.entry_type == olefile.STGTY_STREAM:
                        with ole.openstream([*prefix, kid.name]) as f:
                            node.children.append(Node(kid.name, f.read()))
                    else:
                        node.children.append(load(kid, [*prefix, kid.name]))
                return node
            return cls(load(ole.root, []))

    def streams(self) -> list[tuple[str, Node]]:
        def walk(node, prefix):
            for c in node.children:
                if c.data is None:
                    yield from walk(c, prefix + c.name + "/")
                else:
                    yield prefix + c.name, c
        return list(walk(self.root, ""))

    def find(self, path: str) -> Node | None:
        node = self.root
        for part in path.split("/"):
            node = next((c for c in node.children if c.name.lower() == part.lower()), None)
            if node is None:
                return None
        return node

    def write(self, path: str) -> None:
        """빈 복합 파일을 새로 만들어 모두 옮긴다.

        제자리에서 스트림을 고치면 해제된 섹터에 예전(압축된) 내용이 남아 복구될 수 있으므로 쓰지 않는다.
        """
        import pythoncom
        import pywintypes
        from win32com import storagecon as sc

        mode = sc.STGM_CREATE | sc.STGM_READWRITE | sc.STGM_SHARE_EXCLUSIVE | sc.STGM_DIRECT

        def fill(stg, node):
            if node.clsid and node.clsid != NULL_CLSID:
                stg.SetClass(pywintypes.IID("{" + node.clsid.strip("{}") + "}"))
            if node.state:
                stg.SetStateBits(node.state, 0xFFFFFFFF)
            for c in node.children:
                if c.data is None:
                    fill(stg.CreateStorage(c.name, mode, 0, 0), c)
                else:
                    st = stg.CreateStream(c.name, mode, 0, 0)
                    if c.data:
                        st.Write(c.data)
            stg.Commit(0)

        fill(pythoncom.StgCreateDocfile(os.path.abspath(path), mode, 0), self.root)


# ---------------------------------------------------------------- 압축

def inflate(data: bytes) -> tuple[bytes, bytes]:
    """raw deflate 를 푼다. (내용, 뒤에 붙은 바이트)"""
    d = zlib.decompressobj(-15)
    out = d.decompress(data) + d.flush()
    if not d.eof:
        raise zlib.error("incomplete stream")
    return out, d.unused_data


def deflate(data: bytes, old_tail: bytes = b"") -> bytes:
    """raw deflate. 한글은 뒤에 CRC32 와 원래 크기(gzip 꼬리)를 붙이므로 있었으면 새로 계산해 붙인다."""
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    out = c.compress(data) + c.flush()
    if len(old_tail) >= 8:
        out += struct.pack("<II", zlib.crc32(data), len(data) & 0xFFFFFFFF)
    return out


# ---------------------------------------------------------------- 문서 요약 정보

SUMMARY = "\x05HwpSummaryInformation"
PID_TITLE, PID_AUTHOR, PID_LAST_AUTHOR = 2, 4, 8


def _summary_parts(data: bytes):
    if data[:2] != b"\xfe\xff" or struct.unpack_from("<I", data, 24)[0] != 1:
        raise ValueError("지원하지 않는 속성 집합")
    (base,) = struct.unpack_from("<I", data, 44)
    size, count = struct.unpack_from("<II", data, base)
    if base + size > len(data) or count > 1000:
        raise ValueError("속성 집합 크기 오류")
    props = [struct.unpack_from("<II", data, base + 8 + i * 8) for i in range(count)]
    cuts = sorted(off for _, off in props) + [size]
    values = []
    for pid, off in props:
        end = next(c for c in cuts if c > off)
        values.append((pid, data[base + off : base + end]))
    return data[:base], values


def _prop_text(value: bytes) -> str | None:
    if len(value) < 8 or struct.unpack_from("<H", value)[0] != 0x1F:
        return None
    (n,) = struct.unpack_from("<I", value, 4)
    if 8 + n * 2 > len(value):
        raise ValueError("속성 문자열 길이 오류")
    return value[8 : 8 + n * 2].decode("utf-16-le", "replace").rstrip("\0")


def summary_texts(data: bytes) -> dict[int, str]:
    return {pid: t for pid, v in _summary_parts(data)[1] if pid > 1 and (t := _prop_text(v))}


def summary_replace(data: bytes, new: dict[int, str]) -> bytes:
    """문자열 속성을 바꿔 속성 집합을 다시 만든다. 나머지 속성 값은 바이트 그대로."""
    head, values = _summary_parts(data)
    body, table = b"", b""
    start = 8 + len(values) * 8
    for pid, v in values:
        if pid in new and _prop_text(v) is not None:
            raw = (new[pid] + "\0").encode("utf-16-le")
            v = v[:4] + struct.pack("<I", len(raw) // 2) + raw
        v += b"\0" * (-len(v) % 4)
        table += struct.pack("<II", pid, start + len(body))
        body += v
    return head + struct.pack("<II", start + len(body), len(values)) + table + body


# ---------------------------------------------------------------- 미리보기 그림

def blank_preview(old: bytes) -> bytes:
    """원래와 같은 크기의 흰 그림."""
    if old[:4] == b"GIF8":
        return (b"GIF89a\x01\0\x01\0\x80\0\0\xff\xff\xff\xff\xff\xff,\0\0\0\0\x01\0\x01\0\0\x02\x02D\x01\0;")
    w, h = 724, 1024
    if old[:8] == b"\x89PNG\r\n\x1a\n" and len(old) >= 24:
        ow, oh = struct.unpack_from(">II", old, 16)
        if 0 < ow <= 4096 and 0 < oh <= 4096:
            w, h = ow, oh

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    rows = (b"\0" + b"\xff" * (w * 3)) * h
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


# ---------------------------------------------------------------- 잔존 검사

def _encodings(value: str) -> set[bytes]:
    out = {value.encode("utf-16-le"), value.encode("utf-8")}
    try:
        out.add(value.encode("cp949"))
    except UnicodeEncodeError:
        pass
    return out


def find_traces(path: str, values: Iterable[str], deep: bool = False) -> list[tuple[str, str]]:
    """결과 파일에 남은 금지 문자열 [(어디, 값)].

    모든 스트림(압축은 풀어서)과 파일 바이트를 뒤진다. deep 이면 64바이트 경계마다
    raw deflate 풀기를 시도해, 해제된 섹터에 남은 압축 조각도 찾는다.
    """
    needles = [(v, e) for v in dict.fromkeys(values) if v for e in _encodings(v)]
    hits: list[tuple[str, str]] = []

    def look(where: str, blob: bytes) -> None:
        for v, e in needles:
            if e in blob and (where, v) not in hits:
                hits.append((where, v))

    for name, node in Container.read(path).streams():
        look(name, node.data)
        for body in _try_inflate(node.data):
            look(name + " (압축 해제)", body)
    with open(path, "rb") as f:
        raw = f.read()
    look("파일 바이트", raw)
    if deep:
        for off in range(0, len(raw), 64):
            d = zlib.decompressobj(-15)
            got = b""
            try:
                for i in range(off, len(raw), 64):  # 조각이 끊겨도 앞부분은 확인
                    got += d.decompress(raw[i : i + 64])
                    if d.eof:
                        break
            except zlib.error:
                pass
            if len(got) >= 4:
                look(f"섹터 0x{off:x} 압축 조각", got)
    return hits


def _try_inflate(data: bytes):
    for wbits in (-15, 15):
        try:
            d = zlib.decompressobj(wbits)
            yield d.decompress(data) + d.flush()
        except zlib.error:
            pass
