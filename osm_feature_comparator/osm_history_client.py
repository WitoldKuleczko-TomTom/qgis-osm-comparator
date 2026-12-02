# -*- coding: utf-8 -*-
"""OSM REST API history helpers — pure functions (no QGIS / Qt imports).

Endpoint: GET https://api.openstreetmap.org/api/0.6/{type}/{id}/history.json
Network I/O lives in ``net.py``.
"""
import json

OSM_API_URL = "https://api.openstreetmap.org/api/0.6"
OSM_WEB_URL = "https://www.openstreetmap.org"

_VALID_TYPES = ("node", "way", "relation")


def history_url(osm_type, osm_id):
    if osm_type not in _VALID_TYPES:
        raise ValueError(f"Unsupported OSM element type: {osm_type!r}")
    return f"{OSM_API_URL}/{osm_type}/{int(osm_id)}/history.json"


def element_url(osm_type, osm_id):
    return f"{OSM_WEB_URL}/{osm_type}/{osm_id}"


def changeset_url(changeset):
    return f"{OSM_WEB_URL}/changeset/{changeset}"


def parse_history(payload):
    """Parse history JSON → versions sorted ascending, each with a ``tags`` dict."""
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8")
    data = json.loads(payload) if isinstance(payload, str) else payload
    elements = list(data.get("elements", []))
    for e in elements:
        if not isinstance(e.get("tags"), dict):
            e["tags"] = {}
    elements.sort(key=lambda e: e.get("version", 0))
    return elements


def version_label(v):
    """Compact label: ``v12 · 2024-05-01 · by user · cs#123 (deleted)``."""
    parts = [f"v{v.get('version', '?')}"]
    ts = (v.get("timestamp") or "")[:10]
    if ts:
        parts.append(ts)
    if v.get("user"):
        parts.append(f"by {v['user']}")
    if v.get("changeset"):
        parts.append(f"cs#{v['changeset']}")
    label = " · ".join(parts)
    if v.get("visible") is False:
        label += " (deleted)"
    return label
