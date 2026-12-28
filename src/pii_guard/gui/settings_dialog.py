"""설정 대화상자 (설계 4.6, 6)."""
from __future__ import annotations

import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from pii_guard.core.masking import mask
from pii_guard.core.settings import Settings

# 설정 항목 -> (종류, 예시 값들, [(값, 설명)])
_MODES = {
    "name_mode": ("name", ("홍길동", "남궁민수"), (("first", "성만 남기기"), ("middle", "처음과 끝 남기기"), ("all", "모두 가리기"))),
    "phone_mode": ("phone", ("010-1234-5678",), (("zero", "뒤를 0으로 바꾸기"), ("mid", "가운데 가리기"), ("last", "끝자리 가리기"), ("both", "가운데와 끝 가리기"))),
    "student_id_mode": ("student_id", ("30101",), (("number_only", "번호만 남기기"), ("mask_prefix", "학년·반 가리기"), ("all", "모두 가리기"))),
    "rrn_mode": ("rrn", ("900101-1234567",), (("back6", "뒤 6자리 가리기"), ("back7", "뒤 7자리 가리기"), ("all", "모두 가리기"))),
    "email_mode": ("email", ("abc@korea.kr",), (("partial", "첫 글자만 남기기"), ("local", "@ 앞 모두 가리기"), ("all", "모두 가리기"))),
}

_MASK_CHARS = {
    "name_mask_char": ("O", "○", "*", "●", "×"),
    "phone_mask_char": ("*", "●", "×", "X", "○"),
    "student_id_mask_char": ("*", "●", "×", "X", "○"),
    "rrn_mask_char": ("*", "●", "×", "X", "○"),
    "email_mask_char": ("*", "●", "×", "X", "○"),
}


def split_list(text: str) -> list[str]:
    return list(dict.fromkeys(p.strip() for p in re.split(r"[,\n]", text) if p.strip()))


class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("설정")
        self._base = settings.copy()
        self.checks: dict[str, QCheckBox] = {}
        self.radios: dict[str, dict[str, QRadioButton]] = {}
        self.examples: dict[str, dict[str, QLabel]] = {}
        self.chars: dict[str, QComboBox] = {}

        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs)
        self._name_tab()
        self._phone_tab()
        self._student_tab()
        self._rrn_email_tab()
        self._custom_tab()
        self._lists_tab()
        self._etc_tab()

        buttons = QDialogButtonBox()
        buttons.addButton("저장", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("취소", QDialogButtonBox.ButtonRole.RejectRole)
        reset = buttons.addButton("처음 설정으로", QDialogButtonBox.ButtonRole.ResetRole)
        reset.clicked.connect(lambda: self.load(Settings()))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self.load(self._base)
        self.resize(640, 600)

    # --- 화면 구성 -----------------------------------------------------------
    def _tab(self, title: str) -> QVBoxLayout:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.tabs.addTab(page, title)
        return layout

    def _check(self, layout, key: str, text: str) -> QCheckBox:
        box = QCheckBox(text)
        self.checks[key] = box
        layout.addWidget(box)
        return box

    def _mode_group(self, layout, key: str, title: str) -> None:
        _, _, options = _MODES[key]
        group = QGroupBox(title)
        grid = QGridLayout(group)
        grid.setColumnStretch(1, 1)
        buttons = QButtonGroup(group)
        self.radios[key], self.examples[key] = {}, {}
        for row, (value, label) in enumerate(options):
            radio = QRadioButton(label)
            buttons.addButton(radio)
            example = QLabel()
            example.setTextFormat(Qt.TextFormat.PlainText)
            grid.addWidget(radio, row, 0)
            grid.addWidget(example, row, 1)
            self.radios[key][value] = radio
            self.examples[key][value] = example
        layout.addWidget(group)

    def _char_row(self, layout, key: str) -> None:
        row = QHBoxLayout()
        row.addWidget(QLabel("가릴 때 쓰는 글자"))
        combo = QComboBox()
        combo.setEditable(True)
        combo.addItems(_MASK_CHARS[key])
        combo.lineEdit().setMaxLength(1)
        combo.setFixedWidth(80)
        combo.currentTextChanged.connect(self.update_examples)
        self.chars[key] = combo
        row.addWidget(combo)
        row.addStretch()
        layout.addLayout(row)

    def _name_tab(self) -> None:
        t = self._tab("이름")
        self._check(t, "enable_name", "이름 찾기")
        self._mode_group(t, "name_mode", "바꾸는 방법")
        self._char_row(t, "name_mask_char")
        self._check(t, "name_low_confidence", "성씨로만 짐작한 이름도 목록에 보이기 (흐리게 표시, 처음에는 체크 해제)")
        form = QFormLayout()
        self.min_len = QSpinBox()
        self.min_len.setRange(2, 4)
        self.max_len = QSpinBox()
        self.max_len.setRange(2, 4)
        form.addRow("이름 최소 글자 수", self.min_len)
        form.addRow("이름 최대 글자 수", self.max_len)
        t.addLayout(form)
        t.addStretch()

    def _phone_tab(self) -> None:
        t = self._tab("전화번호")
        self._check(t, "enable_phone", "전화번호 찾기")
        self._mode_group(t, "phone_mode", "바꾸는 방법")
        self._char_row(t, "phone_mask_char")
        self._check(t, "phone_include_landline", "일반 전화(02-, 031- 등)도 찾기")
        t.addStretch()

    def _student_tab(self) -> None:
        t = self._tab("학번")
        self._check(t, "enable_student_id", "학번 찾기")
        self._mode_group(t, "student_id_mode", "바꾸는 방법")
        self._char_row(t, "student_id_mask_char")
        self._check(t, "student_id_anywhere", "'학번' 표시가 없는 숫자도 후보로 보이기 (처음에는 체크 해제)")
        row = QHBoxLayout()
        row.addWidget(QLabel("학번 자릿수"))
        self.digits_min = QSpinBox()
        self.digits_min.setRange(3, 6)
        self.digits_max = QSpinBox()
        self.digits_max.setRange(3, 6)
        row.addWidget(self.digits_min)
        row.addWidget(QLabel("~"))
        row.addWidget(self.digits_max)
        row.addStretch()
        t.addLayout(row)
        self._check(t, "enable_student_no", "학생개인번호(연도+6자리) 찾기 — 모두 가림")
        t.addStretch()

    def _rrn_email_tab(self) -> None:
        t = self._tab("주민번호·이메일")
        self._check(t, "enable_rrn", "주민등록번호(외국인등록번호) 찾기")
        self._mode_group(t, "rrn_mode", "주민등록번호 바꾸는 방법")
        self._char_row(t, "rrn_mask_char")
        self._check(t, "enable_email", "이메일 주소 찾기")
        self._mode_group(t, "email_mode", "이메일 바꾸는 방법")
        self._char_row(t, "email_mask_char")
        t.addStretch()

    def _custom_tab(self) -> None:
        t = self._tab("직접 만든 규칙")
        self._check(t, "enable_custom", "직접 만든 규칙 사용하기")
        t.addWidget(QLabel("예: 찾을 내용 '행복중학교' → 바꿀 내용 '○○중학교'"))
        self.rules = QTableWidget(0, 3)
        self.rules.setHorizontalHeaderLabels(["찾을 내용", "바꿀 내용", "정규식"])
        header = self.rules.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.rules.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        t.addWidget(self.rules)
        row = QHBoxLayout()
        add = QPushButton("규칙 추가")
        add.clicked.connect(lambda: self.add_rule())
        remove = QPushButton("선택한 규칙 삭제")
        remove.clicked.connect(self._remove_rules)
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch()
        t.addLayout(row)

    def _lists_tab(self) -> None:
        t = self._tab("이름 목록")
        self.always = QPlainTextEdit()
        self.never = QPlainTextEdit()
        self.labels = QPlainTextEdit()
        for text, edit in (
            ("항상 가릴 이름 (한 줄에 하나)", self.always),
            ("항상 제외할 말 — 이름이 아닌데 이름으로 잡히는 것 (한 줄에 하나)", self.never),
            ("이름 앞에 붙는 제목 추가 — 예: 상담교사, 인솔자 (한 줄에 하나)", self.labels),
        ):
            t.addWidget(QLabel(text))
            t.addWidget(edit)

    def _etc_tab(self) -> None:
        t = self._tab("저장·기타")
        form = QFormLayout()
        self.suffix = QLineEdit()
        form.addRow("결과 파일 이름 뒤에 붙일 말", self.suffix)
        t.addLayout(form)
        self._check(t, "clear_metadata", "문서 정보의 작성자 이름 지우기")
        self._check(t, "pdf_ocr", "스캔한 PDF 는 글자 인식(OCR)으로 읽기")
        row = QHBoxLayout()
        row.addWidget(QLabel("글자 인식 선명도"))
        self.dpi = QComboBox()
        self.dpi.setEditable(False)
        row.addWidget(self.dpi)
        row.addStretch()
        t.addLayout(row)
        note = QLabel("결과 파일은 항상 새로 만들며, 원본 파일은 바꾸지 않습니다.")
        note.setWordWrap(True)
        t.addWidget(note)
        t.addStretch()

    # --- 규칙 표 -------------------------------------------------------------
    def add_rule(self, pattern: str = "", replacement: str = "", is_regex: bool = False) -> None:
        row = self.rules.rowCount()
        self.rules.insertRow(row)
        self.rules.setItem(row, 0, QTableWidgetItem(pattern))
        self.rules.setItem(row, 1, QTableWidgetItem(replacement))
        item = QTableWidgetItem()
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
        item.setCheckState(Qt.CheckState.Checked if is_regex else Qt.CheckState.Unchecked)
        self.rules.setItem(row, 2, item)

    def _remove_rules(self) -> None:
        for row in sorted({i.row() for i in self.rules.selectedIndexes()}, reverse=True):
            self.rules.removeRow(row)

    def _rule_list(self) -> list[dict]:
        out = []
        for row in range(self.rules.rowCount()):
            pattern = self.rules.item(row, 0).text()
            if pattern:
                out.append(
                    {
                        "pattern": pattern,
                        "is_regex": self.rules.item(row, 2).checkState() == Qt.CheckState.Checked,
                        "replacement": self.rules.item(row, 1).text(),
                    }
                )
        return out

    # --- 값 넣고 빼기 ---------------------------------------------------------
    def load(self, s: Settings) -> None:
        for key, box in self.checks.items():
            box.setChecked(getattr(s, key))
        for key, radios in self.radios.items():
            radios[getattr(s, key)].setChecked(True)
        for key, combo in self.chars.items():
            combo.setCurrentText(getattr(s, key))
        self.min_len.setValue(s.name_min_len)
        self.max_len.setValue(s.name_max_len)
        lo, hi = s.student_id_range
        self.digits_min.setValue(lo)
        self.digits_max.setValue(hi)
        self.rules.setRowCount(0)
        for r in s.custom_rules:
            self.add_rule(str(r.get("pattern", "")), str(r.get("replacement", "")), bool(r.get("is_regex")))
        self.always.setPlainText("\n".join(s.always_names))
        self.never.setPlainText("\n".join(s.never_names))
        self.labels.setPlainText("\n".join(s.extra_name_labels))
        self.suffix.setText(s.output_suffix)
        self.dpi.clear()
        choices = {150: "보통 (빠름)", 200: "선명 (권장)", 300: "아주 선명 (느림)"}
        choices.setdefault(s.pdf_ocr_dpi, f"{s.pdf_ocr_dpi} dpi")
        for value in sorted(choices):
            self.dpi.addItem(choices[value], value)
        self.dpi.setCurrentIndex(self.dpi.findData(s.pdf_ocr_dpi))
        self.update_examples()

    def result_settings(self) -> Settings:
        s = self._base.copy()
        for key, box in self.checks.items():
            setattr(s, key, box.isChecked())
        for key, radios in self.radios.items():
            setattr(s, key, next(v for v, r in radios.items() if r.isChecked()))
        for key, combo in self.chars.items():
            setattr(s, key, combo.currentText().strip() or getattr(Settings(), key))
        s.name_min_len, s.name_max_len = sorted((self.min_len.value(), self.max_len.value()))
        s.student_id_digits = sorted((self.digits_min.value(), self.digits_max.value()))
        s.custom_rules = self._rule_list()
        s.always_names = split_list(self.always.toPlainText())
        s.never_names = split_list(self.never.toPlainText())
        s.extra_name_labels = split_list(self.labels.toPlainText())
        s.output_suffix = re.sub(r'[\\/:*?"<>|]', "", self.suffix.text()).rstrip(" .") or Settings().output_suffix
        s.pdf_ocr_dpi = self.dpi.currentData()
        return s

    def update_examples(self, *_) -> None:
        probe = Settings()
        for key, combo in self.chars.items():
            setattr(probe, key, combo.currentText().strip() or getattr(Settings(), key))
        for key, labels in self.examples.items():
            kind, samples, _options = _MODES[key]
            for value, label in labels.items():
                setattr(probe, key, value)
                label.setText("     ".join(f"{x} → {mask(kind, x, probe)}" for x in samples))

    def invalid_rule(self) -> str | None:
        for r in self._rule_list():
            if r["is_regex"]:
                try:
                    re.compile(r["pattern"])
                except re.error:
                    return r["pattern"]
        return None

    def accept(self) -> None:
        bad = self.invalid_rule()
        if bad is not None:
            QMessageBox(
                QMessageBox.Icon.Warning,
                "규칙 확인",
                f"정규식 규칙이 올바르지 않습니다.\n{bad}\n\n고치거나 '정규식' 체크를 풀어 주세요.",
                QMessageBox.StandardButton.Ok,
                self,
            ).open()
            return
        super().accept()
