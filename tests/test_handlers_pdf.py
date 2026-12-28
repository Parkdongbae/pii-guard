"""PDF 처리기 테스트. 모든 이름·번호는 가짜다."""
import io
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

pymupdf = pytest.importorskip("pymupdf")
np = pytest.importorskip("numpy")
from PIL import Image, ImageDraw  # noqa: E402

from pii_guard.core.engine import Replacer, scan  # noqa: E402
from pii_guard.core.settings import Settings  # noqa: E402
from pii_guard.core.types import Candidate  # noqa: E402
from pii_guard.handlers.base import HandlerError, get_handler  # noqa: E402
from pii_guard.handlers.pdf import OCR_WARNING, _estimate_boxes  # noqa: E402
from pii_guard.ocr import engine as ocr_engine  # noqa: E402

NAME, PHONE, MAIL = "홍길동", "010-1234-5678", "gil_dong.fake@example.com"
FILLER = "이 문서는 시험용으로 만든 안내문이며 충분히 긴 글을 담고 있습니다."


def put(page, x, y, text, size=11, font="korea", **kw):
    page.insert_text((x, y), text, fontname=font, fontsize=size, **kw)


def new_doc(filler=True, **kw):
    doc = pymupdf.open()
    page = doc.new_page(**kw)
    if filler:
        put(page, 50, 40, FILLER)
    return doc, page


def save(doc, tmp_path, name="원본 문서.pdf", **kw):
    path = tmp_path / name
    doc.save(str(path), **kw)
    return path


def run(path, settings=None, names=(), progress=None):
    settings = settings or Settings()
    before = path.read_bytes()
    handler = get_handler(str(path), settings, progress)
    units = handler.extract()
    approved = [c for c in scan(units, settings) if c.confidence != "low"]
    approved += [Candidate("name", n) for n in names]
    out = path.with_name("결과.pdf")
    report = handler.write(Replacer(settings, approved, units), str(out))
    assert path.read_bytes() == before
    return handler, units, report, out


def text_of(path):
    with pymupdf.open(str(path)) as doc:
        return "\n".join(p.get_text(clip=pymupdf.INFINITE_RECT()) for p in doc)


def everything(path):
    """파일 원본 바이트 + 모든 객체와 풀어 낸 스트림."""
    data = [Path(path).read_bytes()]
    with pymupdf.open(str(path)) as doc:
        for x in range(1, doc.xref_length()):
            data.append(doc.xref_object(x).encode())
            if doc.xref_is_stream(x):
                data.append(doc.xref_stream(x) or b"")
        data.append(repr((doc.metadata, doc.get_toc(), doc.get_xml_metadata())).encode())
    return b"\0".join(data)


def assert_gone(path, *values):
    blob, text = everything(path), re.sub(r"\s", "", text_of(path))
    for v in values:
        assert v.replace(" ", "") not in text
        utf16 = v.encode("utf-16-be")
        for form in (v.encode(), utf16, utf16.hex().encode(), utf16.hex().upper().encode()):
            assert form not in blob, v


def words(path, pno=0):
    with pymupdf.open(str(path)) as doc:
        return {w[4]: w[:4] for w in doc[pno].get_text("words")}


def letters(path, wanted):
    """글자들의 가로 위치."""
    with pymupdf.open(str(path)) as doc:
        return [ch["origin"][0] for b in doc[0].get_text("rawdict")["blocks"] for ln in b.get("lines", ())
                for s in ln["spans"] for ch in s["chars"] if ch["c"] in wanted]


# ------------------------------------------------------------------ 텍스트 모드

def test_replaces_text_and_keeps_rest(tmp_path):
    doc, page = new_doc()
    put(page, 50, 100, f"담임: {NAME}")
    put(page, 50, 120, f"연락처 {PHONE} 이메일 {MAIL}")
    put(page, 50, 140, "참가비 30,101원 문의 1588-1234")
    _, _, report, out = run(save(doc, tmp_path))
    assert report.replaced == {"name": 1, "phone": 1, "email": 1}
    assert_gone(out, NAME, PHONE, MAIL, "1234-5678")
    text = text_of(out)
    for kept in (FILLER, "30,101원", "1588-1234", "담임", "@example.com"):
        assert kept in text
    assert text.count("O") >= 2


@pytest.mark.parametrize("prefix", ["", "/F 11 Tf 80 Tz ", "2 Tc ", "3 Tw "])
def test_following_text_does_not_move(tmp_path, prefix):
    """MuPDF 가 지운 글자의 폭을 빠뜨려 뒤 글이 밀리는 것을 되돌린다."""
    doc, page = new_doc()
    put(page, 50, 100, f"AAA {PHONE} BBB 010-8765-4321 CCC", font="helv")
    if prefix:
        xref = page.get_contents()[-1]
        body = doc.xref_stream(xref)
        ops = prefix.replace("/F 11 Tf ", "").encode()
        doc.update_stream(xref, re.sub(rb"(\[<|\[\()", lambda m: ops + m.group(1), body, count=1))
    path = save(doc, tmp_path)
    _, _, report, out = run(path)
    assert report.replaced == {"phone": 2}
    assert not pymupdf.open(str(out))[0].get_images()      # 이미지로 바꾸지 않고 해냈다
    assert letters(out, "ABC") == [pytest.approx(x, abs=0.2) for x in letters(path, "ABC")]


def test_following_korean_text_does_not_move(tmp_path):
    doc, page = new_doc()
    put(page, 50, 100, f"담임 {NAME} 선생님 안내 끝")
    path = save(doc, tmp_path)
    old = words(path)
    _, _, _, out = run(path)
    assert words(out)["안내"] == pytest.approx(old["안내"], abs=0.2)
    assert words(out)["끝"] == pytest.approx(old["끝"], abs=0.2)
    assert_gone(out, NAME)


def test_tight_lines_keep_neighbours(tmp_path):
    doc, page = new_doc()
    put(page, 50, 100, "윗줄은 그대로 있어야 합니다")
    put(page, 50, 109, f"담임 {NAME} 입니다")
    put(page, 50, 118, "아랫줄도 그대로 있어야 합니다")
    _, _, _, out = run(save(doc, tmp_path))
    text = text_of(out)
    assert "윗줄은 그대로 있어야 합니다" in text and "아랫줄도 그대로 있어야 합니다" in text
    assert_gone(out, NAME)


def test_table_cells_are_separate_units_with_context(tmp_path):
    doc, page = new_doc()
    rows = [("학번", "성명", "비고"), ("30101", "홍길동", "30102"), ("30102", "김철수", "이상 없음")]
    xs = (50, 100, 140, 260)
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            page.draw_rect(pymupdf.Rect(xs[c], 100 + 20 * r, xs[c + 1], 120 + 20 * r))
            put(page, xs[c] + 3, 114 + 20 * r, value, font="helv" if value.isdigit() else "korea")
    _, units, report, out = run(save(doc, tmp_path))
    texts = [u.text for u in units]
    for row in rows:
        for value in row:
            assert value in texts
    assert report.replaced == {"student_id": 2, "name": 2}
    assert_gone(out, "홍길동", "김철수", "30101")
    assert "30102" in text_of(out)                          # 비고 칸의 숫자는 학번이 아니다
    assert "이상 없음" in text_of(out)


def test_spaced_label_and_name_stay_whole(tmp_path):
    doc, page = new_doc()
    for x, ch in ((50, "성"), (90, "명")):
        put(page, x, 100, ch)
    for x, ch in ((150, "홍"), (170, "길"), (190, "동")):
        put(page, x, 100, ch)
    page.draw_line((130, 85), (130, 105))
    _, units, report, out = run(save(doc, tmp_path))
    assert {"성명", "홍길동"} <= {re.sub(r"\s+", "", u.text) for u in units}
    assert report.replaced == {"name": 1}
    assert_gone(out, NAME)


def test_value_wrapped_over_two_lines(tmp_path):
    doc, page = new_doc()
    put(page, 50, 100, "문의는 담당자에게 010-1234-")
    put(page, 50, 116, "5678 번으로 주시고 담당자는")
    put(page, 50, 160, "이번 행사의 진행을 맡은 홍길")
    put(page, 50, 176, "동은 다음 주에 안내합니다")
    _, units, report, out = run(save(doc, tmp_path), names=[NAME])
    assert PHONE in [u.text for u in units]
    assert report.replaced == {"phone": 1, "name": 1}
    assert_gone(out, "5678", "홍길", "1234-")
    assert "번으로 주시고" in text_of(out)


def test_stacked_emails_are_not_joined(tmp_path):
    doc, page = new_doc()
    put(page, 50, 100, "aaa.fake@example.com", font="helv")
    put(page, 50, 116, "bbb.fake@example.com", font="helv")
    _, units, report, _ = run(save(doc, tmp_path))
    assert report.replaced == {"email": 2}
    assert not [u for u in units if "줄바꿈" in u.location]


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_rotated_page(tmp_path, rotation):
    doc, page = new_doc()
    page.set_rotation(rotation)
    # 돌려 놓은 쪽에서 바로 보이도록 글자도 돌려 쓴다
    inverse = page.derotation_matrix
    for y, text in ((120, f"성명 {NAME} 확인"), (150, f"전화 {PHONE} 확인")):
        put(page, *(pymupdf.Point(60, y) * inverse), text, rotate=rotation)
    path = save(doc, tmp_path)
    handler, units, report, out = run(path)
    boxes = [u.bbox for u in units if "확인" in u.text]
    assert len(boxes) == 2 and all(b[2] - b[0] > b[3] - b[1] for b in boxes)
    assert report.replaced == {"name": 1, "phone": 1}
    assert_gone(out, NAME, PHONE)
    assert not pymupdf.open(str(out))[0].get_images()
    assert words(out)["전화"] == pytest.approx(words(path)["전화"], abs=0.3)


def test_form_xobject_text(tmp_path):
    inner = pymupdf.open()
    p = inner.new_page(width=300, height=100)
    put(p, 10, 30, f"담임: {NAME} 드림")
    doc, page = new_doc()
    page.show_pdf_page(pymupdf.Rect(50, 100, 350, 200), inner, 0)
    second = doc.new_page()
    put(second, 50, 40, FILLER)
    second.show_pdf_page(pymupdf.Rect(50, 100, 350, 200), inner, 0)
    _, _, report, out = run(save(doc, tmp_path))
    assert report.replaced == {"name": 2}
    assert_gone(out, NAME)
    assert FILLER in text_of(out)


# ------------------------------------------------------------------ 본문 밖

def test_everything_outside_the_page_text(tmp_path):
    doc, page = new_doc()
    put(page, 50, 100, f"담임: {NAME}")
    put(page, 50, -30, f"쪽 밖 {PHONE}")
    page.add_freetext_annot(pymupdf.Rect(50, 150, 300, 170), "메모 010-2222-3333", fontname="korea")
    page.add_text_annot((300, 300), "접힌 메모 010-3333-4444")
    widget = pymupdf.Widget()
    widget.rect = pymupdf.Rect(50, 200, 250, 220)
    widget.field_name, widget.field_type = "f1", pymupdf.PDF_WIDGET_TYPE_TEXT
    widget.field_value = "010-4444-5555"
    page.add_widget(widget)
    page.insert_link({"kind": pymupdf.LINK_URI, "uri": f"mailto:{MAIL}", "from": pymupdf.Rect(50, 90, 90, 100)})
    page.insert_link({"kind": pymupdf.LINK_URI, "uri": "https://example.com/", "from": pymupdf.Rect(0, 0, 9, 9)})
    doc.embfile_add("명단.txt", f"{NAME} 010-5555-6666".encode())
    doc.set_toc([[1, "안내", 1], [1, f"담임: {NAME}", 1]])
    doc.set_metadata({"author": "김가짜", "title": f"{NAME} 안내문", "creator": "김가짜 프로그램"})
    doc.set_xml_metadata("<x:xmpmeta xmlns:x='adobe:ns:meta/'>김가짜</x:xmpmeta>")
    _, _, report, out = run(save(doc, tmp_path))
    assert_gone(out, NAME, PHONE, MAIL, "010-2222-3333", "010-3333-4444", "010-4444-5555",
                "010-5555-6666", "김가짜")
    assert any("첨부" in w for w in report.warnings) and any("메모" in w for w in report.warnings)
    with pymupdf.open(str(out)) as result:
        assert result.embfile_count() == 0
        assert [t[1] for t in result.get_toc()] == ["안내", "담임: 홍OO"]
        assert [x["uri"] for x in result[0].get_links()] == ["https://example.com/"]
        assert result.metadata["title"] == "홍OO 안내문"


def test_keeps_metadata_when_asked(tmp_path):
    doc, _ = new_doc()
    doc.set_metadata({"author": "기획부", "title": "안내문"})
    _, _, _, out = run(save(doc, tmp_path), Settings(clear_metadata=False))
    assert pymupdf.open(str(out)).metadata["author"] == "기획부"


def test_old_revision_is_dropped(tmp_path):
    doc, page = new_doc()
    put(page, 50, 100, f"담임: {NAME}", font="korea")
    page.insert_text((50, 130), "OLDSECRET", fontname="helv")
    path = save(doc, tmp_path)
    doc = pymupdf.open(str(path))
    xref = doc[0].get_contents()[-1]
    doc.update_stream(xref, b" ")
    doc.saveIncr()
    doc.close()
    _, _, _, out = run(path)
    assert out.read_bytes().count(b"%%EOF") == 1
    assert_gone(out, NAME, "OLDSECRET", "4f4c44534543524554")


def test_actual_text_copy_is_removed(tmp_path):
    doc, page = new_doc()
    put(page, 50, 100, f"TEL {PHONE}", font="helv")
    xref = page.get_contents()[-1]
    body = doc.xref_stream(xref)
    body = body.replace(b"BT", b"/Span <</ActualText (TEL " + PHONE.encode() + b")>> BDC BT", 1)
    doc.update_stream(xref, body.replace(b"ET", b"ET EMC", 1))
    _, _, report, out = run(save(doc, tmp_path))
    assert report.replaced == {"phone": 1}
    assert_gone(out, PHONE)


# ------------------------------------------------------------------ 오류

def test_password_and_broken_files(tmp_path):
    doc, _ = new_doc()
    locked = save(doc, tmp_path, "잠김.pdf", encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
    with pytest.raises(HandlerError, match="암호"):
        get_handler(str(locked), Settings()).extract()
    broken = tmp_path / "깨짐.pdf"
    for data in (b"", b"not a pdf at all" * 20):
        broken.write_bytes(data)
        with pytest.raises(HandlerError):
            get_handler(str(broken), Settings()).extract()
    with pytest.raises(HandlerError):
        get_handler(str(tmp_path / "없음.pdf"), Settings()).extract()


def test_refuses_to_overwrite_source(tmp_path):
    doc, _ = new_doc()
    path = save(doc, tmp_path)
    handler = get_handler(str(path), Settings())
    units = handler.extract()
    with pytest.raises(HandlerError):
        handler.write(Replacer(Settings(), [], units), str(path))


# ------------------------------------------------------------------ OCR 모드 (가짜 인식기)

W, H = 1240, 1754                       # 150 dpi A4
MARKS = {                               # 인식기가 '읽을' 글과 이미지 안의 위치(비율)
    "성명": (0.10, 0.20, 0.16, 0.22),
    "홍길동": (0.30, 0.20, 0.42, 0.22),
    "전화 010-1234-5678": (0.10, 0.30, 0.50, 0.32),
}


def scan_jpeg(seed=0, blank=False):
    """개인정보 자리에 새까만 막대를 그린 가짜 스캔."""
    img = Image.new("L", (W, H), 245)
    draw = ImageDraw.Draw(img)
    draw.text((20, 20 + seed), f"page {seed}", fill=0)
    if not blank:
        for x0, y0, x1, y1 in MARKS.values():
            draw.rectangle((x0 * W, y0 * H, x1 * W, y1 * H), fill=0)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


@pytest.fixture
def fake_ocr(monkeypatch):
    calls = []

    def recognize(image):
        assert image.dtype == np.uint8 and image.ndim == 3 and image.shape[2] == 3
        calls.append(image.shape)
        h, w = image.shape[:2]
        lines = []
        for text, (x0, y0, x1, y1) in MARKS.items():
            if image[int((y0 + y1) / 2 * h), int((x0 + x1) / 2 * w)].max() < 128:
                lines.append(ocr_engine.OcrLine(text, (x0 * w, y0 * h, x1 * w, y1 * h), 0.99))
        return lines

    monkeypatch.setattr(ocr_engine, "is_available", lambda: True)
    monkeypatch.setattr(ocr_engine, "recognize", recognize)
    return calls


def darkness(gray, box):
    h, w = gray.shape
    x0, y0, x1, y1 = box
    return float((gray[int(y0 * h) + 2:int(y1 * h) - 2, int(x0 * w) + 2:int(x1 * w) - 2] < 100).mean())


def test_scan_page_is_replaced_by_one_clean_image(tmp_path, fake_ocr):
    doc, page = new_doc(filler=False)
    page.insert_image(page.rect, stream=scan_jpeg())
    other = doc.new_page()
    other.insert_image(other.rect, stream=scan_jpeg(7, blank=True))
    seen = []
    handler, units, report, out = run(save(doc, tmp_path), progress=lambda m, f: seen.append(f))
    assert len(fake_ocr) == 2                                # 저장할 때 다시 인식하지 않는다
    assert report.replaced == {"name": 1, "phone": 1}
    assert OCR_WARNING in report.warnings
    assert len(seen) >= 4 and seen[-1] == 1.0
    assert {u.page for u in units} == {0}
    with pymupdf.open(str(out)) as result:
        assert result[0].rect == pymupdf.Rect(0, 0, 595, 842)
        assert len(result[0].get_images()) == 1
        images = [np.asarray(Image.open(io.BytesIO(result.extract_image(x)["image"])).convert("L"))
                  for x in range(1, result.xref_length()) if result.xref_get_key(x, "Subtype")[1] == "/Image"]
        assert len(images) == 2                              # 새 쪽 이미지 + 손대지 않은 둘째 쪽
        for gray in images:
            assert darkness(gray, MARKS["홍길동"]) < 0.3
            x0, y0, x1, y1 = MARKS["전화 010-1234-5678"]
            assert darkness(gray, (x0 + 0.4 * (x1 - x0), y0, x1, y1)) < 0.4
        assert darkness(images[0], MARKS["성명"]) > 0.9 or darkness(images[1], MARKS["성명"]) > 0.9
        assert result.extract_image(result[1].get_images()[0][0])["image"] == scan_jpeg(7, blank=True)


def test_old_scan_is_gone_when_pages_share_resources(tmp_path, fake_ocr):
    """자원 목록을 함께 쓰는 PDF: 다른 쪽의 목록에 옛 스캔 그림이 남으면 안 된다."""
    doc, page = new_doc(filler=False)
    page.insert_image(page.rect, stream=scan_jpeg())
    other = doc.new_page()
    other.insert_image(other.rect, stream=scan_jpeg(7, blank=True))
    page, other = doc[0], doc[1]
    a, b = page.get_images()[0], other.get_images()[0]
    shared = doc.get_new_xref()
    doc.update_object(shared, f"<</XObject<</A {a[0]} 0 R/B {b[0]} 0 R>>>>")
    for p, old, new in ((page, a[7], b"/A"), (other, b[7], b"/B")):
        xref = p.get_contents()[0]
        doc.update_stream(xref, doc.xref_stream(xref).replace(b"/" + old.encode(), new))
        doc.xref_set_key(p.xref, "Resources", f"{shared} 0 R")
    path = save(doc, tmp_path)
    _, _, _, out = run(path)
    assert scan_jpeg() in path.read_bytes()
    assert scan_jpeg() not in out.read_bytes()
    with pymupdf.open(str(out)) as result:
        assert sum(result.xref_get_key(x, "Subtype")[1] == "/Image" for x in range(1, result.xref_length())) == 2
        assert result[1].get_pixmap().samples == pymupdf.open(str(path))[1].get_pixmap().samples


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_rotated_scan_keeps_orientation(tmp_path, fake_ocr, rotation):
    doc, page = new_doc(filler=False, width=595, height=842) if rotation % 180 == 0 else new_doc(
        filler=False, width=842, height=595)
    page.set_rotation(rotation)
    page.insert_image(page.rect * page.derotation_matrix, stream=scan_jpeg(), rotate=rotation,
                      keep_proportion=False)
    path = save(doc, tmp_path)
    _, _, report, out = run(path)
    assert report.replaced == {"name": 1, "phone": 1}
    before, after = (np.frombuffer(p.samples, np.uint8).reshape(p.h, p.w, 3)[..., 0].astype(int)
                     for p in (pymupdf.open(str(f))[0].get_pixmap(dpi=100) for f in (path, out)))
    assert before.shape == after.shape
    assert darkness(after, MARKS["성명"]) > 0.9
    assert darkness(after, MARKS["홍길동"]) < 0.3
    assert (abs(before - after) > 60).mean() < 0.02


def test_searchable_scan_masks_picture_and_hidden_text(tmp_path, fake_ocr):
    doc, page = new_doc(filler=False)
    page.insert_image(page.rect, stream=scan_jpeg())
    put(page, 60, 180, "성명", render_mode=3)
    put(page, 180, 180, NAME, render_mode=3)
    put(page, 60, 265, f"전화 {PHONE}", render_mode=3)
    put(page, 60, 400, f"{FILLER} 010-9999-8888", render_mode=3)
    _, _, report, out = run(save(doc, tmp_path))
    assert_gone(out, NAME, PHONE, "010-9999-8888")
    assert report.replaced["phone"] == 2                     # 겹치는 것은 한 번만 센다
    assert darkness(np.asarray(Image.open(io.BytesIO(
        pymupdf.open(str(out))[0].get_pixmap().tobytes("png"))).convert("L")), MARKS["홍길동"]) < 0.3


def test_ocr_off_or_missing_warns(tmp_path, monkeypatch):
    doc, page = new_doc(filler=False)
    page.insert_image(page.rect, stream=scan_jpeg())
    path = save(doc, tmp_path)
    monkeypatch.setattr(ocr_engine, "recognize", lambda image: pytest.fail("불리면 안 됨"))
    for settings, available in ((Settings(pdf_ocr=False), True), (Settings(), False)):
        monkeypatch.setattr(ocr_engine, "is_available", lambda: available)
        _, units, report, _ = run(path, settings)
        assert units == [] and any("검사하지 않았습니다: 1쪽" in w for w in report.warnings)


def test_short_text_page_without_pictures_needs_no_ocr(tmp_path, fake_ocr):
    doc, page = new_doc(filler=False)
    put(page, 50, 100, f"담임: {NAME}")
    doc.new_page()                                           # 빈 쪽
    _, _, report, out = run(save(doc, tmp_path))
    assert fake_ocr == [] and report.replaced == {"name": 1} and report.warnings == []
    assert_gone(out, NAME)


def test_estimated_boxes_cover_line():
    boxes = _estimate_boxes("가 1-나", (10, 0, 110, 20))
    assert len(boxes) == 5 and boxes[0][0] == 10 and boxes[-1][2] == 110
    assert all(a[2] >= b[0] for a, b in zip(boxes, boxes[1:]))
    assert boxes[0][2] - boxes[0][0] > boxes[2][2] - boxes[2][0]


@pytest.mark.skipif(not ocr_engine.is_available(), reason="OCR 모델 없음")
@pytest.mark.skipif(not Path(r"C:\Windows\Fonts\malgun.ttf").exists(), reason="맑은 고딕 없음")
def test_real_ocr_round_trip(tmp_path):
    from PIL import ImageFont

    img = Image.new("L", (1654, 2339), 250)
    font = ImageFont.truetype(r"C:\Windows\Fonts\malgun.ttf", 40)
    draw = ImageDraw.Draw(img)
    draw.text((200, 400), "성명", font=font, fill=10)
    draw.text((500, 400), NAME, font=font, fill=10)
    draw.text((200, 600), f"연락처: {PHONE}", font=font, fill=10)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    doc, page = new_doc(filler=False)
    page.insert_image(page.rect, stream=buf.getvalue())
    _, _, report, out = run(save(doc, tmp_path))
    assert report.replaced == {"name": 1, "phone": 1}
    again = "".join(u.text for u in get_handler(str(out), Settings()).extract())
    assert "길동" not in again and "5678" not in again and "연락처" in again
