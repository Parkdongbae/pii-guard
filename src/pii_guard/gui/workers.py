"""검사·치환을 화면과 따로 돌리는 작업 스레드."""
from __future__ import annotations

import os
import threading
import traceback
from dataclasses import dataclass, field

from PySide6.QtCore import QThread, Signal

from pii_guard.core.engine import Replacer, scan
from pii_guard.core.settings import Settings
from pii_guard.core.types import Candidate
from pii_guard.handlers import Handler, HandlerError, default_output_path, get_handler


class Cancelled(BaseException):
    """취소 신호. 핸들러의 `except Exception` 에 먹히지 않도록 BaseException 을 쓴다."""


def friendly_error(exc: BaseException) -> str:
    """오류를 사용자에게 보여 줄 말로 바꾼다."""
    if isinstance(exc, HandlerError):
        return str(exc)
    if isinstance(exc, PermissionError):
        return "파일을 열 수 없습니다. 다른 프로그램에서 열려 있으면 닫고 다시 해 주세요."
    if isinstance(exc, FileNotFoundError):
        return "파일을 찾을 수 없습니다. 옮기거나 지웠는지 확인해 주세요."
    if isinstance(exc, ImportError):
        return "이 형식을 처리하는 기능을 불러오지 못했습니다."
    if isinstance(exc, MemoryError):
        return "메모리가 부족해 처리하지 못했습니다."
    return f"처리하지 못했습니다. 파일이 손상되었을 수 있습니다. ({type(exc).__name__})"


def file_stamp(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


@dataclass
class ScanJob:
    path: str
    handler: Handler | None = None  # 이미 읽은 파일이면 다시 읽지 않는다


@dataclass
class ScanResult:
    path: str
    handler: Handler
    stamp: tuple[int, int] | None
    candidates: list[Candidate]
    unit_count: int
    warnings: list[str] = field(default_factory=list)


@dataclass
class ApplyJob:
    path: str
    handler: Handler
    stamp: tuple[int, int] | None


@dataclass
class ApplyResult:
    path: str
    out_path: str = ""
    replaced: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    error: str = ""
    cancelled: bool = False


class _Worker(QThread):
    progress = Signal(str, float)  # (안내 문구, 전체 진행률 0..1)
    file_started = Signal(str)
    file_done = Signal(object)

    def __init__(self, jobs: list, settings: Settings, parent=None):
        super().__init__(parent)
        self.jobs = jobs
        self.settings = settings.copy()
        self.cancelled = False
        self._cancel = False
        self.thread_ident: int | None = None  # run() 을 실제로 돌린 스레드
        self.errors: dict[str, BaseException] = {}  # 경로 -> 원래 오류(selftest 로그용)

    def cancel(self) -> None:
        self._cancel = True

    def _check_cancel(self) -> None:
        if self._cancel:
            raise Cancelled

    def _callback(self, index: int, name: str):
        def report(message: str, fraction: float) -> None:
            self._check_cancel()
            text = f"{name} — {message}" if message else name
            self.progress.emit(text, (index + max(0.0, min(1.0, fraction))) / len(self.jobs))

        return report

    def run(self) -> None:
        self.thread_ident = threading.get_ident()
        com = _com_initialize()  # hwp 저장은 COM 저장소를 쓴다
        try:
            for index, job in enumerate(self.jobs):
                if self._cancel:
                    self.cancelled = True
                    break
                name = os.path.basename(job.path)
                self.file_started.emit(job.path)
                self.progress.emit(name, index / len(self.jobs))
                try:
                    self._one(index, job, name)
                except Cancelled:
                    self.cancelled = True
                    break
            if not self.cancelled:
                self.progress.emit("마침", 1.0)
        finally:
            if com is not None:
                com.CoUninitialize()

    def _one(self, index: int, job, name: str) -> None:
        raise NotImplementedError


def _com_initialize():
    try:
        import pythoncom

        pythoncom.CoInitialize()
    except Exception:
        return None
    return pythoncom


class ScanWorker(_Worker):
    file_failed = Signal(str, str, str)  # (경로, 안내 문구, 상세)

    def _one(self, index: int, job: ScanJob, name: str) -> None:
        try:
            callback = self._callback(index, name)
            stamp = file_stamp(job.path)
            handler = job.handler
            if handler is None:
                handler = get_handler(job.path, self.settings.copy(), callback)
            handler.settings = self.settings.copy()
            handler.progress = callback
            units = handler.extract()
            handler.progress = None  # 끝난 작업자를 나중에 다시 부르지 않도록
            self._check_cancel()
            candidates = scan(units, self.settings)
            self._check_cancel()
            self.file_done.emit(
                ScanResult(job.path, handler, stamp, candidates, len(units), list(handler.warnings))
            )
        except Cancelled:
            raise
        except Exception as exc:
            self.errors[job.path] = exc
            self.file_failed.emit(job.path, friendly_error(exc), traceback.format_exc())


class ApplyWorker(_Worker):
    """approved 는 검토 화면에서 체크한 후보만."""

    def __init__(self, jobs: list[ApplyJob], settings: Settings, approved: list[Candidate], parent=None):
        super().__init__(jobs, settings, parent)
        self.approved = list(approved)

    def _one(self, index: int, job: ApplyJob, name: str) -> None:
        out_path = ""
        existed = False
        try:
            if file_stamp(job.path) != job.stamp:
                raise HandlerError("검사한 뒤에 파일이 바뀌었습니다. 다시 검사해 주세요.")
            handler = job.handler
            handler.settings = self.settings.copy()
            handler.progress = self._callback(index, name)
            replacer = Replacer(handler.settings, self.approved, handler.extract())
            if self.settings.output_dir.strip():
                os.makedirs(self.settings.output_dir.strip(), exist_ok=True)
            out_path = default_output_path(job.path, self.settings)
            existed = os.path.exists(out_path)
            self._check_cancel()
            report = handler.write(replacer, out_path)
            handler.progress = None
            warnings = list(dict.fromkeys([*handler.warnings, *report.warnings]))
            self.file_done.emit(
                ApplyResult(job.path, report.out_path, dict(report.replaced), warnings)
            )
        except Cancelled:
            _remove_partial(out_path, existed)
            raise
        except Exception as exc:
            _remove_partial(out_path, existed)
            self.errors[job.path] = exc
            message = friendly_error(exc)
            if isinstance(exc, OSError) and out_path:
                message = "결과 파일을 저장하지 못했습니다. 저장 위치와 권한을 확인해 주세요."
            self.file_done.emit(
                ApplyResult(job.path, warnings=list(job.handler.warnings), error=message)
            )


def _remove_partial(out_path: str, existed: bool) -> None:
    """이번에 만들다 만 결과 파일만 지운다(덜 치환된 파일이 남지 않도록)."""
    if out_path and not existed:
        try:
            os.remove(out_path)
        except OSError:
            pass
