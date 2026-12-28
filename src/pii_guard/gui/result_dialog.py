"""치환 결과 요약 창과 도움말 문구."""
from __future__ import annotations

import os
from html import escape

from PySide6.QtWidgets import QDialog, QHBoxLayout, QPushButton, QTextBrowser, QVBoxLayout

from pii_guard.core.types import KIND_LABELS, KINDS

from .workers import ApplyResult

LIMITS = (
    "<b>파일 이름은 바꾸지 않습니다.</b> 파일 이름에 이름이나 번호가 있으면 직접 바꿔 주세요.",
    "<b>손글씨, 서명, 도장, 사진(얼굴), 그림 속 글자는 가리지 않습니다.</b> "
    "스캔한 PDF는 인쇄된 글자만 글자 인식으로 처리합니다. 서명이나 도장만 보고도 누구인지 알 수 있으면 직접 가려 주세요.",
    "영어·한자 이름, 5글자 이상 이름은 자동으로 찾지 못합니다. [이름 직접 추가]를 쓰세요.",
    "엑셀이 숫자로 저장해 앞의 0이 없어진 전화번호(예: 1012345678), 이미 일부가 가려진 전화번호는 찾지 못합니다.",
)

SCAN_NOTICE = (
    "<b>스캔(그림) 문서가 있습니다.</b> 글자 인식은 틀릴 수 있으므로 결과 파일을 반드시 "
    "처음부터 끝까지 눈으로 확인하세요. <b>손글씨·서명·도장은 그대로 남고</b>, "
    "서명이나 도장이 겹친 글자는 읽지 못해 남을 수 있습니다."
)


def uses_ocr(warnings: list[str]) -> bool:
    return any("OCR" in w or "글자 인식" in w or "스캔" in w for w in warnings)


def limits_html() -> str:
    return "<ul>" + "".join(f"<li>{x}</li>" for x in LIMITS) + "</ul>"


def summary_html(results: list[ApplyResult], skipped: list[tuple[str, str]], cancelled: bool) -> str:
    """results: 저장을 시도한 파일, skipped: (경로, 이유) 처리하지 못한 파일."""
    done = [r for r in results if not r.error]
    failed = len(results) - len(done) + len(skipped)
    head = f"{len(done)}개 파일을 만들었습니다."
    if cancelled:
        head = "취소했습니다. " + head
    parts = [
        f"<h3>{head}</h3>",
        "<p style='color:#a05a00'>파일 이름은 바뀌지 않으며, 손글씨·서명·도장·사진과 그림 속 글자는 가리지 않습니다. "
        "맨 아래 '꼭 확인하세요'를 읽어 주세요.</p>",
    ]
    if failed:
        parts.append(f"<p style='color:#b00020'><b>{failed}개 파일은 처리하지 못했습니다. 아래를 확인하세요.</b></p>")
    if any(uses_ocr(r.warnings) for r in done):
        parts.append(f"<p style='color:#a05a00'>{SCAN_NOTICE}</p>")

    for r in results:
        parts.append(f"<hr><p><b>{escape(os.path.basename(r.path))}</b><br>")
        if r.error:
            parts.append(f"<span style='color:#b00020'>실패: {escape(r.error)}</span></p>")
        else:
            total = sum(r.replaced.values())
            if total:
                order = [k for k in KINDS if r.replaced.get(k)]
                detail = ", ".join(f"{KIND_LABELS[k]} {r.replaced[k]}건" for k in order)
                parts.append(f"바꾼 곳 {total}건 ({detail})<br>")
            else:
                parts.append(
                    "<span style='color:#a05a00'>바꾼 곳이 없습니다. 개인정보가 남아 있지 않은지 확인하세요.</span><br>"
                )
            parts.append(f"저장: {escape(r.out_path)}</p>")
        if r.warnings:
            parts.append(
                "<ul>" + "".join(f"<li style='color:#a05a00'>{escape(w)}</li>" for w in r.warnings) + "</ul>"
            )
    for path, reason in skipped:
        parts.append(
            f"<hr><p><b>{escape(os.path.basename(path))}</b><br>"
            f"<span style='color:#b00020'>결과 파일 없음: {escape(reason)}</span></p>"
        )
    parts.append("<hr><p><b>꼭 확인하세요</b></p>" + limits_html())
    return "".join(parts)


class ResultDialog(QDialog):
    def __init__(self, title: str, html: str, folder: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.folder = folder
        layout = QVBoxLayout(self)
        self.browser = QTextBrowser()
        self.browser.setHtml(html)
        layout.addWidget(self.browser)
        row = QHBoxLayout()
        row.addStretch()
        self.open_button = None
        if folder:
            self.open_button = QPushButton("결과 폴더 열기")
            self.open_button.setObjectName("primary")
            self.open_button.clicked.connect(self.open_folder)
            row.addWidget(self.open_button)
        close = QPushButton("닫기")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        layout.addLayout(row)
        self.resize(680, 520)

    def open_folder(self) -> None:
        if os.path.isdir(self.folder):
            os.startfile(self.folder)
