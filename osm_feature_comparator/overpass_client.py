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
MIN_RADIUS_M = 1
MAX_RADIUS_M = 100
QUERY_TIMEOUT_S = 25

NEARBY = "nearby"
ENCLOSING = "enclosing"

# osm.org ignores features whose only tags are these (index_modules/query.js)
UNINTERESTING_TAGS = {
    "source", "source_ref", "source:ref", "history", "attribution", "created_by",
    "tiger:county", "tiger:tlid", "tiger:upload_uuid", "KSJ2:curve_id", "KSJ2:lat",
    "KSJ2:lon", "KSJ2:coordinate", "KSJ2:filename", "note:ja",
}

_EARTH_CIRCUMFERENCE_M = 40_075_016.686


def osm_org_radius(lat, metres_per_pixel):
    """Search radius exactly like osm.org Query Features: 10 · 1.5^(19 − zoom).

    *zoom* is the (fractional) web-map zoom with the same ground resolution as
    the canvas: metres_per_pixel = C · cos(lat) / (256 · 2^zoom).
    """
    mpp = max(1e-6, float(metres_per_pixel))
    zoom = math.log2(_EARTH_CIRCUMFERENCE_M * math.cos(math.radians(lat)) / (256.0 * mpp))
    return clamp_radius(10.0 * 1.5 ** (19.0 - zoom))


def is_interesting(feature):
    return any(k not in UNINTERESTING_TAGS for k in (feature.get("tags") or {}))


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


def build_query(lat, lon, radius=DEFAULT_RADIUS_M, bbox=None):
    """Return the Overpass QL query for a click (mirrors osm.org Query Features).

    Output, in order:
      * nearby nodes/ways ``out tags geom`` and relations ``out tags bb``;
      * a ``section`` marker element (``make section``);
      * enclosing ways ``out tags bb`` + ``out ids geom(bbox)`` (full bounds for
        sorting, geometry clipped to the view) and relations ``out tags bb``.
    Relation outlines are fetched lazily (:func:`build_relation_geometry_query`).
    """
    la, lo, r = _fmt(lat), _fmt(lon), f"{float(radius):.1f}"
    around = f"(around:{r},{la},{lo})(if:count_tags()>0)"
    bb = normalize_bbox(bbox)
    geom = "geom({},{},{},{})".format(*(_fmt(x) for x in bb)) if bb else "geom"
    return (
        f"[out:json][timeout:{QUERY_TIMEOUT_S}];\n"
        f"(node{around};way{around};)->.nw;\n"
        f"relation{around}->.nr;\n"
        f"is_in({la},{lo})->.a;\n"
        "way(pivot.a)->.ew;\n"
        "relation(pivot.a)->.er;\n"
        ".nw out tags geom;\n"
        ".nr out tags bb;\n"
        f'make section name="{ENCLOSING}";\nout;\n'
        ".ew out tags bb;\n"
        f".ew out ids {geom};\n"
        ".er out tags bb;"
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
    """Parse Overpass JSON (str/bytes/dict) → list of interesting features.

    Elements after a ``section`` marker are tagged ``_section = "enclosing"``,
    the others ``"nearby"``. Repeated outputs of the same element (``out tags bb``
    + ``out ids geom``) are merged, keeping the full ``bounds``. An element that
    is both nearby and enclosing is kept once, as nearby (like a building that
    was clicked inside, close to its outline).
    """
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8")
    data = json.loads(payload) if isinstance(payload, str) else payload
    remark = data.get("remark") or ""
    section = NEARBY
    merged = {}
    for e in data.get("elements", []):
        if e.get("type") == "section":
            section = (e.get("tags") or {}).get("name", ENCLOSING)
            continue
        key = (e.get("type"), e.get("id"))
        old = merged.get(key)
        if old is None:
            merged[key] = dict(e, _section=section)
            continue
        new = dict(e)
        if "geometry" in new and "bounds" in old:
            new.pop("bounds", None)  # clipped-geometry bounds are not the real extent
        sec = NEARBY if NEARBY in (old["_section"], section) else section
        both = old.get("_enclosing", False) or (
            {old["_section"], section} == {NEARBY, ENCLOSING})
        merged[key] = {**old, **new, "_section": sec, "_enclosing": both}
    elements = [f for f in merged.values() if is_interesting(f)]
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
    """osm.org order: nearby first, then enclosing areas by bounding-box size.

    Nearby: nodes → ways → relations, each by id (Overpass output order, as
    shown by osm.org). Enclosing: smallest bounding box first (building →
    residential area → district → … → country).
    """
    nearby, enclosing = group_features(features)
    seen, out = set(), []
    for f in nearby + enclosing:
        if feature_key(f) not in seen:
            seen.add(feature_key(f))
            out.append(f)
    return out


_TYPE_ORDER = {"node": 0, "way": 1, "relation": 2}


def group_features(features):
    """Split into (nearby, enclosing) lists, both sorted like osm.org.

    A feature that is both (e.g. the clicked building) appears in both lists.
    """
    nearby = [f for f in features if f.get("_section", NEARBY) == NEARBY]
    enclosing = [f for f in features
                 if f.get("_section") == ENCLOSING or f.get("_enclosing")]
    nearby.sort(key=lambda f: (_TYPE_ORDER.get(f.get("type"), 3), f.get("id", 0)))
    enclosing.sort(key=_bbox_area)
    return nearby, enclosing


# ── Labels (port of osm.org feature_label.js, English prefixes) ──────────────

# keys that act as "prefix groups" in osm.org (geocoder.search_osm_nominatim.prefix)
_PREFIX_KEYS = [
    "aeroway", "amenity", "boundary", "bridge", "building", "club", "craft",
    "emergency", "healthcare", "highway", "historic", "landuse", "leisure",
    "man_made", "military", "mountain_pass", "natural", "office", "place",
    "power", "public_transport", "railway", "shop", "sport", "tourism",
    "tunnel", "waterway",
]
# a few exact mappings where osm.org's wording differs from the title-cased value
_PREFIX_EXACT = {
    ("building", "yes"): "Building",
    ("highway", "footway"): "Footpath",
    ("highway", "residential"): "Residential Road",
    ("highway", "service"): "Service Road",
    ("highway", "unclassified"): "Unclassified Road",
    ("highway", "primary"): "Primary Road",
    ("highway", "secondary"): "Secondary Road",
    ("highway", "tertiary"): "Tertiary Road",
    ("highway", "bus_stop"): "Bus Stop",
    ("landuse", "residential"): "Residential Area",
    ("landuse", "grass"): "Grass",
    ("boundary", "political"): "Electoral Boundary",
    ("boundary", "timezone"): "Timezone",
    ("amenity", "doctors"): "Doctors",
    ("shop", "optician"): "Optician",
    ("place", "plateau"): "Plateau",
}
_TYPE_LABELS = {"node": "Node", "way": "Way", "relation": "Relation"}


def feature_prefix(feature):
    tags = feature.get("tags") or {}
    if tags.get("boundary") == "administrative" and tags.get("admin_level"):
        return f"Administrative Boundary (Level {tags['admin_level']})"
    for k, v in tags.items():
        if (k, v) in _PREFIX_EXACT:
            return _PREFIX_EXACT[(k, v)]
    for k, v in tags.items():
        if k in _PREFIX_KEYS and v:
            return v[:1].upper() + v[1:].replace("_", " ")
    return _TYPE_LABELS.get(feature.get("type"), str(feature.get("type", "")).capitalize())


def feature_name(feature):
    tags = feature.get("tags") or {}
    for k in ("name", "ref", "addr:housename"):
        if tags.get(k):
            return tags[k]
    if tags.get("addr:housenumber") and tags.get("addr:street"):
        return f"{tags['addr:housenumber']} {tags['addr:street']}"
    return f"#{feature.get('id', '?')}"


def get_feature_display_name(feature):
    """osm.org-style label, e.g. ``Pharmacy Słoneczna (node 123)``."""
    prefix, name = feature_prefix(feature), feature_name(feature)
    ident = f"{feature.get('type', '?')} {feature.get('id', '?')}"
    if name.startswith("#"):
        return f"{prefix} {name} ({feature.get('type', '?')})"
    return f"{prefix} {name} ({ident})"


def feature_key(feature):
    """Identity of an OSM element: (type, id)."""
    return feature.get("type"), feature.get("id")
