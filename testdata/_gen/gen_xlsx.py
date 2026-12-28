"""학생명렬표.xlsx (Excel COM)"""
import os, re, zipfile
from common import out, save_part
from excel_util import excel_app

FAKE_AUTHOR = "구본혁"
TEACHER = "박서연"
NAMES = ["김하늘", "이서준", "남궁민수", "허준", "정보람", "이상훈", "안지호", "조사랑", "방하윤", "최민준",
         "황보예린", "제갈태윤", "한결", "강다온", "윤채원", "임도현", "오지율", "서은우", "신유나", "권시우",
         "송아린", "홍예준", "문소율", "배건우", "선우진아"]
GUARD = ["김영철", "이정숙", "남궁현", "허성민", "정미경", "이동욱", "안경희", "조태식", "방순자", "최광수",
         "황보석", "제갈미란", "한상철", "강은주", "윤재호", "임선영", "오창민", "서혜진", "신동엽", "권영미",
         "송기태", "홍미숙", "문성호", "배수진", "선우철"]
FMT = ["010-{a}-{b}", "010.{a}.{b}", "010{a}{b}", "010 {a} {b}"]


def main():
    path = out("학생명렬표.xlsx")
    ids, phones, rrns, mails, rows = [], [], [], [], []
    for i, name in enumerate(NAMES):
        sid = 30101 + i
        a, b = f"{2300 + i * 137:04d}", f"{4100 + i * 211:04d}"
        phone = FMT[i % 4].format(a=a, b=b)
        m, d = i % 12 + 1, (i * 3) % 27 + 1
        rrn = f"10{m:02d}{d:02d}-{3 + i % 2}{100000 + i * 7919:06d}"
        mail = f"stu{sid}.fake@example.com"
        ids.append(str(sid)); phones.append(phone); rrns.append(rrn); mails.append(mail)
        rows.append((sid, name, f"2010-{m:02d}-{d:02d}", rrn, GUARD[i], phone, mail,
                     TEACHER if i % 5 == 0 else ""))
    if os.path.exists(path):
        os.remove(path)
    with excel_app() as xl:
        wb = xl.Workbooks.Add()
        ws = wb.Worksheets(1)
        ws.Name = "명렬표"
        title = ws.Range("A1:H1")
        title.Merge()
        title.Value = "2026학년도 3학년 1반 학생 명렬표"
        title.HorizontalAlignment = -4108
        title.Font.Size = 16
        ws.Range("A2").Value = f"담임교사: {TEACHER}"
        ws.Range("A3:H3").Value = ("학번", "성명", "생년월일", "주민등록번호", "보호자", "보호자 연락처", "이메일", "비고")
        ws.Range("A3:H3").Font.Bold = True
        for i, row in enumerate(rows):
            r = 4 + i
            for c, v in enumerate(row, 1):
                cell = ws.Cells(r, c)
                if c == 1:
                    if i % 2:
                        cell.NumberFormat = "@"
                    cell.Value = v if i % 2 == 0 else str(v)
                else:
                    cell.NumberFormat = "@"
                    if v != "":
                        cell.Value = v
        rich = ws.Range("B6")
        rich._FlagAsMethod("Characters")   # 지연 바인딩에서 인자 있는 속성 호출
        rich.Characters(1, 2).Font.Bold = True   # 남궁민수 중 "남궁"만 굵게 (리치 텍스트)
        ws.Range("H13").AddComment("최민준 학생 보호자와 상담 필요 (연락: 010-7788-9911)")
        for col, w in zip("ABCDEFGH", (8, 12, 12, 18, 10, 16, 30, 10)):
            ws.Columns(col).ColumnWidth = w
        box = ws.Shapes.AddTextbox(1, 40, 520, 320, 50)
        box.TextFrame2.TextRange.Text = "문의: 담당 남궁민수 학생 도우미 / 010-5566-7788"
        for i, v in enumerate((88, 92, 75, 81, 95)):
            ws.Cells(4 + i, 10).Value = v
        ws.Range("J3").Value = "점수"
        ch = ws.ChartObjects().Add(400, 520, 300, 180).Chart
        ch.ChartType = 51
        s = ch.SeriesCollection().NewSeries()
        s.Name = "점수"
        s.Values = ws.Range("J4:J8")
        s.XValues = ws.Range("B4:B8")

        w2 = wb.Worksheets.Add(After=ws)
        w2.Name = "상담기록"
        w2.Range("A1:C1").Value = ("일자", "상담 내용", "금액")
        prose = [
            "김하늘 학생은 진로 문제로 방학 전에 상담을 요청함.",
            "이서준의 보호자와 통화(010-2437-4311), 특별한 이상 없음.",
            "남궁민수가 안전 교육 조사에 참여하지 못해 허준에게 정보 전달을 부탁함.",
            "정보람이 제출한 신청서 확인. 문의 메일은 counsel.fake@example.com 으로 받음.",
            "학생개인번호 2026000123 (이상훈) 전산 등록 완료.",
            "교육청 대표전화 1588-1234 안내. 2026 겨울 방학 일정 공지.",
        ]
        for i, t in enumerate(prose):
            w2.Cells(2 + i, 1).Value = f"{i + 3}월 상담"
            w2.Cells(2 + i, 2).Value = t
        w2.Range("C2").Value = 30101          # 금액 열의 순수 숫자 (바뀌면 안 됨)
        w2.Range("C3").NumberFormat = "@"
        w2.Range("C3").Value = "30,101원"
        w2.Range("C4").Value = 2026
        w2.Columns("B").ColumnWidth = 90
        ws.Activate()
        wb.BuiltinDocumentProperties("Author").Value = FAKE_AUTHOR
        wb.SaveAs(path, FileFormat=51)

    # Excel 은 저장 시 현재 사용자 이름을 문서 속성·메모 작성자에 넣는다 → 가짜 이름으로 교체
    tmp = path + ".tmp"
    with zipfile.ZipFile(path) as zi, zipfile.ZipFile(tmp, "w") as zo:
        for info in zi.infolist():
            data = zi.read(info.filename)
            if info.filename == "docProps/core.xml":
                s = data.decode("utf-8")
                for tag in ("dc:creator", "cp:lastModifiedBy"):
                    s = re.sub(rf"<{tag}>[^<]*</{tag}>", f"<{tag}>{FAKE_AUTHOR}</{tag}>", s)
                data = s.encode("utf-8")
            elif re.match(r"xl/comments\d*\.xml", info.filename):
                s = data.decode("utf-8")
                old = re.findall(r"<author>([^<]*)</author>", s)
                for a in old:
                    if a:
                        s = s.replace(a, FAKE_AUTHOR)
                data = s.encode("utf-8")
            zo.writestr(info, data)
    os.replace(tmp, path)

    md = NAMES + GUARD + [TEACHER, FAKE_AUTHOR] + phones + rrns + mails + [
        "010-7788-9911", "010-5566-7788", "010-2437-4311", "counsel.fake@example.com", "2026000123"]
    save_part("학생명렬표.xlsx", md,
              ["30,101원", "1588-1234", "2026학년도", "정보 전달", "이상 없음", "안전 교육", "조사에 참여", "방학"],
              ids,
              "상담기록!C2 의 숫자 30101(금액 열)과 C4 의 2026 은 그대로여야 함. 리치 텍스트 B6(남궁/민수), 메모 H13, "
              "도형 글, 차트(B4:B8 이름이 항목 축 → 차트 캐시에 이름 잔존 여부 확인), docProps 작성자(구본혁). 학번은 숫자/문자 셀 혼합.",
              unchanged_cells={"상담기록!C2": 30101, "상담기록!C4": 2026})


if __name__ == "__main__":
    main()
