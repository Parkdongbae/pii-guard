"""공통: 경로, 정답(expected) 조각 저장. 모든 개인정보는 가짜 데이터."""
import json, os

GEN = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.dirname(GEN)
PARTS = os.path.join(GEN, "parts")


def out(name):
    return os.path.join(OUT, name)


def uniq(seq):
    return list(dict.fromkeys(seq))


def save_part(filename, must_disappear, must_remain, student_ids, notes, **extra):
    os.makedirs(PARTS, exist_ok=True)
    d = dict(must_disappear=uniq(must_disappear), must_remain=uniq(must_remain),
             student_ids=uniq(student_ids), notes=notes, **extra)
    with open(os.path.join(PARTS, filename + ".json"), "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
