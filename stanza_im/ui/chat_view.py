"""QWebEngineView-based chat display with Python ↔ JS bridge via QWebChannel."""
from __future__ import annotations

import json
import html
import logging
import time
from urllib.parse import quote, unquote

from PyQt6 import QtCore, QtGui, QtWidgets

from stanza_im.include.constants import webengine_available

# The settings can disable the web engine entirely (memory): importing the
# Chromium stack is the single biggest allocation, so it must not happen then.
if webengine_available():
    try:
        from PyQt6 import QtWebChannel
        from PyQt6 import QtWebEngineCore
        from PyQt6 import QtWebEngineWidgets
        HAS_WEBENGINE = True
    except ImportError:
        HAS_WEBENGINE = False
else:
    HAS_WEBENGINE = False


logger = logging.getLogger(__name__)

from stanza_im.i18n import tr
from stanza_im.ui.chat_themes import ChatThemeFactory


if HAS_WEBENGINE:
    from stanza_im.ui import url_schemes
    url_schemes.ensure_registered()

TYPING_MARKER = "\u200bStanzaTyping\u200b"


def _compose_reply_target(reply_id: str, author: str, sender: str,
                          body: str) -> str:
    """Percent-encode a ``stanza:reply:id/author/sender/body`` target.

    Fields are URL-encoded (slashes too) and joined with literal ``/`` so
    ``ChatWidget._handle_reply_uri`` can split them back out.
    """
    def _q(value: str) -> str:
        return quote(value or "", safe="")

    return "/".join(_q(part)
                    for part in (reply_id, author, sender, body))


def clamp_zoom(factor: float) -> float:
    """Clamp a text-scale factor to the allowed 50-300 % range."""
    try:
        return max(0.5, min(3.0, float(factor)))
    except (TypeError, ValueError):
        return 1.0


def anchor_update_action(previous_offset, offset, *, user_scrolled: bool,
                         suspended: bool, at_bottom: bool,
                         armed: bool) -> tuple[str, bool]:
    """Classify one scroll poll for the unread-anchor update policy.

    Returns ``(action, armed)`` where *action* is ``"update"`` only at the
    start of an upward user scroll away from the bottom.  Downward movement
    and reaching the bottom re-arm the next upward update; further upward
    movement while already armed does nothing.  This keeps the divider static
    during a normal downward read.
    """
    if previous_offset is None or suspended or not user_scrolled:
        return "", bool(armed)
    delta = float(offset) - float(previous_offset)
    if delta <= -2:
        if at_bottom:
            return "", True
        if not armed:
            return "", False
        return "update", False
    if delta >= 2 or at_bottom:
        return "", True
    return "", bool(armed)

def scroll_offset_changed(previous_offset, offset: float,
                          threshold: float = 2.0) -> bool:
    """Whether a scroll poll saw a real movement since the previous one."""
    if previous_offset is None:
        return False
    try:
        return abs(float(offset) - float(previous_offset)) >= threshold
    except (TypeError, ValueError):
        return False


def anchor_scroll_guard_open(pending: dict | None, visible_refs,
                             now: float) -> bool:
    """Whether the read-anchor scroll guard may release the scroll reports.

    *pending* is the ``ChatView._anchor_scroll`` record while a programmatic
    jump to the read anchor has not been confirmed yet (``None`` when no such
    scroll is in flight).  The guard must stay until the requested message is
    actually among the visible refs: while the document is still filling, the
    page sits at its bottom, and trusting that transient position would mark
    the newest unread messages as seen before the anchor scroll painted (the
    walkbook pravda log showed 13 unread cleared on open).  A deadline bounds
    the wait so a missing/legacy target can never wedge the scroll reports.
    """
    if not pending:
        return True
    ref = str(pending.get("ref") or "")
    if ref and ref in (visible_refs or ()):
        return True
    return now >= float(pending.get("until") or 0.0)


def avatar_css_radius(pct) -> float:
    """CSS ``border-radius`` (percent of the box) for a rounding setting.

    ``include.avatars.rounded_avatar`` interprets ``radius_pct`` as a
    percentage of the half-size (100 = full circle), while a CSS percentage is
    relative to the whole box — so the equivalent CSS value is half of it.
    """
    try:
        value = max(0, min(100, int(pct or 0)))
    except (TypeError, ValueError):
        value = 20
    return value / 2.0


def poll_allowed(state) -> bool:
    """Whether the chat scroll poll may run JavaScript for *state*.

    While the application is inactive nobody reads the chat, so the 250 ms
    ``runJavaScript`` per visible view is skipped; the timer keeps running and
    resumes on activation.  ``stanza:`` control links are only produced by
    user interaction, so no relay is lost.
    """
    try:
        return state == QtCore.Qt.ApplicationState.ApplicationActive
    except Exception:  # noqa: BLE001
        return True


def share_payload(link_url: str, media_url: str, media_kind: str,
                  selected_text: str) -> str:
    """The content a chat context menu should offer to share, or "".

    Priority: a media URL, then a link URL, then the selected text.  Only
    ``http(s)`` URLs are shareable — internal ``stanza:``/``data:`` links are
    not.
    """
    def _web(url: str) -> bool:
        return (url or "").lower().startswith(("http://", "https://"))

    if media_kind and _web(media_url):
        return media_url
    if _web(link_url):
        return link_url
    return (selected_text or "").strip()


def _media_type_name(media_type) -> str:
    """Map QWebEngineContextMenuRequest.MediaType to image/audio/video.

    PyQt6 exposes the members prefixed (``MediaTypeImage``); the unprefixed
    spellings are tried too for other bindings.
    """
    if not HAS_WEBENGINE or media_type is None:
        return ""
    from PyQt6 import QtWebEngineCore
    enum = getattr(QtWebEngineCore.QWebEngineContextMenuRequest,
                   "MediaType", None)
    if enum is None:
        return ""
    for member, label in (("MediaTypeImage", "image"),
                          ("MediaTypeAudio", "audio"),
                          ("MediaTypeVideo", "video"),
                          ("Image", "image"), ("Audio", "audio"),
                          ("Video", "video")):
        try:
            if media_type == getattr(enum, member):
                return label
        except Exception:
            pass
    return ""


def _stanza_media_link(link_url: str):
    """``"stanza:view:<kind>/<urlencoded>"`` -> ``(kind, url)`` or ``None``.

    The chat's previews wrap media in such a link and the original URL lives in
    its href; the DOM ``src`` of an image is only a data-URI thumbnail.
    """
    if not link_url.startswith("stanza:view:"):
        return None
    kind, sep, encoded = link_url[len("stanza:view:"):].partition("/")
    if not sep or kind not in ("image", "audio", "video"):
        return None
    return kind, unquote(encoded)


def context_menu_values(data) -> tuple[str, str, str, str]:
    """``(media_url, media_kind, link_url, selected_text)``.

    *data* is the ``QWebEngineContextMenuRequest`` from
    ``QWebEngineView.lastContextMenuRequest()`` (or ``None``); the helper also
    works with a plain test double exposing the same methods.
    """
    if data is None:
        return "", "", "", ""
    media_url = ""
    media = data.mediaUrl()
    if media is not None and not media.isEmpty():
        media_url = media.toString()
    kind = _media_type_name(data.mediaType())
    link_url = data.linkUrl().toString() if data.linkUrl() else ""
    selected = data.selectedText() or ""
    stanza_media = _stanza_media_link(link_url)
    if stanza_media is not None:
        link_kind, original = stanza_media
        kind = kind or link_kind
        if not media_url.lower().startswith(("http://", "https://")):
            # An embedded image reports its data-URI thumbnail as the media
            # URL; the shareable original is in the stanza:view: link.
            media_url = original
    return media_url, kind, link_url, selected


class _JumpButtonMixin:
    """Floating 'jump to bottom' button for either chat backend."""

    def _create_jump_button(self):
        button = QtWidgets.QToolButton(self)
        button.setText("\u25bc")
        button.setAutoRaise(True)
        button.setToolTip(tr("chat_scroll_to_bottom"))
        button.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        button.setFixedSize(34, 34)
        button.setStyleSheet(
            "QToolButton {"
            "  background: #ececec;"
            "  color: #555; border: none; border-radius: 17px;"
            "  font-size: 18px;"
            "}"
            "QToolButton:hover { background: #d9d9d9; }")
        button.clicked.connect(self._on_jump_clicked)
        button.hide()
        self._jump_button = button
        self._init_jump_state()

    def _position_fab_buttons(self):
        """Lay the floating buttons (``@`` left, ``♥`` right) centred in a row."""
        jump = getattr(self, "_jump_button", None)
        mention = getattr(self, "_mention_button", None)
        reaction = getattr(self, "_reaction_button", None)
        shown = [b for b in (mention, jump, reaction)
                 if b is not None and b.isVisible()]
        if not shown:
            return
        gap = 8
        total = sum(b.width() for b in shown) + gap * (len(shown) - 1)
        x = (self.width() - total) // 2
        y = self.height() - 34 - 16
        for button in (mention, jump, reaction):
            if button is None or not button.isVisible():
                continue
            button.move(x, y)
            x += button.width() + gap

    def _position_jump_button(self):
        self._position_fab_buttons()

    def _update_jump_button(self):
        at_bottom = self.scroll_fraction() >= 0.999
        show = (not at_bottom) and getattr(self, "_overflow", False)
        self._set_jump_visible(show)

    def _set_jump_visible(self, show: bool):
        button = getattr(self, "_jump_button", None)
        if button is None:
            return
        if button.isVisible() != show:
            button.setVisible(show)
        self._position_jump_button()
    def _find_last_visible_ref(self):
        """Return (ref, ts, sid) of the last visible message or ("", "", "")."""
        return ("", "", "")

    # ── New-message counter + two-step jump ───────────────────────

    def set_mds_throttle(self, seconds: int) -> None:
        """Remember the XEP-0490 partial-display throttle interval."""
        try:
            self._seen_throttle_ms = max(1, min(30, int(seconds))) * 1000
        except (TypeError, ValueError):
            self._seen_throttle_ms = 3000

    def _emit_last_seen(self, ref: str = "", ts: str = "",
                        sid: str = "") -> None:
        """Publish the newest message that scrolled into view.

        The value is forwarded only when it differs from the last one, so a
        held scroll position does not re-announce the same message.  The
        owner (``MainWindow``) applies the throttling to the server update.
        """
        ref, ts, sid = str(ref or ""), str(ts or ""), str(sid or "")
        same = (ref, ts, sid) == (self._last_seen_ref, self._last_seen_ts,
                                  self._last_seen_sid)
        if same:
            return
        logger.debug("SEEN[emit] ref=%r ts=%r sid=%r empty=%s",
                     ref, ts, sid, not (ref or ts or sid))
        self._last_seen_ref, self._last_seen_ts, self._last_seen_sid = (
            ref, ts, sid)
        if not (ref or ts or sid):
            return
        try:
            self.last_seen_changed.emit(ref, ts, sid)
        except Exception:
            pass

    def _maybe_emit_last_seen(self, force: bool = False):
        # The seen point only matters while the view is scrolled up; a view at
        # the bottom is "read" and its owner (the bottom report) handles that.
        if getattr(self, "_scroll_suspended", False):
            self._anchor_move_pending = False
            return
        if getattr(self, "_deferred_scroll", None) is not None:
            self._anchor_move_pending = False
            return
        if not force and not self.is_scrolled_up():
            self._anchor_move_pending = False
            return
        try:
            self._find_last_visible_ref()
        except Exception:
            pass

    def request_anchor_update(self) -> None:
        """Refresh the unread anchor after a focus/activation event."""
        if not self.is_scrolled_up():
            self._anchor_move_pending = False
            return
        self._anchor_update_armed = True
        self._anchor_move_pending = True
        self._maybe_emit_last_seen(force=True)

    def consume_anchor_move(self) -> bool:
        """Take the one-shot permission to move the unread divider."""
        pending = bool(getattr(self, "_anchor_move_pending", False))
        self._anchor_move_pending = False
        return pending

    def suspend_scroll_reports(self) -> None:
        """Ignore bottom/seen reports while a programmatic scroll is pending."""
        self._follow_bottom = False
        self._scroll_suspended = True

    def resume_scroll_reports(self) -> None:
        self._scroll_suspended = False

    def prepare_anchor_restore(self) -> None:
        """Open an unread window at a neutral position until the anchor lands.

        ``_render_all`` re-creates the document before the read-anchor scroll
        is queued.  Keeping the previous bottom fraction would make every
        buffered chunk scroll to the newest message (and the later anchor jump
        could lose the race), so the view starts neutral and ignores bottom
        reports until the anchor is confirmed.
        """
        self._user_scrolled = False
        self._divider_passed_emitted = False
        page = getattr(self, "page", None)
        if callable(page):
            try:
                page().runJavaScript("window.__stanzaUserScrolled = 0;")
            except (RuntimeError, AttributeError):
                pass
        self._fraction = 0.0
        self._near_top_hit = False
        self._last_scroll_offset = None
        self._scroll_direction = ""
        self._anchor_update_armed = True
        self._anchor_move_pending = False
        self._anchor_scroll = None
        self._anchor_restore_pending = True
        self._bottom_locked = True
        self._follow_bottom = False
        self._scroll_suspended = True

    def cancel_anchor_restore(self) -> None:
        """Stop waiting for a read-anchor scroll (fallback is taking over)."""
        self._anchor_scroll = None
        self._anchor_restore_pending = False
        self._follow_bottom = False
        self._scroll_suspended = False

    def anchor_restore_pending(self) -> bool:
        return bool(self._anchor_restore_pending)

    def release_bottom_lock(self) -> None:
        """Allow the next actual bottom position to mark the chat read."""
        self._bottom_locked = False

    def _flush_pending_seen(self):
        pending = getattr(self, "_pending_seen", None)
        if not pending:
            return
        try:
            self.last_seen_changed.emit(pending[0], pending[1], pending[2])
        except Exception:
            pass
        self._pending_seen = None

    def _init_jump_state(self):
        self._new_count = 0
        self._first_unread_id = ""
        self._jumped_once = False
        self._last_seen_ref = ""
        self._last_seen_ts = ""
        self._last_seen_sid = ""
        self._pending_seen = None
        self._seen_throttle_ms = 3000
        self._seen_throttle_timer = QtCore.QTimer(self)
        self._seen_throttle_timer.setSingleShot(True)
        self._seen_throttle_timer.timeout.connect(self._flush_pending_seen)
        self._update_jump_label()

    def is_scrolled_up(self) -> bool:
        """True while the view overflows and is not at the very bottom."""
        return (bool(getattr(self, "_overflow", False))
                and self.scroll_fraction() < 0.999)

    def note_new_message(self, target_id: str = "") -> None:
        """Count a message that arrived while the user was scrolled up."""
        self._new_count += 1
        if not self._first_unread_id and target_id:
            self._first_unread_id = target_id
        self._update_jump_label()

    def seed_unseen(self, count: int, target_id: str = "") -> None:
        """Count the messages already on screen below the stored read point.

        Called once the whole tail has been rendered: an unread conversation
        opens scrolled to its read anchor, so the unseen block is already in
        the DOM and must reach the jump button before any new message arrives
        (:meth:`note_new_message` only fires for live arrivals).  A non-positive
        *count* leaves the indicator untouched — reaching the bottom resets it
        through :meth:`_reset_unread_indicator` instead.
        """
        if count <= 0:
            return
        self._new_count = int(count)
        if target_id and not self._first_unread_id:
            self._first_unread_id = target_id
        self._jumped_once = False
        self._update_jump_label()
        self._update_jump_button()

    def set_unseen_count(self, count: int, target_id: str | None = None) -> None:
        """Set the jump-to-bottom counter to *count*.

        The number is owned by ``MainWindow`` and mirrors the conversation's
        unread counter in the roster (so it ticks down as messages are seen).
        *target_id*, when given, updates the first-unseen click target; ``None``
        leaves it untouched.  A non-positive *count* clears the target.
        """
        self._new_count = max(0, int(count or 0))
        if target_id is not None:
            self._first_unread_id = str(target_id) if self._new_count > 0 else ""
        self._update_jump_label()
        self._update_jump_button()

    def set_unseen_target(self, target_id: str) -> None:
        """Refresh the first-unseen click target without touching the count."""
        self._first_unread_id = str(target_id or "")

    def clear_unread_separator(self) -> bool:
        """Drop the inline "unread messages" divider; ``False`` if unsupported.

        Both backends can remove the divider in place, so marking a
        conversation read does not need a full re-render (which would restart
        the deferred anchor scroll and move the reading position).
        """
        return False

    def _reset_unread_indicator(self) -> None:
        if not (getattr(self, "_new_count", 0)
                or getattr(self, "_first_unread_id", "")
                or getattr(self, "_jumped_once", False)):
            return
        self._new_count = 0
        self._first_unread_id = ""
        self._jumped_once = False
        self._update_jump_label()

    @staticmethod
    def _jump_label(count: int) -> str:
        if count <= 0:
            return "\u25bc"
        return "\u25bc " + ("99+" if count > 99 else str(count))

    def _on_jump_clicked(self) -> None:
        if (self._new_count > 0 and self._first_unread_id
                and not self._jumped_once and self._jump_has_target()):
            self._jumped_once = True
            self.scroll_to_message(self._first_unread_id, highlight=False)
        else:
            self._reset_unread_indicator()
            self.scroll_to_bottom()

    def _jump_has_target(self) -> bool:
        """Whether the backend can scroll to a specific message."""
        return False

    def _update_jump_label(self):
        button = getattr(self, "_jump_button", None)
        if button is None:
            return
        text = self._jump_label(getattr(self, "_new_count", 0))
        if button.text() != text:
            button.setText(text)
            button.setFixedSize(max(34, button.sizeHint().width() + 8), 34)
        self._position_jump_button()

    # ── Mention jump button (floating "@ N", left of "▼ N") ───────

    @staticmethod
    def _mention_label(count: int) -> str:
        if count <= 0:
            return "@"
        return "@ " + ("99+" if count > 99 else str(count))

    def _init_mention_state(self):
        self._mention_count = 0
        self._update_mention_label()
        self._update_mention_button()

    def set_mention_count(self, count: int) -> None:
        """Show/refresh the floating ``@`` button with the mention count."""
        try:
            self._mention_count = max(0, int(count or 0))
        except (TypeError, ValueError):
            self._mention_count = 0
        self._update_mention_label()
        self._update_mention_button()

    def _update_mention_button(self):
        self._set_mention_visible(getattr(self, "_mention_count", 0) > 0)

    def _on_mention_clicked(self) -> None:
        try:
            self.mention_jump_requested.emit()
        except Exception:
            pass

    def _create_mention_button(self):
        button = QtWidgets.QToolButton(self)
        button.setText("@")
        button.setAutoRaise(True)
        button.setToolTip(tr("chat_jump_mention"))
        button.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        button.setFixedSize(34, 34)
        button.setStyleSheet(
            "QToolButton {"
            "  background: #ececec;"
            "  color: #555; border: none; border-radius: 17px;"
            "  font-size: 18px;"
            "}"
            "QToolButton:hover { background: #d9d9d9; }")
        button.clicked.connect(self._on_mention_clicked)
        button.hide()
        self._mention_button = button
        self._init_mention_state()

    def _update_mention_label(self):
        button = getattr(self, "_mention_button", None)
        if button is None:
            return
        text = self._mention_label(getattr(self, "_mention_count", 0))
        if button.text() != text:
            button.setText(text)
            button.setFixedSize(max(34, button.sizeHint().width() + 8), 34)
        self._position_fab_buttons()

    def _set_mention_visible(self, show: bool):
        button = getattr(self, "_mention_button", None)
        if button is None:
            return
        if button.isVisible() != show:
            button.setVisible(show)
        self._position_fab_buttons()

    # ── Reaction jump button (floating "♥ N", right of "▼ N") ─────

    @staticmethod
    def _reaction_label(count: int) -> str:
        if count <= 0:
            return "\u2665"
        return "\u2665 " + ("99+" if count > 99 else str(count))

    def _init_reaction_state(self):
        self._reaction_count = 0
        self._update_reaction_label()
        self._update_reaction_button()

    def set_reaction_count(self, count: int) -> None:
        """Show/refresh the floating heart with the unseen-reaction count."""
        try:
            self._reaction_count = max(0, int(count or 0))
        except (TypeError, ValueError):
            self._reaction_count = 0
        self._update_reaction_label()
        self._update_reaction_button()

    def _update_reaction_button(self):
        self._set_reaction_visible(getattr(self, "_reaction_count", 0) > 0)

    def _on_reaction_clicked(self) -> None:
        try:
            self.reaction_jump_requested.emit()
        except Exception:
            pass

    def _create_reaction_button(self):
        button = QtWidgets.QToolButton(self)
        button.setText("\u2665")
        button.setAutoRaise(True)
        button.setToolTip(tr("chat_jump_reaction"))
        button.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        button.setFixedSize(34, 34)
        button.setStyleSheet(
            "QToolButton {"
            "  background: #ececec;"
            "  color: #c0392b; border: none; border-radius: 17px;"
            "  font-size: 16px;"
            "}"
            "QToolButton:hover { background: #d9d9d9; }")
        button.clicked.connect(self._on_reaction_clicked)
        button.hide()
        self._reaction_button = button
        self._init_reaction_state()

    def _update_reaction_label(self):
        button = getattr(self, "_reaction_button", None)
        if button is None:
            return
        text = self._reaction_label(getattr(self, "_reaction_count", 0))
        if button.text() != text:
            button.setText(text)
            button.setFixedSize(max(34, button.sizeHint().width() + 8), 34)
        self._position_fab_buttons()

    def _set_reaction_visible(self, show: bool):
        button = getattr(self, "_reaction_button", None)
        if button is None:
            return
        if button.isVisible() != show:
            button.setVisible(show)
        self._position_fab_buttons()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_fab_buttons()


if HAS_WEBENGINE:

    class _ChatBridge(QtCore.QObject):
        """Bridge exposed to JavaScript via QWebChannel."""

        link_clicked = QtCore.pyqtSignal(str)
        file_transfer_accept = QtCore.pyqtSignal(str)
        file_transfer_reject = QtCore.pyqtSignal(str)
        near_top = QtCore.pyqtSignal()
        scroll_fraction = QtCore.pyqtSignal(float)
        jump_clicked = QtCore.pyqtSignal()
        mention_clicked = QtCore.pyqtSignal()
        reaction_clicked = QtCore.pyqtSignal()
        reply_requested = QtCore.pyqtSignal(str, str, str, str)  # reply_id, author, sender, snippet

        @QtCore.pyqtSlot(str)
        def on_link_clicked(self, url: str):
            self.link_clicked.emit(url)

        @QtCore.pyqtSlot(str)
        def on_ft_accept(self, sid: str):
            self.file_transfer_accept.emit(sid)

        @QtCore.pyqtSlot(str)
        def on_ft_reject(self, sid: str):
            self.file_transfer_reject.emit(sid)

        @QtCore.pyqtSlot()
        def on_near_top(self):
            self.near_top.emit()

        @QtCore.pyqtSlot(float)
        def on_scroll_fraction(self, fraction: float):
            self.scroll_fraction.emit(fraction)

        @QtCore.pyqtSlot()
        def on_jump_clicked(self):
            self.jump_clicked.emit()

        @QtCore.pyqtSlot()
        def on_mention_clicked(self):
            self.mention_clicked.emit()

        @QtCore.pyqtSlot()
        def on_reaction_clicked(self):
            self.reaction_clicked.emit()

        @QtCore.pyqtSlot(str, str, str, str)
        def on_reply(self, reply_id: str, author: str, sender: str, snippet: str):
            self.reply_requested.emit(reply_id, author, sender, snippet)

    class _StanzaPage(QtWebEngineCore.QWebEnginePage):
        """QWebEnginePage that routes clicks to Python via navigation.

        Anchors (links, mentions, reply, MAM) navigate to their ``href``;
        this page intercepts those requests and hands them to the view's
        ``link_clicked`` signal instead of loading them inside the chat.
        """

        def __init__(self, view, parent=None):
            super().__init__(parent)
            self._view = view
            try:
                self.renderProcessTerminated.connect(
                    self._on_render_process_terminated)
                self.renderProcessPidChanged.connect(
                    self._on_render_process_pid_changed)
            except (AttributeError, TypeError, RuntimeError):
                # Older Qt builds may not expose these diagnostics.
                pass

        def _on_render_process_terminated(self, status, exit_code):
            try:
                pending = len(getattr(self._view, "_pending", ()) or ())
            except Exception:  # noqa: BLE001 - diagnostics only
                pending = -1
            logger.error(
                "chat renderer terminated: status=%s code=%s pending=%d "
                "ready=%s", status, exit_code, pending,
                getattr(self._view, "_ready", None))

        def _on_render_process_pid_changed(self, pid):
            logger.debug("chat renderer pid=%s", pid)

        def acceptNavigationRequest(self, url, _type, is_main_frame):
            return self._view._accept_navigation(url)

    class ChatView(_JumpButtonMixin, QtWebEngineWidgets.QWebEngineView):
        supports_prepared = True
        """Chat display widget backed by QWebEngineView."""

        link_clicked = QtCore.pyqtSignal(str)
        near_top = QtCore.pyqtSignal()
        bottom_reached = QtCore.pyqtSignal()
        reply_requested = QtCore.pyqtSignal(str, str, str, str)
        document_lost = QtCore.pyqtSignal()
        last_seen_changed = QtCore.pyqtSignal(str, str, str)
        mention_jump_requested = QtCore.pyqtSignal()
        reaction_jump_requested = QtCore.pyqtSignal()
        zoom_changed = QtCore.pyqtSignal(float)
        media_save_requested = QtCore.pyqtSignal(str)       # url
        media_copy_requested = QtCore.pyqtSignal(str)       # url
        media_open_requested = QtCore.pyqtSignal(str, str)  # url, kind
        share_requested = QtCore.pyqtSignal(str)            # shared content
        bookmark_requested = QtCore.pyqtSignal(str)         # xmpp: room jid
        add_contact_requested = QtCore.pyqtSignal(str)      # xmpp: contact jid
        note_requested = QtCore.pyqtSignal(str)             # selected text
        reaction_anchor = QtCore.pyqtSignal(int, int, int, int)  # x, y, w, h
        anchor_scroll_failed = QtCore.pyqtSignal()
        divider_passed = QtCore.pyqtSignal()
        anchor_visible = QtCore.pyqtSignal(str)
        viewport_settled = QtCore.pyqtSignal()

        _LOAD_RETRY_LIMIT = 5
        _MAX_DOM_MESSAGES = 500   # oldest message nodes trimmed past this
        #: Upper bound on waiting for a read-anchor scroll to become visible.
        _ANCHOR_SCROLL_TIMEOUT_S = 2.0

        def __init__(self, theme: ChatThemeFactory, parent=None):
            super().__init__(parent)
            self._theme = theme
            self.mention_senders = False
            self.highlight_nick = ""
            self._zoom = 1.0
            # CSS fallback for the avatar rounding: the data-URI clip already
            # rounds PNG/JPEG/GIF, but a format Qt cannot decode (e.g. an
            # animated WebP) would otherwise render with square corners.
            self._avatar_radius = 20
            self._last_edit_ref = ""
            self._last_reply_ref = ""
            self._last_mention_ref = ""
            self._last_xmpp_ref = ""
            self._last_jump_ref = ""
            self._bridge = _ChatBridge()
            self._bridge.link_clicked.connect(self.link_clicked)
            self._bridge.near_top.connect(self._on_bridge_near_top)
            self._notes_enabled = False
            self._fraction = 1.0
            self._overflow = False
            self._near_top_hit = False
            self._at_bottom_hit = True
            self._visible_refs: list[str] = []
            self._bridge.scroll_fraction.connect(self._set_fraction)
            self._bridge.jump_clicked.connect(self._on_jump_clicked)
            self._bridge.mention_clicked.connect(self._on_mention_clicked)
            self._bridge.reaction_clicked.connect(self._on_reaction_clicked)
            self._bridge.reply_requested.connect(self.reply_requested)

            self._page = _StanzaPage(self, parent=self)
            self.setPage(self._page)
            self._init_jump_state()
            self._init_mention_state()
            self._init_reaction_state()

            channel = QtWebChannel.QWebChannel()
            channel.registerObject("bridge", self._bridge)
            self._page.setWebChannel(channel)

            try:
                self._page.javaScriptConsoleMessage.connect(
                    self._on_js_console)
            except (AttributeError, RuntimeError):
                pass

            # Messages added before the (async) page load completes would see
            # no #chat node; buffer them until the load has finished.
            self._pending: list[str] = []
            self._pending_highlight = ""
            self._pending_unread_flash = False
            self._ready = False
            self._deferred_scroll: tuple | None = None
            # User-scroll/divider lifecycle: programmatic anchor restores and
            # renders must never remove the unread divider by themselves.
            self._user_scrolled = False
            self._divider_passed_emitted = False
            # True while a parked scroll (the read-anchor resume) has not been
            # applied yet: until the first poll that observes the new position,
            # a "sitting at the bottom" report would be the empty document and
            # would mark the freshly opened conversation as read.
            self._scroll_suspended = False
            # True after an automatic read-anchor restore until the user
            # actually scrolls away from the bottom.  A programmatic jump to a
            # short unread block can otherwise look like "reached the newest
            # message" on the next poll and clear the unread divider before the
            # user has read anything.
            self._bottom_locked = False
            # True while a scroll_to_bottom() has not been confirmed by the
            # next poll: a fast reply appended in that window must still follow
            # the bottom, even though scroll reports are suspended.
            self._follow_bottom = False
            # The programmatic jump to the read anchor, while its target has
            # not been confirmed visible yet (``{"kind", "target", "ref",
            # "until"}``).  Kept until a poll sees the target in the viewport,
            # so the page's transient bottom position cannot mark unread rows.
            self._anchor_scroll: dict | None = None
            # A user/media jump target that is re-centred for a short settle
            # window: media previews and avatars load after the first
            # scrollIntoView and can shift the target out of the viewport.
            self._jump_pin_target = ""
            self._jump_pin_until = 0.0
            # True from a render with an unread boundary until the read-anchor
            # scroll is confirmed (or its fallback runs).  A transient bottom
            # during that window must never mark the conversation read.
            self._anchor_restore_pending = False
            self._load_failures = 0
            self._last_seen_cache = ("", "", "")
            # Anchor movement policy: the unread divider only follows a
            # focus/activation update, the start of an upward scroll away from
            # the bottom, or reaching the bottom.  A downward read must not
            # reflow the chat for every newly visible message.
            self._last_scroll_offset = None
            self._scroll_direction = ""
            self._anchor_update_armed = True
            self._anchor_move_pending = False
            self._loading = False
            self.loadFinished.connect(self._on_load_finished)
            self.loadStarted.connect(self._on_load_started)
            # Chromium handles Ctrl+wheel itself once the page owns focus, so
            # our wheelEvent is never called; the scroll poll below also
            # relays scroll/pinch zoom by comparing QWebEngineView.zoomFactor()
            # against the tracked value (Qt 6 has no zoomFactorChanged signal).

            self._scroll_poll = QtCore.QTimer(self)
            self._scroll_poll.setInterval(250)
            self._scroll_poll.timeout.connect(self._poll_scroll_position)
            self._show_poll = QtCore.QTimer(self)
            self._show_poll.setSingleShot(True)
            self._show_poll.setInterval(120)
            self._show_poll.timeout.connect(self._poll_scroll_position)

            # Load the empty page
            self._load_empty()

        def shutdown(self) -> None:
            """Stop the scroll poll and drop buffers on tab teardown.

            Called from ``ChatWidget.detach`` right before the tab widget is
            ``deleteLater``-ed; the page itself is freed with the view.
            """
            try:
                self._scroll_poll.stop()
                self._show_poll.stop()
            except RuntimeError:
                pass
            self._ready = False
            self._pending.clear()
            self._deferred_scroll = None
            self._anchor_scroll = None
            self._anchor_restore_pending = False
            self._follow_bottom = False
            self._scroll_suspended = False
            self._clear_jump_pin()

        def _clear_jump_pin(self) -> None:
            self._jump_pin_target = ""
            self._jump_pin_until = 0.0

        def wheelEvent(self, event):
            """Ctrl+wheel resizes the chat text instead of scrolling."""
            if (event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier
                    and event.angleDelta().y()):
                step = 0.1 if event.angleDelta().y() > 0 else -0.1
                self.set_chat_zoom(clamp_zoom(self._zoom + step))
                self.zoom_changed.emit(self._zoom)
                event.accept()
                return
            # The user takes over scrolling: stop re-centring the jump target
            # and never pull a fast reply back down over their position.
            self._follow_bottom = False
            self._clear_jump_pin()
            super().wheelEvent(event)

        def _on_load_started(self):
            self._loading = True

        def set_chat_zoom(self, factor: float):
            """Set a persisted text-scale factor (applied to the whole page)."""
            self._zoom = clamp_zoom(factor)
            self.setZoomFactor(self._zoom)

        def set_media_thumbnail(self, url: str, data_uri: str) -> None:
            """Swap a loading placeholder for the ready thumbnail data-URI.

            The thumbnail is already scaled to fit ``media_preview_size`` in
            both dimensions, so dropping the forced ``width`` lets a portrait
            image show at its real (bounded) size instead of being stretched
            into a tall preview.  The message grows, so scroll back to the end
            when the view was already there.
            """
            if not self._ready or not url:
                return
            safe_url = json.dumps(url)
            safe_uri = json.dumps(data_uri or "")
            stick = 1 if self._fraction >= 0.999 else 0
            self.page().runJavaScript(f"""
            (function() {{
                var target = {safe_url};
                document.querySelectorAll('img.stanza-media-thumb').forEach(
                    function (img) {{
                        if (img.getAttribute('data-media-url') !== target) return;
                        img.onload = function () {{
                            if (!img.classList.contains(
                                    'stanza-inline-thumb')) {{
                                img.removeAttribute('width');
                            }}
                            if ({stick}) {{
                                window.scrollTo(0, document.body.scrollHeight);
                            }}
                        }};
                        img.src = {safe_uri};
                        var parent = img.parentNode;
                        if (parent && parent.classList) {{
                            parent.classList.remove('stanza-media-loading');
                        }}
                    }});
                document.querySelectorAll('video[data-media-url]').forEach(
                    function (vid) {{
                        if (vid.getAttribute('data-media-url') !== target) return;
                        vid.poster = {safe_uri};
                    }});
                document.querySelectorAll('.stanza-media-gated').forEach(
                    function (el) {{
                        if (el.getAttribute('data-media-url') !== target) return;
                        var img = document.createElement('img');
                        img.className = 'stanza-media-thumb';
                        img.setAttribute('data-media-url', target);
                        img.style.width = '100%';
                        img.style.height = '100%';
                        img.style.objectFit = 'contain';
                        img.src = {safe_uri};
                        el.classList.remove('stanza-media-gated');
                        el.innerHTML = '';
                        el.appendChild(img);
                    }});
            }})();
            """)

        def contextMenuEvent(self, event):
            """Show our own chat context menu (never the engine's)."""
            data = None
            try:
                data = self.lastContextMenuRequest()
            except Exception:
                logger.debug("lastContextMenuRequest failed", exc_info=True)
            media_url, kind, link_url, selected = context_menu_values(data)
            content = share_payload(link_url, media_url, kind, selected)
            if media_url and kind:
                self._show_media_menu(event, media_url, kind, content)
                return
            self._show_context_menu(event, link_url, selected, content)

        def _show_media_menu(self, event, url: str, kind: str,
                             share_content: str = "") -> None:
            menu = QtWidgets.QMenu(self)
            menu.addAction(tr("media_copy_link"),
                           lambda: self.media_copy_requested.emit(url))
            menu.addAction(tr("media_save"),
                           lambda: self.media_save_requested.emit(url))
            if share_content:
                menu.addAction(
                    tr("ctx_share"),
                    lambda c=share_content: self.share_requested.emit(c))
            if kind in ("audio", "video"):
                menu.addSeparator()
                menu.addAction(
                    tr("media_open_viewer"),
                    lambda u=url, k=kind: self.media_open_requested.emit(u, k))
                if kind == "video":
                    menu.addAction(
                        tr("media_fullscreen"),
                        lambda u=url: self.media_open_requested.emit(
                            u, "video_fs"))
            menu.exec(event.globalPos())

        def _show_context_menu(self, event, link_url: str, selected: str,
                               share_content: str) -> None:
            """The standard chat menu: share / copy link / open / select all."""
            menu = QtWidgets.QMenu(self)
            web_link = link_url.lower().startswith(("http://", "https://"))
            xmpp = self._xmpp_menu_target(link_url)
            if share_content:
                menu.addAction(
                    tr("ctx_share"),
                    lambda c=share_content: self.share_requested.emit(c))
            if xmpp is not None:
                jid, action = xmpp
                menu.addAction(
                    tr("media_copy_link"),
                    lambda u=link_url:
                    QtWidgets.QApplication.clipboard().setText(u))
                if action != "roster" and action != "subscribe":
                    menu.addAction(
                        tr("ctx_bookmark_add"),
                        lambda j=jid: self.bookmark_requested.emit(j))
                if action not in ("join",):
                    menu.addAction(
                        tr("ctx_add_contact_short"),
                        lambda j=jid: self.add_contact_requested.emit(j))
            elif web_link:
                menu.addAction(
                    tr("media_copy_link"),
                    lambda u=link_url: QtWidgets.QApplication.clipboard().setText(u))
                menu.addAction(
                    tr("ctx_open_link"),
                    lambda u=link_url: QtGui.QDesktopServices.openUrl(
                        QtCore.QUrl(u)))
            elif selected:
                menu.addAction(
                    tr("ctx_copy"),
                    lambda t=selected: QtWidgets.QApplication.clipboard().setText(t))
            if selected and getattr(self, "_notes_enabled", False):
                menu.addAction(
                    tr("chat_to_note"),
                    lambda t=selected: self.note_requested.emit(t))
            menu.addSeparator()
            menu.addAction(tr("ctx_select_all"), self._select_all)
            menu.exec(event.globalPos())

        def _find_last_visible_ref(self):
            """Ask the page for the bottom-most message visible in the viewport.

            The result arrives asynchronously through :meth:`_last_seen_result`;
            the cached tuple is returned so the caller can keep its synchronous
            contract.
            """
            try:
                if not getattr(self, "_ready", False):
                    return getattr(self, "_last_seen_cache", ("", "", ""))
                js = """
(function(){
  var msgs = document.querySelectorAll('#chat .stanza-message');
  if (!msgs.length) return {ref:'', ts:'', sid:''};
  var vh = window.innerHeight || document.documentElement.clientHeight;
  var best = null;
  for (var i = msgs.length - 1; i >= 0; i--) {
    var el = msgs[i];
    var r = el.getBoundingClientRect();
    if (r.bottom > 0 && r.top < vh) { best = el; break; }
  }
  if (!best) return {ref:'', ts:'', sid:''};
  var sid = best.getAttribute('data-stanza-sid') || '';
  var ref = best.getAttribute('data-stanza-id')
      || best.getAttribute('data-reply-id') || sid;
  var ts = best.getAttribute('data-stanza-time') || '';
  return {ref: ref, ts: ts, sid: sid};
})();
"""
                self._page.runJavaScript(js, self._last_seen_result)
            except Exception:
                pass
            return getattr(self, "_last_seen_cache", ("", "", ""))

        def _last_seen_result(self, result):
            try:
                if not isinstance(result, dict):
                    return
                if (self._scroll_suspended
                        or self._deferred_scroll is not None):
                    self._anchor_move_pending = False
                    return
                ref = str(result.get("ref") or "")
                ts = str(result.get("ts") or "")
                sid = str(result.get("sid") or "")
                if (ref, ts, sid) != getattr(self, "_last_seen_cache", None):
                    logger.debug("SEEN[view] ref=%r ts=%r sid=%r raw=%r",
                                 ref, ts, sid, result)
                self._last_seen_cache = (ref, ts, sid)
                self._emit_last_seen(ref, ts, sid)
                self._anchor_move_pending = False
            except Exception:
                pass

        @staticmethod
        def _xmpp_menu_target(link_url: str):
            """Return ``(jid, action)`` for an ``xmpp:`` link, else ``None``.

            ``join`` is a conference, ``roster``/``subscribe`` a plain contact;
            a bare ``xmpp:user@server`` is ambiguous (both entries are offered).
            """
            from stanza_im.include.xmpp_uri import parse_xmpp_uri
            if not (link_url or "").lower().startswith("xmpp:"):
                return None
            parsed = parse_xmpp_uri(link_url)
            if not parsed:
                return None
            jid = parsed.get("jid") or ""
            if "@" not in jid:
                return None
            return jid, (parsed.get("action") or "").lower()

        def _select_all(self) -> None:
            try:
                self.triggerPageAction(
                    QtWebEngineCore.QWebEnginePage.WebAction.SelectAll)
            except Exception:
                logger.debug("select all failed", exc_info=True)

        def _accept_navigation(self, url) -> bool:
            """Route a page navigation; return True to allow the load.

            Clicking an anchor (link/mention/MAM) requests a navigation to its
            ``href``; we forward the URL to ``link_clicked`` and deny the load
            inside the chat.  ``about:``/``data:`` are the mechanism
            ``setHtml`` uses to render the page itself (the initial load and
            reloads, with an ``about:blank`` base), so both must stay allowed —
            denying ``data:`` would wedge the page in a reload loop.
            """
            scheme = str(url.scheme()).lower()
            if scheme in ("stanza", "mam", "xmpp", "http", "https", "mailto"):
                self._schedule_content_probe()
                self.link_clicked.emit(url.toString())
                return False
            return scheme in ("about", "data", "") or not url.isValid()

        def _schedule_content_probe(self) -> None:
            """Schedule a check that the conversation survived the click.

            A denied/blocked link can, in rare cases, end with the page being
            reloaded to an empty document that still contains ``#chat``, which
            the loadFinished probe would miss.  If messages vanished, restore
            through ``document_lost``.
            """
            self._pre_click_messages = None  # unknown until measured
            def _count(result):
                if result is None:
                    return
                try:
                    self._pre_click_messages = int(result)
                except (TypeError, ValueError):
                    self._pre_click_messages = None
            try:
                self._page.runJavaScript(
                    "document.querySelectorAll('#chat .stanza-message').length",
                    _count)
            except RuntimeError:
                return
            QtCore.QTimer.singleShot(
                400, self._verify_after_click)

        def _verify_after_click(self) -> None:
            def _check(result):
                try:
                    after = int(result) if result is not None else 0
                except (TypeError, ValueError):
                    return
                pre = getattr(self, "_pre_click_messages", None)
                if after == 0 and (pre is None or pre > 0):
                    logger.warning(
                        "chat contents vanished after a click; restoring")
                    self.document_lost.emit()
            try:
                self._page.runJavaScript(
                    "document.querySelectorAll('#chat .stanza-message').length",
                    _check)
            except RuntimeError:
                pass

        def _on_load_finished(self, ok: bool):
            self._loading = False
            if ok:
                self._load_failures = 0
                self._ready = True
                self.setZoomFactor(self._zoom)
                self._install_scroll_js()
                self._install_jump_js()
                self._install_mention_js()
                self._install_reaction_js()
                self._install_action_js()
                self._apply_avatar_radius_css()
                # The floating buttons were created just now; replay the
                # counters that were seeded before the page was ready.
                self._update_jump_label()
                self._update_mention_label()
                self._update_reaction_label()
                self._update_jump_button()
                self._update_mention_button()
                self._update_reaction_button()
                self.page().runJavaScript(
                    "window.__stanzaNotesEnabled = %s;"
                    % ("true" if getattr(self, "_notes_enabled", False)
                       else "false"))
                # Only poll while the view is on screen; a background tab is
                # started by ``showEvent`` when it is first shown.
                if self.isVisible():
                    self._scroll_poll.start()
            else:
                self._load_failures += 1
                logger.warning("chat page load finished with error: %s",
                               self.url().toString())
                if self._load_failures >= self._LOAD_RETRY_LIMIT:
                    logger.error(
                        "chat page failed to load %d times in a row; "
                        "stopping reload attempts", self._load_failures)
                    self._ready = False
                    self._pending.clear()
                    return
                # A denied/blocked navigation (stanza:/mam:/mailto:) can emit
                # a spurious loadFinished(false) even though the current
                # document (#chat) is still alive. Probe the DOM instead of
                # wedging _ready=False forever.
                self._ready = False
                self._probe_chat_alive()
                return
            if self._pending:
                pending, self._pending = self._pending, []
                # One DOM/JS turn instead of one per buffered message: a MUC
                # join can seed a whole history page before the page is ready.
                self._append_chunk("".join(pending))
            # A scroll requested while the document was still empty (the
            # read-anchor resume) only becomes meaningful once the buffered
            # chunks above are in the DOM, so replay it last.
            self._flush_deferred_scroll()
            self._flush_pending_highlight()
            self._flush_pending_unread_flash()
            self.viewport_settled.emit()

        def _probe_chat_alive(self):
            """Check whether the ``#chat`` node survived a rejected load."""
            def _handle(result):
                if result == "ok":
                    self._ready = True
                    if self._pending:
                        pending, self._pending = self._pending, []
                        self._append_chunk("".join(pending))
                    self._flush_deferred_scroll()
                    self._flush_pending_highlight()
                    self._flush_pending_unread_flash()
                    self.viewport_settled.emit()
                elif self._load_failures >= self._LOAD_RETRY_LIMIT:
                    logger.error("chat document repeatedly lost (%d); "
                                 "stopping reload attempts",
                                 self._load_failures)
                    self._pending.clear()
                else:
                    logger.warning("chat document lost; reloading empty page")
                    self._load_empty()
                    self.document_lost.emit()
            try:
                self._page.runJavaScript(
                    "var n = document.getElementById('chat');"
                    " n ? 'ok' : 'missing'", _handle)
            except RuntimeError:
                if self._load_failures >= self._LOAD_RETRY_LIMIT:
                    logger.error("chat page unavailable; stopping reloads")
                    self._pending.clear()
                else:
                    self._load_empty()
                    self.document_lost.emit()

        def _on_js_console(self, level, message: str, line: int, source: str):
            logger.debug("chat JS [%s:%s] %s", source, line, message)

        _VISIBLE_REFS_JS_BODY = (
            "var y=window.scrollY||document.documentElement.scrollTop"
            "||document.body.scrollTop||0;"
            "var m=document.querySelectorAll('#chat .stanza-message');"
            "var vh=window.innerHeight||0;var out=[];"
            "for(var i=0;i<m.length;i++){var r=m[i].getBoundingClientRect();"
            "if(r.bottom>0&&r.top<vh){var ids=[m[i].getAttribute('data-stanza-id'),"
            "m[i].getAttribute('data-reply-id'),"
            "m[i].getAttribute('data-stanza-sid')];"
            "for(var j=0;j<ids.length;j++){if(ids[j])out.push(ids[j]);}}}"
            "var result=JSON.stringify(out);"
            "window.__stanzaVisibleCache=result;"
            "window.__stanzaVisibleCacheY=y;return result;"
        )

        _SCROLL_JS = """
        (function installStanzaScroll() {
            if (!window.__stanzaUserScrollHooked) {
                window.__stanzaUserScrollHooked = true;
                window.__stanzaUserScrolled = 0;
                window.__stanzaProgrammaticScroll = 0;
                window.__stanzaScrollDirty = 1;
                var markUserScroll = function () {
                    window.__stanzaUserScrolled = 1;
                };
                window.addEventListener('wheel', markUserScroll,
                                        {passive: true});
                window.addEventListener('touchmove', markUserScroll,
                                        {passive: true});
                window.addEventListener('keydown', markUserScroll, true);
            }
            if (!window.__stanzaScrollInstalled) {
                window.__stanzaScrollInstalled = true;
                var last = 0;
                window.addEventListener('scroll', function () {
                    window.__stanzaScrollDirty = 1;
                    if (!window.__stanzaProgrammaticScroll) {
                        window.__stanzaUserScrolled = 1;
                    }
                    var now = Date.now();
                    if (now - last < 120) return;
                    last = now;
                    if (!window.bridge) return;
                    var st = window.scrollY || 0;
                    var sh = document.body.scrollHeight;
                    var ih = window.innerHeight;
                    var max = Math.max(1, sh - ih);
                    window.bridge.on_scroll_fraction(Math.min(1, st / max));
                    if (st <= ih && window.__stanzaUserScrolled) {
                        window.bridge.on_near_top();
                    }
                });
            }
            if (!window.bridge) {
                if (window.QWebChannel && window.qt && qt.webChannelTransport) {
                    new QWebChannel(qt.webChannelTransport, function (channel) {
                        window.bridge = channel.objects.bridge;
                        installStanzaScroll();
                    });
                } else {
                    window.setTimeout(installStanzaScroll, 50);
                }
            }
        })();
        """

        def _install_scroll_js(self):
            self.page().runJavaScript(self._SCROLL_JS)

        def refresh_visible_refs(self) -> None:
            """Re-read the visible refs now (focus/OSD reconciliation)."""
            def _done(result):
                try:
                    refs = json.loads(result)
                    if isinstance(refs, list):
                        self._visible_refs = [str(ref) for ref in refs if ref]
                except (TypeError, ValueError, json.JSONDecodeError):
                    pass
                try:
                    self._maybe_emit_last_seen(force=True)
                finally:
                    self.viewport_settled.emit()
            if not getattr(self, "_ready", False):
                self.viewport_settled.emit()
                return
            try:
                self.page().runJavaScript(
                    "(function(){" + self._VISIBLE_REFS_JS_BODY + "})()",
                    _done)
            except RuntimeError:
                self.viewport_settled.emit()

        _FABS_JS = """
        (function ensureStanzaFabs() {
            var c = document.getElementById('stanza-fabs');
            if (c) return;
            c = document.createElement('div');
            c.id = 'stanza-fabs';
            c.style.cssText =
                'position:fixed;bottom:16px;left:50%;transform:translateX(-50%);' +
                'display:flex;gap:8px;align-items:center;z-index:9999;';
            document.body.appendChild(c);
        })();
        """

        _JUMP_JS = """
        (function installStanzaJump() {
            if (document.getElementById('stanza-jump')) return;
            var c = document.getElementById('stanza-fabs');
            if (!c) return;
            var d = document.createElement('div');
            d.id = 'stanza-jump';
            d.style.cssText =
                'width:34px;height:34px;line-height:34px;text-align:center;' +
                'border-radius:17px;background:#ececec;' +
                'color:#555;font-size:18px;cursor:pointer;' +
                'display:none;user-select:none;';
            d.style.order = '1';
            d.addEventListener('mouseenter', function () {
                d.style.background = '#d9d9d9';
            });
            d.addEventListener('mouseleave', function () {
                d.style.background = '#ececec';
            });
                d.addEventListener('click', function () {
                    window.__stanzaJumpPress = 1;
                    if (window.bridge && window.bridge.on_jump_clicked) {
                        window.bridge.on_jump_clicked();
                        window.__stanzaJumpPress = 0;
                    }
                });
            d.textContent = '\\u25bc';
            window.__stanzaJumpPress = 0;
            c.appendChild(d);
        })();
        """

        _MENTION_JS = """
        (function installStanzaMention() {
            if (document.getElementById('stanza-mention')) return;
            var c = document.getElementById('stanza-fabs');
            if (!c) return;
            var d = document.createElement('div');
            d.id = 'stanza-mention';
            d.style.cssText =
                'width:34px;height:34px;line-height:34px;text-align:center;' +
                'border-radius:17px;background:#ececec;' +
                'color:#555;font-size:16px;cursor:pointer;' +
                'display:none;user-select:none;';
            d.style.order = '0';
            d.title = %MENTION_TITLE%;
            d.addEventListener('mouseenter', function () {
                d.style.background = '#d9d9d9';
            });
            d.addEventListener('mouseleave', function () {
                d.style.background = '#ececec';
            });
            d.addEventListener('click', function () {
                window.__stanzaMentionPress = 1;
                if (window.bridge && window.bridge.on_mention_clicked) {
                    window.bridge.on_mention_clicked();
                    window.__stanzaMentionPress = 0;
                }
            });
            d.textContent = '@';
            window.__stanzaMentionPress = 0;
            c.appendChild(d);
        })();
        """

        _REACTION_JS = """
        (function installStanzaReaction() {
            if (document.getElementById('stanza-reaction')) return;
            var c = document.getElementById('stanza-fabs');
            if (!c) return;
            var d = document.createElement('div');
            d.id = 'stanza-reaction';
            d.style.cssText =
                'width:34px;height:34px;line-height:34px;text-align:center;' +
                'border-radius:17px;background:#ececec;' +
                'color:#c0392b;font-size:16px;cursor:pointer;' +
                'display:none;user-select:none;';
            d.style.order = '2';
            d.title = %REACTION_TITLE%;
            d.addEventListener('mouseenter', function () {
                d.style.background = '#d9d9d9';
            });
            d.addEventListener('mouseleave', function () {
                d.style.background = '#ececec';
            });
            d.addEventListener('click', function () {
                window.__stanzaReactionPress = 1;
                if (window.bridge && window.bridge.on_reaction_clicked) {
                    window.bridge.on_reaction_clicked();
                    window.__stanzaReactionPress = 0;
                }
            });
            d.textContent = '\\u2665';
            window.__stanzaReactionPress = 0;
            c.appendChild(d);
        })();
        """

        def _install_jump_js(self):
            self.page().runJavaScript(self._FABS_JS)
            self.page().runJavaScript(self._JUMP_JS)

        def _install_mention_js(self):
            self.page().runJavaScript(self._FABS_JS)
            self.page().runJavaScript(
                self._MENTION_JS.replace(
                    "%MENTION_TITLE%", json.dumps(tr("chat_jump_mention"))))

        def _install_reaction_js(self):
            self.page().runJavaScript(self._FABS_JS)
            self.page().runJavaScript(
                self._REACTION_JS.replace(
                    "%REACTION_TITLE%", json.dumps(tr("chat_jump_reaction"))))

        _ACTION_JS = """
        (function installStanzaActions() {
            if (window.__stanzaActionsInstalled) return;
            window.__stanzaActionsInstalled = true;

            var MENU_CLASS = 'stanza-menu';
            var EDIT_LABEL = %EDIT_LABEL%;
            var FORWARD_LABEL = %FORWARD_LABEL%;
            var DELETE_LABEL = %DELETE_LABEL%;
            var MODERATE_LABEL = %MODERATE_LABEL%;
            var TONOTE_LABEL = %TONOTE_LABEL%;
            var menu = null;

            function closeMenu() {
                if (menu && menu.parentNode) menu.parentNode.removeChild(menu);
                menu = null;
            }
            window.stanzaCloseMenu = closeMenu;
            window.__stanzaReplyRef = '';
            window.__stanzaMediaRef = '';
            window.__stanzaImageLoadRef = '';
            window.__stanzaMediaFsRef = '';
window.__stanzaMentionRef = '';
            window.__stanzaGeoRef = '';
            window.__stanzaForwardRef = '';
            window.__stanzaToNoteRef = '';
            window.__stanzaVoiceRef = '';
            window.__stanzaNotesEnabled = window.__stanzaNotesEnabled || false;
            window.__stanzaJumpRef = '';
            window.__stanzaDeleteRef = '';
            window.__stanzaModerateRef = '';
            window.__stanzaReactRef = '';
            window.__stanzaUnreactRef = '';
            window.__stanzaReactLikeRef = '';
            window.__stanzaReactionsRef = '';
            window.__stanzaQuickRef = '';
            window.__stanzaOmemoRef = '';

            function pad(n) { return (n < 10 ? '0' : '') + n; }

            function fmtCopyTime(raw) {
                // ``raw`` is the stored ISO timestamp (UTC, often ``…Z``);
                // Date parses it and the getX() accessors give local time.
                var full = (raw || '').trim();
                var m = /^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}/.exec(full);
                if (m) {
                    var d = new Date(full);
                    if (!isNaN(d.getTime())) {
                        return d.getFullYear() + '-' + pad(d.getMonth() + 1)
                            + '-' + pad(d.getDate()) + ' '
                            + pad(d.getHours()) + ':' + pad(d.getMinutes())
                            + ':' + pad(d.getSeconds());
                    }
                    return full.slice(0, 10) + ' ' + full.slice(11, 19);
                }
                if (full && full.indexOf('-') < 0) {
                    var now = new Date();
                    return now.getFullYear() + '-' + pad(now.getMonth() + 1)
                        + '-' + pad(now.getDate()) + ' ' + full;
                }
                return full;
            }

            function composeCopyText(sender, timeRaw, body) {
                var t = fmtCopyTime(timeRaw);
                if (!t) {
                    var now = new Date();
                    t = now.getFullYear() + '-' + pad(now.getMonth() + 1)
                        + '-' + pad(now.getDate()) + ' '
                        + pad(now.getHours()) + ':' + pad(now.getMinutes())
                        + ':' + pad(now.getSeconds());
                }
                return '[' + t + '] ' + (sender || '') + ': ' + (body || '');
            }

            function copyText(text) {
                var ta = document.createElement('textarea');
                ta.value = text;
                ta.setAttribute('readonly', '');
                ta.style.position = 'fixed';
                ta.style.left = '-9999px';
                document.body.appendChild(ta);
                ta.select();
                var ok = false;
                try { ok = document.execCommand('copy'); } catch (err) { ok = false; }
                document.body.removeChild(ta);
                return ok;
            }

            function openMenu(btn, x, y) {
                closeMenu();
                var wrap = btn.closest('.stanza-message');
                if (!wrap) return;
                var timeNode = wrap.querySelector('.time_initial, .timestamp');
                var bodyNode = wrap.querySelector(
                    '.message, .message_incoming, .message_outgoing, .next_message');
                var timeRaw = wrap.getAttribute('data-stanza-time')
                    || (timeNode ? timeNode.textContent.trim() : '');
                var body = bodyNode
                    ? (bodyNode.innerText || bodyNode.textContent).trim() : '';
                var sender = wrap.getAttribute('data-stanza-sender') || '';
                // A media message hides the URL behind a preview, so prefer the
                // original media URL over the visible SIMS label ("name · size").
                var mediaEl = wrap.querySelector('[data-media-url]');
                var mediaUrl = mediaEl
                    ? (mediaEl.getAttribute('data-media-url') || '') : '';

                menu = document.createElement('div');
                menu.className = MENU_CLASS;
                menu.style.position = 'fixed';
                menu.style.top = (y + 2) + 'px';
                menu.style.left = (x + 2) + 'px';
                if (wrap.getAttribute('data-stanza-outgoing') === '1'
                    && wrap.getAttribute('data-retracted') !== '1') {
                    var edit = document.createElement('button');
                    edit.type = 'button';
                    edit.textContent = EDIT_LABEL || 'Edit';
                    edit.addEventListener('click', function (ev) {
                        ev.stopPropagation();
                        // No navigation: leave the reference for the scroll
                        // poll, which delivers it to Python without touching
                        // the chat document.
                        window.__stanzaEditRef =
                            wrap.getAttribute('data-stanza-id') || '';
                        window.setTimeout(closeMenu, 0);
                    });
                    menu.appendChild(edit);
                    var del = document.createElement('button');
                    del.type = 'button';
                    del.textContent = DELETE_LABEL || 'Delete';
                    del.addEventListener('click', function (ev) {
                        ev.stopPropagation();
                        window.__stanzaDeleteRef = 'stanza:delete:'
                            + encodeURIComponent(
                                wrap.getAttribute('data-stanza-id') || '');
                        window.setTimeout(closeMenu, 0);
                    });
                    menu.appendChild(del);
                }
                if (wrap.getAttribute('data-moderatable') === '1') {
                    var mod = document.createElement('button');
                    mod.type = 'button';
                    mod.textContent = MODERATE_LABEL || 'Retract';
                    mod.addEventListener('click', function (ev) {
                        ev.stopPropagation();
                        window.__stanzaModerateRef = 'stanza:moderate:'
                            + encodeURIComponent(
                                wrap.getAttribute('data-stanza-id') || '');
                        window.setTimeout(closeMenu, 0);
                    });
                    menu.appendChild(mod);
                }
                var item = document.createElement('button');
                item.type = 'button';
                item.textContent = btn.getAttribute('data-copy-label') || 'Copy';
                item.addEventListener('click', function (ev) {
                    ev.stopPropagation();
                    copyText(composeCopyText(sender, timeRaw, mediaUrl || body));
                    closeMenu();
                });
                menu.appendChild(item);
                var fwd = document.createElement('button');
                fwd.type = 'button';
                fwd.textContent = FORWARD_LABEL || 'Forward';
                fwd.addEventListener('click', function (ev) {
                    ev.stopPropagation();
                    // Never navigate: leave the whole message for the scroll
                    // poll, which delivers it to Python as a link_clicked.
                    var content = mediaUrl || body;
                    if (content) {
                        window.__stanzaForwardRef = 'stanza:forward:'
                            + encodeURIComponent(
                                composeCopyText(sender, timeRaw, content));
                    }
                    window.setTimeout(closeMenu, 0);
                });
                menu.appendChild(fwd);
                if (window.__stanzaNotesEnabled) {
                    var tonote = document.createElement('button');
                    tonote.type = 'button';
                    tonote.textContent = TONOTE_LABEL || 'Add to notes';
                    tonote.addEventListener('click', function (ev) {
                        ev.stopPropagation();
                        var content = mediaUrl || body;
                        if (content) {
                            window.__stanzaToNoteRef = 'stanza:tonote:'
                                + encodeURIComponent(
                                    composeCopyText(sender, timeRaw, content));
                        }
                        window.setTimeout(closeMenu, 0);
                    });
                    menu.appendChild(tonote);
                }
                document.body.appendChild(menu);
                var rect = menu.getBoundingClientRect();
                var M = 4;
                if (rect.right > window.innerWidth - M) {
                    menu.style.left =
                        Math.max(M, window.innerWidth - rect.width - M) + 'px';
                }
                if (rect.bottom > window.innerHeight - M) {
                    menu.style.top = Math.max(M, y - rect.height - 2) + 'px';
                }
            }

            document.addEventListener('click', function (e) {
                var t = e.target;
                if (t && t.closest && t.closest('.' + MENU_CLASS)) return;
                closeMenu();
                // Reply-quote jump: never navigate. Scroll locally when the
                // target is already rendered; otherwise hand the stanza:jump:
                // target to the scroll poll so Python can load it from the
                // local archive and scroll afterwards.
                var jump = t && t.closest
                    ? t.closest('a.stanza-reply-jump') : null;
                if (jump) {
                    e.preventDefault();
                    var jhref = jump.getAttribute('href') || '';
                    var jid = jhref.indexOf('stanza:jump:') === 0
                        ? decodeURIComponent(jhref.slice('stanza:jump:'.length))
                        : '';
                    var jnodes = document.querySelectorAll('.stanza-message');
                    for (var k = 0; k < jnodes.length; k++) {
                        if (jnodes[k].getAttribute('data-stanza-id') === jid
                            || jnodes[k].getAttribute('data-reply-id') === jid) {
                            jnodes[k].scrollIntoView({block: 'center'});
                            jnodes[k].classList.remove('stanza-jump-highlight');
                            void jnodes[k].offsetWidth;
                            jnodes[k].classList.add('stanza-jump-highlight');
                            setTimeout((function (n) {
                                return function () {
                                    n.classList.remove('stanza-jump-highlight');
                                };
                            })(jnodes[k]), 1600);
                            return;
                        }
                    }
                    window.__stanzaJumpRef = jhref;
                    return;
                }
                // "Local history was cleared" marker: never navigate (a
                // mam: navigation is normalised differently by Chromium);
                // relay the href through the scroll poll like the other
                // control links so the server history is fetched.
                var loadref = t && t.closest
                    ? t.closest('a.stanza-load') : null;
                if (loadref) {
                    e.preventDefault();
                    window.__stanzaLoadRef =
                        loadref.getAttribute('href') || '';
                    return;
                }
                // Gated image: the explicit "load image" link bypasses the
                // per-chat size limit and must not navigate either.
                var image_load = t && t.closest
                    ? t.closest('a.stanza-media-load') : null;
                if (image_load) {
                    e.preventDefault();
                    window.__stanzaImageLoadRef =
                        image_load.getAttribute('href') || '';
                    return;
                }
                // Media preview/player links must never navigate: a custom
                // stanza: navigation can otherwise replace the chat document
                // (and the image click would not reach Python).  Leave the
                // href for the always-running scroll poll, which delivers it
                // as a link_clicked (same relay as reply/edit).
                var media = t && t.closest
                    ? t.closest('a.stanza-media, a.stanza-media-open') : null;
                if (media) {
                    e.preventDefault();
                    window.__stanzaMediaRef =
                        media.getAttribute('href') || '';
                    return;
                }
                // An inline video: a single click toggles play/pause, a double
                // click opens it fullscreen.  The two must not fight, so the
                // single-click toggle is deferred and cancelled by the
                // document-level dblclick handler below (the class lives on the
                // wrapper span, so look the video up from there).
                var vwrap = t && t.closest
                    ? t.closest('.stanza-media-video') : null;
                var vid = null;
                if (vwrap) {
                    vid = vwrap.querySelector('video');
                } else if (t && t.closest) {
                    vid = t.closest('video');
                }
                if (vid) {
                    if (e.detail <= 1 && e.target.nodeName === 'VIDEO') {
                        // The native controls stay usable, so no preventDefault.
                        clearTimeout(window.__stanzaVideoClickTimer);
                        window.__stanzaVideoClickTimer = setTimeout(function () {
                            if (vid.paused) { vid.play(); } else { vid.pause(); }
                        }, 250);
                    }
                    return;
                }
                // Reply button: never navigate. Leave the stanza:reply target
                // for the always-running scroll poll, which delivers it to
                // Python (exactly like the edit reference), so the chat
                // document is never reset by the click.
                var rbtn = t && t.closest
                    ? t.closest('a.action-reply') : null;
                if (rbtn) {
                    e.preventDefault();
                    window.__stanzaReplyRef =
                        rbtn.getAttribute('href') || '';
                    return;
                }
                // Delete (XEP-0424): the inline "✕" button never navigates.
                var delref = t && t.closest
                    ? t.closest('a.action-delete') : null;
                if (delref) {
                    e.preventDefault();
                    window.__stanzaDeleteRef =
                        delref.getAttribute('href') || '';
                    return;
                }
                // Reaction (XEP-0444): the 🙂 button opens the picker; the
                // href is handed to the scroll poll like reply/delete/edit.
                var reactbtn = t && t.closest
                    ? t.closest('a.action-react') : null;
                if (reactbtn) {
                    e.preventDefault();
                    window.__stanzaReactRef =
                        reactbtn.getAttribute('href') || '';
                    var rr = reactbtn.getBoundingClientRect();
                    window.__stanzaReactRect =
                        [rr.left, rr.top, rr.width, rr.height];
                    return;
                }
                // The "+k" overflow chip opens the full reaction list.
                var more = t && t.closest
                    ? t.closest('.stanza-reaction.reaction-more') : null;
                if (more) {
                    e.preventDefault();
                    var mwrap = more.closest('.stanza-message');
                    var mid = '';
                    if (mwrap) {
                        mid = mwrap.getAttribute('data-stanza-id')
                            || mwrap.getAttribute('data-reply-id') || '';
                    }
                    if (mid) {
                        window.__stanzaReactionsRef =
                            'stanza:reactions:' + encodeURIComponent(mid);
                    }
                    return;
                }
                // A reaction chip: our own removes that reaction, a foreign
                // one adds the same emoji from us (no picker).
                var chip = t && t.closest
                    ? t.closest('.stanza-reaction[data-emoji]') : null;
                if (chip) {
                    e.preventDefault();
                    var wrap = chip.closest('.stanza-message');
                    var sid = '';
                    if (wrap) {
                        sid = wrap.getAttribute('data-stanza-id')
                            || wrap.getAttribute('data-reply-id') || '';
                    }
                    var emoji = chip.getAttribute('data-emoji') || '';
                    if (sid && emoji) {
                        if (chip.getAttribute('data-mine') === '1') {
                            window.__stanzaUnreactRef = 'stanza:unreact:'
                                + encodeURIComponent(sid) + '/'
                                + encodeURIComponent(emoji);
                        } else {
                            window.__stanzaReactLikeRef = 'stanza:react-like:'
                                + encodeURIComponent(sid) + '/'
                                + encodeURIComponent(emoji);
                        }
                    }
                    return;
                }
                // MUC mention: never navigate. A stanza: navigation can
                // otherwise replace the chat document and blank the whole
                // conversation.  Leave the href for the always-running scroll
                // poll, which delivers it to Python like the reply/edit refs.
                var m = t && t.closest ? t.closest('a.mention') : null;
                if (m) {
                    e.preventDefault();
                    window.__stanzaMentionRef =
                        m.getAttribute('href') || '';
                    return;
                }
                var g = t && t.closest ? t.closest('a.stanza-geo') : null;
                if (g) {
                    // geo: link — hand the stanza:geo: target to the scroll
                    // poll exactly like reply/edit/mention, so the chat
                    // document is never reset by the click.
                    e.preventDefault();
                    window.__stanzaGeoRef =
                        g.getAttribute('href') || '';
                    return;
                }
                // xmpp: URI — never navigate. Leaving the href alone would
                // request a navigation that can replace the chat document and
                // blank the conversation (the same defence as geo/reply/edit).
                // Hand it to the scroll poll, which delivers it to Python as
                // a link_clicked without touching the document.
                var x = t && t.closest ? t.closest('a[href^="xmpp:"]') : null;
                if (x) {
                    e.preventDefault();
                    window.__stanzaXmppRef =
                        x.getAttribute('href') || '';
                    return;
                }
                // A control link in a status line (e.g. "ask for voice"):
                // never navigate — a stanza: navigation is denied and can blank
                // the whole conversation.  Relay it through the scroll poll.
                var vs = t && t.closest
                    ? t.closest('a[href^="stanza:voice"]') : null;
                if (vs) {
                    e.preventDefault();
                    window.__stanzaVoiceRef =
                        vs.getAttribute('href') || '';
                    return;
                }
                // OMEMO device link in a new-device warning status line: never
                // navigate; relay it through the scroll poll.
                var om = t && t.closest
                    ? t.closest('a[href^="stanza:omemo"]') : null;
                if (om) {
                    e.preventDefault();
                    window.__stanzaOmemoRef =
                        om.getAttribute('href') || '';
                    return;
                }
                // XEP-0439 response/action buttons: never navigate; the
                // always-running scroll poll forwards the href to Python.
                var quick = t && t.closest
                    ? t.closest('a.stanza-quick-response, a.stanza-quick-action')
                    : null;
                if (quick) {
                    e.preventDefault();
                    window.__stanzaQuickRef =
                        quick.getAttribute('href') || '';
                    return;
                }
                var btn = t && t.closest
                    ? t.closest('.message_actions button') : null;
                if (!btn) return;
                e.preventDefault();
                if ((btn.getAttribute('data-action') || 'menu') === 'menu') {
                    openMenu(btn, e.clientX, e.clientY);
                }
            });
            // Double-click on an inline video: cancel the pending play/pause
            // toggle and open the video fullscreen in the media viewer.
            document.addEventListener('dblclick', function (e) {
                var t = e.target;
                var wrap = t && t.closest
                    ? t.closest('.stanza-media-video') : null;
                var vid = wrap ? wrap.querySelector('video')
                               : (t && t.closest ? t.closest('video') : null);
                if (!vid) return;
                e.preventDefault();
                clearTimeout(window.__stanzaVideoClickTimer);
                var vsrc = vid.getAttribute('data-media-url')
                    || vid.currentSrc || vid.getAttribute('src') || '';
                if (vsrc) {
                    window.__stanzaMediaFsRef = 'stanza:view:video_fs/'
                        + encodeURIComponent(vsrc);
                }
            });
            // Video hybrid: keep the native <video> when its video track is
            // decodable.  QtWebEngine cannot decode HEVC/H.265 (the audio
            // track may still play); replace that player with the PyAV poster
            // card so the chat never offers an audio-only "video".
            function stanzaVideoFallback(v) {
                if (!v || v.__stanzaVideoFallback) return;
                if (v.videoWidth > 0) {
                    v.__stanzaVideoFallback = true;
                    return;
                }
                var wrap = v.closest ? v.closest('.stanza-media-video') : null;
                if (!wrap) return;
                v.__stanzaVideoFallback = true;
                try { v.pause(); } catch (e) {}
                var src = v.getAttribute('data-media-url') || '';
                var poster = v.getAttribute('poster') || '';
                var link = wrap.querySelector('a.stanza-media:not(.stanza-media-open)');
                if (!link) {
                    link = document.createElement('a');
                    link.className = 'stanza-media';
                    if (src) {
                        link.setAttribute('href', 'stanza:view:video/'
                            + encodeURIComponent(src));
                    }
                    wrap.insertBefore(link, v);
                }
                var img = link.querySelector('img.stanza-media-thumb');
                if (!img) {
                    img = document.createElement('img');
                    img.className = 'stanza-media-thumb';
                    img.setAttribute('data-media-url', src);
                    img.setAttribute('width', '200');
                    link.appendChild(img);
                }
                if (poster && !img.getAttribute('src')) img.src = poster;
                wrap.querySelectorAll('a.stanza-media-open').forEach(
                    function (a) { a.style.display = 'none'; });
                try {
                    v.removeAttribute('src');
                    v.load();
                } catch (e) {}
                v.style.display = 'none';
                wrap.classList.add('stanza-media-video-fallback');
            }
            document.addEventListener('loadedmetadata', function (e) {
                var t = e.target;
                if (t && t.nodeName === 'VIDEO') stanzaVideoFallback(t);
            }, true);
            document.addEventListener('error', function (e) {
                var t = e.target;
                if (t && t.nodeName === 'VIDEO') stanzaVideoFallback(t);
            }, true);
            document.querySelectorAll('.stanza-media-video video').forEach(
                function (v) {
                    if (v.readyState >= 1) stanzaVideoFallback(v);
                });
            document.addEventListener('keydown', function (e) {
                if (e.key === 'Escape') closeMenu();
            });
            window.addEventListener('scroll', function () { closeMenu(); }, true);
        })();
        """

        def set_avatar_radius(self, pct: int) -> None:
            """Set the CSS avatar rounding (a fallback for undecodable images)."""
            try:
                value = max(0, min(100, int(pct or 0)))
            except (TypeError, ValueError):
                value = 20
            self._avatar_radius = value
            if self._ready:
                self._apply_avatar_radius_css()

        def _apply_avatar_radius_css(self) -> None:
            if not self._ready:
                return
            js = ("(function(){var id='stanza-avatar-radius';"
                  "var el=document.getElementById(id);"
                  "if(!el){el=document.createElement('style');el.id=id;"
                  "document.head.appendChild(el);}"
                  "el.textContent='img.avatar { border-radius: %g%%; }';})();"
                  % avatar_css_radius(self._avatar_radius))
            try:
                self._page.runJavaScript(js)
            except RuntimeError:
                pass

        def _install_action_js(self):
            code = (self._ACTION_JS
                    .replace("%EDIT_LABEL%", json.dumps(tr("chat_edit")))
                    .replace("%DELETE_LABEL%", json.dumps(tr("chat_delete")))
                    .replace("%MODERATE_LABEL%", json.dumps(tr("chat_moderate")))
                    .replace("%FORWARD_LABEL%", json.dumps(tr("chat_forward")))
                    .replace("%TONOTE_LABEL%", json.dumps(tr("chat_to_note"))))
            self.page().runJavaScript(code)

        def set_notes_enabled(self, enabled: bool):
            """Enable the 'Add to notes' message-menu entry (Notes plugin)."""
            self._notes_enabled = bool(enabled)
            try:
                self.page().runJavaScript(
                    "window.__stanzaNotesEnabled = %s;"
                    % ("true" if enabled else "false"))
            except RuntimeError:
                pass

        def set_moderation_enabled(self, enabled: bool) -> None:
            """Toggle the XEP-0425 menu entry on existing message nodes."""
            safe = "true" if enabled else "false"
            try:
                self.page().runJavaScript(f"""
                (function() {{
                    var enabled = {safe};
                    document.querySelectorAll(
                        '#chat .stanza-message').forEach(function(wrap) {{
                        var eligible = enabled
                            && !wrap.hasAttribute('data-stanza-outgoing')
                            && wrap.getAttribute('data-retracted') !== '1'
                            && !wrap.querySelector('.stanza-retracted')
                            && (wrap.getAttribute('data-stanza-id')
                                || wrap.getAttribute('data-reply-id'));
                        if (eligible)
                            wrap.setAttribute('data-moderatable', '1');
                        else
                            wrap.removeAttribute('data-moderatable');
                    }});
                }})();
                """)
            except RuntimeError:
                pass

        def _close_stanza_menu(self):
            """Close the in-page message menu (e.g. focus leaves the view)."""
            try:
                self.evaluate_js(
                    "if (window.stanzaCloseMenu) window.stanzaCloseMenu();")
            except RuntimeError:
                pass

        def focusOutEvent(self, event):
            self._close_stanza_menu()
            super().focusOutEvent(event)

        def hideEvent(self, event):
            self._close_stanza_menu()
            # A hidden tab cannot be scrolled or zoomed and no control can be
            # clicked in it, so stop polling until it is shown again.
            poll = getattr(self, "_scroll_poll", None)
            if poll is not None:
                poll.stop()
            show_poll = getattr(self, "_show_poll", None)
            if show_poll is not None:
                show_poll.stop()
            super().hideEvent(event)

        def showEvent(self, event):
            super().showEvent(event)
            poll = getattr(self, "_scroll_poll", None)
            if poll is not None and getattr(self, "_ready", False):
                poll.start()
                show_poll = getattr(self, "_show_poll", None)
                if show_poll is not None:
                    show_poll.start()
                else:
                    self._poll_scroll_position()

        def _set_jump_visible(self, show: bool):
            self.evaluate_js(
                "var d = document.getElementById('stanza-jump');"
                "if (d) d.style.display = %s;"
                % ("'block'" if show else "'none'"))

        def _jump_has_target(self) -> bool:
            return True

        def _update_jump_label(self):
            count = getattr(self, "_new_count", 0)
            text = json.dumps(self._jump_label(count))
            self.evaluate_js(
                "var d = document.getElementById('stanza-jump');"
                "if (d) { d.textContent = %s; d.style.width = %s;"
                " d.style.padding = %s; }"
                % (text, "'auto'" if count else "'34px'",
                   "'0 10px'" if count else "'0'"))

        def _set_mention_visible(self, show: bool):
            self.evaluate_js(
                "var d = document.getElementById('stanza-mention');"
                "if (d) d.style.display = %s;"
                % ("'block'" if show else "'none'"))

        def _update_mention_label(self):
            count = getattr(self, "_mention_count", 0)
            text = json.dumps(self._mention_label(count))
            self.evaluate_js(
                "var d = document.getElementById('stanza-mention');"
                "if (d) { d.textContent = %s; d.style.width = %s;"
                " d.style.padding = %s; }"
                % (text, "'auto'" if count else "'34px'",
                   "'0 10px'" if count else "'0'"))

        def _set_reaction_visible(self, show: bool):
            self.evaluate_js(
                "var d = document.getElementById('stanza-reaction');"
                "if (d) d.style.display = %s;"
                % ("'block'" if show else "'none'"))

        def _update_reaction_label(self):
            count = getattr(self, "_reaction_count", 0)
            text = json.dumps(self._reaction_label(count))
            self.evaluate_js(
                "var d = document.getElementById('stanza-reaction');"
                "if (d) { d.textContent = %s; d.style.width = %s;"
                " d.style.padding = %s; }"
                % (text, "'auto'" if count else "'34px'",
                   "'0 10px'" if count else "'0'"))

        def _poll_scroll_position(self):
            if not self._ready:
                return
            app = QtWidgets.QApplication.instance()
            if app is not None and not poll_allowed(app.applicationState()):
                return
            # Detect Chromium-initiated zoom (Ctrl+wheel, pinch, Ctrl+/-) that
            # bypasses our wheelEvent.  Qt 6 removed the zoomFactorChanged
            # signal, so poll the property instead.
            if not self._loading:
                zoom = clamp_zoom(self.zoomFactor())
                if abs(zoom - self._zoom) > 1e-9:
                    self._zoom = zoom
                    self.zoom_changed.emit(zoom)
            self.page().runJavaScript(
                "var st = window.scrollY || document.documentElement.scrollTop "
                "|| document.body.scrollTop || 0; "
                "[st, window.innerHeight || 0, document.body.scrollHeight || 0,"
                "window.__stanzaEditRef || '', window.__stanzaReplyRef || '',"
                " window.__stanzaMediaRef || '',"
                " window.__stanzaMentionRef || '', window.__stanzaGeoRef || '',"
                " window.__stanzaXmppRef || '', window.__stanzaForwardRef || '',"
                " window.__stanzaJumpRef || '', window.__stanzaJumpPress ? 1 : 0,"
                " window.__stanzaLoadRef || '',"
                " window.__stanzaDeleteRef || '',"
                " window.__stanzaModerateRef || '',"
                " window.__stanzaReactRef || '',"
                " window.__stanzaUnreactRef || '',"
                " window.__stanzaReactRect || '',"
                " window.__stanzaReactionsRef || '',"
                " window.__stanzaReactLikeRef || '',"
                " window.__stanzaMediaFsRef || '',"
                " window.__stanzaToNoteRef || '',"
                " window.__stanzaVoiceRef || '',"
                " window.__stanzaMentionPress ? 1 : 0,"
                " window.__stanzaReactionPress ? 1 : 0,"
                " window.__stanzaOmemoRef || '',"
                " window.innerWidth || 0,"
                " window.devicePixelRatio || 0,"
                " (function(){"
                "var y=window.scrollY||document.documentElement.scrollTop"
                "||document.body.scrollTop||0;"
                "if(!window.__stanzaScrollDirty && window.__stanzaVisibleCache"
                " && window.__stanzaVisibleCacheY===y)"
                " return window.__stanzaVisibleCache;"
                + self._VISIBLE_REFS_JS_BODY +
                "})(),"
                " window.__stanzaImageLoadRef || '',"
                " window.__stanzaQuickRef || '',"
                " (function(){var s=document.querySelector('#chat .stanza-unread');"
                "if(!s)return 0;var r=s.getBoundingClientRect();"
                "return r.bottom<=0 ? 1 : 0;})(),"
                " window.__stanzaUserScrolled ? 1 : 0,"
                " (function(){var d=window.__stanzaScrollDirty?1:0;"
                "window.__stanzaScrollDirty=0;return d;})()]",
                self._on_scroll_position,
            )

        def _clear_edit_request(self):
            try:
                self._page.runJavaScript("window.__stanzaEditRef = '';")
            except RuntimeError:
                pass

        def _clear_reply_request(self):
            try:
                self._page.runJavaScript("window.__stanzaReplyRef = '';")
            except RuntimeError:
                pass

        def _clear_media_request(self):
            try:
                self._page.runJavaScript("window.__stanzaMediaRef = '';")
            except RuntimeError:
                pass

        def _clear_image_load_request(self):
            try:
                self._page.runJavaScript("window.__stanzaImageLoadRef = '';")
            except RuntimeError:
                pass

        def _clear_quick_request(self):
            try:
                self._page.runJavaScript("window.__stanzaQuickRef = '';")
            except RuntimeError:
                pass

        def _clear_mention_request(self):
            try:
                self._page.runJavaScript("window.__stanzaMentionRef = '';")
            except RuntimeError:
                pass

        def _clear_geo_request(self):
            try:
                self._page.runJavaScript("window.__stanzaGeoRef = '';")
            except RuntimeError:
                pass

        def _clear_xmpp_request(self):
            try:
                self._page.runJavaScript("window.__stanzaXmppRef = '';")
            except RuntimeError:
                pass

        def _clear_forward_request(self):
            try:
                self._page.runJavaScript("window.__stanzaForwardRef = '';")
            except RuntimeError:
                pass

        def _clear_tonote_request(self):
            try:
                self._page.runJavaScript("window.__stanzaToNoteRef = '';")
            except RuntimeError:
                pass

        def _clear_voice_request(self):
            try:
                self._page.runJavaScript("window.__stanzaVoiceRef = '';")
            except RuntimeError:
                pass

        def _clear_omemo_request(self):
            try:
                self._page.runJavaScript("window.__stanzaOmemoRef = '';")
            except RuntimeError:
                pass

        def _clear_jump_request(self):
            try:
                self._page.runJavaScript("window.__stanzaJumpRef = '';")
            except RuntimeError:
                pass

        def _clear_load_request(self):
            try:
                self._page.runJavaScript("window.__stanzaLoadRef = '';")
            except RuntimeError:
                pass

        def _clear_delete_request(self):
            try:
                self._page.runJavaScript("window.__stanzaDeleteRef = '';")
            except RuntimeError:
                pass

        def _clear_moderate_request(self):
            try:
                self._page.runJavaScript("window.__stanzaModerateRef = '';")
            except RuntimeError:
                pass

        def _clear_react_request(self):
            try:
                self._page.runJavaScript(
                    "window.__stanzaReactRef = '';"
                    " window.__stanzaReactRect = '';")
            except RuntimeError:
                pass

        def _emit_reaction_anchor(self, value) -> None:
            """Emit the clicked 🙂 button's global top-left (XEP-0444 popup).

            The JS rect is in CSS pixels; on a zoomed chat page (the chat text
            scale) one CSS pixel maps to ``zoom`` logical pixels, so the rect is
            scaled to the view's logical coordinates before ``mapToGlobal``
            (which expects them).  ``view/innerWidth`` is that ratio (it also
            covers a device pixel ratio); ``zoomFactor`` is the fallback.
            """
            if len(value) <= 17 or not isinstance(value[17], list):
                return
            rect = value[17]
            if len(rect) < 4:
                return
            try:
                x, y, w, h = (float(rect[0]), float(rect[1]),
                              float(rect[2]), float(rect[3]))
            except (TypeError, ValueError):
                return
            inner_w = value[26] if len(value) > 26 else 0
            inner_h = value[1] if len(value) > 1 else 0
            try:
                sx = self.width() / float(inner_w) if inner_w else self.zoomFactor()
                sy = (self.height() / float(inner_h) if inner_h
                      else self.zoomFactor())
            except (TypeError, ValueError, ZeroDivisionError):
                sx = sy = self.zoomFactor()
            try:
                point = self.mapToGlobal(
                    QtCore.QPoint(int(x * sx), int(y * sy)))
            except Exception:  # noqa: BLE001
                return
            logger.debug(
                "REACT[map] css=(%.1f,%.1f,%.1f,%.1f) view=(%d,%d) "
                "inner=(%s,%s) zoom=%.3f scale=(%.3f,%.3f) dpr=%.3f js_dpr=%s "
                "global=(%d,%d)",
                x, y, w, h, self.width(), self.height(),
                value[26] if len(value) > 26 else None,
                value[1] if len(value) > 1 else None,
                self.zoomFactor(), sx, sy, self.devicePixelRatioF(),
                value[27] if len(value) > 27 else None,
                point.x(), point.y())
            self.reaction_anchor.emit(point.x(), point.y(),
                                      int(w * sx), int(h * sy))

        def _clear_unreact_request(self):
            try:
                self._page.runJavaScript("window.__stanzaUnreactRef = '';")
            except RuntimeError:
                pass

        def _clear_reactions_request(self):
            try:
                self._page.runJavaScript("window.__stanzaReactionsRef = '';")
            except RuntimeError:
                pass

        def _clear_react_like_request(self):
            try:
                self._page.runJavaScript("window.__stanzaReactLikeRef = '';")
            except RuntimeError:
                pass

        def _clear_media_fs_request(self):
            try:
                self._page.runJavaScript("window.__stanzaMediaFsRef = '';")
            except RuntimeError:
                pass

        def _on_bridge_near_top(self):
            if self._near_top_hit:
                return
            self._near_top_hit = True
            self.near_top.emit()

        def _on_scroll_position(self, value):
            if not isinstance(value, list) or len(value) < 3:
                return
            if len(value) > 3 and isinstance(value[3], str) and value[3]:
                self._clear_edit_request()
                requested = value[3]
                if requested != getattr(self, "_last_edit_ref", ""):
                    self._last_edit_ref = requested
                    self.link_clicked.emit("stanza:edit:" + requested)
            else:
                self._last_edit_ref = ""
            if len(value) > 4 and isinstance(value[4], str) and value[4]:
                self._clear_reply_request()
                requested = value[4]
                if requested != getattr(self, "_last_reply_ref", ""):
                    self._last_reply_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_reply_ref = ""
            if len(value) > 5 and isinstance(value[5], str) and value[5]:
                self._clear_media_request()
                requested = value[5]
                if requested != getattr(self, "_last_media_ref", ""):
                    self._last_media_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_media_ref = ""
            if len(value) > 6 and isinstance(value[6], str) and value[6]:
                self._clear_mention_request()
                requested = value[6]
                if requested != getattr(self, "_last_mention_ref", ""):
                    self._last_mention_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_mention_ref = ""
            if len(value) > 7 and isinstance(value[7], str) and value[7]:
                self._clear_geo_request()
                requested = value[7]
                if requested != getattr(self, "_last_geo_ref", ""):
                    self._last_geo_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_geo_ref = ""
            if len(value) > 8 and isinstance(value[8], str) and value[8]:
                self._clear_xmpp_request()
                requested = value[8]
                if requested != getattr(self, "_last_xmpp_ref", ""):
                    self._last_xmpp_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_xmpp_ref = ""
            if len(value) > 9 and isinstance(value[9], str) and value[9]:
                self._clear_forward_request()
                requested = value[9]
                if requested != getattr(self, "_last_forward_ref", ""):
                    self._last_forward_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_forward_ref = ""
            if len(value) > 10 and isinstance(value[10], str) and value[10]:
                self._clear_jump_request()
                requested = value[10]
                if requested != getattr(self, "_last_jump_ref", ""):
                    self._last_jump_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_jump_ref = ""
            if len(value) > 11 and value[11]:
                self.evaluate_js("window.__stanzaJumpPress = 0;")
                self._on_jump_clicked()
            if len(value) > 12 and isinstance(value[12], str) and value[12]:
                self._clear_load_request()
                requested = value[12]
                if requested != getattr(self, "_last_load_ref", ""):
                    self._last_load_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_load_ref = ""
            if len(value) > 13 and isinstance(value[13], str) and value[13]:
                self._clear_delete_request()
                requested = value[13]
                if requested != getattr(self, "_last_delete_ref", ""):
                    self._last_delete_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_delete_ref = ""
            if len(value) > 14 and isinstance(value[14], str) and value[14]:
                self._clear_moderate_request()
                requested = value[14]
                if requested != getattr(self, "_last_moderate_ref", ""):
                    self._last_moderate_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_moderate_ref = ""
            if len(value) > 15 and isinstance(value[15], str) and value[15]:
                self._clear_react_request()
                requested = value[15]
                if requested != getattr(self, "_last_react_ref", ""):
                    self._last_react_ref = requested
                    self._emit_reaction_anchor(value)
                    self.link_clicked.emit(requested)
            else:
                self._last_react_ref = ""
            if len(value) > 16 and isinstance(value[16], str) and value[16]:
                self._clear_unreact_request()
                requested = value[16]
                logger.debug("REACT[poll] unreact=%r", requested)
                if requested != getattr(self, "_last_unreact_ref", ""):
                    self._last_unreact_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_unreact_ref = ""
            if len(value) > 18 and isinstance(value[18], str) and value[18]:
                self._clear_reactions_request()
                requested = value[18]
                logger.debug("REACT[poll] reactions=%r", requested)
                if requested != getattr(self, "_last_reactions_ref", ""):
                    self._last_reactions_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_reactions_ref = ""
            if len(value) > 19 and isinstance(value[19], str) and value[19]:
                self._clear_react_like_request()
                requested = value[19]
                logger.debug("REACT[poll] react-like=%r", requested)
                if requested != getattr(self, "_last_react_like_ref", ""):
                    self._last_react_like_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_react_like_ref = ""
            if len(value) > 20 and isinstance(value[20], str) and value[20]:
                self._clear_media_fs_request()
                requested = value[20]
                if requested != getattr(self, "_last_media_fs_ref", ""):
                    self._last_media_fs_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_media_fs_ref = ""
            if len(value) > 21 and isinstance(value[21], str) and value[21]:
                self._clear_tonote_request()
                requested = value[21]
                if requested != getattr(self, "_last_tonote_ref", ""):
                    self._last_tonote_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_tonote_ref = ""
            if len(value) > 22 and isinstance(value[22], str) and value[22]:
                self._clear_voice_request()
                requested = value[22]
                if requested != getattr(self, "_last_voice_ref", ""):
                    self._last_voice_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_voice_ref = ""
            if len(value) > 23 and value[23]:
                self.evaluate_js("window.__stanzaMentionPress = 0;")
                self._on_mention_clicked()
            if len(value) > 24 and value[24]:
                self.evaluate_js("window.__stanzaReactionPress = 0;")
                self._on_reaction_clicked()
            if len(value) > 28 and isinstance(value[28], str) and value[28]:
                try:
                    refs = json.loads(value[28])
                    if isinstance(refs, list):
                        self._visible_refs = [str(ref) for ref in refs if ref]
                except (TypeError, ValueError, json.JSONDecodeError):
                    pass
            if len(value) > 29 and isinstance(value[29], str) and value[29]:
                self._clear_image_load_request()
                requested = value[29]
                if requested != getattr(self, "_last_image_load_ref", ""):
                    self._last_image_load_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_image_load_ref = ""
            if len(value) > 25 and isinstance(value[25], str) and value[25]:
                self._clear_omemo_request()
                requested = value[25]
                if requested != getattr(self, "_last_omemo_ref", ""):
                    self._last_omemo_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_omemo_ref = ""
            if len(value) > 30 and isinstance(value[30], str) and value[30]:
                self._clear_quick_request()
                requested = value[30]
                if requested != getattr(self, "_last_quick_ref", ""):
                    self._last_quick_ref = requested
                    self.link_clicked.emit(requested)
            else:
                self._last_quick_ref = ""
            try:
                if len(value) > 32 and value[32]:
                    self._user_scrolled = True
                sep_passed = bool(len(value) > 31 and value[31])
                if not sep_passed:
                    self._divider_passed_emitted = False
                elif self._user_scrolled and not self._divider_passed_emitted:
                    self._divider_passed_emitted = True
                    self.divider_passed.emit()
            except (TypeError, ValueError):
                pass
            try:
                offset = float(value[0])
                viewport = float(value[1])
                total = float(value[2])
            except (TypeError, ValueError):
                return
            self._overflow = total > viewport
            if self._overflow:
                span = max(1.0, total - viewport)
                self._fraction = min(1.0, offset / span)
                # A few browsers include a footer/margin in scrollHeight; treat
                # the last two pixels as the bottom so a normal scroll to the
                # end still marks the chat read.
                if offset + viewport >= total - 2:
                    self._fraction = 1.0
            else:
                self._fraction = 1.0
            at_bottom = offset + viewport >= total - 2 or total <= viewport
            dirty = bool(len(value) > 33 and value[33])
            offset_changed = scroll_offset_changed(
                self._last_scroll_offset, offset)
            action, self._anchor_update_armed = anchor_update_action(
                self._last_scroll_offset, offset,
                user_scrolled=bool(self._user_scrolled),
                suspended=bool(self._scroll_suspended),
                at_bottom=at_bottom,
                armed=bool(self._anchor_update_armed))
            self._last_scroll_offset = offset
            if action == "update":
                # One divider move at the start of the upward movement;
                # dragging further through history must not move it again.
                self._anchor_move_pending = True
                try:
                    self._maybe_emit_last_seen(force=True)
                except Exception:
                    pass
            elif dirty or offset_changed:
                # Keep the unread counter live on actual scroll/DOM changes,
                # not on every idle poll.  The offset check also covers a
                # scrollbar drag whose dirty flag was reset between two polls.
                if offset_changed and not dirty:
                    logger.debug("SEEN[poll] offset moved without dirty")
                try:
                    self._maybe_emit_last_seen()
                except Exception:
                    pass
            near_top = offset <= max(24.0, viewport)
            if near_top:
                if not self._near_top_hit:
                    self._near_top_hit = True
                    self.near_top.emit()
            else:
                self._near_top_hit = False
            self._update_jump_button()
            self._note_bottom()
            self._repin_jump_target()
            # Release the parked-scroll guard only after this poll: it lets the
            # first poll still see the stale "at the bottom" position and, more
            # importantly, keeps it from resetting the seeded unread count
            # before the restore scroll has actually painted.
            self._release_scroll_suspend()

        def visible_refs(self) -> list[str]:
            """Stable refs of the messages currently intersecting the viewport."""
            return list(self._visible_refs)

        def _set_fraction(self, fraction: float):
            self._fraction = float(fraction) if fraction == fraction else 1.0
            self._update_jump_button()
            if not self._scroll_suspended and self._deferred_scroll is None:
                self._note_bottom()

        def _note_bottom(self) -> None:
            """Edge-triggered "the view sits at the newest message" report.

            One signal per stay at the bottom (re-armed by scrolling up), so
            the owner can mark the conversation read without being woken by
            every scroll poll.  A parked (deferred) scroll suspends the report:
            the document is still filling up and would look like its bottom.
            """
            if (self._scroll_suspended or self._deferred_scroll is not None
                    or self._anchor_restore_pending):
                self._at_bottom_hit = False
                return
            if self._bottom_locked:
                if self._fraction < 0.999:
                    # The user scrolled away from the automatic anchor; from
                    # here on a real return to the bottom counts.
                    self._bottom_locked = False
                    self._at_bottom_hit = False
                else:
                    self._at_bottom_hit = True
                return
            if self._fraction < 0.999:
                self._at_bottom_hit = False
                return
            if self._at_bottom_hit:
                return
            # Reaching the newest message is what clears the seeded unread
            # count; doing it here (edge-triggered, suspension-aware) keeps a
            # seeded block intact while the anchor restore is still in flight.
            self._reset_unread_indicator()
            self._at_bottom_hit = True
            self.bottom_reached.emit()

        def _repin_jump_target(self) -> None:
            """Re-centre a media jump target while its layout settles."""
            target = getattr(self, "_jump_pin_target", "")
            until = float(getattr(self, "_jump_pin_until", 0.0) or 0.0)
            if not target:
                return
            if time.monotonic() >= until:
                self._clear_jump_pin()
                return
            safe = json.dumps(target)
            try:
                self.page().runJavaScript(f"""
                (function() {{
                    var id = {safe};
                    var nodes = document.querySelectorAll(
                        '#chat .stanza-message');
                    for (var i = 0; i < nodes.length; i++) {{
                        if (nodes[i].getAttribute('data-stanza-id') === id
                            || nodes[i].getAttribute('data-reply-id') === id) {{
                            nodes[i].scrollIntoView({{block: 'center'}});
                            return;
                        }}
                    }}
                }})();
                """)
            except RuntimeError:
                self._clear_jump_pin()

        def _release_scroll_suspend(self) -> None:
            """Trust the scroll position again once the parked scroll ran.

            Called at the end of every scroll poll (after ``_visible_refs``
            was refreshed).  A read-anchor jump additionally waits until the
            target message is actually visible (or its deadline passes):
            ``_flush_deferred_scroll`` only *runs* the JavaScript, and the page
            can still report its pre-scroll bottom position on the next poll.
            Trusting that transient viewport marked the newest unread messages
            as seen before the anchor painted.
            """
            if self._deferred_scroll is not None:
                return
            self._follow_bottom = False
            pending = self._anchor_scroll
            if pending is None:
                if self._anchor_restore_pending:
                    # The anchor scroll has not been queued yet; keep the
                    # transient bottom from counting as "read".
                    return
                self._scroll_suspended = False
                return
            if not anchor_scroll_guard_open(
                    pending, self._visible_refs, time.monotonic()):
                return
            failed = (not pending.get("ref")
                      or pending.get("ref") not in self._visible_refs)
            restore = bool(pending.get("restore"))
            self._anchor_scroll = None
            self._scroll_suspended = False
            self._anchor_restore_pending = False
            if restore and not failed:
                self.anchor_visible.emit(str(pending.get("ref") or ""))
            if failed and restore:
                # The stored read point could not be reached in the rendered
                # window.  The owner opens the first unread message instead of
                # leaving the view at the bottom (where it would mark the
                # whole block read).
                self.anchor_scroll_failed.emit()

        def _sticks_to_bottom(self) -> bool:
            """Whether a newly appended chunk should scroll to the bottom.

            A pending ``scroll_to_bottom()`` keeps ``_scroll_suspended`` set
            until the next poll.  A fast reply appended in that window must
            still follow the bottom; an anchor restore or another programmatic
            jump clears ``_follow_bottom`` and must never chase it.
            """
            return bool(
                self._fraction >= 0.999
                and (not self._scroll_suspended or self._follow_bottom)
                and not self._anchor_restore_pending
                and self._deferred_scroll is None
                and self._anchor_scroll is None)

        def _append_chunk(self, html: str, replace_marker: bool = False) -> None:
            safe = json.dumps(html)
            # Never chase the bottom while a read-anchor restore is pending:
            # a full unread window is appended chunk by chunk, and scrolling
            # each chunk to the end would hide the anchor and mark the block
            # read before the restore scroll paints.
            do_scroll = 1 if self._sticks_to_bottom() else 0
            clear_old = (
                "var old = chat.querySelectorAll('.stanza-unread');"
                " for (var j = 0; j < old.length; j++) old[j].remove();"
                if replace_marker else "")
            js = f"""
            var chat = document.getElementById('chat');
            if (chat) {{
                {clear_old}
                var div = document.createElement('div');
                div.innerHTML = {safe};
                var slot = document.getElementById('stanza-typing-slot');
                if (slot) {{ chat.insertBefore(div, slot); }}
                else {{ chat.appendChild(div); }}
                var nodes = chat.querySelectorAll('.stanza-message');
                for (var i = 0; i < nodes.length - {self._MAX_DOM_MESSAGES}; i++) {{
                    var wrap = nodes[i];
                    while (wrap.parentNode && wrap.parentNode !== chat) {{
                        wrap = wrap.parentNode;
                    }}
                    if (wrap.parentNode === chat) {{ chat.removeChild(wrap); }}
                }}
            }}
            if ({do_scroll}) window.scrollTo(0, document.body.scrollHeight);
            """
            self.page().runJavaScript(js)

        def _load_empty(self):
            self._pending.clear()
            self._pending_highlight = ""
            self._ready = False
            self._deferred_scroll = None
            self._anchor_scroll = None
            self._anchor_restore_pending = False
            self._follow_bottom = False
            self._scroll_suspended = False
            self._user_scrolled = False
            self._divider_passed_emitted = False
            self._fraction = 1.0
            self._overflow = False
            self._reset_unread_indicator()
            self._update_jump_button()
            html = self._theme.generate_empty_page()
            self.setHtml(html, QtCore.QUrl("about:blank"))

        def load_theme(self, variant: str = ""):
            if variant:
                self._theme.set_variant(variant)
            self._load_empty()

        def render_message_html(self, sender: str, body: str, timestamp: str,
                                direction: str, is_next: bool = False,
                                sender_color: str = "#000000",
                                user_icon_path: str = "", message_id: str = "",
                                unstyled: bool = False, raw_timestamp: str = "",
                                reply_able_id: str = "", reply_author: str = "",
                                reply_quote=None, outgoing: bool = False,
                                edited: bool = False, hats=None,
                                retracted: bool = False,
                                retract_marker: bool = False,
                                retract_reason: str = "",
                                retract_by: str = "",
                                moderatable: bool = False,
                                reactions=None,
                                unread_marker: bool = False,
                                media: dict | None = None,
                                encrypted: bool = False,
                                markup: dict | None = None,
                                stanza_id: str = "",
                                quick_response: dict | None = None,
                                quick_response_active: bool = False,
                                quick_response_ref: str = "",
                                read_title: str = "",
                                delivered: bool = False,
                                media_items: list[dict] | None = None,
                                gallery_ref: str = "") -> str:
            """Render (and mark) a single message's full HTML node."""
            phrase = self._action_phrase(body)
            if phrase is not None:
                html = self._theme.render_action(sender, phrase, timestamp)
            else:
                html = self._theme.render_message(
                    sender=sender, body=body, timestamp=timestamp,
                    direction=direction, is_next=is_next,
                    sender_color=sender_color, user_icon_path=user_icon_path,
                    unstyled=unstyled, mention=self.mention_senders,
                    edited=edited, highlight_nick=self.highlight_nick,
                    geo_ref=reply_able_id or "", hats=hats,
                    retracted=retracted, retract_marker=retract_marker,
                    retract_reason=retract_reason, retract_by=retract_by,
                    reactions=reactions, unread_marker=unread_marker,
                    media=media, media_items=media_items,
                    gallery_ref=gallery_ref or reply_able_id or "",
                    encrypted=encrypted, markup=markup,
                    quick_response=quick_response,
                    quick_response_active=quick_response_active,
                    quick_response_ref=quick_response_ref,
                    read_title=read_title, delivered=delivered)
            if reply_quote is not None:
                ref_sender, ref_snippet, ref_target = reply_quote
                html = self._theme.render_reply(
                    ref_sender, ref_snippet, ref_target) + html
            return self._mark_message(html, sender, message_id, raw_timestamp,
                                      reply_able_id, reply_author,
                                      reply_body=body, outgoing=outgoing,
                                      edited=edited, retracted=retracted,
                                      moderatable=moderatable,
                                      stanza_id=stanza_id)

        def add_message(self, sender: str, body: str, timestamp: str,
                        direction: str, is_next: bool = False,
                        sender_color: str = "#000000",
                        user_icon_path: str = "", message_id: str = "",
                        unstyled: bool = False, raw_timestamp: str = "",
                        reply_able_id: str = "", reply_author: str = "",
                        reply_quote=None, outgoing: bool = False,
                        edited: bool = False, hats=None,
                        retracted: bool = False,
                        retract_marker: bool = False,
                        retract_reason: str = "",
                        retract_by: str = "",
                        moderatable: bool = False,
                        reactions=None,
                        unread_marker: bool = False,
                        media: dict | None = None,
                        encrypted: bool = False,
                        markup: dict | None = None,
                        stanza_id: str = "",
                        quick_response: dict | None = None,
                        quick_response_active: bool = False,
                        quick_response_ref: str = "",
                        read_title: str = "",
                        delivered: bool = False,
                        media_items: list[dict] | None = None,
                        gallery_ref: str = ""):
            """Add a message to the chat view.

            *reply_quote* is an optional ``(ref_sender, ref_snippet)`` shown
            as a XEP-0461 reply bar above the message.  With *unread_marker*
            the "unread messages" separator is rendered right above it.
            """
            html = self.render_message_html(
                sender, body, timestamp, direction, is_next,
                sender_color, user_icon_path, message_id, unstyled,
                raw_timestamp, reply_able_id, reply_author, reply_quote,
                outgoing, edited, hats, retracted, retract_marker,
                retract_reason, retract_by, moderatable, reactions,
                unread_marker, media, encrypted, markup, stanza_id,
                quick_response, quick_response_active, quick_response_ref,
                read_title, delivered, media_items, gallery_ref)
            if not self._ready:
                logger.debug("chat add_message buffered (page not ready, "
                             "pending=%d)", len(self._pending))
                self._pending.append(html)
                return html
            self._append_chunk(html, replace_marker=bool(unread_marker))
            return html

        def add_prepared(self, html_node: str) -> None:
            """Append a pre-rendered message node (prepared chat cache)."""
            if not self._ready:
                self._pending.append(html_node)
                return
            self._append_chunk(html_node)

        def replace_message_ref(self, ref_id: str, html_node: str) -> None:
            """Replace an existing message node identified by *ref_id*."""
            try:
                self.page().runJavaScript(
                    "var ref = " + json.dumps(str(ref_id)) + ";"
                    "var n = document.querySelector('[data-stanza-id=' +"
                    " JSON.stringify(ref) + ']');"
                    "if (n) n.outerHTML = " + json.dumps(html_node) + ";")
            except RuntimeError:
                pass

        def update_reactions(self, ref_id: str, reactions_html: str) -> None:
            """Update a message's ``.stanza-reactions`` box in place (XEP-0444).

            Adding a reaction can grow the last message, which would otherwise
            leave the view a few pixels short of the bottom and pop up the
            "jump to end" button even though the user was at the bottom; if we
            were at the bottom, scroll back down afterwards.
            """
            if not ref_id:
                return
            stick = 1 if self._fraction >= 0.999 else 0
            try:
                self.page().runJavaScript(
                    "var ref = " + json.dumps(str(ref_id)) + ";"
                    "var n = document.querySelector('[data-stanza-id=' +"
                    " JSON.stringify(ref) + ']');"
                    # A MUC reaction targets the server stanza-id, while the
                    # rendered node's data-stanza-id is the local/origin id;
                    # data-stanza-sid carries the server id separately.
                    "if (!n) { n = document.querySelector('[data-stanza-sid=' +"
                    " JSON.stringify(ref) + ']'); }"
                    "if (!n) { n = document.querySelector('[data-reply-id=' +"
                    " JSON.stringify(ref) + ']'); }"
                    "if (n) { var box = n.querySelector('.stanza-reactions');"
                    " if (!box) { box = document.createElement('div');"
                    " box.className = 'stanza-reactions'; n.appendChild(box); }"
                    " box.innerHTML = " + json.dumps(reactions_html) + "; }"
                    "if (" + str(stick) + ") window.scrollTo(0,"
                    " document.body.scrollHeight);")
            except RuntimeError:
                pass

        def set_quick_responses(self, active_refs) -> None:
            """Remove response blocks that are no longer the active prompt."""
            if not self._ready:
                return
            refs = json.dumps([str(ref) for ref in (active_refs or ()) if ref])
            js = f"""
            (function() {{
                var active = new Set({refs});
                var nodes = document.querySelectorAll('#chat .stanza-message');
                for (var i = 0; i < nodes.length; i++) {{
                    var box = nodes[i].querySelector('.stanza-quick-responses');
                    if (!box) continue;
                    var ref = nodes[i].getAttribute('data-stanza-id')
                        || nodes[i].getAttribute('data-reply-id') || '';
                    if (!active.has(ref)) box.remove();
                }}
            }})();
            """
            try:
                self.page().runJavaScript(js)
            except RuntimeError:
                pass

        def move_unread_separator(self, target_ref: str) -> None:
            """Place the existing unread divider before *target_ref*.

            ``mark_visible_unread`` advances the Python boundary as the user
            reads visible rows; the already-rendered divider must follow it
            immediately, otherwise it stays at the old read point until the tab
            is reopened.
            """
            target_ref = str(target_ref or "")
            if not target_ref or not self._ready or self._pending:
                return
            safe = json.dumps(target_ref)
            try:
                self.page().runJavaScript(f"""
                (function() {{
                    var d = document.querySelector('#chat .stanza-unread');
                    var id = {safe};
                    if (!d) return;
                    var nodes = document.querySelectorAll(
                        '#chat .stanza-message');
                    var target = null;
                    for (var i = 0; i < nodes.length; i++) {{
                        var n = nodes[i];
                        if (n.getAttribute('data-stanza-id') === id
                            || n.getAttribute('data-reply-id') === id) {{
                            target = n;
                            break;
                        }}
                    }}
                    if (!target || !target.parentNode) return;
                    var y = window.scrollY || 0;
                    target.parentNode.insertBefore(d, target);
                    window.scrollTo(0, y);
                }})();
                """)
            except RuntimeError:
                pass

        def ensure_single_unread_marker(self) -> None:
            """Keep at most one unread divider in the document."""
            if not self._ready:
                return
            try:
                self.page().runJavaScript(
                    "(function(){var m=document.querySelectorAll("
                    "'#chat .stanza-unread');"
                    "for(var i=1;i<m.length;i++)m[i].remove();})();")
            except RuntimeError:
                pass

        def clear_unread_separator(self) -> bool:
            """Remove the ``.stanza-unread`` divider without a re-render.

            The scroll offset is compensated for the height the divider took,
            so the visible window does not jump while the conversation is
            marked read.  Returns ``False`` while the document is still empty,
            which tells the caller to fall back to a full re-render.
            """
            if not self._ready:
                return False
            try:
                # Wrapped in an IIFE: `return` is illegal at the top level of a
                # script passed to runJavaScript (it raised
                # "Uncaught SyntaxError: Illegal return statement").
                self.page().runJavaScript(
                    "(function () {"
                    " var chat = document.getElementById('chat');"
                    " if (!chat) return 0;"
                    " var nodes = chat.querySelectorAll('.stanza-unread');"
                    " if (!nodes.length) return 0;"
                    " var before = document.body.scrollHeight;"
                    " for (var i = 0; i < nodes.length; i++)"
                    " nodes[i].remove();"
                    " var delta = before - document.body.scrollHeight;"
                    " if (delta > 0) window.scrollBy(0, delta);"
                    " return nodes.length;"
                    "})();")
            except RuntimeError:
                return False
            return True

        @staticmethod
        def _action_phrase(body: str):
            """Return the phrase for a XEP-0245 /me body, else None."""
            if isinstance(body, str) and body.startswith("/me "):
                return body[4:]
            return None

        def add_status(self, text: str, timestamp: str):
            """Add a status/system message."""
            html = self._theme.render_status(text, timestamp)
            if not self._ready:
                self._pending.append(html)
                return
            self._append_chunk(html)

        def prepend_messages(self, messages: list[dict],
                             keep_position: bool = True) -> None:
            """Insert older messages before the current document.

            With *keep_position* the reading anchor is preserved (normal
            "load earlier" paging); a reply-quote jump passes ``False`` so the
            subsequent scroll to the target is not reverted.
            """
            if not messages:
                return

            def entry_html(entry: dict) -> str:
                body = entry.get("body", "")
                phrase = self._action_phrase(body)
                if phrase is not None:
                    html_msg = self._theme.render_action(
                        entry.get("sender", "Me"), phrase,
                        entry.get("timestamp", ""))
                else:
                    html_msg = self._theme.render_message(
                        sender=entry.get("sender", "Me"),
                        body=body,
                        timestamp=entry.get("timestamp", ""),
                        direction=entry.get("direction", "incoming"),
                        is_next=entry.get("is_next", False),
                        sender_color=entry.get("sender_color", "#000000"),
                        user_icon_path=entry.get("user_icon_path", ""),
                        unstyled=entry.get("unstyled", False),
                        mention=self.mention_senders,
                        edited=entry.get("edited", False),
                        highlight_nick=self.highlight_nick,
                        hats=entry.get("hats"),
                        retracted=entry.get("retracted", False),
                        retract_marker=entry.get("retract_marker", False),
                        retract_reason=entry.get("retract_reason", ""),
                        retract_by=entry.get("retract_by", ""),
                        reactions=entry.get("reactions"),
                        markup=entry.get("markup"),
                        read_title=entry.get("read_title", ""),
                        delivered=entry.get("delivered", False),
                    )
                reply_quote = entry.get("reply_quote")
                if reply_quote is not None:
                    ref_sender, ref_snippet, ref_target = reply_quote
                    html_msg = (self._theme.render_reply(
                        ref_sender, ref_snippet, ref_target) + html_msg)
                return html_msg

            html = "".join(self._mark_message(
                entry_html(entry), entry.get("sender", "Me"),
                entry.get("message_id", ""),
                entry.get("raw_timestamp", ""),
                entry.get("origin_id", ""), entry.get("reply_author", ""),
                reply_body=entry.get("body", ""),
                outgoing=entry.get("outgoing", False),
                edited=entry.get("edited", False),
                retracted=entry.get("retracted", False),
                moderatable=entry.get("moderatable", False),
                stanza_id=entry.get("stanza_id", ""))
                for entry in messages)
            if not self._ready:
                self._pending.insert(0, html)
                return
            safe = json.dumps(html)
            keep = 1 if keep_position else 0
            self.page().runJavaScript(f"""
            (function() {{
                var chat = document.getElementById('chat');
                if (!chat) return;
                window.__stanzaScrollDirty = 1;
                var keep = {keep};
                var anchor = keep ? document.elementFromPoint(
                    Math.max(4, window.innerWidth / 2),
                    Math.max(4, window.innerHeight / 2)) : null;
                var anchorTop = anchor ? anchor.getBoundingClientRect().top : 0;
                window.__stanzaProgrammaticScroll = 1;
                chat.insertAdjacentHTML('afterbegin', {safe});
                window.setTimeout(function () {{
                    window.__stanzaProgrammaticScroll = 0;
                }}, 350);
                if (!keep) return;
                function restoreAnchor() {{
                    if (!anchor) return;
                    var delta = anchor.getBoundingClientRect().top - anchorTop;
                    if (Math.abs(delta) > 0.1) window.scrollBy(0, delta);
                }}
                // Images and WebEngine layout can change height after the
                // insertion; correct against the same visible node again.
                requestAnimationFrame(function() {{
                    restoreAnchor();
                    requestAnimationFrame(restoreAnchor);
                }});
                [50, 150, 300].forEach(function (delay) {{
                    window.setTimeout(restoreAnchor, delay);
                }});
            }})();
            """)

        @staticmethod
        def _mark_message(content: str, sender: str, message_id: str = "",
                          raw_timestamp: str = "", reply_able_id: str = "",
                          reply_author: str = "", reply_body: str = "",
                          outgoing: bool = False, edited: bool = False,
                          retracted: bool = False,
                          moderatable: bool = False,
                          stanza_id: str = "") -> str:
            node_id = message_id or reply_able_id
            if "%REPLY_TARGET%" in content:
                content = content.replace(
                    "%REPLY_TARGET%",
                    _compose_reply_target(reply_able_id, reply_author,
                                          sender, reply_body))
            if "%DELETE_TARGET%" in content:
                content = content.replace(
                    "%DELETE_TARGET%", quote(node_id, safe="") if node_id else "")
            if "%REACT_TARGET%" in content:
                content = content.replace(
                    "%REACT_TARGET%", quote(node_id, safe="") if node_id else "")
            marker = (' data-stanza-id="' + html.escape(node_id, quote=True) + '"'
                      if node_id else "")
            sid_attr = (' data-stanza-sid="' + html.escape(stanza_id, quote=True)
                        + '"' if stanza_id else "")
            stamp = (' data-stanza-time="' + html.escape(raw_timestamp, quote=True) + '"'
                     if raw_timestamp else "")
            rid = ' data-reply-id="' + html.escape(reply_able_id, quote=True) + '"'
            rauthor = ' data-reply-author="' + html.escape(reply_author, quote=True) + '"'
            outward = ' data-stanza-outgoing="1"' if outgoing else ""
            edited_attr = ' data-edited="1"' if edited else ""
            retracted_attr = ' data-retracted="1"' if retracted else ""
            moderatable_attr = ' data-moderatable="1"' if moderatable else ""
            return ('<div class="stanza-message"' + marker + sid_attr + stamp
                    + ' data-stanza-sender="'
                    + html.escape(sender or "Me", quote=True) + '"'
                    + rid + rauthor + outward + edited_attr + retracted_attr
                    + moderatable_attr
                    + '>' + content + '</div>')

        def mark_message_delivered(self, message_id: str) -> None:
            safe = json.dumps(message_id)
            self.page().runJavaScript(f"""
            var node = document.querySelector('[data-stanza-id=' + JSON.stringify({safe}) + ']');
            var stamp = node && node.querySelector('.time_initial');
            if (stamp) {{
                var row = stamp.querySelector('.receipt-row');
                if (!row) {{
                    row = document.createElement('span');
                    row.className = 'receipt-row';
                    stamp.appendChild(row);
                }}
                var eye = row.querySelector('.read-receipt')
                    || stamp.querySelector('.read-receipt');
                if (eye && eye.parentNode !== row) row.appendChild(eye);
                if (!row.querySelector('.delivery')) {{
                    var mark = document.createElement('span');
                    mark.className = 'delivery'; mark.textContent = '✓';
                    if (eye) eye.insertAdjacentElement('afterend', mark);
                    else row.appendChild(mark);
                }}
            }}
            """)

        def mark_message_read(self, message_id: str, title: str = "") -> None:
            """Add/update the session-only XEP-0333 read eye on a message."""
            if not message_id:
                return
            safe = json.dumps(str(message_id))
            safe_title = json.dumps(str(title or tr("msg_read_seen")))
            try:
                self.page().runJavaScript(f"""
                var node = document.querySelector('[data-stanza-id=' + JSON.stringify({safe}) + ']');
                if (!node) {{ node = document.querySelector('[data-stanza-sid=' + JSON.stringify({safe}) + ']'); }}
                if (!node) {{ node = document.querySelector('[data-reply-id=' + JSON.stringify({safe}) + ']'); }}
                var stamp = node && node.querySelector('.time_initial');
                if (stamp) {{
                    var row = stamp.querySelector('.receipt-row');
                    if (!row) {{
                        row = document.createElement('span');
                        row.className = 'receipt-row';
                        stamp.appendChild(row);
                    }}
                    var mark = row.querySelector('.read-receipt')
                        || stamp.querySelector('.read-receipt');
                    if (!mark) {{
                        mark = document.createElement('span');
                        mark.className = 'read-receipt';
                        mark.textContent = '\U0001F441';
                        row.insertBefore(mark, row.querySelector('.delivery'));
                    }}
                    mark.title = {safe_title};
                }}
                """)
            except RuntimeError:
                pass

        def _arm_anchor_scroll(self, kind: str, target: str,
                               restore: bool = False) -> None:
            """Suspend scroll reports until a programmatic jump is confirmed.

            The target message (or timestamp) is resolved by the scroll
            JavaScript; :meth:`_anchor_scroll_resolved` stores its rendered
            ref so the poll can tell when it is actually in the viewport.
            *restore* marks the read-anchor resume (not a user jump), so a
            failed target can fall back to the first unread message.
            """
            self._anchor_scroll = {
                "kind": kind,
                "target": str(target or ""),
                "ref": "",
                "restore": bool(restore),
                "until": time.monotonic() + self._ANCHOR_SCROLL_TIMEOUT_S,
            }
            self._follow_bottom = False
            self._scroll_suspended = True

        def _anchor_scroll_resolved(self, result) -> None:
            pending = self._anchor_scroll
            if pending is None or not isinstance(result, dict):
                return
            ref = str(result.get("ref") or "")
            if ref:
                pending["ref"] = ref

        def scroll_to_message(self, message_id: str,
                              highlight: bool = True,
                              timestamp: str = "",
                              anchor_restore: bool = False,
                              pin: bool = False) -> None:
            """Scroll the ``data-stanza-id`` node into view (and flash it).

            While the document is empty (a ``clear()`` whose page load has not
            finished yet) the node does not exist, so the request is parked in
            ``_deferred_scroll`` and replayed by ``_flush_deferred_scroll()``
            after the buffered markup has been appended.  Without it the
            read-anchor resume ran its JavaScript against a blank document and
            the conversation ended up scrolled to the newest message.

            *timestamp* is the fallback for a row whose id is not rendered
            (a legacy archive row): the last message at or before it is used
            instead of silently staying at the bottom.
            """
            if not message_id and not timestamp:
                return
            if pin and message_id:
                self._jump_pin_target = str(message_id)
                self._jump_pin_until = time.monotonic() + 2.0
            elif not anchor_restore:
                self._clear_jump_pin()
            self._arm_anchor_scroll(
                "message", message_id or timestamp, restore=anchor_restore)
            if not self._ready or self._pending:
                self._deferred_scroll = ("message", message_id,
                                         bool(highlight), str(timestamp or ""),
                                         bool(anchor_restore))
                return
            self._run_scroll_to_message(message_id, highlight, timestamp)

        def _flush_deferred_scroll(self) -> None:
            """Re-run a parked scroll request once the document is filled."""
            pending, self._deferred_scroll = self._deferred_scroll, None
            if pending is None or not self._ready or self._pending:
                if pending is not None:
                    self._deferred_scroll = pending
                return
            kind = pending[0]
            if kind == "message":
                timestamp = pending[3] if len(pending) > 3 else ""
                self._run_scroll_to_message(pending[1], pending[2], timestamp)
            elif kind == "time":
                self._run_scroll_to_time(pending[1])
            elif kind == "bottom":
                self.scroll_to_bottom()

        def scroll_to_time(self, timestamp: str,
                           anchor_restore: bool = False) -> None:
            """Scroll to the newest message at or before *timestamp*.

            Old rows may have no ``origin-id``/``archive_id`` (a legacy
            database), so the read-anchor resume cannot address them by id;
            the rendered node still carries the raw timestamp it was stored
            with.
            """
            stamp = str(timestamp or "")
            if not stamp:
                return
            if not anchor_restore:
                self._clear_jump_pin()
            self._arm_anchor_scroll("time", stamp, restore=anchor_restore)
            if not self._ready or self._pending:
                self._deferred_scroll = ("time", stamp)
                return
            self._run_scroll_to_time(stamp)

        def _run_scroll_to_time(self, timestamp: str) -> None:
            safe = json.dumps(timestamp or "")
            self.page().runJavaScript(f"""
            (function() {{
                var ts = {safe};
                if (!ts) return {{ref: ''}};
                var nodes = document.querySelectorAll('.stanza-message');
                var target = null;
                for (var i = 0; i < nodes.length; i++) {{
                    var t = nodes[i].getAttribute('data-stanza-time') || '';
                    if (t && t <= ts) target = nodes[i];
                }}
                if (!target && nodes.length) {{
                    // The anchor predates this window: open at the first
                    // unread message, never at the newest one.
                    target = nodes[0];
                }}
                if (!target) return {{ref: ''}};
                window.__stanzaScrollDirty = 1;
                window.__stanzaProgrammaticScroll = 1;
                target.scrollIntoView({{block: 'center'}});
                window.setTimeout(function () {{
                    window.__stanzaProgrammaticScroll = 0;
                }}, 300);
                return {{ref: target.getAttribute('data-stanza-id')
                    || target.getAttribute('data-reply-id') || ''}};
            }})();
            """, self._anchor_scroll_resolved)

        def _run_scroll_to_message(self, message_id: str,
                                   highlight: bool = True,
                                   timestamp: str = "") -> None:
            safe = json.dumps(message_id or "")
            safe_ts = json.dumps(timestamp or "")
            flash = 1 if highlight else 0
            self.page().runJavaScript(f"""
            (function() {{
                var id = {safe};
                var ts = {safe_ts};
                var flash = {flash};
                var nodes = document.querySelectorAll('.stanza-message');
                var target = null;
                var matched = false;
                if (id) {{
                    for (var i = 0; i < nodes.length; i++) {{
                        if (nodes[i].getAttribute('data-stanza-id') === id
                            || nodes[i].getAttribute('data-reply-id') === id) {{
                            target = nodes[i];
                            matched = true;
                            break;
                        }}
                    }}
                }}
                if (!target && ts) {{
                    for (var j = 0; j < nodes.length; j++) {{
                        var t = nodes[j].getAttribute('data-stanza-time') || '';
                        if (t && t <= ts) target = nodes[j];
                    }}
                }}
                if (!target) return {{ref: ''}};
                window.__stanzaProgrammaticScroll = 1;
                target.scrollIntoView({{block: 'center'}});
                window.setTimeout(function () {{
                    window.__stanzaProgrammaticScroll = 0;
                }}, 300);
                if (matched && flash) {{
                    target.classList.remove('stanza-jump-highlight');
                    void target.offsetWidth;
                    target.classList.add('stanza-jump-highlight');
                    setTimeout(function() {{
                        target.classList.remove('stanza-jump-highlight');
                    }}, 1600);
                }}
                return {{ref: target.getAttribute('data-stanza-id')
                    || target.getAttribute('data-reply-id') || ''}};
            }})();
            """, self._anchor_scroll_resolved)

        def highlight_message(self, message_id: str) -> None:
            """Flash one rendered message without changing the scroll position."""
            message_id = str(message_id or "")
            if not message_id:
                return
            if not self._ready or self._pending:
                self._pending_highlight = message_id
                return
            safe = json.dumps(message_id)
            try:
                self.page().runJavaScript(f"""
                (function() {{
                    var id = {safe};
                    var nodes = document.querySelectorAll(
                        '#chat .stanza-message');
                    for (var i = 0; i < nodes.length; i++) {{
                        var n = nodes[i];
                        if (n.getAttribute('data-stanza-id') === id
                            || n.getAttribute('data-reply-id') === id) {{
                            n.classList.remove('stanza-jump-highlight');
                            void n.offsetWidth;
                            n.classList.add('stanza-jump-highlight');
                            setTimeout(function() {{
                                n.classList.remove('stanza-jump-highlight');
                            }}, 1600);
                            return;
                        }}
                    }}
                }})();
                """)
            except RuntimeError:
                pass

        def _flush_pending_highlight(self) -> None:
            target, self._pending_highlight = self._pending_highlight, ""
            if target:
                self.highlight_message(target)

        def flash_unread_separator(self) -> None:
            """Flash only the unread divider, never the following message."""
            if not self._ready or self._pending:
                self._pending_unread_flash = True
                return
            try:
                self.page().runJavaScript("""
                (function() {
                    var d = document.querySelector('#chat .stanza-unread');
                    if (!d) return;
                    d.classList.remove('stanza-unread-flash');
                    void d.offsetWidth;
                    d.classList.add('stanza-unread-flash');
                    setTimeout(function() {
                        d.classList.remove('stanza-unread-flash');
                    }, 1600);
                })();
                """)
            except RuntimeError:
                pass

        def _flush_pending_unread_flash(self) -> None:
            if not self._pending_unread_flash:
                return
            self._pending_unread_flash = False
            self.flash_unread_separator()

        def set_typing_indicator(self, text: str):
            safe = json.dumps(text or "")
            self.page().runJavaScript(f"""
            var slot = document.getElementById('stanza-typing-slot');
            if (slot) slot.textContent = {safe};
            """)

        def update_sender_avatar(self, sender: str, avatar_uri: str) -> None:
            safe_sender = json.dumps(sender or "Me")
            safe_uri = json.dumps(avatar_uri or "")
            self.page().runJavaScript(f"""
            var sender = {safe_sender};
            document.querySelectorAll(
                '[data-stanza-sender=' + JSON.stringify(sender) + '] img.avatar'
            ).forEach(function(img) {{ img.src = {safe_uri}; }});
            """)

        def clear(self):
            """Clear all messages."""
            self._pending.clear()
            self._pending_highlight = ""
            self._pending_unread_flash = False
            self._deferred_scroll = None
            self._anchor_scroll = None
            self._follow_bottom = False
            self._scroll_suspended = False
            self._user_scrolled = False
            self._last_scroll_offset = None
            self._scroll_direction = ""
            self._anchor_update_armed = True
            self._anchor_move_pending = False
            self._divider_passed_emitted = False
            self._clear_jump_pin()
            self._fraction = 1.0
            self._overflow = False
            self._reset_unread_indicator()
            self._update_jump_button()
            self._load_empty()

        def evaluate_js(self, code: str):
            self.page().runJavaScript(code)

        def scroll_to_bottom(self):
            self._near_top_hit = False
            self._fraction = 1.0
            self._anchor_scroll = None
            self._clear_jump_pin()
            self._follow_bottom = True
            self._scroll_suspended = True
            self._reset_unread_indicator()
            self._update_jump_button()
            if not self._ready or self._pending:
                # The page may still be loading (a newly opened conference):
                # replay this after the buffered markup is in the DOM.
                self._deferred_scroll = ("bottom",)
                return
            self.evaluate_js(
                "window.__stanzaScrollDirty = 1;"
                "window.scrollTo(0, document.body.scrollHeight);")

        def pause_media(self) -> None:
            """Pause inline audio/video when a media viewer opens."""
            self.evaluate_js(
                "document.querySelectorAll('video,audio').forEach("
                "function(m){try{m.pause();}catch(e){}});")

        def scroll_fraction(self) -> float:
            return self._fraction

        def set_scroll_fraction(self, fraction: float):
            fraction = max(0.0, min(1.0, float(fraction)))
            self._near_top_hit = fraction <= 0.0
            self._fraction = fraction
            self._anchor_scroll = None
            self._follow_bottom = False
            self._scroll_suspended = True
            js = (
                "requestAnimationFrame(function(){"
                "  document.body.scrollTop;"
                "  window.scrollTo(0, %r * Math.max(0, "
                "    document.body.scrollHeight - window.innerHeight));"
                "});" % fraction
            )
            self.evaluate_js(js)
            self._update_jump_button()

else:
    # Fallback: QTextBrowser when QWebEngine is not available
    class ChatView(_JumpButtonMixin, QtWidgets.QTextBrowser):
        supports_prepared = False
        """Fallback chat display using QTextBrowser (no CSS themes)."""

        link_clicked = QtCore.pyqtSignal(str)
        near_top = QtCore.pyqtSignal()
        bottom_reached = QtCore.pyqtSignal()
        reply_requested = QtCore.pyqtSignal(str, str, str, str)
        document_lost = QtCore.pyqtSignal()
        last_seen_changed = QtCore.pyqtSignal(str, str, str)
        mention_jump_requested = QtCore.pyqtSignal()
        reaction_jump_requested = QtCore.pyqtSignal()
        zoom_changed = QtCore.pyqtSignal(float)
        media_save_requested = QtCore.pyqtSignal(str)       # url
        media_copy_requested = QtCore.pyqtSignal(str)       # url
        media_open_requested = QtCore.pyqtSignal(str, str)  # url, kind
        share_requested = QtCore.pyqtSignal(str)            # shared content
        bookmark_requested = QtCore.pyqtSignal(str)         # xmpp: room jid
        add_contact_requested = QtCore.pyqtSignal(str)      # xmpp: contact jid
        note_requested = QtCore.pyqtSignal(str)             # selected text
        reaction_anchor = QtCore.pyqtSignal(int, int, int, int)  # x, y, w, h
        anchor_scroll_failed = QtCore.pyqtSignal()
        divider_passed = QtCore.pyqtSignal()
        anchor_visible = QtCore.pyqtSignal(str)
        viewport_settled = QtCore.pyqtSignal()

        #: Cap on the document's blocks (≈ messages); the oldest are trimmed on
        #: append, mirroring the WebEngine ``_MAX_DOM_MESSAGES`` DOM trim.
        _MAX_BLOCKS = 500

        def __init__(self, theme: ChatThemeFactory = None, parent=None):
            super().__init__(parent)
            self._theme = theme
            self.highlight_nick = ""
            self._zoom = 1.0
            self._notes_enabled = False
            # The view is a log, not an editor: an undo stack would keep a copy
            # of every appended message and grow without bound.
            self.setUndoRedoEnabled(False)
            # Suspends the "reached the bottom" report while a *programmatic*
            # scroll runs (render, anchor restore, prepend), so it never marks
            # a conversation read on its own — mirrors the WebEngine view.
            self._scroll_suspended = False
            self._anchor_restore_pending = False
            self._bottom_locked = False
            self._user_scrolled = False
            self._divider_passed_emitted = False
            self.setOpenExternalLinks(False)
            self.anchorClicked.connect(
                lambda url: self.link_clicked.emit(url.toString()))
            self._near_top_hit = False
            self._at_bottom_hit = True
            self.verticalScrollBar().valueChanged.connect(self._note_bottom)
            self._fraction = 1.0
            self._overflow = False
            self._visible_refs: list[str] = []
            self._create_jump_button()
            self._create_mention_button()
            self._create_reaction_button()

        def visible_refs(self) -> list[str]:
            """Fallback backend: no per-message DOM refs to report."""
            return []

        def _note_bottom(self, *_args) -> None:
            """Edge-triggered "at the newest message" (scrollbar driven)."""
            if self._scroll_suspended or self._anchor_restore_pending:
                # A render/restore/prepend is in flight: the transient bottom
                # must not be reported as the user reaching the newest message.
                self._at_bottom_hit = False
                return
            bar = self.verticalScrollBar()
            if self._bottom_locked:
                if bar.value() < bar.maximum() - 2:
                    self._bottom_locked = False
                    self._at_bottom_hit = False
                else:
                    self._at_bottom_hit = True
                return
            if bar.value() < bar.maximum() - 2:
                self._at_bottom_hit = False
                self._fraction = max(0.0, bar.value() / max(1, bar.maximum()))
                return
            self._fraction = 1.0
            self._reset_unread_indicator()
            if self._at_bottom_hit:
                return
            self._at_bottom_hit = True
            self.bottom_reached.emit()

        def _release_scroll_suspend(self) -> None:
            """Trust the scroll position again once a programmatic scroll ran."""
            self._scroll_suspended = False
            self._anchor_restore_pending = False

        def prepare_anchor_restore(self) -> None:
            """The fallback has no per-message nodes; wait for the loader."""
            self._user_scrolled = False
            self._divider_passed_emitted = False
            self._anchor_restore_pending = True
            self._bottom_locked = True
            self._scroll_suspended = True

        def cancel_anchor_restore(self) -> None:
            self._anchor_restore_pending = False
            self._scroll_suspended = False

        def anchor_restore_pending(self) -> bool:
            return bool(self._anchor_restore_pending)

        def release_bottom_lock(self) -> None:
            """Allow the next actual bottom position to mark the chat read."""
            self._bottom_locked = False

        def wheelEvent(self, event):
            """Ctrl+wheel resizes the chat text instead of scrolling."""
            if (event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier
                    and event.angleDelta().y()):
                step = 0.1 if event.angleDelta().y() > 0 else -0.1
                self.set_chat_zoom(clamp_zoom(self._zoom + step))
                self.zoom_changed.emit(self._zoom)
                event.accept()
                return
            self._user_scrolled = True
            super().wheelEvent(event)

        def contextMenuEvent(self, event):
            """Standard menu plus a Share action for a link or selected text."""
            menu = self.createStandardContextMenu()
            pos = self.viewport().mapFromGlobal(event.globalPos())
            anchor = self.anchorAt(pos)
            selected = (self.textCursor().selectedText()
                        .replace("\u2028", "\n")
                        .replace("\u2029", "\n"))
            content = share_payload(anchor, "", "", selected)
            to_add = []
            if content:
                to_add.append((tr("ctx_share"), self.share_requested, content))
            xmpp = self._xmpp_menu_target(anchor)
            if xmpp is not None:
                jid, action = xmpp
                if action not in ("roster", "subscribe"):
                    to_add.append((tr("ctx_bookmark_add"),
                                   self.bookmark_requested, jid))
                if action != "join":
                    to_add.append((tr("ctx_add_contact_short"),
                                   self.add_contact_requested, jid))
            if selected and self._notes_enabled:
                to_add.append((tr("chat_to_note"), self.note_requested, selected))
            if to_add:
                actions = menu.actions()
                anchor_action = actions[0] if actions else None

                def _insert(action):
                    if anchor_action is not None:
                        menu.insertAction(anchor_action, action)
                    else:
                        menu.addAction(action)

                for label, signal, payload in to_add:
                    action = QtGui.QAction(label, menu)
                    action.triggered.connect(
                        lambda _checked=False, sig=signal, p=payload:
                        sig.emit(p))
                    _insert(action)
                if xmpp is not None:
                    copy_action = QtGui.QAction(tr("media_copy_link"), menu)
                    copy_action.triggered.connect(
                        lambda _checked=False, u=anchor:
                        QtWidgets.QApplication.clipboard().setText(u))
                    _insert(copy_action)
                if anchor_action is not None:
                    menu.insertSeparator(anchor_action)
            menu.exec(event.globalPos())

        def _find_last_visible_ref(self):
            try:
                vbar = self.verticalScrollBar()
                pos = vbar.value()
                maxv = vbar.maximum()
                # if near bottom, treat as bottom
                if maxv > 0 and pos >= maxv - 5:
                    pass
                # simple fallback: scan document
                cursor = self.textCursor()
                cursor.movePosition(QtGui.QTextCursor.MoveOperation.Start)
                # not easy to map positions; return empty - will fallback to last seen by other means
                return ("", "", "")
            except Exception:
                return ("", "", "")

        @staticmethod
        def _xmpp_menu_target(link_url: str):
            from stanza_im.include.xmpp_uri import parse_xmpp_uri
            if not (link_url or "").lower().startswith("xmpp:"):
                return None
            parsed = parse_xmpp_uri(link_url)
            if not parsed:
                return None
            jid = parsed.get("jid") or ""
            if "@" not in jid:
                return None
            return jid, (parsed.get("action") or "").lower()

        def set_notes_enabled(self, enabled: bool) -> None:
            self._notes_enabled = bool(enabled)

        def set_moderation_enabled(self, enabled: bool) -> None:
            """The fallback has no per-message moderation menu."""
            return

        def set_avatar_radius(self, pct: int) -> None:
            # The fallback clips the data URI itself; no CSS is available.
            pass

        def set_chat_zoom(self, factor: float):
            """Set a persisted text-scale factor as the document font size."""
            factor = clamp_zoom(factor)
            if factor != self._zoom:
                base = self.font().pointSizeF() or 10.0
                font = QtGui.QFont(self.font())
                font.setPointSizeF(base * factor)
                self.document().setDefaultFont(font)
                self._zoom = factor

        def highlight_message(self, message_id: str) -> None:
            """No-op: the fallback has no per-message nodes."""
            return

        def flash_unread_separator(self) -> None:
            """No-op: the fallback has no divider node."""
            return

        def set_media_thumbnail(self, url: str, data_uri: str) -> None:
            """No-op: media previews are disabled without QWebEngine."""
            return

        def scroll_to_message(self, message_id: str,
                              highlight: bool = True,
                              timestamp: str = "",
                              anchor_restore: bool = False,
                              pin: bool = False) -> None:
            """No-op: the QTextBrowser fallback has no per-message nodes."""
            if anchor_restore:
                self.cancel_anchor_restore()
            return

        def scroll_to_time(self, timestamp: str,
                           anchor_restore: bool = False) -> None:
            """No per-message nodes: keep the newest messages in view."""
            if anchor_restore:
                # There is no per-message target to open at; do not jump to
                # the newest message and mark the unread block read.
                self.cancel_anchor_restore()
                return
            self.scroll_to_bottom()

        def move_unread_separator(self, target_ref: str) -> None:
            """No-op: the fallback has no per-message nodes."""
            return

        def ensure_single_unread_marker(self) -> None:
            return

        def clear_unread_separator(self) -> bool:
            """Remove the divider paragraph from the fallback document.

            ``QTextBrowser`` has no class selectors, so the marker block is
            found by its (translated) text and the scroll position is restored
            afterwards, keeping the reading window where it was.
            """
            marker = tr("chat_unread_marker")
            if not marker:
                return False
            bar = self.verticalScrollBar()
            top = bar.value()
            removed = False
            for _ in range(8):
                cursor = self.document().find(marker)
                if cursor.isNull():
                    break
                cursor.movePosition(QtGui.QTextCursor.MoveOperation.EndOfBlock)
                cursor.select(QtGui.QTextCursor.SelectionType.BlockUnderCursor)
                cursor.removeSelectedText()
                removed = True
            if removed:
                bar.setValue(top)
            return removed

        def scrollContentsBy(self, dx: int, dy: int) -> None:
            super().scrollContentsBy(dx, dy)
            self._check_scroll()

        def _check_scroll(self):
            vbar = self.verticalScrollBar()
            span = vbar.maximum() - vbar.minimum()
            self._overflow = span > 0
            if self._overflow:
                self._fraction = (vbar.value() - vbar.minimum()) / span
            else:
                self._fraction = 1.0
            # A programmatic scroll (render/anchor/prepend) must not report
            # "near top": a MAM prepend shifts the content and would otherwise
            # re-trigger the next page forever.  ``_near_top_hit`` is left as
            # is, so the next *user* scroll to the top still fires once.
            if not self._scroll_suspended:
                offset = vbar.value() - vbar.minimum()
                if offset <= vbar.pageStep():
                    if not self._near_top_hit:
                        self._near_top_hit = True
                        self.near_top.emit()
                else:
                    self._near_top_hit = False
            if self._fraction >= 0.999:
                self._reset_unread_indicator()
            if self._user_scrolled and not self._divider_passed_emitted:
                marker = tr("chat_unread_marker")
                cursor = self.document().find(marker) if marker else None
                if cursor is not None and not cursor.isNull():
                    if self.cursorRect(cursor).bottom() < 0:
                        self._divider_passed_emitted = True
                        self.divider_passed.emit()
            self._update_jump_button()

        def _typing_block_start(self) -> int:
            """Position of the paragraph with our typing marker, if any."""
            block = self.document().begin()
            while block.isValid():
                if block.text().startswith(TYPING_MARKER):
                    return block.position()
                block = block.next()
            return -1

        def _append_before_typing(self, html: str) -> None:
            vbar = self.verticalScrollBar()
            was_at_bottom = self._fraction >= 0.999
            old_value = vbar.value()
            pos = self._typing_block_start()
            if pos < 0:
                self.append(html)
            else:
                cursor = QtGui.QTextCursor(self.document())
                cursor.setPosition(pos)
                cursor.insertHtml(html)
                cursor.insertBlock()
            removed = self._trim_document()
            if was_at_bottom:
                self._fraction = 1.0
                vbar.setValue(vbar.maximum())
            else:
                vbar.setValue(max(0, old_value - removed))
            self._check_scroll()

        def _trim_document(self) -> int:
            """Drop the oldest blocks past :attr:`_MAX_BLOCKS` (append path).

            Returns the removed pixel height so the caller can keep the scroll
            position.  Older-history ``prepend_messages`` is not trimmed: it
            adds at the top and is bounded by ``_HISTORY_MAX`` — trimming there
            would discard the page the user just loaded.
            """
            doc = self.document()
            overflow = doc.blockCount() - self._MAX_BLOCKS
            if overflow <= 0:
                return 0
            cursor = QtGui.QTextCursor(doc)
            cursor.movePosition(QtGui.QTextCursor.MoveOperation.Start)
            for _ in range(overflow):
                if not cursor.movePosition(
                        QtGui.QTextCursor.MoveOperation.NextBlock,
                        QtGui.QTextCursor.MoveMode.KeepAnchor):
                    break
            removed = self.cursorRect(cursor).bottom()
            cursor.removeSelectedText()
            return removed

        def add_message(self, sender: str, body: str, timestamp: str,
                        direction: str, is_next: bool = False,
                        sender_color: str = "#000000",
                        user_icon_path: str = "", message_id: str = "",
                        unstyled: bool = False, raw_timestamp: str = "",
                        reply_able_id: str = "", reply_author: str = "",
                        reply_quote=None, outgoing: bool = False,
                        edited: bool = False, hats=None,
                        retracted: bool = False,
                        retract_marker: bool = False,
                        retract_reason: str = "",
                        retract_by: str = "",
                        moderatable: bool = False,
                        reactions=None,
                        unread_marker: bool = False,
                        media: dict | None = None,
                        encrypted: bool = False,
                        markup: dict | None = None,
                        stanza_id: str = "",
                        quick_response: dict | None = None,
                        quick_response_active: bool = False,
                        quick_response_ref: str = "",
                        read_title: str = "",
                        delivered: bool = False,
                        media_items: list[dict] | None = None,
                        gallery_ref: str = ""):
            # *markup* (XEP-0394) is accepted for API parity with the WebEngine
            # view but the plain fallback does not render it.
            if unread_marker:
                self.clear_unread_separator()
            marker_html = (ChatThemeFactory.render_unread_marker()
                           if unread_marker else "")
            read_suffix = ""
            marks = []
            if outgoing and read_title:
                marks.append('<span class="read-receipt" title="%s">'
                             '\U0001F441</span>' % html.escape(read_title))
            if outgoing and delivered:
                marks.append('<span class="delivery" title="%s">\u2713</span>'
                             % html.escape(tr("msg_delivered")))
            if marks:
                read_suffix = ('<br><span class="receipt-row">%s</span>'
                               % "".join(marks))
            if retracted:
                text = tr('msg_retracted')
                if retract_reason or retract_by:
                    text = tr('msg_retracted_moderated')
                    if retract_reason:
                        text += " \u2014 " + tr('msg_retracted_reason',
                                                reason=retract_reason)
                body_html = f"<i>{html.escape(text)}</i>"
                edited_suffix = ""
            else:
                body_html = self._escape_body_for_fallback(body)
                if encrypted:
                    body_html = "\U0001F512 " + body_html
                edited_suffix = ""
                if edited:
                    edited_suffix += " " + tr("msg_edited_tooltip")
                if retract_marker:
                    edited_suffix += " \u2715"
            if not retracted and quick_response:
                from stanza_im.ui.chat_themes import _render_quick_buttons
                body_html += _render_quick_buttons(
                    quick_response, quick_response_ref,
                    quick_response_active)
            hats_suffix = self._hats_text(hats)
            reactions_suffix = self._reactions_text(reactions)
            reply_line = ""
            if reply_quote is not None:
                ref_sender, ref_snippet = reply_quote[0], reply_quote[1]
                label = tr("reply_in_reply_to", sender=ref_sender or "…")
                if ref_snippet:
                    label += f": {html.escape(ref_snippet)}"
                reply_line = (f'<div class="stanza-reply" style="color:#888;'
                              f'font-size:11px">\u21b0 {html.escape(label)}</div>')
            phrase = (body[4:]
                      if isinstance(body, str) and body.startswith("/me ")
                      else None)
            if phrase is not None:
                self._append_before_typing(
                    marker_html + reply_line +
                    f"<i>({timestamp}) * {sender or 'Me'}"
                    f"{read_suffix} {phrase}{edited_suffix}{reactions_suffix}</i>")
            elif direction == "incoming":
                self._append_before_typing(
                    marker_html + reply_line +
                    f"<b>{sender}</b>{hats_suffix} <i>({timestamp})</i>"
                    f"{read_suffix}: "
                    f"{body_html}{edited_suffix}{reactions_suffix}")
            else:
                self._append_before_typing(
                    marker_html + reply_line +
                    f"<b style='color:#0066cc'>{sender}</b>{hats_suffix} "
                    f"<i>({timestamp})</i>{read_suffix}: "
                    f"{body_html}{edited_suffix}{reactions_suffix}")
            return ""

        def add_prepared(self, html_node: str) -> None:
            # The fallback has no per-message HTML cache; prepared nodes are a
            # WebEngine feature.
            return

        @staticmethod
        def _reactions_text(reactions) -> str:
            """A plain ``👍 2 ❤️`` suffix for the fallback view (no chips)."""
            parts = []
            for chip in (reactions or []):
                emoji = str((chip or {}).get("emoji") or "")
                if not emoji:
                    continue
                count = int((chip or {}).get("count") or 0)
                parts.append(f"{emoji} {count}" if count > 1 else emoji)
            return " " + " ".join(parts) if parts else ""

        @staticmethod
        def _hats_text(hats) -> str:
            titles = [str((h or {}).get("title") or (h or {}).get("uri") or "")
                      for h in (hats or [])]
            titles = [t for t in titles if t]
            return " [" + ", ".join(titles) + "]" if titles else ""

        @staticmethod
        def _escape_body_for_fallback(body) -> str:
            """Escape the fallback body and linkify geo: coordinates."""
            from stanza_im.include.geo import escape_body_with_geo
            return escape_body_with_geo(body)

        def render_message_html(self, *args, **kwargs) -> str:
            return ""

        def replace_message_ref(self, ref_id: str, html_node: str) -> None:
            return

        def update_reactions(self, ref_id: str, reactions_html: str) -> None:
            """No-op: the fallback renders reactions once, at add time."""
            return

        def set_quick_responses(self, active_refs) -> None:
            """No-op: the fallback renders quick responses at add time."""
            return

        def shutdown(self) -> None:
            """No-op: the QTextBrowser fallback owns no WebEngine page."""
            return

        def add_status(self, text: str, timestamp: str):
            self._append_before_typing(f"<i>({timestamp}) {text}</i>")

        def prepend_messages(self, messages: list[dict],
                             keep_position: bool = True) -> None:
            """Insert older messages above the current document (fallback).

            Each message becomes its own block (the fallback has no
            per-message nodes); the scroll position is restored on the next
            event-loop turn — never synchronously, which used to re-enter the
            event loop from inside a coroutine — with the bottom report
            suspended meanwhile.
            """
            if not messages:
                return
            bar = self.verticalScrollBar()
            old_max = bar.maximum()
            old_value = bar.value()

            def entry_html(entry: dict) -> str:
                body = entry.get("body", "")
                reply_line = ""
                reply_quote = entry.get("reply_quote")
                if reply_quote is not None:
                    ref_sender, ref_snippet = reply_quote[0], reply_quote[1]
                    label = tr("reply_in_reply_to", sender=ref_sender or "…")
                    if ref_snippet:
                        label += f": {html.escape(ref_snippet)}"
                    reply_line = (
                        f'<div class="stanza-reply" style="color:#888;'
                        f'font-size:11px">\u21b0 {html.escape(label)}</div>')
                phrase = (body[4:]
                          if isinstance(body, str) and body.startswith("/me ")
                          else None)
                if phrase is not None:
                    return (reply_line +
                            f"<i>({entry.get('timestamp', '')}) * "
                            f"{entry.get('sender', 'Me')} {phrase}</i>")
                return (reply_line +
                        f"<b>{entry.get('sender', 'Me')}</b>"
                        f"{self._hats_text(entry.get('hats'))} "
                        f"<i>({entry.get('timestamp', '')})</i>: {body}")

            self._scroll_suspended = True
            cursor = self.textCursor()
            cursor.movePosition(QtGui.QTextCursor.MoveOperation.Start)
            self.setTextCursor(cursor)
            for i, entry in enumerate(messages):
                if i:
                    cursor.insertBlock()
                cursor.insertHtml(entry_html(entry))

            def _restore():
                if keep_position:
                    bar.setValue(old_value + bar.maximum() - old_max)
                self._release_scroll_suspend()
            QtCore.QTimer.singleShot(0, _restore)

        def update_sender_avatar(self, sender: str, avatar_uri: str) -> None:
            pass

        def mark_message_delivered(self, message_id: str) -> None:
            pass

        def mark_message_read(self, message_id: str, title: str = "") -> None:
            pass

        def set_typing_indicator(self, text: str):
            pos = self._typing_block_start()
            if pos >= 0:
                cursor = QtGui.QTextCursor(self.document())
                cursor.setPosition(pos)
                cursor.select(QtGui.QTextCursor.SelectionType.BlockUnderCursor)
                cursor.removeSelectedText()
            if text:
                self.append(f"<i id='stanza-typing'>{TYPING_MARKER}_{html.escape(text)}</i>")

        def clear(self):
            super().clear()
            self._user_scrolled = False
            self._divider_passed_emitted = False
            self._near_top_hit = False
            self._fraction = 1.0
            self._overflow = False
            self._reset_unread_indicator()
            self._update_jump_button()

        def evaluate_js(self, code: str):
            pass

        def load_theme(self, variant: str = ""):
            pass

        def pause_media(self) -> None:
            """The QTextBrowser fallback has no playing media nodes."""
            return

        def scroll_to_bottom(self):
            self._fraction = 1.0
            vbar = self.verticalScrollBar()
            self._scroll_suspended = True
            vbar.setValue(vbar.maximum())
            QtCore.QTimer.singleShot(0, self._release_scroll_suspend)
            self._reset_unread_indicator()
            self._update_jump_button()

        def scroll_fraction(self) -> float:
            return self._fraction

        def set_scroll_fraction(self, fraction: float):
            fraction = max(0.0, min(1.0, float(fraction)))
            vbar = self.verticalScrollBar()
            self._scroll_suspended = True
            vbar.setValue(int(vbar.minimum()
                              + fraction * (vbar.maximum() - vbar.minimum())))
            QtCore.QTimer.singleShot(0, self._release_scroll_suspend)
            self._update_jump_button()
