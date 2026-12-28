import pytest

from pii_guard.core import Replacer, Settings, TextUnit, scan


def cands(text, **kw):
    return [(c.kind, c.value) for c in scan([TextUnit(0, text)], Settings(**kw))]


def masked(text, **kw):
    s = Settings(**kw)
    u = [TextUnit(0, text)]
    return Replacer(s, scan(u, s)).apply(u[0])


@pytest.mark.parametrize(
    "text",
    ["010-1234-5678", "01012345678", "010.1234.5678", "010 1234 5678", "010 - 1234 - 5678", "+82 10-1234-5678", "(010)1234-5678"],
)
def test_mobile_same_value(text):
    assert cands(f"연락처{text}로") == [("phone", "010-1234-5678")]


@pytest.mark.parametrize("text", ["051-123-4567", "02-1234-5678", "02)123-4567", "070-1234-5678"])
def test_landline(text):
    assert [k for k, _ in cands(text)] == ["phone"]
    assert cands(text, phone_include_landline=False) == []


@pytest.mark.parametrize(
    "text",
    [
        "2026", "2026년 12월 28일", "2026. 3. ~ 2027. 2.", "2026.10.26.", "2026-10-26", "10,000,000원", "30101원", "1588-1234",
        "08:30~13:00", "09:00 ~ 15:00", "예산 30101", "9010101234567890", "110-02-123-4567-8", "1010-1234-5678",
        "010-1234-56789", "문서번호 가나중-20304", "3.14159", "1학년 3반 5번", "총 12345명", "우편번호 48000",
        "901301-1234567", "900132-1234567", "900230-1234567", "900101-9234567", "20250001231", "사용자@", "a@b",
    ],
)
def test_no_false_positive(text):
    assert cands(text) == []


@pytest.mark.parametrize(
    "text", ["900101-1234567", "9001011234567", "900101 1234567", "900101–1234567"]
)
def test_rrn(text):
    assert cands(f"주민번호 {text}.") == [("rrn", "900101-1234567")]


def test_masked_rrn():
    assert masked("900101-1******", rrn_mode="all") == "******-*******"
    assert masked("900101-1●●●●●●") == "900101-1******"
    assert masked("900101-*******", rrn_mode="all") == "******-*******"


def test_foreign_and_leap():
    assert masked("000229-7234567") == "000229-7******"


def test_email_and_student_no():
    assert masked("메일(Hong.gil@school.go.kr)로") == "메일(H*******@school.go.kr)로"
    assert masked("2025000123") == "**********"
    assert cands("2025000123", enable_student_no=False) == []


def test_email_beats_inner_digits():
    assert cands("01012345678@korea.kr")[0][0] == "phone"
    assert "1234" not in masked("01012345678@korea.kr")


def test_student_id_in_text():
    assert masked("학번: 30101") == "학번: 01"
    assert masked("학 번 3101, 3102") == "학 번 01, 02"
    assert masked("학번(30101)", student_id_mode="mask_prefix") == "학번(***01)"
    assert masked("30101 홍길동") == "01 홍OO"
    assert masked("30101홍길동") == "01홍OO"
    assert cands("2026 홍보영상") == [] and cands("30101 이용자") == []


def test_student_id_digit_setting():
    assert cands("학번 301") == []
    assert cands("학번 301", student_id_digits=[3, 5]) == [("student_id", "301")]


def test_student_id_anywhere():
    s = Settings(student_id_anywhere=True)
    text = "30101, 3101 / 2026 / 10000 / 30101원 / 010-1234-5678 / 1,234"
    got = [c for c in scan([TextUnit(0, text)], s) if c.kind == "student_id"]
    assert sorted(c.value for c in got) == ["30101", "3101"]
    assert all(c.confidence == "low" and not c.checked for c in got)


def test_custom_rules():
    rules = [{"pattern": "가나중학교", "is_regex": False, "replacement": "OO중학교"},
             {"pattern": r"제(\d+)호", "is_regex": True, "replacement": r"제\1#호"},
             {"pattern": "[", "is_regex": True, "replacement": ""}]
    assert masked("가나중학교 제12호", custom_rules=rules) == "OO중학교 제12#호"
    assert masked("가나중학교", custom_rules=rules, enable_custom=False) == "가나중학교"
