# -*- coding: utf-8 -*-
"""Shared UI pieces: colours, legend swatches and the filterable tag table."""
import html

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QBrush, QColor, QFont, QGuiApplication
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QCheckBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from .compare import to_delimited

# Header background colours per feature slot (cycles if N > len)
FEATURE_HEADER_COLORS = [
    "#FFCDD2",  # F1 – pink
    "#BBDEFB",  # F2 – blue
    "#C8E6C9",  # F3 – light green
    "#D7CCC8",  # F4 – light brown (was light yellow: too close to "different")
    "#E1BEE7",  # F5 – lavender
    "#FFE0B2",  # F6 – orange
]

# Rubber-band stroke colours, matching the header colours above
RUBBER_BAND_COLORS = ["#C62828", "#1565C0", "#2E7D32", "#5D4037", "#6A1B9A", "#E65100"]

HEX_MATCH = "#A8D5A2"    # green  – identical
HEX_DIFF = "#FFE082"     # yellow – values differ
HEX_MISSING = "#F0F0F0"  # gray   – key absent
HEX_ADDED = "#FFCDD2"    # pink   – added in newer version
HEX_REMOVED = "#BBDEFB"  # blue   – removed in newer version

_ROLE_DIFF = Qt.ItemDataRole.UserRole + 1


def esc(text):
    """HTML-escape any user/OSM-provided text placed in rich-text widgets."""
    return html.escape("" if text is None else str(text))


def header_color(i):
    return FEATURE_HEADER_COLORS[i % len(FEATURE_HEADER_COLORS)]


def band_color(i):
    return QColor(RUBBER_BAND_COLORS[i % len(RUBBER_BAND_COLORS)])


def swatch_label(color_hex, text):
    """Return a legend item layout: colour swatch + text label."""
    row = QHBoxLayout()
    row.setSpacing(4)
    swatch = QFrame()
    swatch.setFixedSize(18, 18)
    swatch.setStyleSheet(
        f"background-color:{color_hex}; border:1px solid #999; border-radius:2px;"
    )
    lbl = QLabel(text)
    lbl.setFont(QFont("Arial", 9))
    row.addWidget(swatch)
    row.addWidget(lbl)
    row.addSpacing(10)
    return row


class TagTable(QWidget):
    """Tag table with a toolbar: key search, "differences only", copy, CSV export.

    ``set_rows(headers, rows)`` where every row is::

        {"key": str, "values": [str|None], "colors": [hex for key + each value],
         "is_difference": bool}
    """

    def __init__(self, export_name="osm_comparison.csv", parent=None):
        super().__init__(parent)
        self._export_name = export_name
        self._headers = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter keys / values…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        self.diff_only = QCheckBox("Show differences only")
        self.diff_only.toggled.connect(self._apply_filter)
        btn_copy = QPushButton("Copy")
        btn_copy.setToolTip("Copy the visible rows to the clipboard (tab-separated, paste into Excel)")
        btn_copy.clicked.connect(self.copy_to_clipboard)
        btn_csv = QPushButton("Export CSV…")
        btn_csv.clicked.connect(self.export_csv)
        self.count_lbl = QLabel()
        bar.addWidget(self.search, 1)
        bar.addWidget(self.diff_only)
        bar.addWidget(self.count_lbl)
        bar.addStretch()
        bar.addWidget(btn_copy)
        bar.addWidget(btn_csv)
        layout.addLayout(bar)

        self.table = QTableWidget()
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setWordWrap(True)
        self.table.horizontalHeader().setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        layout.addWidget(self.table)

    def set_rows(self, headers, rows):
        self._headers = list(headers)
        t = self.table
        t.setSortingEnabled(False)  # must be off while populating (Qt moves rows)
        t.clearContents()
        t.setColumnCount(len(headers))
        t.setRowCount(len(rows))
        t.setHorizontalHeaderLabels(headers)
        hh = t.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        for c in range(1, len(headers)):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.Stretch)

        key_font = QFont()
        key_font.setBold(True)
        brushes = {}

        def brush(hex_):
            if hex_ not in brushes:
                brushes[hex_] = QBrush(QColor(hex_))
            return brushes[hex_]

        for r, row in enumerate(rows):
            key_item = QTableWidgetItem(row["key"])
            key_item.setFont(key_font)
            key_item.setBackground(brush(row["colors"][0]))
            key_item.setData(_ROLE_DIFF, bool(row["is_difference"]))
            t.setItem(r, 0, key_item)
            for c, value in enumerate(row["values"], start=1):
                item = QTableWidgetItem("" if value is None else value)
                item.setBackground(brush(row["colors"][c]))
                if value is not None and len(value) > 60:
                    item.setToolTip(value)
                t.setItem(r, c, item)

        t.resizeRowsToContents()
        t.setSortingEnabled(True)
        t.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self._apply_filter()

    # ── Filtering ────────────────────────────────────────────────────────────

    def _apply_filter(self, *_):
        needle = self.search.text().strip().lower()
        diff_only = self.diff_only.isChecked()
        t = self.table
        shown = 0
        for r in range(t.rowCount()):
            key_item = t.item(r, 0)
            if key_item is None:
                continue
            hide = diff_only and not key_item.data(_ROLE_DIFF)
            if not hide and needle:
                hide = not any(
                    t.item(r, c) is not None and needle in t.item(r, c).text().lower()
                    for c in range(t.columnCount())
                )
            t.setRowHidden(r, hide)
            shown += not hide
        self.count_lbl.setText(f"{shown} / {t.rowCount()} keys")

    # ── Export ───────────────────────────────────────────────────────────────

    def visible_rows(self):
        t = self.table
        out = []
        for r in range(t.rowCount()):
            if t.isRowHidden(r):
                continue
            out.append([
                t.item(r, c).text() if t.item(r, c) is not None else ""
                for c in range(t.columnCount())
            ])
        return out

    def _plain_headers(self):
        return [h.replace("\n", " ") for h in self._headers]

    def copy_to_clipboard(self):
        text = to_delimited(self._plain_headers(), self.visible_rows(), delimiter="\t")
        QGuiApplication.clipboard().setText(text)

    def export_csv(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Export comparison", self._export_name, "CSV files (*.csv)"
        )
        if not path:
            return
        try:
            # utf-8-sig so Excel recognises non-ASCII tag values
            with open(path, "w", encoding="utf-8-sig", newline="") as fh:
                fh.write(to_delimited(self._plain_headers(), self.visible_rows()))
        except OSError as exc:
            QMessageBox.warning(self, "Export failed", str(exc))
