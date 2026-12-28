"""txt / csv 처리기 테스트 (가짜 데이터만 사용)."""
import codecs
import hashlib

import pytest

from pii_guard.core import Candidate, Replacer, Settings, scan
from pii_guard.handlers.base import HandlerError
from pii_guard.handlers.textfile import TextFileHandler

NAME = "홍길동"
PHONE = "010-1234-5678"


def run_manual(tmp_path, data: bytes, ext=".txt", approved=None, settings=None):
    """직접 고른 후보로 치환. 반환: (결과 바이트, WriteReport, 핸들러)."""
    s = settings or Settings()
    src = tmp_path / f"in{ext}"
    src.write_bytes(data)
    out = tmp_path / f"out{ext}"
    h = TextFileHandler(str(src), s)
    units = h.extract()
    if approved is None:
        approved = [Candidate(kind="name", value=NAME), Candidate(kind="phone", value=PHONE)]
    rep = Replacer(s, approved, units)
    report = h.write(rep, str(out))
    return out.read_bytes(), report, h


def run_scan(tmp_path, data: bytes, ext):
    """실제 엔진 흐름: extract → scan → 높음/중간 자동 승인 → write."""
    s = Settings()
    src = tmp_path / f"in{ext}"
    src.write_bytes(data)
    out = tmp_path / f"out{ext}"
    h = TextFileHandler(str(src), s)
    units = h.extract()
    cands = scan(units, s)
    approved = [c for c in cands if c.confidence in ("high", "medium")]
    report = h.write(Replacer(s, approved, units), str(out))
    return out.read_bytes(), report, units


# ---- 인코딩 / 줄바꿈 보존 ----


def test_utf8_without_bom_lf_keeps_trailing_newline(tmp_path):
    data = f"성명 {NAME}\n연락처 {PHONE}\n".encode("utf-8")
    out, report, _ = run_manual(tmp_path, data)
    assert out == "성명 홍OO\n연락처 010-0000-0000\n".encode("utf-8")
    assert not out.startswith(codecs.BOM_UTF8)
    assert report.replaced == {"name": 1, "phone": 1}


def test_utf8_with_bom_crlf_no_trailing_newline(tmp_path):
    data = codecs.BOM_UTF8 + f"성명 {NAME}\r\n연락처 {PHONE}".encode("utf-8")
    out, _, _ = run_manual(tmp_path, data)
    assert out == codecs.BOM_UTF8 + "성명 홍OO\r\n연락처 010-0000-0000".encode("utf-8")


def test_cp949(tmp_path):
    data = f"성명 {NAME}\n".encode("cp949")
    out, _, h = run_manual(tmp_path, data)
    assert out == "성명 홍OO\n".encode("cp949")
    assert out.decode("cp949") == "성명 홍OO\n"


def test_utf16_le_with_bom(tmp_path):
    data = codecs.BOM_UTF16_LE + f"성명 {NAME}\r\n".encode("utf-16-le")
    out, _, _ = run_manual(tmp_path, data)
    assert out == codecs.BOM_UTF16_LE + "성명 홍OO\r\n".encode("utf-16-le")


def test_utf16_be_with_bom(tmp_path):
    data = codecs.BOM_UTF16_BE + f"성명 {NAME}\n".encode("utf-16-be")
    out, _, _ = run_manual(tmp_path, data)
    assert out == codecs.BOM_UTF16_BE + "성명 홍OO\n".encode("utf-16-be")


def test_mixed_line_endings_preserved(tmp_path):
    data = f"{NAME}\r\n\n{PHONE}\r\n이름없음\n".encode("utf-8")
    out, _, _ = run_manual(tmp_path, data)
    assert out == "홍OO\r\n\n010-0000-0000\r\n이름없음\n".encode("utf-8")


def test_empty_lines_keep_line_count(tmp_path):
    data = f"a\n\n{NAME}\n\n".encode("utf-8")
    out, _, _ = run_manual(tmp_path, data)
    assert out == "a\n\n홍OO\n\n".encode("utf-8")
    assert out.count(b"\n") == data.count(b"\n")


def test_untouched_bytes_identical(tmp_path):
    """치환할 것이 없으면 결과는 원본과 바이트 단위로 같다 (cp949, 빈 줄, 탭, 끝 공백 포함)."""
    data = "가나다 라마바\r\n\n\t탭 들여쓰기  \n마지막 줄 끝공백   ".encode("cp949")
    out, report, _ = run_manual(tmp_path, data, approved=[])
    assert out == data
    assert report.replaced == {}


def test_untouched_lines_identical_when_other_lines_change(tmp_path):
    keep = "변경 없는 줄 — 그대로 (ㄱ)\r\n"
    data = (keep + f"{NAME}\r\n" + keep).encode("utf-8")
    out, _, _ = run_manual(tmp_path, data)
    assert out == (keep + "홍OO\r\n" + keep).encode("utf-8")


def test_original_file_not_modified(tmp_path):
    data = f"{NAME} {PHONE}\n".encode("utf-8")
    src = tmp_path / "in.txt"
    src.write_bytes(data)
    before = hashlib.sha256(data).hexdigest()
    h = TextFileHandler(str(src), Settings())
    units = h.extract()
    h.write(Replacer(Settings(), [Candidate(kind="name", value=NAME)], units), str(tmp_path / "o.txt"))
    assert hashlib.sha256(src.read_bytes()).hexdigest() == before


def test_write_to_same_path_refused(tmp_path):
    src = tmp_path / "in.txt"
    src.write_bytes(f"{NAME}\n".encode("utf-8"))
    h = TextFileHandler(str(src), Settings())
    units = h.extract()
    with pytest.raises(HandlerError):
        h.write(Replacer(Settings(), [Candidate(kind="name", value=NAME)], units), str(src))


def test_undecodable_file_raises_handler_error(tmp_path):
    src = tmp_path / "bad.txt"
    src.write_bytes(b"\xff\x80\xff\x81")  # utf-8, cp949 모두 불가, BOM 없음
    with pytest.raises(HandlerError):
        TextFileHandler(str(src), Settings()).extract()


def test_missing_file_raises_handler_error(tmp_path):
    with pytest.raises(HandlerError):
        TextFileHandler(str(tmp_path / "없는파일.txt"), Settings()).extract()


# ---- 단위(TextUnit) 구성 ----


def test_txt_units_one_per_nonempty_line_with_location(tmp_path):
    src = tmp_path / "in.txt"
    src.write_bytes(f"첫 줄\n\n{NAME}\n{PHONE}".encode("utf-8"))
    units = TextFileHandler(str(src), Settings()).extract()
    assert [(u.uid, u.text, u.location) for u in units] == [
        (0, "첫 줄", "1행"),
        (1, NAME, "3행"),
        (2, PHONE, "4행"),
    ]
    assert all(u.table is None for u in units)


def test_extract_is_cached_and_stable(tmp_path):
    src = tmp_path / "in.txt"
    src.write_bytes(f"a\n{NAME}\n".encode("utf-8"))
    h = TextFileHandler(str(src), Settings())
    first = h.extract()
    second = h.extract()
    assert [u.uid for u in first] == [0, 1] == [u.uid for u in second]


# ---- CSV ----

CSV_SAMPLE = (
    "학번,성명,연락처,비고\n"
    '30101,홍길동,010-1234-5678,"반장, 부회장"\n'
    '30102,김철수,010-2222-3333,"메모 ""특이"" 사항"\n'
).encode("utf-8")


def test_csv_header_context_and_end_to_end(tmp_path):
    out, report, units = run_scan(tmp_path, CSV_SAMPLE, ".csv")
    expected = (
        "학번,성명,연락처,비고\n"
        '01,홍OO,010-0000-0000,"반장, 부회장"\n'
        '02,김OO,010-0000-0000,"메모 ""특이"" 사항"\n'
    ).encode("utf-8")
    assert out == expected
    by_loc = {u.location: u for u in units}
    assert by_loc["2행 2열"].table == (0, 1, 1)
    assert by_loc["2행 1열"].text == "30101"
    assert report.replaced.get("student_id") == 2
    assert report.replaced.get("name") == 2
    assert report.replaced.get("phone") == 2


def test_csv_quoted_field_with_comma_stays_quoted(tmp_path):
    data = f'a,b\n"{NAME}, 학생대표",x\n'.encode("utf-8")
    out, _, _ = run_manual(tmp_path, data, ext=".csv")
    assert out == 'a,b\n"홍OO, 학생대표",x\n'.encode("utf-8")


def test_csv_replacement_needing_quotes_is_quoted_correctly(tmp_path):
    data = 'a,비밀번호1234,b\n"홍길동, 학생대표",x,y\n'.encode("utf-8")
    approved = [
        Candidate(kind="custom", value="비밀번호1234", replacement='가"나,다'),
        Candidate(kind="name", value=NAME),
    ]
    out, report, _ = run_manual(tmp_path, data, ext=".csv", approved=approved)
    assert out == 'a,"가""나,다",b\n"홍OO, 학생대표",x,y\n'.encode("utf-8")
    assert report.replaced == {"custom": 1, "name": 1}


def test_csv_unchanged_fields_keep_bytes_exactly(tmp_path):
    data = b'id, name ,"  keep  ",\r\n1,"quoted ""x""",' + NAME.encode("utf-8") + b"\r\n"
    out, _, _ = run_manual(tmp_path, data, ext=".csv")
    assert out == b'id, name ,"  keep  ",\r\n1,"quoted ""x""",' + "홍OO".encode("utf-8") + b"\r\n"


def test_tab_separated_csv(tmp_path):
    data = f"학번\t성명\t연락처\n30101\t{NAME}\t{PHONE}\n".encode("utf-8")
    out, _, units = run_scan(tmp_path, data, ".csv")
    assert out == "학번\t성명\t연락처\n01\t홍OO\t010-0000-0000\n".encode("utf-8")
    assert "2행 2열" in {u.location for u in units}


def test_semicolon_separated_csv(tmp_path):
    data = f"학번;성명;연락처\n30101;{NAME};{PHONE}\n".encode("utf-8")
    out, _, _ = run_scan(tmp_path, data, ".csv")
    assert out == "학번;성명;연락처\n01;홍OO;010-0000-0000\n".encode("utf-8")


def test_csv_cp949_with_bom_free_output(tmp_path):
    data = "학번,성명\n30101,홍길동\n".encode("cp949")
    out, _, _ = run_scan(tmp_path, data, ".csv")
    assert out == "학번,성명\n01,홍OO\n".encode("cp949")


def test_unparseable_csv_falls_back_to_lines(tmp_path):
    data = f'a"b,{NAME} 교사\n'.encode("utf-8")  # 필드 중간의 따옴표 → CSV 해석 불가
    out, _, h = run_manual(tmp_path, data, ext=".csv", approved=[Candidate(kind="name", value=NAME)])
    assert out == 'a"b,홍OO 교사\n'.encode("utf-8")
    units = h.extract()
    assert units[0].table is None
    assert units[0].location == "1행"
    assert any("줄 단위" in w for w in h.warnings)


def test_report_counts_and_warnings(tmp_path):
    data = f"성명 {NAME}\n{PHONE} / {NAME}\n".encode("utf-8")
    out, report, _ = run_manual(tmp_path, data)
    assert report.replaced == {"name": 2, "phone": 1}
    assert report.out_path == str(tmp_path / "out.txt")
    assert report.warnings == []
