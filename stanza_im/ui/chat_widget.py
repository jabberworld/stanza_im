"""Individual chat widget — one per conversation (1-on-1 or groupchat).

Renders a local history window (SQLite tail + live messages) inside the
chat view, grows it backwards on scroll-to-top or viewport growth, shows a
""load from server"" marker after the local history was cleared, and lists
MUC participants in a side panel.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import tempfile
import time
import traceback
import webbrowser
import logging
import os
import uuid
from urllib.parse import unquote

from PyQt6 import QtCore, QtGui, QtWidgets

from stanza_im.i18n import tr
from stanza_im.include.constants import (
    ACTIONS_DIR_16, ACTIONS_DIR_22, CATEGORIES_DIR_16, STATUS_DIR_32,
    PLACES_DIR_22, IMAGES_DIR, find_icon,
)
from stanza_im.include import clients as clients_mod
from stanza_im.include.avatars import (
    avatar_data_uri, avatar_file_data_uri, default_avatar_uri,
    load_avatar_pixmap,
)
from stanza_im.ui.chat_themes import ChatThemeFactory, mentions_nick
from stanza_im.ui import theme as theme_mod
from stanza_im.ui.nick_colors import NickColorAllocator, normalize_nick
from stanza_im.ui.font_zoom import FontZoomMixin, wheel_font_size
from stanza_im.ui.resize_handle import VerticalResizeHandle as _InputHandle
from stanza_im.ui import spellcheck as spellcheck_mod
from stanza_im.ui import tooltip as tooltip_mod

logger = logging.getLogger(__name__)

_TYPING_DEBOUNCE_MS = 2000
# Let a tab switch/render settle before the old QML scene is destroyed; a
# QQuickWidget deleted in the same event-loop turn as a new view can crash.
_VIEW_RETIRE_MS = 250

# Upper bounds for the in-memory conversation state of one open tab. Paging
# still works through the SQLite/MAM window (`_window_size`); these only stop a
# never-closed tab from growing without limit.
_HISTORY_MAX = 5000
_MESSAGES_MAX = 5000
_STATUS_MAX = 300
_HISTORY_PAGE = 60          # rows per DB/MAM request (one paging step)
_HISTORY_WINDOW_MAX = 1000  # upper bound of the configurable history window
_JUMP_MAX_PAGES = 100       # local-DB pages walked to reach a reply target

_MUC_BADGES: dict[str, str] = {
    "owner": "~",
    "admin": "@",
    "member": "+",
}
_MUC_RANK: dict[str, int] = {
    "owner": 0,
    "admin": 1,
    "member": 2,
    "participant": 3,
    "visitor": 4,
    "none": 5,
    "": 5,
}
_SHOW_RANK: dict[str, int] = {
    "online": 0,
    "chat": 1,
    "dnd": 2,
    "away": 3,
    "xa": 4,
    "offline": 5,
    "unavailable": 5,
    "": 5,
}


class _ParticipantRow(QtWidgets.QWidget):
    """A MUC participant row that reports hover/press so ChatWidget can show
    the rich custom tooltip (Qt tooltips are plain-text only).

    Child labels ignore mouse move events, which then propagate to this row.
    A Ctrl+wheel over the row (or any of its child labels, which do not handle
    wheel events themselves) changes the participant font size via *on_wheel*.
    """

    def __init__(self, parent=None, on_hover=None, on_leave=None,
                 on_press=None, on_wheel=None):
        super().__init__(parent)
        self._on_hover = on_hover
        self._on_leave = on_leave
        self._on_press = on_press
        self._on_wheel = on_wheel
        self.setMouseTracking(True)

    def watch_wheel(self, widget: QtWidgets.QWidget) -> None:
        """Forward *widget*'s wheel events to this row's handler."""
        widget.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.Type.Wheel and self._on_wheel is not None:
            if self._on_wheel(event):
                return True
        return super().eventFilter(obj, event)

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        if self._on_wheel is not None and self._on_wheel(event):
            return
        super().wheelEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._on_hover is not None:
            self._on_hover(event.globalPosition().toPoint())
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._on_press is not None:
            self._on_press()
        super().mousePressEvent(event)

    def leaveEvent(self, event) -> None:
        if self._on_leave is not None:
            self._on_leave()
        super().leaveEvent(event)


class _FadeLabel(QtWidgets.QWidget):
    """A text label that fades its right edge into the background (Psi+ style).

    The nick is drawn clipped to the available width and its last pixels are
    made transparent with a gradient, so a long nick never widens the list and
    no ellipsis is needed.  Only the text alpha is reduced, so the row's
    background (base color or selection highlight) shows through the fade.
    """

    _FADE = 18
    _MIN_WIDTH = 24

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._text = str(text or "")
        self._color: QtGui.QColor | None = None
        # The application stylesheet re-polishes every widget and resets the
        # font of those without a stylesheet of their own (this label used to
        # paint at the app default after the participant font was zoomed).
        # Keep the intended font here and use it for painting/metrics.
        self._effective_font = QtGui.QFont(self.font())
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored,
                           QtWidgets.QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(self._MIN_WIDTH)
        self.setMouseTracking(True)

    def set_participant_font(self, font: QtGui.QFont) -> None:
        self._effective_font = QtGui.QFont(font)
        self.updateGeometry()
        self.update()

    def setText(self, text: str) -> None:
        self._text = str(text or "")
        self.update()

    def text(self) -> str:
        return self._text

    def setTextColor(self, color) -> None:
        self._color = QtGui.QColor(color) if color else None
        self.update()

    def sizeHint(self) -> QtCore.QSize:
        metrics = QtGui.QFontMetrics(self._effective_font)
        return QtCore.QSize(self._MIN_WIDTH + 16, metrics.height())

    def minimumSizeHint(self) -> QtCore.QSize:
        return QtCore.QSize(self._MIN_WIDTH,
                            QtGui.QFontMetrics(self._effective_font).height())

    def paintEvent(self, event) -> None:
        if not self._text:
            return
        color = self._color or self.palette().color(
            QtGui.QPalette.ColorRole.Text)
        pixmap = QtGui.QPixmap(self.size())
        pixmap.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(pixmap)
        # The paint device is a bare pixmap, so the painter has no parent
        # widget font — set the label's effective font explicitly, otherwise
        # the nick is drawn at the application default size.
        painter.setFont(self._effective_font)
        painter.setPen(color)
        painter.drawText(self.rect(),
                         QtCore.Qt.AlignmentFlag.AlignVCenter
                         | QtCore.Qt.AlignmentFlag.AlignLeft,
                         self._text)
        fade = min(self._FADE, self.width())
        gradient = QtGui.QLinearGradient(self.width() - fade, 0.0,
                                         float(self.width()), 0.0)
        gradient.setColorAt(0.0, QtGui.QColor(0, 0, 0, 255))
        gradient.setColorAt(1.0, QtGui.QColor(0, 0, 0, 0))
        painter.setCompositionMode(
            QtGui.QPainter.CompositionMode.CompositionMode_DestinationIn)
        painter.fillRect(self.rect(), gradient)
        painter.end()
        target = QtGui.QPainter(self)
        target.drawPixmap(0, 0, pixmap)


class _ChatInput(FontZoomMixin, QtWidgets.QPlainTextEdit):
    """The message input; Ctrl+wheel changes its font size.

    The placeholder is drawn by :meth:`paintEvent` with the widget's own font.
    Qt's built-in one is painted with the style-resolved font, which a
    non-empty application stylesheet resets to the application default — the
    typed text keeps the document font, so the hint stayed unscaled.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._placeholder = ""
        self._spellcheck = spellcheck_mod.SpellCheckHighlighter(
            self.document())

    def set_spellcheck(self, service) -> None:
        """Apply (or clear) the optional spell-check service."""
        self._spellcheck.set_service(service)

    def _replace_spelling(self, start: int, end: int, replacement: str) -> None:
        cursor = QtGui.QTextCursor(self.document())
        cursor.beginEditBlock()
        cursor.setPosition(start)
        cursor.setPosition(end, QtGui.QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(replacement)
        cursor.endEditBlock()
        self._spellcheck.rehighlight()

    def contextMenuEvent(self, event) -> None:
        menu = self.createStandardContextMenu()
        service = self._spellcheck.service()
        text = self.toPlainText()
        span = None
        if service is not None:
            cursor = self.textCursor()
            if cursor.hasSelection():
                start, end = cursor.selectionStart(), cursor.selectionEnd()
                candidate = spellcheck_mod.word_span_at(text, start)
                if (candidate is not None and candidate[1] == start
                        and candidate[2] == end):
                    span = candidate
            else:
                span = spellcheck_mod.word_span_at(text, cursor.position())
        if span is not None:
            word, start, end = span
            if service.should_check(word) and not service.check(word):
                self._build_spell_submenu(menu, word, start, end)
        menu.exec(event.globalPos())

    def _build_spell_submenu(self, menu, word: str, start: int,
                             end: int) -> bool:
        """Insert spelling suggestions into *menu*.

        Optional spell-check backends are allowed to fail (a broken enchant
        provider, an unavailable personal dictionary, ...).  Such a failure
        must never abort the client from inside the Qt virtual method: the
        standard context menu is still shown.
        """
        service = self._spellcheck.service()
        if service is None:
            return False
        try:
            suggestions = service.suggest(word)
            icon = QtGui.QIcon(find_icon("edit.png"))
            submenu = QtWidgets.QMenu(tr("spellcheck_menu"), menu)
            submenu.setIcon(icon)
            for suggestion in suggestions:
                action = submenu.addAction(icon, suggestion)
                action.triggered.connect(
                    lambda _checked=False, s=start, e=end, value=suggestion:
                    self._replace_spelling(s, e, value))
            if not suggestions:
                empty = submenu.addAction(tr("spellcheck_no_suggestions"))
                empty.setEnabled(False)
            submenu.addSeparator()
            add = submenu.addAction(
                QtGui.QIcon(find_icon("ok.png")),
                tr("spellcheck_add_word"))
            add.triggered.connect(
                lambda _checked=False, value=word:
                self._add_spelling(value))
            first = menu.actions()[0] if menu.actions() else None
            if first is not None:
                menu.insertMenu(first, submenu)
                menu.insertSeparator(first)
            else:
                menu.addMenu(submenu)
            return True
        except Exception:  # noqa: BLE001 - optional backend, never abort Qt
            logger.exception("Could not build the spell-check context menu")
            return False

    def _add_spelling(self, word: str) -> None:
        service = self._spellcheck.service()
        if service is not None and service.add_to_personal(word):
            self._spellcheck.rehighlight()

    def set_placeholder(self, text: str) -> None:
        """Set the placeholder text (drawn with the widget font)."""
        text = text or ""
        if text != self._placeholder:
            self._placeholder = text
            self.viewport().update()

    def placeholderText(self) -> str:
        return self._placeholder

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self._placeholder or self.toPlainText():
            return
        painter = QtGui.QPainter(self.viewport())
        painter.setFont(self.font())
        painter.setPen(self.palette().color(
            QtGui.QPalette.ColorRole.PlaceholderText))
        margin = int(self.document().documentMargin())
        rect = self.viewport().rect().adjusted(margin, margin, 0, 0)
        painter.drawText(rect,
                         QtCore.Qt.AlignmentFlag.AlignTop
                         | QtCore.Qt.TextFlag.TextWordWrap,
                         self._placeholder)


class _SubjectButton(FontZoomMixin, QtWidgets.QToolButton):
    """The MUC "Subject:" button; Ctrl+wheel changes the subject font size."""


class _ParticipantList(FontZoomMixin, QtWidgets.QListWidget):
    """MUC participant sidebar list.

    A single click selects a row; a left click on empty space clears the
    selection (QListWidget keeps it by default).  Rows are resized to the
    viewport width (no horizontal scrolling) and long nicks are faded out.
    Ctrl+wheel changes the participant font size.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("mucParticipants")
        self.setResizeMode(QtWidgets.QListView.ResizeMode.Adjust)
        self.setHorizontalScrollBarPolicy(
            QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrap(False)

    def header_font(self) -> QtGui.QFont:
        font = QtGui.QFont(self.font())
        font.setBold(True)
        return font

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if (event.button() == QtCore.Qt.MouseButton.LeftButton
                and self.itemAt(event.position().toPoint()) is None):
            self.clearSelection()
            self.setCurrentItem(None)
        super().mousePressEvent(event)


class _SubjectEdit(FontZoomMixin, QtWidgets.QLineEdit):
    """Read-only MUC subject field with the app's rich tooltip.

    The native QToolTip renders as a black block over the WebEngine surface,
    so hover/leave are forwarded to the custom tooltip popup instead.
    Ctrl+wheel changes the subject-header font size.
    """

    def __init__(self, text, parent=None, on_hover=None, on_leave=None):
        super().__init__(text, parent)
        self._on_hover = on_hover
        self._on_leave = on_leave
        self.setMouseTracking(True)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._on_hover is not None:
            self._on_hover(event.globalPosition().toPoint())
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._on_leave is not None:
            self._on_leave()
        super().mousePressEvent(event)

    def leaveEvent(self, event) -> None:
        if self._on_leave is not None:
            self._on_leave()
        super().leaveEvent(event)


class _NullView:
    """Stand-in for a suspended ``ChatView``: swallows every call.

    While an inactive tab's WebEngine page is unloaded the widget keeps
    accumulating messages in Python (``_messages``/``_history``); a resume
    recreates the real view and re-renders them.
    """

    def __getattr__(self, name):
        return lambda *args, **kwargs: None

    def height(self) -> int:
        return 0

    def width(self) -> int:
        return 0

    def scroll_fraction(self) -> float:
        return 1.0

    def clear_unread_separator(self) -> bool:
        # Nothing is rendered while suspended, so there is nothing to remove
        # and no need for the caller to force a re-render.
        return True

    def isVisible(self) -> bool:
        return False


class _ModerateDialog(QtWidgets.QDialog):
    """XEP-0425 confirmation and optional reason in a single dialog."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("moderate_confirm_title"))
        layout = QtWidgets.QVBoxLayout(self)

        prompt = QtWidgets.QLabel(tr("moderate_confirm_text"), self)
        prompt.setWordWrap(True)
        layout.addWidget(prompt)

        self._reason = QtWidgets.QLineEdit(self)
        self._reason.setPlaceholderText(tr("moderate_reason_label"))
        layout.addWidget(self._reason)

        buttons = QtWidgets.QDialogButtonBox(self)
        ok = buttons.addButton(
            tr("moderate_send"),
            QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        cancel = buttons.addButton(
            tr("moderate_cancel"),
            QtWidgets.QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        # Enter (and the initial focus) must not confirm by accident.
        ok.setAutoDefault(False)
        cancel.setAutoDefault(True)
        cancel.setDefault(True)
        cancel.setFocus()
        layout.addWidget(buttons)
        self._ok_btn = ok
        self._cancel_btn = cancel

    def reason(self) -> str:
        return self._reason.text().strip()


def _uuid_like(value: str) -> bool:
    text = str(value or "").replace("-", "").lower()
    return (len(text) == 32
            and all(char in "0123456789abcdef" for char in text))


class ChatWidget(QtWidgets.QWidget):
    """A single chat tab's content: header info + message view + input bar."""

    message_sent = QtCore.pyqtSignal(str, str)  # jid, body
    quick_response_requested = QtCore.pyqtSignal(str, str, str)  # jid, value, lang
    quick_action_requested = QtCore.pyqtSignal(str, str)  # jid, action_id
    message_reply_sent = QtCore.pyqtSignal(str, str, str, str, str, str)
    #   jid, body, reply_to, reply_id, ref_sender, ref_body   (XEP-0461)
    message_edit_sent = QtCore.pyqtSignal(str, str, str)  # jid, body, edit_id
    message_retract_sent = QtCore.pyqtSignal(str, str)    # jid, ref_id (XEP-0424)
    reaction_requested = QtCore.pyqtSignal(str, str, int, int, int, int)  # jid, ref, x, y, w, h
    unreaction_requested = QtCore.pyqtSignal(str, str, str)  # jid, ref_id, emoji
    reactions_list_requested = QtCore.pyqtSignal(str, str)  # jid, ref_id
    reaction_like_requested = QtCore.pyqtSignal(str, str, str)  # jid, ref_id, emoji
    emoji_picker_requested = QtCore.pyqtSignal(int, int, int, int)  # smiley btn x, y, w, h
    #   room, ref_id, reason  (XEP-0425 moderator retraction)
    message_moderate_sent = QtCore.pyqtSignal(str, str, str)
    typing_changed = QtCore.pyqtSignal(str, bool)  # jid, is_typing
    bottom_reached = QtCore.pyqtSignal()     # the view sits at the newest msg
    link_clicked = QtCore.pyqtSignal(str)
    xmpp_link_clicked = QtCore.pyqtSignal(str)      # XEP-0147 xmpp: URI
    clear_history_requested = QtCore.pyqtSignal(str)       # jid
    history_requested = QtCore.pyqtSignal(str)             # jid
    server_history_requested = QtCore.pyqtSignal(str, str)  # jid, since_ts
    bookmark_toggled = QtCore.pyqtSignal(str)              # MUC room
    set_subject_requested = QtCore.pyqtSignal(str)         # MUC room
    nick_change_requested = QtCore.pyqtSignal(str, str)    # MUC room, nick
    participant_clicked = QtCore.pyqtSignal(str, str)      # room, nick
    participant_width_changed = QtCore.pyqtSignal(int)     # MUC sidebar width
    participant_context_requested = QtCore.pyqtSignal(
        str, str, QtCore.QPoint)                            # room, nick, global pos
    vcard_requested = QtCore.pyqtSignal(str)                # jid
    whiteboard_requested = QtCore.pyqtSignal(str)           # jid (whiteboard)
    files_upload_requested = QtCore.pyqtSignal(str, list, str)  # jid, [paths], method
    call_requested = QtCore.pyqtSignal(str, bool)               # jid, video
    omemo_mode_requested = QtCore.pyqtSignal(str, str)          # jid, mode
    omemo_devices_requested = QtCore.pyqtSignal(str)            # jid
    attention_ping_requested = QtCore.pyqtSignal(str)           # jid (XEP-0224)
    muji_call_requested = QtCore.pyqtSignal(str, bool)          # MUC room, video
    muc_config_requested = QtCore.pyqtSignal(str)               # MUC room
    voice_requested = QtCore.pyqtSignal(str)                    # MUC room
    input_height_changed = QtCore.pyqtSignal(str, int)   # jid, height
    input_font_zoom_requested = QtCore.pyqtSignal(int)   # new size (pt)
    participant_font_zoom_requested = QtCore.pyqtSignal(int)  # new size (pt)
    subject_font_zoom_requested = QtCore.pyqtSignal(int)  # new size (pt)
    text_scale_changed = QtCore.pyqtSignal(str, float)   # jid, scale factor
    media_view_requested = QtCore.pyqtSignal(str, str, bool)  # url, kind, fullscreen
    media_gallery_requested = QtCore.pyqtSignal(list, int)  # items, index
    image_load_requested = QtCore.pyqtSignal(str)             # gated image URL
    media_save_requested = QtCore.pyqtSignal(str)             # url
    media_copy_requested = QtCore.pyqtSignal(str)             # url
    share_requested = QtCore.pyqtSignal(str)                  # shared content
    note_requested = QtCore.pyqtSignal(str, str)              # chat_key, content
    anchor_settled = QtCore.pyqtSignal(str)                    # chat_key
    viewport_settled = QtCore.pyqtSignal(str)                  # chat_key
    bookmark_jid_requested = QtCore.pyqtSignal(str)           # xmpp: room jid
    add_contact_jid_requested = QtCore.pyqtSignal(str)        # xmpp: contact jid
    geo_view_requested = QtCore.pyqtSignal(str, str, str)  # chat_key, ref, geo_uri
    last_seen_changed = QtCore.pyqtSignal(str, str, str)
    reaction_seen = QtCore.pyqtSignal(str, str, int)  # jid, ref, cleared count
    geo_message_corrected = QtCore.pyqtSignal(str, str, str)  # chat_key, ref, new_body

    def __init__(self, jid: str, display_name: str, theme: ChatThemeFactory,
                 is_muc: bool = False, parent=None,
                 renderer: str = "webengine", shared_qml=None):
        super().__init__(parent)
        self.jid = jid
        self._renderer = str(renderer or "webengine").lower()
        self._shared_qml = shared_qml
        self._view_signal_target = None
        self._view_slot = None
        self._view_slot_layout = None
        self.display_name = display_name
        self.is_muc = is_muc
        self._show_avatars = True
        self._show_muc_avatars = True
        self._show_muc_clients = True
        self._show_muc_hats = True
        self._avatar_radius = 20
        self._rounded_avatar_cache: dict = {}
        self._own_jid = ""
        self._own_avatar = ""
        self._pm_mode = False
        self._pm_real_jid = ""
        self._pm_peer_available = True
        # A private conversation with a conference occupant has no roster
        # contact: its avatar comes from the participant data.
        self._peer_avatar = ""
        self._participant_font: tuple[str, int] = ("", 0)
        self._input_font: tuple[str, int] = ("", 0)
        self._spellcheck_service = None
        self._subject_font: tuple[str, int] = ("", 0)
        self._send_ctrl_enter = False
        self._confirm_retraction = False
        self._moderation_enabled = False
        self._send_typing_notifications = True
        self._send_activity_notifications = True
        self._show_status = True
        # Per-conversation incoming typing state.  A shared QML scene or a
        # suspended WebEngine view must never carry one tab's indicator into
        # the next tab; only the active view renders this stored state.
        self._typing_active = False
        self._typing_name = ""
        self._notes_enabled = False
        self._last_sender: str = ""
        self._history: list[dict] = []
        self._ordered_cache: list[dict] | None = None
        self._ordered_cache_sig = None
        self._order_revision = 0
        self._prepared_html: list[str] = []
        self._prepared_settings = ""
        self._render_cache_fragments: list[str] = []
        self._render_cache_refs: list[str] = []
        self._render_cache_settings = ""
        self._render_seq = 0
        # Per-render memo of resolved sender avatars (data-URI construction and
        # MUC participant lookup are otherwise repeated for every message).
        self._icon_uri_cache: dict[tuple, str] = {}
        self._status_lines: list[tuple[str, str]] = []
        self._status_keys: list[tuple[float, int]] = []
        self._status_seq = 0
        self._messages: list[dict] = []
        # Session-only delivery/read marks.  They must survive a re-render
        # (resume, theme/font change, history reload) even when the entry
        # object itself is replaced.
        self._delivered_refs: set[str] = set()
        self._read_refs: set[str] = set()
        self._read_by_refs: dict[str, list[str]] = {}
        self._quick_response_refs: set[str] = set()
        self._quick_response_used_refs: set[str] = set()
        # Stable keys of the message nodes currently known to be in the
        # rendered DOM (bounded like ChatView's DOM cap).  A jump uses this
        # instead of trusting ``_history``: the Python window can still hold a
        # row whose DOM node was trimmed, and scrolling to it would silently
        # fall back to a timestamp near it.
        self._rendered_order: list[tuple] = []
        self._rendered_keys: set[tuple] = set()
        self._jump_pin: bool = False
        self._window_size = 200
        self._hist_loading = False
        self._db_exhausted = False
        self._server_exhausted = False
        self._server_fetching = False
        self._cleared = False
        self._anchor_bottom = True
        # True only after the user explicitly reaches the newest message.
        # An unread anchor restore must not be turned into bottom-follow by a
        # live message arriving while the viewport is still suspended.
        self._bottom_user_requested = True
        self._preserve_fraction: float | None = None
        self._users: list[dict] = []
        self._self_nick: str = ""
        # Incremental participant rows: nick -> {item, row, status, label,
        # client, avatar, user} plus the section header items.  A presence
        # updates one row in place instead of rebuilding the whole list
        # (a 200-participant join used to recreate every row per presence).
        self._muc_rows: dict[str, dict] = {}
        self._muc_headers: dict[str, QtWidgets.QListWidgetItem] = {}
        self._muc_grouped: dict[str, list[str]] = {}
        self._participant_filter = ""
        self._muc_color_keys: set = set()
        self._hovered_participant: str = ""
        self._nick_colors = NickColorAllocator(dark=theme_mod.is_dark())
        self._colored_muc_nicks: bool = True
        self._bookmarked = False
        self._bookmark_action = None
        self._subjects: list[tuple[str, str]] = []
        self._released = False
        self._last_view_h = 0
        self._suspended = False
        self._suspended_fraction = 1.0
        self._suspended_ref = ""
        self._suspended_offset = 0.0
        self._qml_snapshot: dict | None = None
        self._qml_snapshot_rev = 0
        # True only after the *user* scrolled up; a transient "not at the
        # bottom" while the page loads must not block the history tail refresh.
        self._user_scrolled_up = False
        self._text_scale = 1.0
        self._jump_pending = ""
        self._jump_pages = 0
        self._jump_fallback_unread = False
        self._pending_jump: dict = {}
        self._pending_bottom = False
        self._restore_anchor: dict = {}
        self._anchor_restore_queued = False
        self._anchor_page_running = False
        self._anchor_watchdog_ticks = 0
        self._anchor_fallback_attempted = False
        # A restored anchor with no remaining unread should end at the real
        # bottom, not a few pixels above it with the floating ▼ still visible.
        self._anchor_bottom_snap = False
        self._near_top_pending = False
        self._unread_boundary: dict = {}
        self._unread_marker_shown = False
        self._unread_armed = False
        self._unread_passed = False
        self._unread_resolving = False
        self._divider_dismissed = False
        self._divider_visible = False
        self._seen_unread_refs: set[str] = set()
        self._seen_mention_refs: set[str] = set()
        self._mention_refs: list[str] = []
        self._unread_count = 0
        self._mention_count = 0
        # Local calendar day of the last rendered timestamp labels.  A tab
        # kept open across midnight refreshes once on its next show.
        self._rendered_day = ""
        # Unseen reactions on our own messages: refs in arrival order with
        # their pending reaction count (session-only).
        self._reaction_refs: list[str] = []
        self._reaction_counts: dict[str, int] = {}
        # Highest "seen" report already accepted (monotonic, never moved back).
        self._last_seen_ref = ""
        self._last_seen_ts = ""
        self._last_seen_sid = ""
        # Persisted partial-progress point (set by ``set_seen``).
        self._seen_ref = ""
        self._seen_ts = ""
        self._seen_sid = ""
        self._seen_at = 0.0
        # One-shot permission to move the rendered divider with the next seen
        # report.  The counter changes on every scroll; the DOM anchor does not.
        self._seen_move_divider = False
        self._build_ui(theme)
        self._log_memory("built")

    # ── UI construction ───────────────────────────────────────────

    def _log_memory(self, tag: str) -> None:
        """Log one lifecycle memory sample without changing the UI."""
        try:
            from stanza_im.core import memstats
            snap = memstats.ui_snapshot()
            rss = memstats.rss_kb()
            logger.debug(
                "CHAT[%s] jid=%s rss=%s qml_views=%s qml_items=%s"
                " qml_rows=%s chat_widgets=%s suspended=%s widgets=%s"
                " history=%s messages=%s users=%s muc_rows=%s",
                tag, self.jid,
                "?" if rss is None else f"{rss / 1024:.1f}M",
                snap["qml_views"], snap["qml_items"], snap["qml_rows"],
                snap["chat_widgets"], snap["suspended_chats"],
                snap["widgets"], snap["chat_history"], snap["chat_messages"],
                snap["chat_users"], snap["chat_muc_rows"])
        except Exception:  # noqa: BLE001 - diagnostics must never break UI
            logger.debug("CHAT[%s] jid=%s memory sample failed", tag,
                         self.jid, exc_info=True)

    def _connect_view_signals(self, view) -> None:
        """Route one ChatView/QML scene to this tab while it is active."""
        if self._view_signal_target is view:
            return
        self._disconnect_view_signals()
        view.link_clicked.connect(self._open_link)
        view.link_clicked.connect(self.link_clicked)
        view.reaction_anchor.connect(self._on_reaction_anchor)
        view.reply_requested.connect(self._on_reply_requested)
        document_lost = getattr(view, "document_lost", None)
        if document_lost is not None:
            document_lost.connect(self._restore_after_document_lost)
        view.zoom_changed.connect(
            lambda factor: self.text_scale_changed.emit(self.jid, factor))
        view.media_save_requested.connect(self.media_save_requested)
        view.media_copy_requested.connect(self.media_copy_requested)
        view.media_open_requested.connect(self._on_media_open_requested)
        view.share_requested.connect(self.share_requested)
        view.bookmark_requested.connect(self.bookmark_jid_requested)
        view.add_contact_requested.connect(self.add_contact_jid_requested)
        view.note_requested.connect(
            lambda content: self.note_requested.emit(self.jid, content))
        view.near_top.connect(self._on_near_top)
        view.bottom_reached.connect(self._on_view_bottom)
        view.bottom_reached.connect(self.bottom_reached)
        view.anchor_scroll_failed.connect(self._on_anchor_scroll_failed)
        view.last_seen_changed.connect(self._on_last_seen)
        view.mention_jump_requested.connect(self._jump_to_next_mention)
        view.reaction_jump_requested.connect(self._jump_to_next_reaction)
        view.divider_passed.connect(self._on_divider_passed)
        view.anchor_visible.connect(self._on_anchor_visible)
        view.viewport_settled.connect(self._on_viewport_settled)
        preserve_settled = getattr(view, "preserve_settled", None)
        if preserve_settled is not None:
            preserve_settled.connect(self._on_history_preserve_settled)
        self._view_signal_target = view

    def _disconnect_view_signals(self) -> None:
        view = self._view_signal_target
        self._view_signal_target = None
        if view is None:
            return
        for name in (
                "link_clicked", "reaction_anchor", "reply_requested",
                "document_lost", "zoom_changed", "media_save_requested",
                "media_copy_requested", "media_open_requested",
                "share_requested", "bookmark_requested",
                "add_contact_requested", "note_requested", "near_top",
                "bottom_reached", "anchor_scroll_failed", "last_seen_changed",
                "mention_jump_requested", "reaction_jump_requested",
                "divider_passed", "anchor_visible", "viewport_settled",
                "preserve_settled"):
            try:
                getattr(view, name).disconnect()
            except (AttributeError, TypeError, RuntimeError):
                pass

    def _create_view(self, theme: ChatThemeFactory):
        """Build and wire a fresh ``ChatView`` (shared by build/resume)."""
        # Imported lazily so that importing the UI (login window) never pulls
        # in QtWebEngine; the module registers the custom URL schemes on load.
        view = self._make_view(theme)
        view.set_avatar_radius(self._avatar_radius)
        view.set_notes_enabled(self._notes_enabled)
        view.mention_senders = self.is_muc
        self._connect_view_signals(view)
        try:
            view.set_mention_count(self._mention_count)
            view.set_unseen_count(self._unread_count)
            view.set_reaction_count(self.reaction_count())
        except (AttributeError, RuntimeError):
            pass
        self._apply_typing_indicator(view)
        self._install_drop_filters(view)
        return view

    def attach_shared_view(self, view) -> None:
        """Insert the ChatWindow-owned QML scene into this tab."""
        if self._shared_qml is None or view is not self._shared_qml:
            return
        if self._view is view:
            return
        if self._view_slot_layout is None:
            return
        set_key = getattr(view, "set_chat_key", None)
        if callable(set_key):
            set_key(self.jid)
        view.bind_scene()
        self._view = view
        self._install_drop_filters(view)
        # Move the stable wrapper, not the QQuickWidget: reparenting the
        # QQuickWidget itself can invalidate its RHI surface on some Qt builds.
        slot = view.parentWidget() or view
        self._view_slot_layout.addWidget(slot, stretch=1)
        slot.show()
        view.show()
        view.set_avatar_radius(self._avatar_radius)
        view.set_notes_enabled(self._notes_enabled)
        # The widget received its chat options before it owned the shared
        # scene; re-apply the persisted zoom now that the view exists.
        view.set_chat_zoom(self._text_scale)
        view.mention_senders = self.is_muc
        self._connect_view_signals(view)
        try:
            view.set_mention_count(self._mention_count)
            view.set_unseen_count(self._unread_count)
            view.set_reaction_count(self.reaction_count())
        except (AttributeError, RuntimeError):
            pass
        self._apply_typing_indicator(view)

    def detach_shared_view(self, unparent: bool = False) -> None:
        """Move the shared QML scene out of this tab without deleting it."""
        view = self._shared_qml
        if view is None or self._view is not view:
            return
        try:
            self._suspended_fraction = view.scroll_fraction()
            ref = ""
            offset = 0.0
            anchor = getattr(view, "scroll_anchor", None)
            if callable(anchor):
                try:
                    ref, offset = anchor()
                except (AttributeError, RuntimeError, TypeError, ValueError):
                    ref, offset = "", 0.0
            if not ref:
                refs = view.visible_refs()
                ref = refs[0] if refs else ""
            self._suspended_ref = str(ref or "")
            self._suspended_offset = max(0.0, float(offset or 0.0))
            scrolled = getattr(view, "is_scrolled_up", None)
            if callable(scrolled):
                try:
                    self._user_scrolled_up = bool(scrolled())
                except (AttributeError, RuntimeError):
                    pass
        except (AttributeError, RuntimeError, TypeError, ValueError):
            self._suspended_fraction = 1.0
            self._suspended_ref = ""
            self._suspended_offset = 0.0
        self._disconnect_view_signals()
        if unparent:
            self._qml_snapshot = None
        elif self._shared_qml is view:
            try:
                snap = view.export_render_snapshot()
                if snap is not None:
                    snap["signature"] = self._qml_snapshot_signature(
                        getattr(view, "_source_values", []) or [])
                    self._qml_snapshot = snap
            except (AttributeError, RuntimeError, TypeError, ValueError):
                self._qml_snapshot = None
        try:
            view.set_typing_indicator("")
        except (AttributeError, RuntimeError, TypeError):
            pass
        try:
            slot = view.parentWidget() or view
            view.hide()
            view.unbind_scene()
            if self._view_slot_layout is not None:
                self._view_slot_layout.removeWidget(slot)
            # A tab switch reparents the wrapper through addWidget() on the next
            # tab; only a real teardown should park it as a top-level widget.
            if unparent:
                slot.setParent(None)
        except (AttributeError, RuntimeError):
            pass
        logger.debug("QML[detach] jid=%s unparent=%s", self.jid, unparent)
        self._view = _NullView()

    def _make_view(self, theme: ChatThemeFactory):
        """Build the selected message renderer (QML falls back to text)."""
        if self._renderer == "qml":
            try:
                from stanza_im.ui.chat_view_qml import (
                    QML_WINDOW_ROWS, QmlChatView)
                view = QmlChatView(theme)
                view.set_window_rows(QML_WINDOW_ROWS)
                return view
            except Exception:
                logger.exception("Could not create the QML chat view; "
                                 "falling back to the text view")
        from stanza_im.ui.chat_view import ChatView
        return ChatView(theme)

    def _build_ui(self, theme: ChatThemeFactory):
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Contact info header
        header = QtWidgets.QHBoxLayout()
        header.setContentsMargins(4, 2, 4, 2)
        header.setSpacing(6)
        self._name_label = QtWidgets.QLabel(self.display_name, self)
        self._name_label.setStyleSheet("font-weight: bold;")
        self._name_label.setVisible(False)
        self._status_label = QtWidgets.QLabel("", self)
        self._status_label.setStyleSheet(
            "color: palette(mid); font-size: 11px;")
        self._status_label.setVisible(False)
        header.addWidget(self._name_label)
        header.addWidget(self._status_label)

        self._subject_btn = _SubjectButton(self)
        self._subject_btn.setText(tr("muc_subject_label"))
        self._subject_btn.setAutoRaise(True)
        self._subject_btn.setToolTip(tr("muc_set_subject_title"))
        self._subject_btn.setVisible(self.is_muc)
        self._subject_btn.clicked.connect(
            lambda: self.set_subject_requested.emit(self.jid))
        self._subject_btn.font_zoom_requested.connect(
            self._on_subject_font_zoom)
        header.addWidget(self._subject_btn)

        self._subject_edit = _SubjectEdit(
            "", self,
            on_hover=self._subject_tooltip,
            on_leave=tooltip_mod.hide)
        self._subject_edit.setReadOnly(True)
        self._subject_edit.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignLeft
            | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self._subject_edit.font_zoom_requested.connect(
            self._on_subject_font_zoom)
        self._subject_edit.setStyleSheet(
            "border: none; background: transparent; padding-left: 2px;")
        self._subject_edit.setMinimumWidth(120)
        self._subject_edit.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Preferred)
        self._subject_edit.setVisible(self.is_muc)
        header.addWidget(self._subject_edit)

        self._bookmark_btn = QtWidgets.QToolButton(self)
        self._bookmark_btn.setIcon(self._bookmark_icon())
        self._bookmark_btn.setCheckable(True)
        self._bookmark_btn.setToolTip(tr("bookmark_add"))
        self._bookmark_btn.setVisible(self.is_muc)
        self._bookmark_btn.setAutoRaise(True)
        self._bookmark_btn.clicked.connect(
            lambda: self.bookmark_toggled.emit(self.jid))
        header.addWidget(self._bookmark_btn)

        self._config_btn = QtWidgets.QToolButton(self)
        self._config_btn.setIcon(self._chat_icon("gtk-preferences.svg"))
        self._config_btn.setToolTip(tr("muc_config_tooltip"))
        self._config_btn.setVisible(self.is_muc)
        self._config_btn.setEnabled(False)
        self._config_btn.setAutoRaise(True)
        self._config_btn.clicked.connect(
            lambda: self.muc_config_requested.emit(self.jid))
        header.addWidget(self._config_btn)

        if self.is_muc:
            layout.addLayout(header)

        # Chat view + resizable MUC participant sidebar
        self._theme = theme
        chat_col = QtWidgets.QVBoxLayout()
        chat_col.setContentsMargins(0, 0, 0, 0)
        chat_col.setSpacing(0)
        self._chat_col = chat_col
        if self._shared_qml is not None and self._renderer == "qml":
            # The QML scene is owned by ChatWindow and moved to the active
            # tab.  Keep an empty slot here; no per-tab QQuickWidget.
            self._view_slot = QtWidgets.QWidget(self)
            self._view_slot_layout = QtWidgets.QVBoxLayout(self._view_slot)
            self._view_slot_layout.setContentsMargins(0, 0, 0, 0)
            self._view_slot_layout.setSpacing(0)
            self._view = _NullView()
            chat_col.addWidget(self._view_slot, stretch=1)
        else:
            self._view = self._create_view(theme)
            chat_col.addWidget(self._view, stretch=1)

        # Reply context bar (XEP-0461): shown while composing a reply.
        self._reply_ctx = QtWidgets.QFrame(self)
        self._reply_ctx.setObjectName("reply-ctx")
        self._reply_ctx.setStyleSheet(
            "#reply-ctx { background: palette(alternate-base); "
            "border-bottom: 1px solid palette(mid); }"
            "#reply-ctx QLabel { color: palette(text); font-size: 12px; }")
        _ctx = QtWidgets.QHBoxLayout(self._reply_ctx)
        _ctx.setContentsMargins(8, 3, 4, 3)
        _ctx.setSpacing(6)
        self._reply_label = QtWidgets.QLabel("")
        self._reply_label.setWordWrap(True)
        _ctx.addWidget(self._reply_label, stretch=1)
        self._reply_cancel = QtWidgets.QToolButton(self._reply_ctx)
        self._reply_cancel.setText("\u00d7")
        self._reply_cancel.setAutoRaise(True)
        self._reply_cancel.setToolTip(tr("reply_cancel"))
        self._reply_cancel.clicked.connect(self._cancel_reply)
        _ctx.addWidget(self._reply_cancel)
        self._reply_ctx.setVisible(False)
        chat_col.addWidget(self._reply_ctx)
        self._reply_id = ""
        self._reply_to = ""
        self._reply_ref_sender = ""
        self._reply_ref_body = ""
        self._reply_quote_range: tuple[int, int] | None = None
        self._reply_quote_text = ""

        # Editing banner + state (XEP-0308)
        self._edit_ctx = QtWidgets.QFrame(self)
        self._edit_ctx.setObjectName("edit-ctx")
        self._edit_ctx.setStyleSheet(
            "#edit-ctx { background: palette(alternate-base); "
            "border-bottom: 1px solid palette(highlight); }"
            "#edit-ctx QLabel { color: palette(text); font-size: 12px; }")
        _edit_layout = QtWidgets.QHBoxLayout(self._edit_ctx)
        _edit_layout.setContentsMargins(8, 3, 4, 3)
        _edit_layout.setSpacing(6)
        self._edit_label = QtWidgets.QLabel("")
        self._edit_label.setWordWrap(True)
        _edit_layout.addWidget(self._edit_label, stretch=1)
        self._edit_cancel = QtWidgets.QToolButton(self._edit_ctx)
        self._edit_cancel.setText("\u00d7")
        self._edit_cancel.setAutoRaise(True)
        self._edit_cancel.setToolTip(tr("edit_cancel"))
        self._edit_cancel.clicked.connect(self._cancel_edit)
        _edit_layout.addWidget(self._edit_cancel)
        self._edit_ctx.setVisible(False)
        chat_col.addWidget(self._edit_ctx)
        self._editing_id = ""
        self._editing_previous = ""
        self._reaction_anchor = (0, 0, 0, 0)

        # ── Input bar buttons ─────────────────────────────────────
        actions_row = QtWidgets.QHBoxLayout()
        actions_row.setContentsMargins(4, 2, 4, 0)
        actions_row.setSpacing(2)

        self._clear_btn = QtWidgets.QToolButton(self)
        self._clear_btn.setIcon(self._chat_icon("clear.png"))
        self._clear_btn.setToolTip(tr("chat_clear"))
        self._clear_btn.setAutoRaise(True)
        self._clear_btn.clicked.connect(
            lambda: self.clear_history_requested.emit(self.jid))
        actions_row.addWidget(self._clear_btn)

        self._history_btn = QtWidgets.QToolButton(self)
        self._history_btn.setIcon(self._chat_icon("history.png"))
        self._history_btn.setToolTip(tr("ctx_show_history"))
        self._history_btn.setAutoRaise(True)
        self._history_btn.clicked.connect(
            lambda: self.history_requested.emit(self.jid))
        actions_row.addWidget(self._history_btn)

        vcard_btn = QtWidgets.QToolButton(self)
        vcard_btn.setIcon(self._chat_icon("v-card-48.svg"))
        vcard_btn.setToolTip(tr("chat_vcard"))
        vcard_btn.setAutoRaise(True)
        vcard_btn.clicked.connect(lambda: self.vcard_requested.emit(self.jid))
        actions_row.addWidget(vcard_btn)

        # Smiley picker (all chat types): inserts a code from the current set.
        self._smiley_btn = QtWidgets.QToolButton(self)
        self._smiley_btn.setIcon(self._chat_icon("smiley.svg"))
        self._smiley_btn.setToolTip(tr("chat_smiley"))
        self._smiley_btn.setAutoRaise(True)
        self._smiley_btn.clicked.connect(self._open_smiley_picker)
        actions_row.addWidget(self._smiley_btn)

        # Shared whiteboard (chat + conference): opens the drawing dialog.
        self._whiteboard_btn = QtWidgets.QToolButton(self)
        self._whiteboard_btn.setIcon(self._chat_icon("whiteboard.svg"))
        self._whiteboard_btn.setToolTip(tr("chat_whiteboard"))
        self._whiteboard_btn.setAutoRaise(True)
        self._whiteboard_btn.clicked.connect(
            lambda: self.whiteboard_requested.emit(self.jid))
        actions_row.addWidget(self._whiteboard_btn)

        self._send_file_btn = QtWidgets.QToolButton(self)
        self._send_file_btn.setIcon(self._chat_icon("upload.png"))
        self._send_file_btn.setToolTip(tr("chat_send_file"))
        self._send_file_btn.setAutoRaise(True)
        if self.is_muc:
            # A conference only supports HTTP Upload: no method menu.
            self._send_file_btn.clicked.connect(
                lambda: self._choose_file_send("http"))
        else:
            self._send_p2p_action = None
            self._send_p2p_ibb_action = None
            send_menu = QtWidgets.QMenu(self)
            send_p2p = send_menu.addAction(tr("ft_p2p"))
            send_p2p.triggered.connect(lambda: self._choose_file_send("p2p"))
            send_p2p_ibb = send_menu.addAction(tr("ft_p2p_ibb"))
            send_p2p_ibb.triggered.connect(
                lambda: self._choose_file_send("p2p-ibb"))
            self._send_p2p_action = send_p2p
            self._send_p2p_ibb_action = send_p2p_ibb
            send_http = send_menu.addAction(tr("ft_http_upload"))
            send_http.triggered.connect(lambda: self._choose_file_send("http"))
            self._send_file_btn.setPopupMode(
                QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
            self._send_file_btn.setMenu(send_menu)
        actions_row.addWidget(self._send_file_btn)

        # Call button — 1:1 chats ring a peer (call_requested), MUC tabs
        # start a Muji (XEP-0272) conference call instead.
        call_menu = QtWidgets.QMenu(self)
        self._call_audio_action = call_menu.addAction(tr("call_audio"))
        self._call_video_action = call_menu.addAction(tr("call_video"))
        self._call_audio_action.setIcon(self._chat_icon("mic.svg"))
        self._call_video_action.setIcon(self._chat_icon("camera.svg"))
        if self.is_muc:
            self._call_audio_action.triggered.connect(
                lambda: self.muji_call_requested.emit(self.jid, False))
            self._call_video_action.triggered.connect(
                lambda: self.muji_call_requested.emit(self.jid, True))
            self._call_btn = QtWidgets.QToolButton(self)
            self._call_btn.setIcon(self._call_icon())
            self._call_btn.setToolTip(tr("muji_button"))
        else:
            self._call_audio_action.triggered.connect(
                lambda: self.call_requested.emit(self.jid, False))
            self._call_video_action.triggered.connect(
                lambda: self.call_requested.emit(self.jid, True))
            self._call_btn = QtWidgets.QToolButton(self)
            self._call_btn.setIcon(self._call_icon())
            self._call_btn.setToolTip(tr("call_button"))
        self._call_btn.setAutoRaise(True)
        self._call_btn.setPopupMode(
            QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        self._call_btn.setMenu(call_menu)
        self._call_btn.setEnabled(False)
        actions_row.addWidget(self._call_btn)

        # XEP-0224 attention bell — 1:1 only, shown while the attention plugin
        # is active and enabled once the peer advertises support.
        self._attention_btn = QtWidgets.QToolButton(self)
        self._attention_btn.setIcon(self._chat_icon("attention.svg"))
        self._attention_btn.setToolTip(tr("attention_menu"))
        self._attention_btn.setAutoRaise(True)
        self._attention_btn.clicked.connect(
            lambda: self.attention_ping_requested.emit(self.jid))
        self._attention_btn.setEnabled(False)
        self._attention_btn.setVisible(False)
        actions_row.addWidget(self._attention_btn)

        # OMEMO (XEP-0384) lock + shield — after the bell so the shield
        # appearing/disappearing only moves the trailing stretch, not the other
        # icons.  The lock is shown while OMEMO is available.
        self._omemo_mode = "off"
        self._omemo_supported = False
        omemo_menu = QtWidgets.QMenu(self)
        self._omemo_off_action = omemo_menu.addAction(tr("omemo_mode_off"))
        self._omemo_off_action.setCheckable(True)
        self._omemo_off_action.triggered.connect(
            lambda: self.omemo_mode_requested.emit(self.jid, "off"))
        self._omemo_on_action = omemo_menu.addAction(tr("omemo_mode_on"))
        self._omemo_on_action.setCheckable(True)
        self._omemo_on_action.triggered.connect(
            lambda: self.omemo_mode_requested.emit(self.jid, "omemo"))
        self._omemo_btn = QtWidgets.QToolButton(self)
        self._omemo_btn.setIcon(self._chat_icon("lock-open.svg"))
        self._omemo_btn.setToolTip(tr("omemo_button_tip"))
        self._omemo_btn.setAutoRaise(True)
        self._omemo_btn.setPopupMode(
            QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        self._omemo_btn.setMenu(omemo_menu)
        self._omemo_btn.setVisible(False)
        actions_row.addWidget(self._omemo_btn)

        self._omemo_shield_btn = QtWidgets.QToolButton(self)
        self._omemo_shield_btn.setIcon(self._chat_icon("shield.svg"))
        self._omemo_shield_btn.setToolTip(tr("omemo_shield_tip"))
        self._omemo_shield_btn.setAutoRaise(True)
        self._omemo_shield_btn.clicked.connect(
            lambda: self.omemo_devices_requested.emit(self.jid))
        self._omemo_shield_btn.setVisible(False)
        actions_row.addWidget(self._omemo_shield_btn)

        actions_row.addStretch(1)

        # "Ask for voice" (XEP-0045 §7.13) — MUC only, enabled for a visitor in
        # a moderated room; sits at the right edge of the action row.
        self._voice_btn = QtWidgets.QToolButton(self)
        self._voice_btn.setIcon(self._chat_icon("voice-request.svg"))
        self._voice_btn.setToolTip(tr("muc_ask_voice"))
        self._voice_btn.setVisible(False)
        self._voice_btn.setEnabled(False)
        self._voice_btn.setAutoRaise(True)
        self._voice_btn.clicked.connect(
            lambda: self.voice_requested.emit(self.jid))
        actions_row.addWidget(self._voice_btn)
        chat_col.addLayout(actions_row)

        self._call_icon_idle = QtGui.QIcon(self._call_btn.icon())
        self._call_tip_idle = self._call_btn.toolTip()

        self._nick_complete_candidates: list[str] = []
        self._nick_complete_index = -1
        self._nick_complete_inserted = ""
        self._nick_complete_start = -1
        self._nick_complete_suffix = ""

        # Resize handle above the input, right below the toolbar
        self._input_handle = _InputHandle(
            self, get_height=lambda: self._input_height)
        self._input_handle.height_changed.connect(self._set_input_height)
        chat_col.addWidget(self._input_handle)

        self._pm_offline_label = QtWidgets.QLabel(self)
        self._pm_offline_label.setObjectName("pm-offline")
        self._pm_offline_label.setWordWrap(True)
        self._pm_offline_label.setStyleSheet(
            "#pm-offline { background: palette(alternate-base); "
            "color: palette(text); padding: 4px 8px; "
            "border-top: 1px solid palette(mid); }")
        self._pm_offline_label.setVisible(False)
        chat_col.addWidget(self._pm_offline_label)

        # Input area
        input_row = QtWidgets.QHBoxLayout()
        input_row.setContentsMargins(4, 2, 4, 2)
        self._input = _ChatInput()
        self._input_height = 60
        self._input.setMinimumHeight(40)
        self._input.setMaximumHeight(240)
        self._input.setFixedHeight(self._input_height)
        self._input.set_placeholder(tr("chat_send"))
        self._input.installEventFilter(self)
        self._input.textChanged.connect(self._on_input_changed)
        self._input.font_zoom_requested.connect(self._on_input_font_zoom)
        input_row.addWidget(self._input, stretch=1)

        self._send_btn = QtWidgets.QToolButton()
        self._send_btn.setIcon(self._chat_icon("send-arrow.svg"))
        self._send_btn.setIconSize(QtCore.QSize(16, 16))
        self._send_btn.setToolTip(tr("chat_send"))
        self._send_btn.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed,
                                     QtWidgets.QSizePolicy.Policy.Fixed)
        self._send_btn.setFixedWidth(34)
        self._send_btn.setFixedHeight(self._input_height)
        self._send_btn.clicked.connect(self._send)
        input_row.addWidget(self._send_btn)
        chat_col.addLayout(input_row)

        chat_panel = QtWidgets.QWidget(self)
        chat_panel.setLayout(chat_col)
        self.setAcceptDrops(True)
        # Let drops fall through to this widget: the view and input would
        # otherwise swallow file drops (QTextBrowser/QWebEngineView and
        # QPlainTextEdit both accept drops by default).
        self._view.setAcceptDrops(False)
        self._install_drop_filters(self._view)
        self._input.setAcceptDrops(False)

        self._users_list = _ParticipantList()
        self._users_list.setMinimumWidth(120)
        self._users_list.setMaximumWidth(420)
        self._users_list.setAcceptDrops(False)
        self._users_list.font_zoom_requested.connect(
            self._on_participant_font_zoom)
        self._users_list.setContextMenuPolicy(
            QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self._users_list.itemDoubleClicked.connect(
            self._on_muc_user_double_clicked)
        self._users_list.customContextMenuRequested.connect(
            self._on_muc_context_menu)

        # The MUC sidebar carries a live participant search above the list;
        # the splitter sizes the whole panel.
        self._users_panel = QtWidgets.QWidget(self)
        self._users_panel.setMinimumWidth(120)
        self._users_panel.setMaximumWidth(420)
        panel_layout = QtWidgets.QVBoxLayout(self._users_panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(0)
        self._participant_search = QtWidgets.QLineEdit(self._users_panel)
        self._participant_search.setPlaceholderText(
            tr("muc_search_placeholder"))
        self._participant_search.setClearButtonEnabled(True)
        self._participant_search.textChanged.connect(
            self.set_participant_filter)
        panel_layout.addWidget(self._participant_search)
        panel_layout.addWidget(self._users_list, 1)
        self._users_panel.setVisible(self.is_muc)

        self._content_splitter = QtWidgets.QSplitter(
            QtCore.Qt.Orientation.Horizontal, self)
        self._content_splitter.addWidget(chat_panel)
        self._content_splitter.addWidget(self._users_panel)
        self._content_splitter.setStretchFactor(0, 1)
        self._content_splitter.setStretchFactor(1, 0)
        self._content_splitter.setSizes([self.width() - 180, 180])
        self._content_splitter.splitterMoved.connect(self._on_splitter_moved)
        layout.addWidget(self._content_splitter, stretch=1)

        # A resumed tab renders once, shortly after the view is recreated: an
        # unread tab immediately replaces that window with its history load
        # (set_history cancels this timer), so the page is not built twice.
        self._resume_render_timer = QtCore.QTimer(self)
        self._resume_render_timer.setSingleShot(True)
        self._resume_render_timer.setInterval(80)
        self._resume_render_timer.timeout.connect(self._render_after_resume)
        # Merge newly stored history (a conference's join-time replay, MAM) into
        # the open window without waiting for a tab reopen.
        self._tail_refresh_timer = QtCore.QTimer(self)
        self._tail_refresh_timer.setSingleShot(True)
        self._tail_refresh_timer.setInterval(400)
        self._tail_refresh_timer.timeout.connect(self._run_tail_refresh)
        self._tail_refresh_force = False
        # Until the first local window is applied a near-top event must not
        # ask the server: the local load is already in flight.
        self._initial_load_done = False
        # Whether the server has an archive at all (a MUC without MAM does
        # not): gates server paging, never the local one.
        self._server_archive_available = True
        self._tail_refresh_on_resume = False
        self._tail_refresh_on_focus = False

        self._typing_timer = QtCore.QTimer(self)
        self._typing_timer.setSingleShot(True)
        self._typing_timer.setInterval(_TYPING_DEBOUNCE_MS)
        self._typing_timer.timeout.connect(self._typing_paused)
        self._pending_link_focus = False
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.applicationStateChanged.connect(self._on_app_state_changed)

    # ── Link / marker handling ────────────────────────────────────

    def _open_link(self, url: str):
        """Handle a chat control/link click and keep the composer ready."""
        try:
            self._handle_link(url)
        finally:
            self._focus_input_after_link()

    def _handle_link(self, url: str):
        if url.startswith("stanza:quick:"):
            self._handle_quick_uri(url)
            return
        if url.startswith("stanza:reply:"):
            self._handle_reply_uri(url)
            return
        if url.startswith("stanza:mention:"):
            self._handle_mention_uri(url)
            return
        if url.startswith("stanza:edit:"):
            self._handle_edit_uri(url)
            return
        if url.startswith("stanza:delete:"):
            self._handle_delete_uri(url)
            return
        if url.startswith("stanza:moderate:"):
            self._handle_moderate_uri(url)
            return
        if url.startswith("stanza:react:"):
            ref = unquote(url[len("stanza:react:"):])
            if ref:
                x, y, w, h = self._reaction_anchor
                self._reaction_anchor = (0, 0, 0, 0)
                self.reaction_requested.emit(self.jid, ref, x, y, w, h)
            return
        if url.startswith("stanza:unreact:"):
            # The payload is ``<sid>/<emoji>``.  Older builds encoded the whole
            # pair (so the separator arrived as ``%2F``); decode first, then
            # split, so both forms parse.
            payload = unquote(url[len("stanza:unreact:"):])
            ref, sep, emoji = payload.partition("/")
            logger.debug("REACT[unreact] jid=%s ref=%r emoji=%r",
                         self.jid, ref, emoji)
            if ref and sep and emoji:
                self.unreaction_requested.emit(self.jid, ref, emoji)
            return
        if url.startswith("stanza:react-like:"):
            payload = unquote(url[len("stanza:react-like:"):])
            ref, sep, emoji = payload.partition("/")
            logger.debug("REACT[react-like] jid=%s ref=%r emoji=%r",
                         self.jid, ref, emoji)
            if ref and sep and emoji:
                self.reaction_like_requested.emit(self.jid, ref, emoji)
            return
        if url.startswith("stanza:reactions:"):
            ref = unquote(url[len("stanza:reactions:"):])
            if ref:
                self.reactions_list_requested.emit(self.jid, ref)
            return
        if url.startswith("stanza:jump:"):
            self._jump_to_message(unquote(url[len("stanza:jump:"):]))
            return
        if url.startswith("stanza:image-load:"):
            self.image_load_requested.emit(
                unquote(url[len("stanza:image-load:"):]))
            return
        if url.startswith("stanza:gallery:"):
            self._handle_gallery_uri(url)
            return
        if url.startswith("stanza:view:"):
            self._handle_media_view_uri(url)
            return
        if url.startswith("stanza:forward:"):
            self._handle_forward_uri(url)
            return
        if url.startswith("stanza:tonote:"):
            self._handle_note_uri(url)
            return
        if url.startswith("stanza:omemo:"):
            # The "manage OMEMO" link in a new-device warning status line.
            target = unquote(url[len("stanza:omemo:"):]) or self.jid
            self.omemo_devices_requested.emit(target)
            return
        if url.startswith("stanza:voice"):
            # The "ask for voice" link in the chat status line — same action as
            # the toolbar button.
            self.voice_requested.emit(self.jid)
            return
        if url.startswith("stanza:geo:"):
            self._handle_geo_uri(url)
            return
        if url.startswith("geo:"):
            self._handle_geo_uri(url)
            return
        if url.startswith("stanza:load:"):
            self.load_more_from_server()
            return
        if url == "mam://load":
            self.load_more_from_server()
            return
        low = url.lower()
        if low.startswith("xmpp:"):
            self.xmpp_link_clicked.emit(url)
            return
        if low.startswith(("http://", "https://", "mailto:")):
            # Starting the browser may deactivate this application; leave the
            # composer focused so returning to Stanza IM needs no extra click.
            inp = self.__dict__.get("_input")
            if inp is not None:
                inp.setFocus()
            webbrowser.open(url)
            return
        self.link_clicked.emit(url)

    def _focus_input_after_link(self) -> None:
        """Focus the composer after a link without stealing dialog focus."""
        if QtWidgets.QApplication.instance() is None:
            return
        self._pending_link_focus = True
        QtCore.QTimer.singleShot(0, self._restore_input_focus)

    def _restore_input_focus(self) -> None:
        if self.__dict__.get("_released"):
            return
        inp = self.__dict__.get("_input")
        if inp is None or not inp.isVisible():
            return
        app = QtWidgets.QApplication.instance()
        if app is None:
            return
        if app.activeModalWidget() is not None:
            return
        focus = app.focusWidget()
        focus_window = focus.window() if focus is not None else None
        if (isinstance(focus_window, QtWidgets.QDialog)
                and focus_window is not self.window()):
            # A vCard/join/media dialog opened from the link owns the focus.
            return
        if app.applicationState() != QtCore.Qt.ApplicationState.ApplicationActive:
            # The external browser is in front; the pending flag makes the
            # next activation restore the composer focus.
            return
        self._pending_link_focus = False
        inp.setFocus()

    def _on_app_state_changed(self, state) -> None:
        if (state == QtCore.Qt.ApplicationState.ApplicationActive
                and getattr(self, "_pending_link_focus", False)):
            QtCore.QTimer.singleShot(0, self._restore_input_focus)

    def _handle_quick_uri(self, url: str) -> None:
        """A XEP-0439 response/action button was clicked."""
        payload = url[len("stanza:quick:"):]
        kind, _sep, rest = payload.partition("/")
        if kind == "response":
            ref, _sep, rest = rest.partition("/")
            value, _sep, lang = rest.partition("/")
            value = unquote(value)
            if not value:
                return
            ref = unquote(ref)
            if ref:
                self._quick_response_used_refs.add(ref)
                self._quick_response_refs.discard(ref)
                self._sync_quick_response_buttons()
            self.quick_response_requested.emit(self.jid, value, unquote(lang))
            return
        if kind == "action":
            _ref, _sep, action_id = rest.partition("/")
            action_id = unquote(action_id)
            if action_id:
                self.quick_action_requested.emit(self.jid, action_id)

    def _quick_response_ref(self, entry: dict) -> str:
        # Match the node's ``data-stanza-id`` (message_id, then replyable id).
        return str(entry.get("message_id") or entry.get("origin_id")
                   or entry.get("archive_id") or "")

    def _quick_sender_key(self, entry: dict) -> str:
        return str(entry.get("sender_jid") or entry.get("sender") or "")

    def _compute_quick_response_refs(self, entries=None) -> set[str]:
        """The response-bearing messages currently allowed to be answered.

        In a conference the rule is per sender: a reply from another occupant
        must not hide a bot's poll.  In a 1:1 chat all incoming messages share
        the same sender key, so only the newest text message wins.
        """
        if entries is None:
            entries = self._ordered_entries()
        latest: dict[str, dict] = {}
        for entry in entries:
            if entry.get("direction") != "incoming" or entry.get("retracted"):
                continue
            quick = entry.get("quick_response") or {}
            if not str(entry.get("body") or "").strip() and not quick.get(
                    "responses"):
                continue
            latest[self._quick_sender_key(entry)] = entry
        refs: set[str] = set()
        for entry in latest.values():
            if (entry.get("quick_response") or {}).get("responses"):
                ref = self._quick_response_ref(entry)
                if ref and ref not in self._quick_response_used_refs:
                    refs.add(ref)
        return refs

    def _sync_quick_response_buttons(self) -> None:
        sync = getattr(self._view, "set_quick_responses", None)
        if sync is not None:
            sync(self._quick_response_refs)

    def _handle_reply_uri(self, url: str) -> None:
        """Decode a ``stanza:reply:id/author/sender/body`` click and start a
        XEP-0461 reply (page JS routes the reply button here)."""
        parts = url[len("stanza:reply:"):].split("/", 3)
        reply_id = unquote(parts[0]) if len(parts) > 0 else ""
        author = unquote(parts[1]) if len(parts) > 1 else ""
        sender = unquote(parts[2]) if len(parts) > 2 else ""
        snippet = unquote(parts[3]) if len(parts) > 3 else ""
        self._on_reply_requested(reply_id, author, sender, snippet)

    def _handle_mention_uri(self, url: str) -> None:
        """Insert ``nick: `` from a ``stanza:mention:nick`` click (MUC only)."""
        if not self.is_muc:
            return
        nick = unquote(url[len("stanza:mention:"):])
        if not nick:
            return
        cursor = self._input.textCursor()
        before = self._input.toPlainText()[:cursor.position()]
        prefix = " " if before and not before[-1].isspace() else ""
        self._input.insertPlainText(prefix + nick + ": ")
        self._input.setFocus()

    def _open_smiley_picker(self) -> None:
        """Open the smiley picker above the button.

        The active emoticon set uses the image grid; the unicode-emoji skin
        reuses the XEP-0444 reaction picker (search + recent + categories),
        opened by the main window with the same placement as reactions.
        """
        from stanza_im.include.emoticons import NO_SKIN, UNICODE_SKIN
        skin = getattr(self._theme, "emoticon_skin", "") or "default/smileys.cfg"
        if skin == NO_SKIN:
            return
        if skin == UNICODE_SKIN:
            point = self._smiley_btn.mapToGlobal(QtCore.QPoint(0, 0))
            self.emoji_picker_requested.emit(
                point.x(), point.y(),
                self._smiley_btn.width(), self._smiley_btn.height())
            return
        from stanza_im.ui.smiley_picker import EmoticonSetSource, SmileyPicker
        picker = SmileyPicker(EmoticonSetSource(skin), self)
        picker.smiley_chosen.connect(self.insert_smiley)
        pos = self._smiley_btn.mapToGlobal(
            QtCore.QPoint(0, -picker.height()))
        screen = (QtWidgets.QApplication.screenAt(
            self._smiley_btn.mapToGlobal(QtCore.QPoint(0, 0)))
            or QtWidgets.QApplication.primaryScreen())
        area = screen.availableGeometry() if screen else None
        if area is not None and area.isValid():
            pos.setX(max(area.left(),
                         min(pos.x(), area.right() - picker.width())))
            pos.setY(max(area.top(), pos.y()))
        picker.move(pos)
        picker.show()

    def insert_smiley(self, token: str) -> None:
        """Insert a picked smiley's text code at the cursor."""
        if not token:
            return
        self._input.insertPlainText(token)
        self._input.setFocus()

    def _handle_media_view_uri(self, url: str) -> None:
        """Open a ``stanza:view:<kind>/<url>`` target in the media viewer.

        The ``video_fs`` kind requests fullscreen video playback.
        """
        rest = url[len("stanza:view:"):]
        kind, _sep, encoded = rest.partition("/")
        target = unquote(encoded) if encoded else ""
        if not target:
            return
        fullscreen = kind == "video_fs"
        if fullscreen:
            self.media_view_requested.emit(target, "video", True)
        else:
            self.media_view_requested.emit(target, kind or "image", False)

    def _handle_gallery_uri(self, url: str) -> None:
        from urllib.parse import quote
        payload = unquote(url[len("stanza:gallery:"):])
        ref, sep, index_text = payload.rpartition("/")
        try:
            index = int(index_text) if sep else 0
        except (TypeError, ValueError):
            index = 0
        if not ref:
            return
        entries = list(getattr(self, "_history", []) or [])
        messages = list(getattr(self, "_messages", []) or [])
        seen_ids = {id(e) for e in entries}
        entries.extend(e for e in messages if id(e) not in seen_ids)
        from stanza_im.include.media import media_kind

        entry = None
        for candidate in reversed(entries):
            ids = {
                str(candidate.get("reply_able_id") or ""),
                str(candidate.get("origin_id") or ""),
                str(candidate.get("message_id") or ""),
                str(candidate.get("stanza_id") or ""),
                str(candidate.get("archive_id") or ""),
                self._reply_target_id(candidate),
            }
            if ref in ids:
                entry = candidate
                break
        if entry is None:
            return
        body, _quote, _markup = self._reply_view_body(entry)
        media = self._media_with_fallbacks(entry, body)
        items = []
        service = getattr(self.__dict__.get("_theme"), "_media", None)
        for item in self._media_items_for(body, media):
            if item.get("kind") != "image":
                continue
            item = dict(item)
            url_value = str(item.get("url") or "")
            if service is not None:
                try:
                    previewable = service.previewable(
                        url_value, item) == "image"
                    resolved = service.resolved_url(url_value)
                except Exception:  # noqa: BLE001
                    previewable, resolved = True, ""
                if not previewable:
                    continue
                if resolved:
                    item["resolved_url"] = str(resolved)
                    item["resolvedUrl"] = str(resolved)
            items.append(item)
        if not items:
            return
        self.media_gallery_requested.emit(items, max(0, index))
        logger.debug("GALLERY[open] jid=%s ref=%r index=%d items=%d",
                     self.jid, ref, index, len(items))

    def _handle_forward_uri(self, url: str) -> None:
        """Decode ``stanza:forward:<text>`` and open the share window."""
        content = unquote(url[len("stanza:forward:"):])
        if content:
            self.share_requested.emit(content)

    def _handle_note_uri(self, url: str) -> None:
        """Decode ``stanza:tonote:<text>`` and request a new note."""
        content = unquote(url[len("stanza:tonote:"):])
        if content:
            self.note_requested.emit(self.jid, content)

    def set_notes_enabled(self, enabled: bool) -> None:
        """Toggle the 'Add to notes' menu entry (Notes plugin active)."""
        self._notes_enabled = bool(enabled)
        setter = getattr(self._view, "set_notes_enabled", None)
        if callable(setter):
            setter(self._notes_enabled)

    def _handle_geo_uri(self, url: str) -> None:
        """Open the map window for a ``stanza:geo:<ref>/<uri>`` or plain geo:."""
        from stanza_im.include.geo import parse_geo_uri
        ref = ""
        uri = url
        if url.startswith("stanza:geo:"):
            body = url[len("stanza:geo:"):]
            ref, _sep, uri = body.partition("/")
            ref = unquote(ref)
            uri = unquote(uri)
        if not parse_geo_uri(uri):
            return
        self.geo_view_requested.emit(self.jid, ref, uri)

    def _on_media_open_requested(self, url: str, kind: str):
        """Route a context-menu viewer request, expanding ``video_fs``."""
        fullscreen = kind == "video_fs"
        self.media_view_requested.emit(
            url, "video" if fullscreen else kind, fullscreen)

    # ── Typing indicators ─────────────────────────────────────────

    def _on_input_changed(self):
        if self.is_muc:
            return
        if self._input.toPlainText().strip():
            if not self._typing_timer.isActive():
                if self._send_typing_notifications:
                    self.typing_changed.emit(self.jid, True)
            self._typing_timer.start()
        else:
            self._typing_timer.stop()
            if self._send_typing_notifications:
                self.typing_changed.emit(self.jid, False)

    def _typing_paused(self):
        if self._send_typing_notifications:
            self.typing_changed.emit(self.jid, False)

    def _install_drop_filters(self, root=None):
        """Install this widget's drop filter on a view and all its children.

        QWebEngineView/QQuickWidget keep internal child widgets that accept
        drops themselves and would otherwise swallow file drags before they
        reach ChatWidget.
        """
        if not isinstance(root, QtWidgets.QWidget):
            return
        root.installEventFilter(self)
        for child in root.findChildren(QtWidgets.QWidget):
            child.installEventFilter(self)

    @staticmethod
    def _local_drop_paths(event) -> list[str]:
        try:
            mime = event.mimeData()
        except AttributeError:
            return []
        if mime is None or not mime.hasUrls():
            return []
        return [url.toLocalFile() for url in mime.urls()
                if url.isLocalFile()]

    def _handle_file_drop_event(self, event) -> bool:
        etype = event.type()
        if etype not in (QtCore.QEvent.Type.DragEnter,
                         QtCore.QEvent.Type.DragMove,
                         QtCore.QEvent.Type.Drop):
            return False
        paths = self._local_drop_paths(event)
        if not paths:
            return False
        if etype == QtCore.QEvent.Type.Drop:
            self.files_upload_requested.emit(self.jid, paths, "http")
        event.acceptProposedAction()
        return True

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.Type.ChildAdded:
            try:
                child = event.child()
            except AttributeError:
                child = None
            if isinstance(child, QtWidgets.QWidget):
                self._install_drop_filters(child)
        if self._handle_file_drop_event(event):
            return True
        if (obj is self._input
                and event.type() in (QtCore.QEvent.Type.FocusIn,
                                     QtCore.QEvent.Type.MouseButtonPress)):
            view = self.__dict__.get("_view")
            clear = getattr(view, "clear_selection", None)
            if callable(clear):
                clear()
        if obj is self._input and event.type() == QtCore.QEvent.Type.KeyPress:
            modifiers = event.modifiers()
            has_ctrl = bool(modifiers & QtCore.Qt.KeyboardModifier.ControlModifier)
            send_key = has_ctrl if self._send_ctrl_enter else not has_ctrl
            if (event.key() in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter)
                    and send_key
                    and not modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier):
                self._send()
                return True
            if event.key() in (QtCore.Qt.Key.Key_Tab,
                               QtCore.Qt.Key.Key_Backtab):
                backward = event.key() == QtCore.Qt.Key.Key_Backtab
                if self._tab_complete_nick(backward):
                    return True
            if (event.key() == QtCore.Qt.Key.Key_Up and has_ctrl
                    and not modifiers & QtCore.Qt.KeyboardModifier.AltModifier
                    and not modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier
                    and self._edit_last_sent()):
                return True
            if (event.key() == QtCore.Qt.Key.Key_Up
                    and not has_ctrl
                    and not modifiers & QtCore.Qt.KeyboardModifier.AltModifier
                    and not modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier
                    and self._reply_untouched()):
                self._cycle_reply(1)
                return True
            if (event.key() == QtCore.Qt.Key.Key_Up
                    and not has_ctrl
                    and not modifiers & QtCore.Qt.KeyboardModifier.AltModifier
                    and not modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier
                    and not self._input.toPlainText()
                    and self._reply_to_last()):
                return True
            if (event.key() == QtCore.Qt.Key.Key_Down and has_ctrl
                    and not modifiers & QtCore.Qt.KeyboardModifier.AltModifier
                    and not modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier
                    and self._editing_id):
                self._cancel_edit()
                return True
            if (event.key() == QtCore.Qt.Key.Key_Down
                    and not has_ctrl
                    and not modifiers & QtCore.Qt.KeyboardModifier.AltModifier
                    and not modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier
                    and self._reply_untouched()):
                candidates = self._reply_candidates()
                index = self._reply_index(candidates)
                if index <= 0:
                    self._cancel_reply()
                else:
                    self._reply_to_entry(candidates[index - 1])
                return True
            if (event.key() == QtCore.Qt.Key.Key_V and has_ctrl
                    and self._handle_pasted_image()):
                return True
            if (event.key() in (QtCore.Qt.Key.Key_Escape,)
                    and self._editing_id):
                self._cancel_edit()
                return True
        return super().eventFilter(obj, event)

    def _tab_complete_nick(self, backward: bool = False) -> bool:
        """Complete the MUC nick before the cursor with Tab.

        With an empty input the nick is inserted as an address (``nick: ``),
        otherwise only the nick is completed.  Repeated Tab presses walk the
        candidate list (wrapping around) and replace the previously inserted
        token; any edit restarts the search.  Returns True when consumed.
        """
        if not self.is_muc:
            return False
        tc = self._input.textCursor()
        doc = self._input.document()
        pos = tc.position()

        continuing = False
        if (self._nick_complete_inserted
                and self._nick_complete_start >= 0
                and self._nick_complete_start
                + len(self._nick_complete_inserted) == pos):
            probe = QtGui.QTextCursor(doc)
            probe.setPosition(self._nick_complete_start)
            probe.setPosition(
                self._nick_complete_start + len(self._nick_complete_inserted),
                QtGui.QTextCursor.MoveMode.KeepAnchor)
            continuing = probe.selectedText() == self._nick_complete_inserted

        if continuing:
            candidates = self._nick_complete_candidates
            index = (self._nick_complete_index + (-1 if backward else 1)) \
                % len(candidates)
            suffix = self._nick_complete_suffix
            start = self._nick_complete_start
        else:
            block_text = tc.block().text()
            in_block = tc.positionInBlock()
            start_in_block = block_text.rfind(" ", 0, in_block) + 1
            current_word = block_text[start_in_block:in_block]
            pool = sorted(
                (u.get("nick", "") for u in self._users if u.get("nick")),
                key=str.lower)
            if current_word:
                pool = [n for n in pool
                        if n.lower().startswith(current_word.lower())]
            if not pool:
                self._nick_complete_inserted = ""
                return False
            candidates = pool
            index = len(pool) - 1 if backward else 0
            suffix = (": " if not block_text[:start_in_block].strip() else "")
            start = tc.block().position() + start_in_block

        new_text = candidates[index] + suffix
        end = start + len(self._nick_complete_inserted) if continuing else pos
        edit = QtGui.QTextCursor(doc)
        edit.setPosition(start)
        edit.setPosition(end, QtGui.QTextCursor.MoveMode.KeepAnchor)
        edit.insertText(new_text)
        self._input.setTextCursor(edit)

        self._nick_complete_candidates = candidates
        self._nick_complete_index = index
        self._nick_complete_inserted = new_text
        self._nick_complete_start = start
        self._nick_complete_suffix = suffix
        return True

    def _send(self):
        if self._pm_mode and not self._pm_peer_available:
            return
        text = self._input.toPlainText()
        if not text:
            return
        self._typing_timer.stop()
        self.typing_changed.emit(self.jid, False)
        if text.startswith("/") and self._handle_slash_command(text):
            self._input.clear()
            return
        if self._editing_id:
            self.message_edit_sent.emit(self.jid, text, self._editing_id)
            self._clear_edit_state()
            self._input.clear()
            return
        if self._reply_id and text.lstrip().startswith("> "):
            self.message_reply_sent.emit(
                self.jid, text, self._reply_to, self._reply_id, "", "")
        else:
            self.message_sent.emit(self.jid, text)
        self._clear_reply_state()
        self._input.clear()

    def _handle_slash_command(self, text: str) -> bool:
        """Handle local slash commands; return True when consumed.

        XEP-0245 ``/me`` is intentionally NOT consumed: the body goes to the
        wire as-is ("/me laughs") and only the presentation changes.
        """
        if text.startswith("/nick "):
            nick = text[6:].strip()
            if self.is_muc:
                self.nick_change_requested.emit(self.jid, nick)
            else:
                self.add_status(tr("muc_nick_only_groupchat"),
                                time.strftime("%H:%M:%S"))
            return True
        return False

    # ── XEP-0461 replies ──────────────────────────────────────────

    @staticmethod
    def _split_reply_quote_info(body: str):
        """Split a reply body into (display_body, fallback_quote, prefix_len).

        XEP-0421 fallback bodies are prefixed with ``> Sender wrote: …``
        lines. Those become the *quote*; everything after the blank line is
        the real body.  *prefix_len* is the exact number of characters removed
        from the start, used to rebase XEP-0394 markup ranges.
        """
        if not body:
            return "", "", 0
        in_quote = True
        quote, rest = [], []
        for line in body.split("\n"):
            if in_quote and line.startswith("> "):
                quote.append(line[2:].strip())
            else:
                in_quote = False
                rest.append(line)
        while rest and not rest[0].strip():
            rest.pop(0)
        display = "\n".join(rest)
        prefix_len = max(0, len(body) - len(display))
        snippet = " ".join(item for item in quote if item)
        return display, snippet, prefix_len

    @classmethod
    def _split_reply_quote(cls, body: str):
        """Split a reply body into (display_body, fallback_quote)."""
        display, quote, _prefix_len = cls._split_reply_quote_info(body)
        return display, quote

    @classmethod
    def _reply_view_body(cls, entry: dict):
        """Return (display_body, fallback_quote, rebased_markup) for *entry*."""
        body = entry.get("body") or ""
        markup = entry.get("markup")
        if not entry.get("reply_id"):
            return body, "", markup
        body, quote, prefix_len = cls._split_reply_quote_info(body)
        if markup and prefix_len:
            from stanza_im.xmpp import message_markup
            markup = message_markup.rebase(markup, prefix_len, len(body))
        return body, quote, markup

    def _find_message(self, stable_id: str):
        """Locate a stored message whose stable id matches the reply target."""
        if not stable_id:
            return None
        for entry in self._newest_first():
            if (entry.get("origin_id") == stable_id
                    or entry.get("message_id") == stable_id
                    or entry.get("archive_id") == stable_id
                    or entry.get("stanza_id") == stable_id):
                return entry
        return None

    def _newest_first(self):
        """Iterate the conversation newest-to-oldest (live then history)."""
        for entry in reversed(self._messages):
            yield entry
        for entry in reversed(self._history):
            yield entry

    def visible_message_refs(self) -> set[str]:
        """Stable refs currently intersecting the viewport."""
        try:
            refs = self._view.visible_refs()
        except (AttributeError, RuntimeError):
            return set()
        return {str(ref) for ref in (refs or []) if ref}

    def is_ref_visible(self, stable_id: str) -> bool:
        """True when the message addressed by *stable_id* is on screen."""
        stable_id = str(stable_id or "")
        if not stable_id:
            return False
        visible = self.visible_message_refs()
        if not visible:
            return False
        entry = self._find_message(stable_id)
        refs = (self._unread_entry_refs(entry) if entry is not None
                else {stable_id})
        return bool(refs & visible)

    def clear_visible_reaction_refs(self, pending: dict) -> list[str]:
        """Return the pending reaction refs whose messages are now visible."""
        visible = self.visible_message_refs()
        if not visible:
            return []
        removed: list[str] = []
        for ref in (pending or {}):
            entry = self._find_message(ref)
            refs = (self._unread_entry_refs(entry) if entry is not None
                    else {str(ref)})
            if refs & visible:
                removed.append(str(ref))
        return removed

    def count_seen_since(self, boundary_ts: str, seen_ts: str) -> int:
        """Count loaded messages in ``(boundary_ts, seen_ts]``.

        Used to shrink the unread badge as the user scrolls a conversation
        into view: *boundary_ts* is the previous not-yet-seen point (the read
        anchor or the last seen timestamp) and *seen_ts* the newest message
        that has just become visible.  Only messages already loaded in the tab
        can be counted; timestamps are ISO strings, so a lexicographic compare
        orders them correctly.
        """
        if not seen_ts:
            logger.debug("SEEN[count] boundary=%r seen=%r counted=0 (no seen_ts)",
                         boundary_ts, seen_ts)
            return 0
        boundary = boundary_ts or ""
        entries = self._ordered_entries()
        stamps = [str(e.get("timestamp") or "") for e in entries]
        count = 0
        for entry in entries:
            if entry.get("direction") != "incoming" or self._is_mine(entry):
                continue
            ts = str(entry.get("timestamp") or "")
            if not ts or ts <= boundary or ts > seen_ts:
                continue
            count += 1
        logger.debug(
            "SEEN[count] boundary=%r seen=%r counted=%d n=%d "
            "ts_first=%r ts_last=%r missing_ts=%d",
            boundary_ts, seen_ts, count, len(stamps),
            stamps[0] if stamps else "", stamps[-1] if stamps else "",
            sum(1 for ts in stamps if not ts))
        return count

    def count_mentions_since(self, boundary_ts: str, seen_ts: str) -> int:
        """Count loaded messages in ``(boundary_ts, seen_ts]`` that name us.

        The mention counterpart of :meth:`count_seen_since`: a mention shown by
        scrolling is no longer unread, so the roster's mention counter (and the
        floating ``@``) can tick down with it.
        """
        if not seen_ts or not self._self_nick:
            return 0
        boundary = boundary_ts or ""
        count = 0
        for entry in self._ordered_entries():
            ts = str(entry.get("timestamp") or "")
            if not ts or ts <= boundary or ts > seen_ts:
                continue
            if entry.get("direction") != "incoming" or self._is_mine(entry):
                continue
            sender = str(entry.get("sender") or "")
            if sender and self._same_nick(sender, self._self_nick):
                continue
            if mentions_nick(str(entry.get("body") or ""), self._self_nick):
                count += 1
        logger.debug("SEEN[mentions] boundary=%r seen=%r counted=%d",
                     boundary_ts, seen_ts, count)
        return count

    def _unread_entry_refs(self, entry: dict) -> set[str]:
        """Every stable id an unread row can be recognised by in the DOM.

        A MUC message often has different values for ``origin_id`` (client
        UUID), ``stanza_id`` (server id) and the rendered ``data-stanza-id``.
        Matching only the preferred reply id made visible unread impossible to
        subtract when the DOM exposed the server id instead.
        """
        refs = {
            str(entry.get(key) or "")
            for key in ("origin_id", "archive_id", "stanza_id", "message_id")
        } - {""}
        return refs or {"ts:" + str(entry.get("timestamp") or "")}

    def _unread_entry_ref(self, entry: dict) -> str:
        """Primary stable ref used for stored seen/boundary points."""
        ref = self._reply_target_id(entry)
        if ref:
            return ref
        return "ts:" + str(entry.get("timestamp") or "")

    def unread_block(self) -> list[dict]:
        """The chronological unread suffix (deduplicated, incoming only)."""
        if not self._unread_boundary:
            return []
        return [
            entry for entry in self._unread_block_entries(
                self._ordered_entries())
            if (entry.get("direction") != "outgoing"
                and not self._is_mine(entry))]

    def unread_total(self) -> int:
        return len(self.unread_block())

    def visible_refs(self) -> set[str]:
        try:
            refs = self._view.visible_refs()
        except (AttributeError, RuntimeError, TypeError):
            refs = []
        if not isinstance(refs, (list, tuple, set)):
            return set()
        return {str(ref) for ref in refs if ref}

    def mark_visible_unread(self, move_divider: bool = True) -> int:
        """Remove visible unread entries from the counter; return the rest.

        *move_divider* is separate from the counter: ordinary downward scrolling
        updates the badge but must not reflow the unread divider.
        """
        block = self.unread_block()
        visible = self.visible_refs()
        topmost = None
        for entry in block:
            refs = self._unread_entry_refs(entry)
            if refs & visible:
                self._seen_unread_refs.update(refs)
                if topmost is None:
                    topmost = entry
        if topmost is not None:
            # Persist the earliest visible unread message as the partial-read
            # point.  Using the bottom-most one marked invisible messages
            # between the old point and the viewport as seen.
            self._seen_ref = self._reply_target_id(topmost)
            self._seen_ts = str(topmost.get("timestamp") or "")
            self._seen_sid = str(topmost.get("stanza_id")
                                 or topmost.get("archive_id") or "")
            self._unread_boundary = {
                "ref": self._seen_ref, "ts": self._seen_ts,
                "sid": self._seen_sid}
        remaining = [
            entry for entry in block
            if not (self._unread_entry_refs(entry)
                    & self._seen_unread_refs)]
        if remaining and move_divider:
            move = getattr(self._view, "move_unread_separator", None)
            target = self._reply_target_id(remaining[0])
            if callable(move) and target:
                move(target)
        count = len(remaining)
        if count == 0 and self._anchor_bottom_snap:
            self._anchor_bottom_snap = False
            logger.debug("ANCHOR[bottom-snap] jid=%s", self.jid)
            QtCore.QTimer.singleShot(0, self._snap_anchor_to_bottom)
        elif count:
            # The restored view still has unread rows below it; do not snap on
            # a later scroll after the initial reconciliation.
            self._anchor_bottom_snap = False
        return count

    def _snap_anchor_to_bottom(self) -> None:
        if self._released:
            return
        view = self.__dict__.get("_view")
        shared = self.__dict__.get("_shared_qml")
        if shared is not None and view is not shared:
            return
        if self._suspended or not self.isVisible():
            return
        self.jump_to_bottom()

    def seen_anchor(self) -> dict:
        return {"ref": getattr(self, "_seen_ref", ""),
                "ts": getattr(self, "_seen_ts", ""),
                "sid": getattr(self, "_seen_sid", "")}

    def mark_unread_through(self, ts: str = "", ref: str = "") -> int:
        """Mark every unread entry up to *ts*/*ref* as seen.

        A deliberate jump (the floating @ button) can skip over older unread
        rows.  Those rows are above the new viewport and ``mark_visible_unread``
        would otherwise keep them in the badge forever, even though the user
        intentionally jumped past them.
        """
        block = self.unread_block()
        if not block:
            return 0
        target_index = -1
        if ref:
            for index, entry in enumerate(block):
                if ref in self._unread_entry_refs(entry):
                    target_index = index
                    break
        if target_index < 0 and ts:
            for index, entry in enumerate(block):
                entry_ts = str(entry.get("timestamp") or "")
                if entry_ts and entry_ts <= ts:
                    target_index = index
        if target_index < 0:
            return len(block)
        for entry in block[:target_index + 1]:
            self._seen_unread_refs.update(self._unread_entry_refs(entry))
        last = block[target_index]
        self._seen_ref = self._reply_target_id(last)
        self._seen_ts = str(last.get("timestamp") or "")
        self._seen_sid = str(last.get("stanza_id")
                             or last.get("archive_id") or "")
        remaining = [
            entry for entry in block
            if not (self._unread_entry_refs(entry)
                    & self._seen_unread_refs)]
        logger.debug(
            "MENTION[seen-through] jid=%s ts=%r target=%d block=%d "
            "remaining=%d", self.jid, ts, target_index, len(block),
            len(remaining))
        return len(remaining)

    def mark_visible_mentions(self) -> int:
        """The mention counterpart of :meth:`mark_visible_unread`."""
        if not self._self_nick:
            return 0
        visible = self.visible_refs()
        remaining = 0
        for entry in self.unread_block():
            refs = self._unread_entry_refs(entry)
            if refs & visible:
                self._seen_mention_refs.update(refs)
            if entry.get("sender") == self._self_nick:
                continue
            if mentions_nick(str(entry.get("body") or ""), self._self_nick):
                if not (refs & self._seen_mention_refs):
                    remaining += 1
        return remaining

    def read_anchor(self) -> dict:
        """The conversation's read point: the newest message we display.

        Returned as ``{"ref", "ts", "sid"}`` where *ref* is the most stable
        identifier available (server ``stanza-id`` → ``origin-id`` → our own
        message id), *ts* the raw message timestamp (the fallback when the ref
        is gone, e.g. after a restart of an older archive) and *sid* the
        XEP-0359 id used by XEP-0490.  Stored as the conversation's read
        anchor so an unread chat can be restored from this point.
        """
        for entry in self._newest_first():
            stanza_id = (entry.get("stanza_id") or entry.get("archive_id")
                         or "")
            return {"ref": (entry.get("archive_id")
                            or self._reply_target_id(entry)),
                    "ts": entry.get("timestamp") or "",
                    "sid": stanza_id}
        return {}

    @staticmethod
    def _reply_target_id(entry: dict) -> str:
        """Stable id a XEP-0461 ``<reply/>`` can reference for *entry*.

        Falls back through ``origin_id`` → ``archive_id`` → ``message_id`` →
        ``stanza_id`` so messages persisted before the reply feature (or
        without an ``origin-id``) still expose a replyable target when
        possible.
        """
        return (entry.get("origin_id") or entry.get("archive_id")
                or entry.get("message_id") or entry.get("stanza_id")
                or "")

    def _reply_reference(self, entry: dict):
        """Resolve a reply reference to (sender_name, body_quote, target_id).

        *target_id* is the referenced message's stable reply id (what a
        rendered node carries in ``data-reply-id``) when known locally, else
        the raw ``reply_id`` used for a local lookup.
        """
        original = self._find_message(entry.get("reply_id", ""))
        if original:
            return (original.get("sender", ""), original.get("body", ""),
                    self._reply_target_id(original))
        return (self._author_display(entry.get("reply_to", "")), "",
                entry.get("reply_id", "") or "")

    def _reply_quote_for(self, entry: dict):
        """Resolve a reply reference to (sender_name, body_quote)."""
        sender, quote, _target = self._reply_reference(entry)
        return (sender, quote)

    @staticmethod
    def _author_display(reply_to: str) -> str:
        """Human-friendly author name from a full JID or room/nick."""
        if not reply_to:
            return ""
        if "/" in reply_to:
            return reply_to.rsplit("/", 1)[1]
        return reply_to

    def _reply_candidates(self) -> list[dict]:
        """Replyable incoming messages, newest first, without duplicates."""
        out: list[dict] = []
        seen: set[str] = set()
        for entry in self._newest_first():
            if self._is_mine(entry) or entry.get("retracted") \
                    or entry.get("retract_marker"):
                continue
            reply_id = self._reply_target_id(entry)
            if not reply_id or reply_id in seen:
                continue
            seen.add(reply_id)
            out.append(entry)
        return out

    def _reply_index(self, candidates: list[dict]) -> int:
        for index, entry in enumerate(candidates):
            if self._reply_target_id(entry) == self._reply_id:
                return index
        return -1

    def _reply_to_entry(self, entry: dict) -> None:
        if self._reply_id:
            self._cancel_reply()
        self._on_reply_requested(
            self._reply_target_id(entry), entry.get("reply_author", ""),
            entry.get("sender", ""), entry.get("body", ""))

    def _cycle_reply(self, step: int) -> bool:
        """Move to the next/previous reply target (newest = index 0)."""
        candidates = self._reply_candidates()
        index = self._reply_index(candidates)
        if index < 0:
            return False
        target = index + step
        if target < 0 or target >= len(candidates):
            return True
        self._reply_to_entry(candidates[target])
        return True

    def _reply_to_last(self) -> bool:
        """Start a reply to the newest incoming message (Up on empty input)."""
        candidates = self._reply_candidates()
        if not candidates:
            return False
        self._reply_to_entry(candidates[0])
        return True

    def _on_reply_requested(self, reply_id: str, author: str, sender: str,
                            snippet: str):
        """Start composing a XEP-0461 reply in this chat.

        The referenced message is inserted into the input as a XEP-0421
        style quote block with the cursor below it; the banner stays as an
        indicator and the reply reference is kept for the outgoing stanza.
        """
        self._clear_edit_state()
        self._reply_id = reply_id
        self._reply_to = author or sender or self.jid
        display = sender or self._author_display(author) or self._reply_to
        self._reply_ref_sender = ""
        self._reply_ref_body = ""
        quote = self._format_quote(display, snippet)
        self._input.insertPlainText(quote)
        cursor = self._input.textCursor()
        self._reply_quote_text = quote
        self._reply_quote_range = (
            max(0, cursor.position() - len(quote)), len(quote))
        label = tr("reply_in_reply_to", sender=display)
        hint = " ".join((snippet or "").split())
        if hint:
            if len(hint) > 90:
                hint = hint[:90] + "\u2026"
            label += f": {hint}"
        self._reply_label.setText(label)
        self._reply_ctx.setVisible(True)
        self._input.setFocus()

    @staticmethod
    def _format_quote(sender: str, snippet: str) -> str:
        """Build the XEP-0421 fallback quote block inserted into the input."""
        lines = ["> " + (sender or "") + " wrote:"]
        for line in (snippet or "").splitlines() or [""]:
            lines.append(("> " + line) if line else ">")
        return "\n".join(lines) + "\n\n"

    def _reply_untouched(self) -> bool:
        """True when a reply is active and the user has not typed an answer."""
        return bool(self._reply_id and self._reply_quote_text
                    and self._input.toPlainText() == self._reply_quote_text)

    def _cancel_reply(self):
        self._remove_inserted_quote()
        self._clear_reply_state()
        self._input.setFocus()

    def _remove_inserted_quote(self) -> None:
        """Delete the quote block inserted when the reply started (if the
        user has not edited it since)."""
        if not self._reply_quote_range or not self._reply_quote_text:
            return
        start, length = self._reply_quote_range
        doc = self._input.document()
        if start < 0 or start + length > doc.characterCount() - 1:
            return
        probe = QtGui.QTextCursor(doc)
        probe.setPosition(start)
        probe.setPosition(start + length, QtGui.QTextCursor.MoveMode.KeepAnchor)
        selected = probe.selectedText().replace("\u2029", "\n")
        if selected != self._reply_quote_text:
            return
        probe.removeSelectedText()

    def _clear_reply_state(self):
        self._reply_id = ""
        self._reply_to = ""
        self._reply_ref_sender = ""
        self._reply_ref_body = ""
        self._reply_quote_range = None
        self._reply_quote_text = ""
        self._reply_ctx.setVisible(False)

    # ── XEP-0308 editing ─────────────────────────────────────────

    def _handle_edit_uri(self, url: str) -> None:
        ref = unquote(url[len("stanza:edit:"):])
        if not ref:
            return
        entry = self._find_editable(ref)
        if entry is not None:
            self._begin_edit(entry)

    def _on_reaction_anchor(self, x: int, y: int, w: int = 0,
                            h: int = 0) -> None:
        """Remember the 🙂 button's screen rect for the reaction popup.

        Emitted by the view just before the ``stanza:react:`` click, so the
        picker can be anchored next to the button without covering it.
        """
        self._reaction_anchor = (int(x), int(y), int(w), int(h))

    def _handle_delete_uri(self, url: str) -> None:
        """Retract our own message from a ``stanza:delete:<id>`` click."""
        ref = unquote(url[len("stanza:delete:"):])
        if not ref:
            return
        if self._confirm_retraction:
            answer = QtWidgets.QMessageBox.question(
                self, tr("retract_confirm_title"),
                tr("retract_confirm_text"))
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return
        self.message_retract_sent.emit(self.jid, ref)

    def _handle_moderate_uri(self, url: str) -> None:
        """Retract another participant's message as a moderator (XEP-0425)."""
        ref = unquote(url[len("stanza:moderate:"):])
        if not ref or not self.is_muc:
            return
        dialog = _ModerateDialog(self)
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        self.message_moderate_sent.emit(self.jid, ref, dialog.reason())

    def _find_editable(self, ref: str):
        """Locate a message editable via *ref* (must be our own message)."""
        if not ref:
            return None
        for entry in self._newest_first():
            if (str(entry.get("message_id") or "") == ref
                    or str(self._reply_target_id(entry) or "") == ref):
                if self._is_mine(entry):
                    return entry
        return None

    def _is_mine(self, entry: dict) -> bool:
        if entry.get("direction") == "outgoing":
            return True
        return bool(self.is_muc and self._self_nick
                    and self._same_nick(entry.get("sender", ""),
                                        self._self_nick))

    def _can_moderate_entry(self, entry: dict) -> bool:
        """True when a XEP-0425 moderation action may be offered for *entry*.

        Only incoming MUC messages that carry a server-assigned stanza id are
        moderatable, and only while moderation is enabled for this room.
        """
        if not self.is_muc or not self._moderation_enabled:
            return False
        if self._is_mine(entry):
            return False
        if entry.get("retracted") or entry.get("retract_marker"):
            return False
        return bool(entry.get("message_id") or self._reply_target_id(entry))

    def _edit_last_sent(self) -> bool:
        """Edit the newest message we sent (Ctrl+Up)."""
        for entry in self._newest_first():
            mine = (entry.get("direction") == "outgoing"
                    or (self.is_muc and self._self_nick
                        and entry.get("sender") == self._self_nick))
            ref = str(entry.get("message_id") or "") or self._reply_target_id(entry)
            if mine and ref:
                self._begin_edit(entry)
                return True
        return False

    def _begin_edit(self, entry: dict) -> None:
        ref = str(entry.get("message_id") or "") or self._reply_target_id(entry)
        if not ref:
            return
        self._cancel_reply()
        self._editing_id = ref
        self._editing_previous = self._input.toPlainText()
        body = entry.get("body", "") or ""
        if entry.get("reply_id"):
            body = self._split_reply_quote(body)[0]
        self._input.setPlainText(body)
        cursor = self._input.textCursor()
        cursor.movePosition(QtGui.QTextCursor.MoveOperation.End)
        self._input.setTextCursor(cursor)
        self._edit_label.setText(tr("edit_in_progress"))
        self._edit_ctx.setVisible(True)
        self._input.setFocus()

    def _cancel_edit(self):
        self._input.setPlainText(self._editing_previous)
        self._clear_edit_state()
        self._input.setFocus()

    def _clear_edit_state(self):
        self._editing_id = ""
        self._editing_previous = ""
        self._edit_ctx.setVisible(False)

    def edit_message_by_ref(self, ref_id: str, new_body: str,
                            markup: dict | None = None) -> bool:
        """Replace the body of *ref_id*'s message and mark it edited."""
        for entry in list(self._messages) + list(self._history):
            if (str(entry.get("message_id") or "") == ref_id
                    or str(self._reply_target_id(entry) or "") == ref_id
                    or str(entry.get("stanza_id") or "") == ref_id
                    or str(entry.get("archive_id") or "") == ref_id):
                entry["body"] = new_body
                entry["markup"] = markup
                entry["edited"] = True
                dom_ref = entry.get("message_id") or self._reply_target_id(entry) \
                    or ref_id
                updater = getattr(self._view, "update_message", None)
                if callable(updater):
                    updater(dom_ref, self._entry_view_kwargs(entry))
                else:
                    html = self._view.render_message_html(
                        **self._entry_view_kwargs(entry))
                    self._view.replace_message_ref(dom_ref, html)
                self.geo_message_corrected.emit(
                    self.jid, str(ref_id or ""), new_body)
                return True
        return False

    @staticmethod
    def _sender_matches(entry: dict, from_sender: str) -> bool:
        """True when *from_sender* is the author of *entry* (XEP-0424 rule)."""
        if not from_sender:
            return True
        sender = str(entry.get("sender") or "")
        if sender and from_sender.split("/")[-1] == sender:
            return True
        target_bare = from_sender.split("/")[0]
        for value in (str(entry.get("reply_author") or ""),
                      str(entry.get("sender_jid") or ""),
                      sender):
            if not value:
                continue
            if value == from_sender or value.split("/")[0] == target_bare:
                return True
        return False

    def set_reactions(self, ref_id: str, reactions: list[dict]) -> bool:
        """Apply XEP-0444 reactions to the message *ref_id* (in place)."""
        if not ref_id:
            return False
        entry = self._find_message(ref_id)
        if entry is not None:
            entry["reactions"] = reactions
            try:
                chips = self.compute_reactions(entry)
                updater = getattr(self._view, "update_reactions_data", None)
                if callable(updater):
                    updater(ref_id, chips)
                else:
                    from stanza_im.ui.chat_themes import _render_reactions_chips
                    self._view.update_reactions(
                        ref_id, _render_reactions_chips(chips))
                logger.debug("REACT[update] jid=%s ref=%s", self.jid, ref_id)
            except Exception:
                logger.debug("Could not update reactions", exc_info=True)
            return True
        return False

    def retract_message_by_ref(self, ref_id: str, marker: bool = False,
                               from_sender: str = "", moderator: str = "",
                               reason: str = "") -> bool:
        """Apply (or flag) a XEP-0424 retraction on the message *ref_id*.

        With *marker* the message body is kept and only the "✕" marker is
        shown (incoming deletions are disabled); otherwise the body is cleared
        and the message becomes a tombstone.  *from_sender* guards against a
        retraction that did not come from the original author.  *moderator*
        and *reason* carry the XEP-0425 moderation details when present.
        """
        if not ref_id:
            return False
        for entry in list(self._messages) + list(self._history):
            if not (str(entry.get("message_id") or "") == ref_id
                    or str(self._reply_target_id(entry) or "") == ref_id):
                continue
            if from_sender and (self._is_mine(entry)
                                or not self._sender_matches(entry, from_sender)):
                return False
            entry["retract_reason"] = reason
            entry["retract_by"] = moderator
            if marker:
                entry["retract_marker"] = True
            else:
                entry["retracted"] = True
                entry["retract_marker"] = False
                entry["body"] = ""
            dom_ref = entry.get("message_id") or self._reply_target_id(entry) \
                or ref_id
            try:
                updater = getattr(self._view, "update_message", None)
                if callable(updater):
                    updater(dom_ref, self._entry_view_kwargs(entry))
                else:
                    html = self._view.render_message_html(
                        **self._entry_view_kwargs(entry))
                    self._view.replace_message_ref(dom_ref, html)
            except Exception:
                logger.debug("Could not re-render retracted message",
                             exc_info=True)
            return True
        return False

    # ── Message rendering ─────────────────────────────────────────

    def add_message(self, sender: str, body: str, timestamp: str,
                    direction: str = "incoming", is_next: bool = False,
                    sender_jid: str = "", archive_id: str = "",
                    message_id: str = "", unstyled: bool = False,
                    reply_able_id: str = "", reply_author: str = "",
                    reply_to: str = "", reply_id: str = "",
                    edited: bool = False, media: dict | None = None,
                    encrypted: bool = False, markup: dict | None = None,
                    stanza_id: str = "",
                    quick_response: dict | None = None):
        if not isinstance(timestamp, str):
            timestamp = (timestamp.strftime("%H:%M:%S")
                         if hasattr(timestamp, "strftime")
                         else str(timestamp or ""))
        if not self._last_sender and sender in ("Me", self.display_name,
                                                self.jid.split("@")[0]):
            self._last_sender = sender
        if sender == self._last_sender and direction == "incoming":
            is_next = True
        timestamp = timestamp or time.strftime("%H:%M:%S")
        entry = {"sender": sender or "Me", "body": body or "",
                  "timestamp": timestamp, "direction": direction,
                  "is_next": is_next, "sender_jid": sender_jid,
                  "archive_id": archive_id,
                  "message_id": (message_id or reply_able_id
                              or (uuid.uuid4().hex if direction == "outgoing" else "")),
                  "delivered": False, "unstyled": unstyled,
                  "stanza_id": stanza_id,
                  "origin_id": reply_able_id, "reply_author": reply_author,
                  "reply_to": reply_to, "reply_id": reply_id,
                  "edited": edited, "media": media,
                  "encrypted": bool(encrypted), "markup": markup,
                  "quick_response": quick_response}
        self._messages.append(entry)
        if len(self._messages) > _MESSAGES_MAX:
            del self._messages[:len(self._messages) - _MESSAGES_MAX]
        self._bump_order()
        self._quick_response_refs = self._compute_quick_response_refs()
        ordered = self._ordered_entries()
        key = self._entry_key(entry)
        position = next((i for i, item in enumerate(ordered)
                         if self._entry_key(item) == key), None)
        if position is not None and position < len(ordered) - 1:
            # A late MAM/replay/live row is older than the rendered tail.
            # Re-render the sorted window instead of appending it at the end.
            logger.debug("ORDER[late] jid=%s ref=%s position=%d/%d",
                         self.jid, self._reply_target_id(entry), position,
                         len(ordered))
            self._render_all("late-message")
        else:
            self._render_entry(entry)
            self._mark_rendered([entry])
        self._sync_quick_response_buttons()
        mine = self._is_mine(entry)
        if direction == "incoming" and not mine:
            if self._unread_boundary and not self._bottom_user_requested:
                # The user is still inside the restored unread block.  A
                # live message must not switch the tab to bottom-follow just
                # because an anchor scroll temporarily reports "not at
                # bottom" (or is suspended).
                self._anchor_bottom = False
            elif self._view.is_scrolled_up():
                self._view.note_new_message(self._reply_target_id(entry))
                self._anchor_bottom = False
            else:
                self._anchor_bottom = True
        else:
            self._anchor_bottom = True
            if mine:
                self._view.scroll_to_bottom()
        if direction == "incoming" or sender == "Me":
            self._last_sender = sender
        self._maybe_unblock_after_clear()

    @staticmethod
    def _status_timestamp(timestamp: str) -> str:
        """Normalize a non-empty status-line time to local chat time."""
        value = str(timestamp or "").strip()
        if not value:
            return ""
        from stanza_im.include.utils import ts_to_time
        return ts_to_time(value)

    @staticmethod
    def _timestamp_sort_value(value) -> float:
        """Approximate a display/ISO timestamp as seconds for ordering."""
        text = str(value or "").strip()
        if not text:
            return 0.0
        import datetime as _dt
        try:
            if len(text) >= 19 and text[10] == "T":
                parsed = _dt.datetime.fromisoformat(
                    text.replace("Z", "+00:00"))
                return parsed.timestamp()
            for fmt in ("%Y-%m-%d %H:%M:%S", "%H:%M:%S", "%H:%M"):
                try:
                    parsed = _dt.datetime.strptime(text, fmt)
                except ValueError:
                    continue
                if fmt != "%Y-%m-%d %H:%M:%S":
                    now = _dt.datetime.now()
                    parsed = parsed.replace(
                        year=now.year, month=now.month, day=now.day)
                return parsed.timestamp()
        except (ValueError, OSError, OverflowError):
            pass
        return 0.0

    def _status_sort_key(self, timestamp) -> float:
        text = str(timestamp or "").strip()
        if not text:
            return float("inf")
        value = self._timestamp_sort_value(text)
        return value if value else time.time()

    def _status_order_keys(self) -> list[tuple[float, int]]:
        """Return one sortable key per status line, rebuilding on mismatch."""
        lines = self._status_lines
        keys = self.__dict__.setdefault("_status_keys", [])
        if len(keys) != len(lines):
            keys = [(self._status_sort_key(line[1]), index)
                    for index, line in enumerate(lines)]
            self._status_keys = list(keys)
        return list(keys)

    def _append_status_record(self, text: str, timestamp: str,
                              raw_timestamp=None) -> None:
        raw = timestamp if raw_timestamp is None else raw_timestamp
        keys = self._status_order_keys()
        self._status_lines.append((text, timestamp))
        key = (self._status_sort_key(raw), int(self._status_seq))
        self.__dict__["_status_seq"] = int(self._status_seq) + 1
        keys.append(key)
        self._status_keys = keys
        if len(self._status_lines) > _STATUS_MAX:
            excess = len(self._status_lines) - _STATUS_MAX
            del self._status_lines[:excess]
            if len(keys) >= excess:
                del keys[:excess]

    def add_status(self, text: str, timestamp: str):
        raw_timestamp = timestamp
        timestamp = self._status_timestamp(timestamp)
        self._append_status_record(text, timestamp, raw_timestamp)
        self._view.add_status(text, timestamp)

    @staticmethod
    def _status_stream_item(text: str, timestamp: str) -> dict:
        return {"_stanza_status": True, "text": text,
                "timestamp": timestamp}

    @staticmethod
    def _is_status_stream_item(item) -> bool:
        return isinstance(item, dict) and bool(item.get("_stanza_status"))

    def _history_load_marker(self) -> str:
        return (f'<a class="stanza-load" href="stanza:load:" '
                f'style="color:#1a73e8;text-decoration:underline;">'
                f'{tr("history_load_from_server")}</a>')

    def _render_stream(self, entries: list[dict]) -> list[dict]:
        """Merge messages and status lines in chronological order.

        Entries are already sorted oldest-first.  Status lines keep their
        captured add-time keys (or fall back to their display time), so a
        tab resume/theme re-render puts each status back beside the messages
        it followed rather than appending every status at the bottom.
        """
        stream: list[dict] = []
        if self._cleared:
            stream.append(self._status_stream_item(
                self._history_load_marker(), ""))
        keys = self._status_order_keys()
        statuses = []
        for index, (text, timestamp) in enumerate(self._status_lines):
            key = keys[index] if index < len(keys) else (float("inf"), index)
            statuses.append((key[0], key[1], index, text, timestamp))
        statuses.sort(key=lambda item: (item[0], item[1], item[2]))
        cursor = 0
        for entry in entries:
            entry_key = self._timestamp_sort_value(
                entry.get("timestamp", "") if isinstance(entry, dict) else "")
            while (cursor < len(statuses)
                   and statuses[cursor][0] <= entry_key):
                _epoch, _seq, _index, text, timestamp = statuses[cursor]
                stream.append(self._status_stream_item(text, timestamp))
                cursor += 1
            stream.append(entry)
        while cursor < len(statuses):
            _epoch, _seq, _index, text, timestamp = statuses[cursor]
            stream.append(self._status_stream_item(text, timestamp))
            cursor += 1
        return stream

    def _qml_entry_builder(self, item: dict) -> dict:
        if self._is_status_stream_item(item):
            text = str(item.get("text") or "")
            timestamp = str(item.get("timestamp") or "")
            return {"kind": "status", "body": text, "bodyHtml": text,
                    "time": timestamp, "rawTime": timestamp}
        return self._entry_view_kwargs(item, False)

    def contains_media_url(self, url: str) -> bool:
        """Whether a loaded message references the media *url*."""
        if not url:
            return False
        from stanza_im.include.media import media_candidate_urls
        for entry in list(self._history) + list(self._messages):
            media = entry.get("media")
            if media and url in media_candidate_urls(media):
                return True
            if url in str(entry.get("body") or ""):
                return True
        return False

    def media_for_url(self, url: str) -> dict | None:
        """The stored XEP-0385 media dict referencing *url* (or ``None``)."""
        if not url:
            return None
        from stanza_im.include.media import media_candidate_urls
        service = getattr(self.__dict__.get("_theme"), "_media", None)
        resolve = getattr(service, "resolved_url", None)
        for entry in list(self._messages) + list(self._history):
            media = entry.get("media")
            if media and url in media_candidate_urls(media):
                out = dict(media)
                if callable(resolve):
                    try:
                        resolved = resolve(str(media.get("url") or ""))
                    except Exception:  # noqa: BLE001
                        resolved = ""
                    if resolved:
                        out["resolved_url"] = resolved
                return out
        return None

    def show_voice_prompt(self) -> None:
        """Prompt (once per 10 s) to ask for voice when a send was rejected."""
        from stanza_im.include.utils import escape_html
        now = time.monotonic()
        if now - getattr(self, "_voice_prompt_at", 0.0) < 10.0:
            return
        self._voice_prompt_at = now
        link = (f'<a href="stanza:voice">{escape_html(tr("muc_voice_ask_link"))}'
                f'</a>')
        html = tr("muc_voice_required", link=link)
        stamp = time.strftime("%H:%M:%S")
        self._append_status_record(html, stamp)
        self._view.add_status(html, stamp)

    def set_history_status(self, text: str):
        """Replace the transient server-history status without moving scroll."""
        fetching = tr("history_server_fetching")
        keys = self._status_order_keys()
        kept = [(line, key) for line, key in zip(self._status_lines, keys)
                if line[0] != fetching]
        self._status_lines = [line for line, _key in kept]
        self._status_keys = [key for _line, key in kept]
        if text:
            self._append_status_record(text, time.strftime("%H:%M:%S"))

    def _display_sender_name(self, sender: str) -> str:
        """The name to show for a stored sender.

        Live 1:1 messages are stored with the roster name, while MAM/older
        rows carry the bare JID.  Rendering must not expose that difference.
        MUC nicks (which may contain ``@``) are data, not addresses, so they
        are never rewritten.
        """
        sender = str(sender or "")
        if self.is_muc or not sender or "@" not in sender:
            return sender
        return self.display_name or sender.split("@", 1)[0]

    def _display_sender(self, entry: dict) -> str:
        if entry.get("direction", "incoming") == "outgoing":
            return str(entry.get("sender") or "Me")
        return self._display_sender_name(str(entry.get("sender") or ""))

    def _media_with_fallbacks(self, entry: dict, body: str | None = None):
        """Return media metadata with same-file alternate OOB/body URLs.

        Some transports publish a broken SIMS source URL but put the working
        URL in the body/OOB.  Other distinct body image URLs are not fallbacks
        (they are separate gallery items).  The alternates are registered with
        the preview service so previews/viewer can retry them after a 404.
        """
        media = entry.get("media")
        if not isinstance(media, dict) or not media.get("url"):
            return media
        media = dict(media)
        primary = str(media.get("url") or "")
        body_text = str(entry.get("body") or "" if body is None else body)
        fallbacks = [str(url) for url in (media.get("fallback_urls") or [])
                     if str(url) and str(url) != primary]
        from stanza_im.include.media import media_fallback_urls, media_kind
        from stanza_im.include.utils import extract_urls
        for url in extract_urls(body_text):
            url = str(url or "")
            if (url and url != primary and url not in fallbacks
                    and media_kind(url, media.get("media_type") or None)):
                fallbacks.append(url)
        filtered = media_fallback_urls(
            {"url": primary, "fallback_urls": fallbacks,
             "resolved_url": media.get("resolved_url", "")}, body_text)
        if filtered:
            media["fallback_urls"] = filtered
        else:
            media.pop("fallback_urls", None)
        service = getattr(self.__dict__.get("_theme"), "_media", None)
        register = getattr(service, "register_media", None)
        if callable(register):
            register(media)
        resolve = getattr(service, "resolved_url", None)
        if callable(resolve):
            try:
                resolved = resolve(primary)
            except Exception:  # noqa: BLE001
                resolved = ""
            if resolved:
                media["resolved_url"] = resolved
        return media

    def _media_items_for(self, body: str,
                         media: dict | None) -> list[dict]:
        from stanza_im.include.media import media_items_for_body
        try:
            return media_items_for_body(body, media)
        except Exception:  # noqa: BLE001 - media layout is best effort
            return []

    def _entry_view_kwargs(self, entry: dict,
                            unread_marker: bool = False) -> dict:
        body, fb_quote, markup = self._reply_view_body(entry)
        media = self._media_with_fallbacks(entry, body)
        media_items = self._media_items_for(body, media)
        reply_quote = None
        if entry.get("reply_id"):
            ref_sender, ref_body, ref_target = self._reply_reference(entry)
            reply_quote = (
                self._display_sender_name(
                    ref_sender or entry.get("reply_author") or ""),
                ref_body or fb_quote, ref_target)
        from stanza_im.include.utils import ts_to_time
        return {
            "sender": self._display_sender(entry),
            "body": body,
            "timestamp": ts_to_time(entry.get("timestamp", "")),
            "direction": entry.get("direction", "incoming"),
            "is_next": entry.get("is_next", False),
            "message_id": entry.get("message_id", ""),
            "stanza_id": (entry.get("stanza_id")
                          or entry.get("archive_id", "")),
            "unstyled": entry.get("unstyled", False),
            "raw_timestamp": entry.get("timestamp", ""),
            "reply_able_id": self._reply_target_id(entry),
            "reply_author": entry.get("reply_author", ""),
            "reply_quote": reply_quote,
            "user_icon_path": self._user_icon(
                entry.get("direction", "incoming"),
                entry.get("sender_jid", ""),
                entry.get("sender", "")),
            "outgoing": self._is_mine(entry),
            "edited": bool(entry.get("edited")),
            "retracted": bool(entry.get("retracted")),
            "retract_marker": bool(entry.get("retract_marker")),
            "retract_reason": entry.get("retract_reason", ""),
            "retract_by": entry.get("retract_by", ""),
            "moderatable": self._can_moderate_entry(entry),
            "sender_color": self._sender_color(entry),
            "hats": self._user_hats(entry),
            "reactions": self.compute_reactions(entry),
            "unread_marker": unread_marker,
            "media": media,
            "media_items": media_items,
            "encrypted": bool(entry.get("encrypted")),
            "markup": markup,
            "quick_response": entry.get("quick_response"),
            "quick_response_active": (
                self._quick_response_ref(entry)
                in self._quick_response_refs),
            "quick_response_ref": self._quick_response_ref(entry),
            "read_title": self._read_title_for_entry(entry),
            "delivered": self._delivered_for_entry(entry),
        }

    def compute_reactions(self, entry: dict) -> list[dict]:
        """Aggregate stored XEP-0444 reactions into render-ready chips."""
        stored = entry.get("reactions") or []
        counts: dict[str, int] = {}
        reactors: dict[str, list[str]] = {}
        mine: set[str] = set()
        my_keys = self._my_reaction_keys()
        from stanza_im.include.utils import ts_to_time
        for item in stored:
            emojis = [str(e) for e in (item.get("emojis") or []) if str(e)]
            who = str(item.get("by") or "")
            at = ts_to_time(str(item.get("at") or "")) \
                if item.get("at") else ""
            key = item.get("occupant_id") or who
            label = who or str(item.get("occupant_id") or "")
            for emoji in emojis:
                counts[emoji] = counts.get(emoji, 0) + 1
                reactors.setdefault(emoji, []).append(
                    f"{label} — {at}" if at else label)
                if key and key in my_keys:
                    mine.add(emoji)
        chips = []
        for emoji, count in counts.items():
            times = [r for r in reactors.get(emoji, []) if r]
            chips.append({
                "emoji": emoji,
                "count": count,
                "mine": emoji in mine,
                "title": tr("reaction_tooltip") + "\n" + "\n".join(times),
            })
        chips.sort(key=lambda c: (-c["count"], c["emoji"]))
        if stored:
            logger.debug("REACT[chips] keys=%r stored=%r mine=%r",
                         sorted(my_keys), stored, sorted(mine))
        return chips

    def _my_reaction_keys(self) -> set[str]:
        """Keys identifying our own reactions (occupant-id and/or nick)."""
        keys: set[str] = set()
        if self.is_muc:
            me = self._self_nick or ""
            if me:
                keys.add(me)
            occ = self._muc_self_occupant_id()
            if occ:
                keys.add(occ)
        else:
            keys.add("Me")
        return keys

    def _muc_self_occupant_id(self) -> str:
        me = self._self_nick or ""
        if not me:
            return ""
        for user in self._users:
            if self._same_nick(user.get("nick", ""), me):
                return str(user.get("occupant_id") or "")
        return ""

    def _render_entry(self, entry: dict):
        return self._view.add_message(
            **self._entry_view_kwargs(entry, self._take_unread_marker(entry)))

    def _user_icon(self, direction: str, sender_jid: str = "",
                   sender: str = "") -> str:
        """Return a PNG data-URI for the sender avatar (rounded as configured)."""
        if not self._show_avatars:
            return ""
        key = (direction, sender_jid, sender)
        cache = self.__dict__.setdefault("_icon_uri_cache", {})
        cached = cache.get(key)
        if cached is not None:
            return cached
        result = self._resolve_user_icon(direction, sender_jid, sender)
        cache[key] = result
        return result

    def _clear_icon_cache(self) -> None:
        self.__dict__.setdefault("_icon_uri_cache", {}).clear()

    def _resolve_user_icon(self, direction: str, sender_jid: str = "",
                           sender: str = "") -> str:
        if direction == "outgoing":
            if self._own_avatar:
                return self._rounded_avatar_uri(self._own_avatar)
            if self._own_jid:
                return self._rounded_avatar_uri(
                    avatar_data_uri(self._own_jid) or default_avatar_uri())
            return self._rounded_avatar_uri(default_avatar_uri())
        if self._peer_avatar:
            return self._rounded_avatar_uri(self._peer_avatar)
        if self.is_muc:
            participant = None
            if sender:
                participant = next(
                    (user for user in self._users
                     if self._same_nick(user.get("nick", ""), sender)), None)
            if participant:
                # The sidebar paints this very file, so prefer it over a JID
                # lookup (which may be stale or carry a real-JID key).
                direct_uri = avatar_file_data_uri(
                    participant.get("avatar_path", ""))
                if direct_uri:
                    return self._rounded_avatar_uri(direct_uri)
                if not sender_jid:
                    sender_jid = (participant.get("avatar_jid", "")
                                  or participant.get("real_jid", ""))
                    if sender_jid and logger.isEnabledFor(logging.DEBUG):
                        logger.debug(
                            "Resolved historical avatar: room=%s nick=%s jid=%s",
                            self.jid, sender, sender_jid)
            return self._rounded_avatar_uri(
                avatar_data_uri(sender_jid) or default_avatar_uri())
        return self._rounded_avatar_uri(
            avatar_data_uri(sender_jid or self.jid) or default_avatar_uri())

    _ROUND_CACHE_MAX = 64

    def _rounded_avatar_uri(self, uri: str) -> str:
        """Clip a PNG data-URI avatar by ``appearance.avatar_radius``.

        The chat renders raw PNG data URIs, so the rounding cannot come from
        CSS (the QTextBrowser fallback has none); the clipped variant is cached
        by ``(uri, radius)``.
        """
        if not uri or self._avatar_radius <= 0:
            return uri
        key = (uri, self._avatar_radius)
        cached = self._rounded_avatar_cache.get(key)
        if cached is not None:
            return cached
        try:
            import base64
            from stanza_im.include.avatars import rounded_avatar
            payload = uri.split(",", 1)[1] if "," in uri else ""
            pix = QtGui.QPixmap()
            # Avatars are not always PNG (vCards may carry JPEG/GIF/WebP); let
            # Qt detect the format, then re-encode the clipped variant as PNG.
            if not pix.loadFromData(base64.b64decode(payload)):
                # A corrupt cached avatar must never be handed to QML again:
                # every message would retry the same libpng failure.
                fallback = default_avatar_uri()
                self._rounded_avatar_cache[key] = fallback
                return fallback
            rounded = rounded_avatar(pix, 64, self._avatar_radius)
            buffer = QtCore.QBuffer()
            buffer.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
            rounded.save(buffer, "PNG")
            result = ("data:image/png;base64,"
                      + base64.b64encode(bytes(buffer.data())).decode("ascii"))
        except Exception:  # noqa: BLE001 - never hand a broken URI to QML
            fallback = default_avatar_uri()
            self._rounded_avatar_cache[key] = fallback
            return fallback
        if len(self._rounded_avatar_cache) >= self._ROUND_CACHE_MAX:
            self._rounded_avatar_cache.pop(
                next(iter(self._rounded_avatar_cache)))
        self._rounded_avatar_cache[key] = result
        return result

    @staticmethod
    def _same_nick(left: str, right: str) -> bool:
        import re
        import unicodedata
        normalize = lambda value: re.sub(
            r"\s+", " ", unicodedata.normalize("NFKC", value or "")
        ).strip().casefold()
        return normalize(left) == normalize(right)

    def _restore_after_document_lost(self):
        """The WebEngine document was wiped (blocked load); rebuild it from
        the local window instead of leaving a blank chat."""
        self._preserve_fraction = None
        self._anchor_bottom = True
        self._render_all("document-lost")

    def _render_after_resume(self) -> None:
        pending = bool(self.__dict__.get("_pending_jump")
                        or self.__dict__.get("_pending_bottom", False))
        # An unread tab keeps its divider boundary; reopening it must resume
        # at that point rather than at the newest message.  The boundary is
        # the anchor when no explicit restore request is already pending.
        if (self._unread_boundary
                and not self.__dict__.get("_divider_dismissed", False)):
            if not self._restore_anchor:
                self._restore_anchor = dict(self._unread_boundary)
            if not pending:
                # A tab suspended while sitting at the bottom keeps these
                # flags from the previous session.  An unread boundary must
                # win over them or the anchor restore is skipped and the tab
                # opens at the newest message, clearing the unread block.
                if self._anchor_bottom or self._bottom_user_requested:
                    logger.debug(
                        "RENDER[resume-anchor] jid=%s reset stale bottom flags",
                        self.jid)
                self._anchor_bottom = False
                self._bottom_user_requested = False
        if not self._unread_boundary and not self._restore_anchor and not pending:
            if self._user_scrolled_up:
                # The user left this tab reading older history: keep that
                # position instead of following the newest message.
                if self._anchor_bottom or self._bottom_user_requested:
                    logger.debug(
                        "RENDER[resume-reading] jid=%s preserve scrolled-up",
                        self.jid)
                self._anchor_bottom = False
                self._bottom_user_requested = False
            else:
                # Reopening a read conversation must land at the newest
                # message; a stale suspended fraction used to leave it around
                # the middle.
                self._preserve_fraction = 1.0
                self._anchor_bottom = True
        self._render_all("resume")
        if pending:
            QtCore.QTimer.singleShot(0, self._apply_pending_navigation)
        elif self._restore_anchor:
            self._schedule_anchor_restore()
        if self._tail_refresh_on_resume:
            self._tail_refresh_on_resume = False
            force = bool(self.__dict__.pop("_tail_refresh_force", False))
            self._start_task(self.refresh_tail_if_newer(force=force))

    def _render_all(self, reason: str = "unspecified") -> list[dict]:
        """Clear the view and re-render everything, restoring scroll.

        Returns the ordered, de-duplicated window that was drawn, so callers
        that seed the jump button (:meth:`_seed_unseen`) measure the very same
        set the separator was placed in.
        """
        render_id = int(self.__dict__.get("_render_seq", 0)) + 1
        self.__dict__["_render_seq"] = render_id
        render_start = time.monotonic()
        self._clear_icon_cache()
        if logger.isEnabledFor(logging.DEBUG):
            stack = traceback.extract_stack(limit=6)[:-1]
            chain = " <- ".join(
                f"{os.path.basename(frame.filename)}:{frame.lineno}"
                f":{frame.name}" for frame in reversed(stack))
            logger.debug(
                "RENDER[caller] id=%d reason=%s jid=%s stack=%s",
                render_id, reason, self.jid, chain)
            logger.debug(
                "RENDER[start] id=%d reason=%s jid=%s history=%d messages=%d "
                "boundary=%s restore=%s anchor_bottom=%s user=%s "
                "suspended=%s", render_id, reason, self.jid,
                len(self._history), len(self._messages),
                bool(self._unread_boundary), bool(self._restore_anchor),
                bool(self._anchor_bottom), bool(self._bottom_user_requested),
                bool(getattr(self._view, "_scroll_suspended", False)))
        timer = self.__dict__.get("_resume_render_timer")
        if timer is not None:
            timer.stop()
        bulk_qml = (bool(getattr(self._view, "is_qml", False))
                    and callable(getattr(self._view, "replace_messages", None)))
        qml_keep_ref = ""
        qml_keep_offset = 0.0
        if bulk_qml:
            qml_keep_ref = str(self.__dict__.get("_suspended_ref") or "")
            qml_keep_offset = float(
                self.__dict__.get("_suspended_offset") or 0.0)
            if not qml_keep_ref:
                anchor = getattr(self._view, "scroll_anchor", None)
                if callable(anchor):
                    try:
                        qml_keep_ref, qml_keep_offset = anchor()
                    except (AttributeError, RuntimeError, TypeError,
                            ValueError):
                        qml_keep_ref, qml_keep_offset = "", 0.0
                if not qml_keep_ref:
                    refs = self._view.visible_refs()
                    qml_keep_ref = refs[0] if refs else ""
                    qml_keep_offset = 0.0
        self._suspended_ref = ""
        self._suspended_offset = 0.0
        keep = self._preserve_fraction if self._preserve_fraction is not None \
            else self._view.scroll_fraction()
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "RENDER[state] id=%d reason=%s keep=%.4f preserve=%r "
                "visible=%r", render_id, reason, float(keep or 0.0),
                self._preserve_fraction, self._view.visible_refs()[:2])
        prepare_replace = getattr(self._view, "prepare_replace", None)
        if bulk_qml and callable(prepare_replace):
            prepare_replace()
        else:
            self._view.clear()
        self._divider_visible = False
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("RENDER[clear] id=%d elapsed_ms=%.1f",
                         render_id, (time.monotonic() - render_start) * 1000)
        if not self._unread_boundary:
            release = getattr(self._view, "release_bottom_lock", None)
            if callable(release):
                release()
        # An unread window is rendered before the read-anchor scroll is
        # queued.  Do not preserve the previous bottom fraction: every chunk
        # would otherwise scroll to the end and the anchor restore could lose
        # the race, marking the whole block read.
        if self._unread_boundary and self._restore_anchor:
            prepare = getattr(self._view, "prepare_anchor_restore", None)
            if callable(prepare):
                prepare()
            else:
                self._view.suspend_scroll_reports()
        bulk_messages: list[dict] | None = [] if bulk_qml else None
        entries = self._ordered_entries()
        stream = self._render_stream(entries)
        if not bulk_qml:
            for entry in entries:
                self._media_with_fallbacks(entry)
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "ORDER[window] jid=%s rows=%d first=%s last=%s",
                self.jid, len(entries),
                entries[0].get("timestamp", "") if entries else "",
                entries[-1].get("timestamp", "") if entries else "")
        cached_qml = None
        if bulk_qml and self._qml_snapshot is not None:
            snapshot = self._qml_snapshot
            self._qml_snapshot = None
            try:
                if (snapshot.get("signature")
                        == self._qml_snapshot_signature(stream)):
                    cached_qml = snapshot
            except (AttributeError, TypeError, ValueError):
                cached_qml = None
        # The separator is placed by _render_entry, so let the pass above emit
        # it again from scratch (theme change, font change, restore).
        self._unread_marker_shown = False
        self._unread_armed = False
        self._unread_passed = False
        self._quick_response_refs = self._compute_quick_response_refs(entries)
        current_settings = self._render_settings_hash()
        self._prepared_html = []
        if bulk_messages is not None:
            # QML: mark the unread state in source order, then let the shared
            # scene materialize only rows entering its active window.  Old
            # loaded rows stay untouched until a scroll/jump needs them.
            # Status lines are part of the same chronological stream so a
            # resume/re-render keeps them beside the messages they followed.
            marker_index = None
            for index, item in enumerate(stream):
                if self._is_status_stream_item(item):
                    continue
                if self._take_unread_marker(item):
                    marker_index = index
            replace_start = time.monotonic()
            used_snapshot = False
            restore_snapshot = getattr(
                self._view, "restore_render_snapshot", None)
            if cached_qml is not None and callable(restore_snapshot):
                try:
                    used_snapshot = bool(restore_snapshot(
                        cached_qml, stream, self._qml_entry_builder,
                        marker_index=marker_index))
                except (AttributeError, RuntimeError, TypeError, ValueError):
                    logger.debug("RENDER[cache] restore failed jid=%s",
                                 self.jid, exc_info=True)
                    used_snapshot = False
            replace_entries = getattr(self._view, "replace_entries", None)
            if not used_snapshot and callable(replace_entries):
                replace_entries(
                    stream, self._qml_entry_builder,
                    marker_index=marker_index)
            elif not used_snapshot:
                for index, item in enumerate(stream):
                    if self._is_status_stream_item(item):
                        text = str(item.get("text") or "")
                        timestamp = str(item.get("timestamp") or "")
                        bulk_messages.append({
                            "kind": "status", "body": text,
                            "bodyHtml": text, "time": timestamp,
                            "rawTime": timestamp})
                    else:
                        bulk_messages.append(self._entry_view_kwargs(
                            item, index == marker_index))
                self._view.replace_messages(bulk_messages)
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    "RENDER[replace] id=%d reason=%s jid=%s source=%d "
                    "window=%d lazy=%s cached=%s elapsed_ms=%.1f",
                    render_id, reason, self.jid, len(entries),
                    int(getattr(self._view, "_window_rows", 0) or 0),
                    callable(replace_entries), used_snapshot,
                    (time.monotonic() - replace_start) * 1000.0)
            # QML does not use the WebEngine prepared-HTML cache.
            self._render_cache_refs = []
            self._render_cache_fragments = []
            self._render_cache_settings = current_settings
            self._set_rendered(entries)
        else:
            prepared = self.__dict__.get("_prepared_html", [])
            if (prepared and (len(prepared) != len(entries)
                              or self._prepared_settings != current_settings
                              or not getattr(self._view, "supports_prepared",
                                             False)
                              or self.__dict__.get("_delivered_refs", set())
                              or self.__dict__.get("_read_refs", set())
                              or any("stanza-unread" in item for item in prepared))):
                # Session marks are post-render state; a prepared fragment
                # would otherwise hide a delivered/read marker after a resume.
                prepared = []
            fragments: list[str] = []
            refs = [self._render_ref(entry) for entry in entries]
            marker_html = ChatThemeFactory.render_unread_marker()
            message_index = 0
            for item in stream:
                if self._is_status_stream_item(item):
                    self._view.add_status(
                        str(item.get("text") or ""),
                        str(item.get("timestamp") or ""))
                    continue
                entry = item
                index = message_index
                message_index += 1
                if prepared:
                    html_cache = prepared[index]
                    if marker_html and marker_html in html_cache:
                        html_cache = html_cache.replace(marker_html, "")
                    html = ((marker_html if self._take_unread_marker(entry)
                             else "") + html_cache)
                    self._view.add_prepared(html)
                else:
                    html = self._render_entry(entry)
                    html_cache = html or ""
                    if html_cache.startswith(marker_html):
                        html_cache = html_cache[len(marker_html):]
                fragments.append(html_cache)
            self._render_cache_refs = refs
            self._render_cache_fragments = fragments
            self._render_cache_settings = current_settings
            if fragments and all(fragments):
                QtCore.QTimer.singleShot(1500, self._save_render_cache)
            self._set_rendered(entries)
        cleanup = getattr(self._view, "ensure_single_unread_marker", None)
        if callable(cleanup) and self._unread_boundary:
            cleanup()
        self._preserve_fraction = None
        view = self._view
        anchor_restore = bool(
            self._restore_anchor
            or getattr(view, "_anchor_restore_pending", False)
            or getattr(view, "_anchor_scroll", None)
            or getattr(view, "_pending_anchor_ref", "")
            or getattr(view, "_deferred_scroll", None))
        keep_user_position = bool(
            self._user_scrolled_up and not self._restore_anchor
            and not self._unread_boundary and not anchor_restore
            and reason not in ("history-cleared", "reset-history",
                               "document-lost", "set-history",
                               "server-page"))
        if keep_user_position:
            self._anchor_bottom = False
            self._bottom_user_requested = False
        if (self._anchor_bottom and not self._restore_anchor
                and not keep_user_position
                and (not self._unread_boundary
                     or self._bottom_user_requested)):
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    "RENDER[bottom] jid=%s boundary=%s user=%s",
                    self.jid, bool(self._unread_boundary),
                    bool(self._bottom_user_requested))
            view.scroll_to_bottom()
        elif anchor_restore:
            # The scheduled anchor scroll owns the viewport; keep the
            # previous reading window until it lands.
            pass
        elif bulk_qml and qml_keep_ref:
            restore = getattr(view, "scroll_to_anchor", None)
            restored = False
            if callable(restore):
                try:
                    restored = bool(restore(qml_keep_ref, qml_keep_offset))
                except (AttributeError, RuntimeError, TypeError, ValueError):
                    restored = False
            if not restored:
                view.set_scroll_fraction(keep)
        else:
            view.set_scroll_fraction(keep)
        if self._unread_boundary and anchor_restore:
            # The separator/read anchor is in this render.  A transient
            # at-bottom position (empty page, preserved fraction, or the
            # anchor scroll still in flight) must not mark the block read.
            logger.debug("RENDER[suspend] id=%d reason=%s jid=%s anchor=True",
                         render_id, reason, self.jid)
            try:
                view.suspend_scroll_reports()
            except (AttributeError, RuntimeError):
                pass
        elif self._unread_boundary:
            # A re-render after the anchor settled must not leave the view
            # suspended forever: the counter would stop updating on scroll.
            logger.debug("RENDER[resume] id=%d reason=%s jid=%s",
                         render_id, reason, self.jid)
            QtCore.QTimer.singleShot(80, self._resume_render_scroll_reports)
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "RENDER[end] id=%d reason=%s jid=%s rows=%d elapsed_ms=%.1f",
                render_id, reason, self.jid, len(entries),
                (time.monotonic() - render_start) * 1000)
        from stanza_im.include.utils import local_today
        self._rendered_day = local_today()
        return entries

    def _resume_render_scroll_reports(self) -> None:
        """Release a render suspension that has no anchor scroll to finish."""
        if self._released:
            return
        view = self._view
        if (self._restore_anchor
                or getattr(view, "_anchor_restore_pending", False)
                or getattr(view, "_anchor_scroll", None)
                or getattr(view, "_pending_anchor_ref", "")
                or getattr(view, "_deferred_scroll", None)):
            return
        resume = getattr(view, "resume_scroll_reports", None)
        if callable(resume):
            resume()
        logger.debug("RENDER[resume-done] jid=%s", self.jid)

    def _render_ref(self, entry: dict) -> str:
        """Content-sensitive cache key for one rendered row."""
        payload = (
            self._entry_key(entry),
            entry.get("body"), entry.get("timestamp"), entry.get("sender"),
            entry.get("direction"), entry.get("is_next"),
            entry.get("unstyled"), entry.get("edited"),
            entry.get("retracted"), entry.get("retract_marker"),
            entry.get("retract_reason"), entry.get("retract_by"),
            entry.get("reply_id"), entry.get("reply_to"),
            entry.get("reply_author"), entry.get("reactions"),
            entry.get("media"), entry.get("encrypted"),
            entry.get("markup"), entry.get("quick_response"),
            entry.get("sender_jid"),
        )
        return hashlib.sha1(repr(payload).encode("utf-8")).hexdigest()

    def _render_settings_hash(self) -> str:
        """Hash every setting that changes prepared message HTML."""
        from stanza_im.include.constants import VERSION_DISPLAY
        from stanza_im.include.utils import local_today
        theme = self.__dict__.get("_theme")
        if theme is None:
            return ""
        payload = (
            VERSION_DISPLAY, local_today(), self.is_muc, self._own_jid,
            self._own_avatar, self._peer_avatar, self._avatar_radius,
            self._colored_muc_nicks, self._show_muc_hats, self._show_avatars,
            self._text_scale,
            self.__dict__.get("_moderation_enabled", False),
            getattr(theme, "_skin_dir", ""),
            getattr(theme, "_current_variant_css", ""),
            getattr(theme, "_emoticon_skin", ""),
            getattr(theme, "_unicode_smiley_replace", None),
            getattr(theme, "_message_styling", None),
            getattr(theme, "_highlight_mode", None),
            getattr(theme, "_media_mode", None),
            getattr(theme, "_media_size", None),
            getattr(theme, "_font_family", None),
            getattr(theme, "_font_size_pt", None),
            getattr(theme, "_nick_font_family", None),
            getattr(theme, "_nick_font_size_pt", None),
            getattr(theme, "_chat_bg_color", None),
            getattr(theme, "_chat_text_color", None),
            getattr(theme, "_highlight_color", None),
        )
        return hashlib.sha1(repr(payload).encode("utf-8")).hexdigest()

    def _qml_snapshot_signature(self, entries: list[dict]) -> str:
        """Hash everything that can change a prepared QML row window."""
        users = tuple(
            (
                str(user.get("nick") or ""),
                str(user.get("avatar_path") or ""),
                str(user.get("avatar_jid") or ""),
                str(user.get("real_jid") or ""),
                tuple(
                    (
                        str(hat.get("uri") or ""),
                        str(hat.get("title") or ""),
                        hat.get("hue"),
                    )
                    for hat in (user.get("hats") or [])
                    if isinstance(hat, dict)
                ),
            )
            for user in self._users
        )
        entries_payload = tuple(
            ("status", str(entry.get("text") or ""),
             str(entry.get("timestamp") or ""))
            if self._is_status_stream_item(entry) else
            (
                self._render_ref(entry),
                bool(entry.get("delivered")),
                tuple(str(item) for item in (entry.get("read_by") or [])),
                bool(entry.get("_read_seen")),
                str(entry.get("_read_chat") or ""),
            )
            for entry in entries
        )
        payload = (
            self._render_settings_hash(),
            self._qml_snapshot_rev,
            self.display_name,
            self._self_nick,
            entries_payload,
            tuple(self._status_lines),
            bool(self._cleared),
            tuple(sorted(self._delivered_refs)),
            tuple(sorted(self._read_refs)),
            tuple(sorted((str(key), tuple(str(v) for v in viewers))
                         for key, viewers in self._read_by_refs.items())),
            tuple(sorted(self._quick_response_refs)),
            tuple(sorted(self._quick_response_used_refs)),
            tuple(sorted((str(key), str(value))
                         for key, value in self._unread_boundary.items())),
            bool(self._unread_marker_shown),
            bool(self._unread_armed),
            bool(self._unread_passed),
            bool(self._unread_resolving),
            bool(self._divider_dismissed),
            users,
        )
        return hashlib.sha1(repr(payload).encode("utf-8")).hexdigest()

    def load_prepared(self, entries: list[dict]) -> list[str] | None:
        """Read a prepared HTML window from disk (call from a worker)."""
        view = self.__dict__.get("_view")
        if (not self._own_jid or not entries
                or not getattr(view, "supports_prepared", False)):
            return None
        try:
            from stanza_im.core import chat_render_cache
            return chat_render_cache.get(
                self._own_jid, self.jid, self._render_settings_hash(),
                [self._render_ref(entry) for entry in entries])
        except Exception:  # noqa: BLE001 - cache is best-effort
            return None

    def invalidate_render_cache(self) -> None:
        if not self._own_jid:
            return
        try:
            from stanza_im.core import chat_render_cache
            chat_render_cache.invalidate(self._own_jid, self.jid)
        except Exception:  # noqa: BLE001
            pass

    def _save_render_cache(self) -> None:
        refs = list(self._render_cache_refs)
        fragments = list(self._render_cache_fragments)
        if (not self._own_jid or not refs or len(refs) != len(fragments)
                or not all(fragments) or self._released):
            return
        self._start_task(self._save_render_cache_async(
            self._own_jid, self.jid, self._render_cache_settings,
            refs, fragments, self._window_size))

    async def _save_render_cache_async(self, account: str, jid: str,
                                       settings: str, refs: list[str],
                                       fragments: list[str], size: int) -> None:
        try:
            from stanza_im.core import chat_render_cache
            await asyncio.to_thread(
                chat_render_cache.put, account, jid, settings,
                refs, fragments, size)
        except Exception:  # noqa: BLE001
            logger.debug("PREP[write] failed for %s", jid, exc_info=True)

    def _bump_order(self) -> None:
        """Invalidate the chronological cache after a list mutation."""
        self._order_revision = int(self.__dict__.get("_order_revision", 0)) + 1

    def _ordered_entries(self) -> list[dict]:
        """The whole window (history + live rows) de-duplicated, oldest first.

        Scrolling asks for this list several times per poll; sorting the whole
        conversation on every visible-row update made scrolling through new
        messages noticeably slower than scrolling through already-read history.
        The cache signature covers all list mutations that can change the
        chronological order (lengths and edge keys).
        """
        history = self._history
        messages = self._messages
        first_h = self._entry_key(history[0]) if history else None
        last_h = self._entry_key(history[-1]) if history else None
        first_m = self._entry_key(messages[0]) if messages else None
        last_m = self._entry_key(messages[-1]) if messages else None
        revision = int(self.__dict__.get("_order_revision", 0))
        signature = (revision, len(history), len(messages),
                     first_h, last_h, first_m, last_m)
        cached = self.__dict__.get("_ordered_cache")
        if (cached is not None
                and self.__dict__.get("_ordered_cache_sig") == signature):
            return cached
        entries = []
        seen = set()
        for entry in history + messages:
            key = self._entry_key(entry)
            if key in seen:
                continue
            seen.add(key)
            entries.append(entry)
        entries.sort(key=lambda entry: (
            entry.get("timestamp", "") or "", entry.get("id", 0) or 0))
        self._ordered_cache = entries
        self._ordered_cache_sig = signature
        return entries

    @staticmethod
    def _entry_key(entry: dict) -> tuple:
        """Stable identity, so a live row and its stored copy de-duplicate.

        Prefers the server/own ids (which the live entry and the SQLite row
        share) over the content, so a live message and its reloaded row are the
        same entry even though their timestamps were computed separately.
        """
        # The origin id is the one stable id shared by a live local row and
        # its later MAM copy; the MAM copy also carries server stanza/archive
        # ids, while the live row often has only the origin id.  Prefer it over
        # the server ids so a resumed tab does not render both copies.
        origin = str(entry.get("origin_id") or "")
        message = str(entry.get("message_id") or "")
        if origin and (origin != message or _uuid_like(origin)):
            return ("origin", origin)
        if entry.get("stanza_id"):
            return ("stanza", entry["stanza_id"])
        if entry.get("archive_id"):
            return ("archive", entry["archive_id"])
        # A fallback origin/message id (e.g. a bot's repeated request_N) is
        # not unique across days; include the content and timestamp.
        return (entry.get("direction", "incoming"),
                entry.get("sender", ""), entry.get("body", ""),
                entry.get("timestamp", ""), origin, message)

    def _rendered_cap(self) -> int:
        """How many message nodes the view keeps in its document."""
        try:
            return max(0, int(getattr(self._view, "_MAX_DOM_MESSAGES", 0) or 0))
        except (AttributeError, TypeError, ValueError):
            return 0

    def _set_rendered(self, entries: list[dict]) -> None:
        """Replace the rendered-node registry after a full render."""
        cap = self._rendered_cap()
        if cap:
            entries = entries[-cap:]
        seen: set[tuple] = set()
        order: list[tuple] = []
        for entry in entries:
            key = self._entry_key(entry)
            if key in seen:
                continue
            seen.add(key)
            order.append(key)
        self._rendered_order = order
        self._rendered_keys = seen

    def _mark_rendered(self, entries: list[dict], prepend: bool = False) -> None:
        """Record message nodes that were just added to the document."""
        order = self.__dict__.setdefault("_rendered_order", [])
        keys = self.__dict__.setdefault("_rendered_keys", set())
        new: list[tuple] = []
        for entry in entries:
            key = self._entry_key(entry)
            if key in keys:
                continue
            keys.add(key)
            new.append(key)
        if not new:
            return
        if prepend:
            # ChatView inserts older rows at the top and never trims them.
            order[0:0] = new
            return
        order.extend(new)
        cap = self._rendered_cap()
        if cap and len(order) > cap:
            drop = order[:len(order) - cap]
            del order[:len(order) - cap]
            keys.difference_update(drop)

    def _ensure_entry_rendered(self, entry: dict) -> bool:
        """Make sure *entry* has a message node in the current document.

        ``_history`` may contain rows older than the view's DOM cap (the last
        rendered window).  A jump that trusts the Python window then asks the
        page to scroll to a node that no longer exists; the timestamp fallback
        lands somewhere else.  Prepend the missing contiguous slice between
        the target and the oldest rendered row instead of re-rendering the
        whole window.
        """
        if not entry:
            return False
        view = getattr(self, "_view", None)
        ensure = getattr(view, "ensure_ref_window", None)
        if callable(ensure):
            return bool(ensure(self._render_ref(entry)))
        key = self._entry_key(entry)
        keys = self.__dict__.setdefault("_rendered_keys", set())
        if key in keys:
            return True
        cap = self._rendered_cap()
        if not cap:
            # No per-message DOM (QTextBrowser fallback or a test stub).
            return True
        ordered = self._ordered_entries()
        index = next((i for i, item in enumerate(ordered)
                      if self._entry_key(item) == key), None)
        if index is None:
            return False
        stop = len(ordered)
        for pos in range(index + 1, len(ordered)):
            if self._entry_key(ordered[pos]) in keys:
                stop = pos
                break
        missing = ordered[index:stop]
        if not missing:
            return False
        logger.debug("JUMP[fill] jid=%s ref=%s rows=%d",
                     self.jid, self._reply_target_id(entry), len(missing))
        self._view.prepend_messages(self._view_messages(missing),
                                    keep_position=False)
        self._mark_rendered(missing, prepend=True)
        return True

    # ── History window management ─────────────────────────────────

    def _start_task(self, coro):
        """Schedule *coro* on the shared asyncio loop (best-effort)."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            try:
                loop = asyncio.get_event_loop()
            except RuntimeError:
                return None
        return loop.create_task(coro)

    @staticmethod
    def _dispose_view(view) -> None:
        try:
            view.deleteLater()
        except RuntimeError:
            pass

    def _retire_view(self, view) -> None:
        """Delete *view* after the current tab switch/render has settled."""
        if view is None or isinstance(view, _NullView):
            return
        if not getattr(view, "is_qml", False):
            # WebEngine/QTextBrowser views are safe to delete immediately and
            # must not linger past their ChatWidget (Chromium teardown is
            # sensitive to a top-level page outliving its owner).
            self._dispose_view(view)
            return
        QtCore.QTimer.singleShot(
            _VIEW_RETIRE_MS,
            lambda target=view: ChatWidget._dispose_view(target))

    def detach(self):
        """Mark the widget as torn down: pending async history pages abort."""
        self._released = True
        self._qml_snapshot = None
        self._log_memory("detach-before")
        if self._shared_qml is not None and self._view is self._shared_qml:
            self.detach_shared_view(unparent=True)
        try:
            self._typing_timer.stop()
        except RuntimeError:
            pass
        try:
            self._resume_render_timer.stop()
        except RuntimeError:
            pass
        try:
            self._tail_refresh_timer.stop()
        except RuntimeError:
            pass
        self._tail_refresh_on_resume = False
        self._tail_refresh_on_focus = False
        self._pending_link_focus = False
        app = QtWidgets.QApplication.instance()
        if app is not None:
            try:
                app.applicationStateChanged.disconnect(
                    self._on_app_state_changed)
            except (TypeError, RuntimeError):
                pass
        view = getattr(self, "_view", None)
        if view is not None and not isinstance(view, _NullView):
            try:
                view.hide()
            except (AttributeError, RuntimeError):
                pass
            try:
                view.shutdown()
            except (AttributeError, RuntimeError):
                pass
            try:
                self._chat_col.removeWidget(view)
                view.setParent(None)
            except (AttributeError, RuntimeError):
                pass
            self._retire_view(view)
        self._view = _NullView()
        # Drop the Python-side conversation copy right away so a deleted tab
        # does not keep message bodies alive until the widget is destroyed.
        self._history.clear()
        self._messages.clear()
        self._ordered_cache = None
        self._ordered_cache_sig = None
        self._status_lines.clear()
        self._status_keys.clear()
        self._users.clear()
        self._subjects.clear()
        self._jump_pending = ""
        self._pending_jump = {}
        self._pending_bottom = False
        self._jump_fallback_unread = False
        self._unread_boundary = {}
        self._unread_marker_shown = False
        self._unread_armed = False
        self._unread_passed = False
        self._unread_resolving = False
        self._divider_dismissed = False
        self._divider_visible = False
        self._log_memory("detach-after")

    def suspend(self) -> bool:
        """Free the WebEngine page of an inactive tab, keeping its state.

        The chat keeps receiving/merging messages in Python; ``resume``
        recreates the view and re-renders them from ``_history``/``_messages``.
        """
        if self._suspended or self._released:
            return False
        if self._shared_qml is not None:
            # The shared QML scene never belongs to an inactive tab; there is
            # no per-tab QQuickWidget to unload.
            return False
        self._log_memory("suspend-before")
        try:
            self._resume_render_timer.stop()
        except RuntimeError:
            pass
        try:
            if self._tail_refresh_timer.isActive():
                self._tail_refresh_timer.stop()
                self._tail_refresh_on_resume = True
        except RuntimeError:
            pass
        try:
            self._suspended_fraction = self._view.scroll_fraction()
        except (AttributeError, RuntimeError):
            self._suspended_fraction = 1.0
        try:
            self._typing_timer.stop()
        except RuntimeError:
            pass
        self._clear_muc_rows()
        view = self._view
        try:
            view.hide()
        except (AttributeError, RuntimeError):
            pass
        try:
            view.shutdown()
        except (AttributeError, RuntimeError):
            pass
        try:
            self._chat_col.removeWidget(view)
            view.setParent(None)
        except (AttributeError, RuntimeError):
            pass
        self._retire_view(view)
        self._view = _NullView()
        self._suspended = True
        self._log_memory("suspend-after")
        # Sample the real counters after the deferred view deletion has run,
        # not while the retired QQuickWidget is still alive.
        QtCore.QTimer.singleShot(350, lambda: self._log_memory(
            "suspend-deleted"))
        return True

    def resume(self) -> bool:
        """Rebuild the view after :meth:`suspend` and re-render the chat."""
        if self._shared_qml is not None:
            if self._released:
                return False
            self._suspended = False
            if (self._initial_load_done
                    and self._view is self._shared_qml):
                # The shared scene is already created; repopulate it in this
                # switch instead of showing an empty view for 80 ms.
                self._preserve_fraction = self._suspended_fraction
                self._render_after_resume()
                self._apply_typing_indicator()
            return True
        if not self._suspended or self._released:
            return False
        self._suspended = False
        view = self._create_view(self._theme)
        view.highlight_nick = self._self_nick
        self._view = view
        self._install_drop_filters(view)
        self._view.set_notes_enabled(self._notes_enabled)
        self._chat_col.insertWidget(0, view, 1)
        self._apply_typing_indicator()
        self._view.set_chat_zoom(self._text_scale)
        self._sync_muc_users()
        self._preserve_fraction = self._suspended_fraction
        # Deferred: an unread tab replaces this window with its history load in
        # the same turn (``set_history`` -> ``_render_all`` cancels the timer).
        self._resume_render_timer.start()
        self._log_memory("resume")
        return True

    @property
    def suspended(self) -> bool:
        return self._suspended

    def set_history(self, entries: list[dict], window_size: int,
                    exhausted: bool, anchor: dict | None = None,
                    seen_anchor: dict | None = None,
                    prepared: list[str] | None = None):
        """Initial window: replace history rows and re-render from bottom.

        *anchor* is the persisted read state of a conversation with unread
        messages.  The window is the ordinary tail of the conversation — the
        unseen messages are right there — and the anchor only places the
        "unread messages" separator above the first of them, which
        :meth:`set_restore_anchor` scrolls into view.  Older messages are
        reached by scrolling up (or the archive/jump menus); there is no
        forward pager.  Without an anchor the window carries no separator.
        """
        if logger.isEnabledFor(logging.DEBUG):
            stack = traceback.extract_stack(limit=5)[:-1]
            chain = " <- ".join(
                f"{os.path.basename(frame.filename)}:{frame.lineno}"
                f":{frame.name}" for frame in reversed(stack))
            logger.debug(
                "SETHISTORY[start] jid=%s rows=%d anchor=%s seen=%s "
                "restore=%s stack=%s", self.jid, len(entries or []),
                bool(anchor), bool(seen_anchor), bool(self._restore_anchor),
                chain)
        self._history = list(entries or [])
        self._ordered_cache = None
        self._ordered_cache_sig = None
        self._bump_order()
        self._prepared_html = list(prepared or [])
        self._prepared_settings = (self._render_settings_hash()
                                   if self._prepared_html else "")
        self._tail_refresh_on_focus = False
        self._initial_load_done = True
        self._user_scrolled_up = False
        self._anchor_fallback_attempted = False
        self._anchor_bottom_snap = False
        self._window_size = max(50, int(window_size))
        self._db_exhausted = bool(exhausted)
        self._server_exhausted = False
        self._hist_loading = False
        self._server_fetching = False
        self._cleared = False
        boundary = dict(seen_anchor or anchor or {})
        self._unread_boundary = boundary
        self._unread_marker_shown = False
        self._unread_armed = False
        self._unread_passed = False
        self._divider_dismissed = False
        self._seen_unread_refs = set()
        self._seen_mention_refs = set()
        # A read point older than the whole window is only reachable by paging
        # back through the archive (see ``_restore_from_anchor``), so the
        # separator waits: it would otherwise open the window instead of the
        # unread block.
        self._unread_resolving = bool(self._unread_boundary) and not \
            self._boundary_reachable(entries)
        self._anchor_bottom = not self._unread_boundary
        self._bottom_user_requested = not bool(self._unread_boundary)
        self._preserve_fraction = None
        # A never-read conversation has no anchor to scroll to; open at the
        # start of the unread block so the separator and the jump button are in
        # view instead of the oldest unread scrolling off the top.  Resolve it
        # before the render so the anchor guard suppresses chunk scrolling.
        if (not self._restore_anchor and self._unread_boundary
                and not (self._unread_boundary.get("ref")
                         or self._unread_boundary.get("ts"))):
            ordered = self._ordered_entries()
            if ordered:
                first = ordered[0]
                self._restore_anchor = {
                    "ref": self._reply_target_id(first),
                    "ts": first.get("timestamp") or ""}
        pending = bool(self.__dict__.get("_pending_jump")
                        or self.__dict__.get("_pending_bottom", False))
        if pending:
            self._cancel_anchor_restore()
        self._divider_visible = False
        entries = self._render_all("set-history")
        self._seed_unseen(entries)
        self.refresh_unread_mentions(entries)
        if pending:
            QtCore.QTimer.singleShot(0, self._apply_pending_navigation)
        elif self._restore_anchor:
            self._schedule_anchor_restore()
        try:
            anchor_visible = self.isVisible()
        except Exception:  # noqa: BLE001 - test stubs may skip QWidget init
            anchor_visible = False
        if self._unread_boundary and anchor_visible:
            # The anchor scroll is normally confirmed by the view's poll.  A
            # page that never reports its viewport (or a target the DOM cannot
            # address) must still open at the first unread message rather than
            # silently staying at the bottom.
            QtCore.QTimer.singleShot(2500, self._anchor_watchdog)
        if self.is_muc and not self._history:
            QtCore.QTimer.singleShot(0, self._on_near_top)

    def reset_history(self) -> None:
        """Drop the locally loaded conversation (a global history wipe).

        The window stays open as an empty conversation; a server archive may
        refill it later (MAM), while the local rows are gone for good.
        """
        self._history = []
        self._messages = []
        self._status_lines = []
        self._status_keys = []
        self._bump_order()
        self._pending_jump = {}
        self._pending_bottom = False
        self._unread_boundary = {}
        self._unread_marker_shown = False
        self._unread_armed = False
        self._unread_passed = False
        self._unread_resolving = False
        self._divider_dismissed = False
        self._divider_visible = False
        self._restore_anchor = {}
        self._cleared = False
        self._hist_loading = False
        self._server_fetching = False
        self._db_exhausted = True
        self._server_exhausted = False
        self._bottom_user_requested = True
        self._render_all("reset-history")
        self._view.scroll_to_bottom()

    # ── Unread separator ───────────────────────────────────────────

    def set_unread_boundary(self, anchor: dict | None) -> None:
        """Place (or clear) the boundary the "unread messages" separator marks.

        *anchor* is the persisted read state of the conversation: the last
        displayed message.  The separator is drawn right above the first
        message that came after it.  It stays in the window until the chat is
        reopened, so the block stays recognisable while the user reads it.
        """
        self._unread_boundary = dict(anchor or {})
        self._unread_marker_shown = False
        self._unread_armed = False
        self._unread_passed = False
        self._unread_resolving = False
        self._divider_dismissed = False
        self._divider_visible = False

    @property
    def unread_boundary(self) -> dict:
        """The read-anchor boundary the separator is derived from."""
        return self._unread_boundary

    def note_unread_arrival(self) -> None:
        """Arm the separator for a message arriving in a backgrounded tab.

        ``MainWindow`` calls this **before** it hands the incoming entry to
        :meth:`add_message`, so the message it renders next is the first
        unread one and carries the separator.  A fully read tab has no stored
        boundary; one is taken from the message currently on screen, so the
        arriving message is still detached from the read part.
        """
        if (self._released or self._unread_marker_shown
                or self._unread_resolving):
            return
        self._divider_dismissed = False
        if not self._unread_boundary:
            self._unread_boundary = self.read_anchor() or {"ref": "", "ts": "",
                                                           "sid": ""}
        self._unread_armed = True

    def _take_unread_marker(self, entry: dict) -> bool:
        """True when *entry* is the first one past the unread boundary.

        Entries reach this in the order they are rendered (oldest first), so the
        boundary is a cursor: the entry carrying the anchor's own reference is
        the last read one, and everything after it is unread.  When the
        boundary message itself is not on screen (it predates the window, or
        only a timestamp was stored) the order of arrival decides instead: the
        first message newer than the anchor opens the block.  A boundary we
        cannot place at all marks the first message of the window.
        """
        if (self._unread_marker_shown
                or self.__dict__.get("_divider_dismissed", False)
                or not self._unread_boundary):
            return False
        if self._unread_resolving:
            return False
        if self._unread_armed:
            # An unread message arrived while the tab was in the background:
            # it is newer than everything already on screen.
            return self._emit_unread_marker()
        if self._is_boundary_entry(entry):
            self._unread_passed = True
            return False
        if self._opens_unread_block(entry, self._unread_passed):
            return self._emit_unread_marker()
        return False

    def _opens_unread_block(self, entry: dict, passed: bool) -> bool:
        """True when *entry* is the first message past the read point.

        Side-effect free, so :meth:`_measure_unread_block` can walk the window
        with the very same rule the separator is drawn from.  *passed* tells
        that the last read message was already met while walking; without it
        the stored timestamp decides (a read point that predates the window
        makes its first message the start of the unread block).
        """
        if not self._unread_boundary:
            return False
        if self._unread_armed or passed:
            return True
        ts = str(self._unread_boundary.get("ts") or "")
        entry_ts = str(entry.get("timestamp") or "")
        return not ts or not entry_ts or entry_ts > ts

    def _unread_block_entries(self, entries) -> list[dict]:
        """The rendered messages that follow the stored read point.

        Oldest first, taken with the very rule the separator is drawn from
        (:meth:`_opens_unread_block`), so callers measuring "what is still
        unread here" cannot disagree with what the user sees below the divider.
        """
        if not self._unread_boundary:
            return []
        block: list[dict] = []
        passed = False
        for entry in entries or []:
            if self._is_boundary_entry(entry):
                passed = True
                continue
            if self._opens_unread_block(entry, passed):
                block.append(entry)
        return block

    def _measure_unread_block(self, entries) -> tuple[int, str]:
        """Size of the unread block in *entries*: ``(count, first message ref)``."""
        block = self._unread_block_entries(entries)
        if not block:
            return 0, ""
        return len(block), self._reply_target_id(block[0])

    def _first_unread_entry(self):
        """The first message of the unread block (or the window start).

        Used when a stored read anchor cannot be reached (it predates the
        loaded window and the archive could not page back to it): the chat
        must open at the start of the unread block, never at the newest
        message — the transient bottom would mark the whole block read.
        """
        block = self.unread_block()
        if block:
            return block[0]
        if self._unread_boundary:
            entries = self._ordered_entries()
            if entries:
                return entries[0]
        return None

    def _seed_unseen(self, entries) -> None:
        """Put the already-rendered unread block on the jump-to-bottom button.

        :meth:`note_new_message` counts live arrivals only, so a conversation
        opened at its read anchor would carry a bare "▼" without a number.
        Seeding happens once per initial window (and once more after the archive
        was paged back to reach the read point), never on a theme/font
        re-render — there the user may already have scrolled into the block, and
        counting it whole again would overstate what is below the viewport.
        """
        if self._released or not self._unread_boundary:
            return
        # The floating button must already show the unread block while an old
        # anchor is still being resolved/paged; the separator can arrive later.
        count, first = self._measure_unread_block(entries)
        self._view.seed_unseen(count, first)

    def _on_anchor_visible(self, _ref: str = "") -> None:
        """A restored anchor is now actually in the viewport."""
        logger.debug("ANCHOR[visible] jid=%s ref=%r", self.jid, _ref)
        self._anchor_fallback_attempted = False
        self._clear_anchor_restore()
        try:
            self.anchor_settled.emit(self.jid)
        except (AttributeError, RuntimeError):
            pass
        QtCore.QTimer.singleShot(0, self._refresh_day_if_needed)
        QtCore.QTimer.singleShot(0, self.retry_pending_near_top)

    def _on_viewport_settled(self) -> None:
        """The viewport/DOM is ready for a visible-unread reconciliation."""
        logger.debug("VIEWPORT[settled] jid=%s", self.jid)
        try:
            self.viewport_settled.emit(self.jid)
        except (AttributeError, RuntimeError):
            pass

    def _on_divider_passed(self) -> None:
        """The user scrolled the unread divider out of the window."""
        visible = bool(self.__dict__.get("_divider_visible", False))
        if self._released or not (self._unread_boundary or visible):
            return
        logger.debug("UNREAD[divider] jid=%s passed by user scroll", self.jid)
        self.dismiss_divider()

    def dismiss_divider(self) -> None:
        """Remove the divider visually while keeping the unread boundary.

        The block is not read just because its divider scrolled out of sight;
        the counter and the boundary stay until the user reaches the newest
        message or explicitly marks the chat read.  The visual marker is
        independent from the boundary: a conversation marked read keeps the
        marker on screen until it scrolls out or the view is re-rendered.
        """
        visible = bool(self.__dict__.get("_divider_visible", False))
        if self._released or not (self._unread_boundary or visible):
            return
        if self._unread_boundary:
            self._divider_dismissed = True
        self._divider_visible = False
        try:
            self._view.clear_unread_separator()
        except (AttributeError, RuntimeError):
            pass

    def mark_read(self) -> None:
        """The conversation reached its newest message — drop the boundary.

        The rendered marker is left in place (the view keeps the reading
        position instead of re-rendering) and disappears only when the user
        scrolls it out of the viewport or the view is rebuilt.
        """
        if not self._unread_boundary and not self._unread_marker_shown:
            return
        self._unread_boundary = {}
        self._unread_marker_shown = False
        self._unread_armed = False
        self._unread_passed = False
        self._unread_resolving = False
        self._divider_dismissed = False
        self._seen_unread_refs = set()
        self._seen_mention_refs = set()
        self._bottom_user_requested = True
        release = getattr(self._view, "release_bottom_lock", None)
        if callable(release):
            release()

    def at_bottom(self) -> bool:
        """True while the view shows the newest message of the conversation.

        A programmatic scroll (the read-anchor resume, a parked document
        scroll) reports the page's transient bottom position before the jump
        paints.  Treating it as "the user reached the newest message" published
        a displayed point beyond the unread block (walkbook pravda advertised
        14:12 while 31 older messages were still unread).
        """
        try:
            view = self._view
            if (getattr(view, "_scroll_suspended", False)
                    or getattr(view, "_deferred_scroll", None) is not None
                    or getattr(view, "_anchor_scroll", None)):
                return False
            return not self._view.is_scrolled_up()
        except (AttributeError, RuntimeError):
            return True

    def _emit_unread_marker(self) -> bool:
        """Consume the separator: it belongs to one message per rendering."""
        self._unread_marker_shown = True
        self._divider_visible = True
        self._unread_armed = False
        return True

    def _boundary_reachable(self, entries) -> bool:
        """True when *entries* reaches back to the stored read point.

        The read point of an unread conversation is never *newer* than the
        loaded tail, so it is either inside the window or older than it.  Only
        the first case can be placed straight away; in the second one the
        archive has to be paged back first, otherwise the separator would open
        the window instead of the unread block.
        """
        if not self._unread_boundary:
            return True
        ref = str(self._unread_boundary.get("ref") or "")
        ts = str(self._unread_boundary.get("ts") or "")
        # No stored read point at all (a conversation never read to the end):
        # everything in the window is unread, so the block starts at its first
        # message instead of waiting for an anchor the archive cannot provide.
        if not ref and not ts:
            return True
        for entry in entries or []:
            if ref and ref in self._entry_refs(entry):
                return True
            entry_ts = str(entry.get("timestamp") or "")
            if ts and entry_ts and entry_ts <= ts:
                return True
        return False

    def _is_boundary_entry(self, entry: dict) -> bool:
        """True when *entry* is the last message the user had read."""
        boundary = self._unread_boundary
        ref = str(boundary.get("ref") or "")
        if ref and ref in self._entry_refs(entry):
            return True
        ts = str(boundary.get("ts") or "")
        return bool(ts) and ts == str(entry.get("timestamp") or "")

    def _entry_refs(self, entry: dict) -> set:
        """Every identifier *entry* can be addressed by (jump/marker anchors)."""
        return {str(entry.get(key) or "") for key in
                ("stanza_id", "archive_id", "origin_id", "reply_to",
                 "reply_id", "message_id")} - {""}

    def set_seen(self, ref: str = "", ts: str = "", sid: str = "") -> None:
        ref = str(ref or "")
        ts = str(ts or "")
        sid = str(sid or "")
        if not (ref or ts or sid):
            return
        self._seen_ref = ref
        self._seen_ts = ts
        if sid:
            # ``sid`` is the XEP-0359 server id used by XEP-0490.  A 1:1
            # outgoing message has no server id of its own; keep the last real
            # one instead of replacing it with the local message id.
            self._seen_sid = sid
        try:
            import time
            self._seen_at = time.time()
        except Exception:
            self._seen_at = 0.0
        # The unread boundary is advanced only by mark_visible_unread(), from
        # the *topmost visible* unread message.  Advancing it to the bottom-most
        # visible timestamp was what marked invisible messages as seen and made
        # the badge jump 44 -> 35 on open.

    def set_read_point(self, anchor: dict | None = None) -> dict:
        """Advance the seen/read point to the newest displayed message.

        Used only when the active view is at the real bottom: the unread
        block is fully consumed and the newest row (including our own MUC
        echo or 1:1 outgoing message) becomes both the seen and read point.
        Partial reading still uses :meth:`mark_visible_unread`, which keeps
        the topmost visible unread row as its conservative boundary.
        """
        if anchor is None:
            anchor = self.read_anchor()
        if not isinstance(anchor, dict):
            return {}
        ref = str(anchor.get("ref") or "")
        ts = str(anchor.get("ts") or "")
        sid = str(anchor.get("sid") or "")
        if not (ref or ts or sid):
            return {}
        if ts and self._seen_ts and ts < self._seen_ts:
            return {}
        self.set_seen(ref, ts, sid)
        self._last_seen_ref = ref
        self._last_seen_ts = ts
        if sid:
            self._last_seen_sid = sid
        return dict(anchor)

    def note_unread_mention(self, ref_id: str) -> None:
        """Remember a message that named us, so ``@`` can jump to it.

        Called by the owner for every unread mention; the button walks the
        list, and :meth:`mark_mentions_read` clears it once the conversation
        has actually been read.
        """
        if not ref_id:
            return
        if ref_id not in self._mention_refs:
            self._mention_refs.append(ref_id)

    def refresh_unread_mentions(self, entries=None, limit: int = 50,
                                force: bool = False) -> None:
        """Rebuild the ``@`` list of a conversation opened with unread mentions.

        The owner can only hand out a live ref-id while the tab exists, so a
        mention that arrived while the tab was closed has no entry in
        :attr:`_mention_refs` even though the roster counts it — and the button
        stays invisible.  The loaded window is the source of truth here: every
        message past the stored read point that names us is unread by
        definition.  Oldest first (the button jumps to the earliest mention not
        looked at yet), capped at *limit* so a huge unread block cannot fill
        the list.
        """
        if (self._released or not self.is_muc
                or not self._self_nick):
            return
        if not force and (self._unread_resolving
                          or not self._unread_boundary):
            return
        source = self._ordered_entries() if entries is None else entries
        if self._unread_boundary:
            block = self._unread_block_entries(source)
        else:
            # The pushed mention counter can outlive the rendered boundary
            # (e.g. a partial-read update); the owner still has unseen
            # mentions, so rebuild from everything past the seen point.
            seen_ts = str(self._seen_ts or self._last_seen_ts or "")
            block = []
            for entry in source or []:
                ts = str(entry.get("timestamp") or "")
                if seen_ts and ts and ts <= seen_ts:
                    continue
                block.append(entry)
        refs = []
        for entry in block:
            if not mentions_nick(str(entry.get("body") or ""), self._self_nick):
                continue
            ref = self._reply_target_id(entry)
            if ref:
                refs.append(ref)
        for ref in refs[-limit:]:
            self.note_unread_mention(ref)
        if force:
            logger.debug(
                "MENTION[rebuild] jid=%s refs=%d block=%d boundary=%s "
                "seen=%r", self.jid, len(refs), len(block),
                bool(self._unread_boundary), self._seen_ts)

    def mark_mentions_read(self) -> None:
        """The conversation was marked read — forget the pending mentions."""
        self._mention_refs = []

    def unread_mention_count(self) -> int:
        return len(self._mention_refs)

    def _jump_to_next_mention(self) -> None:
        """Scroll to the earliest mention we have not looked at yet.

        The ref stays at the front until the view confirms it is visible: a
        failed/deferred jump must leave the next click able to retry, and a
        successful jump must advance the seen/mention state even when QML
        reports the bottom for that row.
        """
        if not self._mention_refs and self._mention_count > 0:
            # The QML button count is owned by MainWindow and can briefly
            # outlive the local target list.  Rebuild it before treating the
            # click as a no-op.
            self.refresh_unread_mentions(self._ordered_entries(), force=True)
        logger.debug(
            "MENTION[jump] jid=%s count=%d refs=%d self_nick=%r boundary=%s",
            self.jid, self._mention_count, len(self._mention_refs),
            self._self_nick, bool(self._unread_boundary))
        if not self._mention_refs:
            return
        ref = self._mention_refs[0]
        entry = self._find_message(ref)
        if entry is not None:
            self._scroll_to_entry(entry)
        else:
            # Outside the rendered window: walk the local archive towards it.
            self._jump_to_message(ref)
        visible = self._mention_visible_refs()
        if visible is None:
            # Legacy/test views without visible_refs keep the old immediate
            # walk; production views confirm the target asynchronously.
            self._mention_refs.pop(0)
            return
        if ref in visible:
            self._confirm_mention_visible(ref)
        else:
            QtCore.QTimer.singleShot(
                250, lambda target=ref: self._confirm_mention_visible(target))

    def _mention_visible_refs(self) -> set[str] | None:
        try:
            refs = self._view.visible_refs()
        except (AttributeError, RuntimeError, TypeError):
            return None
        if not isinstance(refs, (list, tuple, set)):
            return None
        return {str(ref) for ref in refs if ref}

    def _confirm_mention_visible(self, ref: str, attempt: int = 0) -> None:
        """Finish a mention jump once the target row is actually visible."""
        if self._released or not ref or ref not in self._mention_refs:
            return
        visible = self._mention_visible_refs()
        if visible is None:
            return
        if ref not in visible:
            if attempt < 2:
                QtCore.QTimer.singleShot(
                    250, lambda target=ref, n=attempt + 1:
                    self._confirm_mention_visible(target, n))
            else:
                logger.debug("MENTION[not-visible] jid=%s ref=%r",
                             self.jid, ref)
            return
        entry = self._find_message(ref)
        if entry is None:
            return
        self._mention_refs = [item for item in self._mention_refs
                              if item != ref]
        ts = str(entry.get("timestamp") or "")
        sid = str(entry.get("stanza_id") or entry.get("archive_id") or "")
        self.mark_unread_through(ts=ts, ref=ref)
        logger.debug("MENTION[visible] jid=%s ref=%r ts=%r", self.jid, ref, ts)
        # Bypass the "bottom means read" shortcut: the QML view can be at the
        # bottom without having emitted a user bottom report, and the mention
        # still has to leave the @ counter.
        self._on_last_seen(ref, ts, sid, force=True)

    # ── Reactions on our own messages ─────────────────────────────

    def set_reaction_pending(self, mapping: dict) -> bool:
        """Replace the pending-reaction map (``{ref: count}``) and refresh.

        The map is owned by ``MainWindow`` (session state); its insertion
        order is the order the messages first got a reaction, which the button
        walks on each click.  Returns ``True`` only when the map changed.
        """
        counts: dict[str, int] = {}
        for ref, count in (mapping or {}).items():
            try:
                value = int(count)
            except (TypeError, ValueError):
                value = 0
            if ref and value > 0:
                counts[str(ref)] = value
        refs = list(counts)
        if (counts == self.__dict__.get("_reaction_counts")
                and refs == self.__dict__.get("_reaction_refs")):
            return False
        self._reaction_counts = counts
        self._reaction_refs = refs
        self._update_reaction_button()
        return True

    def reaction_count(self) -> int:
        return sum(self._reaction_counts.values())

    def _update_reaction_button(self) -> None:
        try:
            self._view.set_reaction_count(self.reaction_count())
        except (AttributeError, RuntimeError):
            pass

    def _jump_to_next_reaction(self) -> None:
        """Scroll to the first message with unseen reactions, clearing it."""
        if not self._reaction_refs:
            return
        ref = self._reaction_refs.pop(0)
        count = self._reaction_counts.pop(ref, 0)
        self._update_reaction_button()
        try:
            self.reaction_seen.emit(self.jid, ref, count)
        except Exception:
            pass
        entry = self._find_message(ref)
        if entry is not None:
            self._scroll_to_entry(entry)
        else:
            # Outside the rendered window: walk the local archive towards it.
            self._jump_to_message(ref)

    def set_restore_anchor(self, anchor: dict) -> None:
        """Show the conversation from *anchor* instead of its very beginning.

        Called before the initial history window is rendered when the persisted
        read state reports unread messages for this conversation: the view then
        opens on the message the user stopped reading at (the unread block
        starts right below it) instead of replaying everything from the start.
        There is no age limit — as long as the state says "unread", the
        conversation is resumed from the anchor.
        """
        anchor = dict(anchor or {})
        self._anchor_fallback_attempted = False
        self._restore_anchor = (anchor if (anchor.get("ref")
                                           or anchor.get("ts")) else {})

    def _schedule_anchor_restore(self) -> None:
        """Queue the read-anchor scroll once per pending request."""
        if (self.__dict__.get("_anchor_restore_queued")
                or self.__dict__.get("_released")
                or not self._restore_anchor):
            return
        self._anchor_restore_queued = True
        QtCore.QTimer.singleShot(0, self._restore_from_anchor)

    def _clear_anchor_restore(self) -> None:
        """The anchor request is confirmed, unreachable or cancelled."""
        self._restore_anchor = {}
        self._anchor_restore_queued = False
        self._anchor_page_running = False
        self._anchor_watchdog_ticks = 0

    def _mark_anchor_restore_scrolled(self) -> None:
        """Arm the bottom snap once an automatic anchor restore has scrolled."""
        if self._unread_boundary:
            self._anchor_bottom_snap = True

    def _restore_from_anchor(self) -> None:
        """Jump to the stored read anchor.

        The request is kept until the view confirms the target is visible (or
        the archive proves it unreachable): a slow first render can otherwise
        lose the parked scroll and leave the chat at the top.
        """
        self._anchor_restore_queued = False
        anchor = dict(self._restore_anchor)
        if not anchor or self._released:
            return
        logger.debug("ANCHOR[restore] jid=%s ref=%r ts=%r",
                     self.jid, anchor.get("ref"), anchor.get("ts"))
        ref = str(anchor.get("ref") or "")
        entry = self._find_message(ref) if ref else None
        if entry is not None and self._scroll_to_entry(
                entry, anchor_restore=True, highlight=False):
            self._mark_anchor_restore_scrolled()
            self._flash_first_unread()
            return
        # The anchor id is outside the loaded window.  Walk the local archive
        # for that exact id before trusting the timestamp: an older message at
        # or before the anchor timestamp would otherwise become the anchor and
        # the real unread block stays below the viewport (the floating button
        # found it only after its own ref-based jump).
        if ref:
            self._jump_to_message(ref, fallback_unread=True)
            return
        ts = str(anchor.get("ts") or "")
        entry = self._entry_before_or_at(ts)
        if entry is not None and self._scroll_to_entry(
                entry, anchor_restore=True, highlight=False):
            self._mark_anchor_restore_scrolled()
            self._flash_first_unread()
            return
        if ts:
            self._page_to_anchor_timestamp(ts)
            return
        # Nothing to page back to: open at the start of the unread block
        # instead of the newest message.  Scrolling to the bottom here marked
        # the whole block read on open (a room whose shared MDS point predates
        # the loaded window reset its counter on both clients).
        self._clear_anchor_restore()
        self._finish_unread_resolve(None, fallback_unread=True)
        self._flash_first_unread()
        if not self._unread_boundary:
            self._view.scroll_to_bottom()

    def _page_to_anchor_timestamp(self, ts: str) -> None:
        """Page the local archive back until a timestamp-only anchor is loaded."""
        if self.__dict__.get("_anchor_page_running"):
            return
        self._anchor_page_running = True
        coro = self._load_anchor_timestamp_pages_async(ts)
        task = self._start_task(coro)
        if task is None:
            coro.close()
            self._anchor_page_running = False
            self._clear_anchor_restore()
            self._finish_unread_resolve(None, fallback_unread=True)
            self._flash_first_unread()

    async def _load_anchor_timestamp_pages_async(self, ts: str) -> None:
        from stanza_im.core import history
        pages = 0
        try:
            while (not self._released and pages < _JUMP_MAX_PAGES):
                entry = self._entry_before_or_at(ts)
                if entry is not None:
                    logger.debug(
                        "ANCHOR[page] jid=%s ts=%r pages=%d found=%r",
                        self.jid, ts, pages,
                        entry.get("stanza_id") or entry.get("archive_id"))
                    self._anchor_page_running = False
                    self._finish_unread_resolve(entry, fallback_unread=True)
                    self._flash_first_unread()
                    return
                before = self.oldest_ts()
                if (not before or self._db_exhausted
                        or not await history.older_available_timestamp_async(
                            self.jid, before)):
                    break
                pages += 1
                rows = await history.load_older_timestamp_async(
                    self.jid, before, self._batch_size())
                if self._released:
                    return
                if not rows:
                    break
                self.prepend_history(rows, False, keep_position=False)
        finally:
            self._anchor_page_running = False
        logger.debug("ANCHOR[page-miss] jid=%s ts=%r pages=%d", self.jid, ts,
                     pages)
        self._clear_anchor_restore()
        self._finish_unread_resolve(None, fallback_unread=True)
        self._flash_first_unread()

    def _release_anchor_view(self) -> None:
        """Clear the view's anchor/suspend flags after a fallback.

        The fallback itself scrolls to the first unread row; keeping the
        anchor lock on afterwards suppresses every visible-ref/seen and
        near-top report until the user closes the tab.
        """
        view = self.__dict__.get("_view")
        if view is None:
            return
        cancel = getattr(view, "cancel_anchor_restore", None)
        if callable(cancel):
            cancel()
        resume = getattr(view, "resume_scroll_reports", None)
        if callable(resume):
            resume()

    def retry_pending_near_top(self) -> None:
        """Retry a near-top page that arrived while the anchor was settling."""
        if not self._near_top_pending:
            return
        if (not self._initial_load_done or self._hist_loading
                or self._server_fetching):
            return
        if self._history_preserve_pending():
            return
        if self._restore_anchor or self.anchor_restore_pending():
            return
        self._near_top_pending = False
        self._load_older_batch()

    def _anchor_watchdog(self) -> None:
        """Fallback when an automatic anchor restore never settles."""
        if self._released or not self._unread_boundary:
            return
        if not (self._restore_anchor or self.anchor_restore_pending()):
            return
        view = self._view
        busy = bool(
            self._anchor_page_running
            or getattr(view, "_deferred_scroll", None) is not None
            or getattr(view, "_anchor_scroll", None) is not None
            or not getattr(view, "_ready", True))
        if busy and self._anchor_watchdog_ticks < 4:
            self._anchor_watchdog_ticks += 1
            logger.debug("ANCHOR[watchdog] jid=%s still busy, retry %d",
                         self.jid, self._anchor_watchdog_ticks)
            QtCore.QTimer.singleShot(2500, self._anchor_watchdog)
            return
        logger.info("ANCHOR[watchdog] jid=%s fallback first unread", self.jid)
        self._clear_anchor_restore()
        self._finish_unread_resolve(None, fallback_unread=True)
        self._flash_first_unread()
        self._release_anchor_view()
        QtCore.QTimer.singleShot(0, self.retry_pending_near_top)

    def _on_anchor_scroll_failed(self) -> None:
        """The stored read point could not be reached in the rendered window.

        Open at the first unread message instead of leaving the transient
        bottom in place; the latter would mark the whole unread block read.
        """
        if self._released or not self._unread_boundary:
            return
        if self._anchor_fallback_attempted:
            logger.debug("ANCHOR[fallback-skip] jid=%s already attempted",
                         self.jid)
            self._clear_anchor_restore()
            self._release_anchor_view()
            return
        self._anchor_fallback_attempted = True
        logger.info("ANCHOR[fallback] jid=%s first unread", self.jid)
        self._clear_anchor_restore()
        self._finish_unread_resolve(None, fallback_unread=True)
        self._flash_first_unread()
        self._release_anchor_view()
        QtCore.QTimer.singleShot(0, self.retry_pending_near_top)

    def anchor_restore_pending(self) -> bool:
        """Whether a read-anchor resume has not been confirmed yet."""
        if self._restore_anchor:
            return True
        view = self._view
        if getattr(view, "_anchor_restore_pending", False):
            return True
        if getattr(view, "_anchor_scroll", None) is not None:
            return True
        return bool(getattr(view, "_scroll_suspended", False))

    def _scroll_to_entry(self, entry: dict,
                         anchor_restore: bool = False,
                         pin: bool = False,
                         highlight: bool = True) -> bool:
        """Scroll to a stored row, by stable id or (for old rows) timestamp."""
        self._ensure_entry_rendered(entry)
        target = self._reply_target_id(entry)
        stamp = str(entry.get("timestamp") or "")
        if target:
            # The timestamp is the fallback when the id is not rendered (a
            # legacy row whose node only carries ``data-stanza-time``).
            kwargs = {"timestamp": stamp, "anchor_restore": anchor_restore,
                      "highlight": highlight}
            if pin:
                kwargs["pin"] = True
            try:
                self._view.scroll_to_message(target, **kwargs)
            except TypeError:
                # Test stubs and older fallback views accept only the id (or
                # id + highlight).  Retry with the narrowest compatible call.
                try:
                    self._view.scroll_to_message(
                        target, timestamp=stamp,
                        anchor_restore=anchor_restore)
                except TypeError:
                    self._view.scroll_to_message(target)
            return True
        if stamp:
            self._view.scroll_to_time(
                stamp, anchor_restore=anchor_restore)
            return True
        return False

    def request_anchor_update(self) -> None:
        """Refresh the unread anchor after the tab/window regains focus."""
        if self.anchor_restore_pending():
            return
        updater = getattr(self._view, "request_anchor_update", None)
        if callable(updater):
            updater()

    def refresh_visible_state(self) -> None:
        """Re-read the viewport so focus/OSD can reconcile unread now."""
        refresh = getattr(self._view, "refresh_visible_refs", None)
        if callable(refresh):
            refresh()
            return
        self._on_viewport_settled()

    def take_seen_move(self) -> bool:
        """Consume the one-shot divider-move permission from the last report."""
        move, self._seen_move_divider = self._seen_move_divider, False
        return bool(move)

    def _flash_first_unread(self) -> None:
        """Flash the unread divider without touching the message beneath it.

        Highlighting the first unread message made links inside it unusable
        while the animation ran and forced the following message to repaint
        when it ended.  The divider is the visual anchor and has no controls.
        """
        flasher = getattr(self._view, "flash_unread_separator", None)
        if callable(flasher):
            flasher()

    def _entry_before_or_at(self, ts: str):
        """The newest loaded message whose raw timestamp is not newer than *ts*."""
        if not ts:
            return None
        best = None
        for entry in self._ordered_entries():
            stamp = entry.get("timestamp") or ""
            if stamp and stamp <= ts:
                best = entry
        return best

    def _view_messages(self, entries: list[dict]) -> list[dict]:
        """Build the view payload for stored rows (prepend/ensure-rendered)."""
        from stanza_im.include.utils import ts_to_time
        out = []
        for entry in entries:
            body, fb_quote, markup = self._reply_view_body(entry)
            reply_quote = None
            if entry.get("reply_id"):
                ref_sender, ref_body, ref_target = self._reply_reference(entry)
                reply_quote = (
                    self._display_sender_name(ref_sender or ""),
                    ref_body or fb_quote, ref_target)
            media = self._media_with_fallbacks(entry, body)
            out.append({
                **entry,
                "sender": self._display_sender(entry),
                "user_icon_path": self._user_icon(
                    entry.get("direction", "incoming"),
                    entry.get("sender_jid", ""), entry.get("sender", "")),
                "timestamp": ts_to_time(entry.get("timestamp", "")),
                "raw_timestamp": entry.get("timestamp", ""),
                "body": body,
                "markup": markup,
                "origin_id": self._reply_target_id(entry),
                "reply_author": entry.get("reply_author", ""),
                "reply_quote": reply_quote,
                "media": media,
                "media_items": self._media_items_for(body, media),
                "outgoing": self._is_mine(entry),
                "edited": bool(entry.get("edited")),
                "moderatable": self._can_moderate_entry(entry),
                "read_title": self._read_title_for_entry(entry),
                "delivered": self._delivered_for_entry(entry),
            })
        return out

    def prepend_history(self, entries: list[dict], exhausted: bool,
                        keep_position: bool = True):
        """Insert older rows at the top of the window.

        *keep_position* preserves the reading anchor (normal paging); a
        reply-quote jump passes ``False`` so its scroll is not reverted.
        """
        known = {self._entry_key(entry) for entry in self._history}
        unique = []
        for entry in entries:
            key = self._entry_key(entry)
            if key in known:
                continue
            known.add(key)
            unique.append(entry)
        if not unique:
            self._hist_loading = False
            self._db_exhausted = bool(exhausted or entries)
            logger.info(
                "PAGE[older] jid=%s empty rows=%d exhausted=%s "
                "db_exhausted=%s local=%d",
                self.jid, len(entries or []), bool(exhausted),
                self._db_exhausted, len(self._history))
            self._rearm_near_top()
            if self._db_exhausted and self._server_archive_available:
                QtCore.QTimer.singleShot(0, self.load_more_from_server)
            return
        self._preserve_fraction = self._view.scroll_fraction()
        self._history = unique + self._history
        self._bump_order()
        self._trim_history()
        self._db_exhausted = bool(exhausted)
        self._hist_loading = False
        self._view.prepend_messages(self._view_messages(unique),
                                    keep_position=keep_position)
        self._mark_rendered(unique, prepend=True)

    def history_cleared(self):
        """Local history was wiped — reset buffers and show the marker."""
        self._history = []
        self._messages = []
        self._status_lines = []
        self._status_keys = []
        self._bump_order()
        self._cleared = True
        self._db_exhausted = True
        self._server_exhausted = False
        self._hist_loading = False
        self._server_fetching = False
        self._anchor_bottom = True
        self._render_all("history-cleared")

    def server_fetch_done(self, stored: int):
        """Add the newly fetched older messages to the current window."""
        self._server_fetching = False
        if stored < 0:
            self._hist_loading = False
            return
        if stored > 0:
            self._server_exhausted = False
            self._start_task(self._apply_server_page())
        else:
            self._hist_loading = False
            self._server_exhausted = True
            self._rearm_near_top()
        QtCore.QTimer.singleShot(0, self.retry_pending_near_top)

    async def _apply_server_page(self):
        """Fold the SQLite rows of the fetched MAM page into the window."""
        if self._released:
            return
        from stanza_im.core import history
        before = self.oldest_ts()
        if before:
            rows = await history.load_older_timestamp_async(
                self.jid, before, min(self._window_size, _HISTORY_PAGE))
            if self._released:
                return
            # These rows belong to the MAM page just stored. Do not
            # expose the same SQLite rows through a second paging path;
            # the next page is controlled by the MAM archive cursor.
            self.prepend_history(rows, True)
            self._db_exhausted = True
        else:
            self._history = await history.load_history_async(
                self.jid, limit=min(self._window_size, _HISTORY_PAGE))
            if self._released:
                return
            self._bump_order()
            self._merge_live_history()
            self._db_exhausted = True
            self._anchor_bottom = True
            self._render_all("server-page")

    def _merge_live_history(self):
        """Fold messages received during MAM loading into the DB window."""
        if not self._messages:
            return
        known = {self._entry_key(entry) for entry in self._history}
        for entry in self._messages:
            key = self._entry_key(entry)
            if key not in known:
                self._history.append(entry)
                known.add(key)
        self._history.sort(key=lambda entry: (
            entry.get("timestamp", "") or "", entry.get("id", 0) or 0))
        self._messages.clear()
        self._bump_order()
        self._trim_history()

    def _trim_history(self):
        """Drop the oldest rows past a generous cap (they stay in SQLite)."""
        limit = max(_HISTORY_MAX, self._window_size * 10)
        if len(self._history) > limit:
            del self._history[:len(self._history) - limit]

    def mark_server_exhausted(self):
        """Server has no MAM archive or it errored out — stop retrying."""
        self._server_fetching = False
        self._hist_loading = False
        self._server_exhausted = True

    def set_server_archive_available(self, available: bool) -> None:
        """Whether this conversation has a server archive to page through.

        A conference room without MAM (or a failed query) still has its local
        SQLite archive: only the server requests are disabled, the local
        paging keeps working and no "loading from server" status is shown.
        """
        self._server_archive_available = bool(available)

    def refresh_history(self, size: int | None = None):
        """Re-read the conversation tail from the local DB."""
        size = size or min(self._window_size * 2, _HISTORY_MAX)
        self._start_task(self._refresh_history_async(size))

    async def _refresh_history_async(self, size):
        if self._released:
            return
        logger.debug("REFRESH_HISTORY[start] jid=%s size=%d", self.jid, size)
        from stanza_im.core import history
        entries = await history.load_history_async(self.jid, limit=size)
        if self._released:
            return
        self._preserve_fraction = self._view.scroll_fraction()
        self._cleared = False
        self._server_fetching = False
        self._history = entries
        self._bump_order()
        # A full re-read of the tail is never trimmed at a read anchor.
        self._unread_boundary = {}
        self._unread_marker_shown = False
        self._unread_armed = False
        self._unread_passed = False
        self._unread_resolving = False
        self._divider_visible = False
        self._db_exhausted = bool(entries) and not await \
            history.older_available_timestamp_async(
                self.jid, self.oldest_ts())
        self._hist_loading = False
        self._render_all("refresh-history")

    def first_loaded_id(self):
        if self._history:
            return self._history[0].get("id")
        return None

    def newest_ts(self) -> str:
        """The newest timestamp among the rendered history and live rows."""
        newest = ""
        for entry in self._history + self._messages:
            ts = str(entry.get("timestamp") or "")
            if ts > newest:
                newest = ts
        return newest

    def schedule_tail_refresh(self, delay_ms: int | None = None,
                              force: bool = False) -> None:
        """Merge newly stored history into the window soon (debounced).

        *force* reloads the window even when the stored tail is not newer than
        what is on screen — a MUC server replay on join is usually older than
        the tail this client already has, yet belongs in the visible history.
        """
        if self._released:
            return
        if force:
            self._tail_refresh_force = True
        if self._suspended:
            self._tail_refresh_on_resume = True
            return
        delay = (self._tail_refresh_timer.interval()
                 if delay_ms is None else int(delay_ms))
        self._tail_refresh_timer.start(max(0, delay))

    def take_tail_refresh_on_focus(self) -> tuple[bool, bool]:
        """Whether a hidden tab has stored rows waiting for a merge.

        Returns ``(pending, force)``.  ``force`` is kept until the tab is
        visible again, otherwise an older MUC join replay would be dropped
        while the tab is hidden.
        """
        pending = bool(self._tail_refresh_on_focus
                       or self._tail_refresh_timer.isActive())
        force = bool(self.__dict__.get("_tail_refresh_force", False))
        self._tail_refresh_on_focus = False
        self._tail_refresh_force = False
        return pending, force

    def _run_tail_refresh(self) -> None:
        if not self.isVisible():
            self._tail_refresh_on_focus = True
            return
        force = bool(self.__dict__.pop("_tail_refresh_force", False))
        self._start_task(self.refresh_tail_if_newer(force=force))

    async def refresh_tail_if_newer(self, force: bool = False) -> bool:
        """Reload the window when newer messages were stored behind it.

        A conference server replays its history on join as archived groupchat
        messages and the MAM backfill may store newer rows while the tab is
        open; both used to stay invisible until the tab was reopened.  Only the
        visible, not-scrolled-up conversation is refreshed (a background tab
        must not build a page); a suspended tab defers it to ``resume``.
        """
        if self._released:
            return False
        logger.debug("TAIL[check] jid=%s force=%s visible=%s scrolled_up=%s",
                     self.jid, force, self.isVisible(), self._user_scrolled_up)
        if self._suspended:
            self._tail_refresh_on_resume = True
            return False
        if not force and not self.isVisible():
            # Remember it for the next focus instead of querying SQLite while
            # the tab is hidden.
            self._tail_refresh_on_focus = True
            return False
        if self._user_scrolled_up:
            if force:
                # Do not replace a window the user is reading further up.
                # Keep the forced refresh armed and replay it once they reach
                # the bottom or refocus the tab.
                self._tail_refresh_on_focus = True
                self.__dict__["_tail_refresh_force"] = True
                logger.debug("TAIL[defer] jid=%s scrolled-up force",
                             self.jid)
            return False
        from stanza_im.core import history
        newest = await history.newest_timestamp_async(self.jid)
        rendered = self.newest_ts()
        if not newest:
            logger.debug("TAIL[refresh] jid=%s no stored rows", self.jid)
            return False
        if not force and newest <= (rendered or ""):
            logger.debug("TAIL[refresh] jid=%s nothing newer (db=%s shown=%s)",
                         self.jid, newest, rendered)
            return False
        if self._released or self._suspended:
            return False
        rows = await history.load_history_async(self.jid, self._window_size)
        if not rows:
            return False
        exhausted = not await history.older_available_timestamp_async(
            self.jid, rows[0].get("timestamp", ""))
        # Stay at the bottom instead of jumping to an older restore anchor.
        self._restore_anchor = {}
        self.set_history(rows, self._window_size, exhausted,
                         anchor=self._unread_boundary or None,
                         seen_anchor=self._unread_boundary or None)
        logger.debug("TAIL[refresh] jid=%s merged up to %s", self.jid, newest)
        return True

    def oldest_ts(self):
        timestamps = [entry.get("timestamp", "") for entry in self._history
                      if entry.get("timestamp")]
        return min(timestamps) if timestamps else ""

    def _batch_size(self):
        return min(self._window_size, _HISTORY_PAGE)

    def _fill_threshold(self):
        estimate = max(10, self._view.height() // 40)
        return max(self._window_size, 3 * estimate)

    def needs_more(self) -> bool:
        return (self._initial_load_done
                and not self._hist_loading and not self._server_fetching
                and not self._cleared and not self._db_exhausted
                and len(self._history) < self._window_size)

    def _maybe_unblock_after_clear(self):
        if self._cleared and len(self._messages) >= self._fill_threshold():
            self._cleared = False
            self._render_all("unblock-after-clear")

    def _history_preserve_pending(self) -> bool:
        pending = getattr(self._view, "preserve_pending", None)
        try:
            return bool(pending()) if callable(pending) else False
        except (AttributeError, RuntimeError):
            return False

    def _on_history_preserve_settled(self) -> None:
        logger.debug("PAGE[older] jid=%s preserve settled", self.jid)
        if self._released:
            return
        QtCore.QTimer.singleShot(0, self.retry_pending_near_top)

    def _rearm_near_top(self) -> None:
        rearm = getattr(self._view, "rearm_near_top", None)
        if callable(rearm):
            rearm()

    def _load_older_batch(self):
        if (not self._initial_load_done or self._hist_loading
                or self._server_fetching):
            return
        if self._history_preserve_pending():
            # The previous page is still being positioned.  Loading another
            # page now would read a stale firstVisibleIndex and reset the view
            # to the top (the floating wheel threshold).
            self._near_top_pending = True
            return
        if (self.anchor_restore_pending()
                or getattr(self._view, "_deferred_scroll", None) is not None):
            # The read-anchor resume owns the viewport.  Prepending history
            # now would move the anchor before the user can see it.
            self._near_top_pending = True
            return
        if self._cleared:
            if self._server_archive_available:
                self.load_more_from_server()
            return
        if self._db_exhausted:
            if self._server_archive_available:
                self.load_more_from_server()
            return
        self._hist_loading = True
        self._start_task(self._load_older_batch_async(self.oldest_ts()))

    async def _load_older_batch_async(self, before_ts):
        if self._released:
            return
        from stanza_im.core import history
        if before_ts and await history.older_available_timestamp_async(
                self.jid, before_ts):
            rows = await history.load_older_timestamp_async(
                self.jid, before_ts, self._batch_size())
            if self._released:
                return
            if self.anchor_restore_pending():
                logger.debug(
                    "PAGE[older] jid=%s before=%s dropped=anchor-pending",
                    self.jid, before_ts)
                self._hist_loading = False
                self._near_top_pending = True
                return
            exhausted = not rows
            if rows:
                next_before = rows[0].get("timestamp", "")
                exhausted = not (next_before and
                                 await history.older_available_timestamp_async(
                                     self.jid, next_before))
            logger.debug(
                "PAGE[older] jid=%s before=%s rows=%d exhausted=%s "
                "local=%d", self.jid, before_ts, len(rows), exhausted,
                len(self._history))
            self.prepend_history(rows, exhausted)
        else:
            self._db_exhausted = True
            self._hist_loading = False
            self._rearm_near_top()
            if self._server_archive_available:
                self.load_more_from_server()

    def _cancel_anchor_restore(self) -> None:
        self._clear_anchor_restore()
        cancel = getattr(self._view, "cancel_anchor_restore", None)
        if callable(cancel):
            cancel()

    def jump_to_message(self, ref_id: str, timestamp: str = "") -> None:
        """Public jump used by the History Manager media context menu."""
        logger.debug("JUMP[request] jid=%s ref=%s ts=%s",
                     self.jid, ref_id, timestamp)
        self._pending_bottom = False
        if (self._suspended or not self._initial_load_done
                or (not self._history and not self._messages)):
            self._pending_jump = {"ref": str(ref_id or ""),
                                  "ts": str(timestamp or "")}
            self._cancel_anchor_restore()
            return
        self._pending_jump = {}
        self._cancel_anchor_restore()
        if ref_id:
            entry = self._find_message(ref_id)
            if entry is not None:
                self._scroll_to_entry(entry, pin=True)
            else:
                self._jump_to_message(ref_id, pin=True)
        elif timestamp:
            self._view.scroll_to_time(timestamp)

    def pause_media(self) -> None:
        """Pause inline media when the external viewer takes over."""
        try:
            self._view.pause_media()
        except (AttributeError, RuntimeError):
            pass

    def jump_to_bottom(self) -> None:
        """Public bottom jump (conference opened from the roster/xmpp link)."""
        self._pending_jump = {}
        self._bottom_user_requested = True
        if (self._suspended or not self._initial_load_done
                or (not self._history and not self._messages)):
            self._pending_bottom = True
            self._cancel_anchor_restore()
            return
        self._pending_bottom = False
        self._cancel_anchor_restore()
        self._view.scroll_to_bottom()

    def _apply_pending_navigation(self) -> None:
        if self._released:
            return
        if self._pending_bottom:
            self._pending_bottom = False
            self.jump_to_bottom()
        elif self._pending_jump:
            pending = self._pending_jump
            self._pending_jump = {}
            self.jump_to_message(pending.get("ref", ""),
                                 pending.get("ts", ""))

    def _jump_to_message(self, ref_id: str,
                         fallback_unread: bool = False,
                         pin: bool = False) -> None:
        """Scroll to a replied message, resolving it from local history.

        The target comes from the already loaded window when possible;
        otherwise the local SQLite archive is walked page by page (never the
        server) and the loaded pages are rendered before scrolling.
        *fallback_unread* is used by the read-anchor resume: when the archive
        cannot reach the anchor either, open at the first unread message
        instead of staying at the bottom.
        """
        if not ref_id:
            return
        entry = self._find_message(ref_id)
        if entry is not None:
            self._scroll_to_entry(entry, pin=pin)
            return
        self._jump_pending = ref_id
        self._jump_pages = 0
        self._jump_fallback_unread = bool(fallback_unread)
        self._jump_pin = bool(pin)
        self._start_task(self._load_jump_pages_async())

    async def _load_jump_pages_async(self) -> None:
        from stanza_im.core import history
        ref_id = self._jump_pending
        fallback_unread = bool(getattr(self, "_jump_fallback_unread", False))
        pin = bool(getattr(self, "_jump_pin", False))
        self._jump_pin = False
        if not ref_id or self._released:
            self._jump_fallback_unread = False
            self._finish_unread_resolve(None, fallback_unread=fallback_unread,
                                        pin=pin)
            return
        if not await history.message_exists_async(self.jid, ref_id):
            # Not in the local archive: do not bother the server.
            self._jump_pending = ""
            self._jump_fallback_unread = False
            self._finish_unread_resolve(None, fallback_unread=fallback_unread,
                                        pin=pin)
            return
        while (self._jump_pending and not self._released
               and self._jump_pages < _JUMP_MAX_PAGES):
            entry = self._find_message(self._jump_pending)
            if entry is not None:
                self._jump_pending = ""
                self._jump_fallback_unread = False
                logger.debug("JUMP[found] jid=%s ref=%s pages=%d",
                             self.jid, ref_id, self._jump_pages)
                self._finish_unread_resolve(
                    entry, fallback_unread=fallback_unread, pin=pin)
                return
            before = self.oldest_ts()
            if not before or not await \
                    history.older_available_timestamp_async(self.jid, before):
                break
            self._jump_pages += 1
            rows = await history.load_older_timestamp_async(
                self.jid, before, self._batch_size())
            if self._released:
                return
            if not rows:
                break
            self.prepend_history(rows, False, keep_position=False)
        self._jump_pending = ""
        self._jump_fallback_unread = False
        logger.debug("JUMP[miss] jid=%s ref=%s pages=%d",
                     self.jid, ref_id, self._jump_pages)
        self._finish_unread_resolve(None, fallback_unread=fallback_unread,
                                    pin=pin)

    def _finish_unread_resolve(self, entry, fallback_unread: bool = False,
                               pin: bool = False) -> None:
        """End the deferred separator placement and scroll to the read point.

        When the read point was outside the loaded window the archive was
        paged back to reach it; the separator could only be placed once the
        window was complete, so the whole document is re-rendered (the entries
        are already in Python) and the scroll lands on the read point.
        With *fallback_unread* an unreachable anchor opens at the first unread
        message rather than leaving the view at the bottom (which would mark
        the whole block read).
        """
        logger.debug(
            "ANCHOR[finish-start] jid=%s fallback=%s entry=%s resolving=%s",
            self.jid, fallback_unread,
            bool(entry), bool(self._unread_resolving))
        if self._unread_resolving:
            self._unread_resolving = False
            self._seed_unseen(self._render_all("finish-unread-resolve"))
            self.refresh_unread_mentions(self._ordered_entries())
        if entry is None and fallback_unread and self._unread_boundary:
            entry = self._first_unread_entry()
        if entry is not None:
            logger.debug("ANCHOR[finish] jid=%s fallback=%s ref=%r ts=%r",
                         self.jid, fallback_unread,
                         entry.get("stanza_id") or entry.get("archive_id"),
                         entry.get("timestamp"))
            # An anchor restore must never flash a message: the animation
            # covers links inside the following message for 1.6 s.  Only an
            # explicit reply/jump (fallback_unread False) keeps its highlight.
            # A fallback scroll is terminal: it must not emit the same
            # anchor_scroll_failed again if its target is also unavailable
            # (that used to recurse until RecursionError/abort).
            self._mark_anchor_restore_scrolled()
            self._scroll_to_entry(entry, pin=pin,
                                  anchor_restore=False,
                                  highlight=not fallback_unread)
        # The automatic read-anchor resume has finished (including its
        # fallback); let the owner reconcile the visible unread block now.
        try:
            self.anchor_settled.emit(self.jid)
        except (AttributeError, RuntimeError):
            pass
        QtCore.QTimer.singleShot(0, self.retry_pending_near_top)

    def load_more_from_server(self):
        if (self._server_fetching or self._server_exhausted
                or not self._server_archive_available):
            return
        self._server_fetching = True
        logger.info("Requesting server history from widget: jid=%s since=%s",
                    self.jid, self.oldest_ts() or "now")
        self.server_history_requested.emit(self.jid, self.oldest_ts() or None)

    def _on_near_top(self):
        logger.info(
            "History near-top: jid=%s local=%d db_exhausted=%s "
            "server_exhausted=%s archive=%s fetching=%s initial=%s",
            self.jid, len(self._history), self._db_exhausted,
            self._server_exhausted, self._server_archive_available,
            self._server_fetching, self._initial_load_done)
        if (not self._initial_load_done or self._hist_loading
                or self._server_fetching):
            if self._hist_loading or self._server_fetching:
                self._near_top_pending = True
            return
        if self._history_preserve_pending():
            self._near_top_pending = True
            return
        if self._restore_anchor or self.anchor_restore_pending():
            self._near_top_pending = True
            return
        self._near_top_pending = False
        self._load_older_batch()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        h = self._view.height()
        if h <= self._last_view_h:
            self._last_view_h = h
            return
        self._last_view_h = h
        if (not self._cleared and not self._server_exhausted
                and not self._hist_loading and not self._server_fetching
                and len(self._history) < self._fill_threshold()):
            self._load_older_batch()

    # ── MUC participant sidebar ───────────────────────────────────

    def update_muc_users(self, users: list[dict], self_nick: str = "",
                         refresh_avatars: bool = False):
        """Merge a MUC participant snapshot into the sidebar (incrementally).

        A presence changes one participant; recreating every row (as this used
        to do) made a large conference join quadratic in widgets and pixmaps.
        *refresh_avatars* forces a reload of the cached avatar files for every
        row (an avatar file keeps its name when its content changes).
        """
        previous = {str(user.get("nick", "")): str(user.get("avatar_path") or "")
                    for user in self._users}
        self._users = list(users or [])
        if refresh_avatars:
            self._qml_snapshot_rev += 1
        if self_nick:
            self._self_nick = self_nick
        self._view.highlight_nick = self._self_nick
        if not self.is_muc:
            return
        keys = {self._user_color_key(user) for user in self._users}
        if keys != self._muc_color_keys:
            self._muc_color_keys = keys
            self._refresh_nick_colors()
        self._sync_muc_users(refresh_avatars=refresh_avatars)
        # A cached avatar can appear after the history was rendered (the
        # participant list is seeded after the local window): repaint that
        # sender's already drawn messages once.
        if self._history or self._messages:
            for user in self._users:
                nick = str(user.get("nick", ""))
                path = str(user.get("avatar_path") or "")
                if not path or path == previous.get(nick):
                    continue
                self.refresh_avatar_for_sender(
                    nick, str(user.get("avatar_jid")
                              or user.get("real_jid") or ""), force=True)

    def refresh_participant(self, nick: str,
                            refresh_avatar: bool = True) -> None:
        """Update one participant row in place (its vCard/avatar arrived).

        A vCard response used to refresh the whole list (and every avatar
        file); only the affected participant needs to be re-applied.
        """
        nick = str(nick or "")
        if not nick or not self.is_muc:
            return
        state = self._muc_rows.get(nick)
        user = next((item for item in self._users
                     if str(item.get("nick", "")) == nick), None)
        if state is None or user is None:
            return
        if refresh_avatar:
            self._qml_snapshot_rev += 1
        self._apply_muc_user_row(state, user, refresh_avatars=refresh_avatar)

    def set_self_nick(self, nick: str):
        nick = nick or self._self_nick
        if nick == self._self_nick:
            self._view.highlight_nick = nick
            return
        self._self_nick = nick
        self._view.highlight_nick = nick
        self._refresh_nick_colors()
        self._sync_muc_users()

    def _take_muc_item(self, item) -> None:
        """Remove an item widget before taking its list item permanently.

        ``QListWidget`` keeps a widget set with ``setItemWidget`` registered as
        a persistent editor.  Taking the item without clearing that
        registration leaves a stale editor in Qt's geometry pass; the next
        ``paintEvent`` then calls ``show()`` on the deleted row widget and
        crashes natively.  ``removeItemWidget`` unregisters it first.

        Never use this for a reorder: it schedules the detached widget for
        ``deleteLater``.  Moves go through ``QListWidget.model().moveRows``.
        """
        if item is None:
            return
        try:
            self._users_list.removeItemWidget(item)
        except RuntimeError:
            return
        index = self._users_list.row(item)
        if index >= 0:
            self._users_list.takeItem(index)

    def _drop_muc_row(self, state: dict) -> None:
        """Detach and delete one participant row safely."""
        self._take_muc_item(state.get("item"))
        row = state.get("row")
        if row is None:
            return
        try:
            row.setParent(None)
            row.deleteLater()
        except RuntimeError:
            pass

    def _clear_muc_rows(self) -> None:
        """Drop every participant row widget while keeping the data."""
        if not self.is_muc or not hasattr(self, "_users_list"):
            return
        for state in list(self._muc_rows.values()):
            self._drop_muc_row(state)
        try:
            self._users_list.clear()
        except RuntimeError:
            pass
        self._muc_rows = {}
        self._muc_headers = {}
        self._muc_grouped = {}

    def _render_muc_users(self):
        """Drop every participant row and build the list from scratch."""
        if not self.is_muc:
            return
        old_rows = list(self._muc_rows.values())
        self._users_list.setUpdatesEnabled(False)
        try:
            for state in old_rows:
                self._drop_muc_row(state)
            self._users_list.clear()
            self._muc_rows = {}
            self._muc_headers = {}
            self._muc_color_keys = set()
            self._refresh_nick_colors()
            self._sync_muc_users()
        finally:
            self._users_list.setUpdatesEnabled(True)

    @staticmethod
    def _muc_section(user: dict) -> str:
        role = str(user.get("role", ""))
        if role == "moderator" or user.get("affiliation") in ("owner", "admin"):
            return "moderators"
        if role == "visitor":
            return "guests"
        return "participants"

    def _sync_muc_users(self, refresh_avatars: bool = False) -> None:
        """Add/update/remove only the participant rows that changed."""
        if self._suspended:
            # A hidden tab keeps the participant data in ``_users``; its rows
            # are rebuilt by ``resume`` (they are a large QWidget tree).
            return
        by_nick: dict[str, dict] = {}
        for user in self._users:
            nick = str(user.get("nick", ""))
            if nick:
                by_nick[nick] = user
        for nick in [name for name in self._muc_rows if name not in by_nick]:
            state = self._muc_rows.pop(nick)
            self._drop_muc_row(state)
        for nick, user in by_nick.items():
            state = self._muc_rows.get(nick)
            if state is None:
                self._muc_rows[nick] = self._build_muc_user_row(user)
            else:
                self._apply_muc_user_row(state, user, refresh_avatars)
        self._sync_muc_order(by_nick)

    def _sync_muc_order(self, by_nick: dict) -> None:
        """Keep the section headers, their counts and the row order in step."""
        grouped: dict[str, list[str]] = {
            "moderators": [], "participants": [], "guests": []}
        for nick, user in by_nick.items():
            grouped[self._muc_section(user)].append(nick)
        desired: list[QtWidgets.QListWidgetItem] = []
        for section in ("moderators", "participants", "guests"):
            nicks = sorted(grouped[section], key=str.casefold)
            if not nicks:
                header = self._muc_headers.pop(section, None)
                if header is not None:
                    self._take_muc_item(header)
                continue
            header = self._muc_headers.get(section)
            if header is None:
                header = QtWidgets.QListWidgetItem()
                header.setFont(self._users_list.header_font())
                header.setFlags(QtCore.Qt.ItemFlag.NoItemFlags)
                self._muc_headers[section] = header
            self._muc_grouped = grouped
            header.setData(
                QtCore.Qt.ItemDataRole.UserRole + 1, section)
            desired.append(header)
            for nick in nicks:
                desired.append(self._muc_rows[nick]["item"])
        desired_ids = {id(item) for item in desired}
        for row in range(self._users_list.count() - 1, -1, -1):
            item = self._users_list.item(row)
            if item is None or id(item) in desired_ids:
                continue
            # Removing is safe here: the row widget is going away, not reused.
            self._take_muc_item(item)
        for index, item in enumerate(desired):
            if self._users_list.row(item) >= 0:
                continue
            self._users_list.insertItem(index, item)
            nick = item.data(QtCore.Qt.ItemDataRole.UserRole)
            if nick:
                state = self._muc_rows.get(str(nick))
                if state is not None:
                    self._users_list.setItemWidget(item, state["row"])
        # Move existing rows with the model, never removeItemWidget + reinsert:
        # removeItemWidget schedules the row widget for deleteLater(), so
        # reusing it would make the next QAbstractItemView geometry pass call
        # show() on a deleted widget.  QListWidget's model move keeps the item
        # and its item widget alive (verified by the participant tests).
        model = self._users_list.model()
        for index, item in enumerate(desired):
            current = self._users_list.row(item)
            if current < 0 or current == index:
                continue
            # moveRows inserts *before* destinationChild when moving down.
            destination = index + 1 if current < index else index
            model.moveRows(QtCore.QModelIndex(), current, 1,
                           QtCore.QModelIndex(), destination)
        while self._users_list.count() > len(desired):
            item = self._users_list.item(len(desired))
            if item is None:
                break
            self._take_muc_item(item)
            del item
        self._apply_participant_filter()

    @staticmethod
    def _normalize_participant_filter(text: str) -> str:
        import unicodedata
        return " ".join(
            unicodedata.normalize("NFKC", str(text or "")).split()
        ).casefold()

    def set_participant_filter(self, text: str) -> None:
        """Filter the MUC participant list by nick (live, case-insensitive)."""
        self._participant_filter = str(text or "")
        self._apply_participant_filter()

    def _apply_participant_filter(self) -> None:
        """Hide non-matching participant rows and report matched/total."""
        if not hasattr(self, "_participant_search"):
            return
        needle = self._normalize_participant_filter(self._participant_filter)
        for section, nicks in self._muc_grouped.items():
            header = self._muc_headers.get(section)
            if header is None:
                continue
            matched = [nick for nick in nicks
                       if not needle or needle in
                       self._normalize_participant_filter(nick)]
            for nick in nicks:
                state = self._muc_rows.get(nick)
                if state is not None:
                    hide = bool(needle) and nick not in matched
                    state["item"].setHidden(hide)
                    state["row"].setVisible(not hide)
            title = tr(f"muc_section_{section}")
            if needle:
                header.setText(f"{title} ({len(matched)}/{len(nicks)})")
                header.setHidden(not matched)
            else:
                header.setText(f"{title} ({len(nicks)})")
                header.setHidden(False)

    def _build_muc_user_row(self, user: dict) -> dict:
        nick = str(user.get("nick", ""))
        row = _ParticipantRow(
            self._users_list,
            on_hover=lambda pos, n=nick: self._muc_user_hover(n, pos),
            on_leave=self._muc_user_leave,
            on_press=tooltip_mod.hide,
            on_wheel=self._participant_wheel_font_zoom)
        layout = QtWidgets.QHBoxLayout(row)
        layout.setContentsMargins(2, 1, 2, 1)
        layout.setSpacing(4)
        status = QtWidgets.QLabel(row)
        status.setMouseTracking(True)
        layout.addWidget(status)
        text = _FadeLabel("", row)
        # A non-empty application stylesheet makes Qt give a newly created
        # child the *application* font instead of the list's font, so the nick
        # used to stay at the default size while the headers scaled.  Set the
        # participant font explicitly.
        text.set_participant_font(self._users_list.font())
        layout.addWidget(text, 1)
        client_label = None
        if self._show_muc_clients:
            client_label = QtWidgets.QLabel(row)
            client_label.setMouseTracking(True)
            client_label.hide()
            layout.addWidget(client_label)
        avatar = None
        if self._show_muc_avatars:
            avatar = QtWidgets.QLabel(row)
            avatar.setMouseTracking(True)
            avatar.setFixedSize(28, 28)
            layout.addWidget(avatar)
        # The child labels swallow wheel events; forward them to the row so a
        # Ctrl+wheel over any part of the row changes the participant font.
        for child in row.findChildren(QtWidgets.QWidget):
            row.watch_wheel(child)
        item = QtWidgets.QListWidgetItem()
        item.setData(QtCore.Qt.ItemDataRole.UserRole, nick)
        state = {"item": item, "row": row, "status": status, "label": text,
                 "client": client_label, "avatar": avatar, "user": user,
                 "label_text": None, "color": None, "show": None,
                 "client_icon": None, "avatar_path": None}
        self._apply_muc_user_row(state, user, refresh_avatars=True)
        item.setSizeHint(QtCore.QSize(0, row.sizeHint().height()))
        return state

    def _apply_muc_user_row(self, state: dict, user: dict,
                            refresh_avatars: bool = False) -> None:
        """Write one participant's state into an existing row."""
        nick = str(user.get("nick", ""))
        badge = (_MUC_BADGES.get(user.get("affiliation", ""), "")
                 or _MUC_BADGES.get(user.get("role", ""), ""))
        label = f"{badge} {nick}" if badge else nick
        if self._self_nick and nick == self._self_nick:
            label = f"{label} ({tr('muc_you')})"
        if label != state["label_text"]:
            state["label_text"] = label
            state["label"].setText(label)
        color = None
        if self._colored_muc_nicks:
            color = self._nick_colors.color_for(self._user_color_key(user))
        if color != state["color"]:
            state["color"] = color
            state["label"].setTextColor(color)
        show = str(user.get("show", "offline") or "offline")
        if show != state["show"]:
            state["show"] = show
            state["status"].setPixmap(
                self._status_icon(show).pixmap(16, 16))
        icon_path = ""
        if self._show_muc_clients:
            icon_path = clients_mod.client_icon_for(
                str(user.get("caps_node") or ""), 16)
        if icon_path != state["client_icon"]:
            state["client_icon"] = icon_path
            client_label = state.get("client")
            if client_label is not None:
                if icon_path:
                    pix = QtGui.QPixmap(icon_path)
                    if not pix.isNull():
                        client_label.setPixmap(pix.scaled(
                            16, 16,
                            QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                            QtCore.Qt.TransformationMode.SmoothTransformation))
                        client_label.show()
                    else:
                        client_label.clear()
                        client_label.hide()
                else:
                    client_label.clear()
                    client_label.hide()
        if self._show_muc_avatars and state.get("avatar") is not None:
            path = str(user.get("avatar_path") or "")
            if refresh_avatars or path != state["avatar_path"]:
                state["avatar_path"] = path
                pix = load_avatar_pixmap(path)
                if not pix.isNull():
                    from stanza_im.include.avatars import rounded_avatar
                    state["avatar"].setPixmap(
                        rounded_avatar(pix, 28, self._avatar_radius))
        state["user"] = user

    def _participant_wheel_font_zoom(self, event) -> bool:
        """Handle a Ctrl+wheel over a participant row; True when consumed."""
        size = wheel_font_size(self._users_list.font(), event)
        if size is None:
            return False
        self._on_participant_font_zoom(size)
        event.accept()
        return True

    def _participant_tooltip(self, user: dict) -> str:
        """Rich-text tooltip for a MUC participant row."""
        from stanza_im.include.utils import escape_html
        nick = user.get("nick", "")
        caps_node = str(user.get("caps_node") or "")
        icon = (clients_mod.client_icon_for(caps_node, 16)
                if self._show_muc_clients else "")
        prefix = f'<img src="{icon}" width="16" height="16"> ' if icon else ""
        lines = [f"{prefix}<b>{escape_html(nick)}</b>"]
        real_jid = user.get("real_jid", "")
        if real_jid:
            lines.append(f"{tr('tooltip_real_jid')}: {escape_html(real_jid)}")
        # Client name: the XEP-0092 answer first, then the XEP-0115 caps
        # mapping (the same fallback the roster tooltip uses).
        client = user.get("client", "")
        if not client:
            found = clients_mod.find_client(caps_node)
            client = found[0] if found else ""
        if client:
            lines.append(f"{tr('tooltip_client')}: {escape_html(client)}")
        role = user.get("role", "")
        if role:
            label = tr(f"muc_role_{role}")
            lines.append(f"{tr('tooltip_role')}: {escape_html(label)}")
        affiliation = user.get("affiliation", "")
        if affiliation:
            label = tr(f"muc_affiliation_{affiliation}")
            lines.append(f"{tr('tooltip_affiliation')}: {escape_html(label)}")
        hats = user.get("hats") or []
        if hats:
            from stanza_im.include import hats as hats_mod
            chips = []
            for hat in hats:
                title = str(hat.get("title") or hat.get("uri") or "")
                if not title:
                    continue
                color = hats_mod.hue_to_color(hat.get("hue"), 85.0, 42.0)
                style = f"color:{color};" if color else ""
                chips.append(
                    f'<span style="{style}">{escape_html(title)}</span>')
            if chips:
                lines.append(f"{tr('tooltip_hats')}: " + ", ".join(chips))
        status = user.get("status", "")
        if status:
            lines.append("<i>"
                         + escape_html(status).replace("\n", "<br>")
                         + "</i>")
        return "<br>".join(lines)

    def _muc_user_hover(self, nick: str, global_pos: QtCore.QPoint) -> None:
        """Show the rich tooltip once per participant (restart on change)."""
        if nick == self._hovered_participant:
            return
        self._hovered_participant = nick
        self._muc_user_tooltip(nick, global_pos)

    def _muc_user_tooltip(self, nick: str, global_pos: QtCore.QPoint) -> None:
        tooltip_mod.hide()
        user = next((u for u in self._users if u.get("nick", "") == nick),
                    None)
        if user is None:
            return
        html = self._participant_tooltip(user)
        avatar = user.get("avatar_path", "") or None
        if html:
            tooltip_mod.show(global_pos, html, avatar)

    def _muc_user_leave(self) -> None:
        tooltip_mod.hide()
        self._hovered_participant = ""

    def _on_muc_user_double_clicked(self, item: QtWidgets.QListWidgetItem):
        nick = item.data(QtCore.Qt.ItemDataRole.UserRole)
        if nick:
            self.participant_clicked.emit(self.jid, str(nick))

    def _on_muc_context_menu(self, position: QtCore.QPoint):
        item = self._users_list.itemAt(position)
        if not item:
            return
        nick = item.data(QtCore.Qt.ItemDataRole.UserRole)
        if nick:
            self.participant_context_requested.emit(
                self.jid, str(nick),
                self._users_list.viewport().mapToGlobal(position))

    @staticmethod
    def _status_icon(show: str):
        try:
            from stanza_im.ui.icons import icons
            if icons is not None:
                return QtGui.QIcon(icons.get_status_icon(show))
        except Exception:
            pass
        return QtGui.QIcon()

    @staticmethod
    def _chat_icon(filename: str) -> QtGui.QIcon:
        path = find_icon(filename)
        return QtGui.QIcon(path) if path else QtGui.QIcon()

    @staticmethod
    def _call_icon() -> QtGui.QIcon:
        for candidate in (find_icon("call.svg"),
                          find_icon("call.png"),
                          os.path.join(IMAGES_DIR, "22x22", "emotes",
                                       "phone.png"),
                          os.path.join(IMAGES_DIR, "16x16", "emotes",
                                       "phone.png"),
                          os.path.join(ACTIONS_DIR_22, "message.png")):
            pix = QtGui.QPixmap(candidate) if candidate else QtGui.QPixmap()
            if not pix.isNull():
                return QtGui.QIcon(pix)
        return QtGui.QIcon()

    @staticmethod
    def _muji_active_icon() -> QtGui.QIcon:
        for candidate in (find_icon("call-accept.svg"),
                          find_icon("call-accept.png"),
                          find_icon("call.svg"),
                          find_icon("call.png")):
            pix = QtGui.QPixmap(candidate)
            if not pix.isNull():
                return QtGui.QIcon(pix)
        return QtGui.QIcon()

    def set_call_support(self, audio: bool, video: bool) -> None:
        """Enable the call menu according to the peer's capabilities."""
        self._call_btn.setEnabled(bool(audio or video))
        self._call_audio_action.setEnabled(bool(audio))
        self._call_video_action.setEnabled(bool(video))

    def set_muji_support(self, enabled: bool) -> None:
        """Enable the Muji call menu on a MUC tab (aiortc availability)."""
        if not self.is_muc:
            return
        self._call_btn.setEnabled(bool(enabled))
        self._call_audio_action.setEnabled(bool(enabled))
        self._call_video_action.setEnabled(bool(enabled))

    def set_omemo_support(self, visible: bool,
                          peer_supported: bool = False) -> None:
        """Show the OMEMO lock button (when OMEMO is available) and gate the
        "OMEMO" mode entry on the peer advertising support."""
        self._omemo_supported = bool(peer_supported)
        self._omemo_btn.setVisible(bool(visible))
        self._omemo_on_action.setEnabled(bool(peer_supported))
        if not peer_supported:
            self._omemo_on_action.setToolTip(tr("omemo_peer_unsupported"))
        else:
            self._omemo_on_action.setToolTip("")
        self._update_omemo_icon()

    def set_omemo_mode(self, mode: str) -> None:
        """Reflect the chat's encryption mode on the lock/shield buttons."""
        self._omemo_mode = "omemo" if mode == "omemo" else "off"
        self._update_omemo_icon()
        self._omemo_off_action.setChecked(self._omemo_mode == "off")
        self._omemo_on_action.setChecked(self._omemo_mode == "omemo")
        self._omemo_shield_btn.setVisible(self._omemo_mode == "omemo")

    def omemo_mode(self) -> str:
        return self._omemo_mode

    def _update_omemo_icon(self) -> None:
        icon = "lock.svg" if self._omemo_mode == "omemo" else "lock-open.svg"
        self._omemo_btn.setIcon(self._chat_icon(icon))

    def set_pm_peer_available(self, available: bool) -> None:
        """Mark whether a MUC PM peer is still in the room.

        An occupant who left cannot receive a private message (the room would
        reject or silently drop it), so show a persistent banner and disable
        sending until they return.
        """
        self._pm_peer_available = bool(available)
        self._pm_offline_label.setText(
            tr("pm_peer_left_notice") if not self._pm_peer_available else "")
        self._pm_offline_label.setVisible(
            self._pm_mode and not self._pm_peer_available)
        self._send_btn.setEnabled(
            not self._pm_mode or self._pm_peer_available)

    def set_pm_mode(self, real_jid: str = "") -> None:
        """A conference private chat: keep only the features that work.

        Jingle (calls, whiteboard, P2P files) is not routable to a MUC
        occupant JID; HTTP Upload, text, reactions, replies and the participant
        vCard do work.  The HTTP Upload entry stays in the file menu.
        """
        self._pm_mode = True
        self._pm_real_jid = str(real_jid or "")
        for button in (self._whiteboard_btn, self._call_btn,
                       self._attention_btn, self._omemo_btn,
                       self._omemo_shield_btn):
            button.setVisible(False)
        for action in (getattr(self, "_send_p2p_action", None),
                       getattr(self, "_send_p2p_ibb_action", None)):
            if action is not None:
                action.setVisible(False)

    def set_attention_enabled(self, plugin_active: bool,
                              peer_supports: bool) -> None:
        if self._pm_mode:
            plugin_active = False
        """Show the XEP-0224 bell while the plugin is active and gate it on
        the peer advertising ``urn:xmpp:attention:0``."""
        visible = bool(plugin_active) and not self.is_muc
        self._attention_btn.setVisible(visible)
        self._attention_btn.setEnabled(visible and bool(peer_supports))

    def set_muc_admin(self, can_manage: bool) -> None:
        """Enable the room-management button (owner/admin only)."""
        if not self.is_muc:
            return
        self._config_btn.setEnabled(bool(can_manage))

    def set_voice_request(self, visible: bool, enabled: bool) -> None:
        """Show/enable the 'Ask for voice' button (visitor in a moderated room)."""
        if not self.is_muc:
            return
        self._voice_btn.setVisible(bool(visible))
        self._voice_btn.setEnabled(bool(visible and enabled))

    def set_moderation_enabled(self, enabled: bool) -> None:
        """Offer the XEP-0425 moderation action for this MUC tab."""
        if not self.is_muc:
            return
        enabled = bool(enabled)
        if enabled == self._moderation_enabled:
            return
        self._moderation_enabled = enabled
        view = self._view
        setter = getattr(view, "set_moderation_enabled", None)
        if callable(setter):
            try:
                setter(enabled)
                return
            except (AttributeError, RuntimeError):
                logger.debug("Could not update moderation in place",
                             exc_info=True)
        # Compatibility fallback for a view without the in-place API.
        self.rerender_messages()

    def set_muji_active(self, active: bool, video: bool = False) -> None:
        """Reflect a live conference in the call button icon and tooltip."""
        if not self.is_muc:
            return
        if active:
            self._call_btn.setIcon(self._muji_active_icon())
            key = "muji_active_video" if video else "muji_active_audio"
            self._call_btn.setToolTip(tr(key))
        else:
            self._call_btn.setIcon(self._call_icon_idle)
            self._call_btn.setToolTip(self._call_tip_idle)

    def _set_input_height(self, height: int):
        height = max(40, min(240, int(height)))
        if height != self._input_height:
            self._input_height = height
            self._input.setFixedHeight(height)
            self._send_btn.setFixedHeight(height)
            self.input_height_changed.emit(self.jid, height)

    def _choose_file_send(self, method: str):
        from PyQt6.QtWidgets import QFileDialog
        paths, _filter = QFileDialog.getOpenFileNames(self,
                                                      tr("chat_send_file"))
        paths = [p for p in (paths or []) if p]
        if paths:
            self.files_upload_requested.emit(self.jid, paths, method)

    def dragEnterEvent(self, event):
        if self._local_drop_paths(event):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if self._local_drop_paths(event):
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = self._local_drop_paths(event)
        if paths:
            self.files_upload_requested.emit(self.jid, paths, "http")
        event.acceptProposedAction()

    def _handle_pasted_image(self) -> bool:
        """Ctrl+V in the input: if the clipboard holds an image, offer it as
        a chat file upload (same flow as drag-and-drop).  Returns True when
        the paste was consumed as an image."""
        clipboard = QtGui.QGuiApplication.clipboard()
        mime = clipboard.mimeData()
        if not mime or not mime.hasImage():
            return False
        image = clipboard.image()
        path = self._clipboard_image_to_tempfile(image)
        if not path:
            return False
        self.files_upload_requested.emit(self.jid, [path], "pasted-image")
        return True

    @staticmethod
    def _clipboard_image_to_tempfile(image: QtGui.QImage) -> str | None:
        """Save a clipboard image to a throwaway PNG for upload."""
        fd, path = tempfile.mkstemp(prefix="stanza-paste-", suffix=".png")
        os.close(fd)
        ok = False
        try:
            ok = bool(image.save(path, "PNG"))
        finally:
            if not ok:
                try:
                    os.remove(path)
                except OSError:
                    pass
        return path if ok else None

    @staticmethod
    def _bookmark_icon():
        try:
            from stanza_im.ui.icons import icons
            if icons is not None:
                return QtGui.QIcon(icons.get_category_icon("bookmarks"))
        except Exception:
            pass
        return QtGui.QIcon()

    # ── Misc API ──────────────────────────────────────────────────

    def set_show_avatars(self, show: bool):
        show = bool(show)
        if show == self._show_avatars:
            return
        self._show_avatars = show
        self._clear_icon_cache()

    def set_participant_font(self, family: str = "", size: int = 0):
        """Set the MUC participant sidebar font (empty = system default)."""
        value = (family or "", int(size or 0))
        base = QtGui.QFont(QtWidgets.QApplication.font())
        if family:
            base.setFamily(family)
        if size > 0:
            base.setPointSize(int(size))
        current = self._users_list.font()
        unchanged = (value == self._participant_font
                     and current.family() == base.family()
                     and (size <= 0 or current.pointSize() == int(size)))
        self._participant_font = value
        if unchanged:
            # Re-applied on every tab activation; only a real change needs the
            # row heights (and therefore a rebuild) updated.
            return
        self._users_list.setFont(base)
        for state in getattr(self, "_muc_rows", {}).values():
            state["label"].set_participant_font(base)
        if self.is_muc:
            self._render_muc_users()

    def _on_participant_font_zoom(self, size: int) -> None:
        """Ctrl+wheel over the participant list: change only the size."""
        family, old = self._participant_font
        if int(size) == old:
            return
        self.set_participant_font(family, int(size))
        self.participant_font_zoom_requested.emit(int(size))

    def set_subject_font(self, family: str = "", size: int = 0):
        """Set the MUC subject header font ("Subject:" + the topic text)."""
        self._subject_font = (family or "", int(size or 0))
        base = QtGui.QFont(QtWidgets.QApplication.font())
        if family:
            base.setFamily(family)
        if size > 0:
            base.setPointSize(int(size))
        if getattr(self, "_subject_btn", None) is not None:
            self._subject_btn.setFont(base)
        if getattr(self, "_subject_edit", None) is not None:
            self._subject_edit.setFont(base)

    def _on_subject_font_zoom(self, size: int) -> None:
        """Ctrl+wheel over the subject header: change only the size."""
        family, old = self._subject_font
        if int(size) == old:
            return
        self.set_subject_font(family, int(size))
        self.subject_font_zoom_requested.emit(int(size))

    def set_input_font(self, family: str = "", size: int = 0):
        """Set the message input font (empty = application font)."""
        self._input_font = (family or "", int(size or 0))
        base = QtGui.QFont(QtWidgets.QApplication.font())
        if family:
            base.setFamily(family)
        if size > 0:
            base.setPointSize(int(size))
        self._input.setFont(base)

    def set_spellcheck(self, service) -> None:
        """Apply the optional spell-check service to the input."""
        self._spellcheck_service = service
        self._input.set_spellcheck(service)

    def _on_input_font_zoom(self, size: int) -> None:
        """Ctrl+wheel over the input: change only the size."""
        family, old = getattr(self, "_input_font", ("", 0))
        if int(size) == old:
            return
        self.set_input_font(family, int(size))
        self.input_font_zoom_requested.emit(int(size))

    def reapply_fonts(self) -> None:
        """Re-apply the configured chat fonts after a stylesheet re-polish.

        A non-empty application stylesheet (the menu/tab/selector/tooltip fonts
        in ``MainWindow._apply_widget_fonts``) makes Qt re-resolve the font of
        widgets without their own stylesheet when they are shown or
        re-polished, resetting the input, MUC subject and participant fonts to
        the application default.  Re-applying restores the configured values.
        """
        self.set_input_font(*self._input_font)
        if getattr(self, "_subject_btn", None) is not None:
            self.set_subject_font(*self._subject_font)
        users = getattr(self, "_users_list", None)
        if users is not None:
            family, size = self._participant_font
            if size <= 0 or users.font().pointSize() != int(size):
                self.set_participant_font(family, size)

    def showEvent(self, event) -> None:
        """Re-apply fonts and replay an anchor parked while the tab was hidden."""
        super().showEvent(event)
        self.reapply_fonts()
        self._replay_pending_anchor()
        self._refresh_day_if_needed()

    def _refresh_day_if_needed(self) -> bool:
        """Re-render once when an open tab is shown on a later local day.

        Timestamp labels depend on the current local date: yesterday's rows
        carry a full date.  A tab that stayed open across midnight is refreshed
        only when it is shown again (not by a background timer), so an idle
        conversation is not re-rendered on every midnight.
        """
        if (self.__dict__.get("_released", False)
                or self.__dict__.get("_suspended", False)):
            return False
        rendered = str(self.__dict__.get("_rendered_day") or "")
        if not rendered or self.anchor_restore_pending():
            return False
        if self.__dict__.get("_unread_resolving", False):
            return False
        from stanza_im.include.utils import local_today
        today = local_today()
        if rendered == today:
            return False
        logger.debug("RENDER[day-change] jid=%s old=%s new=%s",
                     self.jid, rendered, today)
        self._render_all("day-change")
        return True

    def _replay_pending_anchor(self) -> None:
        """Retry a read-anchor restore once the tab is actually visible.

        ``set_history`` can schedule the restore before the QTabWidget shows
        the page; the WebEngine document is still empty and the scroll request
        is parked.  Without a retry from ``showEvent`` the first open of an
        unread conversation stayed at the bottom (the second open worked
        because the history was already loaded).
        """
        if self._released or not self._unread_boundary:
            return
        if not (self._restore_anchor or self.anchor_restore_pending()):
            return
        if not self._restore_anchor:
            anchor = dict(self._unread_boundary)
            if not (anchor.get("ref") or anchor.get("ts")):
                entry = self._first_unread_entry()
                if entry is not None:
                    anchor = {
                        "ref": self._reply_target_id(entry),
                        "ts": str(entry.get("timestamp") or ""),
                        "sid": str(entry.get("stanza_id")
                                   or entry.get("archive_id") or ""),
                    }
            self._restore_anchor = anchor
        if not (self._restore_anchor.get("ref")
                or self._restore_anchor.get("ts")):
            return
        logger.debug("ANCHOR[shown] jid=%s ref=%r ts=%r", self.jid,
                     self._restore_anchor.get("ref"),
                     self._restore_anchor.get("ts"))
        self._schedule_anchor_restore()
        QtCore.QTimer.singleShot(2500, self._anchor_watchdog)

    def _on_splitter_moved(self, _pos: int, _index: int) -> None:
        if self.is_muc:
            self.participant_width_changed.emit(self._users_panel.width())

    def set_participant_width(self, width: int) -> None:
        """Size the MUC sidebar to *width* px (0 = keep the default)."""
        width = int(width or 0)
        if width <= 0:
            return
        total = max(self._content_splitter.width(), width + 200)
        self._content_splitter.setSizes([total - width, width])

    def set_muc_participant_options(self, show_avatars: bool = True,
                                    show_clients: bool = True) -> None:
        """Toggle participant avatars / client icons in the MUC sidebar."""
        show_avatars = bool(show_avatars)
        show_clients = bool(show_clients)
        if (show_avatars == self._show_muc_avatars
                and show_clients == self._show_muc_clients):
            return
        self._show_muc_avatars = show_avatars
        self._show_muc_clients = show_clients
        if self.is_muc:
            self._render_muc_users()

    def set_avatar_radius(self, radius_pct: int) -> None:
        """Set the avatar rounding for the sidebar and the message avatars."""
        radius = max(0, min(100, int(radius_pct or 0)))
        if radius == self._avatar_radius:
            return
        self._avatar_radius = radius
        self._clear_icon_cache()
        try:
            self._view.set_avatar_radius(radius)
        except AttributeError:
            pass
        self._rounded_avatar_cache.clear()
        self.refresh_avatars()
        if self.is_muc:
            self._render_muc_users()

    def set_colored_muc_nicks(self, enabled: bool):
        """Toggle per-participant colorized nicknames in this MUC tab."""
        enabled = bool(enabled)
        if enabled == self._colored_muc_nicks:
            return
        self._colored_muc_nicks = enabled
        if self.is_muc:
            self._refresh_nick_colors()
            self._render_muc_users()
            self._render_all("colored-nicks")

    def _sender_color(self, entry: dict) -> str:
        """Return the color for the sender nick of a message (MUC only)."""
        if not (self.is_muc and self._colored_muc_nicks):
            return ""
        nick = entry.get("sender", "")
        for user in self._users:
            if self._same_nick(user.get("nick", ""), nick):
                return self._nick_colors.color_for(
                    self._user_color_key(user))
        return self._nick_colors.color_for(self._color_key(nick))

    def _user_hats(self, entry: dict) -> list:
        """Return the XEP-0317 hats worn by the message sender (MUC only).

        Empty when the "show hats in chat" option is off; the participant
        tooltip reads the raw hats independently, so it still lists them.
        """
        if not self.is_muc or not self._show_muc_hats:
            return []
        nick = entry.get("sender", "")
        for user in self._users:
            if self._same_nick(user.get("nick", ""), nick):
                return list(user.get("hats") or [])
        return []

    def set_muc_hats_visible(self, visible: bool) -> None:
        """Toggle the XEP-0317 hat chips under messages in a MUC tab."""
        visible = bool(visible)
        if visible == self._show_muc_hats:
            return
        self._show_muc_hats = visible
        if self.is_muc:
            self._render_all("muc-hats")

    def _color_key(self, nick: str, real_jid: str = "") -> str:
        key = normalize_nick(nick or "")
        if real_jid:
            key = f"{key}|{real_jid}"
        return key

    def _user_color_key(self, user: dict) -> str:
        return self._color_key(user.get("nick", ""),
                               user.get("real_jid", ""))

    def _refresh_nick_colors(self) -> None:
        """Rebuild the nick color map for currently present users."""
        active = set()
        for user in self._users:
            key = self._user_color_key(user)
            active.add(key)
            self._nick_colors.color_for(key)
        if self._self_nick:
            active.add(normalize_nick(self._self_nick))
            self._nick_colors.color_for(normalize_nick(self._self_nick))
        self._nick_colors.prune(active)

    def set_chat_options(self, options):
        self._send_ctrl_enter = bool(options.get("send_ctrl_enter", False))
        self._confirm_retraction = bool(options.get("confirm_retraction", False))
        self._send_typing_notifications = bool(options.get("send_typing_notifications", True))
        self._send_activity_notifications = bool(options.get("send_activity_notifications", True))
        self._show_status = bool(options.get("show_status", True))
        self._status_label.setVisible(False)
        self._apply_typing_indicator()
        self.set_show_avatars(bool(options.get("show_avatars", True)))
        self._set_input_height(int(options.get("input_height", self._input_height) or 60))
        self.set_text_scale(float(options.get("text_scale", 1.0) or 1.0))

    def set_text_scale(self, factor: float):
        """Re-apply the text-scale factor (reopened tabs keep the zoom)."""
        factor = float(factor or 1.0)
        if factor == self._text_scale:
            return
        self._text_scale = factor
        self._view.set_chat_zoom(self._text_scale)

    def _mark_refs(self, entry: dict) -> set[str]:
        return self._unread_entry_refs(entry)

    def _delivered_for_entry(self, entry: dict) -> bool:
        return bool(entry.get("delivered")
                    or (self._mark_refs(entry)
                        & self.__dict__.get("_delivered_refs", set())))

    def _read_viewers_for(self, entry: dict) -> list[str]:
        viewers = [str(v) for v in (entry.get("read_by") or []) if v]
        for ref in self._mark_refs(entry):
            for viewer in self.__dict__.get("_read_by_refs", {}).get(ref, []):
                if viewer and viewer not in viewers:
                    viewers.append(viewer)
        return viewers

    def _read_state_for(self, entry: dict) -> bool:
        return bool(entry.get("_read_seen") or entry.get("read_by")
                    or (self._mark_refs(entry)
                        & self.__dict__.get("_read_refs", set())))

    def _read_title_for_entry(self, entry: dict) -> str:
        if not self._read_state_for(entry):
            return ""
        viewers = self._read_viewers_for(entry)
        if self.is_muc or entry.get("_read_chat") == "muc":
            title = self._read_receipt_title(
                {"read_by": viewers, "_read_chat": "muc"})
            return title or tr("msg_read_seen")
        return tr("msg_read_seen")

    def mark_delivered(self, message_id: str) -> None:
        if not message_id:
            return
        entry = self._find_message(message_id)
        delivered = self.__dict__.setdefault("_delivered_refs", set())
        if entry is not None:
            refs = self._mark_refs(entry)
            delivered.update(refs)
            entry["delivered"] = True
        else:
            delivered.add(str(message_id))
        self._view.mark_message_delivered(message_id)

    @staticmethod
    def _read_receipt_title(entry: dict) -> str:
        """Tooltip for the session-only XEP-0333 read eye."""
        viewers = [str(v) for v in (entry.get("read_by") or []) if v]
        if not viewers:
            return ""
        chat = entry.get("_read_chat")
        if chat == "muc":
            shown = viewers[:10]
            names = ", ".join(shown)
            if len(viewers) > len(shown):
                names += " " + tr("msg_read_more",
                                  count=len(viewers) - len(shown))
            return tr("msg_read_seen_by", names=names)
        return tr("msg_read_seen")

    def mark_message_read(self, ref: str, viewer: str = "") -> None:
        """Record a XEP-0333 displayed marker for one of our messages.

        The state is deliberately session-only: the server may replay a read
        marker from an older session, but that is not persisted as SQLite
        history metadata.
        """
        entry = self._find_message(ref)
        if entry is None or not self._is_mine(entry):
            return
        viewers = list(entry.get("read_by") or [])
        if viewer and viewer not in viewers:
            viewers.append(viewer)
        entry["read_by"] = viewers
        entry["_read_seen"] = True
        if self.is_muc:
            entry["_read_chat"] = "muc"
        refs = self._mark_refs(entry) | {str(ref)}
        read_refs = self.__dict__.setdefault("_read_refs", set())
        read_by_refs = self.__dict__.setdefault("_read_by_refs", {})
        read_refs.update(refs)
        for item_ref in refs:
            read_by_refs[item_ref] = list(viewers)
        title = self._read_title_for_entry(entry)
        self._view.mark_message_read(ref, title)
        logger.debug("READ[mark] jid=%s ref=%s viewer=%s title=%r",
                     self.jid, ref, viewer, title)

    def refresh_avatar_for_sender(self, sender: str, sender_jid: str,
                                  force: bool = False) -> None:
        """Refresh only messages belonging to a participant avatar update.

        The avatar *file* keeps its path, so the sender JID often does not
        change at all; *force* repaints the messages anyway (a new vCard photo
        for the same occupant).
        """
        self._clear_icon_cache()
        self._qml_snapshot_rev += 1
        changed = False
        for entry in self._history + self._messages:
            if self._same_nick(entry.get("sender", ""), sender):
                if force or entry.get("sender_jid", "") != sender_jid:
                    entry["sender_jid"] = sender_jid
                    changed = True
        if changed:
            self._view.update_sender_avatar(
                sender, self._user_icon("incoming", sender_jid, sender))

    def set_own_jid(self, jid: str) -> None:
        """Remember our own JID (used for the outgoing message avatar)."""
        # The avatar cache is keyed by the bare JID.
        self._own_jid = str(jid or "").split("/", 1)[0]
        self._qml_snapshot_rev += 1
        self._clear_icon_cache()

    def set_own_avatar(self, uri: str) -> None:
        """Set the pre-resolved data-URI of our own avatar (outgoing)."""
        self._own_avatar = str(uri or "")
        self._qml_snapshot_rev += 1
        self._clear_icon_cache()

    def set_peer_avatar(self, uri: str) -> None:
        """Set the peer avatar of a 1:1/private chat (data-URI or path)."""
        self._peer_avatar = str(uri or "")
        self._qml_snapshot_rev += 1
        self._clear_icon_cache()

    def refresh_avatars(self):
        """Update avatar images in place after an avatar cached.

        Covers incoming senders and our own (outgoing) avatar — the account's
        vCard/PEP avatar may arrive after the tabs were rendered.  Drives the
        WebEngine ``img.avatar`` elements directly instead of clearing and
        reloading the whole chat document (which would wedge live rendering if
        the reload fails).
        """
        self._clear_icon_cache()
        self._qml_snapshot_rev += 1
        seen: set[tuple[str, str]] = set()
        for entry in self._history + self._messages:
            sender = entry.get("sender", "")
            direction = entry.get("direction", "")
            if not sender or (sender, direction) in seen:
                continue
            seen.add((sender, direction))
            if direction == "outgoing":
                self._view.update_sender_avatar(
                    sender, self._user_icon("outgoing"))
            else:
                self._view.update_sender_avatar(
                    sender,
                    self._user_icon("incoming", entry.get("sender_jid", ""),
                                    sender))

    def set_bookmarked(self, bookmarked: bool):
        self._bookmarked = bool(bookmarked)
        label = tr("bookmark_remove" if self._bookmarked else "bookmark_add")
        if self._bookmark_action is not None:
            self._bookmark_action.setText(label)
        if getattr(self, "_bookmark_btn", None) is not None:
            self._bookmark_btn.setChecked(self._bookmarked)
            self._bookmark_btn.setToolTip(label)

    def set_subject(self, subjects: list[tuple[str, str]] | None = None):
        """Display the MUC subject in the read-only header field.

        *subjects* is an ordered list of ``(lang, text)`` pairs; the default
        (empty ``lang``) variant wins, otherwise the first non-empty one.
        """
        self._subjects = list(subjects or [])
        text = ""
        for lang, candidate in self._subjects:
            if not lang and candidate:
                text = candidate
                break
        if not text:
            for lang, candidate in self._subjects:
                if candidate:
                    text = candidate
                    break
        self._subject_edit.setText(text)
        # A read-only QLineEdit leaves its cursor at the end after setText(),
        # which scrolls a long subject to its tail.  Keep the header showing
        # the beginning of the topic instead.
        self._subject_edit.deselect()
        self._subject_edit.setCursorPosition(0)

    def _subject_tooltip(self, global_pos: QtCore.QPoint) -> None:
        """Show the MUC subject via the rich tooltip popup."""
        text = self._subject_edit.text().strip()
        if not text:
            tooltip_mod.hide()
            return
        from stanza_im.include.utils import escape_html
        # A long topic must wrap instead of producing a tooltip wider than the
        # screen.
        tooltip_mod.show(global_pos, escape_html(text).replace("\n", "<br>"),
                         wrap=True, max_width=700)

    def reload_theme(self, variant: str = ""):
        self._view.load_theme(variant)
        self._render_all("reload-theme")

    def _typing_indicator_text(self) -> str:
        if not self._typing_active or not self._show_status:
            return ""
        return tr("chat_is_typing", name=self._typing_name)

    def _apply_typing_indicator(self, view=None) -> None:
        view = view if view is not None else self.__dict__.get("_view")
        setter = getattr(view, "set_typing_indicator", None)
        if not callable(setter):
            return
        try:
            setter(self._typing_indicator_text())
        except (AttributeError, RuntimeError, TypeError):
            pass

    def set_typing(self, name: str, is_typing: bool):
        self._typing_active = bool(is_typing)
        self._typing_name = str(name or "")
        self._apply_typing_indicator()

    def set_status_text(self, text: str):
        """Override the header status label (e.g. MUC participant count)."""
        self._status_label.setText(text)

    def clear_messages(self):
        self._view.clear()

    def rerender_messages(self):
        """Re-render history and messages (e.g. preview settings changed)."""
        refresh = getattr(self._view, "refresh_theme", None)
        if callable(refresh):
            refresh()
        self._render_all("rerender-messages")

    def focus_input(self):
        self._input.setFocus()

    def set_input_text(self, text: str):
        """Preload the input with *text* (e.g. an XEP-0147 ?message;body=)."""
        self._input.setPlainText(text or "")
        self.focus_input()
    def set_mds_throttle(self, seconds: int):
        try:
            if hasattr(self._view, 'set_mds_throttle'):
                self._view.set_mds_throttle(seconds)
        except Exception:
            pass

    def set_unread_count(self, count: int) -> bool:
        """Show/refresh the jump button with the conversation's unread count.

        The number is pushed by ``MainWindow`` so it mirrors the roster badge
        and ticks down as messages are seen; the first-unseen click target is
        kept in sync separately by :meth:`_sync_jump_target_from_block`.
        Returns ``True`` only when the count changed.
        """
        try:
            value = max(0, int(count or 0))
        except (TypeError, ValueError):
            value = 0
        if value == self.__dict__.get("_unread_count"):
            return False
        self._unread_count = value
        try:
            self._view.set_unseen_count(value)
        except (AttributeError, RuntimeError):
            pass
        return True

    def set_mention_count(self, count: int) -> bool:
        """Show/refresh the floating ``@`` button with the roster mention count.

        Like the jump count, the number is owned by ``MainWindow`` and ticks
        down as mentions are seen; the local ``_mention_refs`` only drives the
        first-click target.  Returns ``True`` only when the count changed.
        """
        try:
            value = max(0, int(count or 0))
        except (TypeError, ValueError):
            value = 0
        if value == self.__dict__.get("_mention_count"):
            return False
        self._mention_count = value
        try:
            self._view.set_mention_count(value)
        except (AttributeError, RuntimeError):
            pass
        return True

    def _sync_jump_target_from_block(self) -> None:
        """Point the jump button's first click at the first still-unseen message."""
        if (self._released or self._unread_resolving
                or not self._unread_marker_shown):
            return
        try:
            block = self._unread_block_entries(self._ordered_entries())
            seen_ref = str(getattr(self, "_seen_ref", "") or "")
            seen_ts = str(getattr(self, "_seen_ts", "") or "")
            first = ""
            for entry in block:
                refs = self._entry_refs(entry)
                ts = str(entry.get("timestamp") or "")
                if seen_ref and seen_ref in refs:
                    continue
                if seen_ts and ts and ts <= seen_ts:
                    continue
                first = self._reply_target_id(entry)
                break
            self._view.set_unseen_target(first)
        except (AttributeError, RuntimeError):
            pass

    def _reports_seen_allowed(self) -> bool:
        """Whether the view is allowed to advance the seen/read point."""
        checker = getattr(self._view, "reports_seen_allowed", None)
        if callable(checker):
            try:
                return bool(checker())
            except (AttributeError, RuntimeError):
                return False
        return True

    def _on_view_bottom(self) -> None:
        if not self._reports_seen_allowed():
            return
        self._user_scrolled_up = False
        self._bottom_user_requested = True
        if self._tail_refresh_on_focus:
            pending, force = self.take_tail_refresh_on_focus()
            if pending:
                logger.debug("TAIL[resume-bottom] jid=%s force=%s",
                             self.jid, force)
                self.schedule_tail_refresh(0, force=force)

    def _on_last_seen(self, ref: str = "", ts: str = "", sid: str = "",
                      force: bool = False):
        if not self._reports_seen_allowed():
            logger.debug("SEEN[widget] ignored (window minimized/hidden)")
            return
        try:
            ref, ts, sid = str(ref or ""), str(ts or ""), str(sid or "")
            consumer = getattr(self._view, "consume_anchor_move", None)
            self._seen_move_divider = (bool(consumer())
                                       if callable(consumer) else False)
            scrolled_up = self._view.is_scrolled_up()
            if scrolled_up:
                self._user_scrolled_up = True
                if not self.anchor_restore_pending():
                    self._anchor_bottom_snap = False
            same = (ref, ts, sid) == (
                self._last_seen_ref, self._last_seen_ts, self._last_seen_sid)
            not_newer = bool(ts) and bool(self._last_seen_ts) \
                and ts <= self._last_seen_ts
            logger.debug(
                "SEEN[widget] ref=%r ts=%r sid=%r scrolled_up=%s force=%s "
                "same=%s not_newer=%s last_seen=%r seen=%r",
                ref, ts, sid, scrolled_up, force, same, not_newer,
                self._last_seen_ts, self._seen_ts)
            # A view sitting at the newest message is *read*, not partially
            # read: the bottom report owns that transition.  Skipping here also
            # stops the transient "at the bottom" position during an anchor
            # restore from advancing the seen point to the newest message.
            # A view that *claims* to be at the bottom but reports an older
            # row (after a mention/quote jump) is only partially read; a false
            # atBottom must not freeze the mention counter.
            if not scrolled_up and not force:
                entries = self._ordered_entries()
                newest = entries[-1] if entries else None
                newest_ts = str((newest or {}).get("timestamp") or "")
                newest_ref = (self._reply_target_id(newest)
                              if newest is not None else "")
                is_newest = ((ref and newest_ref and ref == newest_ref)
                             or (ts and newest_ts and ts >= newest_ts))
                if not newest or is_newest:
                    self._seen_move_divider = False
                    return
            # Only a forward move is a new "seen" point; scrolling back up or
            # re-showing an already seen message changes nothing, so it must not
            # be re-reported (which would shrink the unread counter again).
            # ``_last_seen_ts`` tracks the highest point ever reported, and it is
            # never moved back, so a return to an earlier message stays ignored.
            if same or not_newer:
                self._seen_move_divider = False
                return
            self._last_seen_ref, self._last_seen_ts, self._last_seen_sid = (
                ref, ts, sid)
            self.set_seen(ref, ts, sid)
            self._sync_jump_target_from_block()
            self._drop_seen_mentions()
            try:
                self.last_seen_changed.emit(ref, ts, sid)
            finally:
                self._seen_move_divider = False
        except Exception:
            logger.debug("SEEN[widget] failed", exc_info=True)

    def _drop_seen_mentions(self) -> None:
        """Forget the mention targets that have already scrolled into view.

        The floating ``@`` number is owned by ``MainWindow``; this only keeps
        the first-click target pointing at the first mention still below the
        seen point.
        """
        if not self._mention_refs or not self._seen_ts:
            return
        kept = []
        for ref in self._mention_refs:
            entry = self._find_message(ref)
            ts = str(entry.get("timestamp") or "") if entry else ""
            if ts and ts <= self._seen_ts:
                continue
            kept.append(ref)
        if len(kept) != len(self._mention_refs):
            logger.debug(
                "MENTION[drop-seen] jid=%s before=%d after=%d seen=%r",
                self.jid, len(self._mention_refs), len(kept), self._seen_ts)
            self._mention_refs = kept
