"""Standalone media viewer: images, video and audio.

Images are shown from the on-disk original cache (downloaded on demand).
Videos use an embedded HTML5 ``<video>`` inside a dedicated QWebEngineView
window when WebEngine is available; ``F11`` toggles window fullscreen.  Image
and audio viewers never load WebEngine.  Audio (and videos without WebEngine)
use Qt Multimedia when it is available.
"""
from __future__ import annotations

import html
import logging
import os

from PyQt6 import QtCore, QtGui, QtWidgets

from stanza_im.i18n import tr
from stanza_im.include.constants import find_icon, webengine_available
from stanza_im.include.utils import format_duration

logger = logging.getLogger(__name__)

#: Lazily resolved ``(QtWebChannel, QtWebEngineCore, QtWebEngineWidgets)``.
#: Image/audio viewers must never touch these modules: importing the WebEngine
#: stack and creating the default profile starts Chromium zygote processes.
_WEBENGINE_MODULES = None
_VideoPage = None


def _ensure_webengine():
    """Import WebEngine and create the lazy video page class on first video."""
    global _WEBENGINE_MODULES
    # Check availability before the cache: a live QML/off switch must stop
    # handing out the modules even if an earlier video already loaded them.
    if not webengine_available():
        return False
    if _WEBENGINE_MODULES is not None:
        return _WEBENGINE_MODULES
    try:
        from PyQt6 import QtWebChannel
        from PyQt6 import QtWebEngineCore
        from PyQt6 import QtWebEngineWidgets
    except Exception as exc:  # noqa: BLE001 - optional capability
        logger.info("MediaViewer: QtWebEngine unavailable: %s", exc)
        _WEBENGINE_MODULES = False
        return False
    from stanza_im.ui import url_schemes
    url_schemes.ensure_registered()
    if globals().get("_VideoPage") is None:
        class _Page(QtWebEngineCore.QWebEnginePage):
            """Video page that turns a ``stanza:viewer-fs`` navigation into a
            fullscreen toggle (a fallback for the JS double-click handler)."""

            def __init__(self, view, on_fullscreen, parent=None):
                super().__init__(parent)
                self._view = view
                self._on_fullscreen = on_fullscreen

            def acceptNavigationRequest(self, url, _type, is_main_frame):
                # The scheme uses Qt's ``Path`` syntax, so ``path()`` may be
                # empty for ``stanza://viewer-fs``; check the whole string.
                text = url.toString()
                if str(url.scheme()) == "stanza" and "viewer-fs" in text:
                    self._on_fullscreen()
                    return False
                return super().acceptNavigationRequest(
                    url, _type, is_main_frame)

        globals()["_VideoPage"] = _Page
    _WEBENGINE_MODULES = (QtWebChannel, QtWebEngineCore, QtWebEngineWidgets)
    return _WEBENGINE_MODULES


class _ImageScroll(QtWidgets.QScrollArea):
    """Scroll area that turns Ctrl+wheel into a zoom request."""

    zoom_step = QtCore.pyqtSignal(int)  # +1 zoom in, -1 zoom out

    def wheelEvent(self, event):
        if event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta:
                self.zoom_step.emit(1 if delta > 0 else -1)
                event.accept()
                return
        super().wheelEvent(event)


class _VideoBridge(QtCore.QObject):
    """Bridge for the video page: fullscreen + the overlay action buttons."""

    fullscreen_requested = QtCore.pyqtSignal()
    save_requested = QtCore.pyqtSignal()
    copy_requested = QtCore.pyqtSignal()
    share_requested = QtCore.pyqtSignal()
    load_failed = QtCore.pyqtSignal()

    @QtCore.pyqtSlot()
    def toggle_fullscreen(self):
        self.fullscreen_requested.emit()

    @QtCore.pyqtSlot()
    def save(self):
        self.save_requested.emit()

    @QtCore.pyqtSlot()
    def copy(self):
        self.copy_requested.emit()

    @QtCore.pyqtSlot()
    def share(self):
        self.share_requested.emit()

    @QtCore.pyqtSlot()
    def fail(self):
        self.load_failed.emit()


class MediaViewer(QtWidgets.QMainWindow):
    """Non-modal viewer window for an image or video URL."""

    closed = QtCore.pyqtSignal()
    load_failed = QtCore.pyqtSignal(str)      # url
    save_requested = QtCore.pyqtSignal(str)   # url
    copy_requested = QtCore.pyqtSignal(str)   # url
    share_requested = QtCore.pyqtSignal(str)  # url

    def __init__(self, url: str, kind: str, service, parent=None,
                 geometry_cfg=None, local_source: bool = False,
                 gallery: list[dict] | None = None, gallery_index: int = 0):
        super().__init__(parent)
        self._gallery = [dict(item) for item in (gallery or [])
                         if isinstance(item, dict) and item.get("url")]
        self._gallery_index = 0
        if self._gallery:
            try:
                self._gallery_index = max(
                    0, min(len(self._gallery) - 1, int(gallery_index)))
            except (TypeError, ValueError):
                self._gallery_index = 0
            current = self._gallery[self._gallery_index]
            url = str(current.get("url") or url)
        self._url = url
        self._local_source = bool(
            local_source or QtCore.QUrl(url).isLocalFile()
            or (os.path.isabs(str(url or "")) and "://" not in str(url or "")))
        self._load_token = 0
        kind = str(kind)
        self._kind = ("video" if kind.startswith("video")
                      else "audio" if kind.startswith("audio") else "image")
        self._service = service
        self._geometry_cfg = geometry_cfg
        self._pixmap = QtGui.QPixmap()
        self._load_failed_sent = False
        self._video_retry_started = False
        self._video_error_shown = False
        self._fullscreen_hint = str(kind) == "video_fs"
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setWindowTitle(tr("media_viewer_title"))
        # Esc closes the viewer from anywhere, including the embedded video
        # page (its QWebEngineView owns the keyboard focus otherwise).
        esc = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_Escape),
                              self)
        esc.setContext(QtCore.Qt.ShortcutContext.WindowShortcut)
        esc.activated.connect(self.close)
        self.restore_geometry()
        self._overlay = None
        self._gallery_shortcuts: dict = {}
        if self._kind == "video":
            self._build_video()
        elif self._kind == "audio":
            self._build_audio()
        else:
            self._build_image()
        if self._fullscreen_hint:
            QtCore.QTimer.singleShot(0, self.showFullScreen)

    def _current_item(self) -> dict:
        gallery = self.__dict__.get("_gallery") or []
        index = self.__dict__.get("_gallery_index", 0)
        if gallery and 0 <= index < len(gallery):
            return gallery[index]
        return {}

    def _display_url(self) -> str:
        """The working candidate URL for copy/share (primary stays for cache)."""
        item = self._current_item()
        if item.get("resolved_url"):
            return str(item.get("resolved_url"))
        resolver = getattr(self._service, "resolved_url", None)
        if callable(resolver):
            try:
                resolved = resolver(self._url)
            except Exception:  # noqa: BLE001 - fall back to the primary URL
                resolved = ""
            if resolved:
                return str(resolved)
        return str(self._url or "")

    # ── Floating action overlay ───────────────────────────────────

    def _build_image_overlay(self) -> None:
        """Floating download/copy/share buttons over the image (no panel)."""
        overlay = QtWidgets.QFrame(self._scroll)
        overlay.setObjectName("viewer-overlay")
        overlay.setStyleSheet(
            "#viewer-overlay { background: rgba(20, 20, 20, 150); "
            "border-radius: 6px; }")
        row = QtWidgets.QHBoxLayout(overlay)
        row.setContentsMargins(4, 4, 4, 4)
        row.setSpacing(2)
        actions = [("arrow-down.svg", tr("media_save"),
                    self.save_requested, False)]
        if not self._local_source:
            # A local file (e.g. a vCard photo) has no shareable URL.
            actions.extend([
                ("copy.svg", tr("media_copy_link"),
                 self.copy_requested, True),
                ("send-arrow.svg", tr("ctx_share"),
                 self.share_requested, True),
            ])
        for icon_name, label, signal, use_display in actions:
            btn = QtWidgets.QToolButton(overlay)
            btn.setIcon(QtGui.QIcon(find_icon(icon_name)))
            btn.setIconSize(QtCore.QSize(16, 16))
            btn.setAutoRaise(True)
            btn.setToolTip(label)
            btn.clicked.connect(
                lambda _checked=False, sig=signal, use_resolved=use_display:
                sig.emit(self._display_url()))
            row.addWidget(btn)
        self._overlay = overlay
        self._place_overlay()

    def _place_overlay(self) -> None:
        overlay = getattr(self, "_overlay", None)
        scroll = getattr(self, "_scroll", None)
        if overlay is None or scroll is None:
            return
        overlay.adjustSize()
        margin = 10
        x = max(margin, scroll.width() - overlay.width() - margin)
        overlay.move(x, margin)
        overlay.raise_()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._place_overlay()
        self._place_gallery_nav()

    # ── Image ─────────────────────────────────────────────────────

    def _build_image(self) -> None:
        self._label = QtWidgets.QLabel()
        self._label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self._label.setMinimumSize(1, 1)
        self._label.installEventFilter(self)
        self._zoom = 1.0
        self._pan_origin = None
        self._pan_scroll = (0, 0)
        scroll = _ImageScroll(self)
        # Keep the widget at the pixmap size so a zoomed-in image gets
        # scrollbars instead of being clipped to the viewport.
        scroll.setWidgetResizable(False)
        scroll.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        scroll.setWidget(self._label)
        scroll.zoom_step.connect(self._on_zoom_step)
        self._scroll = scroll
        self.setCentralWidget(scroll)
        self._build_image_overlay()
        self._build_gallery_nav()
        self._load_image()

    def _build_gallery_nav(self) -> None:
        self._gallery_shortcuts = {}
        if len(self._gallery) <= 1:
            self._gallery_nav = None
            return
        left_short = QtGui.QShortcut(
            QtGui.QKeySequence(QtCore.Qt.Key.Key_Left), self)
        left_short.setContext(QtCore.Qt.ShortcutContext.WindowShortcut)
        left_short.activated.connect(lambda: self._step_gallery(-1))
        right_short = QtGui.QShortcut(
            QtGui.QKeySequence(QtCore.Qt.Key.Key_Right), self)
        right_short.setContext(QtCore.Qt.ShortcutContext.WindowShortcut)
        right_short.activated.connect(lambda: self._step_gallery(1))
        self._gallery_shortcuts = {"left": left_short,
                                   "right": right_short}
        nav = QtWidgets.QFrame(self._scroll)
        nav.setObjectName("viewer-gallery-nav")
        nav.setStyleSheet(
            "#viewer-gallery-nav { background: rgba(20, 20, 20, 150); "
            "border-radius: 6px; }")
        row = QtWidgets.QHBoxLayout(nav)
        row.setContentsMargins(4, 2, 4, 2)
        row.setSpacing(6)
        prev_btn = QtWidgets.QToolButton(nav)
        prev_btn.setText("\u2039")
        prev_btn.setToolTip(tr("media_previous"))
        prev_btn.setAutoRaise(True)
        prev_btn.setStyleSheet(
            "QToolButton { color: #fff; font-size: 20px; padding: 0 4px; }")
        prev_btn.clicked.connect(lambda: self._step_gallery(-1))
        self._gallery_prev = prev_btn
        self._gallery_label = QtWidgets.QLabel(nav)
        self._gallery_label.setStyleSheet("color: #fff; font-size: 12px;")
        self._gallery_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        next_btn = QtWidgets.QToolButton(nav)
        next_btn.setText("\u203a")
        next_btn.setToolTip(tr("media_next"))
        next_btn.setAutoRaise(True)
        next_btn.setStyleSheet(
            "QToolButton { color: #fff; font-size: 20px; padding: 0 4px; }")
        next_btn.clicked.connect(lambda: self._step_gallery(1))
        self._gallery_next = next_btn
        row.addWidget(prev_btn)
        row.addWidget(self._gallery_label)
        row.addWidget(next_btn)
        self._gallery_nav = nav
        self._update_gallery_nav()
        self._place_gallery_nav()

    def _update_gallery_nav(self) -> None:
        nav = getattr(self, "_gallery_nav", None)
        if nav is None:
            return
        total = len(self._gallery)
        index = self._gallery_index
        self._gallery_prev.setEnabled(index > 0)
        self._gallery_next.setEnabled(index < total - 1)
        self._gallery_label.setText(f"{index + 1} / {total}")
        nav.adjustSize()
        self._place_gallery_nav()

    def _place_gallery_nav(self) -> None:
        nav = getattr(self, "_gallery_nav", None)
        scroll = getattr(self, "_scroll", None)
        if nav is None or scroll is None:
            return
        nav.adjustSize()
        x = max(8, (scroll.width() - nav.width()) // 2)
        y = max(8, scroll.height() - nav.height() - 12)
        nav.move(x, y)
        nav.raise_()

    def _step_gallery(self, delta: int) -> None:
        if len(self._gallery) <= 1:
            return
        index = self._gallery_index + int(delta)
        if index < 0 or index >= len(self._gallery):
            return
        self._select_gallery(index)

    def _select_gallery(self, index: int) -> None:
        if not (0 <= index < len(self._gallery)):
            return
        self._gallery_index = index
        item = self._gallery[index]
        url = str(item.get("url") or "")
        self._url = url
        self._local_source = bool(
            QtCore.QUrl(url).isLocalFile()
            or (os.path.isabs(url) and "://" not in url))
        self._pixmap = QtGui.QPixmap()
        self._zoom = 1.0
        self._pan_origin = None
        self._load_failed_sent = False
        self._label.clear()
        self._label.resize(1, 1)
        self._update_gallery_nav()
        self._load_image()

    def _preload_neighbors(self) -> None:
        if len(self._gallery) <= 1:
            return
        for offset in (1, -1):
            index = self._gallery_index + offset
            if not (0 <= index < len(self._gallery)):
                continue
            url = str(self._gallery[index].get("url") or "")
            if not url:
                continue
            try:
                self._service.ensure_original_async(
                    url, lambda _path: None, lambda _exc: None)
            except Exception:  # noqa: BLE001 - preloading is best effort
                pass

    def _load_image(self) -> None:
        self._load_token = int(getattr(self, "_load_token", 0)) + 1
        token = self._load_token
        url = self._url

        def _ready(path):
            if token != self._load_token:
                return
            pix = QtGui.QPixmap(path)
            if pix.isNull():
                try:
                    from stanza_im.include.images import decode_image_bytes
                    with open(path, "rb") as fh:
                        image = decode_image_bytes(fh.read())
                    if not image.isNull():
                        pix = QtGui.QPixmap.fromImage(image)
                except OSError:
                    pass
            self._pixmap = pix
            # The window is usually not laid out yet when a cached original is
            # returned synchronously; defer the fit until after the event loop
            # has processed the show/layout (otherwise the viewport is degenerate
            # and the image only appears on the next resize).
            QtCore.QTimer.singleShot(0, self._fit_image)
            self._preload_neighbors()

        def _error(_exc):
            if token != self._load_token:
                return
            self._fail_once()
            self._label.setText(tr("history_media_missing"))

        self._service.ensure_original_async(url, _ready, _error)

    def _fail_once(self) -> None:
        if self._load_failed_sent:
            return
        self._load_failed_sent = True
        self.load_failed.emit(self._url)

    def _on_zoom_step(self, step: int) -> None:
        factor = 1.1 if step > 0 else (1.0 / 1.1)
        self._set_zoom(self._zoom * factor)

    def _set_zoom(self, zoom: float) -> None:
        zoom = max(0.1, min(8.0, float(zoom)))
        if abs(zoom - self._zoom) < 1e-6:
            return
        self._zoom = zoom
        self._fit_image()

    def _reset_zoom(self) -> None:
        self._set_zoom(1.0)

    def _fit_image(self) -> None:
        if self._pixmap.isNull():
            return
        target = self._scroll.viewport().size()
        if target.width() < 32 or target.height() < 32:
            return
        pw, ph = self._pixmap.width(), self._pixmap.height()
        if pw <= 0 or ph <= 0:
            return
        fit = min(target.width() / pw, target.height() / ph)
        # Fit only shrinks large images; a smaller image keeps its original
        # size instead of being upscaled to the viewport.  Zoom factors are
        # relative to that baseline.
        base = min(1.0, fit)
        scale = max(0.001, base * self._zoom)
        if abs(scale - 1.0) < 1e-6:
            scaled = self._pixmap
        else:
            width = max(1, int(round(pw * scale)))
            height = max(1, int(round(ph * scale)))
            mode = (QtCore.Qt.TransformationMode.SmoothTransformation
                    if scale < 1.0
                    else QtCore.Qt.TransformationMode.FastTransformation)
            scaled = self._pixmap.scaled(
                width, height, QtCore.Qt.AspectRatioMode.KeepAspectRatio, mode)
        self._label.setPixmap(scaled)
        self._label.resize(scaled.size())
        if self._pan_origin is None:
            if (scaled.width() > target.width()
                    or scaled.height() > target.height()):
                self._label.setCursor(QtCore.Qt.CursorShape.OpenHandCursor)
            else:
                self._label.unsetCursor()

    # ── Drag to pan ───────────────────────────────────────────────

    def _pannable(self) -> bool:
        """True when the scaled image overflows the viewport."""
        scroll = getattr(self, "_scroll", None)
        if scroll is None:
            return False
        return (scroll.horizontalScrollBar().maximum() > 0
                or scroll.verticalScrollBar().maximum() > 0)

    def _begin_pan(self, global_pos: QtCore.QPoint) -> None:
        if not self._pannable():
            self._pan_origin = None
            return
        self._pan_origin = global_pos
        self._pan_scroll = (
            self._scroll.horizontalScrollBar().value(),
            self._scroll.verticalScrollBar().value())
        self._label.setCursor(QtCore.Qt.CursorShape.ClosedHandCursor)

    def _pan_to(self, global_pos: QtCore.QPoint) -> None:
        if self._pan_origin is None:
            return
        delta = global_pos - self._pan_origin
        self._scroll.horizontalScrollBar().setValue(
            self._pan_scroll[0] - delta.x())
        self._scroll.verticalScrollBar().setValue(
            self._pan_scroll[1] - delta.y())

    def _end_pan(self) -> None:
        if self._pan_origin is None:
            return
        self._pan_origin = None
        if self._pannable():
            self._label.setCursor(QtCore.Qt.CursorShape.OpenHandCursor)
        else:
            self._label.unsetCursor()

    def eventFilter(self, obj, event):
        if obj is getattr(self, "_video_widget", None):
            if event.type() == QtCore.QEvent.Type.MouseButtonDblClick:
                self._toggle_fullscreen()
                return True
        if obj is getattr(self, "_label", None):
            etype = event.type()
            if etype == QtCore.QEvent.Type.MouseButtonDblClick:
                self._reset_zoom()
                return True
            if (etype == QtCore.QEvent.Type.MouseButtonPress
                    and event.button() == QtCore.Qt.MouseButton.LeftButton):
                self._begin_pan(event.globalPosition().toPoint())
                if self._pan_origin is not None:
                    return True
            elif (etype == QtCore.QEvent.Type.MouseMove
                    and self._pan_origin is not None):
                self._pan_to(event.globalPosition().toPoint())
                return True
            elif (etype == QtCore.QEvent.Type.MouseButtonRelease
                    and event.button() == QtCore.Qt.MouseButton.LeftButton
                    and self._pan_origin is not None):
                self._end_pan()
                return True
        return super().eventFilter(obj, event)

    # ── Geometry persistence ──────────────────────────────────────

    def restore_geometry(self) -> None:
        """Apply persisted window geometry/position (if any)."""
        cfg = self._geometry_cfg
        width, height, x, y, maximized = 900, 680, 0, 0, False
        if cfg:
            try:
                width = int(cfg.get("width", width) or width)
                height = int(cfg.get("height", height) or height)
                x = int(cfg.get("x", 0) or 0)
                y = int(cfg.get("y", 0) or 0)
            except (TypeError, ValueError):
                width, height, x, y = 900, 680, 0, 0
            maximized = bool(cfg.get("maximized"))
        self.resize(max(320, width), max(240, height))
        if x or y:
            self.move(x, y)
        if maximized:
            self.setWindowState(
                self.windowState()
                | QtCore.Qt.WindowState.WindowMaximized)

    def save_geometry(self) -> None:
        """Persist the current window geometry into the config section."""
        cfg = self._geometry_cfg
        if not cfg:
            return
        geo = (self.normalGeometry()
               if (self.isFullScreen() or self.isMaximized())
               else self.geometry())
        cfg["x"] = geo.x()
        cfg["y"] = geo.y()
        cfg["width"] = geo.width()
        cfg["height"] = geo.height()
        cfg["maximized"] = self.isMaximized()

    # ── Video ─────────────────────────────────────────────────────

    def _build_video(self) -> None:
        if not _ensure_webengine():
            if self._try_multimedia_video():
                return
            self._render_video_unsupported()
            return
        if self._url.startswith("aesgcm://"):
            # Encrypted media must be decrypted to a local file first (the
            # browser cannot read the aesgcm: scheme).
            self._service.ensure_original_async(
                self._url,
                lambda path: self._render_video(
                    QtCore.QUrl.fromLocalFile(path).toString()),
                lambda _exc: self._video_failed())
            return
        cached = (self._service.cache.original_path(self._url)
                  if self._service is not None
                  and hasattr(self._service, "cache") else None)
        if cached:
            self._render_video(QtCore.QUrl.fromLocalFile(cached).toString())
        else:
            self._render_video(self._url)

    def _render_video_unsupported(self) -> None:
        label = QtWidgets.QLabel(tr("media_viewer_unsupported"))
        label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        self.setCentralWidget(label)

    def _video_failed(self, reason: str = "") -> None:
        """A WebEngine video error is usually a codec problem, not a 404.

        QtWebEngine cannot decode HEVC/H.265; the audio track may still play
        with ``videoWidth == 0`` instead of firing an ``error`` event.  Retry
        with the system multimedia backend (which uses FFmpeg/GStreamer)
        before reporting a real failure.
        """
        if self._video_error_shown or self._video_retry_started:
            return
        self._video_retry_started = True
        logger.info("MediaViewer: WebEngine video failed for %s%s",
                    self._url, " (%s)" % reason if reason else "")
        if self._try_multimedia_video():
            return
        self._show_video_error(missing=False)

    def _try_multimedia_video(self) -> bool:
        """Try Qt Multimedia for a video WebEngine cannot decode."""
        try:
            from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer  # noqa: F401
            from PyQt6.QtMultimediaWidgets import QVideoWidget  # noqa: F401
        except Exception as exc:  # noqa: BLE001 - optional backend
            logger.info("MediaViewer: Qt Multimedia video unavailable for %s: %s",
                        self._url, exc)
            return False
        self._show_video_loading()
        logger.info("MediaViewer: retrying video with Qt Multimedia: %s",
                    self._url)

        def _ready(path):
            if not path:
                logger.info("MediaViewer: Qt Multimedia download returned no path "
                            "for %s", self._url)
                self._show_video_error(missing=True)
                return
            try:
                logger.info("MediaViewer: playing cached video %s locally",
                            path)
                self._render_multimedia_video(path)
            except Exception as exc:  # noqa: BLE001 - optional backend
                logger.info("Qt Multimedia video failed for %s: %s",
                            self._url, exc)
                self._show_video_error(missing=False)

        def _error(_exc):
            logger.info("MediaViewer: Qt Multimedia download failed for %s: %s",
                        self._url, _exc)
            self._show_video_error(missing=True)

        if self._service is None or not hasattr(
                self._service, "ensure_original_async"):
            return False
        self._service.ensure_original_async(self._url, _ready, _error)
        return True

    def _show_video_loading(self) -> None:
        label = QtWidgets.QLabel(tr("history_media_loading"))
        label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        self.setCentralWidget(label)

    def _show_video_error(self, *, missing: bool) -> None:
        if self._video_error_shown:
            return
        self._video_error_shown = True
        if missing:
            self._fail_once()
        page = QtWidgets.QWidget(self)
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(10)
        label = QtWidgets.QLabel(
            tr("history_media_missing") if missing
            else tr("media_playback_failed"))
        label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        layout.addWidget(label)
        button = QtWidgets.QPushButton(tr("media_open_external"), page)
        button.setFlat(True)
        button.clicked.connect(self._open_external)
        layout.addWidget(button, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)
        layout.addStretch(1)
        self.setCentralWidget(page)

    def _open_external(self) -> None:
        """Open the media in the desktop browser/player as a last resort."""
        if not self._url:
            return
        cached = (self._service.cache.original_path(self._url)
                  if self._service is not None
                  and hasattr(self._service, "cache") else None)
        target = (QtCore.QUrl.fromLocalFile(cached) if cached
                  else QtCore.QUrl(self._display_url()))
        QtGui.QDesktopServices.openUrl(target)

    def _render_multimedia_video(self, path: str) -> None:
        from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
        from PyQt6.QtMultimediaWidgets import QVideoWidget

        page = QtWidgets.QWidget(self)
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        video = QVideoWidget(page)
        video.setMinimumSize(320, 240)
        video.installEventFilter(self)
        layout.addWidget(video, 1)
        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(8, 4, 8, 4)
        play = QtWidgets.QToolButton(page)
        play.setText("\u25b6")
        play.setToolTip(tr("history_media_play"))
        play.setAutoRaise(True)
        row.addWidget(play)
        slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal, page)
        slider.setRange(0, 0)
        row.addWidget(slider, 1)
        time_label = QtWidgets.QLabel("0:00 / 0:00", page)
        row.addWidget(time_label)
        for icon_name, label, signal, use_display in (
                ("arrow-down.svg", tr("media_save"), self.save_requested, False),
                ("copy.svg", tr("media_copy_link"), self.copy_requested, True),
                ("send-arrow.svg", tr("ctx_share"), self.share_requested, True)):
            button = QtWidgets.QToolButton(page)
            button.setIcon(QtGui.QIcon(find_icon(icon_name)))
            button.setToolTip(label)
            button.setAutoRaise(True)
            button.clicked.connect(
                lambda _checked=False, sig=signal, use_resolved=use_display:
                sig.emit(self._display_url() if use_resolved else self._url))
            row.addWidget(button)
        layout.addLayout(row)

        player = QMediaPlayer(self)
        audio = QAudioOutput(self)
        player.setAudioOutput(audio)
        player.setVideoOutput(video)
        self._player = player
        self._audio_output = audio
        self._video_widget = video
        self._video_play = play
        self._video_slider = slider
        self._video_time = time_label
        self._video_pending_seek = None
        self._video_updating_slider = False

        def toggle():
            if player.playbackState() == player.PlaybackState.PlayingState:
                player.pause()
            else:
                player.play()

        play.clicked.connect(toggle)

        def seek_to(position):
            try:
                position = max(0, int(position))
            except (TypeError, ValueError):
                return
            duration = int(player.duration() or 0)
            if duration > 0:
                position = min(position, duration)
            if (player.mediaStatus() in (
                    player.MediaStatus.NoMedia,
                    player.MediaStatus.LoadingMedia)
                    or not player.isSeekable()):
                # Forward seek used to run before FFmpeg exposed a seekable
                # stream; keep it and apply it when the file is loaded.
                self._video_pending_seek = position
                return
            player.setPosition(position)

        def apply_pending_seek(status=None):
            pending = getattr(self, "_video_pending_seek", None)
            if pending is None:
                return
            if status is not None and status not in (
                    player.MediaStatus.LoadedMedia,
                    player.MediaStatus.BufferedMedia,
                    player.MediaStatus.EndOfMedia):
                return
            if not player.isSeekable():
                return
            self._video_pending_seek = None
            player.setPosition(pending)

        def duration_changed(duration):
            slider.setRange(0, max(0, int(duration)))
            apply_pending_seek()
            update_time()

        def position_changed(position):
            if not slider.isSliderDown():
                self._video_updating_slider = True
                try:
                    slider.setValue(max(0, int(position)))
                finally:
                    self._video_updating_slider = False
            update_time()

        def slider_value_changed(value):
            if self._video_updating_slider or slider.isSliderDown():
                return
            seek_to(value)

        def update_time():
            time_label.setText(
                f"{format_duration(max(0, player.position()) / 1000)} / "
                f"{format_duration(max(0, player.duration()) / 1000)}")

        def state_changed(_state):
            playing = (player.playbackState()
                       == player.PlaybackState.PlayingState)
            play.setText("\u275a\u275a" if playing else "\u25b6")

        def status_changed(status):
            if status == player.MediaStatus.InvalidMedia:
                logger.info("MediaViewer: Qt Multimedia InvalidMedia for %s: %s",
                            self._url, player.errorString())
                self._show_video_error(missing=False)
                return
            apply_pending_seek(status)

        slider.sliderMoved.connect(seek_to)
        slider.sliderReleased.connect(lambda: seek_to(slider.value()))
        slider.valueChanged.connect(slider_value_changed)
        slider.actionTriggered.connect(
            lambda _action: QtCore.QTimer.singleShot(
                0, lambda: seek_to(slider.value())))
        player.durationChanged.connect(duration_changed)
        player.positionChanged.connect(position_changed)
        player.playbackStateChanged.connect(state_changed)
        def media_error(_err, _text=""):
            logger.info("MediaViewer: Qt Multimedia error for %s: %s",
                        self._url, _text or _err)
            self._show_video_error(missing=False)

        player.errorOccurred.connect(media_error)
        player.mediaStatusChanged.connect(status_changed)
        self.setCentralWidget(page)
        player.setSource(QtCore.QUrl.fromLocalFile(path))
        player.play()
        video.setFocus()

    @staticmethod
    def _svg_data_uri(name: str) -> str:
        """Inline an action SVG as a data URI (for the video HTML overlay)."""
        path = find_icon(name)
        if not path:
            return ""
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError:
            return ""
        import base64
        return ("data:image/svg+xml;base64,"
                + base64.b64encode(data).decode("ascii"))

    def _render_video(self, src: str) -> None:
        mods = _ensure_webengine()
        if not mods:
            if self._try_multimedia_video():
                return
            self._render_video_unsupported()
            return
        QtWebChannel, _QtWebEngineCore, QtWebEngineWidgets = mods
        page_cls = globals()["_VideoPage"]
        view = QtWebEngineWidgets.QWebEngineView(self)
        view.setPage(page_cls(view, self._toggle_fullscreen, parent=view))
        # The double-click asks Python for fullscreen through the WebChannel
        # (reliable); ``stanza:viewer-fs`` navigation stays a harmless fallback.
        bridge = _VideoBridge(self)
        bridge.fullscreen_requested.connect(self._toggle_fullscreen)
        bridge.load_failed.connect(self._video_failed)
        bridge.save_requested.connect(
            lambda: self.save_requested.emit(self._url))
        bridge.copy_requested.connect(
            lambda: self.copy_requested.emit(self._display_url()))
        bridge.share_requested.connect(
            lambda: self.share_requested.emit(self._display_url()))
        channel = QtWebChannel.QWebChannel(self)
        channel.registerObject("bridge", bridge)
        view.page().setWebChannel(channel)
        from stanza_im.ui.chat_themes import _qwebchannel_js
        glue = _qwebchannel_js()
        save_icon = self._svg_data_uri("arrow-down.svg")
        copy_icon = self._svg_data_uri("copy.svg")
        share_icon = self._svg_data_uri("send-arrow.svg")
        acts = (
            '<div id="acts">'
            f'<button title="{html.escape(tr("media_save"), quote=True)}" '
            f'onclick="act(\'save\')"><img src="{save_icon}"></button>'
            f'<button title="{html.escape(tr("media_copy_link"), quote=True)}" '
            f'onclick="act(\'copy\')"><img src="{copy_icon}"></button>'
            f'<button title="{html.escape(tr("ctx_share"), quote=True)}" '
            f'onclick="act(\'share\')"><img src="{share_icon}"></button>'
            '</div>')
        page = (
            '<!DOCTYPE html><html><head><meta charset="utf-8">'
            '<style>html,body{margin:0;height:100%;background:#000;}'
            'video{width:100%;height:100%;}'
            '#acts{position:absolute;top:10px;right:10px;display:flex;gap:2px;'
            'background:rgba(20,20,20,0.6);border-radius:6px;padding:4px;}'
            '#acts button{background:transparent;border:0;cursor:pointer;'
            'padding:2px;line-height:0;}'
            '#acts img{width:18px;height:18px;filter:invert(1);}'
            '</style></head><body>'
            f'<video src="{html.escape(src, quote=True)}" '
            'controls autoplay></video>'
            + acts +
            f'<script>{glue}</script>'
            '<script>'
            'function act(a){if(window.bridge&&window.bridge[a])'
            '{window.bridge[a]();}}'
            'var clickTimer=null;'
            'var clk=function(e){clearTimeout(clickTimer);'
            'clickTimer=setTimeout(function(){'
            'if(v.paused){v.play();}else{v.pause();}},250);};'
            'var dbl=function(e){e.preventDefault();clearTimeout(clickTimer);'
            'if(window.bridge&&window.bridge.toggle_fullscreen)'
            '{window.bridge.toggle_fullscreen();}'
            'else{var u=document.createElement("a");'
            'u.href="stanza:viewer-fs";u.click();}};'
            'var videoFailurePending=false;'
            'function reportVideoFailure(){'
            'videoFailurePending=true;'
            'if(window.bridge&&window.bridge.fail){window.bridge.fail();}}'
            'function checkVideoTrack(){'
            'if(v&&v.readyState>=1&&(v.videoWidth<=0||v.videoHeight<=0))'
            '{reportVideoFailure();}}'
            'var v=document.querySelector("video");'
            'if(v){'
            'if(v.readyState>=1)checkVideoTrack();'
            'v.addEventListener("click",clk);'
            'v.addEventListener("dblclick",dbl);'
            'v.addEventListener("loadedmetadata",checkVideoTrack);'
            'v.addEventListener("resize",checkVideoTrack);'
            'v.addEventListener("error",function(){'
            'reportVideoFailure();},true);}'
            'if(window.QWebChannel&&window.qt&&window.qt.webChannelTransport)'
            '{new QWebChannel(qt.webChannelTransport,function(ch){'
            'window.bridge=ch.objects.bridge;'
            'if(videoFailurePending&&window.bridge&&window.bridge.fail)'
            '{window.bridge.fail();}});}'
            '</script></body></html>')
        view.setHtml(page, QtCore.QUrl("about:blank"))
        self.setCentralWidget(view)

    # ── Audio ─────────────────────────────────────────────────────

    def _build_audio(self) -> None:
        try:
            from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
        except Exception as exc:  # pragma: no cover - optional Qt Multimedia
            label = QtWidgets.QLabel(tr("media_viewer_unsupported"))
            label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            label.setWordWrap(True)
            self.setCentralWidget(label)
            logger.info("Audio playback unavailable: %s", exc)
            return
        page = QtWidgets.QWidget(self)
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(10)
        title = QtWidgets.QLabel(self._url.rsplit("/", 1)[-1], page)
        title.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        title.setWordWrap(True)
        title.setStyleSheet("font-weight: bold;")
        layout.addWidget(title)
        self._audio_status = QtWidgets.QLabel("", page)
        self._audio_status.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self._audio_status.setWordWrap(True)
        layout.addWidget(self._audio_status)
        self._audio_slider = QtWidgets.QSlider(
            QtCore.Qt.Orientation.Horizontal, page)
        self._audio_slider.setRange(0, 0)
        layout.addWidget(self._audio_slider)
        row = QtWidgets.QHBoxLayout()
        self._audio_play = QtWidgets.QToolButton(page)
        self._audio_play.setText("▶")
        self._audio_play.setToolTip(tr("history_media_play"))
        self._audio_play.clicked.connect(self._toggle_audio)
        row.addWidget(self._audio_play)
        self._audio_time = QtWidgets.QLabel("0:00 / 0:00", page)
        row.addWidget(self._audio_time)
        row.addStretch(1)
        for icon_name, label, signal, use_display in (
                ("arrow-down.svg", tr("media_save"), self.save_requested, False),
                ("copy.svg", tr("media_copy_link"), self.copy_requested, True),
                ("send-arrow.svg", tr("ctx_share"), self.share_requested, True)):
            button = QtWidgets.QToolButton(page)
            button.setIcon(QtGui.QIcon(find_icon(icon_name)))
            button.setToolTip(label)
            button.setAutoRaise(True)
            button.clicked.connect(
                lambda _checked=False, sig=signal, use_resolved=use_display:
                sig.emit(self._display_url() if use_resolved else self._url))
            row.addWidget(button)
        layout.addLayout(row)
        layout.addStretch(1)
        self._player = QMediaPlayer(self)
        self._audio_output = QAudioOutput(self)
        self._player.setAudioOutput(self._audio_output)
        self._player.durationChanged.connect(self._on_audio_duration)
        self._player.positionChanged.connect(self._on_audio_position)
        self._player.playbackStateChanged.connect(self._on_audio_state)
        self._player.mediaStatusChanged.connect(self._on_audio_status)
        if hasattr(self._player, "errorOccurred"):
            self._player.errorOccurred.connect(self._on_audio_error)
        self._audio_slider.sliderMoved.connect(self._player.setPosition)
        self.setCentralWidget(page)
        self._set_audio_source()

    def _set_audio_source(self) -> None:
        cached = self._service.cache.original_path(self._url) \
            if self._service is not None and hasattr(self._service, "cache") \
            else None
        if cached:
            self._player.setSource(QtCore.QUrl.fromLocalFile(cached))
            self._player.play()
            return
        if self._url.startswith("aesgcm://"):
            self._audio_status.setText(tr("history_media_loading"))
            self._service.ensure_original_async(
                self._url, self._audio_ready, self._audio_failed)
            return
        self._player.setSource(QtCore.QUrl(self._url))
        self._player.play()

    def _audio_ready(self, path: str) -> None:
        if not path:
            self._audio_failed(None)
            return
        self._audio_status.setText("")
        self._player.setSource(QtCore.QUrl.fromLocalFile(path))
        self._player.play()

    def _audio_failed(self, _exc) -> None:
        self._audio_status.setText(tr("history_media_missing"))
        self._fail_once()

    def _toggle_audio(self) -> None:
        player = getattr(self, "_player", None)
        if player is None:
            return
        if player.playbackState() == player.PlaybackState.PlayingState:
            player.pause()
        else:
            player.play()

    def _on_audio_duration(self, duration: int) -> None:
        self._audio_slider.setRange(0, max(0, int(duration)))
        self._update_audio_time()

    def _on_audio_position(self, position: int) -> None:
        if not self._audio_slider.isSliderDown():
            self._audio_slider.setValue(max(0, int(position)))
        self._update_audio_time()

    def _on_audio_state(self, _state) -> None:
        playing = (self._player.playbackState()
                   == self._player.PlaybackState.PlayingState)
        self._audio_play.setText("❚❚" if playing else "▶")

    def _on_audio_status(self, status) -> None:
        if status == self._player.MediaStatus.InvalidMedia:
            self._audio_status.setText(tr("history_media_missing"))
            self._fail_once()

    def _on_audio_error(self, _error, _text: str = "") -> None:
        self._audio_status.setText(tr("history_media_missing"))
        self._fail_once()

    def _update_audio_time(self) -> None:
        position = max(0, int(self._player.position()))
        duration = max(0, int(self._player.duration()))
        self._audio_time.setText(
            f"{format_duration(position / 1000)} / "
            f"{format_duration(duration / 1000)}")

    # ── Fullscreen ────────────────────────────────────────────────

    def keyPressEvent(self, event):
        if self._kind == "image" and len(self._gallery) > 1:
            if event.key() == QtCore.Qt.Key.Key_Left:
                self._step_gallery(-1)
                return
            if event.key() == QtCore.Qt.Key.Key_Right:
                self._step_gallery(1)
                return
        if event.key() == QtCore.Qt.Key.Key_F11:
            self._toggle_fullscreen()
            return
        if (event.key() == QtCore.Qt.Key.Key_0
                and event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier
                and self._kind == "image"):
            self._reset_zoom()
            return
        super().keyPressEvent(event)

    def _toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._kind == "image":
            self._fit_image()
            self._place_gallery_nav()

    def showEvent(self, event):
        super().showEvent(event)
        if self._kind == "image":
            QtCore.QTimer.singleShot(0, self._fit_image)
            QtCore.QTimer.singleShot(0, self._focus_viewer)

    def _focus_viewer(self) -> None:
        """Make keyboard shortcuts (arrows, Esc) active when opened."""
        if not self.isVisible():
            return
        self.activateWindow()
        scroll = getattr(self, "_scroll", None)
        if scroll is not None:
            scroll.setFocus()

    def closeEvent(self, event):
        if getattr(self, "_player", None) is not None:
            self._player.stop()
        self.save_geometry()
        self.closed.emit()
        event.accept()
