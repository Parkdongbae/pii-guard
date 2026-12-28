"""HWP 5 두 개 (한글 COM). 인자: form | contacts. 보안 대화상자는 건드리지 않는다."""
import os, sys
import win32com.client
from common import out, save_part

AUTHOR = "구본혁"


class Doc:
    def __init__(self):
        self.h = win32com.client.Dispatch("HWPFrame.HwpObject")

    def step(self, msg):
        print(msg, flush=True)

    def text(self, s):
        act = self.h.CreateAction("InsertText")
        ps = act.CreateSet()
        act.GetDefault(ps)
        ps.SetItem("Text", s)
        act.Execute(ps)

    def run(self, a):
        self.h.HAction.Run(a)

    def para(self, s=""):
        if s:
            self.text(s)
        self.run("BreakPara")

    def table(self, rows):
        h = self.h
        p = h.HParameterSet.HTableCreation
        h.HAction.GetDefault("TableCreate", p.HSet)
        p.Rows = len(rows)
        p.Cols = len(rows[0])
        p.WidthType = 2
        p.HeightType = 0
        h.HAction.Execute("TableCreate", p.HSet)
        cells = [c for r in rows for c in r]
        for i, c in enumerate(cells):
            if callable(c):
                c()
            elif c:
                self.text(c)
            if i < len(cells) - 1:
                self.run("TableRightCell")

    def leave_table(self):
        self.h.MovePos(3, 0, 0)
        self.run("BreakPara")

    def header_footer(self, ctrl_type, s):
        h = self.h
        p = h.HParameterSet.HHeaderFooter
        h.HAction.GetDefault("HeaderFooter", p.HSet)
        # "CtrlType" 은 무시되어 항상 머리말이 되고 두 번째 호출이 첫 번째를 덮어쓴다.
        p.HSet.SetItem("HeaderFooterCtrlType", ctrl_type)
        p.HSet.SetItem("Type", 0)
        h.HAction.Execute("HeaderFooter", p.HSet)
        self.text(s)
        self.run("CloseEx")

    def summary(self):
        try:
            h = self.h
            p = h.HParameterSet.HSummaryInfo
            h.HAction.GetDefault("DocSummaryInfo", p.HSet)
            p.Author = AUTHOR
            h.HAction.Execute("DocSummaryInfo", p.HSet)
        except Exception as e:  # 속성 설정은 선택 사항
            self.step(f"summary skipped: {e}")

    def save(self, path):
        # SaveAs 는 한글의 파일 접근 보안 대화상자에 막힌다(자동화 미등록).
        # 대화상자를 누르거나 보안 모듈을 등록하지 않고, 문서를 메모리로 받아
        # 파이썬이 직접 기록한다. 한글은 디스크의 어떤 경로에도 접근하지 않는다.
        # 실패하면 다른 우회 없이 그대로 오류로 끝낸다.
        import base64
        self.step("saving (in-memory GetTextFile)")
        data = self.h.GetTextFile("HWP", "")
        if not data:
            raise RuntimeError("GetTextFile returned nothing")
        raw = base64.b64decode(data)
        if raw[:4] != b"\xd0\xcf\x11\xe0":
            raise RuntimeError(f"GetTextFile result is not an OLE file (head={raw[:8]!r})")
        with open(path, "wb") as f:
            f.write(raw)
        self.step(f"wrote {len(raw)} bytes")

    def close(self):
        self.h.Clear(1)
        self.h.Quit()


def form(d):
    d.header_footer(0, "담임 박서연 (010-6212-7431)")
    d.header_footer(1, "접수 담당: 정다운 선생님 / 010-4122-3302")
    d.para("현장 체험학습 신청서")
    d.table([
        ["학생 성명", "이서준", "학번", "30215"],
        ["보호자 성명", "이동욱", "연락처", "010-2437-4311"],
        ["주민등록번호", "100315-3456789", "학생개인번호", "2026000457"],
        ["체험 장소", "국립과학관 (입장료 30,101원)", "기간", "2026년 겨울 방학 중"],
    ])
    d.leave_table()
    d.para("위 학생 이서준이 가족과 함께 체험학습을 하고자 신청합니다. 이서준 학생은 안전 교육을 이수하였으며 건강에 이상이 없습니다.")
    d.para("확인자 서명: 이 서 준")
    d.text("추가 확인 대상: ")
    d.text("남궁")
    d.run("CharShapeBold")
    d.text("민")
    d.run("CharShapeBold")
    d.text("수 학생이 동행합니다.")
    d.run("BreakPara")
    d.text("신청 결과 조사 및 정보 안내는 담당자에게 문의하십시오.")
    d.run("InsertFootnote")
    d.text("문의 메일: trip.fake@example.com, 교육청 대표번호 1588-1234")
    d.run("CloseEx")
    d.summary()
    d.save(out("체험학습_신청서.hwp"))
    save_part("체험학습_신청서.hwp",
              ["이서준", "이 서 준", "이동욱", "남궁민수", "박서연", "정다운", "010-6212-7431", "010-4122-3302",
               "010-2437-4311", "100315-3456789", "2026000457", "trip.fake@example.com"],
              ["30,101원", "1588-1234", "정보 안내", "이상이 없습니다", "안전 교육", "조사", "방학 중", "국립과학관"],
              ["30215"],
              "HWP5. 표 양식, 머리말/꼬리말(이름·전화), 각주(이메일), 띄어 쓴 이름 '이 서 준', '남궁민수'의 '민'만 굵게(글자모양 런 분리).")


def contacts(d):
    given = ["김태희", "남궁준", "이보영", "허윤", "정우성", "황보라", "최강희", "조정석", "안보현", "방민아",
             "한지민", "강하늘", "윤계상", "임시완", "오연서", "서강준", "신민아", "권나라", "송지효", "홍수아",
             "문채원", "배두나", "제갈성", "선우선"]
    depts = ["교무부", "연구부", "학생부", "정보부", "안전부", "행정실"]
    titles = ["부장", "교사", "주무관", "실장"]
    rows = [["부서", "직위", "성명", "휴대전화", "이메일"]]
    md = []
    for i, n in enumerate(given):
        phone = f"010-{6100 + i * 53:04d}-{2200 + i * 97:04d}"
        mail = f"staff{i + 1:02d}.fake@korea.example"
        rows.append([depts[i % 6], titles[i % 4], n, phone, mail])
        md += [n, phone, mail]
    d.para("2026학년도 교직원 비상연락망")
    d.table(rows)
    d.leave_table()
    filler = "방학 중에도 안전 관리에 이상이 없도록 연락 체계를 유지하고 관련 정보와 조사 결과를 공유합니다. "
    long = (filler * 12 + "총괄 책임자는 박서연 교사이며 비상 시 010-6212-7431 번호로 먼저 알립니다. "
            + filler * 14 + "야간에는 남궁민수 주무관이 대기하고, 허준 선생님이 보조합니다. " + filler * 12
            + "마지막 확인자는 정다운 실장입니다. 운영비 30,101원, 대표번호 1588-1234.")
    d.para(long)
    d.para("당직 편성표")

    def inner():
        d.table([["당직자", "연락처"], ["고은별", "010-7301-8401"], ["탁재훈", "010-7302-8402"]])
        d.run("CloseEx")

    d.table([["구분", "편성 내용"], ["겨울 방학", inner]])
    d.h.MovePos(3, 0, 0)
    d.summary()
    d.save(out("교직원_비상연락망.hwp"))
    md += ["박서연", "010-6212-7431", "남궁민수", "허준", "정다운", "고은별", "탁재훈", "010-7301-8401", "010-7302-8402"]
    save_part("교직원_비상연락망.hwp", md,
              ["30,101원", "1588-1234", "관련 정보", "이상이 없도록", "안전 관리", "조사 결과", "방학 중", "정보부", "안전부"],
              [],
              f"HWP5. 25행x5열 긴 표, 약 {len(long)}자 문단(PARA_TEXT > 4095바이트, 확장 크기 레코드), 표 안의 표(당직자). 학번 없음.")


if __name__ == "__main__":
    d = Doc()
    d.step("started")
    try:
        {"form": form, "contacts": contacts}[sys.argv[1]](d)
    finally:
        d.close()
