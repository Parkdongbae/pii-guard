import pytest

from pii_guard.core import Settings, TextUnit, scan


def names(units, **kw):
    if isinstance(units, str):
        units = [TextUnit(0, units)]
    return {c.value: c.confidence for c in scan(units, Settings(**kw)) if c.kind == "name"}


def grid(rows, tid=0, start=0):
    """None 은 칸 자체가 없는 경우."""
    out = []
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            if text is not None:
                out.append(TextUnit(start + len(out), str(text), f"R{r}C{c}", (tid, r, c)))
    return out


@pytest.mark.parametrize(
    "text",
    [
        "성명: 홍길동", "성명 : 홍 길 동 (인)", "성 명 홍길동", "성  명：홍길동", "이 름: 홍길동", "성명(한글): 홍길동",
        "교과담당교사 (홍길동) 인", "담임 홍길동 (인)", "담당교사 성명 홍길동", "학교장 성명: 홍길동", "작성자 - 홍길동",
        "신청인 홍길동 서명", "보호자 성명 : 홍길동 (서명)", "직위  교사 성명 홍길동 (서명)", "담당자: 홍길동은", "담당자 : 홍 길동",
    ],
)
def test_label_in_text(text):
    assert names(text) == {"홍길동": "high"}


def test_label_lists():
    assert names("참석자: 홍길동, 김철수, 이영희") == dict.fromkeys(["홍길동", "김철수", "이영희"], "high")
    assert names("성명: 홍길동(교사), 남궁민수(교감)") == dict.fromkeys(["홍길동", "남궁민수"], "high")
    assert names("담임: 홍길동, 부담임: 김철수") == dict.fromkeys(["홍길동", "김철수"], "high")


@pytest.mark.parametrize(
    "text",
    ["홍길동 교사", "홍길동 선생님께서", "홍길동선생님", "홍길동 학생은", "교사 홍길동", "홍길동(3학년)", "홍길동 씨", "홍길동님", "3-1 홍길동", "5번 홍길동", "홍 길 동 교사"],
)
def test_title_context(text):
    assert names(text) == {"홍길동": "medium"}


@pytest.mark.parametrize("text", ["홍길동", "홍 길 동", "어제 홍길동은 발표했다", "- 홍길동", "남궁민수"])
def test_surname_rule(text):
    got = names(text)
    assert list(got.values()) == ["low"]
    assert names(text, name_low_confidence=False) == {}


@pytest.mark.parametrize(
    "text",
    "정보 이상 안전 성명 조사 고장 한글 주소 이메일 방학 여름 이하 기술 소속 전화 예산 사업 교사 학생 최종 임시 연구부장 "
    "방과후학교 전교생 이해도 조사결과 구성요소 지도교사 문제해결 민주시민 성취기준 정보통신 신청서는 주제로 전문가의 안내문을".split(),
)
def test_ordinary_words(text):
    assert names(text) == {}


@pytest.mark.parametrize(
    "text",
    [
        "학교 이름: 가나초", "프로그램 이름: 한마음", "학생 이해를 돕기 위한 지도", "교사 연수 운영", "전체 학생", "전문 강사 초빙",
        "담당자 연락처", "성명 / 연락처", "학부모 상담 주간", "위원 구성 및 운영", "학생 주도 수업", "외부 강사 수당", "학생 정서 지원",
        "성명 (인)", "우수 학생 표창", "신규 교사 연수", "담임 교사 협의회", "보호자 동의서", "강사 인건비 지급", "정보 교사", "학생회 임원",
        "동아리 학생 모집", "문화 체험(3학년)", "3반 수업 공개", "2학기 학부모 공개 수업",
    ],
)
def test_ordinary_phrases(text):
    assert names(text) == {}


PROSE = """
본교는 소규모 학교의 장점을 살려 다양한 교과 융합 수업을 운영하고 있으며, 모든 교사가 수업 나눔에 참여하고 있다.
학생들은 자율 동아리 활동을 통해 자신의 진로를 탐색하고, 지역 사회와 연계한 봉사 활동에 적극적으로 참여하였다.
1학기에는 기초 학력 향상을 위한 방과후 프로그램을 운영하였고, 2학기에는 심화 과정을 추가로 개설할 예정이다.
설문 조사 결과 학부모 만족도는 전년도 대비 5% 상승하였으며, 학생 이해도와 수업 참여도 역시 높게 나타났다.
안전한 학교 환경 조성을 위해 매월 시설 점검을 실시하고, 고장 난 기자재는 즉시 수리하거나 교체하도록 하였다.
예산은 교육 활동비, 강사 수당, 재료 구입비 등으로 편성하였으며 집행 잔액은 학교 회계 규정에 따라 반납한다.
여름 방학 중에는 전문 강사를 초빙하여 인공지능 캠프를 진행하고, 우수 작품은 전시회를 통해 공유할 계획이다.
위 사항은 개인정보 보호법에 따라 처리되며 보유 기간이 지나면 지체 없이 파기합니다. 문의 사항은 교무실로 연락 바랍니다.
이번 연수에서는 최신 교육 동향을 살펴보고 현장 적용 방안을 논의하였다. 참석 교원은 총 25명이었다.
주요 성과로는 학생 주도 프로젝트 정착, 교원 전문성 신장, 학부모 신뢰 회복 등을 들 수 있다.
우천 시에는 강당에서 진행하며, 도시락과 여벌 옷을 준비하도록 가정에 안내한다. 차량 운행은 별도로 공지한다.
교육과정 재구성을 위해 국어, 수학, 사회, 과학 교과 협의회를 정기적으로 개최하고 그 결과를 문서로 남겼다.
특히 신입생 적응 기간에는 선배와 후배가 함께하는 상담 활동을 마련하여 학교 생활에 쉽게 적응하도록 지원하였다.
한편 노후 시설 개선을 위하여 교육청에 추가 예산을 신청하였고, 승인 이후 공사를 시작할 수 있을 것으로 보인다.
도서관은 평일 오후 다섯 시까지 개방하며, 대출 권수는 한 사람당 세 권으로 제한한다. 연체 시 대출이 정지된다.
기상 악화로 인한 임시 휴업 시 원격 수업으로 전환하고, 담임 교사는 학생의 출결 상황을 매일 확인한다.
"""


def test_prose_has_no_checked_and_few_low():
    units = [TextUnit(i, line) for i, line in enumerate(PROSE.strip().splitlines())]
    assert names(units) == {}


def test_name_column():
    rows = [["반/번호", None, "성명", "점수"], ["1/1", "2025000123", "홍길동", "86"], ["1/2", "2025000124", "김철수", "90"],
            ["1/3", "2025000125", "", "결시"], ["1/4", "2025000050", "이 수", "77"], ["1/5", None, "금빛나래", "66"], ["합계", "", "", "319"]]
    got = names(grid(rows))
    assert got == {"홍길동": "high", "김철수": "high", "이수": got["이수"], "금빛나래": "high"}
    assert got["이수"] == "low"


def test_header_with_blank_cell_and_gaps():
    rows = [["반/번호", "", "성명", "점수"], [None] * 4, ["1/1", "2025000123", "홍길동", "86"], [None, None, None, None], ["1/2", None, "김철수", None]]
    assert names(grid(rows)) == {"홍길동": "high", "김철수": "high"}


def test_merged_header_name_in_second_column():
    rows = [["번호", "성명", None, "비고"], ["1", None, "홍길동", ""], ["2", None, "김철수", "전입"]]
    assert names(grid(rows)) == {"홍길동": "high", "김철수": "high"}


@pytest.mark.parametrize("header", ["반/번호 | 성명", "번호/이름", "학번 성명", "성명(한글)", "성명\n(이름)", "학생 성명", "담당자"])
def test_combined_headers(header):
    rows = [[header, "비고"], ["30101 홍길동", "전출"], ["30102 김철수", "재학"]]
    assert names(grid(rows)) == {"홍길동": "high", "김철수": "high"}


def test_form_table():
    rows = [["학교장 성명", "김철수", "담당교사 성명", "이영희"], ["담당교사 휴대전화", "010-1234-5678", "담당교사 이메일", "abc@korea.kr"],
            ["예산액", "10,000,000원", "사업기간", "2026. 3. ~ 2027. 2."]]
    cs = scan(grid(rows), Settings())
    assert {(c.kind, c.value, c.confidence) for c in cs} == {
        ("name", "김철수", "high"), ("name", "이영희", "high"), ("phone", "010-1234-5678", "high"), ("email", "abc@korea.kr", "high")}


def test_form_blank_value_does_not_leak_to_next_label():
    assert names(grid([["성명", "", "연락처", "없음"], ["소속", "가나중학교", "직위", "교사"]])) == {}


def test_multi_name_cell():
    rows = [["참석자", "홍길동, 김철수\n이영희"], ["장소", "회의실"]]
    assert names(grid(rows)) == dict.fromkeys(["홍길동", "김철수", "이영희"], "high")


def test_grid_with_wordy_neighbours_prefers_column():
    rows = [["성명", "한국사", "영어"], ["홍길동", "90", "80"], ["김철수", "70", "60"]]
    assert names(grid(rows)) == {"홍길동": "high", "김철수": "high"}


def test_cell_with_several_paragraphs():
    u = [TextUnit(0, "성명", table=(0, 0, 0)), TextUnit(1, "홍길동", table=(0, 0, 1)), TextUnit(2, "김철수", table=(0, 0, 1))]
    assert names(u) == {"홍길동": "high", "김철수": "high"}


def test_tables_do_not_mix():
    u = grid([["성명"]], 0) + grid([[None], ["홍길동"]], 1, 1)
    assert names(u) == {"홍길동": "low"}


def box(uid, text, x0, y0, x1, y1, page=1):
    return TextUnit(uid, text, bbox=(x0, y0, x1, y1), page=page)


def test_bbox_neighbours():
    u = [box(0, "성명", 10, 10, 50, 22), box(1, "홍길동", 70, 11, 110, 23), box(2, "연락처", 10, 30, 50, 42)]
    assert names(u) == {"홍길동": "high"}
    u = [box(0, "번호", 10, 10, 40, 22), box(1, "성명", 60, 10, 100, 22), box(2, "점수", 120, 10, 150, 22),
         box(3, "1", 20, 30, 25, 42), box(4, "홍길동", 55, 30, 105, 42), box(5, "90", 125, 30, 140, 42),
         box(6, "김철수", 55, 50, 105, 62), box(7, "이영희", 55, 70, 105, 82, page=2)]
    assert names(u) == {"홍길동": "high", "김철수": "high", "이영희": "low"}


def test_user_lists_and_labels():
    assert names("홍길동과 가나다가 왔다", always_names=["가나다"], never_names=["홍길동"]) == {"가나다": "high"}
    assert names("성명: 홍길동", never_names=["홍 길 동"]) == {}
    assert names("성명: 홍길동", always_names=["나비"]) == {"홍길동": "high"}
    assert names("집필진: 홍길동", extra_name_labels=["집필진"]) == {"홍길동": "high"}
    assert names("성명: 홍길동", enable_name=False, always_names=["홍길동"]) == {}


def test_length_limits():
    assert names("성명: 홍길, 남궁민수, 김철수", name_min_len=3, name_max_len=3) == {"김철수": "high"}


def test_best_confidence_wins():
    u = [TextUnit(0, "홍길동"), TextUnit(1, "홍길동 교사"), TextUnit(2, "성명: 홍길동")]
    (c,) = scan(u, Settings())
    assert (c.confidence, c.count, c.checked) == ("high", 3, True)
