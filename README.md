# OSM Feature Comparator — QGIS Plugin

A QGIS plugin (QGIS 3.22+ and QGIS 4 / Qt6) for comparing OpenStreetMap feature tags by clicking directly on the map canvas.

---

## Features

### 🗺️ Click-to-select OSM features
Each click starts **two lookups in parallel**:
- **Fast (≈0.3 s):** the OSM API `map` call for a small box around the click. Distances to way *segments* and point-in-polygon tests are computed locally, so nearby nodes, roads, buildings and their relations appear almost instantly. If the small box is empty, it is retried with a 150 m box to catch long segments.
- **Complete (background):** the **Overpass API**, the same query as osm.org "Query Features". Public servers often need 30–60 s. Its results (enclosing landuse, boundaries, …) are added to the already open list.

A progress bar with **Cancel** is shown in the message bar, and a new click replaces the running search. The Overpass query uses two strategies:
- `around:R` finds nearby tagged nodes, ways and relations by distance to their geometry, so a click mid-segment on a road works. **R uses the osm.org formula** `10 × 1.5^(19 − zoom)` m (zoom derived from the canvas resolution, clamped to 1–100 m).
- `is_in` + `pivot` finds enclosing areas: buildings, parks, landuse, administrative boundaries.

Results are shown like on osm.org, in two sections. **Nearby features** are listed as nodes, then ways, then relations. **Enclosing features** are sorted by size, smallest first (building → residential area → district → … → country). Labels follow osm.org, e.g. *Pharmacy Słoneczna*, *Administrative Boundary (Level 10) Retkinia*. Features with only "uninteresting" tags (`source`, `created_by`, …) are hidden. If there are several, a **non-blocking selection dialog** opens: the canvas stays interactive, each list item is **previewed live** on the canvas, and clicking the map again starts a new search.

### 🔦 Canvas highlighting
Every selected feature is highlighted with a rubber band in the colour of its table column.

| Feature type | Highlight |
|---|---|
| Node | Circle |
| Way | Line; polygon only for closed *area* features (building, landuse, `area=yes`…). Roundabouts stay lines |
| Relation | Bounding box immediately, then the real outline (clipped to the view) loaded in the background |

Highlights follow a change of project CRS and are removed when the plugin is closed or a new comparison starts.

### 📊 Multi-feature comparison table
Compare **N features side-by-side**:

| Colour | Meaning |
|---|---|
| 🟢 Green | Identical value (wherever the key is present) |
| 🟡 Yellow | Values differ |
| Feature colour | Key unique to one feature |
| ⬜ Light grey | Key absent in this feature |

Toolbar above the table: **text filter**, **Show differences only**, **Copy** (tab-separated, pastes into Excel) and **Export CSV…** (UTF-8). Each feature header links to osm.org and has a **🕓 History** button. Use **➕ Add feature** to add more columns.

### 🕓 Version history
Press **🕓 History**, or select an already-compared element again. The full history is loaded from the OSM REST API. **Pick any two versions** (default: latest and previous). Each version links to its changeset on osm.org.

| Colour | Meaning |
|---|---|
| 🟢 Green | Unchanged |
| 🟡 Yellow | Value changed |
| 🔴 Pink | Added in the newer version |
| 🔵 Blue | Removed in the newer version |

### ⚡ Networking
All requests go through `QgsNetworkAccessManager`:
- they are asynchronous and cancellable;
- an overloaded overpass-api.de ("502 at capacity") is retried with back-off before the mirrors (maps.mail.ru, kumi, private.coffee);
- they use the **QGIS proxy/SSL settings**;
- on HTTP 429/5xx or a timeout the next attempt or mirror is tried automatically.

---

## Installation

1. Build the ZIP (or download it from a GitHub release):
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\build_zip.ps1
   ```
   This produces `build\osm_feature_comparator-<version>.zip`.
2. **Upgrading from ≤ 0.6.x:** older versions were installed as separate plugins named `osm_feature_comparator_v…`. Uninstall them first in **Plugins → Manage and Install Plugins → Installed**.
3. Go to **Plugins → Manage and Install Plugins → Install from ZIP** and select the ZIP.
4. The plugin appears in the **Web** menu and on the toolbar.

## How to use

1. Click the **OSM Feature Comparator** toolbar button.
2. Click on the map. If several features are found, browse the list (live preview) and confirm with **OK** or a double-click.
3. Click a second feature. The comparison table opens.
4. Optional: **➕ Add feature**, **🔄 New comparison**, or **🕓 History**.
5. **Close**, or switching to another map tool, turns the plugin off and clears the highlights.

---

## Development

```
osm_feature_comparator/   plugin source (the only copy; version lives in metadata.txt)
  plugin.py               controller: tool lifecycle, requests, dialogs, highlights
  net.py                  async HTTP (QgsNetworkAccessManager, endpoint fallback, User-Agent)
  osm_api_client.py       fast nearby lookup: OSM API /map + local distance tests (pure Python)
  overpass_client.py      Overpass query building / parsing / sorting (pure Python)
  osm_history_client.py   OSM API history URL / parsing (pure Python)
  compare.py              tag classification, statistics, CSV/TSV (pure Python)
  highlight.py            rubber bands (QgsGeometry + setToGeometry)
  map_tool.py             click tool (left click only, zoom-dependent radius)
  ui_common.py            colours, legend, filterable/exportable TagTable
  *_dialog.py             selector, comparison, history dialogs
tests/test_pure.py        unit tests, no QGIS needed
tests/qgis_smoke.py       headless test inside QGIS (plugin lifecycle, dialogs, highlights, network)
tests/qgis_e2e_click.py   live click timing (OSM API + Overpass) inside headless QGIS
scripts/build_zip.ps1     builds the installable ZIP
```

Run the tests:
```powershell
python -m unittest discover -s tests
```
```powershell
$env:QT_QPA_PLATFORM = "offscreen"; & "C:\Program Files\QGIS 4.2.3\bin\python-qgis.bat" tests\qgis_smoke.py --network
```

Release: bump `version=` and `changelog=` in `metadata.txt`, commit, tag `vX.Y.Z`, build the ZIP, and attach it to a GitHub release. ZIPs are not committed.

## Version history

| Version | Highlights |
|---|---|
| **1.0** | Selection list in ~0.3 s (OSM API) with Overpass in the background; QGIS network stack and mirror fallback; real relation outlines; zoom-dependent radius; filter/copy/CSV; any-two-versions history; QGIS 4 / Qt6; many fixes (see `metadata.txt` changelog) |
| 0.6.1.2 | Bounding-box fallback for relations; non-blocking selector |
| 0.6.1.1 | Live preview in the selector dialog |
| 0.6.1 | Canvas highlights (`QgsRubberBand`) |
| 0.5.0 | SemVer; Close on the history dialog fully deactivates the plugin |
| v1–v4 | OSM API → Overpass `around` → `is_in` → multi-feature + history |

## Requirements

- QGIS 3.22 or newer (QGIS 4.x supported)
- Internet access (Overpass API and OSM REST API)

## License

Proprietary, for internal use at TomTom only. See [LICENSE](LICENSE).
Map data © OpenStreetMap contributors (ODbL 1.0).
