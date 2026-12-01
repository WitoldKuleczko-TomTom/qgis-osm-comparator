# -*- coding: utf-8 -*-
"""Asynchronous HTTP via QgsNetworkAccessManager (replaces QThread + urllib).

Why:
  * honours QGIS network settings (proxy, SSL, auth) — urllib ignored them;
  * truly cancellable (``reply.abort()``) — a QThread blocked in urlopen could
    not be stopped, and dropping its reference crashed QGIS;
  * a cancelled request never emits, so stale results cannot reach the UI;
  * endpoint fallback: on HTTP 429/5xx, timeout or network error the next
    endpoint is tried (public Overpass servers are often "at capacity").
"""
import configparser
import os

from qgis.core import QgsNetworkAccessManager
from qgis.PyQt.QtCore import QByteArray, QObject, QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest


def _plugin_version():
    cfg = configparser.ConfigParser(interpolation=None)
    try:
        cfg.read(os.path.join(os.path.dirname(__file__), "metadata.txt"), encoding="utf-8")
        return cfg.get("general", "version")
    except (configparser.Error, OSError):
        return "dev"


PLUGIN_VERSION = _plugin_version()
USER_AGENT = (
    f"QGIS-OSMFeatureComparator/{PLUGIN_VERSION} "
    "(+https://github.com/WitoldKuleczko-TomTom/qgis-osm-comparator)"
)
DEFAULT_TIMEOUT_MS = 60_000

_RETRY_STATUSES = {429, 500, 502, 503, 504}
_ATTR_STATUS = QNetworkRequest.Attribute.HttpStatusCodeAttribute
_HDR_CONTENT_TYPE = QNetworkRequest.KnownHeaders.ContentTypeHeader
_HDR_USER_AGENT = QNetworkRequest.KnownHeaders.UserAgentHeader
_NO_ERROR = QNetworkReply.NetworkError.NoError


class HttpRequest(QObject):
    """One logical request tried against a list of endpoints in turn.

    Emits exactly one of ``succeeded(bytes)`` / ``failed(str)`` — unless
    :meth:`cancel` was called, after which it emits nothing.
    """

    succeeded = pyqtSignal(object)  # raw response body (bytes)
    failed = pyqtSignal(str)

    def __init__(self, urls, post_data=None, timeout_ms=DEFAULT_TIMEOUT_MS,
                 retry_delay_ms=0, parent=None):
        """*urls* are tried in order (a URL may repeat = retry the same server).

        *retry_delay_ms*: back-off before attempt n (n ≥ 1) is n × this value
        (capped at 8 s) — gives an overloaded server time to free a slot.
        """
        super().__init__(parent)
        self._urls = list(urls)
        self._retry_delay_ms = retry_delay_ms
        self._attempt = 0
        self._post_data = post_data
        self._timeout_ms = timeout_ms
        self._reply = None
        self._current_url = ""
        self._cancelled = False
        self._timed_out = False
        self._errors = []
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)
        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self._try_next)

    # ── Public API ───────────────────────────────────────────────────────────

    def start(self):
        self._try_next()
        return self

    def cancel(self):
        self._cancelled = True
        self._timer.stop()
        self._retry_timer.stop()
        self._drop_reply(abort=True)

    @property
    def active(self):
        return not self._cancelled and (self._reply is not None or self._retry_timer.isActive())

    # ── Internals ────────────────────────────────────────────────────────────

    def _try_next(self):
        if self._cancelled:
            return
        if not self._urls:
            self.failed.emit("; ".join(self._errors) or "request failed")
            return
        url = self._urls.pop(0)
        self._attempt += 1
        req = QNetworkRequest(QUrl(url))
        req.setHeader(_HDR_USER_AGENT, USER_AGENT)
        nam = QgsNetworkAccessManager.instance()
        if self._post_data is not None:
            req.setHeader(_HDR_CONTENT_TYPE, "application/x-www-form-urlencoded")
            self._reply = nam.post(req, QByteArray(self._post_data))
        else:
            self._reply = nam.get(req)
        self._current_url = url
        self._timed_out = False
        self._reply.finished.connect(self._on_finished)
        self._timer.start(self._timeout_ms)

    def _on_timeout(self):
        self._timed_out = True
        if self._reply is not None:
            self._reply.abort()  # → finished() with OperationCanceledError

    def _on_finished(self):
        reply = self.sender()
        if reply is not self._reply or self._cancelled:
            return
        self._timer.stop()
        status = reply.attribute(_ATTR_STATUS)
        status = int(status) if status is not None else 0
        error = reply.error()
        body = bytes(reply.readAll())
        error_text = reply.errorString()
        self._drop_reply(abort=False)

        host = QUrl(self._current_url).host()
        if error == _NO_ERROR and 200 <= status < 300:
            self.succeeded.emit(body)
            return

        if self._timed_out:
            self._errors.append(f"{host}: timeout after {self._timeout_ms // 1000} s")
        elif status:
            self._errors.append(f"{host}: HTTP {status}{_status_hint(status)}")
        else:
            self._errors.append(f"{host}: {error_text}")

        retryable = self._timed_out or status in _RETRY_STATUSES or status == 0
        if retryable and self._urls:
            delay = min(8000, self._retry_delay_ms * self._attempt)
            if delay > 0:
                self._retry_timer.start(delay)
            else:
                self._try_next()
        else:
            self.failed.emit("; ".join(self._errors))

    def _drop_reply(self, abort):
        reply, self._reply = self._reply, None
        if reply is None:
            return
        try:
            reply.finished.disconnect(self._on_finished)
        except (TypeError, RuntimeError):
            pass
        if abort:
            reply.abort()
        reply.deleteLater()


def _status_hint(status):
    return {
        429: " (too many requests — wait a moment)",
        502: " (server at capacity)",
        503: " (service unavailable)",
        504: " (gateway timeout)",
        404: " (element not found)",
        410: " (element deleted)",
    }.get(status, "")
