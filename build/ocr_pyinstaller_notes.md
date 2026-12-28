# OCR 모듈 PyInstaller 요구사항

`pii_guard.ocr` 를 exe 에 넣을 때 필요한 것. Python 3.13 / PyInstaller 6.22 / rapidocr 3.10.1 / onnxruntime 1.32.0 /
opencv-python-headless 5.1.0 로 onefile + console=False 빌드, 소켓 차단·PATH 최소화 상태에서 실행해 확인함.

```python
from PyInstaller.utils.hooks import collect_data_files

SRC = r"D:\개인정보보호_프로그램\src"          # Analysis(pathex=[SRC])

datas += [(SRC + r"\pii_guard\ocr\models\*.onnx", "pii_guard/ocr/models")]
datas += collect_data_files("rapidocr", includes=["config.yaml", "default_models.yaml"])

hiddenimports += [
    "pii_guard.ocr", "pii_guard.ocr.engine",   # 앱에서 지연 import 하므로 명시
    "rapidocr.main",                            # rapidocr/__init__ 이 문자열로 지연 import
    "rapidocr.inference_engine.onnxruntime",
    "rapidocr.ch_ppocr_rec",
]

excludes += [
    "torch", "torchvision", "paddle", "openvino", "tensorrt", "MNN", "onnx",
    "matplotlib", "pandas", "scipy", "sklearn", "sympy", "networkx", "IPython", "tkinter",
    "bidi", "khatt",
    "onnxruntime.quantization", "onnxruntime.transformers", "onnxruntime.tools",
]

# Analysis 다음 줄: 동영상용 ffmpeg DLL 은 쓰지 않는다
a.binaries = [b for b in a.binaries if "opencv_videoio_ffmpeg" not in b[0]]
```

- 두 yaml 은 필수(import 시점에 읽는다). `collect_all("rapidocr")` / 필터 없는 `collect_data_files("rapidocr")` 는
  쓰지 말 것: 패키지에 든 중국어 모델까지 들어간다.
- onnxruntime, cv2, numpy, shapely, pyclipper DLL 은 기본 훅으로 충분했다. collect_dynamic_libs 불필요.
- `networkx` 는 위 시험 exe 기준 제외. pymupdf_layout / pymupdf4llm 이 쓰는지는 이 모듈에서 확인하지 않았다.
- 제외 금지: `requests`, `omegaconf`, `yaml`, `colorlog`, `tqdm`, `shapely`, `pyclipper`, `PIL`
  (rapidocr 가 import 시점에 요구. requests 는 import 만 되고 접속은 하지 않는다).
- opencv 는 headless 하나만 설치할 것. `opencv-python` 이 함께 깔리면 충돌하고 용량이 늘어난다.
- 빌드 중 `multiheadAttention.py SyntaxWarning: invalid escape sequence` 는 무해.
- rapidocr 버전 고정: engine.py 가 `_load_det_model` / `_load_rec_model` (비공개)과 검출기의 `session`·`get_preprocess`·`postprocess_op` 을 직접 쓴다. 올리면 tests/test_ocr.py 재실행.
- UPX 는 끈 상태로만 시험했다.

크기: OCR 만 넣은 시험용 onefile exe 96.3 MB (압축 후 cv2 31 MB, 모델 16 MB, onnxruntime 16 MB, OpenBLAS 6 MB).
모델 원본 합계 23.4 MB: `PP-OCRv6_det_small.onnx` 9.9 MB, `korean_PP-OCRv5_rec_mobile.onnx` 13.5 MB(글자 사전 내장).
출처: rapidocr 3.10.1 `default_models.yaml` 의 modelscope RapidAI/RapidOCR v3.10.0, SHA256 대조 완료.
