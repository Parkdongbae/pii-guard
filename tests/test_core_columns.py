"""이름 열의 해석과 학교 약칭 구분."""
import pytest

from pii_guard.core import Replacer, Settings, TextUnit, scan


def names(units, **kw):
    if isinstance(units, str):
        units = [TextUnit(0, units)]
    return {c.value: c.confidence for c in scan(units, Settings(**kw)) if c.kind == "name"}


def table(*cells, start=0):
    return [TextUnit(start + i, t, table=(0, i, 0)) for i, t in enumerate(cells)]


def boxes(*cells, start=0, step=20, width=60):
    return [TextUnit(start + i, t, bbox=(50, i * step, 50 + (width if len(t) < 12 else 300), i * step + 14), page=0) for i, t in enumerate(cells)]


def prose(start, *texts):
    return [TextUnit(start + i, t) for i, t in enumerate(texts)]


LAYOUTS = pytest.mark.parametrize("make", [table, boxes])


# 1. 학교 약칭 -------------------------------------------------------------


@LAYOUTS
@pytest.mark.parametrize("header", ["참석자명", "성명"])
def test_school_short_names_in_name_column_are_low(make, header):
    got = names(make(header, "한빛중", "새솔고", "동산초") + prose(10, "한빛중학교에서 개최", "한빛중 3학년 학생"))
    assert all(conf == "low" for conf in got.values())


@pytest.mark.parametrize("text", ["성명: 한빛중", "참석자: 새솔고, 동산초", "담당자: 한빛중 홍길동", "한빛중 교사", "동산초 학생"])
def test_school_short_names_after_label_are_low(text):
    assert not [n for n, conf in names(text).items() if n != "홍길동" and conf != "low"]


def test_school_evidence_beats_common_surname():
    u = table("성명", "김솔중", "홍길동", "이영희", "박민수")
    assert names(u)["김솔중"] == "high"
    got = scan(u + prose(9, "김솔중학교 운동장"), Settings())
    (c,) = [c for c in got if c.value == "김솔중"]
    assert c.confidence == "low" and not c.checked and "학교 이름" in c.reason
    # 낮아진 값은 기본 선택이 아니므로 학교 이름이 훼손되지 않는다
    r = Replacer(Settings(), [c for c in got if c.checked])
    assert r.apply(TextUnit(9, "김솔중학교 운동장")) == "김솔중학교 운동장"


def test_real_names_ending_like_schools():
    assert names("성명: 김성중") == {"김성중": "high"}
    assert names("김성중 선생님") == {"김성중": "medium"}
    assert names(table("성명", "홍길동", "한성중", "이영희", "박민수", "김철수"))["한성중"] == "high"
    assert names([*table("성명", "홍길동", "한성중", "이영희", "박민수", "김철수"), *prose(9, "한성중 선생님")])["한성중"] == "high"


def test_count_is_not_read_as_label():
    assert names(boxes("참석자:5명", "안내문", "구본혁")) .get("구본혁") == "low"
    assert names(table("참석자: 5명", "한빛중")).get("한빛중", "low") == "low"


def test_head_of_longer_word_is_demoted():
    u = prose(0, "담당자: 구슬기", "구슬기행 안내", "구슬기행 신청", "구슬기행 일정")
    (c,) = [c for c in scan(u, Settings()) if c.value == "구슬기"]
    assert c.confidence == "medium" and "낱말의 일부" in c.reason


def test_titles_and_particles_do_not_demote():
    u = prose(0, "담당자: 홍길동", "홍길동교사", "홍길동선생님께서", "홍길동은", "홍길동어머니", "홍길동담임교사")
    assert names(u) == {"홍길동": "high"}
    u = prose(0, "성명: 홍길동", "홍길동전화번호", "홍길동전화번호")
    assert names(u, always_names=["홍길동"]) == {"홍길동": "high"}


# 2. 문장은 이름 칸이 아니다 ---------------------------------------------------


@LAYOUTS
def test_sentence_under_name_header(make):
    got = names(make("성명", "홍길동", "김철수", "방학 중 조사 결과는 별도 보관. 회신:record.fake@example.com"))
    assert got == {"홍길동": "high", "김철수": "high"}


@LAYOUTS
def test_short_colon_text_is_not_a_name(make):
    assert names(make("성명", "홍길동", "회신: a@example.com")) == {"홍길동": "high"}


def test_bbox_column_ends_at_sentence():
    u = boxes("성명", "홍길동", "위 사람은 본교 학생임을 증명함", "이영희", "김철수")
    assert names(u) == {"홍길동": "high", "이영희": "low", "김철수": "low"}


def test_bbox_column_distance_limit():
    u = boxes("성명", "홍길동") + [TextUnit(5, "김철수", bbox=(50, 200, 110, 214), page=0)]
    assert names(u) == {"홍길동": "high", "김철수": "low"}


@LAYOUTS
@pytest.mark.parametrize("cell", ["홍길동 (인)", "홍길동, 이영희", "홍길동 교사", "홍길동(3학년 2반)", "30101 홍길동", "홍 길 동", "홍길동 010-1234-5678", "1. 홍길동", "홍길동 외 2명"])
def test_whole_cell_forms_stay_high(make, cell):
    assert names(make("성명", cell))["홍길동"] == "high"


def test_name_with_short_note_is_still_checked():
    assert names(table("성명", "홍길동 연구 총괄")) == {"홍길동": "medium"}


# 3. 이름이 대부분인 열 -------------------------------------------------------


@LAYOUTS
def test_dominated_column_lifts_word_like_names(make):
    u = make("성명", "홍길동", "한결", "김철수", "하 늘", "이영희", "박민수", "보람", "정수아", "최민호", "강하나")
    cs = {c.value: c for c in scan(u, Settings()) if c.kind == "name"}
    assert {cs[n].confidence for n in ("홍길동", "이영희", "최민호")} == {"high"}
    assert all(cs[n].confidence == "medium" and cs[n].checked and "대부분 이름" in cs[n].reason for n in ("한결", "하늘"))
    assert cs["보람"].confidence in ("medium", "high")


@LAYOUTS
def test_status_words_in_dominated_column_are_not_listed(make):
    words = ["전출", "결석", "합계", "미정", "이하 여백", "없음", "공란", "해당 없음"]
    base = ["홍길동", "김철수", "이영희", "박민수", "정수아", "최민호", "강하늘", "윤서준", "장민재", "임도윤"]
    for w in words:
        assert set(names(make("성명", *base[:5], w, *base[5:]))) == set(base), w


def test_not_dominated_stays_low():
    assert names(table("성명", "홍길동", "한결", "김철수"))["한결"] == "low"
