"""QML-based chat renderer.

The public surface intentionally mirrors ``ui.chat_view.ChatView`` so the
existing ``ChatWidget`` can switch renderers without changing its callers.
Only the message view is QML; the composer, toolbar and tab container remain
Qt Widgets.
"""
from __future__ import annotations

import html as html_mod
import json
import logging
import os
import re

from PyQt6 import QtCore, QtGui, QtWidgets, QtQuickWidgets

from stanza_im.i18n import tr
from stanza_im.include.constants import RESOURCES_DIR, find_icon
from stanza_im.ui.chat_message_model import MessageListModel
from stanza_im.ui.chat_qml_bridge import ChatQmlBridge
from stanza_im.ui import theme as ui_theme
from stanza_im.ui.chat_themes import ChatThemeFactory

logger = logging.getLogger(__name__)

#: Number of message rows materialized in the shared QML scene.  The complete
#: Python-side history stays available for paging, jumps and selection; only
#: the visible slice plus margins lives as QML delegates.
QML_WINDOW_ROWS = 100
#: Live messages may grow the tail window by this many rows before the oldest
#: rows are dropped, avoiding a model count change (and full relayout) on
#: every single incoming message.
QML_WINDOW_SLACK = 50

_QML_FILE = os.path.join(RESOURCES_DIR, "qml", "chat", "ChatView.qml")
_ROLE_NAMES = (
    "kind", "sender", "senderColor", "body", "bodyHtml", "displayHtml",
    "displayText", "time", "rawTime", "stanzaId",
    "avatar", "direction", "isNext", "messageId", "replyAbleId",
    "replyAuthor", "replyQuote", "reactions", "edited", "retracted",
    "retractMarker", "retractReason", "retractBy", "encrypted", "media",
    "mediaItems", "mediaGallery", "mediaInlineShown", "unreadMarker", "outgoing", "delivered", "readTitle", "hats",
    "quickResponse", "quickResponseRef", "quickResponseActive", "ref",
)
_VARIANT_COLOR_RE = re.compile(
    r"\.(incoming|outgoing|status|greyed)\s*\{\s*color:\s*(#[0-9a-fA-F]{3,8})")
_QUOTE_MARKUP_RE = re.compile(
    r'<(/?)blockquote\b[^>]*>|<br\s*/?>', re.I)
_HTML_TAG_SPLIT_RE = re.compile(r"(<[^>]*>)")
_EMOJI_BASE = r"\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF"
_EMOJI_CLUSTER_RE = re.compile(
    rf"(?:[{_EMOJI_BASE}](?:\uFE0F|\u200D[{_EMOJI_BASE}])*"
    rf"|[\U0001F1E6-\U0001F1FF]{{2}})+")


def wrap_emoji_html(html: str, family: str) -> str:
    """Wrap Unicode emoji in a body fragment with a colour-emoji font.

    QML's ``Text``/``TextEdit`` use a single ``font.family`` for the body, so
    a chat font without emoji glyphs renders emoji monochrome or as tofu.  A
    per-cluster ``<font face>`` keeps ordinary text on the chat font while the
    emoji use the font that actually contains colour glyphs.
    """
    if not html or not family:
        return html
    safe = html_mod.escape(str(family), quote=True)
    parts = _HTML_TAG_SPLIT_RE.split(str(html))
    for index in range(0, len(parts), 2):
        parts[index] = _EMOJI_CLUSTER_RE.sub(
            lambda match: f'<font face="{safe}">{match.group(0)}</font>',
            parts[index])
    return "".join(parts)


def _image_source_debug(src) -> str:
    """A compact, cheap description of an image source for -l logs."""
    src = str(src or "")
    if not src:
        return "empty"
    if src.startswith("data:"):
        header, _sep, payload = src.partition(",")
        mime = header[5:].split(";", 1)[0]
        return f"data:{mime} b64={len(payload)}"
    if src.startswith("file:"):
        return "file:" + QtCore.QUrl(src).toLocalFile()
    return f"src:{src[:120]} len={len(src)}"


class QmlChatView(QtQuickWidgets.QQuickWidget):
    """Virtualized QML message list with the ChatView-compatible API."""

    supports_prepared = False
    is_qml = True

    link_clicked = QtCore.pyqtSignal(str)
    near_top = QtCore.pyqtSignal()
    bottom_reached = QtCore.pyqtSignal()
    reply_requested = QtCore.pyqtSignal(str, str, str, str)
    document_lost = QtCore.pyqtSignal()
    last_seen_changed = QtCore.pyqtSignal(str, str, str)
    mention_jump_requested = QtCore.pyqtSignal()
    reaction_jump_requested = QtCore.pyqtSignal()
    zoom_changed = QtCore.pyqtSignal(float)
    media_save_requested = QtCore.pyqtSignal(str)
    media_copy_requested = QtCore.pyqtSignal(str)
    media_open_requested = QtCore.pyqtSignal(str, str)
    share_requested = QtCore.pyqtSignal(str)
    bookmark_requested = QtCore.pyqtSignal(str)
    add_contact_requested = QtCore.pyqtSignal(str)
    note_requested = QtCore.pyqtSignal(str)
    reaction_anchor = QtCore.pyqtSignal(int, int, int, int)
    anchor_scroll_failed = QtCore.pyqtSignal()
    divider_passed = QtCore.pyqtSignal()
    anchor_visible = QtCore.pyqtSignal(str)
    viewport_settled = QtCore.pyqtSignal()
    preserve_settled = QtCore.pyqtSignal()
    inline_audio_state_changed = QtCore.pyqtSignal(str, bool, bool, str)

    def __init__(self, theme: ChatThemeFactory | None = None, parent=None):
        super().__init__(parent)
        self._theme = theme or ChatThemeFactory()
        self._zoom = 1.0
        self._avatar_radius = 20
        self._notes_enabled = False
        self._visible_refs: list[str] = []
        self._chat_key = ""
        self._snapshot_restores = 0
        self._pending_anchor_ref = ""
        self._pending_anchor_ts = ""
        self._media_prepare_pending: set[str] = set()
        self._anchor_watchdog_token = 0
        self._last_seen_sig: tuple[str, str, str] = ("", "", "")
        self._last_scroll_fraction = 1.0
        self._scroll_suspended = False
        self._anchor_restore_pending = False
        self._bottom_locked = False
        self._unread_count = 0
        self._unseen_target = ""
        self._unseen_anchor = ""
        self._bottom_emit_pending = False
        self._frame_probe_armed = False
        self._preserve_pending = False
        self._preserve_seq = 0
        self._shutting_down = False
        self._scene_bound = True
        self._watched_window = None
        self._mention_count = 0
        self._reaction_count = 0
        self.highlight_nick = ""
        self.mention_senders = False
        # Sliding render window over the complete Python-side window. 0 keeps
        # every row materialized (direct QmlChatView tests and tiny chats).
        self._window_rows = 0
        # The source list is never truncated, but only rows touching the
        # active QML window are converted by ``_row()`` (which builds HTML,
        # media info and avatars).  ``_source_rows`` is a parallel cache of
        # materialized rows; ``None`` marks an entry that is still raw.
        self._source_rows: list[dict | None] = []
        self._source_values: list[dict] = []
        self._source_lazy: list[bool] = []
        self._source_builder = None
        self._source_marker_index: int | None = None
        self._window_start = 0
        self._window_end = 0
        self._sliding_window = False

        self._model = MessageListModel(self)
        self._bridge = ChatQmlBridge(self)
        self._connect_bridge()

        self.setResizeMode(
            QtQuickWidgets.QQuickWidget.ResizeMode.SizeRootObjectToView)
        # Never leave the widget transparent over an unpainted (black) backing
        # store: the QML scene paints its own background, but a failed first
        # frame must still show the chat surface.
        self.setClearColor(QtGui.QColor("#ffffff"))
        try:
            self.sceneGraphError.connect(self._on_scene_graph_error)
        except (AttributeError, TypeError):
            pass
        self.rootContext().setContextProperty("chatModel", self._model)
        self.rootContext().setContextProperty("chatBridge", self._bridge)
        self.setSource(QtCore.QUrl.fromLocalFile(_QML_FILE))
        self._root = self.rootObject()
        if self._root is None:
            raise RuntimeError("QML chat view failed to load: %s" % _QML_FILE)
        self._apply_theme()
        self._apply_view_options()
        self._watch_window()
        self._sync_poll_active()
        logger.debug(
            "QML[view] created root=%r platform=%s quick=%s rhi=%s",
            self._root, os.environ.get("QT_QPA_PLATFORM", ""),
            os.environ.get("QT_QUICK_BACKEND", ""),
            os.environ.get("QSG_RHI_BACKEND", ""))

    # ── setup ────────────────────────────────────────────────────

    def bind_scene(self) -> None:
        """Mark this shared scene as owned by the active tab."""
        self._scene_bound = True
        self._watch_window()
        self._sync_poll_active()

    def unbind_scene(self) -> None:
        """Drop transient state so a moved scene cannot feed the next tab.

        The QML object itself survives the tab switch, but its pending settle,
        bottom, anchor and preserve callbacks belong to the old conversation.
        Invalidate them while the scene is parked between tabs.
        """
        self._scene_bound = False
        root = self._root
        if root is not None:
            try:
                root.setProperty("typingText", "")
                token = int(root.property("_modelReplaceToken") or 0) + 1
                root.setProperty("_modelReplaceToken", token)
                root.setProperty("_modelReplacing", False)
            except (AttributeError, TypeError, RuntimeError):
                pass
        self._bottom_emit_pending = False
        self._preserve_pending = False
        self._preserve_seq += 1
        self._anchor_watchdog_token += 1
        self._anchor_restore_pending = False
        self._scroll_suspended = False
        self._bottom_locked = False
        self._pending_anchor_ref = ""
        self._pending_anchor_ts = ""
        self._visible_refs = []
        self._last_seen_sig = ("", "", "")
        self._unseen_target = ""
        self._unseen_anchor = ""
        self._sliding_window = False
        self._set_view_active(False)
        logger.debug("QML[unbind] rows=%d", self._model.rowCount())

    def _watch_window(self) -> None:
        """Observe the top-level window for minimize/show/hide changes."""
        try:
            window = self.window()
        except (AttributeError, RuntimeError):
            window = None
        if window is self._watched_window:
            return
        old = self._watched_window
        if old is not None:
            try:
                old.removeEventFilter(self)
            except (AttributeError, RuntimeError):
                pass
        self._watched_window = window
        if window is not None:
            try:
                window.installEventFilter(self)
            except (AttributeError, RuntimeError):
                pass

    def _window_is_minimized(self) -> bool:
        self._watch_window()
        window = self._watched_window
        if window is None:
            return False
        try:
            if window.isMinimized():
                return True
        except (AttributeError, RuntimeError):
            pass
        try:
            handle = window.windowHandle()
            if handle is not None and handle.visibility() == (
                    QtGui.QWindow.Visibility.Minimized):
                return True
        except (AttributeError, RuntimeError):
            pass
        return False

    def _poll_active(self) -> bool:
        """Whether visible polling may run for this view."""
        if self._shutting_down or not self._scene_bound:
            return False
        try:
            if not self.isVisible():
                return False
        except RuntimeError:
            return False
        if self._window_is_minimized():
            return False
        window = self._watched_window
        if window is not None:
            try:
                if not window.isVisible():
                    return False
            except (AttributeError, RuntimeError):
                pass
        return True

    def reports_seen_allowed(self) -> bool:
        """Whether this view may advance seen/bottom state right now."""
        if self._shutting_down or not self._scene_bound:
            return False
        return not self._window_is_minimized()

    def _set_view_active(self, active: bool) -> None:
        root = getattr(self, "_root", None)
        if root is None:
            return
        try:
            root.setProperty("viewActive", bool(active))
        except RuntimeError:
            pass

    def _sync_poll_active(self) -> None:
        if self._shutting_down:
            self._set_view_active(False)
            return
        self._watch_window()
        active = self._poll_active()
        self._set_view_active(active)
        if active:
            QtCore.QTimer.singleShot(0, self._send_visible_refs_if_active)

    def _send_visible_refs_if_active(self) -> None:
        if self._poll_active():
            self._call("sendVisibleRefsNow")

    def event(self, event) -> bool:
        if event.type() in (
                QtCore.QEvent.Type.ParentChange,
                QtCore.QEvent.Type.Show,
                QtCore.QEvent.Type.Hide,
                QtCore.QEvent.Type.WindowStateChange,
                QtCore.QEvent.Type.WindowActivate,
                QtCore.QEvent.Type.WindowDeactivate):
            QtCore.QTimer.singleShot(0, self._sync_poll_active)
        return super().event(event)

    def eventFilter(self, obj, event) -> bool:
        if obj is self._watched_window and event.type() in (
                QtCore.QEvent.Type.WindowStateChange,
                QtCore.QEvent.Type.Show,
                QtCore.QEvent.Type.Hide,
                QtCore.QEvent.Type.WindowActivate,
                QtCore.QEvent.Type.WindowDeactivate):
            QtCore.QTimer.singleShot(0, self._sync_poll_active)
        return super().eventFilter(obj, event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._watch_window()
        self._sync_poll_active()
        self._arm_frame_probe()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._sync_poll_active()

    def _connect_bridge(self) -> None:
        b = self._bridge
        b.linkClicked.connect(self.link_clicked)
        b.replyRequested.connect(self.reply_requested)
        b.mediaSaveRequested.connect(self.media_save_requested)
        b.mediaCopyRequested.connect(self.media_copy_requested)
        b.mediaOpenRequested.connect(self.media_open_requested)
        b.shareRequested.connect(self.share_requested)
        b.bookmarkRequested.connect(self.bookmark_requested)
        b.addContactRequested.connect(self.add_contact_requested)
        b.noteRequested.connect(self.note_requested)
        b.copyTextRequested.connect(self._copy_text)
        b.primarySelectionRequested.connect(self._set_primary_selection)
        b.mentionClicked.connect(self.mention_jump_requested)
        b.reactionClicked.connect(self.reaction_jump_requested)
        b.jumpClicked.connect(self._jump_to_unseen_or_bottom)
        b.reactionAnchor.connect(self.reaction_anchor)
        b.messageContextRequested.connect(self._show_message_context)
        b.nearTop.connect(self._on_near_top_bridge)
        b.bottomReached.connect(self._on_bottom_reached_bridge)
        b.dividerPassedRequested.connect(self.divider_passed)
        b.scrollPositionChanged.connect(self._on_scroll_state)
        b.visibleRefsChanged.connect(self._on_visible_refs)
        b.anchorVisible.connect(self.anchor_visible)
        b.viewportSettled.connect(self.viewport_settled)
        b.settleDebug.connect(self._on_settle_debug)
        b.nearDebug.connect(self._on_near_debug)
        b.wheelDebug.connect(self._on_wheel_debug)
        b.preserveSettled.connect(self._on_preserve_settled)
        b.zoomRequested.connect(self._on_zoom_step)
        b.inlineAudioStateChanged.connect(self._emit_inline_audio_state)
        b.mediaPrepareRequested.connect(self._prepare_inline_media)

    def _emit_inline_audio_state(self, owner: str, active: bool,
                                 playing: bool, url: str) -> None:
        self.inline_audio_state_changed.emit(
            str(owner or ""), bool(active), bool(playing), str(url or ""))

    def set_chat_key(self, jid: str) -> None:
        """Record the tab currently bound to this shared QML scene."""
        key = str(jid or "")
        if key == self._chat_key:
            return
        self._chat_key = key
        self._set_property("chatKey", self._chat_key)

    def stop_inline_audio(self, owner: str = "") -> None:
        """Stop persistent inline audio owned by *owner* (all when empty)."""
        self._call("stopInlineAudioFor", str(owner or ""))

    def _apply_theme(self) -> None:
        if self._root is None:
            return
        palette = QtGui.QGuiApplication.palette()
        bg = self._theme._chat_bg_color or palette.base().color().name()
        text = self._theme._chat_text_color or palette.text().color().name()
        bg_color = QtGui.QColor(bg)
        unread = ("#60a5fa" if bg_color.isValid()
                  and bg_color.lightnessF() < 0.5 else "#1d4ed8")
        muted = (self._theme._chat_muted_color
                 or palette.placeholderText().color().name())
        colors = {"incoming": "#333333", "outgoing": "#0066cc",
                  "status": "#888888", "greyed": "#999999"}
        css = getattr(self._theme, "_current_variant_css", "") or ""
        for key, value in _VARIANT_COLOR_RE.findall(css):
            colors[key] = value
        chat_family = (getattr(self._theme, "_font_family", "") or "")
        chat_point = int(getattr(self._theme, "_font_size_pt", 0) or 0)
        nick_family = (getattr(self._theme, "_nick_font_family", "") or "")
        nick_point = int(getattr(self._theme, "_nick_font_size_pt", 0) or 0)
        custom_body = bool(chat_family or chat_point)
        body_family = ((chat_family or "sans-serif") if custom_body else "")
        body_size = (self._px(chat_point or 13) if custom_body
                     else self._px_default(16))
        sender_family = nick_family or (body_family if custom_body
                                        else "Helvetica")
        sender_size = (self._px(nick_point) if nick_point
                       else self._px_default(11))
        time_family = body_family if custom_body else "Helvetica"
        time_size = self._px_default(9)
        try:
            from stanza_im.ui.emoji_picker_dialog import emoji_font_family
            emoji_family = emoji_font_family()
        except Exception:
            emoji_family = ""
        action_bg = palette.alternateBase().color().name()
        action_hover = palette.mid().color().name()
        action_fg = palette.text().color().name()
        self._root.setProperty("backgroundColor", bg)
        self.setClearColor(QtGui.QColor(bg))
        self._root.setProperty("unreadColor", unread)
        self._root.setProperty("textColor", text)
        self._root.setProperty("mutedColor", muted)
        self._root.setProperty("actionBgColor", action_bg)
        self._root.setProperty("actionHoverColor", action_hover)
        self._root.setProperty("actionFgColor", action_fg)
        self._root.setProperty("actionFontSize", self._px_default(10))
        self._root.setProperty("actionWidth", max(17, self._px_default(17)))
        self._root.setProperty("actionHeight", max(14, self._px_default(14)))
        self._root.setProperty("actionBarHeight",
                               max(16, self._px_default(16)))
        self._root.setProperty(
            "actionSlotWidth",
            max(95, 5 * max(17, self._px_default(17)) + 10))
        self._root.setProperty(
            "separatorColor",
            getattr(self._theme, "_chat_separator_color", "") or muted)
        self._root.setProperty("incomingColor", colors["incoming"])
        self._root.setProperty("outgoingColor", colors["outgoing"])
        self._root.setProperty("statusColor", colors["status"])
        self._root.setProperty("highlightColor",
                               getattr(self._theme, "_highlight_color",
                                       "#e53935"))
        self._root.setProperty("unreadLabel", tr("chat_unread_marker"))
        self._root.setProperty("deliveredLabel", tr("msg_delivered"))
        self._root.setProperty("reactionMoreTooltip",
                               tr("reaction_list_title"))
        placeholder = find_icon("wb-image.svg")
        self._root.setProperty(
            "mediaPlaceholder",
            QtCore.QUrl.fromLocalFile(placeholder).toString()
            if placeholder else "")
        self._root.setProperty("bodyFontFamily", body_family)
        self._root.setProperty("bodyFontSize", body_size)
        self._root.setProperty("senderFontFamily", sender_family)
        self._root.setProperty("senderFontSize", sender_size)
        self._root.setProperty("timeFontFamily", time_family)
        self._root.setProperty("timeFontSize", time_size)
        self._root.setProperty("emojiFontFamily", emoji_family)
        self._root.setProperty("fontFamily", body_family)
        self._root.setProperty("fontSize", body_size)
        self._root.setProperty("actionReactLabel", tr("chat_react"))
        self._root.setProperty("actionReplyLabel", tr("chat_reply"))
        self._root.setProperty("actionEditLabel", tr("chat_edit"))
        self._root.setProperty("actionDeleteLabel", tr("chat_delete"))
        self._root.setProperty("actionModerateLabel", tr("chat_moderate"))
        self._root.setProperty("actionMenuLabel", tr("chat_menu"))

    def _on_scene_graph_error(self, *args) -> None:
        message = " ".join(str(arg) for arg in args)
        logger.warning("QMLSCENE[error] %s", message)

    def _arm_frame_probe(self) -> None:
        if self._frame_probe_armed or self._root is None:
            return
        self._frame_probe_armed = True
        QtCore.QTimer.singleShot(0, self._prime_frame)
        QtCore.QTimer.singleShot(450, self._check_first_frame)

    def _prime_frame(self) -> None:
        """Force the first QQuickWidget frame after the tab becomes visible."""
        if self._shutting_down or self._root is None:
            return
        try:
            self.update()
            self._root.update()
            # A grab forces the render-control path to produce a frame even
            # when the initial expose was missed after a long idle period.
            self.grabFramebuffer()
        except (AttributeError, RuntimeError):
            pass

    def _check_first_frame(self) -> None:
        if (self._shutting_down or self._root is None
                or not self.isVisible()
                or not logger.isEnabledFor(logging.DEBUG)):
            return
        try:
            bg = self._root.property("backgroundColor")
            bg_color = (bg if isinstance(bg, QtGui.QColor)
                        else QtGui.QColor(str(bg or "")))
            image = self.grabFramebuffer()
        except (AttributeError, RuntimeError, TypeError):
            return
        if image is None or image.isNull() or image.width() < 2:
            logger.warning("QMLPAINT[empty] bg=%r", bg)
            return
        points = [
            (1, 1), (image.width() - 2, 1),
            (1, image.height() - 2),
            (image.width() - 2, image.height() - 2),
            (image.width() // 2, image.height() // 2),
        ]
        lightness = [image.pixelColor(x, y).lightness()
                     for x, y in points if 0 <= x < image.width()
                     and 0 <= y < image.height()]
        black = bool(lightness) and max(lightness) <= 2
        if black and bg_color.lightness() > 30 and self._model.rowCount() > 0:
            logger.warning(
                "QMLPAINT[black] bg=%s size=%dx%d rows=%d status=%s "
                "quick=%s rhi=%s", bg, image.width(), image.height(),
                self._model.rowCount(), self.status(),
                os.environ.get("QT_QUICK_BACKEND", ""),
                os.environ.get("QSG_RHI_BACKEND", ""))
        else:
            logger.debug(
                "QMLPAINT[frame] bg=%s size=%dx%d rows=%d black=%s",
                bg, image.width(), image.height(),
                self._model.rowCount(), black)

    def _px(self, points: float) -> int:
        """Convert a CSS ``pt`` value to QML pixels, honouring chat zoom."""
        return max(8, int(round(float(points) * (4.0 / 3.0) * self._zoom)))

    def _px_default(self, pixels: float) -> int:
        """Scale a WebEngine CSS pixel size by the chat zoom."""
        return max(8, int(round(float(pixels) * self._zoom)))

    def _apply_view_options(self) -> None:
        if self._root is None:
            return
        self._root.setProperty("chatKey", self._chat_key)
        self._root.setProperty("avatarRadius", int(self._avatar_radius))
        self._root.setProperty("notesEnabled", bool(self._notes_enabled))
        self._root.setProperty("mentionSenders", bool(self.mention_senders))
        self._root.setProperty("scrollSuspended", bool(self._scroll_suspended))
        self._root.setProperty("anchorRestorePending",
                               bool(self._anchor_restore_pending))
        self._root.setProperty("bottomLocked", bool(self._bottom_locked))
        self._root.setProperty(
            "debugImages", logger.isEnabledFor(logging.DEBUG))
        self._root.setProperty(
            "debugBottom", logger.isEnabledFor(logging.DEBUG))
        try:
            interval = int(
                QtGui.QGuiApplication.styleHints().mouseDoubleClickInterval())
        except (AttributeError, TypeError, ValueError):
            interval = 400
        self._root.setProperty("multiClickInterval", max(100, interval))

    def _call(self, name: str, *args) -> None:
        if self._shutting_down:
            return
        root = self._root
        if root is None:
            return
        try:
            if not args:
                QtCore.QMetaObject.invokeMethod(root, name)
            else:
                QtCore.QMetaObject.invokeMethod(
                    root, name, QtCore.Qt.ConnectionType.DirectConnection,
                    *[QtCore.Q_ARG(QtCore.QVariant, arg) for arg in args])
        except (TypeError, RuntimeError):
            pass

    def _set_property(self, name: str, value) -> None:
        if self._shutting_down:
            return
        try:
            if self._root is not None:
                self._root.setProperty(name, value)
        except RuntimeError:
            # A deferred highlight/anchor callback can outlive its QQuickWidget.
            self._root = None

    @staticmethod
    def _normalize_selection_text(text: str) -> str:
        """Normalize Qt rich-text line separators to plain ``\n``."""
        return (str(text or "")
                .replace("\r\n", "\n")
                .replace("\r", "\n")
                .replace("\u2028", "\n")
                .replace("\u2029", "\n"))

    def _copy_text(self, text: str) -> None:
        value = self._normalize_selection_text(text)
        if value:
            QtWidgets.QApplication.clipboard().setText(value)

    def _set_primary_selection(self, text: str) -> None:
        value = self._normalize_selection_text(text)
        if not value:
            return
        try:
            QtWidgets.QApplication.clipboard().setText(
                value, QtGui.QClipboard.Mode.Selection)
            logger.debug("QMLSELECT[primary] chars=%d", len(value))
        except (AttributeError, RuntimeError, TypeError):
            logger.debug("QMLSELECT[primary] unavailable")

    def copy_selection(self) -> str:
        """Copy the current QML selection and return the copied text."""
        root = self._root
        if root is None:
            return ""
        try:
            value = QtCore.QMetaObject.invokeMethod(
                root, "selectionText", QtCore.Q_RETURN_ARG(QtCore.QVariant))
        except (TypeError, RuntimeError):
            return ""
        text = self._normalize_selection_text(str(value or ""))
        self._copy_text(text)
        return text

    def clear_selection(self) -> None:
        self._call("clearSelection")

    # ── ChatView API: messages ───────────────────────────────────

    def _hydrate_media_item(self, item: dict, service) -> dict:
        """Attach cached thumbnail/dimensions/preview policy to a media item."""
        from stanza_im.include import media as media_mod
        item = dict(item or {})
        url = str(item.get("url") or "")
        if not url:
            return item
        if not item.get("kind"):
            item["kind"] = media_mod.media_kind(
                url, str(item.get("media_type") or "") or None) or "file"
        if not item.get("name"):
            item["name"] = media_mod.filename_from_url(url)
        item.setdefault("fallback_urls", [])
        item.setdefault("resolvedUrl",
                        str(item.get("resolved_url")
                            or item.get("resolvedUrl") or ""))
        if item.get("kind") != "image":
            return item
        thumb_path = ""
        if service is not None:
            try:
                path = service.cache.thumb_path(url)
                if path:
                    thumb_path = path
                    item["thumbnailFile"] = (
                        QtCore.QUrl.fromLocalFile(path).toString())
                    item["thumbnail"] = ""
                else:
                    uri = service.cached_thumb_uri(url)
                    if uri:
                        item["thumbnail"] = uri
                register = getattr(service, "register_media", None)
                if callable(register):
                    register(item)
                resolve = getattr(service, "resolved_url", None)
                if callable(resolve):
                    resolved = resolve(url)
                    if resolved:
                        item["resolvedUrl"] = str(resolved)
                        item["resolved_url"] = str(resolved)
            except Exception:  # noqa: BLE001 - preview data is best effort
                pass
        width, height = self._preview_dimensions(item, thumb_path)
        item["previewWidth"] = width
        item["previewHeight"] = height
        item["previewDimsKnown"] = bool(
            (int(item.get("width") or 0) > 0
             and int(item.get("height") or 0) > 0) or thumb_path)
        inline_w, inline_h = self._preview_box_size(item, thumb_path, 96)
        item["inlineWidth"] = inline_w
        item["inlineHeight"] = inline_h
        gw, gh = self._preview_box_size(item, thumb_path, 150)
        if gh > 105:
            scale = 105.0 / float(gh)
            gw = max(1, int(round(gw * scale)))
            gh = 105
        item["galleryWidth"] = gw
        item["galleryHeight"] = gh
        preview = self._media_preview_ready(item)
        if preview and not self._media_image_allowed(item):
            preview = False
        item["preview"] = bool(preview)
        return item

    def _hydrate_media_items(self, values: dict, body: str,
                             media: dict, service) -> list[dict]:
        from stanza_im.include import media as media_mod
        raw = values.get("mediaItems")
        if raw is None:
            raw = (values.get("media") or {}).get("media_items") \
                if isinstance(values.get("media"), dict) else None
        if raw is None:
            raw = media_mod.media_items_for_body(body, media)
        out = []
        for item in raw or []:
            if not isinstance(item, dict) or not item.get("url"):
                continue
            out.append(self._hydrate_media_item(item, service))
        return out

    def _gallery_href_qml(self, ref: str, index: int, url: str = "") -> str:
        from urllib.parse import quote
        if ref:
            return "stanza:gallery:%s/%d" % (
                quote(str(ref), safe=""), index)
        return "stanza:view:image/%s" % quote(str(url or ""), safe="")

    def _qml_inline_image_html(self, item: dict, index: int, total: int,
                               ref: str) -> str:
        href = html_mod.escape(self._gallery_href_qml(
            ref, index, str(item.get("url") or "")))
        if total > 1:
            return (f'<a href="{href}">\U0001f5bc {index + 1}</a>')
        thumb = str(item.get("thumbnailFile") or item.get("thumbnail") or "")
        if not thumb:
            return f'<a href="{href}">\U0001f5bc</a>'
        width = int(item.get("inlineWidth") or 96)
        height = int(item.get("inlineHeight") or 72)
        return (f'<a href="{href}"><img src="{html_mod.escape(thumb)}" '
                f'width="{width}" height="{height}"></a>')

    def _row(self, values: dict, *, kind: str = "message") -> dict:
        row = {name: values.get(name) for name in _ROLE_NAMES}
        row["kind"] = values.get("kind") or kind
        body = str(values.get("body") or "")
        action = bool(body.startswith("/me ") and row["kind"] != "status")
        if action:
            row["kind"] = "action"
            body = body[4:]
            values = dict(values)
            values["body"] = body
        row["body"] = body
        row["time"] = str(values.get("time") or values.get("timestamp") or "")
        row["rawTime"] = str(values.get("rawTime")
                            or values.get("raw_timestamp") or "")
        row["stanzaId"] = str(values.get("stanzaId")
                             or values.get("stanza_id") or "")
        row["avatar"] = str(values.get("avatar")
                           or values.get("user_icon_path") or "")
        row["senderColor"] = str(values.get("senderColor")
                                or values.get("sender_color") or "")
        row["direction"] = str(values.get("direction") or "incoming")
        row["isNext"] = bool(values.get("isNext", values.get("is_next")))
        row["messageId"] = str(values.get("messageId")
                              or values.get("message_id") or "")
        row["replyAbleId"] = str(values.get("replyAbleId")
                                or values.get("reply_able_id") or "")
        row["replyAuthor"] = str(values.get("replyAuthor")
                                or values.get("reply_author") or "")
        quote = values.get("replyQuote", values.get("reply_quote"))
        row["replyQuote"] = self._quote_dict(quote)
        row["reactions"] = values.get("reactions") or []
        row["edited"] = bool(values.get("edited"))
        row["retracted"] = bool(values.get("retracted"))
        row["retractMarker"] = bool(values.get("retractMarker",
                                               values.get("retract_marker")))
        row["retractReason"] = str(values.get("retractReason")
                                  or values.get("retract_reason") or "")
        row["retractBy"] = str(values.get("retractBy")
                              or values.get("retract_by") or "")
        row["moderatable"] = bool(values.get("moderatable"))
        row["encrypted"] = bool(values.get("encrypted"))
        media = dict(values.get("media") or {})
        if not media.get("url"):
            from stanza_im.include import media as media_mod
            from stanza_im.include.utils import _URL_RE
            match = _URL_RE.search(str(values.get("body") or ""))
            if match:
                url = match.group(0).rstrip(").,;!?")
                kind = media_mod.media_kind(url)
                if kind:
                    media = {"url": url, "kind": kind,
                             "media_type": "", "name": ""}
        if media.get("url") and not media.get("kind"):
            from stanza_im.include import media as media_mod
            media["kind"] = media_mod.media_kind(
                str(media.get("url") or ""),
                str(media.get("media_type") or "") or None) or "file"
        if media.get("url"):
            media.setdefault("playbackFile", "")
            media.setdefault("playbackPending", False)
            media.setdefault("playbackError", "")
            media.setdefault(
                "resolvedUrl",
                str(media.get("resolved_url") or media.get("resolvedUrl")
                    or ""))
        service = getattr(self._theme, "_media", None)
        thumb_path = ""
        if service is not None and media.get("url"):
            url = str(media.get("url") or "")
            if media.get("kind") == "video":
                try:
                    original = service.cache.original_path(url) or ""
                except Exception:
                    original = ""
                media["playbackFile"] = (
                    QtCore.QUrl.fromLocalFile(original).toString()
                    if original else "")
                media["playbackPending"] = False
                media["playbackError"] = ""
            if media.get("kind") == "image":
                try:
                    path = service.cache.thumb_path(url)
                    if path:
                        thumb_path = path
                        media["thumbnailFile"] = (
                            QtCore.QUrl.fromLocalFile(path).toString())
                        # QML reads the cached file directly; keeping the
                        # base64 copy in the model would duplicate every
                        # preview string in memory.
                        media["thumbnail"] = ""
                    else:
                        uri = service.cached_thumb_uri(url)
                        if uri:
                            media["thumbnail"] = uri
                except Exception:
                    pass
            try:
                register = getattr(service, "register_media", None)
                if callable(register):
                    register(media)
                resolve = getattr(service, "resolved_url", None)
                if callable(resolve):
                    resolved = resolve(url)
                    if resolved:
                        media["resolvedUrl"] = str(resolved)
                        media["resolved_url"] = str(resolved)
            except Exception:
                pass
        if media.get("kind") == "image":
            width, height = self._preview_dimensions(media, thumb_path)
            media["previewWidth"] = width
            media["previewHeight"] = height
            media["previewDimsKnown"] = bool(
                (int(media.get("width") or 0) > 0
                 and int(media.get("height") or 0) > 0) or thumb_path)
        if not media.get("name") and media.get("url"):
            from stanza_im.include.media import filename_from_url
            media["name"] = filename_from_url(str(media.get("url") or ""))
        preview = self._media_preview_ready(media)
        if (preview and media.get("kind") == "image"
                and not self._media_image_allowed(media)):
            preview = False
        media["preview"] = preview
        row["media"] = media
        items = self._hydrate_media_items(
            values, str(values.get("body") or ""), media, service)
        row["mediaItems"] = items
        gallery = [item for item in items
                   if item.get("kind") == "image" and item.get("preview")]
        row_ref = str(values.get("ref") or row["replyAbleId"]
                      or row["messageId"] or row["stanzaId"] or "")
        inline_mode = False
        gallery_items: list[dict] = []
        inline_render = None
        if gallery:
            from stanza_im.include.media import strip_media_urls
            media_urls = []
            for item in gallery:
                for candidate in ([item.get("url"),
                                   item.get("resolvedUrl"),
                                   item.get("resolved_url")]
                                  + list(item.get("fallback_urls") or [])):
                    candidate = str(candidate or "")
                    if candidate and candidate not in media_urls:
                        media_urls.append(candidate)
            stripped = strip_media_urls(
                body,
                {"url": media_urls[0] if media_urls else "",
                 "fallback_urls": media_urls[1:]})
            has_text = bool(re.search(r"[^\W_]", stripped, re.UNICODE))
            has_spans = any(item.get("spans") for item in gallery)
            inline_mode = has_text and has_spans
            if inline_mode:
                from html import unescape as _unescape
                by_url = {}
                for index, item in enumerate(gallery):
                    for candidate in ([item.get("url"),
                                       item.get("resolvedUrl"),
                                       item.get("resolved_url")]
                                      + list(item.get("fallback_urls") or [])):
                        candidate = str(candidate or "")
                        if candidate:
                            by_url[_unescape(candidate)] = (index, item)
                total = len(gallery)

                def inline_render(url, _by_url=by_url, _total=total,
                                  _ref=row_ref):
                    found = _by_url.get(_unescape(str(url or "")))
                    if found is None:
                        return None
                    return self._qml_inline_image_html(
                        found[1], found[0], _total, _ref)

                if total > 1:
                    gallery_items = gallery
                body_for_html = body
            else:
                gallery_items = gallery if len(gallery) > 1 else []
                body_for_html = stripped if gallery_items else (
                    self._body_without_media_url(body, media)
                    if preview else body)
        else:
            body_for_html = body
            if preview:
                body_for_html = self._body_without_media_url(body, media)
        row["mediaGallery"] = gallery_items
        row["mediaInlineShown"] = bool(inline_mode or gallery_items)
        body_html = values.get("bodyHtml") or values.get("body_html")
        if body_html is None:
            body_html = self._body_html(values, body_for_html,
                                        inline_media=inline_render)
        row["bodyHtml"] = str(body_html or "")
        if action:
            from stanza_im.include.utils import escape_html
            sender = str(row.get("sender") or "")
            row["displayHtml"] = (
                "* %s %s" % (escape_html(sender), row["bodyHtml"]))
            row["displayText"] = "* %s %s" % (sender, body)
        else:
            row["displayHtml"] = row["bodyHtml"]
            row["displayText"] = body
        row["unreadMarker"] = bool(values.get("unreadMarker",
                                             values.get("unread_marker")))
        row["outgoing"] = bool(values.get("outgoing"))
        row["delivered"] = bool(values.get("delivered"))
        row["readTitle"] = str(values.get("readTitle")
                              or values.get("read_title") or "")
        row["hats"] = values.get("hats") or []
        row["quickResponse"] = values.get("quickResponse",
                                          values.get("quick_response"))
        row["quickResponseRef"] = str(
            values.get("quickResponseRef")
            or values.get("quick_response_ref") or "")
        row["quickResponseActive"] = bool(
            values.get("quickResponseActive",
                       values.get("quick_response_active")))
        row["ref"] = (str(values.get("ref") or row["replyAbleId"]
                         or row["messageId"] or row["stanzaId"] or ""))
        return row

    @staticmethod
    def _preview_box_size(media: dict, path: str = "",
                          max_size: int = 200) -> tuple[int, int]:
        """Logical thumbnail box for QML, preserving the image aspect ratio."""
        max_size = max(16, int(max_size or 200))
        width = height = 0
        try:
            width = int((media or {}).get("width", 0) or 0)
            height = int((media or {}).get("height", 0) or 0)
        except (TypeError, ValueError):
            width = height = 0
        if width <= 0 or height <= 0:
            width = height = 0
            if path:
                try:
                    from stanza_im.include.images import image_file_size
                    width, height = image_file_size(path)
                except Exception:  # noqa: BLE001 - metadata is best effort
                    width = height = 0
        if width <= 0 or height <= 0:
            return (max_size, max(1, int(round(max_size * 0.6))))
        scale = min(1.0, max_size / float(width), max_size / float(height))
        return (max(1, int(round(width * scale))),
                max(1, int(round(height * scale))))

    def _preview_dimensions(self, media: dict, path: str) -> tuple[int, int]:
        service = getattr(self._theme, "_media", None)
        max_size = int(getattr(service, "_size", 0) or 0) or 200
        return self._preview_box_size(media, path, max_size)

    def _media_image_allowed(self, media: dict) -> bool:
        """Whether an image is below the per-chat preview size limit."""
        theme = self.__dict__.get("_theme")
        try:
            limit = int(getattr(theme, "_media_limit_mb", 0) or 0)
        except (TypeError, ValueError):
            limit = 0
        if limit <= 0:
            return True
        try:
            size = int((media or {}).get("size", 0) or 0)
        except (TypeError, ValueError):
            size = 0
        service = getattr(theme, "_media", None)
        if not size and service is not None:
            try:
                size = int(service.cache.info(
                    str((media or {}).get("url") or "")).get("size", 0) or 0)
            except Exception:
                size = 0
        return not size or size <= limit * 1024 * 1024

    def _media_preview_ready(self, media: dict) -> bool:
        """Whether a QML media card/player will be shown for *media*."""
        service = getattr(self._theme, "_media", None)
        url = str((media or {}).get("url") or "")
        if service is None or not url:
            return False
        if not url.startswith(("http://", "https://")):
            return False
        try:
            return bool(service.previewable(url, media))
        except Exception:  # noqa: BLE001 - preview policy is best effort
            return False

    def _body_without_media_url(self, body: str, media: dict) -> str:
        """Strip all media URLs once the preview card replaces the link."""
        text = body
        try:
            text, _visible = self._theme._media_body(body, media)
        except Exception:  # noqa: BLE001
            text = body
        try:
            from stanza_im.include.media import strip_media_urls
            text = strip_media_urls(text, media)
        except Exception:  # noqa: BLE001 - fall back to the primary URL only
            url = str((media or {}).get("url") or "")
            if url and url in text:
                text = text.replace(url, "", 1)
                text = re.sub(r"[ \t]{2,}", " ", text).strip()
        return text

    def _body_html(self, values: dict, body_text: str | None = None,
                   inline_media=None) -> str:
        raw_body = values.get("body") if body_text is None else body_text
        body = str(raw_body or "")
        if not body:
            return ""
        try:
            html = self._theme._transform_body(
                body,
                styled=not bool(values.get("unstyled")),
                highlight_nick=self.highlight_nick,
                geo_ref=str(values.get("replyAbleId")
                            or values.get("message_id") or ""),
                markup=values.get("markup"),
                allow_media=False, inline_media=inline_media)
        except Exception:
            html = body
        try:
            from stanza_im.ui.emoji_picker_dialog import emoji_font_family
            html = wrap_emoji_html(html, emoji_font_family())
        except Exception:  # noqa: BLE001 - font probing must never break chat
            pass
        html = self._qml_quote_html(html)
        return html

    def _qml_quote_html(self, html: str) -> str:
        """Turn XEP-0393 blockquotes into markup QML Text renders reliably.

        QML's rich-text engine ignores the CSS ``border-left`` used by the
        WebEngine skin.  It also mishandles a table nested inside another
        table: trailing text after the inner table loses the outer bar.  Keep
        one outer table and mark nested levels with an inline bar instead.
        """
        if not html or "<blockquote" not in html.lower():
            return html
        muted = str(getattr(self._theme, "_chat_muted_color", "") or "")
        if not re.fullmatch(r"#[0-9a-fA-F]{3,8}", muted):
            muted = "#9aa0a6"
        background = ui_theme.auto_color(
            getattr(self._theme, "_chat_bg_color", "") or "",
            role=QtGui.QPalette.ColorRole.Base)
        quote_bg = ui_theme.blend(muted, background, 0.12).name()

        def row_start() -> str:
            return ('<tr><td bgcolor="%s" width="3"></td>'
                    '<td bgcolor="%s" style="padding-left:8px;">'
                    % (muted, quote_bg))

        out: list[str] = []
        depth = 0
        pos = 0
        for match in _QUOTE_MARKUP_RE.finditer(html):
            out.append(html[pos:match.start()])
            if match.group(1) is None:
                # A <br> inside the outer quote starts a new visual line with
                # its own bar and background.  Nested quotes keep the inline
                # bar instead of nesting tables.
                if depth == 1:
                    out.append("</td></tr>" + row_start())
                else:
                    out.append(match.group(0))
                pos = match.end()
                continue
            closing = bool(match.group(1))
            if not closing:
                depth += 1
                if depth == 1:
                    out.append(
                        '<table cellspacing="0" cellpadding="0" border="0">'
                        + row_start())
                else:
                    out.append('<span style="color:%s;">▍ </span>' % muted)
            else:
                if depth > 1:
                    out.append("<br>")
                depth = max(0, depth - 1)
                if depth == 0:
                    out.append("</td></tr></table>")
            pos = match.end()
        out.append(html[pos:])
        return "".join(out)

    @staticmethod
    def _quote_dict(value) -> dict:
        if not value:
            return {}
        try:
            sender, snippet, target = value
        except (TypeError, ValueError):
            return {}
        return {"sender": str(sender or ""), "snippet": str(snippet or ""),
                "target": str(target or "")}

    # ── sliding render window ────────────────────────────────────

    def set_window_rows(self, rows: int) -> None:
        """Limit how many prepared rows are materialized in the QML model.

        0 disables the window (all source rows are rendered).  The Python
        source list is never truncated, so unread state and history paging
        remain unchanged; only QML delegate memory is bounded.
        """
        try:
            limit = max(0, int(rows or 0))
        except (TypeError, ValueError):
            limit = 0
        if limit == self._window_rows:
            return
        self._window_rows = limit
        if not self._source_rows:
            return
        total = len(self._source_rows)
        if limit <= 0:
            start, end = 0, total
        else:
            start = max(0, total - limit)
            end = total
        self._apply_window(start, end, preserve=False)

    def _first_window_ref(self) -> str:
        for ref in self._visible_refs:
            if ref and self._source_ref_index(ref) >= 0:
                return ref
        if self._root is not None:
            try:
                first = int(self._root.property("firstVisibleIndex") or 0)
            except (TypeError, ValueError):
                first = 0
            if first >= 0 and self._model.rowCount() > first:
                return self._model.refAt(first)
        if self._model.rowCount():
            return self._model.refAt(0)
        return ""

    @staticmethod
    def _row_matches_ref(row: dict, ref: str) -> bool:
        return any(str(row.get(key) or "") == ref for key in (
            "ref", "replyAbleId", "messageId", "stanzaId",
            "origin_id", "message_id", "stanza_id", "archive_id"))

    @staticmethod
    def _raw_matches_ref(raw: dict, ref: str) -> bool:
        if not isinstance(raw, dict):
            return False
        return any(str(raw.get(key) or "") == ref for key in (
            "ref", "replyAbleId", "reply_able_id", "messageId",
            "message_id", "stanzaId", "stanza_id", "origin_id",
            "archive_id"))

    def _materialize_row(self, index: int) -> dict:
        """Build (and cache) one QML row only when it enters a window."""
        if index < 0 or index >= len(self._source_rows):
            return {}
        row = self._source_rows[index]
        if row is not None:
            return row
        raw = self._source_values[index]
        values = raw
        if (self._source_builder is not None
                and self._source_lazy[index]):
            values = self._source_builder(raw)
        row = self._row(values)
        if self._source_marker_index == index:
            row["unreadMarker"] = True
        self._source_rows[index] = row
        return row

    def _materialize_rows(self, start: int, end: int) -> list[dict]:
        total = len(self._source_rows)
        start = max(0, min(int(start), total))
        end = max(start, min(int(end), total))
        return [self._materialize_row(index) for index in range(start, end)]

    def _source_ref_index(self, ref: str) -> int:
        ref = str(ref or "")
        if not ref:
            return -1
        for index, row in enumerate(self._source_rows):
            if row is not None:
                if self._row_matches_ref(row, ref):
                    return index
            elif self._raw_matches_ref(self._source_values[index], ref):
                return index
        return -1

    def _source_update(self, ref: str, values: dict) -> bool:
        index = self._source_ref_index(ref)
        if index < 0:
            return False
        row = self._materialize_row(index)
        changed = False
        for key, value in (values or {}).items():
            if row.get(key) != value:
                row[key] = value
                changed = True
        return changed

    def _update_receipt(self, ref: str, values: dict) -> bool:
        """Update a delivery/read mark on the row matched by any stable id."""
        ref = str(ref or "")
        if not ref:
            return False
        index = self._source_ref_index(ref)
        changed = False
        target = ref
        if index >= 0:
            row = self._materialize_row(index)
            target = str(row.get("ref") or ref)
            changed = self._source_update(ref, values)
        # The model can still hold a rendered row with the same stable id even
        # if its source row lies outside the current source window.
        rendered = bool(self._model.update_ref(target, values))
        if not rendered and target != ref:
            rendered = bool(self._model.update_ref(ref, values))
        return changed or rendered

    def _replace_window_rows(self, rows: list[dict], anchor_ref: str = "",
                             anchor_offset: float = 0.0) -> None:
        """Replace the whole QML window with the model-reset settle path."""
        self._call("clearSelection")
        anchor_index = -1
        if anchor_ref:
            anchor_index = next(
                (index for index, row in enumerate(rows)
                 if str(row.get("ref") or "") == anchor_ref), -1)
        self._call("beginModelReplace")
        self._model.replace_rows(rows, force_reset=True)
        if anchor_index >= 0:
            self._call("finishModelReplacePreserve", anchor_index,
                       float(anchor_offset or 0.0))
        else:
            self._call("finishModelReplace")
        logger.debug(
            "QMLWINDOW rows=%d start=%s end=%s anchor=%r/%d",
            len(rows), self._window_start, self._window_end,
            anchor_ref, anchor_index)

    def _apply_window(self, start: int, end: int, anchor_ref: str = "",
                      preserve: bool = True, anchor_offset: float = 0.0,
                      old_window: tuple[int, int] | None = None) -> bool:
        total = len(self._source_rows)
        if not total:
            self._model.clear()
            self._window_start = self._window_end = 0
            return False
        start = max(0, min(int(start), total))
        end = max(start, min(int(end), total))
        if self._window_rows > 0:
            if end - start > self._window_rows:
                end = start + self._window_rows
            if end > total:
                end = total
                start = max(0, end - self._window_rows)
        old_start, old_end = (
            old_window if old_window is not None
            else (self._window_start, self._window_end))
        if (start, end) == (old_start, old_end):
            return False
        # A slide invalidates the row indexes used by the QML selection
        # controller; never let it publish a stale multi-thousand-character
        # selection after the window has moved.
        self._call("clearSelection")
        overlap = start < old_end and end > old_start
        if not overlap:
            self._window_start, self._window_end = start, end
            self._replace_window_rows(
                self._materialize_rows(start, end),
                anchor_ref if preserve else "",
                anchor_offset if preserve else 0.0)
            return True
        else:
            if start < old_start:
                self._model.prepend(
                    self._materialize_rows(start, old_start))
            if start > old_start:
                self._model.remove_prefix(start - old_start)
            if end > old_end:
                self._model.append_rows(
                    self._materialize_rows(old_end, end))
            if end < old_end:
                self._model.remove_suffix(old_end - end)
        self._window_start, self._window_end = start, end
        if preserve and anchor_ref:
            index = self._model.find_index(anchor_ref)
            if index < 0:
                index = min(max(0, index),
                            max(0, self._model.rowCount() - 1))
            if index >= 0:
                offset = float(anchor_offset or 0.0)
                QtCore.QTimer.singleShot(
                    0, lambda target=index, off=offset: self._call(
                        "scrollToAnchor", max(0, target), off))
        return True

    def _slide_window(self, direction: int, step: int = 50) -> bool:
        if self._window_rows <= 0:
            return False
        total = len(self._source_rows)
        if total <= self._window_rows:
            return False
        start, end = self._window_start, self._window_end
        if direction < 0:
            if start <= 0:
                return False
            new_start = max(0, start - step)
            new_end = min(total, new_start + self._window_rows)
        else:
            if end >= total:
                return False
            new_end = min(total, end + step)
            new_start = max(0, new_end - self._window_rows)
        anchor = self._first_window_ref()
        return self._apply_window(new_start, new_end, anchor)

    def _on_near_top_bridge(self) -> None:
        if not self._scene_bound or not self.reports_seen_allowed():
            return
        if self._slide_window(-1):
            return
        self.near_top.emit()

    def _on_bottom_reached_bridge(self) -> None:
        if not self._scene_bound or not self.reports_seen_allowed():
            return
        if self._slide_window(1):
            return
        self._on_bottom_reached()

    def add_message(self, **kwargs) -> str:
        row = self._row(kwargs)
        if row.get("unreadMarker"):
            self._set_unread_marker("")
        if self._window_rows <= 0:
            self._source_values.append(kwargs)
            self._source_lazy.append(False)
            self._source_rows.append(row)
            self._window_end = len(self._source_rows)
            self._model.append(row)
        else:
            at_tail = self._window_end >= len(self._source_rows)
            self._source_values.append(kwargs)
            self._source_lazy.append(False)
            self._source_rows.append(row)
            if at_tail:
                self._model.append(row)
                count = self._window_end - self._window_start + 1
                slack = min(QML_WINDOW_SLACK, max(0, self._window_rows // 2))
                cap = self._window_rows + slack
                if count > cap:
                    drop = count - self._window_rows
                    self._model.remove_prefix(drop)
                    self._window_start += drop
                self._window_end = len(self._source_rows)
            else:
                self._window_end = min(self._window_end,
                                       len(self._source_rows))
        if row.get("unreadMarker"):
            self._source_marker_index = len(self._source_rows) - 1
        return ""

    def prepend_messages(self, messages: list[dict],
                         keep_position: bool = True) -> None:
        raw_rows = list(messages or [])
        rows = [self._row(entry) for entry in raw_rows]
        if not rows:
            return
        self._call("clearSelection")
        anchor = self._first_window_ref() if keep_position else ""
        old_start, old_end = self._window_start, self._window_end
        self._source_values[0:0] = raw_rows
        self._source_lazy[0:0] = [False] * len(raw_rows)
        self._source_rows[0:0] = rows
        n = len(rows)
        if self._source_marker_index is not None:
            self._source_marker_index += n
        if self._window_rows <= 0:
            first = 0
            anchor_ref = ""
            if keep_position:
                for ref in self._visible_refs:
                    if ref and self._model.find_index(ref) >= 0:
                        anchor_ref = ref
                        break
                if self._root is not None:
                    try:
                        first = int(
                            self._root.property("firstVisibleIndex") or 0)
                    except (TypeError, ValueError):
                        first = 0
                if first < 0:
                    first = 0
                if not anchor_ref:
                    row_count = self._model.rowCount()
                    if row_count:
                        anchor_ref = self._model.refAt(
                            min(first, row_count - 1))
                self._preserve_pending = True
                self._preserve_seq += 1
                seq = self._preserve_seq
                QtCore.QTimer.singleShot(
                    1500, lambda: self._preserve_timeout(seq))
            self._model.prepend(rows)
            self._window_start, self._window_end = (
                0, len(self._source_rows))
            if keep_position:
                index = (self._model.find_index(anchor_ref)
                         if anchor_ref else -1)
                if index < 0:
                    index = min(first + n,
                                max(0, self._model.rowCount() - 1))
                QtCore.QTimer.singleShot(
                    0, lambda target=index: self._call(
                        "preserveAtIndex", max(0, target), 0.0))
            return
        start = max(0, old_start - n)
        end = min(len(self._source_rows), start + self._window_rows)
        if keep_position:
            self._preserve_pending = True
            self._preserve_seq += 1
            seq = self._preserve_seq
            QtCore.QTimer.singleShot(
                1500, lambda: self._preserve_timeout(seq))
        # The source slice grew by *n* at the front, so the rows already in
        # the model now occupy ``old_start + n .. old_end + n``.  Passing the
        # shifted bounds lets the overlap branch prepend/trim the model
        # against the slice it actually holds instead of treating the old
        # tail as if it still lived at the start of the new source.
        changed = self._apply_window(start, end, anchor,
                                     preserve=keep_position,
                                     old_window=(old_start + n, old_end + n))
        if not changed:
            # The source list changed even though the numeric window indices
            # came back to the same values (e.g. a prepend at the tail).  The
            # model still holds the old source slice, so refresh it through
            # the model-replace settle path instead of leaving a stale range.
            self._window_start, self._window_end = start, end
            self._replace_window_rows(
                self._materialize_rows(start, end),
                anchor if keep_position else "")

    def add_status(self, text: str, timestamp: str = "") -> None:
        stamp = str(timestamp or "").strip()
        if stamp:
            from stanza_im.include.utils import ts_to_time
            stamp = ts_to_time(stamp)
        self.add_message(body=text, bodyHtml=text, time=stamp,
                         kind="status")

    def _replace_source(self, values: list[dict], builder,
                        lazy: bool,
                        marker_index: int | None = None) -> None:
        self._call("beginModelReplace")
        self._call("clearSelection")
        values = list(values or [])
        self._source_values = values
        self._source_lazy = [bool(lazy)] * len(values)
        self._source_rows = [None] * len(values)
        self._source_builder = builder if lazy else None
        if (marker_index is not None and 0 <= int(marker_index) < len(values)):
            self._source_marker_index = int(marker_index)
        else:
            self._source_marker_index = None
        total = len(values)
        if self._window_rows > 0 and total > self._window_rows:
            start = total - self._window_rows
        else:
            start = 0
        end = total
        window = self._materialize_rows(start, end)
        fallback_marker = False
        if start > 0 and window:
            if lazy:
                fallback_marker = bool(
                    self._source_marker_index is not None
                    and self._source_marker_index < start)
            else:
                fallback_marker = any(
                    bool(raw.get("unreadMarker",
                                 raw.get("unread_marker")))
                    for raw in values[:start] if isinstance(raw, dict))
        if fallback_marker:
            # The unread separator fell outside the rendered tail.  Keep the
            # block visible by marking the first rendered row instead of
            # silently dropping the separator.
            window = list(window)
            first = dict(window[0])
            first["unreadMarker"] = True
            window[0] = first
        self._model.replace_rows(window, force_reset=True)
        self._window_start, self._window_end = start, end
        self._call("finishModelReplace")

    def replace_messages(self, messages: list[dict]) -> None:
        """Replace the source window and render its tail in one reset."""
        self._replace_source(messages, None, False)

    def replace_entries(self, entries: list[dict], builder,
                        marker_index: int | None = None) -> None:
        """Replace the source with lazy entries and materialize its window.

        *builder* receives one raw entry and returns the ChatView payload that
        ``_row()`` converts; older/offscreen entries are not converted until a
        window slide or jump needs them.
        """
        self._replace_source(entries, builder, True, marker_index)

    def export_render_snapshot(self) -> dict | None:
        """Hand the prepared source window to a tab for a later return."""
        if self._shutting_down:
            return None
        return {
            "rows": self._source_rows,
            "lazy": self._source_lazy,
            "marker_index": self._source_marker_index,
            "window_start": self._window_start,
            "window_end": self._window_end,
        }

    def restore_render_snapshot(self, snapshot: dict, entries: list[dict],
                                builder, marker_index: int | None = None) -> bool:
        """Restore a tab's cached source rows without rebuilding them."""
        if self._shutting_down or not isinstance(snapshot, dict):
            return False
        rows = snapshot.get("rows")
        lazy = snapshot.get("lazy")
        if not isinstance(rows, list) or not isinstance(lazy, list):
            return False
        values = list(entries or [])
        if len(rows) != len(values) or len(lazy) != len(values):
            return False
        if marker_index is not None and not (
                0 <= int(marker_index) < len(values)):
            marker_index = None
        cached_marker = snapshot.get("marker_index")
        cached_marker = (int(cached_marker) if cached_marker is not None
                         else None)
        if cached_marker != marker_index:
            return False
        for index, row in enumerate(rows):
            if isinstance(row, dict) and row.get("unreadMarker"):
                cleaned = dict(row)
                cleaned["unreadMarker"] = False
                rows[index] = cleaned
        total = len(values)
        if not total:
            start = end = 0
            window: list[dict] = []
        else:
            start = int(snapshot.get("window_start") or 0)
            end = int(snapshot.get("window_end") or 0)
            start = max(0, min(start, total))
            end = max(start, min(end, total))
            if self._window_rows > 0 and end - start > self._window_rows:
                end = start + self._window_rows
            if end <= start:
                start = (max(0, total - self._window_rows)
                         if self._window_rows > 0 else 0)
                end = total
            window = rows[start:end]
            if any(not isinstance(row, dict) for row in window):
                return False
        fallback_marker = False
        if start > 0 and window:
            fallback_marker = bool(
                marker_index is not None and marker_index < start)
        if fallback_marker:
            window = list(window)
            first = dict(window[0])
            first["unreadMarker"] = True
            window[0] = first
        elif marker_index is not None and start <= marker_index < end:
            offset = marker_index - start
            if not window[offset].get("unreadMarker"):
                window = list(window)
                row = dict(window[offset])
                row["unreadMarker"] = True
                window[offset] = row
                rows[marker_index] = row
        self._call("beginModelReplace")
        self._call("clearSelection")
        self._source_values = values
        self._source_lazy = lazy
        self._source_rows = rows
        self._source_builder = builder
        self._source_marker_index = (
            int(marker_index) if marker_index is not None else None)
        self._window_start, self._window_end = start, end
        self._model.replace_rows(window, force_reset=True)
        self._call("finishModelReplace")
        self._snapshot_restores += 1
        return True

    def prepare_replace(self) -> None:
        """Reset viewport bookkeeping before one bulk model replace.

        Unlike :meth:`clear` this keeps the current QML delegates alive until
        ``replace_messages``/``replace_entries`` swaps the model once.
        """
        self._call("clearSelection")
        self._visible_refs = []
        self._last_seen_sig = ("", "", "")
        self._last_scroll_fraction = 0.0

    def add_prepared(self, html_node: str) -> None:
        return

    def clear(self) -> None:
        self._call("clearSelection")
        self._source_rows = []
        self._source_values = []
        self._source_lazy = []
        self._source_builder = None
        self._source_marker_index = None
        self._window_start = self._window_end = 0
        self._model.clear()
        self._visible_refs = []
        self._last_seen_sig = ("", "", "")
        self._last_scroll_fraction = 0.0

    def update_reactions(self, ref_id: str, reactions_html: str) -> None:
        return

    def update_reactions_data(self, ref_id: str,
                              reactions: list[dict]) -> bool:
        ref = str(ref_id or "")
        values = {"reactions": list(reactions or [])}
        self._source_update(ref, values)
        return self._model.update_ref(ref, values)

    def update_message(self, ref_id: str, values: dict) -> bool:
        """Replace a rendered row from a ChatWidget entry payload."""
        ref = str(ref_id or "")
        row = self._row(values)
        self._source_update(ref, row)
        return self._model.update_ref(ref, row)

    def replace_message_ref(self, ref_id: str, html_node: str) -> None:
        return

    def update_sender_avatar(self, sender: str, path: str) -> None:
        sender = str(sender or "")
        path = str(path or "")
        if not sender:
            return
        for index, row in enumerate(self._source_rows):
            if row is not None:
                if str(row.get("sender") or "") == sender:
                    row["avatar"] = path
            elif not self._source_lazy[index]:
                raw = self._source_values[index]
                if (isinstance(raw, dict)
                        and str(raw.get("sender") or "") == sender):
                    raw["avatar"] = path
                    raw["user_icon_path"] = path
        for row in self._model.rows():
            if str(row.get("sender") or "") != sender:
                continue
            ref = str(row.get("ref") or "")
            if ref:
                self._model.update_ref(ref, {"avatar": path})

    def refresh_avatars(self) -> None:
        return

    def _update_media_fields(self, url: str, values: dict) -> None:
        url = str(url or "")
        if not url:
            return
        for row in self._source_rows:
            if row is None:
                continue
            media = row.get("media") or {}
            if str(media.get("url") or "") != url:
                continue
            merged = dict(media)
            merged.update(values or {})
            row["media"] = merged
        self._model.update_media(url, values)

    def _update_gallery_thumbnail(self, url: str, values: dict) -> None:
        """Propagate a ready thumbnail into inline/gallery media items."""
        url = str(url or "")
        if not url:
            return
        for row in self._source_rows:
            if row is None:
                continue
            items = row.get("mediaItems") or []
            gallery = row.get("mediaGallery") or []
            if not any(str((item or {}).get("url") or "") == url
                       for item in list(items) + list(gallery)
                       if isinstance(item, dict)):
                continue
            new_items = []
            image_positions = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                item = dict(item)
                if str(item.get("url") or "") == url:
                    item.update(values)
                    item["preview"] = True
                    if item.get("thumbnailFile"):
                        item["thumbnail"] = ""
                    item["previewWidth"] = values.get(
                        "previewWidth", item.get("previewWidth", 200))
                    item["previewHeight"] = values.get(
                        "previewHeight", item.get("previewHeight", 120))
                if item.get("kind") == "image":
                    image_positions.append(item)
                new_items.append(item)
            new_gallery = []
            for item in gallery:
                if not isinstance(item, dict):
                    continue
                item = dict(item)
                if str(item.get("url") or "") == url:
                    item.update(values)
                    item["preview"] = True
                    if item.get("thumbnailFile"):
                        item["thumbnail"] = ""
                new_gallery.append(item)
            updates = {"mediaItems": new_items, "mediaGallery": new_gallery}
            body_html = str(row.get("bodyHtml") or "")
            if (row.get("mediaInlineShown") and len(image_positions) == 1
                    and str(image_positions[0].get("url") or "") == url):
                item = image_positions[0]
                thumb = str(item.get("thumbnailFile")
                            or item.get("thumbnail") or "")
                if thumb:
                    width = int(item.get("inlineWidth") or 96)
                    height = int(item.get("inlineHeight") or 72)
                    img = (f'<img src="{html_mod.escape(thumb)}" '
                           f'width="{width}" height="{height}">')
                    match = re.search(
                        r'<a href="[^"]*stanza:gallery:[^"]*/0"[^>]*>.*?</a>',
                        body_html)
                    if match:
                        open_tag = match.group(0).split('>', 1)[0] + '>'
                        body_html = (body_html[:match.start()] + open_tag
                                     + img + '</a>'
                                     + body_html[match.end():])
                        updates["bodyHtml"] = body_html
                        if row.get("kind") == "action":
                            from stanza_im.include.utils import escape_html
                            updates["displayHtml"] = (
                                "* %s %s" % (
                                    escape_html(str(row.get("sender") or "")),
                                    body_html))
                        else:
                            updates["displayHtml"] = body_html
            row.update(updates)
            row_ref = str(row.get("ref") or "")
            if row_ref:
                self._model.update_ref(row_ref, updates)

    def _prepare_media_failed(self, url: str, message: str) -> None:
        logger.debug("MEDIA[prepare-failed] url=%s error=%s", url, message)
        self._update_media_fields(url, {
            "playbackFile": "",
            "playbackPending": False,
            "playbackError": str(message or "Media playback failed"),
        })

    def _prepare_inline_media(self, url: str) -> None:
        """Resolve a QML inline video to a cached local file before playing."""
        url = str(url or "")
        if not url or self._shutting_down:
            return
        service = getattr(self._theme, "_media", None)
        if service is None:
            self._prepare_media_failed(url, "Media playback failed")
            return
        try:
            local = service.cache.original_path(url) or ""
        except Exception:
            local = ""
        if local:
            values = {
                "playbackFile": QtCore.QUrl.fromLocalFile(local).toString(),
                "playbackPending": False,
                "playbackError": "",
            }
            try:
                resolved = service.resolved_url(url)
            except Exception:
                resolved = ""
            if resolved:
                values["resolvedUrl"] = resolved
                values["resolved_url"] = resolved
            self._update_media_fields(url, values)
            return
        if url in self._media_prepare_pending:
            return
        self._media_prepare_pending.add(url)
        self._update_media_fields(url, {
            "playbackPending": True,
            "playbackError": "",
        })

        def _ready(path: str) -> None:
            self._media_prepare_pending.discard(url)
            if self._shutting_down:
                return
            if not path:
                self._prepare_media_failed(url, "Media playback failed")
                return
            values = {
                "playbackFile": QtCore.QUrl.fromLocalFile(path).toString(),
                "playbackPending": False,
                "playbackError": "",
            }
            try:
                resolved = service.resolved_url(url)
            except Exception:
                resolved = ""
            if resolved:
                values["resolvedUrl"] = resolved
                values["resolved_url"] = resolved
            self._update_media_fields(url, values)

        def _error(exc) -> None:
            self._media_prepare_pending.discard(url)
            if self._shutting_down:
                return
            if isinstance(exc, FileNotFoundError):
                message = tr("history_media_missing")
            else:
                message = str(exc or "").strip() or "Media playback failed"
            self._prepare_media_failed(url, message)

        try:
            service.ensure_original_async(url, _ready, _error)
        except Exception as exc:  # noqa: BLE001 - reported on the card
            self._media_prepare_pending.discard(url)
            self._prepare_media_failed(url, str(exc))

    def set_media_thumbnail(self, url: str, data_uri: str) -> None:
        values = {"thumbnail": data_uri}
        service = getattr(self._theme, "_media", None)
        path = ""
        if service is not None:
            try:
                resolved = service.resolved_url(url)
                if resolved:
                    values["resolvedUrl"] = str(resolved)
                    values["resolved_url"] = str(resolved)
            except Exception:
                pass
            try:
                path = service.cache.thumb_path(url) or ""
                if path:
                    values["thumbnailFile"] = (
                        QtCore.QUrl.fromLocalFile(path).toString())
                    values["thumbnail"] = ""
            except Exception:
                pass
        if path:
            media = {}
            for index, row in enumerate(self._source_rows):
                if row is not None:
                    candidate = row.get("media") or {}
                else:
                    raw = self._source_values[index]
                    candidate = (raw.get("media") or {}
                                 if isinstance(raw, dict) else {})
                if str(candidate.get("url") or "") == url:
                    media = dict(candidate)
                    break
            width, height = self._preview_dimensions(media, path)
            values["previewWidth"] = width
            values["previewHeight"] = height
            values["previewDimsKnown"] = True
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("QMLTHUMB url=%s uri=%s file=%s", url,
                         _image_source_debug(data_uri),
                         _image_source_debug(values.get("thumbnailFile")))
        for index, row in enumerate(self._source_rows):
            if row is not None:
                media = row.get("media") or {}
                if str(media.get("url") or "") == url:
                    media.update(values)
                    row["media"] = media
            elif not self._source_lazy[index]:
                raw = self._source_values[index]
                if not isinstance(raw, dict):
                    continue
                media = raw.get("media") or {}
                if str(media.get("url") or "") == url:
                    media = dict(media)
                    media.update(values)
                    raw["media"] = media
        self._model.update_media(url, values)
        self._update_gallery_thumbnail(url, values)

    def mark_message_delivered(self, message_id: str) -> None:
        ref = str(message_id or "")
        self._update_receipt(ref, {"delivered": True})

    def mark_message_read(self, ref_id: str, title: str = "") -> None:
        ref = str(ref_id or "")
        self._update_receipt(ref, {"readTitle": str(title or "")})

    def set_typing_indicator(self, text: str = "") -> None:
        self._set_property("typingText", str(text or ""))

    def set_mds_throttle(self, seconds: int) -> None:
        return

    def render_message_html(self, *args, **kwargs) -> str:
        return ""

    def set_quick_responses(self, active_refs) -> None:
        refs = {str(ref) for ref in (active_refs or []) if ref}
        for index, row in enumerate(self._source_rows):
            if row is not None:
                ref = str(row.get("quickResponseRef") or "")
                active = bool(ref and ref in refs)
                if bool(row.get("quickResponseActive")) != active:
                    row["quickResponseActive"] = active
            elif not self._source_lazy[index]:
                raw = self._source_values[index]
                if not isinstance(raw, dict):
                    continue
                ref = str(raw.get("quickResponseRef")
                          or raw.get("quick_response_ref") or "")
                active = bool(ref and ref in refs)
                raw["quickResponseActive"] = active
                if "quick_response_active" in raw:
                    raw["quick_response_active"] = active
        for row in self._model.rows():
            ref = str(row.get("quickResponseRef") or "")
            active = bool(ref and ref in refs)
            if bool(row.get("quickResponseActive")) != active:
                if ref:
                    self._model.update_ref(ref, {"quickResponseActive": active})

    # ── ChatView API: scroll / viewport ──────────────────────────

    def _ensure_tail_window(self) -> bool:
        """Make the QML window contain the newest source rows.

        A jump to the bottom must not walk the sliding window in 50-row steps:
        reaching the end of an older window triggers one near-bottom slide and
        the anchor preservation scrolls back to the old reading position, so a
        single click only advanced one window page.  Apply the tail slice
        directly (without an anchor) before scrolling to the last delegate.
        """
        if self._window_rows <= 0:
            return False
        total = len(self._source_rows)
        if total <= self._window_rows:
            return False
        if self._window_end >= total:
            return False
        start = max(0, total - self._window_rows)
        return self._apply_window(start, total, preserve=False)

    def scroll_to_bottom(self) -> None:
        self._cancel_anchor_state()
        self._ensure_tail_window()
        self._call("scrollToBottom")
        QtCore.QTimer.singleShot(0, lambda: self._call("sendVisibleRefsNow"))

    def ensure_ref_window(self, message_id: str) -> bool:
        """Make *message_id* part of the rendered window (for jumps)."""
        ref = str(message_id or "")
        if self._model.find_index(ref) >= 0:
            return True
        self._ensure_window_ref(ref)
        return self._model.find_index(ref) >= 0

    def _ensure_window_ref(self, message_id: str) -> None:
        if self._window_rows <= 0:
            return
        index = self._source_ref_index(message_id)
        if index < 0:
            return
        total = len(self._source_rows)
        start = max(0, min(index - self._window_rows // 2,
                           total - self._window_rows))
        end = min(total, start + self._window_rows)
        self._apply_window(start, end, preserve=False)

    def scroll_anchor(self) -> tuple[str, float]:
        """The live viewport anchor: first visible stable ref and top offset."""
        root = self._root
        if root is None:
            return "", 0.0
        try:
            value = QtCore.QMetaObject.invokeMethod(
                root, "scrollAnchor",
                QtCore.Q_RETURN_ARG(QtCore.QVariant))
        except (AttributeError, TypeError, RuntimeError):
            return "", 0.0
        if hasattr(value, "toVariant"):
            value = value.toVariant()
        if isinstance(value, (list, tuple)) and len(value) >= 2:
            try:
                offset = max(0.0, float(value[1] or 0.0))
            except (TypeError, ValueError):
                offset = 0.0
            return str(value[0] or ""), offset
        return "", 0.0

    def scroll_to_anchor(self, message_id: str,
                         offset: float = 0.0) -> bool:
        """Restore the reading anchor at its viewport offset after replace."""
        ref = str(message_id or "")
        if not ref:
            return False
        offset = max(0.0, float(offset or 0.0))
        index = self._model.find_index(ref)
        if index < 0:
            source_index = self._source_ref_index(ref)
            if source_index < 0:
                return False
            if self._window_rows > 0:
                total = len(self._source_rows)
                start = max(0, min(
                    source_index - self._window_rows // 2,
                    total - self._window_rows))
                end = min(total, start + self._window_rows)
                self._apply_window(
                    start, end, anchor_ref=ref, preserve=True,
                    anchor_offset=offset)
                index = self._model.find_index(ref)
                if index < 0:
                    return False
                # The model replace may still be settling: park the same
                # offset through the QML pending-preserve path.
                self._call("scrollToAnchor", int(index), offset)
                return True
            index = self._model.find_index(ref)
            if index < 0:
                return False
        self._call("scrollToAnchor", int(index), offset)
        return True

    def scroll_to_message(self, message_id: str, highlight: bool = True,
                          timestamp: str = "", anchor_restore: bool = False,
                          pin: bool = False) -> None:
        self._ensure_window_ref(message_id)
        index = self._model.find_index(message_id)
        if index < 0 and timestamp:
            index = self._index_for_time(timestamp)
        if index < 0:
            if anchor_restore:
                logger.debug("QMLANCHOR[miss] ref=%r ts=%r",
                             message_id, timestamp)
                self._cancel_anchor_state()
                self.anchor_scroll_failed.emit()
                self.viewport_settled.emit()
            return
        row = self._model.row(index) or {}
        target = str(row.get("ref") or message_id or "")
        self._call("scrollToIndex", int(index), True)
        if highlight and not anchor_restore:
            self._flash_message(target)
        if anchor_restore:
            self._pending_anchor_ref = target
            self._pending_anchor_ts = str(timestamp
                                          or row.get("rawTime") or "")
            self._anchor_restore_pending = True
            self._scroll_suspended = True
            self._bottom_locked = True
            self._apply_view_options()
            self._arm_anchor_watchdog()
            QtCore.QTimer.singleShot(0, lambda: self._call("sendVisibleRefsNow"))

    def _ensure_window_time(self, timestamp: str) -> None:
        if self._window_rows <= 0:
            return
        stamp = str(timestamp or "")
        if not stamp:
            return
        best = -1
        for index, row in enumerate(self._source_rows):
            if row is not None:
                value = str(row.get("rawTime") or "")
            else:
                raw = self._source_values[index]
                value = str(raw.get("rawTime")
                            or raw.get("raw_timestamp")
                            or raw.get("timestamp") or "") \
                    if isinstance(raw, dict) else ""
            if value and value <= stamp:
                best = index
        if best < 0:
            return
        total = len(self._source_rows)
        start = max(0, min(best - self._window_rows // 2,
                           total - self._window_rows))
        end = min(total, start + self._window_rows)
        self._apply_window(start, end, preserve=False)

    def scroll_to_time(self, timestamp: str,
                       anchor_restore: bool = False) -> None:
        stamp = str(timestamp or "")
        self._ensure_window_time(stamp)
        index = self._index_for_time(stamp)
        if index < 0:
            if anchor_restore:
                logger.debug("QMLANCHOR[miss-time] ts=%r", stamp)
                self._cancel_anchor_state()
                self.anchor_scroll_failed.emit()
                self.viewport_settled.emit()
            return
        row = self._model.row(index) or {}
        target = str((row or {}).get("ref") or "")
        self._call("scrollToIndex", int(index), True)
        if not anchor_restore:
            self._flash_message(target)
        if anchor_restore:
            self._pending_anchor_ref = target
            self._pending_anchor_ts = stamp
            self._anchor_restore_pending = True
            self._scroll_suspended = True
            self._bottom_locked = True
            self._apply_view_options()
            self._arm_anchor_watchdog()
            QtCore.QTimer.singleShot(0, lambda: self._call("sendVisibleRefsNow"))

    def _cancel_anchor_state(self) -> None:
        self._pending_anchor_ref = ""
        self._pending_anchor_ts = ""
        self._anchor_watchdog_token += 1
        self._scroll_suspended = False
        self._anchor_restore_pending = False
        self._bottom_locked = False
        self._apply_view_options()
        QtCore.QTimer.singleShot(
            0, lambda: self._call("reportBottomIfAtEnd"))

    def _arm_anchor_watchdog(self) -> None:
        self._anchor_watchdog_token += 1
        token = self._anchor_watchdog_token
        QtCore.QTimer.singleShot(2500, lambda: self._anchor_timeout(token))

    def _anchor_timeout(self, token: int) -> None:
        if self._shutting_down or token != self._anchor_watchdog_token:
            return
        if not self._anchor_restore_pending:
            return
        logger.debug("QMLANCHOR[timeout] ref=%r ts=%r",
                     self._pending_anchor_ref, self._pending_anchor_ts)
        self._cancel_anchor_state()
        self.anchor_scroll_failed.emit()
        self.viewport_settled.emit()

    def _finish_anchor_visible(self, ref: str = "") -> None:
        if not self._scene_bound:
            return
        target = str(ref or self._pending_anchor_ref or "")
        self._pending_anchor_ref = ""
        self._pending_anchor_ts = ""
        self._anchor_watchdog_token += 1
        self._scroll_suspended = False
        self._anchor_restore_pending = False
        self._bottom_locked = False
        self._apply_view_options()
        QtCore.QTimer.singleShot(
            0, lambda: self._call("reportBottomIfAtEnd"))
        self.anchor_visible.emit(target)
        self.viewport_settled.emit()

    def _index_for_time(self, timestamp: str) -> int:
        stamp = str(timestamp or "")
        if not stamp:
            return -1
        best = -1
        for index, row in enumerate(self._model.rows()):
            value = str(row.get("rawTime") or "")
            if value and value <= stamp:
                best = index
        return best

    def scroll_fraction(self) -> float:
        value = self._root.property("scrollFraction") if self._root else 0.0
        try:
            return float(value)
        except (TypeError, ValueError):
            return self._last_scroll_fraction

    def set_scroll_fraction(self, fraction: float) -> None:
        self._call("scrollToFraction", float(fraction))

    def is_scrolled_up(self) -> bool:
        if self._anchor_restore_pending or self._scroll_suspended:
            return False
        return not bool(self._root.property("atBottom") if self._root else True)

    def at_bottom(self) -> bool:
        if self._anchor_restore_pending or self._scroll_suspended:
            return False
        return bool(self._root.property("atBottom") if self._root else True)

    def prepare_anchor_restore(self) -> None:
        self._scroll_suspended = True
        self._anchor_restore_pending = True
        self._bottom_locked = True
        self._apply_view_options()
        self._arm_anchor_watchdog()

    def cancel_anchor_restore(self) -> None:
        self._cancel_anchor_state()

    def anchor_restore_pending(self) -> bool:
        return bool(self._anchor_restore_pending)

    def release_bottom_lock(self) -> None:
        self._bottom_locked = False
        self._apply_view_options()
        self._call("releaseBottomLock")

    def suspend_scroll_reports(self) -> None:
        self._scroll_suspended = True
        self._apply_view_options()

    def resume_scroll_reports(self) -> None:
        self._scroll_suspended = False
        self._apply_view_options()

    def visible_refs(self) -> list[str]:
        return list(self._visible_refs)

    def refresh_visible_refs(self) -> None:
        if not self.reports_seen_allowed():
            return
        self._call("sendVisibleRefsNow")
        self._bridge.viewportSettled.emit()

    def request_anchor_update(self) -> None:
        if not self.reports_seen_allowed() or not self.is_scrolled_up():
            return
        self._on_scroll_state(0.0, 0.0, 0.0)

    def consume_anchor_move(self) -> bool:
        return False

    def _on_bottom_reached(self) -> None:
        """The QML list confirmed the actual last delegate is visible.

        The bottom signal is deferred by one event-loop turn and coalesced:
        the frame with the last message is allowed to paint before the
        MainWindow read-state/digest/tray/MDS work runs.  A wheel held at the
        bottom can therefore raise many QML events with only one Python
        bottom report.
        """
        if self._shutting_down or not self._scene_bound:
            return
        self._unseen_target = ""
        self._unseen_anchor = ""
        if self._bottom_emit_pending:
            return
        self._bottom_emit_pending = True
        logger.debug("QMLBOTTOM[confirmed]")
        QtCore.QTimer.singleShot(0, self._flush_bottom_reached)

    def _flush_bottom_reached(self) -> None:
        if (self._shutting_down or not self._scene_bound
                or not self._bottom_emit_pending):
            return
        self._bottom_emit_pending = False
        if self._root is None or not self.at_bottom():
            return
        logger.debug("QMLBOTTOM[emit]")
        self.bottom_reached.emit()

    def _on_settle_debug(self, text: str) -> None:
        logger.debug("QMLSETTLE %s", text)

    def _on_near_debug(self, text: str) -> None:
        logger.debug("QMLNEAR %s", text)

    def _on_wheel_debug(self, text: str) -> None:
        logger.debug("QMLWHEEL %s", text)

    def _on_zoom_step(self, direction: int) -> None:
        if self._shutting_down:
            return
        step = 0.1 if int(direction) > 0 else -0.1
        factor = max(0.5, min(3.0, self._zoom + step))
        self.set_chat_zoom(factor)
        self.zoom_changed.emit(factor)

    def _on_preserve_settled(self) -> None:
        if (self._shutting_down or not self._scene_bound
                or not self._preserve_pending):
            return
        self._preserve_pending = False
        logger.debug("QMLPRESERVE[settled]")
        self.preserve_settled.emit()

    def preserve_pending(self) -> bool:
        return bool(self._preserve_pending)

    def rearm_near_top(self) -> None:
        """Let a terminal/empty page re-arm the user's near-top gate."""
        self._call("rearmNearTop")

    def _preserve_timeout(self, seq: int) -> None:
        if (self._shutting_down or not self._scene_bound
                or seq != self._preserve_seq
                or not self._preserve_pending):
            return
        logger.debug("QMLPRESERVE[timeout]")
        self._preserve_pending = False
        self.preserve_settled.emit()

    def _on_scroll_state(self, content_y: float, content_height: float,
                         view_height: float) -> None:
        if (self._shutting_down or not self._scene_bound
                or not self.reports_seen_allowed()):
            return
        if self._scroll_suspended or self._anchor_restore_pending:
            logger.debug(
                "QMLSCROLL[blocked] y=%.1f h=%.1f view=%.1f suspended=%s "
                "pending=%s", content_y, content_height, view_height,
                self._scroll_suspended, self._anchor_restore_pending)
        else:
            # Near the end of the current window, move to newer source rows
            # before the actual bottom.  Waiting for bottom_reached is too late
            # when the old window still has a stale contentHeight.
            try:
                near_bottom = (content_height > 0
                               and content_y + view_height
                               >= content_height - 8)
            except TypeError:
                near_bottom = False
            if (near_bottom and not self._sliding_window
                    and self._window_rows > 0
                    and self._window_end < len(self._source_rows)):
                self._sliding_window = True
                try:
                    self._slide_window(1)
                finally:
                    self._sliding_window = False
        try:
            self._last_scroll_fraction = (
                1.0 if content_height <= view_height
                else max(0.0, min(1.0, content_y /
                                max(1.0, content_height - view_height))))
        except (TypeError, ValueError):
            pass

    def _on_visible_refs(self, refs_json: str) -> None:
        if (self._shutting_down or not self._scene_bound
                or not self.reports_seen_allowed()):
            return
        try:
            values = json.loads(refs_json)
        except (TypeError, ValueError, json.JSONDecodeError):
            return
        if not isinstance(values, list):
            return
        self._visible_refs = [str(value) for value in values if value]
        self._request_visible_media(values)
        if self._anchor_restore_pending and self._anchor_matches(values):
            self._finish_anchor_visible()
            return
        if self._scroll_suspended or self._anchor_restore_pending:
            logger.debug(
                "QMLSEEN[skip] suspended=%s pending=%s refs=%d",
                self._scroll_suspended, self._anchor_restore_pending,
                len(self._visible_refs))
            return
        row = self._last_visible_row(values)
        if not row:
            logger.debug("QMLSEEN[skip] no-row refs=%r",
                         self._visible_refs[:3])
            return
        ref = str(row.get("ref") or "")
        ts = str(row.get("rawTime") or "")
        sid = str(row.get("stanzaId") or "")
        signature = (ref, ts, sid)
        if not (ref or ts or sid) or signature == self._last_seen_sig:
            return
        self._last_seen_sig = signature
        logger.debug("QMLSEEN[emit] ref=%r ts=%r sid=%r", ref, ts, sid)
        self.last_seen_changed.emit(ref, ts, sid)

    def _request_visible_media(self, values: list) -> None:
        """Fetch previews only for image/video rows currently on screen.

        Building the 250-row model must not start hundreds of downloads: the
        QML row keeps a cached thumbnail when available and requests the
        remote one here, once the row is actually visible.
        """
        service = getattr(self._theme, "_media", None)
        if service is None:
            return
        requested: set[str] = set()
        for value in values or []:
            index = self._model.find_index(str(value))
            if index < 0:
                continue
            row = self._model.row(index) or {}
            media = row.get("media") or {}
            url = str(media.get("url") or "")
            if (media.get("preview") and url
                    and not media.get("thumbnail")
                    and not media.get("thumbnailFile")):
                kind = str(media.get("kind") or "")
                try:
                    if kind == "image":
                        if self._media_image_allowed(media):
                            requested.add(url)
                            service.request(url)
                    elif kind == "video":
                        service.request_video(url)
                except Exception:  # noqa: BLE001 - preview policy is best effort
                    pass
            # Gallery/inline items are requested independently of the main
            # media preview: a cached primary thumbnail must not suppress the
            # downloads of the other images in the same message.
            for item in (row.get("mediaItems") or []):
                if not isinstance(item, dict):
                    continue
                if (item.get("kind") != "image" or not item.get("preview")
                        or item.get("thumbnail")
                        or item.get("thumbnailFile")):
                    continue
                iurl = str(item.get("url") or "")
                if not iurl or iurl in requested:
                    continue
                try:
                    if self._media_image_allowed(item):
                        requested.add(iurl)
                        service.request(iurl)
                except Exception:  # noqa: BLE001
                    pass

    def _anchor_matches(self, values: list) -> bool:
        ref = str(self._pending_anchor_ref or "")
        if ref:
            return any(str(value) == ref for value in values)
        stamp = str(self._pending_anchor_ts or "")
        if not stamp:
            return False
        for value in values:
            index = self._model.find_index(str(value))
            row = self._model.row(index) if index >= 0 else None
            if row and str(row.get("rawTime") or "") == stamp:
                return True
        return False

    def _last_visible_row(self, values: list) -> dict | None:
        for value in reversed(values):
            index = self._model.find_index(str(value))
            if index < 0:
                continue
            row = self._model.row(index) or {}
            if row.get("kind") == "status":
                continue
            if row:
                return row
        return None

    @staticmethod
    def _xmpp_menu_target(link_url: str):
        from stanza_im.include.xmpp_uri import parse_xmpp_uri
        if not str(link_url or "").lower().startswith("xmpp:"):
            return None
        parsed = parse_xmpp_uri(link_url)
        if not parsed:
            return None
        jid = str(parsed.get("jid") or "")
        if "@" not in jid:
            return None
        return jid, str(parsed.get("action") or "").lower()

    def _show_message_context(self, ref: str, sender: str, time: str,
                              body: str, media_url: str, link_url: str,
                              x: int, y: int) -> None:
        """Native context menu for a QML message row."""
        if (self._shutting_down or not self._scene_bound
                or self._root is None):
            return
        menu = QtWidgets.QMenu(self)
        text = str(body or "")
        link = str(link_url or "")
        if text:
            menu.addAction(
                tr("ctx_copy"),
                lambda: QtWidgets.QApplication.clipboard().setText(text))
        if link:
            menu.addAction(
                tr("media_copy_link"),
                lambda u=link: QtWidgets.QApplication.clipboard().setText(u))
            low = link.lower()
            if low.startswith(("http://", "https://")):
                menu.addAction(
                    tr("ctx_open_link"),
                    lambda u=link: QtGui.QDesktopServices.openUrl(
                        QtCore.QUrl(u)))
            else:
                xmpp = self._xmpp_menu_target(link)
                if xmpp is not None:
                    jid, action = xmpp
                    if action not in ("roster", "subscribe"):
                        menu.addAction(
                            tr("ctx_bookmark_add"),
                            lambda j=jid: self.bookmark_requested.emit(j))
                    if action != "join":
                        menu.addAction(
                            tr("ctx_add_contact_short"),
                            lambda j=jid: self.add_contact_requested.emit(j))
        action_text = ("[%s] %s: %s" % (time, sender, text)).strip()
        if action_text:
            menu.addAction(tr("ctx_share"),
                           lambda t=action_text: self.share_requested.emit(t))
        row = (self._model.row(self._model.find_index(ref)) or {}
               if ref else {})
        if media_url:
            row_media = row.get("media") or {}
            copy_url = str(row_media.get("resolvedUrl") or "") or media_url
            resolver = getattr(getattr(self._theme, "_media", None),
                               "resolved_url", None)
            if callable(resolver):
                try:
                    resolved = resolver(media_url)
                except Exception:  # noqa: BLE001
                    resolved = ""
                if resolved:
                    copy_url = str(resolved)
            menu.addSeparator()
            menu.addAction(
                tr("media_copy_link"),
                lambda u=copy_url:
                self.media_copy_requested.emit(u))
            menu.addAction(
                tr("media_save"),
                lambda u=media_url: self.media_save_requested.emit(u))
            menu.addAction(
                tr("media_open_viewer"),
                lambda u=media_url, k="image":
                self.media_open_requested.emit(u, k))
        if ref:
            menu.addSeparator()
            menu.addAction(
                tr("chat_react"),
                lambda r=ref: self.link_clicked.emit("stanza:react:" + r))
            menu.addAction(
                tr("chat_reply"),
                lambda r=ref: self.reply_requested.emit(r, sender, sender, text))
            if row.get("outgoing"):
                menu.addAction(
                    tr("chat_edit"),
                    lambda r=ref: self.link_clicked.emit(
                        "stanza:edit:" + r))
                menu.addAction(
                    tr("chat_delete"),
                    lambda r=ref: self.link_clicked.emit(
                        "stanza:delete:" + r))
            elif row.get("moderatable"):
                menu.addAction(
                    tr("chat_moderate"),
                    lambda r=ref: self.link_clicked.emit(
                        "stanza:moderate:" + r))
        if text and self._notes_enabled:
            menu.addAction(
                tr("chat_to_note"),
                lambda t=action_text: self.note_requested.emit(t))
        try:
            menu.exec(QtCore.QPoint(int(x), int(y)))
        finally:
            menu.deleteLater()

    # ── ChatView API: counters / controls ───────────────────────

    def set_unseen_count(self, count: int,
                         target_id: str | None = None) -> None:
        self._unread_count = max(0, int(count or 0))
        if self._unread_count == 0:
            self._unseen_target = ""
            self._unseen_anchor = ""
        elif target_id is not None:
            target = str(target_id or "")
            self._unseen_target = target
            if target and not self._unseen_anchor:
                self._unseen_anchor = target
        self._set_property("unseenCount", self._unread_count)

    def set_unseen_target(self, target_id: str) -> None:
        target = str(target_id or "")
        self._unseen_target = target
        if target and self._unread_count > 0 and not self._unseen_anchor:
            self._unseen_anchor = target

    def seed_unseen(self, count: int, target_id: str = "") -> None:
        self._unread_count = max(0, int(count or 0))
        self._unseen_anchor = str(target_id or "")
        self._unseen_target = self._unseen_anchor
        self._set_property("unseenCount", self._unread_count)

    def _visible_index_bounds(self) -> tuple[int, int] | None:
        first = last = -1
        root = self._root
        if root is not None:
            try:
                first = int(root.property("firstVisibleIndex"))
                last = int(root.property("lastVisibleIndex"))
            except (TypeError, ValueError):
                first = last = -1
        if first >= 0 or last >= 0:
            if first < 0:
                first = last
            if last < first:
                last = first
            return first, last
        indices = []
        for ref in self._visible_refs:
            index = self._model.find_index(ref)
            if index >= 0:
                indices.append(index)
        if not indices:
            return None
        return min(indices), max(indices)

    def _jump_to_unseen_or_bottom(self) -> None:
        self._cancel_anchor_state()
        anchor = str(self._unseen_anchor or self._unseen_target or "")
        anchor_index = self._model.find_index(anchor) if anchor else -1
        bounds = self._visible_index_bounds()
        above_anchor = bool(anchor_index >= 0 and bounds
                            and anchor_index > bounds[1])
        if self._unread_count > 0 and above_anchor:
            first_visible, last_visible = bounds
            logger.debug(
                "QMLJUMP[anchor] ref=%r index=%d first_visible=%d "
                "last_visible=%d count=%d",
                anchor, anchor_index, first_visible, last_visible,
                self._unread_count)
            self._unseen_target = ""
            self._call("scrollToIndex", int(anchor_index), True)
            row = self._model.row(anchor_index) or {}
            self._flash_message(str(row.get("ref") or anchor))
            QtCore.QTimer.singleShot(
                0, lambda: self._call("sendVisibleRefsNow"))
            return
        self._unseen_target = ""
        first_visible = bounds[0] if bounds else -1
        last_visible = bounds[1] if bounds else -1
        logger.debug(
            "QMLJUMP[bottom] anchor=%r index=%d first_visible=%d "
            "last_visible=%d count=%d",
            anchor, anchor_index, first_visible, last_visible,
            self._unread_count)
        self.scroll_to_bottom()

    def note_new_message(self, message_id: str = "") -> None:
        self._unread_count += 1

    def set_mention_count(self, count: int) -> None:
        self._mention_count = max(0, int(count or 0))
        self._set_property("mentionCount", self._mention_count)

    def set_reaction_count(self, count: int) -> None:
        self._reaction_count = max(0, int(count or 0))
        self._set_property("reactionCount", self._reaction_count)

    def _set_unread_marker(self, target_ref: str = "") -> bool:
        """Keep exactly one unread marker in the model and cached source."""
        target = str(target_ref or "")
        source_index = self._source_ref_index(target) if target else -1
        model_index = self._model.find_index(target) if target else -1
        changed = False
        if source_index >= 0:
            self._source_marker_index = source_index
        else:
            self._source_marker_index = None
        for index, row in enumerate(self._source_rows):
            if not isinstance(row, dict):
                continue
            wanted = source_index >= 0 and index == source_index
            if bool(row.get("unreadMarker")) != wanted:
                updated = dict(row)
                updated["unreadMarker"] = wanted
                self._source_rows[index] = updated
                changed = True
        for index, row in enumerate(self._model.rows()):
            wanted = model_index >= 0 and index == model_index
            if bool(row.get("unreadMarker")) == wanted:
                continue
            ref = str(row.get("ref") or "")
            if ref and self._model.update_ref(ref, {"unreadMarker": wanted}):
                changed = True
        return changed

    def move_unread_separator(self, target_ref: str) -> None:
        self._set_unread_marker(target_ref)

    def clear_unread_separator(self) -> bool:
        return self._set_unread_marker("")

    def flash_unread_separator(self) -> None:
        return

    def highlight_message(self, message_id: str) -> None:
        if self._shutting_down:
            return
        ref = str(message_id or "")
        if not ref or self._root is None:
            return
        self._root.setProperty("highlightRef", ref)
        QtCore.QTimer.singleShot(
            1600, lambda: self._set_property("highlightRef", ""))

    def _flash_message(self, message_id: str) -> None:
        self.highlight_message(message_id)

    def set_notes_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._notes_enabled:
            return
        self._notes_enabled = enabled
        self._apply_view_options()

    def set_moderation_enabled(self, enabled: bool) -> None:
        """Toggle the existing rows' XEP-0425 action without a re-render."""
        enabled = bool(enabled)
        for row in self._model.rows():
            ref = str(row.get("ref") or "")
            if not ref:
                continue
            eligible = bool(
                enabled and not row.get("outgoing")
                and not row.get("retracted")
                and not row.get("retractMarker"))
            if bool(row.get("moderatable")) != eligible:
                self._model.update_ref(ref, {"moderatable": eligible})

    def set_avatar_radius(self, pct: int) -> None:
        radius = max(0, min(100, int(pct or 0)))
        if radius == self._avatar_radius:
            return
        self._avatar_radius = radius
        self._apply_view_options()

    def set_theme(self, theme: ChatThemeFactory | None) -> None:
        """Use *theme* for this scene (a shared view serves 1:1 and MUC tabs)."""
        if theme is None or theme is self._theme:
            return
        self._theme = theme
        self._apply_theme()

    def set_chat_zoom(self, factor: float) -> None:
        zoom = max(0.5, min(3.0, float(factor or 1.0)))
        if zoom == self._zoom:
            return
        self._zoom = zoom
        self._apply_theme()

    def set_chat_bg_color(self, *args, **kwargs) -> None:
        self._apply_theme()

    def pause_media(self) -> None:
        self._call("pauseMedia")

    def event(self, event) -> bool:
        if (event.type() == QtCore.QEvent.Type.ApplicationPaletteChange
                and getattr(self, "_root", None) is not None):
            self._apply_theme()
        return super().event(event)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if (event.type() == QtCore.QEvent.Type.PaletteChange
                and getattr(self, "_root", None) is not None):
            self._apply_theme()

    def shutdown(self) -> None:
        """Tear down the QML scene before the widget is deleted.

        A QQuickWidget whose QML root is still alive during destruction can
        crash on some Qt builds (especially while another QML view is being
        created).  Unload the scene and drop the Python root reference first;
        the widget itself is deleted later by ``ChatWidget``.
        """
        if self._shutting_down:
            return
        try:
            self._call("pauseMedia")
            self._call("stopInlineAudioFor", "")
        except (RuntimeError, TypeError):
            pass
        self._shutting_down = True
        self._set_view_active(False)
        self._watch_window()
        if self._watched_window is not None:
            try:
                self._watched_window.removeEventFilter(self)
            except (AttributeError, RuntimeError):
                pass
            self._watched_window = None
        self._bottom_emit_pending = False
        self._frame_probe_armed = False
        self._preserve_pending = False
        self._preserve_seq += 1
        self._anchor_watchdog_token += 1
        self._unseen_target = ""
        self._unseen_anchor = ""
        bridge = self._bridge
        for name in (
                "linkClicked", "replyRequested", "mediaSaveRequested",
                "mediaCopyRequested", "mediaOpenRequested", "shareRequested",
                "bookmarkRequested", "addContactRequested", "noteRequested",
                "copyTextRequested", "mentionClicked", "reactionClicked",
                "jumpClicked", "reactionAnchor", "messageContextRequested",
                "nearTop", "bottomReached", "scrollPositionChanged",
                "visibleRefsChanged", "anchorVisible", "viewportSettled",
                "settleDebug", "nearDebug", "wheelDebug", "preserveSettled",
                "zoomRequested", "inlineAudioStateChanged"):
            try:
                getattr(bridge, name).disconnect()
            except (AttributeError, TypeError, RuntimeError):
                pass
        try:
            ctx = self.rootContext()
            ctx.setContextProperty("chatModel", None)
            ctx.setContextProperty("chatBridge", None)
        except (AttributeError, RuntimeError, TypeError):
            pass
        try:
            self.setSource(QtCore.QUrl())
        except (AttributeError, RuntimeError):
            pass
        self._root = None

    def load_theme(self, variant: str = "") -> None:
        if variant:
            try:
                self._theme.set_variant(variant)
            except Exception:
                pass
        self._apply_theme()

    def refresh_theme(self) -> None:
        self._apply_theme()
        self._apply_view_options()


__all__ = ["QmlChatView"]
