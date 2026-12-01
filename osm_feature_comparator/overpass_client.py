# -*- coding: utf-8 -*-
"""Overpass API helpers — pure functions (no QGIS / Qt imports).

The query mirrors the OSM.org "Query Features" button:
  1. around:R  — tagged node/way/relation whose geometry lies within R metres
                 of the clicked point (distance to segments, not only nodes).
  2. is_in     — areas (closed ways + relations) that ENCLOSE the clicked point
                 (buildings, parks, landuse, admin boundaries, …).

Optimisations vs. v0.6:
  * untagged elements are filtered on the server (``if:count_tags()>0``) —
    previously every untagged vertex of nearby ways was downloaded and dropped;
  * geometry is clipped to a bounding box (the visible canvas extent), so huge
    enclosing relations (country / region boundaries) no longer return tens of
    thousands of coordinates.

Network I/O lives in ``net.py`` (QgsNetworkAccessManager — honours QGIS proxy).
"""
import json
import math

_MAIN = "https://overpass-api.de/api/interpreter"
# Attempts in order (HTTP 429/5xx, timeout or network error → next one, with
# back-off). The main server's "502 at capacity" usually clears within seconds,
# so it is retried before the mirrors; maps.mail.ru answers from networks where
# kumi.systems / private.coffee hang.
OVERPASS_ENDPOINTS = [
    _MAIN,
    _MAIN,
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    _MAIN,
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]
OVERPASS_ATTEMPT_TIMEOUT_MS = 45_000
OVERPASS_RETRY_DELAY_MS = 2_000

DEFAULT_RADIUS_M = 10
MIN_RADIUS_M = 2
MAX_RADIUS_M = 50
QUERY_TIMEOUT_S = 25


def _fmt(value):
    """Fixed-point coordinate formatting — never scientific notation (1e-05)."""
    return f"{float(value):.7f}"


def clamp_radius(radius_m):
    return max(MIN_RADIUS_M, min(MAX_RADIUS_M, float(radius_m)))


def haversine_m(lat1, lon1, lat2, lon2):
    """Great-circle distance in metres."""
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(min(1.0, a)))


def normalize_bbox(bbox):
    """Clamp (south, west, north, east) to valid WGS84 ranges; None if invalid."""
    if not bbox:
        return None
    s, w, n, e = (float(x) for x in bbox)
    s, n = max(-90.0, min(s, n)), min(90.0, max(s, n))
    w, e = max(-180.0, min(w, e)), min(180.0, max(w, e))
    if not all(math.isfinite(x) for x in (s, w, n, e)) or s >= n or w >= e:
        return None
    return s, w, n, e


def build_query(lat, lon, radius=DEFAULT_RADIUS_M):
    """Return the Overpass QL query string for a click.

    Nodes/ways: ``out tags geom`` (coordinates, no node-id lists).
    Relations:  ``out tags bb``   (tags + bounds only). Outputting members of
    enclosing admin boundaries costs ~1 MB per click; the real outline of a
    chosen relation is fetched lazily with :func:`build_relation_geometry_query`.
    """
    la, lo, r = _fmt(lat), _fmt(lon), f"{float(radius):.1f}"
    around = f"(around:{r},{la},{lo})(if:count_tags()>0)"
    return (
        f"[out:json][timeout:{QUERY_TIMEOUT_S}];\n"
        f"is_in({la},{lo})->.enclosing;\n"
        "(\n"
        f"  node{around};\n"
        f"  way{around};\n"
        "  way(pivot.enclosing);\n"
        ")->.nw;\n"
        "(\n"
        f"  relation{around};\n"
        "  relation(pivot.enclosing);\n"
        ")->.rel;\n"
        ".nw out tags geom;\n"
        ".rel out tags bb;"
    )


def build_relation_geometry_query(rel_id, bbox=None):
    """Query member geometry of one relation, clipped to *bbox* (S, W, N, E)."""
    bb = normalize_bbox(bbox)
    geom = "geom({},{},{},{})".format(*(_fmt(x) for x in bb)) if bb else "geom"
    return (
        f"[out:json][timeout:{QUERY_TIMEOUT_S}];\n"
        f"relation({int(rel_id)});\n"
        f"out body {geom};"
    )


def split_geometry(points):
    """Split an Overpass geometry list at ``null`` entries (clipped nodes).

    Returns a list of runs, each a list of (lon, lat) with ≥2 points.
    """
    runs, cur = [], []
    for p in points or []:
        if p:
            cur.append((p["lon"], p["lat"]))
        else:
            if len(cur) >= 2:
                runs.append(cur)
            cur = []
    if len(cur) >= 2:
        runs.append(cur)
    return runs


def relation_member_lines(relation):
    """All member-way geometry runs of a relation element (for highlighting)."""
    lines = []
    for m in relation.get("members") or []:
        if m.get("type") == "way":
            lines.extend(split_geometry(m.get("geometry")))
    return lines


def parse_response(payload):
    """Parse Overpass JSON (str/bytes/dict) → list of tagged element dicts."""
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8")
    data = json.loads(payload) if isinstance(payload, str) else payload
    remark = data.get("remark") or ""
    elements = [e for e in data.get("elements", []) if e.get("tags")]
    if not elements and "runtime error" in remark.lower():
        raise RuntimeError(f"Overpass: {remark.strip()}")
    return elements


# ── Area / linear heuristics ────────────────────────────────────────────────

_LINEAR_KEYS = {"highway", "barrier", "railway", "power", "aerialway", "junction"}
_LINEAR_NATURAL = {"coastline", "tree_row", "cliff", "ridge", "arete"}
_AREA_KEYS = {
    "building", "building:part", "landuse", "leisure", "amenity", "shop",
    "tourism", "place", "boundary", "man_made", "aeroway", "historic",
    "military", "office", "craft", "club", "public_transport", "water",
    "natural", "area:highway", "indoor",
}


def is_area(tags, closed):
    """Decide whether a *closed* way should be drawn as a polygon."""
    if not closed:
        return False
    tags = tags or {}
    area = tags.get("area")
    if area == "yes":
        return True
    if area == "no":
        return False
    if tags.get("natural") in _LINEAR_NATURAL:
        return False
    if tags.get("waterway") == "riverbank":
        return True
    if any(k in tags for k in _LINEAR_KEYS) or "waterway" in tags:
        return False
    return any(k in tags for k in _AREA_KEYS)


def is_closed_way(feature):
    pts = [p for p in feature.get("geometry") or [] if p]
    return (
        len(pts) >= 4
        and len(pts) == len(feature.get("geometry") or [])
        and pts[0]["lat"] == pts[-1]["lat"]
        and pts[0]["lon"] == pts[-1]["lon"]
    )


# ── Sorting ─────────────────────────────────────────────────────────────────

def _bbox_area(feature):
    b = feature.get("bounds")
    if b:
        return abs((b["maxlat"] - b["minlat"]) * (b["maxlon"] - b["minlon"]))
    pts = [p for p in feature.get("geometry") or [] if p]
    if pts:
        lats = [p["lat"] for p in pts]
        lons = [p["lon"] for p in pts]
        return (max(lats) - min(lats)) * (max(lons) - min(lons))
    return 0.0


def _is_area_feature(f):
    tags = f.get("tags", {})
    if f.get("type") == "way":
        return is_area(tags, is_closed_way(f))
    if f.get("type") == "relation":
        return tags.get("type") in ("multipolygon", "boundary") or "boundary" in tags
    return False


def sort_features(features):
    """Most specific first: nodes → lines → relations → areas (smallest first).

    Admin boundaries go last, highest admin_level (smallest unit) first.
    """
    def key(f):
        ftype = f.get("type")
        tags = f.get("tags", {})
        if ftype == "node":
            return (0, 0.0, 0)
        if tags.get("boundary") == "administrative":
            try:
                level = int(tags.get("admin_level", 0))
            except ValueError:
                level = 0
            return (4, -level, _bbox_area(f))
        if _is_area_feature(f):
            return (3, _bbox_area(f), 0)
        if ftype == "way":
            return (1, _bbox_area(f), 0)
        return (2, _bbox_area(f), 0)

    return sorted(features, key=key)


# ── Labels ──────────────────────────────────────────────────────────────────

_NAME_KEYS = [
    "name", "name:en", "ref", "highway", "amenity", "building",
    "landuse", "natural", "leisure", "shop", "tourism", "historic",
    "waterway", "railway", "aeroway", "boundary", "place",
]
_TYPE_LABELS = {"node": "Node", "way": "Way", "relation": "Relation"}


def get_feature_display_name(feature):
    """Return a human-readable (plain text) label for an OSM feature."""
    tags = feature.get("tags", {}) or {}
    ftype = str(feature.get("type", "?"))
    fid = feature.get("id", "?")
    label = next((tags[k] for k in _NAME_KEYS if k in tags), None)
    type_str = _TYPE_LABELS.get(ftype, ftype.capitalize())
    if tags.get("boundary") == "administrative" and "admin_level" in tags and label:
        label = f"{label} (admin_level {tags['admin_level']})"
    return f"{type_str} #{fid} — {label}" if label else f"{type_str} #{fid}"


def feature_key(feature):
    """Identity of an OSM element: (type, id)."""
    return feature.get("type"), feature.get("id")
