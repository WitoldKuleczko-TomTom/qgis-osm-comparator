# -*- coding: utf-8 -*-
import os
import urllib.parse

from qgis.core import Qgis
from qgis.PyQt.QtGui import QIcon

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
from .osm_history_client import history_url, parse_history
from .overpass_client import (
    OVERPASS_ENDPOINTS, build_query, build_relation_geometry_query, feature_key,
    get_feature_display_name, parse_response, sort_features,
)
from .ui_common import band_color, esc

_LEVEL_INFO = getattr(Qgis, "MessageLevel", Qgis).Info
_LEVEL_WARNING = getattr(Qgis, "MessageLevel", Qgis).Warning
_LEVEL_CRITICAL = getattr(Qgis, "MessageLevel", Qgis).Critical


def _overpass_request(query):
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")
    return HttpRequest(OVERPASS_ENDPOINTS, post_data=data)


class OSMFeatureComparator:
    """Main plugin class (controller) for OSM Feature Comparator."""

    PLUGIN_NAME = "OSM Feature Comparator"

    def __init__(self, iface):
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.map_tool = None
        self.action = None

        self._features = []         # confirmed OSM feature dicts (comparison columns)
        self._request = None        # in-flight Overpass / history HttpRequest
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

    # ── Canvas click → Overpass ──────────────────────────────────────────────

    def _on_canvas_clicked(self, click):
        if self._request is not None:
            self._push_info("Still loading the previous click… please wait.")
            return
        self._close_selector()  # a new click replaces an open selection list

        click_number = len(self._features) + 1
        self._last_bbox = click.get("bbox")
        self._push_info(
            f"Fetching OSM data for <b>Feature {click_number}</b> "
            f"({click['lat']:.5f}, {click['lon']:.5f}, radius {click['radius']:.0f} m)…"
        )
        req = _overpass_request(build_query(click["lat"], click["lon"], click["radius"]))
        req.succeeded.connect(lambda body: self._on_features_loaded(req, body, click_number, click))
        req.failed.connect(lambda msg: self._on_fetch_error(req, msg))
        self._request = req.start()

    def _finish_request(self, req):
        """True if *req* is the current request (and clears it)."""
        if req is not self._request:
            return False
        self._request = None
        req.deleteLater()
        return True

    def _on_fetch_error(self, req, message):
        if self._finish_request(req):
            self._push_error(f"Overpass API error: {esc(message)}")

    def _on_features_loaded(self, req, body, click_number, click):
        if not self._finish_request(req):
            return
        try:
            features = sort_features(parse_response(body))
        except (ValueError, RuntimeError) as exc:
            self._push_error(f"Could not read the Overpass response: {esc(exc)}")
            return
        if not features:
            self._push_warning(
                f"No tagged OSM features found within {click['radius']:.0f} m of this point. "
                "Zoom in or click closer to a feature."
            )
            return
        if len(features) == 1:
            self._handle_selected_feature(features[0])
        else:
            self._show_feature_selector(features, click_number, click["radius"])

    # ── Feature selector (non-modal) ─────────────────────────────────────────

    def _show_feature_selector(self, features, click_number, radius):
        dlg = FeatureSelectorDialog(
            features, click_number=click_number, radius_m=radius,
            parent=self.iface.mainWindow(),
        )
        dlg.preview_changed.connect(self._on_preview_changed)
        dlg.chosen.connect(self._on_selector_chosen)
        dlg.rejected.connect(self._close_selector)
        self._selector_dialog = dlg
        dlg.show()
        dlg.raise_()

    def _on_preview_changed(self, feature):
        clear_rubber_bands(self.canvas, self._preview_rbs)
        if feature is not None:
            self._preview_rbs = make_rubber_bands(
                self.canvas, feature, band_color(len(self._features))
            )

    def _on_selector_chosen(self, feature):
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
        if feature.get("type") == "relation" and not feature.get("members"):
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
