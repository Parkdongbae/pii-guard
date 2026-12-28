"""HWP 5.x 처리기 시험. 한글 프로그램 없이 돈다."""
import json
import os
import struct
import threading
import zlib
from pathlib import Path

import olefile
import pytest

from pii_guard.core.engine import Replacer, scan
from pii_guard.core.settings import Settings
from pii_guard.core.types import Candidate, Span
from pii_guard.handlers import get_handler
from pii_guard.handlers import hwp_ole as ole
from pii_guard.handlers import hwp_records as rec
from pii_guard.handlers.base import HandlerError

DATA = Path(__file__).resolve().parent.parent / "testdata"
FORM, STAFF = "체험학습_신청서.hwp", "교직원_비상연락망.hwp"
FILES = [FORM, STAFF]
EXPECTED = json.loads((DATA / "expected.json").read_text(encoding="utf-8"))


def section(path, n=0):
    return ole.inflate(ole.Container.read(str(path)).find(f"BodyText/Section{n}").data)[0]


def run(src, dst, settings=None, approve=lambda c: c.confidence != "low", extra=()):
    settings = settings or Settings()
    h = get_handler(str(src), settings)
    units = h.extract()
    cands = [c for c in scan(units, settings) if approve(c)] + list(extra)
    report = h.write(Replacer(settings, cands, units), str(dst))
    return h, cands, report


def texts(path, settings=None):
    return [u.text for u in get_handler(str(path), settings or Settings()).extract()]


def remake(src, dst, **streams):
    """시험용으로 일부 스트림만 바꾼 파일을 만든다."""
    box = ole.Container.read(str(src))
    for name, change in streams.items():
        node = box.find(name.replace("__", "/"))
        node.data = change(node.data)
    box.write(str(dst))
    return dst


def edit_section(change):
    def f(data):
        body, tail = ole.inflate(data)
        records = rec.parse_records(body)
        change(records)
        return ole.deflate(rec.serialize_records(records), tail)
    return f


@pytest.fixture(scope="module", params=FILES)
def done(request, tmp_path_factory):
    dst = tmp_path_factory.mktemp("한글 경로") / ("결과_" + request.param)
    before = (DATA / request.param).read_bytes()
    h, cands, report = run(DATA / request.param, dst)
    assert (DATA / request.param).read_bytes() == before
    return request.param, dst, cands, report


# ------------------------------------------------------------ 레코드

@pytest.mark.parametrize("name", FILES)
def test_roundtrip_identical(name):
    body = section(DATA / name)
    records = rec.parse_records(body)
    assert rec.serialize_records(records) == body
    assert rec.check_paragraphs(records) == []
    if name == STAFF:
        assert any(len(r.data) >= 0xFFF for r in records)


def test_roundtrip_keeps_odd_extended_header():
    odd = struct.pack("<II", 67 | 0xFFF << 20, 2) + b"\r\0"  # 작은데도 확장 크기를 쓴 레코드
    assert rec.serialize_records(rec.parse_records(odd)) == odd
    with pytest.raises(rec.RecordError):
        rec.parse_records(odd[:-1])


@pytest.mark.parametrize("size", [0xFFE, 0xFFF, 0x1000])
def test_extended_header_threshold(size):
    r = rec.Record(67, 1, b"")
    r.set_data(b"x" * size)
    out = rec.serialize_records([r])
    assert len(out) - size == (4 if size < 0xFFF else 8)
    assert rec.parse_records(out)[0].data == b"x" * size


def make_para(text, shapes, lines=(0,), ranges=(), last=True):
    raw = text.encode("utf-16-le")
    n = len(raw) // 2
    return rec.Paragraph(
        rec.Record(66, 0, struct.pack("<IIHBBHHHI", n | (1 << 31 if last else 0), 0, 0, 0, 0, len(shapes), len(ranges), len(lines), 0)),
        rec.Record(67, 1, raw),
        rec.Record(68, 1, b"".join(struct.pack("<II", p, i) for i, p in enumerate(shapes))),
        rec.Record(69, 1, b"".join(struct.pack("<I", p) + b"\1" * 32 for p in lines)),
        rec.Record(70, 1, b"".join(struct.pack("<III", a, b, 7) for a, b in ranges)) if ranges else None,
        segments=rec.split_text(raw),
    )


def dump(p):
    records = [r for r in (p.header, p.text, p.char_shape, p.line_seg, p.range_tag) if r]
    assert rec.check_paragraphs(rec.parse_records(rec.serialize_records(records))) == []
    ints = lambda r, w: [struct.unpack_from("<I", r.data, i)[0] for i in range(0, len(r.data), w)]
    return ints(p.char_shape, 8), ints(p.line_seg, 36) if p.line_seg else None


def test_shrink_moves_positions():
    p = make_para("학번 30215 이름\r", [0, 3, 5, 8, 9], [0, 4, 9], [(3, 8), (4, 6), (9, 11)])
    edits, dropped = rec.plan_edits(p.segments, [Span(3, 8, "15", "student_id")])
    p.apply(edits)
    assert dropped == 0 and p.plain == "학번 15 이름"
    shapes, lines = dump(p)
    assert shapes == [0, 3, 5, 6] and lines is None  # 여러 줄이면 한글이 다시 계산하도록 지운다
    # 5번(모양 2)과 8번(모양 3)이 같은 자리로 모이면 뒤 글자에 적용될 모양 3 이 남는다
    assert struct.unpack_from("<II", p.char_shape.data, 16) == (5, 3)
    got = [struct.unpack_from("<III", p.range_tag.data, i) for i in range(0, 36, 12)]
    assert got == [(3, 5, 7), (4, 5, 7), (6, 8, 7)]
    assert struct.unpack_from("<I", p.header.data)[0] == 9 | 1 << 31


def test_grow_and_multiple_edits():
    p = make_para("가나 다라 마바\r", [0, 3, 6], [0, 6])
    p.apply(rec.plan_edits(p.segments, [Span(0, 2, "길어진", "custom"), Span(3, 5, "X", "custom")])[0])
    assert p.plain == "길어진 X 마바"
    assert dump(p) == ([0, 4, 6], None)


def test_line_seg_kept_when_single_line_shrinks_or_same_length():
    p = make_para("30215\r", [0])
    p.apply(rec.plan_edits(p.segments, [Span(0, 5, "15", "student_id")])[0])
    assert dump(p) == ([0], [0])
    p = make_para("홍길동 이름\r", [0], [0, 4])
    p.apply(rec.plan_edits(p.segments, [Span(0, 3, "홍OO", "name")])[0])
    assert dump(p) == ([0], [0, 4])


def test_delete_to_empty_drops_range():
    p = make_para("비밀\r", [0, 1], [0, 1], [(0, 2)])
    p.apply(rec.plan_edits(p.segments, [Span(0, 2, "", "custom")])[0])
    assert p.plain == "" and p.range_tag.data == b"" and dump(p) == ([0], [0])


def test_controls_and_surrogates():
    field = "\x03" + "abcdef" + "\x03"
    p = make_para("😀홍" + field + "길동\t".replace("\t", "\x09......\x09") + "\x18\r", [0, 3])
    assert p.plain == "😀홍길동\t-"
    p.apply(rec.plan_edits(p.segments, [Span(1, 4, "홍OO", "name")])[0])
    raw = p.text.data.decode("utf-16-le")
    assert raw.startswith("😀홍" + field + "OO\x09")
    p.apply(rec.plan_edits(p.segments, [Span(1, 4, "Z", "custom")])[0])  # 필드를 사이에 둔 길이 변경
    assert p.text.data.decode("utf-16-le").startswith("😀Z" + field + "\x09")
    dump(p)
    assert rec.plan_edits(p.segments, [Span(0, len(p.plain), "x", "custom")]) == ([], 1)


# ------------------------------------------------------------ 시험 문서

def test_no_trace(done):
    name, dst, cands, report = done
    s = Settings()
    low = {c.value for c in scan(get_handler(str(DATA / name), s).extract(), s) if c.confidence == "low"}
    gone = [v for v in EXPECTED[name]["must_disappear"] if v not in low]  # 승인하지 않은 값은 남는 것이 맞다
    assert len(gone) >= len(EXPECTED[name]["must_disappear"]) - 2
    assert ole.find_traces(str(dst), gone + ["구본혁"], deep=True) == []
    assert report.warnings == []
    assert os.listdir(dst.parent) == [dst.name]


@pytest.mark.parametrize("name", FILES)
def test_no_trace_when_all_approved(name, tmp_path):
    dst = tmp_path / "o.hwp"
    run(DATA / name, dst, approve=lambda c: True)
    assert ole.find_traces(str(dst), EXPECTED[name]["must_disappear"] + ["구본혁"], deep=True) == []


def unused_bytes(path):
    """복합 파일에서 어떤 스트림에도 속하지 않는 바이트(빈 섹터, 스트림 끝의 남는 자리)."""
    raw = Path(path).read_bytes()
    with olefile.OleFileIO(str(path)) as o:
        size, fat = o.sector_size, o.fat
        o.loadminifat()
        out = b"".join(raw[(i + 1) * size : (i + 2) * size] for i, v in enumerate(fat) if v == 0xFFFFFFFF)
        mini = o.ministream.read() if o.ministream else o._open(o.root.isectStart, o.root.size, force_FAT=True).read()
        out += b"".join(mini[i * 64 : i * 64 + 64] for i, v in enumerate(o.minifat) if v == 0xFFFFFFFF)
        for e in o.direntries:
            if e is None or e.entry_type != olefile.STGTY_STREAM or not e.size:
                continue
            small = e.size < o.minisectorcutoff
            unit, table = (64, o.minifat) if small else (size, fat)
            sect = e.isectStart
            while table[sect] < 0xFFFFFFFC:
                sect = table[sect]
            block = mini[sect * 64 : sect * 64 + 64] if small else raw[(sect + 1) * size : (sect + 2) * size]
            out += block[(e.size - 1) % unit + 1 :]
    return out


def test_no_slack(done):
    assert unused_bytes(done[1]).strip(b"\0\xff") == b""


def test_must_remain(done):
    name, dst, *_ = done
    body = "\n".join(texts(dst))
    assert [v for v in EXPECTED[name]["must_remain"] if v not in body] == []


def test_structure(done):
    name, dst, *_ = done
    old, new = rec.parse_records(section(DATA / name)), rec.parse_records(section(dst))
    assert rec.check_paragraphs(new) == []
    assert [(r.tag, r.level) for r in old] == [(r.tag, r.level) for r in new]
    a, b = ole.Container.read(str(DATA / name)), ole.Container.read(str(dst))
    assert [n for n, _ in a.streams()] == [n for n, _ in b.streams()]
    for n in ("FileHeader", "DocInfo", "DocOptions/_LinkDoc", "Scripts/DefaultJScript"):
        assert a.find(n).data == b.find(n).data
    stream = b.find("BodyText/Section0").data
    body, tail = ole.inflate(stream)
    assert tail == struct.pack("<II", zlib.crc32(body), len(body))


def test_form_details(tmp_path):
    dst = tmp_path / "o.hwp"
    _, cands, report = run(DATA / FORM, dst)
    t = texts(dst)
    for s in ("15", "이OO", "010-0000-0000", "100315-3******", "확인자 서명: 이 O O", "추가 확인 대상: 남OOO 학생이 동행합니다."):
        assert s in t
    assert "30215" not in "\n".join(t)
    assert report.replaced["student_id"] == 1
    bold = next(p for p in rec.walk_paragraphs(rec.parse_records(section(dst)))[0] if "동행" in p.plain)
    assert dump(bold)[0] == [0, 12, 13]
    cell = next(u for u in get_handler(str(dst), Settings()).extract() if u.text == "15")
    assert cell.table == (0, 0, 3) and cell.location == "표1 1행 4열"


def test_hyperlink_commands(done):
    name, dst, *_ = done
    if name != STAFF:
        pytest.skip("하이퍼링크 없음")
    links = [h.text for h in rec.hidden_texts(rec.parse_records(section(dst))) if h.what == "하이퍼링크 주소"]
    assert len(links) >= 23
    assert all(s.startswith("mailto:s") and "***" in s and s.endswith(";2;0;0") for s in links)


def test_nested_table_ids():
    units = get_handler(str(DATA / STAFF), Settings()).extract()
    where = {u.text: u.table for u in units if u.table}
    assert where["고은별"] == (2, 1, 0) and where["010-7302-8402"] == (2, 2, 1)
    assert where["편성 내용"] == (1, 0, 1)
    assert [u.uid for u in units] == list(range(len(units)))


@pytest.mark.parametrize("name", FILES)
def test_length_changes_everywhere(name, tmp_path):
    """모든 항목의 길이를 바꿔도 구조가 맞고, 확장 크기 레코드도 줄어든다."""
    s = Settings(name_mode="all", email_mode="all", custom_rules=[
        {"pattern": "방학", "is_regex": False, "replacement": "긴 겨울 휴식 기간"},
        {"pattern": "관련 정보와 조사", "is_regex": False, "replacement": ""},
        {"pattern": "010-", "is_regex": False, "replacement": "T"},
    ], enable_phone=False)
    dst = tmp_path / "o.hwp"
    _, _, report = run(DATA / name, dst, s)
    new = rec.parse_records(section(dst))
    assert rec.check_paragraphs(new) == []
    body = "\n".join(texts(dst))
    assert "방학" not in body and "긴 겨울 휴식 기간 중" in body and "010-" not in body
    assert report.replaced["custom"] > 1
    gone = [v for v in EXPECTED[name]["must_disappear"] if "@" in v]
    assert ole.find_traces(str(dst), gone, deep=True) == []


def test_unapproved_stays_and_nothing_else_changes(tmp_path):
    dst = tmp_path / "o.hwp"
    _, _, report = run(DATA / FORM, dst, Settings(clear_metadata=False), approve=lambda c: False)
    assert report.replaced == {}
    assert section(dst) == section(DATA / FORM)
    a, b = (ole.Container.read(str(p)).find(ole.SUMMARY).data for p in (DATA / FORM, dst))
    assert a == b


def test_write_twice_and_in_thread(tmp_path):
    """GUI 는 작업 스레드에서 부른다. 같은 처리기로 두 번 써도 결과가 같아야 한다."""
    s = Settings()
    h = get_handler(str(DATA / FORM), s)
    units = h.extract()
    r = Replacer(s, [c for c in scan(units, s) if c.checked], units)
    errors = []

    def work():
        try:
            h.write(r, str(tmp_path / "가.hwp"))
        except Exception as e:
            errors.append(e)

    t = threading.Thread(target=work)
    t.start()
    t.join()
    assert errors == []
    h.write(r, str(tmp_path / "나.hwp"))
    assert section(tmp_path / "가.hwp") == section(tmp_path / "나.hwp")


# ------------------------------------------------------------ 흔적

def test_checker_finds_original_and_slack(tmp_path):
    """검사기가 실제로 잡아내는지, 제자리 수정이면 섹터에 옛 내용이 남는지 확인."""
    import pythoncom
    from win32com import storagecon as sc

    src = str(DATA / STAFF)
    assert {w for w, v in ole.find_traces(src, ["김태희"])} >= {"PrvText", "BodyText/Section0 (압축 해제)"}
    p = str(tmp_path / "제자리.hwp")
    Path(p).write_bytes(Path(src).read_bytes())
    mode = sc.STGM_READWRITE | sc.STGM_SHARE_EXCLUSIVE
    stg = pythoncom.StgOpenStorage(p, None, mode, None, 0)
    body = stg.OpenStorage("BodyText", None, mode, None, 0)
    st = body.OpenStream("Section0", None, mode, 0)
    small = ole.deflate(b"")
    st.SetSize(len(small))
    st.Write(small)
    st = stg.OpenStream("PrvText", None, mode, 0)
    st.SetSize(0)
    del st
    body.Commit(0)
    stg.Commit(0)
    del body, stg
    assert any("섹터" in w or w == "파일 바이트" for w, _ in ole.find_traces(p, ["김태희", "staff01.fake@korea.example"], deep=True))


def test_previews(done):
    name, dst, *_ = done
    old, new = ole.Container.read(str(DATA / name)), ole.Container.read(str(dst))
    a, b = old.find("PrvImage").data, new.find("PrvImage").data
    assert b[:8] == b"\x89PNG\r\n\x1a\n" and a[16:24] == b[16:24] and len(b) < 20000
    prv = new.find("PrvText").data.decode("utf-16-le")
    assert 0 < len(prv) <= len(old.find("PrvText").data) // 2
    assert prv.startswith(old.find("PrvText").data.decode("utf-16-le")[:10]) and "<" in prv


def test_summary(done, tmp_path):
    name, dst, *_ = done
    old = ole.summary_texts(ole.Container.read(str(DATA / name)).find(ole.SUMMARY).data)
    new = ole.summary_texts(ole.Container.read(str(dst)).find(ole.SUMMARY).data)
    assert old.pop(ole.PID_AUTHOR) == "구본혁"
    assert old.pop(ole.PID_LAST_AUTHOR)  # 마지막 저장한 사람(윈도우 계정 이름)
    assert new == old  # 나머지는 그대로
    # 윈도우의 속성 집합 판독기로도 읽힌다(윈도우는 형식 ID 로 정한 이름의 스트림만 열므로 이름을 바꿔 확인)
    import pythoncom
    import pywintypes
    from win32com import storagecon as sc
    fmt = pywintypes.IID("{9FA2B660-1061-11D4-B4C6-006097C09D8C}")
    box = ole.Container.read(str(dst))
    box.find(ole.SUMMARY).name = pythoncom.FmtIdToPropStgName(fmt)
    box.write(str(tmp_path / "s.hwp"))
    mode = sc.STGM_READ | sc.STGM_SHARE_EXCLUSIVE
    sets = pythoncom.StgOpenStorage(str(tmp_path / "s.hwp"), None, mode, None, 0).QueryInterface(
        pythoncom.IID_IPropertySetStorage)
    title, author = sets.Open(fmt, mode).ReadMultiple((2, 4))
    assert title == old[ole.PID_TITLE] and not author


def test_hidden_link_and_description_are_detected(tmp_path):
    """글자로는 안 보이는 링크 주소·개체 설명도 검사 목록에 나오고 치환된다."""
    def change(records):
        para = next(p for p in rec.walk_paragraphs(records)[0] if p.plain.startswith("staff01"))
        para.apply(rec.plan_edits(para.segments, [Span(0, len(para.plain), "메일 보내기", "custom")])[0])
        tbl = next(r for r in records if r.tag == 71 and r.data[:4][::-1] == b"tbl ")
        desc = "그림입니다. 원본 그림의 이름: 010-9999-8888.jpg"
        tbl.set_data(tbl.data[:44] + struct.pack("<H", len(desc)) + desc.encode("utf-16-le"))
    src = remake(DATA / STAFF, tmp_path / "숨은.hwp", BodyText__Section0=edit_section(change), PrvText=lambda d: d[:20])
    dst = tmp_path / "o.hwp"
    _, cands, _ = run(src, dst)
    assert {"staff01.fake@korea.example", "010-9999-8888"} <= {c.value for c in cands}
    assert ole.find_traces(str(dst), ["staff01.fake@korea.example", "010-9999-8888"], deep=True) == []
    assert any("그림의 이름: 010-0000-0000.jpg" in h.text for h in rec.hidden_texts(rec.parse_records(section(dst))))


def test_field_with_inner_lengths_keeps_size():
    s = "Clickhere:set:9:Direction:wstring:4:홍길동님 "
    r = rec.Record(71, 1, b"klc%" + bytes(5) + struct.pack("<H", len(s)) + s.encode("utf-16-le") + bytes(8))
    h = rec.hidden_texts([r])[0]
    size = len(r.data)
    h.replace(s.replace("홍길동", "*"))
    assert len(r.data) == size and rec.hidden_texts([r])[0].text.startswith("Clickhere")


def test_history_removed(tmp_path):
    box = ole.Container.read(str(DATA / FORM))
    old = box.find("BodyText/Section0").data
    box.root.children.append(ole.Node("DocHistory", children=[ole.Node("VersionLog0", old)]))
    head = box.find("FileHeader")
    head.data = head.data[:36] + struct.pack("<I", 1 | 1 << 6) + head.data[40:]
    src, dst = tmp_path / "이력.hwp", tmp_path / "o.hwp"
    box.write(str(src))
    _, _, report = run(src, dst)
    assert any("이력" in w for w in report.warnings)
    assert ole.find_traces(str(dst), EXPECTED[FORM]["must_disappear"], deep=True) == []
    out = ole.Container.read(str(dst))
    assert out.find("DocHistory") is None and out.find("FileHeader").data[36] == 1


# ------------------------------------------------------------ 특수·오류 문서

def flags(value):
    return lambda d: d[:36] + struct.pack("<I", value) + d[40:]


@pytest.mark.parametrize("bits,word", [(1 | 2, "암호"), (1 | 4, "배포용"), (1 | 16, "보안")])
def test_protected(tmp_path, bits, word):
    src = remake(DATA / FORM, tmp_path / "x.hwp", FileHeader=flags(bits))
    with pytest.raises(HandlerError, match=word):
        get_handler(str(src), Settings()).extract()


def test_uncompressed(tmp_path):
    plain = lambda d: ole.inflate(d)[0]
    src = remake(DATA / FORM, tmp_path / "무압축.hwp", FileHeader=flags(0), DocInfo=plain, BodyText__Section0=plain)
    dst = tmp_path / "o.hwp"
    run(src, dst)
    body = ole.Container.read(str(dst)).find("BodyText/Section0").data
    assert rec.check_paragraphs(rec.parse_records(body)) == []
    assert ole.find_traces(str(dst), EXPECTED[FORM]["must_disappear"], deep=True) == []


@pytest.mark.parametrize("content,word", [
    (b"", "손상"), (b"hello" * 100, "손상"), (b"PK\x03\x04" + bytes(100), "hwpx"),
    (b"HWP Document File V3.00 \x1a" + bytes(100), "3.x"), (olefile.MAGIC + bytes(2000), "손상"),
])
def test_not_hwp(tmp_path, content, word):
    p = tmp_path / "x.hwp"
    p.write_bytes(content)
    with pytest.raises(HandlerError, match=word):
        get_handler(str(p), Settings()).extract()


def test_truncated_and_broken_body(tmp_path):
    raw = (DATA / STAFF).read_bytes()
    p = tmp_path / "x.hwp"
    p.write_bytes(raw[: len(raw) // 2])
    with pytest.raises(HandlerError):
        get_handler(str(p), Settings()).extract()
    src = remake(DATA / FORM, tmp_path / "y.hwp", BodyText__Section0=lambda d: d[: len(d) // 2])
    with pytest.raises(HandlerError):
        get_handler(str(src), Settings()).extract()


def test_refuses_to_overwrite_source(tmp_path):
    p = tmp_path / "a.hwp"
    p.write_bytes((DATA / FORM).read_bytes())
    with pytest.raises(HandlerError, match="원본"):
        run(p, p)
    assert p.read_bytes() == (DATA / FORM).read_bytes()


def test_manual_name(tmp_path):
    dst = tmp_path / "o.hwp"
    run(DATA / FORM, dst, approve=lambda c: False, extra=[Candidate(kind="name", value="이서준")])
    body = "\n".join(texts(dst))
    assert "이서준" not in body and "이 O O" in body and "이동욱" in body
