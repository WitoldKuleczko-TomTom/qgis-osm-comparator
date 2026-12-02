# -*- coding: utf-8 -*-
"""Live end-to-end click timing (real OSM API + Overpass) inside headless QGIS.

    $env:QT_QPA_PLATFORM = "offscreen"
    & "C:\\Program Files\\QGIS 4.2.3\\bin\\python-qgis.bat" tests\\qgis_e2e_click.py
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from qgis.core import QgsApplication  # noqa: E402

app = QgsApplication([], True)
app.initQgis()

from qgis.gui import QgsMapCanvas, QgsMessageBar  # noqa: E402
from qgis.PyQt.QtCore import QEventLoop, QTimer  # noqa: E402
from qgis.PyQt.QtWidgets import QMainWindow  # noqa: E402

from osm_feature_comparator import classFactory  # noqa: E402

POINTS = [
    ("Warszawa PKiN", 52.2318, 21.0060),
    ("Skierniewice garden", 51.96685933, 20.12996516),
    ("road, long segment", 51.96900898, 20.13627291),
]
MAX_WAIT_S = 150


class FakeIface:
    def __init__(self):
        self.w = QMainWindow()
        self.c = QgsMapCanvas(self.w)
        self.b = QgsMessageBar()
        self.msgs = []
        self.b.pushMessage = lambda t, m, level=None, duration=0: self.msgs.append(m)

    def mapCanvas(self): return self.c
    def mainWindow(self): return self.w
    def messageBar(self): return self.b
    def addToolBarIcon(self, a): pass
    def removeToolBarIcon(self, a): pass
    def addPluginToWebMenu(self, n, a): pass
    def removePluginWebMenu(self, n, a): pass


iface = FakeIface()
plugin = classFactory(iface)
plugin.initGui()

for name, lat, lon in POINTS:
    plugin.action.trigger() if not plugin.action.isChecked() else None
    t0 = time.monotonic()
    first = {}
    plugin._on_canvas_clicked({"lat": lat, "lon": lon, "radius": 10.0,
                               "bbox": (lat - 0.01, lon - 0.015, lat + 0.01, lon + 0.015)})
    loop = QEventLoop()

    def poll():
        dlg = plugin._selector_dialog
        if dlg is not None and "t" not in first:
            first["t"] = time.monotonic() - t0
            first["n"] = dlg.list_widget.count()
        if plugin._search is None:
            loop.quit()
        else:
            QTimer.singleShot(100, poll)

    QTimer.singleShot(50, poll)
    QTimer.singleShot(MAX_WAIT_S * 1000, loop.quit)
    loop.exec()
    total = time.monotonic() - t0
    dlg = plugin._selector_dialog
    n_final = dlg.list_widget.count() if dlg else 0
    status = dlg.status_label.text() if dlg else ""
    print(f"== {name}")
    if "t" in first:
        print(f"   selector shown after {first['t']:.1f} s with {first['n']} items")
    print(f"   search finished after {total:.1f} s; final items: {n_final}; "
          f"still running: {plugin._search is not None}")
    if dlg:
        print("   first items:", [dlg.list_widget.item(i).text() for i in range(min(4, n_final))])
        print("   status:", status[:160])
    if iface.msgs:
        print("   messages:", [m[:120] for m in iface.msgs[-2:]])
    iface.msgs.clear()
    plugin._shutdown()

plugin.unload()
app.exitQgis()
