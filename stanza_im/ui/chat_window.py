"""Chat window — hosts all conversation tabs.

Supports two modes:
- Standalone mode (separate QMainWindow, default)
- Embedded mode (QWidget placed inside MainWindow's splitter)
"""
from __future__ import annotations

import logging

from PyQt6 import QtCore, QtGui, QtWidgets

from stanza_im.include.constants import APP_NAME, find_icon_sized
from stanza_im.include.enumerators import show_to_icon_key
from stanza_im.i18n import tr
from stanza_im.ui.chat_widget import ChatWidget
from stanza_im.ui.chat_themes import ChatThemeFactory

logger = logging.getLogger(__name__)


class _TabStatusIcons(QtWidgets.QWidget):
    """Left-side tab button painting status + optional inline-audio badge."""

    ICON_SIZE = 16
    GAP = 2

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(
            QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(
            QtCore.Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed,
                           QtWidgets.QSizePolicy.Policy.Fixed)
        self._status = QtGui.QPixmap()
        self._speaker = QtGui.QPixmap()
        self._update_size()

    def set_icons(self, status: QtGui.QPixmap,
                  speaker: QtGui.QPixmap) -> None:
        self._status = status if status is not None else QtGui.QPixmap()
        self._speaker = speaker if speaker is not None else QtGui.QPixmap()
        self._update_size()
        self.update()

    def status_pixmap(self) -> QtGui.QPixmap:
        return self._status

    def speaker_pixmap(self) -> QtGui.QPixmap:
        return self._speaker

    def has_status(self) -> bool:
        return not self._status.isNull()

    def has_audio_indicator(self) -> bool:
        return not self._speaker.isNull()

    def _update_size(self) -> None:
        width = 0
        if not self._status.isNull():
            width += self.ICON_SIZE
        if not self._speaker.isNull():
            if width:
                width += self.GAP
            width += self.ICON_SIZE
        self.setFixedWidth(width)
        self.setFixedHeight(self.ICON_SIZE)
        self.updateGeometry()

    def sizeHint(self) -> QtCore.QSize:
        return QtCore.QSize(self.width(), self.ICON_SIZE)

    def paintEvent(self, _event) -> None:
        painter = QtGui.QPainter(self)
        x = 0
        if not self._status.isNull():
            painter.drawPixmap(
                QtCore.QRect(x, 0, self.ICON_SIZE, self.ICON_SIZE),
                self._status)
            x += self.ICON_SIZE
        if not self._speaker.isNull():
            if x:
                x += self.GAP
            painter.drawPixmap(
                QtCore.QRect(x, 0, self.ICON_SIZE, self.ICON_SIZE),
                self._speaker)
        painter.end()


class _TabBar(QtWidgets.QTabBar):
    """Custom tab bar with middle-click close and mouse-wheel tab cycling."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setExpanding(False)
        self.setTabsClosable(True)

    def relayout_tab(self, index: int) -> None:
        """Force QTabBar to recalculate one tab after a button width change.

        ``setTabButton``/``updateGeometry`` alone leaves the cached tab rect
        at the old width until the tab text itself changes; setting the same
        text triggers QTabBar's internal layout pass without touching the
        unread caption or tab colours.
        """
        if 0 <= index < self.count():
            self.setTabText(index, self.tabText(index))
            self.updateGeometry()

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.MouseButton.MiddleButton:
            idx = self.tabAt(event.position().toPoint())
            if idx >= 0:
                self.tabCloseRequested.emit(idx)
        super().mousePressEvent(event)

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        idx = self.currentIndex()
        count = self.count()
        if count == 0:
            return
        if delta > 0:
            self.setCurrentIndex((idx - 1) % count)
        else:
            self.setCurrentIndex((idx + 1) % count)


class ChatWindow(QtWidgets.QMainWindow):
    """Window containing all chat tabs.

    In standalone mode this is a separate window.  In embedded mode it
    would be a plain QWidget (subclassed here for compatibility).
    """

    def __init__(self, theme_factory: ChatThemeFactory,
                 muc_theme_factory: ChatThemeFactory | None = None, parent=None,
                 icons=None, embedded: bool = False):
        super().__init__(parent)
        self._theme = theme_factory
        self._muc_theme = muc_theme_factory or theme_factory
        self._icons = icons
        self._embedded = bool(embedded)
        self._tabs: dict[str, ChatWidget] = {}  # jid -> widget
        self._tab_order: list[str] = []         # ordered jid list
        self._tab_title_length = 30
        self._active_jid: str | None = None
        self._previous_jid: str | None = None
        # Most-recently-used other tabs (most recent first); closing the
        # current tab restores the first live entry instead of relying on
        # QTabWidget's positional neighbour fallback.
        self._tab_history: list[str] = []
        self._closing_tab_jid: str | None = None
        self._closing_all_tabs = False
        self._remote_activity: dict[str, str] = {}
        self._tab_status: dict[str, str] = {}   # jid -> latest show
        self._tab_unread: dict[str, tuple[int, int]] = {}  # jid -> (unread, mentions)
        # Shared-QML inline audio state per owner tab: (active, playing).
        self._tab_audio_state: dict[str, tuple[bool, bool]] = {}
        self._tab_audio_owner: str | None = None
        self._tab_status_icons: dict[str, _TabStatusIcons] = {}
        self._tab_speaker_pix = None
        self._last_title: str | None = None
        self._show_unread_in_tabs = True
        self._own_jid = ""
        self._own_avatar = ""
        self._chat_options = {}
        self._qml_host = None
        self._qml_container = None
        self._qml_bound_widget = None
        self._participant_font = ("", 0)
        self._input_font = ("", 0)
        self._subject_font = ("", 0)
        self._colored_muc_nicks = True
        self._avatar_radius = 20
        self._notes_enabled = False
        self._mds_throttle = 3
        self._spellcheck_service = None
        self._muc_participant_options = (True, True)  # avatars, client icons
        self._muc_hats_visible = True                 # XEP-0317 chips in chat
        self._muc_participant_width = 0               # 0 = default width
        self._muc_leave_confirm: Callable[[str], bool] | None = None

        self.setWindowTitle(APP_NAME)
        if self._embedded:
            # Embedded beside the roster: behave as a plain child widget.
            self.setWindowFlags(QtCore.Qt.WindowType.Widget)
            self.setMinimumSize(200, 120)
        else:
            self.setMinimumSize(500, 400)

        # Central widget with tab widget
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        layout = QtWidgets.QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)

        self._tab_widget = QtWidgets.QTabWidget()
        self._tab_widget.setTabBar(_TabBar())
        self._tab_widget.setTabsClosable(True)
        self._tab_widget.setMovable(True)
        self._tab_widget.tabBar().setMovable(True)
        self._tab_widget.tabCloseRequested.connect(self._close_tab)
        self._tab_widget.tabBar().tabMoved.connect(self._on_tab_moved)
        self._tab_widget.currentChanged.connect(self._on_tab_changed)
        tab_bar = self._tab_widget.tabBar()
        tab_bar.setContextMenuPolicy(
            QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        tab_bar.customContextMenuRequested.connect(self._on_tab_context_menu)
        layout.addWidget(self._tab_widget)

        self._install_shortcuts()

    def _install_shortcuts(self):
        """Ctrl+1..9 jump to a tab, Ctrl+W closes the current tab."""
        for i in range(1, 10):
            QtGui.QShortcut(QtGui.QKeySequence(f"Ctrl+{i}"), self,
                            activated=lambda i=i: self._goto_tab(i - 1))
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+W"), self,
                        activated=self._close_current_tab)
        QtGui.QShortcut(QtGui.QKeySequence("Esc"), self,
                        activated=self._on_escape)
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+PgUp"), self,
                        activated=lambda: self._cycle_tab(-1))
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+PgDown"), self,
                        activated=lambda: self._cycle_tab(1))

    def _cycle_tab(self, step: int):
        count = self._tab_widget.count()
        if count > 1:
            self._tab_widget.setCurrentIndex(
                (self._tab_widget.currentIndex() + step) % count)

    def _goto_tab(self, index: int):
        if 0 <= index < self._tab_widget.count():
            self._tab_widget.setCurrentIndex(index)

    def _close_current_tab(self):
        idx = self._tab_widget.currentIndex()
        if idx >= 0:
            self._close_tab(idx)

    def _on_escape(self):
        # Esc collapses the current conference back to the roster without
        # leaving it: the tab is removed but the room stays joined. Other
        # tabs keep the window open; the window hides only when the tab was
        # the last one. 1:1 tabs are closed (same as Ctrl+W).
        widget = self._tab_widget.currentWidget()
        if isinstance(widget, ChatWidget) and widget.is_muc:
            self.close_chat(widget.jid)
            return
        self._close_current_tab()

    # ── Public API ────────────────────────────────────────────────

    def set_embedded(self, embedded: bool) -> None:
        """Switch between standalone window and embedded child widget."""
        embedded = bool(embedded)
        if embedded == self._embedded:
            return
        self._embedded = embedded
        self._last_title = None
        if embedded:
            self.setWindowFlags(QtCore.Qt.WindowType.Widget)
            self.setMinimumSize(200, 120)
        else:
            self.setWindowFlags(QtCore.Qt.WindowType.Window)
            self.setMinimumSize(500, 400)
            if self._tabs:
                self.show()

    def _ensure_qml_host(self):
        """The single QML scene shared by all QML tabs in this window."""
        if self._qml_host is None:
            from stanza_im.ui.chat_view_qml import (
                QML_WINDOW_ROWS, QmlChatView)
            host = QmlChatView(self._theme)
            host.set_window_rows(QML_WINDOW_ROWS)
            signal = getattr(host, "inline_audio_state_changed", None)
            if signal is not None:
                signal.connect(self._on_qml_audio_state_changed)
            # Move the stable container between tabs, never the QQuickWidget
            # itself: reparenting the QQuickWidget can invalidate its RHI
            # surface and crash later in QQuickWidget::event.
            container = QtWidgets.QWidget()
            container.setObjectName("qmlChatHostContainer")
            layout = QtWidgets.QVBoxLayout(container)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)
            layout.addWidget(host)
            self._qml_container = container
            self._qml_host = host
        return self._qml_host

    def _bind_qml_widget(self, widget) -> None:
        if widget is not None and getattr(widget, "_shared_qml", None) is not None:
            if self._qml_bound_widget is widget:
                return
            previous = self._qml_bound_widget
            self._unbind_qml_widget()
            host = widget._shared_qml
            host.set_theme(self._muc_theme if widget.is_muc else self._theme)
            setter = getattr(host, "set_chat_key", None)
            if callable(setter):
                setter(widget.jid)
            if not getattr(widget, "_initial_load_done", False):
                # A brand-new tab has no window yet; do not leave the
                # previous conversation's rows under it while history loads.
                try:
                    host.clear()
                except (AttributeError, RuntimeError):
                    pass
            widget.attach_shared_view(host)
            self._qml_bound_widget = widget
            logger.debug(
                "QML[bind] from=%s to=%s rows=%d",
                getattr(previous, "jid", ""), widget.jid, host._model.rowCount())
        else:
            self._unbind_qml_widget()

    def _unbind_qml_widget(self, unparent: bool = False) -> None:
        widget = self._qml_bound_widget
        self._qml_bound_widget = None
        if widget is None:
            return
        try:
            widget.detach_shared_view(unparent=unparent)
        except (AttributeError, RuntimeError):
            pass
        host = getattr(widget, "_shared_qml", None)
        setter = getattr(host, "set_chat_key", None)
        if callable(setter):
            try:
                setter("")
            except (AttributeError, RuntimeError):
                pass

    def _release_qml_if_idle(self) -> None:
        """Free the shared scene once no QML tab is open any more."""
        if self._qml_host is None:
            return
        if any(getattr(widget, "_shared_qml", None) is not None
               for widget in self._tabs.values()):
            return
        self._stop_qml_audio("")
        self._clear_all_tab_audio_states()
        self._unbind_qml_widget(unparent=True)
        host, self._qml_host = self._qml_host, None
        container, self._qml_container = self._qml_container, None
        try:
            slot = container if container is not None else host
            slot.setParent(None)
            host.shutdown()
            slot.deleteLater()
        except (AttributeError, RuntimeError):
            pass

    def open_chat(self, jid: str, display_name: str,
                  focus: bool = True) -> ChatWidget:
        """Open (or focus) a 1-on-1 chat tab for *jid*."""
        if not isinstance(jid, str) or not jid.strip():
            raise ValueError("A chat target JID is required")
        jid = jid.strip()
        if jid in self._tabs:
            widget = self._tabs[jid]
            widget.set_text_scale(
                float(self._chat_options.get("text_scale", 1.0) or 1.0))
            if focus:
                self._focus_tab(jid)
            return widget

        renderer = str(self._chat_options.get("renderer", "webengine")
                       or "webengine")
        shared_qml = self._ensure_qml_host() if renderer == "qml" else None
        widget = ChatWidget(
            jid, display_name, self._theme, renderer=renderer,
            shared_qml=shared_qml)
        widget.set_chat_options(self._chat_options)
        widget.set_own_jid(self._own_jid)
        widget.set_own_avatar(self._own_avatar)
        widget.set_input_font(*self._input_font)
        widget.set_spellcheck(self._spellcheck_service)
        widget.set_mds_throttle(self._mds_throttle)
        widget.message_sent.connect(self._on_message_sent)
        widget.quick_response_requested.connect(self.quick_response_to_send)
        widget.quick_action_requested.connect(self.quick_action_to_send)
        widget.message_reply_sent.connect(self._on_message_reply_sent)
        widget.message_edit_sent.connect(self._on_message_edit_sent)
        widget.message_retract_sent.connect(self.message_retract_requested)
        widget.message_moderate_sent.connect(self.message_moderate_requested)
        widget.reaction_requested.connect(self.reaction_requested)
        widget.unreaction_requested.connect(self.unreaction_requested)
        widget.reactions_list_requested.connect(self.reactions_list_requested)
        widget.reaction_like_requested.connect(self.reaction_like_requested)
        widget.emoji_picker_requested.connect(
            lambda x, y, w, h, j=widget.jid:
                self.emoji_picker_requested.emit(j, x, y, w, h))
        widget.typing_changed.connect(self.typing_changed)
        widget.bottom_reached.connect(
            lambda j=widget.jid: self.bottom_reached.emit(j))
        widget.last_seen_changed.connect(
            lambda r, t, s, j=widget.jid: self.last_seen.emit(j, r, t, s))
        widget.reaction_seen.connect(self.reaction_seen)
        widget.link_clicked.connect(self.link_clicked)
        widget.xmpp_link_clicked.connect(self.xmpp_link_clicked)
        widget.clear_history_requested.connect(self.clear_history_requested)
        widget.history_requested.connect(self.history_requested)
        widget.server_history_requested.connect(self.server_history_requested)
        widget.bookmark_toggled.connect(self.bookmark_toggled)
        widget.set_subject_requested.connect(self.set_subject_requested)
        widget.nick_change_requested.connect(self.nick_change_requested)
        widget.participant_clicked.connect(self.participant_clicked)
        widget.participant_context_requested.connect(
            self.participant_context_requested)
        widget.vcard_requested.connect(self.vcard_requested)
        widget.whiteboard_requested.connect(self.whiteboard_requested)
        widget.files_upload_requested.connect(self.files_upload_requested)
        widget.input_height_changed.connect(self._on_widget_input_height_changed)
        widget.input_font_zoom_requested.connect(self.input_font_zoom_requested)
        widget.participant_font_zoom_requested.connect(
            self.participant_font_zoom_requested)
        widget.subject_font_zoom_requested.connect(
            self.subject_font_zoom_requested)
        widget.text_scale_changed.connect(self._on_widget_text_scale_changed)
        widget.media_view_requested.connect(self.media_view_requested)
        widget.media_gallery_requested.connect(self.media_gallery_requested)
        widget.image_load_requested.connect(self.image_load_requested)
        widget.media_save_requested.connect(self.media_save_requested)
        widget.media_copy_requested.connect(self.media_copy_requested)
        widget.share_requested.connect(self.share_requested)
        widget.note_requested.connect(self.note_requested)
        widget.anchor_settled.connect(self.anchor_settled.emit)
        widget.viewport_settled.connect(self.viewport_settled.emit)
        widget.bookmark_jid_requested.connect(self.bookmark_jid_requested)
        widget.add_contact_jid_requested.connect(self.add_contact_jid_requested)
        widget.geo_view_requested.connect(self.geo_view_requested)
        widget.geo_message_corrected.connect(self.geo_message_corrected)
        widget.call_requested.connect(self.call_requested)
        widget.attention_ping_requested.connect(self.attention_ping_requested)
        widget.omemo_mode_requested.connect(self.omemo_mode_requested)
        widget.omemo_devices_requested.connect(self.omemo_devices_requested)
        idx = self._tab_widget.addTab(widget, self._tab_caption(widget))
        self._tab_widget.setTabToolTip(idx, jid)
        self._tabs[jid] = widget
        widget.set_notes_enabled(self._notes_enabled)
        self._tab_order.append(jid)
        self._apply_tab_icon(jid)
        self._apply_tab_unread(jid)
        if focus:
            self._tab_widget.setCurrentIndex(idx)
            self._raise_window(jid)
            self._update_title()
            widget.focus_input()
        return widget

    def open_groupchat(self, room: str, nick: str, display_name: str) -> ChatWidget:
        """Open (or focus) a MUC chat tab."""
        if room in self._tabs:
            widget = self._tabs[room]
            widget.set_text_scale(
                float(self._chat_options.get("text_scale", 1.0) or 1.0))
            self._focus_tab(room)
            return widget

        renderer = str(self._chat_options.get("renderer", "webengine")
                       or "webengine")
        shared_qml = self._ensure_qml_host() if renderer == "qml" else None
        widget = ChatWidget(
            room, display_name, self._muc_theme, is_muc=True,
            renderer=renderer, shared_qml=shared_qml)
        widget.set_chat_options(self._chat_options)
        widget.set_own_jid(self._own_jid)
        widget.set_own_avatar(self._own_avatar)
        widget.set_input_font(*self._input_font)
        widget.set_spellcheck(self._spellcheck_service)
        widget.set_mds_throttle(self._mds_throttle)
        widget.set_participant_font(*self._participant_font)
        widget.set_subject_font(*self._subject_font)
        widget.set_muc_participant_options(*self._muc_participant_options)
        widget.set_avatar_radius(self._avatar_radius)
        widget.set_muc_hats_visible(self._muc_hats_visible)
        widget.set_participant_width(self._muc_participant_width)
        widget.participant_width_changed.connect(
            self.participant_width_changed.emit)
        widget.set_colored_muc_nicks(self._colored_muc_nicks)
        widget.message_sent.connect(self._on_groupchat_message_sent)
        widget.quick_response_requested.connect(self.quick_response_to_send)
        widget.quick_action_requested.connect(self.quick_action_to_send)
        widget.message_reply_sent.connect(self._on_groupchat_message_reply_sent)
        widget.message_edit_sent.connect(
            self._on_groupchat_message_edit_sent)
        widget.message_retract_sent.connect(self.message_retract_requested)
        widget.message_moderate_sent.connect(self.message_moderate_requested)
        widget.reaction_requested.connect(self.reaction_requested)
        widget.unreaction_requested.connect(self.unreaction_requested)
        widget.reactions_list_requested.connect(self.reactions_list_requested)
        widget.reaction_like_requested.connect(self.reaction_like_requested)
        widget.emoji_picker_requested.connect(
            lambda x, y, w, h, j=widget.jid:
                self.emoji_picker_requested.emit(j, x, y, w, h))
        widget.typing_changed.connect(self.typing_changed)
        widget.bottom_reached.connect(
            lambda j=widget.jid: self.bottom_reached.emit(j))
        widget.last_seen_changed.connect(
            lambda r, t, s, j=widget.jid: self.last_seen.emit(j, r, t, s))
        widget.reaction_seen.connect(self.reaction_seen)
        widget.link_clicked.connect(self.link_clicked)
        widget.xmpp_link_clicked.connect(self.xmpp_link_clicked)
        widget.clear_history_requested.connect(self.clear_history_requested)
        widget.history_requested.connect(self.history_requested)
        widget.server_history_requested.connect(self.server_history_requested)
        widget.bookmark_toggled.connect(self.bookmark_toggled)
        widget.set_subject_requested.connect(self.set_subject_requested)
        widget.nick_change_requested.connect(self.nick_change_requested)
        widget.participant_clicked.connect(self.participant_clicked)
        widget.participant_context_requested.connect(
            self.participant_context_requested)
        widget.vcard_requested.connect(self.vcard_requested)
        widget.whiteboard_requested.connect(self.whiteboard_requested)
        widget.files_upload_requested.connect(self.files_upload_requested)
        widget.input_height_changed.connect(self._on_widget_input_height_changed)
        widget.input_font_zoom_requested.connect(self.input_font_zoom_requested)
        widget.participant_font_zoom_requested.connect(
            self.participant_font_zoom_requested)
        widget.subject_font_zoom_requested.connect(
            self.subject_font_zoom_requested)
        widget.text_scale_changed.connect(self._on_widget_text_scale_changed)
        widget.media_view_requested.connect(self.media_view_requested)
        widget.media_gallery_requested.connect(self.media_gallery_requested)
        widget.image_load_requested.connect(self.image_load_requested)
        widget.media_save_requested.connect(self.media_save_requested)
        widget.media_copy_requested.connect(self.media_copy_requested)
        widget.share_requested.connect(self.share_requested)
        widget.note_requested.connect(self.note_requested)
        widget.anchor_settled.connect(self.anchor_settled.emit)
        widget.viewport_settled.connect(self.viewport_settled.emit)
        widget.bookmark_jid_requested.connect(self.bookmark_jid_requested)
        widget.add_contact_jid_requested.connect(self.add_contact_jid_requested)
        widget.geo_view_requested.connect(self.geo_view_requested)
        widget.geo_message_corrected.connect(self.geo_message_corrected)
        widget.muji_call_requested.connect(self.muji_call_requested)
        widget.muc_config_requested.connect(self.muc_config_requested)
        widget.voice_requested.connect(self.voice_requested)
        widget.omemo_mode_requested.connect(self.omemo_mode_requested)
        widget.omemo_devices_requested.connect(self.omemo_devices_requested)
        idx = self._tab_widget.addTab(widget, self._tab_caption(widget))
        self._tab_widget.setTabToolTip(idx, room)
        self._tabs[room] = widget
        widget.set_notes_enabled(self._notes_enabled)
        self._tab_order.append(room)
        self._apply_tab_icon(room)
        self._tab_widget.setCurrentIndex(idx)
        self._raise_window(room)
        self._update_title()
        widget.focus_input()
        return widget

    def get_chat(self, jid: str) -> ChatWidget | None:
        return self._tabs.get(jid)

    def _prune_tab_history(self) -> None:
        """Drop closed/duplicate entries and keep ``_previous_jid`` current."""
        current = self._active_jid
        seen = {current} if current else set()
        kept = []
        for candidate in self._tab_history:
            if (candidate in self._tabs and candidate != current
                    and candidate not in seen):
                seen.add(candidate)
                kept.append(candidate)
        self._tab_history = kept
        self._previous_jid = kept[0] if kept else None

    def _remember_tab_activation(self, previous: str | None,
                                 current: str | None) -> None:
        """Update the MRU tab history for a real activation change."""
        history = [jid for jid in self._tab_history if jid != current]
        closing = self.__dict__.get("_closing_tab_jid")
        if closing:
            history = [jid for jid in history if jid != closing]
        if (previous and previous != closing and previous != current
                and previous in self._tabs):
            history = [jid for jid in history if jid != previous]
            history.insert(0, previous)
        self._tab_history = history
        self._active_jid = current
        self._prune_tab_history()

    def _close_history_target(self, jid: str) -> str | None:
        """The previously active live tab to restore after closing *jid*."""
        self._prune_tab_history()
        for candidate in self._tab_history:
            if candidate != jid and candidate in self._tabs:
                return candidate
        return None

    def close_chat(self, jid: str) -> None:
        self._stop_qml_audio(jid)
        self._clear_tab_audio_state(jid)
        self._remote_activity.pop(jid, None)
        self._tab_unread.pop(jid, None)
        if jid in self._tabs:
            widget = self._tabs[jid]
            was_current = self._tab_widget.currentWidget() is widget
            closing_all = bool(self.__dict__.get("_closing_all_tabs"))
            target = None
            if was_current and not closing_all:
                target = self._close_history_target(jid)
            self._closing_tab_jid = jid
            try:
                if target is not None:
                    target_widget = self._tabs.get(target)
                    target_idx = (self._tab_widget.indexOf(target_widget)
                                  if target_widget is not None else -1)
                    if target_idx >= 0:
                        # Switch first: QML bind/resume moves the shared scene
                        # to the previous active tab, and the closing tab is
                        # now a non-current removal below.
                        self._tab_widget.setCurrentIndex(target_idx)
                if self._qml_bound_widget is widget:
                    self._unbind_qml_widget(unparent=True)
                widget.detach()
                idx = self._tab_widget.indexOf(widget)
                if idx >= 0:
                    self._drop_tab_status_widget(
                        self._tab_widget.tabBar(), idx, jid,
                        self._tab_status_icons)
                    self._tab_widget.removeTab(idx)
                # removeTab leaves the page widget parented to the tab widget's
                # internal stack; without an explicit delete a closed
                # conversation (and its QWebEngineView/page) would stay alive
                # for the app's lifetime.
                widget.setParent(None)
                widget.deleteLater()
                del self._tabs[jid]
                self._tab_order = [j for j in self._tab_order if j != jid]
                if self._active_jid == jid:
                    self._active_jid = None
                self._prune_tab_history()
                self._release_qml_if_idle()
            finally:
                self._closing_tab_jid = None
        if not self._tabs and not self._embedded:
            self.hide()
        self._update_title()

    def close_all(self) -> None:
        """Close every open chat tab (e.g. on logout/account switch)."""
        self._closing_all_tabs = True
        try:
            for jid in list(self._tabs):
                self.close_chat(jid)
        finally:
            self._closing_all_tabs = False
            self._tab_history.clear()
            self._previous_jid = None
            self._active_jid = None
            self._closing_tab_jid = None
            self._tab_audio_state.clear()
            self._tab_audio_owner = None
            self._tab_status_icons.clear()

    def has_chat(self, jid: str) -> bool:
        return jid in self._tabs

    def tabs(self) -> list[str]:
        """JIDs of every open (possibly suspended) tab, in no order."""
        return list(self._tabs.keys())

    def suspend_tab(self, jid: str) -> bool:
        """Unload an inactive tab's view; never the current tab."""
        if jid == self.current_jid():
            return False
        widget = self._tabs.get(jid)
        if widget is None:
            return False
        return widget.suspend()

    def resume_tab(self, jid: str) -> bool:
        widget = self._tabs.get(jid)
        if widget is None:
            return False
        self._bind_qml_widget(widget)
        self._resume_widget(widget)
        return True

    def is_suspended(self, jid: str) -> bool:
        widget = self._tabs.get(jid)
        return bool(widget is not None and getattr(widget, "suspended", False))

    def _resume_widget(self, widget) -> None:
        """Wake a suspended tab and re-apply the window-level options."""
        if (not getattr(widget, "suspended", False)
                and getattr(widget, "_shared_qml", None) is None):
            return
        widget.resume()
        widget.set_chat_options(self._chat_options)
        widget.set_participant_font(*self._participant_font)
        widget.set_subject_font(*self._subject_font)
        widget.set_muc_participant_options(*self._muc_participant_options)
        widget.set_avatar_radius(self._avatar_radius)
        widget.set_muc_hats_visible(self._muc_hats_visible)
        widget.set_participant_width(self._muc_participant_width)
        widget.participant_width_changed.connect(
            self.participant_width_changed.emit)
        widget.set_colored_muc_nicks(self._colored_muc_nicks)
        widget.set_notes_enabled(self._notes_enabled)

    def reload_themes(self, variant: str = "", muc_variant: str | None = None):
        """Re-apply the chat theme variant to all open tabs."""
        self._theme.set_variant(variant)
        self._muc_theme.set_variant(muc_variant if muc_variant is not None else variant)
        for widget in self._tabs.values():
            if widget.is_muc and muc_variant is not None:
                widget.reload_theme(muc_variant)
            elif not widget.is_muc:
                widget.reload_theme(variant)

    def reload_emoticons(self, skin: str):
        self._theme.set_emoticon_skin(skin)
        self._muc_theme.set_emoticon_skin(skin)
        for widget in self._tabs.values():
            widget.reload_theme()

    def set_unicode_smiley_replace(self, enabled: bool) -> None:
        """Toggle text-smiley → unicode-emoji substitution and re-render."""
        self._theme.set_unicode_smiley_replace(enabled)
        self._muc_theme.set_unicode_smiley_replace(enabled)
        for widget in self._tabs.values():
            widget.reload_theme()

    def pause_media(self) -> None:
        """Pause inline audio/video in every open chat tab."""
        for widget in self._tabs.values():
            if (self._qml_host is not None
                    and getattr(widget, "_shared_qml", None) is self._qml_host):
                continue
            pause = getattr(widget, "pause_media", None)
            if callable(pause):
                pause()
        if self._qml_host is not None:
            try:
                self._qml_host.pause_media()
            except (AttributeError, RuntimeError):
                pass

    def set_show_avatars(self, show: bool):
        for widget in self._tabs.values():
            widget.set_show_avatars(show)

    def set_own_jid(self, jid: str) -> None:
        """Remember our own JID for the outgoing message avatars."""
        self._own_jid = str(jid or "").split("/", 1)[0]
        for widget in self._tabs.values():
            widget.set_own_jid(self._own_jid)

    def set_own_avatar(self, uri: str) -> None:
        """Set our own resolved avatar data-URI for outgoing messages."""
        self._own_avatar = str(uri or "")
        for widget in self._tabs.values():
            widget.set_own_avatar(self._own_avatar)

    def refresh_avatars(self) -> None:
        """Refresh every open tab's avatars (a contact's or our own changed)."""
        for widget in self._tabs.values():
            widget.refresh_avatars()

    def set_participant_font(self, family: str = "", size: int = 0):
        """Apply and remember the MUC participant sidebar font."""
        self._participant_font = (family or "", int(size or 0))
        for widget in self._tabs.values():
            if widget.is_muc:
                widget.set_participant_font(*self._participant_font)

    def set_input_font(self, family: str = "", size: int = 0):
        """Apply and remember the message input font."""
        self._input_font = (family or "", int(size or 0))
        for widget in self._tabs.values():
            widget.set_input_font(*self._input_font)

    def update_reactions(self, jid: str, ref_id: str,
                         reactions: list[dict]) -> None:
        """Apply XEP-0444 reactions to the open tab of *jid* (if any)."""
        widget = self._tabs.get(jid)
        if widget is not None:
            widget.set_reactions(ref_id, reactions)

    def set_reaction_pending(self, jid: str, mapping: dict) -> None:
        """Push the pending-reaction map to the open tab of *jid* (if any)."""
        widget = self._tabs.get(jid)
        if widget is not None:
            widget.set_reaction_pending(mapping)

    def reaction_count(self, jid: str) -> int:
        widget = self._tabs.get(jid)
        return widget.reaction_count() if widget is not None else 0

    def set_muc_participant_options(self, show_avatars: bool = True,
                                    show_clients: bool = True) -> None:
        """Apply and remember the MUC participant avatars / client icons."""
        self._muc_participant_options = (bool(show_avatars),
                                         bool(show_clients))
        for widget in self._tabs.values():
            if widget.is_muc:
                widget.set_muc_participant_options(
                    *self._muc_participant_options)

    def set_muc_hats_visible(self, visible: bool = True) -> None:
        """Apply and remember the "show hats in chat" option to MUC tabs."""
        self._muc_hats_visible = bool(visible)
        for widget in self._tabs.values():
            if widget.is_muc:
                widget.set_muc_hats_visible(self._muc_hats_visible)

    def set_subject_font(self, family: str = "", size: int = 0) -> None:
        """Apply and remember the MUC subject header font."""
        self._subject_font = (family or "", int(size or 0))
        for widget in self._tabs.values():
            if widget.is_muc:
                widget.set_subject_font(*self._subject_font)

    def reapply_fonts(self) -> None:
        """Re-apply the remembered fonts to every open tab.

        Called after the application stylesheet is (re)set, which makes Qt
        re-polish the chat widgets and drop their configured fonts.
        """
        for widget in self._tabs.values():
            widget.reapply_fonts()

    def set_muc_participant_width(self, width: int) -> None:
        """Remember and apply the MUC participant sidebar width (0 = auto)."""
        self._muc_participant_width = int(width or 0)
        for widget in self._tabs.values():
            if widget.is_muc:
                widget.set_participant_width(self._muc_participant_width)

    def set_colored_muc_nicks(self, enabled: bool):
        """Apply and remember the per-participant MUC nickname colors."""
        self._colored_muc_nicks = bool(enabled)
        for widget in self._tabs.values():
            if widget.is_muc:
                widget.set_colored_muc_nicks(bool(enabled))

    def set_mds_throttle(self, seconds: int) -> None:
        """Apply and remember the XEP-0490 partial-display throttle."""
        try:
            self._mds_throttle = max(1, min(30, int(seconds)))
        except (TypeError, ValueError):
            self._mds_throttle = 3
        for widget in self._tabs.values():
            setter = getattr(widget, "set_mds_throttle", None)
            if callable(setter):
                setter(self._mds_throttle)

    def set_call_support(self, jid: str, audio: bool = True,
                         video: bool = True) -> None:
        """Enable/disable the call menu of a 1:1 tab (peer capabilities)."""
        widget = self._tabs.get(jid)
        if widget is not None and not widget.is_muc:
            widget.set_call_support(audio, video)

    def set_muji_support(self, room: str, enabled: bool) -> None:
        """Enable/disable the Muji call menu of a MUC tab (aiortc presence)."""
        widget = self._tabs.get(room)
        if widget is not None and widget.is_muc:
            widget.set_muji_support(enabled)

    def set_omemo_support(self, jid: str, visible: bool,
                          peer_supported: bool = False) -> None:
        """Show the OMEMO lock button and gate its mode entry."""
        widget = self._tabs.get(jid)
        if widget is not None:
            widget.set_omemo_support(visible, peer_supported)

    def set_omemo_mode(self, jid: str, mode: str) -> None:
        """Reflect the chat's OMEMO mode on the tab's lock/shield buttons."""
        widget = self._tabs.get(jid)
        if widget is not None:
            widget.set_omemo_mode(mode)

    def omemo_mode(self, jid: str) -> str:
        widget = self._tabs.get(jid)
        return widget.omemo_mode() if widget is not None else "off"

    def set_attention_support(self, jid: str, plugin_active: bool,
                              peer_supports: bool) -> None:
        """Show/enable the XEP-0224 bell of a 1:1 tab (plugin + peer caps)."""
        widget = self._tabs.get(jid)
        if widget is not None and not widget.is_muc:
            widget.set_attention_enabled(plugin_active, peer_supports)

    def set_avatar_radius(self, radius_pct: int) -> None:
        """Apply the avatar rounding to every open chat and participant list."""
        self._avatar_radius = int(radius_pct or 0)
        for widget in self._tabs.values():
            widget.set_avatar_radius(self._avatar_radius)

    def set_notes_enabled(self, enabled: bool) -> None:
        """Toggle the 'Add to notes' menu entry in every open tab."""
        self._notes_enabled = bool(enabled)
        for widget in self._tabs.values():
            setter = getattr(widget, "set_notes_enabled", None)
            if callable(setter):
                setter(self._notes_enabled)

    def set_muc_admin(self, room: str, can_manage: bool) -> None:
        """Enable/disable the room-management button of a MUC tab."""
        widget = self._tabs.get(room)
        if widget is not None and widget.is_muc:
            widget.set_muc_admin(can_manage)

    def set_voice_request(self, room: str, visible: bool,
                          enabled: bool) -> None:
        """Show/enable the 'Ask for voice' button of a MUC tab."""
        widget = self._tabs.get(room)
        if widget is not None and widget.is_muc:
            widget.set_voice_request(visible, enabled)

    def set_moderation_enabled(self, room: str, enabled: bool) -> None:
        """Enable/disable the XEP-0425 moderation action of a MUC tab."""
        widget = self._tabs.get(room)
        if widget is not None and widget.is_muc:
            widget.set_moderation_enabled(enabled)

    def set_muji_active(self, room: str, active: bool,
                        video: bool = False) -> None:
        """Reflect a live conference in the MUC tab's call button."""
        widget = self._tabs.get(room)
        if widget is not None and widget.is_muc:
            widget.set_muji_active(active, video)

    def set_chat_options(self, options):
        self._chat_options = dict(options)
        for widget in self._tabs.values():
            widget.set_chat_options(options)

    def set_spellcheck(self, service) -> None:
        """Apply the optional spell-check service to every open tab."""
        self._spellcheck_service = service
        for widget in self._tabs.values():
            widget.set_spellcheck(service)

    def _on_widget_input_height_changed(self, jid: str, height: int):
        """Keep the shared options snapshot fresh so new tabs apply it."""
        self._chat_options["input_height"] = int(height)
        self.input_height_changed.emit(jid, int(height))

    def _on_widget_text_scale_changed(self, jid: str, factor: float):
        """Keep the shared options snapshot fresh so new tabs apply it."""
        self._chat_options["text_scale"] = float(factor)
        self.text_scale_changed.emit(jid, float(factor))

    def set_media_thumbnail(self, url: str, data_uri: str) -> None:
        """Push a ready thumbnail into every open chat view."""
        for widget in self._tabs.values():
            try:
                if (getattr(widget, "_qml_snapshot", None) is not None
                        and widget.contains_media_url(url)):
                    widget._qml_snapshot_rev += 1
                widget._view.set_media_thumbnail(url, data_uri)
            except Exception:
                pass

    def add_status_for_url(self, url: str, text: str, timestamp: str) -> None:
        """Add a service line to every open chat that references *url*."""
        for widget in self._tabs.values():
            try:
                if widget.contains_media_url(url):
                    widget.add_status(text, timestamp)
            except Exception:
                pass

    def rerender_messages(self) -> None:
        """Re-render all open conversations (media preview settings)."""
        for widget in self._tabs.values():
            widget.rerender_messages()

    def set_tab_title_length(self, length: int):
        self._tab_title_length = max(10, int(length))
        for index in range(self._tab_widget.count()):
            widget = self._tab_widget.widget(index)
            if isinstance(widget, ChatWidget):
                self._tab_widget.setTabText(index, self._tab_caption(widget))

    def restore_geometry(self, cfg):
        """Restore window position/size from a config section."""
        if self._embedded:
            return
        width = max(500, int(cfg.get("width", 640) or 640))
        height = max(400, int(cfg.get("height", 480) or 480))
        x, y = int(cfg.get("x", 0) or 0), int(cfg.get("y", 0) or 0)
        self.resize(width, height)
        if x or y:
            self.move(x, y)
        if cfg.get("maximized"):
            self.showMaximized()

    def save_geometry(self, cfg):
        """Persist current window geometry into a config section."""
        if self._embedded:
            return
        geo = self.geometry()
        cfg["x"] = geo.x()
        cfg["y"] = geo.y()
        cfg["width"] = geo.width()
        cfg["height"] = geo.height()
        cfg["maximized"] = self.isMaximized()

    def set_chat_title(self, jid: str, title: str):
        widget = self._tabs.get(jid)
        if not widget:
            return
        widget.display_name = title
        widget._name_label.setText(title)
        index = self._tab_widget.indexOf(widget)
        if index >= 0:
            self._tab_widget.setTabText(index, self._tab_caption(widget))
        self._update_title()

    def set_contact_status(self, jid: str, show: str | None):
        """Remember the contact's presence *show* and reflect it on the tab icon."""
        if show:
            self._tab_status[jid] = show
        else:
            self._tab_status.pop(jid, None)
        self._apply_tab_icon(jid)

    def _tab_speaker_pixmap(self) -> QtGui.QPixmap:
        """The speaker glyph used for the inline-audio tab indicator."""
        cached = self.__dict__.get("_tab_speaker_pix")
        if cached is not None:
            return cached
        pixmap = QtGui.QPixmap()
        if self._icons is not None:
            try:
                pixmap = self._icons.get_action_icon("speaker.svg", 16)
            except Exception:  # noqa: BLE001 - presentation only
                pixmap = QtGui.QPixmap()
        if pixmap.isNull():
            path = find_icon_sized("speaker.svg", 16, 1.0)
            if path:
                pixmap = QtGui.QIcon(path).pixmap(16, 16)
        self._tab_speaker_pix = pixmap
        return pixmap

    @staticmethod
    def _drop_tab_status_widget(tab_bar, index: int, jid: str,
                                mapping: dict) -> None:
        button = mapping.pop(jid, None)
        if button is None:
            try:
                button = tab_bar.tabButton(
                    index, QtWidgets.QTabBar.ButtonPosition.LeftSide)
            except Exception:  # noqa: BLE001
                button = None
        if button is not None:
            try:
                tab_bar.setTabButton(
                    index, QtWidgets.QTabBar.ButtonPosition.LeftSide, None)
            except Exception:  # noqa: BLE001
                pass
            try:
                button.setParent(None)
                button.deleteLater()
            except RuntimeError:
                pass

    def _apply_tab_icon(self, jid: str) -> None:
        widget = self._tabs.get(jid)
        if widget is None:
            return
        index = self._tab_widget.indexOf(widget)
        if index < 0:
            return
        tab_bar = self._tab_widget.tabBar()
        before = tab_bar.tabRect(index)
        current = tab_bar.tabButton(
            index, QtWidgets.QTabBar.ButtonPosition.LeftSide)
        old_width = current.width() if isinstance(current, _TabStatusIcons) else 0
        layout_changed = False
        show = self._tab_status.get(jid)
        status_pix = QtGui.QPixmap()
        if show and self._icons:
            try:
                status_pix = self._icons.get_status_icon(
                    show_to_icon_key(show))
            except Exception:  # noqa: BLE001 - presentation only
                status_pix = QtGui.QPixmap()
        active, playing = self._tab_audio_state.get(jid, (False, False))
        speaker_pix = self._tab_speaker_pixmap() if playing else QtGui.QPixmap()
        if status_pix.isNull() and speaker_pix.isNull():
            if (jid in self._tab_status_icons or current is not None):
                self._drop_tab_status_widget(
                    tab_bar, index, jid, self._tab_status_icons)
                layout_changed = True
        else:
            button = current
            if not isinstance(button, _TabStatusIcons):
                if button is not None:
                    tab_bar.setTabButton(
                        index, QtWidgets.QTabBar.ButtonPosition.LeftSide,
                        None)
                    try:
                        button.deleteLater()
                    except RuntimeError:
                        pass
                button = _TabStatusIcons(tab_bar)
                tab_bar.setTabButton(
                    index, QtWidgets.QTabBar.ButtonPosition.LeftSide, button)
                layout_changed = True
            self._tab_status_icons[jid] = button
            button.set_icons(status_pix, speaker_pix)
            if button.width() != old_width:
                layout_changed = True
        if layout_changed:
            relayout = getattr(tab_bar, "relayout_tab", None)
            if callable(relayout):
                relayout(index)
            else:
                tab_bar.updateGeometry()
        after = tab_bar.tabRect(index)
        tab_bar.update(before.united(after))

    def tab_audio_state(self, jid: str) -> tuple[bool, bool]:
        """Return (active, playing) inline-audio state for *jid*."""
        return self._tab_audio_state.get(str(jid or ""), (False, False))

    def _refresh_tab_audio(self, jid: str) -> None:
        if jid:
            self._apply_tab_icon(jid)

    def _clear_tab_audio_state(self, jid: str) -> None:
        jid = str(jid or "")
        if not jid:
            return
        if self._tab_audio_owner == jid:
            self._tab_audio_owner = None
        if self._tab_audio_state.pop(jid, None) is not None:
            self._refresh_tab_audio(jid)

    def _clear_all_tab_audio_states(self) -> None:
        jids = list(self._tab_audio_state)
        self._tab_audio_state.clear()
        self._tab_audio_owner = None
        for jid in jids:
            self._refresh_tab_audio(jid)

    def _set_tab_audio_state(self, jid: str, active: bool,
                             playing: bool) -> None:
        jid = str(jid or "")
        if not jid:
            return
        if active:
            previous = self._tab_audio_owner
            if previous and previous != jid:
                self._tab_audio_state.pop(previous, None)
                self._tab_audio_owner = None
                self._refresh_tab_audio(previous)
            self._tab_audio_owner = jid
            state = (True, bool(playing))
            if self._tab_audio_state.get(jid) == state:
                return
            self._tab_audio_state[jid] = state
            self._refresh_tab_audio(jid)
            return
        if self._tab_audio_owner == jid:
            self._tab_audio_owner = None
        if self._tab_audio_state.pop(jid, None) is not None:
            self._refresh_tab_audio(jid)

    def _on_qml_audio_state_changed(self, owner: str, active: bool,
                                    playing: bool, url: str) -> None:
        owner = str(owner or "")
        if not owner:
            if not active:
                self._clear_all_tab_audio_states()
            return
        if owner not in self._tabs:
            self._clear_tab_audio_state(owner)
            return
        self._set_tab_audio_state(owner, bool(active), bool(playing))

    def _stop_qml_audio(self, jid: str = "") -> None:
        host = self._qml_host
        if host is None:
            return
        stop = getattr(host, "stop_inline_audio", None)
        if callable(stop):
            try:
                stop(str(jid or ""))
            except (AttributeError, RuntimeError):
                pass

    def set_unread(self, jid: str, unread: int, mentions: int = 0) -> bool:
        """Show the conversation's unread count on its tab (Psi style).

        The tab text becomes ``[N] name`` and turns red for a 1:1/private chat
        with unread messages (a conference only when a message mentions us).
        The window title sums the open tabs' counters, so a conversation with
        no open tab is ignored.  Returns ``True`` only when the counters changed.
        """
        if jid not in self._tabs:
            return False
        unread = max(0, int(unread or 0))
        mentions = max(0, int(mentions or 0))
        value = (unread, mentions)
        if self._tab_unread.get(jid) == value:
            return False
        self._tab_unread[jid] = value
        self._apply_tab_unread(jid)
        self._update_title()
        return True

    def set_show_unread_in_tabs(self, show: bool) -> None:
        """Toggle the unread indicator on the tabs and the window title."""
        self._show_unread_in_tabs = bool(show)
        for jid in list(self._tabs):
            self._apply_tab_unread(jid)
        self._update_title()

    def _apply_tab_unread(self, jid: str) -> None:
        widget = self._tabs.get(jid)
        if widget is None:
            return
        index = self._tab_widget.indexOf(widget)
        if index < 0:
            return
        self._tab_widget.setTabText(index, self._tab_caption(widget))
        unread, mentions = self._tab_unread.get(jid, (0, 0))
        color = QtGui.QColor()
        if (self._show_unread_in_tabs and unread > 0
                and (not widget.is_muc or mentions > 0)):
            color = QtGui.QColor(0xcc, 0x00, 0x00)
        self._tab_widget.tabBar().setTabTextColor(index, color)

    def _unread_total(self) -> int:
        return sum(unread for unread, _mentions in self._tab_unread.values())

    def _tab_caption(self, widget: ChatWidget) -> str:
        title = widget.display_name
        unread = self._tab_unread.get(widget.jid, (0, 0))[0]
        prefix = ""
        if self._show_unread_in_tabs and unread > 0:
            prefix = f"[{unread}] "
        available = max(1, self._tab_title_length - len(prefix))
        if len(title) > available:
            title = title[:max(1, available - 1)] + "…"
        return prefix + title

    def tab_count(self) -> int:
        return len(self._tabs)

    def current_jid(self) -> str | None:
        w = self._tab_widget.currentWidget()
        if isinstance(w, ChatWidget):
            return w.jid
        return None

    def previous_jid(self) -> str | None:
        """The conversation active immediately before the current one."""
        self._prune_tab_history()
        return self._previous_jid

    def media_for_url(self, url: str) -> dict | None:
        """The XEP-0385 media dict for *url* from any open chat (or ``None``)."""
        if not url:
            return None
        for i in range(self._tab_widget.count()):
            w = self._tab_widget.widget(i)
            if isinstance(w, ChatWidget):
                media = w.media_for_url(url)
                if media:
                    return media
        return None

    def _update_title(self):
        """Title reflects the active chat and the open tabs' unread total.

        With unread messages anywhere in the open tabs the title reads
        ``[<total>] <active chat name>`` regardless of which tab is active.
        In embedded mode the title belongs to the main window, so it is emitted
        through :attr:`window_title_changed` instead.
        """
        w = self._tab_widget.currentWidget()
        name = ""
        if isinstance(w, ChatWidget) and w.display_name:
            state = "" if w.is_muc else self._remote_activity.get(w.jid, "")
            suffix = "" if not state else f" ({state})"
            name = w.display_name + suffix
        total = self._unread_total()
        if not name:
            text = APP_NAME
        elif self._show_unread_in_tabs and total:
            text = f"[{total}] {name}"
        else:
            text = name
        if text == self._last_title:
            return
        self._last_title = text
        if self._embedded:
            self.window_title_changed.emit(text)
        else:
            self.setWindowTitle(text)

    def set_remote_activity(self, jid: str, state: str):
        widget = self._tabs.get(jid)
        if widget is not None and widget.is_muc:
            return
        if not state:
            self._remote_activity.pop(jid, None)
        elif state in ("active", "inactive", "gone", "composing", "paused"):
            labels = {
                "active": tr("chat_activity_active"),
                "inactive": tr("chat_activity_inactive"),
                "composing": tr("chat_is_typing", name="").strip(),
                "paused": tr("chat_activity_inactive"),
                "gone": tr("chat_activity_gone"),
            }
            self._remote_activity[jid] = labels.get(state, state)
        if widget is not None:
            widget.set_status_text(tr("chat_activity_gone") if state == "gone" else "")
        self._update_title()

    # ── Signals ───────────────────────────────────────────────────

    message_to_send = QtCore.pyqtSignal(str, str)       # jid, body
    quick_response_to_send = QtCore.pyqtSignal(str, str, str)  # jid, value, lang
    quick_action_to_send = QtCore.pyqtSignal(str, str)  # jid, action_id
    groupchat_message_to_send = QtCore.pyqtSignal(str, str)  # room, body
    message_reply_to_send = QtCore.pyqtSignal(str, str, str, str, str, str)
    #   jid, body, reply_to, reply_id, ref_sender, ref_body   (XEP-0461)
    groupchat_message_reply_to_send = QtCore.pyqtSignal(
        str, str, str, str, str, str)
    message_edit_to_send = QtCore.pyqtSignal(str, str, str)      # jid, body, id
    groupchat_message_edit_to_send = QtCore.pyqtSignal(str, str, str)
    message_retract_requested = QtCore.pyqtSignal(str, str)  # jid, ref_id
    reaction_requested = QtCore.pyqtSignal(str, str, int, int, int, int)  # jid, ref, x, y, w, h
    emoji_picker_requested = QtCore.pyqtSignal(str, int, int, int, int)  # jid, x, y, w, h
    unreaction_requested = QtCore.pyqtSignal(str, str, str)  # jid, ref_id, emoji
    reactions_list_requested = QtCore.pyqtSignal(str, str)  # jid, ref_id
    reaction_like_requested = QtCore.pyqtSignal(str, str, str)  # jid, ref_id, emoji
    #   room, ref_id, reason  (XEP-0425 moderator retraction)
    message_moderate_requested = QtCore.pyqtSignal(str, str, str)
    tab_focused = QtCore.pyqtSignal(str)                # jid became current
    bottom_reached = QtCore.pyqtSignal(str)             # jid view at the end
    last_seen = QtCore.pyqtSignal(str, str, str, str)   # jid, ref, ts, sid
    reaction_seen = QtCore.pyqtSignal(str, str, int)    # jid, ref, cleared count
    activity_changed = QtCore.pyqtSignal(str, str)      # jid, state
    tab_closed = QtCore.pyqtSignal(str)                 # a 1-on-1 tab closed
    muc_leave_requested = QtCore.pyqtSignal(str)        # room closed → leave
    typing_changed = QtCore.pyqtSignal(str, bool)       # jid, is_typing
    participant_width_changed = QtCore.pyqtSignal(int)  # MUC sidebar width
    link_clicked = QtCore.pyqtSignal(str)               # unhandled chat link
    xmpp_link_clicked = QtCore.pyqtSignal(str)          # XEP-0147 xmpp: URI
    clear_history_requested = QtCore.pyqtSignal(str)    # jid
    history_requested = QtCore.pyqtSignal(str)          # jid
    server_history_requested = QtCore.pyqtSignal(str, str)  # jid, since
    bookmark_toggled = QtCore.pyqtSignal(str)               # MUC room
    nick_change_requested = QtCore.pyqtSignal(str, str)     # MUC room, nick
    set_subject_requested = QtCore.pyqtSignal(str)           # MUC room
    participant_clicked = QtCore.pyqtSignal(str, str)       # room, nick
    participant_context_requested = QtCore.pyqtSignal(
        str, str, QtCore.QPoint)
    vcard_requested = QtCore.pyqtSignal(str)                   # jid
    whiteboard_requested = QtCore.pyqtSignal(str)              # jid (whiteboard)
    files_upload_requested = QtCore.pyqtSignal(str, list, str)  # jid, [paths], method
    call_requested = QtCore.pyqtSignal(str, bool)               # jid, video
    attention_ping_requested = QtCore.pyqtSignal(str)           # jid (XEP-0224)
    omemo_mode_requested = QtCore.pyqtSignal(str, str)          # jid, mode
    omemo_devices_requested = QtCore.pyqtSignal(str)            # jid
    muji_call_requested = QtCore.pyqtSignal(str, bool)          # MUC room, video
    muc_config_requested = QtCore.pyqtSignal(str)               # MUC room
    voice_requested = QtCore.pyqtSignal(str)                   # MUC room
    input_height_changed = QtCore.pyqtSignal(str, int)         # jid, height
    input_font_zoom_requested = QtCore.pyqtSignal(int)         # new size (pt)
    participant_font_zoom_requested = QtCore.pyqtSignal(int)   # new size (pt)
    subject_font_zoom_requested = QtCore.pyqtSignal(int)       # new size (pt)
    text_scale_changed = QtCore.pyqtSignal(str, float)         # jid, scale factor
    media_view_requested = QtCore.pyqtSignal(str, str, bool)   # url, kind, fullscreen
    media_gallery_requested = QtCore.pyqtSignal(list, int)     # items, index
    image_load_requested = QtCore.pyqtSignal(str)              # gated image URL
    media_save_requested = QtCore.pyqtSignal(str)              # url
    media_copy_requested = QtCore.pyqtSignal(str)              # url
    share_requested = QtCore.pyqtSignal(str)                   # shared content
    note_requested = QtCore.pyqtSignal(str, str)             # chat_key, content
    anchor_settled = QtCore.pyqtSignal(str)                   # chat_key
    viewport_settled = QtCore.pyqtSignal(str)                 # chat_key
    bookmark_jid_requested = QtCore.pyqtSignal(str)         # xmpp: room jid
    add_contact_jid_requested = QtCore.pyqtSignal(str)      # xmpp: contact jid
    geo_view_requested = QtCore.pyqtSignal(str, str, str)      # chat, ref, geo_uri
    geo_message_corrected = QtCore.pyqtSignal(str, str, str)    # chat, ref, new_body
    window_closed = QtCore.pyqtSignal()                        # window closed
    attention_requested = QtCore.pyqtSignal(str)               # embedded: focus
    window_title_changed = QtCore.pyqtSignal(str)  # embedded: MainWindow title

    # ── Internal ──────────────────────────────────────────────────

    def _close_tab(self, index: int):
        widget = self._tab_widget.widget(index)
        if isinstance(widget, ChatWidget):
            if widget.is_muc:
                if self._muc_leave_confirm and not self._muc_leave_confirm(
                        widget.jid):
                    return
                self.muc_leave_requested.emit(widget.jid)
            else:
                self.activity_changed.emit(widget.jid, "gone")
                self.tab_closed.emit(widget.jid)
            self.close_chat(widget.jid)


    def _tab_icon(self, name: str) -> QtGui.QIcon:
        """Resolve a menu icon through the shared icon cache (if present)."""
        if self._icons is None:
            return QtGui.QIcon()
        try:
            return self._icons.get_icon(name, 16)
        except Exception:  # noqa: BLE001 - menu icon is presentation only
            return QtGui.QIcon()

    def _build_tab_context_menu(self, widget: ChatWidget) -> QtWidgets.QMenu:
        """Build the context menu for one conversation tab."""
        menu = QtWidgets.QMenu(self)
        hide = menu.addAction(self._tab_icon("process-stop.png"),
                              tr("tab_hide"))
        hide.triggered.connect(
            lambda checked=False, w=widget: self._hide_tab(w))
        if widget.is_muc:
            leave = menu.addAction(self._tab_icon("gtk-quit.png"),
                                   tr("tab_leave_conference"))
            leave.triggered.connect(
                lambda checked=False, w=widget: self._leave_tab(w))
        return menu

    def _on_tab_context_menu(self, pos) -> None:
        bar = self._tab_widget.tabBar()
        index = bar.tabAt(pos)
        if index < 0:
            return
        widget = self._tab_widget.widget(index)
        if not isinstance(widget, ChatWidget):
            return
        self._build_tab_context_menu(widget).exec(bar.mapToGlobal(pos))

    def _hide_tab(self, widget: ChatWidget) -> None:
        """Close a tab without leaving a conference (Esc semantics)."""
        if widget.is_muc:
            self.close_chat(widget.jid)
            return
        index = self._tab_widget.indexOf(widget)
        if index >= 0:
            self._close_tab(index)

    def _leave_tab(self, widget: ChatWidget) -> None:
        """Leave a conference and close its tab (confirmed by the owner)."""
        index = self._tab_widget.indexOf(widget)
        if index >= 0:
            self._close_tab(index)

    def _on_tab_moved(self, from_index: int, to_index: int):
        """Keep the ordered jid list in sync with drag-reordered tabs."""
        order = []
        for i in range(self._tab_widget.count()):
            widget = self._tab_widget.widget(i)
            if isinstance(widget, ChatWidget):
                order.append(widget.jid)
        self._tab_order = order

    def set_muc_leave_confirm(self, callback) -> None:
        """Let the owner veto closing a MUC tab (``callback(room) -> bool``)."""
        self._muc_leave_confirm = callback

    def _on_tab_changed(self, index: int):
        if self.__dict__.get("_closing_all_tabs"):
            # close_all tears every tab down; never bind/resume intermediate
            # tabs or emit focus work while they are being removed.
            return
        previous = self._active_jid
        current = None
        widget = self._tab_widget.currentWidget()
        if isinstance(widget, ChatWidget):
            current = widget.jid
            if current == previous:
                # Dragging a tab reorders the indices but keeps the same
                # conversation current.  Do not run focus/tail/unread work
                # for every intermediate tab position.
                self._active_jid = current
                self._prune_tab_history()
                self._update_title()
                return
            self._remember_tab_activation(previous, current)
            self._bind_qml_widget(widget)
            self._resume_widget(widget)
            widget.focus_input()
            self.tab_focused.emit(widget.jid)
        elif current is None:
            self._active_jid = None
            self._prune_tab_history()
            self._unbind_qml_widget()
        previous_widget = self._tabs.get(previous) if previous else None
        current_widget = self._tabs.get(current) if current else None
        if (previous and previous != current and previous_widget
                and not previous_widget.is_muc):
            self.activity_changed.emit(previous, "inactive")
        if (current and current != previous and current_widget
                and not current_widget.is_muc):
            self.activity_changed.emit(current, "active")
        self._active_jid = current
        self._update_title()

    def _raise_window(self, jid: str = "") -> None:
        """Bring the chat window to the front, restoring it if minimized.

        A plain ``show()``/``raise_()`` leaves a minimized window in the
        taskbar on X11 (and never activates it), so an already-open chat did
        not appear when the user opened it again from the roster or a
        bookmark.
        """
        if self._embedded:
            self.attention_requested.emit(jid)
            return
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def activate(self, jid: str) -> bool:
        """Bring an existing tab to the front without reopening it."""
        widget = self._tabs.get(jid)
        if widget is None:
            return False
        self._focus_tab(jid)
        return True

    def _focus_tab(self, jid: str):
        widget = self._tabs.get(jid)
        if widget:
            idx = self._tab_widget.indexOf(widget)
            if idx >= 0:
                if self._tab_widget.currentIndex() == idx:
                    self._bind_qml_widget(widget)
                    self._resume_widget(widget)
                else:
                    # currentChanged handles the QML bind/resume exactly once.
                    self._tab_widget.setCurrentIndex(idx)
            self._raise_window(jid)

    def _on_message_sent(self, jid: str, body: str):
        self.message_to_send.emit(jid, body)

    def _on_message_reply_sent(self, jid: str, body: str, reply_to: str,
                               reply_id: str, ref_sender: str,
                               ref_body: str):
        self.message_reply_to_send.emit(jid, body, reply_to, reply_id,
                                        ref_sender, ref_body)

    def _on_groupchat_message_sent(self, room: str, body: str):
        self.groupchat_message_to_send.emit(room, body)

    def _on_groupchat_message_reply_sent(self, room: str, body: str,
                                         reply_to: str, reply_id: str,
                                         ref_sender: str, ref_body: str):
        self.groupchat_message_reply_to_send.emit(room, body, reply_to,
                                                  reply_id, ref_sender,
                                                  ref_body)

    def _on_message_edit_sent(self, jid: str, body: str, edit_id: str):
        self.message_edit_to_send.emit(jid, body, edit_id)

    def _on_groupchat_message_edit_sent(self, room: str, body: str,
                                        edit_id: str):
        self.groupchat_message_edit_to_send.emit(room, body, edit_id)

    def closeEvent(self, event):
        """The window is being closed — let the owner persist geometry."""
        self.window_closed.emit()
        event.accept()
