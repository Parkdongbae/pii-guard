"""오프라인 한국어 OCR 래퍼.

RapidOCR(PP-OCR 계열 ONNX 모델)의 검출기와 인식기만 가져다 쓰고, 그 사이의 처리는 직접 한다.
RapidOCR 기본 파이프라인을 그대로 쓰지 않는 이유:

* 모델 경로를 항상 명시해 다운로드 코드가 실행될 일이 없게 한다.
* 세로로 긴 상자를 무조건 90도 돌려 읽어 표 안의 한 자리 숫자를 틀린다.
* 글자 상자를 평균 폭으로만 추정한다. 여기서는 실제 획이 비는 곳에 맞춘다.
"""
from __future__ import annotations

import os
import re
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

DET_MODEL = "PP-OCRv6_det_small.onnx"
REC_MODEL = "korean_PP-OCRv5_rec_mobile.onnx"

MIN_SCORE = 0.4          # 이보다 낮은 줄은 읽힌 부분만 남기고, 그것도 없으면 버린다
SURE_BOX = 0.5           # 검출 확률이 이보다 낮은 상자(BOX_THRESH 이상)는 인식 점수가 좋을 때만 쓴다
BOX_THRESH = 0.3
DOUBTFUL_SCORE = 0.7     # 불확실한 상자·색 잉크를 지우고 찾은 줄에 요구하는 인식 점수
DET_MAX_SIDE = 1600      # 검출 입력의 긴 변 상한. 인식은 항상 원본 해상도로 한다 (1280 부터 놓치는 줄이 생김)
NUMBER_STRETCH = 1.4     # 긴 숫자가 있는 줄을 다시 읽을 때 가로 확대율
TALL_RATIO = 1.5         # 높이/너비가 이 이상이면 세로 방향도 함께 인식해 본다

Box = tuple[float, float, float, float]


@dataclass
class OcrLine:
    text: str
    bbox: Box                             # 입력 이미지 픽셀 좌표 (x0, y0, x1, y1)
    score: float
    char_boxes: list[Box] | None = None   # text 의 글자마다 하나 (공백 포함)


@dataclass
class _Region:
    """읽어 볼 영역 하나. 같은 group 에서 option 이 다른 것들은 서로 대안이다."""
    quad: np.ndarray
    min_score: float = MIN_SCORE
    group: int = -1
    option: int = 0


def _models_dir() -> Path:
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / "pii_guard" / "ocr" / "models"
    return Path(__file__).resolve().parent / "models"


def is_available() -> bool:
    """모델 파일과 실행 라이브러리가 모두 있는지. 모델을 메모리에 올리지는 않는다."""
    if not all((_models_dir() / name).is_file() for name in (DET_MODEL, REC_MODEL)):
        return False
    try:
        import cv2  # noqa: F401
        import onnxruntime  # noqa: F401
        import rapidocr  # noqa: F401
    except Exception:  # DLL 로드 실패(OSError)도 '사용 불가'로 본다
        return False
    return True


_lock = threading.Lock()
_engine: "_Engine | None" = None


def recognize(image: np.ndarray) -> list[OcrLine]:
    """RGB uint8 (H, W, 3) 이미지에서 글줄을 찾는다. 위→아래, 왼→오른쪽 순서."""
    global _engine
    image = np.asarray(image)
    if image.ndim != 3 or image.shape[2] != 3 or image.dtype != np.uint8:
        raise ValueError("RGB uint8 (H, W, 3) 이미지가 필요합니다.")
    if min(image.shape[:2]) < 4:
        return []
    # 추론 자체가 여러 스레드를 쓰므로 쪽 단위로는 하나씩 처리한다.
    with _lock:
        if _engine is None:
            folder = _models_dir()
            _engine = _Engine(folder / DET_MODEL, folder / REC_MODEL)
        return _engine.run(image)


class _Engine:
    def __init__(self, det_path: Path, rec_path: Path, threads: int | None = None):
        for path in (det_path, rec_path):
            if not Path(path).is_file():
                raise FileNotFoundError(f"OCR 모델 파일이 없습니다: {path}")
        from rapidocr import RapidOCR

        if threads is None:
            threads = max(1, min(6, (os.cpu_count() or 2) // 2))
        ocr = RapidOCR(params={
            "Global.log_level": "error",
            "Det.model_path": str(det_path),
            "Rec.model_path": str(rec_path),
            "Rec.lang_type": "korean",
            "Rec.rec_img_shape": [3, 48, 64],   # 짧은 칸을 320 폭까지 채우지 않게 (속도)
            "EngineConfig.onnxruntime.enable_cpu_mem_arena": True,
            "EngineConfig.onnxruntime.intra_op_num_threads": threads,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        })
        # RapidOCR 버전은 고정해서 배포한다. 아래 두 메서드는 3.10 에서 확인.
        self._det = ocr._load_det_model()
        self._rec = ocr._load_rec_model()
        self._post = self._det.postprocess_op
        self._post.box_thresh = BOX_THRESH

    # ------------------------------------------------------------------ 전체 흐름

    def run(self, rgb: np.ndarray) -> list[OcrLine]:
        bgr = np.ascontiguousarray(rgb[:, :, ::-1])
        regions = self._detect(bgr)
        lines = self._read(bgr, regions)
        quarter_turns = self._guess_turns(bgr, [r.quad for r in regions], lines)
        if quarter_turns:
            turned = np.ascontiguousarray(np.rot90(bgr, quarter_turns))
            lines2 = self._read(turned, self._detect(turned))
            if _quality(lines2) > _quality(lines):
                h, w = bgr.shape[:2]
                lines2 = self._add_under_ink(turned, lines2)
                return [_unturn(line, quarter_turns, w, h) for line in lines2]
        return self._add_under_ink(bgr, lines)

    def _add_under_ink(self, bgr: np.ndarray, lines: list[OcrLine]) -> list[OcrLine]:
        """도장·색 펜에 덮인 인쇄 글자: 색 잉크를 지운 그림에서 한 번 더 찾아 보탠다."""
        washed, bands = _wash_color_ink(bgr)
        for y0, y1 in bands:
            part = np.ascontiguousarray(washed[y0:y1])
            regions = [r for r in self._detect(part, page_side=max(bgr.shape[:2])) if not _already_read(_shift(_bounds(r.quad), y0), lines)]
            extra = self._read(part, regions)
            for line in extra:
                line.bbox = _shift(line.bbox, y0)
                line.char_boxes = [_shift(b, y0) for b in line.char_boxes] if line.char_boxes else None
            lines = _merge_lines(lines, extra)
        return lines

    def _guess_turns(self, bgr, quads, lines) -> int:
        """옆으로 눕거나 뒤집힌 쪽이면 바로 세우는 데 필요한 np.rot90 횟수, 정상이면 0."""
        if len(quads) < 4:
            return 0
        sizes = [_quad_size(q) for q in quads]
        sideways = np.mean([h >= TALL_RATIO * w for w, h in sizes]) > 0.6
        good = sum(line.score >= 0.8 for line in lines)
        if not sideways and good >= 0.4 * len(quads):
            return 0
        # 긴 줄 몇 개만 각 방향으로 읽어 보고 고른다.
        order = np.argsort([-max(s) for s in sizes])[:8]
        best_turns, best_score = 0, 0.0
        for turns in ((1, 3) if sideways else (0, 2)):
            crops = [np.ascontiguousarray(np.rot90(_crop(bgr, quads[i])[0], turns)) for i in order]
            score = float(np.mean([r[1] for r in self._recognize_crops(crops)]))
            if score > best_score:
                best_turns, best_score = turns, score
        return best_turns if best_score > 0.6 else 0

    # ------------------------------------------------------------------ 검출

    def _detect(self, bgr: np.ndarray, page_side: int = 0) -> list[_Region]:
        """page_side: bgr 가 쪽의 일부 띠일 때 쪽 전체의 긴 변 (같은 배율로, 확대 없이 검출)."""
        import cv2

        h, w = bgr.shape[:2]
        # 가장자리에 붙은 글자와 아주 작은 이미지를 위해 흰 여백을 두른다.
        pad = 16
        scale = min(1.0, DET_MAX_SIDE / max(h, w, page_side))
        small = bgr if scale == 1.0 else cv2.resize(
            bgr, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
        small = cv2.copyMakeBorder(small, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=(255, 255, 255))
        # 기본값은 짧은 변을 736 까지 확대한다. 작은 그림에는 좋지만 납작한 띠에서는 몇 배로 느려진다.
        self._det.limit_side_len = 32 if page_side else 736
        prob = self._det.session(self._det.get_preprocess()(small))[0, 0]
        zoom = np.array([small.shape[1] / prob.shape[1], small.shape[0] / prob.shape[0]])

        found = []                        # (small 좌표 quad, min_score, group, option)
        rest = prob.copy()
        for group, (blob, x, y) in enumerate(_uneven_blobs(prob, self._post.thresh)):
            window = rest[y:y + blob.shape[0], x:x + blob.shape[1]]
            alone = np.where(blob, window, 0.0)
            window[blob] = 0.0
            offset = np.array([x, y], np.float32)
            for quad, score in self._boxes(alone):
                if score >= SURE_BOX:
                    found.append(((quad + offset) * zoom, MIN_SCORE, group, 0))
            band, outside = _main_band(blob)
            found.append(((self._grow(band) + offset) * zoom, MIN_SCORE, group, 1))
            for quad, _ in self._boxes(np.where(outside, alone, 0.0)):
                if (_quad_size(quad)[1] >= _quad_size(band)[1]
                        and _covered(_bounds(quad), _bounds(self._grow(band))) < 0.3):
                    found.append(((quad + offset) * zoom, DOUBTFUL_SCORE, group, 1))
        for quad, score in self._boxes(rest, small.shape[:2]):
            found.append((quad, MIN_SCORE if score >= SURE_BOX else DOUBTFUL_SCORE, -1, 0))

        regions = []
        for quad, min_score, group, option in found:
            quad = (quad - pad) / scale
            quad[:, 0] = quad[:, 0].clip(0, w)
            quad[:, 1] = quad[:, 1].clip(0, h)
            if min(_quad_size(quad)) >= 3:
                regions.append(_Region(quad.astype(np.float32), min_score, group, option))
        if regions:                       # 위→아래, 같은 줄이면 왼→오른쪽
            order = self._det.sorted_boxes(np.array([r.quad for r in regions]))
            rank = {q.tobytes(): n for n, q in enumerate(order)}
            regions.sort(key=lambda r: rank[r.quad.tobytes()])
        return regions

    def _boxes(self, prob: np.ndarray, size: tuple[int, int] | None = None):
        """[(quad, 확률)]. 좌표는 size(높이, 너비) 기준, 생략하면 확률 지도 기준."""
        if not (prob > self._post.thresh).any():
            return []
        boxes, scores = self._post(prob[None, None], size or prob.shape)
        return list(zip(np.asarray(boxes, np.float32), scores))

    def _grow(self, quad: np.ndarray) -> np.ndarray:
        """검출 확률 띠는 글자보다 좁다. RapidOCR 과 같은 비율로 글자 크기까지 넓힌다."""
        box, _ = self._post.get_mini_boxes(self._post.unclip(quad))
        return self._post.order_points_clockwise(np.asarray(box, np.float32))

    # ------------------------------------------------------------------ 인식

    def _recognize_crops(self, crops):
        """[(text, score, 공백 아닌 글자들의 중심 위치 0..1, 그 글자들의 점수)]"""
        from rapidocr.ch_ppocr_rec import TextRecInput

        if not crops:
            return []
        res = self._rec(TextRecInput(img=crops, return_word_box=True))
        out = []
        for text, score, info in zip(res.txts, res.scores, res.word_results):
            cols = [c for word in info.word_cols for c in word]
            centers = [(c + 0.5) / info.line_txt_len for c in cols] if cols else []
            confs = [c for word in info.char_confs for c in word]
            out.append((text, float(score), centers, confs))
        return out

    def _reread_numbers(self, crops):
        """작은 글씨의 '0000' 같은 반복 숫자에서 한 자리가 빠지는 일이 잦아,
        긴 숫자가 있는 줄은 가로로 늘려 한 번 더 읽는다. (한글은 늘리면 오히려 나빠진다)"""
        import cv2

        results = self._recognize_crops(crops)
        again = [i for i, r in enumerate(results) if re.search(r"\d{3}", r[0])]
        wide = [cv2.resize(crops[i], (round(crops[i].shape[1] * NUMBER_STRETCH), crops[i].shape[0]),
                           interpolation=cv2.INTER_CUBIC) for i in again]
        for i, second in zip(again, self._recognize_crops(wide)):
            first = results[i]
            same_words = re.sub(r"[\d\s]", "", first[0]) == re.sub(r"[\d\s]", "", second[0])
            if second[1] >= 0.6 and (same_words or not re.search("[가-힣]", first[0] + second[0])):
                results[i] = second
        return results

    def _read(self, bgr: np.ndarray, regions: list[_Region], retry: bool = True) -> list[OcrLine]:
        jobs = []                         # (region 번호, 세로 여부, crop, crop→이미지 변환)
        for i, region in enumerate(regions):
            crop, matrix = _crop(bgr, region.quad)
            jobs.append((i, False, crop, matrix))
            if crop.shape[0] >= TALL_RATIO * crop.shape[1]:
                jobs.append((i, True, np.ascontiguousarray(np.rot90(crop)), matrix))
        results = self._reread_numbers([j[2] for j in jobs])
        best: dict[int, tuple] = {}
        for (i, vertical, crop, matrix), result in zip(jobs, results):
            if i not in best or result[1] > best[i][1][1]:
                best[i] = (vertical, result, crop, matrix)

        read = []                         # (region, 그 영역에서 나온 줄들)
        for i, region in enumerate(regions):
            vertical, result, crop, matrix = best[i]
            lines = self._to_lines(region, vertical, result, crop, matrix)
            if retry and not vertical and result[1] < DOUBTFUL_SCORE:
                parts = self._read(bgr, _cut_at_gaps(crop, matrix, region), retry=False)
                if _worth(parts) > _worth(lines):
                    lines = parts
            read.append((region, lines))

        worth: dict[int, dict[int, float]] = {}
        for region, lines in read:
            options = worth.setdefault(region.group, {})
            options[region.option] = options.get(region.option, 0.0) + _worth(lines)
        return [line for region, lines in read
                if region.group < 0 or region.option == max(worth[region.group], key=worth[region.group].get)
                for line in lines]

    def _to_lines(self, region, vertical, result, crop, matrix) -> list[OcrLine]:
        text, score, centers, confs = result
        text = " ".join(text.split())     # centers 에는 공백이 없으므로 줄여도 어긋나지 않는다
        if score < region.min_score:
            if region.min_score > MIN_SCORE:
                return []
            text, score, centers = _readable_part(text, centers, confs)
        if not text:
            return []
        quad = region.quad
        bbox = _bounds(quad)
        text = _restore_spaces(crop, text, centers)
        spans = _char_spans(crop, text, centers)
        if spans is None:
            return [OcrLine(text, bbox, score)]
        h = crop.shape[0]
        boxes = []
        for x0, x1 in spans:
            corners = np.array([[x0, 0], [x1, 0], [x1, h], [x0, h]], np.float64)
            if vertical:                  # rot90(반시계) 이전의 crop 좌표로 되돌린다
                corners = np.stack([h - corners[:, 1], corners[:, 0]], axis=1)
            boxes.append(_map_box(matrix, corners, bbox))
        pieces = _split_at_rules(crop, text, spans)
        if len(pieces) == 1:
            return [OcrLine(text, bbox, score, boxes)]
        return [OcrLine(text[a:b], _union(boxes[a:b]), score, boxes[a:b]) for a, b in pieces]


# ---------------------------------------------------------------------- 고르지 않은 검출 영역

def _uneven_blobs(prob: np.ndarray, thresh: float):
    """서명·낙서가 글줄에 이어져 한쪽이 나팔처럼 벌어진 영역들. [(마스크, x, y)]

    RapidOCR 은 영역을 감싼 사각형 '전체'의 평균 확률로 상자를 거르는데, 이런 모양은
    사각형 안에 빈 곳이 많아 또렷한 인쇄 글줄까지 통째로 버려진다.
    """
    import cv2

    count, labels, stats, _ = cv2.connectedComponentsWithStats((prob > thresh).astype(np.uint8), connectivity=8)
    out = []
    for n in range(1, count):
        x, y, w, h, area = stats[n]
        if w < 30 or h < 8 or w < h or area > 0.85 * w * h:
            continue
        blob = labels[y:y + h, x:x + w] == n
        thick = blob.sum(axis=0)
        usual = np.percentile(thick, 25)
        if usual >= 3 and np.percentile(thick, 95) >= 1.6 * usual:
            out.append((blob, x, y))
    return out


def _main_band(blob: np.ndarray):
    """벌어지지 않은 쪽의 두께와 기울기로 글줄 띠를 정해 영역 끝까지 잇는다. (quad, 띠 밖 마스크)"""
    h, w = blob.shape
    rows = np.arange(h)[:, None]
    thick = blob.sum(axis=0)
    usual = float(np.percentile(thick, 25))
    middle = (blob * rows).sum(axis=0) / np.maximum(thick, 1)
    even = np.flatnonzero((thick <= 1.3 * usual) & (thick >= 0.7 * usual))
    slope, base = 0.0, float(np.median(middle[even]))
    if np.ptp(even) >= 8 * usual:
        slope, base = np.polyfit(even, middle[even], 1)
        if abs(slope) > 0.1:
            slope, base = 0.0, float(np.median(middle[even]))
    half = usual / 2
    left, right = base, base + slope * (w - 1)
    quad = np.array([[0, left - half], [w - 1, right - half], [w - 1, right + half], [0, left + half]], np.float32)
    center = base + slope * np.arange(w)
    return quad, blob & (np.abs(rows - center) > usual * 0.75)


def _cut_at_gaps(crop: np.ndarray, matrix: np.ndarray, region: _Region) -> list[_Region]:
    """통째로는 잘 읽히지 않는 줄을 넓게 빈 곳(최대 4곳)에서 나눈다. 나눌 곳이 없으면 빈 목록."""
    h, w = crop.shape[:2]
    if w < 3 * h:
        return []
    ink = _ink_profile(crop)
    gaps, x = [], 0
    while x < w:
        end = x
        while end < w and ink[end] < 0.02:
            end += 1
        if end - x >= 0.35 * h and x > 0 and end < w:
            gaps.append((end - x, (x + end) / 2))
        x = max(end, x + 1)
    if not gaps:
        return []
    cuts = [0.0] + sorted(c for _, c in sorted(gaps, reverse=True)[:4]) + [float(w)]
    out = []
    for x0, x1 in zip(cuts, cuts[1:]):
        pts = np.array([[x0, 0, 1], [x1, 0, 1], [x1, h, 1], [x0, h, 1]]) @ matrix.T
        out.append(_Region((pts[:, :2] / pts[:, 2:]).astype(np.float32), DOUBTFUL_SCORE))
    return out


def _readable_part(text: str, centers: list[float], confs: list[float]):
    """점수가 낮은 줄에서 그래도 또렷하게 읽힌 가장 긴 구간. (text, score, centers)"""
    solid = [k for k, ch in enumerate(text) if not ch.isspace()]
    if len(solid) != len(confs):
        return "", 0.0, []
    best, start = (0, 0), 0
    for n in range(len(confs) + 1):
        if n == len(confs) or confs[n] < DOUBTFUL_SCORE:
            if n - start > best[1] - best[0]:
                best = (start, n)
            start = n + 1
    a, b = best
    if b - a < 2:
        return "", 0.0, []
    return text[solid[a]:solid[b - 1] + 1], float(np.mean(confs[a:b])), centers[a:b]


# ---------------------------------------------------------------------- 색 잉크

def _wash_color_ink(bgr: np.ndarray):
    """도장·색 펜처럼 채도가 높은 잉크를 흰색으로 날린 그림과, 그런 잉크가 있는 행 범위들."""
    import cv2

    high = bgr.max(axis=2).astype(np.int16)
    chroma = high - bgr.min(axis=2)
    ink = ((chroma > 60) & (high > 70)).astype(np.uint8)
    # 색으로 칠한 넓은 면(제목 띠, 표 머리글)은 글자를 덮은 잉크가 아니다
    solid = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((21, 21), np.uint8))
    ink = (ink > 0) & (cv2.dilate(solid, np.ones((9, 9), np.uint8)) == 0)
    rows = np.flatnonzero(ink.sum(axis=1) >= 3)
    if ink.sum() < 300 or len(rows) == 0:
        return bgr, []
    margin, bands = 50, []
    for block in np.split(rows, np.flatnonzero(np.diff(rows) > 2 * margin) + 1):
        y0, y1 = int(block[0]), int(block[-1]) + 1
        # 몇 점뿐인 얼룩, 글줄보다 얇은 색 선은 건너뛴다
        if y1 - y0 >= 15 and ink[y0:y1].sum() >= 300:
            bands.append((max(0, y0 - margin), min(len(bgr), y1 + margin)))
    gray = np.clip(high + np.maximum(chroma - 15, 0), 0, 255).astype(np.uint8)
    return np.repeat(gray[:, :, None], 3, axis=2), bands


def _already_read(box: Box, lines: list[OcrLine]) -> bool:
    """첫 번째 읽기에서 이미 또렷하게 읽은 자리인지 (줄 끝이 조금 다른 정도는 같은 것으로 본다)."""
    hits = [line for line in lines if _covered(box, line.bbox) > 0.05]
    if not hits or min(line.score for line in hits) < 0.85:
        return False
    slack = 0.6 * (box[3] - box[1])
    return (min(line.bbox[0] for line in hits) <= box[0] + slack
            and max(line.bbox[2] for line in hits) >= box[2] - slack
            and sum(_covered(box, line.bbox) for line in hits) > 0.6)


def _merge_lines(first: list[OcrLine], extra: list[OcrLine]) -> list[OcrLine]:
    """extra 에서 first 가 놓친 글만 보탠다. 같은 글을 두 번 돌려주지 않는다."""
    lines = list(first)
    for new in extra:
        if new.score < DOUBTFUL_SCORE:
            continue
        same = [k for k, old in enumerate(lines) if _covered(old.bbox, new.bbox) > 0.5]
        near = [old for old in lines if _covered(new.bbox, old.bbox) > 0.05 or _covered(old.bbox, new.bbox) > 0.05]
        if not near:
            lines.append(new)
            continue
        if same and len(same) == len(near):
            bare = "".join(new.text.split())
            olds = sorted((lines[k] for k in same), key=lambda o: o.bbox[0])
            pos, inside = 0, True
            for old in olds:
                part = "".join(old.text.split())
                at = bare.find(part, pos)
                inside = inside and at >= 0
                pos = at + len(part)
            known = sum(len("".join(o.text.split())) for o in olds)
            clearer = new.score > max(o.score for o in olds) + 0.1 and len(bare) >= known
            if (inside and len(bare) > known) or clearer:
                lines[same[0]] = new
                for k in reversed(same[1:]):
                    del lines[k]
                continue
        if not new.char_boxes:
            continue
        # 겹치지 않는 글자만 남긴다
        free = [all(_covered(box, old.bbox) < 0.3 for old in near) for box in new.char_boxes]
        start = None
        for k in range(len(free) + 1):
            if k < len(free) and free[k]:
                start = k if start is None else start
            elif start is not None:
                text = new.text[start:k]
                lead = len(text) - len(text.lstrip())
                a, b = start + lead, start + len(text.rstrip())
                if b - a >= 2:
                    lines.append(OcrLine(new.text[a:b], _union(new.char_boxes[a:b]), new.score, new.char_boxes[a:b]))
                start = None
    if len(lines) == len(first):
        return lines
    # 보탠 줄을 읽는 순서에 맞게 끼워 넣는다
    known = {id(line) for line in first}
    out = [line for line in lines if id(line) in known]
    for line in (line for line in lines if id(line) not in known):
        middle = (line.bbox[1] + line.bbox[3]) / 2
        at = next((k for k, o in enumerate(out)
                   if o.bbox[1] > middle or (o.bbox[3] > middle and o.bbox[0] > line.bbox[0])), len(out))
        out.insert(at, line)
    return out


# ---------------------------------------------------------------------- 기하 도우미

def _worth(lines: list[OcrLine]) -> float:
    return sum(line.score * len("".join(line.text.split())) for line in lines)


def _union(boxes: list[Box]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def _bounds(quad: np.ndarray) -> Box:
    return (float(quad[:, 0].min()), float(quad[:, 1].min()), float(quad[:, 0].max()), float(quad[:, 1].max()))


def _shift(box: Box, dy: float) -> Box:
    return box[0], box[1] + dy, box[2], box[3] + dy


def _covered(a: Box, b: Box) -> float:
    """a 의 넓이 중 b 에 덮인 비율."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(w, 0.0) * max(h, 0.0) / max((a[2] - a[0]) * (a[3] - a[1]), 1e-6)

def _quality(lines: list[OcrLine]) -> float:
    return sum(line.score * len(line.text) for line in lines if line.score >= 0.7)


def _quad_size(quad: np.ndarray) -> tuple[float, float]:
    w = max(np.linalg.norm(quad[0] - quad[1]), np.linalg.norm(quad[3] - quad[2]))
    h = max(np.linalg.norm(quad[0] - quad[3]), np.linalg.norm(quad[1] - quad[2]))
    return float(w), float(h)


def _crop(bgr: np.ndarray, quad: np.ndarray):
    """기울어진 사각형을 바로 편 조각과, 조각→이미지 좌표 변환 행렬."""
    import cv2

    w, h = (max(1, int(round(v))) for v in _quad_size(quad))
    flat = np.array([[0, 0], [w, 0], [w, h], [0, h]], np.float32)
    quad = np.asarray(quad, np.float32)
    crop = cv2.warpPerspective(bgr, cv2.getPerspectiveTransform(quad, flat), (w, h),
                               flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    return crop, cv2.getPerspectiveTransform(flat, quad)


def _map_box(matrix: np.ndarray, corners: np.ndarray, limit: Box) -> Box:
    pts = np.c_[corners, np.ones(4)] @ matrix.T
    pts = pts[:, :2] / pts[:, 2:]
    x = pts[:, 0].clip(limit[0], limit[2])
    y = pts[:, 1].clip(limit[1], limit[3])
    return float(x.min()), float(y.min()), float(x.max()), float(y.max())


def _unturn(line: OcrLine, turns: int, w: int, h: int) -> OcrLine:
    """np.rot90(image, turns) 좌표의 결과를 원래 (w, h) 이미지 좌표로."""
    def back(b: Box) -> Box:
        x0, y0, x1, y1 = b
        if turns == 1:
            return w - y1, x0, w - y0, x1
        if turns == 2:
            return w - x1, h - y1, w - x0, h - y0
        return y0, h - x1, y1, h - x0
    boxes = [back(b) for b in line.char_boxes] if line.char_boxes else line.char_boxes
    return OcrLine(line.text, back(line.bbox), line.score, boxes)


# ---------------------------------------------------------------------- 글자 구간

def _glyph_width(ch: str) -> float:
    if ch in "1Iijl.,:;'|!()[]·-":
        return 0.4
    return 0.58 if ord(ch) < 0x1100 else 1.0


def _ink_profile(crop: np.ndarray) -> np.ndarray:
    """열마다 획이 차지하는 정도 0..1. 가로로 길게 이어진 줄(밑줄·표 선)은 무시한다."""
    gray = crop.astype(np.float32).mean(axis=2)
    paper = np.percentile(gray, 85)
    ink = np.abs(gray - paper) / max(40.0, float(np.abs(gray - paper).max()))
    h = ink.shape[0]
    ink = ink[int(h * 0.12): max(int(h * 0.88), int(h * 0.12) + 1)]
    ruled = (ink > 0.35).mean(axis=1) > 0.85
    if not ruled.all():
        ink = ink[~ruled]
    return np.where(ink > 0.25, ink, 0.0).mean(axis=0)


def _restore_spaces(crop: np.ndarray, text: str, centers: list[float]) -> str:
    """인식 모델이 자주 빠뜨리는 띄어쓰기를 획 사이 빈 폭을 보고 되살린다.

    '담당교사홍길동', '이메일abc@…' 처럼 붙으면 이름·이메일 판정이 틀어진다.
    숫자끼리와 문장부호 옆은 원래 간격이 들쭉날쭉하므로 건드리지 않는다.
    """
    solid = [k for k, ch in enumerate(text) if not ch.isspace()]
    if len(solid) != len(centers) or len(solid) < 3:
        return text
    h, w = crop.shape[:2]
    ink = _ink_profile(crop)
    blanks = []
    for a, b in zip(centers, centers[1:]):
        x0, x1 = _widest_blank(ink, a * w, b * w)
        blanks.append(x1 - x0)
    usual = float(np.median(blanks))      # 자간이 넓은 글은 그 자간을 기준으로
    out = text[0]
    for a, b, blank in zip(solid, solid[1:], blanks):
        left, right = text[a], text[b]
        wide = blank >= 0.21 * h and blank - usual >= 0.12 * h
        if b - a > 1 or (wide and left.isalnum() and right.isalnum()
                         and not (left.isdigit() and right.isdigit())):
            out += " "
        out += right
    return out


def _char_spans(crop: np.ndarray, text: str, centers: list[float]) -> list[tuple[float, float]] | None:
    """text 의 글자별 가로 구간(조각 픽셀 좌표). 이웃 글자와 겹치지 않고 빈틈 없이 이어진다."""
    solid = [k for k, ch in enumerate(text) if not ch.isspace()]
    if not solid or len(solid) != len(centers):
        return None
    width = crop.shape[1]
    ink = _ink_profile(crop)
    pos = [min(max(c, 0.0), 1.0) * width for c in centers]
    if any(b <= a for a, b in zip(pos, pos[1:])):
        return None

    left = {}
    right = {}
    for n in range(len(solid) - 1):
        a, b = solid[n], solid[n + 1]
        wa, wb = _glyph_width(text[a]), _glyph_width(text[b])
        gap = pos[n + 1] - pos[n]
        if b - a == 1:
            cut = _best_cut(ink, pos[n] + gap * wa / (wa + wb), gap * 0.3)
            right[a] = left[b] = cut
        else:
            start, end = _widest_blank(ink, pos[n], pos[n + 1])
            if end - start < 0.12 * gap:  # 획이 빈 곳이 없으면 폭 비례로
                unit = gap / (wa / 2 + 0.4 + wb / 2)
                start, end = pos[n] + unit * wa / 2, pos[n + 1] - unit * wb / 2
            right[a], left[b] = start, end
    left[solid[0]] = 0.0
    right[solid[-1]] = float(width)

    spans = []
    for k, ch in enumerate(text):
        if not ch.isspace():
            spans.append((left[k], right[k]))
            continue
        before = max(s for s in solid if s < k)
        after = min(s for s in solid if s > k)
        step = (left[after] - right[before]) / (after - before - 1)
        x = right[before] + step * (k - before - 1)
        spans.append((x, x + step))
    return spans


def _split_at_rules(crop: np.ndarray, text: str, spans: list[tuple[float, float]]) -> list[tuple[int, int]]:
    """표의 세로선을 넘어 한 줄로 검출된 칸들을 나눈다. text 의 [start, end) 목록.

    '담당교사 성명 | 홍길동' 처럼 라벨과 값이 붙으면 뒤 단계의 문맥 판정이 어려워진다.
    """
    gray = crop.astype(np.float32).mean(axis=2)
    dark = np.percentile(gray, 85) - gray > 25
    thick = dark.copy()                   # 살짝 기운 선도 이어지도록 좌우 1px 를 합친다
    thick[:, 1:] |= dark[:, :-1]
    thick[:, :-1] |= dark[:, 1:]
    rule = thick.mean(axis=0) > 0.95
    if not rule.any() or rule.mean() > 0.2:
        return [(0, len(text))]
    solid = [k for k, ch in enumerate(text) if not ch.isspace()]
    pieces, start = [], 0
    for a, b in zip(solid, solid[1:]):
        x0, x1 = (sum(spans[a]) / 2, sum(spans[b]) / 2)
        if rule[int(x0) + 1:int(x1)].any() and x1 - x0 > 0.6 * crop.shape[0]:
            pieces.append((start, a + 1))
            start = b
    pieces.append((start, len(text)))
    # 서명 획도 세로선처럼 보인다. 한글·숫자 없는 짧은 조각은 칸이 아니라 획이므로 앞에 도로 붙인다.
    joined = pieces[:1]
    for a, b in pieces[1:]:
        if re.search(r"[가-힣0-9]|\w{3}", text[a:b]):
            joined.append((a, b))
        else:
            joined[-1] = (joined[-1][0], b)
    return joined


def _best_cut(ink: np.ndarray, guess: float, reach: float) -> float:
    lo, hi = max(0, int(guess - reach)), min(len(ink), int(guess + reach) + 2)
    if hi - lo < 2:
        return guess
    x = np.arange(lo, hi) + 0.5
    cost = ink[lo:hi] + 0.12 * (np.abs(x - guess) / max(reach, 1.0)) ** 2
    return float(x[int(np.argmin(cost))])


def _widest_blank(ink: np.ndarray, x0: float, x1: float) -> tuple[float, float]:
    lo, hi = int(x0), min(len(ink), int(x1) + 1)
    best, start = (x0, x0), None
    for x in range(lo, hi + 1):
        if x < hi and ink[x] < 0.02:
            start = x if start is None else start
        elif start is not None:
            if x - start > best[1] - best[0]:
                best = (float(start), float(x))
            start = None
    return best
