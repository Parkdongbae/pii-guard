"""라벨·직함에 띄어쓰기 없이 붙은 이름 (OCR 줄에서 흔함)."""
import pytest

from pii_guard.core import Candidate, Replacer, Settings, TextUnit, scan


def run(text, **kw):
    s = Settings(**kw)
    u = [TextUnit(0, text)]
    cs = [c for c in scan(u, s) if c.kind == "name"]
    return {c.value: c.confidence for c in cs}, Replacer(s, cs).apply(u[0])


@pytest.mark.parametrize(
    "text,expected",
    [
        ("성명홍길동", "성명홍OO"), ("이름홍길동", "이름홍OO"), ("교사홍길동", "교사홍OO"), ("담임홍길동(인)", "담임홍OO(인)"),
        ("담당교사홍길동", "담당교사홍OO"), ("학교장홍길동", "학교장홍OO"), ("보호자홍길동 서명", "보호자홍OO 서명"),
        ("학생홍길동은", "학생홍OO은"), ("담당교사성명홍길동", "담당교사성명홍OO"), ("1.성명홍길동", "1.성명홍OO"),
        ("성명홍길동인", "성명홍OO인"), ("성명홍 길 동", "성명홍 O O"), ("소속 가나중 담임홍길동", "소속 가나중 담임홍OO"),
    ],
)
def test_glued_name(text, expected):
    assert run(text) == ({"홍길동": "high"}, expected)


def test_glued_compound_surname_list_and_extra_label():
    assert run("교사남궁민수")[0] == {"남궁민수": "high"}
    assert run("담임홍길동, 김철수") == ({"홍길동": "high", "김철수": "high"}, "담임홍OO, 김OO")
    assert run("집필진홍길동")[0] == {}
    assert run("집필진홍길동", extra_name_labels=["집필진"]) == ({"홍길동": "high"}, "집필진홍OO")
    assert run("성명홍길동", never_names=["홍길동"]) == ({}, "성명홍길동")


@pytest.mark.parametrize(
    "text",
    "학생회장 교사용 담임교사 성명서 이름표 학생이동수업 교사연구회 학생주도성 학생지원금 위원장수당 교사정보화연수 학생장기자랑 "
    "담당자연락처 학부모상담주간 보호자동의서 학생안전교육 교사전문성 강사인건비 대표이사 학생한마당 교장선생님 담임교사협의회 "
    "학교장허가 학생전용 이름은 학생이라고 교사이기도 학생이지만 교사이거나 학생이라도 교사연수 학생조사결과 신청인서명 학생유의사항 교사성과급 학생정서지원 학생성장보고서".split()
    + ["학생이 수진한", "대학생홍길동", "학생이 지원한 사업", "학생이 정리한 내용"],
)
def test_glued_negatives(text):
    assert run(text) == ({}, text)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("수학교사홍길동", "수학교사홍OO"), ("대학생홍길동", "대학생홍OO"), ("선생님홍길동", "선생님홍OO"),
        ("신홍길동", "신홍길동"), ("가나홍길동", "가나홍길동"), ("김양홍길동", "김양홍길동"),
    ],
)
def test_approved_name_after_run_ending_with_label(text, expected):
    r = Replacer(Settings(), [Candidate(kind="name", value="홍길동")])
    assert r.apply(TextUnit(0, text)) == expected


def test_particle_after_label_is_not_a_surname():
    r = Replacer(Settings(), [Candidate(kind="name", value="이수진")])
    assert r.apply(TextUnit(0, "학생이 수진이와 이수진")) == "학생이 수진이와 이OO"


def test_two_syllable_keeps_right_boundary():
    r = Replacer(Settings(), [Candidate(kind="name", value="김철")])
    assert r.apply(TextUnit(0, "교사김철 교사김철수")) == "교사김O 교사김철수"
