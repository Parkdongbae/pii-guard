"""주 창: 1 파일 → 2 검사 결과 확인 → 3 치환 (설계 6)."""
from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QTabBar,
    QTableView,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pii_guard.core.engine import Replacer, merge_candidates
from pii_guard.core.masking import mask
from pii_guard.core.settings import Settings, load_default_settings, save_default_settings
from pii_guard.core.types import Candidate
from pii_guard.handlers import SUPPORTED_EXTENSIONS, Handler, is_supported

from .result_dialog import ResultDialog, limits_html, summary_html, uses_ocr
from .review_model import (
    COL_CHECK,
    COL_COUNT,
    COL_FILES,
    COL_KIND,
    COL_NEW,
    COL_REASON,
    COL_SAMPLE,
    COL_VALUE,
    TABS,
    KindFilter,
    ReviewModel,
    Row,
)
from .settings_dialog import SettingsDialog
from .workers import ApplyJob, ApplyResult, ApplyWorker, ScanJob, ScanResult, ScanWorker, file_stamp

TITLE = "개인정보 보호 도우미"

# 바뀌면 다시 검사해야 하는 설정(읽어 둔 글은 그대로 쓴다)
_DETECTION_KEYS = (
    "enable_name", "enable_phone", "enable_student_id", "enable_student_no", "enable_rrn",
    "enable_email", "enable_custom", "name_min_len", "name_max_len", "name_low_confidence",
    "extra_name_labels", "always_names", "never_names", "phone_include_landline",
    "student_id_anywhere", "student_id_digits", "custom_rules",
)
# 바뀌면 파일을 처음부터 다시 읽어야 하는 설정
_READ_KEYS = ("pdf_ocr", "pdf_ocr_dpi")

STYLE = """
QGroupBox { font-weight: bold; border: 1px solid palette(mid); border-radius: 6px;
            margin-top: 9px; padding-top: 5px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QPushButton { padding: 4px 12px; }
QPushButton#primary { background: #1f5fbf; color: white; border: 1px solid #1f5fbf;
                      border-radius: 4px; font-weight: bold; padding: 6px 22px; }
QPushButton#primary:disabled { background: #b9c3d3; border-color: #b9c3d3; color: #f4f4f4; }
"""


@dataclass
class FileState:
    path: str
    item: QTreeWidgetItem
    handler: Handler | None = None
    stamp: tuple[int, int] | None = None
    candidates: list[Candidate] | None = None  # None 이면 아직 검사하지 않음
    unit_count: int = 0
    warnings: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def name(self) -> str:
        return os.path.basename(self.path)


class MainWindow(QMainWindow):
    def __init__(
        self,
        settings: Settings | None = None,
        save_settings: Callable[[Settings], object] = save_default_settings,
    ):
        super().__init__()
        self.settings = settings.copy() if settings is not None else load_default_settings()
        self._save_settings = save_settings
        self.files: dict[str, FileState] = {}  # normcase 경로 -> 상태
        self.manual_names: list[str] = []
        self.worker: ScanWorker | ApplyWorker | None = None
        self.settings_dialog: SettingsDialog | None = None
        self.result_dialog: ResultDialog | None = None
        self.help_dialog: ResultDialog | None = None
        self.apply_results: list[ApplyResult] = []
        self.skipped: list[tuple[str, str]] = []
        self._close_requested = False
        self._last_dir = ""

        self.setWindowTitle(TITLE)
        self.setStyleSheet(STYLE)
        self.setAcceptDrops(True)
        self._build()
        self.resize(1100, 750)
        self.setMinimumSize(900, 620)
        self._update_state()

    # ------------------------------------------------------------------ 화면
    def _build(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(10, 6, 10, 8)
        root.setSpacing(6)
        self.setCentralWidget(central)

        top = QHBoxLayout()
        guide = QLabel("① 파일을 넣고  →  ② 검사해서 확인하고  →  ③ 치환하면 새 파일이 만들어집니다. 원본은 바뀌지 않습니다.")
        top.addWidget(guide, 1)
        self.settings_button = QPushButton("설정")
        self.settings_button.clicked.connect(self.open_settings)
        self.help_button = QPushButton("도움말")
        self.help_button.clicked.connect(self.open_help)
        top.addWidget(self.settings_button)
        top.addWidget(self.help_button)
        root.addLayout(top)

        root.addWidget(self._build_files())
        root.addWidget(self._build_review(), 1)
        root.addWidget(self._build_apply())

        status = QHBoxLayout()
        self.status_label = QLabel()
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setFixedWidth(280)
        self.cancel_button = QPushButton("취소")
        self.cancel_button.clicked.connect(self.cancel_work)
        status.addWidget(self.status_label, 1)
        status.addWidget(self.progress_bar)
        status.addWidget(self.cancel_button)
        root.addLayout(status)
        self.status_label.setMinimumWidth(1)

    def _build_files(self) -> QGroupBox:
        box = QGroupBox("① 파일")
        row = QHBoxLayout(box)
        self.file_list = QTreeWidget()
        self.file_list.setHeaderLabels(["파일 이름", "형식", "상태"])
        self.file_list.setRootIsDecorated(False)
        self.file_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        header = self.file_list.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.file_list.setColumnWidth(1, 70)
        self.file_list.setColumnWidth(2, 260)
        self.file_list.setFixedHeight(118)
        QShortcut(QKeySequence.StandardKey.Delete, self.file_list, self.remove_selected,
                  context=Qt.ShortcutContext.WidgetShortcut)

        self.drop_hint = QLabel("여기에 파일이나 폴더를 끌어다 놓으세요", self.file_list.viewport())
        self.drop_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.drop_hint.setStyleSheet("color: gray; font-size: 12pt;")
        self.drop_hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.file_list.viewport().installEventFilter(self)
        row.addWidget(self.file_list, 1)

        buttons = QVBoxLayout()
        buttons.setSpacing(4)
        self.add_button = QPushButton("파일 추가")
        self.add_button.clicked.connect(self.choose_files)
        self.folder_button = QPushButton("폴더 추가")
        self.folder_button.clicked.connect(self.choose_folder)
        self.clear_button = QPushButton("비우기")
        self.clear_button.clicked.connect(self.clear_files)
        for b in (self.add_button, self.folder_button, self.clear_button):
            buttons.addWidget(b)
        buttons.addStretch()
        row.addLayout(buttons)
        return box

    def _build_review(self) -> QGroupBox:
        box = QGroupBox("② 검사 결과 확인")
        layout = QVBoxLayout(box)
        layout.setSpacing(5)

        row = QHBoxLayout()
        self.scan_button = QPushButton("검사")
        self.scan_button.setObjectName("primary")
        self.scan_button.clicked.connect(self.start_scan)
        row.addWidget(self.scan_button)
        self.count_label = QLabel()
        row.addWidget(self.count_label, 1)
        self.check_all_button = QPushButton("모두 선택")
        self.check_all_button.setToolTip("지금 보이는 목록에 적용합니다")
        self.check_all_button.clicked.connect(lambda: self.check_visible(True))
        self.uncheck_all_button = QPushButton("모두 해제")
        self.uncheck_all_button.setToolTip("지금 보이는 목록에 적용합니다")
        self.uncheck_all_button.clicked.connect(lambda: self.check_visible(False))
        self.add_name_button = QPushButton("이름 직접 추가")
        self.add_name_button.clicked.connect(self.ask_name)
        for b in (self.check_all_button, self.uncheck_all_button, self.add_name_button):
            row.addWidget(b)
        layout.addLayout(row)

        self.tab_bar = QTabBar()
        self.tab_bar.setExpanding(False)
        self.tab_bar.setDrawBase(False)
        for title, _ in TABS:
            self.tab_bar.addTab(title)
        self.tab_bar.currentChanged.connect(lambda i: self.proxy.set_kinds(TABS[i][1]))
        layout.addWidget(self.tab_bar)

        self.model = ReviewModel(self)
        self.model.checks_changed.connect(self._update_counts)
        self.proxy = KindFilter(self)
        self.proxy.setSourceModel(self.model)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(-1, Qt.SortOrder.AscendingOrder)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.setWordWrap(False)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        widths = {COL_CHECK: 46, COL_KIND: 100, COL_VALUE: 140, COL_NEW: 140, COL_COUNT: 48,
                  COL_REASON: 150, COL_FILES: 160}
        for col, width in widths.items():
            self.table.setColumnWidth(col, width)
        header.setSectionResizeMode(COL_SAMPLE, QHeaderView.ResizeMode.Stretch)
        QShortcut(QKeySequence(Qt.Key.Key_Space), self.table, self.toggle_selected,
                  context=Qt.ShortcutContext.WidgetShortcut)
        layout.addWidget(self.table, 1)

        self.notice_label = QLabel()
        self.notice_label.setWordWrap(True)
        self.notice_label.setStyleSheet("color: #a05a00;")
        layout.addWidget(self.notice_label)
        return box

    def _build_apply(self) -> QGroupBox:
        box = QGroupBox("③ 치환해서 새 파일 만들기")
        row = QHBoxLayout(box)
        row.addWidget(QLabel("저장 위치"))
        self.same_folder = QRadioButton("원본 폴더")
        self.other_folder = QRadioButton("지정 폴더")
        group = QButtonGroup(box)
        group.addButton(self.same_folder)
        group.addButton(self.other_folder)
        self.folder_edit = QLineEdit(self.settings.output_dir)
        self.folder_edit.setPlaceholderText("저장할 폴더")
        self.folder_edit.setReadOnly(True)
        self.browse_button = QPushButton("찾아보기")
        self.browse_button.clicked.connect(self.choose_output_dir)
        (self.other_folder if self.settings.output_dir else self.same_folder).setChecked(True)
        self.same_folder.toggled.connect(lambda _: self._update_state())
        row.addWidget(self.same_folder)
        row.addWidget(self.other_folder)
        row.addWidget(self.folder_edit, 1)
        row.addWidget(self.browse_button)
        row.addSpacing(16)
        self.last_result_button = QPushButton("결과 다시 보기")
        self.last_result_button.clicked.connect(self.show_result)
        self.apply_button = QPushButton("치환 실행")
        self.apply_button.setObjectName("primary")
        self.apply_button.clicked.connect(self.start_apply)
        row.addWidget(self.last_result_button)
        row.addWidget(self.apply_button)
        return box

    def eventFilter(self, obj, event):
        if obj is self.file_list.viewport() and event.type() == QEvent.Type.Resize:
            self.drop_hint.resize(event.size())
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------ 알림·확인
    def notify(self, title: str, text: str) -> None:
        QMessageBox(QMessageBox.Icon.Information, title, text, QMessageBox.StandardButton.Ok, self).open()

    def confirm(self, title: str, text: str) -> bool:
        box = QMessageBox(QMessageBox.Icon.Warning, title, text, QMessageBox.StandardButton.NoButton, self)
        yes = box.addButton("계속", QMessageBox.ButtonRole.AcceptRole)
        no = box.addButton("돌아가기", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(no)
        box.exec()
        return box.clickedButton() is yes

    # ----------------------------------------------------------------- 파일
    @property
    def busy(self) -> bool:
        return self.worker is not None

    def choose_files(self) -> None:
        patterns = " ".join("*" + e for e in SUPPORTED_EXTENSIONS)
        paths, _ = QFileDialog.getOpenFileNames(
            self, "파일 추가", self._last_dir, f"지원하는 문서 ({patterns});;모든 파일 (*.*)"
        )
        if paths:
            self._last_dir = os.path.dirname(paths[0])
            self.add_paths(paths)

    def choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "폴더 추가", self._last_dir)
        if folder:
            self._last_dir = folder
            self.add_paths([folder])

    def add_paths(self, paths) -> int:
        """파일·폴더를 목록에 넣고 새로 넣은 개수를 돌려준다."""
        if self.busy:
            return 0
        made = re.compile(re.escape(self.settings.output_suffix) + r"(\(\d+\))?$")
        found: list[str] = []
        unsupported: list[str] = []
        previous_outputs = 0
        for path in paths:
            path = os.path.abspath(path)
            if os.path.isdir(path):
                for base, dirs, names in os.walk(path):
                    dirs.sort()
                    dirs[:] = [d for d in dirs if d not in ("_selftest_out", "_selftest_gui_out")]
                    for name in sorted(names):
                        if name.startswith("~$") or not is_supported(name):
                            continue
                        if made.search(os.path.splitext(name)[0]):
                            previous_outputs += 1
                            continue
                        found.append(os.path.join(base, name))
            elif os.path.isfile(path) and is_supported(path):
                found.append(path)
            else:
                unsupported.append(os.path.basename(path))

        added = 0
        for path in found:
            key = os.path.normcase(path)
            if key in self.files:
                continue
            item = QTreeWidgetItem([os.path.basename(path), os.path.splitext(path)[1][1:].lower(), "대기"])
            item.setData(0, Qt.ItemDataRole.UserRole, key)
            item.setToolTip(0, path)
            self.file_list.addTopLevelItem(item)
            self.files[key] = FileState(path, item)
            added += 1

        messages = []
        if unsupported:
            shown = ", ".join(unsupported[:3]) + (" 등" if len(unsupported) > 3 else "")
            messages.append(f"지원하지 않는 파일 {len(unsupported)}개는 넣지 않았습니다: {shown}")
        if previous_outputs:
            messages.append(f"이미 만든 결과 파일 {previous_outputs}개는 넣지 않았습니다.")
        self._update_state()
        self.status_label.setText("  ".join(messages) or (f"파일 {added}개를 넣었습니다." if added else ""))
        self.status_label.setToolTip(self.status_label.text())
        return added

    def remove_selected(self) -> None:
        if self.busy:
            return
        for item in self.file_list.selectedItems():
            self.files.pop(item.data(0, Qt.ItemDataRole.UserRole), None)
            self.file_list.takeTopLevelItem(self.file_list.indexOfTopLevelItem(item))
        if not self.files:
            self.clear_files()
        else:
            self._rebuild()

    def clear_files(self) -> None:
        if self.busy:
            return
        self.files.clear()
        self.file_list.clear()
        self.manual_names.clear()
        self.model.user_checks.clear()
        self.apply_results, self.skipped, self.result_dialog = [], [], None
        self.status_label.setText("")
        self._rebuild()

    def dragEnterEvent(self, event) -> None:
        if not self.busy and event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self.add_paths(paths)

    # ----------------------------------------------------------------- 검사
    def start_scan(self) -> None:
        if self.busy or not self.files:
            return
        jobs = []
        for state in self.files.values():
            if state.handler is not None and state.stamp != file_stamp(state.path):
                state.handler = None
            jobs.append(ScanJob(state.path, state.handler))
            state.candidates, state.error = None, ""
            self._set_status(state, "대기")
        worker = ScanWorker(jobs, self.settings, self)
        worker.file_done.connect(self._on_scanned)
        worker.file_failed.connect(self._on_scan_failed)
        worker.file_started.connect(self._on_scan_started)
        self._start(worker, "검사하고 있습니다…")

    def _on_scan_started(self, path: str) -> None:
        state = self.files.get(os.path.normcase(path))
        if state:
            self._set_status(state, "검사 중")

    def _on_scanned(self, result: ScanResult) -> None:
        state = self.files.get(os.path.normcase(result.path))
        if not state:
            return
        state.handler, state.stamp = result.handler, result.stamp
        state.candidates, state.unit_count = result.candidates, result.unit_count
        state.warnings = list(result.warnings)
        if not result.unit_count:
            state.warnings.append("글자를 하나도 읽지 못했습니다. 그림으로 된 문서인지 확인하세요.")
        total = sum(c.count for c in result.candidates)
        text = f"검사 완료({total}건)" + (" · 주의 있음" if state.warnings else "")
        self._set_status(state, text, "\n".join(state.warnings))

    def _on_scan_failed(self, path: str, message: str, _detail: str) -> None:
        state = self.files.get(os.path.normcase(path))
        if state:
            state.handler, state.candidates, state.error = None, None, message
            self._set_status(state, "오류: " + message, message, error=True)

    def _set_status(self, state: FileState, text: str, tip: str = "", error: bool = False) -> None:
        state.item.setText(2, text)
        state.item.setToolTip(2, tip or text)
        state.item.setData(2, Qt.ItemDataRole.ForegroundRole, QColor("#b00020") if error else None)

    # ------------------------------------------------------------ 검토 목록
    def _scanned(self) -> list[FileState]:
        return [s for s in self.files.values() if s.candidates is not None]

    def _rebuild(self) -> None:
        """파일별 검사 결과와 직접 추가한 이름으로 목록을 다시 만든다."""
        scanned = self._scanned()
        files_by_key: dict[tuple[str, str], list[str]] = {}
        for state in scanned:
            for c in state.candidates:
                files_by_key.setdefault((c.kind, c.value), []).append(state.name)
        never = {"".join(n.split()) for n in self.settings.never_names}
        rows = [
            Row(c, files_by_key.get((c.kind, c.value), []))
            for c in merge_candidates([s.candidates for s in scanned])
            if not (c.kind == "name" and c.value in never)
        ]
        present = {r.key for r in rows}
        for name in self.manual_names:
            if scanned and ("name", name) not in present and name not in never:
                rows.insert(0, self._manual_row(name, scanned))
        for r in rows:
            r.candidate.replacement = mask(r.candidate.kind, r.candidate.value, self.settings)
        self.model.set_rows(rows)
        self._update_notice()
        self._update_state()

    def _manual_row(self, name: str, scanned: list[FileState]) -> Row:
        cand = Candidate(kind="name", value=name, confidence="high", reason="직접 추가", checked=True)
        files = []
        for state in scanned:
            units = state.handler.extract()  # 읽어 둔 결과를 돌려받는다
            replacer = Replacer(self.settings, [cand], units)
            found = 0
            for unit in units:
                spans = replacer.spans(unit)
                found += len(spans)
                for span in spans[: 3 - len(cand.samples)]:
                    text = unit.text[max(0, span.start - 15): span.end + 15]
                    cand.samples.append(" ".join(text.split()))
            if found:
                cand.count += found
                files.append(state.name)
        return Row(cand, files)

    def check_visible(self, checked: bool) -> None:
        self.model.set_checked(self.proxy.visible_source_rows(), checked)

    def _selected_source_rows(self) -> list[int]:
        return [self.proxy.mapToSource(i).row() for i in self.table.selectionModel().selectedRows()]

    def toggle_selected(self) -> None:
        rows = self._selected_source_rows()
        if rows and not self.busy:
            self.model.set_checked(rows, not all(self.model.rows[i].checked for i in rows))

    def ask_name(self) -> None:
        name, ok = QInputDialog.getText(
            self, "이름 직접 추가", "가릴 이름을 입력하세요. 모든 파일에서 바꿉니다.\n여러 명은 쉼표(,)로 나눠 주세요."
        )
        if ok:
            self.add_names(name)

    def add_names(self, text: str) -> None:
        too_short = []
        for part in text.split(","):
            name = "".join(part.split())
            if not name:
                continue
            if len(name) < 2:
                too_short.append(name)
                continue
            if name in {"".join(n.split()) for n in self.settings.never_names}:
                self.settings.never_names = [
                    n for n in self.settings.never_names if "".join(n.split()) != name
                ]
                self.persist_settings()
            if name not in self.manual_names:
                self.manual_names.append(name)
            self.model.user_checks["name", name] = True
        self._rebuild()
        if too_short:
            self.notify("이름 직접 추가", "한 글자는 다른 낱말까지 바뀔 수 있어 추가하지 않았습니다.")
        else:
            missing = [r.candidate.value for r in self.model.rows
                       if r.candidate.reason == "직접 추가" and not r.candidate.count]
            if missing:
                self.status_label.setText("문서에서 찾지 못한 이름: " + ", ".join(missing))

    def exclude_names(self, names: list[str]) -> None:
        """'항상 제외' 목록에 넣고 검토 목록에서 뺀다."""
        self.settings.never_names = list(dict.fromkeys([*self.settings.never_names, *names]))
        self.manual_names = [n for n in self.manual_names if n not in names]
        for name in names:
            self.model.user_checks.pop(("name", name), None)
        self.persist_settings()
        self._rebuild()

    def _context_menu(self, pos) -> None:
        if self.busy:
            return
        index = self.table.indexAt(pos)
        if index.isValid() and not self.table.selectionModel().isRowSelected(index.row()):
            self.table.selectRow(index.row())
        rows = self._selected_source_rows()
        if not rows:
            return
        menu = QMenu(self)
        menu.addAction("선택", lambda: self.model.set_checked(rows, True))
        menu.addAction("선택 해제", lambda: self.model.set_checked(rows, False))
        names = [self.model.rows[i].candidate.value for i in rows if self.model.rows[i].candidate.kind == "name"]
        if names:
            menu.addSeparator()
            menu.addAction("항상 제외 목록에 추가", lambda: self.exclude_names(names))
        menu.popup(self.table.viewport().mapToGlobal(pos))

    def _update_counts(self) -> None:
        for i, (title, kinds) in enumerate(TABS):
            n = sum(1 for r in self.model.rows if kinds is None or r.candidate.kind in kinds)
            self.tab_bar.setTabText(i, f"{title} {n}" if n else title)
        if self.model.rows:
            checked = sum(r.checked for r in self.model.rows)
            text = f"  찾은 항목 {len(self.model.rows)}개 중 {checked}개 선택 — 체크한 것만 바꿉니다. 흐린 줄은 확인이 필요합니다."
        elif self._scanned():
            text = "  바꿀 개인정보를 찾지 못했습니다. 필요하면 [이름 직접 추가]를 쓰세요."
        else:
            text = "  파일을 넣고 [검사]를 누르세요."
        self.count_label.setText(text)

    def _update_notice(self) -> None:
        lines = []
        warnings = [f"{s.name}: {w}" for s in self._scanned() for w in s.warnings]
        if warnings:
            lines.append(warnings[0])
            if len(warnings) > 1:
                lines[0] += f"  (주의사항 {len(warnings) - 1}건 더 — 여기에 마우스를 올려 보세요)"
        if any(uses_ocr(s.warnings) for s in self._scanned()):
            lines.append("스캔 문서가 있습니다. 결과 파일은 반드시 눈으로 확인하세요. 손글씨·서명·도장은 가려지지 않습니다.")
        self.notice_label.setText("\n".join(lines))
        self.notice_label.setToolTip("\n".join(warnings))
        self.notice_label.setVisible(bool(lines))

    # ----------------------------------------------------------------- 치환
    def choose_output_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "저장할 폴더", self.settings.output_dir or self._last_dir)
        if folder:
            self.set_output_dir(os.path.normpath(folder))

    def set_output_dir(self, folder: str) -> None:
        self.folder_edit.setText(folder)
        (self.other_folder if folder else self.same_folder).setChecked(True)
        self._update_state()

    def start_apply(self) -> None:
        if self.busy:
            return
        ready = self._scanned()
        if not ready or self._pending():
            self.notify("치환 실행", "먼저 [검사]를 눌러 주세요.")
            return
        folder = ""
        if self.other_folder.isChecked():
            folder = self.folder_edit.text().strip()
            if not folder:
                self.notify("저장 위치", "저장할 폴더를 [찾아보기]로 골라 주세요.")
                return
        approved = [replace(c) for c in self.model.approved()]
        if not approved and not self.confirm(
            "선택한 항목이 없습니다",
            "체크한 항목이 하나도 없어 내용이 바뀌지 않은 파일이 만들어집니다.\n그래도 계속할까요?",
        ):
            return
        if folder != self.settings.output_dir:
            self.settings.output_dir = folder
            self.persist_settings()

        self.apply_results = []
        self.skipped = [(s.path, s.error) for s in self.files.values() if s.error]
        jobs = [ApplyJob(s.path, s.handler, s.stamp) for s in ready]
        for s in ready:
            self._set_status(s, "대기")
        worker = ApplyWorker(jobs, self.settings, approved, self)
        worker.file_started.connect(self._on_apply_started)
        worker.file_done.connect(self._on_applied)
        self._start(worker, "새 파일을 만들고 있습니다…")

    def _on_apply_started(self, path: str) -> None:
        state = self.files.get(os.path.normcase(path))
        if state:
            self._set_status(state, "치환 중")

    def _on_applied(self, result: ApplyResult) -> None:
        self.apply_results.append(result)
        state = self.files.get(os.path.normcase(result.path))
        if not state:
            return
        if result.error:
            self._set_status(state, "오류: " + result.error, result.error, error=True)
        else:
            self._set_status(state, f"완료({sum(result.replaced.values())}건 바꿈)",
                             "\n".join([result.out_path, *result.warnings]))

    def show_result(self) -> None:
        if not self.apply_results and not self.skipped:
            return
        cancelled = any(r.cancelled for r in self.apply_results)
        results = [r for r in self.apply_results if not r.cancelled]
        skipped = self.skipped + [(r.path, "취소해서 만들지 않았습니다.") for r in self.apply_results if r.cancelled]
        folder = next((os.path.dirname(r.out_path) for r in results if r.out_path), "")
        self.result_dialog = ResultDialog("치환 결과", summary_html(results, skipped, cancelled), folder, self)
        self.result_dialog.open()

    # ------------------------------------------------------------- 작업 공통
    def _start(self, worker, message: str) -> None:
        self.worker = worker
        worker.progress.connect(self._on_progress)
        worker.finished.connect(self._on_finished)
        self.progress_bar.setValue(0)
        self.status_label.setText(message)
        self._update_state()
        worker.start()

    def _on_progress(self, message: str, fraction: float) -> None:
        self.progress_bar.setValue(int(fraction * 1000))
        if not (self.worker and self.worker._cancel):
            self.status_label.setText(message)

    def cancel_work(self) -> None:
        if self.worker:
            self.worker.cancel()
            self.cancel_button.setEnabled(False)
            self.status_label.setText("취소하는 중입니다… 지금 하던 부분이 끝나면 멈춥니다.")

    def _on_finished(self) -> None:
        worker, self.worker = self.worker, None
        if worker is None:
            return
        worker.wait()
        worker.deleteLater()
        if self._close_requested:
            self.close()
            return
        if isinstance(worker, ScanWorker):
            for state in self.files.values():
                if state.candidates is None and not state.error:
                    self._set_status(state, "대기")
            self._rebuild()
            failed = sum(bool(s.error) for s in self.files.values())
            if worker.cancelled:
                self.status_label.setText("검사를 취소했습니다. 다시 [검사]를 눌러 주세요.")
            elif failed:
                self.status_label.setText(f"검사를 마쳤습니다. {failed}개 파일은 오류로 빠졌습니다(① 목록 확인).")
            else:
                self.status_label.setText("검사를 마쳤습니다. ② 목록을 확인한 뒤 [치환 실행]을 누르세요.")
        else:
            done = {os.path.normcase(r.path) for r in self.apply_results}
            for job in worker.jobs:
                if os.path.normcase(job.path) not in done:
                    self.apply_results.append(ApplyResult(job.path, cancelled=True))
                    state = self.files.get(os.path.normcase(job.path))
                    if state:
                        self._set_status(state, "취소됨")
            self.status_label.setText("치환을 취소했습니다." if worker.cancelled else "치환을 마쳤습니다.")
            self._update_state()
            self.show_result()

    def _pending(self) -> bool:
        """검사하지 않은 파일이 남았는지(오류 난 파일은 제외)."""
        return any(s.candidates is None and not s.error for s in self.files.values())

    def _update_state(self) -> None:
        busy = self.busy
        has_files = bool(self.files)
        scanned = bool(self._scanned())
        for w in (self.add_button, self.folder_button, self.settings_button):
            w.setEnabled(not busy)
        self.clear_button.setEnabled(not busy and has_files)
        self.scan_button.setEnabled(not busy and has_files)
        for w in (self.table, self.check_all_button, self.uncheck_all_button):
            w.setEnabled(not busy and bool(self.model.rows))
        self.add_name_button.setEnabled(not busy and scanned)
        self.same_folder.setEnabled(not busy)
        self.other_folder.setEnabled(not busy)
        self.browse_button.setEnabled(not busy)
        self.folder_edit.setEnabled(not busy and self.other_folder.isChecked())
        pending = self._pending()
        self.apply_button.setEnabled(not busy and scanned and not pending)
        self.apply_button.setToolTip("먼저 [검사]를 눌러 주세요." if pending or not scanned else "")
        self.last_result_button.setVisible(bool(self.apply_results or self.skipped) and not busy)
        self.progress_bar.setVisible(busy)
        self.cancel_button.setVisible(busy)
        self.cancel_button.setEnabled(busy)
        self.drop_hint.setVisible(not has_files)
        self._update_counts()
        if scanned and pending and not busy:
            self.count_label.setText("  새로 넣은 파일이 있습니다. [검사]를 다시 눌러 주세요.")

    # ----------------------------------------------------------------- 설정
    def open_settings(self) -> None:
        if self.busy:
            return
        self.settings_dialog = SettingsDialog(self.settings, self)
        self.settings_dialog.accepted.connect(
            lambda: self.apply_settings(self.settings_dialog.result_settings())
        )
        self.settings_dialog.open()

    def persist_settings(self) -> None:
        try:
            self._save_settings(self.settings)
        except OSError:
            self.status_label.setText("설정 파일을 저장하지 못했습니다. 이번 실행에만 적용됩니다.")

    def apply_settings(self, new: Settings) -> None:
        old = self.settings
        self.settings = new.copy()
        self.persist_settings()
        self.model.refresh_replacements(self.settings)
        self.set_output_dir(self.settings.output_dir)

        def changed(keys) -> bool:
            return any(getattr(old, k) != getattr(new, k) for k in keys)

        reread = changed(_READ_KEYS)
        if not (reread or changed(_DETECTION_KEYS)):
            return
        if not any(s.candidates is not None or s.error for s in self.files.values()):
            return
        if reread:
            for state in self.files.values():
                state.handler = None
        # 창을 닫는 처리와 겹치지 않도록 다음 차례에 다시 검사
        QTimer.singleShot(0, self.start_scan)

    def open_help(self) -> None:
        html = (
            "<h3>사용 방법</h3><ol>"
            "<li>파일이나 폴더를 창에 끌어다 놓거나 [파일 추가]를 누릅니다.</li>"
            "<li>[검사]를 누르고, 찾은 목록에서 바꿀 것만 체크합니다. 빠진 이름은 [이름 직접 추가]로 넣습니다.</li>"
            "<li>[치환 실행]을 누르면 원본 옆(또는 지정 폴더)에 새 파일이 생깁니다.</li></ol>"
            "<p>바꾸는 방식(홍OO, 홍O동 등)은 [설정]에서 고릅니다.</p>"
            "<h3>주의할 점</h3>" + limits_html() +
            "<p>지원 형식: " + ", ".join(e[1:] for e in SUPPORTED_EXTENSIONS) + "</p>"
        )
        self.help_dialog = ResultDialog("도움말", html, parent=self)
        self.help_dialog.open()

    def closeEvent(self, event) -> None:
        if self.busy:
            if not self._close_requested and not self.confirm(
                "작업 중입니다", "작업을 멈추고 프로그램을 닫을까요?"
            ):
                event.ignore()
                return
            if self.busy:  # 확인 창이 떠 있는 동안 끝났을 수 있다
                self._close_requested = True
                self.cancel_work()
                event.ignore()
                return
        event.accept()
