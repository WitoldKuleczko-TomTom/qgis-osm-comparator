# Test fixtures

Recorded API responses used by the offline tests (`tests/test_pure.py`, `tests/qgis_smoke.py`).

| File | Source | Used for |
|---|---|---|
| `map_droga_150m.json` | OSM API `/api/0.6/map.json`, 150 m box | long road segment found with the bigger box |
| `map_warszawa_pkin.json` | OSM API `/api/0.6/map.json`, city centre | nearby nodes and ways |
| `overpass_click_lodz_retkinia.json` | Overpass, click query at 51.74703732, 19.41271528 | sections and order compared with osm.org |
| `overpass_relation_2414834.json` | Overpass, relation outline query | lazy relation geometry |

Element metadata (`user`, `uid`, `timestamp`, `changeset`, `version`) was removed from the OSM API
responses: the plugin does not use it, and the fixtures should not carry contributor names.

Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), available under the
[Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/).
