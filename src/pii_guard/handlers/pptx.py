"""파워포인트 pptx 처리기 (설계 5.1)."""
from __future__ import annotations

import posixpath

from .xmltext import OoxmlHandler, Package, matching


def _targets(pkg: Package, part: str) -> dict[str, str]:
    """관계 id → 파트 이름."""
    folder, base = posixpath.split(part)
    rels = f"{folder}/_rels/{base}.rels"
    tree = pkg.tree(rels) if rels in pkg.names else None
    if tree is None:
        return {}
    return {
        r.get("Id") or "": posixpath.normpath(posixpath.join("/" + folder, r.get("Target") or "")).lstrip("/")
        for r in tree.getroot()
        if isinstance(r.tag, str)
    }


class PptxHandler(OoxmlHandler):
    extensions = (".pptx",)
    kind = "pptx"
    main_part = "ppt/presentation.xml"

    def parts(self, pkg: Package) -> list[tuple[str, str]]:
        targets = _targets(pkg, self.main_part)
        ordered = []
        for el in pkg.tree(self.main_part, required=True).iter("{*}sldId"):
            rid = next((v for k, v in el.attrib.items() if k.startswith("{") and k.endswith("}id")), "")
            if targets.get(rid) in pkg.names:
                ordered.append(targets[rid])
        rest = [n for n in matching(pkg, r"ppt/slides/[^/]+\.xml") if n not in ordered]
        out: list[tuple[str, str]] = []
        for i, name in enumerate(ordered + rest, 1):
            out.append((name, f"슬라이드 {i}"))
            for target in _targets(pkg, name).values():
                if target in pkg.names and target.startswith("ppt/notesSlides/"):
                    out.append((target, f"슬라이드 {i} 노트"))
        for pattern, label in (
            (r"ppt/notesSlides/[^/]+\.xml", "노트"),
            (r"ppt/comments/[^/]+\.xml", "메모"),
            (r"ppt/charts/chart[^/]*\.xml", "차트"),
            (r"ppt/diagrams/(?:data|drawing)[^/]*\.xml", "다이어그램"),
            (r"ppt/(?:slideMasters|slideLayouts|notesMasters|handoutMasters)/[^/]+\.xml", "마스터"),
        ):
            out += [(n, label) for n in matching(pkg, pattern)]
        return out
