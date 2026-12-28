"""진입점: GUI 실행, `--selftest <폴더>` (창 없이 전체 처리),
`--selftest-gui <폴더>` (실제 창과 작업 스레드를 사람 없이 구동).

selftest 는 Qt 를 불러오지 않으며, 콘솔이 없는 창 모드 exe 에서도 동작한다.
로그에는 파일 이름과 건수만 남기고 찾은 값은 적지 않는다.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
import traceback
from collections import Counter

if __package__ in (None, ""):  # python app.py 로 직접 실행한 경우
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pii_guard import __version__

SELFTEST_OUT = "_selftest_out"


def resource_path(*parts: str) -> str:
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    return os.path.join(base, *parts)


def _ensure_streams() -> None:
    """창 모드 exe 에서는 stdout/stderr 가 없다. 라이브러리가 쓰다가 죽지 않게 막는다."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))


# ---------------------------------------------------------------- selftest
def _redact(text: str, values: set[str]) -> str:
    for v in sorted(values, key=len, reverse=True):
        if v:
            text = text.replace(v, "<값>")
    return text


def _safe_error(exc: BaseException, values: set[str]) -> str:
    """traceback 의 호출 위치는 그대로, 오류 문구에서는 문서 내용일 수 있는 것을 지운다."""
    from pii_guard.handlers.base import HandlerError

    message = str(exc)
    if not isinstance(exc, HandlerError):
        message = re.sub(r"\S+@\S+", "<메일>", message)
        message = re.sub(r"\d", "#", re.sub(r"[가-힣]+", "…", message))[:200]
    frames = "".join(traceback.format_tb(exc.__traceback__))
    return f"{frames}{type(exc).__name__}: {_redact(message, values)}"


class _Log:
    def __init__(self, path: str | None):
        self.file = None
        if path:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            self.file = open(path, "w", encoding="utf-8")

    def __call__(self, line: str = "") -> None:
        if self.file:
            self.file.write(line + "\n")
            self.file.flush()
        try:
            print(line, flush=True)
        except (OSError, ValueError, UnicodeError):
            pass

    def close(self) -> None:
        if self.file:
            self.file.close()


def selftest(folder: str, log_path: str | None = None) -> int:
    """0: 모두 성공, 1: 오류 난 파일 있음, 2: 처리할 파일 없음."""
    _ensure_streams()
    log = _Log(log_path)
    try:
        return _selftest(os.path.abspath(folder), log)
    except Exception as exc:
        log("실행 오류:\n" + _safe_error(exc, set()))
        return 1
    finally:
        log.close()


def _selftest(folder: str, log: _Log) -> int:
    from pii_guard.core.engine import Replacer, scan
    from pii_guard.core.settings import Settings
    from pii_guard.handlers import default_output_path, get_handler, is_supported

    log(f"selftest {__version__}  폴더: {folder}")
    if not os.path.isdir(folder):
        log("폴더가 없습니다.")
        return 2
    names = sorted(
        n for n in os.listdir(folder)
        if is_supported(n) and not n.startswith("~$") and os.path.isfile(os.path.join(folder, n))
    )
    if not names:
        log("지원하는 파일이 없습니다.")
        return 2

    out_dir = os.path.join(folder, SELFTEST_OUT)
    os.makedirs(out_dir, exist_ok=True)
    try:
        import pythoncom  # hwp 저장에 필요

        pythoncom.CoInitialize()
    except Exception:
        pass

    errors = 0
    started = time.perf_counter()
    for name in names:
        log()
        log(f"[{name}]")
        t0 = time.perf_counter()
        values: set[str] = set()
        handler = None
        try:
            settings = Settings(output_dir=out_dir)  # 기본 설정
            path = os.path.join(folder, name)
            handler = get_handler(path, settings)
            log(f"  처리기: {type(handler).__name__}")
            units = handler.extract()
            log(f"  글 조각: {len(units)}")
            candidates = scan(units, settings)
            values = {c.value for c in candidates}
            found = Counter((c.kind, c.confidence) for c in candidates)
            log("  후보: " + (", ".join(f"{k}/{conf}={n}" for (k, conf), n in sorted(found.items())) or "없음"))
            approved = [c for c in candidates if c.confidence in ("high", "medium")]
            replacer = Replacer(settings, approved, units)
            report = handler.write(replacer, default_output_path(path, settings))
            log("  치환: " + (", ".join(f"{k}={n}" for k, n in sorted(report.replaced.items())) or "없음"))
            log(f"  결과 파일: {os.path.basename(report.out_path)}")
            for w in dict.fromkeys([*handler.warnings, *report.warnings]):
                log("  주의: " + _redact(w, values))
        except Exception as exc:
            errors += 1
            log("  오류:")
            log(_safe_error(exc, values))
            for w in getattr(handler, "warnings", []):
                log("  주의: " + _redact(w, values))
        log(f"  걸린 시간: {time.perf_counter() - t0:.2f}초")
    log()
    log(f"파일 {len(names)}개, 오류 {errors}개, 전체 {time.perf_counter() - started:.2f}초")
    return 1 if errors else 0


# --------------------------------------------------------------------- GUI
def _make_app():
    from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
    from PySide6.QtGui import QFont, QIcon
    from PySide6.QtWidgets import QApplication

    from pii_guard.gui.main_window import TITLE

    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PiiGuard.App")
        except Exception:
            pass

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName(TITLE)
    app.setStyle("Fusion")
    app.styleHints().setColorScheme(_light_scheme())
    app.setFont(QFont("Malgun Gothic", 9))
    translator = QTranslator(app)  # 기본 대화상자 단추를 한국어로 (번역 파일이 있을 때)
    if translator.load(QLocale("ko_KR"), "qtbase", "_", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translator)
    for name in ("icon.ico", "icon.png"):
        icon = resource_path("assets", name)
        if os.path.isfile(icon):
            app.setWindowIcon(QIcon(icon))
            break
    return app


def _run_gui(files: list[str]) -> int:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QMessageBox

    from pii_guard.gui.main_window import TITLE, MainWindow

    app = _make_app()

    def on_error(kind, value, tb) -> None:
        traceback.print_exception(kind, value, tb)
        QMessageBox.warning(None, TITLE, f"예상하지 못한 문제가 생겼습니다. ({kind.__name__})")

    sys.excepthook = on_error
    window = MainWindow()
    window.show()
    if files:
        QTimer.singleShot(0, lambda: window.add_paths(files))
    return app.exec()


def _light_scheme():
    from PySide6.QtCore import Qt

    return Qt.ColorScheme.Light


def selftest_gui(folder: str, log_path: str | None = None, timeout: float = 300.0) -> int:
    """0: 모두 성공, 1: 오류, 2: 처리할 파일 없음, 3: 시간 초과. 저장된 설정은 읽지도 쓰지도 않는다."""
    _ensure_streams()
    log = _Log(log_path)

    def write(line: str = "") -> None:
        log(line)

    try:
        from pii_guard.core.settings import Settings
        from pii_guard.gui.main_window import MainWindow
        from pii_guard.gui.selftest_gui import drive

        app = _make_app()  # 창이 살아 있는 동안 참조를 유지한다
        window = MainWindow(Settings(), save_settings=lambda _: None)
        code = drive(window, folder, write, _safe_error, timeout)
        write(f"종료 코드: {code}")
        del app
        return code
    except Exception as exc:
        write("실행 오류:\n" + _safe_error(exc, set()))
        return 1
    finally:
        log.close()


def main(argv: list[str] | None = None) -> int:
    _ensure_streams()
    parser = argparse.ArgumentParser(prog="pii_guard", add_help=False)
    parser.add_argument("--selftest", metavar="폴더")
    parser.add_argument("--selftest-log", metavar="파일")
    parser.add_argument("--selftest-gui", metavar="폴더")
    parser.add_argument("--selftest-timeout", metavar="초", type=float, default=300.0)
    parser.add_argument("files", nargs="*")
    args, _ = parser.parse_known_args(sys.argv[1:] if argv is None else argv)
    if args.selftest:
        return selftest(args.selftest, args.selftest_log)
    if args.selftest_gui:
        return selftest_gui(args.selftest_gui, args.selftest_log, args.selftest_timeout)
    return _run_gui(args.files)


if __name__ == "__main__":
    sys.exit(main())
