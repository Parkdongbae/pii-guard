"""파일 형식별 처리기의 공통 틀 (설계 4.8)."""
from __future__ import annotations

import os
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pii_guard.core.settings import Settings
from pii_guard.core.types import TextUnit

if TYPE_CHECKING:
    from pii_guard.core.engine import Replacer

Progress = Callable[[str, float], None]


class HandlerError(Exception):
    """사용자에게 그대로 보여줄 한국어 메시지를 담는 오류 (암호 문서, 손상 파일 등)."""


class UnsupportedFormat(HandlerError):
    """지원하지 않는 확장자."""


@dataclass
class WriteReport:
    out_path: str
    replaced: dict[str, int] = field(default_factory=dict)  # kind별 치환 횟수
    warnings: list[str] = field(default_factory=list)


class Handler(ABC):
    extensions: tuple[str, ...] = ()

    def __init__(self, path: str, settings: Settings, progress: Progress | None = None):
        self.path = os.fspath(path)
        self.settings = settings
        self.progress = progress
        self.warnings: list[str] = []

    def report_progress(self, message: str, fraction: float) -> None:
        if self.progress is not None:
            self.progress(message, max(0.0, min(1.0, fraction)))

    @abstractmethod
    def extract(self) -> list[TextUnit]:
        """문서의 모든 글을 TextUnit 으로. 결과는 인스턴스에 캐시하고 uid 는 0부터 순서대로."""

    @abstractmethod
    def write(self, replacer: "Replacer", out_path: str) -> WriteReport:
        """extract 와 같은 순서로 replacer.spans(unit) 을 적용해 out_path 에 저장. 원본 불변."""


def default_output_path(path: str, settings: Settings) -> str:
    """접미사·출력 폴더를 반영한 결과 경로. 이미 있으면 (2), (3)… (원본을 덮어쓰지 않음)."""
    path = os.path.abspath(os.fspath(path))
    folder = settings.output_dir.strip() or os.path.dirname(path)
    stem, ext = os.path.splitext(os.path.basename(path))
    if ext.lower() == ".xls":
        ext = ".xlsx"
    base = os.path.join(folder, stem + settings.output_suffix)
    candidate = base + ext
    n = 2
    while os.path.exists(candidate):
        candidate = f"{base}({n}){ext}"
        n += 1
    return candidate


def get_handler(path: str, settings: Settings, progress: Progress | None = None) -> Handler:
    from pii_guard import handlers

    return handlers.get_handler(path, settings, progress)
