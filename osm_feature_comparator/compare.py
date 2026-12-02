# -*- coding: utf-8 -*-
"""Pure tag-comparison logic (no QGIS / Qt imports — unit-testable).

Feature comparison statuses (one per key):
    MATCH    – key present in every feature, identical value everywhere
    SAME     – key present in ≥2 (but not all) features, identical where present
    DIFF     – key present in ≥2 features, values differ
    UNIQUE   – key present in exactly one feature

History comparison statuses (newer vs older version):
    MATCH, CHANGED, ADDED (only in newer), REMOVED (only in older)
"""
import csv
import io

MATCH = "match"
SAME = "same"
DIFF = "diff"
UNIQUE = "unique"

CHANGED = "changed"
ADDED = "added"
REMOVED = "removed"


def classify_feature_tags(tags_list):
    """Classify every key across *tags_list* (one tag dict per feature).

    Returns a list of dicts sorted by key::

        {"key": str, "values": [str|None, ...], "status": str,
         "only_idx": int|None, "is_difference": bool}
    """
    n = len(tags_list)
    all_keys = sorted(set().union(*[set(t) for t in tags_list])) if tags_list else []
    rows = []
    for key in all_keys:
        values = [t.get(key) for t in tags_list]
        present = [v for v in values if v is not None]
        distinct = set(present)
        only_idx = None
        if len(present) == 1:
            status = UNIQUE
            only_idx = next(i for i, v in enumerate(values) if v is not None)
        elif len(distinct) > 1:
            status = DIFF
        elif len(present) == n:
            status = MATCH
        else:
            status = SAME
        rows.append({
            "key": key,
            "values": values,
            "status": status,
            "only_idx": only_idx,
            "is_difference": status != MATCH,
        })
    return rows


def feature_stats(rows, n):
    """Return {"total", "match", "diff", "partial"} for classified *rows*.

    ``partial`` = keys not present in all *n* features; ``diff`` = present in
    all but with differing values (same semantics as earlier versions).
    """
    s = {"total": len(rows), "match": 0, "diff": 0, "partial": 0}
    for r in rows:
        present = sum(v is not None for v in r["values"])
        if present < n:
            s["partial"] += 1
        elif r["status"] == MATCH:
            s["match"] += 1
        else:
            s["diff"] += 1
    return s


def classify_history_tags(newer, older):
    """Classify keys between two versions' tag dicts (newer vs older)."""
    newer = newer or {}
    older = older or {}
    rows = []
    for key in sorted(set(newer) | set(older)):
        if key in newer and key in older:
            status = MATCH if newer[key] == older[key] else CHANGED
        elif key in newer:
            status = ADDED
        else:
            status = REMOVED
        rows.append({
            "key": key,
            "values": [newer.get(key), older.get(key)],
            "status": status,
            "is_difference": status != MATCH,
        })
    return rows


def history_stats(rows):
    s = {"total": len(rows), MATCH: 0, CHANGED: 0, ADDED: 0, REMOVED: 0}
    for r in rows:
        s[r["status"]] += 1
    return s


def to_delimited(headers, rows, delimiter=","):
    """Serialise *headers* + *rows* (lists of str|None) to CSV/TSV text."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow(["" if v is None else v for v in row])
    return buf.getvalue()
