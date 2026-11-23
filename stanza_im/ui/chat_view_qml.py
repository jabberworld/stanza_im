"""QML-based chat renderer.

The public surface intentionally mirrors ``ui.chat_view.ChatView`` so the
existing ``ChatWidget`` can switch renderers without changing its callers.
Only the message view is QML; the composer, toolbar and tab container remain
Qt Widgets.
"""
from __future__ import annotations

import json
import os
import re

from PyQt6 import QtCore, QtGui, QtWidgets, QtQuickWidgets

from stanza_im.i18n import tr
from stanza_im.include.constants import RESOURCES_DIR
from stanza_im.ui.chat_message_model import MessageListModel
from stanza_im.ui.chat_qml_bridge import ChatQmlBridge
from stanza_im.ui.chat_themes import ChatThemeFactory

_QML_FILE = os.path.join(RESOURCES_DIR, "qml", "chat", "ChatView.qml")
_ROLE_NAMES = (
    "kind", "sender", "senderColor", "body", "bodyHtml", "time", "rawTime",
    "avatar", "direction", "isNext", "messageId", "replyAbleId",
    "replyAuthor", "replyQuote", "reactions", "edited", "retracted",
    "retractMarker", "retractReason", "retractBy", "encrypted", "media",
    "unreadMarker", "outgoing", "delivered", "readTitle", "hats",
    "quickResponse", "quickResponseRef", "quickResponseActive", "ref",
)
_VARIANT_COLOR_RE = re.compile(
    r"\.(incoming|outgoing|status|greyed)\s*\{\s*color:\s*(#[0-9a-fA-F]{3,8})")


class QmlChatView(QtQuickWidgets.QQuickWidget):
    """Virtualized QML message list with the ChatView-compatible API."""

    supports_prepared = False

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

    def __init__(self, theme: ChatThemeFactory | None = None, parent=None):
        super().__init__(parent)
        self._theme = theme or ChatThemeFactory()
        self._zoom = 1.0
        self._avatar_radius = 20
        self._notes_enabled = False
        self._visible_refs: list[str] = []
        self._pending_anchor_ref = ""
        self._last_seen_sig: tuple[str, str] = ("", "")
        self._last_scroll_fraction = 1.0
        self._scroll_suspended = False
        self._anchor_restore_pending = False
        self._bottom_locked = False
        self._unread_count = 0
        self._mention_count = 0
        self._reaction_count = 0
        self.highlight_nick = ""
        self.mention_senders = False

        self._model = MessageListModel(self)
        self._bridge = ChatQmlBridge(self)
        self._connect_bridge()

        self.setResizeMode(
            QtQuickWidgets.QQuickWidget.ResizeMode.SizeRootObjectToView)
        self.setClearColor(QtGui.QColor(QtCore.Qt.GlobalColor.transparent))
        self.rootContext().setContextProperty("chatModel", self._model)
        self.rootContext().setContextProperty("chatBridge", self._bridge)
        self.setSource(QtCore.QUrl.fromLocalFile(_QML_FILE))
        self._root = self.rootObject()
        if self._root is None:
            raise RuntimeError("QML chat view failed to load: %s" % _QML_FILE)
        self._apply_theme()
        self._apply_view_options()

    # ── setup ────────────────────────────────────────────────────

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
        b.mentionClicked.connect(self.mention_jump_requested)
        b.reactionClicked.connect(self.reaction_jump_requested)
        b.jumpClicked.connect(self.scroll_to_bottom)
        b.reactionAnchor.connect(self.reaction_anchor)
        b.messageContextRequested.connect(self._show_message_context)
        b.nearTop.connect(self.near_top)
        b.bottomReached.connect(self.bottom_reached)
        b.scrollPositionChanged.connect(self._on_scroll_state)
        b.visibleRefsChanged.connect(self._on_visible_refs)
        b.anchorVisible.connect(self.anchor_visible)
        b.viewportSettled.connect(self.viewport_settled)

    def _apply_theme(self) -> None:
        if self._root is None:
            return
        palette = QtGui.QGuiApplication.palette()
        bg = self._theme._chat_bg_color or palette.base().color().name()
        text = self._theme._chat_text_color or palette.text().color().name()
        muted = (self._theme._chat_muted_color
                 or palette.placeholderText().color().name())
        colors = {"incoming": "#333333", "outgoing": "#0066cc",
                  "status": "#888888", "greyed": "#999999"}
        css = getattr(self._theme, "_current_variant_css", "") or ""
        for key, value in _VARIANT_COLOR_RE.findall(css):
            colors[key] = value
        family = (getattr(self._theme, "_font_family", "") or "")
        point = int(getattr(self._theme, "_font_size_pt", 0) or 0)
        size = max(8, int(round((point or 11) * 1.34 * self._zoom)))
        self._root.setProperty("backgroundColor", bg)
        self._root.setProperty("textColor", text)
        self._root.setProperty("mutedColor", muted)
        self._root.setProperty("incomingColor", colors["incoming"])
        self._root.setProperty("outgoingColor", colors["outgoing"])
        self._root.setProperty("statusColor", colors["status"])
        self._root.setProperty("highlightColor",
                               getattr(self._theme, "_highlight_color",
                                       "#e53935"))
        self._root.setProperty("unreadLabel", tr("chat_unread_marker"))
        self._root.setProperty("fontFamily", family)
        self._root.setProperty("fontSize", size)

    def _apply_view_options(self) -> None:
        if self._root is None:
            return
        self._root.setProperty("avatarRadius", int(self._avatar_radius))
        self._root.setProperty("notesEnabled", bool(self._notes_enabled))
        self._root.setProperty("mentionSenders", bool(self.mention_senders))
        self._root.setProperty("scrollSuspended", bool(self._scroll_suspended))
        self._root.setProperty("anchorRestorePending",
                               bool(self._anchor_restore_pending))
        self._root.setProperty("bottomLocked", bool(self._bottom_locked))

    def _call(self, name: str, *args) -> None:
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
        if self._root is not None:
            self._root.setProperty(name, value)

    # ── ChatView API: messages ───────────────────────────────────

    def _row(self, values: dict, *, kind: str = "message") -> dict:
        row = {name: values.get(name) for name in _ROLE_NAMES}
        row["kind"] = values.get("kind") or kind
        row["body"] = str(values.get("body") or "")
        body_html = values.get("bodyHtml") or values.get("body_html")
        if body_html is None:
            body_html = self._body_html(values)
        row["bodyHtml"] = str(body_html or "")
        row["time"] = str(values.get("time") or values.get("timestamp") or "")
        row["rawTime"] = str(values.get("rawTime")
                            or values.get("raw_timestamp") or "")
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
        row["media"] = media
        service = getattr(self._theme, "_media", None)
        if service is not None and media.get("url"):
            try:
                service.markup(
                    str(media.get("url") or ""), media,
                    limit_mb=int(getattr(self._theme, "_media_limit_mb", 0)
                                 or 0))
            except Exception:
                pass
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
                         or row["messageId"] or ""))
        return row

    def _body_html(self, values: dict) -> str:
        body = str(values.get("body") or "")
        if not body:
            return ""
        try:
            return self._theme._transform_body(
                body,
                styled=not bool(values.get("unstyled")),
                highlight_nick=self.highlight_nick,
                geo_ref=str(values.get("replyAbleId")
                            or values.get("message_id") or ""),
                markup=values.get("markup"))
        except Exception:
            return body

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

    def add_message(self, **kwargs) -> str:
        self._model.append(self._row(kwargs))
        return ""

    def prepend_messages(self, messages: list[dict],
                         keep_position: bool = True) -> None:
        rows = [self._row(entry) for entry in (messages or [])]
        first = 0
        if keep_position and self._root is not None:
            try:
                first = int(self._root.property("firstVisibleIndex") or 0)
            except (TypeError, ValueError):
                first = 0
        self._model.prepend(rows)
        if keep_position:
            QtCore.QTimer.singleShot(
                0, lambda: self._call("preserveAfterPrepend",
                                      len(rows), max(0, first)))

    def add_status(self, text: str, timestamp: str = "") -> None:
        self._model.append(self._row(
            {"body": text, "bodyHtml": text, "time": timestamp,
             "kind": "status"}))

    def add_prepared(self, html_node: str) -> None:
        return

    def clear(self) -> None:
        self._model.clear()
        self._visible_refs = []
        self._last_seen_sig = ("", "")
        self._last_scroll_fraction = 0.0

    def update_reactions(self, ref_id: str, reactions_html: str) -> None:
        return

    def update_reactions_data(self, ref_id: str,
                              reactions: list[dict]) -> bool:
        return self._model.update_ref(str(ref_id or ""),
                                      {"reactions": list(reactions or [])})

    def update_message(self, ref_id: str, values: dict) -> bool:
        """Replace a rendered row from a ChatWidget entry payload."""
        row = self._row(values)
        return self._model.update_ref(str(ref_id or ""), row)

    def replace_message_ref(self, ref_id: str, html_node: str) -> None:
        return

    def update_sender_avatar(self, sender: str, path: str) -> None:
        sender = str(sender or "")
        path = str(path or "")
        if not sender:
            return
        for row in self._model.rows():
            if str(row.get("sender") or "") != sender:
                continue
            ref = str(row.get("ref") or "")
            if ref:
                self._model.update_ref(ref, {"avatar": path})

    def refresh_avatars(self) -> None:
        return

    def set_media_thumbnail(self, url: str, data_uri: str) -> None:
        self._model.update_media(url, {"thumbnail": data_uri})

    def mark_message_delivered(self, message_id: str) -> None:
        self._model.update_ref(str(message_id or ""), {"delivered": True})

    def mark_message_read(self, ref_id: str, title: str = "") -> None:
        self._model.update_ref(str(ref_id or ""),
                               {"readTitle": str(title or "")})

    def set_typing_indicator(self, text: str = "") -> None:
        self._set_property("typingText", str(text or ""))

    def set_mds_throttle(self, seconds: int) -> None:
        return

    def render_message_html(self, *args, **kwargs) -> str:
        return ""

    def set_quick_responses(self, active_refs) -> None:
        refs = {str(ref) for ref in (active_refs or []) if ref}
        for row in self._model.rows():
            ref = str(row.get("quickResponseRef") or "")
            active = bool(ref and ref in refs)
            if bool(row.get("quickResponseActive")) != active:
                if ref:
                    self._model.update_ref(ref, {"quickResponseActive": active})

    # ── ChatView API: scroll / viewport ──────────────────────────

    def scroll_to_bottom(self) -> None:
        self._call("scrollToBottom")

    def scroll_to_message(self, message_id: str, highlight: bool = True,
                          timestamp: str = "", anchor_restore: bool = False,
                          pin: bool = False) -> None:
        index = self._model.find_index(message_id)
        if index < 0 and timestamp:
            index = self._index_for_time(timestamp)
        if index < 0:
            return
        row = self._model.row(index) or {}
        target = str(row.get("ref") or message_id or "")
        self._call("scrollToIndex", int(index), True)
        if highlight and not anchor_restore:
            self._flash_message(target)
        if anchor_restore:
            self._pending_anchor_ref = target
            self._anchor_restore_pending = True
            self._scroll_suspended = True
            self._apply_view_options()
            return

    def scroll_to_time(self, timestamp: str,
                       anchor_restore: bool = False) -> None:
        index = self._index_for_time(timestamp)
        if index >= 0:
            self._call("scrollToIndex", int(index), True)
        if highlight and not anchor_restore:
            self._flash_message(target)
        if anchor_restore:
            row = self._model.row(index) if index >= 0 else {}
            self._pending_anchor_ref = str((row or {}).get("ref")
                                           or timestamp)
            self._anchor_restore_pending = True
            self._scroll_suspended = True
            self._apply_view_options()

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

    def cancel_anchor_restore(self) -> None:
        self._scroll_suspended = False
        self._anchor_restore_pending = False
        self._apply_view_options()

    def anchor_restore_pending(self) -> bool:
        return bool(self._anchor_restore_pending)

    def release_bottom_lock(self) -> None:
        self._bottom_locked = False
        self._apply_view_options()

    def suspend_scroll_reports(self) -> None:
        self._scroll_suspended = True
        self._apply_view_options()

    def resume_scroll_reports(self) -> None:
        self._scroll_suspended = False
        self._apply_view_options()

    def visible_refs(self) -> list[str]:
        return list(self._visible_refs)

    def refresh_visible_refs(self) -> None:
        self._call("sendVisibleRefs")
        self._bridge.viewportSettled.emit()

    def request_anchor_update(self) -> None:
        if not self.is_scrolled_up():
            return
        self._on_scroll_state(0.0, 0.0, 0.0)

    def consume_anchor_move(self) -> bool:
        return False

    def _on_scroll_state(self, content_y: float, content_height: float,
                         view_height: float) -> None:
        try:
            self._last_scroll_fraction = (
                1.0 if content_height <= view_height
                else max(0.0, min(1.0, content_y /
                                max(1.0, content_height - view_height))))
        except (TypeError, ValueError):
            pass

    def _on_visible_refs(self, refs_json: str) -> None:
        try:
            values = json.loads(refs_json)
        except (TypeError, ValueError, json.JSONDecodeError):
            return
        if not isinstance(values, list):
            return
        self._visible_refs = [str(value) for value in values if value]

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
        if media_url:
            menu.addSeparator()
            menu.addAction(
                tr("media_copy_link"),
                lambda u=media_url:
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
        self._set_property("unseenCount", self._unread_count)

    def set_unseen_target(self, target_id: str) -> None:
        return

    def seed_unseen(self, count: int, target_id: str = "") -> None:
        self._unread_count = max(0, int(count or 0))

    def note_new_message(self, message_id: str = "") -> None:
        self._unread_count += 1

    def set_mention_count(self, count: int) -> None:
        self._mention_count = max(0, int(count or 0))
        self._set_property("mentionCount", self._mention_count)

    def set_reaction_count(self, count: int) -> None:
        self._reaction_count = max(0, int(count or 0))
        self._set_property("reactionCount", self._reaction_count)

    def move_unread_separator(self, target_ref: str) -> None:
        target = str(target_ref or "")
        target_index = self._model.find_index(target) if target else -1
        for index, row in enumerate(self._model.rows()):
            wanted = (index == target_index)
            if bool(row.get("unreadMarker")) != wanted:
                ref = str(row.get("ref") or "")
                if ref:
                    self._model.update_ref(ref, {"unreadMarker": wanted})

    def clear_unread_separator(self) -> bool:
        changed = False
        for row in self._model.rows():
            if not row.get("unreadMarker"):
                continue
            ref = str(row.get("ref") or "")
            if ref and self._model.update_ref(ref, {"unreadMarker": False}):
                changed = True
        return changed

    def flash_unread_separator(self) -> None:
        return

    def highlight_message(self, message_id: str) -> None:
        ref = str(message_id or "")
        if not ref or self._root is None:
            return
        self._root.setProperty("highlightRef", ref)
        QtCore.QTimer.singleShot(
            1600, lambda: self._set_property("highlightRef", ""))

    def _flash_message(self, message_id: str) -> None:
        self.highlight_message(message_id)

    def set_notes_enabled(self, enabled: bool) -> None:
        self._notes_enabled = bool(enabled)
        self._apply_view_options()

    def set_avatar_radius(self, pct: int) -> None:
        self._avatar_radius = int(pct or 0)
        self._apply_view_options()

    def set_chat_zoom(self, factor: float) -> None:
        self._zoom = max(0.5, min(3.0, float(factor or 1.0)))
        self._apply_theme()

    def set_chat_bg_color(self, *args, **kwargs) -> None:
        self._apply_theme()

    def pause_media(self) -> None:
        return

    def shutdown(self) -> None:
        return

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
