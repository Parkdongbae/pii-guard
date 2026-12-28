import json

import pytest

from pii_guard import handlers
from pii_guard.core import Settings
from pii_guard.handlers import base


def test_roundtrip_korean_path(tmp_path):
    p = tmp_path / "설정 폴더" / "설정.json"
    s = Settings(name_mode="middle", never_names=["홍길동"], custom_rules=[{"pattern": "가", "is_regex": False, "replacement": "나"}])
    s.save(p)
    assert Settings.load(p) == s


def test_load_tolerates_unknown_missing_and_bad(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"zzz": 1, "phone_mode": "last", "name_mode": "??", "enable_name": "yes", "pdf_ocr_dpi": True}), encoding="utf-8")
    s = Settings.load(p)
    assert s.phone_mode == "last" and s == Settings(phone_mode="last")
    p.write_text("{깨짐", encoding="utf-8")
    assert Settings.load(p) == Settings()
    assert Settings.load(tmp_path / "없음.json") == Settings()


def test_output_path(tmp_path):
    src = tmp_path / "신청서.v1.hwpx"
    s = Settings()
    assert base.default_output_path(str(src), s) == str(tmp_path / "신청서.v1_비식별.hwpx")
    (tmp_path / "신청서.v1_비식별.hwpx").touch()
    assert base.default_output_path(str(src), s) == str(tmp_path / "신청서.v1_비식별(2).hwpx")
    (tmp_path / "신청서.v1_비식별(2).hwpx").touch()
    assert base.default_output_path(str(src), s).endswith("(3).hwpx")
    assert base.default_output_path(str(tmp_path / "a.XLS"), s).endswith("a_비식별.xlsx")
    other = tmp_path / "결과"
    assert base.default_output_path(str(src), Settings(output_dir=str(other))) == str(other / "신청서.v1_비식별.hwpx")
    src.touch()  # 접미사가 비어도 원본을 가리키지 않는다
    assert base.default_output_path(str(src), Settings(output_suffix="")) != str(src)


def test_registry():
    assert handlers.HANDLERS[".hwp"] == ("pii_guard.handlers.hwp", "HwpHandler")
    for get in (handlers.get_handler, base.get_handler):
        with pytest.raises(handlers.UnsupportedFormat):
            get("사진.jpg", Settings())
    assert issubclass(handlers.UnsupportedFormat, handlers.HandlerError)
    assert handlers.is_supported("가.PDF") and not handlers.is_supported("가")
