"""가정통신문_텍스트.pdf (텍스트 층) / 수상대장_스캔.pdf (이미지 전용)"""
import io, random
import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from common import out, save_part

F = "C:/Windows/Fonts/"


def text_pdf():
    doc = pymupdf.open()
    font = pymupdf.Font(fontfile=F + "malgun.ttf")

    def page_with():
        p = doc.new_page(width=595, height=842)
        p.insert_font(fontname="mg", fontfile=F + "malgun.ttf")
        return p

    def line(p, x, y, s, size=11):
        p.insert_text((x, y), s, fontname="mg", fontsize=size)

    p = page_with()
    line(p, 210, 70, "가 정 통 신 문", 20)
    y = 120
    for s in ["학부모님 안녕하십니까. 2026학년도 겨울 방학 안전 생활 안내를 드립니다.",
              "이번 학기에 김하늘 학생은 과학 발표대회에서 우수상을 받았습니다.",
              "또한 남궁민수의 봉사 활동과 허준 학생의 독서 기록도 모범이 되었습니다.",
              "정보람이 참여한 정보 올림피아드 결과는 개학 후 안내하겠습니다.",
              "방학 중 이상 징후가 있으면 담임에게 알려 주시고, 안전 조사에 협조 바랍니다.",
              "참가비는 30,101원이며, 교육 상담 대표번호는 1588-1234 입니다.",
              "전입생 확인: 이서준 (주민등록번호 100315-3456789), 학생개인번호 2026000457."]:
        line(p, 60, y, s); y += 24
    y += 30
    for s in ["2026년 12월 28일", "담임 박서연", "연락처: 010-6212-7431", "이메일: seoyeon.fake@example.com"]:
        line(p, 330, y, s); y += 20

    p = page_with()
    line(p, 60, 80, "[붙임] 겨울 방학 방과후 참가 학생", 14)
    rows = [("30101", "김하늘", "010-2300-4101"), ("30102", "이서준", "010-2437-4312"),
            ("30103", "남궁민수", "010-2574-4523"), ("30104", "허준", "010-2711-4734"),
            ("30105", "정보람", "010-2848-4945")]
    xs, top, h = [60, 160, 320, 520], 110, 28
    for r, row in enumerate([("학번", "성명", "보호자 연락처")] + rows):
        for c, v in enumerate(row):
            p.draw_rect(pymupdf.Rect(xs[c], top + r * h, xs[c + 1], top + (r + 1) * h), width=0.7)
            line(p, xs[c] + 10, top + r * h + 19, v)
    line(p, 60, 320, "참가 신청을 취소하려면 담임 박서연에게 연락해 주십시오.")
    doc.set_metadata({"author": "구본혁", "title": "가정통신문"})
    doc.subset_fonts()
    doc.save(out("가정통신문_텍스트.pdf"), garbage=4, deflate=True)
    save_part("가정통신문_텍스트.pdf",
              ["김하늘", "남궁민수", "허준", "정보람", "이서준", "박서연", "구본혁", "100315-3456789", "2026000457",
               "010-6212-7431", "seoyeon.fake@example.com"] + [r[2] for r in rows],
              ["30,101원", "1588-1234", "정보 올림피아드", "이상 징후", "안전 조사", "방학", "2026학년도"],
              [r[0] for r in rows],
              "텍스트 층 PDF 2쪽. 본문 문장 속 이름(조사 포함), 서명란, 학생 5명 표. 메타데이터 작성자 구본혁.")


def scan_page(title, rows, paragraph, font_file, size):
    W, H = 1654, 2339
    img = Image.new("L", (W, H), 250)
    d = ImageDraw.Draw(img)
    f = ImageFont.truetype(F + font_file, size)
    ft = ImageFont.truetype(F + font_file, int(size * 1.7))
    d.text((W / 2, 180), title, font=ft, fill=15, anchor="mm")
    xs, top, h = [140, 420, 800, 1510], 300, int(size * 2.4)
    for r, row in enumerate(rows):
        for c, v in enumerate(row):
            d.rectangle([xs[c], top + r * h, xs[c + 1], top + (r + 1) * h], outline=40, width=2)
            d.text(((xs[c] + xs[c + 1]) / 2, top + r * h + h / 2), v, font=f, fill=20, anchor="mm")
    y = top + len(rows) * h + 80
    for s in paragraph:
        d.text((140, y), s, font=f, fill=20)
        y += int(size * 1.9)
    img = img.rotate(0.4, resample=Image.BICUBIC, fillcolor=250).filter(ImageFilter.GaussianBlur(0.6))
    a = np.asarray(img, dtype=np.float32) + np.random.default_rng(size).normal(0, 6, (H, W))
    buf = io.BytesIO()
    Image.fromarray(np.clip(a, 0, 255).astype(np.uint8), "L").save(buf, "JPEG", quality=85)
    return buf.getvalue()


def scan_pdf():
    head = ("학번", "성명", "연락처")
    r1 = [("30101", "김하늘", "010-2300-4101"), ("30102", "이서준", "010-2437-4312"), ("30103", "남궁민수", "010-2574-4523"),
          ("30104", "허준", "010-2711-4734"), ("30105", "정보람", "010-2848-4945"), ("30106", "이상훈", "010-2985-5156"),
          ("30107", "안지호", "010-3122-5367"), ("30108", "조사랑", "010-3259-5578"), ("30109", "방하윤", "010-3396-5789"),
          ("30110", "최민준", "010-3533-6000")]
    r2 = [("30201", "강다온", "010-5120-7001"), ("30202", "윤채원", "010-5231-7112"), ("30203", "임도현", "010-5342-7223"),
          ("30204", "황보예린", "010-5453-7334"), ("30205", "오지율", "010-5564-7445"), ("30206", "서은우", "010-5675-7556"),
          ("30207", "신유나", "010-5786-7667"), ("30208", "권시우", "010-5897-7778"), ("30209", "송아린", "010-5908-7889"),
          ("30210", "문소율", "010-6019-7990")]
    pages = [
        scan_page("2026학년도 수상 대장", [head] + r1,
                  ["위 학생의 수상 사실을 확인합니다. 문의: 담당교사 박서연",
                   "이메일: award.fake@example.com", "상품 구입비 30,101원, 문의 전화 1588-1234"], "malgun.ttf", 34),
        scan_page("수상 대장 (계속)", [head] + r2,
                  ["작성자 구본혁 선생님이 정보 확인 후 이상 없음을 기록함.",
                   "방학 중 안전 조사 결과는 별도 보관. 회신: record.fake@example.com"], "batang.ttc", 28),
    ]
    doc = pymupdf.open()
    for data in pages:
        p = doc.new_page(width=595.3, height=841.9)
        p.insert_image(p.rect, stream=data)
    doc.save(out("수상대장_스캔.pdf"), garbage=4, deflate=True)
    rows = r1 + r2
    save_part("수상대장_스캔.pdf",
              [r[1] for r in rows] + [r[2] for r in rows] +
              ["박서연", "구본혁", "award.fake@example.com", "record.fake@example.com"],
              ["30,101원", "1588-1234", "정보 확인", "이상 없음", "안전 조사", "방학 중"],
              [r[0] for r in rows],
              "글자 층 없는 스캔 모사(200DPI, 0.4도 기울임·흐림·노이즈, 그레이). 1쪽 맑은고딕 34px, 2쪽 바탕 28px. "
              "OCR 결과에 의존하므로 평가는 결과 렌더를 눈으로/OCR 로 확인.")


if __name__ == "__main__":
    text_pdf()
    scan_pdf()
