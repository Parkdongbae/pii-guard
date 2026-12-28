"""전체 재생성: python make_all.py [xlsx xls pdf form contacts]. COM 작업은 자식 프로세스 + 90초 제한."""
import json, os, subprocess, sys
from common import GEN, OUT, PARTS

JOBS = {"xlsx": ["gen_xlsx.py"], "xls": ["gen_xls.py"], "pdf": ["gen_pdf.py"],
        "form": ["gen_hwp.py", "form"], "contacts": ["gen_hwp.py", "contacts"]}
FILES = ["학생명렬표.xlsx", "동아리명단.xls", "가정통신문_텍스트.pdf", "수상대장_스캔.pdf",
         "체험학습_신청서.hwp", "교직원_비상연락망.hwp"]


def pids(image):
    r = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"],
                       capture_output=True, text=True, errors="replace")
    return {int(l.split('","')[1]) for l in r.stdout.splitlines() if l.lower().startswith(f'"{image.lower()}')}


def run(name):
    cmd = [sys.executable, "-u", os.path.join(GEN, JOBS[name][0]), *JOBS[name][1:]]
    hwp_before = pids("Hwp.exe")
    pid_file = os.path.join(PARTS, "excel.pid")
    if os.path.exists(pid_file):
        os.remove(pid_file)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    try:
        r = subprocess.run(cmd, cwd=GEN, env=env, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=90)
        print(name, "exit", r.returncode, r.stdout.strip(), r.stderr.strip()[-2000:], sep="\n")
    except subprocess.TimeoutExpired as e:
        print(name, "TIMEOUT", (e.stdout or b""), sep="\n")
        kill = set()
        if name in ("form", "contacts"):
            kill = pids("Hwp.exe") - hwp_before   # 우리가 띄운 것만
        elif os.path.exists(pid_file):
            kill = {int(open(pid_file).read())}
        for p in kill:
            subprocess.run(["taskkill", "/F", "/PID", str(p)])


if __name__ == "__main__":
    os.makedirs(PARTS, exist_ok=True)
    for n in (sys.argv[1:] or JOBS):
        run(n)
    expected = {}
    for f in FILES:
        part = os.path.join(PARTS, f + ".json")
        if os.path.exists(part) and os.path.exists(os.path.join(OUT, f)):
            expected[f] = json.load(open(part, encoding="utf-8"))
    with open(os.path.join(OUT, "expected.json"), "w", encoding="utf-8") as fp:
        json.dump(expected, fp, ensure_ascii=False, indent=2)
    print("expected.json:", list(expected))
