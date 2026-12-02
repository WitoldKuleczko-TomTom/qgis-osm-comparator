# -*- coding: utf-8 -*-
"""Headless smoke test inside QGIS (no GUI needed).

Run with the QGIS Python, e.g.:
    $env:QT_QPA_PLATFORM = "offscreen"
    & "C:\\Program Files\\QGIS 4.2.3\\bin\\python-qgis.bat" tests\\qgis_smoke.py [--network]
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")
sys.path.insert(0, ROOT)

from qgis.core import QgsApplication, QgsCoordinateReferenceSystem, QgsProject  # noqa: E402
from qgis.gui import QgsMapCanvas, QgsMessageBar  # noqa: E402
from qgis.PyQt.QtCore import QEventLoop, QPoint, QTimer, QEvent, Qt  # noqa: E402
from qgis.PyQt.QtWidgets import QMainWindow, QApplication  # noqa: E402

app = QgsApplication([], True)
app.initQgis()

from osm_feature_comparator import classFactory  # noqa: E402
from osm_feature_comparator.comparison_dialog import ComparisonDialog  # noqa: E402
from osm_feature_comparator.highlight import make_rubber_bands, clear_rubber_bands  # noqa: E402
from osm_feature_comparator.history_dialog import HistoryComparisonDialog  # noqa: E402
from osm_feature_comparator.net import HttpRequest, USER_AGENT  # noqa: E402
from osm_feature_comparator.overpass_client import parse_response, sort_features  # noqa: E402
from osm_feature_comparator.ui_common import band_color  # noqa: E402

FAILS = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


class FakeIface:
    def __init__(self):
        self.win = QMainWindow()
        self.canvas = QgsMapCanvas(self.win)
        self.win.setCentralWidget(self.canvas)
        self.win.resize(800, 600)
        self.win.show()
        self.bar = QgsMessageBar()
        self.messages = []
        self.bar.pushMessage = lambda title, text, level=None, duration=0: self.messages.append(text)

    def mapCanvas(self): return self.canvas
    def mainWindow(self): return self.win
    def messageBar(self): return self.bar
    def addToolBarIcon(self, a): pass
    def removeToolBarIcon(self, a): pass
    def addPluginToWebMenu(self, n, a): pass
    def removePluginWebMenu(self, n, a): pass


def load(name):
    with open(os.path.join(FIX, name), "rb") as fh:
        return fh.read()


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


print("QGIS", app.applicationVersion() if hasattr(app, "applicationVersion") else "")
print("UA:", USER_AGENT)

iface = FakeIface()
canvas = iface.canvas
canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
QgsProject.instance().setCrs(QgsCoordinateReferenceSystem("EPSG:3857"))

plugin = classFactory(iface)
plugin.initGui()
check(plugin.action.text() == "OSM Feature Comparator", "plugin name without version")

# ── Activation ──────────────────────────────────────────────────────────────
plugin.action.trigger()
check(plugin.action.isChecked() and canvas.mapTool() is plugin.map_tool, "tool activated")

# ── Map tool: left click emits, right click / drag do not ───────────────────
from qgis.gui import QgsMapMouseEvent  # noqa: E402
clicks = []
plugin.map_tool.clicked.disconnect(plugin._on_canvas_clicked)
plugin.map_tool.clicked.connect(clicks.append)
canvas.setExtent(canvas.extent().__class__(2230000, 6790000, 2232000, 6792000))
canvas.refresh()
wait(200)


def mouse(kind, pos, button):
    return QgsMapMouseEvent(canvas, kind, pos, button, button, Qt.KeyboardModifier.NoModifier)


tool = plugin.map_tool
tool.canvasPressEvent(mouse(QEvent.Type.MouseButtonPress, QPoint(400, 300), Qt.MouseButton.LeftButton))
tool.canvasReleaseEvent(mouse(QEvent.Type.MouseButtonRelease, QPoint(401, 300), Qt.MouseButton.LeftButton))
tool.canvasPressEvent(mouse(QEvent.Type.MouseButtonPress, QPoint(400, 300), Qt.MouseButton.RightButton))
tool.canvasReleaseEvent(mouse(QEvent.Type.MouseButtonRelease, QPoint(400, 300), Qt.MouseButton.RightButton))
tool.canvasPressEvent(mouse(QEvent.Type.MouseButtonPress, QPoint(100, 100), Qt.MouseButton.LeftButton))
tool.canvasReleaseEvent(mouse(QEvent.Type.MouseButtonRelease, QPoint(160, 140), Qt.MouseButton.LeftButton))
check(len(clicks) == 1, f"only the plain left click emitted ({len(clicks)})")
if clicks:
    c = clicks[0]
    print("   click:", {k: (round(v, 5) if isinstance(v, float) else v) for k, v in c.items()})
    check(2 <= c["radius"] <= 50 and c["bbox"] is not None, "radius clamped and bbox present")
    s_, w_, n_, e_ = c["bbox"]
    check(s_ < c["lat"] < n_ and w_ < c["lon"] < e_ and abs(c["lon"] - 20.04) < 0.05, "click transformed to WGS84 inside view bbox")
plugin.map_tool.clicked.disconnect(clicks.append)
plugin.map_tool.clicked.connect(plugin._on_canvas_clicked)

# ── Selector + preview with the fixture response ───────────────────────────
features = sort_features(parse_response(load("overpass_click_lodz_retkinia.json")))
check(features[0]["type"] == "way" and features[0].get("_section") == "nearby", "nearby way listed first")
check(features[-1]["tags"].get("boundary") == "timezone", "largest enclosing area (timezone) last")
plugin._show_feature_selector(features, 1, 9.6)
dlg = plugin._selector_dialog
wait(50)
check(dlg is not None and dlg.isVisible(), "selector shown non-modal")
check(len(plugin._preview_rbs) == 1, "preview rubber band for first row")
headers = [dlg.list_widget.item(i).text() for i in range(dlg.list_widget.count())
           if dlg.list_widget.item(i).data(Qt.ItemDataRole.UserRole) == -1]
check(len(headers) == 2 and headers[0].startswith("Nearby") and headers[1].startswith("Enclosing"),
      f"selector has Nearby / Enclosing sections {headers}")
rel = next(f for f in features if f["type"] == "relation")
rel_row = next(i for i in range(dlg.list_widget.count())
               if dlg.list_widget.item(i).data(Qt.ItemDataRole.UserRole) == features.index(rel))
dlg.list_widget.setCurrentRow(rel_row)
check(len(plugin._preview_rbs) == 1 and dlg.current_feature() is rel, "preview replaced on row change")

# choose the relation → persistent highlight + lazy outline request
plugin._last_bbox = (51.95, 20.10, 51.98, 20.16)
dlg._accept_selection()
check(plugin._selector_dialog is None and not plugin._preview_rbs, "selector closed, preview cleared")
check(len(plugin._features) == 1 and plugin._features[0] is rel, "feature 1 stored")
check(len(plugin._geom_requests) == 1, "lazy relation outline request started")
plugin._cancel_requests()  # do not hit the network here

# simulate the outline arriving
rel["members"] = parse_response(load("overpass_relation_2414834.json"))[0]["members"]
plugin._add_rubber_band(rel, 0)
rbs = list(plugin._rubber_bands[(rel["type"], rel["id"])])
check(len(rbs) == 1 and rbs[0].numberOfVertices() > 50, f"relation outline drawn as one band ({rbs[0].numberOfVertices()} vertices)")

# CRS change → redraw
canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:2180"))
rbs2 = plugin._rubber_bands[(rel["type"], rel["id"])]
check(rbs2 and rbs2[0] is not rbs[0], "highlight rebuilt after CRS change")

# ── Rubber band types ───────────────────────────────────────────────────────
node = {"type": "node", "id": 1, "lat": 51.97, "lon": 20.13, "tags": {"shop": "x"}}
sq = [{"lat": 51.97, "lon": 20.13}, {"lat": 51.97, "lon": 20.131}, {"lat": 51.971, "lon": 20.131},
      {"lat": 51.971, "lon": 20.13}, {"lat": 51.97, "lon": 20.13}]
building = {"type": "way", "id": 2, "geometry": sq, "tags": {"building": "yes"}}
roundabout = {"type": "way", "id": 3, "geometry": sq, "tags": {"highway": "primary", "junction": "roundabout"}}
tmp = []
for f in (node, building, roundabout):
    tmp += make_rubber_bands(canvas, f, band_color(0))
check(len(tmp) == 3, "node / polygon / closed-line bands created")
check(tmp[1].asGeometry().type() != tmp[2].asGeometry().type(), "building polygon vs roundabout line")
clear_rubber_bands(canvas, tmp)
check(tmp == [], "clear_rubber_bands empties list")

# ── Comparison dialog ───────────────────────────────────────────────────────
f2 = dict(features[0])
f2["tags"] = dict(f2["tags"], name="<b>&test</b>")
cd = ComparisonDialog([rel, f2, features[3]], parent=iface.win)
tt = cd.tag_table
total = tt.table.rowCount()
tt.diff_only.setChecked(True)
shown_diff = len(tt.visible_rows())
tt.diff_only.setChecked(False)
tt.search.setText("addr:street")
shown_search = len(tt.visible_rows())
tt.search.setText("")
check(total > 0 and shown_diff <= total and shown_search >= 1, f"filters work ({total} / diff {shown_diff} / search {shown_search})")
tt.copy_to_clipboard()
check(QApplication.clipboard().text().startswith("Key / Tag\tFeature 1"), "copy as TSV")
out = os.path.join(tempfile.mkdtemp(), "x.csv")
from qgis.PyQt.QtWidgets import QFileDialog  # noqa: E402
QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (out, ""))
tt.export_csv()
with open(out, encoding="utf-8-sig") as fh:
    csv_txt = fh.read()
check(csv_txt.count("\n") == total + 1, "CSV export with all rows")
from qgis.PyQt.QtWidgets import QLabel  # noqa: E402
f2_label = [w.text() for w in cd.findChildren(QLabel) if "Feature 2:" in w.text()]
check(f2_label and "&lt;b&gt;&amp;test&lt;/b&gt;" in f2_label[0], "tag value HTML-escaped in header label")
cd.deleteLater()

# ── History dialog ──────────────────────────────────────────────────────────
versions = [
    {"type": "way", "id": 9, "version": 1, "changeset": 11, "user": "a", "timestamp": "2020-01-01T00:00:00Z", "tags": {"a": "1", "b": "x"}},
    {"type": "way", "id": 9, "version": 2, "changeset": 12, "user": "b", "timestamp": "2021-01-01T00:00:00Z", "tags": {"a": "1", "b": "y", "c": "n"}},
    {"type": "way", "id": 9, "version": 3, "changeset": 13, "user": "c", "timestamp": "2022-01-01T00:00:00Z", "tags": {"a": "2"}},
]
hd = HistoryComparisonDialog(versions, parent=iface.win)
check(hd.tag_table.table.rowCount() == 3, "history: v3 vs v2 → 3 keys")
hd.combo_old.setCurrentIndex(2)  # v1
check(hd.tag_table.table.rowCount() == 2 and "Older (v1" in hd.tag_table._headers[2], "history: version picker refreshes")
hd.deleteLater()

# ── Shutdown clears everything ──────────────────────────────────────────────
plugin._shutdown()
check(not plugin._rubber_bands and not plugin._features and not plugin.action.isChecked(), "shutdown clears state")
check(canvas.mapTool() is None, "map tool unset")

# ── Network (QgsNetworkAccessManager) ───────────────────────────────────────
if "--network" in sys.argv:
    got = {}
    req = HttpRequest(["https://api.openstreetmap.org/api/0.6/way/1415213595/history.json"])
    req.succeeded.connect(lambda b: got.setdefault("ok", b))
    req.failed.connect(lambda m: got.setdefault("err", m))
    req.start()
    for _ in range(300):
        if got:
            break
        wait(100)
    check("ok" in got and b'"elements"' in got["ok"], f"OSM API history via QGIS network ({list(got)} {got.get('err', '')})")

    fired = []
    req2 = HttpRequest(["https://api.openstreetmap.org/api/0.6/way/1415213595/history.json"])
    req2.succeeded.connect(lambda b: fired.append(1))
    req2.failed.connect(lambda m: fired.append(2))
    req2.start()
    req2.cancel()
    wait(3000)
    check(fired == [], "cancelled request emits nothing")

    fb = {}
    req3 = HttpRequest(["https://api.openstreetmap.org/api/0.6/does-not-exist-500", "https://api.openstreetmap.org/api/0.6/capabilities.json"])
    req3.succeeded.connect(lambda b: fb.setdefault("ok", 1))
    req3.failed.connect(lambda m: fb.setdefault("err", m))
    req3.start()
    for _ in range(300):
        if fb:
            break
        wait(100)
    print("   fallback result:", fb)

plugin.unload()
check(plugin.action is None, "unload")

print("\nRESULT:", "FAILED: " + "; ".join(FAILS) if FAILS else "ALL OK")
app.exitQgis()
sys.exit(1 if FAILS else 0)
