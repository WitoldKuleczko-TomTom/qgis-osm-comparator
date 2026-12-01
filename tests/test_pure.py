# -*- coding: utf-8 -*-
"""Unit tests for the QGIS-free modules. Run: python -m unittest discover tests"""
import json
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from osm_feature_comparator import compare as C  # noqa: E402
from osm_feature_comparator import osm_history_client as H  # noqa: E402
from osm_feature_comparator import overpass_client as O  # noqa: E402


class QueryTests(unittest.TestCase):
    def test_no_scientific_notation(self):
        q = O.build_query(0.00001, -0.00002, 10)
        self.assertNotIn("e-", q)
        self.assertIn("0.0000100", q)
        self.assertIn("-0.0000200", q)

    def test_server_side_tag_filter_and_outputs(self):
        q = O.build_query(52.1, 21.0, 7.5, (52.0, 20.9, 52.2, 21.1))
        self.assertIn("(around:7.5,52.1000000,21.0000000)(if:count_tags()>0)", q)
        self.assertIn(".nw out tags geom;", q)
        self.assertIn(".nr out tags bb;", q)
        self.assertIn('make section name="enclosing";', q)
        self.assertIn(".ew out ids geom(52.0000000,20.9000000,52.2000000,21.1000000);", q)
        self.assertLess(q.index("make section"), q.index(".ew out tags bb;"))

    def test_osm_org_radius(self):
        # zoom 19 ↔ ~0.186 m/px at 51.75° → 10 m; zoom 18 → 15 m (osm.org formula)
        mpp19 = 40075016.686 * math.cos(math.radians(51.75)) / (256 * 2 ** 19)
        self.assertAlmostEqual(O.osm_org_radius(51.75, mpp19), 10.0, places=3)
        self.assertAlmostEqual(O.osm_org_radius(51.75, mpp19 * 2), 15.0, places=3)
        self.assertEqual(O.osm_org_radius(51.75, 1000), O.MAX_RADIUS_M)

    def test_relation_geometry_query_bbox(self):
        q = O.build_relation_geometry_query(123, (52.0, 20.0, 53.0, 21.0))
        self.assertIn("relation(123);", q)
        self.assertIn("out body geom(52.0000000,20.0000000,53.0000000,21.0000000);", q)
        self.assertIn("out body geom;", O.build_relation_geometry_query(5, None))

    def test_normalize_bbox(self):
        self.assertEqual(O.normalize_bbox((-100, -200, 100, 200)), (-90.0, -180.0, 90.0, 180.0))
        self.assertIsNone(O.normalize_bbox((1, 1, 1, 2)))
        self.assertIsNone(O.normalize_bbox(None))

    def test_radius(self):
        self.assertEqual(O.clamp_radius(0.1), O.MIN_RADIUS_M)
        self.assertEqual(O.clamp_radius(500), O.MAX_RADIUS_M)
        self.assertAlmostEqual(O.haversine_m(52, 21, 52, 21.001), 68.5, delta=0.5)


class ParseTests(unittest.TestCase):
    def test_parse_filters_untagged(self):
        body = json.dumps({"elements": [
            {"type": "node", "id": 1, "lat": 1, "lon": 2},
            {"type": "node", "id": 2, "lat": 1, "lon": 2, "tags": {"shop": "x"}},
        ]}).encode()
        self.assertEqual([e["id"] for e in O.parse_response(body)], [2])

    def test_runtime_error_raised(self):
        body = json.dumps({"elements": [], "remark": "runtime error: Query timed out"})
        with self.assertRaises(RuntimeError):
            O.parse_response(body)

    def test_split_geometry_on_nulls(self):
        pts = [{"lat": 0, "lon": 0}, {"lat": 1, "lon": 1}, None,
               {"lat": 2, "lon": 2}, None, {"lat": 3, "lon": 3}, {"lat": 4, "lon": 4}]
        self.assertEqual(O.split_geometry(pts), [[(0, 0), (1, 1)], [(3, 3), (4, 4)]])


class AreaAndSortTests(unittest.TestCase):
    def _sq(self, size=1.0):
        return [{"lat": 0, "lon": 0}, {"lat": 0, "lon": size}, {"lat": size, "lon": size},
                {"lat": size, "lon": 0}, {"lat": 0, "lon": 0}]

    def test_is_area(self):
        self.assertTrue(O.is_area({"building": "yes"}, True))
        self.assertFalse(O.is_area({"building": "yes"}, False))
        self.assertFalse(O.is_area({"highway": "primary", "junction": "roundabout"}, True))
        self.assertTrue(O.is_area({"highway": "pedestrian", "area": "yes"}, True))
        self.assertFalse(O.is_area({"natural": "coastline"}, True))
        self.assertTrue(O.is_area({"natural": "wood"}, True))

    def test_closed_way_requires_complete_geometry(self):
        self.assertTrue(O.is_closed_way({"geometry": self._sq()}))
        clipped = self._sq()
        clipped[2] = None
        self.assertFalse(O.is_closed_way({"geometry": clipped}))

    def _lodz(self):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "fixtures", "overpass_click_lodz_retkinia.json")
        with open(path, "rb") as fh:
            return O.parse_response(fh.read())

    def test_sections_like_osm_org(self):
        """51.74703732, 19.41271528 — order compared with osm.org Query Features."""
        nearby, enclosing = O.group_features(self._lodz())
        self.assertEqual([f["id"] for f in nearby], [265827162, 371003345, 372818072])
        names = [O.feature_name(f) for f in enclosing]
        self.assertEqual(names[:4], ["Blok 51A", 'Spółdzielnia Mieszkaniowa "Zagrodniki"',
                                     "Retkinia", "Karolew-Retkinia Wschód"])
        levels = [f["tags"].get("admin_level") for f in enclosing
                  if f["tags"].get("boundary") == "administrative"]
        self.assertEqual(levels[:6], ["10", "11", "9", "8", "6", "7"])  # by size, as osm.org
        self.assertTrue(all("section" != f["type"] for f in nearby + enclosing))

    def test_sort_features_flat_is_unique(self):
        flat = O.sort_features(self._lodz())
        keys = [O.feature_key(f) for f in flat]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(flat[0]["type"], "way")
        self.assertEqual(flat[-1]["tags"].get("boundary"), "timezone")

    def test_uninteresting_only(self):
        body = json.dumps({"elements": [
            {"type": "way", "id": 1, "tags": {"source": "bing"}},
            {"type": "way", "id": 2, "tags": {"source": "bing", "barrier": "fence"}},
        ]})
        self.assertEqual([f["id"] for f in O.parse_response(body)], [2])

    def test_display_name(self):
        f = lambda tags, t="way", i=7: O.get_feature_display_name({"type": t, "id": i, "tags": tags})
        self.assertEqual(f({"amenity": "pharmacy", "name": "Słoneczna"}, "node", 1),
                         "Pharmacy Słoneczna (node 1)")
        self.assertEqual(f({"building": "apartments", "addr:housename": "Blok 51A"}),
                         "Apartments Blok 51A (way 7)")
        self.assertEqual(f({"highway": "footway"}), "Footpath #7 (way)")
        self.assertEqual(f({"boundary": "administrative", "admin_level": "10", "name": "Retkinia"},
                           "relation", 5),
                         "Administrative Boundary (Level 10) Retkinia (relation 5)")
        self.assertEqual(f({"addr:housenumber": "12", "addr:street": "Aleja X"}),
                         "Way 12 Aleja X (way 7)")
        self.assertEqual(O.get_feature_display_name({"type": "node", "id": 1}), "Node #1 (node)")


class CompareTests(unittest.TestCase):
    def test_classify_three_features(self):
        rows = {r["key"]: r for r in C.classify_feature_tags([
            {"a": "1", "b": "x", "c": "1", "u": "q"},
            {"a": "1", "b": "y", "c": "1"},
            {"a": "1", "b": "x"},
        ])}
        self.assertEqual(rows["a"]["status"], C.MATCH)
        self.assertEqual(rows["b"]["status"], C.DIFF)
        self.assertEqual(rows["c"]["status"], C.SAME)
        self.assertEqual(rows["u"]["status"], C.UNIQUE)
        self.assertEqual(rows["u"]["only_idx"], 0)
        self.assertFalse(rows["a"]["is_difference"])
        self.assertTrue(rows["c"]["is_difference"])
        stats = C.feature_stats(list(rows.values()), 3)
        self.assertEqual(stats, {"total": 4, "match": 1, "diff": 1, "partial": 2})

    def test_history(self):
        rows = C.classify_history_tags({"a": "1", "b": "2", "n": "x"}, {"a": "1", "b": "3", "o": "y"})
        self.assertEqual({r["key"]: r["status"] for r in rows},
                         {"a": C.MATCH, "b": C.CHANGED, "n": C.ADDED, "o": C.REMOVED})
        self.assertEqual(C.history_stats(rows)[C.CHANGED], 1)

    def test_delimited(self):
        txt = C.to_delimited(["k", "v"], [["a,b", None], ['q"x', "ż"]])
        self.assertEqual(txt, 'k,v\n"a,b",\n"q""x",ż\n')
        self.assertEqual(C.to_delimited(["k"], [["a"]], "\t"), "k\na\n")


class HistoryClientTests(unittest.TestCase):
    def test_url_validation(self):
        self.assertTrue(H.history_url("way", 5).endswith("/way/5/history.json"))
        with self.assertRaises(ValueError):
            H.history_url("area", 1)

    def test_parse_sorts_and_fills_tags(self):
        body = json.dumps({"elements": [{"version": 2, "tags": {"a": "b"}}, {"version": 1}]})
        v = H.parse_history(body)
        self.assertEqual([x["version"] for x in v], [1, 2])
        self.assertEqual(v[0]["tags"], {})

    def test_version_label(self):
        lbl = H.version_label({"version": 3, "timestamp": "2024-01-02T00:00:00Z",
                               "user": "u", "changeset": 9, "visible": False})
        self.assertEqual(lbl, "v3 · 2024-01-02 · by u · cs#9 (deleted)")


class OsmApiClientTests(unittest.TestCase):
    FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")

    def _load(self, name):
        with open(os.path.join(self.FIX, name), "rb") as fh:
            return fh.read()

    def test_geometry_helpers(self):
        from osm_feature_comparator.osm_api_client import contains_origin, polyline_distance
        # segment passing 5 m from the origin, both vertices 100 m away
        self.assertAlmostEqual(polyline_distance([(-100, 5), (100, 5)]), 5.0)
        self.assertTrue(contains_origin([(-1, -1), (1, -1), (1, 1), (-1, 1)]))
        self.assertFalse(contains_origin([(1, 1), (2, 1), (2, 2), (1, 2)]))

    def test_map_url_box(self):
        from osm_feature_comparator.osm_api_client import bbox_half_size, map_url
        self.assertEqual(bbox_half_size(2), 40.0)
        self.assertEqual(bbox_half_size(100), 150.0)
        url = map_url(52.0, 21.0, 10, 150.0)
        w, s, e, n = (float(x) for x in url.split("bbox=")[1].split(","))
        self.assertAlmostEqual((n - s) * 110540 / 2, 150, delta=1)
        self.assertNotIn("e-", url)

    def test_long_segment_found_with_big_box(self):
        from osm_feature_comparator.osm_api_client import parse_map
        feats = parse_map(self._load("map_droga_150m.json"), 51.96900898, 20.13627291, 10)
        self.assertIn(("way", 1305885201), [(f["type"], f["id"]) for f in feats])

    def test_city_nodes_and_ways(self):
        from osm_feature_comparator.osm_api_client import parse_map
        feats = parse_map(self._load("map_warszawa_pkin.json"), 52.2318, 21.0060, 10)
        types = {f["type"] for f in feats}
        self.assertTrue({"node", "way"} <= types, types)
        for f in feats:
            if f["type"] == "way":
                self.assertGreaterEqual(len(f["geometry"]), 2)
                self.assertIn("bounds", f)


if __name__ == "__main__":
    unittest.main()
