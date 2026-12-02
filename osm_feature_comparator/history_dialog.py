# -*- coding: utf-8 -*-
"""Compare any two versions of one OSM element (default: latest vs previous)."""
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QComboBox, QDialog, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton,
    QVBoxLayout,
)

from .compare import ADDED, CHANGED, MATCH, REMOVED, classify_history_tags, history_stats
from .osm_history_client import changeset_url, element_url, version_label
from .ui_common import (
    HEX_ADDED, HEX_DIFF, HEX_MATCH, HEX_MISSING, HEX_REMOVED, TagTable, esc, swatch_label,
)

_STATUS_COLOR = {MATCH: HEX_MATCH, CHANGED: HEX_DIFF, ADDED: HEX_ADDED, REMOVED: HEX_REMOVED}


class HistoryComparisonDialog(QDialog):
    """Version-to-version tag comparison with selectable versions."""

    def __init__(self, versions, parent=None, banner=None):
        super().__init__(parent)
        self.versions = list(versions)  # ascending by version
        self._banner_text = banner
        self._setup_ui()

    def _setup_ui(self):
        first = self.versions[-1]
        osm_type = str(first.get("type", "element"))
        osm_id = first.get("id", "?")
        self.setWindowTitle(f"OSM Version History — {osm_type.capitalize()} #{osm_id}")
        self.setMinimumSize(750, 550)
        self.resize(960, 680)
        layout = QVBoxLayout(self)

        banner = QLabel(
            (esc(self._banner_text) + "<br>") if self._banner_text else ""
        )
        banner.setText(
            banner.text()
            + f"<b>{esc(osm_type.capitalize())} #{esc(osm_id)}</b> has "
            f"<b>{len(self.versions)}</b> versions. "
            f"<a href='{esc(element_url(osm_type, osm_id))}/history'>Full history on osm.org ↗</a>"
        )
        banner.setTextFormat(Qt.TextFormat.RichText)
        banner.setOpenExternalLinks(True)
        banner.setWordWrap(True)
        banner.setStyleSheet(
            "background-color:#FFF9C4; padding:8px; border-radius:4px; border:1px solid #F9A825;"
        )
        layout.addWidget(banner)

        # Version pickers
        group = QGroupBox("Compared versions")
        grid = QGridLayout(group)
        self.combo_new = QComboBox()
        self.combo_old = QComboBox()
        for v in reversed(self.versions):  # newest first
            label = version_label(v)
            self.combo_new.addItem(label, v.get("version"))
            self.combo_old.addItem(label, v.get("version"))
        self.combo_new.setCurrentIndex(0)
        self.combo_old.setCurrentIndex(min(1, len(self.versions) - 1))
        self.link_new = QLabel()
        self.link_old = QLabel()
        for w in (self.link_new, self.link_old):
            w.setOpenExternalLinks(True)
            w.setTextFormat(Qt.TextFormat.RichText)
        new_lbl = QLabel("<b>Newer:</b>")
        new_lbl.setStyleSheet(f"background-color:{HEX_ADDED}; padding:4px; border-radius:3px;")
        old_lbl = QLabel("<b>Older:</b>")
        old_lbl.setStyleSheet(f"background-color:{HEX_REMOVED}; padding:4px; border-radius:3px;")
        grid.addWidget(new_lbl, 0, 0)
        grid.addWidget(self.combo_new, 0, 1)
        grid.addWidget(self.link_new, 0, 2)
        grid.addWidget(old_lbl, 1, 0)
        grid.addWidget(self.combo_old, 1, 1)
        grid.addWidget(self.link_old, 1, 2)
        grid.setColumnStretch(1, 1)
        layout.addWidget(group)

        # Legend
        legend_group = QGroupBox("Legend")
        legend_layout = QHBoxLayout(legend_group)
        legend_layout.setContentsMargins(8, 4, 8, 4)
        for color, text in [
            (HEX_MATCH, "Unchanged"),
            (HEX_DIFF, "Value changed"),
            (HEX_ADDED, "Added in newer version"),
            (HEX_REMOVED, "Removed in newer version"),
        ]:
            legend_layout.addLayout(swatch_label(color, text))
        legend_layout.addStretch()
        layout.addWidget(legend_group)

        self.stats_lbl = QLabel()
        self.stats_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.stats_lbl.setContentsMargins(4, 2, 4, 2)
        layout.addWidget(self.stats_lbl)

        self.tag_table = TagTable(export_name=f"osm_{osm_type}_{osm_id}_history.csv")
        layout.addWidget(self.tag_table)

        btn_layout = QHBoxLayout()
        btn_close = QPushButton("Close")
        btn_close.setDefault(True)
        btn_close.clicked.connect(self.accept)
        btn_layout.addStretch()
        btn_layout.addWidget(btn_close)
        layout.addLayout(btn_layout)

        self.combo_new.currentIndexChanged.connect(self._refresh)
        self.combo_old.currentIndexChanged.connect(self._refresh)
        self._refresh()

    def _version(self, combo):
        # combos list versions newest-first
        return self.versions[len(self.versions) - 1 - combo.currentIndex()]

    @staticmethod
    def _cs_link(v):
        cs = v.get("changeset")
        return f"<a href='{esc(changeset_url(cs))}'>changeset {esc(cs)} ↗</a>" if cs else ""

    def _refresh(self, *_):
        newer = self._version(self.combo_new)
        older = self._version(self.combo_old)
        self.link_new.setText(self._cs_link(newer))
        self.link_old.setText(self._cs_link(older))

        rows = classify_history_tags(newer.get("tags"), older.get("tags"))
        s = history_stats(rows)
        self.stats_lbl.setText(
            f"Total keys: <b>{s['total']}</b> &nbsp;|&nbsp; "
            f"<span style='color:#2e7d32;'>Unchanged: <b>{s[MATCH]}</b></span> &nbsp;|&nbsp; "
            f"<span style='color:#f57f17;'>Changed: <b>{s[CHANGED]}</b></span> &nbsp;|&nbsp; "
            f"<span style='color:#c62828;'>Added: <b>{s[ADDED]}</b></span> &nbsp;|&nbsp; "
            f"<span style='color:#1565c0;'>Removed: <b>{s[REMOVED]}</b></span>"
        )
        table_rows = []
        for r in rows:
            c = _STATUS_COLOR[r["status"]]
            table_rows.append({
                "key": r["key"],
                "values": r["values"],
                "colors": [c] + [c if v is not None else HEX_MISSING for v in r["values"]],
                "is_difference": r["is_difference"],
            })
        self.tag_table.set_rows(
            ["Key / Tag", f"Newer ({version_label(newer)})", f"Older ({version_label(older)})"],
            table_rows,
        )
