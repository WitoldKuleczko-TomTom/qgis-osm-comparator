# -*- coding: utf-8 -*-
"""Rubber-band highlighting helpers.

Rubber bands are always owned by the plugin (never by dialogs).

Performance: geometries are built once as QgsGeometry and passed to
``QgsRubberBand.setToGeometry(geom, crs)`` — QGIS reprojects them itself.
The previous per-point ``addPoint()`` recomputed the band on every vertex
(O(n²)) and relations created one rubber band per member way.
"""
from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsGeometry,
    QgsPointXY,
    QgsRectangle,
)
from qgis.gui import QgsRubberBand
from qgis.PyQt.QtGui import QColor

from .overpass_client import is_area, is_closed_way, relation_member_lines, split_geometry

try:  # QGIS ≥ 3.30
    _GT_POINT = Qgis.GeometryType.Point
    _GT_LINE = Qgis.GeometryType.Line
    _GT_POLYGON = Qgis.GeometryType.Polygon
except AttributeError:  # pragma: no cover - older QGIS 3.x
    from qgis.core import QgsWkbTypes
    _GT_POINT = QgsWkbTypes.PointGeometry
    _GT_LINE = QgsWkbTypes.LineGeometry
    _GT_POLYGON = QgsWkbTypes.PolygonGeometry

_ICON_CIRCLE = getattr(QgsRubberBand, "IconType", QgsRubberBand).ICON_CIRCLE

_WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")


def _pts(run):
    return [QgsPointXY(lon, lat) for lon, lat in run]


def feature_geometry(feature):
    """Return (QgsGeometry in WGS84, geometry_type) or (None, None)."""
    osm_type = feature.get("type")
    if osm_type == "node":
        if feature.get("lat") is None or feature.get("lon") is None:
            return None, None
        return QgsGeometry.fromPointXY(QgsPointXY(feature["lon"], feature["lat"])), _GT_POINT

    if osm_type == "way":
        runs = split_geometry(feature.get("geometry"))
        if not runs:
            return None, None
        if len(runs) == 1 and is_area(feature.get("tags"), is_closed_way(feature)):
            return QgsGeometry.fromPolygonXY([_pts(runs[0])]), _GT_POLYGON
        if len(runs) == 1:
            return QgsGeometry.fromPolylineXY(_pts(runs[0])), _GT_LINE
        return QgsGeometry.fromMultiPolylineXY([_pts(r) for r in runs]), _GT_LINE

    if osm_type == "relation":
        lines = relation_member_lines(feature)
        if lines:
            return QgsGeometry.fromMultiPolylineXY([_pts(r) for r in lines]), _GT_LINE
        b = feature.get("bounds")
        if b:
            rect = QgsRectangle(b["minlon"], b["minlat"], b["maxlon"], b["maxlat"])
            return QgsGeometry.fromRect(rect), _GT_POLYGON
    return None, None


def make_rubber_bands(canvas, feature, color):
    """Return a list (0 or 1 items) of QgsRubberBand for *feature* on *canvas*."""
    geom, gtype = feature_geometry(feature)
    if geom is None or geom.isEmpty():
        return []
    rb = QgsRubberBand(canvas, gtype)
    if gtype == _GT_POINT:
        rb.setColor(color)
        rb.setWidth(4)
        rb.setIconSize(14)
        rb.setIcon(_ICON_CIRCLE)
    elif gtype == _GT_POLYGON:
        fill = QColor(color)
        fill.setAlpha(40 if feature.get("type") == "relation" else 50)
        rb.setFillColor(fill)
        rb.setStrokeColor(color)
        rb.setWidth(2 if feature.get("type") == "relation" else 3)
    else:
        rb.setColor(color)
        rb.setWidth(3)
    rb.setToGeometry(geom, _WGS84)
    return [rb]


def clear_rubber_bands(canvas, rbs):
    """Remove *rbs* from the *canvas* scene and empty the list in place."""
    for rb in rbs:
        try:
            rb.reset(_GT_LINE)
            canvas.scene().removeItem(rb)
        except RuntimeError:  # underlying C++ object already gone
            pass
    rbs.clear()
