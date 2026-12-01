# -*- coding: utf-8 -*-
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QFont
from qgis.PyQt.QtWidgets import (
    QDialog, QDialogButtonBox, QLabel, QListWidget, QListWidgetItem, QVBoxLayout,
)

from .overpass_client import get_feature_display_name
from .ui_common import esc


class FeatureSelectorDialog(QDialog):
    """Non-modal dialog to pick one feature from multiple OSM results.

    Emits ``preview_changed(feature_or_None)`` whenever the highlighted row
    changes; the plugin owns all canvas rubber bands. ``chosen(feature)`` is
    emitted on OK / double-click; ``rejected`` on Cancel / Esc / close.
    """

    preview_changed = pyqtSignal(object)  # feature dict, or None to clear
    chosen = pyqtSignal(object)

    def __init__(self, features, click_number=1, radius_m=None, parent=None):
        super().__init__(parent)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.features = features
        self._setup_ui(click_number, radius_m)

    def _setup_ui(self, click_number, radius_m):
        self.setWindowTitle("Select OSM Feature")
        self.setMinimumWidth(480)
        self.setMinimumHeight(320)
        layout = QVBoxLayout(self)

        radius_txt = f" within {radius_m:.0f} m" if radius_m else ""
        info_label = QLabel(
            f"Found <b>{len(self.features)}</b> features{radius_txt} for "
            f"<b>Feature {click_number}</b> (most specific first).<br>"
            "Select one (double-click or OK). Clicking the map again starts a new search."
        )
        info_label.setWordWrap(True)
        layout.addWidget(info_label)

        self.list_widget = QListWidget()
        self.list_widget.setAlternatingRowColors(True)
        font = QFont()
        font.setPointSize(10)
        self.list_widget.setFont(font)

        for i, feature in enumerate(self.features):
            item = QListWidgetItem(get_feature_display_name(feature))
            item.setData(Qt.ItemDataRole.UserRole, i)
            tags = feature.get("tags", {})
            lines = [f"{esc(k)}: {esc(v)}" for k, v in list(tags.items())[:10]]
            if len(tags) > 10:
                lines.append(f"… (+{len(tags) - 10} more)")
            item.setToolTip("<br>".join(lines))
            self.list_widget.addItem(item)
        layout.addWidget(self.list_widget)

        self.list_widget.currentRowChanged.connect(self._on_row_changed)
        self.list_widget.itemDoubleClicked.connect(self._accept_selection)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept_selection)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def showEvent(self, event):
        super().showEvent(event)
        if self.list_widget.currentRow() < 0 and self.features:
            self.list_widget.setCurrentRow(0)  # triggers the first preview

    def _on_row_changed(self, row):
        self.preview_changed.emit(self.features[row] if 0 <= row < len(self.features) else None)

    def _accept_selection(self, *_):
        current = self.list_widget.currentItem()
        if current is None:
            return
        feature = self.features[current.data(Qt.ItemDataRole.UserRole)]
        self.accept()  # hides the dialog first, then the plugin handles the choice
        self.chosen.emit(feature)
