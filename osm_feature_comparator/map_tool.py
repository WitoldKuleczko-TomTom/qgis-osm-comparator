# -*- coding: utf-8 -*-
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsPointXY,
    QgsProject,
)
from qgis.gui import QgsMapTool
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QCursor

from .overpass_client import haversine_m, normalize_bbox, osm_org_radius

CLICK_TOLERANCE_PX = 8     # pixels used to measure the canvas ground resolution
DRAG_THRESHOLD_PX = 4      # ignore releases after a drag
BBOX_PADDING = 0.5         # pad the view extent by 50 % for relation outlines


class OSMClickTool(QgsMapTool):
    """Map tool that emits a WGS-84 click with the osm.org search radius
    (10 · 1.5^(19 − zoom) m, zoom derived from the canvas resolution).

    ``clicked(dict)`` → {"lat", "lon", "radius", "bbox": (S, W, N, E) | None}
    """

    clicked = pyqtSignal(object)

    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas = canvas
        self._press_pos = None
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))

    def canvasPressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.pos()

    def canvasReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._press_pos is None:
            return
        moved = (event.pos() - self._press_pos).manhattanLength()
        self._press_pos = None
        if moved > DRAG_THRESHOLD_PX:
            return

        settings = self.canvas.mapSettings()
        crs_wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
        xform = QgsCoordinateTransform(
            settings.destinationCrs(), crs_wgs84, QgsProject.instance()
        )
        point = self.toMapCoordinates(event.pos())
        offset = QgsPointXY(
            point.x() + settings.mapUnitsPerPixel() * CLICK_TOLERANCE_PX, point.y()
        )
        try:
            p = xform.transform(point)
            q = xform.transform(offset)
        except QgsCsException:
            return
        metres_per_px = haversine_m(p.y(), p.x(), q.y(), q.x()) / CLICK_TOLERANCE_PX
        radius = osm_org_radius(p.y(), metres_per_px)

        bbox = None
        try:
            ext = self.canvas.extent()
            ext.scale(1 + 2 * BBOX_PADDING)
            r = xform.transformBoundingBox(ext)
            bbox = normalize_bbox((r.yMinimum(), r.xMinimum(), r.yMaximum(), r.xMaximum()))
        except QgsCsException:
            pass

        self.clicked.emit({"lat": p.y(), "lon": p.x(), "radius": radius, "bbox": bbox})
