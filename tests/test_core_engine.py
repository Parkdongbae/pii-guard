import time

import pytest

from pii_guard.core import Candidate, Replacer, Settings, TextUnit, merge_candidates, scan


def U(*texts):
    return [TextUnit(i, t, f"p{i}") for i, t in enumerate(texts)]


def by_name(text, *names, **kw):
    r = Replacer(Settings(**kw), [Candidate(kind="name", value=n) for n in names])
    return r.apply(TextUnit(0, text))


def test_manual_name_everywhere():
    assert by_name("홍길동은 홍 길 동과 홍  길  동, (홍길동)", "홍길동") == "홍OO은 홍 O O과 홍  O  O, (홍OO)"
    assert by_name("홍길동", "홍 길 동") == "홍OO"


def test_left_boundary():
    assert by_name("신홍길동 가홍길동전", "홍길동") == "신홍길동 가홍길동전"
    assert by_name("1홍길동/홍길동전", "홍길동") == "1홍OO/홍OO전"


@pytest.mark.parametrize(
    "text,expected",
    [("김철은 왔다", "김O은 왔다"), ("김철 교사", "김O 교사"), ("김철교사", "김O교사"), ("김철님", "김O님"), ("김철수", "김철수"), ("김철강 산업", "김철강 산업"), ("김 철", "김 O")],
)
def test_two_syllable_boundary(text, expected):
    assert by_name(text, "김철") == expected


def test_longest_name_first():
    assert by_name("김철수 김철", "김철", "김철수") == "김OO 김O"


def test_name_not_joined_across_lines_or_tabs():
    assert by_name("홍\n길동 홍\t길동", "홍길동") == "홍\n길동 홍\t길동"


def test_non_hangul_manual_name():
    assert by_name("John Smith, Johnny", "John") == "JOOO Smith, Johnny"


def test_only_approved_values():
    s = Settings()
    u = U("성명: 홍길동 010-1234-5678", "김철수 교사 010-1111-2222")
    cs = scan(u, s)
    ok = [c for c in cs if c.value in ("홍길동", "010-1111-2222")]
    r = Replacer(s, ok)
    assert [r.apply(x) for x in u] == ["성명: 홍OO 010-1234-5678", "김철수 교사 010-0000-0000"]
    assert Replacer(s, []).spans(u[0]) == []


def student_grid():
    rows = [["학번", "성명"], ["30101", "홍길동"], ["", ""], ["30102", "김철수"]]
    u = [TextUnit(i * 2 + j, t, table=(0, i, j)) for i, r in enumerate(rows) for j, t in enumerate(r)]
    u.append(TextUnit(8, "사업번호 30101"))
    u.append(TextUnit(9, "30101", table=(1, 1, 0)))
    return u


def test_student_id_bound_to_context():
    s = Settings()
    u = student_grid()
    cs = scan(u, s)
    ids = {c.value: c for c in cs if c.kind == "student_id"}
    assert set(ids) == {"30101", "30102"} and ids["30101"].count == 1 and ids["30101"].confidence == "high"
    r = Replacer(s, cs)
    assert r.apply(u[2]) == "01" and r.apply(u[8]) == "사업번호 30101" and r.apply(u[9]) == "30101"


def test_merged_candidates_need_units():
    s = Settings()
    a, b = student_grid(), U("30101 홍길동", "30101 상자")
    merged = merge_candidates([scan(a, s), scan(b, s)])
    assert next(c for c in merged if c.value == "30101").count == 2
    with pytest.raises(ValueError):
        Replacer(s, merged)
    r = Replacer(s, merged, b)
    assert [r.apply(x) for x in b] == ["01 홍OO", "30101 상자"]
    r = Replacer(s, merged, iter(a))
    assert r.apply(a[2]) == "01" and r.apply(a[8]) == "사업번호 30101"


def test_merged_low_confidence_ids_follow_scan():
    u = U("상자 30101")
    cs = merge_candidates([scan(u, Settings(student_id_anywhere=True))])
    assert Replacer(Settings(), cs, u).apply(u[0]) == "상자 01"


def test_student_id_header_variants_and_form():
    for header in ("학 번", "학번/성명", "학번(5자리)"):
        u = [TextUnit(0, header, table=(0, 0, 0)), TextUnit(1, "30101", table=(0, 1, 0)), TextUnit(2, "2026", table=(0, 1, 1))]
        s = Settings()
        got = [(c.kind, c.value) for c in scan(u, s)]
        assert got == ([("student_id", "30101")] if "5" not in header else got)
    u = [TextUnit(0, "학번", table=(0, 0, 0)), TextUnit(1, "30101", table=(0, 0, 1))]
    assert [c.value for c in scan(u, Settings())] == ["30101"]


def test_replacer_reproduces_scan():
    s = Settings(custom_rules=[{"pattern": "길동", "is_regex": False, "replacement": "X"}])
    u = student_grid() + [TextUnit(10, "담임 이영희(010-1234-5678, lee@korea.kr) 900101-2234567 2025000123 학번 30103 이영희")]
    cs = scan(u, s)
    r = Replacer(s, cs)
    counted = {}
    for x in u:
        spans = r.spans(x)
        assert all(p.end <= q.start for p, q in zip(spans, spans[1:]))
        assert all(x.text[p.start:p.end] == p.original for p in spans)
        for p in spans:
            counted[p.kind] = counted.get(p.kind, 0) + 1
    want = {}
    for c in cs:
        if c.value != "홍길동":  # 사용자 정의 규칙에 가려지는 이름
            want[c.kind] = want.get(c.kind, 0) + c.count
    assert counted == want


def test_shadowed_candidate_is_still_listed():
    s = Settings(custom_rules=[{"pattern": "길동", "is_regex": False, "replacement": "X"}])
    u = U("성명: 홍길동")
    cs = scan(u, s)
    assert {(c.kind, c.count) for c in cs} == {("custom", 1), ("name", 1)}
    assert Replacer(s, [c for c in cs if c.kind == "name"]).apply(u[0]) == "성명: 홍OO"


def test_candidate_fields():
    u = U(*[f"{i}번째 문단입니다. 앞의 글이 조금 깁니다 성명: 홍길동 ({i}번) 뒤에 이어지는 글도 조금 깁니다" for i in range(7)])
    (c,) = scan(u, Settings())
    assert c.count == 7 and len(c.samples) == 3 and c.locations == ["p0", "p1", "p2", "p3", "p4"]
    assert c.replacement == "홍OO" and c.checked and "홍길동" in c.samples[0]


def test_manual_custom_literal():
    c = Candidate(kind="custom", value="가나중", replacement="OO중")
    assert Replacer(Settings(), [c]).apply(TextUnit(0, "가나중학교")) == "OO중학교"


def test_empty_and_whitespace_units():
    s = Settings()
    assert scan([], s) == []
    u = U("", "   ", "\n")
    assert scan(u, s) == [] and Replacer(s, []).apply(u[1]) == "   "


def test_large_sheet_is_fast():
    given = "가강건경광규기나다도동라리민서석성수승시아연영예우원유윤은재정주준지진찬채태하현혜호훈희"
    rows = [("학번", "성명", "비고")]
    for i in range(20000):
        rows.append((f"{i % 6 + 1}{i % 15 + 1:02d}{i % 35 + 1:02d}", "김이박최정"[i % 5] + given[i % 44] + given[i // 44 % 44], "일반 글이 들어 있는 칸"))
    u = [TextUnit(r * 3 + c, t, table=(0, r, c)) for r, row in enumerate(rows) for c, t in enumerate(row)]
    s = Settings()
    t = time.perf_counter()
    cs = scan(u, s)
    r = Replacer(s, cs, u)
    assert all(r.apply(TextUnit(x.uid, x.text)) != x.text for x in u[3:3000:3])
    for x in u:
        r.spans(x)
    assert time.perf_counter() - t < 15
