"""GUI 검증 (화면 없이). 가짜 처리기와 가짜 데이터만 쓴다."""
import os
import threading
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from pii_guard import app as app_module
from pii_guard import handlers
from pii_guard.core.settings import Settings
from pii_guard.core.types import TextUnit
from pii_guard.gui import main_window, selftest_gui, workers
from pii_guard.gui.main_window import MainWindow
from pii_guard.gui.review_model import COL_CHECK, COL_NEW
from pii_guard.gui.settings_dialog import SettingsDialog
from pii_guard.handlers.base import Handler, HandlerError, WriteReport


class FakeHandler(Handler):
    """한 줄을 한 unit 으로 읽는 시험용 처리기. 내용이 'BROKEN' 이면 오류."""

    extracts: list[str] = []
    replacers: list = []

    def extract(self):
        if not hasattr(self, "_units"):
            FakeHandler.extracts.append(self.path)
            with open(self.path, encoding="utf-8") as f:
                lines = f.read().splitlines()
            if lines == ["BROKEN"]:
                raise HandlerError("손상된 파일입니다.")
            self.report_progress("읽는 중", 0.5)
            self._units = [TextUnit(i, t, f"{i + 1}줄") for i, t in enumerate(lines)]
        return self._units

    def write(self, replacer, out_path):
        FakeHandler.replacers.append(replacer)
        out, counts = [], {}
        for unit in self.extract():
            for span in replacer.spans(unit):
                counts[span.kind] = counts.get(span.kind, 0) + 1
            out.append(replacer.apply(unit))
        with open(out_path, "w", encoding="utf-8") as f:
            f.write("\n".join(out))
        return WriteReport(out_path, counts, ["시험용 주의"])


A = "성명: 홍길동\n연락처 010-1234-5678\n학번: 30101\n자료번호 30101\n메일 abc@korea.kr"
B = "담당자: 김철수\n전화 010-1234-5678\nJohn Smith 참석"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def fake(monkeypatch):
    def get_handler(path, settings, progress=None):
        return FakeHandler(path, settings, progress)

    monkeypatch.setattr(workers, "get_handler", get_handler)
    monkeypatch.setattr(handlers, "get_handler", get_handler)
    FakeHandler.extracts, FakeHandler.replacers = [], []


@pytest.fixture
def window(qapp, fake):
    saved = []
    w = MainWindow(Settings(), save_settings=lambda s: saved.append(s.copy()))
    w.saved = saved
    w.notices = []
    w.notify = lambda title, text: w.notices.append(text)
    w.confirm = lambda title, text: False
    yield w
    wait(w)
    w.close()


def wait(window, timeout=20.0):
    end = time.time() + timeout
    QApplication.processEvents()
    while window.busy:
        assert time.time() < end, "작업이 끝나지 않음"
        QApplication.processEvents()
        time.sleep(0.005)
    QApplication.processEvents()


def make(folder, name, text):
    path = folder / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def rows(window):
    return {(r.candidate.kind, r.candidate.value): r for r in window.model.rows}


def scan_two(window, tmp_path):
    paths = [make(tmp_path, "가.txt", A), make(tmp_path, "나.txt", B)]
    assert window.add_paths(paths) == 2
    window.start_scan()
    wait(window)
    return paths


def uncheck(window, key):
    index = next(i for i, r in enumerate(window.model.rows) if r.key == key)
    assert window.model.setData(
        window.model.index(index, COL_CHECK), Qt.CheckState.Unchecked.value, Qt.ItemDataRole.CheckStateRole
    )


def test_scan_merges_files(window, tmp_path):
    assert not window.apply_button.isEnabled()
    scan_two(window, tmp_path)
    found = rows(window)
    phone = found["phone", "010-1234-5678"]
    assert phone.candidate.count == 2 and sorted(phone.files) == ["가.txt", "나.txt"]
    assert phone.candidate.replacement == "010-0000-0000"
    assert found["name", "홍길동"].candidate.replacement == "홍OO"
    assert found["student_id", "30101"].checked
    assert ("name", "김철수") in found and ("email", "abc@korea.kr") in found
    assert window.apply_button.isEnabled()
    assert "검사 완료" in window.file_list.topLevelItem(0).text(2)


def test_unticked_values_are_not_replaced(window, tmp_path):
    paths = scan_two(window, tmp_path)
    uncheck(window, ("phone", "010-1234-5678"))
    uncheck(window, ("name", "김철수"))
    window.start_apply()
    wait(window)
    assert len(FakeHandler.extracts) == 2  # 검사 때 읽은 것을 다시 읽지 않는다
    for replacer in FakeHandler.replacers:
        assert "010-1234-5678" not in replacer._matcher.values.get("phone", set())
        assert "김철수" not in replacer._matcher.values.get("name", set())
    a = (tmp_path / "가_비식별.txt").read_text(encoding="utf-8")
    b = (tmp_path / "나_비식별.txt").read_text(encoding="utf-8")
    assert "홍OO" in a and "010-1234-5678" in a and "학번: 01" in a and "자료번호 30101" in a
    assert "김철수" in b and "010-1234-5678" in b
    assert open(paths[0], encoding="utf-8").read() == A  # 원본 불변
    html = window.result_dialog.browser.toPlainText()
    assert "2개 파일을 만들었습니다" in html and "시험용 주의" in html and "파일 이름은 바꾸지 않습니다" in html
    assert window.result_dialog.folder == str(tmp_path)
    window.result_dialog.close()


def test_one_bad_file_does_not_stop_others(window, tmp_path):
    out = tmp_path / "결과 폴더"
    window.add_paths([make(tmp_path, "깨짐.txt", "BROKEN"), make(tmp_path, "가.txt", A)])
    window.start_scan()
    wait(window)
    assert "손상된 파일" in window.file_list.topLevelItem(0).text(2)
    assert window.apply_button.isEnabled()
    window.set_output_dir(str(out))
    window.start_apply()
    wait(window)
    assert (out / "가_비식별.txt").is_file()
    assert window.saved[-1].output_dir == str(out)
    assert "결과 파일 없음" in window.result_dialog.browser.toPlainText()


def test_nothing_ticked_warns(window, tmp_path):
    scan_two(window, tmp_path)
    window.check_visible(False)
    window.start_apply()
    assert not window.busy and not list(tmp_path.glob("*_비식별*"))


def test_tab_filter_applies_select_all(window, tmp_path):
    scan_two(window, tmp_path)
    window.tab_bar.setCurrentIndex(2)  # 전화
    assert window.proxy.rowCount() == 1
    window.check_visible(False)
    found = rows(window)
    assert not found["phone", "010-1234-5678"].checked and found["name", "홍길동"].checked


def test_manual_and_excluded_names(window, tmp_path):
    scan_two(window, tmp_path)
    window.add_names("John Smith")
    row = rows(window)["name", "JohnSmith"]
    assert row.checked and row.candidate.count == 1 and row.files == ["나.txt"]
    window.exclude_names(["홍길동"])
    assert ("name", "홍길동") not in rows(window)
    assert window.saved[-1].never_names == ["홍길동"]
    window.start_apply()
    wait(window)
    assert "John Smith" not in (tmp_path / "나_비식별.txt").read_text(encoding="utf-8")
    assert "홍길동" in (tmp_path / "가_비식별.txt").read_text(encoding="utf-8")


def test_settings_change_updates_preview_and_rescans(window, tmp_path):
    scan_two(window, tmp_path)
    uncheck(window, ("name", "김철수"))
    new = window.settings.copy()
    new.name_mode = "middle"
    window.apply_settings(new)
    assert rows(window)["name", "홍길동"].candidate.replacement == "홍O동"
    new.enable_phone = False
    window.apply_settings(new)
    wait(window)
    found = rows(window)
    assert ("phone", "010-1234-5678") not in found
    assert not found["name", "김철수"].checked  # 해제한 것은 유지
    assert len(FakeHandler.extracts) == 2
    assert window.model.data(window.model.index(0, COL_NEW)) == "홍O동"


def test_added_file_requires_rescan(window, tmp_path):
    scan_two(window, tmp_path)
    window.add_paths([make(tmp_path, "다.txt", A)])
    assert not window.apply_button.isEnabled()
    window.start_apply()
    assert window.notices and not window.busy
    window.start_scan()
    wait(window)
    assert window.apply_button.isEnabled() and len(FakeHandler.extracts) == 3


def test_cancel(window, tmp_path):
    window.add_paths([make(tmp_path, "가.txt", A)])
    window.start_scan()
    window.cancel_work()
    wait(window)
    assert not window.busy and window.scan_button.isEnabled()


def test_folder_add_skips_outputs_and_unsupported(window, tmp_path):
    make(tmp_path, "가.txt", A)
    make(tmp_path, "가_비식별(2).txt", A)
    make(tmp_path, "그림.png", "x")
    assert window.add_paths([str(tmp_path)]) == 1


def test_settings_dialog_roundtrip(qapp):
    s = Settings(
        name_mode="all", name_mask_char="○", phone_mode="mid", phone_mask_char="●",
        student_id_mode="mask_prefix", student_id_digits=[4, 6], rrn_mode="all", email_mode="local",
        custom_rules=[{"pattern": "행복중", "is_regex": False, "replacement": "○○중"}],
        always_names=["홍길동"], never_names=["학생"], extra_name_labels=["인솔자"],
        output_suffix="_가림", output_dir="C:\\결과", enable_email=False, pdf_ocr=False, pdf_ocr_dpi=250,
    )
    dialog = SettingsDialog(s)
    assert dialog.result_settings().to_dict() == s.to_dict()
    assert dialog.examples["name_mode"]["first"].text().startswith("홍길동 → 홍○○")
    assert dialog.examples["phone_mode"]["zero"].text() == "010-1234-5678 → 010-0000-0000"
    dialog.radios["name_mode"]["middle"].setChecked(True)
    assert dialog.result_settings().name_mode == "middle"
    dialog.add_rule("(", "x", True)
    assert dialog.invalid_rule() == "("


def test_selftest_logs_counts_not_values(tmp_path, fake):
    make(tmp_path, "가.txt", A)
    log = tmp_path / "log.txt"
    assert app_module.main(["--selftest", str(tmp_path), "--selftest-log", str(log)]) == 0
    text = log.read_text(encoding="utf-8")
    assert "FakeHandler" in text and "phone/high=1" in text and "걸린 시간" in text
    for value in ("홍길동", "010-1234-5678", "abc@korea.kr", "30101"):
        assert value not in text
    assert (tmp_path / "_selftest_out" / "가_비식별.txt").is_file()

    make(tmp_path, "깨짐.txt", "BROKEN")
    assert app_module.selftest(str(tmp_path), str(log)) == 1
    assert "HandlerError" in log.read_text(encoding="utf-8")
    assert app_module.selftest(str(tmp_path / "없음"), str(log)) == 2


# ------------------------------------------------------------- --selftest-gui
def test_selftest_gui_drives_real_window(qapp, fake, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("저장된 설정을 건드리면 안 됨")

    monkeypatch.setattr(main_window, "load_default_settings", forbidden)
    monkeypatch.setattr(main_window, "save_default_settings", forbidden)
    make(tmp_path, "가.txt", A)
    make(tmp_path, "나.txt", B)
    log = tmp_path / "log" / "gui.txt"
    code = app_module.main(["--selftest-gui", str(tmp_path), "--selftest-log", str(log)])
    text = log.read_text(encoding="utf-8")
    assert code == 0, text
    assert text.count("별도 스레드") == 2 and "phone/high=1" in text and "치환: " in text
    assert "결과 요약 창: 만든 뒤 바로 닫음" in text
    for value in ("홍길동", "김철수", "010-1234-5678", "abc@korea.kr", "30101", "900101"):
        assert value not in text
    assert sorted(os.listdir(tmp_path / "_selftest_gui_out")) == ["가_비식별.txt", "나_비식별.txt"]
    assert not any(w.isVisible() for w in qapp.topLevelWidgets() if isinstance(w, MainWindow))


def test_selftest_gui_reports_failed_file(qapp, fake, tmp_path):
    make(tmp_path, "가.txt", A)
    make(tmp_path, "깨짐.txt", "BROKEN")
    log = tmp_path / "gui.txt"
    assert app_module.selftest_gui(str(tmp_path), str(log)) == 1
    text = log.read_text(encoding="utf-8")
    assert "HandlerError: 손상된 파일입니다." in text and "가_비식별.txt" in text
    empty = tmp_path / "빈"
    empty.mkdir()
    assert app_module.selftest_gui(str(empty), str(log)) == 2


class SlowHandler(FakeHandler):
    """취소할 때까지(stubborn 이면 release 될 때까지) 읽기가 끝나지 않는다."""

    stubborn = False
    release = threading.Event()

    def extract(self):
        while not self.release.wait(0.02):
            if not self.stubborn:
                self.report_progress("느림", 0.1)
        return super().extract()


@pytest.mark.parametrize("stubborn", [False, True])
def test_selftest_gui_timeout(qapp, monkeypatch, tmp_path, stubborn):
    SlowHandler.stubborn = stubborn
    SlowHandler.release = threading.Event()
    monkeypatch.setattr(workers, "get_handler", SlowHandler)
    make(tmp_path, "가.txt", A)
    lines, exits = [], []
    window = MainWindow(Settings(), save_settings=lambda s: None)
    code = selftest_gui.drive(
        window, str(tmp_path), lambda line="": lines.append(line), app_module._safe_error,
        timeout=0.3, hard_exit=exits.append, grace=0.5,
    )
    assert code == 3 and any("시간 초과" in x for x in lines)
    assert exits == ([3] if stubborn else [])  # 취소를 따르면 강제 종료하지 않는다
    SlowHandler.release.set()
    wait(window)
    window.close()
    assert not (tmp_path / "_selftest_gui_out").exists()
