# -*- coding: utf-8 -*-
import os
import urllib.parse

from qgis.core import Qgis
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QProgressBar, QPushButton
from qgis.gui import QgsMessageBar

try:  # Qt6 (QGIS 4) moved QAction to QtGui
    from qgis.PyQt.QtGui import QAction
except ImportError:  # pragma: no cover - Qt5
    from qgis.PyQt.QtWidgets import QAction

from .comparison_dialog import ComparisonDialog
from .feature_selector_dialog import FeatureSelectorDialog
from .highlight import clear_rubber_bands, make_rubber_bands
from .history_dialog import HistoryComparisonDialog
from .map_tool import OSMClickTool
from .net import HttpRequest
from .osm_api_client import FALLBACK_HALF_SIZE_M, map_url, parse_map
from .osm_history_client import history_url, parse_history
from .overpass_client import (
    OVERPASS_ATTEMPT_TIMEOUT_MS, OVERPASS_ENDPOINTS, OVERPASS_RETRY_DELAY_MS,
    build_query, build_relation_geometry_query, feature_key,
    get_feature_display_name, parse_response, sort_features,
)
from .ui_common import band_color, esc

_LEVEL_INFO = getattr(Qgis, "MessageLevel", Qgis).Info
_LEVEL_WARNING = getattr(Qgis, "MessageLevel", Qgis).Warning
_LEVEL_CRITICAL = getattr(Qgis, "MessageLevel", Qgis).Critical


FAST_TIMEOUT_MS = 15_000


def _overpass_request(query):
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")
    return HttpRequest(
        OVERPASS_ENDPOINTS, post_data=data,
        timeout_ms=OVERPASS_ATTEMPT_TIMEOUT_MS, retry_delay_ms=OVERPASS_RETRY_DELAY_MS,
    )


class _ClickSearch:
    """State of one map click: fast OSM API lookup + slow Overpass query."""

    def __init__(self, click, number):
        self.click = click
        self.number = number
        self.found = {}          # feature_key -> feature dict (merged from both sources)
        self.fast = None         # HttpRequest (OSM API /map)
        self.slow = None         # HttpRequest (Overpass)
        self.fast_half = None    # box half-size used by the current fast attempt
        self.fast_done = False
        self.slow_done = False
        self.slow_error = ""

    @property
    def done(self):
        return self.fast_done and self.slow_done

    def merge(self, features, prefer_new):
        for f in features:
            k = feature_key(f)
            old = self.found.get(k)
            if old is None:
                self.found[k] = f
            else:  # keep keys from both (e.g. OSM API members + Overpass bounds)
                merged = {**old, **f} if prefer_new else {**f, **old}
                secs = {old.get("_section"), f.get("_section")}
                if "nearby" in secs:
                    merged["_section"] = "nearby"
                    merged["_enclosing"] = (
                        "enclosing" in secs or old.get("_enclosing") or f.get("_enclosing")
                    )
                self.found[k] = merged

    def cancel(self):
        for req in (self.fast, self.slow):
            if req is not None:
                req.cancel()
                req.deleteLater()
        self.fast = self.slow = None


class OSMFeatureComparator:
    """Main plugin class (controller) for OSM Feature Comparator."""

    PLUGIN_NAME = "OSM Feature Comparator"

    def __init__(self, iface):
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.map_tool = None
        self.action = None

        self._features = []         # confirmed OSM feature dicts (comparison columns)
        self._request = None        # in-flight history HttpRequest
        self._search = None         # _ClickSearch of the current click
        self._progress_item = None  # message-bar item with a busy indicator
        self._geom_requests = []    # lazy relation-outline requests
        self._rubber_bands = {}     # feature_key → [QgsRubberBand] (persistent)
        self._preview_rbs = []      # selector-dialog preview
        self._selector_dialog = None
        self._last_bbox = None

    # ── QGIS lifecycle ───────────────────────────────────────────────────────

    def initGui(self):
        icon_path = os.path.join(os.path.dirname(__file__), "resources", "icon.svg")
        self.action = QAction(QIcon(icon_path), self.PLUGIN_NAME, self.iface.mainWindow())
        self.action.setCheckable(True)
        self.action.setToolTip(
            "OSM Feature Comparator\n"
            "Click on the map to compare OpenStreetMap features.\n"
            "Select the same element again to view its version history."
        )
        self.action.triggered.connect(self._on_action_triggered)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToWebMenu(self.PLUGIN_NAME, self.action)
        self.canvas.destinationCrsChanged.connect(self._redraw_rubber_bands)

    def unload(self):
        self._shutdown()
        try:
            self.canvas.destinationCrsChanged.disconnect(self._redraw_rubber_bands)
        except (TypeError, RuntimeError):
            pass
        self.iface.removeToolBarIcon(self.action)
        self.iface.removePluginWebMenu(self.PLUGIN_NAME, self.action)
        self.action.deleteLater()
        self.action = None

    # ── Tool lifecycle ───────────────────────────────────────────────────────

    def _on_action_triggered(self, checked):
        self._shutdown()
        if checked:
            self._activate_tool()

    def _activate_tool(self):
        """Attach the click tool; keeps _features (caller resets if needed)."""
        if self.map_tool is None:
            self.map_tool = OSMClickTool(self.canvas)
            self.map_tool.clicked.connect(self._on_canvas_clicked)
            self.map_tool.deactivated.connect(self._on_tool_deactivated)
        self.canvas.setMapTool(self.map_tool)
        self._set_action_checked(True)
        self._push_info(
            f"Click on the map to select <b>Feature {len(self._features) + 1}</b> "
            "from OpenStreetMap."
        )

    def _deactivate_tool(self):
        tool, self.map_tool = self.map_tool, None
        if tool is not None:
            try:
                tool.clicked.disconnect(self._on_canvas_clicked)
                tool.deactivated.disconnect(self._on_tool_deactivated)
            except (TypeError, RuntimeError):
                pass
            self.canvas.unsetMapTool(tool)
        self._set_action_checked(False)

    def _on_tool_deactivated(self):
        """The user switched to another map tool → full, clean shutdown."""
        self.map_tool = None
        self._shutdown()

    def _shutdown(self):
        """Cancel everything, close the selector, clear highlights, reset state."""
        self._cancel_requests()
        self._close_selector()
        self._clear_rubber_bands()
        self._features = []
        self._deactivate_tool()

    def _set_action_checked(self, state):
        if self.action is not None:
            self.action.setChecked(state)

    def _cancel_requests(self):
        self._cancel_search()
        if self._request is not None:
            self._request.cancel()
            self._request.deleteLater()
            self._request = None
        for req in self._geom_requests:
            req.cancel()
            req.deleteLater()
        self._geom_requests = []

    def _close_selector(self):
        dlg, self._selector_dialog = self._selector_dialog, None
        clear_rubber_bands(self.canvas, self._preview_rbs)
        if dlg is None:
            return
        for signal in (dlg.preview_changed, dlg.chosen, dlg.rejected):
            try:
                signal.disconnect()
            except (TypeError, RuntimeError):
                pass
        try:
            dlg.close()
        except RuntimeError:  # already deleted (WA_DeleteOnClose)
            pass

    # ── Canvas click → OSM API (fast) + Overpass (slow), in parallel ────────

    def _on_canvas_clicked(self, click):
        # a new click replaces any running search and an open selection list
        self._cancel_search()
        self._close_selector()

        search = _ClickSearch(click, len(self._features) + 1)
        self._search = search
        self._last_bbox = click.get("bbox")
        self._show_progress(
            f"Searching OSM for <b>Feature {search.number}</b> "
            f"({click['lat']:.5f}, {click['lon']:.5f}, radius {click['radius']:.0f} m)…"
        )
        self._start_fast(search)
        req = _overpass_request(
            build_query(click["lat"], click["lon"], click["radius"], click.get("bbox"))
        )
        req.succeeded.connect(lambda body: self._on_slow_loaded(search, body))
        req.failed.connect(lambda msg: self._on_slow_failed(search, msg))
        search.slow = req.start()

    def _start_fast(self, search, half_size=None):
        c = search.click
        search.fast_half = half_size
        req = HttpRequest([map_url(c["lat"], c["lon"], c["radius"], half_size)],
                          timeout_ms=FAST_TIMEOUT_MS)
        req.succeeded.connect(lambda body: self._on_fast_loaded(search, req, body))
        req.failed.connect(lambda _msg: self._on_fast_done(search))
        search.fast = req.start()

    def _on_fast_loaded(self, search, req, body):
        if search is not self._search:
            return
        c = search.click
        try:
            features = parse_map(body, c["lat"], c["lon"], c["radius"])
        except (ValueError, KeyError, TypeError):
            features = []
        if not features and search.fast_half is None:
            # nothing in the small box: long segments may have vertices further away
            req.deleteLater()
            self._start_fast(search, FALLBACK_HALF_SIZE_M)
            return
        search.merge(features, prefer_new=False)
        self._on_fast_done(search)

    def _on_fast_done(self, search):
        if search is not self._search:
            return
        search.fast_done = True
        self._update_search(search)

    def _on_slow_loaded(self, search, body):
        if search is not self._search:
            return
        try:
            search.merge(parse_response(body), prefer_new=True)
        except (ValueError, RuntimeError) as exc:
            search.slow_error = str(exc)
        search.slow_done = True
        self._update_search(search)

    def _on_slow_failed(self, search, message):
        if search is not self._search:
            return
        search.slow_done = True
        search.slow_error = message
        self._update_search(search)

    @staticmethod
    def _search_status(search):
        if search.slow_error:
            return (f"⚠ Overpass unavailable ({search.slow_error}) — showing nearby "
                    "features from the OSM API only (no enclosing areas / boundaries).")
        return "✓ Search complete."

    def _update_search(self, search):
        features = sort_features(list(search.found.values()))
        radius = search.click["radius"]

        if self._selector_dialog is not None:
            self._selector_dialog.set_features(
                features, loading=not search.slow_done, status=self._search_status(search)
            )
        elif features:
            if search.done and len(features) == 1:
                self._end_search()
                self._handle_selected_feature(features[0])
                return
            self._clear_progress()
            self._show_feature_selector(features, search.number, radius,
                                        loading=not search.slow_done)
            if search.slow_done:
                self._selector_dialog.set_features(features, loading=False,
                                                   status=self._search_status(search))
        elif search.done:
            self._end_search()
            if search.slow_error:
                self._push_error(
                    "No nearby features found and Overpass is unavailable: "
                    f"{esc(search.slow_error)}"
                )
            else:
                self._push_warning(
                    f"No tagged OSM features found within {radius:.0f} m of this point. "
                    "Zoom in or click closer to a feature."
                )
            return

        if search.done:
            self._end_search()

    def _end_search(self):
        """Stop the current search (results stay in an open selector, if any)."""
        if self._search is not None:
            self._search.cancel()  # also releases finished request objects
        self._search = None
        self._clear_progress()

    def _cancel_search(self):
        self._end_search()

    # ── Progress indicator ───────────────────────────────────────────────────

    def _show_progress(self, text):
        self._clear_progress()
        item = QgsMessageBar.createMessage(self.PLUGIN_NAME, text)
        busy = QProgressBar()
        busy.setRange(0, 0)
        busy.setMaximumWidth(120)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self._cancel_search)
        item.layout().addWidget(busy)
        item.layout().addWidget(cancel)
        self.iface.messageBar().pushWidget(item, _LEVEL_INFO)
        self._progress_item = item

    def _clear_progress(self):
        item, self._progress_item = self._progress_item, None
        if item is not None:
            try:
                self.iface.messageBar().popWidget(item)
            except RuntimeError:
                pass

    # ── Feature selector (non-modal) ─────────────────────────────────────────

    def _show_feature_selector(self, features, click_number, radius, loading=False):
        dlg = FeatureSelectorDialog(
            features, click_number=click_number, radius_m=radius, loading=loading,
            parent=self.iface.mainWindow(),
        )
        dlg.preview_changed.connect(self._on_preview_changed)
        dlg.chosen.connect(self._on_selector_chosen)
        dlg.rejected.connect(self._on_selector_rejected)
        self._selector_dialog = dlg
        dlg.show()
        dlg.raise_()

    def _on_selector_rejected(self):
        self._cancel_search()
        self._close_selector()

    def _on_preview_changed(self, feature):
        clear_rubber_bands(self.canvas, self._preview_rbs)
        if feature is not None:
            self._preview_rbs = make_rubber_bands(
                self.canvas, feature, band_color(len(self._features))
            )

    def _on_selector_chosen(self, feature):
        self._cancel_search()  # the user decided - no need to wait for Overpass
        self._close_selector()
        self._handle_selected_feature(feature)

    # ── Selection handling ───────────────────────────────────────────────────

    def _handle_selected_feature(self, selected):
        if any(feature_key(f) == feature_key(selected) for f in self._features):
            # Same element selected again → version history
            self._deactivate_tool()
            self._fetch_history(selected)
            return

        self._features.append(selected)
        self._add_rubber_band(selected, len(self._features) - 1)
        name = esc(get_feature_display_name(selected))

        if len(self._features) == 1:
            self._push_info(
                f"<b>Feature 1</b> selected: {name}. "
                "Now click on the map to select <b>Feature 2</b>."
            )
        else:
            self._deactivate_tool()
            self._show_comparison()

    # ── Comparison dialog ────────────────────────────────────────────────────

    def _show_comparison(self):
        dialog = ComparisonDialog(self._features, parent=self.iface.mainWindow())
        dialog.exec()
        action = dialog.action
        dialog.deleteLater()

        if action == "add":
            self._activate_tool()
        elif action == "new":
            self._shutdown()
            self._activate_tool()
        elif isinstance(action, tuple) and action[0] == "history":
            self._fetch_history(self._features[action[1]])
        else:  # Close → plugin fully off, highlights cleared
            self._shutdown()

    # ── Version history ──────────────────────────────────────────────────────

    def _fetch_history(self, feature):
        osm_type = feature.get("type", "way")
        osm_id = feature.get("id", 0)
        self._push_info(f"Fetching version history for {esc(osm_type.capitalize())} #{esc(osm_id)}…")
        self._cancel_main_request()
        try:
            url = history_url(osm_type, osm_id)
        except ValueError as exc:
            self._push_error(esc(exc))
            self._resume_after_history()
            return
        req = HttpRequest([url])
        req.succeeded.connect(lambda body: self._on_history_loaded(req, body))
        req.failed.connect(lambda msg: self._on_history_fetch_error(req, msg))
        self._request = req.start()

    def _finish_request(self, req):
        """True if *req* is the current history request (and clears it)."""
        if req is not self._request:
            return False
        self._request = None
        req.deleteLater()
        return True

    def _cancel_main_request(self):
        if self._request is not None:
            self._request.cancel()
            self._request.deleteLater()
            self._request = None

    def _on_history_fetch_error(self, req, message):
        if self._finish_request(req):
            self._push_error(f"Could not load version history: {esc(message)}")
            self._resume_after_history()

    def _on_history_loaded(self, req, body):
        if not self._finish_request(req):
            return
        try:
            versions = parse_history(body)
        except ValueError as exc:
            self._push_error(f"Could not read the history response: {esc(exc)}")
            self._resume_after_history()
            return
        if len(versions) < 2:
            self._push_warning("This element has only one version in OSM — no history to compare.")
            self._resume_after_history()
            return
        dialog = HistoryComparisonDialog(versions, parent=self.iface.mainWindow())
        dialog.exec()
        dialog.deleteLater()
        self._resume_after_history()

    def _resume_after_history(self):
        """Back to the comparison (≥2 features) or shut down completely."""
        if len(self._features) >= 2:
            self._show_comparison()
        else:
            self._shutdown()

    # ── Rubber-band highlighting ─────────────────────────────────────────────

    def _add_rubber_band(self, feature, index):
        key = feature_key(feature)
        clear_rubber_bands(self.canvas, self._rubber_bands.get(key, []))
        self._rubber_bands[key] = make_rubber_bands(self.canvas, feature, band_color(index))
        if feature.get("type") == "relation" and (
            not feature.get("members") or feature.get("_partial_members")
        ):
            self._fetch_relation_outline(feature)

    def _fetch_relation_outline(self, feature):
        """Replace the bbox placeholder with the real outline (clipped to the view)."""
        req = _overpass_request(build_relation_geometry_query(feature["id"], self._last_bbox))

        def done(body):
            self._drop_geom_request(req)
            try:
                elements = parse_response(body)
            except (ValueError, RuntimeError):
                return
            if not elements or not elements[0].get("members"):
                return
            feature["members"] = elements[0]["members"]
            feature.pop("_partial_members", None)
            if any(f is feature for f in self._features):
                self._add_rubber_band(feature, self._features.index(feature))

        req.succeeded.connect(done)
        req.failed.connect(lambda _msg: self._drop_geom_request(req))
        self._geom_requests.append(req.start())

    def _drop_geom_request(self, req):
        if req in self._geom_requests:
            self._geom_requests.remove(req)
        req.deleteLater()

    def _redraw_rubber_bands(self, *_):
        """Canvas CRS changed → rebuild persistent highlights in the new CRS."""
        for i, f in enumerate(self._features):
            key = feature_key(f)
            clear_rubber_bands(self.canvas, self._rubber_bands.get(key, []))
            self._rubber_bands[key] = make_rubber_bands(self.canvas, f, band_color(i))
        clear_rubber_bands(self.canvas, self._preview_rbs)

    def _clear_rubber_bands(self):
        for rbs in self._rubber_bands.values():
            clear_rubber_bands(self.canvas, rbs)
        self._rubber_bands = {}
        clear_rubber_bands(self.canvas, self._preview_rbs)

    # ── Messages ─────────────────────────────────────────────────────────────

    def _push(self, msg, level, duration):
        self.iface.messageBar().pushMessage(self.PLUGIN_NAME, msg, level=level, duration=duration)

    def _push_info(self, msg):
        self._push(msg, _LEVEL_INFO, 6)

    def _push_warning(self, msg):
        self._push(msg, _LEVEL_WARNING, 8)

    def _push_error(self, msg):
        self._push(msg, _LEVEL_CRITICAL, 12)
