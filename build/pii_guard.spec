# -*- mode: python ; coding: utf-8 -*-
"""개인정보 보호 도우미 onefile 빌드 정의. build\build.ps1 로 실행한다."""
import os

from PyInstaller.utils.hooks import collect_data_files

ROOT = os.path.dirname(os.path.abspath(SPECPATH))
SRC = os.path.join(ROOT, "src")
NAME = "개인정보보호도우미"


def app_modules():
    """src/pii_guard 의 모든 모듈. 처리기는 importlib 로 불러오므로 전부 명시해야 한다."""
    for folder, dirs, files in os.walk(os.path.join(SRC, "pii_guard")):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in files:
            if f.endswith(".py"):
                name = os.path.relpath(os.path.join(folder, f[:-3]), SRC).replace(os.sep, ".")
                yield name[: -len(".__init__")] if name.endswith(".__init__") else name


datas = [
    (os.path.join(ROOT, "assets", "icon.ico"), "assets"),
    (os.path.join(ROOT, "assets", "icon.png"), "assets"),
    (os.path.join(SRC, "pii_guard", "ocr", "models", "*.onnx"), "pii_guard/ocr/models"),
]
# 두 yaml 만. rapidocr 에 든 중국어 모델은 넣지 않는다.
datas += collect_data_files("rapidocr", includes=["config.yaml", "default_models.yaml"])

hiddenimports = sorted(app_modules()) + [
    "rapidocr.main",
    "rapidocr.inference_engine.onnxruntime",
    "rapidocr.ch_ppocr_rec",
    "pythoncom",
    "pywintypes",
    "win32com",
    "win32com.storagecon",
]

excludes = [
    # OCR 노트의 목록
    "torch", "torchvision", "paddle", "openvino", "tensorrt", "MNN", "onnx",
    "matplotlib", "pandas", "scipy", "sklearn", "sympy", "networkx", "IPython", "tkinter",
    "bidi", "khatt",
    "onnxruntime.quantization", "onnxruntime.transformers", "onnxruntime.tools",
    # src 에서 쓰지 않음
    "_tkinter", "pymupdf4llm", "pymupdf.layout", "docx", "pptx", "xlsxwriter",
    "pytest", "_pytest", "pygments", "PyInstaller", "setuptools", "pip",
    "numpy.tests", "shapely.tests",
    "PIL.ImageTk", "PIL._imagingtk", "PIL._avif", "PIL.AvifImagePlugin",
    "win32ui", "Pythonwin",
    "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets",
    "PySide6.QtSvg", "PySide6.QtSvgWidgets", "PySide6.QtPdf", "PySide6.QtPdfWidgets",
    "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets", "PySide6.QtSql", "PySide6.QtTest",
    "PySide6.QtXml", "PySide6.QtConcurrent", "PySide6.QtDBus", "PySide6.QtDesigner",
    "PySide6.QtHelp", "PySide6.QtPrintSupport", "PySide6.QtUiTools",
]

a = Analysis(
    [os.path.join(ROOT, "run.py")],
    pathex=[SRC],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=excludes,
    noarchive=False,
)

# Qt 는 Core/Gui/Widgets 와 아래 플러그인만 쓴다.
QT_DROP_DLLS = (
    "opengl32sw.dll", "qt6network.dll", "qt6qml", "qt6quick", "qt6pdf.dll", "qt6svg.dll",
    "qt6opengl.dll", "qt6virtualkeyboard.dll",
)
QT_KEEP_PLUGINS = ("platforms/qwindows.dll", "styles/", "imageformats/qico.dll", "imageformats/qjpeg.dll")


def wanted(entry):
    path = entry[0].replace("\\", "/")
    low = path.lower()
    base = low.rsplit("/", 1)[-1]
    if "opencv_videoio_ffmpeg" in low:
        return False
    if low.startswith(("pymupdf/mupdf-devel/", "pymupdf/layout/")):  # layout: pymupdf_layout 모델 ~60MB
        return False
    if low.startswith("pyside6/"):
        if base.startswith(QT_DROP_DLLS):
            return False
        if "/plugins/" in low:
            return low.split("/plugins/", 1)[1].startswith(QT_KEEP_PLUGINS)
        if "/translations/" in low:
            return base == "qtbase_ko.qm"
    return True


a.binaries = [e for e in a.binaries if wanted(e)]
a.datas = [e for e in a.datas if wanted(e)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=NAME,
    debug=False,
    strip=False,
    upx=False,
    console=False,
    icon=os.path.join(ROOT, "assets", "icon.ico"),
)
