import pytest

from pii_guard.core import Settings, Span, apply_spans_to_segments, mask


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("first", ["홍O", "홍OO", "남OOO"]),
        ("middle", ["홍O", "홍O동", "남OO수"]),
        ("all", ["OO", "OOO", "OOOO"]),
    ],
)
def test_name_modes(mode, expected):
    s = Settings(name_mode=mode)
    assert [mask("name", n, s) for n in ("홍길", "홍길동", "남궁민수")] == expected


def test_name_keeps_spaces_and_custom_char():
    assert mask("name", "홍 길  동", Settings()) == "홍 O  O"
    assert mask("name", "홍 길 동", Settings(name_mode="middle", name_mask_char="○")) == "홍 ○ 동"


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("zero", "010-0000-0000"),
        ("mid", "010-****-5678"),
        ("last", "010-1234-****"),
        ("both", "010-****-****"),
    ],
)
def test_phone_modes(mode, expected):
    assert mask("phone", "010-1234-5678", Settings(phone_mode=mode)) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("01012345678", "01000000000"),
        ("010.1234.5678", "010.0000.0000"),
        ("010 1234 5678", "010 0000 0000"),
        ("011-234-5678", "011-000-0000"),
        ("02-123-4567", "02-000-0000"),
        ("02-1234-5678", "02-0000-0000"),
        ("051-123-4567", "051-000-0000"),
        ("0505-123-4567", "0505-000-0000"),
        ("+82 10-1234-5678", "+82 10-0000-0000"),
        ("+82-(0)10-1234-5678", "+82-(0)10-0000-0000"),
        ("+82-2-123-4567", "+82-2-000-0000"),
    ],
)
def test_phone_keeps_separators_and_length(text, expected):
    assert mask("phone", text, Settings()) == expected


def test_student_id_and_no():
    for mode, a, b in (("number_only", "01", "01"), ("mask_prefix", "***01", "**01"), ("all", "*****", "****")):
        s = Settings(student_id_mode=mode)
        assert (mask("student_id", "30101", s), mask("student_id", "3101", s)) == (a, b)
    assert mask("student_no", "2025000123", Settings()) == "*" * 10


@pytest.mark.parametrize(
    "mode,expected",
    [("back6", "900101-1******"), ("back7", "900101-*******"), ("all", "******-*******")],
)
def test_rrn_modes(mode, expected):
    s = Settings(rrn_mode=mode)
    assert mask("rrn", "900101-1234567", s) == expected
    assert mask("rrn", "900101-1******", s) == expected
    assert mask("rrn", "9001011234567", s) == expected.replace("-", "")


def test_rrn_never_reveals():
    assert mask("rrn", "900101-*******", Settings()) == "900101-*******"


def test_email_modes():
    assert mask("email", "abc@korea.kr", Settings()) == "a**@korea.kr"
    assert mask("email", "abc@korea.kr", Settings(email_mode="local")) == "***@korea.kr"
    assert mask("email", "abc@korea.kr", Settings(email_mode="all")) == "*" * 12
    assert mask("email", "a@korea.kr", Settings()) == "*@korea.kr"


def test_custom_mask():
    s = Settings(custom_rules=[
        {"pattern": "비밀(", "is_regex": False, "replacement": "[가림]"},
        {"pattern": r"A(\d)\d+", "is_regex": True, "replacement": r"A\1#"},
        {"pattern": "(", "is_regex": True, "replacement": "x"},
    ])
    assert mask("custom", "비밀(", s) == "[가림]"
    assert mask("custom", "A123", s) == "A1#"


def sp(a, b, new):
    return Span(a, b, new, "name")


@pytest.mark.parametrize(
    "segs,spans,expected",
    [
        (["홍길동 교사"], [sp(0, 3, "홍OO")], ["홍OO 교사"]),
        (["홍", "길", "동 교사"], [sp(0, 3, "홍OO")], ["홍OO", "", " 교사"]),
        (["", "a홍", "", "길동", ""], [sp(1, 4, "홍OO")], ["", "a홍OO", "", "", ""]),
        (["ab", "cd"], [sp(0, 2, "X"), sp(2, 4, "Y")], ["X", "Y"]),
        (["abcd"], [sp(0, 2, "X"), sp(2, 4, "Y")], ["XY"]),
        (["ab", "cd", "ef"], [sp(1, 3, "XXX"), sp(3, 5, "Y")], ["aXXX", "Y", "f"]),
        (["ab", "cd", "ef"], [sp(1, 5, "Z")], ["aZ", "", "f"]),
        (["ab", "cd"], [sp(2, 4, ""), sp(0, 1, "Q")], ["Qb", ""]),
        (["ab", "cd"], [], ["ab", "cd"]),
        ([], [], []),
        (["abc"], [sp(0, 2, "X"), sp(1, 3, "Y"), sp(2, 9, "Z")], ["Xc"]),
    ],
)
def test_segments(segs, spans, expected):
    assert apply_spans_to_segments(segs, spans) == expected


def test_segments_every_split_joins_to_same_text():
    text = "가홍길동나010다"
    spans = [sp(1, 4, "홍O"), sp(5, 8, "<전화>")]
    want = "가홍O나<전화>다"
    for i in range(len(text) + 1):
        for j in range(i, len(text) + 1):
            out = apply_spans_to_segments([text[:i], text[i:j], text[j:]], spans)
            assert len(out) == 3 and "".join(out) == want
