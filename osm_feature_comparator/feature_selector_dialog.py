# -*- coding: utf-8 -*-
import time

from qgis.PyQt.QtCore import Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QFont
from qgis.PyQt.QtWidgets import (
    QDialog, QDialogButtonBox, QLabel, QListWidget, QListWidgetItem, QVBoxLayout,
)

from .overpass_client import feature_key, get_feature_display_name, group_features
from .ui_common import esc


class FeatureSelectorDialog(QDialog):
    """Non-modal dialog to pick one feature from the OSM results of a click.

    The list can grow while it is open (:meth:`set_features`): nearby features
    from the fast OSM API arrive first, enclosing areas from Overpass later.

    Signals: ``preview_changed(feature_or_None)`` when the highlighted row
    changes (the plugin owns the rubber bands), ``chosen(feature)`` on OK /
    double-click, ``rejected`` on Cancel / Esc / close.
    """

    preview_changed = pyqtSignal(object)  # feature dict, or None to clear
    chosen = pyqtSignal(object)

    def __init__(self, features, click_number=1, radius_m=None, loading=False, parent=None):
        super().__init__(parent)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.features = []
        self._click_number = click_number
        self._radius_m = radius_m
        self._loading = loading
        self._status_extra = ""
        self._started = time.monotonic()
        self._setup_ui()
        self._tick = QTimer(self)
        self._tick.timeout.connect(self._update_status)
        self._tick.start(1000)
        self.set_features(features, loading=loading)

    def _setup_ui(self):
        self.setWindowTitle("Select OSM Feature")
        self.setMinimumWidth(480)
        self.setMinimumHeight(320)
        layout = QVBoxLayout(self)

        self.info_label = QLabel()
        self.info_label.setWordWrap(True)
        layout.addWidget(self.info_label)

        self.list_widget = QListWidget()
        self.list_widget.setAlternatingRowColors(True)
        font = QFont()
        font.setPointSize(10)
        self.list_widget.setFont(font)
        layout.addWidget(self.list_widget)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setStyleSheet("color:#555;")
        layout.addWidget(self.status_label)

        self.list_widget.currentRowChanged.connect(self._on_row_changed)
        self.list_widget.itemDoubleClicked.connect(self._accept_selection)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept_selection)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # ── Content ──────────────────────────────────────────────────────────────

    def set_features(self, features, loading=None, status=""):
        """Replace the list (osm.org layout: "Nearby" then "Enclosing" sections),
        keeping the currently highlighted feature selected."""
        if loading is not None:
            self._loading = loading
        self._status_extra = status
        current = self.current_feature()
        keep = feature_key(current) if current else None

        nearby, enclosing = group_features(features)
        self.features = list(features)
        index = {id(f): i for i, f in enumerate(self.features)}
        lw = self.list_widget
        lw.blockSignals(True)
        lw.clear()
        keep_row, first_row = None, None
        header_font = QFont()
        header_font.setBold(True)
        header_font.setPointSize(11)
        for title, group in (("Nearby features", nearby), ("Enclosing features", enclosing)):
            header = QListWidgetItem(f"{title} ({len(group)})")
            header.setFont(header_font)
            header.setFlags(Qt.ItemFlag.NoItemFlags)
            header.setData(Qt.ItemDataRole.UserRole, -1)
            lw.addItem(header)
            if not group:
                empty = QListWidgetItem(
                    "    searching…" if self._loading and title.startswith("Enclosing")
                    else "    nothing found"
                )
                empty.setFlags(Qt.ItemFlag.NoItemFlags)
                empty.setData(Qt.ItemDataRole.UserRole, -1)
                lw.addItem(empty)
            for feature in group:
                item = QListWidgetItem("    " + get_feature_display_name(feature))
                item.setData(Qt.ItemDataRole.UserRole, index[id(feature)])
                tags = feature.get("tags", {})
                lines = [f"{esc(k)}: {esc(v)}" for k, v in list(tags.items())[:10]]
                if len(tags) > 10:
                    lines.append(f"… (+{len(tags) - 10} more)")
                item.setToolTip("<br>".join(lines))
                lw.addItem(item)
                row = lw.count() - 1
                if first_row is None:
                    first_row = row
                if keep_row is None and keep is not None and feature_key(feature) == keep:
                    keep_row = row
        lw.blockSignals(False)

        radius_txt = f" within {self._radius_m:.1f} m" if self._radius_m else ""
        self.info_label.setText(
            f"Found <b>{len(self.features)}</b> features{radius_txt} for "
            f"<b>Feature {self._click_number}</b>.<br>"
            "Select one (double-click or OK). Clicking the map again starts a new search."
        )
        row = keep_row if keep_row is not None else first_row
        if row is not None:
            lw.setCurrentRow(row)
            # re-emit: the feature object may have been replaced by a richer one
            self.preview_changed.emit(self.current_feature())
        self._update_status()

    def current_feature(self):
        item = self.list_widget.currentItem()
        if item is None:
            return None
        idx = item.data(Qt.ItemDataRole.UserRole)
        return self.features[idx] if idx is not None and 0 <= idx < len(self.features) else None

    def _update_status(self):
        if self._loading:
            secs = int(time.monotonic() - self._started)
            self.status_label.setText(
                f"⏳ Still searching for enclosing areas (landuse, boundaries, long roads) "
                f"via Overpass… {secs} s. You can already pick a feature."
            )
        else:
            self._tick.stop()
            self.status_label.setText(self._status_extra)

    # ── Signals ──────────────────────────────────────────────────────────────

    def showEvent(self, event):
        super().showEvent(event)
        # signals are connected after construction → send the first preview now
        self.preview_changed.emit(self.current_feature())

    def _on_row_changed(self, _row):
        self.preview_changed.emit(self.current_feature())

    def _accept_selection(self, *_):
        feature = self.current_feature()
        if feature is None:
            return
        self._tick.stop()
        self.accept()  # hides the dialog first, then the plugin handles the choice
        self.chosen.emit(feature)
