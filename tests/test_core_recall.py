"""이름 탐지율 하한과, 분명한 이름 문맥에서 조용히 버리지 않는다는 원칙."""
import pytest
from name_samples import CONTEXTS, make_names, measure, rates

from pii_guard.core import Replacer, Settings, TextUnit, scan


def names(units):
    if isinstance(units, str):
        units = [TextUnit(0, units)]
    return {c.value: c.confidence for c in scan(units, Settings()) if c.kind == "name"}


def column(*cells):
    return [TextUnit(i, t, table=(0, i, 0)) for i, t in enumerate(cells)]


# 문맥: (목록에 나오는 비율, high/medium 비율) 하한
FLOORS = {
    "성명: X": (1.0, 0.97), "성명:X": (1.0, 0.97), "성명 열": (1.0, 0.97), "성명 X": (0.995, 0.93),
    "작성자: X": (0.995, 0.93), "작성자:X(인)": (0.995, 0.93), "작성자 열": (0.995, 0.93),
    "담임 X (인)": (0.96, 0.92), "X 선생님": (0.93, 0.72), "X 학생은": (0.93, 0.72), "성명X": (0.87, 0.68), "작성자X": (0.83, 0.68),
}


def test_recall_floor():
    result = measure(make_names(600))
    assert set(FLOORS) == set(CONTEXTS)
    low = {c: rates(r) for c, r in result.items() if any(a < b for a, b in zip(rates(r), FLOORS[c]))}
    assert not low


@pytest.mark.parametrize("name", ["구본혁", "구본승", "김본혁", "구자철", "이복순", "김사순", "독고비율"])
@pytest.mark.parametrize("text", ["작성자: {}", "성명: {}", "작성자:{}(인)", "담임 {} (인)", "당직자: {}"])
def test_unusual_syllables_after_label(name, text):
    assert names(text.format(name))[name] in ("high", "medium")


def test_unusual_syllables_before_title():
    assert names("구본혁 선생님이 확인") == {"구본혁": "medium"}
    assert names("김사순 선생님이 확인") == {"김사순": "low"}


@pytest.mark.parametrize("text", ["성명: 한결", "성명:한결", "작성자: 한결", "담임 한결 선생님", "성명 한결 (인)", "성명 한결"])
def test_word_like_name_is_listed_low(text):
    assert names(text) == {"한결": "low"}


def test_word_like_name_in_cells():
    assert names([TextUnit(0, "성명", table=(0, 0, 0)), TextUnit(1, "한결", table=(0, 0, 1))]) == {"한결": "low"}
    assert names(column("성명", "홍길동", "한결", "김철수"))["한결"] == "low"


@pytest.mark.parametrize(
    "text",
    ["성명: 연락처", "성명: 미정", "작성자: 없음", "성명(한글)", "성명 및 연락처", "담당자: 전화 051-123-4567", "담당자 전화(051-123-4567)", "성명 정보 수집", "학부모 안내(필독)"],
)
def test_field_words_are_not_listed(text):
    assert names(text) == {}


def test_blank_form_headers():
    rows = [["성명", "연락처", "주소", "전공"], ["소속", "", "직위", ""]]
    assert names([TextUnit(r * 4 + c, t, table=(0, r, c)) for r, row in enumerate(rows) for c, t in enumerate(row)]) == {}


HEADERS = "당직자 근무자 감독교사 시험감독 감독 수상자 대상자 추천인 내담자 결재자 회장 총무 행정실장 영양사 사서 코치 멘토 인수자 전입생".split()


@pytest.mark.parametrize("header", HEADERS + ["방학 중 당직자", "연락처 담당"])
def test_role_header_column(header):
    assert names(column(header, "홍길동", "구본혁", "김철수")) == {"홍길동": "high", "구본혁": "high", "김철수": "high"}


@pytest.mark.parametrize("header", HEADERS)
def test_role_header_with_other_content(header):
    assert names(column(header, "3학년 2반", "12명", "체육관", "전교생", "운동장")) == {}


def test_ocr_text_without_spaces():
    s = Settings()
    u = [TextUnit(0, "작성자:성춘향(인)이메일abc@korea.kr")]
    cs = scan(u, s)
    assert [(c.kind, c.value, c.confidence) for c in cs] == [("name", "성춘향", "high"), ("email", "abc@korea.kr", "high")]
    assert Replacer(s, cs).apply(u[0]) == "작성자:성OO(인)이메일a**@korea.kr"
    assert [c.value for c in scan([TextUnit(0, "메일주소는abc@korea.kr입니다")], s)] == ["abc@korea.kr"]


@pytest.mark.parametrize(
    "text",
    ["이름 승인된 것만", "이름 형태인 동안", "성명 문서의 위치", "성명 오기재 시 재발급", "다른 학생은 조용히", "전체 학생은 강당으로 이동",
     "감독 교사 유의 사항", "수상자 발표 이후", "사서 도우미 모집", "학생 배식 도우미", "성실한 학생과 노력하는 학생"],
)
def test_prose_around_labels_is_not_checked_by_default(text):
    assert not [n for n, conf in names(text).items() if conf != "low"]
