# -*- coding: utf-8 -*-
"""Comparison dialog supporting an arbitrary number of OSM features (N columns).

The dialog does not talk to the plugin through signals while ``exec()`` runs;
after it closes the plugin reads :attr:`ComparisonDialog.action`:
``"close"``, ``"add"``, ``"new"`` or ``("history", feature_index)``.
"""
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QDialog, QGroupBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)

from .compare import DIFF, MATCH, SAME, UNIQUE, classify_feature_tags, feature_stats
from .osm_history_client import element_url
from .overpass_client import get_feature_display_name
from .ui_common import (
    HEX_DIFF, HEX_MATCH, HEX_MISSING, TagTable, esc, header_color, swatch_label,
)


def _cell_color(status, value, col_idx):
    if value is None:
        return HEX_MISSING
    if status == UNIQUE:
        return header_color(col_idx)
    if status in (MATCH, SAME):
        return HEX_MATCH
    return HEX_DIFF


class ComparisonDialog(QDialog):
    """Side-by-side tag comparison of N OSM features."""

    def __init__(self, features, parent=None):
        super().__init__(parent)
        self.features = list(features)
        self.action = "close"
        self._setup_ui()

    def _setup_ui(self):
        n = len(self.features)
        self.setWindowTitle(f"OSM Feature Comparator — {n} feature(s)")
        self.setMinimumSize(750, 550)
        self.resize(min(350 + n * 220, 1600), 680)
        layout = QVBoxLayout(self)

        # Feature headers (with link to osm.org and a History button)
        header_group = QGroupBox("Compared features")
        header_layout = QHBoxLayout(header_group)
        for i, feat in enumerate(self.features):
            box = QVBoxLayout()
            url = element_url(feat.get("type"), feat.get("id"))
            lbl = QLabel(
                f"<b>Feature {i + 1}:</b> {esc(get_feature_display_name(feat))}"
                f" &nbsp;<a href='{esc(url)}'>osm.org ↗</a>"
            )
            lbl.setWordWrap(True)
            lbl.setOpenExternalLinks(True)
            lbl.setTextFormat(Qt.TextFormat.RichText)
            lbl.setStyleSheet(
                f"background-color:{header_color(i)}; padding:6px; border-radius:4px;"
            )
            btn_hist = QPushButton("🕓 History")
            btn_hist.setToolTip("Compare versions of this element (OSM API)")
            btn_hist.clicked.connect(lambda _=False, idx=i: self._finish(("history", idx)))
            box.addWidget(lbl)
            box.addWidget(btn_hist, 0, Qt.AlignmentFlag.AlignLeft)
            header_layout.addLayout(box)
        layout.addWidget(header_group)

        # Legend
        legend_group = QGroupBox("Legend")
        legend_layout = QHBoxLayout(legend_group)
        legend_layout.setContentsMargins(8, 4, 8, 4)
        legend_layout.addLayout(swatch_label(HEX_MATCH, "Identical value"))
        legend_layout.addLayout(swatch_label(HEX_DIFF, "Different values"))
        legend_layout.addLayout(
            swatch_label(header_color(0), "Unique to one feature (feature colour)")
        )
        legend_layout.addLayout(swatch_label(HEX_MISSING, "Key absent in this feature"))
        legend_layout.addStretch()
        layout.addWidget(legend_group)

        # Classification (single pass) → stats + table
        rows = classify_feature_tags([f.get("tags", {}) or {} for f in self.features])
        layout.addWidget(self._build_stats_label(feature_stats(rows, n), n))

        self.tag_table = TagTable(export_name="osm_feature_comparison.csv")
        headers = ["Key / Tag"] + [
            f"Feature {i + 1}\n{get_feature_display_name(f)}"
            for i, f in enumerate(self.features)
        ]
        table_rows = []
        for r in rows:
            if r["status"] == UNIQUE:
                key_color = header_color(r["only_idx"])
            elif r["status"] == DIFF:
                key_color = HEX_DIFF
            else:
                key_color = HEX_MATCH
            table_rows.append({
                "key": r["key"],
                "values": r["values"],
                "colors": [key_color] + [
                    _cell_color(r["status"], v, c) for c, v in enumerate(r["values"])
                ],
                "is_difference": r["is_difference"],
            })
        self.tag_table.set_rows(headers, table_rows)
        layout.addWidget(self.tag_table)

        # Buttons
        btn_layout = QHBoxLayout()
        btn_add = QPushButton("➕  Add feature")
        btn_add.setToolTip(
            "Click another OSM feature on the map to add it as a new column.\n"
            "Clicking an element that is already compared shows its version history."
        )
        btn_add.clicked.connect(lambda: self._finish("add"))
        btn_again = QPushButton("🔄  New comparison")
        btn_again.setToolTip("Close and start a fresh comparison")
        btn_again.clicked.connect(lambda: self._finish("new"))
        btn_close = QPushButton("Close")
        btn_close.setDefault(True)
        btn_close.clicked.connect(self.reject)
        btn_layout.addWidget(btn_add)
        btn_layout.addWidget(btn_again)
        btn_layout.addStretch()
        btn_layout.addWidget(btn_close)
        layout.addLayout(btn_layout)

    @staticmethod
    def _build_stats_label(s, n):
        labels = (
            ("Identical", "Different values", "Unique to one")
            if n == 2 else
            ("All identical", "Values differ", "Not in all features")
        )
        lbl = QLabel(
            f"Total keys: <b>{s['total']}</b> &nbsp;|&nbsp; "
            f"<span style='color:#2e7d32;'>{labels[0]}: <b>{s['match']}</b></span> &nbsp;|&nbsp; "
            f"<span style='color:#f57f17;'>{labels[1]}: <b>{s['diff']}</b></span> &nbsp;|&nbsp; "
            f"<span style='color:#b71c1c;'>{labels[2]}: <b>{s['partial']}</b></span>"
        )
        lbl.setTextFormat(Qt.TextFormat.RichText)
        lbl.setContentsMargins(4, 2, 4, 2)
        return lbl

    def _finish(self, action):
        self.action = action
        self.accept()
