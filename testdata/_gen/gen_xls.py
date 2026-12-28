"""동아리명단.xls (BIFF8, Excel COM)"""
import os
from common import out, save_part
from excel_util import excel_app

LEFT = [("3101", "강나래", "010-3111-2201"), ("3105", "도경수", "010-3122-2202"), ("3112", "남궁서아", "01031332203"),
        ("3203", "탁민", "010.3144.2204"), ("3209", "이정원", "010 3155 2205"), ("3214", "조은별", "010-3166-2206"),
        ("3302", "안재윤", "010-3177-2207"), ("3318", "주하린", "010-3188-2208")]
RIGHT = [("1104", "방서진", "010-4111-3301"), ("1210", "정다운", "010-4122-3302"), ("1307", "선우현", "010-4133-3303"),
         ("2108", "이도윤", "010-4144-3304"), ("2215", "고은", "010-4155-3305"), ("2321", "한소망", "010-4166-3306")]


def main():
    path = out("동아리명단.xls")
    if os.path.exists(path):
        os.remove(path)
    with excel_app() as xl:
        wb = xl.Workbooks.Add()
        ws = wb.Worksheets(1)
        ws.Name = "동아리"
        ws.Range("A1").Value = "2026학년도 과학탐구 동아리 명단"
        ws.Range("A1").Font.Bold = True
        ws.Range("A2").Value = "담당교사: 박서연 (인)"
        for start, data in ((1, LEFT), (6, RIGHT)):
            for c, h in enumerate(("번호", "학번", "이 름", "연락처")):
                ws.Cells(4, start + c).Value = h
                ws.Cells(4, start + c).Font.Bold = True
            for i, (sid, name, phone) in enumerate(data):
                r = 5 + i
                ws.Cells(r, start).Value = i + 1
                ws.Cells(r, start + 1).Value = int(sid)
                ws.Cells(r, start + 2).Value = name
                ws.Cells(r, start + 3).NumberFormat = "@"
                ws.Cells(r, start + 3).Value = phone
            ws.Columns(start + 3).ColumnWidth = 16
        ws.Range("A15").Value = "※ 방학 중 활동 시 안전 수칙을 지키고, 이상 발생 시 조사 후 정보 공유. 활동비 30,101원 / 문의 1588-1234"
        wb.BuiltinDocumentProperties("Author").Value = "구본혁"
        wb.RemovePersonalInformation = True   # 실제 사용자 이름이 파일에 남지 않게 (이 통합 문서에만 적용)
        wb.SaveAs(path, FileFormat=56)
    rows = LEFT + RIGHT
    save_part("동아리명단.xls", [n for _, n, _ in rows] + [p for _, _, p in rows] + ["박서연"],
              ["30,101원", "1588-1234", "정보 공유", "이상 발생", "안전 수칙", "조사 후", "방학 중", "과학탐구"],
              [s for s, _, _ in rows],
              "4자리 학번(숫자 셀), '이 름' 머리글(공백), 좌우로 나란한 표 2개, 표 위 '담당교사: 박서연 (인)'. BIFF8.")


if __name__ == "__main__":
    main()
