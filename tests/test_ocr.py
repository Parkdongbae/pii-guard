"""OCR 모듈 시험. 모든 값은 지어낸 것이다."""
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from pii_guard.ocr import engine  # noqa: E402

FONT = Path(r"C:\Windows\Fonts\malgun.ttf")
pytestmark = pytest.mark.skipif(
    not (engine.is_available() and FONT.exists()), reason="OCR 모델 또는 맑은 고딕 없음")

ROWS = [("성명", "홍길동"), ("휴대전화", "010-1234-5678"), ("주민등록번호", "900101-1234567")]


def _form():
    from PIL import Image, ImageDraw, ImageFont

    im = Image.new("RGB", (900, 260), "white")
    draw = ImageDraw.Draw(im)
    font = ImageFont.truetype(str(FONT), 32)
    where = {}
    for i, (label, value) in enumerate(ROWS):
        y = 15 + i * 75
        draw.rectangle((20, y, 300, y + 70), outline="black", width=2)
        draw.rectangle((300, y, 880, y + 70), outline="black", width=2)
        draw.text((40, y + 12), label, fill="black", font=font)
        draw.text((330, y + 12), value, fill="black", font=font)
        where[value] = draw.textbbox((330, y + 12), value, font=font)
    return np.asarray(im), where


@pytest.fixture(scope="module")
def form():
    image, where = _form()
    return image, where, engine.recognize(image)


def test_finds_values_with_positions(form):
    _, where, lines = form
    by_text = {line.text: line for line in lines}
    for value, (x0, y0, x1, y1) in where.items():
        assert value in by_text
        bx0, by0, bx1, by1 = by_text[value].bbox
        assert bx0 <= x0 + 4 and by0 <= y0 + 4 and bx1 >= x1 - 4 and by1 >= y1 - 4


def test_char_boxes_match_text(form):
    _, where, lines = form
    for line in lines:
        assert line.char_boxes is not None and len(line.char_boxes) == len(line.text)
        for a, b in zip(line.char_boxes, line.char_boxes[1:]):
            assert a[0] < a[2] and a[2] <= b[0] + 1
    # 뒷자리만 가릴 때 하이픈 앞 숫자를 침범하지 않아야 한다
    from PIL import ImageFont

    font = ImageFont.truetype(str(FONT), 32)
    line = next(l for l in lines if l.text == "900101-1234567")
    assert abs(line.char_boxes[7][0] - (330 + font.getlength("900101-"))) < 6


def test_sideways_page():
    from PIL import Image

    upright, _ = _form()
    page = np.full((900, 900, 3), 255, np.uint8)
    page[:260] = upright
    page[300:560] = upright
    turned = np.ascontiguousarray(np.rot90(page))
    lines = [l for l in engine.recognize(turned) if l.text == "홍길동"]
    assert len(lines) == 2
    for line in lines:
        x0, y0, x1, y1 = map(int, line.bbox)
        assert y1 - y0 > x1 - x0
        assert np.asarray(Image.fromarray(turned[y0:y1, x0:x1]).convert("L")).min() < 80


def test_merged_cells_are_split_at_rule():
    from PIL import Image, ImageDraw, ImageFont

    im = Image.new("RGB", (700, 60), "white")
    draw = ImageDraw.Draw(im)
    font = ImageFont.truetype(str(FONT), 30)
    draw.text((20, 8), "담당교사 이메일", font=font, fill=0)
    draw.line((250, 0, 250, 60), fill=(120, 120, 120), width=2)
    draw.text((268, 8), "gildong@korea.kr", font=font, fill=0)
    assert "gildong@korea.kr" in [l.text for l in engine.recognize(np.asarray(im))]


def test_blank_and_bad_input():
    assert engine.recognize(np.full((300, 300, 3), 255, np.uint8)) == []
    with pytest.raises(ValueError):
        engine.recognize(np.zeros((10, 10), np.uint8))


def test_no_network_needed():
    """소켓 연결을 막은 새 프로세스에서도 동작해야 한다."""
    code = (
        "import sys, socket\n"
        "def deny(*a, **k): raise SystemExit('network used')\n"
        "socket.socket.connect = deny; socket.create_connection = deny; socket.getaddrinfo = deny\n"
        f"sys.path[:0] = [{str(ROOT / 'src')!r}, {str(ROOT / 'tests')!r}]\n"
        "import test_ocr as t\n"
        "assert '홍길동' in [l.text for l in t.engine.recognize(t._form()[0])]\n"
        "print('ok')\n")
    env = dict(os.environ, HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9", PYTHONUTF8="1")
    run = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, encoding="utf-8")
    assert run.returncode == 0 and "ok" in run.stdout, run.stderr


# ---------------------------------------------------------------- 서명·도장이 겹친 줄

SERIF = Path(r"C:\Windows\Fonts\batang.ttc")
PRE, NAME = "한빛중학교  직위  교사  성명  ", "홍길동"


def _signed_page(tail="(서명)", start="tail", ink=(35, 35, 40), seal=False, seed=0):
    """A4 200DPI 아래쪽을 흉내 낸 그림. start 는 낙서가 시작되는 곳."""
    from PIL import Image, ImageDraw, ImageFont

    rng = np.random.default_rng(seed)
    im = Image.new("RGB", (1654, 900), "white")
    draw = ImageDraw.Draw(im)
    font = ImageFont.truetype(str(SERIF if SERIF.exists() else FONT), 40)
    draw.text((230, 80), "2026학년도 운영비를 위와 같이 정산합니다.", fill=(30, 30, 30), font=font)
    x, y = 300, 480
    draw.text((x, y), f"{PRE}{NAME}  {tail}", fill=(30, 30, 30), font=font)
    draw.text((790, 640), "- 12 -", fill=(30, 30, 30), font=font)
    name_x = x + font.getlength(PRE)
    tail_x = name_x + font.getlength(NAME + "  ")
    if seal:
        cx, cy, r = tail_x + font.getlength(tail) / 2, y + 22, 62
        red = (215, 45, 50)
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=red, width=6)
        for dx in (-28, 0, 28):
            draw.line((cx + dx, cy - 45, cx + dx, cy + 45), fill=red, width=5)
            draw.line((cx - 42, cy + dx, cx + 42, cy + dx), fill=red, width=5)
    else:
        at = tail_x if start == "tail" else name_x + font.getlength(NAME) - 30
        end = tail_x + 330
        n = 26
        xs = np.linspace(at, end, n) + rng.uniform(-14, 14, n)
        grow = np.linspace(25, 75, n)
        ys = y + 22 + grow * np.where(np.arange(n) % 2, 1, -1) * rng.uniform(0.4, 1.0, n)
        draw.line(list(zip(xs, ys)), fill=ink, width=5, joint="curve")
    return np.asarray(im), name_x


def _flat(lines):
    return ["".join(l.text.split()) for l in lines]


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("ink", [(35, 35, 40), (30, 60, 190)], ids=["dark", "blue"])
def test_line_with_signature_over_tail(ink, seed):
    image, name_x = _signed_page(ink=ink, seed=seed)
    lines = engine.recognize(image)
    texts = _flat(lines)
    assert any("성명" in t for t in texts) and any("직위" in t for t in texts)
    assert sum(NAME in t for t in texts) == 1, texts          # 빠지지도, 두 번 나오지도 않는다
    assert any("정산합니다" in t for t in texts) and any("12" in t for t in texts)
    line = next(l for l in lines if NAME in l.text)
    at = line.text.index(NAME)
    assert line.char_boxes and abs(line.char_boxes[at][0] - name_x) < 12


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("ink", [(35, 35, 40), (30, 60, 190)], ids=["dark", "blue"])
def test_line_with_signature_over_name(ink, seed):
    texts = _flat(engine.recognize(_signed_page(start="name", ink=ink, seed=seed)[0]))
    assert any("성명" in t for t in texts), texts


def test_red_seal_over_tail():
    texts = _flat(engine.recognize(_signed_page(tail="(인)", seal=True)[0]))
    assert sum("성명" in t for t in texts) == 1 and sum(NAME in t for t in texts) == 1, texts
    # 도장을 지운 두 번째 읽기에서 나온다. 괄호까지 정확하지는 않을 수 있다.
    assert any("인" in t.partition(NAME)[2] for t in texts), texts
