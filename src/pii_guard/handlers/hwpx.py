"""한글 hwpx 처리기 (설계 5.1)."""
from __future__ import annotations

import re
import zipfile

from pii_guard.core.types import TextUnit

from .base import HandlerError
from .xmltext import Package, XmlPackageHandler, _VIRTUAL, blank_image, local, matching, white_png

_PRV_TEXT = "Preview/PrvText.txt"
_PRV_LIMIT = 1023


class HwpxHandler(XmlPackageHandler):
    extensions = (".hwpx",)
    kind = "hwpx"
    main_part = "Contents/section0.xml"
    human_parts = ("Contents/content.hpf",)

    def check(self, pkg: Package) -> None:
        if "META-INF/manifest.xml" in pkg.names and b"encryption-data" in pkg.read("META-INF/manifest.xml"):
            raise HandlerError("암호가 걸린 파일입니다. 한글에서 암호를 풀고 다시 저장한 뒤 시도하세요.")
        if any(n.lower().endswith(".ole") for n in pkg.names):
            self.warn("문서 안에 삽입된 개체(차트, 엑셀 표 등)의 내용은 검사·치환하지 않았습니다. 직접 확인하세요.")
        if any("history" in n.lower() for n in pkg.names):
            self.warn("문서 이력이 들어 있습니다. 이전 판에 개인정보가 남아 있을 수 있으니 한글에서 이력을 지우세요.")

    def parts(self, pkg: Package) -> list[tuple[str, str]]:
        sections = matching(pkg, r"Contents/section\d+\.xml")
        out = [(n, "본문" if len(sections) == 1 else f"{i}구역") for i, n in enumerate(sections, 1)]
        out += [(n, "바탕쪽") for n in matching(pkg, r"Contents/masterpage\d+\.xml")]
        out += [(n, "차트") for n in matching(pkg, r"Chart/[^/]+\.xml")]
        return out

    def paragraph_changed(self, para) -> None:
        for seg in para.findall("{*}linesegarray"):  # 한글이 열 때 다시 계산한다
            para.remove(seg)

    def clear_people(self, pkg: Package) -> set[str]:
        dirty = set()
        for name in pkg.names:
            if name == "Contents/content.hpf":
                def hit(el):
                    return local(el) == "creator" or (
                        local(el) == "meta" and (el.get("name") or "").lower() in ("creator", "lastsaveby", "author")
                    )
            elif re.fullmatch(r"Contents/(?:section|masterpage)\d+\.xml", name):
                def hit(el):
                    return local(el) == "stringParam" and el.get("name") == "Author"
            elif name == "Contents/header.xml":
                def hit(el):
                    return local(el) == "trackChangeAuthor"
            else:
                continue
            tree = pkg.tree(name)
            for i, el in enumerate((e for e in tree.iter() if hit(e)) if tree is not None else (), 1):
                if el.text:
                    el.text = ""
                    dirty.add(name)
                if local(el) == "trackChangeAuthor" and el.get("name"):
                    el.set("name", f"작성자{i}")
                    dirty.add(name)
        return dirty

    def finish(self, pkg, replacer, changed) -> dict[str, bytes | None]:
        out: dict[str, bytes | None] = {}
        if _PRV_TEXT in pkg.names:
            raw = pkg.read(_PRV_TEXT)
            encoding = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8"
            old = raw.decode(encoding, "replace")
            if changed or any(s.new != s.original for s in replacer.spans(TextUnit(-1, old))):
                changed = True
                # 옛 미리보기를 고치지 않고, 치환이 끝난 본문에서 새로 만든다(잘린 값·학번도 남지 않게)
                out[_PRV_TEXT] = self._preview(pkg).encode(encoding)
        if changed:
            for name in pkg.names:
                if re.match(r"Preview/.+\.(?:png|jpe?g|bmp|gif)$", name, re.I):
                    out[name] = blank_image(pkg.read(name)) or white_png()
        return out

    @staticmethod
    def _preview(pkg: Package) -> str:
        lines: list[str] = []
        size = 0
        for name in matching(pkg, r"Contents/section\d+\.xml"):
            for p in pkg.tree(name).getroot().iterchildren("{*}p"):
                for line in _para_lines(p):
                    lines.append(line)
                    size += len(line) + 2
                if size >= _PRV_LIMIT:
                    return "\r\n".join(lines)[:_PRV_LIMIT]
        return "\r\n".join(lines)

    def order(self, infos: list[zipfile.ZipInfo]) -> list[zipfile.ZipInfo]:
        first = [i for i in infos if i.filename == "mimetype"]
        for i in first:
            i.compress_type = zipfile.ZIP_STORED
        return first + [i for i in infos if i.filename != "mimetype"]


def _own_text(p) -> str:
    out = []
    deleted = False
    for t in p.iterfind("{*}run/{*}t"):
        if not deleted:
            out.append(t.text or "")
        for child in t:
            tag = local(child)
            if tag in ("deleteBegin", "deleteEnd"):
                deleted = tag == "deleteBegin"
            if not deleted:
                out.append(_VIRTUAL.get(tag, ("",))[0].replace("\n", " "))
                out.append(child.tail or "")
    return "".join(out)


def _para_lines(p) -> list[str]:
    """한글의 미리보기 형식: 표는 한 행을 <칸><칸> 한 줄로."""
    lines = []
    for tbl in p.iterfind("{*}run/{*}tbl"):
        for tr in tbl.iterfind("{*}tr"):
            cells = (
                " ".join(" ".join(_para_lines(q)) for q in tc.iterfind("{*}subList/{*}p"))
                for tc in tr.iterfind("{*}tc")
            )
            lines.append("".join(f"<{c}>" for c in cells))
    text = _own_text(p)
    if text or not lines:
        lines.append(text)
    return lines

