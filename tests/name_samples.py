"""이름 탐지율 측정용 가짜 이름과 문맥. 직접 실행하면 문맥별 탐지율을 출력한다.

    .venv\\Scripts\\python tests\\name_samples.py [개수]

음절 목록은 탐지기의 낱말 목록(core/wordlists.py)에서 가져오지 않고 따로 적었다.
같은 목록을 쓰면 목록에 빠진 음절(예: '본')로 생기는 누락이 측정에 드러나지 않는다.
"""
from __future__ import annotations

import random

SURNAMES = (
    "김 이 박 최 정 강 조 윤 장 임 한 오 서 신 권 황 안 송 류 유 전 홍 고 문 양 손 배 백 허 남 심 노 하 곽 성 차 주 우 구 민 "
    "진 나 지 엄 채 원 천 방 공 현 함 변 염 여 추 도 소 석 선 설 마 길 연 위 표 명 기 반 왕 금 옥 육 인 맹 제 모 탁 국 어 은 편 용 "
    "예 경 봉 사 부 가 복 태 목 형 피 두 감 음 빈 동 온 호 범 좌 팽 승 간 상 시 갈 단 견 당 화 창"
).split()
COMPOUND = "남궁 황보 제갈 선우 독고 사공 서문 동방".split()
FIRST = (
    "가 강 건 경 계 고 관 광 교 구 국 권 규 근 금 기 길 나 남 노 다 달 대 덕 도 동 두 라 래 련 로 루 리 린 마 만 말 명 모 무 문 "
    "미 민 백 범 병 보 복 본 봉 부 비 빛 사 삼 상 새 서 석 선 성 세 소 솔 송 수 순 숙 슬 승 시 신 아 안 애 양 언 여 연 열 영 예 오 "
    "옥 완 왕 용 우 운 웅 원 월 유 윤 은 을 의 이 인 일 자 장 재 전 정 제 조 종 주 준 중 지 진 찬 창 채 천 철 청 초 춘 충 치 태 택 "
    "평 필 하 학 한 해 행 향 허 혁 현 형 혜 호 홍 화 환 효 후 훈 휘 흥 희"
).split()
LAST = (
    "가 강 건 결 경 곤 관 광 교 구 국 권 규 균 근 금 기 길 나 남 녀 늘 단 담 대 덕 도 돈 동 두 득 라 란 람 랑 래 량 련 령 례 로 록 루 "
    "룡 률 름 리 린 림 만 명 모 목 묵 문 미 민 배 백 범 별 병 보 복 봄 봉 비 빈 빛 산 삼 상 생 서 석 선 섭 성 세 소 솔 송 수 숙 순 슬 승 "
    "식 신 실 심 아 안 애 양 언 연 열 엽 영 예 오 옥 완 용 우 욱 운 웅 원 월 유 윤 율 은 음 의 이 익 인 일 임 자 재 전 정 제 조 종 주 준 중 "
    "지 직 진 집 찬 창 채 천 철 청 초 춘 출 충 치 태 택 표 필 하 학 한 해 행 향 헌 혁 현 협 형 혜 호 홍 화 환 효 후 훈 휘 흠 희"
).split()

CONTEXTS = {
    "성명: X": "성명: {}",
    "성명:X": "성명:{}",
    "작성자: X": "작성자: {}",
    "작성자:X(인)": "작성자:{}(인)",
    "성명 X": "성명 {}",
    "담임 X (인)": "담임 {} (인)",
    "X 선생님": "{} 선생님이 확인",
    "X 학생은": "{} 학생은 참석",
    "성명X": "성명{}",
    "작성자X": "작성자{}",
    "성명 열": None,
    "작성자 열": None,
}


def make_names(count: int, seed: int = 20261228) -> list[str]:
    """3글자 80%, 2글자 10%, 4글자(복성) 10%. 성은 앞쪽(흔한 성)이 더 자주 나온다."""
    rng = random.Random(seed)
    weights = [1 / (i + 5) for i in range(len(SURNAMES))]
    names: set[str] = set()
    while len(names) < count:
        kind = rng.random()
        surname = rng.choices(SURNAMES, weights)[0]
        if kind < 0.1:
            names.add(surname + rng.choice(LAST))
        elif kind < 0.2:
            names.add(rng.choice(COMPOUND) + rng.choice(FIRST) + rng.choice(LAST))
        else:
            names.add(surname + rng.choice(FIRST) + rng.choice(LAST))
    return sorted(names)


def measure(names: list[str]) -> dict[str, dict[str, str | None]]:
    """문맥 -> {이름: 신뢰도 또는 None(목록에 없음)}. 이름마다 따로 검사한다."""
    from pii_guard.core import Settings, TextUnit, scan

    out: dict[str, dict[str, str | None]] = {}
    for label, template in CONTEXTS.items():
        res = out[label] = {}
        for name in names:
            if template is None:
                rows = [label.split()[0], "홍길동", name, "김철수"]
                units = [TextUnit(i, t, table=(0, i, 0)) for i, t in enumerate(rows)]
            else:
                units = [TextUnit(0, template.format(name))]
            res[name] = next(
                (c.confidence for c in scan(units, Settings()) if c.kind == "name" and c.value == name), None
            )
    return out


def rates(result: dict[str, str | None]) -> tuple[float, float]:
    """(목록에 나온 비율, high/medium 비율)"""
    n = len(result)
    return sum(v is not None for v in result.values()) / n, sum(v in ("high", "medium") for v in result.values()) / n


if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    sys.stdout.reconfigure(encoding="utf-8")
    sample = make_names(int(sys.argv[1]) if len(sys.argv) > 1 else 3000)
    for context, res in measure(sample).items():
        line = f"{context:14}"
        for size in (None, 2, 3, 4):
            part = {k: v for k, v in res.items() if size in (None, len(k))}
            listed, checked = rates(part)
            line += f"  {size or '전체'}자 {listed:6.1%}/{checked:6.1%}"
        print(line, " 누락:", " ".join([k for k, v in res.items() if v is None][:: max(1, sum(v is None for v in res.values()) // 12)][:12]))
