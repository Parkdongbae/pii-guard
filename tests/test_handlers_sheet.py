"""xlsx/xls 처리기 테스트. 모든 이름·번호는 가짜이며 입력은 임시 폴더에 만든다."""
from __future__ import annotations

import html
import json
import shutil
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

import openpyxl
import pytest

from pii_guard.core.engine import Replacer, scan
from pii_guard.core.settings import Settings
from pii_guard.core.types import Candidate
from pii_guard.handlers import HandlerError, default_output_path, get_handler

TESTDATA = Path(__file__).resolve().parent.parent / "testdata"

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"


# ---------------------------------------------------------------- 검사기

def assert_no_trace(path, forbidden):
    """zip 의 모든 항목을 풀어 UTF-8 / UTF-16LE / XML 문자 참조를 해제한 글에서 찾는다."""
    hits = []
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            data = z.read(name)
            text = html.unescape(data.decode("utf-8", "ignore"))
            for s in forbidden:
                if s.encode("utf-8") in data or s.encode("utf-16le") in data or s in text:
                    hits.append((name, s))
    assert not hits, hits


# ---------------------------------------------------------------- 입력 만들기

def rels(*items):
    body = "".join(
        f'<Relationship Id="{i}" Type="{R}/{kind}" Target={quoteattr(target)}'
        + (' TargetMode="External"' if external else "")
        + "/>"
        for i, kind, target, external in items
    )
    return f'<Relationships xmlns="{PKG}">{body}</Relationships>'


def sst(*items):
    body = "".join(x if x.startswith("<si>") else f"<si><t>{escape(x)}</t></si>" for x in items)
    return f'<sst xmlns="{MAIN}" count="{len(items)}" uniqueCount="{len(items)}">{body}</sst>'


def s(ref, index):
    return f'<c r="{ref}" t="s"><v>{index}</v></c>'


def n(ref, value, style=0):
    return f'<c r="{ref}" s="{style}"><v>{value}</v></c>'


def sheet(rows, after=""):
    body = "".join(f'<row r="{r}">{"".join(cells)}</row>' for r, cells in rows)
    return f'<worksheet xmlns="{MAIN}" xmlns:r="{R}"><sheetData>{body}</sheetData>{after}</worksheet>'


def make_xlsx(path, sheets, strings=(), extra=None, sheet_names=None, workbook_tail=""):
    """sheets: 시트 XML 목록. extra: {파트 이름: 내용} (덮어쓰기 가능)."""
    names = sheet_names or [f"S{i + 1}" for i in range(len(sheets))]
    entries = "".join(
        f'<sheet name={quoteattr(name)} sheetId="{i + 1}" r:id="rId{i + 1}"/>' for i, name in enumerate(names)
    )
    wb_rels = [(f"rId{i + 1}", "worksheet", f"worksheets/sheet{i + 1}.xml", False) for i in range(len(sheets))]
    wb_rels += [("rId90", "sharedStrings", "sharedStrings.xml", False), ("rId91", "styles", "styles.xml", False)]
    parts = {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/></Types>',
        "_rels/.rels": rels(("rId1", "officeDocument", "xl/workbook.xml", False)),
        "xl/workbook.xml": f'<workbook xmlns="{MAIN}" xmlns:r="{R}"><sheets>{entries}</sheets>{workbook_tail}</workbook>',
        "xl/_rels/workbook.xml.rels": rels(*wb_rels),
        "xl/styles.xml": f'<styleSheet xmlns="{MAIN}"><numFmts count="1">'
        '<numFmt numFmtId="164" formatCode="000\\-0000\\-0000"/></numFmts>'
        '<cellXfs count="3"><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/></cellXfs></styleSheet>',
        "xl/sharedStrings.xml": sst(*strings),
    }
    for i, xml in enumerate(sheets):
        parts[f"xl/worksheets/sheet{i + 1}.xml"] = xml
    parts.update(extra or {})
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            z.writestr(name, data)
    return path


def process(path, settings=None, approve=("high", "medium"), extra=()):
    settings = settings or Settings()
    handler = get_handler(str(path), settings)
    units = handler.extract()
    cands = scan(units, settings)
    approved = [c for c in cands if c.confidence in approve] + list(extra)
    out = default_output_path(str(path), settings)
    report = handler.write(Replacer(settings, approved, units), out)
    return units, cands, out, report


def values(path):
    wb = openpyxl.load_workbook(path)
    return {f"{ws.title}!{c.coordinate}": c.value for ws in wb for r in ws.iter_rows() for c in r if c.value is not None}


def part(path, name):
    with zipfile.ZipFile(path) as z:
        return z.read(name).decode("utf-8")


# ---------------------------------------------------------------- xlsx

def test_shared_strings_split_rich_orphan_and_numbers(tmp_path):
    rich = "<si><r><rPr><b/></rPr><t>남궁</t></r><r><t>민수</t></r><rPh sb=\"0\" eb=\"1\"><t>남궁민수</t></rPh></si>"
    strings = ["학번", "성명", "30101", rich, "금액", "홍길동 학생이 안 씀"]
    rows = [
        (1, [s("A1", 0), s("B1", 1), s("C1", 4)]),
        (2, [s("A2", 2), s("B2", 3), s("C2", 2)]),   # A2 와 C2 는 같은 공유 문자열
        (3, [n("A3", 30102), s("B3", 3), n("C3", 30102)]),
    ]
    src = make_xlsx(tmp_path / "a.xlsx", [sheet(rows)], strings)
    _, _, out, report = process(src)
    cells = values(out)
    assert cells["S1!A2"] == "01" and cells["S1!C2"] == "30101"
    assert cells["S1!A3"] == "02" and cells["S1!C3"] == 30102
    assert cells["S1!B2"] == cells["S1!B3"] == "남OOO"
    assert report.replaced == {"name": 2, "student_id": 2}
    assert_no_trace(out, ["남궁", "민수", "홍길동"])
    table = part(out, "xl/sharedStrings.xml")
    assert "<b/>" in table and "rPh" not in table  # 서식 런은 유지, 윗주 사본은 제거
    count = table.count("<si>")
    assert f'uniqueCount="{count}"' in table


def test_merged_header_date_and_masked_number_format(tmp_path):
    strings = ["반/번호", "성명", "연락처", "생년월일"]
    rows = [
        (1, [s("A1", 0), s("D1", 3), s("E1", 2)]),
        (2, [n("B2", 2026000123), n("D2", 40179, style=1), n("E2", 1012345678, style=2)]),
        (3, [n("B3", "2026000124.0"), n("C3", 1234.5)]),
    ]
    src = make_xlsx(tmp_path / "a.xlsx", [sheet(rows, '<mergeCells count="1"><mergeCell ref="A1:C1"/></mergeCells>')], strings)
    units, _, out, _ = process(src)
    texts = [u.text for u in units]
    assert "2026000123" in texts and "2026000124" in texts and "010-1234-5678" in texts
    assert "40179" not in texts and "1234.5" not in texts
    cells = values(out)
    assert cells["S1!B2"] == cells["S1!B3"] == "**********"
    assert cells["S1!E2"] == "010-0000-0000"
    assert cells["S1!D2"] != "**********"
    assert_no_trace(out, ["2026000123", "2026000124", "1012345678"])


def test_merged_cell_uses_top_left_coordinate(tmp_path):
    src = make_xlsx(
        tmp_path / "a.xlsx",
        [sheet([(5, [s("C5", 0)])], '<mergeCells count="1"><mergeCell ref="B4:C6"/></mergeCells>')],
        ["내용"],
    )
    units = get_handler(str(src), Settings()).extract()
    cell = next(u for u in units if u.text == "내용")
    assert cell.table == (0, 4, 2) and cell.location == "S1!C5"


def test_formulas_validation_links_header_and_names(tmp_path):
    strings = ["성명", "홍길동", "비고"]
    rows = [
        (1, [s("A1", 0), s("B1", 2)]),
        (2, [
            s("A2", 1),
            '<c r="B2" t="str"><f>A2&amp;" 학생"</f><v>홍길동 학생</v></c>',
            '<c r="C2" t="str"><f>RIGHT(A2,2)</f><v>길동</v></c>',
            '<c r="D2"><f>COUNTIF(A:A,"홍길동")</f><v>1</v></c>',
        ]),
        (3, ['<c r="A3" t="str"><f t="shared" ref="A3:A4" si="0">A2</f><v>홍길동</v></c>']),
        (4, ['<c r="A4" t="str"><f t="shared" si="0"/><v>홍길동</v></c>']),
    ]
    after = (
        '<dataValidations count="1"><dataValidation type="list" sqref="E2" prompt="홍길동 선택">'
        '<formula1>"홍길동,김철수"</formula1></dataValidation></dataValidations>'
        '<hyperlinks><hyperlink ref="A2" r:id="rId1" display="홍길동 메일"/></hyperlinks>'
        "<headerFooter><oddHeader>&amp;L담당교사: 홍길동</oddHeader></headerFooter>"
    )
    src = make_xlsx(
        tmp_path / "a.xlsx",
        [sheet(rows, after)],
        strings,
        extra={"xl/worksheets/_rels/sheet1.xml.rels": rels(("rId1", "hyperlink", "mailto:hong.fake@example.com", True))},
        workbook_tail='<definedNames><definedName name="담당">"홍길동"</definedName></definedNames>',
    )
    extra = [Candidate("name", "김철수")]
    _, _, out, _ = process(src, extra=extra)
    assert_no_trace(out, ["홍길동", "김철수", "길동", "hong.fake"])
    xml = part(out, "xl/worksheets/sheet1.xml")
    assert '"홍OO,김OO"' in xml and "담당교사: 홍OO" in xml
    assert 't="shared"' not in xml  # 기준 수식이 바뀌면 공유 수식 전체를 값으로
    assert 'COUNTIF(A:A,"홍OO")' in xml
    assert 'fullCalcOnLoad="1"' in part(out, "xl/workbook.xml")


def test_comments_drawing_chart_cache_and_metadata(tmp_path):
    rows = [(1, [s("A1", 0)]), (2, [s("A2", 1)]), (3, [s("A3", 2)])]
    a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    c = "http://schemas.openxmlformats.org/drawingml/2006/chart"
    comments = (
        f'<comments xmlns="{MAIN}"><authors><author>최작성</author></authors><commentList>'
        '<comment ref="A2" authorId="0"><text><r><t>최작성:</t></r><r><t>\n홍길동 연락 010-1234-5678</t></r></text></comment>'
        "</commentList></comments>"
    )
    drawing = (
        f'<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" xmlns:a="{a}">'
        '<xdr:twoCellAnchor><xdr:sp><xdr:nvSpPr><xdr:cNvPr id="1" name="t" descr="김철수 사진"/></xdr:nvSpPr>'
        "<xdr:txBody><a:p><a:r><a:t>담당 김철</a:t></a:r><a:r><a:t>수 학생</a:t></a:r></a:p></xdr:txBody>"
        "</xdr:sp></xdr:twoCellAnchor></xdr:wsDr>"
    )
    chart = (
        f'<c:chartSpace xmlns:c="{c}" xmlns:a="{a}"><c:chart><c:plotArea><c:barChart><c:ser>'
        "<c:tx><c:v>홍길동</c:v></c:tx><c:cat><c:strRef><c:f>S1!$A$2:$A$3</c:f><c:strCache>"
        '<c:ptCount val="2"/><c:pt idx="0"><c:v>홍길동</c:v></c:pt><c:pt idx="1"><c:v>옛날값 박영수</c:v></c:pt>'
        "</c:strCache></c:strRef></c:cat></c:ser></c:barChart></c:plotArea></c:chart></c:chartSpace>"
    )
    core = (
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>최작성</dc:creator>'
        "<cp:lastModifiedBy>최작성</cp:lastModifiedBy><dc:title>홍길동 자료</dc:title></cp:coreProperties>"
    )
    src = make_xlsx(
        tmp_path / "a.xlsx",
        [sheet(rows)],
        ["성명", "홍길동", "김철수"],
        extra={
            "xl/worksheets/_rels/sheet1.xml.rels": rels(("rId1", "comments", "../comments1.xml", False)),
            "xl/comments1.xml": comments,
            "xl/drawings/drawing1.xml": drawing,
            "xl/charts/chart1.xml": chart,
            "docProps/core.xml": core,
            "docProps/thumbnail.jpeg": "preview",
        },
    )
    _, _, out, _ = process(src)
    assert_no_trace(out, ["홍길동", "김철", "박영수", "최작성", "010-1234-5678"])
    assert "홍OO" in part(out, "xl/charts/chart1.xml") and "김OO" in part(out, "xl/charts/chart1.xml")
    assert "담당 김OO" in part(out, "xl/drawings/drawing1.xml")
    with zipfile.ZipFile(out) as z:
        assert "docProps/thumbnail.jpeg" not in z.namelist()


def test_pivot_and_external_link_caches_are_removed(tmp_path):
    pivot_cache = (
        f'<pivotCacheDefinition xmlns="{MAIN}"><cacheFields count="1"><cacheField name="성명"><sharedItems>'
        '<s v="홍길동"/></sharedItems></cacheField></cacheFields></pivotCacheDefinition>'
    )
    external = (
        f'<externalLink xmlns="{MAIN}"><externalBook><sheetDataSet><sheetData sheetId="0"><row r="1">'
        '<cell r="A1" t="str"><v>박영수</v></cell></row></sheetData></sheetDataSet></externalBook></externalLink>'
    )
    src = make_xlsx(
        tmp_path / "a.xlsx",
        [sheet([(1, [s("A1", 0)]), (2, [s("A2", 1)])])],
        ["성명", "홍길동"],
        extra={
            "xl/pivotCache/pivotCacheDefinition1.xml": pivot_cache,
            "xl/externalLinks/externalLink1.xml": external,
        },
    )
    _, _, out, report = process(src)
    assert_no_trace(out, ["홍길동", "박영수"])
    with zipfile.ZipFile(out) as z:
        assert not any("pivotCache" in x for x in z.namelist())
    assert any("피벗" in w for w in report.warnings)


def test_sheet_name_and_table_header(tmp_path):
    table = (
        f'<table xmlns="{MAIN}" id="1" name="T" displayName="T" ref="A1:B2"><tableColumns count="2">'
        '<tableColumn id="1" name="홍길동"/><tableColumn id="2" name="홍길순"/></tableColumns></table>'
    )
    first = sheet([(1, [s("A1", 0), s("B1", 1)]), (2, [n("A2", 1), n("B2", 2)])])
    second = sheet([(1, ['<c r="A1"><f>\'홍길동\'!A2+1</f><v>2</v></c>'])])
    src = make_xlsx(
        tmp_path / "a.xlsx",
        [first, second],
        ["홍길동", "홍길순"],
        sheet_names=["홍길동", "요약"],
        extra={
            "xl/worksheets/_rels/sheet1.xml.rels": rels(("rId1", "table", "../tables/table1.xml", False)),
            "xl/tables/table1.xml": table,
        },
    )
    settings = Settings(name_mask_char="*")
    _, _, out, _ = process(src, settings, extra=[Candidate("name", "홍길동"), Candidate("name", "홍길순")])
    assert_no_trace(out, ["홍길동", "홍길순"])
    wb = openpyxl.load_workbook(out)
    name = wb.sheetnames[0]
    assert name == "홍○○"  # '*' 는 시트 이름에 쓸 수 없다
    assert wb[name]["A1"].value == "홍**" and wb[name]["B1"].value == "홍**2"  # 표 머리글은 서로 달라야 한다
    assert 'name="홍**2"' in part(out, "xl/tables/table1.xml")
    assert f"'{name}'!A2+1" in part(out, "xl/worksheets/sheet2.xml")


def test_untouched_members_and_original_unchanged(tmp_path):
    src = make_xlsx(
        tmp_path / "한글 경로.xlsx",
        [sheet([(1, [s("A1", 0)])])],
        ["내용 없음"],
        extra={"xl/media/image1.png": b"\x89PNG-fake"},
    )
    before = src.read_bytes()
    handler = get_handler(str(src), Settings())
    units = handler.extract()
    out = str(tmp_path / "결과.xlsx")
    report = handler.write(Replacer(Settings(), [], units), out)
    assert src.read_bytes() == before and report.replaced == {}
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(out) as b:
        assert a.namelist() == b.namelist()
        assert all(a.read(x) == b.read(x) for x in a.namelist())
    assert any("그림" in w for w in handler.warnings)
    with pytest.raises(HandlerError):
        handler.write(Replacer(Settings(), [], units), str(src))


@pytest.mark.parametrize("content", [b"not a zip", b"\xd0\xcf\x11\xe0encrypted", b"PK\x03\x04broken"])
def test_damaged_or_encrypted_xlsx(tmp_path, content):
    path = tmp_path / "x.xlsx"
    path.write_bytes(content)
    with pytest.raises(HandlerError):
        get_handler(str(path), Settings()).extract()


# ---------------------------------------------------------------- xls

@pytest.mark.parametrize("content", [b"<html><table></table></html>", b"garbage" * 100, b"\xd0\xcf\x11\xe0" + b"\0" * 600])
def test_damaged_xls(tmp_path, content):
    path = tmp_path / "x.xls"
    path.write_bytes(content)
    with pytest.raises(HandlerError):
        get_handler(str(path), Settings()).extract()


def test_xlsx_with_xls_extension(tmp_path):
    src = make_xlsx(tmp_path / "a.xls", [sheet([(1, [s("A1", 0)]), (2, [s("A2", 1)])])], ["성명", "홍길동"])
    _, _, out, _ = process(src)
    assert out.endswith(".xlsx")
    assert_no_trace(out, ["홍길동"])


@pytest.mark.parametrize("name", ["학생명렬표.xlsx", "동아리명단.xls"])
def test_testdata_against_answers(tmp_path, name):
    if not (TESTDATA / name).exists():
        pytest.skip("testdata 없음")
    expected = json.loads((TESTDATA / "expected.json").read_text(encoding="utf-8"))[name]
    src = tmp_path / name
    shutil.copy(TESTDATA / name, src)
    # '한결' 은 성씨 규칙(low) 후보라 검토 화면에서 사용자가 고르는 대상
    low_only = {"한결"}
    settings = Settings()
    handler = get_handler(str(src), settings)
    units = handler.extract()
    approved = [c for c in scan(units, settings) if c.confidence != "low" or c.value in low_only]
    out = default_output_path(str(src), settings)
    handler.write(Replacer(settings, approved, units), out)

    assert_no_trace(out, expected["must_disappear"])
    with zipfile.ZipFile(out) as z:
        everything = html.unescape("\n".join(z.read(x).decode("utf-8", "ignore") for x in z.namelist()))
    assert [m for m in expected["must_remain"] if m not in everything] == []
    cells = values(out)
    unchanged = expected.get("unchanged_cells", {})
    assert all(cells[k] == v for k, v in unchanged.items())
    remaining = [k for k, v in cells.items() if str(v) in expected["student_ids"] and k not in unchanged]
    assert remaining == []
    assert all(i[-2:] in map(str, cells.values()) for i in expected["student_ids"])
