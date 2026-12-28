"""산출물 검증: 독립 경로로 다시 열어 가짜 문자열 존재 확인."""
import getpass, json, os, sys, zipfile
import openpyxl, pymupdf
from common import OUT, GEN, out
from excel_util import excel_app

exp = json.load(open(out("expected.json"), encoding="utf-8"))


def check(name, text, image_only=False):
    e = exp[name]
    bad = [(t, m) for t in e["must_remain"] for m in e["must_disappear"] if m in t]
    print(name, "| trap에 PII 포함:", bad)
    if image_only:
        return
    for key in ("must_disappear", "must_remain", "student_ids"):
        missing = [s for s in e[key] if s not in text]
        print(f"   {key}: {len(e[key])}개, 누락 {missing}")


name = "학생명렬표.xlsx"
wb = openpyxl.load_workbook(out(name), rich_text=True)
parts = [str(c.value) + ("\n" + c.comment.text if c.comment else "") + ("\n" + c.comment.author if c.comment else "")
         for ws in wb for r in ws.iter_rows() for c in r if c.value is not None or c.comment]
with zipfile.ZipFile(out(name)) as z:
    xml = {n: z.read(n).decode("utf-8", "replace") for n in z.namelist()}
for n, s in xml.items():
    if "drawing" in n or n.startswith("docProps"):
        parts.append(s)
check(name, "\n".join(parts))
print("   parts:", [n for n in xml if any(k in n for k in ("chart", "drawing", "comment", "shared", "persons", "threaded"))])
ws = wb["명렬표"]
print("   B6:", repr(ws["B6"].value), "| A4:", repr(ws["A4"].value), "A5:", repr(ws["A5"].value),
      "| 상담 C2:", repr(wb["상담기록"]["C2"].value), "| 차트에 이름:", any("김하늘" in s for n, s in xml.items() if "charts/chart" in n))
user = getpass.getuser()
print("   실제 사용자명 잔존:", [n for n, s in xml.items() if user.lower() in s.lower()])

name = "동아리명단.xls"
raw = open(out(name), "rb").read()
print(name, "OLE magic:", raw[:4].hex())
with excel_app() as xl:
    b = xl.Workbooks.Open(out(name), ReadOnly=True)
    vals = []
    for row in b.Worksheets(1).UsedRange.Value:
        vals += [str(int(v)) if isinstance(v, float) else str(v) for v in row if v is not None]
    vals.append(str(b.BuiltinDocumentProperties("Author").Value))
    b.Close(False)
check(name, "\n".join(vals))
print("   실제 사용자명 잔존:", user.encode("utf-16le") in raw or user.encode() in raw)

name = "가정통신문_텍스트.pdf"
d = pymupdf.open(out(name))
check(name, "\n".join(p.get_text() for p in d) + str(d.metadata))
print("   쪽:", d.page_count)

name = "수상대장_스캔.pdf"
d = pymupdf.open(out(name))
check(name, "", image_only=True)
print("   쪽:", d.page_count, "추출 글자:", [len(p.get_text().strip()) for p in d], "이미지:", [len(p.get_images()) for p in d])
for i, p in enumerate(d):
    p.get_pixmap(dpi=70).save(os.path.join(sys.argv[1], f"scan{i + 1}.png"))
