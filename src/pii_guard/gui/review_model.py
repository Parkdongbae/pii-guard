"""검토 목록(검사 결과) 모델."""
from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QBrush, QColor

from pii_guard.core.masking import mask
from pii_guard.core.settings import Settings
from pii_guard.core.types import KIND_LABELS, Candidate

COLUMNS = ("선택", "종류", "찾은 값", "바뀔 값", "횟수", "근거", "문맥 예시", "파일")
COL_CHECK, COL_KIND, COL_VALUE, COL_NEW, COL_COUNT, COL_REASON, COL_SAMPLE, COL_FILES = range(8)

# (탭 이름, 해당 종류들). None 은 전체.
TABS = (
    ("전체", None),
    ("이름", ("name",)),
    ("전화", ("phone",)),
    ("학번", ("student_id", "student_no")),
    ("주민번호", ("rrn",)),
    ("이메일", ("email",)),
    ("기타", ("custom",)),
)

SORT_ROLE = Qt.ItemDataRole.UserRole + 1


@dataclass
class Row:
    candidate: Candidate
    files: list[str] = field(default_factory=list)
    checked: bool = True

    @property
    def key(self) -> tuple[str, str]:
        return self.candidate.kind, self.candidate.value


class ReviewModel(QAbstractTableModel):
    checks_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[Row] = []
        self.user_checks: dict[tuple[str, str], bool] = {}  # 사용자가 직접 바꾼 선택

    def set_rows(self, rows: list[Row]) -> None:
        self.beginResetModel()
        for r in rows:
            r.checked = self.user_checks.get(r.key, r.candidate.checked)
        self.rows = rows
        self.endResetModel()
        self.checks_changed.emit()

    def refresh_replacements(self, settings: Settings) -> None:
        for r in self.rows:
            r.candidate.replacement = mask(r.candidate.kind, r.candidate.value, settings)
        if self.rows:
            self.dataChanged.emit(
                self.index(0, COL_NEW), self.index(len(self.rows) - 1, COL_NEW)
            )

    def approved(self) -> list[Candidate]:
        """체크한 후보만. Replacer 는 받은 것을 모두 치환한다."""
        return [r.candidate for r in self.rows if r.checked]

    def set_checked(self, row_numbers, checked: bool) -> None:
        changed = False
        for i in row_numbers:
            r = self.rows[i]
            self.user_checks[r.key] = checked
            if r.checked != checked:
                r.checked = checked
                changed = True
                self.dataChanged.emit(self.index(i, 0), self.index(i, len(COLUMNS) - 1))
        if changed:
            self.checks_changed.emit()

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section]
        return None

    def flags(self, index):
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == COL_CHECK:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        r = self.rows[index.row()]
        c = r.candidate
        col = index.column()
        if role == Qt.ItemDataRole.CheckStateRole and col == COL_CHECK:
            return Qt.CheckState.Checked if r.checked else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.DisplayRole:
            return self._text(r, col)
        if role == SORT_ROLE:
            if col == COL_CHECK:
                return int(r.checked)
            if col == COL_COUNT:
                return c.count
            return self._text(r, col)
        if role == Qt.ItemDataRole.ForegroundRole and c.confidence == "low":
            return QBrush(QColor("#8a8a8a"))
        if role == Qt.ItemDataRole.ToolTipRole:
            lines = []
            if c.confidence == "low":
                lines.append("확실하지 않은 항목입니다. 가려야 하면 직접 체크하세요.")
            if col == COL_FILES:
                lines += r.files
            elif col == COL_SAMPLE or col == COL_VALUE:
                lines += c.samples
                if c.locations:
                    lines.append("위치: " + ", ".join(c.locations))
            elif col == COL_REASON:
                lines.append(c.reason)
            return "\n".join(lines) or None
        if role == Qt.ItemDataRole.TextAlignmentRole and col == COL_COUNT:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None

    @staticmethod
    def _text(r: Row, col: int) -> str:
        c = r.candidate
        if col == COL_KIND:
            return KIND_LABELS.get(c.kind, c.kind)
        if col == COL_VALUE:
            return c.value
        if col == COL_NEW:
            return c.replacement
        if col == COL_COUNT:
            return str(c.count)
        if col == COL_REASON:
            return c.reason
        if col == COL_SAMPLE:
            return " / ".join(c.samples).replace("\n", " ")
        if col == COL_FILES:
            if len(r.files) > 1:
                return f"{r.files[0]} 외 {len(r.files) - 1}개"
            return r.files[0] if r.files else ""
        return ""

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.CheckStateRole or index.column() != COL_CHECK:
            return False
        self.set_checked([index.row()], Qt.CheckState(value) == Qt.CheckState.Checked)
        return True


class KindFilter(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.kinds: tuple[str, ...] | None = None
        self.setSortRole(SORT_ROLE)

    def set_kinds(self, kinds: tuple[str, ...] | None) -> None:
        self.beginFilterChange()
        self.kinds = kinds
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def filterAcceptsRow(self, source_row, source_parent) -> bool:
        return self.kinds is None or self.sourceModel().rows[source_row].candidate.kind in self.kinds

    def visible_source_rows(self) -> list[int]:
        return [self.mapToSource(self.index(i, 0)).row() for i in range(self.rowCount())]
