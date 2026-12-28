"""모듈 사이에서 주고받는 자료형 (설계 4.1)."""
from __future__ import annotations

from dataclasses import dataclass, field

KINDS = ("name", "phone", "student_id", "student_no", "rrn", "email", "custom")

KIND_LABELS = {
    "name": "이름",
    "phone": "전화번호",
    "student_id": "학번",
    "student_no": "학생개인번호",
    "rrn": "주민등록번호",
    "email": "이메일",
    "custom": "사용자 정의",
}

CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}


@dataclass
class TextUnit:
    """문서에서 꺼낸 '하나의 연속된 글' (문단, 셀, OCR 한 줄 등)."""

    uid: int
    text: str
    location: str = ""
    table: tuple[int, int, int] | None = None  # (table_id, row, col)
    bbox: tuple[float, float, float, float] | None = None  # (x0, y0, x1, y1)
    page: int | None = None


@dataclass
class Span:
    start: int
    end: int
    new: str
    kind: str
    original: str = ""


@dataclass
class Finding:
    """한 TextUnit 안에서 찾은 한 건 (엔진 내부용)."""

    kind: str
    start: int
    end: int
    text: str  # 문서에 적힌 그대로
    value: str  # 묶음 기준이 되는 정규화 값
    confidence: str = "high"
    reason: str = ""
    new: str | None = None  # 사용자 정의 규칙처럼 치환값이 이미 정해진 경우


@dataclass
class Candidate:
    """검토 목록 한 줄 — 같은 값은 하나로 묶는다."""

    kind: str
    value: str
    replacement: str = ""
    count: int = 0
    confidence: str = "high"
    reason: str = ""
    samples: list[str] = field(default_factory=list)
    locations: list[str] = field(default_factory=list)
    checked: bool = True
    # 문맥이 있어야 판정되는 항목(학번)의 위치: uid -> [(start, end)].
    # uid 는 한 파일 안에서만 유효하다. None 이면 위치 정보 없음.
    _occurrences: dict[int, list[tuple[int, int]]] | None = field(
        default=None, repr=False, compare=False
    )
