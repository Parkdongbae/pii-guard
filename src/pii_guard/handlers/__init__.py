"""파일 처리기 등록표. 무거운 모듈(pymupdf, OCR)은 실제로 쓸 때 불러온다."""
from __future__ import annotations

import importlib
import os

from pii_guard.core.settings import Settings

from .base import (
    Handler,
    HandlerError,
    Progress,
    UnsupportedFormat,
    WriteReport,
    default_output_path,
)

HANDLERS: dict[str, tuple[str, str]] = {
    ".hwpx": ("pii_guard.handlers.hwpx", "HwpxHandler"),
    ".hwp": ("pii_guard.handlers.hwp", "HwpHandler"),
    ".xlsx": ("pii_guard.handlers.xlsx", "XlsxHandler"),
    ".xlsm": ("pii_guard.handlers.xlsx", "XlsxHandler"),
    ".xls": ("pii_guard.handlers.xls", "XlsHandler"),
    ".docx": ("pii_guard.handlers.docx", "DocxHandler"),
    ".pptx": ("pii_guard.handlers.pptx", "PptxHandler"),
    ".txt": ("pii_guard.handlers.textfile", "TextFileHandler"),
    ".csv": ("pii_guard.handlers.textfile", "TextFileHandler"),
    ".pdf": ("pii_guard.handlers.pdf", "PdfHandler"),
}

SUPPORTED_EXTENSIONS = tuple(HANDLERS)


def is_supported(path: str) -> bool:
    return os.path.splitext(os.fspath(path))[1].lower() in HANDLERS


def get_handler(path: str, settings: Settings, progress: Progress | None = None) -> Handler:
    ext = os.path.splitext(os.fspath(path))[1].lower()
    entry = HANDLERS.get(ext)
    if entry is None:
        raise UnsupportedFormat(f"지원하지 않는 파일 형식입니다: {ext or '(확장자 없음)'}")
    module, cls = entry
    return getattr(importlib.import_module(module), cls)(os.fspath(path), settings, progress)


__all__ = [
    "HANDLERS",
    "Handler",
    "HandlerError",
    "SUPPORTED_EXTENSIONS",
    "UnsupportedFormat",
    "WriteReport",
    "default_output_path",
    "get_handler",
    "is_supported",
]
