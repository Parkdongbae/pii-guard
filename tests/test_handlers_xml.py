"""hwpx / docx / pptx 처리기 시험. 모든 값은 가짜이고 입력 파일은 임시 폴더에서 만든다."""
from __future__ import annotations

import io
import re
import struct
import zipfile
from urllib.parse import unquote

import pytest
from lxml import etree

from pii_guard.core.engine import Replacer, scan
from pii_guard.core.settings import Settings
from pii_guard.core.types import Candidate
from pii_guard.handlers import HandlerError, get_handler
from pii_guard.handlers.xmltext import white_png

NAME, NAME2, PHONE, MAIL, RRN = "홍길동", "김철수", "010-1234-5678", "gildong@korea.kr", "900101-1234567"


# ── 재사용 검사기 ────────────────────────────────────────────
def find_leaks(path, forbidden) -> list[tuple[str, str]]:
    """zip 의 모든 항목을 풀어 금지 문자열을 찾는다.

    원시 바이트(UTF-8/UTF-16LE), 항목 이름, 그리고 XML 은 태그를 없앤 글
    (문단 단위로 이어 붙임 — 런에 나뉜 값)까지 본다.
    """
    leaks = []
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None
        for info in z.infolist():
            data = z.read(info)
            texts = [info.filename, unquote(info.filename)]
            if info.filename.endswith((".xml", ".rels", ".hpf", ".rdf")):
                root = etree.fromstring(data)
                texts.append(unquote(data.decode("utf-8", "ignore")))
                for p in root.iter("{*}p"):
                    texts.append("".join(p.itertext()))
                    for tag in ("{*}t", "{*}delText", "{*}instrText"):
                        texts.append("".join("".join(t.itertext()) for t in p.iter(tag)))
                texts += [v for e in root.iter(etree.Element) for v in e.attrib.values()]
            for word in forbidden:
                if word.encode("utf-8") in data or word.encode("utf-16-le") in data or any(word in t for t in texts):
                    leaks.append((info.filename, word))
    return leaks


def assert_untouched(src, dst, changed: set[str]) -> None:
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(dst) as b:
        assert a.namelist() == b.namelist()
        for x, y in zip(a.infolist(), b.infolist()):
            assert x.compress_type == y.compress_type and x.date_time == y.date_time
            if x.filename not in changed:
                assert a.read(x) == b.read(y), x.filename


def run(src, dst, settings=None, extra=(), values=None):
    """검사 → high/medium 승인 → 저장. (후보, 보고서, 결과 단위들)"""
    s = settings or Settings()
    h = get_handler(str(src), s)
    units = h.extract()
    cands = scan(units, s)
    ok = [c for c in cands if c.checked] if values is None else [Candidate(k, v) for k, v in values]
    ok += [Candidate("name", n) for n in extra]
    report = h.write(Replacer(s, ok, units), str(dst))
    return cands, report, get_handler(str(dst), s).extract()


def texts(units):
    return [u.text for u in units]


def by_value(cands):
    return {c.value: c for c in cands}


def make_zip(path, members, stored=("mimetype",)):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            info = zipfile.ZipInfo(name, (2024, 3, 4, 5, 6, 8))
            info.compress_type = zipfile.ZIP_STORED if name in stored or name.endswith(".png") else zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return path


# ── hwpx ────────────────────────────────────────────────────
DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>'
HP = 'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"'
LINESEG = '<hp:linesegarray><hp:lineseg textpos="0" vertpos="0"/></hp:linesegarray>'


def hp(*runs, extra=""):
    body = "".join(f'<hp:run charPrIDRef="{i}"><hp:t>{r}</hp:t></hp:run>' for i, r in enumerate(runs))
    return f'<hp:p id="0">{extra}{body}{LINESEG}</hp:p>'


def htable(rows):
    trs = ""
    for r, row in enumerate(rows):
        tcs = "".join(
            f'<hp:tc><hp:subList>{c if c.startswith("<") else hp(c)}</hp:subList>'
            f'<hp:cellAddr colAddr="{i}" rowAddr="{r}"/></hp:tc>'
            for i, c in enumerate(row)
        )
        trs += f"<hp:tr>{tcs}</hp:tr>"
    return f'<hp:p id="0"><hp:run><hp:tbl rowCnt="{len(rows)}">{trs}</hp:tbl><hp:t/></hp:run>{LINESEG}</hp:p>'


def make_hwpx(path, body, prv="", **more):
    members = {
        "mimetype": "application/hwp+zip",
        "version.xml": DECL + "<v/>",
        "Contents/header.xml": DECL + '<h><font face="홍길동체"/><x id="2025000123"/></h>',
        "BinData/image1.bmp": bytes(range(256)) * 9,
        "Contents/section0.xml": DECL + f"<hs:sec {HP}>{body}</hs:sec>",
        "Preview/PrvText.txt": prv,
        "Preview/PrvImage.png": white_png(72, 101)[:-12] + b"SECRETPIXELS",
        "Contents/content.hpf": DECL + '<opf:package xmlns:opf="http://www.idpf.org/2007/opf/"><opf:metadata>'
        f'<opf:title>{NAME} 계획서</opf:title><opf:meta name="creator" content="text">작성한이</opf:meta>'
        '<opf:meta name="lastsaveby" content="text">저장한이</opf:meta></opf:metadata></opf:package>',
        "META-INF/manifest.xml": DECL + "<m/>",
    }
    members.update(more.pop("members", {}))
    return make_zip(path, members)


def test_hwpx_everything(tmp_path):
    link = (
        '<hp:run><hp:ctrl><hp:fieldBegin type="HYPERLINK"><hp:parameters>'
        f'<hp:stringParam name="Command">mailto:{MAIL};1;0;0;</hp:stringParam></hp:parameters></hp:fieldBegin></hp:ctrl></hp:run>'
    )
    note = "<hp:shapeComment>그림입니다.\n원본 그림의 이름: 홍길동.jpg\n원본 그림의 크기: 가로 9pixel\n촬영: 김철수</hp:shapeComment>"
    foot = f"<hp:run><hp:ctrl><hp:footNote><hp:subList>{hp('각주 담당자: 박영', '희')}</hp:subList></hp:footNote></hp:ctrl></hp:run>"
    body = (
        hp("담당자: 홍", "길", "동 연락처 010-12", "34-5678")
        + htable([["학교장 성명", hp("김", "철수")], ["이메일", hp(MAIL, extra=link)]])
        + htable([["학번", "성명"], ["30101", "이영희"], ["30102", "최민수"]])
        + f"<hp:p id='0'><hp:run><hp:pic>{note}</hp:pic><hp:t>바뀌지 않는 글</hp:t></hp:run>{LINESEG}</hp:p>"
        + hp("본문", extra=foot)
        + hp("번호 30101 은 그대로")
    )
    src = make_hwpx(tmp_path / "가 나.hwpx", body, prv=f"담당자: {NAME} {PHONE}\r\n<학번><성명>\r\n<30101><이영희>")
    before = src.read_bytes()
    dst = tmp_path / "out.hwpx"
    cands, report, units = run(src, dst)

    got = by_value(cands)
    for n in (NAME, NAME2, "이영희", "최민수", "박영희"):
        assert got[n].confidence == "high", n
    assert got["30101"].kind == "student_id"
    assert find_leaks(dst, [NAME2, "이영희", "최민수", "박영희", PHONE, MAIL, "SECRETPIXELS", "작성한이", "저장한이", "홍길동.jpg"]) == []
    # 글꼴 이름('홍길동체')은 사람 이름이 아니므로 건드리지 않는다
    assert {m for m, _ in find_leaks(dst, [NAME])} == {"Contents/header.xml"}
    assert_untouched(src, dst, {"Contents/section0.xml", "Preview/PrvText.txt", "Preview/PrvImage.png", "Contents/content.hpf"})
    assert src.read_bytes() == before

    t = texts(units)
    assert "담당자: 홍OO 연락처 010-0000-0000" in t and "김OO" in t and "번호 30101 은 그대로" in t and "01" in t
    with zipfile.ZipFile(dst) as z:
        assert z.namelist()[0] == "mimetype" and z.infolist()[0].compress_type == zipfile.ZIP_STORED
        sec = z.read("Contents/section0.xml").decode()
        assert sec.startswith(DECL + "<hs:sec xmlns:hp=")
        root = etree.fromstring(sec.encode())
        for p in root.iter("{*}p"):  # 바뀐 문단만 줄 배치 정보를 지운다
            own = "".join(x.text or "" for x in p.iterfind("{*}run/{*}t"))
            assert (p.find("{*}linesegarray") is None) == ("O" in own or "***" in own or own in ("01", "02")), own
        prv = z.read("Preview/PrvText.txt").decode()
        assert prv.startswith("담당자: 홍OO") and "<01><이OO>" in prv
        png = z.read("Preview/PrvImage.png")
        assert struct.unpack(">II", png[16:24]) == (72, 101)
    assert report.replaced["phone"] == 1 and report.replaced["student_id"] == 2


def test_hwpx_inline_elements_inside_text(tmp_path):
    body = (
        hp("성명: 홍<hp:fwSpace/>길<hp:nbSpace/>동<hp:tab width='1'/>010<hp:hyphen/>1234<hp:hyphen/>5678")
        + hp("담당자: 김<hp:markpenBegin/>철<hp:markpenEnd/>수<hp:lineBreak/>끝")
        + hp("AB<hp:lineBreak/>CD")
    )
    src = make_hwpx(tmp_path / "a.hwpx", body)
    s = Settings()
    s.enable_custom = True
    s.custom_rules = [{"pattern": r"B\sC", "is_regex": True, "replacement": "X"}]
    cands, report, units = run(src, tmp_path / "b.hwpx", s)
    t = texts(units)
    assert t[0] == "성명: 홍\u3000O\u00a0O\t010-0000-0000"
    assert t[1] == "담당자: 김OO\n끝"
    assert t[2] == "AB\nCD" and any("줄바꿈" in w for w in report.warnings)


def test_soft_virtual_with_different_length(tmp_path):
    src = make_hwpx(tmp_path / "a.hwpx", hp("앞 AA<hp:nbSpace/>BB<hp:hyphen/>뒤"))
    s = Settings()
    s.enable_custom = True
    s.custom_rules = [{"pattern": r"AA\sBB", "is_regex": True, "replacement": "가림"}]
    _, _, units = run(src, tmp_path / "b.hwpx", s)
    assert texts(units)[0] == "앞 가림-뒤"


def test_hwpx_tracked_deletion_and_nested(tmp_path):
    inner = f"<hp:p id='0'><hp:run><hp:rect><hp:drawText><hp:subList>{hp('강사: 김', '철수')}</hp:subList></hp:drawText></hp:rect><hp:t>동</hp:t></hp:run></hp:p>"
    body = hp("담당자: <hp:deleteBegin/>홍길동<hp:deleteEnd/>김철수") + htable([["비고", inner]])
    src = make_hwpx(tmp_path / "a.hwpx", body)
    run(src, tmp_path / "b.hwpx", extra=[NAME])
    assert find_leaks(tmp_path / "b.hwpx", [NAME + "<", NAME2]) == []


def test_unapproved_value_stays_and_file_is_identical(tmp_path):
    src = make_hwpx(tmp_path / "a.hwpx", hp(f"성명: {NAME} {PHONE}"), prv=NAME)
    s = Settings()
    s.clear_metadata = False
    _, report, _ = run(src, tmp_path / "b.hwpx", s, values=[])
    assert_untouched(src, tmp_path / "b.hwpx", set())
    assert report.replaced == {}


def test_structure_is_not_damaged_by_custom_rule(tmp_path):
    src = make_hwpx(tmp_path / "a.hwpx", hp("값 1234 학생 2025000123"))
    s = Settings()
    s.enable_custom = True
    s.custom_rules = [{"pattern": r"\d+", "is_regex": True, "replacement": "#"}]
    run(src, tmp_path / "b.hwpx", s)
    with zipfile.ZipFile(tmp_path / "b.hwpx") as z:
        assert 'colAddr' not in z.read("Contents/section0.xml").decode()
        assert '<hp:p id="0">' in z.read("Contents/section0.xml").decode()
        assert 'id="2025000123"' in z.read("Contents/header.xml").decode()  # 내부 번호
        assert 'face="홍길동체"' in z.read("Contents/header.xml").decode()


@pytest.mark.parametrize("ext", ["hwpx", "docx", "pptx"])
def test_bad_files(tmp_path, ext):
    for data in (b"garbage", b"", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600):
        p = tmp_path / f"x.{ext}"
        p.write_bytes(data)
        with pytest.raises(HandlerError):
            get_handler(str(p), Settings()).extract()
    make_zip(tmp_path / f"y.{ext}", {"a.txt": "x"})
    with pytest.raises(HandlerError):
        get_handler(str(tmp_path / f"y.{ext}"), Settings()).extract()


def test_encrypted_and_broken_hwpx(tmp_path):
    src = make_hwpx(tmp_path / "a.hwpx", hp("x"), members={"META-INF/manifest.xml": "<m><encryption-data/></m>"})
    with pytest.raises(HandlerError, match="암호"):
        get_handler(str(src), Settings()).extract()
    src = make_hwpx(tmp_path / "b.hwpx", "<broken")
    with pytest.raises(HandlerError, match="손상"):
        get_handler(str(src), Settings()).extract()


def test_never_overwrites_source_and_detects_change(tmp_path):
    src = make_hwpx(tmp_path / "a.hwpx", hp("성명: 홍길동"))
    s = Settings()
    h = get_handler(str(src), s)
    rep = Replacer(s, scan(h.extract(), s), h.extract())
    with pytest.raises(HandlerError):
        h.write(rep, str(src))
    make_hwpx(src, hp("다른 글"))
    with pytest.raises(HandlerError, match="다시 검사"):
        h.write(rep, str(tmp_path / "b.hwpx"))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.hwpx"]


# ── docx ────────────────────────────────────────────────────
W = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"'
)
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WML = "application/vnd.openxmlformats-officedocument.wordprocessingml"


def wp(*runs, extra=""):
    return "<w:p>" + extra + "".join(f"<w:r><w:rPr><w:b/></w:rPr><w:t>{r}</w:t></w:r>" for r in runs) + "</w:p>"


def wtc(content, span=1):
    pr = f'<w:tcPr><w:gridSpan w:val="{span}"/></w:tcPr>' if span > 1 else ""
    pr = pr or "<w:tcPr/>"
    return f"<w:tc>{pr}{content if content.startswith('<') else wp(content)}</w:tc>"


def make_docx(path, body, members=None):
    box = f"<w:txbxContent>{wp('강사: 정', '우성')}</w:txbxContent>"
    textbox = (
        '<w:p><w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><wp:inline><wp:extent cx="1800000" cy="720000"/>'
        f'<wp:docPr id="1" name="글상자 1" descr="{NAME} 사진"/><a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"><wps:wsp><wps:cNvSpPr txBox="1"/>'
        '<wps:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="1800000" cy="720000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></wps:spPr>'
        f'<wps:txbx>{box}</wps:txbx><wps:bodyPr/></wps:wsp></a:graphicData></a:graphic></wp:inline></w:drawing></mc:Choice>'
        '<mc:Fallback><w:pict><v:rect xmlns:v="urn:schemas-microsoft-com:vml" style="width:140pt;height:56pt">'
        f"<v:textbox>{box}</v:textbox></v:rect></w:pict></mc:Fallback></mc:AlternateContent></w:r></w:p>"
    )
    parts = {
        "header1": f"<w:hdr {W}>{wp('작성자: 홍', '길동')}</w:hdr>",
        "footer1": f"<w:ftr {W}>{wp('문의 ' + PHONE)}</w:ftr>",
        "footnotes": f"<w:footnotes {W}><w:footnote w:id=\"1\">{wp('지도교사: 박영', '희')}</w:footnote></w:footnotes>",
        "comments": f"<w:comments {W}><w:comment w:id=\"0\" w:author=\"메모쓴이\" w:initials=\"메\">{wp(NAME + ' 확인')}</w:comment></w:comments>",
    }
    rels = "".join(f'<Relationship Id="r{i}" Type="{REL}/{re.sub(r"[0-9]", "", n)}" Target="{n}.xml"/>' for i, n in enumerate(parts))
    types = "".join(f'<Override PartName="/word/{n}.xml" ContentType="{WML}.{re.sub(r"[0-9]", "", n)}+xml"/>' for n in parts)
    data = {
        "[Content_Types].xml": DECL + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
        f'<Override PartName="/word/document.xml" ContentType="{WML}.document.main+xml"/>'
        '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        f"{types}</Types>",
        "_rels/.rels": DECL + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="a" Type="{REL}/officeDocument" Target="word/document.xml"/>'
        '<Relationship Id="b" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        "</Relationships>",
        "word/document.xml": DECL + f"\r\n<w:document {W}><w:body>{body}{textbox}</w:body></w:document>",
        "word/_rels/document.xml.rels": DECL + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'{rels}<Relationship Id="m" Type="{REL}/hyperlink" Target="mailto:{MAIL}" TargetMode="External"/></Relationships>',
        **{f"word/{n}.xml": DECL + x for n, x in parts.items()},
        "word/media/image1.png": white_png(3, 3),
        "docProps/core.xml": DECL + '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f"<dc:title>{NAME} 보고</dc:title><dc:creator>문서쓴이</dc:creator><cp:lastModifiedBy>저장한이</cp:lastModifiedBy>"
        '<dcterms:created xsi:type="dcterms:W3CDTF">2024-01-02T03:04:05Z</dcterms:created></cp:coreProperties>',
    }
    data.update(members or {})
    return make_zip(path, data)


DOCX_BODY = (
    wp("담당자: 홍", "길동 선생님, 메일 gil", "dong@korea.kr")
    + "<w:tbl><w:tblPr/><w:tblGrid><w:gridCol/><w:gridCol/><w:gridCol/></w:tblGrid><w:tr>" + wtc("학교장 성명") + wtc(wp("김", "철", "수")) + "</w:tr></w:tbl><w:p/>"
    + "<w:tbl><w:tblPr/><w:tblGrid><w:gridCol/><w:gridCol/><w:gridCol/></w:tblGrid><w:tr>" + wtc("구분", 2) + wtc("성명") + "</w:tr>"
    + "".join(f"<w:tr>{wtc('가')}{wtc('나')}{wtc(n)}</w:tr>" for n in ("이영희", "최민수")) + "</w:tbl>"
    + f'<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>HYPERLINK "mailto:gildong</w:instrText></w:r><w:r><w:instrText>@korea.kr"</w:instrText></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>'
    + f'<w:p><w:del w:id="5" w:author="고친이" w:date="2024-01-02T03:04:05Z"><w:r><w:delText>{NAME}</w:delText></w:r></w:del><w:r><w:t>{NAME2}</w:t></w:r></w:p>'
    + wp("주민번호 900101-", "1234567")
    + "<w:p><w:r><w:t>성명</w:t><w:tab/><w:t>홍길동</w:t><w:br/><w:t>010</w:t><w:noBreakHyphen/><w:t>1234-5678</w:t></w:r></w:p>"
)


def test_docx_everything(tmp_path):
    src = make_docx(tmp_path / "a.docx", DOCX_BODY)
    dst = tmp_path / "b.docx"
    cands, report, units = run(src, dst)
    got = by_value(cands)
    for n in (NAME, NAME2, "이영희", "최민수", "박영희", "정우성"):
        assert got[n].confidence == "high", n
    gone = [NAME, NAME2, "이영희", "최민수", "박영희", "정우성", PHONE, MAIL, RRN, "문서쓴이", "저장한이", "메모쓴이", "고친이"]
    assert find_leaks(src, gone) and find_leaks(dst, gone) == []
    assert_untouched(src, dst, {
        "word/document.xml", "word/_rels/document.xml.rels", "word/header1.xml", "word/footer1.xml",
        "word/footnotes.xml", "word/comments.xml", "docProps/core.xml",
    })
    t = texts(units)
    assert "담당자: 홍OO 선생님, 메일 g******@korea.kr" in t
    assert "성명\t홍OO\n010-0000-0000" in t
    with zipfile.ZipFile(dst) as z:
        doc = z.read("word/document.xml").decode()
        assert doc.startswith(DECL + "\r\n<w:document ")
        assert '<w:t xml:space="preserve"> 선생님' in doc
        assert "2024-01-02T03:04:05Z" in z.read("docProps/core.xml").decode()


def test_docx_opens_in_python_docx(tmp_path):
    docx = pytest.importorskip("docx")
    d = docx.Document()
    p = d.add_paragraph("성명: 홍")
    p.add_run("길동").bold = True
    t = d.add_table(2, 2)
    for i, v in enumerate(["성명", "전화", NAME2, PHONE]):
        t.cell(i // 2, i % 2).text = v
    d.sections[0].header.paragraphs[0].text = f"작성자: {NAME}"
    d.core_properties.author = "문서쓴이"
    d.save(tmp_path / "a.docx")
    run(tmp_path / "a.docx", tmp_path / "b.docx")
    assert find_leaks(tmp_path / "b.docx", [NAME, NAME2, PHONE, "문서쓴이"]) == []
    out = docx.Document(tmp_path / "b.docx")
    assert out.paragraphs[0].text == "성명: 홍OO" and out.tables[0].cell(1, 0).text == "김OO"
    assert out.core_properties.author == ""


def test_thumbnails(tmp_path):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (40, 30), "red").save(buf, "JPEG")
    rels = DECL + (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="a" Type="{REL}/officeDocument" Target="word/document.xml"/>'
        '<Relationship Id="t" Type="x/thumbnail" Target="docProps/thumbnail.emf"/></Relationships>'
    )
    src = make_docx(tmp_path / "a.docx", DOCX_BODY, {
        "docProps/thumbnail.jpeg": buf.getvalue(), "docProps/thumbnail.emf": b"EMFDATA", "_rels/.rels": rels,
    })
    run(src, tmp_path / "b.docx")
    with zipfile.ZipFile(tmp_path / "b.docx") as z:
        im = Image.open(io.BytesIO(z.read("docProps/thumbnail.jpeg")))
        assert im.size == (40, 30) and im.getpixel((5, 5)) == (255, 255, 255)
        assert "docProps/thumbnail.emf" not in z.namelist() and b"emf" not in z.read("_rels/.rels")


def test_embedded_files_warn(tmp_path):
    src = make_docx(tmp_path / "a.docx", DOCX_BODY, {"word/embeddings/x.xlsx": b"PK"})
    _, report, _ = run(src, tmp_path / "b.docx")
    assert any("삽입된 파일" in w for w in report.warnings)


# ── pptx ────────────────────────────────────────────────────
def test_pptx_everything(tmp_path):
    pptx = pytest.importorskip("pptx")
    from pptx.util import Inches

    prs = pptx.Presentation()
    prs.core_properties.author = "문서쓴이"
    prs.core_properties.title = f"{NAME} 발표"
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = slide.shapes.add_textbox(0, 0, Inches(4), Inches(1))
    p = box.text_frame.paragraphs[0]
    for r in ("발표자 성명: 홍", "길", "동 "):
        p.add_run().text = r
    link = p.add_run()
    link.text = "메일"
    link.hyperlink.address = f"mailto:{MAIL}"
    box._element.nvSpPr.cNvPr.set("descr", f"{NAME} 소개")
    tb = slide.shapes.add_table(3, 2, 0, 0, Inches(4), Inches(2)).table
    for i, v in enumerate(["성명", "연락처", NAME2, PHONE, "이영희", "010-2222-3333"]):
        tb.cell(i // 2, i % 2).text = v
    group = slide.shapes.add_group_shape()
    group.shapes.add_textbox(0, 0, 9, 9).text_frame.text = "담당교사: 최민수"
    slide.notes_slide.notes_text_frame.text = f"지도교사: 박영희\n{RRN}"
    src, dst = tmp_path / "a.pptx", tmp_path / "b.pptx"
    prs.save(src)

    cands, report, units = run(src, dst)
    got = by_value(cands)
    for n in (NAME, NAME2, "이영희", "박영희", "최민수"):
        assert got[n].confidence == "high", n
    gone = [NAME, NAME2, "이영희", "박영희", "최민수", PHONE, "010-2222-3333", MAIL, RRN, "문서쓴이"]
    assert find_leaks(dst, gone) == []
    assert any(u.location.startswith("슬라이드 1 노트") for u in units)
    out = pptx.Presentation(dst)
    assert out.slides[0].shapes[1].table.cell(1, 0).text == "김OO"
    assert out.slides[0].shapes[0].text_frame.text == "발표자 성명: 홍OO 메일"
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(dst) as b:
        same = [n for n in a.namelist() if a.read(n) == b.read(n)]
        assert "ppt/theme/theme1.xml" in same and "ppt/slideMasters/slideMaster1.xml" in same


def test_pptx_comment_authors(tmp_path):
    src = make_zip(tmp_path / "a.pptx", {
        "ppt/presentation.xml": '<p:presentation xmlns:p="urn:p"/>',
        "ppt/commentAuthors.xml": '<p:l xmlns:p="urn:p"><p:cmAuthor id="0" name="메모쓴이" initials="메"/></p:l>',
        "ppt/comments/comment1.xml": f'<p:l xmlns:p="urn:p"><p:cm authorId="0"><p:text>담당자: {NAME}</p:text></p:cm></p:l>',
    })
    run(src, tmp_path / "b.pptx")
    assert find_leaks(tmp_path / "b.pptx", [NAME, "메모쓴이"]) == []
