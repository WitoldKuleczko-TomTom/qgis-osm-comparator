# -*- coding: utf-8 -*-
"""Fast "nearby features" lookup via the OSM API ``/map`` call — pure Python.

Overpass (public servers) often needs 30–60 s per query; the OSM API ``map``
call for a ~100 m box answers in well under a second. It returns every node in
the box, every way using one of those nodes (with ALL its nodes) and the
relations referencing them, so we can filter locally:

  * tagged nodes within *radius* of the click,
  * tagged ways with a *segment* within *radius* (not only a vertex),
  * closed area ways (buildings, landuse, …) that contain the click,
  * relations that have such a node/way as a member, or a closed outer member
    way containing the click.

Limits (covered by the Overpass phase that runs in parallel): ways whose
nearest vertices are all outside the box (very long segments) and large
enclosing areas (admin boundaries, big landuse polygons).

Output dicts use the same shape as Overpass ``out geom`` so the rest of the
plugin does not care where a feature came from.
"""
import json
import math

from .overpass_client import ENCLOSING, NEARBY, is_area, is_interesting

OSM_API_MAP_URL = "https://api.openstreetmap.org/api/0.6/map.json"

MIN_HALF_SIZE_M = 40.0
MAX_HALF_SIZE_M = 150.0
FALLBACK_HALF_SIZE_M = 150.0  # second try when the small box finds nothing (long segments)

_M_PER_DEG_LAT = 110_540.0
_M_PER_DEG_LON_EQ = 111_320.0


def bbox_half_size(radius_m):
    """Half-size of the query box: room for segments ending outside the radius."""
    return max(MIN_HALF_SIZE_M, min(MAX_HALF_SIZE_M, 4.0 * float(radius_m)))


def map_url(lat, lon, radius_m, half_size_m=None):
    h = half_size_m if half_size_m is not None else bbox_half_size(radius_m)
    dlat = h / _M_PER_DEG_LAT
    dlon = h / (_M_PER_DEG_LON_EQ * max(0.01, math.cos(math.radians(lat))))
    w, s, e, n = lon - dlon, lat - dlat, lon + dlon, lat + dlat
    return f"{OSM_API_MAP_URL}?bbox={w:.7f},{s:.7f},{e:.7f},{n:.7f}"


class _LocalProj:
    """Equirectangular projection to metres around the click (accurate at ~100 m)."""

    def __init__(self, lat0, lon0):
        self.lat0, self.lon0 = lat0, lon0
        self.kx = _M_PER_DEG_LON_EQ * math.cos(math.radians(lat0))

    def xy(self, lat, lon):
        return (lon - self.lon0) * self.kx, (lat - self.lat0) * _M_PER_DEG_LAT


def _seg_dist(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    cx, cy = ax + t * dx, ay + t * dy
    return math.hypot(px - cx, py - cy)


def polyline_distance(pts_xy):
    """Distance from the origin (click) to a polyline given in local metres."""
    if not pts_xy:
        return math.inf
    if len(pts_xy) == 1:
        return math.hypot(*pts_xy[0])
    return min(_seg_dist(0.0, 0.0, *pts_xy[i], *pts_xy[i + 1]) for i in range(len(pts_xy) - 1))


def contains_origin(ring_xy):
    """Ray casting: does the closed ring contain the origin (click)?"""
    inside = False
    n = len(ring_xy)
    for i in range(n):
        x1, y1 = ring_xy[i]
        x2, y2 = ring_xy[(i + 1) % n]
        if (y1 > 0) != (y2 > 0):
            x = x1 + (0 - y1) * (x2 - x1) / (y2 - y1)
            if x > 0:
                inside = not inside
    return inside


def _bounds(geometry):
    lats = [p["lat"] for p in geometry]
    lons = [p["lon"] for p in geometry]
    return {"minlat": min(lats), "minlon": min(lons), "maxlat": max(lats), "maxlon": max(lons)}


def parse_map(payload, lat, lon, radius_m):
    """Parse an OSM API ``map.json`` response → tagged features near (lat, lon)."""
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8")
    data = json.loads(payload) if isinstance(payload, str) else payload
    elements = data.get("elements", [])
    proj = _LocalProj(lat, lon)

    nodes = {}
    ways, relations = [], []
    for e in elements:
        t = e.get("type")
        if t == "node" and e.get("lat") is not None:
            nodes[e["id"]] = e
        elif t == "way":
            ways.append(e)
        elif t == "relation":
            relations.append(e)

    result = []
    hit_nodes, hit_ways = set(), set()
    way_geom, way_xy = {}, {}

    for n in nodes.values():
        if is_interesting(n) and math.hypot(*proj.xy(n["lat"], n["lon"])) <= radius_m:
            result.append({"type": "node", "id": n["id"], "lat": n["lat"],
                           "lon": n["lon"], "tags": n["tags"], "_section": NEARBY})
            hit_nodes.add(n["id"])

    enclosing_ways = set()
    for w in ways:
        refs = w.get("nodes") or []
        geom = [{"lat": nodes[r]["lat"], "lon": nodes[r]["lon"]} for r in refs if r in nodes]
        if len(geom) != len(refs) or len(geom) < 2:
            continue  # incomplete way (should not happen with the map call)
        xy = [proj.xy(p["lat"], p["lon"]) for p in geom]
        way_geom[w["id"]], way_xy[w["id"]] = geom, xy
        closed = refs[0] == refs[-1] and len(refs) >= 4
        if closed and contains_origin(xy[:-1]):
            enclosing_ways.add(w["id"])
        if not is_interesting(w):
            continue
        near = polyline_distance(xy) <= radius_m
        inside = w["id"] in enclosing_ways and is_area(w["tags"], True)
        if near or inside:
            result.append({"type": "way", "id": w["id"], "tags": w["tags"],
                           "geometry": geom, "bounds": _bounds(geom),
                           "_section": NEARBY if near else ENCLOSING,
                           "_enclosing": near and inside})
            hit_ways.add(w["id"])

    for r in relations:
        if not is_interesting(r):
            continue
        members = r.get("members") or []
        near = any(
            (m.get("type") == "node" and m.get("ref") in hit_nodes)
            or (m.get("type") == "way" and m.get("ref") in hit_ways
                and m.get("ref") not in enclosing_ways)
            for m in members
        )
        inside = any(
            m.get("type") == "way" and m.get("ref") in enclosing_ways
            and m.get("role") in ("outer", "")
            for m in members
        )
        if not (near or inside):
            continue
        out_members = []
        for m in members:
            mm = {"type": m.get("type"), "ref": m.get("ref"), "role": m.get("role", "")}
            if m.get("type") == "way" and m.get("ref") in way_geom:
                mm["geometry"] = way_geom[m["ref"]]
            out_members.append(mm)
        result.append({"type": "relation", "id": r["id"], "tags": r["tags"],
                       "members": out_members, "_partial_members": True,
                       "_section": NEARBY if near else ENCLOSING,
                       "_enclosing": near and inside})
    return result
