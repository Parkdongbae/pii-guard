"""`--selftest-gui`: 실제 주 창과 작업 스레드를 사람 없이 끝까지 돌려 본다.

화면 버튼(검사·치환 실행)을 그대로 누르고, 창을 띄우는 알림·확인만 바꿔 끼운다.
로그에는 파일 이름과 건수만 남긴다.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable

from PySide6.QtWidgets import QApplication

from pii_guard.handlers import is_supported

from .main_window import MainWindow

OUT_DIR = "_selftest_gui_out"
TIMEOUT_EXIT = 3
GRACE = 10.0  # 취소를 기다리는 시간(초)


class _Timeout(Exception):
    pass


def drive(
    window: MainWindow,
    folder: str,
    log: Callable[[str], None],
    safe_error: Callable[[BaseException, set], str],
    timeout: float = 300.0,
    hard_exit: Callable[[int], object] = os._exit,
    grace: float = GRACE,
) -> int:
    """0: 모두 성공, 1: 오류, 2: 처리할 파일 없음, 3: 시간 초과.

    window 는 기본 설정과 저장하지 않는 save_settings 로 만든 것이어야 한다.
    시간 초과 뒤에도 작업 스레드가 끝나지 않으면 hard_exit(3) 으로 프로세스를 끝낸다.
    """
    started = time.perf_counter()
    deadline = started + timeout
    values: set[str] = set()  # 로그에서 지울 찾은 값
    failures: list[str] = []

    def redact(text: str) -> str:
        for v in sorted(values, key=len, reverse=True):
            if v:
                text = text.replace(v, "<값>")
        return " / ".join(text.splitlines())

    # 사람을 기다리는 창은 열지 않는다
    window.notify = lambda title, text: log(f"  알림(창 안 띄움): {redact(title)}")

    def confirm(title: str, text: str) -> bool:
        log(f"  확인(창 안 띄움, 계속): {redact(title)}")
        return True

    window.confirm = confirm
    show_result = window.show_result

    def show_and_close() -> None:
        show_result()  # 요약 창은 open() 이라 기다리지 않는다. 만들자마자 닫는다.
        if window.result_dialog is not None:
            window.result_dialog.close()
            log("결과 요약 창: 만든 뒤 바로 닫음")

    window.show_result = show_and_close

    def on_error(kind, value, tb) -> None:
        failures.append(kind.__name__)
        log("예상하지 못한 오류:\n" + safe_error(value.with_traceback(tb), values))

    old_hook, sys.excepthook = sys.excepthook, on_error

    def watchdog() -> None:  # 화면 스레드까지 멈춘 경우
        log(f"시간 초과: 화면 스레드가 응답하지 않아 강제 종료합니다 ({timeout:g}초)")
        hard_exit(TIMEOUT_EXIT)

    guard = threading.Timer(timeout + grace + 5, watchdog)
    guard.daemon = True
    guard.start()

    gui_thread = threading.get_ident()

    def pump() -> None:
        QApplication.processEvents()

    def run_step(label: str, button) -> object:
        """버튼을 누르고 작업이 끝날 때까지 화면을 돌린다."""
        if time.perf_counter() > deadline:
            raise _Timeout
        button.click()
        worker = window.worker
        if worker is None:
            failures.append(label)
            log(f"{label}: 작업이 시작되지 않았습니다.")
            return None
        while window.busy:
            if time.perf_counter() > deadline:
                raise _Timeout
            pump()
            time.sleep(0.01)
        pump()
        ident = getattr(worker, "thread_ident", None)
        separate = ident is not None and ident != gui_thread
        log(f"{label} 스레드: 작업={ident} 화면={gui_thread} → {'별도 스레드' if separate else '같은 스레드(문제)'}")
        if not separate:
            failures.append(label + " 스레드")
        return worker

    try:
        window.show()
        pump()
        folder = os.path.abspath(folder)
        log(f"selftest-gui  폴더: {folder}  화면: {QApplication.platformName()}")
        if not os.path.isdir(folder):
            log("폴더가 없습니다.")
            return 2
        paths = [
            os.path.join(folder, n)
            for n in sorted(os.listdir(folder))
            if is_supported(n) and not n.startswith("~$") and os.path.isfile(os.path.join(folder, n))
        ]
        if not paths:
            log("지원하는 파일이 없습니다.")
            return 2
        out_dir = os.path.join(folder, OUT_DIR)
        log(f"넣은 파일: {window.add_paths(paths)}개")

        # 검사
        worker = run_step("검사", window.scan_button)
        states = list(window.files.values())
        values.update(c.value for s in states for c in s.candidates or [])
        for s in states:
            log()
            log(f"[{s.name}] 검사 후 상태: {redact(s.item.text(2))}")
            if s.candidates is None:
                failures.append(s.name)
                exc = getattr(worker, "errors", {}).get(s.path)
                if exc is not None:
                    log(safe_error(exc, values))
                continue
            found = Counter((c.kind, c.confidence) for c in s.candidates)
            log(f"  글 조각: {s.unit_count}")
            log("  후보: " + (", ".join(f"{k}/{c}={n}" for (k, c), n in sorted(found.items())) or "없음"))
            for w in s.warnings:
                log("  주의: " + redact(w))
        rows = window.model.rows
        log()
        log(f"검토 목록: {len(rows)}줄, 선택 {sum(r.checked for r in rows)}줄(기본값 그대로)")

        # 치환
        if any(s.candidates is not None for s in states):
            window.set_output_dir(out_dir)  # 화면의 '지정 폴더'와 같은 방법
            worker = run_step("치환", window.apply_button)
            done = {os.path.normcase(r.path): r for r in window.apply_results}
            for s in states:
                if s.candidates is None:
                    continue
                log()
                log(f"[{s.name}] 치환 후 상태: {redact(s.item.text(2))}")
                r = done.get(os.path.normcase(s.path))
                if r is None or r.cancelled or r.error:
                    failures.append(s.name)
                    exc = getattr(worker, "errors", {}).get(s.path)
                    if exc is not None:
                        log(safe_error(exc, values))
                    continue
                log("  치환: " + (", ".join(f"{k}={n}" for k, n in sorted(r.replaced.items())) or "없음"))
                for w in r.warnings:
                    log("  주의: " + redact(w))
                written = os.path.isfile(r.out_path) and os.path.normcase(
                    os.path.dirname(r.out_path)
                ) == os.path.normcase(out_dir)
                log(f"  결과 파일: {os.path.basename(r.out_path)}" + ("" if written else " (없음!)"))
                if not written:
                    failures.append(s.name)

        log()
        log(f"파일 {len(paths)}개, 오류 {len(set(failures))}건, 전체 {time.perf_counter() - started:.2f}초")
        return 1 if failures else 0
    except _Timeout:
        log(f"시간 초과: {timeout:g}초 안에 끝나지 않아 취소합니다.")
        window.cancel_work()
        end = time.perf_counter() + grace
        while window.busy and time.perf_counter() < end:
            pump()
            time.sleep(0.01)
        if window.busy:
            log("작업 스레드가 멈추지 않아 강제 종료합니다.")
            hard_exit(TIMEOUT_EXIT)
        return TIMEOUT_EXIT
    finally:
        guard.cancel()
        sys.excepthook = old_hook
        if not window.busy:
            window.close()
            pump()
