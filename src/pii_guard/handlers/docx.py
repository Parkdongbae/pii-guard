"""워드 docx 처리기 (설계 5.1)."""
from __future__ import annotations

from .xmltext import OoxmlHandler, Package, matching


class DocxHandler(OoxmlHandler):
    extensions = (".docx",)
    kind = "docx"
    main_part = "word/document.xml"

    def parts(self, pkg: Package) -> list[tuple[str, str]]:
        out = [(self.main_part, "본문")]
        for pattern, label in (
            (r"word/header\d*\.xml", "머리글"),
            (r"word/footer\d*\.xml", "바닥글"),
            (r"word/footnotes\d*\.xml", "각주"),
            (r"word/endnotes\d*\.xml", "미주"),
            (r"word/comments\d*\.xml", "메모"),
            (r"word/glossary/document\d*\.xml", "문서 블록"),
            (r"word/charts/chart\d*\.xml", "차트"),
            (r"word/diagrams/(?:data|drawing)\d*\.xml", "다이어그램"),
        ):
            out += [(n, label) for n in matching(pkg, pattern)]
        return out
