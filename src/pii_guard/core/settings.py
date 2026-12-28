"""사용자 설정 (설계 4.6)."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

SETTINGS_FILENAME = "pii_guard_settings.json"

_CHOICES = {
    "name_mode": ("first", "middle", "all"),
    "phone_mode": ("zero", "mid", "last", "both"),
    "student_id_mode": ("number_only", "mask_prefix", "all"),
    "rrn_mode": ("back6", "back7", "all"),
    "email_mode": ("partial", "local", "all"),
}


@dataclass
class Settings:
    enable_name: bool = True
    enable_phone: bool = True
    enable_student_id: bool = True
    enable_student_no: bool = True
    enable_rrn: bool = True
    enable_email: bool = True
    enable_custom: bool = True

    name_mode: str = "first"
    name_mask_char: str = "O"
    name_min_len: int = 2
    name_max_len: int = 4
    name_low_confidence: bool = True
    extra_name_labels: list[str] = field(default_factory=list)
    always_names: list[str] = field(default_factory=list)
    never_names: list[str] = field(default_factory=list)

    phone_mode: str = "zero"
    phone_mask_char: str = "*"
    phone_include_landline: bool = True

    student_id_mode: str = "number_only"
    student_id_mask_char: str = "*"
    student_id_anywhere: bool = False
    student_id_digits: list[int] = field(default_factory=lambda: [4, 5])  # [최소, 최대] 자릿수

    rrn_mode: str = "back6"
    rrn_mask_char: str = "*"

    email_mode: str = "partial"
    email_mask_char: str = "*"

    custom_rules: list[dict] = field(default_factory=list)  # {pattern, is_regex, replacement}

    output_suffix: str = "_비식별"
    output_dir: str = ""
    clear_metadata: bool = True
    pdf_ocr: bool = True
    pdf_ocr_dpi: int = 200

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Settings":
        """알 수 없는 키는 무시, 없거나 형식이 틀린 키는 기본값."""
        s = cls()
        for f in fields(cls):
            if f.name in data and _valid(f.name, data[f.name], getattr(s, f.name)):
                setattr(s, f.name, data[f.name])
        return s

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def copy(self) -> "Settings":
        return Settings.from_dict(self.to_dict())

    @classmethod
    def load(cls, path: str | os.PathLike) -> "Settings":
        """파일이 없거나 깨졌으면 기본값."""
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return cls()
        return cls.from_dict(data) if isinstance(data, dict) else cls()

    def save(self, path: str | os.PathLike) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        try:
            tmp.write_text(
                json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(tmp, p)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise

    @property
    def student_id_range(self) -> tuple[int, int]:
        d = [int(x) for x in self.student_id_digits] or [4, 5]
        return max(3, min(d)), min(6, max(max(d), 3))


def _valid(name: str, value: Any, default: Any) -> bool:
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, int) and not isinstance(value, bool) and value > 0
    if isinstance(default, str):
        return isinstance(value, str) and value in _CHOICES.get(name, (value,))
    if isinstance(default, list):
        item = {"custom_rules": dict, "student_id_digits": int}.get(name, str)
        return isinstance(value, list) and all(isinstance(v, item) for v in value)
    return False


def settings_paths() -> list[Path]:
    """설정 파일 후보 위치(우선순위 순): 프로그램 폴더, %APPDATA%."""
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parent.parent  # app.py 가 있는 폴더
    appdata = Path(os.environ.get("APPDATA") or Path.home())
    return [base / SETTINGS_FILENAME, appdata / "PiiGuard" / "settings.json"]


def load_default_settings() -> Settings:
    """두 위치 중 존재하는 가장 최근 파일을 읽는다."""
    found = []
    for i, p in enumerate(settings_paths()):
        try:
            found.append((p.stat().st_mtime, -i, p))
        except OSError:
            pass
    return Settings.load(max(found)[2]) if found else Settings()


def save_default_settings(settings: Settings) -> Path:
    """프로그램 폴더에 저장하고, 쓸 수 없으면 %APPDATA% 에 저장. 저장한 경로를 돌려준다."""
    first, second = settings_paths()
    try:
        settings.save(first)
        return first
    except OSError:
        settings.save(second)
        return second
