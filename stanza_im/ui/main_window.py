"""Main application window.

Manages the three-page stacked widget (login / splash / roster) and the
optional embedded chat window.  Wires the XMPP client, tray, roster and
chat together.
"""
from __future__ import annotations

import asyncio
import datetime
import logging
import math
import os
import socket
import time
import uuid

from PyQt6 import QtCore, QtGui, QtWidgets

from stanza_im.i18n import tr, load as load_i18n
from stanza_im.include.avatars import (save_avatar, avatar_path, has_avatar,
                                        default_avatar, avatar_data_uri,
                                        avatar_file_data_uri, usable_avatar)
from stanza_im.include.enumerators import (populate_translations,
                                           show_to_icon_key, MOODS,
                                           ACTIVITY_GROUPS, ACTIVITY_ORDER)
from stanza_im.include.constants import (APP_NAME, VERSION,
                                      ACTIONS_DIR_16, CATEGORIES_DIR_16,
                                      STATUS_DIR_32,
                                      PLACES_DIR_22, IMAGES_DIR, find_icon,
                                      webengine_available)
from stanza_im.include import pep
from stanza_im.include import clients as clients_mod
from stanza_im.include import sounds as sounds_mod
from stanza_im.core.storage import Config
from stanza_im.core import profiles, unread_state
from stanza_im.ui import icons as icons_mod
from stanza_im.ui import spellcheck as spellcheck_mod
from stanza_im.ui import theme
from stanza_im.ui.dialogs import show_modeless
from stanza_im.ui.zoom_list import ZoomListWidget as _ZoomListWidget
from stanza_im.ui.login_widget import LoginWidget
from stanza_im.ui.roster_widget import RosterWidget, UserItem
from stanza_im.ui.chat_window import ChatWindow
from stanza_im.ui.chat_widget import _HISTORY_PAGE, _HISTORY_WINDOW_MAX
from stanza_im.ui.chat_themes import ChatThemeFactory, mentions_nick
from stanza_im.ui.roster_style import RosterStyle
from stanza_im.ui.subject_dialog import SubjectDialog
from stanza_im.ui.tray import TrayIcon
from stanza_im.ui.sounds import SoundPlayer
from stanza_im.ui.osd import OsdManager
from stanza_im.include.media import MediaCache, filename_from_url
from stanza_im.ui.media_preview import MediaPreviewService
from stanza_im.include.geo import extract_geo_uris, parse_geo_uri, TileCache
from stanza_im.ui.map_widget import GeoMapWindow

logger = logging.getLogger(__name__)


def _current_timestamp() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(
        timespec="microseconds").replace("+00:00", "Z")


def _format_last_seen(seconds: int) -> str:
    """Absolute local date-time of a contact's last activity (XEP-0012)."""
    when = datetime.datetime.now() - datetime.timedelta(seconds=int(seconds))
    return when.strftime("%Y-%m-%d %H:%M")


def _virtual_roster_groups() -> set[str]:
    """Roster groups that hold a computed row, not a real contact group.

    Conferences and the MUC private-message rows are rendered by the app
    itself, so they must not be offered as groups of a contact (and are never
    persisted as such in the known-contacts registry).
    """
    return {tr("roster_group_conferences"), tr("roster_group_transports"),
            tr("roster_group_personal_messages"), tr("roster_group_self"),
            tr("roster_group_server"), tr("roster_group_not_in_list")}

_PAGE_LOGIN = 0
_PAGE_SPLASH = 1
_PAGE_ROSTER = 2

# Fixed tag used for notes created from chat messages ("Add to notes").
_NOTES_TAG = "Сообщения"

# Presence status lines are suppressed for this long after a successful join:
# the server's initial occupant dump must not be rendered as "X joined".
_MUC_JOIN_GRACE_S = 2.0
# After login the server replays every contact's presence; suppress the
# "X came online" OSD for this long so the initial sync is silent.
_PRESENCE_OSD_GRACE_S = 5.0
# How long to wait for the XMPP session to actually start after a connect
# attempt before treating it as failed (connect_async() resolves even when
# every attempt failed, since slixmpp reschedules internally).
_SESSION_TIMEOUT_S = 30.0


def _history_sync_state(win, jid: str) -> bool:
    """Whether *win* still owes *jid* a complete post-MAM history window.

    Reads the bare instance dictionary so test doubles built with
    ``MainWindow.__new__`` or ``SimpleNamespace`` do not trip Qt's
    ``__getattr__`` on an uninitialised QObject.
    """
    state = getattr(win, "__dict__", {})
    return bool(
        jid in state.get("_mds_reconciling", ())
        or jid in state.get("_history_sync_pending", ())
        or jid in state.get("_history_reload_pending", ()))
# While the replay is still arriving every new contact pushes the silence
# window out by this much, so a slow/large roster is silent until the burst
# really stops (instead of a fixed window that can expire mid-replay).
_PRESENCE_OSD_TAIL_S = 2.0
# Re-fetch the forward history gap of a chat without a shared MDS point at
# most this often (seconds); carbons cover the live case, this catches copies
# written by another resource while this device was offline.
_HISTORY_GAP_INTERVAL_S = 60.0
# Bound concurrent XEP-0490/MAM reconstructions.  A startup catch-up can carry
# dozens of displayed points; running them all at once saturates the event loop
# and the serialized SQLite writer while the user is still seeing the roster.
_MDS_CONCURRENCY = 3
# Background catch-up (a chat the user has not opened) starts after this pause,
# so the roster and the first paint are not competing with archive queries.
_MDS_BACKGROUND_DELAY_S = 2.0
# Auto-join retry backoff (seconds) for transient join failures.
_MUC_AUTOJOIN_RETRY_DELAYS = (5, 15, 45)
_MUC_TRANSIENT_JOIN_ERRORS = {
    "timeout", "unknown", "remote-server-timeout", "internal-server-error",
    "service-unavailable",
}
# A permanent rejection (e.g. a members-only room we are not a member of):
# the join cannot succeed without being added, so abort and report it.
_MUC_AUTH_JOIN_ERRORS = {
    "forbidden", "registration-required", "not-allowed", "banned",
}


def _event_separator() -> QtWidgets.QFrame:
    """A thin line under an Events row so adjacent events are distinguishable."""
    line = QtWidgets.QFrame()
    line.setFrameShape(QtWidgets.QFrame.Shape.HLine)
    line.setFrameShadow(QtWidgets.QFrame.Shadow.Plain)
    line.setStyleSheet("color: palette(mid);")
    return line


class _SubscriptionRequestRow(QtWidgets.QWidget):
    """Events tab row: an authorization request with Approve/Reject buttons."""

    approved = QtCore.pyqtSignal(str)
    rejected = QtCore.pyqtSignal(str)

    def __init__(self, jid: str, nick: str = "", name: str = "",
                 groups=None, parent=None):
        super().__init__(parent)
        self.jid = jid
        self._resolved = False
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(3)

        who = name or nick or jid
        title = QtWidgets.QLabel(tr("event_subscription_request", who=who))
        title.setWordWrap(True)
        layout.addWidget(title)
        stamp = QtWidgets.QLabel(time.strftime("%H:%M"))
        stamp.setStyleSheet("color: palette(mid); font-size: 90%;")
        layout.addWidget(stamp)
        if who != jid:
            sub = QtWidgets.QLabel(jid)
            sub.setStyleSheet("color: palette(mid); font-size: 90%;")
            layout.addWidget(sub)
        if groups:
            layout.addWidget(QtWidgets.QLabel(tr("event_groups",
                                                 groups=", ".join(groups))))

        self._buttons = QtWidgets.QHBoxLayout()
        self._approve = QtWidgets.QPushButton(tr("event_approve"), self)
        self._approve.setIcon(QtGui.QIcon(find_icon("ok.png")))
        self._approve.clicked.connect(lambda: self.approved.emit(self.jid))
        self._reject = QtWidgets.QPushButton(tr("event_deny"), self)
        self._reject.setIcon(QtGui.QIcon(find_icon("process-stop.png")))
        self._reject.clicked.connect(lambda: self.rejected.emit(self.jid))
        self._buttons.addWidget(self._approve)
        self._buttons.addWidget(self._reject)
        self._buttons.addStretch(1)
        layout.addLayout(self._buttons)
        self._result = QtWidgets.QLabel("", self)
        layout.addWidget(self._result)
        layout.addWidget(_event_separator())

    def resolved(self) -> bool:
        return self._resolved

    def mark(self, approved: bool) -> None:
        """Show the decision in place of the buttons (the row stays)."""
        self._resolved = True
        self._approve.setVisible(False)
        self._reject.setVisible(False)
        self._result.setText(tr("event_approved") if approved
                             else tr("event_rejected"))


class _TransportInviteRow(QtWidgets.QWidget):
    """Events tab row for a MUC invitation relayed by a gateway."""

    join_requested = QtCore.pyqtSignal(str, str, str)  # room, password, nick

    def __init__(self, room: str, inviter: str, reason: str = "",
                 password: str = "", nick: str = "", parent=None):
        super().__init__(parent)
        self.room = room
        self.inviter = inviter
        self.password = password
        self.nick = nick
        self._resolved = False
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(3)

        self._title = QtWidgets.QLabel(
            tr("event_transport_invite_title", who=inviter or room,
               room=room))
        self._title.setWordWrap(True)
        layout.addWidget(self._title)
        stamp = QtWidgets.QLabel(time.strftime("%H:%M"))
        stamp.setStyleSheet("color: palette(mid); font-size: 90%;")
        layout.addWidget(stamp)
        if reason:
            note = QtWidgets.QLabel(reason)
            note.setWordWrap(True)
            note.setStyleSheet("color: palette(mid); font-size: 90%;")
            layout.addWidget(note)

        buttons = QtWidgets.QHBoxLayout()
        self._join = QtWidgets.QPushButton(tr("muc_invite_join"), self)
        self._join.setIcon(QtGui.QIcon(find_icon("ok.png")))
        self._join.clicked.connect(
            lambda: self.join_requested.emit(
                self.room, self.password, self.nick))
        self._ignore = QtWidgets.QPushButton(
            tr("event_transport_invite_ignore"), self)
        self._ignore.setIcon(QtGui.QIcon(find_icon("process-stop.png")))
        self._ignore.clicked.connect(self._mark_ignored)
        buttons.addWidget(self._join)
        buttons.addWidget(self._ignore)
        layout.addLayout(buttons)
        self._result = QtWidgets.QLabel("", self)
        layout.addWidget(self._result)

    def _mark_ignored(self) -> None:
        if self._resolved:
            return
        self._resolved = True
        self._join.setVisible(False)
        self._ignore.setVisible(False)
        self._result.setText(tr("event_transport_invite_ignored"))

    def resolved(self) -> bool:
        return self._resolved


class _VoiceRequestRow(QtWidgets.QWidget):
    """Events tab row: a MUC visitor asking for voice (XEP-0045 §7.13)."""

    granted = QtCore.pyqtSignal(str, str, str)   # room, nick, jid
    refused = QtCore.pyqtSignal(str, str, str)   # room, nick, jid

    def __init__(self, room: str, nick: str, jid: str, parent=None):
        super().__init__(parent)
        self.room = room
        self.nick = nick
        self.jid = jid
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(3)

        title = QtWidgets.QLabel(
            tr("event_voice_request", who=nick or jid, room=room))
        title.setWordWrap(True)
        layout.addWidget(title)
        stamp = QtWidgets.QLabel(time.strftime("%H:%M"))
        stamp.setStyleSheet("color: palette(mid); font-size: 90%;")
        layout.addWidget(stamp)
        if jid and jid != nick:
            sub = QtWidgets.QLabel(jid)
            sub.setStyleSheet("color: palette(mid); font-size: 90%;")
            layout.addWidget(sub)

        buttons = QtWidgets.QHBoxLayout()
        self._grant = QtWidgets.QPushButton(tr("event_voice_grant"), self)
        self._grant.setIcon(QtGui.QIcon(find_icon("ok.png")))
        self._grant.clicked.connect(
            lambda: self.granted.emit(self.room, self.nick, self.jid))
        self._refuse = QtWidgets.QPushButton(tr("event_voice_deny"), self)
        self._refuse.setIcon(QtGui.QIcon(find_icon("process-stop.png")))
        self._refuse.clicked.connect(
            lambda: self.refused.emit(self.room, self.nick, self.jid))
        buttons.addWidget(self._grant)
        buttons.addWidget(self._refuse)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self._result = QtWidgets.QLabel("", self)
        layout.addWidget(self._result)
        layout.addWidget(_event_separator())

    def mark(self, granted: bool) -> None:
        """Show the decision in place of the buttons (the row stays)."""
        self._grant.setVisible(False)
        self._refuse.setVisible(False)
        self._result.setText(tr("event_voice_granted") if granted
                             else tr("event_voice_denied"))


class _ClickableProgressBar(QtWidgets.QProgressBar):
    """A progress bar that reports a left click (opens the connection panel)."""

    clicked = QtCore.pyqtSignal()

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class MainWindow(QtWidgets.QMainWindow):
    """Top-level window that owns the roster, chat window, tray and XMPP client."""

    #: Emitted whenever the per-conversation unread/mention counters change
    #: (new message, mark-read, recount).  The Digest plugin listens to it.
    unread_changed = QtCore.pyqtSignal()
    #: Emitted whenever the Events-tab unread count changes.  The Digest plugin
    #: listens to it (for its "new events" line).
    events_changed = QtCore.pyqtSignal()

    def __init__(self, app: QtWidgets.QApplication, defer: bool = False,
                 initial_uris=None):
        super().__init__()
        self.app = app
        #: ``True`` once :meth:`build_deferred` has built the heavy widgets.
        self._deferred_done = False
        #: ``xmpp:`` invitations from argv or the single-instance socket.
        self._pending_uris = list(initial_uris or [])
        self._onboarding_dialog = None
        self._onboarding_invite_uri = ""
        self._onboarding_registration = None
        self._waiting_login_uri = False
        self._invite_dialog = None
        self._single_instance = None

        # ── Initialise subsystems ─────────────────────────────────
        load_i18n()
        self._config = Config()
        # The chat renderer is a startup setting (changing it requires a
        # restart; QML disables WebEngine everywhere before Qt starts).
        self._active_chat_renderer = str(
            getattr(self._config.chat, "renderer", "webengine")
            or "webengine").strip().lower()
        # Select the active profile's data directory before anything reads the
        # per-account stores (unread counters are loaded just below).
        profiles.set_active(self._config.jid)
        # Apply the saved application language (empty = system default); it is
        # loaded after Config so a language chosen in Preferences takes effect.
        saved_lang = getattr(self._config.ui, "language", "") or ""
        if saved_lang:
            load_i18n(saved_lang)
        populate_translations(tr)
        self._icons = icons_mod.init_icons()
        self._file_uploads: dict[str, tuple] = {}      # jid -> (dlg, paths)
        self._file_upload_states: dict[tuple, tuple] = {}  # (jid, path) -> (dlg, row)
        self._incoming_file_dialogs: dict[str, object] = {}  # offer id -> dialog
        self._transfer_dialog = None                    # shared progress window
        self._pending_transfer_send = None              # (jid, paths, method)
        self._image_send_dialog = None                  # Ctrl+V image sender
        self._image_send_context = None                 # (dialog, jid, path)
        self._incoming_transfer_rows: dict[tuple, object] = {}
        #: Bare JID of the account whose roster is being loaded.  The cached
        #: roster is rendered before ``_client`` exists, so it cannot use
        #: ``self._client.jid_str`` to recognise our own contact.
        self._login_jid = ""
        #: Normalized key of the cached roster last rendered at login.  A
        #: server roster with the same contacts/names/groups does not need a
        #: second clear + full row rebuild.
        self._cached_roster_key: tuple | None = None
        #: Last rendered roster display state (jid -> name/groups).  It lets
        #: roster pushes update only affected rows instead of clearing the
        #: whole custom roster and dropping every cached avatar.
        self._roster_snapshot: dict[str, tuple[str, tuple[str, ...]]] | None = None
        self._roster_initial_sync_done = False
        self._call_windows: dict[str, object] = {}      # sid -> CallWindow
        self._incoming_calls: dict[str, object] = {}    # sid -> IncomingCallDialog
        self._call_targets: dict[str, str] = {}         # sid -> peer jid
        #: Looping call-sound paths (empty when not playing): the incoming
        #: ringtone and the outgoing ringback.
        self._ringing_path = ""
        self._ringback_path = ""
        self._muji_windows: dict[str, object] = {}      # room -> MujiCallWindow
        self._muji_preview_sids: dict[str, str] = {}    # room -> self-preview sid
        self._roster_style = RosterStyle()
        self._apply_roster_options()

        from stanza_im.ui.tray import build_app_icon
        app.setWindowIcon(build_app_icon())
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(280, 500)
        self._restore_window_geometry()

        # ── Login UI (built immediately) ──────────────────────────
        self._build_login_ui()

        # ── XMPP client (created on connect) ─────────────────────
        self._client = None
        self._xml_console = None
        self._pep_manager = None
        self._plugin_manager = None
        self._notes_page = None
        self._notes_feature = False
        self._applied_plugins: set[str] = set()
        # Bare JIDs that ever sent us an XEP-0224 attention request (set by the
        # attention plugin); used to enable the bell even without caps.
        self._attention_seen: set[str] = set()
        # Plugins may append entries to the roster contact context menu; each
        # hook is called as ``hook(menu, jid, is_conf)``.
        self._contact_menu_hooks: list = []
        # XEP-0191: JIDs blocked on the server (roster strikethrough).
        self._blocked_jids: set[str] = set()

        # ── State ────────────────────────────────────────────────
        self._visible = True
        self._shutting_down = False
        # Per-conversation read state: {"unread", "mentions", "read_sid",
        # "read_ts", "read_ref"} keyed by the chat-tab key.  The unread /
        # mention / displayed views below are derived from it, so the badge,
        # the tray and the XEP-0490 seed can never drift apart.
        self._unread_chats: dict[str, dict] = {}
        self._unread_jids: set[str] = set()
        self._unread_total = 0
        # Another device's XEP-0490 displayed point, kept apart from our own
        # read_sid so the global MAM pass can compare both.
        self._mds_remote: dict[str, str] = {}
        # MDS catch-up runs before the account-wide MAM pass.  Its displayed
        # points are only collected until that pass finishes; opening a MAM
        # query per historical chat here caused a multi-minute startup storm.
        self._startup_sync_active = False
        self._startup_sync_task = None
        # Restored counters must not blink the tray on the login screen.
        self._tray_blink_allowed = False
        # JIDs known (from the persisted registry) to be conferences, so a room
        # with restored unread is classified correctly before it is joined.
        self._known_conferences: set[str] = set()
        # Session-only contacts that sent a 1:1 message but are not in the
        # roster (unauthorised / one-off contacts).  They stay in the virtual
        # «Не в списке» group until logout.
        self._not_in_roster: set[str] = set()
        # Per-contact notification priority: {"high"|"low"} (absence = normal).
        self._notification_priorities: dict[str, str] = {}
        self._priority_publish_pending = False
        self._priority_sticky_closed_at: int | None = None
        self._private_pep_refresh_at = 0.0
        self._omemo_views: list = []
        # Roster contacts classified as transports/gateways (disco category
        # "gateway"); shown in their own tab, never as ordinary contacts.
        self._transport_jids: set[str] = set()
        # Seeded before _load_unread_for() so the server/transport lists are
        # available to the cached-roster renderer.
        self._server_jids: set[str] = set()
        self._server_pending: set[str] = set()
        self._load_unread_for(self._config.jid)
        # Unseen reactions on our own messages, keyed by chat-tab key then by
        # the message reference; the value is the number of reactions not yet
        # looked at.  Session-only, never persisted.
        self._reaction_pending: dict[str, dict[str, int]] = {}
        # The tray only blinks once logged in (see _sync_tray_blink); restored
        # unread counters still show as roster badges before that.
        self._muc_users: dict[str, dict[str, dict]] = {}
        self._muc_room_features: dict[str, set] = {}
        # Rooms that answered a MAM query with an error (old servers without
        # an archive): never retry the query for this session.
        self._mam_unsupported: set[str] = set()
        self._muc_moderation: dict[str, bool] = {}
        self._muc_moderation_pending: set[str] = set()
        self._muc_self_nicks: dict[str, str] = {}
        self._muc_names: dict[str, str] = {}
        self._muc_vcard_names: dict[str, dict] = {}
        # OMEMO peer probes are lazy and remembered for the session: a
        # roster-wide caps update must not force-download a device list for
        # every transport contact.
        self._omemo_probed: set[str] = set()
        self._omemo_probing: set[str] = set()
        self._muc_avatar_paths: dict[str, str] = {}
        self._muc_join_tries: dict[str, int] = {}
        self._muc_autojoin_tries: dict[str, int] = {}
        self._muc_joined: set[str] = set()
        self._muc_join_grace: dict[str, float] = {}
        self._muc_config_dialogs: dict[str, object] = {}
        # Rooms being destroyed by us, and remote destroys already reported
        # (so our own delete and the server's presence never double-notify).
        self._muc_destroying: set[str] = set()
        self._muc_destroyed_seen: set[str] = set()
        self._hats_assign_dialogs: dict[str, object] = {}
        self._captcha_dialogs: dict[str, object] = {}
        self._muc_base_nicks: dict[str, str] = {}
        # Room configuration to apply once a room we are creating is joined.
        self._muc_create_opts: dict[str, dict] = {}
        self._muc_history_pending: set[str] = set()
        self._muc_replay_buffers: dict[str, list[dict]] = {}
        self._muc_replay_timers: dict[str, bool] = {}
        self._muc_user_nick_change_from: dict[str, str] = {}
        self._conference_roster: set[str] = set()
        # Transports discovered from a live conversation but not explicitly
        # added to the roster yet.  Kept for compatibility with older session
        # paths; new incoming service JIDs start in «Не в списке».
        self._session_transports: set[str] = set()
        self._transport_probed: set[str] = set()
        self._transport_pending: set[str] = set()
        self._transport_roster: RosterWidget | None = None
        # MUC private-message rows: chat key -> (room, nick).
        self._pm_roster: set[str] = set()
        self._pm_targets: dict[str, tuple[str, str]] = {}
        self._bookmarks: dict[str, dict] = {}
        # Set once the server bookmark list has been applied; only then can
        # an inactive room's autojoin state be trusted when clearing unread.
        self._bookmarks_loaded = False
        self._vcard_requested: set[str] = set()
        self._pending_profile: set[str] = set()
        # JIDs whose vCard was opened as a MUC participant (their Status tab
        # shows the occupant's client block, never a roster contact's one).
        self._vcard_muc_ctx: dict[str, bool] = {}
        # JIDs whose *already open* vCard dialog is being refreshed in place.
        self._vcard_refreshing: set[str] = set()
        self._vcard_dialogs: dict[str, object] = {}
        self._certificate_dialog = None
        self._connect_task = None
        self._last_connect_args: tuple[str, str] | None = None
        self._certificate_retry_connect = False
        # Open service browsers (their tree font/icon zoom is a setting).
        self._service_browsers: list = []
        # Client-capabilities windows, keyed by the full resource JID.
        self._feature_dialogs: dict[str, object] = {}
        self._history_manager: object | None = None
        self._last_activity = time.monotonic()
        self._auto_status_applied = False
        # XEP-0352: delay the first real state until initial presence/roster
        # have settled.  Sending <inactive/> during the login burst makes the
        # server queue contact presences (they arrive much later with a
        # "Client Inactive" delay).  ``_csi_last_sent`` deduplicates transitions.
        self._csi_ready_at = float("inf")
        self._csi_last_sent: bool | None = None
        self._presence_probed: set[str] = set()
        # System sleep: the monitor reports logind/UPower transitions; while
        # asleep the presence is offline (see _on_system_suspend).
        self._suspend_monitor = None
        self._suspend_active = False
        self._suspend_show = ""
        self._restore_status_after_session = ""
        self._pep_sweep_active = True
        self._roster_repaint_pending = False
        self._roster_repaint_timer: QtCore.QTimer | None = None
        self.app.installEventFilter(self)
        self._idle_timer = QtCore.QTimer(self)
        self._idle_timer.timeout.connect(self._check_auto_status)
        self._idle_timer.start(30_000)

        # Coalesce unread-counter writes to disk.
        self._unread_save_timer = QtCore.QTimer(self)
        self._unread_save_timer.setSingleShot(True)
        self._unread_save_timer.setInterval(1000)
        self._unread_save_timer.timeout.connect(self._flush_unread)

        # ``_opening_chat`` suppresses the tab_focused handler while a chat is
        # being opened on purpose (the opener applies the read anchor itself);
        # ``_history_loading`` remembers the in-flight history load per chat
        # (keyed by its anchor timestamp) so a repeated request is not issued.
        self._opening_chat = False
        self._history_loading: dict[str, str] = {}
        # Monotonic token per history load so a superseded (anchor-less) load
        # cannot apply its stale window over a newer anchored one.
        self._history_load_seq: dict[str, int] = {}
        # A MAM gap sync owns the conversation until it finishes: the first
        # window may predate the rows it stores, so unread/read transitions
        # must wait for the final reload.
        self._history_sync_pending: set[str] = set()
        self._history_reload_pending: set[str] = set()
        self._history_repair_running: set[str] = set()
        self._history_repair_tried: set[str] = set()
        self._render_warmup_scheduled = False
        self._render_warmup_queue: list[str] = []
        self._render_warmup_active = False

        # Unload the WebEngine page of tabs that stay cold (see P7).
        self._tab_activity: dict[str, float] = {}
        self._suspend_timer = QtCore.QTimer(self)
        self._suspend_timer.setInterval(60_000)
        self._suspend_timer.timeout.connect(self._maybe_suspend_tabs)
        self._suspend_timer.start()

        # Hand freed Python/Qt heap back to the OS when the process grew too
        # much since the previous trim (see ``memstats.should_trim``); checked
        # once a minute, rate-limited inside the policy.
        self._trim_at: float | None = None
        self._trim_rss = 0
        self._memory_timer = QtCore.QTimer(self)
        self._memory_timer.setInterval(60_000)
        self._memory_timer.timeout.connect(self._maybe_trim_memory)
        self._memory_timer.start()

        # The heavy widgets (theme factories, chat window, tray, OSD, sounds,
        # roster UI) and the settings/plugins apply are built here — either now
        # or, with ``defer=True`` (app.run), after the login window is shown.
        if not defer:
            self.build_deferred()

    def build_deferred(self) -> None:
        """Build the heavy widgets, the roster UI and apply the settings.

        Split out of :meth:`__init__` so the login window can be shown before
        this runs (``defer=True``).  Idempotent.
        """
        if self._deferred_done:
            return
        self._deferred_done = True

        # ── Theme factory (shared by all chat views) ──────────────
        self._theme_factory = ChatThemeFactory()
        self._muc_theme_factory = ChatThemeFactory()
        self._theme_factory.set_variant(
            self._config.appearance.chat_theme or self._config.chat.theme)
        self._muc_theme_factory.set_variant(self._config.appearance.muc_theme)
        self._theme_factory.set_emoticon_skin(self._config.appearance.emoticon_theme)
        self._muc_theme_factory.set_emoticon_skin(self._config.appearance.emoticon_theme)
        self._theme_factory.set_message_styling(self._config.chat.message_styling)
        self._muc_theme_factory.set_message_styling(self._config.chat.message_styling)
        self._theme_factory.set_highlight_mode(self._config.appearance.muc_highlight)
        self._muc_theme_factory.set_highlight_mode(self._config.appearance.muc_highlight)
        self._applied_highlight_mode = self._config.appearance.muc_highlight

        # ── Media previews ────────────────────────────────────────
        self._media_cache = MediaCache(
            ttl_days=self._config.appearance.media_cache_days,
            max_bytes=int(self._config.appearance.media_cache_mb) * 1024 * 1024)
        # Prune off the startup path (the cache is disk-only); the periodic
        # timer keeps it in check afterwards.
        QtCore.QTimer.singleShot(5000, self._prune_media_cache)
        self._media_service = MediaPreviewService(self._media_cache, self)
        media_mode = self._media_preview_mode()
        media_size = self._config.appearance.media_preview_size
        chat_limit = int(getattr(self._config.chat, "image_limit_chat_mb", 5) or 0)
        conf_limit = int(getattr(self._config.chat,
                                 "image_limit_conference_mb", 2) or 0)
        self._theme_factory.set_media_preview(
            self._media_service, media_mode, media_size, chat_limit)
        self._muc_theme_factory.set_media_preview(
            self._media_service, media_mode, media_size, conf_limit)
        self._media_service.thumbnail_ready.connect(
            self._on_media_thumbnail_ready)
        self._media_service.hash_mismatch.connect(self._on_hash_mismatch)
        self._applied_media = (media_mode, media_size, chat_limit, conf_limit)
        self._theme_factory.set_chat_font(
            self._config.appearance.chat_font,
            self._config.appearance.chat_font_size)
        self._muc_theme_factory.set_chat_font(
            self._config.appearance.chat_font,
            self._config.appearance.chat_font_size)
        self._theme_factory.set_nick_font(
            self._config.appearance.nick_font,
            self._config.appearance.nick_font_size)
        self._muc_theme_factory.set_nick_font(
            self._config.appearance.nick_font,
            self._config.appearance.nick_font_size)
        chat_bg, chat_text, chat_muted = self._chat_theme_colors()
        self._theme_factory.set_chat_bg_color(chat_bg, chat_text, chat_muted)
        self._muc_theme_factory.set_chat_bg_color(
            chat_bg, chat_text, chat_muted)
        self._theme_factory.set_highlight_color(
            self._config.appearance.muc_highlight_color)
        self._muc_theme_factory.set_highlight_color(
            self._config.appearance.muc_highlight_color)
        self._applied_participant_font = ("", 0)
        self._applied_chat_bg = self._config.appearance.chat_bg_color
        self._applied_highlight_color = self._config.appearance.muc_highlight_color
        self._applied_colored_nicks = bool(self._config.appearance.colored_muc_nicks)
        self._applied_roster_colors = (
            self._config.appearance.roster_bg_color,
            self._config.appearance.roster_group_bg_color)
        self._media_viewers: dict = {}
        self._media_prune_timer = QtCore.QTimer(self)
        self._media_prune_timer.setInterval(30 * 60 * 1000)
        self._media_prune_timer.timeout.connect(self._prune_media_cache)
        self._media_prune_timer.start()

        # ── Map windows (geo: links) ──────────────────────────────
        self._geo_windows: dict = {}
        #: Open whiteboard dialogs, keyed by the conversation JID.
        self._whiteboards: dict = {}
        #: Open (non-modal) ad-hoc command dialogs, kept referenced.
        self._adhoc_dialogs: list = []
        # ── MDS throttle ─────────────────────────────────────────
        self._mds_pending_sid = ""
        self._mds_pending_jid = ""
        self._mds_throttle_sec = 3
        self._mds_throttle_ms = 3000
        self._mds_throttle_timer = QtCore.QTimer(self)
        self._mds_throttle_timer.setSingleShot(True)
        self._mds_throttle_timer.timeout.connect(self._flush_mds_pending)
        #: Optional spell checking: one shared service for every chat input.
        self._spellcheck_request = 0
        self._spellcheck_service = None
        self._spellcheck_tags: list[str] = []
        self._spellcheck_loader = spellcheck_mod.SpellCheckLoader(self)
        self._spellcheck_loader.ready.connect(self._on_spellcheck_ready)
        #: MDS+MAM unread reconstruction: in-flight and already-resolved points.
        self._mds_reconciling: set[str] = set()
        self._mds_reconciled: set[tuple[str, str]] = set()
        # One forced rebuild per (conversation, displayed id) per session.
        # Without this a login MDS burst repeatedly fetches the same archive
        # block (support: the same 75 messages five times).
        self._mds_force_done: set[tuple[str, str]] = set()

        # Shared by the XEP-0490 clamp and the ordinary MDS/MAM reconcile.
        # Keeping both paths behind the same small pool prevents a startup
        # catch-up from launching one MAM query per historical chat at once.
        self._mds_semaphore = asyncio.Semaphore(_MDS_CONCURRENCY)
        #: Last forward history-gap sync per chat (no shared MDS point).
        self._history_gap_checked: dict[str, float] = {}

        self._tile_cache = None
        self._tile_prune_timer = None

        # ── Chat window (standalone or embedded beside the roster) ──
        self._unified = (getattr(self._config.appearance, "interface_mode",
                                 "separate") == "unified")
        self._chat_window = ChatWindow(self._theme_factory,
                                       self._muc_theme_factory,
                                       icons=self._icons,
                                       embedded=self._unified)
        participant_font = (
            self._config.appearance.participant_font or "",
            int(self._config.appearance.participant_font_size or 0))
        if participant_font != ("", 0):
            self._chat_window.set_participant_font(*participant_font)
            self._applied_participant_font = participant_font
        self._chat_window.set_colored_muc_nicks(
            bool(self._config.appearance.colored_muc_nicks))
        self._apply_conference_options()
        self._chat_window.set_muc_participant_width(
            int(getattr(self._config.appearance, "muc_participant_width", 0)
                or 0))
        self._chat_window.participant_width_changed.connect(
            self._on_muc_participant_width)
        self._chat_window.set_tab_title_length(
            self._config.chat.tab_title_length)
        self._chat_window.set_chat_options(self._chat_options())
        self._chat_window.message_to_send.connect(self._on_message_send)
        self._chat_window.quick_response_to_send.connect(
            self._on_quick_response_send)
        self._chat_window.quick_action_to_send.connect(
            self._on_quick_action_send)
        self._chat_window.groupchat_message_to_send.connect(self._on_groupchat_send)
        self._chat_window.message_reply_to_send.connect(self._on_message_reply_send)
        self._chat_window.groupchat_message_reply_to_send.connect(
            self._on_groupchat_reply_send)
        self._chat_window.message_edit_to_send.connect(self._on_message_edit_send)
        self._chat_window.groupchat_message_edit_to_send.connect(
            self._on_groupchat_edit_send)
        self._chat_window.message_retract_requested.connect(
            self._on_message_retract_send)
        self._chat_window.message_moderate_requested.connect(
            self._on_message_moderate_send)
        self._chat_window.reaction_requested.connect(
            self._on_reaction_requested)
        self._chat_window.unreaction_requested.connect(
            self._on_unreaction_requested)
        self._chat_window.reactions_list_requested.connect(
            self._on_reactions_list_requested)
        self._chat_window.reaction_like_requested.connect(
            self._on_reaction_like_requested)
        self._chat_window.emoji_picker_requested.connect(
            self._on_emoji_picker_requested)
        self._chat_window.vcard_requested.connect(self._on_chat_vcard)
        self._chat_window.files_upload_requested.connect(
            lambda jid, paths, method: self._on_chat_files_upload(
                jid, paths, method, self._chat_window))
        self._chat_window.call_requested.connect(self._on_call_requested)
        self._chat_window.muji_call_requested.connect(self._on_muji_call_requested)
        self._chat_window.attention_ping_requested.connect(
            self._on_attention_ping_requested)
        self._chat_window.omemo_mode_requested.connect(
            self._on_omemo_mode_requested)
        self._chat_window.omemo_devices_requested.connect(
            self._open_omemo_popup)
        self._chat_window.muc_config_requested.connect(
            self._on_muc_config_requested)
        self._chat_window.input_height_changed.connect(
            self._on_input_height_changed)
        self._chat_window.input_font_zoom_requested.connect(
            self._on_input_font_zoom)
        self._chat_window.participant_font_zoom_requested.connect(
            self._on_participant_font_zoom)
        self._chat_window.subject_font_zoom_requested.connect(
            self._on_subject_font_zoom)
        self._chat_window.text_scale_changed.connect(
            self._on_text_scale_changed)
        self._chat_window.window_closed.connect(self._on_chat_window_closed)
        self._chat_window.window_title_changed.connect(self.setWindowTitle)
        self._chat_window.media_view_requested.connect(
            lambda u, k, fs: self._on_media_view_requested(
                u, k, fs, restore_chat_focus=True))
        self._chat_window.media_gallery_requested.connect(
            lambda items, idx: self._on_media_gallery_requested(
                items, idx, restore_chat_focus=True))
        self._chat_window.image_load_requested.connect(
            self._on_image_load_requested)
        self._chat_window.media_save_requested.connect(
            self._on_media_save_requested)
        self._chat_window.media_copy_requested.connect(
            self._on_media_copy_requested)
        self._chat_window.share_requested.connect(self._on_share_requested)
        self._chat_window.note_requested.connect(self._on_note_requested)
        self._chat_window.anchor_settled.connect(self._on_anchor_settled)
        self._chat_window.viewport_settled.connect(self._on_viewport_settled)
        self._chat_window.bookmark_jid_requested.connect(
            self._on_bookmark_jid_requested)
        self._chat_window.add_contact_jid_requested.connect(
            lambda jid: self._on_add_contact(jid=jid))
        self._chat_window.voice_requested.connect(self._on_voice_requested)
        self._chat_window.geo_view_requested.connect(
            self._on_geo_view_requested)
        self._chat_window.whiteboard_requested.connect(
            self._on_whiteboard_requested)
        self._chat_window.geo_message_corrected.connect(
            self._on_geo_message_corrected)
        self._chat_window.xmpp_link_clicked.connect(self._on_xmpp_uri)
        self._chat_window.attention_requested.connect(self._on_chat_attention)
        if not self._unified:
            self._chat_window.restore_geometry(self._config.chat_window)
        self._chat_window.tab_focused.connect(self._on_tab_focused)
        self._chat_window.bottom_reached.connect(self._on_chat_reached_bottom)
        self._chat_window.last_seen.connect(self._on_chat_last_seen)
        self._chat_window.reaction_seen.connect(self._on_reaction_seen)
        self._chat_window.tab_closed.connect(self._on_chat_closed)
        self._chat_window.muc_leave_requested.connect(self._on_muc_leave)
        self._chat_window.set_muc_leave_confirm(self._confirm_muc_leave)
        self._chat_window.clear_history_requested.connect(self._on_clear_history)
        self._chat_window.history_requested.connect(self._on_history_contact)
        self._chat_window.server_history_requested.connect(self._on_server_history)
        self._chat_window.bookmark_toggled.connect(self._toggle_bookmark)
        self._chat_window.set_subject_requested.connect(self._on_set_subject)
        self._chat_window.nick_change_requested.connect(self._on_nick_change)
        self._chat_window.participant_clicked.connect(
            self._on_muc_participant_clicked)
        self._chat_window.participant_context_requested.connect(
            self._on_muc_participant_context)
        if not self._unified:
            self._chat_window.hide()

        # ── Tray ─────────────────────────────────────────────────
        self._tray = TrayIcon(self, icons=self._icons)
        self._tray.show_requested.connect(self._toggle_visibility)
        self._tray.quit_requested.connect(self._quit)
        self._tray.settings_requested.connect(self._on_preferences)
        self._tray.status_requested.connect(self._on_tray_status)
        self._tray.cycle_unread_requested.connect(self._on_tray_cycle_unread)
        self._tray.set_popups_mode(self._config.notifications.popups)
        self._set_tray_status_icon(self._config.last_status)
        self._tray.show()

        # ── OSD notifications ─────────────────────────────────────
        self._osd = OsdManager(self._config, self._icons)
        self._osd_status_seen: set[str] = set()
        # Contacts whose current typing episode already showed an OSD.
        self._typing_osd_seen: set[str] = set()

        # ── Sound notifications ───────────────────────────────────
        self._sounds = SoundPlayer()
        self._sounds.set_theme(
            getattr(self._config.notifications, "sound_theme", "default"))
        # Contacts whose first presence after login already happened, so the
        # initial sync does not fire a burst of online/offline sounds.
        self._presence_sound_seen: set[str] = set()
        # Monotonic time until which presence OSDs are suppressed (login sync).
        self._presence_osd_grace_until = 0.0

        # ── Roster UI + menu ──────────────────────────────────────
        self._build_roster_ui()

        self._chat_window.typing_changed.connect(self._on_typing_local)
        self._chat_window.activity_changed.connect(self._on_chat_activity)

        # Keep the «important messages» sticky OSD in step with the counters.
        self.unread_changed.connect(self._update_priority_sticky)

        # System sleep notifications (logind, with a UPower fallback).
        if self._suspend_monitor is None:
            from stanza_im.ui.suspend_monitor import SuspendMonitor
            self._suspend_monitor = SuspendMonitor(self)
            self._suspend_monitor.suspending.connect(self._on_system_suspend)
            self._suspend_monitor.resumed.connect(self._on_system_resume)

        # Apply the saved settings once, so everything (fonts including the
        # input font, colors, themes, interface mode) matches the config from
        # the first frame instead of only after the Preferences are used.
        self._on_settings_applied()
        # Activate the plugins enabled in the config (their tabs are added to
        # the roster tab bar built above).
        self._apply_plugins()

        # ── Auto-connect (if configured) delayed until loop runs ──
        QtCore.QTimer.singleShot(100, self.try_auto_connect)
        # Give auto-connect a chance to start before offering an invitation
        # on the login page (the session/error handlers flush the queue).
        QtCore.QTimer.singleShot(200, self._process_pending_uris)

    # ── UI construction ───────────────────────────────────────────

    def _build_login_ui(self):
        """Phase-1 UI: window shell, status bar, login and splash pages.

        Built immediately so the login window can be shown before the heavy
        widgets (``build_deferred``).
        """
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        main_layout = QtWidgets.QVBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)

        # Status bar (problem states only) + a "Reconnect" button shown offline.


        self._stack = QtWidgets.QStackedWidget()
        main_layout.addWidget(self._stack)

        # Page 0: Login
        self._login = LoginWidget(self._config)
        self._login.login_requested.connect(self._on_login)
        self._login.register_requested.connect(self._on_create_account)
        self._login.invite_requested.connect(self._on_invite_requested)
        self._login.profile_applied.connect(self._on_login_profile_applied)
        self._login.profiles_requested.connect(self._on_profiles)
        self._stack.addWidget(self._login)

        # Page 1: Splash / connecting
        splash = QtWidgets.QWidget()
        splash_layout = QtWidgets.QVBoxLayout(splash)
        splash_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self._splash_label = QtWidgets.QLabel("")
        self._splash_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        splash_layout.addWidget(self._splash_label)
        self._splash_progress = QtWidgets.QProgressBar()
        self._splash_progress.setRange(0, 100)  # determinate (login stages)
        self._splash_progress.setValue(0)
        splash_layout.addWidget(self._splash_progress)
        self._splash_cancel = QtWidgets.QPushButton("Cancel")
        self._splash_cancel.clicked.connect(self._on_connect_cancel)
        splash_layout.addWidget(self._splash_cancel, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)
        self._stack.addWidget(splash)

        # Start on login page
        self._stack.setCurrentIndex(_PAGE_LOGIN)

    def _build_roster_ui(self):
        """Phase-2 UI: the menu bar and the roster page (stack index 2)."""
        self._build_menu()

        # Page 2: Roster
        roster_content = QtWidgets.QWidget()
        roster_layout = QtWidgets.QVBoxLayout(roster_content)
        roster_layout.setContentsMargins(0, 0, 0, 0)

        # Search bar
        search_bar = QtWidgets.QHBoxLayout()
        self._search_input = QtWidgets.QLineEdit()
        self._search_input.setPlaceholderText(tr("roster_search_placeholder"))
        self._search_input.setClearButtonEnabled(True)
        self._search_input.textChanged.connect(self._on_search)
        search_bar.addWidget(self._search_input)
        roster_layout.addLayout(search_bar)

        # Roster widget
        self._roster = RosterWidget()
        self._roster.set_trailing_groups({
            tr("roster_group_conferences"),
            tr("roster_group_server"),
            tr("roster_group_personal_messages"),
            tr("roster_group_not_in_list")})
        self._roster.set_leading_groups({tr("roster_group_self")})
        self._roster.set_collapsed_groups(
            getattr(self._config.appearance,
                    "roster_collapsed_groups", []) or [])
        self._roster.group_toggled.connect(
            self._on_roster_group_toggled)
        self._apply_roster_font()
        self._roster.set_tooltip_provider(self._roster_tooltip)
        self._roster.roster_font_zoom_requested.connect(
            self._on_roster_font_zoom)
        self._roster.set_show_offline(self._show_offline_action.isChecked())
        self._roster.set_sort_by_status(
            self._sort_by_status_action.isChecked())
        self._roster.set_sort_by_unread(
            self._sort_by_unread_action.isChecked())
        self._roster.set_show_groups(self._show_groups_action.isChecked())
        self._roster.set_show_offline_groups(
            self._show_offline_groups_action.isChecked())
        self._roster.contact_double_clicked.connect(self._on_contact_open)
        self._roster.contact_context_menu.connect(self._on_contact_context)
        self._roster.group_context_menu.connect(self._on_group_context)
        self._roster.contact_dropped_on_group.connect(
            self._on_contact_dropped_on_group)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._roster)
        self._roster_viewport = scroll.viewport()
        self._roster_viewport.setAutoFillBackground(True)
        self._apply_roster_colors()
        roster_layout.addWidget(scroll, stretch=1)

        # Status bar at bottom
        status_bar = QtWidgets.QHBoxLayout()
        self._status_combo = QtWidgets.QComboBox()
        for key in ("online", "chat", "away", "xa", "dnd", "offline"):
            icon = QtGui.QIcon(self._icons.get_status_icon(key))
            self._status_combo.addItem(icon, tr(f"status_{key}"), key)
        self._status_combo.currentIndexChanged.connect(self._on_status_change)
        status_bar.addWidget(self._status_combo, stretch=1)

        # Mood/activity picker (icon-only) + status-message editor (icon-only).
        self._pep_btn = QtWidgets.QToolButton()
        self._pep_btn.setAutoRaise(True)
        self._pep_btn.setIcon(self._pep_button_icon())
        self._pep_btn.setPopupMode(
            QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        self._pep_btn.setMenu(self._build_pep_menu())
        self._pep_btn.setToolTip(tr("pep_button_tooltip"))
        status_bar.addWidget(self._pep_btn)

        self._status_msg_btn = QtWidgets.QToolButton()
        self._status_msg_btn.setAutoRaise(True)
        self._status_msg_btn.setIcon(self._menu_icon("edit.png"))
        self._status_msg_btn.setToolTip(tr("status_message_title"))
        self._status_msg_btn.clicked.connect(self._on_edit_status_message)
        status_bar.addWidget(self._status_msg_btn)

        # Connection state (progress + reconnect) sits ABOVE the status combo,
        # so the combo's area never jumps while reconnecting.  The reconnect
        # button doubles as the countdown label (compact at narrow widths).
        conn_row = QtWidgets.QHBoxLayout()
        conn_row.setContentsMargins(0, 0, 0, 0)
        self._conn_progress = _ClickableProgressBar()
        self._conn_progress.setRange(0, 100)
        self._conn_progress.setTextVisible(False)
        self._conn_progress.setFixedHeight(6)
        self._conn_progress.setVisible(False)
        self._conn_progress.clicked.connect(self._toggle_conn_panel)
        conn_row.addWidget(self._conn_progress, 1)
        self._reconnect_btn = QtWidgets.QPushButton(tr("reconnect_now"))
        self._reconnect_btn.setFlat(True)
        self._reconnect_btn.setVisible(False)
        self._reconnect_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self._reconnect_btn.clicked.connect(self._on_reconnect_clicked)
        conn_row.addWidget(self._reconnect_btn)
        self._reconnect_timer = QtCore.QTimer(self)
        self._reconnect_timer.setInterval(1000)
        self._reconnect_timer.timeout.connect(self._tick_reconnect)
        self._reconnect_remaining = 0
        self._conn_stage_text = ""
        self._conn_panel_shown = False
        roster_layout.addLayout(conn_row)

        # A wide, click-to-open panel with the current connection state (the
        # progress bar itself is only a thin strip).
        self._conn_panel = QtWidgets.QLabel()
        self._conn_panel.setWordWrap(True)
        self._conn_panel.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
        self._conn_panel.setContentsMargins(6, 4, 6, 4)
        self._conn_panel.setTextInteractionFlags(
            QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self._conn_panel.setVisible(False)
        roster_layout.addWidget(self._conn_panel)

        roster_layout.addLayout(status_bar)

        roster_page = self._build_roster_tabs(roster_content)
        self._add_roster_page(roster_page)

    # ── Interface mode (separate / unified chat layout) ───────────

    def _build_roster_tabs(self, roster_content: QtWidgets.QWidget) -> QtWidgets.QWidget:
        """Wrap the roster content in an icon-only tab bar (roster/bookmarks/
        events) and return the host widget placed in the stack/splitter."""
        host = QtWidgets.QWidget()
        host_layout = QtWidgets.QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        # Match the gap the roster content uses between its search box and the
        # list, so "tabs → search" and "search → list" look alike.
        host_layout.setSpacing(6)

        self._roster_tabs = QtWidgets.QTabBar()
        self._roster_tabs.setExpanding(False)
        self._roster_tabs.setDrawBase(False)
        # Ordered tab keys; plugin tabs are appended after the built-ins.  Kept
        # as a list so ``_tab_index`` stays valid when tabs are added/removed
        # live (plugin manager "Ok").
        self._roster_tab_keys: list[str] = []
        self._roster_tab_pages: dict[str, QtWidgets.QWidget] = {}
        self._roster_tabs.currentChanged.connect(self._on_roster_tab_changed)
        host_layout.addWidget(self._roster_tabs)

        self._roster_stack = QtWidgets.QStackedWidget()
        host_layout.addWidget(self._roster_stack, stretch=1)

        builtins = {
            "roster": (self._tab_icon("system-users.png"),
                       tr("roster_tab_roster"), lambda: roster_content),
            "bookmarks": (self._tab_icon("bookmarks.svg"),
                          tr("roster_tab_bookmarks"),
                          self._build_bookmarks_tab),
            "events": (self._tab_icon("event.svg"),
                       tr("roster_tab_events"), self._build_events_tab),
            "transports": (self._tab_icon("transports.png"),
                           tr("roster_tab_transports"),
                           self._build_transports_tab),
        }
        for key, (icon, tip, factory) in builtins.items():
            self._add_roster_tab(key, icon, tip, factory())

        self._roster_tabs.setCurrentIndex(0)
        self._roster_stack.setCurrentIndex(0)

        # Ctrl+PgUp/PgDn cycles the roster tabs, but only while the main window
        # is active and the layout is "separate" (in "unified" the chat owns the
        # shortcut for its own tabs).
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+PgUp"), self,
                        activated=lambda: self._cycle_roster_tab(-1))
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+PgDown"), self,
                        activated=lambda: self._cycle_roster_tab(1))
        return host

    def _add_roster_tab(self, key: str, icon: QtGui.QIcon, tooltip: str,
                        page: QtWidgets.QWidget) -> None:
        """Append a roster tab (used for built-ins and live plugin tabs)."""
        if key in self._roster_tab_keys:
            return
        index = self._roster_tabs.addTab(icon, "")
        self._roster_tabs.setTabToolTip(index, tooltip)
        self._roster_stack.addWidget(page)
        self._roster_tab_keys.append(key)
        self._roster_tab_pages[key] = page

    def _remove_roster_tab(self, key: str) -> None:
        """Remove a roster tab and its page (plugin deactivation)."""
        if key not in self._roster_tab_keys:
            return
        index = self._roster_tab_keys.index(key)
        if self._roster_tabs.currentIndex() == index:
            self._roster_tabs.setCurrentIndex(0)
        page = self._roster_tab_pages.pop(key, None)
        self._roster_tab_keys.pop(index)
        self._roster_tabs.removeTab(index)
        if page is not None:
            self._roster_stack.removeWidget(page)
            page.setParent(None)
            page.deleteLater()

    def _cycle_roster_tab(self, step: int) -> None:
        if getattr(self, "_unified", False) or not self.isActiveWindow():
            return
        count = self._roster_tabs.count()
        if count > 1:
            self._roster_tabs.setCurrentIndex(
                (self._roster_tabs.currentIndex() + step) % count)

    def _tab_icon(self, filename: str) -> QtGui.QIcon:
        """Icon for a roster tab (scalable/sized dirs through find_icon)."""
        icon = self._menu_icon(filename)
        if icon.isNull() and self._icons is not None:
            name = filename.rsplit(".", 1)[0]
            pixmap = self._icons.get_category_icon(name, 16)
            if not pixmap.isNull():
                icon = QtGui.QIcon(pixmap)
        return icon

    def _build_bookmarks_tab(self) -> QtWidgets.QWidget:
        """Conference bookmarks as a searchable list (join / autojoin / remove)."""
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)

        self._bookmarks_search = QtWidgets.QLineEdit()
        self._bookmarks_search.setPlaceholderText(
            tr("bookmarks_search_placeholder"))
        self._bookmarks_search.setClearButtonEnabled(True)
        self._bookmarks_search.textChanged.connect(self._filter_bookmarks)
        layout.addWidget(self._bookmarks_search)

        self._bookmarks_list = _ZoomListWidget()
        self._bookmarks_list.itemDoubleClicked.connect(self._on_bookmark_activated)
        self._bookmarks_list.font_zoom_requested.connect(self._on_roster_font_zoom)
        self._bookmarks_list.setContextMenuPolicy(
            QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self._bookmarks_list.customContextMenuRequested.connect(
            self._on_bookmark_context_menu)
        self._bookmarks_list.itemSelectionChanged.connect(
            self._update_bookmark_actions)
        layout.addWidget(self._bookmarks_list, stretch=1)

        # The toolbar matches the roster status bar: same height (the status
        # combo) and the four buttons stretch across the full width.
        bar_height = max(24, self._status_combo.sizeHint().height())
        bar = QtWidgets.QWidget()
        bar.setFixedHeight(bar_height)
        actions = QtWidgets.QHBoxLayout(bar)
        actions.setContentsMargins(0, 0, 0, 0)
        self._bookmark_join_btn = self._bookmark_button(
            "ok.png", tr("bookmark_join"), self._on_bookmark_join_clicked,
            bar_height)
        self._bookmark_new_btn = self._bookmark_button(
            "about.png", tr("bookmark_new"), self._on_bookmark_new, bar_height)
        self._bookmark_edit_btn = self._bookmark_button(
            "edit.png", tr("bookmark_edit"), self._on_bookmark_edit_clicked,
            bar_height)
        self._bookmark_del_btn = self._bookmark_button(
            "process-stop.png", tr("bookmark_remove"),
            self._on_bookmark_remove_clicked, bar_height)
        for button in (self._bookmark_join_btn, self._bookmark_new_btn,
                       self._bookmark_edit_btn, self._bookmark_del_btn):
            actions.addWidget(button, stretch=1)
        layout.addWidget(bar)
        self._update_bookmark_actions()
        return page

    @staticmethod
    def _bookmark_button(icon_name: str, tooltip: str, slot,
                         bar_height: int) -> QtWidgets.QToolButton:
        """A wide (2:1) icon-only button for the bookmarks toolbar."""
        button = QtWidgets.QToolButton()
        button.setIcon(QtGui.QIcon(find_icon(icon_name)))
        button.setIconSize(QtCore.QSize(16, 16))
        button.setToolButtonStyle(
            QtCore.Qt.ToolButtonStyle.ToolButtonIconOnly)
        button.setAutoRaise(True)
        button.setToolTip(tooltip)
        button.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding,
                             QtWidgets.QSizePolicy.Policy.Fixed)
        button.setFixedHeight(bar_height)
        button.setMinimumWidth(32)
        button.clicked.connect(slot)
        return button

    def _update_bookmark_actions(self) -> None:
        has_selection = self._selected_bookmark() is not None
        for name in ("_bookmark_join_btn", "_bookmark_edit_btn",
                     "_bookmark_del_btn"):
            button = getattr(self, name, None)
            if button is not None:
                button.setEnabled(has_selection)

    def _selected_bookmark(self) -> dict | None:
        items = self._bookmarks_list.selectedItems()
        if not items:
            return None
        return items[0].data(QtCore.Qt.ItemDataRole.UserRole) or None

    def _on_bookmark_join_clicked(self) -> None:
        bookmark = self._selected_bookmark()
        if bookmark:
            self._join_bookmark(bookmark)

    def _on_bookmark_edit_clicked(self) -> None:
        bookmark = self._selected_bookmark()
        if bookmark:
            self._edit_bookmark(bookmark)

    def _on_bookmark_remove_clicked(self) -> None:
        bookmark = self._selected_bookmark()
        if bookmark:
            self._remove_bookmark_confirmed(bookmark)

    def _build_events_tab(self) -> QtWidgets.QWidget:
        """System events (scaffold): search box and an empty list."""
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)

        self._events_search = QtWidgets.QLineEdit()
        self._events_search.setPlaceholderText(tr("events_search_placeholder"))
        self._events_search.setClearButtonEnabled(True)
        layout.addWidget(self._events_search)

        self._events_list = _ZoomListWidget()
        self._events_list.setSelectionMode(
            QtWidgets.QAbstractItemView.SelectionMode.NoSelection)
        self._events_list.setWordWrap(True)
        # A separator line under every plain event row (custom request rows draw
        # their own via _event_separator) so adjacent events are distinguishable.
        self._events_list.setStyleSheet(
            "QListWidget::item { border-bottom: 1px solid palette(mid);"
            " padding: 3px; }")
        self._events_list.font_zoom_requested.connect(self._on_roster_font_zoom)
        layout.addWidget(self._events_list, stretch=1)

        # Scaffold for the tab-icon blink on new system events.
        self._event_unread = 0
        self._event_blink_active = False
        self._event_blink_elapsed = 0.0
        self._event_blink_period_ms = 1000
        self._event_blink_interval_ms = 40
        self._event_blink_pixmap = QtGui.QPixmap()
        self._event_blink_timer = QtCore.QTimer(self)
        self._event_blink_timer.timeout.connect(self._event_blink_step)
        self._push_system_event("", "")  # render the empty-state row
        return page

    # ── Transports (gateways) ─────────────────────────────────────

    @staticmethod
    def _transport_button(icon_name: str, tooltip: str, slot,
                          bar_height: int) -> QtWidgets.QToolButton:
        """A wide (2:1) icon-only button for the transports toolbar."""
        button = QtWidgets.QToolButton()
        button.setIcon(QtGui.QIcon(find_icon(icon_name)))
        button.setIconSize(QtCore.QSize(16, 16))
        button.setToolButtonStyle(
            QtCore.Qt.ToolButtonStyle.ToolButtonIconOnly)
        button.setAutoRaise(True)
        button.setToolTip(tooltip)
        button.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding,
                             QtWidgets.QSizePolicy.Policy.Fixed)
        button.setFixedHeight(bar_height)
        button.setMinimumWidth(32)
        button.clicked.connect(slot)
        return button

    def _build_transports_tab(self) -> QtWidgets.QWidget:
        """The «Транспорты» tab: a roster-style transport list + toolbar."""
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self._transport_roster = RosterWidget()
        self._transport_roster.set_style(self._roster_style)
        self._transport_roster.set_show_groups(False)
        self._transport_roster.set_tooltip_provider(self._roster_tooltip)
        self._transport_roster.contact_clicked.connect(self._on_transport_clicked)
        self._transport_roster.selection_changed.connect(
            self._on_transport_clicked)
        self._transport_roster.contact_double_clicked.connect(
            self._on_contact_open)
        self._transport_roster.contact_context_menu.connect(
            self._on_transport_context)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setWidget(self._transport_roster)
        self._transport_viewport = scroll.viewport()
        self._transport_viewport.setAutoFillBackground(True)
        layout.addWidget(scroll, 1)

        # The toolbar matches the bookmarks tab: a fixed-height bar with wide
        # (2:1) icon-only buttons stretching across the full width.
        bar_height = max(24, self._status_combo.sizeHint().height())
        bar = QtWidgets.QWidget()
        bar.setFixedHeight(bar_height)
        actions = QtWidgets.QHBoxLayout(bar)
        actions.setContentsMargins(0, 0, 0, 0)
        self._transport_connect_btn = self._transport_button(
            "disconnected.svg", tr("transport_connect"),
            self._on_transport_toggle, bar_height)
        self._transport_command_btn = self._transport_button(
            "exec.png", tr("transport_commands"),
            self._on_transport_command, bar_height)
        self._transport_remove_btn = self._transport_button(
            "process-stop.png", tr("transport_remove"),
            self._on_transport_remove, bar_height)
        for button in (self._transport_connect_btn,
                       self._transport_command_btn,
                       self._transport_remove_btn):
            actions.addWidget(button, stretch=1)
        layout.addWidget(bar)

        self._apply_roster_font()
        self._apply_roster_colors()
        self._rebuild_transports()
        self._update_transport_actions()
        return page

    def _classify_transports(self) -> None:
        """Classify only explicitly added server JIDs still awaiting a probe.

        Ordinary roster JIDs are never auto-classified: an incoming message or
        a roster refresh must not move an unknown server into Transports.
        """
        if self._client is None:
            return
        for bare in list(getattr(self, "_server_pending", set())):
            if bare not in getattr(self, "_server_jids", set()):
                continue
            self._start_task(self._probe_explicit_server(bare))

    def _save_transports(self) -> None:
        """Persist the classified transport JIDs for the next login."""
        from stanza_im.core import transports
        try:
            transports.save(self._transport_jids)
        except Exception:  # noqa: BLE001 - best effort
            pass

    def _prune_transports(self, roster_jids: set[str]) -> None:
        """Drop persisted transports no longer present in the roster.

        Called after a **full** roster so a transport removed on the server
        stops being filtered (and no longer appears in the Transports tab).
        """
        stale = self._transport_jids - {str(j) for j in roster_jids}
        if not stale:
            return
        self._transport_jids -= stale
        self._save_transports()
        self._rebuild_transports()

    def _rebuild_transports(self) -> None:
        roster = getattr(self, "_transport_roster", None)
        if roster is None:
            return
        roster.clear()
        if self._client is not None:
            transports = (set(self._transport_jids)
                          | set(getattr(self, "_session_transports", set())))
            for jid in sorted(transports, key=str.casefold):
                contact = self._client.get_contact(jid)
                show = getattr(contact, "show", "offline") or "offline"
                roster.add_user(UserItem(
                    jid=jid,
                    name=self._transport_name(jid),
                    group=tr("roster_group_transports"),
                    status=show,
                    status_message=getattr(contact, "status", ""),
                    icon_key=show_to_icon_key(show),
                    avatar_path=getattr(contact, "avatar_path", None),
                    client_icon=self._client.client_icon(jid),
                    blocked=jid in self._blocked_jids,
                ))
        roster.sort_and_update()
        self._update_transport_actions()

    def _on_transport_clicked(self, jid: str) -> None:
        self._update_transport_actions()

    def _selected_transport(self) -> str:
        roster = getattr(self, "_transport_roster", None)
        return str(getattr(roster, "_selected_jid", "") or "") if roster else ""

    def _transport_online(self, jid: str) -> bool:
        if self._client is None or not jid:
            return False
        show = getattr(self._client.get_contact(jid), "show", "") or ""
        return show not in ("", "offline")

    def _update_transport_actions(self) -> None:
        jid = self._selected_transport()
        online = self._transport_online(jid)
        for button in (getattr(self, "_transport_connect_btn", None),
                       getattr(self, "_transport_command_btn", None),
                       getattr(self, "_transport_remove_btn", None)):
            if button is not None:
                button.setEnabled(bool(jid))
        button = getattr(self, "_transport_connect_btn", None)
        if button is not None:
            # The icon shows the **current** state (whole chain = connected,
            # broken middle link = offline); the tooltip names the action.
            button.setToolTip(tr("transport_disconnect") if online
                              else tr("transport_connect"))
            button.setIcon(QtGui.QIcon(find_icon(
                "connected.svg" if online else "disconnected.svg")))

    def _toggle_transport(self, jid: str) -> None:
        """Send a directed presence to (dis)connect *jid*."""
        if not jid or self._client is None:
            return
        if self._transport_online(jid):
            self._client.send_directed_presence(
                jid, "unavailable", tr("transport_disconnected"))
        else:
            self._client.send_directed_presence(jid)

    def _on_transport_toggle(self) -> None:
        self._toggle_transport(self._selected_transport())

    def _on_transport_command(self) -> None:
        jid = self._selected_transport()
        if jid:
            self._open_adhoc(jid)

    def _on_transport_remove(self) -> None:
        jid = self._selected_transport()
        if jid:
            self._remove_transport_confirmed(jid)

    def _remove_transport_confirmed(self, jid: str) -> None:
        answer = QtWidgets.QMessageBox.question(
            self, tr("transport_remove"),
            tr("transport_remove_confirm", jid=jid))
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        if jid in getattr(self, "_session_transports", set()):
            # A session-only transport is not a roster item: dropping its row
            # must not send a roster removal for a JID the server never had.
            self._session_transports.discard(jid)
            self._rebuild_transports()
            return
        if self._client is not None:
            self._start_task(self._client.remove_contact(jid))
        self._transport_jids.discard(jid)
        self._transport_probed.discard(jid)
        self._save_transports()
        self._rebuild_transports()

    def _on_transport_context(self, jid: str, pos):
        menu = QtWidgets.QMenu(self)

        def defer(callback):
            menu.close()
            QtCore.QTimer.singleShot(0, callback)

        online = self._transport_online(jid)
        if jid in getattr(self, "_session_transports", set()):
            menu.addAction(
                self._menu_icon("add-user.png"), tr("ctx_add_to_roster"),
                lambda checked=False: defer(
                    lambda: self._add_session_transport(jid)))
            menu.addSeparator()
        menu.addAction(
            QtGui.QIcon(find_icon(
                "connected.svg" if online else "disconnected.svg")),
            tr("transport_disconnect") if online else tr("transport_connect"),
            lambda checked=False: defer(lambda: self._toggle_transport(jid)))
        menu.addAction(self._menu_icon("v-card-48.svg"), tr("ctx_view_profile"),
                       lambda checked=False: defer(
                           lambda: self._show_profile(jid)))
        menu.addAction(self._menu_icon("message.png"), tr("ctx_open_chat"),
                       lambda: self._on_contact_open(jid))
        menu.addAction(self._menu_icon("history.png"), tr("ctx_show_history"),
                       lambda checked=False: defer(
                           lambda: self._on_history_contact(jid)))
        menu.addSeparator()
        menu.addAction(self._menu_icon("edit.png"), tr("ctx_rename"),
                       lambda checked=False: defer(
                           lambda: self._rename_contact(jid)))
        if self._client:
            self._build_subscription_menu(menu, jid)
            self._build_adhoc_menu(menu, jid)
        menu.addAction(
            self._menu_icon("add-user.png"), tr("transport_add_contact"),
            lambda checked=False: defer(
                lambda: self._on_add_contact_via_transport(jid)))
        menu.addSeparator()
        menu.addAction(self._menu_icon("process-stop.png"),
                       tr("transport_remove"),
                       lambda checked=False: defer(
                           lambda: self._remove_transport_confirmed(jid)))
        menu.exec(pos)

    def _on_add_contact_via_transport(self, jid: str) -> None:
        name = self._roster_name(jid) or jid
        self._on_add_contact(gateways=[(name, jid)], preselect=jid)

    def _transport_gateways(self) -> list:
        """The added transports as ``(name, jid)`` for the add-contact dialog."""
        transports = (set(self._transport_jids)
                      | set(getattr(self, "_session_transports", set())))
        return [(self._transport_name(jid), jid)
                for jid in sorted(transports, key=str.casefold)]

    def _clear_events_placeholder(self) -> None:
        # Only the *placeholder* row may be cleared: a real event is also a
        # single plain (widget-less) item, so it must be told apart by its
        # marker, not by "no item widget".
        for i in range(self._events_list.count() - 1, -1, -1):
            item = self._events_list.item(i)
            if (item is not None
                    and item.data(QtCore.Qt.ItemDataRole.UserRole)
                    == "__placeholder__"):
                self._events_list.takeItem(i)

    def _ensure_events_placeholder(self) -> None:
        if self._events_list.count() == 0:
            item = QtWidgets.QListWidgetItem(tr("events_empty"))
            item.setData(QtCore.Qt.ItemDataRole.UserRole, "__placeholder__")
            self._events_list.addItem(item)

    def _insert_event_item(self, item: QtWidgets.QListWidgetItem):
        """Put a new event at the top (newest first), dropping placeholder."""
        self._clear_events_placeholder()
        self._events_list.insertItem(0, item)
        return item

    def _push_system_event(self, title: str, detail: str = "") -> None:
        """Prepend an informational system event and blink the tab icon."""
        if not title:
            self._ensure_events_placeholder()
            return
        self._insert_event_item(QtWidgets.QListWidgetItem(
            "%s  %s" % (time.strftime("%H:%M"), title)))
        self._bump_event_unread()

    def _on_subscription_request(self, jid: str, nick: str = "",
                                 name: str = "", groups=None) -> None:
        """A contact/transport asks for presence authorization (XEP-0045).

        Surfaced in the Events tab with Approve/Reject buttons.
        """
        item = self._insert_event_item(QtWidgets.QListWidgetItem())
        widget = _SubscriptionRequestRow(
            jid, nick=nick, name=name, groups=groups, parent=self._events_list)
        widget.approved.connect(self._on_subscription_approved)
        widget.rejected.connect(self._on_subscription_rejected)
        item.setSizeHint(widget.sizeHint())
        self._events_list.setItemWidget(item, widget)
        self._bump_event_unread()

    def _on_muc_voice_request(self, room: str, jid: str, nick: str) -> None:
        """A visitor asks for voice — surface it (moderators only)."""
        if self._client is None or not self._can_moderate_room(room):
            return
        # *jid* is the requester's occupant JID (``room/nick``) or its real JID:
        # keep it as the target (a role change needs the nick, not the bare
        # room) and derive the nick from an occupant JID when none was given.
        target = jid if (isinstance(jid, str) and jid) else ""
        nick = nick or (target.split("/", 1)[1] if "/" in target else "")
        target = target or (f"{room}/{nick}" if nick else room)
        item = self._insert_event_item(QtWidgets.QListWidgetItem())
        widget = _VoiceRequestRow(room, nick, target, parent=self._events_list)
        widget.granted.connect(self._on_voice_grant)
        widget.refused.connect(self._on_voice_refuse)
        item.setSizeHint(widget.sizeHint())
        self._events_list.setItemWidget(item, widget)
        self._bump_event_unread()
        text = tr("event_voice_request", who=nick or target or room, room=room)
        if getattr(self._config.notifications, "osd_enabled", False):
            self._osd.show(self._menu_icon("voice-request.svg"),
                           tr("event_voice_osd_title"), text,
                           on_click=self._show_events_tab)
        self._tray.show_message(APP_NAME, text)

    def _on_voice_grant(self, room: str, nick: str, jid: str) -> None:
        if self._client and (nick or jid):
            self._start_task(self._client.grant_voice(room, nick, jid))
        self._mark_voice_row(room, nick, jid, granted=True)

    def _on_voice_refuse(self, room: str, nick: str, jid: str) -> None:
        # "Refuse" only marks the row — no stanza is sent (per design).
        self._mark_voice_row(room, nick, jid, granted=False)

    def _on_muc_send_forbidden(self, room: str, text: str) -> None:
        """A message was rejected (no voice) — prompt to ask for voice."""
        chat = self._chat_window.get_chat(room)
        if chat is not None:
            chat.show_voice_prompt()

    def _on_voice_request_failed(self, room: str, condition: str,
                                 text: str) -> None:
        """A voice request was rejected by the server (e.g. throttled)."""
        message = (text or "").strip() or tr("muc_voice_request_failed")
        self._tray.show_message(APP_NAME, message)
        if getattr(self._config.notifications, "osd_enabled", False):
            self._osd.show(self._menu_icon("voice-request.svg"),
                           tr("muc_voice_request_failed_title"), message,
                           on_click=lambda: self._osd_click(room))
        chat = self._chat_window.get_chat(room)
        if chat is not None:
            from stanza_im.include.utils import format_time
            chat.add_status(message, format_time())

    def _mark_voice_row(self, room: str, nick: str, jid: str,
                        granted: bool) -> None:
        for i in range(self._events_list.count()):
            item = self._events_list.item(i)
            widget = self._events_list.itemWidget(item)
            if (isinstance(widget, _VoiceRequestRow)
                    and widget.room == room and widget.nick == nick
                    and widget.jid == jid):
                widget.mark(granted)
                break

    def _on_subscription_approved(self, jid: str) -> None:
        if self._client:
            self._client.approve_subscription(jid)
        self._mark_event_for_jid(jid, approved=True)

    def _on_subscription_rejected(self, jid: str) -> None:
        if self._client:
            self._client.reject_subscription(jid)
        self._mark_event_for_jid(jid, approved=False)

    def _mark_event_for_jid(self, jid: str, approved: bool) -> None:
        """Record the decision on the request row, keeping it in the list.

        The Events list is kept in memory (and lost on restart) so the search
        box stays useful; the row shows the result instead of disappearing.
        """
        for i in range(self._events_list.count()):
            item = self._events_list.item(i)
            widget = self._events_list.itemWidget(item)
            if isinstance(widget, _SubscriptionRequestRow) and widget.jid == jid:
                widget.mark(approved)
                break

    def _resolve_pending_subscriptions(self) -> None:
        """Mark a pending request approved once the roster shows ``to``/``both``.

        A server with subscription pre-approval (``urn:xmpp:features:
        pre-approval``) may grant a mutual subscription without the user
        confirming; the Events row shown for the incoming request then lingers
        as pending, so resolve it from the roster state.
        """
        if self._client is None:
            return
        for i in range(self._events_list.count()):
            item = self._events_list.item(i)
            widget = self._events_list.itemWidget(item)
            if (isinstance(widget, _SubscriptionRequestRow)
                    and not widget.resolved()
                    and self._client.subscription(widget.jid) in ("to", "both")):
                widget.mark(True)

    def _on_pars_subscription_accepted(self, jid: str, name: str = "") -> None:
        """A XEP-0379 token was accepted and the contact was auto-approved."""
        message = tr("pars_contact_added", jid=jid)
        self._tray.show_message(APP_NAME, message)
        if self._config.notifications.osd_enabled:
            self._osd.show(self._menu_icon("ok.png"),
                           tr("pars_contact_added_title"), message)

    def _on_subscription_cancelled(self, jid: str) -> None:
        name = ""
        if self._client:
            try:
                name = getattr(self._client.get_contact(jid), "name", "") or ""
            except Exception:  # noqa: BLE001
                name = ""
        self._push_system_event(
            tr("event_unsubscribed", who=name or jid))

    def _bump_event_unread(self) -> None:
        """A new Events row: blink the tab icon and notify the digest."""
        self._event_unread += 1
        self._start_event_blink()
        self.events_changed.emit()
        MainWindow._update_tray_tooltip(self)

    def _start_event_blink(self) -> None:
        if self._event_blink_active:
            return
        self._event_blink_active = True
        self._event_blink_elapsed = 0.0
        self._event_blink_pixmap = self._events_tab_pixmap()
        self._event_blink_timer.start(self._event_blink_interval_ms)

    def _stop_event_blink(self) -> None:
        self._event_blink_active = False
        self._event_blink_timer.stop()
        index = self._tab_index("events")
        if index >= 0:
            self._roster_tabs.setTabIcon(index, self._tab_icon("event.svg"))
        if self._event_unread:
            self._event_unread = 0
            self.events_changed.emit()
        MainWindow._update_tray_tooltip(self)

    def _show_events_tab(self) -> None:
        """Switch the roster tab bar to the Events tab.

        Used by the digest and the voice-request OSD.
        """
        index = self._tab_index("events")
        if index >= 0:
            self._roster_tabs.setCurrentIndex(index)
        # An events OSD can be clicked while the main window is hidden or
        # minimised.  Switching a hidden tab looks like a no-op, so bring the
        # roster page (with the Events tab) to the front as well.
        if self.isMinimized():
            self.showNormal()
        self.show()
        self._stack.setCurrentIndex(_PAGE_ROSTER)
        self.raise_()
        self.activateWindow()
        self._visible = True
        self._update_csi()
        logger.debug("DIGEST[events] index=%s visible=%s minimized=%s",
                     index, self.isVisible(), self.isMinimized())

    def _events_tab_pixmap(self) -> QtGui.QPixmap:
        icon = self._tab_icon("event.svg")
        return icon.pixmap(16, 16)

    def _event_blink_step(self) -> None:
        """Fade the events tab icon out and back in (like the tray icon)."""
        self._event_blink_elapsed = (
            self._event_blink_elapsed + self._event_blink_interval_ms
        ) % self._event_blink_period_ms
        if self._event_blink_pixmap.isNull():
            self._event_blink_pixmap = self._events_tab_pixmap()
        if self._event_blink_pixmap.isNull():
            return
        phase = self._event_blink_elapsed / float(self._event_blink_period_ms)
        alpha = 0.5 * (1.0 + math.cos(2.0 * math.pi * phase))
        faded = QtGui.QPixmap(self._event_blink_pixmap.size())
        faded.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(faded)
        painter.setOpacity(max(0.0, min(1.0, alpha)))
        painter.drawPixmap(0, 0, self._event_blink_pixmap)
        painter.end()
        index = self._tab_index("events")
        if index >= 0:
            self._roster_tabs.setTabIcon(index, QtGui.QIcon(faded))

    def _tab_index(self, key: str) -> int:
        keys = getattr(self, "_roster_tab_keys", [])
        try:
            return keys.index(key)
        except ValueError:
            return -1

    def _tab_key(self, index: int) -> str:
        keys = getattr(self, "_roster_tab_keys", [])
        if 0 <= index < len(keys):
            return keys[index]
        return ""

    def _on_roster_tab_changed(self, index: int) -> None:
        if not hasattr(self, "_roster_stack"):
            return
        self._roster_stack.setCurrentIndex(index)
        key = self._tab_key(index)
        if key == "bookmarks" and self._client:
            self._start_task(self._load_bookmarks())
        elif key == "events":
            self._stop_event_blink()
        elif key == "transports" and self._client:
            self._rebuild_transports()
        elif key and key.startswith("plugin:") and self._client:
            page = self._roster_tab_pages.get(key)
            reload_fn = getattr(page, "reload", None)
            if callable(reload_fn):
                reload_fn()

    def _on_bookmark_activated(self, item: QtWidgets.QListWidgetItem) -> None:
        bookmark = item.data(QtCore.Qt.ItemDataRole.UserRole)
        if bookmark:
            self._join_bookmark(bookmark)

    def _on_bookmark_context_menu(self, pos: QtCore.QPoint) -> None:
        item = self._bookmarks_list.itemAt(pos)
        if item is None:
            return
        bookmark = item.data(QtCore.Qt.ItemDataRole.UserRole)
        if not bookmark:
            return
        menu = QtWidgets.QMenu(self._bookmarks_list)
        join = menu.addAction(self._menu_icon("ok.png"), tr("bookmark_join"))
        join.triggered.connect(lambda: self._join_bookmark(bookmark))
        edit = menu.addAction(self._menu_icon("edit.png"), tr("bookmark_edit"))
        edit.triggered.connect(lambda: self._edit_bookmark(bookmark))
        share = menu.addAction(self._menu_icon("send-arrow.svg"),
                               tr("ctx_share"))
        share.triggered.connect(lambda: self._share_bookmark(bookmark))
        auto = menu.addAction(tr("bookmark_autojoin"))
        auto.setCheckable(True)
        auto.setChecked(bool(bookmark.get("autojoin")))
        auto.toggled.connect(
            lambda value: self._set_bookmark_autojoin(bookmark, value))
        remove = menu.addAction(self._menu_icon("process-stop.png"),
                                tr("bookmark_remove"))
        remove.triggered.connect(
            lambda: self._remove_bookmark_confirmed(bookmark))
        menu.exec(self._bookmarks_list.mapToGlobal(pos))

    def _share_bookmark(self, bookmark: dict) -> None:
        """Share a bookmark's conference join link through the share dialog."""
        room = str((bookmark or {}).get("jid") or "").strip()
        if not room:
            return
        from stanza_im.include.xmpp_uri import make_xmpp_uri
        self._on_share_requested(make_xmpp_uri(room, action="join"))

    def _filter_bookmarks(self, text: str) -> None:
        needle = (text or "").strip().casefold()
        for i in range(self._bookmarks_list.count()):
            item = self._bookmarks_list.item(i)
            bookmark = item.data(QtCore.Qt.ItemDataRole.UserRole) or {}
            name = str(bookmark.get("name") or "")
            jid = str(bookmark.get("jid") or "")
            hay = f"{name} {jid}".casefold()
            item.setHidden(bool(needle) and needle not in hay)

    def _rebuild_bookmarks_view(self) -> None:
        """Fill the bookmarks tab list from ``self._bookmarks``."""
        if not hasattr(self, "_bookmarks_list"):
            return
        self._bookmarks_list.clear()
        for room, bookmark in sorted(self._bookmarks.items()):
            name = bookmark.get("name") or ""
            if not name or name == room:
                name = room.split("@", 1)[0]
            item = QtWidgets.QListWidgetItem(self._menu_icon("muc.svg"), name)
            item.setData(QtCore.Qt.ItemDataRole.UserRole, dict(bookmark))
            item.setToolTip(room)
            self._bookmarks_list.addItem(item)
        self._filter_bookmarks(self._bookmarks_search.text())

    def _add_roster_page(self, roster_page: QtWidgets.QWidget) -> None:
        """Add the roster page to the stack, embedding the chat if unified."""
        self._roster_page = roster_page
        self._chat_splitter = None
        if self._unified:
            splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
            splitter.setChildrenCollapsible(False)
            splitter.addWidget(roster_page)
            splitter.addWidget(self._chat_window)
            splitter.setStretchFactor(0, 0)
            splitter.setStretchFactor(1, 1)
            splitter.setSizes([300, 420])
            self._chat_splitter = splitter
            self._stack.addWidget(splitter)
        else:
            self._stack.addWidget(roster_page)

    def _apply_interface_mode(self) -> None:
        """Move the chat between a separate window and the roster splitter."""
        unified = (getattr(self._config.appearance, "interface_mode",
                           "separate") == "unified")
        if unified == getattr(self, "_unified", False):
            return
        self._unified = unified
        index = self._stack.indexOf(
            self._roster_page if unified else self._chat_splitter)
        if index < 0:
            index = _PAGE_ROSTER
        if unified:
            splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
            splitter.setChildrenCollapsible(False)
            self._stack.removeWidget(self._roster_page)
            splitter.addWidget(self._roster_page)
            self._chat_window.set_embedded(True)
            splitter.addWidget(self._chat_window)
            splitter.setStretchFactor(0, 0)
            splitter.setStretchFactor(1, 1)
            splitter.setSizes([300, 420])
            self._chat_splitter = splitter
            self._stack.insertWidget(index, splitter)
        else:
            splitter = self._chat_splitter
            if splitter is not None:
                self._stack.removeWidget(splitter)
                self._chat_splitter = None
            self._chat_window.setParent(None)
            self._stack.insertWidget(index, self._roster_page)
            self._chat_window.set_embedded(False)
            self._chat_window.restore_geometry(self._config.chat_window)
        self._stack.setCurrentIndex(index)

    def _chat_area_visible(self) -> bool:
        """Whether the chat surface is on screen (standalone or embedded)."""
        if self._unified:
            return self.isVisible()
        return self._chat_window.isVisible()

    def _chat_area_on_screen(self) -> bool:
        """Whether the chat surface is visible and not minimized/hidden."""
        if not self._chat_area_visible():
            return False
        target = (self if self.__dict__.get("_unified", False)
                  else self.__dict__.get("_chat_window"))
        if target is None:
            return True
        try:
            if target.isMinimized():
                return False
        except (AttributeError, RuntimeError):
            pass
        try:
            handle = target.windowHandle()
            if handle is not None and handle.visibility() == (
                    QtGui.QWindow.Visibility.Minimized):
                return False
        except (AttributeError, RuntimeError):
            pass
        return True

    def _chat_area_active(self) -> bool:
        """Whether the chat surface is the active, on-screen window."""
        if not self._chat_area_on_screen():
            return False
        if self._unified:
            return self.isActiveWindow()
        return self._chat_window.isActiveWindow()

    def _chat_area_requires_focus(self) -> bool:
        """Whether visible-unfocused chats must not count messages as read."""
        config = self.__dict__.get("_config")
        chat_cfg = getattr(config, "chat", None) if config is not None else None
        if chat_cfg is None:
            return False
        return not bool(getattr(chat_cfg, "unfocused_counts_as_read", True))

    def _chat_area_available(self) -> bool:
        """Whether the chat surface may mark messages as seen/read.

        A minimized or hidden window is never available.  A visible but
        merely unfocused window keeps the existing display behaviour unless
        ``chat.unfocused_counts_as_read`` is disabled.
        """
        if not self._chat_area_on_screen():
            return False
        if self._chat_area_requires_focus():
            return self._chat_area_active()
        return True

    def _raise_chat_area(self) -> None:
        """Bring the chat surface to the front (main or chat window)."""
        if self._unified:
            self._stack.setCurrentIndex(_PAGE_ROSTER)
            self.show()
            self.raise_()
            self.activateWindow()
        else:
            if self._chat_window.isMinimized():
                self._chat_window.showNormal()
            self._chat_window.show()
            self._chat_window.raise_()
            self._chat_window.activateWindow()

    def _on_chat_attention(self, jid: str) -> None:
        if self._unified:
            self._raise_chat_area()

    def _chat_dialog_parent(self) -> QtWidgets.QWidget:
        if self._unified or not self._chat_window.isVisible():
            return self
        return self._chat_window

    @staticmethod
    def _menu_icon(filename: str) -> QtGui.QIcon:
        """Load an action/category/status icon for menus from resources."""
        path = find_icon(filename)
        return QtGui.QIcon(path) if path else QtGui.QIcon()

    def _build_menu(self):
        """Build the roster menu bar."""
        menubar = self.menuBar()

        actions_menu = menubar.addMenu(tr("menu_actions"))
        add_contact = actions_menu.addAction(self._menu_icon("add-user.png"),
                                             tr("menu_add_contact"))
        add_contact.triggered.connect(
            lambda checked=False: self._on_add_contact())
        invite = actions_menu.addAction(
            self._menu_icon("invite.svg"), tr("menu_invite"))
        invite.triggered.connect(self._on_invite)
        create_room = actions_menu.addAction(
            self._menu_icon("conference-add.svg"),
            tr("menu_create_conference"))
        create_room.triggered.connect(self._on_create_conference)
        join_room = actions_menu.addAction(self._menu_icon("muc.svg"),
                                           tr("menu_join_groupchat"))
        join_room.triggered.connect(self._on_join_groupchat_dialog)
        service_discovery = actions_menu.addAction(
            self._menu_icon("service-discovery.png"), tr("menu_service_discovery"))
        service_discovery.triggered.connect(self._on_service_browser)
        my_vcard = actions_menu.addAction(self._menu_icon("v-card-48.svg"),
                                          tr("menu_edit_my_vcard"))
        my_vcard.triggered.connect(self._edit_my_vcard)
        history_act = actions_menu.addAction(self._menu_icon("history.png"),
                                             tr("menu_history"))
        history_act.triggered.connect(self._on_history_manager)
        mark_all_act = actions_menu.addAction(
            self._menu_icon("ok.png"), tr("menu_mark_all_read"))
        mark_all_act.triggered.connect(self._mark_all_chats_read)
        actions_menu.addSeparator()
        plugins_act = actions_menu.addAction(self._menu_icon("exec.png"),
                                             tr("menu_plugins"))
        plugins_act.triggered.connect(self._on_plugins)
        actions_menu.addSeparator()
        prefs = actions_menu.addAction(self._menu_icon("gtk-preferences.png"),
                                       tr("menu_preferences"))
        prefs.triggered.connect(self._on_preferences)
        profiles_act = actions_menu.addAction(
            self._menu_icon("system-users.png"), tr("menu_profiles"))
        profiles_act.triggered.connect(self._on_profiles)
        xml_console = actions_menu.addAction(
            self._menu_icon("xml-konzole.svg"), tr("menu_xml_console"))
        xml_console.triggered.connect(self._on_xml_console)
        pep_manager = actions_menu.addAction(
            self._menu_icon("xml-konzole.svg"), tr("menu_pep_manager"))
        pep_manager.triggered.connect(self._on_pep_manager)
        actions_menu.addSeparator()
        logout_act = actions_menu.addAction(self._menu_icon("gtk-quit.png"),
                                            tr("menu_logout"))
        logout_act.triggered.connect(self._logout)
        quit_act = actions_menu.addAction(self._menu_icon("gtk-quit.png"),
                                          tr("menu_quit"))
        quit_act.triggered.connect(self._quit)

        view_menu = menubar.addMenu(tr("menu_view"))
        sort_by_status = view_menu.addAction(
            self._menu_icon("jabber-online-green.svg"),
            tr("menu_sort_by_status"))
        sort_by_status.setCheckable(True)
        sort_by_status.setChecked(
            bool(getattr(self._config.appearance, "roster_sort_by_status",
                         True)))
        sort_by_status.toggled.connect(self._on_sort_by_status_toggled)
        self._sort_by_status_action = sort_by_status
        sort_by_unread = view_menu.addAction(
            self._menu_icon("message.png"), tr("menu_sort_by_unread"))
        sort_by_unread.setCheckable(True)
        sort_by_unread.setChecked(
            bool(getattr(self._config.appearance, "roster_sort_by_unread",
                         True)))
        sort_by_unread.toggled.connect(self._on_sort_by_unread_toggled)
        self._sort_by_unread_action = sort_by_unread
        show_groups = view_menu.addAction(
            self._menu_icon("system-users.png"), tr("menu_show_groups"))
        show_groups.setCheckable(True)
        show_groups.setChecked(
            bool(getattr(self._config.appearance, "roster_show_groups", True)))
        show_groups.toggled.connect(self._on_show_groups_toggled)
        self._show_groups_action = show_groups
        show_offline_groups = view_menu.addAction(
            self._menu_icon("system-users-muted.png"),
            tr("menu_show_offline_groups"))
        show_offline_groups.setCheckable(True)
        show_offline_groups.setChecked(
            bool(getattr(self._config.appearance,
                         "roster_show_offline_groups", False)))
        show_offline_groups.toggled.connect(
            self._on_show_offline_groups_toggled)
        self._show_offline_groups_action = show_offline_groups
        show_offline = view_menu.addAction(self._menu_icon("aim-offline.png"),
                                           tr("menu_show_offline"))
        show_offline.setCheckable(True)
        show_offline.setChecked(
            bool(getattr(self._config.appearance, "roster_show_offline", True)))
        show_offline.toggled.connect(self._on_show_offline_toggled)
        self._show_offline_action = show_offline
        show_self = view_menu.addAction(self._menu_icon("self-contact.svg"),
                                        tr("menu_show_self"))
        show_self.setCheckable(True)
        show_self.setChecked(
            bool(getattr(self._config.appearance, "roster_show_self", False)))
        show_self.toggled.connect(self._on_show_self_toggled)
        self._show_self_action = show_self

        help_menu = menubar.addMenu(tr("menu_help"))
        conn_info = help_menu.addAction(self._menu_icon("connected.svg"),
                                        tr("menu_connection_info"))
        conn_info.triggered.connect(self._on_connection_info)
        cert_info = help_menu.addAction(self._menu_icon("shield.svg"),
                                        tr("menu_certificate_info"))
        cert_info.triggered.connect(self._on_certificate_info)
        server_info = help_menu.addAction(
            self._menu_icon("server.svg"), tr("menu_server_info"))
        server_info.triggered.connect(self._on_server_info)
        self._info_actions = [conn_info, cert_info, server_info]
        self._set_info_actions_enabled(False)
        cache_info = help_menu.addAction(self._menu_icon("cache.svg"),
                                         tr("menu_cache_info"))
        cache_info.triggered.connect(self._on_cache_info)
        help_menu.addSeparator()
        about = help_menu.addAction(self._menu_icon("about.png"),
                                    tr("menu_about"))
        about.triggered.connect(self._on_about)

    # ── Menu actions ─────────────────────────────────────────────

    def _on_add_contact(self, jid: str = "", gateways=None, preselect: str = "",
                        preauth: str = "", invite_name: str = "",
                        name: str = ""):
        if not isinstance(jid, str):
            # ``QAction.triggered`` passes a ``checked`` bool; ignore it.
            jid = ""
        if not self._client:
            return
        from stanza_im.include.xmpp_uri import normalize_jid
        from stanza_im.ui.add_contact_dialog import AddContactDialog
        jid = normalize_jid(jid)
        groups = sorted({user.group for user in self._roster._users
                         if user.group not in _virtual_roster_groups()
                         | {tr("roster_group_ungrouped")}},
                        key=str.casefold)
        if gateways is None:
            gateways = self._transport_gateways()
        dlg = AddContactDialog(groups, self._client, self, jid=jid,
                               gateways=gateways, preselect=preselect,
                               preauth=preauth, invite_name=invite_name,
                               name=name)
        dlg.vcard_requested.connect(self._show_profile)

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            data = dlg.collect()
            target = normalize_jid(data["jid"])
            if not target:
                return
            if "@" not in target:
                # A server/service JID is not an ordinary contact: show it in
                # «Сервер» at once, then let disco move a gateway to Transports.
                self._begin_explicit_server_add(target, name=data["name"])
                return
            self._client.add_contact(
                target, data["name"],
                [data["group"]] if data["group"] else [],
                data["message"], data["subscribe"],
                preauth=str(data.get("preauth") or ""))
            self._client.request_roster()
        show_modeless(dlg, finished)

    def _on_service_browser(self):
        if not self._client:
            return
        from stanza_im.ui.service_browser import ServiceBrowserDialog
        servers = list(self._config.connection.service_servers or [])
        domain = self._client.jid_str.split("@", 1)[-1]
        if domain not in servers:
            servers.insert(0, domain)
        dlg = ServiceBrowserDialog(self._client, servers, self,
                                   gateways=self._transport_gateways())
        dlg.conference_requested.connect(self._on_service_conference)
        dlg.vcard_requested.connect(self._show_profile)
        dlg.servers_updated.connect(self._on_service_servers)
        dlg.xmpp_uri_requested.connect(self._on_xmpp_uri)
        appearance = self._config.appearance
        dlg.set_browser_font(
            getattr(appearance, "service_browser_font", "") or "",
            int(getattr(appearance, "service_browser_font_size", 0) or 0))
        dlg.zoom_changed.connect(self._on_service_browser_zoom)
        self._service_browsers.append(dlg)
        dlg.finished.connect(
            lambda _result, item=dlg: self._forget_service_browser(item))
        show_modeless(dlg)

    def _forget_service_browser(self, dialog) -> None:
        try:
            self._service_browsers.remove(dialog)
        except ValueError:
            pass

    def _on_service_browser_zoom(self, size: int) -> None:
        self._config.appearance.service_browser_font_size = int(size)
        self._config.save()

    def _apply_service_browser_fonts(self) -> None:
        family = (getattr(self._config.appearance,
                          "service_browser_font", "") or "")
        size = int(getattr(self._config.appearance,
                           "service_browser_font_size", 0) or 0)
        signature = (family, size)
        if signature == getattr(self, "_applied_service_browser_font", None):
            return
        self._applied_service_browser_font = signature
        for dialog in list(self._service_browsers):
            try:
                dialog.set_browser_font(family, size)
            except RuntimeError:
                self._forget_service_browser(dialog)

    def _on_service_servers(self, servers: list[str]):
        self._config.connection.service_servers = list(servers)
        self._config.save()

    def _on_service_conference(self, jid: str):
        from stanza_im.ui.conference_dialog import JoinConferenceDialog
        room, sep, server = jid.partition("@")
        if not sep:
            room, server = "", jid
        dlg = JoinConferenceDialog(self._client, [server],
                                   list(self._bookmarks.values()), self,
                                   room=room)
        dlg.vcard_requested.connect(self._show_profile)

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            data = dlg.collect()
            if data["server"] and data["server"] not in (
                    self._config.connection.conference_servers or []):
                stored = list(self._config.connection.conference_servers or [])
                stored.append(data["server"])
                self._config.connection.conference_servers = stored
                self._config.save()
            self._join_muc(data["room"], data["nick"], data["password"],
                           save_bookmark=data["save"],
                           bookmark_name=data["name"],
                           autojoin=data["autojoin"],
                           server=data["server"])
        show_modeless(dlg, finished)

    def _on_create_conference(self):
        if not self._client:
            return
        self._start_task(self._open_create_conference_dialog())

    async def _open_create_conference_dialog(self):
        from stanza_im.ui.create_conference_dialog import CreateConferenceDialog
        servers = list(self._config.connection.conference_servers or [])
        default_server = servers[0] if servers else ""
        if not default_server:
            try:
                default_server = await self._client.discover_conference_service()
            except Exception:
                default_server = ""
        dlg = CreateConferenceDialog(servers, default_server, self)

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            data = dlg.collect()
            if data["server"] and data["server"] not in servers:
                servers.append(data["server"])
                self._config.connection.conference_servers = servers
                self._config.save()
            nick = self._client.jid_str.split("@", 1)[0]
            self._join_muc(data["room"], nick, "", server=data["server"],
                           create_opts=data)
        show_modeless(dlg, finished)

    def _on_join_groupchat_dialog(self):
        if not self._client:
            return
        self._start_task(self._open_join_conference_dialog())

    async def _open_join_conference_dialog(self):
        from stanza_im.ui.conference_dialog import JoinConferenceDialog
        servers = list(self._config.connection.conference_servers or [])
        if not servers:
            try:
                default_server = await self._client.discover_conference_service()
            except Exception:
                default_server = ""
            if default_server:
                servers.append(default_server)
        dlg = JoinConferenceDialog(self._client, servers,
                                   list(self._bookmarks.values()), self)
        dlg.vcard_requested.connect(self._show_profile)
        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            data = dlg.collect()
            if data["server"] and data["server"] not in servers:
                servers.append(data["server"])
                self._config.connection.conference_servers = servers
                self._config.save()
            self._join_muc(data["room"], data["nick"], data["password"],
                           save_bookmark=data["save"],
                           bookmark_name=data["name"],
                           autojoin=data["autojoin"],
                           server=data["server"])
        show_modeless(dlg, finished)

    async def _load_bookmarks(self):
        if not self._client:
            return
        bookmarks = self._client.bookmarks_snapshot()
        if bookmarks is None:
            bookmarks = await self._client.list_bookmarks()
        self._apply_bookmarks(bookmarks)

    def _apply_bookmarks(self, bookmarks: list[dict]):
        self._bookmarks = {}
        for item in bookmarks:
            jid = item.get("jid", "")
            if not jid:
                continue
            name = str(item.get("name") or "")
            if name == jid:
                # slixmpp substitutes the JID when a bookmark has no name.
                name = ""
            self._bookmarks[jid] = {**item, "name": name}
        self._bookmarks_loaded = True
        self._rebuild_bookmarks_view()
        self._classify_bookmarked_conferences()
        # A bookmarked room that is not running has no visible unread badge
        # (the Bookmarks list intentionally has none); do not let its stale
        # counter keep the tray blinking.  Auto-join rooms are retained until
        # their join attempt fails.
        self._clear_inactive_conference_unread()
        self._refresh_muc_names()
        for room in self._muc_self_nicks:
            chat = self._chat_window.get_chat(room)
            if chat:
                chat.set_bookmarked(room in self._bookmarks)

    def _on_bookmarks_changed(self, bookmarks: list[dict]):
        """Bookmarks changed on another of our resources (XEP-0402)."""
        self._apply_bookmarks(bookmarks)

    def _join_bookmark(self, bookmark: dict):
        room = bookmark.get("jid", "")
        if not room:
            return
        nick = bookmark.get("nick", "") or self._client.jid_str.split("@", 1)[0]
        self._join_muc(room, nick, bookmark.get("password", ""))

    def _set_bookmark_autojoin(self, bookmark: dict, autojoin: bool):
        if not self._client:
            return
        bookmark["autojoin"] = bool(autojoin)
        self._start_task(self._client.save_bookmark(
            bookmark["jid"], bookmark.get("nick", ""),
            bookmark.get("password", ""), autojoin=autojoin,
            name=bookmark.get("name", "")))

    def _remove_bookmark(self, room: str):
        if not self._client:
            return
        self._bookmarks.pop(room, None)
        chat = self._chat_window.get_chat(room)
        if chat:
            chat.set_bookmarked(False)
        self._refresh_muc_names()
        self._start_task(self._client.remove_bookmark(room))
        self._rebuild_bookmarks_view()

    def _remove_bookmark_confirmed(self, bookmark: dict) -> None:
        """Ask for confirmation, then remove the bookmark."""
        room = bookmark.get("jid", "")
        if not room:
            return
        name = bookmark.get("name") or room.split("@", 1)[0]
        answer = QtWidgets.QMessageBox.question(
            self, tr("bookmark_remove"),
            tr("bookmark_delete_confirm", name=name))
        if answer == QtWidgets.QMessageBox.StandardButton.Yes:
            self._remove_bookmark(room)

    def _conference_servers(self) -> list[str]:
        servers = list(self._config.connection.conference_servers or [])
        if self._client:
            domain = self._client.jid_str.split("@", 1)[-1]
            if domain and domain not in servers:
                servers.insert(0, domain)
        return servers

    def _default_nick(self) -> str:
        if self._client:
            return self._client.jid_str.split("@", 1)[0]
        return ""

    def _muc_self_nick(self, room: str) -> str:
        """Our current occupant nick in *room* (join state / client fallback)."""
        nick = str(self._muc_self_nicks.get(room, "") or "")
        if nick or self._client is None:
            return nick
        gi = self._client.groupchats.get(room)
        return str(getattr(gi, "nick", "") or "")

    def _on_bookmark_new(self) -> None:
        from stanza_im.ui.bookmark_dialog import BookmarkDialog
        dlg = BookmarkDialog(self._conference_servers(),
                             default_nick=self._default_nick(), parent=self)

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            self._save_bookmark_values(dlg.collect())
        show_modeless(dlg, finished)

    def _on_bookmark_jid_requested(self, jid: str) -> None:
        """Add/edit a bookmark for an ``xmpp:`` link's room JID."""
        jid = (jid or "").strip()
        if not jid or not self._client:
            return
        from stanza_im.ui.bookmark_dialog import BookmarkDialog
        existing = self._bookmarks.get(jid)
        bookmark = existing if existing else {"jid": jid}
        servers = self._conference_servers()
        _, _, server = jid.partition("@")
        if server and server not in servers:
            servers.insert(0, server)
        dlg = BookmarkDialog(servers, bookmark=bookmark,
                             default_nick=self._default_nick(), parent=self)

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            self._save_bookmark_values(dlg.collect())
        show_modeless(dlg, finished)

    def _edit_bookmark(self, bookmark: dict) -> None:
        from stanza_im.ui.bookmark_dialog import BookmarkDialog
        dlg = BookmarkDialog(self._conference_servers(), bookmark=bookmark,
                             parent=self)

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            old_room = bookmark.get("jid", "")
            data = dlg.collect()
            new_room = data["jid"]
            if old_room and new_room and old_room != new_room:
                # The room address changed: drop the old bookmark, add the new.
                self._remove_bookmark(old_room)
            self._save_bookmark_values(data)
        show_modeless(dlg, finished)

    def _save_bookmark_values(self, data: dict) -> None:
        room = data.get("jid", "")
        if not room or not self._client:
            return
        bookmark = {
            "jid": room,
            "name": data.get("name", ""),
            "nick": data.get("nick", ""),
            "password": data.get("password", ""),
            "autojoin": bool(data.get("autojoin")),
        }
        self._bookmarks[room] = bookmark
        chat = self._chat_window.get_chat(room)
        if chat:
            chat.set_bookmarked(True)
        self._refresh_muc_names()
        self._rebuild_bookmarks_view()
        self._start_task(self._client.save_bookmark(
            room, bookmark["nick"], bookmark["password"],
            autojoin=bookmark["autojoin"], name=bookmark["name"]))

    def _toggle_bookmark(self, room: str):
        if not self._client:
            return
        if room in self._bookmarks:
            self._remove_bookmark(room)
            return
        nick = self._muc_self_nicks.get(room, self._client.jid_str.split("@", 1)[0])
        bookmark = {"jid": room, "nick": nick, "password": "", "autojoin": False}
        self._bookmarks[room] = bookmark
        chat = self._chat_window.get_chat(room)
        if chat:
            chat.set_bookmarked(True)
        self._refresh_muc_names()
        self._rebuild_bookmarks_view()
        self._start_task(self._client.save_bookmark(
            room, nick, "", autojoin=False))

    def _on_set_subject(self, room: str):
        if not self._client:
            return
        dialog = SubjectDialog(room, self._client.get_muc_subjects(room),
                               self._chat_window)

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            subjects = dialog.result_subjects()
            default = next((text for lang, text in subjects if not lang), "")
            langs = [(lang, text) for lang, text in subjects if lang]
            self._client.set_muc_subject(room, default, langs=langs)
        show_modeless(dialog, finished)

    def _room_avatar_path(self, room: str) -> str:
        """Resolve a room avatar cache-first, including a pre-existing file.

        Room vCards are fetched asynchronously and minimized rooms used to
        never request one, so a cached PNG on disk must be enough to paint the
        conference row immediately at login/join.
        """
        from stanza_im.include import avatars
        path = str(self._muc_avatar_paths.get(room) or "")
        contact = self._client.get_contact(room) if self._client else None
        path = avatars.usable_avatar(
            path or str(getattr(contact, "avatar_path", "") or ""))
        if not path and avatars.has_avatar(room):
            path = avatars.avatar_path(room)
        if path:
            self._muc_avatar_paths[room] = path
        return path

    def _sync_conference_roster(self, room: str):
        """Represent an active MUC using the normal roster row renderer."""
        if not self._client or room not in self._muc_self_nicks:
            return
        nick = self._muc_self_nicks[room]
        info = self._muc_users.get(room, {}).get(nick, {})
        contact = self._client.get_contact(room)
        status = info.get("show", "online") or "online"
        status_message = info.get("status", "")
        avatar = self._room_avatar_path(room)
        self._roster.remove_user(room)
        self._roster.add_user(UserItem(
            jid=room,
            name=self._muc_display_name(room),
            group=tr("roster_group_conferences"),
            status=status,
            status_message=status_message,
            icon_key=status if status in ("online", "chat", "away", "xa", "dnd", "offline")
            else "online",
            avatar_path=avatar or getattr(contact, "avatar_path", None),
            unread_count=self._unread_counts.get(room, 0),
            unread_mentions=self._unread_mentions.get(room, 0),
        ))
        self._conference_roster.add(room)
        self._roster._groups[tr("roster_group_conferences")].single_count = True
        if not avatar and room not in self._vcard_requested:
            # Cache miss: fetch in the background (never force here, so a
            # recent cached card is reused instead of hitting the server on
            # every join).
            self._request_vcard(room)
        self._chat_window.set_contact_status(room, status)
        self._remember_contact(room, name=self._muc_display_name(room),
                               groups=[tr("roster_group_conferences")],
                               is_conference=True)
        self._schedule_roster_repaint()

    def _sync_pm_roster(self, target: str, room: str = "",
                        nick: str = "") -> None:
        """Represent a MUC private-message conversation as a roster row.

        A private message is attributed to its **sender**, so the conversation
        gets its own row in the virtual «Личные сообщения» group instead of
        inflating the conference.  *target* is the chat key (the real JID when
        the room revealed one, otherwise ``room/nick``), which is also the
        key its unread counter is stored under.  The row is dropped again by
        :meth:`_maybe_drop_pm_roster` once its tab is closed and nothing is
        left unread.
        """
        if not target:
            return
        if not nick and "/" in target:
            room, _, nick = target.rpartition("/")
        if not nick:
            nick = target.split("@")[0]
        self._pm_targets[target] = (room, nick)
        info = self._participant_info(room, nick) if room else {}
        contact = (self._client.get_contact(info.get("real_jid") or target)
                   if self._client else None)
        if room and not info:
            # The occupant is no longer in the room: show the row offline (it
            # stays in the group for the rest of the session).
            status = "offline"
        else:
            status = info.get("show") or getattr(contact, "status", "") or "online"
        name = (info.get("nick") or nick
                or getattr(contact, "name", "") or target)
        fields = {
            "name": name,
            "status": status,
            "status_message": (info.get("status")
                               or getattr(contact, "status_message", "") or ""),
            "icon_key": show_to_icon_key(status),
            "avatar_path": (info.get("avatar_path")
                            or getattr(contact, "avatar_path", None)),
            "unread_count": self._unread_counts.get(target, 0),
            "unread_mentions": self._unread_mentions.get(target, 0),
        }
        existing = next((user for user in self._roster._users
                         if user.jid == target), None)
        if existing is not None:
            # Update in place: re-adding the row would drop the selection.
            self._roster.update_user(target, **fields)
        else:
            self._roster.add_user(UserItem(
                jid=target,
                group=tr("roster_group_personal_messages"),
                **fields))
        self._pm_roster.add(target)
        self._schedule_roster_repaint()

    def _apply_pm_presence(self, target: str, room: str, nick: str,
                           chat=None) -> None:
        """Push a conference participant's status/avatar into a PM tab.

        Conference private chats are always keyed by ``room/nick`` (the
        occupant identity, whether or not the room reveals real JIDs); their
        status, avatar and vCard come from the participant data.
        """
        info = self._participant_info(room, nick) if room else {}
        if chat is None:
            chat = self._chat_window.get_chat(target)
        # An absent occupant (left the room / offline) is not "online": the
        # empty info dict used to fall back to online on every PM reopen.
        if room and not info:
            show = "offline"
        else:
            show = str(info.get("show") or "online")
        self._chat_window.set_contact_status(target, show)
        if room:
            self._pm_targets[target] = (room, nick)
            self._vcard_muc_ctx[target] = True
        if chat is not None:
            self._set_pm_avatar(chat, target, info)
            real = self._participant_real_jid(info)
            if hasattr(chat, "set_pm_mode"):
                chat.set_pm_mode(real)
            setter = getattr(chat, "set_pm_peer_available", None)
            if callable(setter):
                setter(bool(info))

    @staticmethod
    def _set_pm_avatar(chat, target: str, info: dict) -> None:
        path = str((info or {}).get("avatar_path") or "")
        uri = ((avatar_file_data_uri(path) if path else "")
               or avatar_data_uri(target) or "")
        chat.set_peer_avatar(uri)

    def _refresh_pm_avatars(self, room: str, nick: str) -> None:
        """Apply a participant's new avatar to their open PM tab only."""
        info = self._muc_users.get(room, {}).get(nick, {})
        for target, (pm_room, pm_nick) in list(self._pm_targets.items()):
            if pm_room != room or pm_nick != nick:
                continue
            chat = self._chat_window.get_chat(target)
            if chat is None:
                continue
            self._set_pm_avatar(chat, target, info)
            chat.refresh_avatars()

    def _remove_pm_row(self, target: str) -> None:
        """Hide a private-message row (the tab and history stay)."""
        if not target:
            return
        self._pm_roster.discard(target)
        self._roster.remove_user(target)
        self._schedule_roster_repaint()

    def _sync_all_pm_roster(self) -> None:
        """Re-add the private-message rows after the roster was rebuilt.

        A private-message row lives for the whole session, so a full roster
        refresh (``_rebuild_roster`` clears the widget) must restore it from
        ``_pm_targets`` — otherwise the group disappears until the next private
        message.
        """
        for target in list(self._pm_roster):
            room, nick = self._pm_targets.get(target, ("", ""))
            if room:
                self._sync_pm_roster(target, room, nick)

    def _sync_all_conference_roster(self):
        for room in self._muc_self_nicks:
            self._sync_conference_roster(room)

    def _sync_self_roster(self):
        """Show/hide the account's own JID as a virtual «Свой контакт» row.

        The server often returns the account itself in the roster; it is never
        rendered as an ordinary contact (``_add_roster_item`` skips it) but can
        be shown on demand via View → «Показывать свой контакт».
        """
        if not self._client or not self._client.jid_str:
            return
        jid = self._client.jid_str
        group = tr("roster_group_self")
        if not bool(getattr(self._config.appearance, "roster_show_self",
                            False)):
            self._roster.remove_user(jid)
            if group in self._roster._groups \
                    and not self._roster._sorted_users.get(group):
                self._roster.remove_group(group)
            self._schedule_roster_repaint()
            return
        contact = self._client.get_contact(jid)
        status = getattr(contact, "show", "") or "online"
        fields = {
            "name": getattr(contact, "name", "") or jid,
            "status": status,
            "status_message": getattr(contact, "status", "") or "",
            "icon_key": show_to_icon_key(status),
            "avatar_path": getattr(contact, "avatar_path", None),
        }
        existing = next((u for u in self._roster._users if u.jid == jid), None)
        if existing is not None and existing.group != group:
            # A cached roster was rendered before the client existed and may
            # have put our own JID into an ordinary group.  Move it into the
            # virtual group instead of updating a row in the wrong group.
            self._roster.remove_user(jid)
            existing = None
        if existing is not None:
            self._roster.update_user(jid, **fields)
        else:
            self._roster.add_user(UserItem(jid=jid, group=group, **fields))
        # ``add_user`` normally creates the group, but an existing self row in
        # an already-present group does not; create it explicitly before
        # touching its render options.
        self._roster.add_group(group).single_count = True
        self._schedule_roster_repaint()

    def _is_unknown_contact(self, jid: str) -> bool:
        """Whether *jid* is a 1:1 peer not present in the XMPP roster."""
        if not jid or self._client is None:
            return False
        bare = str(jid).split("/", 1)[0]
        if not bare:
            return False
        own = str(self._client.jid_str or "").split("/", 1)[0]
        if own and bare == own:
            return False
        if bare in getattr(self, "_transport_jids", set()):
            return False
        if bare in getattr(self, "_server_jids", set()):
            return False
        if "@" not in bare:
            # A bare service JID that was not explicitly added as a server or
            # transport is not a contact: an old roster/cache residue must not
            # hide it from «Не в списке».
            return True
        if bare in getattr(self, "_pm_targets", {}):
            return False
        if bare in getattr(self, "_muc_self_nicks", {}):
            return False
        try:
            if self._is_conference_jid(bare):
                return False
        except Exception:  # noqa: BLE001 - presentation only
            pass
        try:
            roster = getattr(self._client, "roster", {}) or {}
        except Exception:  # noqa: BLE001
            roster = {}
        return bare not in roster

    def _drop_not_in_roster(self, jid: str) -> None:
        bare = str(jid or "").split("/", 1)[0]
        if not bare:
            return
        pending = getattr(self, "_not_in_roster", None)
        if pending is not None:
            pending.discard(bare)
        group = tr("roster_group_not_in_list")
        if any(user.jid == bare and user.group == group
               for user in self._roster._users):
            self._roster.remove_user(bare)
            self._schedule_roster_repaint()

    def _track_not_in_roster(self, jid: str, name: str = "") -> None:
        """Keep a session row for a peer that is absent from the roster."""
        bare = str(jid or "").split("/", 1)[0]
        if not bare:
            return
        if not self._is_unknown_contact(bare):
            self._drop_not_in_roster(bare)
            return
        # A session-only peer has no authoritative roster nickname; never use
        # a domain/service name left in an old row as its nickname.
        name = bare.split("@", 1)[0]
        pending = getattr(self, "_not_in_roster", None)
        if pending is None:
            pending = self.__dict__.setdefault("_not_in_roster", set())
        pending.add(bare)
        group = tr("roster_group_not_in_list")
        if not name:
            name = self._roster_name(bare) or (
                bare.split("@", 1)[0] if "@" in bare else bare)
        contact = self._client.get_contact(bare) if self._client else None
        show = getattr(contact, "show", "") or "offline"
        fields = {
            "name": name or bare,
            "status": show,
            "status_message": getattr(contact, "status", "") or "",
            "icon_key": show_to_icon_key(show),
            "avatar_path": getattr(contact, "avatar_path", None),
            "unread_count": self._unread_counts.get(bare, 0),
            "unread_mentions": self._unread_mentions.get(bare, 0),
        }
        existing = next((user for user in self._roster._users
                         if user.jid == bare), None)
        if existing is not None and existing.group != group:
            self._roster.remove_user(bare)
            existing = None
        if existing is not None:
            self._roster.update_user(bare, **fields)
        else:
            self._roster.add_user(UserItem(jid=bare, group=group, **fields))
        self._roster.add_group(group)
        self._schedule_roster_repaint()

    def _server_group(self) -> str:
        return tr("roster_group_server")

    def _server_name(self, jid: str) -> str:
        """Display name of an explicitly added server JID."""
        bare = str(jid or "").split("/", 1)[0]
        contact = self._client.get_contact(bare) if self._client else None
        return (getattr(contact, "name", "")
                or self._roster_name(bare) or bare)

    def _drop_empty_server_group(self) -> None:
        group = self._server_group()
        if group in self._roster._groups \
                and not self._roster._sorted_users.get(group):
            self._roster.remove_group(group)

    def _sync_server_roster(self, jid: str) -> None:
        """Render an explicitly added server JID in the virtual «Сервер» group."""
        bare = str(jid or "").split("/", 1)[0]
        if bare in getattr(self, "_transport_jids", set()):
            self._server_jids.discard(bare)
            self._save_servers()
        if not bare or bare not in getattr(self, "_server_jids", set()):
            if bare and any(user.jid == bare and user.group == self._server_group()
                            for user in self._roster._users):
                self._roster.remove_user(bare)
                self._drop_empty_server_group()
                self._schedule_roster_repaint()
            return
        contact = self._client.get_contact(bare) if self._client else None
        show = getattr(contact, "show", "") or "offline"
        name = self._server_name(bare)
        group = self._server_group()
        fields = {
            "name": name or bare,
            "status": show,
            "status_message": getattr(contact, "status", "") or "",
            "icon_key": show_to_icon_key(show),
            "avatar_path": getattr(contact, "avatar_path", None),
            "unread_count": self._unread_counts.get(bare, 0),
            "unread_mentions": self._unread_mentions.get(bare, 0),
            "blocked": bare in getattr(self, "_blocked_jids", set()),
            "client_icon": (self._client.client_icon(bare)
                            if self._client else ""),
        }
        existing = next((user for user in self._roster._users
                         if user.jid == bare), None)
        if existing is not None and existing.group != group:
            self._roster.remove_user(bare)
            existing = None
        if existing is not None:
            self._roster.update_user(bare, **fields)
        else:
            self._roster.add_user(UserItem(jid=bare, group=group, **fields))
        self._roster.add_group(group)
        self._remember_contact(bare, name=name or bare, groups=[])
        self._schedule_roster_repaint()

    def _sync_all_server_roster(self) -> None:
        for jid in list(getattr(self, "_server_jids", set())):
            self._sync_server_roster(jid)
        if not getattr(self, "_server_jids", set()):
            self._drop_empty_server_group()

    def _prune_servers(self, roster_jids: set[str]) -> None:
        """Drop explicitly added servers no longer present in the roster."""
        stale = set(getattr(self, "_server_jids", set())) - {
            str(jid or "").split("/", 1)[0] for jid in (roster_jids or ())}
        stale -= set(getattr(self, "_server_pending", set()))
        if not stale:
            return
        self._server_jids -= stale
        self._save_servers()
        for jid in stale:
            self._roster.remove_user(jid)
        self._drop_empty_server_group()
        self._schedule_roster_repaint()

    def _begin_explicit_server_add(self, jid: str, name: str = "") -> None:
        """Add a no-localpart JID to the server group and classify it."""
        bare = str(jid or "").split("/", 1)[0]
        if not bare or "@" in bare or self._client is None:
            return
        own = str(getattr(self._client, "jid_str", "") or "").split("/", 1)[0]
        if bare == own:
            return
        if bare in getattr(self, "_server_pending", set()):
            return
        self._server_jids.add(bare)
        self._server_pending.add(bare)
        self._save_servers()
        self._drop_not_in_roster(bare)
        self._session_transports.discard(bare)
        if name:
            self._remember_contact(bare, name=name)
        try:
            self._client.update_contact(bare, name=name or self._server_name(bare),
                                        groups=[])
        except Exception:  # noqa: BLE001 - keep the local row
            logger.debug("Could not add server %s to the roster", bare,
                         exc_info=True)
        self._sync_server_roster(bare)
        self._start_task(self._probe_explicit_server(bare))

    @staticmethod
    def _is_gateway_info(info: dict | None) -> bool:
        """Whether any advertised identity of *info* is a gateway."""
        if not isinstance(info, dict):
            return False
        if info.get("has_gateway"):
            return True
        categories = {
            str(category or "").lower()
            for category in (info.get("categories") or [])
        }
        category = str(info.get("category") or "").lower()
        if category:
            categories.add(category)
        for identity in info.get("identities") or []:
            if isinstance(identity, dict):
                value = str(identity.get("category") or "").lower()
                if value:
                    categories.add(value)
        return "gateway" in categories

    async def _probe_explicit_server(self, bare: str) -> None:
        """Classify an explicitly added server JID as a gateway or a server."""
        bare = str(bare or "").split("/", 1)[0]
        if not bare or self._client is None:
            return
        try:
            info = await self._client.discover_service_info(bare)
        except Exception:  # noqa: BLE001 - keep the server row
            info = {}
        self._server_pending.discard(bare)
        if self._client is None or bare not in getattr(self, "_server_jids", set()):
            return
        if self._is_gateway_info(info):
            self._server_jids.discard(bare)
            self._save_servers()
            self._roster.remove_user(bare)
            self._drop_empty_server_group()
            self._transport_jids.add(bare)
            self._transport_probed.add(bare)
            self._save_transports()
            self._rebuild_transports()
            self._schedule_roster_repaint()
            return
        self._save_servers()
        self._sync_server_roster(bare)

    def _recheck_server(self, jid: str) -> None:
        bare = str(jid or "").split("/", 1)[0]
        if not bare or bare not in getattr(self, "_server_jids", set()):
            return
        if bare in getattr(self, "_server_pending", set()):
            return
        self._server_pending.add(bare)
        self._start_task(self._probe_explicit_server(bare))

    def _remove_server_confirmed(self, jid: str) -> None:
        bare = str(jid or "").split("/", 1)[0]
        if not bare:
            return
        answer = QtWidgets.QMessageBox.question(
            self, tr("ctx_server_remove"),
            tr("server_remove_confirm", jid=bare))
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        self._server_pending.discard(bare)
        self._server_jids.discard(bare)
        self._save_servers()
        self._roster.remove_user(bare)
        self._drop_empty_server_group()
        self._schedule_roster_repaint()
        if self._client is not None:
            self._start_task(self._client.remove_contact(bare))

    def _transport_name(self, jid: str) -> str:
        """Display name of a transport (a server JID has no localpart)."""
        return self._roster_name(jid) or str(jid or "")

    def _track_session_transport(self, jid: str, name: str = "") -> None:
        """List an unknown service JID in the Transports tab for this session."""
        bare = str(jid or "").split("/", 1)[0]
        if not bare or self._client is None:
            return
        if bare in getattr(self, "_transport_jids", set()):
            return
        session = getattr(self, "_session_transports", None)
        if session is None:
            session = self.__dict__.setdefault("_session_transports", set())
        if bare in session:
            return
        self._drop_not_in_roster(bare)
        session.add(bare)
        self._rebuild_transports()

    def _add_session_transport(self, jid: str) -> None:
        """Explicitly add a session service, then classify it in the background."""
        self._begin_explicit_server_add(jid, name=self._transport_name(jid))

    def _sync_not_in_roster(self) -> None:
        """Drop session rows that entered the roster and restore the others.

        A full roster rebuild clears the widget, so unknown session rows must
        be recreated from ``_not_in_roster`` afterwards; otherwise an incoming
        message received before a reconnect would disappear from «Не в списке».
        """
        group = tr("roster_group_not_in_list")
        for jid in list(getattr(self, "_not_in_roster", set())):
            if not self._is_unknown_contact(jid):
                self._drop_not_in_roster(jid)
                continue
            if not any(user.jid == jid and user.group == group
                       for user in self._roster._users):
                self._track_not_in_roster(jid)

    def _classify_bookmarked_conferences(self) -> None:
        """Group bookmarked rooms under Conferences while they are active.

        Only a room we are actually **in**, or one whose bookmark asks for
        auto-join, belongs in the Conferences group.  A plain bookmarked room
        that is not joined must not appear there (e.g. a room with auto-join
        turned off) — and when such a room is also a normal roster contact it
        stays in its own contact group.
        """
        group = tr("roster_group_conferences")
        for room in list(self._bookmarks):
            if room in self._muc_self_nicks or room in self._conference_roster:
                continue
            bookmark = self._bookmarks.get(room) or {}
            if not bool(bookmark.get("autojoin")):
                continue
            # An auto-join bookmark may also exist as a plain roster contact;
            # move it to the Conferences group before the join happens.
            existing = next(
                (user for user in self._roster._users
                 if user.jid == room and user.group != group), None)
            if existing is not None:
                import dataclasses
                moved = dataclasses.replace(existing, group=group)
                self._roster.remove_user(room)
                self._roster.add_user(moved)
                self._roster.sort_and_update()
                self._schedule_roster_repaint()
            self._remember_contact(room, name=self._muc_display_name(room),
                                   groups=[group], is_conference=True)

    def _apply_muji_support(self, room: str) -> None:
        """Enable the MUC tab's call menu when aiortc is available.

        Called on every path that opens a MUC tab (manual join, server
        auto-join, roster open) so an auto-joined room's call button is never
        left disabled.
        """
        available = bool(getattr(getattr(self._client, "rtp_calls", None),
                                 "available", False))
        self._chat_window.set_muji_support(room, available)
        self._sync_muji_indicator(room)

    def _sync_muji_indicator(self, room: str) -> None:
        """Update the MUC tab's call button to reflect a live conference.

        The button stays lit while anyone in the room (ourselves or other
        participants) has an active conference; it goes dark when the last
        participant leaves.
        """
        confs = getattr(getattr(self._client, "muji", None), "conferences", {})
        conf = confs.get(room)
        active = False
        video = False
        if conf is not None:
            self_nick = self._muc_self_nicks.get(room, "")
            active = bool(conf.joined) or any(
                nick != self_nick for nick in conf.participants)
            video = self._muji_has_video(room)
        self._chat_window.set_muji_active(room, active, video)

    def _muc_affiliation(self, room: str) -> str:
        """Our own affiliation in *room* (empty when unknown)."""
        nick = self._muc_self_nicks.get(room, "")
        user = self._muc_users.get(room, {}).get(nick, {})
        return str(user.get("affiliation", "") or "")

    def _apply_muc_admin(self, room: str) -> None:
        """Enable the room-management button for owners/admins."""
        self._chat_window.set_muc_admin(
            room, self._muc_affiliation(room) in ("owner", "admin"))
        self._apply_muc_moderation(room)
        self._apply_voice_request(room)

    def _can_moderate_room(self, room: str) -> bool:
        """True when we are a moderator/owner/admin of *room* (XEP-0425)."""
        info = self._participant_info(room,
                                      self._muc_self_nicks.get(room, ""))
        return (info.get("role") == "moderator"
                or info.get("affiliation") in ("owner", "admin"))

    @staticmethod
    def _room_is_moderated(features) -> bool:
        """True when the room advertises a members-only/moderated policy."""
        feats = features or set()
        return bool(feats & {
            "muc_membersonly", "muc_moderated",
            "http://jabber.org/protocol/muc#membersonly",
            "http://jabber.org/protocol/muc#moderated",
        })

    def _apply_voice_request(self, room: str) -> None:
        """Show 'Ask for voice' when we are a visitor in a moderated room."""
        own = self._participant_info(room, self._muc_self_nicks.get(room, ""))
        is_visitor = own.get("role") == "visitor"
        moderated = self._room_is_moderated(self._muc_room_features.get(room))
        self._chat_window.set_voice_request(
            room, visible=is_visitor and moderated,
            enabled=is_visitor and moderated)

    def _on_voice_requested(self, room: str) -> None:
        """Send a XEP-0045 §7.13 voice request to *room*."""
        if self._client:
            self._client.request_voice(room)

    def _apply_muc_moderation(self, room: str) -> None:
        """Offer the XEP-0425 moderation action when the room supports it."""
        if self._client is None:
            return
        if not self._can_moderate_room(room):
            self._chat_window.set_moderation_enabled(room, False)
            return
        resolved = self._muc_moderation.get(room)
        if resolved is None:
            if room not in self._muc_moderation_pending:
                self._muc_moderation_pending.add(room)
                self._start_task(self._refresh_muc_moderation(room))
            return
        self._chat_window.set_moderation_enabled(room, bool(resolved))

    async def _refresh_muc_moderation(self, room: str) -> None:
        supported = False
        if self._client is not None:
            try:
                supported = bool(
                    await self._client.room_supports_moderation(room))
            except Exception:
                logger.debug("Moderation discovery for %s failed", room,
                             exc_info=True)
        self._muc_moderation_pending.discard(room)
        self._muc_moderation[room] = supported
        if self._can_moderate_room(room):
            self._chat_window.set_moderation_enabled(room, supported)

    def _on_muc_config_requested(self, room: str) -> None:
        """Open (or raise) the room-management dialog for *room*."""
        if self._client is None:
            return
        dialog = self._muc_config_dialogs.get(room)
        if dialog is not None:
            dialog.raise_()
            dialog.activateWindow()
            return
        from stanza_im.ui.muc_config_dialog import MucConfigDialog
        can_configure = self._muc_affiliation(room) == "owner"
        dialog = MucConfigDialog(self._client, room,
                                 can_configure=can_configure, parent=self,
                                 actor_affiliation=self._muc_affiliation(room))
        self._muc_config_dialogs[room] = dialog
        dialog.room_destroyed.connect(self._on_room_destroyed)
        dialog.finished.connect(
            lambda *_, r=room: self._muc_config_dialog_closed(r))
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _muc_config_dialog_closed(self, room: str) -> None:
        dialog = self._muc_config_dialogs.pop(room, None)
        if dialog is not None:
            dialog.deleteLater()
        self._apply_muc_admin(room)

    def _join_muc(self, room: str, nick: str, password: str = "",
                   save_bookmark: bool = False, bookmark_name: str = "",
                   autojoin: bool = False, server: str = "",
                   create_opts: dict | None = None):
        if not self._client:
            return
        if server and "@" not in room:
            room = f"{room}@{server}"
        if create_opts is not None:
            self._muc_create_opts[room] = dict(create_opts)
        display_name = self._muc_display_name(room)
        is_new = not self._chat_window.has_chat(room)
        if is_new:
            self._chat_window.open_groupchat(room, nick, display_name)
            # Do not push a local history page into a QWebEngineView that is
            # still loading while the join response is in flight.  The history
            # is loaded once ``muc_joined`` arrives (the page is ready then).
            self._muc_history_pending.add(room)
        self._muc_self_nicks[room] = nick
        self._muc_base_nicks[room] = nick
        self._muc_join_tries[room] = 0
        self._muc_joined.discard(room)
        self._muc_join_grace.pop(room, None)
        self._muc_users.setdefault(room, {})[nick] = {
            "nick": nick, "show": "online", "status": "",
            "role": "", "affiliation": "",
        }
        self._client.join_muc(room, nick, password=password, save_bookmark=False)
        self._apply_muji_support(room)
        self._apply_muc_admin(room)
        if save_bookmark:
            self._start_task(self._client.save_bookmark(
                room, nick, password, autojoin=autojoin, name=bookmark_name))
        chat = self._chat_window.get_chat(room)
        if chat:
            chat.set_self_nick(nick)
            chat.update_muc_users(list(self._muc_users[room].values()),
                                  self_nick=nick)
            from stanza_im.include.utils import format_time
            chat.add_status(f"Joined as {nick}", format_time())
            chat.set_bookmarked(room in self._bookmarks)
        self._request_vcard(room, force=True)
        self._client.get_muc_info(room)
        self._sync_conference_roster(room)

    def _on_muc_leave(self, room: str):
        try:
            if self._client:
                self._client.leave_muc(room)
        except Exception:  # noqa: BLE001 - never lose the UI cleanup
            logger.debug("Could not leave MUC %s cleanly", room,
                         exc_info=True)
        self._muc_users.pop(room, None)
        self._muc_room_features.pop(room, None)
        self._muc_moderation.pop(room, None)
        self._muc_moderation_pending.discard(room)
        self._muc_self_nicks.pop(room, None)
        self._muc_names.pop(room, None)
        self._muc_vcard_names.pop(room, None)
        self._muc_avatar_paths.pop(room, None)
        self._muc_join_tries.pop(room, None)
        self._muc_autojoin_tries.pop(room, None)
        self._muc_joined.discard(room)
        self._muc_join_grace.pop(room, None)
        self._muc_base_nicks.pop(room, None)
        self._muc_create_opts.pop(room, None)
        self._muc_history_pending.discard(room)
        if self._client:
            self._client.autojoin_rooms.discard(room)
        if room in self._conference_roster:
            self._roster.remove_user(room)
            self._conference_roster.discard(room)
            self._schedule_roster_repaint()
        from stanza_im.core import history
        history.close(room)
        self._clear_inactive_conference_unread(
            room, clear_autojoin=True, force=True)

    def _on_leave_conference(self, room: str):
        if not self._confirm_muc_leave(room):
            return
        self._on_muc_leave(room)
        self._chat_window.close_chat(room)

    def _confirm_muc_leave(self, room: str) -> bool:
        """Ask before leaving a MUC when the preference is enabled."""
        if self._shutting_down or not self._config.chat.muc_confirm_leave:
            return True
        # Show over the conference (the chat window), not the roster.
        box = QtWidgets.QMessageBox(self._chat_dialog_parent())
        box.setIcon(QtWidgets.QMessageBox.Icon.Question)
        box.setWindowTitle(tr("muc_leave"))
        box.setText(tr("muc_leave_confirm",
                       room=self._muc_display_name(room)))
        ok = box.addButton(tr("dialog_ok"),
                           QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        box.addButton(tr("dialog_cancel"),
                      QtWidgets.QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(ok)
        box.exec()
        return box.clickedButton() is ok

    def _should_minimize_muc(self, room: str) -> bool:
        """Auto-joined MUCs stay out of the chat window on startup."""
        client = self._client
        if not client or not self._config.chat.muc_minimize_startup:
            return False
        return room in getattr(client, "autojoin_rooms", set())

    def _on_muc_session_reset(self, rooms):
        """A new XMPP session invalidated every old MUC membership.

        Clear the stale occupant lists immediately; the restored joins
        repopulate only the occupants the server reports now.
        """
        for room in list(rooms or []):
            self._muc_users.pop(room, None)
            self._muc_joined.discard(room)
            self._muc_join_grace.pop(room, None)
            self._muc_join_tries.pop(room, None)
            self._muc_autojoin_tries.pop(room, None)
            self._muc_user_nick_change_from.pop(room, None)
            self._muc_moderation.pop(room, None)
            self._muc_moderation_pending.discard(room)
            chat = self._chat_window.get_chat(room)
            if chat is not None:
                nick = self._muc_self_nicks.get(room, "")
                chat.update_muc_users([], self_nick=nick)
                self._apply_muc_admin(room)
        if rooms:
            logger.debug("MUC[reset] cleared %d restored room(s)",
                         len(list(rooms)))

    def _on_muc_send_failed(self, room: str, condition: str = "",
                            count: int = 1):
        try:
            count = max(1, int(count or 1))
        except (TypeError, ValueError):
            count = 1
        chat = self._chat_window.get_chat(room)
        if chat is None:
            return
        from stanza_im.include.utils import format_time
        chat.add_status(tr("muc_send_failed", count=count,
                           reason=str(condition or "not-joined")),
                        format_time())

    def _drop_queued_muc_messages(self, room: str, condition: str = "") -> None:
        client = self._client
        drop = getattr(client, "drop_muc_outbox", None)
        if callable(drop):
            try:
                drop(room, condition)
            except Exception:
                logger.debug("Could not drop MUC outbox for %s", room,
                             exc_info=True)

    @staticmethod
    def _muc_join_occupant(occ):
        """Normalize one join occupant entry to ``(nick, rich_fields)``."""
        if isinstance(occ, dict):
            info = dict(occ)
            return str(info.get("nick") or ""), info
        if isinstance(occ, str):
            return occ, {}
        if isinstance(occ, (tuple, list)) and occ:
            nick = str(occ[0] or "")
            info = (dict(occ[1]) if len(occ) > 1
                    and isinstance(occ[1], dict) else {})
            return nick, info
        try:
            frm = str(occ["from"])
        except Exception:  # noqa: BLE001 - plain string/object fallback
            return str(occ or ""), {}
        nick = frm.split("/", 1)[1] if "/" in frm else frm
        info: dict = {}
        for key in ("show", "status"):
            try:
                info[key] = str(occ[key] or "")
            except Exception:  # noqa: BLE001
                pass
        try:
            muc = occ["muc"]
            info["role"] = str(muc.get("role", "") or "")
            info["affiliation"] = str(muc.get("affiliation", "") or "")
            item = muc["item"]
            if item is not None:
                info["real_jid"] = str(item.get("jid", "") or "")
        except Exception:  # noqa: BLE001
            pass
        return nick, info

    def _muc_join_user(self, room: str, nick: str, occ_info: dict,
                       previous: dict, live: dict) -> dict:
        """Build one fresh join occupant while keeping rich presence/cache."""
        previous = previous if isinstance(previous, dict) else {}
        occ_info = occ_info if isinstance(occ_info, dict) else {}
        live = live if isinstance(live, dict) else {}
        entry = dict(previous)
        entry["nick"] = nick
        source = live if live else occ_info
        for key in ("show", "status", "role", "affiliation"):
            if key in source:
                entry[key] = str(source.get(key) or "")
            elif key in occ_info:
                entry[key] = str(occ_info.get(key) or "")
            else:
                entry[key] = str(previous.get(key) or "")
        if not entry.get("show"):
            entry["show"] = "online"
        entry["real_jid"] = str(
            live.get("real_jid") or occ_info.get("real_jid")
            or previous.get("real_jid") or "")
        for key in ("caps_node", "caps_ver", "caps_hash", "occupant_id",
                    "client", "client_version", "client_os", "client_tzo",
                    "photo_hash"):
            value = live.get(key)
            if value in (None, ""):
                value = occ_info.get(key)
            if value in (None, ""):
                value = previous.get(key)
            entry[key] = value if value not in (None, "") else ""
        hats = live.get("hats") or occ_info.get("hats") or previous.get("hats")
        entry["hats"] = list(hats or [])
        avatar_file, avatar_jid = self._muc_cached_avatar(
            room, nick, previous)
        if not avatar_file and entry["real_jid"]:
            bare = entry["real_jid"].split("/", 1)[0]
            if bare and has_avatar(bare):
                avatar_file = avatar_path(bare)
                avatar_jid = bare
        entry["avatar_path"] = avatar_file
        entry["avatar_jid"] = avatar_jid
        entry["status_updated"] = (
            previous.get("status_updated")
            or time.strftime("%Y-%m-%d %H:%M:%S"))
        return entry

    def _on_muc_joined(self, room: str, subject: str, occupants,
                       created: bool = False):
        self._muc_join_tries.pop(room, None)
        self._muc_autojoin_tries.pop(room, None)
        self._muc_user_nick_change_from.pop(room, None)
        self._muc_joined.add(room)
        self._muc_join_grace[room] = time.monotonic()
        # A room we just created is configured to the requested options; an
        # already existing room is left untouched (XEP-0045 code 201).
        opts = self._muc_create_opts.pop(room, None)
        if created and opts is not None:
            self._start_task(self._apply_created_room_config(room, opts))
        elif opts is not None:
            logger.debug("Room %s already existed; skipping config", room)
        if room not in self._muc_self_nicks:
            info = self._client.groupchats.get(room) if self._client else None
            nick = info.nick if info else (
                self._client.jid_str.split("@", 1)[0]
                if self._client else "")
            self._muc_self_nicks[room] = nick
        minimized = self._should_minimize_muc(room)
        pending_history = room in self._muc_history_pending
        self._muc_history_pending.discard(room)
        history_started = False
        chat = self._chat_window.get_chat(room)
        if not chat and not minimized:
            chat = self._chat_window.open_groupchat(
                room, self._muc_self_nicks[room],
                self._muc_display_name(room))
            # Restore an unread room from its read anchor (and place the
            # separator / rebuild the @ list) instead of loading an anchor-less
            # tail that would look read.
            anchor = self._restore_anchor_for(room)
            if anchor:
                chat.set_restore_anchor(anchor)
            self._load_history(room, anchor, background=True)
            history_started = True
            self._request_vcard(room, force=True)
        if (chat and not history_started and not chat._history):
            anchor = self._restore_anchor_for(room)
            logger.debug("MUC[history] room=%s anchor=%r",
                         room, anchor)
            if anchor:
                chat.set_restore_anchor(anchor)
            self._load_history(room, anchor)
        self._apply_muji_support(room)
        self._apply_muc_admin(room)
        self._apply_omemo_support(room)
        # A join always starts a fresh occupant list.  Never keep participants
        # absent from the new membership (the server sends no unavailable
        # presences for people who vanished while offline), but merge rich
        # presence and avatar state for nicks that are still present: initial
        # presences arrive before the self-presence that triggers this event.
        previous_users = self._muc_users.get(room, {})
        if not isinstance(previous_users, dict):
            previous_users = {}
        live_users: dict = {}
        if self._client is not None:
            gi = self._client.groupchats.get(room)
            if gi is not None and isinstance(getattr(gi, "users", None), dict):
                live_users = gi.users
        ordered: list[tuple[str, dict]] = []
        seen: set[str] = set()
        for occ in occupants or []:
            nick, occ_info = self._muc_join_occupant(occ)
            if not nick or nick in seen:
                continue
            seen.add(nick)
            ordered.append((nick, occ_info))
        for nick in live_users:
            nick = str(nick or "")
            if not nick or nick in seen:
                continue
            seen.add(nick)
            ordered.append((nick, {}))
        users: dict[str, dict] = {}
        self._muc_users[room] = users
        for nick, occ_info in ordered:
            users[nick] = self._muc_join_user(
                room, nick, occ_info,
                previous_users.get(nick) or {},
                live_users.get(nick) or {})
        if chat:
            self_nick = self._muc_self_nicks.get(room, "")
            chat.set_self_nick(self_nick)
            chat.update_muc_users(list(users.values()), self_nick=self_nick)
            subjects = (self._client.get_muc_subjects(room)
                        if self._client else [])
            if not subjects and subject:
                subjects = [("", subject)]
            chat.set_subject(subjects)
            self._chat_window.set_chat_title(
                room, self._muc_display_name(room))
            chat.set_bookmarked(room in self._bookmarks)
            features = self._muc_room_features.get(room)
            if features is not None:
                chat.set_server_archive_available(
                    "urn:xmpp:mam:2" in features)
        if self._client:
            # Join-time card resolution goes through the cache-first, rate
            # limited participant queue: a 200-occupant room used to fire one
            # vCard IQ per occupant in a burst.
            for nick in users:
                self._client.queue_participant_vcard(room, nick)
            self._client.get_muc_info(room)
        self._sync_conference_roster(room)
        autojoin = (self._client is not None
                    and room in getattr(self._client, "autojoin_rooms", set()))
        self._schedule_mds_reconcile(room, force=autojoin)

    async def _apply_created_room_config(self, room: str, opts: dict) -> None:
        """Apply the "create conference" options to a room we just created."""
        if not self._client:
            return
        values = self._client.muc_creation_values(opts)
        try:
            await self._client.muc_set_config(room, values)
        except Exception as exc:
            logger.warning("Could not configure new room %s: %s", room, exc)
            self._tray.show_message(
                APP_NAME, tr("conference_create_error", error=str(exc)))
            return
        name = str(opts.get("name") or "").strip()
        if name:
            self._muc_names[room] = name
            from stanza_im.core import muc_info
            muc_info.update(room, name=name)
            self._apply_muc_name(room)

    @staticmethod
    def _muc_subject_text(subjects) -> str:
        """The preferred default topic text from ``(lang, text)`` variants."""
        default = next(
            (str(text or "") for lang, text in (subjects or [])
             if not lang and str(text or "").strip()), "")
        if not default:
            default = next(
                (str(text or "") for _lang, text in (subjects or [])
                 if str(text or "").strip()), "")
        return default.strip()

    def _on_muc_subject_changed(self, room: str, subjects,
                                actor: str = "", changed: bool = False):
        default = self._muc_subject_text(subjects)
        if self._client:
            gi = self._client.groupchats.get(room)
            if gi:
                gi.subject = default
        chat = self._chat_window.get_chat(room)
        if not chat:
            return
        chat.set_subject(subjects)
        if not changed:
            return
        # Suppress join-time initial subject announcements as "X changed
        # topic"; a real change after the grace window is shown in the chat.
        if (room not in self._muc_joined
                or time.monotonic()
                - self._muc_join_grace.get(room, 0.0) < _MUC_JOIN_GRACE_S):
            return
        from stanza_im.include.utils import escape_html
        actor_text = escape_html(str(actor or "").strip()).replace("\n", " ")
        if default:
            subject_html = escape_html(default).replace("\n", "<br>")
            if actor_text:
                text = tr("muc_subject_changed", nick=actor_text,
                          subject=subject_html)
            else:
                text = tr("muc_subject_changed_unknown",
                          subject=subject_html)
        elif actor_text:
            text = tr("muc_subject_cleared", nick=actor_text)
        else:
            text = tr("muc_subject_cleared_unknown")
        chat.add_status(text, time.strftime("%H:%M:%S"))

    def _on_muc_subject_failed(self, room: str, condition: str = "",
                               text: str = "") -> None:
        reason = str(text or condition or "").strip() or tr("muc_subject_failed")
        logger.info("MUC subject change failed for %s: %s (%s)",
                    room, condition, text)
        chat = self._chat_window.get_chat(room)
        if not chat:
            return
        from stanza_im.include.utils import escape_html
        reason_html = escape_html(reason).replace("\n", " ")
        chat.add_status(tr("muc_subject_change_failed", error=reason_html),
                        time.strftime("%H:%M:%S"))

    def _schedule_muc_nick_retry(self, room: str) -> bool:
        """Re-join a busy nick with more underscores; False when exhausted."""
        client = self._client
        if not client:
            return False
        tries = self._muc_join_tries.get(room, 0)
        if tries >= 2:
            return False
        if room not in self._muc_base_nicks:
            gi = client.groupchats.get(room)
            base = gi.nick if gi else ""
            self._muc_base_nicks[room] = base or client.jid_str.split("@", 1)[0]
        base = self._muc_base_nicks.get(room, "")
        if not base:
            return False
        tries += 1
        self._muc_join_tries[room] = tries
        new_nick = base + "_" * tries
        gi = client.groupchats.get(room)
        password = gi.password if gi else ""
        client.join_muc(room, new_nick, password=password)
        self._update_muc_self_nick(room, new_nick)
        return True

    def _update_muc_self_nick(self, room: str, nick: str,
                              status_key: str = "muc_nick_retrying") -> None:
        old = self._muc_self_nicks.get(room, "")
        self._muc_self_nicks[room] = nick
        users = self._muc_users.setdefault(room, {})
        if old and old != nick and old in users:
            entry = users.pop(old)
            entry["nick"] = nick
            users[nick] = entry
        chat = self._chat_window.get_chat(room)
        if not chat:
            return
        chat.set_self_nick(nick)
        chat.update_muc_users(list(users.values()), self_nick=nick)
        from stanza_im.include.utils import format_time
        chat.add_status(tr(status_key, nick=nick), format_time())

    def _on_nick_change(self, room: str, nick: str):
        """Handle the /nick command in a conference (rejoin with new nick)."""
        client = self._client
        chat = self._chat_window.get_chat(room)
        if not client:
            return
        from stanza_im.include.utils import format_time
        now = format_time()
        if room not in self._muc_self_nicks:
            if chat:
                chat.add_status(tr("muc_nick_not_in_room"), now)
            return
        new_nick = (nick or "").strip()
        # XEP-0045 §17.1: a room nickname is a resourcepart — it must be
        # non-empty (not invisible), may contain "@", "\" and spaces, but no
        # control characters, no "/" (the resource separator) and no more
        # than 1023 UTF-8 bytes (RFC 7622).
        if (not new_nick
                or any(not c.isprintable() for c in new_nick)
                or "/" in new_nick
                or len(new_nick.encode("utf-8")) > 1023):
            if chat:
                chat.add_status(tr("muc_nick_invalid"), now)
            return
        current = self._muc_self_nicks.get(room, "")
        if new_nick == current:
            if chat:
                chat.add_status(tr("muc_nick_same", nick=new_nick), now)
            return
        if room in self._muc_user_nick_change_from:
            return
        self._muc_user_nick_change_from[room] = current
        gi = client.groupchats.get(room)
        password = gi.password if gi else ""
        client.join_muc(room, new_nick, password=password)
        self._update_muc_self_nick(room, new_nick, status_key="muc_nick_changed")

    def _schedule_autojoin_retry(self, room: str, condition: str) -> bool:
        """Re-join an auto-joined room after a transient failure."""
        if condition not in _MUC_TRANSIENT_JOIN_ERRORS:
            return False
        client = self._client
        if client is None or room not in getattr(client, "autojoin_rooms", set()):
            return False
        tries = self._muc_autojoin_tries.get(room, 0)
        if tries >= len(_MUC_AUTOJOIN_RETRY_DELAYS):
            return False
        delay = _MUC_AUTOJOIN_RETRY_DELAYS[tries]
        self._muc_autojoin_tries[room] = tries + 1
        logger.info("Auto-join retry %d for %s in %ds", tries + 1, room, delay)
        QtCore.QTimer.singleShot(
            int(delay * 1000), lambda r=room: self._retry_muc_join(r))
        return True

    def _retry_muc_join(self, room: str) -> None:
        client = self._client
        if client is None or room not in getattr(client, "autojoin_rooms", set()):
            return
        gi = client.groupchats.get(room)
        if gi is not None:
            active = getattr(client, "muc_join_active", None)
            if gi.joined or (callable(active) and active(room)):
                return
        nick = (self._muc_self_nicks.get(room)
                or (gi.nick if gi else "")
                or client.jid_str.split("@", 1)[0])
        if not nick:
            return
        client.join_muc(room, nick, password=gi.password if gi else "",
                        save_bookmark=False)

    def _on_muc_join_error(self, room: str, condition: str, code: str):
        if condition == "conflict" and room in self._muc_user_nick_change_from:
            old = self._muc_user_nick_change_from.pop(room)
            self._update_muc_self_nick(room, old, status_key="muc_nick_busy")
            return
        if condition == "conflict" and self._config.chat.muc_auto_nick:
            if self._schedule_muc_nick_retry(room):
                return
            self._drop_queued_muc_messages(room, condition)
            self._muc_join_tries.pop(room, None)
            self._muc_base_nicks.pop(room, None)
            chat = self._chat_window.get_chat(room)
            if chat:
                from stanza_im.include.utils import format_time
                chat.add_status(tr("muc_nick_conflict_give_up"),
                                format_time())
            return
        if condition in _MUC_AUTH_JOIN_ERRORS:
            self._drop_queued_muc_messages(room, condition)
            self._abort_muc_join(room, condition)
            return
        if self._schedule_autojoin_retry(room, condition):
            return
        self._drop_queued_muc_messages(room, condition)
        client = self._client
        if (client is not None
                and room in getattr(client, "autojoin_rooms", set())
                and room not in self._muc_joined):
            # The last auto-join attempt failed: the room is not running, so
            # its restored unread must not keep the tray blinking.
            self._clear_inactive_conference_unread(
                room, clear_autojoin=True, force=True)
        chat = self._chat_window.get_chat(room)
        if not chat:
            return
        from stanza_im.include.utils import format_time
        message = (tr("muc_join_waiting") if condition == "timeout"
                   else tr("muc_join_failed", reason=condition or code))
        chat.add_status(message, format_time())

    def _on_muc_join_banned(self, room: str, reason: str = "",
                            actor: str = "") -> None:
        """The server refused entry because we are banned from the room."""
        from stanza_im.include.utils import escape_html, format_time
        self._drop_queued_muc_messages(room, "banned")
        client = self._client
        if client is not None:
            task = getattr(client, "_muc_join_tasks", {}).get(room)
            if task is not None and not task.done():
                task.cancel()
        reason_text = str(reason or "").strip().replace("\n", " ")
        html_text = tr("muc_self_banned", room=escape_html(room))
        plain_text = tr("muc_self_banned", room=room)
        if reason_text:
            html_text += f" ({escape_html(reason_text)})"
            plain_text += f" ({reason_text})"
        autojoin = bool(client is not None and room in getattr(
            client, "autojoin_rooms", set()))
        chat = self._chat_window.get_chat(room)
        if chat is not None and not autojoin:
            chat.add_status(html_text, format_time())
        self._muc_autojoin_tries.pop(room, None)
        self._muc_user_nick_change_from.pop(room, None)
        if client is not None:
            client.autojoin_rooms.discard(room)
        self._drop_room_ui(room,
                           close_chat=bool(autojoin or chat is None))
        if autojoin:
            self._tray.show_message(APP_NAME, plain_text)
            if self._config.notifications.osd_enabled:
                self._osd.show(self._menu_icon("info.svg"), APP_NAME,
                               plain_text)
        elif chat is None:
            QtWidgets.QMessageBox.warning(self._chat_dialog_parent(),
                                          APP_NAME, plain_text)

    def _on_groupchat_presence_error(self, room: str, nick: str,
                                     condition: str) -> None:
        """An error presence for our own occupant — abort a failed join.

        Covers servers that reject the join with an error presence that the
        join task does not surface as ``muc_join_error``.
        """
        self_nick = self._muc_self_nicks.get(room)
        if not self_nick or nick != self_nick:
            return
        if room in self._muc_joined:
            return
        self._abort_muc_join(room, condition or "error")

    def _drop_room_ui(self, room: str, close_chat: bool = False) -> None:
        """Forget every piece of per-room UI state (a join failure/destroy)."""
        self._muc_users.pop(room, None)
        self._muc_self_nicks.pop(room, None)
        self._muc_base_nicks.pop(room, None)
        self._muc_joined.discard(room)
        self._muc_join_grace.pop(room, None)
        self._muc_join_tries.pop(room, None)
        self._muc_create_opts.pop(room, None)
        self._muc_history_pending.discard(room)
        self._muc_names.pop(room, None)
        self._muc_vcard_names.pop(room, None)
        self._muc_avatar_paths.pop(room, None)
        self._muc_room_features.pop(room, None)
        self._muc_moderation.pop(room, None)
        self._muc_moderation_pending.discard(room)
        if room in self._conference_roster:
            self._roster.remove_user(room)
            self._conference_roster.discard(room)
            self._schedule_roster_repaint()
        if close_chat and self._chat_window.has_chat(room):
            self._chat_window.close_chat(room)
        self._clear_inactive_conference_unread(
            room, clear_autojoin=True, force=True)

    def _on_muc_destroyed(self, room: str, reason: str = "",
                          alternate: str = "") -> None:
        """A room was destroyed by its owner: report it, keep the tab."""
        if room in self._muc_destroying:
            return  # our own delete already cleaned up
        self._muc_destroyed_seen.add(room)
        text = (tr("muc_destroyed_status", room=room, reason=reason)
                if reason else tr("muc_destroyed_status_noreason", room=room))
        chat = self._chat_window.get_chat(room)
        if chat is not None:
            # Keep the conversation open so the reason stays readable.
            chat.add_status(text, time.strftime("%H:%M:%S"))
        self._drop_room_ui(room, close_chat=False)
        self._muc_autojoin_tries.pop(room, None)
        if self._config.notifications.osd_enabled:
            self._osd.show(self._menu_icon("muc.svg"),
                           tr("muc_destroyed_title"), text)

    def _on_room_destroyed(self, room: str) -> None:
        """The owner destroyed the room from our own management dialog."""
        self._muc_destroying.add(room)
        try:
            self._drop_room_ui(room, close_chat=True)
            self._muc_autojoin_tries.pop(room, None)
        finally:
            self._muc_destroying.discard(room)
        if room in self._muc_destroyed_seen:
            # The server's destroy presence already showed the notice.
            self._muc_destroyed_seen.discard(room)
            return
        text = tr("muc_destroyed_own", room=room)
        if self._config.notifications.osd_enabled:
            self._osd.show(self._menu_icon("muc.svg"),
                           tr("muc_destroyed_title"), text)

    def _abort_muc_join(self, room: str, condition: str) -> None:
        """A permanent join rejection: report it and drop the room entirely.

        We were never actually in the room (members-only / banned), so the
        optimistic tab and pseudo-occupant are removed instead of looking like
        a joined empty room; the user has to be added to rejoin.
        """
        self._drop_queued_muc_messages(room, condition)
        # Stop the pending join wait so it neither blocks nor reports a late
        # timeout after we have already aborted.
        if self._client is not None:
            task = getattr(self._client, "_muc_join_tasks", {}).get(room)
            if task is not None and not task.done():
                task.cancel()
        self._drop_room_ui(room, close_chat=True)
        message = tr("muc_join_cannot_join", room=room)
        if self._client is not None and room in getattr(
                self._client, "autojoin_rooms", set()):
            # A background auto-join: a balloon/OSD is less intrusive.
            self._tray.show_message(APP_NAME, message)
            self._osd.show(self._menu_icon("info.svg"), APP_NAME, message)
        else:
            QtWidgets.QMessageBox.warning(self._chat_dialog_parent(),
                                          APP_NAME, message)

    def _on_captcha_challenge(self, jid: str, form, oob: str = "",
                              body: str = ""):
        """A XEP-0158 CAPTCHA challenge arrived — prompt the user."""
        if jid in self._captcha_dialogs:
            dialog = self._captcha_dialogs[jid]
            dialog.raise_()
            dialog.activateWindow()
            return
        from stanza_im.ui.captcha_dialog import CaptchaDialog
        dialog = CaptchaDialog(
            self._client, jid, form, oob=oob, body=body,
            media_service=getattr(self, "_media_service", None),
            parent=self._chat_dialog_parent())
        self._captcha_dialogs[jid] = dialog

        def _finished(result: int, _jid=jid, _dlg=dialog):
            self._captcha_dialogs.pop(_jid, None)
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            # A CAPTCHA-protected room rejected the join until the challenge
            # was answered; retry it when no join task is still pending.
            room = _jid.split("/")[0]
            client = self._client
            if client is None:
                return
            task = client._muc_join_tasks.get(room)
            if task is not None and not task.done():
                return
            gi = client.groupchats.get(room)
            if gi is not None and not gi.joined and gi.nick:
                self._join_muc(room, gi.nick, password=gi.password)

        dialog.finished.connect(_finished)
        self._place_dialog_over(dialog, self._chat_dialog_parent())
        dialog.open()

    def _on_muc_info_received(self, room: str, name: str, features=None):
        if features is not None:
            self._muc_room_features[room] = set(features)
            self._apply_voice_request(room)
            chat = (self._chat_window.get_chat(room)
                    if self._chat_window is not None else None)
            if chat is not None:
                chat.set_server_archive_available(
                    "urn:xmpp:mam:2" in features)
        if room in self._muc_self_nicks and name:
            self._muc_names[room] = name
            self._apply_muc_name(room)

    def _muc_display_name(self, room: str, preferred: str = "") -> str:
        # The bookmark name is the user's explicit label and wins in both
        # modes.
        bookmark = (self._bookmarks.get(room) or {}).get("name", "") or ""
        if bookmark and bookmark != room:
            return bookmark
        if (getattr(self._config.chat, "muc_name_source", "from_name")
                == "from_vcard"):
            info = self._muc_vcard_names.get(room, {})
            if isinstance(info, dict):
                vcard_name = info.get("fn") or info.get("nickname") or ""
            else:                      # tolerate older string state
                vcard_name = info or ""
            if vcard_name:
                return vcard_name
        return (preferred or self._muc_names.get(room, "")
                or room.split("@", 1)[0])

    def _apply_muc_name(self, room: str) -> None:
        """Refresh a room's tab title and roster row from its name source."""
        if room not in self._muc_self_nicks:
            return
        self._chat_window.set_chat_title(room, self._muc_display_name(room))
        self._sync_conference_roster(room)

    def _refresh_muc_names(self) -> None:
        for room in list(self._muc_self_nicks):
            self._apply_muc_name(room)

    def _chat_options(self) -> dict:
        """Chat options with the renderer chosen at application startup.

        ``chat.renderer`` changes are saved for the next restart, so a live
        Python/WebEngine mode change can never be mixed into open tabs.
        """
        options = dict(self._config.chat)
        options["renderer"] = getattr(
            self, "_active_chat_renderer",
            str(getattr(self._config.chat, "renderer", "webengine")
                or "webengine"))
        return options

    def _media_preview_mode(self) -> str:
        """The effective media-preview mode (renderer/web-engine aware).

        QML renders previews itself, so it follows ``chat.media_preview``
        even when WebEngine is disabled.  For the WebEngine renderer,
        ``webengine_mode`` = ``off``/``no_preview`` disables previews and
        ``full`` follows ``chat.media_preview``.
        """
        renderer = (getattr(self, "_active_chat_renderer", "")
                    or str(getattr(self._config.chat, "renderer",
                                   "webengine") or "webengine"))
        if str(renderer).strip().lower() == "qml":
            return str(getattr(self._config.chat, "media_preview", "images")
                       or "images")
        if not webengine_available():
            return "none"
        mode = str(getattr(self._config.performance, "webengine_mode",
                           "full") or "full")
        return ("none" if mode == "no_preview"
                else self._config.chat.media_preview)

    def _roster_tooltip(self, jid: str) -> tuple[str, str | None]:
        """Build the roster contact/conference tooltip (html, avatar path)."""
        from stanza_im.include.utils import escape_html
        from stanza_im.ui.resource_tree import resource_tree_html
        if not self._client:
            return "", None
        # A conference private-message row is keyed by ``room/nick``.  Resolving
        # that through get_contact() drops the resource and picks the room's
        # avatar, so handle the participant explicitly.
        pm = getattr(self, "_pm_targets", {}).get(jid)
        if pm:
            room, nick = pm
            info = self._participant_info(room, nick)
            name = str(info.get("nick") or nick or jid)
            real_jid = self._participant_real_jid(info)
            avatar = str(info.get("avatar_path") or "")
            if not avatar:
                for key in (jid, str(info.get("avatar_jid") or ""), real_jid):
                    if key and has_avatar(key):
                        avatar = avatar_path(key)
                        break
            lines = [f"<b>{escape_html(name)}</b>"]
            if room:
                lines.append(f"{tr('tooltip_conference_jid')}: "
                             f"{escape_html(room)}")
            if real_jid:
                lines.append(f"{tr('tooltip_real_jid')}: "
                             f"{escape_html(real_jid)}")
            status = str(info.get("show") or "offline")
            lines.append(f"{tr('tooltip_status')}: {escape_html(tr(f'status_{status}'))}")
            if info.get("status"):
                lines.append(escape_html(str(info["status"])).replace("\n", "<br>"))
            return "<br>".join(lines), avatar or None
        is_conf = (jid in self._conference_roster or jid in self._muc_self_nicks)
        if is_conf:
            avatar = self._muc_avatar_paths.get(jid)
            if not avatar:
                contact = self._client.get_contact(jid)
                avatar = getattr(contact, "avatar_path", None)
            name = self._muc_display_name(jid)
            html = (f"<b>{escape_html(name)}</b><br>"
                    f"{tr('tooltip_jid')}: {escape_html(jid)}")
            return html, avatar
        contact = self._client.get_contact(jid)
        name = self._roster_name(jid) or jid.split("@", 1)[0]
        lines = [f"<b>{escape_html(name)}</b>",
                 f"{tr('tooltip_jid')}: {escape_html(jid)}"]
        sub = self._client.subscription(jid)
        if sub in ("none", "to", "from", "both"):
            lines.append(f"{tr('tooltip_subscription')}: "
                         + escape_html(tr(f"privacy_sub_{sub}")))
        # Extended presence (mood/activity/tune/location) sits right below the
        # subscription line, before the per-resource blocks.
        entry = self._client.pep_data.get(jid, {})
        summary = pep.format_summary(entry)
        mood = entry.get("mood") or {}
        activity = entry.get("activity") or {}
        pep_icons = {
            "mood": pep.mood_icon_path(str(mood.get("key") or "")),
            "activity": pep.activity_icon_path(str(
                activity.get("sub") or activity.get("group") or "")),
            "tune": pep.tune_icon_path(),
        }
        for kind, label in (("mood", tr("pep_mood")),
                            ("activity", tr("pep_activity")),
                            ("tune", tr("pep_now_playing")),
                            ("location", tr("pep_location"))):
            value = summary.get(kind)
            if value:
                icon = pep_icons.get(kind, "")
                prefix = (f'<img src="{icon}" width="16" height="16"> '
                          if icon else "")
                lines.append(prefix + f"{label}: {escape_html(value)}")
        # Per-resource blocks (tree): the status icon precedes the resource
        # name and the local time / client / status lines are aligned under the
        # name's first letter (shared with the vCard Status tab).
        resources = sorted(
            contact.resources.items(),
            key=lambda item: (-item[1].get("priority", 0),
                              item[0].casefold()))
        blocks = [{
            "resource": resource,
            "show": info.get("show"),
            "status": info.get("status"),
            "client": info.get("client"),
            "version": info.get("client_version"),
            "tzo": info.get("client_tzo"),
            "caps_node": info.get("caps_node"),
        } for resource, info in resources]
        if blocks:
            if any(not b["client"] or not b["tzo"] for b in blocks):
                self._client.ensure_contact_version(jid)
            lines.append(resource_tree_html(blocks))
        elif contact.status:
            lines.append(tr("tooltip_status") + ": "
                         + escape_html(contact.status).replace("\n", "<br>"))
        return "<br>".join(lines), contact.avatar_path

    def _on_preferences(self):
        dlg = getattr(self, "_prefs_dialog", None)
        if dlg is not None and dlg.isVisible():
            dlg.raise_()
            dlg.activateWindow()
            return
        from stanza_im.ui.preferences import PreferencesDialog
        dlg = PreferencesDialog(self._config, self._theme_factory,
                                osd_manager=self._osd, parent=self,
                                client=self._client,
                                sound_player=self._sounds)
        dlg.settings_applied.connect(self._on_settings_applied)
        dlg.plugins_applied.connect(self._on_plugins_changed)
        dlg.password_changed.connect(self._on_password_changed)
        dlg.register_requested.connect(self._on_create_account)
        dlg.finished.connect(self._on_prefs_finished)
        self._prefs_dialog = dlg
        # Non-modal so the OSD preview stays interactive while it is open.
        dlg.show()

    def _on_prefs_finished(self, _result=None):
        dlg = getattr(self, "_prefs_dialog", None)
        if dlg is not None:
            dlg.finished.disconnect(self._on_prefs_finished)
        self._prefs_dialog = None

    def _on_xml_console(self):
        """Open (or raise) the raw XML console."""
        if self._xml_console is None:
            from stanza_im.ui.xml_console import XmlConsoleDialog
            self._xml_console = XmlConsoleDialog(lambda: self._client, self)
        self._xml_console.show()
        self._xml_console.raise_()
        self._xml_console.activateWindow()

    def _on_pep_manager(self):
        """Open (or raise) the PEP manager dialog."""
        if not self._client:
            return
        if self._pep_manager is None:
            from stanza_im.ui.pep_manager_dialog import PepManagerDialog
            self._pep_manager = PepManagerDialog(
                lambda: self._client, self._start_task, self)
        self._pep_manager.show()
        self._pep_manager.raise_()
        self._pep_manager.activateWindow()
        self._pep_manager.refresh()

    def add_contact_menu_hook(self, hook) -> None:
        """Register a callable ``hook(menu, jid, is_conf)`` for the contact menu."""
        if hook not in self._contact_menu_hooks:
            self._contact_menu_hooks.append(hook)

    def remove_contact_menu_hook(self, hook) -> None:
        try:
            self._contact_menu_hooks.remove(hook)
        except ValueError:
            pass

    def _on_plugins(self):
        """Open the plugin manager; warn about missing saved plugins."""
        from stanza_im.plugins import discover, missing_enabled
        known = discover()
        missing = missing_enabled(self._config, known)
        if missing:
            QtWidgets.QMessageBox.warning(
                self, tr("plugin_manager_title"),
                tr("plugins_missing_warning", plugins=", ".join(missing)))
        if self._plugin_manager is None:
            from stanza_im.ui.plugin_manager_dialog import PluginManagerDialog
            self._plugin_manager = PluginManagerDialog(self._config, self)
            self._plugin_manager.plugins_changed.connect(
                self._on_plugins_changed)
        self._plugin_manager.show()
        self._plugin_manager.raise_()
        self._plugin_manager.activateWindow()

    def _on_plugins_changed(self, enabled_ids: list) -> None:
        self._config.save()
        self._apply_plugins(list(enabled_ids))
        # Keep the two plugin managers (Actions dialog / Preferences page) in
        # sync when either one changes the enabled set.
        view = getattr(self, "_plugin_manager", None)
        if view is not None and hasattr(view, "_widget"):
            view._widget.rebuild()
        prefs = getattr(self, "_prefs_dialog", None)
        widget = getattr(prefs, "_plugin_widget", None)
        if widget is not None:
            widget.rebuild()

    def _apply_plugins(self, enabled_ids: list | None = None) -> None:
        """Activate/deactivate plugins to match *enabled_ids* (live)."""
        from stanza_im.plugins import discover, enabled_ids as _enabled
        known = discover()
        wanted = set(enabled_ids if enabled_ids is not None
                     else _enabled(self._config, known))
        applied = getattr(self, "_applied_plugins", set())
        for plugin in known:
            if plugin.id in wanted and plugin.id not in applied:
                try:
                    plugin.activate(self)
                except Exception:  # noqa: BLE001
                    logger.warning("Plugin %s activation failed", plugin.id,
                                   exc_info=True)
                applied.add(plugin.id)
            elif plugin.id not in wanted and plugin.id in applied:
                try:
                    plugin.deactivate(self)
                except Exception:  # noqa: BLE001
                    logger.warning("Plugin %s deactivation failed", plugin.id,
                                   exc_info=True)
                applied.discard(plugin.id)
        self._applied_plugins = applied
        # Tell the chat views whether the Notes plugin is active (its
        # "Add to notes" message-menu entry).
        self._chat_window.set_notes_enabled(
            bool(getattr(self, "_notes_feature", False)))

    def _on_password_changed(self, new_password: str):
        """Keep the login form in sync after a successful password change."""
        self._login._pw_edit.setText(new_password)

    def _on_create_account(self):
        """Open the XEP-0077 account-registration dialog."""
        from stanza_im.ui.account_registration_dialog import (
            AccountRegistrationDialog)
        dialog = AccountRegistrationDialog(self._config, self)
        dialog.registered.connect(self._on_account_registered)
        show_modeless(dialog)

    def _on_account_registered(self, jid: str, password: str) -> None:
        """Prefill the login form after a successful registration."""
        self._login.prefill(jid, password)
        self._stack.setCurrentIndex(_PAGE_LOGIN)
        self._on_settings_applied()
        prefs = getattr(self, "_prefs_dialog", None)
        if prefs is not None and prefs.isVisible():
            prefs.close()

    # ── Profiles ─────────────────────────────────────────────────

    def _on_profiles(self) -> None:
        """Open the application profile manager."""
        from stanza_im.ui.profiles_dialog import ProfilesDialog
        dialog = ProfilesDialog(self._config, self)
        dialog.activated.connect(self._activate_profile)
        # Profiles may have been created/removed: refresh the login selector
        # once the (non-modal) manager is closed.
        show_modeless(dialog, lambda *_: self._login.refresh_profiles())

    def _on_login_profile_applied(self, jid: str) -> None:
        """A profile was applied on the login screen: select its data dir."""
        profiles.set_active(jid)

    def _open_omemo_devices(self, jid: str) -> None:
        """Open the OMEMO device manager for *jid* (roster context menu)."""
        if self._client is None:
            return
        from stanza_im.ui.omemo_devices_dialog import OmemoDevicesDialog
        dialog = OmemoDevicesDialog(self._client, jid, self)
        self._omemo_views.append(dialog)
        dialog.finished.connect(
            lambda *_: self._forget_omemo_view(dialog))
        show_modeless(dialog)

    def _open_omemo_popup(self, jid: str) -> None:
        """Open the quick OMEMO devices popup (chat shield button)."""
        if (self._client is None
                or not getattr(self._client.omemo, "available", False)):
            return
        from stanza_im.ui.omemo_popup import OmemoPopup
        # Parent the popup to the chat window (not the roster): it opens near
        # the shield button, and the manager it links to should also appear
        # over the chat window, not the roster.
        popup = OmemoPopup(self._client, jid, self._chat_dialog_parent(),
                           anchor=QtGui.QCursor.pos())
        popup.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._omemo_views.append(popup)
        popup.destroyed.connect(lambda *_: self._forget_omemo_view(popup))
        popup.show()

    def _forget_omemo_view(self, view) -> None:
        try:
            self._omemo_views.remove(view)
        except ValueError:
            pass

    def _confirm_profile_switch(self, jid: str) -> bool:
        reply = QtWidgets.QMessageBox.question(
            self, tr("profiles_activate_title"),
            tr("profiles_activate_question", jid=jid),
            QtWidgets.QMessageBox.StandardButton.Ok
            | QtWidgets.QMessageBox.StandardButton.Cancel,
            QtWidgets.QMessageBox.StandardButton.Cancel)
        return reply == QtWidgets.QMessageBox.StandardButton.Ok

    def _activate_profile(self, jid: str) -> None:
        """Switch the active account to the profile *jid*.

        The profile is written to the config, the per-account data directory
        is selected and, when a session is open, the user is asked to confirm
        before the old session is closed and the new account is signed in.  A
        profile without a stored password only fills the login form.
        """
        profile = profiles.get(jid)
        if profile is None:
            return
        connected = (self._client is not None
                     and self._stack.currentIndex() != _PAGE_LOGIN)
        if connected and not self._confirm_profile_switch(jid):
            return
        if connected:
            self._logout()
        profiles.apply_to_config(self._config, profile)
        profiles.set_active(jid)
        self._login.refresh_profiles()
        self._login.prefill(self._config.jid,
                            self._config.password or "")
        if connected and self._config.password:
            self._on_login(self._config.jid, self._config.password,
                           self._config.last_status)
        elif connected:
            # No saved password: stay on the login form, ready to type it.
            self._login._pw_edit.setFocus()

    def _apply_widget_fonts(self) -> None:
        """Apply the menu / tab-bar / selector fonts app-wide (via QSS).

        These widgets are created dynamically all over the app (context menus,
        tab bars, dialog selectors), so an application stylesheet with type
        selectors is the only practical way to reach them all.
        """
        app = QtWidgets.QApplication.instance()
        if app is None:
            return
        appearance = self._config.appearance
        rules = []
        for selectors, family, size in (
                ("QMenuBar, QMenu",
                 getattr(appearance, "menu_font", ""),
                 getattr(appearance, "menu_font_size", 0)),
                ("QTabBar",
                 getattr(appearance, "tab_font", ""),
                 getattr(appearance, "tab_font_size", 0)),
                ("QComboBox",
                 getattr(appearance, "selector_font", ""),
                 getattr(appearance, "selector_font_size", 0)),
                ("QToolTip",
                 getattr(appearance, "tooltip_font", ""),
                 getattr(appearance, "tooltip_font_size", 0))):
            decls = []
            family = str(family or "")
            if family:
                safe = family.replace("\\", "\\\\").replace("'", "\\'")
                decls.append(f"font-family: '{safe}';")
            try:
                size = int(size or 0)
            except (TypeError, ValueError):
                size = 0
            if size:
                decls.append(f"font-size: {size}pt;")
            if decls:
                rules.append(f"{selectors} {{ {' '.join(decls)} }}")
        stylesheet = "\n".join(rules)
        if (stylesheet == getattr(self, "_applied_widget_fonts", None)
                and app.styleSheet() == stylesheet):
            # Re-applying the same application stylesheet makes Qt re-polish
            # every open widget, which took seconds with many chat tabs open.
            return
        app.setStyleSheet(stylesheet)
        self._applied_widget_fonts = stylesheet
        # A non-empty stylesheet makes Qt re-polish every widget, dropping the
        # font of the chat widgets that carry no stylesheet of their own; put
        # the configured chat fonts back.
        chat_window = getattr(self, "_chat_window", None)
        if chat_window is not None:
            chat_window.reapply_fonts()
        self._apply_roster_font(force=True)

    def _apply_roster_font(self, force: bool = False) -> None:
        """Apply the configured roster font (empty family = application font)."""
        roster = getattr(self, "_roster", None)
        if roster is None:
            return
        family = getattr(self._config.appearance, "roster_font", "") or ""
        size = int(getattr(self._config.appearance, "roster_font_size", 0) or 0)
        signature = (family, size)
        if not force and signature == getattr(
                self, "_applied_roster_font", None):
            return

        def _font(base: QtGui.QFont) -> QtGui.QFont:
            if not family and not size:
                return QtGui.QFont()
            font = QtGui.QFont(family) if family else QtGui.QFont(base)
            if size:
                font.setPointSize(size)
            return font

        roster.setFont(_font(roster.font()))
        roster.update()
        transport_roster = getattr(self, "_transport_roster", None)
        if transport_roster is not None:
            transport_roster.setFont(_font(transport_roster.font()))
            transport_roster.update()
        # The bookmarks/events lists share the roster font settings.
        for name in ("_bookmarks_list", "_events_list"):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.setFont(_font(widget.font()))
        self._applied_roster_font = signature

    def _apply_roster_options(self) -> None:
        """Apply the roster element toggles (avatars / activity / mood / clients)."""
        opts = (
            bool(getattr(self._config.appearance, "roster_show_avatars", True)),
            bool(getattr(self._config.appearance, "roster_show_activity", True)),
            bool(getattr(self._config.appearance, "roster_show_mood", True)),
            bool(getattr(self._config.appearance, "roster_show_clients", True)))
        self._roster_style.set_options(*opts)
        self._applied_roster_options = opts
        self._apply_avatar_radius()
        roster = getattr(self, "_roster", None)
        if roster is not None:
            roster.update()
        self._apply_conference_options()

    def _apply_avatar_radius(self) -> None:
        """Apply the avatar corner rounding to roster, MUC and Muji windows."""
        radius = int(getattr(self._config.appearance, "avatar_radius", 20) or 0)
        if radius == getattr(self, "_applied_avatar_radius", None):
            return
        self._applied_avatar_radius = radius
        style = getattr(self, "_roster_style", None)
        if style is not None and hasattr(style, "set_avatar_radius"):
            style.set_avatar_radius(radius)
        chat_window = getattr(self, "_chat_window", None)
        if chat_window is not None:
            chat_window.set_avatar_radius(radius)
        for window in getattr(self, "_muji_windows", {}).values():
            if hasattr(window, "set_avatar_radius"):
                window.set_avatar_radius(radius)

    def _on_muc_participant_width(self, width: int) -> None:
        """Remember the MUC sidebar width (persisted with the config on quit)."""
        self._config.appearance.muc_participant_width = int(width or 0)

    def _apply_conference_options(self) -> None:
        """Apply the conference participant avatars / client icons toggles."""
        chat_window = getattr(self, "_chat_window", None)
        if chat_window is None:
            return
        appearance = self._config.appearance
        chat_window.set_muc_participant_options(
            bool(getattr(appearance, "muc_show_avatars", True)),
            bool(getattr(appearance, "muc_show_clients", True)))
        chat_window.set_muc_hats_visible(
            bool(getattr(appearance, "muc_show_hats", True)))

    def _apply_roster_colors(self) -> None:
        """Apply the configured roster background and group-stripe colors."""
        bg = getattr(self._config.appearance, "roster_bg_color", "") or ""
        group_bg = getattr(self._config.appearance, "roster_group_bg_color",
                           "") or ""
        self._roster_style.set_colors(bg, group_bg)
        roster = getattr(self, "_roster", None)
        if roster is not None:
            roster.set_style(self._roster_style)
        transport_roster = getattr(self, "_transport_roster", None)
        if transport_roster is not None:
            transport_roster.set_style(self._roster_style)
        fill = self._roster_style.fill_color()
        for viewport in (getattr(self, "_roster_viewport", None),
                         getattr(self, "_transport_viewport", None)):
            if viewport is not None:
                pal = viewport.palette()
                pal.setColor(QtGui.QPalette.ColorRole.Base, fill)
                pal.setColor(QtGui.QPalette.ColorRole.Window, fill)
                viewport.setPalette(pal)

    def _chat_theme_colors(self) -> tuple[str, str, str]:
        """Resolve the chat background and its readable text colours.

        An empty ``chat_bg_color`` follows the system palette; an explicit
        user colour is used as-is (and its text contrast is derived from it).
        """
        configured = str(getattr(
            self._config.appearance, "chat_bg_color", "") or "")
        background = theme.auto_color(
            configured, role=QtGui.QPalette.ColorRole.Base)
        text = theme.contrasting_text(background)
        muted = theme.muted_color(text, background)
        return background.name(), text.name(), muted.name()

    def _on_settings_applied(self):
        """Apply saved settings to live widgets."""
        started = time.perf_counter()

        def mark(label):
            logger.debug("SETTINGS[main] %-20s %7.1f ms", label,
                         (time.perf_counter() - started) * 1000)

        if self._client is not None:
            self._client.allow_incoming_edits = bool(
                self._config.chat.allow_incoming_edits)
            self._client.allow_incoming_deletions = bool(
                getattr(self._config.chat, "allow_incoming_deletions", True))
            self._client.call_devices = self._call_device_config()
            self._client.call_auto_accept = bool(getattr(
                getattr(self._config, "calls", None), "auto_accept", False))
            # Apply a changed Calls preference to calls already in progress.
            self._apply_active_call_quality()
            self._apply_active_motion_boost()
            self._apply_active_call_incoming()
            from stanza_im.xmpp import jet as jet_mod
            self._client.file_encryption = jet_mod.normalize_mode(
                str(getattr(self._config.files, "encryption", "prefer")
                    or "prefer"))
            csi = bool(getattr(self._config.connection, "csi", True))
            if csi != bool(self._client.csi):
                self._client.set_csi_config(csi)
            self._update_csi()
            if getattr(self._client.omemo, "available", False):
                self._client.omemo.set_btbv(bool(getattr(
                    self._config.omemo, "blind_trust", True)))
                alias_sync = bool(getattr(
                    self._config.omemo, "alias_sync", False))
                self._client.omemo.alias_sync = alias_sync
                # Load the node's names before the first publish so enabling
                # the option mid-session cannot wipe another client's names.
                if (alias_sync
                        and not getattr(self._client.omemo, "_server_loaded",
                                        False)):
                    self._start_task(self._client.omemo.sync_aliases())
        mark("client")
        self._tray.set_popups_mode(self._config.notifications.popups)
        # Toggling the blink preference takes effect without a new message.
        self._sync_tray_blink()
        try:
            sec = int(getattr(self._config.chat, "mds_displayed_throttle", 3) or 3)
        except (TypeError, ValueError):
            sec = 3
        sec = max(1, min(30, sec))
        self._mds_throttle_sec = sec
        self._mds_throttle_ms = sec * 1000
        self._chat_window.set_mds_throttle(sec)
        self._sounds.set_theme(
            getattr(self._config.notifications, "sound_theme", "default"))
        self._apply_interface_mode()
        muc_name_source = getattr(
            self._config.chat, "muc_name_source", "from_name")
        if muc_name_source != getattr(
                self, "_applied_muc_name_source", None):
            self._refresh_muc_names()
            self._applied_muc_name_source = muc_name_source
        self._apply_roster_font()
        mark("roster/preamble")
        self._apply_widget_fonts()
        mark("widget-fonts")
        self._apply_service_browser_fonts()
        if self._client is not None:
            self._client.set_tls_verification(not bool(getattr(
                self._config.connection, "allow_invalid_cert", False)))
        self._apply_avatar_radius()
        show_unread = bool(getattr(
            self._config.appearance, "show_unread_in_tabs", True))
        if show_unread != getattr(self, "_applied_show_unread_tabs", None):
            self._chat_window.set_show_unread_in_tabs(show_unread)
            self._applied_show_unread_tabs = show_unread
        roster_opts = (
            bool(getattr(self._config.appearance, "roster_show_avatars", True)),
            bool(getattr(self._config.appearance, "roster_show_activity", True)),
            bool(getattr(self._config.appearance, "roster_show_mood", True)))
        if roster_opts != getattr(self, "_applied_roster_options", None):
            self._apply_roster_options()
        roster_colors = (
            getattr(self._config.appearance, "roster_bg_color", "") or "",
            getattr(self._config.appearance, "roster_group_bg_color", "") or "")
        if roster_colors != getattr(self, "_applied_roster_colors", ("", "")):
            self._apply_roster_colors()
            self._applied_roster_colors = roster_colors
        chat_bg = getattr(self._config.appearance, "chat_bg_color", "") or ""
        if chat_bg != getattr(self, "_applied_chat_bg", ""):
            colors = self._chat_theme_colors()
            self._theme_factory.set_chat_bg_color(*colors)
            self._muc_theme_factory.set_chat_bg_color(*colors)
            self._applied_chat_bg = chat_bg
            self._chat_window.rerender_messages()
        highlight_color = getattr(self._config.appearance,
                                  "muc_highlight_color", "") or ""
        if (highlight_color
                != getattr(self, "_applied_highlight_color", "")):
            self._theme_factory.set_highlight_color(highlight_color)
            self._muc_theme_factory.set_highlight_color(highlight_color)
            self._applied_highlight_color = highlight_color
            self._chat_window.rerender_messages()
        colored_nicks = bool(getattr(self._config.appearance,
                                     "colored_muc_nicks", True))
        if colored_nicks != getattr(self, "_applied_colored_nicks", None):
            self._chat_window.set_colored_muc_nicks(colored_nicks)
            self._applied_colored_nicks = colored_nicks
        chat_font = (getattr(self._config.appearance, "chat_font", "") or "",
                     int(getattr(self._config.appearance, "chat_font_size", 0) or 0))
        if chat_font != getattr(self, "_applied_chat_font", ("", 0)):
            self._theme_factory.set_chat_font(*chat_font)
            self._muc_theme_factory.set_chat_font(*chat_font)
            self._applied_chat_font = chat_font
            variant = self._config.appearance.chat_theme or self._config.chat.theme
            muc_variant = self._config.appearance.muc_theme
            self._chat_window.reload_themes(variant, muc_variant)
        nick_font = (getattr(self._config.appearance, "nick_font", "") or "",
                     int(getattr(self._config.appearance, "nick_font_size", 0) or 0))
        if nick_font != getattr(self, "_applied_nick_font", ("", 0)):
            self._theme_factory.set_nick_font(*nick_font)
            self._muc_theme_factory.set_nick_font(*nick_font)
            self._applied_nick_font = nick_font
            variant = self._config.appearance.chat_theme or self._config.chat.theme
            muc_variant = self._config.appearance.muc_theme
            self._chat_window.reload_themes(variant, muc_variant)
        participant_font = (
            getattr(self._config.appearance, "participant_font", "") or "",
            int(getattr(self._config.appearance, "participant_font_size", 0) or 0))
        if participant_font != getattr(self, "_applied_participant_font", ("", 0)):
            self._chat_window.set_participant_font(*participant_font)
            self._applied_participant_font = participant_font
        subject_font = (
            getattr(self._config.appearance, "muc_subject_font", "") or "",
            int(getattr(self._config.appearance, "muc_subject_font_size", 0) or 0))
        if subject_font != getattr(self, "_applied_subject_font", ("", 0)):
            self._chat_window.set_subject_font(*subject_font)
            self._applied_subject_font = subject_font
        input_font = (
            getattr(self._config.appearance, "input_font", "") or "",
            int(getattr(self._config.appearance, "input_font_size", 0) or 0))
        if input_font != getattr(self, "_applied_input_font", ("", 0)):
            self._chat_window.set_input_font(*input_font)
            self._applied_input_font = input_font
        tooltip_avatar = int(getattr(
            self._config.appearance, "tooltip_avatar_size", 64) or 64)
        if tooltip_avatar != getattr(self, "_applied_tooltip_avatar", 0):
            from stanza_im.ui import tooltip as tooltip_mod
            tooltip_mod.set_avatar_size(tooltip_avatar)
            self._applied_tooltip_avatar = tooltip_avatar
        tooltip_font = (
            getattr(self._config.appearance, "tooltip_font", "") or "",
            int(getattr(self._config.appearance, "tooltip_font_size", 0) or 0))
        if tooltip_font != getattr(self, "_applied_tooltip_font", ("", 0)):
            from stanza_im.ui import tooltip as tooltip_mod
            tooltip_mod.set_font(*tooltip_font)
            self._applied_tooltip_font = tooltip_font
        osd_font = (getattr(self._config.appearance, "osd_font", "") or "",
                    int(getattr(self._config.appearance, "osd_font_size", 0) or 0))
        if osd_font != getattr(self, "_applied_osd_font", ("", 0)):
            self._osd.apply_font(*osd_font)
            self._applied_osd_font = osd_font
        osd_colors = (
            getattr(self._config.appearance, "osd_bg_color", "") or "",
            getattr(self._config.appearance, "osd_font_color", "") or "",
            int(getattr(self._config.appearance, "osd_opacity", 92) or 0))
        if osd_colors != getattr(self, "_applied_osd_colors", None):
            self._osd.apply_colors(*osd_colors)
            self._applied_osd_colors = osd_colors
        osd_width = int(getattr(self._config.notifications, "osd_width", 280)
                        or 280)
        if osd_width != getattr(self, "_applied_osd_width", None):
            self._osd.apply_width(osd_width)
            self._applied_osd_width = osd_width
        variant = self._config.appearance.chat_theme or self._config.chat.theme
        muc_variant = self._config.appearance.muc_theme
        mark("colors/options")
        if (variant, muc_variant) != getattr(self, "_applied_chat_themes", ("", "")):
            self._chat_window.reload_themes(variant, muc_variant)
            self._applied_chat_themes = (variant, muc_variant)
        mark("themes")
        emoticon_skin = self._config.appearance.emoticon_theme
        if emoticon_skin != getattr(self, "_applied_emoticon_skin", "default/smileys.cfg"):
            self._chat_window.reload_emoticons(emoticon_skin)
            self._applied_emoticon_skin = emoticon_skin
        unicode_replace = bool(getattr(self._config.appearance,
                                       "emoticon_unicode_replace", True))
        if unicode_replace != getattr(self, "_applied_unicode_replace", None):
            self._chat_window.set_unicode_smiley_replace(unicode_replace)
            self._applied_unicode_replace = unicode_replace
        styling = bool(self._config.chat.message_styling)
        if styling != getattr(self, "_applied_message_styling", None):
            self._theme_factory.set_message_styling(styling)
            self._muc_theme_factory.set_message_styling(styling)
            self._applied_message_styling = styling
        highlight_mode = self._config.appearance.muc_highlight or "both"
        if highlight_mode != getattr(self, "_applied_highlight_mode", "both"):
            self._theme_factory.set_highlight_mode(highlight_mode)
            self._muc_theme_factory.set_highlight_mode(highlight_mode)
            self._applied_highlight_mode = highlight_mode
            self._chat_window.rerender_messages()
        media_mode = self._media_preview_mode()
        media_size = self._config.appearance.media_preview_size
        chat_limit = int(getattr(self._config.chat, "image_limit_chat_mb", 5) or 0)
        conf_limit = int(getattr(self._config.chat,
                                 "image_limit_conference_mb", 2) or 0)
        media_state = (media_mode, media_size, chat_limit, conf_limit)
        if media_state != getattr(self, "_applied_media", None):
            self._theme_factory.set_media_preview(
                self._media_service, media_mode, media_size, chat_limit)
            self._muc_theme_factory.set_media_preview(
                self._media_service, media_mode, media_size, conf_limit)
            self._applied_media = media_state
            self._chat_window.rerender_messages()
        self._media_cache.set_limits(
            self._config.appearance.media_cache_days,
            int(self._config.appearance.media_cache_mb) * 1024 * 1024)
        self._chat_window.set_chat_options(self._chat_options())
        spell_state = (
            bool(getattr(self._config.chat, "spellcheck_enabled", True)),
            tuple(getattr(self._config.chat, "spellcheck_languages", []) or []))
        if spell_state != getattr(self, "_applied_spellcheck_state", None):
            self._apply_spellcheck_settings()
            self._applied_spellcheck_state = spell_state
        if self._client:
            self._client.send_typing_notifications = self._config.privacy.send_typing_notifications
            self._client.send_activity_notifications = self._config.privacy.send_activity_notifications
            self._client.send_chatstates = (
                self._client.send_typing_notifications
                or self._client.send_activity_notifications)
            # Priority takes effect immediately by re-sending presence.
            priority_mode = getattr(self._config.connection, "priority_mode",
                                    "status")
            manual_priority = int(getattr(self._config.connection, "priority",
                                          50) or 0)
            if ((priority_mode, manual_priority)
                    != getattr(self, "_applied_priority", None)):
                self._client.priority_mode = priority_mode
                self._client.priority = manual_priority
                self._applied_priority = (priority_mode, manual_priority)
                if self._client.xmpp.is_connected():
                    self._send_presence(self._config.last_status)
            plugin = self._client.xmpp.plugin.get("xep_0092", None)
            if plugin is not None:
                plugin.software_name = (APP_NAME if self._config.privacy.send_software
                                        else "")
                if self._config.privacy.send_software:
                    from stanza_im.include.constants import VERSION_DISPLAY
                    import platform
                    plugin.version = VERSION_DISPLAY
                    plugin.os = f"Python {platform.python_version()}"
                else:
                    plugin.version = ""
                    plugin.os = ""
        tab_title_length = int(self._config.chat.tab_title_length)
        if tab_title_length != getattr(
                self, "_applied_tab_title_length", None):
            self._chat_window.set_tab_title_length(tab_title_length)
            self._applied_tab_title_length = tab_title_length
        self._set_tray_status_icon(self._config.last_status)
        mark("done")

    def _apply_spellcheck_settings(self) -> None:
        """(Re)load the optional spell-check dictionaries in the background."""
        self._spellcheck_request += 1
        request = self._spellcheck_request
        enabled = bool(getattr(self._config.chat, "spellcheck_enabled", True))
        if not enabled or not spellcheck_mod.module_available():
            self._spellcheck_service = None
            self._spellcheck_tags = []
            self._chat_window.set_spellcheck(None)
            return
        selected = list(getattr(
            self._config.chat, "spellcheck_languages", []) or [])
        from stanza_im.i18n import current_language
        self._spellcheck_loader.load(
            request, selected, ui_language=current_language(),
            system_language=QtCore.QLocale.system().name())

    def _on_spellcheck_ready(self, request: int, service, tags) -> None:
        if request != self._spellcheck_request:
            return
        if not bool(getattr(self._config.chat, "spellcheck_enabled", True)):
            return
        self._spellcheck_service = service
        self._spellcheck_tags = list(tags or [])
        self._chat_window.set_spellcheck(service)
        logger.debug("SPELL[ready] tags=%s available=%s",
                     self._spellcheck_tags, bool(service))

    def _on_about(self):
        from stanza_im.ui.about_dialog import AboutDialog
        self._show_info_dialog(AboutDialog(self))

    def _set_info_actions_enabled(self, enabled: bool) -> None:
        """Enable the Help → connection/certificate/server entries."""
        for action in getattr(self, "_info_actions", ()):
            action.setEnabled(enabled)

    def _show_info_dialog(self, dialog) -> None:
        """Show a non-modal info dialog owned by the main window."""
        dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dialog.show()

    def _on_connection_info(self):
        if not self._client:
            return
        from stanza_im.ui.connection_info_dialog import ConnectionInfoDialog
        try:
            info = self._client.connection_info()
        except Exception:
            info = None
        self._show_info_dialog(ConnectionInfoDialog(info, self))

    def _on_certificate_info(self):
        if not self._client:
            return
        from stanza_im.ui.certificate_dialog import CertificateDialog
        try:
            info = self._client.connection_info()
        except Exception:
            info = {}
        cert = (info or {}).get("cert") or {}
        if not cert.get("available"):
            QtWidgets.QMessageBox.information(
                self, tr("menu_certificate_info"), tr("conn_info_cert_none"))
            return
        self._show_info_dialog(
            CertificateDialog((info or {}).get("host", ""), cert, self))

    def _on_server_info(self):
        if not self._client:
            return
        from stanza_im.ui.server_info_dialog import ServerInfoDialog
        dialog = ServerInfoDialog(self._client, self)
        dialog.contact_uri_clicked.connect(self._on_xmpp_uri)
        self._show_info_dialog(dialog)

    # ── Cache overview ────────────────────────────────────────────

    def _cache_entries(self):
        """The rows of the Cache dialog (size probes and clear callbacks)."""
        from stanza_im.include import avatars as avatars_mod
        from stanza_im.include import constants as constants_mod
        from stanza_im.include import geo as geo_mod
        from stanza_im.core import chat_render_cache as render_cache_mod
        from stanza_im.core import history as history_mod
        from stanza_im.core import roster_cache as roster_cache_mod
        from stanza_im.ui.cache_dialog import (
            CacheEntry, dir_size, file_size, webengine_cache_path)
        roster_dir = os.path.join(constants_mod.profile_data_dir(), "roster")
        entries = [
            CacheEntry(
                "media", tr("cache_media"), tr("cache_media_hint"),
                tr("cache_media_warning"),
                lambda: self._media_cache.total_bytes(),
                self._clear_media_cache),
            CacheEntry(
                "avatars", tr("cache_avatars"), tr("cache_avatars_hint"),
                tr("cache_avatars_warning"),
                lambda: dir_size(avatars_mod.AVATARS_DIR),
                self._clear_avatar_cache),
            CacheEntry(
                "tiles", tr("cache_tiles"), tr("cache_tiles_hint"),
                tr("cache_tiles_warning"),
                lambda: (self._tile_cache.total_bytes()
                         if self._tile_cache is not None
                         else dir_size(geo_mod.TILES_DIR)),
                self._clear_tile_cache),
            CacheEntry(
                "vcard", tr("cache_vcard"), tr("cache_vcard_hint"),
                tr("cache_vcard_warning"),
                lambda: file_size(os.path.join(
                    constants_mod.CACHE_DIR, "vcard-cache.json")),
                self._clear_vcard_cache),
            CacheEntry(
                "chat_render", tr("cache_chat_render"),
                tr("cache_chat_render_hint"),
                tr("cache_chat_render_warning"),
                lambda: render_cache_mod.total_bytes(),
                self._clear_chat_render_cache),
            CacheEntry(
                "discovery", tr("cache_discovery"), tr("cache_discovery_hint"),
                tr("cache_discovery_warning"),
                lambda: file_size(os.path.join(
                    constants_mod.CACHE_DIR, "discovery.json")),
                self._clear_discovery_cache),
            CacheEntry(
                "roster", tr("cache_roster"), tr("cache_roster_hint"),
                tr("cache_roster_warning"),
                lambda: dir_size(roster_dir),
                self._clear_roster_cache),
            CacheEntry(
                "webengine", tr("cache_webengine"),
                tr("cache_webengine_hint"), tr("cache_webengine_warning"),
                lambda: (dir_size(webengine_cache_path())
                         if webengine_cache_path() else None),
                self._clear_webengine_cache),
            CacheEntry(
                "history", tr("cache_history"), tr("cache_history_hint"),
                tr("cache_history_warning"),
                lambda: dir_size(history_mod.HISTORY_DIR),
                self._clear_history_all),
        ]
        return entries

    def _on_cache_info(self):
        """Open the (non-modal) cache overview from the Help menu."""
        from stanza_im.ui.cache_dialog import CacheDialog
        dialog = getattr(self, "_cache_dialog", None)
        if dialog is not None:
            dialog.close()
        dialog = CacheDialog(self._cache_entries(), self)
        self._cache_dialog = dialog
        dialog.finished.connect(
            lambda *_: setattr(self, "_cache_dialog", None))
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _clear_media_cache(self) -> None:
        self._media_cache.clear()
        self._media_service.clear_memory()

    def _clear_avatar_cache(self) -> None:
        from stanza_im.include import avatars as avatars_mod
        avatars_mod.clear_cache()
        if self._client is not None:
            getattr(self._client, "_avatar_ids", {}).clear()
            getattr(self._client, "_avatar_failed", set()).clear()
        self._roster.clear_pixmaps()
        self._schedule_roster_repaint()
        if self._chat_window is not None:
            self._chat_window.refresh_avatars()

    def _clear_tile_cache(self) -> None:
        from stanza_im.include import geo as geo_mod
        if self._tile_cache is not None:
            self._tile_cache.clear()
        else:
            geo_mod.TileCache().clear()

    def _clear_vcard_cache(self) -> None:
        cache = getattr(self._client, "_vcard_cache", None)
        if cache is not None:
            cache.clear()
            return
        from stanza_im.core.vcard_cache import VCardCache
        VCardCache().clear()

    def _clear_chat_render_cache(self) -> None:
        from stanza_im.core import chat_render_cache
        chat_render_cache.clear()

    def _clear_discovery_cache(self) -> None:
        from stanza_im.core.discovery import DiscoveryCache
        DiscoveryCache().clear()

    def _clear_roster_cache(self) -> None:
        from stanza_im.core import roster_cache as roster_cache_mod
        roster_cache_mod.clear()
        client = self._client
        if client is not None:
            handle = getattr(client, "_roster_save_handle", None)
            if handle is not None:
                handle.cancel()
                client._roster_save_handle = None
            client._roster_cache = None
            client._roster_cache_cleared = True

    def _clear_webengine_cache(self) -> None:
        from stanza_im.ui.cache_dialog import clear_webengine_cache
        clear_webengine_cache()

    def _clear_history_all(self) -> None:
        """Wipe the local message history and every restored read state."""
        from stanza_im.core import chat_render_cache, history as history_mod
        chat_render_cache.clear()
        history_mod.clear_all()
        self._history_loading.clear()
        self._history_load_seq.clear()
        self._history_sync_pending.clear()
        self._history_reload_pending.clear()
        self._unread_chats = {}
        self._mds_remote.clear()
        if self._client is not None:
            for attr in ("_mds_local", "_mds_own_sids"):
                value = getattr(self._client, attr, None)
                if hasattr(value, "clear"):
                    value.clear()
        self._flush_unread()
        self._recount_unread()
        self._sync_tray_blink()
        if self._chat_window is not None:
            for jid in list(self._chat_window.tabs()):
                chat = self._chat_window.get_chat(jid)
                if chat is None:
                    continue
                chat.reset_history()
                self._push_unread_to_chat(jid)
        if self._history_manager is not None:
            self._history_manager.close()
            self._history_manager = None
        self.unread_changed.emit()

    # ── Login / Connect ───────────────────────────────────────────

    def _set_splash(self, text: str, percent: int) -> None:
        """Update the login splash text and the determinate progress bar."""
        self._splash_label.setText(text)
        self._splash_progress.setValue(max(0, min(100, int(percent))))
        self._conn_stage_text = text
        self._update_conn_hint()

    def _on_login(self, jid: str, password: str, show: str):
        self._startup_sync_active = True
        """Handle login form submission."""
        # Select the account's data directory and reload its counters before
        # the client (and any history) is created.
        profiles.set_active(jid)
        self._load_unread_for(jid)
        # Keep the registry in step with the account actually used (the
        # password is only remembered when the user asked to save it).
        if jid:
            profiles.upsert(profiles.from_config(self._config))
        self._connecting = True
        self._connect_progress_active = True
        self._conn_progress_value = 0
        self._csi_ready_at = float("inf")
        self._csi_last_sent = None
        self._presence_probed.clear()
        self._login_jid = str(jid or "").split("/", 1)[0]
        self._cached_roster_key = None
        self._roster_snapshot = None
        self._roster_initial_sync_done = False
        # The last known roster is shown before the client exists (when there
        # is one), so the connection runs in the background; a first login
        # without a cache keeps the splash.
        if not self._show_cached_roster(jid):
            self._stack.setCurrentIndex(_PAGE_SPLASH)
            self._set_splash(tr("login_connecting"), 10)

        from stanza_im.core.client import JabberClient
        connection = self._config.connection
        if getattr(connection, "resource_mode", "hostname") == "manual":
            resource = connection.resource or socket.gethostname() or "stanza-im"
        else:
            resource = socket.gethostname() or connection.resource or "stanza-im"
        self._client = JabberClient(
            jid, password,
            resource=resource,
            host=connection.host if connection.override_host else "",
            port=connection.port if connection.override_host else 0,
            auto_join_conferences=connection.auto_join_conferences,
            send_typing_notifications=self._config.privacy.send_typing_notifications,
            send_activity_notifications=self._config.privacy.send_activity_notifications,
            send_software=self._config.privacy.send_software,
            message_carbons=connection.message_carbons,
            message_displayed_sync=self._config.chat.message_displayed_sync,
            allow_incoming_edits=self._config.chat.allow_incoming_edits,
            allow_incoming_deletions=getattr(
                self._config.chat, "allow_incoming_deletions", True),
            priority_mode=getattr(connection, "priority_mode", "status"),
            priority=getattr(connection, "priority", 50),
            proxy_mode=getattr(connection, "proxy_mode", "none"),
            proxy_host=getattr(connection, "proxy_host", ""),
            proxy_port=getattr(connection, "proxy_port", 0),
            keepalive=getattr(connection, "keepalive", True),
            stream_management=getattr(connection, "stream_management", True),
            csi=getattr(connection, "csi", True),
            pep_sweep_interval=getattr(connection, "pep_sweep_interval", 0),
            tls_mode=getattr(connection, "tls_mode", "prefer"),
            starttls_mode=getattr(connection, "starttls_mode", "always"),
            allow_invalid_cert=bool(getattr(
                connection, "allow_invalid_cert", False)),
            omemo_enabled=bool(getattr(self._config.omemo, "enabled", True)),
            omemo_btbv=bool(getattr(self._config.omemo, "blind_trust", True)),
            omemo_load_mode=str(getattr(self._config.performance,
                                        "omemo_load_mode", "lazy") or "lazy"),
            calls_load_mode=str(getattr(self._config.performance,
                                        "calls_load_mode", "lazy") or "lazy"),
            file_encryption=str(getattr(self._config.files, "encryption",
                                        "prefer") or "prefer"),
        )
        self._client.stun_turn_mode = getattr(connection, "stun_turn_mode",
                                              "auto")
        self._client.stun_turn_manual = getattr(connection, "stun_turn_manual",
                                                "")
        self._client.call_devices = self._call_device_config()
        self._client.call_auto_accept = bool(getattr(
            getattr(self._config, "calls", None), "auto_accept", False))
        self._client.set_mds_conference_lookup(self._is_conference_jid)
        if getattr(self._client.omemo, "available", False):
            self._client.omemo.on_trust_warning = self._on_omemo_trust_warning
            self._client.omemo.alias_sync = bool(getattr(
                self._config.omemo, "alias_sync", False))
        self._client.set_displayed_state(self._unread_displayed)
        # A previous logout deactivated every plugin; re-activate the enabled
        # set now so the tabs/features are back and `_notify_plugins_client_ready`
        # (inside `_connect_client_signals`) can bind them to the new client.
        self._apply_plugins()
        self._connect_client_signals()
        # The chat renders our own avatar on outgoing messages from this JID.
        self._chat_window.set_own_jid(self._client.jid_str)
        self._chat_window.set_own_avatar(self._own_avatar_uri())

        self._tray.set_icon(QtGui.QIcon(self._icons.get_status_icon("offline")))
        # Load the cache into the client for XEP-0237 roster versioning; the
        # rows themselves were already rendered by ``_show_cached_roster``.
        self._client.seed_roster_cache()
        self._sync_all_conference_roster()
        self._sync_all_pm_roster()
        self._sync_self_roster()
        self._sync_not_in_roster()
        self._recount_groups()
        self._roster.sort_and_update()
        self._last_connect_args = (jid, show)
        self._connect_task = self._start_task(self._connect_async(jid, show))

    def _start_task(self, coro):
        """Schedule a coroutine on the shared asyncio loop."""
        loop = asyncio.get_event_loop()
        return loop.create_task(coro)

    def try_auto_connect(self):
        """Start automatically when the saved config requests it."""
        if self._login.should_auto_connect():
            jid, pw, show = self._login.get_credentials()
            self._on_login(jid, pw, show)

    async def _connect_async(self, jid: str, show: str):
        from stanza_im.core.client import TLSOnlyUnavailable
        loop = asyncio.get_event_loop()
        self._session_ready = loop.create_future()
        try:
            self._set_connect_progress(tr("login_authenticating"), 20)
            await self._client.connect_async()
            # The stream is up.  ``connect_async()`` resolves even when every
            # attempt failed (the slixmpp connect loop reschedules internally),
            # so the session wait below is the real check.
            self._set_connect_progress(tr("login_connected"), 60)
            await asyncio.wait_for(asyncio.shield(self._session_ready),
                                   timeout=_SESSION_TIMEOUT_S)
            self._client.send_presence(
                show=show,
                status=getattr(self._config.status, "message", "") or "")
            # The roster is requested at session start; the progress advances to
            # 80 in _on_session_started and finishes when the roster arrives
            # (see _on_roster_received).
        except asyncio.TimeoutError:
            logger.warning("Session did not start within %.0fs",
                           _SESSION_TIMEOUT_S)
            self._on_connect_failed(tr("login_connection_error_short"))
        except TLSOnlyUnavailable as e:
            message = tr("login_tls_only_unavailable", domain=e.domain)
            logger.error("TLS-only mode: no _xmpps-client SRV for %s", e.domain)
            self._login.set_error(message)
            self._tray.show_message(APP_NAME, message)
            self._stack.setCurrentIndex(_PAGE_LOGIN)
        except Exception as e:
            logger.exception("Connection failed")
            self._on_connect_failed(tr("login_connection_error", error=str(e)))
        finally:
            if self._connect_task is asyncio.current_task():
                self._connect_task = None

    def _on_certificate_error(self, host: str, reason: str):
        """The server certificate was rejected; ask for an explicit choice."""
        if self._certificate_dialog is not None:
            return
        task = self._connect_task
        self._certificate_retry_connect = bool(
            task is not None and not task.done())
        if self._certificate_retry_connect:
            task.cancel()
        from stanza_im.ui.certificate_error_dialog import (
            CertificateErrorDialog)
        dialog = CertificateErrorDialog(host, reason, self)
        self._certificate_dialog = dialog
        dialog.finished.connect(
            lambda _result, item=dialog: self._on_certificate_choice(item))
        dialog.setModal(False)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _on_certificate_choice(self, dialog) -> None:
        choice = getattr(dialog, "choice", "cancel")
        self._certificate_dialog = None
        dialog.deleteLater()
        client = self._client
        if client is None:
            return
        if choice == "cancel":
            self._connecting = False
            self._connect_progress_active = False
            self._set_offline_status()
            message = tr("login_certificate_error")
            self._login.set_error(message)
            if self._stack.currentIndex() == _PAGE_SPLASH:
                self._stack.setCurrentIndex(_PAGE_LOGIN)
            self._tray.show_message(APP_NAME, message)
            self._start_task(client.disconnect())
            return
        if choice == "always":
            self._config.connection.allow_invalid_cert = True
            self._config.save()
        client.set_tls_verification(False)
        client.clear_certificate_block()
        self._connecting = True
        if self._certificate_retry_connect and self._last_connect_args:
            self._connect_task = self._start_task(
                self._connect_async(*self._last_connect_args))
        else:
            client.manual_reconnect()

    def _on_connect_failed(self, message: str) -> None:
        """A connection attempt failed: stay usable on the roster, offline."""
        self._connecting = False
        self._connect_progress_active = False
        self._set_offline_status()
        self._tray.set_icon(QtGui.QIcon(self._icons.get_status_icon("offline")))
        if self._stack.currentIndex() == _PAGE_SPLASH:
            # A first login without a cache: fall back to the (empty) roster
            # with the reconnect button rather than a dead splash.
            self._stack.setCurrentIndex(_PAGE_ROSTER)
        self._tray.show_message(APP_NAME, message)
        QtCore.QTimer.singleShot(0, self._process_pending_uris)
        QtCore.QTimer.singleShot(15000, self._schedule_render_warmup)

    def _set_connect_progress(self, text: str, percent: int) -> None:
        """Update the splash and the roster connection progress together."""
        self._set_splash(text, percent)
        self._set_conn_progress(percent)

    def _finish_connect_progress(self) -> None:
        """The connection is up and the roster arrived: hide the bar."""
        self._connect_progress_active = False
        self._conn_progress.setVisible(False)

    def _on_connect_cancel(self):
        if self._client:
            self._start_task(self._client.disconnect())
        self._stack.setCurrentIndex(_PAGE_LOGIN)
        self._login.set_status_text("")

    # ── XMPP event wiring ────────────────────────────────────────

    def _connect_client_signals(self):
        c = self._client
        c.on("session_started", self._on_session_started)
        c.on("certificate_error", self._on_certificate_error)
        c.on("blocklist_updated", self._on_blocklist_updated)
        c.on("roster_received", self._on_roster_received)
        c.on("roster_item_added", self._on_roster_item_added)
        c.on("roster_item_removed", self._on_roster_item_removed)
        c.on("presence_changed", self._on_presence_changed)
        c.on("message_received", self._on_message_received)
        c.on("message_carbon_sent", self._on_message_carbon_sent)
        c.on("mds_displayed", self._on_mds_displayed)
        c.on("mds_catchup_done", self._on_mds_catchup_done)
        c.on("message_corrected", self._on_message_corrected)
        c.on("groupchat_message_corrected", self._on_groupchat_message_corrected)
        c.on("message_retracted", self._on_message_retracted)
        c.on("message_retracted_own", self._on_message_retracted_own)
        c.on("groupchat_message_retracted", self._on_groupchat_message_retracted)
        c.on("message_reactions", self._on_message_reactions)
        c.on("groupchat_message_reactions",
             self._on_groupchat_message_reactions)
        c.on("moderation_failed", self._on_moderation_failed)
        c.on("file_upload_progress", self._on_file_upload_progress)
        c.on("http_upload_oversize", self._on_http_upload_oversize)
        c.on("file_transfer_progress", self._on_file_transfer_progress)
        c.on("hash_mismatch", self._on_file_hash_mismatch)
        c.on("file_transfer_status", self._on_file_transfer_status)
        c.on("file_offer_rejected", self._on_file_offer_rejected)
        c.on("file_offer", self._on_file_offer)
        c.on("file_offer_cancelled", self._on_file_offer_cancelled)
        c.on("muc_private_message", self._on_muc_private_message)
        c.on("muc_private_carbon_sent", self._on_muc_private_carbon_sent)
        c.on("groupchat_message", self._on_groupchat_message)
        c.on("groupchat_presence", self._on_groupchat_presence)
        c.on("groupchat_presence_details", self._on_groupchat_presence_details)
        c.on("auth_failed", self._on_auth_failed)
        c.on("disconnected", self._on_disconnected)
        c.on("tls_required", self._on_tls_required)
        c.on("stream_resumed", self._on_stream_resumed)
        c.on("reconnecting", self._on_reconnecting)
        c.on("reconnected", self._on_reconnected)
        c.on("reconnect_failed", self._on_reconnect_failed)
        c.on("sm_failed", self._on_sm_failed)
        c.on("sm_disabled", self._on_sm_disabled)
        c.on("csi_enabled", self._on_csi_enabled)
        c.on("subscribed", self._on_subscribed)
        c.on("subscription_requested", self._on_subscription_request)
        c.on("subscription_cancelled", self._on_subscription_cancelled)
        c.on("pars_subscription_accepted", self._on_pars_subscription_accepted)
        c.on("vcard_received", self._on_vcard_received)
        c.on("avatar_updated", self._on_avatar_updated)
        c.on("bookmarks_changed", self._on_bookmarks_changed)
        c.on("roster_exchange_received", self._on_roster_exchange)
        c.on("vcard_error", self._on_vcard_error)
        c.on("typing", self._on_typing)
        c.on("chatstate_received", self._on_chatstate_received)
        c.on("receipt_delivered", self._on_receipt_delivered)
        c.on("chat_marker_displayed", self._on_chat_marker_displayed)
        c.on("muc_session_reset", self._on_muc_session_reset)
        c.on("muc_joined", self._on_muc_joined)
        c.on("muc_send_failed", self._on_muc_send_failed)
        c.on("muc_subject_changed", self._on_muc_subject_changed)
        c.on("muc_subject_failed", self._on_muc_subject_failed)
        c.on("muc_info_received", self._on_muc_info_received)
        c.on("muc_voice_requested", self._on_muc_voice_request)
        c.on("voice_request_failed", self._on_voice_request_failed)
        c.on("muc_send_forbidden", self._on_muc_send_forbidden)
        c.on("entity_info_received", self._on_entity_info_received)
        c.on("contact_client_updated", self._on_contact_client_updated)
        c.on("contact_pep_updated", self._on_contact_pep_updated)
        c.on("omemo_aliases_updated", self._on_omemo_aliases_updated)
        c.on("notification_priorities_updated",
             self._on_notification_priorities_updated)
        c.on("contact_caps", self._on_contact_caps)
        c.on("call_incoming", self._on_call_incoming)
        c.on("call_proposed", self._on_call_proposed)
        c.on("call_proposal_ended", self._on_call_proposal_ended)
        c.on("call_state", self._on_call_state)
        c.on("call_bound", self._on_call_bound)
        c.on("call_video_frame", self._on_call_video_frame)
        c.on("call_local_video_frame", self._on_call_local_video_frame)
        c.on("muji_local_video_frame", self._on_muji_local_video_frame)
        c.on("call_screen_share", self._on_call_screen_share)
        c.on("call_ended", self._on_call_ended)
        c.on("call_ended_remote", self._on_call_ended_remote)
        c.on("call_failed", self._on_call_failed)
        c.on("muji_joined", self._on_muji_joined)
        c.on("muji_started", self._on_muji_started)
        c.on("muji_updated", self._on_muji_updated)
        c.on("muji_ended", self._on_muji_ended)
        c.on("muji_session", self._on_muji_session)
        c.on("muji_left", self._on_muji_left)
        c.on("muji_invite", self._on_muji_invite)
        c.on("muc_invite_received", self._on_muc_invite_received)
        c.on("whiteboard_invite", self._on_whiteboard_invite)
        c.on("whiteboard_proposed", self._on_whiteboard_proposed)
        c.on("whiteboard_ready", self._on_whiteboard_ready)
        c.on("whiteboard_state", self._on_whiteboard_state)
        c.on("whiteboard_edit", self._on_whiteboard_edit)
        c.on("whiteboard_senders", self._on_whiteboard_senders)
        c.on("whiteboard_ended", self._on_whiteboard_ended)
        c.on("whiteboard_failed", self._on_whiteboard_failed)
        c.on("whiteboard_activity", self._on_whiteboard_activity)
        c.on("muc_destroyed", self._on_muc_destroyed)
        c.on("muc_join_error", self._on_muc_join_error)
        c.on("muc_join_banned", self._on_muc_join_banned)
        c.on("groupchat_presence_error", self._on_groupchat_presence_error)
        c.on("captcha_challenge", self._on_captcha_challenge)
        c.on("mam_unavailable", self._on_mam_unavailable)
        c.on("mam_parse_error", self._on_mam_parse_error)
        # roster removals are delivered via roster_item_removed (from client)
        # Plugins enabled before login could not subscribe yet (no client at
        # activation time) — let them wire up now.
        self._notify_plugins_client_ready()

    def _notify_plugins_client_ready(self) -> None:
        """Give active plugins a chance to bind to the live client."""
        from stanza_im.plugins import discover
        for plugin in discover():
            if plugin.id in self._applied_plugins:
                try:
                    plugin.client_ready(self)
                except Exception:  # noqa: BLE001
                    logger.warning("Plugin %s client_ready failed", plugin.id,
                                   exc_info=True)

    def _on_session_started(self):
        logger.info("Session started, roster arriving...")
        self._startup_sync_active = True
        # Let the initial roster/presence burst pass before reporting an
        # inactive desktop.  A server buffers CSIs and can otherwise hold
        # transport presences for many seconds.
        self._csi_ready_at = time.monotonic() + 1.5
        self._csi_last_sent = None
        self._presence_probed.clear()
        QtCore.QTimer.singleShot(
            int(max(0.0, self._csi_ready_at - time.monotonic()) * 1000) + 50,
            self._update_csi)
        ready = getattr(self, "_session_ready", None)
        if ready is not None and not ready.done():
            ready.set_result(True)
        # A live session: drop the reconnect affordance.  Keep the progress bar
        # only for the initial connect (it finishes on roster_received); a
        # reconnected/resumed session just hides it.
        self._tray_blink_allowed = True
        self._hide_reconnect()
        if getattr(self, "_connecting", False):
            self._set_connect_progress(tr("login_roster"), 80)
        else:
            self._connect_progress_active = False
            self._clear_status()
        # A successful login clears any stale "connection lost" status left by
        # a previous session (e.g. during a profile switch).
        self._presence_sound_seen.clear()
        self._osd_status_seen.clear()
        self._typing_osd_seen.clear()
        self._omemo_probed.clear()
        self._omemo_probing.clear()
        self._presence_osd_grace_until = time.monotonic() + _PRESENCE_OSD_GRACE_S
        self._set_tray_status_icon(self._config.last_status)
        self._set_status_combo(self._config.last_status)
        self._restore_suspended_presence()
        self._republish_pep()
        # Restored counters are counted again so a re-login blinks the tray.
        self._recount_unread()
        self._sync_tray_blink()
        self._set_info_actions_enabled(True)
        self._waiting_login_uri = False
        if (self._client is not None
                and getattr(self._client.omemo, "available", False)):
            # Give our own device a readable label (resource) if it has none.
            self._start_task(self._client.omemo.ensure_own_label(
                getattr(self._client, "resource", "") or ""))
            if getattr(self._client.omemo, "alias_sync", False):
                self._start_task(self._client.omemo.sync_aliases())
        # Pull the per-contact notification priorities stored on the server.
        if self._client is not None:
            self._start_task(self._sync_notification_priorities())
        QtCore.QTimer.singleShot(0, self._process_pending_uris)

    def _on_auth_failed(self, condition: str = ""):
        self._set_info_actions_enabled(False)
        if condition == "not-authorized":
            self._login.set_error(tr("login_bad_credentials"))
        else:
            self._login.set_error(tr("login_auth_failed"))
        self._stack.setCurrentIndex(_PAGE_LOGIN)

    def _on_tls_required(self):
        """The server refused to provide the mandatory STARTTLS."""
        logger.error("Required STARTTLS is not supported by the server")
        message = tr("login_tls_required")
        self._login.set_error(message)
        self._tray.show_message(APP_NAME, message)
        self._stack.setCurrentIndex(_PAGE_LOGIN)
        self._set_info_actions_enabled(False)

    def _on_disconnected(self):
        self._tray_blink_allowed = False
        self._presence_sound_seen.clear()
        self._set_info_actions_enabled(False)
        # With stream management a transient drop is usually resumed, so
        # avoid a scary "Disconnected" message until resumption fails.
        self._tray.stop_blinking()
        if self._client is not None and self._client.resume_expected():
            self._resume_pending = True
            self._set_busy_status(tr("login_reconnecting"))
        else:
            self._resume_pending = False
            self._set_offline_status(tr("login_disconnected"))
        self._tray.set_icon(QtGui.QIcon(self._icons.get_status_icon("offline")))

    def _on_reconnecting(self, attempt: int, delay: float):
        """Show the reconnect state; the button carries the countdown."""
        self._conn_progress.setRange(0, 0)   # indeterminate while retrying
        self._conn_progress.setVisible(True)
        self._reconnect_btn.setVisible(True)
        self._reconnect_remaining = max(0, int(round(delay)))
        self._update_reconnect_text()
        if self._reconnect_remaining > 0:
            self._reconnect_timer.start()
        if self._visible:
            self._tray.show_message(APP_NAME, tr("login_reconnecting"))

    def _tick_reconnect(self) -> None:
        if self._reconnect_remaining <= 0:
            self._reconnect_timer.stop()
            return
        self._reconnect_remaining -= 1
        self._update_reconnect_text()
        if self._reconnect_remaining <= 0:
            self._reconnect_timer.stop()

    def _update_reconnect_text(self) -> None:
        if self._reconnect_remaining > 0:
            self._reconnect_btn.setText(tr(
                "login_reconnect_countdown", seconds=self._reconnect_remaining))
        else:
            self._reconnect_btn.setText(tr("login_reconnecting"))

    def _on_reconnect_failed(self, attempt: int):
        self._set_offline_status()

    def _on_reconnected(self):
        self._clear_status()
        self._tray.set_icon(
            QtGui.QIcon(self._icons.get_status_icon(self._config.last_status)))
        if self._visible:
            self._tray.show_message(APP_NAME, tr("login_reconnected"))

    def _on_reconnect_clicked(self):
        if self._client is not None and self._reconnect_btn.isVisible():
            self._start_task(self._client.manual_reconnect())

    def _set_conn_progress(self, percent: int) -> None:
        """Show the connection progress bar at *percent* (determinate).

        The initial connect is terminal: once it finished (or failed) a late
        write — e.g. the post-session stage in ``_connect_async``, which runs
        after ``_on_session_started`` resolved the session future — must not
        resurrect the bar.  Within a connect the value never steps backwards.
        """
        percent = max(0, min(100, int(percent)))
        if not getattr(self, "_connect_progress_active", False) \
                or percent < self._conn_progress_value:
            return
        self._conn_progress_value = percent
        self._conn_progress.setRange(0, 100)
        self._conn_progress.setValue(percent)
        self._conn_progress.setVisible(True)
        self._update_conn_hint()

    def _toggle_conn_panel(self) -> None:
        """Show/hide the wide connection-state panel (a click on the bar)."""
        self._conn_panel_shown = not getattr(self, "_conn_panel_shown", False)
        self._conn_panel.setVisible(self._conn_panel_shown)
        if self._conn_panel_shown:
            self._update_conn_hint()

    def _conn_state_summary(self) -> str:
        """The current connection state as a short multi-line summary."""
        lines: list[str] = []
        stage = getattr(self, "_conn_stage_text", "")
        if stage:
            lines.append(stage)
        if self._client is not None:
            from stanza_im.ui.connection_info_dialog import \
                connection_info_lines
            lines.extend(connection_info_lines(self._client.connection_info()))
        elif not lines:
            lines.append(tr("conn_info_not_connected"))
        return "\n".join(lines)

    def _update_conn_hint(self) -> None:
        """Refresh the bar/button tooltip and the open state panel."""
        if not hasattr(self, "_conn_progress"):
            return
        summary = self._conn_state_summary()
        self._conn_progress.setToolTip(summary)
        self._reconnect_btn.setToolTip(summary)
        if getattr(self, "_conn_panel_shown", False):
            self._conn_panel.setText(summary)

    def _set_busy_status(self, text: str = "") -> None:
        """Connecting/reconnecting: show the bar + the countdown button."""
        self._conn_progress.setRange(0, 0)
        self._conn_progress.setVisible(True)
        self._reconnect_btn.setVisible(True)
        self._conn_stage_text = text or tr("login_reconnecting")
        self._update_conn_hint()

    def _set_offline_status(self, text: str = "") -> None:
        """Offline: hide the bar and offer a manual reconnect."""
        self._reconnect_timer.stop()
        self._reconnect_remaining = 0
        self._conn_progress.setVisible(False)
        self._reconnect_btn.setText(tr("reconnect_now"))
        self._reconnect_btn.setVisible(True)
        self._conn_stage_text = text or tr("conn_info_not_connected")
        self._update_conn_hint()

    def _hide_reconnect(self) -> None:
        """Drop the reconnect affordance (a live session)."""
        self._reconnect_timer.stop()
        self._reconnect_remaining = 0
        self._reconnect_btn.setVisible(False)

    def _clear_status(self) -> None:
        self._hide_reconnect()
        self._conn_progress.setVisible(False)
        self._conn_stage_text = ""
        self._update_conn_hint()

    def _on_stream_resumed(self):
        logger.info("Connection restored (stream resumed)")
        self._resume_pending = False
        self._tray_blink_allowed = True
        # Re-seed the seen set so the resumed session's presence replay is
        # silent again (the contacts are "new" for this session).
        self._osd_status_seen.clear()
        self._presence_osd_grace_until = time.monotonic() + _PRESENCE_OSD_GRACE_S
        self._clear_status()
        self._set_tray_status_icon(self._config.last_status)
        if self._visible:
            self._tray.show_message(APP_NAME, tr("login_reconnected"))
        self._csi_ready_at = time.monotonic()
        self._csi_last_sent = None
        self._presence_probed.clear()
        self._update_csi(force=True)
        self._sync_tray_blink()
        self._set_info_actions_enabled(True)

    def _on_sm_failed(self):
        self._resume_pending = False
        self._tray_blink_allowed = False
        self._tray.stop_blinking()
        self._set_offline_status(tr("login_disconnected"))
        self._set_info_actions_enabled(False)

    def _on_sm_disabled(self):
        self._resume_pending = False

    def _on_csi_enabled(self):
        self._update_csi()

    def _keep_csi_active_for_typing_osd(self) -> bool:
        """Keep the client 'active' so typing OSDs are not server-buffered."""
        connection = getattr(self._config, "connection", None)
        notifications = getattr(self._config, "notifications", None)
        if connection is None or notifications is None:
            return False
        return (bool(getattr(connection, "csi_keep_active_for_typing_osd", False))
                and bool(getattr(notifications, "osd_enabled", False))
                and bool(getattr(notifications, "osd_typing", False)))

    def _update_csi(self, *, force: bool = False):
        """Send the current activity state (XEP-0352) to the server.

        During the login burst the client stays effectively active: a server
        may queue presence while CSI is inactive, which delayed the RSS/gateway
        status updates by many seconds.  The first real state is sent after
        the short settle window; focus changes after that take effect at once.
        """
        if self._client is None:
            return
        if not force and time.monotonic() < getattr(
                self, "_csi_ready_at", 0.0):
            return
        active = (self.app.applicationState()
                  == QtCore.Qt.ApplicationState.ApplicationActive)
        if not active and self._keep_csi_active_for_typing_osd():
            active = True
        if active == getattr(self, "_csi_last_sent", None):
            return
        self._csi_last_sent = active
        self._client.set_client_active(active)
        logger.debug("CSI[send] state=%s", "active" if active else "inactive")
        if active:
            # A CSI queue flush may be delayed by the server; probing the
            # contacts that still have no resource resolves their status
            # without waiting for the next presence race.
            QtCore.QTimer.singleShot(300, self._probe_missing_presence)

    def _probe_missing_presence(self) -> None:
        """Probe subscribed contacts whose current presence is still unknown."""
        client = self._client
        if client is None:
            return
        probed = getattr(self, "_presence_probed", None)
        if probed is None:
            probed = self._presence_probed = set()
        try:
            items = client.get_roster_snapshot()
        except Exception:  # noqa: BLE001 - best effort
            return
        for item in items:
            bare = str(item.get("jid") or "").split("/", 1)[0]
            own = str(getattr(client, "jid_str", "")).split("/", 1)[0]
            if (not bare or bare == own
                    or bare in probed
                    or client.subscription(bare) not in ("to", "both")):
                continue
            try:
                resources = getattr(client.get_contact(bare), "resources", {})
            except Exception:  # noqa: BLE001 - presentation only
                resources = {}
            if resources:
                continue
            if client.probe_presence(bare):
                probed.add(bare)

    def _set_tray_status_icon(self, show: str):
        """Use the presence status icon in the tray (right away)."""
        key = show if show in ("online", "chat", "away", "xa", "dnd", "offline") \
            else "offline"
        self._tray.set_icon(QtGui.QIcon(self._icons.get_status_icon(key)))
        self._tray.set_current_status(key)

    # ── Roster management ─────────────────────────────────────────

    def _on_roster_received(self, items):
        """Full roster arrived (initial load or server refresh)."""
        if getattr(self, "_connecting", False):
            self._connecting = False
            self._set_connect_progress(tr("login_ready"), 100)
            QtCore.QTimer.singleShot(300, self._finish_connect_progress)
        if self._stack.currentIndex() == _PAGE_SPLASH:
            QtCore.QTimer.singleShot(
                300, lambda: self._stack.setCurrentIndex(_PAGE_ROSTER))
        cached_key = self._cached_roster_key
        same_as_cached = (cached_key is not None
                          and cached_key == self._roster_key(items))
        self._cached_roster_key = None
        initial_sync = not getattr(self, "_roster_initial_sync_done", False)
        if same_as_cached:
            logger.debug("ROSTER[ui] reuse cached rows (server roster identical)")
            self._roster_snapshot = self._roster_state_map(items)
        else:
            self._sync_roster_rows(items)
        self._roster_initial_sync_done = True
        # Cards are decorative and requested in the low-priority phase, never
        # in the same turns as the MUC presence/autojoin.  A roster push for a
        # rename/group move must not re-walk every contact's vCard/avatar.
        if initial_sync:
            self._schedule_roster_vcard_prefetch(list(items))
        self._sync_all_conference_roster()
        self._sync_all_pm_roster()
        self._sync_self_roster()
        roster_jids = {str(i.get("jid") or "").split("/", 1)[0]
                       for i in items}
        self._prune_transports(roster_jids)
        self._prune_servers(roster_jids)
        self._sync_all_server_roster()
        self._recount_groups()
        self._roster.sort_and_update()
        self._resolve_pending_subscriptions()
        # Prefetch bookmarks so MUC bookmark buttons are correct before the
        # Bookmarks menu is ever opened.
        self._start_task(self._load_bookmarks())

    def _on_roster_item_added(self, item):
        self._add_roster_item(item)
        jid = str(item.get("jid") or "")
        if jid:
            if self._roster_snapshot is None:
                self._roster_snapshot = {}
            self._roster_snapshot[jid] = self._roster_item_state(item)
        self._sync_not_in_roster()
        self._classify_bookmarked_conferences()
        bare = jid.split("/", 1)[0]
        if bare in getattr(self, "_server_jids", set()):
            self._sync_server_roster(bare)
        self._roster.sort_and_update()
        self._resolve_pending_subscriptions()

    def _on_roster_item_removed(self, jid: str):
        bare = str(jid or "").split("/", 1)[0]
        if self._roster_snapshot is not None:
            self._roster_snapshot.pop(bare, None)
        self._roster.remove_user(bare)
        if bare in getattr(self, "_server_jids", set()):
            self._server_jids.discard(bare)
            self._save_servers()
            self._drop_empty_server_group()
        if self._chat_window.get_chat(bare) is not None:
            self._track_not_in_roster(bare)
        self._roster.sort_and_update()

    @staticmethod
    def _roster_item_state(item: dict) -> tuple[str, tuple[str, ...]]:
        return (str(item.get("name") or ""),
                tuple(sorted(str(group) for group in
                             (item.get("groups") or [])
                             if str(group or ""))))

    @classmethod
    def _roster_state_map(cls, items) -> dict[str, tuple[str, tuple[str, ...]]]:
        return {
            str(item.get("jid") or ""): cls._roster_item_state(item)
            for item in (items or ())
            if item.get("jid")
        }

    def _sync_roster_rows(self, items, force_rebuild: bool = False) -> bool:
        """Reconcile rendered roster rows with *items*.

        Existing contacts whose name/groups did not change keep their
        ``UserItem`` objects (including cached avatar paths).  Only changed
        JIDs are replaced in place; a full clear/rebuild is reserved for the
        first roster and explicit force requests.
        """
        new_state = self._roster_state_map(items)
        previous = self._roster_snapshot
        if force_rebuild or previous is None:
            self._rebuild_roster(items)
            return True
        changed_items = []
        for item in items or ():
            jid = str(item.get("jid") or "")
            if not jid:
                continue
            if previous.get(jid) != new_state[jid]:
                changed_items.append(item)
        removed = [jid for jid in previous if jid not in new_state]
        if not changed_items and not removed:
            self._roster_snapshot = new_state
            logger.debug("ROSTER[ui] unchanged n=%d", len(new_state))
            return False
        logger.debug("ROSTER[ui] incremental n=%d changed=%s removed=%s",
                     len(new_state),
                     [str(item.get("jid") or "") for item in changed_items],
                     removed)
        self._apply_roster_changes(changed_items, removed)
        self._roster_snapshot = new_state
        return True

    def _apply_roster_changes(self, changed_items, removed_jids=()) -> None:
        """Replace only the affected JIDs' rows inside one batch."""
        from stanza_im.core import known_contacts
        changed = [item for item in (changed_items or ())
                   if str(item.get("jid") or "")]
        changed_ids = {str(item.get("jid") or "") for item in changed}
        affected = changed_ids | {str(jid) for jid in removed_jids if jid}
        previous: dict[str, list[UserItem]] = {}
        for user in list(self._roster._users):
            if user.jid in affected:
                previous.setdefault(user.jid, []).append(user)
        self._roster.begin_batch()
        remembered = []
        try:
            for jid in affected:
                self._roster.remove_user(jid)
            for item in changed:
                jid = str(item.get("jid") or "")
                row = self._add_roster_item(
                    item, remember=False, request_vcard=False,
                    preserve_users=previous.get(jid))
                if row is not None:
                    remembered.append(row)
            if remembered:
                known_contacts.update_many(remembered)
        finally:
            self._roster.end_batch()

    @staticmethod
    def _roster_item_key(item: dict) -> tuple:
        return (str(item.get("jid") or ""),
                str(item.get("name") or ""),
                tuple(sorted(item.get("groups") or ())))

    def _roster_key(self, items) -> tuple:
        """Normalized roster identity, excluding our own JID and transports."""
        own = str((self._client.jid_str if self._client is not None
                   else self._login_jid) or "").split("/", 1)[0]
        rows = []
        for item in items or ():
            jid = str(item.get("jid") or "")
            if not jid:
                continue
            if own and jid.split("/", 1)[0] == own:
                continue
            if jid in self._transport_jids:
                continue
            rows.append(self._roster_item_key(item))
        return tuple(sorted(rows))

    def _rebuild_roster(self, items):
        from stanza_im.core import known_contacts
        self._roster.begin_batch()
        remembered = []
        try:
            self._roster.clear()
            logger.debug("ROSTER[ui] rebuild n=%d jids=%s", len(items),
                         [i.get("jid") for i in items])
            for item in items:
                remembered_row = self._add_roster_item(
                    item, remember=False, request_vcard=False)
                if remembered_row is not None:
                    remembered.append(remembered_row)
            known_contacts.update_many(remembered)
            self._roster_snapshot = self._roster_state_map(items)
        finally:
            self._roster.end_batch()

    def _show_cached_roster(self, jid: str) -> bool:
        """Render the last known roster from disk before the client exists.

        Used at login: the cached roster appears immediately after pressing
        Connect, while the client is created and the session is established in
        the background.  Returns whether anything was rendered (a first login
        without a cache falls back to the splash).
        """
        from stanza_im.core import roster_cache
        try:
            cached = roster_cache.load(jid) or {}
        except Exception:  # noqa: BLE001 - a broken cache means "no cache"
            cached = {}
        own = str(jid or "").split("/", 1)[0]
        items = [item for item in (cached.get("items") or [])
                 if item.get("jid")
                 and str(item["jid"]).split("/", 1)[0] != own]
        if not items:
            return False
        self._cached_roster_key = self._roster_key(items)
        self._roster.begin_batch()
        try:
            self._rebuild_roster(items)
            self._prefill_avatars(items)
            self._sync_all_server_roster()
            self._recount_groups()
            self._roster.sort_and_update()
        finally:
            self._roster.end_batch()
        self._stack.setCurrentIndex(_PAGE_ROSTER)
        self._set_conn_progress(5)
        return True

    def _schedule_roster_vcard_prefetch(self, items: list) -> None:
        """Queue roster vCards for the low-priority startup phase."""
        rows = [str(item.get("jid") or "") for item in items
                if str(item.get("jid") or "")]
        if not rows:
            return
        self._roster_vcard_queue = rows
        QtCore.QTimer.singleShot(5000, self._prefetch_roster_vcards)

    def _prefetch_roster_vcards(self, items=None) -> None:
        """Request roster vCards in small idle batches.

        The roster is painted from its cache; a fresh vCard is decorative and
        used to be requested for every contact in the same turns as the MUC
        join presence.  Batches keep the event loop responsive.
        """
        if self._client is None or getattr(self, "_shutting_down", False):
            return
        rows = (list(self._roster_vcard_queue)
                if items is None else [str(item.get("jid") or "")
                                       for item in items
                                       if str(item.get("jid") or "")])
        if items is None:
            self._roster_vcard_queue = []
        if not rows:
            return
        for jid in rows[:8]:
            self._request_vcard(jid)
        rest = rows[8:]
        if rest:
            self._roster_vcard_queue = rest
            QtCore.QTimer.singleShot(250, self._prefetch_roster_vcards)

    def _prefill_avatars(self, items: list) -> None:
        """Show cached avatar files before the vCards are (re)fetched."""
        from stanza_im.include import avatars
        for item in items:
            path = avatars.avatar_path(item["jid"])
            if path and os.path.isfile(path):
                self._roster.update_user(item["jid"], avatar_path=path)

    def _add_roster_item(self, item: dict, remember: bool = True,
                         request_vcard: bool = True,
                         preserve_users: list[UserItem] | None = None):
        jid = item["jid"]
        own = (self._client.jid_str if self._client is not None
               else (getattr(self, "_login_jid", "")
                     or getattr(self._config, "jid", "")))
        own = str(own or "").split("/", 1)[0]
        if own and jid.split("/", 1)[0] == own:
            # The account's own JID (a self-contact returned by the server) is
            # never an ordinary roster contact: it is shown on demand by
            # _sync_self_roster as a virtual «Свой контакт» row.  The cached
            # roster is rendered before the client exists, so compare with the
            # login JID there too.
            return None
        if jid in self._transport_jids:
            # A classified transport lives in its own tab, not in the roster.
            return None
        if jid in getattr(self, "_server_jids", set()):
            # An explicitly added server lives in the virtual «Сервер» group.
            self._sync_server_roster(jid)
            return None
        if "@" not in jid:
            # A bare service JID in an old roster cache (or a server-added
            # item) is not an ordinary contact until the user explicitly adds
            # it.  Keep it visible in the session «Не в списке» group.
            self._track_not_in_roster(jid, item.get("name") or "")
            return None
        if jid in getattr(self, "_not_in_roster", set()):
            self._not_in_roster.discard(jid)
            self._drop_not_in_roster(jid)
        name = item["name"] or jid.split("@")[0]
        groups = item["groups"]
        if not groups:
            groups = [tr("roster_group_ungrouped")]
        logger.debug("ROSTER[ui] add jid=%s groups=%s", jid, groups)
        contact = self._client.get_contact(jid) if self._client else None
        show = contact.show if contact else "offline"
        status = contact.status if contact else ""
        pep_entry = self._client.pep_data.get(jid, {}) if self._client else {}
        mood_data = pep_entry.get("mood") or {}
        activity_data = pep_entry.get("activity") or {}
        if remember:
            self._remember_contact(jid, name=name, groups=groups,
                                   is_conference=False)
        avatar = ""
        if contact is not None:
            avatar = usable_avatar(getattr(contact, "avatar_path", "") or "")
        if not avatar:
            avatar = usable_avatar(avatar_path(jid))
        previous = preserve_users[0] if preserve_users else None
        for group in groups:
            fields = {
                "jid": jid,
                "name": name,
                "group": group,
                "status": show,
                "status_message": status,
                "icon_key": show_to_icon_key(show),
                "avatar_path": avatar or None,
                "mood": mood_data.get("key") or "",
                "activity": ((activity_data.get("sub")
                              or activity_data.get("group")) or ""),
                "unread_count": self._unread_counts.get(jid, 0),
                "unread_mentions": self._unread_mentions.get(jid, 0),
                "blocked": jid in self._blocked_jids,
                "client_icon": (self._client.client_icon(jid)
                                if self._client else ""),
            }
            if previous is not None:
                for attr in ("status", "status_message", "icon_key",
                             "unread_count", "unread_mentions", "mood",
                             "activity", "tune", "location", "blocked",
                             "client_icon", "meta_parent_jid"):
                    fields[attr] = getattr(previous, attr, fields.get(attr))
                preserved_avatar = usable_avatar(
                    getattr(previous, "avatar_path", "") or "")
                if preserved_avatar:
                    fields["avatar_path"] = preserved_avatar
                if previous.meta_children is not None:
                    fields["meta_children"] = list(previous.meta_children)
            self._roster.add_user(UserItem(**fields))
        if request_vcard:
            self._request_vcard(jid)
        return (jid, name, groups, False)

    def _request_vcard(self, jid: str, force: bool = False):
        """Request a cached or fresh vCard; the client enforces the TTL."""
        if not self._client:
            return
        self._vcard_requested.add(jid)
        self._client.get_vcard(jid, force=force)

    def _refresh_vcard(self, jid: str):
        """Refetch a vCard from the server (vCard dialog "Refresh").

        The open dialog (if any) is refreshed **in place** — it must not be
        closed and reopened.  The result is routed to
        :meth:`_update_open_vcard` rather than through ``_pending_profile``
        (which is the "open a new dialog" path).
        """
        if not self._client:
            return
        if self._find_open_vcard(jid) is not None:
            self._vcard_refreshing.add(jid)
        else:
            self._pending_profile.add(jid)
        self._request_vcard(jid, force=True)

    def _refresh_avatar(self, jid: str, path: str) -> None:
        """Apply a cached avatar *path* to the roster, contacts and MUCs."""
        if path:
            from stanza_im.include.avatars import ensure_avatar
            path = ensure_avatar(jid, path)
        # A conference participant card is keyed by room/nick: only that row
        # (and its messages) change — the roster and the other participants do
        # not, so skip the roster pixmap invalidation and the list walk.
        parts = jid.split("/", 1)
        if len(parts) == 2 and parts[0] in self._muc_users:
            room, nick = parts
            info = self._muc_users[room].get(nick)
            if info is not None:
                info["avatar_jid"] = jid
                info["avatar_path"] = path
                chat = self._chat_window.get_chat(room)
                if chat is not None:
                    chat.refresh_participant(nick)
                    chat.refresh_avatar_for_sender(nick, jid, force=True)
                muji = self._muji_windows.get(room)
                if muji is not None and path:
                    muji.set_avatars({nick: path})
                self._refresh_pm_avatars(room, nick)
                return
        bare_jid = jid.split("/", 1)[0]
        room_jid = (jid if jid in self._conference_roster
                    or jid in self._muc_self_nicks else "")
        if path:
            # The avatar file keeps its name when it changes: drop the cached
            # pixmaps for this path only.  Clearing the whole scaled-pixmap
            # cache made every other contact's avatar re-decode/repaint.
            if icons_mod.icons is not None:
                icons_mod.icons.forget(path)
            invalidate = getattr(self._roster, "invalidate_avatar", None)
            if callable(invalidate):
                invalidate(path)
            else:
                self._roster.clear_pixmaps()
            if room_jid:
                self._muc_avatar_paths[room_jid] = path
            contact = (self._client.get_contact(room_jid or bare_jid)
                       if self._client and "/" not in jid else None)
            if contact:
                contact.avatar_path = path
            if room_jid or "/" not in jid:
                self._roster.update_user(room_jid or bare_jid,
                                         avatar_path=path)
        if room_jid:
            self._sync_conference_roster(room_jid)
        for room, users in self._muc_users.items():
            changed_nicks: list[tuple[str, str]] = []
            for nick, info in users.items():
                virtual_jid = f"{room}/{nick}"
                if (info.get("real_jid", "").split("/", 1)[0] == jid
                        or info.get("avatar_jid", "") == jid
                        or virtual_jid == jid):
                    info["avatar_jid"] = jid
                    info["avatar_path"] = path
                    changed_nicks.append((nick, jid))
            if changed_nicks:
                chat = self._chat_window.get_chat(room)
                if chat:
                    for nick, avatar_jid in changed_nicks:
                        chat.refresh_participant(nick)
                        chat.refresh_avatar_for_sender(nick, avatar_jid,
                                                       force=True)
                        self._refresh_pm_avatars(room, nick)
                muji = self._muji_windows.get(room)
                if muji is not None and path:
                    muji.set_avatars({nick: path for nick, _ in changed_nicks})
        if room_jid:
            return
        own = (self._client.jid_str.split("/", 1)[0]
               if self._client else "")
        if bare_jid and bare_jid == own:
            # Our own avatar: every open chat shows it on outgoing messages.
            self._chat_window.set_own_avatar(self._own_avatar_uri())
            self._chat_window.refresh_avatars()
        else:
            chat = self._chat_window.get_chat(bare_jid)
            if chat is not None:
                chat.refresh_avatars()

    def _on_avatar_updated(self, jid: str, path: str):
        """A contact's avatar changed via PEP (XEP-0084)."""
        self._refresh_avatar(jid, path)
        # Prepared HTML embeds avatar data-URIs; a changed avatar invalidates it.
        try:
            from stanza_im.core import chat_render_cache
            account = str(getattr(self._client, "jid_str", "") or "")
            chat_render_cache.invalidate(account)
        except Exception:  # noqa: BLE001 - cache is best-effort
            pass

    def _own_avatar_uri(self) -> str:
        """Resolve our own avatar (outgoing chat messages) to a data-URI."""
        if not self._client or not self._client.jid_str:
            return ""
        own = self._client.jid_str.split("/", 1)[0]
        path = getattr(self._client.get_contact(own), "avatar_path", "") or ""
        return avatar_file_data_uri(path) or avatar_data_uri(own) or ""

    def _on_vcard_received(self, jid: str, card: dict):
        bare_jid = jid.split("/", 1)[0]
        room_jid = (jid if jid in self._conference_roster
                    or jid in self._muc_self_nicks else "")
        path = card.get("avatar_path") or ""
        raw = card.get("photo")
        if raw and not path:
            try:
                path = save_avatar(jid, raw)
                if path:
                    card["avatar_path"] = path
            except Exception:
                path = ""
        self._refresh_avatar(jid, path)
        if room_jid:
            self._muc_vcard_names[room_jid] = {
                "fn": card.get("fn") or "",
                "nickname": card.get("nickname") or "",
            }
            self._apply_muc_name(room_jid)
        if jid in self._vcard_refreshing:
            self._vcard_refreshing.discard(jid)
            dialog = self._find_open_vcard(jid)
            if dialog is not None:
                dialog.update_card(card, self._vcard_status(jid, card))
                dialog.raise_()
                dialog.activateWindow()
                if self._client:
                    self._client.probe_entity(jid)
                    self._request_last_activity(jid, dialog)
                    # Re-request the resource versions (a slow server may have
                    # dropped the earlier ones); the tree updates as they arrive.
                    self._start_task(self._reprobe_versions(jid))
                return
        if jid in self._pending_profile:
            self._pending_profile.discard(jid)
            self._open_vcard_info(jid, card)

    def _find_open_vcard(self, jid: str):
        """The open vCard dialog for *jid*, matched by bare JID as a fallback.

        A refresh result may arrive under a slightly different key (bare vs
        full JID), which would otherwise open a second window.
        """
        dialog = self._vcard_dialogs.get(jid)
        if dialog is not None and dialog.isVisible():
            return dialog
        if "/" in jid and self._vcard_muc_ctx.get(jid):
            # A participant/PM card must never be merged into the bare room's
            # card; only an exact key is the same dialog.
            return None
        bare = jid.split("/", 1)[0]
        for key, candidate in self._vcard_dialogs.items():
            if (key.split("/", 1)[0] == bare and candidate is not None
                    and candidate.isVisible()):
                return candidate
        return None

    @staticmethod
    def _client_block(resource: str, show, status, client, version, os_name,
                      tzo, caps_node, full_jid: str = "",
                      caps_ver: str = "", caps_hash: str = "",
                      priority=None) -> dict:
        return {
            "resource": resource or "*",
            "show": show or "",
            "status": status or "",
            "client": client or "",
            "version": version or "",
            "os": os_name or "",
            "tzo": tzo or "",
            "caps_node": caps_node or "",
            "full_jid": full_jid or "",
            "caps_ver": caps_ver or "",
            "caps_hash": caps_hash or "",
            "priority": priority,
        }

    def _contact_clients(self, contact) -> list[dict]:
        """Per-resource client blocks for a 1:1 contact (best priority first)."""
        blocks: list[dict] = []
        bare = str(getattr(contact, "jid", "") or "")
        resources = sorted(
            (getattr(contact, "resources", None) or {}).items(),
            key=lambda item: (-item[1].get("priority", 0), item[0].casefold()))
        for resource, info in resources:
            blocks.append(self._client_block(
                resource, info.get("show"), info.get("status"),
                info.get("client"), info.get("client_version"),
                info.get("client_os"), info.get("client_tzo"),
                info.get("caps_node"),
                full_jid=(f"{bare}/{resource}" if bare else ""),
                caps_ver=info.get("caps_ver", ""),
                caps_hash=info.get("caps_hash", ""),
                priority=info.get("priority")))
        return blocks

    def _muc_occupant_target(self, jid: str):
        """The tracked MUC occupant matching *jid* as ``(room, nick, info)``."""
        for room, users in self._muc_users.items():
            for nick, info in users.items():
                if (info.get("real_jid", "") == jid
                        or info.get("avatar_jid", "") == jid
                        or f"{room}/{nick}" == jid):
                    return room, nick, info
        return None

    def _muc_occupant_block(self, jid: str) -> tuple[str, dict] | None:
        """The tracked MUC occupant matching *jid* (``(nick, info)`` or None)."""
        target = self._muc_occupant_target(jid)
        if target is None:
            return None
        return target[1], target[2]

    def _vcard_status(self, jid: str, card: dict) -> dict:
        """Presence/PEP status block for the vCard info dialog."""
        from stanza_im.include.utils import format_local_datetime
        status = {
            "jid": card.get("jid") or jid,
            "presence": "",
            "status_message": "",
            "status_updated": "",
            "clients": [],
            "client_time": card.get("client_time", ""),
            "vcard_updated": format_local_datetime(card.get("fetched_at", "")),
        }
        bare = jid.split("/", 1)[0]
        if self._client:
            contact = self._client.get_contact(bare)
            status["presence"] = getattr(contact, "show", "")
            status["status_message"] = getattr(contact, "status", "")
            sub = self._client.subscription(bare)
            if sub in ("none", "to", "from", "both"):
                status["subscription"] = tr(f"privacy_sub_{sub}")
        # A MUC participant (opened from the room's roster) shows a single
        # occupant block; a plain 1:1 contact shows its own resources.  The
        # MUC lookup is gated on the caller's context so a roster contact that
        # merely shares a JID with a room occupant never gets a room nick.
        if self._vcard_muc_ctx.get(jid):
            target = self._muc_occupant_target(jid)
            if target is not None:
                room, nick, info = target
                status["presence"] = info.get("show", "")
                status["status_message"] = info.get("status", "")
                status["status_updated"] = info.get("status_updated", "")
                status["clients"] = [self._client_block(
                    nick, info.get("show"), info.get("status"),
                    info.get("client"), info.get("client_version"),
                    info.get("client_os"), info.get("client_tzo"),
                    info.get("caps_node"), full_jid=f"{room}/{nick}",
                    caps_ver=info.get("caps_ver", ""),
                    caps_hash=info.get("caps_hash", ""),
                    priority=info.get("priority"))]
        elif self._client:
            status["clients"] = self._contact_clients(
                self._client.get_contact(bare))
        if self._client:
            summary = pep.format_summary(self._client.pep_data.get(bare, {}))
            for key in ("mood", "activity", "tune", "location"):
                if summary.get(key):
                    status[key] = summary[key]
            self._client.fetch_pep(bare)
        return status

    def _request_last_activity(self, jid: str, dialog) -> None:
        """Fetch XEP-0012 last activity for an **offline** 1:1 contact.

        Rooms and online contacts have no meaningful "last seen", so the query
        is skipped for them.
        """
        if self._client is None or dialog is None:
            return
        bare = jid.split("/", 1)[0]
        if bare in self._conference_roster or bare in self._muc_self_nicks:
            return
        contact = self._client.get_contact(bare)
        show = (getattr(contact, "show", "") or "offline")
        if show not in ("", "offline"):
            return
        self._start_task(self._fetch_last_activity(bare, dialog))

    async def _fetch_last_activity(self, bare: str, dialog) -> None:
        if self._client is None:
            return
        info = await self._client.get_last_activity(bare)
        if not info:
            return
        values: dict[str, str] = {}
        seconds = info.get("seconds")
        if isinstance(seconds, int) and seconds > 0:
            values["last_seen"] = _format_last_seen(seconds)
        if info.get("status"):
            values["last_status"] = str(info["status"])
        if values:
            try:
                dialog.update_status(values)
            except RuntimeError:
                pass

    def _open_vcard_info(self, jid: str, card: dict):
        from stanza_im.ui.vcard_dialog import VCardInfoDialog
        status = self._vcard_status(jid, card)
        existing = self._find_open_vcard(jid)
        if existing is not None:
            # A refresh (or a second profile request): update in place.
            existing.update_card(card, status)
            existing.raise_()
            existing.activateWindow()
            if self._client:
                self._client.probe_entity(jid)
                self._request_last_activity(jid, existing)
            return
        bare = jid.split("/", 1)[0]
        # A participant vCard (``room/nick`` or a real JID) is not a room card:
        # copying its address must not append the room's ``?join`` action.
        is_participant = bool(self._vcard_muc_ctx.get(jid))
        is_room = (not is_participant and "/" not in jid
                   and bool(bare in self._conference_roster
                            or bare in self._muc_self_nicks))
        can_edit = is_room and self._can_edit_room_vcard(bare)
        parent = self._chat_dialog_parent() if is_room else self
        dlg = VCardInfoDialog(jid, card, status=status, parent=parent,
                              show_edit=is_room, can_edit=can_edit,
                              conference=is_room)
        self._vcard_dialogs[jid] = dlg
        dlg.finished.connect(lambda _result, key=jid:
                             self._vcard_dialogs.pop(key, None))
        dlg.refresh_requested.connect(self._refresh_vcard)
        dlg.features_requested.connect(
            self._on_resource_features_requested)
        dlg.photo_requested.connect(self._on_vcard_photo_requested)
        if is_room:
            dlg.edit_requested.connect(
                lambda _j, room=bare, c=card, p=parent:
                self._edit_room_vcard(room, c, p))
        if self._client:
            self._client.probe_entity(jid)
            self._request_last_activity(jid, dlg)
        # Non-modal: the user may want to copy the address from another window.
        dlg.setModal(False)
        dlg.show()

    def _can_edit_room_vcard(self, room: str) -> bool:
        """Owners and admins may edit the room's vCard."""
        return self._muc_affiliation(room) in ("owner", "admin")

    def _edit_room_vcard(self, room: str, card: dict, parent=None) -> None:
        if not self._client:
            return
        from stanza_im.ui.vcard_dialog import VCardEditDialog
        data = dict(card or {})
        data["jid"] = room
        dlg = VCardEditDialog(data, parent or self,
                              title_key="vcard_edit_room_title")

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            collected = dlg.collect()
            collected["jid"] = room
            self._start_task(self._save_room_vcard(room, collected, parent))
        show_modeless(dlg, finished)

    async def _save_room_vcard(self, room: str, card: dict,
                               parent=None) -> None:
        if self._client is None:
            return
        box_parent = parent or self
        if not await self._client.set_room_vcard(room, card):
            QtWidgets.QMessageBox.warning(box_parent, APP_NAME,
                                          tr("vcard_save_error"))
            return
        existing = self._vcard_dialogs.get(room)
        if existing is not None and existing.isVisible():
            existing.update_card(card, self._vcard_status(room, card))
        else:
            self._open_vcard_info(room, card)
        QtWidgets.QMessageBox.information(box_parent, APP_NAME,
                                          tr("vcard_saved"))

    def _on_entity_info_received(self, jid: str, info: dict):
        dialog = self._vcard_dialogs.get(jid)
        if dialog is not None:
            dialog.update_status(info)

    def _on_contact_client_updated(self, bare: str) -> None:
        """A resource's client/version/time arrived — re-render an open vCard.

        Lets the «Клиенты» tree fill in as each resource answers, instead of
        staying a snapshot taken when the dialog opened.
        """
        if self._client is None or self._vcard_muc_ctx.get(bare):
            return
        dialog = self._find_open_vcard(bare)
        if dialog is None:
            return
        dialog.update_status(
            {"clients": self._contact_clients(
                self._client.get_contact(bare))})

    def _client_block_for(self, full_jid: str) -> dict:
        """The presence/client block for one full resource JID."""
        bare, _, resource = str(full_jid or "").partition("/")
        if not bare or not resource:
            return self._client_block("", "", "", "", "", "", "", "")
        room_users = self._muc_users.get(bare, {})
        info = room_users.get(resource)
        if info is None and self._client is not None:
            info = self._client.get_contact(bare).resources.get(resource, {})
        info = info or {}
        return self._client_block(
            resource, info.get("show"), info.get("status"),
            info.get("client"), info.get("client_version"),
            info.get("client_os"), info.get("client_tzo"),
            info.get("caps_node"), full_jid=full_jid,
            caps_ver=info.get("caps_ver", ""),
            caps_hash=info.get("caps_hash", ""),
            priority=info.get("priority"))

    def _on_resource_features_requested(self, full_jid: str):
        """Open (or raise) the client-capabilities window for a resource."""
        full_jid = str(full_jid or "")
        if self._client is None or not full_jid:
            return
        existing = self._feature_dialogs.get(full_jid)
        if existing is not None:
            try:
                existing.show()
                existing.raise_()
                existing.activateWindow()
                return
            except RuntimeError:
                self._feature_dialogs.pop(full_jid, None)
        from stanza_im.ui.client_features_dialog import ClientFeaturesDialog
        block = self._client_block_for(full_jid)
        parent = self._find_open_vcard(full_jid) or self._chat_dialog_parent()
        dialog = ClientFeaturesDialog(self._client, full_jid, block,
                                      parent=parent)
        self._feature_dialogs[full_jid] = dialog
        dialog.finished.connect(
            lambda _result, key=full_jid:
            self._feature_dialogs.pop(key, None))
        dialog.show()

    async def _reprobe_versions(self, jid: str) -> None:
        """Force a fresh resource-version lookup on a vCard refresh."""
        if self._client is None:
            return
        await self._client.probe_resource_versions(jid.split("/", 1)[0])

    def _on_contact_pep_updated(self, jid: str, kind: str, data: dict):
        """A contact's mood/activity/tune/location changed (XEP-0163 PEP)."""
        if not self._client:
            return
        bare = str(jid).split("/", 1)[0]
        entry = self._client.pep_data.get(bare, {})
        if kind in ("mood", "activity"):
            mood_data = entry.get("mood") or {}
            activity_data = entry.get("activity") or {}
            mood = mood_data.get("key") or ""
            activity = ((activity_data.get("sub")
                         or activity_data.get("group")) or "")
            self._roster.update_user(bare, mood=mood, activity=activity)
        summary = pep.format_summary(entry)
        value = summary.get(kind)
        if not value:
            return
        for key, dialog in list(self._vcard_dialogs.items()):
            if key.split("/", 1)[0] == bare:
                dialog.update_status({kind: value})

    def _on_omemo_aliases_updated(self, entries: list[dict]) -> None:
        """A private PEP alias event arrived from another own resource."""
        client = self._client
        if client is None or not getattr(client.omemo, "available", False):
            return
        client.omemo.apply_server_aliases(entries, replace=True)
        for view in list(self._omemo_views):
            try:
                view.refresh()
            except Exception:  # noqa: BLE001
                logger.debug("OMEMO view refresh failed", exc_info=True)

    def _on_notification_priorities_updated(self, entries: list[dict]) -> None:
        """Apply a live private-PEP priority update from another resource."""
        mapping: dict[str, str] = {}
        for entry in entries or []:
            jid = str(entry.get("jid") or "").split("/", 1)[0]
            priority = str(entry.get("priority") or "")
            if jid and priority in ("high", "low"):
                mapping[jid] = priority
        if mapping == self._notification_priorities:
            return
        self._notification_priorities = mapping
        from stanza_im.core import notification_priorities
        try:
            notification_priorities.save(mapping)
        except Exception:  # noqa: BLE001
            pass
        self._update_priority_sticky()

    # ── Jingle RTP calls ─────────────────────────────────────────

    def _call_device_config(self) -> dict:
        dev = getattr(self._config, "devices", None)
        calls = getattr(self._config, "calls", None)
        return {
            "audio_input": getattr(dev, "audio_input", "") or "",
            "audio_output": getattr(dev, "audio_output", "") or "",
            "video_input": getattr(dev, "video_input", "") or "",
            "camera_mode": str(getattr(dev, "camera_mode", "") or ""),
            "screen_fps": int(getattr(dev, "screen_share_fps", 5) or 5),
            "screen_max_width": int(
                getattr(dev, "screen_share_max_width", 1920) or 0),
            "screen_max_height": int(
                getattr(dev, "screen_share_max_height", 0) or 0),
            "audio_codec": str(getattr(calls, "audio_codec", "auto") or "auto"),
            "video_codec": str(getattr(calls, "video_codec", "auto") or "auto"),
            "audio_bitrate_kbps": int(
                getattr(calls, "audio_bitrate_kbps", 96) or 96),
            "video_bitrate_kbps": int(
                getattr(calls, "video_bitrate_kbps", 1000) or 1000),
            "video_max_height": int(
                getattr(calls, "video_max_height", 0) or 0),
            "motion_boost": bool(getattr(calls, "motion_boost", False)),
            "incoming_max_kbps": int(
                getattr(calls, "incoming_max_kbps", 0) or 0),
        }

    def _call_quality_info(self, key: str):
        """Codec/resolution/bitrate snapshot for the call info popup."""
        if self._client is None:
            return None
        try:
            return self._client.rtp_calls.quality_info(key)
        except Exception:  # noqa: BLE001 - diagnostics must not break the UI
            return None

    def _call_quality_defaults(self) -> tuple[int, int]:
        """The configured video bitrate/height for the live quality menu."""
        calls = getattr(self._config, "calls", None)
        return (int(getattr(calls, "video_bitrate_kbps", 1000) or 1000),
                int(getattr(calls, "video_max_height", 0) or 0))

    def _incoming_max_default(self) -> int:
        """The configured incoming REMB cap (0 = auto)."""
        calls = getattr(self._config, "calls", None)
        return max(0, int(getattr(calls, "incoming_max_kbps", 0) or 0))

    def _call_pip_default(self) -> bool:
        """Whether a video call should show its own picture-in-picture view."""
        calls = getattr(self._config, "calls", None)
        return bool(getattr(calls, "pip", True))

    def _save_call_quality(self, bitrate: int | None,
                           height: int | None) -> None:
        """Persist a live quality choice so the next call starts with it."""
        calls = getattr(self._config, "calls", None)
        if calls is None:
            return
        changed = False
        if bitrate is not None:
            value = int(bitrate)
            if int(getattr(calls, "video_bitrate_kbps", 0) or 0) != value:
                calls.video_bitrate_kbps = value
                changed = True
        if height is not None:
            value = int(height)
            if int(getattr(calls, "video_max_height", 0) or 0) != value:
                calls.video_max_height = value
                changed = True
        if changed:
            try:
                self._config.save()
            except Exception:  # noqa: BLE001 - keep the live call usable
                logger.debug("CALL quality save failed", exc_info=True)

    def _apply_active_call_quality(self) -> None:
        """Push the configured video quality into already-running calls."""
        client = getattr(self, "_client", None)
        manager = getattr(client, "rtp_calls", None) if client else None
        sessions = getattr(manager, "sessions", {}) or {}
        if not sessions:
            return
        bitrate, height = self._call_quality_defaults()
        for sid in list(sessions):
            try:
                manager.set_call_video_quality(sid, bitrate, height)
            except Exception:  # noqa: BLE001 - a closing call must not break apply
                logger.debug("CALL quality apply failed for %s", sid,
                             exc_info=True)

    def _apply_active_motion_boost(self) -> None:
        """Apply a changed motion-boost preference to running calls."""
        client = getattr(self, "_client", None)
        manager = getattr(client, "rtp_calls", None) if client else None
        if manager is None:
            return
        fn = getattr(manager, "set_motion_boost", None)
        if callable(fn):
            fn(bool(getattr(getattr(self._config, "calls", None),
                            "motion_boost", False)))

    def _apply_active_call_incoming(self) -> None:
        """Apply the incoming REMB cap to running calls and their windows."""
        client = getattr(self, "_client", None)
        manager = getattr(client, "rtp_calls", None) if client else None
        if manager is None:
            return
        value = self._incoming_max_default()
        fn = getattr(manager, "set_incoming_max_all", None)
        if callable(fn):
            fn(value)
        for window in list(self._call_windows.values()):
            setter = getattr(window, "set_incoming_max", None)
            if callable(setter):
                setter(value)
        for window in list(self._muji_windows.values()):
            setter = getattr(window, "set_incoming_max", None)
            if callable(setter):
                setter(value)

    def _on_call_visibility(self, sid: str, visible: bool) -> None:
        """Pause the local PiP capture while its call window is hidden."""
        if not self._client:
            return
        session = self._client.rtp_calls.sessions.get(sid)
        window = self._call_windows.get(sid)
        if not visible:
            self._client.rtp_calls.stop_call_preview(sid)
            self._client.set_call_local_preview(sid, False)
            return
        if (window is not None and not getattr(window, "_failed", False)
                and window.is_pip_enabled()):
            if session is not None and getattr(session, "call", None) is None:
                self._client.rtp_calls.start_call_preview(sid)
            else:
                self._client.set_call_local_preview(sid, True)

    def _on_call_pip_toggled(self, sid: str, enabled: bool) -> None:
        if self._client:
            session = self._client.rtp_calls.sessions.get(sid)
            if enabled and session is not None and getattr(
                    session, "call", None) is None:
                self._client.rtp_calls.start_call_preview(sid)
            else:
                self._client.rtp_calls.stop_call_preview(sid)
                self._client.set_call_local_preview(sid, enabled)

    def _on_incoming_requested(self, key: str, kbps: int) -> None:
        """Persist and apply an incoming cap chosen in a call window."""
        value = max(0, int(kbps or 0))
        calls = getattr(self._config, "calls", None)
        if calls is not None:
            calls.incoming_max_kbps = value
            try:
                self._config.save()
            except Exception:  # noqa: BLE001 - keep the live call usable
                logger.debug("CALL incoming cap save failed", exc_info=True)
        if self._client:
            self._client.rtp_calls.set_incoming_max(key, value)
        self._apply_active_call_incoming()

    def _on_call_quality_requested(self, sid: str, bitrate: int,
                                   height: int) -> None:
        self._save_call_quality(bitrate, height)
        if self._client is not None:
            self._client.rtp_calls.set_call_video_quality(
                sid, bitrate, height)

    def _on_call_requested(self, jid: str, video: bool = False) -> None:
        if not self._client:
            return
        if not self._client.rtp_calls.available:
            self._tray.show_message(APP_NAME, tr("call_unavailable"))
            return
        self._client.call_devices = self._call_device_config()
        logger.info("CALL request to %s (video=%s)", jid, video)
        self._client.start_call(jid, video)

    def _on_attention_ping_requested(self, jid: str) -> None:
        """Send a XEP-0224 attention request (installed by the plugin)."""
        if self._client and getattr(self, "_attention_feature", ""):
            self._client.send_attention(jid.split("/", 1)[0])

    def _on_contact_caps(self, bare: str) -> None:
        """A contact's capabilities arrived — refresh the call menu."""
        if not self._client:
            return
        audio = self._client.supports_calls(bare)
        video = self._client.supports_calls(bare, video=True)
        logger.debug("CALL caps %s: audio=%s video=%s", bare, audio, video)
        self._chat_window.set_call_support(bare, audio, video)
        self._roster.set_client_icon(bare, self._client.client_icon(bare))
        self.apply_attention_support(bare)
        self._apply_omemo_support(bare)

    def _apply_call_support(self, jid: str) -> None:
        """Apply a 1:1 tab's call support from the already-resolved caps.

        ``set_call_support`` is otherwise driven by the ``contact_caps`` event,
        which never fires again once the caps were resolved before the tab
        opened — the button would stay disabled although the roster menu offers
        the call.
        """
        if not self._client:
            return
        bare = jid.split("/", 1)[0]
        if bare in self._conference_roster or bare in self._muc_self_nicks:
            return
        self._chat_window.set_call_support(
            jid, self._client.supports_calls(bare),
            self._client.supports_calls(bare, video=True))
        self.apply_attention_support(bare)
        self._apply_omemo_support(jid)

    def _apply_omemo_support(self, jid: str) -> None:
        """Show the OMEMO lock and reflect the chat's mode."""
        client = self._client
        if client is None or not getattr(client.omemo, "available", False):
            return
        bare = jid.split("/", 1)[0]
        if bare in self._muc_self_nicks or bare in self._conference_roster:
            # A conference needs a non-anonymous room (XEP-0384 §5.8).
            features = self._muc_room_features.get(bare, set())
            peer_supported = "muc_nonanonymous" in features
        else:
            peer_supported = client.supports_omemo(bare)
        # The lock button is always visible while OMEMO is available; only the
        # "OMEMO" mode entry depends on the peer's support.
        self._chat_window.set_omemo_support(jid, True, peer_supported)
        self._chat_window.set_omemo_mode(jid, client.omemo.chat_mode(bare))
        is_conf = (bare in self._muc_self_nicks
                   or bare in self._conference_roster)
        if not peer_supported and not is_conf:
            # Many clients do not advertise OMEMO in their caps but publish a
            # device list.  Probe lazily for an open 1:1 chat only; a roster
            # caps update must not start a force-download for every contact.
            chat = self._chat_window.get_chat(bare)
            probing = getattr(self, "_omemo_probing", set())
            probed = getattr(self, "_omemo_probed", set())
            if (chat is not None
                    and bare not in probed
                    and bare not in probing
                    and bare not in getattr(self, "_transport_jids", ())):
                probing.add(bare)
                self._start_task(self._check_peer_omemo(jid, bare))

    async def _check_peer_omemo(self, jid: str, bare: str) -> None:
        """Enable the OMEMO entry when an open chat's peer has devices.

        ``force=False`` reads the PEP cache/subscription state instead of
        issuing a device-list request for every contact whose caps are silent.
        Explicit device-manager/refresh actions still force-download.
        """
        client = self._client
        if client is None or not getattr(client.omemo, "available", False):
            getattr(self, "_omemo_probing", set()).discard(bare)
            return
        try:
            await client.omemo.refresh_device_lists([bare], force=False)
            devices = await client.omemo.devices(bare)
        except Exception:  # noqa: BLE001
            logger.debug("OMEMO peer check failed for %s", bare, exc_info=True)
            devices = []
        finally:
            getattr(self, "_omemo_probing", set()).discard(bare)
            getattr(self, "_omemo_probed", set()).add(bare)
        if devices and self._client is not None:
            self._chat_window.set_omemo_support(jid, True, True)

    def _on_omemo_mode_requested(self, jid: str, mode: str) -> None:
        if self._client is None or not getattr(self._client.omemo,
                                               "available", False):
            return
        self._client.omemo.set_chat_mode(jid, mode)
        self._chat_window.set_omemo_mode(jid, mode)

    def _maybe_auto_enable_omemo(self, jid: str) -> None:
        """Enable OMEMO for *jid* after an encrypted message arrived."""
        client = self._client
        if client is None or not getattr(client.omemo, "available", False):
            return
        if not bool(getattr(self._config.omemo, "auto_enable", True)):
            return
        bare = jid.split("/", 1)[0]
        if client.omemo.chat_mode(bare) == "omemo":
            return
        client.omemo.set_chat_mode(bare, "omemo")
        self._apply_omemo_support(bare)
        self._chat_window.set_omemo_mode(bare, "omemo")
        chat = self._chat_window.get_chat(bare)
        if chat:
            chat.add_status(tr("omemo_auto_enabled"), _current_timestamp())

    def _on_omemo_trust_warning(self, kind: str, devices, identifier) -> None:
        """Show a chat system line when a new/untrusted device appears.

        The line carries the device id, its JID and a short fingerprint, plus a
        control link to the device manager, so an unexpected device can be
        investigated (e.g. a stale own device left in the PEP list).
        """
        omemo = self._client.omemo if self._client else None
        if omemo is None:
            return
        from urllib.parse import quote
        from stanza_im.include.utils import escape_html
        own_bare = (self._client.jid_str or "").split("/", 1)[0]
        chat = (self._chat_window.get_chat(identifier)
                if identifier else None)
        for device in devices or ():
            bare = str(getattr(device, "bare_jid", "") or identifier or "")
            dev_id = getattr(device, "device_id", "")
            try:
                name = omemo.device_name(
                    bare, int(device.device_id),
                    str(getattr(device, "label", "") or ""))
            except Exception:  # noqa: BLE001
                name = str(dev_id)
            try:
                fp = omemo.fingerprint(device.identity_key)
            except Exception:  # noqa: BLE001
                fp = ""
            groups = fp.split()
            short = " ".join(groups[:3]) + ("…" if len(groups) > 3 else "")
            own = bool(bare) and bare == own_bare
            key = ("omemo_new_own_device_warning" if own
                   else "omemo_new_device_warning")
            plain = tr(key, name=name, id=dev_id, jid=bare, fp=short)
            if chat is not None:
                link = (f'<a class="stanza-omemo" '
                        f'href="stanza:omemo:{quote(bare, safe="")}">'
                        f'{escape_html(tr("omemo_manage"))}</a>')
                text = tr(key, name=escape_html(name),
                          id=escape_html(str(dev_id)),
                          jid=escape_html(bare), fp=escape_html(short))
                chat.add_status(text + " " + link, _current_timestamp())
            else:
                self._push_system_event(plain)

    def apply_attention_support(self, jid: str) -> None:
        """Sync the XEP-0224 bell of a 1:1 tab.

        The bell is *visible* only while the attention plugin is active
        (``self._attention_feature`` set) and *enabled* only when the peer
        advertises that namespace.
        """
        if jid in self._pm_targets:
            return
        feature = getattr(self, "_attention_feature", "")
        plugin_active = bool(feature)
        bare = jid.split("/", 1)[0]
        # The peer counts as supporting attention if its caps advertise it or
        # it has ever sent us an attention request (Psi+ sends without
        # announcing it in caps).
        peer_supports = bool(
            plugin_active
            and (bare in getattr(self, "_attention_seen", set())
                 or (self._client
                     and self._client.supports_feature(bare, feature))))
        logger.debug("ATTENTION support %s: plugin=%s peer=%s",
                     bare, plugin_active, peer_supports)
        self._chat_window.set_attention_support(
            bare, plugin_active, peer_supports)

    def _on_call_incoming(self, sid: str, peer: str, kind: str) -> None:
        if not self._client:
            return
        self._client.call_devices = self._call_device_config()
        if self._client.call_auto_accept:
            self._client.answer_call(sid, True, kind == "video")
            return
        from stanza_im.ui.call_window import IncomingCallDialog
        show_self = kind == "video" and self._call_pip_default()
        dlg = IncomingCallDialog(
            self._call_display_name(peer), kind, self,
            avatar_path=self._call_avatar(peer),
            avatar_radius=self._call_avatar_radius(),
            sid=sid, show_self=show_self)
        dlg.decision.connect(
            lambda accept, video, s=sid:
                self._on_incoming_decision(s, accept, video, proposal=False))
        if show_self and self._client:
            self._client.rtp_calls.start_call_preview(sid)
        self._incoming_calls[sid] = dlg
        dlg.finished.connect(
            lambda _r, s=sid: self._on_incoming_dialog_closed(s))
        self._place_dialog_over(dlg, self)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        self._start_call_ring()

    def _on_incoming_dialog_closed(self, sid: str) -> None:
        """An incoming-call prompt closed: drop it and stop the ringtone."""
        self._incoming_calls.pop(sid, None)
        if self._client:
            self._client.rtp_calls.stop_call_preview(sid)
        self._stop_call_ring()

    def _on_incoming_decision(self, sid: str, accept: bool, video: bool,
                              proposal: bool = False) -> None:
        """Stop the prompt self-view before the real engine owns the camera."""
        if self._client:
            self._client.rtp_calls.stop_call_preview(sid)
            if proposal:
                self._client.answer_proposal(sid, accept, video)
            else:
                self._client.answer_call(sid, accept, video)

    def _on_call_proposed(self, sid: str, peer: str, kind: str) -> None:
        """An incoming XEP-0353 proposal (ring) before the Jingle session."""
        if not self._client:
            return
        self._client.call_devices = self._call_device_config()
        logger.info("CALL proposed by %s (sid=%s kind=%s)", peer, sid, kind)
        if self._client.call_auto_accept:
            self._client.answer_proposal(sid, True, kind == "video")
            return
        from stanza_im.ui.call_window import IncomingCallDialog
        show_self = kind == "video" and self._call_pip_default()
        dlg = IncomingCallDialog(
            self._call_display_name(peer), kind, self,
            avatar_path=self._call_avatar(peer),
            avatar_radius=self._call_avatar_radius(),
            sid=sid, show_self=show_self)
        dlg.decision.connect(
            lambda accept, video, s=sid:
                self._on_incoming_decision(s, accept, video, proposal=True))
        if show_self and self._client:
            self._client.rtp_calls.start_call_preview(sid)
        self._incoming_calls[sid] = dlg
        dlg.finished.connect(
            lambda _r, s=sid: self._on_incoming_dialog_closed(s))
        self._place_dialog_over(dlg, self)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        self._start_call_ring()

    def _on_call_proposal_ended(self, sid: str, reason: str) -> None:
        self._stop_call_ring()
        if self._client:
            self._client.rtp_calls.stop_call_preview(sid)
        dlg = self._incoming_calls.pop(sid, None)
        if dlg is not None:
            dlg.close()

    def _open_call_window(self, sid: str, peer: str, video: bool = False):
        window = self._call_windows.get(sid)
        if window is not None:
            return window
        from stanza_im.ui.call_window import CallWindow
        # A separate top-level window (never a child of the main window, which
        # would embed it over the roster).
        bitrate, max_height = self._call_quality_defaults()
        session = (self._client.rtp_calls.sessions.get(sid)
                   if self._client else None)
        window = CallWindow(sid, self._call_display_name(peer), video,
                            avatar_path=self._call_avatar(peer),
                            avatar_radius=self._call_avatar_radius(),
                            video_bitrate=bitrate, max_height=max_height,
                            info_provider=self._call_quality_info,
                            audio_enabled=bool(getattr(
                                session, "audio_enabled", True)),
                            remote_audio_enabled=bool(getattr(
                                session, "remote_audio_enabled", True)),
                            incoming_max=self._incoming_max_default(),
                            pip_enabled=self._call_pip_default(),
                            peer_jid=peer)
        window.hangup.connect(self._on_call_hangup)
        window.audio_toggled.connect(self._on_call_audio_toggled)
        window.video_mode_requested.connect(self._on_video_mode_requested)
        window.receive_toggled.connect(self._on_call_receive_toggled)
        window.quality_requested.connect(self._on_call_quality_requested)
        window.incoming_requested.connect(self._on_incoming_requested)
        window.pip_toggled.connect(self._on_call_pip_toggled)
        window.redial_requested.connect(self._on_call_redial)
        window.render_size_changed.connect(self._on_call_render_size)
        window.visibility_changed.connect(self._on_call_visibility)
        self._place_window_near_main(window)
        if video and self._call_pip_default():
            if session is not None and getattr(session, "call", None) is None:
                self._client.rtp_calls.start_call_preview(sid)
            else:
                self._client.set_call_local_preview(sid, True)
        window.show()
        window.raise_()
        window.activateWindow()
        self._call_windows[sid] = window
        return window

    def _place_window_near_main(self, window) -> None:
        try:
            geo = self.geometry()
            window.move(geo.right() + 20, geo.top() + 40)
        except Exception:
            pass

    def _on_call_state(self, sid: str, peer: str, state: str) -> None:
        session = (self._client.rtp_calls.sessions.get(sid)
                   if self._client else None)
        if getattr(session, "muji_room", ""):
            self._sync_muji_preview(session.muji_room)
            if state == "active":
                window = self._muji_windows.get(session.muji_room)
                if (window is not None
                        and not getattr(window, "_duration_start", 0)):
                    window.start_duration()
            return
        if state == "ringing":
            window = self._open_call_window(
                sid, peer, bool(getattr(session, "video", False)))
            window.set_state(tr("call_ringing"))
            self._start_call_ringback()
            return
        window = self._call_windows.get(sid)
        if state == "connecting":
            self._stop_call_ringback()
            if window is None:
                window = self._open_call_window(
                    sid, peer, bool(getattr(session, "video", False)))
            window.set_state(tr("call_connecting"))
            return
        if state == "active":
            self._stop_call_ringback()
            if window is None:
                window = self._open_call_window(
                    sid, peer, bool(getattr(session, "video", False)))
            window.set_state(tr("call_active"))
            window.start_duration()

    def _on_call_video_frame(self, sid: str, image) -> None:
        window = self._call_windows.get(sid)
        if window is not None:
            window.set_frame(image)
        session = (self._client.rtp_calls.sessions.get(sid)
                   if self._client else None)
        room = getattr(session, "muji_room", "")
        if room:
            nick = self._muji_nick_for_sid(room, sid)
            conf = self._client.muji.conferences.get(room)
            # Ignore a frame whose sender already left the call (avoids a
            # phantom tile after a leave).
            if nick and conf is not None and nick in conf.participants:
                muji = self._muji_windows.get(room)
                if muji is not None:
                    muji.set_frame(nick, image)

    def _on_call_local_video_frame(self, sid: str, image) -> None:
        """Own-camera frame for a 1:1 PiP or a conference self-preview."""
        session = (self._client.rtp_calls.sessions.get(sid)
                   if self._client else None)
        room = getattr(session, "muji_room", "")
        if not room:
            window = self._call_windows.get(sid)
            if window is not None:
                window.set_local_frame(image)
                return
            dialog = self._incoming_calls.get(sid)
            if dialog is not None:
                dialog.set_local_frame(image)
            return
        if self._muji_preview_sids.get(room) != sid:
            return
        window = self._muji_windows.get(room)
        if window is not None:
            window.set_local_frame(image)

    def _on_muji_local_video_frame(self, room: str, image) -> None:
        """Own-camera frame from a conference's standalone self-preview."""
        window = self._muji_windows.get(room)
        if window is not None:
            window.set_local_frame(image)

    def _on_call_ended(self, sid: str, peer: str, reason: str) -> None:
        logger.info("CALL ended %s (%s)", sid, reason)
        was_calling = bool(self._ringback_path)
        self._stop_call_ring()
        self._stop_call_ringback()
        # The peer rejected a call we placed: play the fast-busy tone.
        if was_calling and str(reason).lower() in ("decline", "busy", "reject"):
            self._play_call_busy()
        window = self._call_windows.pop(sid, None)
        if window is not None:
            window.stop_duration()
            window.set_state(tr("call_ended"))
            window.close()
        if self._client:
            self._client.rtp_calls.stop_call_preview(sid)
            self._client.set_call_local_preview(sid, False)
        dlg = self._incoming_calls.pop(sid, None)
        if dlg is not None:
            dlg.close()

    # ── Call sounds (ringtone / ringback / busy) ─────────────────

    def _start_call_ring(self) -> None:
        """Loop the ringtone for an incoming 1:1 call."""
        if not bool(getattr(self._config.notifications,
                            "sound_call_incoming", True)):
            return
        path = sounds_mod.effect_path("effects/ringtone.wav")
        if not path or not os.path.isfile(path):
            return
        self._ringing_path = path
        self._sounds.play_file(path, loop=True)

    def _stop_call_ring(self) -> None:
        if self._ringing_path:
            self._sounds.stop_file(self._ringing_path)
            self._ringing_path = ""

    def _start_call_ringback(self) -> None:
        """Loop the ringback tone while an outgoing call is ringing."""
        path = sounds_mod.call_tone_path("ringback")
        if not path:
            return
        self._ringback_path = path
        self._sounds.play_file(path, loop=True)

    def _stop_call_ringback(self) -> None:
        if self._ringback_path:
            self._sounds.stop_file(self._ringback_path)
            self._ringback_path = ""

    def _play_call_busy(self) -> None:
        """Play the fast-busy tone (a rejected outgoing call)."""
        path = sounds_mod.call_tone_path("busy")
        if path:
            self._sounds.play_file(path)

    def _on_call_ended_remote(self, sid: str, peer: str,
                              reason: str = "") -> None:
        """A remote hangup: keep the last frame with the ended overlay."""
        window = self._call_windows.get(sid)
        if window is None:
            return
        self._stop_call_ring()
        self._stop_call_ringback()
        window.stop_duration()
        window.show_ended()

    def _on_call_failed(self, sid: str, peer: str, error: str,
                        video: bool = False) -> None:
        logger.warning("CALL failed for %s: %s", peer, error)
        window = self._call_windows.get(sid) if sid else None
        if window is not None:
            if self._client:
                self._client.rtp_calls.stop_call_preview(sid)
                self._client.set_call_local_preview(sid, False)
            window.show_failed(error)
            return
        self._tray.show_message(
            APP_NAME, tr("call_failed", peer=peer, error=error))

    def _on_call_render_size(self, sid: str, width: int, height: int) -> None:
        """Keep remote-frame conversion close to the visible window size."""
        if self._client:
            self._client.rtp_calls.set_call_render_size(sid, width, height)

    def _on_call_redial(self, sid: str, peer_jid: str, video: bool) -> None:
        """Re-dial after a failed call, using the same audio/video mode."""
        window = self._call_windows.pop(sid, None)
        if window is not None:
            window._failed = True
            window.close()
        if self._client:
            self._client.rtp_calls.stop_call_preview(sid)
            self._client.set_call_local_preview(sid, False)
        self._on_call_requested(peer_jid, video)

    def _on_call_hangup(self, sid: str) -> None:
        window = self._call_windows.get(sid)
        if window is not None and (getattr(window, "_failed", False)
                                   or getattr(window, "_ended", False)):
            self._call_windows.pop(sid, None)
        if self._client:
            self._client.rtp_calls.stop_call_preview(sid)
            self._client.end_call(sid)

    def _on_call_audio_toggled(self, sid: str, enabled: bool) -> None:
        if self._client:
            self._client.set_call_audio(sid, enabled)

    def _on_call_receive_toggled(self, sid: str, enabled: bool) -> None:
        """Mute/unmute the *remote* audio of a 1:1 call (playback)."""
        if self._client:
            self._client.rtp_calls.set_call_audio_receive(sid, enabled)

    def _on_video_mode_requested(self, key: str, mode: str) -> None:
        """Switch the outgoing video: off / camera / screen region / screen.

        *key* is a 1:1 call sid or a Muji room JID (the window already applies
        the global camera gate; the screen source is switched here).
        """
        if not self._client:
            return
        is_muji = key in self._muji_windows
        window = (self._muji_windows.get(key) if is_muji
                  else self._call_windows.get(key))
        if mode == "off":
            if not is_muji:
                self._client.set_call_video(key, False)
            self._client.rtp_calls.set_screen_share(key, "camera")
            if window is not None:
                window.set_video_mode("off")
            return
        if not is_muji:
            self._client.set_call_video(key, True)
        if mode == "camera":
            self._client.rtp_calls.set_screen_share(key, "camera")
            if window is not None:
                window.set_video_mode("camera")
            return
        from stanza_im.include import screen as screen_mod
        if screen_mod.wayland():
            self._tray.show_message(APP_NAME, tr("call_screen_wayland"))
        region = None
        if mode == "region":
            from stanza_im.ui.screen_region_dialog import ScreenRegionDialog
            dialog = ScreenRegionDialog(self)
            if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
                return
            region = dialog.region()
            if region is None:
                return
        else:
            # The monitor under the cursor when the mode was chosen.
            screen = (QtWidgets.QApplication.screenAt(QtGui.QCursor.pos())
                      or QtWidgets.QApplication.primaryScreen())
            if screen is not None:
                geo = screen.geometry()
                region = (geo.x(), geo.y(), geo.width(), geo.height())
        self._client.rtp_calls.set_screen_share(key, mode, region)
        logger.info("CALL screen share %s for %s region=%s", mode, key, region)

    def _on_call_screen_share(self, key: str, mode: str,
                              has_region: bool) -> None:
        """Reflect the active video source on the call/conference button."""
        window = self._call_windows.get(key) or self._muji_windows.get(key)
        if window is None:
            return
        if mode == "camera":
            window.set_video_mode("camera")
        elif mode == "region":
            window.set_video_mode("region")
        else:
            window.set_video_mode("screen")

    # ── Muji conference ──────────────────────────────────────────

    def _on_muji_call_requested(self, room: str, video: bool = False) -> None:
        """A MUC chat tab's call button was clicked — start a Muji call."""
        self._join_muji(room, video)

    def _join_muji(self, room: str, video: bool) -> None:
        if not self._client:
            return
        if not self._client.rtp_calls.available:
            self._tray.show_message(APP_NAME, tr("call_unavailable"))
            return
        self._client.call_devices = self._call_device_config()
        nick = self._muc_self_nicks.get(room, "")
        logger.info("MUJI join %s (video=%s)", room, video)
        self._client.join_muji(room, nick, video)

    def _on_muji_quality_requested(self, room: str, bitrate: int,
                                   height: int) -> None:
        self._save_call_quality(bitrate, height)
        if self._client is not None:
            self._client.rtp_calls.set_call_video_quality(
                room, bitrate, height)

    def _on_muji_joined(self, room: str) -> None:
        from stanza_im.ui.call_window import MujiCallWindow
        window = self._muji_windows.get(room)
        if window is None:
            nick = self._muc_self_nicks.get(room, "")
            bitrate, max_height = self._call_quality_defaults()
            window = MujiCallWindow(room, self_nick=nick,
                                    video_bitrate=bitrate,
                                    max_height=max_height,
                                    info_provider=self._call_quality_info,
                                    incoming_max=self._incoming_max_default())
            window.set_avatar_radius(
                getattr(self._config.appearance, "avatar_radius", 20))
            window.leave.connect(self._client.leave_muji)
            window.quality_requested.connect(
                self._on_muji_quality_requested)
            window.incoming_requested.connect(self._on_incoming_requested)
            window.participant_audio.connect(
                self._on_muji_participant_audio)
            window.participant_receive.connect(
                self._on_muji_participant_receive)
            window.participant_camera.connect(
                self._on_muji_participant_camera)
            window.video_mode_requested.connect(
                self._on_video_mode_requested)
            self._place_window_near_main(window)
            window.show()
            self._muji_windows[room] = window
        self._on_muji_updated(room)

    def _on_muji_started(self, room: str, video: bool) -> None:
        """A conference became active in the room (like the indicator lights)."""
        if self._config.chat.muc_show_status:
            chat = self._chat_window.get_chat(room)
            if chat is not None:
                from stanza_im.include.utils import format_time
                key = "muji_started_video" if video else "muji_started_audio"
                chat.add_status(tr(key), format_time())

    def _on_muji_ended(self, room: str, video: bool) -> None:
        """The last conference participant left — the room conference ended."""
        window = self._muji_windows.get(room)
        if window is not None:
            window.stop_duration()
        if self._config.chat.muc_show_status:
            chat = self._chat_window.get_chat(room)
            if chat is not None:
                from stanza_im.include.utils import format_time
                key = "muji_ended_video" if video else "muji_ended_audio"
                chat.add_status(tr(key), format_time())

    def _on_muji_updated(self, room: str) -> None:
        window = self._muji_windows.get(room)
        conf = self._client.muji.conferences.get(room) if self._client else None
        if window is not None and conf is not None:
            window.set_self_nick(self._muc_self_nicks.get(room, ""))
            nicks = sorted(conf.participants)
            window.set_participants(nicks)
            window.set_avatars({nick: self._muji_avatar(room, nick, conf)
                                for nick in nicks})
            window.set_video(conf.has_video())
        self._sync_muji_preview(room)
        self._sync_muji_indicator(room)

    def _muji_avatar(self, room: str, nick: str, conf) -> str:
        """Resolve (and lazily request) a participant's avatar cache path."""
        info = self._muc_users.get(room, {}).get(nick, {})
        path = usable_avatar(info.get("avatar_path"))
        participant = conf.participants.get(nick)
        real_jid = getattr(participant, "real_jid", "") if participant else ""
        bare = real_jid.split("/", 1)[0] if real_jid else ""
        if not path and bare and has_avatar(bare):
            path = avatar_path(bare)
        if not path and bare and self._client:
            # The client enforces the vCard TTL; a later vcard_received
            # refreshes the row in place.
            self._client.get_vcard(bare)
        return path or default_avatar()

    def _muji_preview_sid(self, room: str) -> str:
        """The first video session of a conference (self-preview source)."""
        if not self._client:
            return ""
        for sid, session in sorted(self._client.rtp_calls.sessions.items()):
            if (getattr(session, "muji_room", "") == room
                    and getattr(session, "video", False)):
                return sid
        return ""

    def _muji_has_video(self, room: str) -> bool:
        """True when our conference (or a peer) advertises a video content."""
        conf = self._client.muji.conferences.get(room) if self._client else None
        return conf.has_video() if conf is not None else False

    def _sync_muji_preview(self, room: str) -> None:
        """Keep exactly one own-video source feeding the conference self tile.

        Prefers a peer video session's local track; while no such session
        exists it falls back to a standalone camera capture so our own video
        is visible even alone in the room.
        """
        if not self._client:
            return
        conf = self._client.muji.conferences.get(room)
        joined = bool(conf and conf.joined)
        want = self._muji_preview_sid(room)
        current = self._muji_preview_sids.get(room, "")
        if want:
            self._client.stop_muji_preview(room)
            if want == current:
                return
            if current:
                self._client.set_call_local_preview(current, False)
            self._muji_preview_sids[room] = want
            self._client.set_call_local_preview(want, True)
            return
        if current:
            self._client.set_call_local_preview(current, False)
            self._muji_preview_sids[room] = ""
        if joined and self._muji_has_video(room):
            self._client.start_muji_preview(room)
        else:
            self._client.stop_muji_preview(room)

    def _on_muji_session(self, sid: str, peer_full: str, room: str) -> None:
        """An incoming Muji session-initiate — record the peer participant."""
        if self._client is not None:
            self._client.muji.note_session(room, peer_full)

    def _on_call_bound(self, sid: str) -> None:
        """A session's engine call is ready — re-apply conference device states.

        A participant's session is often bound *after* its list row was
        created, so the global/per-party microphone, speaker and camera
        choices must be pushed onto the freshly bound session.
        """
        session = (self._client.rtp_calls.sessions.get(sid)
                   if self._client else None)
        room = getattr(session, "muji_room", "")
        if not room:
            return
        nick = self._muji_nick_for_sid(room, sid)
        window = self._muji_windows.get(room)
        if nick and window is not None:
            window.apply_states(nick)

    def _on_muji_participant_audio(self, room: str, nick: str,
                                   enabled: bool) -> None:
        """Toggle sending this participant our microphone."""
        sid = self._muji_sid_for_nick(room, nick)
        if sid and self._client:
            self._client.set_call_audio(sid, enabled)

    def _on_muji_participant_receive(self, room: str, nick: str,
                                     enabled: bool) -> None:
        """Toggle hearing this participant's audio."""
        sid = self._muji_sid_for_nick(room, nick)
        if sid and self._client:
            self._client.set_call_audio_receive(sid, enabled)

    def _on_muji_participant_camera(self, room: str, nick: str,
                                    enabled: bool) -> None:
        """Toggle sending this participant our camera."""
        sid = self._muji_sid_for_nick(room, nick)
        if sid and self._client:
            self._client.set_call_video(sid, enabled)

    def _muji_sid_for_nick(self, room: str, nick: str) -> str:
        """Find the Jingle session sid for a conference participant."""
        if not self._client:
            return ""
        conf = self._client.muji.conferences.get(room)
        participant = (conf.participants.get(nick) if conf else None)
        if not participant or not participant.real_jid:
            return ""
        bare = participant.real_jid.split("/", 1)[0]
        for session in (self._client.rtp_calls.sessions or {}).values():
            if (session.muji_room == room
                    and session.peer_bare == bare):
                return session.sid
        return ""

    def _muji_nick_for_sid(self, room: str, sid: str) -> str:
        """Resolve a conference display nick for a Jingle session."""
        if not self._client:
            return ""
        session = self._client.rtp_calls.sessions.get(sid)
        if session is None:
            return ""
        conf = self._client.muji.conferences.get(room)
        if conf is not None:
            bare = session.peer_bare
            for nick, participant in conf.participants.items():
                if participant.real_jid and \
                        participant.real_jid.split("/", 1)[0] == bare:
                    return nick
        return str(session.peer_full).split("/", 1)[1] \
            if "/" in str(session.peer_full) else session.peer_bare

    def _on_muji_left(self, room: str) -> None:
        if self._client:
            self._client.stop_muji_preview(room)
        sid = self._muji_preview_sids.pop(room, "")
        if sid and self._client:
            self._client.set_call_local_preview(sid, False)
        window = self._muji_windows.pop(room, None)
        if window is not None:
            window.stop_duration()
            window.close()
        self._sync_muji_indicator(room)

    def _on_muji_invite(self, frm: str, room: str) -> None:
        logger.info("MUJI invite from %s to %s", frm, room)
        self._tray.show_message(APP_NAME, tr("muji_invite", room=room))

    def _show_profile(self, jid: str):
        """Show the contact's vCard (fetching it if not yet known)."""
        if not self._client:
            return
        if "/" in jid:
            self._pending_profile.add(jid)
            self._request_vcard(jid)
            return
        contact = self._client.get_contact(jid) if self._client else None
        card = getattr(contact, "vcard", None) if contact else None
        if isinstance(card, dict) and (card.get("fn") or card.get("nickname") or card.get("email")):
            self._open_vcard_info(jid, card)
        else:
            self._pending_profile.add(jid)
            self._request_vcard(jid)

    def _edit_my_vcard(self):
        if not self._client:
            return
        self._start_task(self._fetch_and_edit_my_vcard())

    async def _fetch_and_edit_my_vcard(self):
        from stanza_im.include.vcard import parse_vcard
        from stanza_im.ui.vcard_dialog import VCardEditDialog
        my = self._client.jid_str
        card = {}
        try:
            iq = await self._client.xmpp.plugin["xep_0054"].get_vcard(my)
            card = parse_vcard(iq)
        except Exception:
            pass
        if isinstance(card, dict) and "jid" in card:
            card["jid"] = my
        dlg = VCardEditDialog(card or {"jid": my}, self)

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            self._start_task(self._save_my_vcard(dlg))
        show_modeless(dlg, finished)

    async def _save_my_vcard(self, dlg) -> None:
        if await self._client.set_own_vcard(dlg.collect()):
            QtWidgets.QMessageBox.information(self, APP_NAME,
                                              tr("vcard_saved"))
        else:
            QtWidgets.QMessageBox.warning(self, APP_NAME,
                                          tr("vcard_save_error"))

    # ── XMPP URI handling (XEP-0147) ───────────────────────────────

    def _on_xmpp_uri(self, uri: str):
        """Act on a clicked ``xmpp:`` URI (XEP-0147)."""
        if not self._client:
            # An invitation may arrive on the login screen; queue it and let
            # the onboarding flow or a later session consume it.
            from stanza_im.include.xmpp_uri import parse_invitation
            if parse_invitation(uri) is not None:
                self.enqueue_uris([uri], raise_window=True)
            return
        from stanza_im.include.xmpp_uri import parse_xmpp_uri
        parsed = parse_xmpp_uri(uri)
        if not parsed:
            return
        jid = parsed["jid"]
        action = (parsed.get("action") or "").lower()
        params = parsed.get("params", {})

        if action == "register":
            QtWidgets.QMessageBox.information(
                self, APP_NAME, tr("onboarding_register_while_logged_in"))
            return

        if not jid:
            # XEP-0147 allows an address-less message URI, e.g.
            # ``xmpp:?message;body=…`` — offer to share the body.
            body = params.get("body") or params.get("thread") or ""
            if action in ("", "message") and body:
                self._on_share_requested(body)
                return
            QtWidgets.QMessageBox.warning(
                self, APP_NAME,
                tr("xmpp_uri_unhandled", action=action or "message"))
            return

        if action in ("", "message"):
            self._on_contact_open(jid)
            body = params.get("body") or params.get("thread")
            if body:
                chat = self._chat_window.get_chat(jid)
                if chat:
                    chat.set_input_text(body)
            return

        if action == "join":
            if jid in self._muc_self_nicks:
                self._on_contact_open(jid)
                return
            self._open_join_conference_dialog_for_jid(jid)
            return

        if action in ("roster", "subscribe"):
            preauth = str(params.get("preauth") or "")
            self._on_add_contact(
                jid=jid, preauth=preauth,
                invite_name=str(params.get("name") or ""))
            return

        QtWidgets.QMessageBox.warning(
            self, APP_NAME,
            tr("xmpp_uri_unhandled", action=action))

    def enqueue_uris(self, uris, raise_window: bool = True) -> None:
        """Queue ``xmpp:`` URIs from argv, the socket or the login field."""
        incoming = [str(uri) for uri in (uris or ()) if str(uri).strip()]
        if not incoming:
            if raise_window:
                self.show()
                self.raise_()
                self.activateWindow()
            return
        self._pending_uris.extend(incoming)
        if raise_window:
            self.show()
            self.raise_()
            self.activateWindow()
        self._process_pending_uris()

    def _on_invite_requested(self) -> None:
        """Ask for an invitation URI pasted into the login window."""
        text, ok = QtWidgets.QInputDialog.getText(
            self, tr("onboarding_title"), tr("onboarding_invite_prompt"))
        if ok and text.strip():
            self.enqueue_uris([text.strip()], raise_window=True)

    def _on_invite(self) -> None:
        if self._client is None:
            return
        from stanza_im.ui.invite_dialog import InviteDialog
        dialog = InviteDialog(self._client, self)
        self._invite_dialog = dialog
        show_modeless(dialog, lambda _result: setattr(
            self, "_invite_dialog", None))

    def _process_pending_uris(self) -> None:
        if (self._onboarding_dialog is not None
                or self._onboarding_registration is not None):
            return
        if not self._pending_uris:
            return
        if self._client is None:
            # With auto-connect enabled, wait for the session (or the failure
            # handler) instead of showing onboarding over the login splash.
            if ((self._config.auto_connect and self._config.jid)
                    or self._waiting_login_uri):
                return
            self._show_onboarding_for_next()
            return
        uri = self._pending_uris.pop(0)
        self._handle_invite_uri(uri)
        if self._pending_uris:
            QtCore.QTimer.singleShot(0, self._process_pending_uris)

    def _show_onboarding_for_next(self) -> None:
        from stanza_im.include.xmpp_uri import parse_invitation
        from stanza_im.ui.easy_onboarding_dialog import EasyOnboardingDialog
        while self._pending_uris:
            uri = self._pending_uris.pop(0)
            invite = parse_invitation(uri)
            if invite is None:
                self._tray.show_message(APP_NAME,
                                        tr("onboarding_invite_invalid"))
                continue
            self._onboarding_invite_uri = uri
            dialog = EasyOnboardingDialog(invite, self)
            dialog.login_requested.connect(self._on_onboarding_login)
            dialog.register_requested.connect(self._on_onboarding_register)
            dialog.finished.connect(
                lambda _result, d=dialog: self._on_onboarding_finished(d))
            self._onboarding_dialog = dialog
            show_modeless(dialog)
            return

    def _on_onboarding_finished(self, dialog) -> None:
        if self._onboarding_dialog is dialog:
            self._onboarding_dialog = None
        self._onboarding_invite_uri = ""
        QtCore.QTimer.singleShot(0, self._process_pending_uris)

    def _restore_onboarding_uri(self) -> None:
        if self._onboarding_invite_uri:
            self._pending_uris.insert(0, self._onboarding_invite_uri)
            self._onboarding_invite_uri = ""

    def _on_onboarding_login(self) -> None:
        # Keep the invitation until the user has actually logged in; do not
        # immediately reopen the same onboarding dialog.
        self._restore_onboarding_uri()
        self._waiting_login_uri = True
        self._stack.setCurrentIndex(_PAGE_LOGIN)
        self._login.setFocus()
        self._login.show()

    def _on_onboarding_register(self, data: dict) -> None:
        self._restore_onboarding_uri()
        if self._client is not None:
            QtWidgets.QMessageBox.information(
                self, APP_NAME, tr("onboarding_register_while_logged_in"))
            return
        from stanza_im.ui.account_registration_dialog import (
            AccountRegistrationDialog)
        dialog = AccountRegistrationDialog(
            self._config, self, store_account=True,
            preauth=str(data.get("preauth") or ""),
            suggested_server=str(data.get("server") or ""),
            suggested_username=str(data.get("username") or ""),
            username_locked=bool(data.get("username_locked", False)))
        dialog.registered.connect(self._on_onboarding_registered)
        self._onboarding_registration = dialog
        show_modeless(dialog, lambda _result: self._clear_onboarding_registration())

    def _clear_onboarding_registration(self) -> None:
        self._onboarding_registration = None
        QtCore.QTimer.singleShot(0, self._process_pending_uris)

    def _on_onboarding_registered(self, jid: str, password: str) -> None:
        self._onboarding_registration = None
        self._waiting_login_uri = False
        # A ``register`` invitation is fulfilled by the new account itself;
        # roster invitations stay pending and become a contact after login.
        from stanza_im.include.xmpp_uri import parse_invitation
        self._pending_uris = [
            uri for uri in self._pending_uris
            if (parse_invitation(uri) or {}).get("action") != "register"]
        self._login.prefill(jid, password)
        self._on_settings_applied()
        self._on_login(jid, password, self._config.last_status or "online")

    def _handle_invite_uri(self, uri: str) -> None:
        from stanza_im.include.xmpp_uri import parse_invitation
        invite = parse_invitation(uri)
        if invite is None:
            self._tray.show_message(APP_NAME, tr("onboarding_invite_invalid"))
            return
        if invite["action"] == "register":
            QtWidgets.QMessageBox.information(
                self, APP_NAME, tr("onboarding_register_while_logged_in"))
            return
        if self._client is None:
            self._pending_uris.insert(0, uri)
            self._show_onboarding_for_next()
            return
        jid = str(invite.get("jid") or "")
        bare = jid.split("/", 1)[0]
        try:
            already = bare in self._client.contacts
            subscribed = self._client.subscription(bare) in ("to", "both")
        except Exception:  # noqa: BLE001 - presentation only
            already, subscribed = False, False
        if already and subscribed:
            self._on_contact_open(bare)
            return
        self._on_add_contact(jid=jid,
                             preauth=str(invite.get("token") or ""),
                             invite_name=str(invite.get("name") or ""))

    def _open_join_conference_dialog_for_jid(self, jid: str):
        from stanza_im.ui.conference_dialog import JoinConferenceDialog
        room, sep, server = jid.partition("@")
        if not sep:
            room, server = "", jid
        servers = list(self._config.connection.conference_servers or [])
        if server and server not in servers:
            servers.insert(0, server)
        dlg = JoinConferenceDialog(self._client, servers,
                                   list(self._bookmarks.values()), self,
                                   room=room, server=server)
        dlg.vcard_requested.connect(self._show_profile)

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            data = dlg.collect()
            if data["server"] and data["server"] not in (
                    self._config.connection.conference_servers or []):
                stored = list(self._config.connection.conference_servers or [])
                stored.append(data["server"])
                self._config.connection.conference_servers = stored
                self._config.save()
            self._join_muc(data["room"], data["nick"], data["password"],
                           save_bookmark=data["save"],
                           bookmark_name=data["name"],
                           autojoin=data["autojoin"],
                           server=data["server"])
        show_modeless(dlg, finished)

    # ── vCard error ────────────────────────────────────────────────

    def _on_vcard_error(self, jid: str, condition: str = ""):
        if jid not in self._pending_profile:
            return
        self._pending_profile.discard(jid)
        bare = jid.split("/", 1)[0]
        is_conf = (bare in self._conference_roster
                   or jid in self._muc_self_nicks
                   or bare in self._muc_self_nicks)
        if (is_conf and condition == "item-not-found"
                and self._can_edit_room_vcard(bare)):
            # A room without a vCard answers item-not-found to the vCard
            # query, while its disco still advertises vcard-temp.  Let the
            # owner/admin open an empty room card and create it with Edit.
            self._open_vcard_info(jid, {"jid": jid})
            return
        # Non-blocking notice: a modal QMessageBox opened synchronously from the
        # client's vCard coroutine re-entered the event loop ("Cannot enter into
        # task").  A tray balloon is enough for an unavailable vCard.
        self._tray.show_message(
            APP_NAME, tr("vcard_room_unavailable" if is_conf
                         else "vcard_unavailable", jid=jid))

    def _recount_groups(self):
        """Recount online/total per group after presence changes."""
        for group in self._roster._groups.values():
            group.online_count = 0
            group.total_count = 0
        counts: dict[str, list[int]] = {}
        for user in self._roster._users:
            entry = counts.setdefault(user.group, [0, 0])
            entry[1] += 1
            if user.status != "offline":
                entry[0] += 1
        for name, (online, total) in counts.items():
            self._roster._groups[name].online_count = online
            self._roster._groups[name].total_count = total

    def _schedule_roster_repaint(self) -> None:
        """Debounce recount+sort+repaint so presence storms collapse into one.

        Model mutations (``update_user``/``add_user``/``remove_user``) stay
        immediate; only the O(n log n) sort and repaint are deferred.  When the
        window is hidden (in the tray) the work is skipped entirely and flushed
        again by ``showEvent``."""
        self._roster_repaint_pending = True
        if self._roster_repaint_timer is None:
            timer = QtCore.QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._flush_roster_repaint)
            self._roster_repaint_timer = timer
        if not self._roster_repaint_timer.isActive():
            self._roster_repaint_timer.start(80)

    def _flush_roster_repaint(self) -> None:
        """Apply a pending roster sort+repaint (timer fired or window shown)."""
        if self._roster_repaint_timer is not None:
            self._roster_repaint_timer.stop()
        if not self._roster_repaint_pending:
            return
        if not self._visible:
            return
        self._roster_repaint_pending = False
        self._recount_groups()
        self._roster.sort_and_update()

    def _on_presence_changed(self, bare_jid: str, show: str, status: str):
        show = show or "offline"
        old_show = next((user.status for user in self._roster._users
                         if user.jid == bare_jid), "offline")
        self._roster.update_user(bare_jid, status=show, status_message=status,
                                 icon_key=show_to_icon_key(show))
        if self._client:
            self._roster.set_client_icon(bare_jid,
                                         self._client.client_icon(bare_jid))
        # A transport's presence drives its row in the Transports tab and the
        # Connect/Disconnect button (live).
        if ((bare_jid in self._transport_jids
             or bare_jid in getattr(self, "_session_transports", set()))
                and self._transport_roster is not None):
            self._transport_roster.update_user(
                bare_jid, status=show, status_message=status,
                icon_key=show_to_icon_key(show))
            if self._client:
                self._transport_roster.set_client_icon(
                    bare_jid, self._client.client_icon(bare_jid))
            self._transport_roster.sort_and_update()
            self._update_transport_actions()
        chat = self._chat_window.get_chat(bare_jid)
        if chat and self._config.chat.show_status and old_show != show:
            chat.add_status(tr("status_changed", status=tr(f"status_{show}")),
                            time.strftime("%H:%M:%S"))
        self._chat_window.set_contact_status(bare_jid, show)
        if show == "offline":
            # A stale chat state from before the disconnect must not leave the
            # window title saying «активен».
            self._chat_window.set_remote_activity(bare_jid, "")
        self._schedule_roster_repaint()
        self._maybe_osd_status(bare_jid, show, old_show)
        self._notify_presence_sound(bare_jid, old_show, show)

    def _on_subscribed(self, jid: str):
        """A new contact was added (our subscribe was accepted)."""
        self._client.request_roster()

    # ── Chat ──────────────────────────────────────────────────────

    def _roster_name(self, jid: str) -> str:
        """Return the display name for *jid* from the roster, or ''."""
        for user in self._roster._users:
            if user.jid == jid:
                return user.name or user.jid
        return ""

    def _call_display_name(self, peer: str) -> str:
        """The roster name for a call peer (the bare JID when unknown)."""
        bare = (peer or "").split("/", 1)[0]
        return self._roster_name(bare) or bare

    def _call_avatar(self, peer: str) -> str:
        """The avatar cache path for a call peer ("" when none — the default)."""
        bare = (peer or "").split("/", 1)[0]
        return avatar_path(bare) if has_avatar(bare) else ""

    def _call_avatar_radius(self) -> int:
        return int(getattr(self._config.appearance, "avatar_radius", 100) or 100)

    def _seed_muc_chat(self, room: str, chat, *, title: str = "",
                       is_new: bool = False, anchor: dict | None = None) -> None:
        """Push the current MUC occupant state into an open tab."""
        self_nick = self._muc_self_nicks.get(room, "")
        users = self._muc_users.get(room, {})
        chat.set_self_nick(self_nick)
        chat.update_muc_users(list(users.values()), self_nick=self_nick)
        chat_title = title or self._muc_display_name(room)
        if self._client:
            chat.set_subject(self._client.get_muc_subjects(room))
        self._chat_window.set_chat_title(room, chat_title)
        chat.set_bookmarked(room in self._bookmarks)
        features = self._muc_room_features.get(room)
        if features is not None:
            chat.set_server_archive_available("urn:xmpp:mam:2" in features)
        elif room in self._mam_unsupported:
            chat.set_server_archive_available(False)
        if anchor:
            chat.set_restore_anchor(anchor)
            seen = {}
            entry = self._read_state(room)
            if entry.get("seen_ref") or entry.get("seen_ts") or entry.get("seen_sid"):
                seen = {"ref": entry.get("seen_ref",""), "ts": entry.get("seen_ts",""), "sid": entry.get("seen_sid","")}
            self._load_history(room, anchor, seen_anchor=seen or None)
        elif is_new or not chat._history:
            self._load_history(room)
        if is_new:
            self._request_vcard(room, force=True)

    def _contact_show(self, jid: str) -> str | None:
        """Presence show for a roster row, including classified transports.

        Classified transports are deliberately removed from the ordinary
        roster, so the tab-status lookup must also consult the Transports tab
        (and finally the client contact) instead of reporting an empty status.
        """
        for user in getattr(self._roster, "_users", ()):
            if user.jid == jid:
                return user.status
        transport_roster = getattr(self, "_transport_roster", None)
        if transport_roster is not None:
            for user in transport_roster._users:
                if user.jid == jid:
                    return user.status
        if self._client is not None:
            try:
                show = getattr(self._client.get_contact(jid), "show", "")
            except Exception:  # noqa: BLE001 - presentation only
                show = ""
            return show or None
        return None

    def _on_contact_open(self, jid: str):
        display_name = self._roster_name(jid) or jid.split("@")[0]
        self._touch_tab_activity(jid)
        # Captured before the tab is opened, while the counters still stand:
        # an unread conversation is resumed from its stored read anchor and
        # stays unread until the view actually reaches the newest message.
        restore_anchor = self._restore_anchor_for(jid)
        self._opening_chat = True
        try:
            if (jid in self._muc_self_nicks
                    or self._is_conference_jid(jid)):
                is_new = not self._chat_window.has_chat(jid)
                nick = (self._muc_self_nicks.get(jid)
                        or self._default_nick())
                chat = self._chat_window.open_groupchat(
                    jid, nick, display_name)
                self._seed_muc_chat(jid, chat, title=display_name,
                                    is_new=is_new, anchor=restore_anchor)
                self._apply_muji_support(jid)
                self._apply_muc_admin(jid)
                unread_state = self._unread_chats.get(jid) or {}
                if unread_state.get("unread") or unread_state.get("mentions"):
                    QtCore.QTimer.singleShot(
                        0, lambda key=jid: self._refresh_visible_state(key))
            else:
                self._track_not_in_roster(jid, display_name)
                is_new = not self._chat_window.has_chat(jid)
                chat = self._chat_window.open_chat(jid, display_name)
                self._apply_call_support(jid)
                pm = self._pm_targets.get(jid)
                if pm:
                    self._apply_pm_presence(jid, pm[0], pm[1], chat)
                else:
                    self._chat_window.set_contact_status(
                        jid, self._contact_show(jid) or "offline")
                self._focus_chat(jid, chat, is_new=is_new)
                self._request_vcard(jid)
        finally:
            self._opening_chat = False

    def _history_sync_in_progress(self, jid: str) -> bool:
        """True while a MAM sync or a forced post-sync reload owns *jid*."""
        return _history_sync_state(self, jid)

    def _qml_renderer_active(self) -> bool:
        """Whether chat tabs use the QML renderer (no prepared WebEngine HTML)."""
        chat_window = getattr(self, "_chat_window", None)
        options = getattr(chat_window, "_chat_options", {}) if chat_window else {}
        renderer = ((options or {}).get("renderer")
                    or getattr(self, "_active_chat_renderer", "")
                    or getattr(getattr(self, "_config", None), "chat", None)
                    and getattr(self._config.chat, "renderer", "")
                    or "webengine")
        return str(renderer).lower() == "qml"

    def _schedule_render_warmup(self) -> None:
        """Queue a small set of prepared chats after unread work settles."""
        if (self._render_warmup_scheduled or self._client is None
                or self._qml_renderer_active()):
            # QML has no prepared HTML cache; warming would only import the
            # WebEngine stack into a QML-only process.
            return
        self._render_warmup_scheduled = True
        keys: list[str] = []
        seen: set[str] = set()

        def add(key: str) -> None:
            key = str(key or "")
            if (not key or key in seen or self._chat_window.get_chat(key)
                    or len(keys) >= 20):
                return
            seen.add(key)
            keys.append(key)

        for key, entry in sorted(
                self._unread_chats.items(),
                key=lambda item: -int((item[1] or {}).get("unread") or 0)):
            if int((entry or {}).get("unread") or 0) > 0:
                add(key)
        for key in self._conference_roster:
            add(key)
        for key in self._bookmarks:
            add(key)
        self._render_warmup_queue = keys
        logger.debug("PREP[warm] queued=%d", len(keys))
        if keys:
            QtCore.QTimer.singleShot(500, self._warm_next_prepared)

    def _warm_next_prepared(self) -> None:
        if self._render_warmup_active or not self._render_warmup_queue:
            return
        if self._client is None or getattr(self, "_shutting_down", False):
            self._render_warmup_queue = []
            return
        key = self._render_warmup_queue.pop(0)
        if self._chat_window.get_chat(key) is not None:
            QtCore.QTimer.singleShot(0, self._warm_next_prepared)
            return
        self._render_warmup_active = True
        self._start_task(self._warm_prepared_chat(key))

    async def _warm_prepared_chat(self, key: str) -> None:
        try:
            from stanza_im.core import chat_render_cache, history
            client = self._client
            if client is None:
                return
            try:
                window = int(self._config.chat.history_limit)
            except (TypeError, ValueError):
                window = _HISTORY_PAGE
            window = max(10, min(window, _HISTORY_WINDOW_MAX))
            unread = int(self._read_state(key).get("unread") or 0)
            window = max(window, min(unread + window, _HISTORY_WINDOW_MAX))
            entries = await history.load_history_async(key, limit=window)
            if not entries or self._client is not client:
                return
            if self._chat_window.get_chat(key) is not None:
                return
            if self._qml_renderer_active():
                self._render_warmup_queue = []
                return
            ctx = self._render_warmup_context(key)
            if ctx is None:
                return
            from stanza_im.ui.chat_render_prepare import render_prepared
            result = render_prepared(entries, **ctx)
            if result is None:
                self._render_warmup_queue = []
                return
            settings, refs, html = result
            await asyncio.to_thread(
                chat_render_cache.put, client.jid_str.split("/", 1)[0],
                key, settings, refs, html, len(entries))
            logger.debug("PREP[warm] jid=%s rows=%d", key, len(entries))
        except Exception:  # noqa: BLE001 - warmup must never break startup
            logger.debug("PREP[warm] failed for %s", key, exc_info=True)
        finally:
            self._render_warmup_active = False
            if self._render_warmup_queue and self._client is not None:
                QtCore.QTimer.singleShot(600, self._warm_next_prepared)

    def _render_warmup_context(self, key: str) -> dict | None:
        from stanza_im.include.avatars import avatar_data_uri
        chat_window = self._chat_window
        if chat_window is None:
            return None
        is_muc = bool(self._is_conference_jid(key))
        options = dict(getattr(chat_window, "_chat_options", {}) or {})
        theme = (getattr(chat_window, "_muc_theme", None) if is_muc
                 else getattr(chat_window, "_theme", None))
        if theme is None:
            return None
        users = (list(self._muc_users.get(key, {}).values())
                 if is_muc else [])
        display_name = (self._muc_display_name(key) if is_muc
                        else (self._roster_name(key)
                              or key.split("@", 1)[0]))
        # A normal 1:1 tab leaves ``_peer_avatar`` empty and resolves the
        # sender's image from the JID; only a PM tab sets it explicitly.
        peer_avatar = ""
        if not is_muc and key in self._pm_targets:
            room, nick = self._pm_targets.get(key, ("", ""))
            peer_avatar = avatar_data_uri(key) or avatar_data_uri(nick) or ""
        return {
            "display_name": display_name,
            "is_muc": is_muc,
            "own_jid": str(getattr(self._client, "jid_str", "") or "")
                       .split("/", 1)[0],
            "own_avatar": self._own_avatar_uri(),
            "peer_avatar": peer_avatar,
            "users": users,
            "self_nick": self._muc_self_nicks.get(key, "") if is_muc else "",
            "theme": theme,
            "avatar_radius": int(getattr(chat_window, "_avatar_radius", 20)),
            "colored_nicks": bool(getattr(chat_window,
                                          "_colored_muc_nicks", True)),
            "show_hats": bool(getattr(chat_window,
                                      "_muc_hats_visible", True)),
            "show_avatars": bool(options.get("show_avatars", True)),
            "moderation": bool(self._muc_moderation.get(key, False)),
            "text_scale": float(options.get("text_scale", 1.0) or 1.0),
        }

    def _load_history(self, jid: str, anchor: dict | None = None,
                      seen_anchor: dict | None = None, force: bool = False,
                      **kwargs):
        """Feed previously saved messages from the SQLite history into chat.

        *anchor* is the persisted read state of an unread conversation.  The
        window is the ordinary tail of the conversation — the unseen messages
        are right there — and the anchor only places the "unread messages"
        separator above the first of them.  *background* loads an auto-joined
        room without reconciling/marking its counters before the user opens it.
        *force* supersedes an in-flight load; the post-MAM reload uses it so a
        stale pre-sync window can never win.
        """
        background = bool(kwargs.pop("background", False))
        self._start_task(self._load_history_async(
            jid, anchor, seen_anchor=seen_anchor, background=background,
            force=force))

    async def _load_history_async(self, jid: str, anchor: dict | None = None,
                                  seen_anchor: dict | None = None,
                                  background: bool = False,
                                  force: bool = False):
        started = time.monotonic()
        from stanza_im.core import history
        chat = self._chat_window.get_chat(jid)
        if not chat:
            self._history_reload_pending.discard(jid)
            return
        if (self._is_conference_jid(jid)
                and jid not in self._muc_joined):
            # A room's first local history page must not be rendered into a
            # QWebEngineView while its join response is still in flight.  The
            # join path calls _load_history again after muc_joined.
            logger.debug("HISTORY[defer] jid=%s not joined yet", jid)
            return
        anchor_ts = str((anchor or {}).get("ts") or "")
        if jid in self._history_loading:
            # A load is already on its way for this conversation.  Skip the
            # duplicate unless the newer call carries a read anchor that the
            # in-flight one lacks (otherwise an anchor-less join-time load
            # would swallow the boundary and the unread separator / @ list).
            # A forced post-sync reload supersedes it even with the same anchor.
            if not force and (
                    not anchor_ts
                    or anchor_ts == self._history_loading.get(jid, "")):
                return
        self._history_loading[jid] = anchor_ts
        seq = self._history_load_seq.get(jid, 0) + 1
        self._history_load_seq[jid] = seq
        try:
            if not os.path.isfile(history._path(jid)):
                await history.migrate_from_jsonl_async(jid)
            try:
                window = int(self._config.chat.history_limit)
            except (TypeError, ValueError):
                window = _HISTORY_PAGE
            unread = int(self._read_state(jid).get("unread") or 0)
            window = max(10, min(window, _HISTORY_WINDOW_MAX))
            # Load the complete unread suffix (a read anchor can be older than
            # the configured window); the extra rows prevent a partial window
            # from decrementing the badge before the real block is rendered.
            window = max(window, min(unread + window, _HISTORY_WINDOW_MAX))
            chat = self._chat_window.get_chat(jid)
            if chat is None:
                return
            entries = await history.load_history_async(jid, limit=window)
            exhausted = bool(entries) and not await \
                history.older_available_timestamp_async(
                    jid, entries[0].get("timestamp", ""))
        finally:
            if self._history_load_seq.get(jid) == seq:
                self._history_loading.pop(jid, None)
                self._history_reload_pending.discard(jid)
        # A newer load superseded this one: never apply a stale, anchor-less
        # window over it.
        if self._history_load_seq.get(jid) != seq:
            return
        if chat is None or self._chat_window.get_chat(jid) is not chat:
            return
        loader = getattr(chat, "load_prepared", None)
        prepared = (await asyncio.to_thread(loader, entries)
                    if callable(loader) else None)
        if prepared:
            logger.debug("PREP[hit] jid=%s rows=%d", jid, len(prepared))
        chat.set_history(entries, window, exhausted, anchor=anchor,
                         seen_anchor=seen_anchor, prepared=prepared)
        logger.info("CHAT[open] jid=%s rows=%d prepared=%s elapsed_ms=%d",
                    jid, len(entries), bool(prepared),
                    int((time.monotonic() - started) * 1000))
        try:
            repair_start = await history.history_repair_start_async(jid)
        except Exception:  # noqa: BLE001 - repair marker is best effort
            repair_start = ""
        if repair_start:
            self._queue_history_repair(jid, repair_start)
        entry = self._unread_chats.get(jid)
        active = (not background and self._chat_area_available()
                  and self._chat_window.current_jid() == jid)
        if active and entry is not None and entry.get("unread"):
            total = chat.unread_total()
            if total:
                # The loaded chronological suffix is authoritative; a stale
                # persisted count (e.g. from an older build) is corrected here.
                logger.debug("UNREAD[reconcile] jid=%s old=%s block=%s",
                             jid, entry.get("unread"), total)
                entry["unread"] = total
                # The public total/tray state must follow the corrected block
                # immediately; otherwise a smaller suffix leaves a stale
                # ``_unread_total`` and the tray keeps blinking.
                self._recount_unread()
                self._refresh_unread_badge(jid)
            # If total == 0 leave the old value for _apply_visible_unread: it
            # logs the reconciliation and performs the mark-read transition.
        entry = self._unread_chats.get(jid)
        if entry:
            read_ts = str(entry.get("read_ts") or "")
            seen_ts = str(entry.get("seen_ts") or "")
            if read_ts and read_ts > seen_ts:
                # The read point is authoritative: a partial-progress point
                # older than it cannot leave unread messages before the point
                # we already advertised as displayed (walkbook pravda 64 vs 33).
                entry["seen_ref"] = str(entry.get("read_ref") or "")
                entry["seen_ts"] = read_ts
                entry["seen_sid"] = str(entry.get("read_sid") or "")
                self._schedule_unread_save()
        self._push_unread_to_chat(jid)
        if active:
            QtCore.QTimer.singleShot(
                0, lambda key=jid: self._apply_visible_unread(key))

    def _queue_history_repair(self, jid: str, start_ts: str) -> None:
        """Schedule one forward MAM walk for a migrated damaged history."""
        if not jid or not start_ts:
            return
        client = self.__dict__.get("_client")
        if client is None:
            return
        running = self.__dict__.setdefault("_history_repair_running", set())
        tried = self.__dict__.setdefault("_history_repair_tried", set())
        if jid in running or jid in tried:
            return
        running.add(jid)
        tried.add(jid)
        self._start_task(self._repair_history_from_mam(
            jid, str(start_ts), running, tried))

    async def _repair_history_from_mam(self, jid: str, start_ts: str,
                                       running: set, tried: set) -> bool:
        """Refill messages overwritten by the old message_id dedup collision.

        Starts just before the earliest corrupted timestamp and walks forward
        through the server archive.  The fixed history dedup keeps existing old
        rows intact and inserts the messages that were previously lost.  On
        completion the active tab reloads and a background tab gets a tail
        refresh, so opening the chat immediately shows the repaired history.
        """
        from stanza_im.core import history
        try:
            client = self.__dict__.get("_client")
            if client is None:
                tried.discard(jid)
                return False
            is_muc = bool(self._is_conference_jid(jid))
            if is_muc and jid not in self.__dict__.get("_muc_joined", set()):
                tried.discard(jid)
                return False
            result = await client.fetch_history_mam_after_bounds(
                jid, start_ts=start_ts, limit=200, is_muc=is_muc,
                max_pages=200)
            if result is None:
                tried.discard(jid)
                return False
            incoming, last_ts, last_id, complete = result
            logger.info(
                "HISTORY[repair] jid=%s start=%s incoming=%d complete=%s "
                "last_ts=%s last_id=%s", jid, start_ts, int(incoming or 0),
                bool(complete), last_ts, last_id)
            if not complete:
                tried.discard(jid)
                return False
            await history.finish_history_repair_async(jid, start_ts)
            tried.discard(jid)
            chat = (self._chat_window.get_chat(jid)
                    if self.__dict__.get("_chat_window") is not None else None)
            if chat is not None:
                active = (self._chat_area_available()
                          and self._chat_window.current_jid() == jid)
                if active and not getattr(chat, "_user_scrolled_up", False):
                    self._reload_chat_after_sync(jid)
                else:
                    schedule = getattr(chat, "schedule_tail_refresh", None)
                    if callable(schedule):
                        schedule(0, force=True)
            return True
        except Exception:  # noqa: BLE001 - repair retries on a later load
            tried.discard(jid)
            logger.debug("HISTORY[repair] failed for %s", jid,
                         exc_info=True)
            return False
        finally:
            running.discard(jid)

    def _on_contact_context(self, jid: str, pos):
        menu = QtWidgets.QMenu(self)
        def defer(callback):
            menu.close()
            QtCore.QTimer.singleShot(0, callback)

        if self._client:
            self._client.ensure_caps(jid)
        is_conf = (jid in self._conference_roster or jid in self._muc_self_nicks)
        if jid in self._pm_roster:
            self._build_pm_menu(jid).exec(pos)
            return
        if jid in getattr(self, "_server_jids", set()):
            self._build_server_menu(jid).exec(pos)
            return
        if jid in getattr(self, "_not_in_roster", set()):
            domain = jid.split("@", 1)[1] if "@" in jid else ""
            preselect = (domain if any(
                gateway == domain for _, gateway in self._transport_gateways())
                else "")
            menu.addAction(
                self._menu_icon("add-user.png"), tr("ctx_add_to_roster"),
                lambda checked=False: defer(
                    lambda: self._on_add_contact(
                        jid=jid, name=jid.split("@", 1)[0],
                        preselect=preselect)))
            menu.addSeparator()
        menu.addAction(self._menu_icon("message.png"), tr("ctx_open_chat"),
                       lambda: self._on_contact_open(jid))
        menu.addAction(self._menu_icon("v-card-48.svg"), tr("ctx_view_profile"),
                       lambda checked=False: defer(lambda: self._show_profile(jid)))
        if self._client:
            send_menu = menu.addMenu(self._menu_icon("upload.svg"),
                                     tr("ctx_send_file"))
            send_menu.addAction(
                self._menu_icon("send.png"),
                tr("ft_p2p"),
                lambda checked=False: defer(lambda: self._pick_and_send_file(jid, "p2p")))
            send_menu.addAction(
                self._menu_icon("send.png"),
                tr("ft_p2p_ibb"),
                lambda checked=False: defer(lambda: self._pick_and_send_file(jid, "p2p-ibb")))
            send_menu.addAction(
                self._menu_icon("upload.svg"),
                tr("ft_http_upload"),
                lambda checked=False: defer(lambda: self._pick_and_send_file(jid, "http")))
            call_menu = menu.addMenu(self._menu_icon("call.svg"),
                                     tr("call_button"))
            if is_conf:
                available = bool(getattr(getattr(self._client, "rtp_calls", None),
                                         "available", False))
                can_audio = can_video = available
                audio_handler = lambda checked=False: defer(
                    lambda: self._join_muji(jid, False))
                video_handler = lambda checked=False: defer(
                    lambda: self._join_muji(jid, True))
            else:
                ours = bool(getattr(self._client.rtp_calls, "available", False))
                can_audio = ours and self._client.supports_calls(jid)
                can_video = ours and self._client.supports_calls(jid, video=True)
                audio_handler = lambda checked=False: defer(
                    lambda: self._on_call_requested(jid, False))
                video_handler = lambda checked=False: defer(
                    lambda: self._on_call_requested(jid, True))
            audio_action = call_menu.addAction(
                self._menu_icon("mic.svg"), tr("call_audio"))
            video_action = call_menu.addAction(
                self._menu_icon("camera.svg"), tr("call_video"))
            audio_action.setEnabled(can_audio)
            video_action.setEnabled(can_video)
            call_menu.setEnabled(can_audio or can_video)
            audio_action.triggered.connect(audio_handler)
            video_action.triggered.connect(video_handler)
            menu.addAction(
                self._menu_icon("whiteboard.svg"), tr("ctx_open_whiteboard"),
                lambda checked=False: defer(
                    lambda: self._on_whiteboard_requested(jid)))
        menu.addAction(self._menu_icon("history.png"), tr("ctx_show_history"),
                       lambda checked=False: defer(lambda: self._on_history_contact(jid)))
        if is_conf:
            from stanza_im.include.xmpp_uri import make_xmpp_uri
            menu.addAction(
                self._menu_icon("edit.png"),
                tr("conference_copy_join"),
                lambda checked=False: defer(
                    lambda: QtWidgets.QApplication.clipboard().setText(
                        make_xmpp_uri(jid, "join"))))
            self._build_priority_menu(menu, jid=jid)
        if not is_conf:
            self._build_invite_menu(menu, jid.split("/", 1)[0])
            menu.addAction(
                self._menu_icon("add-user.png"), tr("ctx_send_contact"),
                lambda checked=False: defer(
                    lambda: self._on_send_contact(jid.split("/", 1)[0])))
            for hook in list(self._contact_menu_hooks):
                try:
                    hook(menu, jid, is_conf)
                except Exception:  # noqa: BLE001
                    logger.debug("Contact menu hook failed", exc_info=True)
            menu.addSeparator()
            menu.addAction(self._menu_icon("edit.png"), tr("ctx_rename"),
                           lambda checked=False: defer(lambda: self._rename_contact(jid)))
            group_menu = menu.addMenu(self._menu_icon("system-users.png"),
                                      tr("ctx_group"))
            current_groups = {user.group for user in self._roster._users
                              if user.jid == jid}
            current_groups.discard(tr("roster_group_ungrouped"))
            no_group = group_menu.addAction(tr("ctx_no_group"))
            no_group.setCheckable(True)
            no_group.setChecked(not current_groups)
            no_group.triggered.connect(lambda: self._set_contact_groups(jid, []))
            group_menu.addSeparator()
            groups = sorted({user.group for user in self._roster._users
                             if user.group not in _virtual_roster_groups()
                             | {tr("roster_group_ungrouped")}},
                            key=str.casefold)
            for group in groups:
                action = group_menu.addAction(group)
                action.setCheckable(True)
                action.setChecked(group in current_groups)
                action.triggered.connect(
                    lambda checked, group=group: self._set_contact_groups(jid, [group]))
            group_menu.addSeparator()
            group_menu.addAction(
                tr("ctx_create_group"),
                lambda checked=False: defer(lambda: self._create_contact_group(jid)))
            if self._client:
                self._build_subscription_menu(menu, jid.split("/", 1)[0])
                self._build_priority_menu(menu, jid=jid.split("/", 1)[0])
                self._build_adhoc_menu(menu, jid)
                if getattr(self._client.omemo, "available", False):
                    menu.addAction(
                        self._menu_icon("shield.svg"), tr("omemo_manage"),
                        lambda checked=False: defer(
                            lambda: self._open_omemo_devices(jid)))
            if getattr(self._client, "supports_blocking", lambda: False)():
                menu.addSeparator()
                bare = jid.split("/", 1)[0]
                blocked = bare in self._blocked_jids
                block_action = menu.addAction(
                    self._menu_icon("block.svg"),
                    tr("ctx_unblock") if blocked else tr("ctx_block"),
                    lambda checked=False: defer(
                        lambda: self._on_toggle_block(bare)))
                block_action.setCheckable(True)
                block_action.setChecked(blocked)
                if getattr(self._client, "supports_reports", lambda: False)():
                    menu.addAction(
                        self._menu_icon("report.svg"), tr("ctx_report"),
                        lambda checked=False: defer(
                            lambda: self._on_report_contact(bare)))
        menu.addSeparator()
        menu.addAction(self._menu_icon("ok.png"), tr("ctx_mark_read"),
                       lambda: self._mark_chat_read(jid, whole=True))
        menu.addAction(self._menu_icon("clear.png"),
                       tr("ctx_clear_history"), lambda: self._on_clear_history(jid))
        if is_conf:
            menu.addAction(self._menu_icon("process-stop.png"),
                           tr("ctx_leave_conference"),
                           lambda: defer(lambda: self._on_leave_conference(jid)))
        else:
            menu.addAction(self._menu_icon("process-stop.png"),
                           tr("ctx_remove_contact"), lambda: self._on_remove_contact(jid))
        menu.exec(pos)

    def _build_server_menu(self, jid: str) -> QtWidgets.QMenu:
        """Context menu of an explicitly added server JID."""
        menu = QtWidgets.QMenu()

        def defer(callback):
            menu.close()
            QtCore.QTimer.singleShot(0, callback)

        menu.addAction(self._menu_icon("message.png"), tr("ctx_open_chat"),
                       lambda: self._on_contact_open(jid))
        menu.addAction(self._menu_icon("v-card-48.svg"), tr("ctx_view_profile"),
                       lambda checked=False: defer(lambda: self._show_profile(jid)))
        menu.addAction(self._menu_icon("history.png"), tr("ctx_show_history"),
                       lambda checked=False: defer(lambda: self._on_history_contact(jid)))
        if self._client:
            self._build_priority_menu(menu, jid=jid)
            self._build_adhoc_menu(menu, jid)
        menu.addSeparator()
        menu.addAction(self._menu_icon("service-discovery.png"),
                       tr("ctx_server_check"),
                       lambda checked=False: defer(lambda: self._recheck_server(jid)))
        menu.addAction(self._menu_icon("process-stop.png"),
                       tr("ctx_server_remove"),
                       lambda checked=False: defer(
                           lambda: self._remove_server_confirmed(jid)))
        return menu

    def _build_pm_menu(self, target: str) -> QtWidgets.QMenu:
        """Context menu of a private-message row (occupant features only)."""
        menu = QtWidgets.QMenu()

        def defer(callback):
            menu.close()
            QtCore.QTimer.singleShot(0, callback)

        room, nick = self._pm_targets.get(target, ("", ""))
        info = self._participant_info(room, nick) if room else {}
        real = self._participant_real_jid(info)
        menu.addAction(self._menu_icon("message.png"), tr("ctx_open_chat"),
                       lambda: self._on_contact_open(target))
        menu.addAction(self._menu_icon("v-card-48.svg"), tr("ctx_view_profile"),
                       lambda checked=False: defer(
                           lambda: self._on_chat_vcard(target)))
        menu.addAction(self._menu_icon("history.png"), tr("ctx_show_history"),
                       lambda checked=False: defer(
                           lambda: self._on_history_contact(target)))
        if self._client:
            menu.addAction(
                self._menu_icon("upload.svg"), tr("chat_send_file"),
                lambda checked=False: defer(
                    lambda: self._pick_and_send_file(target, "http")))
        if real:
            known = bool(self._client and real in self._client.contacts)
            if not known:
                menu.addAction(
                    self._menu_icon("add-user.png"), tr("ctx_add_to_roster"),
                    lambda checked=False: defer(
                        lambda: self._on_add_contact(jid=real)))
            self._build_invite_menu(menu, real)
            menu.addAction(
                self._menu_icon("add-user.png"), tr("ctx_send_contact"),
                lambda checked=False: defer(
                    lambda: self._on_send_contact(real)))
        menu.addSeparator()
        menu.addAction(self._menu_icon("ok.png"), tr("ctx_mark_read"),
                       lambda: self._mark_chat_read(target, whole=True))
        menu.addAction(self._menu_icon("clear.png"),
                       tr("ctx_clear_history"),
                       lambda: self._on_clear_history(target))
        menu.addAction(self._menu_icon("process-stop.png"),
                       tr("ctx_remove_pm_row"),
                       lambda: self._remove_pm_row(target))
        return menu

    def _group_jids(self, group: str) -> list[str]:
        """Unique JIDs of the roster rows currently shown in *group*."""
        seen: list[str] = []
        for user in self._roster._users:
            if user.group == group and user.jid not in seen:
                seen.append(user.jid)
        return seen

    def _on_group_context(self, group: str, pos) -> None:
        """Context menu of a roster group header."""
        if not group:
            return
        menu = QtWidgets.QMenu(self)
        menu.addAction(self._menu_icon("ok.png"), tr("menu_mark_all_read"),
                       lambda: self._mark_group_read(group))
        # Only a real contact group can be renamed: the virtual groups
        # (conferences, private messages) and the «Без группы» pseudo-group
        # are not server groups.
        if (group not in _virtual_roster_groups()
                and group != tr("roster_group_ungrouped")):
            menu.addAction(self._menu_icon("edit.png"),
                           tr("ctx_rename_group"),
                           lambda: self._rename_group(group))
        # A priority set on a group is written to every member contact; the
        # private-messages group (computed rows keyed by room/nick) is skipped.
        if group != tr("roster_group_personal_messages"):
            self._build_priority_menu(menu, group=group)
        menu.exec(pos)

    def _rename_group(self, old: str) -> None:
        """Rename the server roster group *old* (all of its members)."""
        if not old or not self._client:
            return
        new, ok = QtWidgets.QInputDialog.getText(
            self, tr("ctx_rename_group"), tr("ctx_rename_group_prompt"),
            text=old)
        new = new.strip()
        if not ok or not new or new == old:
            return
        changed = False
        for user in self._roster._users:
            if user.group == old:
                user.group = new
                changed = True
        if changed:
            groups_by_jid: dict[str, list[str]] = {}
            for user in self._roster._users:
                groups_by_jid.setdefault(user.jid, []).append(user.group)
            for jid, groups in groups_by_jid.items():
                if new in groups:
                    self._remember_contact(jid, groups=groups)
            self._roster.add_group(new)
            self._roster.remove_group(old)
            self._roster.sort_and_update()
        self._client.rename_group(old, new)

    def _mark_group_read(self, group: str) -> None:
        """Mark every unread conversation shown in *group* read."""
        for jid in self._group_jids(group):
            entry = self._unread_chats.get(jid)
            if entry and entry.get("unread"):
                self._mark_chat_read(jid, whole=True)

    def _build_subscription_menu(self, parent_menu, jid: str) -> None:
        """Add a subscription submenu reflecting the current subscription."""
        client = self._client
        if client is None:
            return
        sub = client.subscription(jid)
        ask = ""
        try:
            item = client.xmpp.client_roster.get(jid) or {}
            ask = str(item.get("ask") or "")
        except Exception:  # noqa: BLE001 - presentation only
            ask = ""
        submenu = parent_menu.addMenu(self._menu_icon("reload.png"),
                                      tr("ctx_subscription"))
        showed = False
        if ask == "subscribe":
            submenu.addAction(self._menu_icon("arrow-down.svg"),
                              tr("ctx_subscription_send"),
                              lambda: client.send_subscription(jid))
            showed = True
        if sub in ("none", "from", "") and ask != "subscribe":
            submenu.addAction(self._menu_icon("arrow-up.svg"),
                              tr("ctx_subscription_request"),
                              lambda: client.request_subscription(jid))
            showed = True
        if sub in ("to", "both"):
            submenu.addAction(self._menu_icon("remove.svg"),
                              tr("ctx_subscription_remove"),
                              lambda: client.remove_subscription(jid))
            showed = True
        submenu.setEnabled(showed)

    def _pick_and_send_file(self, jid: str, method: str):
        paths, _filter = QtWidgets.QFileDialog.getOpenFileNames(self)
        paths = [p for p in (paths or []) if p]
        if paths:
            self._on_chat_files_upload(jid, paths, method, self)

    def _rename_contact(self, jid: str):
        current = self._roster_name(jid) or jid.split("@")[0]
        name, ok = QtWidgets.QInputDialog.getText(
            self, tr("ctx_rename"), tr("ctx_rename_prompt"), text=current)
        if not ok:
            return
        name = name.strip()
        self._client.update_contact(jid, name=name)
        self._roster.update_user(jid, name=name)
        self._remember_contact(jid, name=name)

    def _set_contact_groups(self, jid: str, groups: list[str]):
        if self._client:
            self._client.update_contact(jid, groups=groups)
        self._remember_contact(jid, groups=groups)

    def _on_contact_dropped_on_group(self, jid: str, group: str) -> None:
        """A contact was dragged onto *group*: move it there."""
        if not jid or not group:
            return
        if group in _virtual_roster_groups():
            # Conferences and private-message rows are computed by the app,
            # never a real server group.
            return
        if group == tr("roster_group_ungrouped"):
            self._set_contact_groups(jid, [])
        else:
            self._set_contact_groups(jid, [group])

    def _create_contact_group(self, jid: str):
        name, ok = QtWidgets.QInputDialog.getText(
            self, tr("ctx_create_group"), tr("ctx_group_name"))
        if ok and name.strip():
            self._set_contact_groups(jid, [name.strip()])

    def _on_clear_history(self, jid: str):
        answer = QtWidgets.QMessageBox.question(
            self, tr("ctx_clear_history"),
            tr("ctx_clear_history_confirm", jid=jid))
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        from stanza_im.core import chat_render_cache, history
        history.clear(jid)
        chat_render_cache.invalidate(
            str(getattr(self._client, "jid_str", "") or ""), jid)
        chat = self._chat_window.get_chat(jid)
        if chat:
            chat.history_cleared()

    # ── Blocking / reporting (XEP-0191 / XEP-0377) ────────────────

    def _on_blocklist_updated(self, jids) -> None:
        self._blocked_jids = {str(jid) for jid in jids}
        known = {user.jid for user in self._roster._users}
        for jid in known | self._blocked_jids:
            self._roster.set_blocked(jid, jid in self._blocked_jids)

    def _on_toggle_block(self, jid: str) -> None:
        if not self._client:
            return
        bare = jid.split("/", 1)[0]
        if bare in self._blocked_jids:
            self._start_task(self._client.unblock_contact(bare))
        else:
            self._start_task(self._client.block_contact(bare))

    def _on_report_contact(self, jid: str) -> None:
        if not self._client:
            return
        from stanza_im.ui.report_dialog import ReportDialog
        bare = jid.split("/", 1)[0]
        dialog = ReportDialog(bare, self)

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            self._start_task(self._client.report_contact(
                bare, dialog.reason(), dialog.text()))
        show_modeless(dialog, finished)

    # ── History manager ───────────────────────────────────────────

    def _remember_contact(self, jid: str, name: str = "",
                          groups: list[str] | None = None,
                          is_conference: bool | None = None):
        """Persist JID → name/groups/conference so removed contacts and
        inactive rooms keep their names in the history manager."""
        if not jid:
            return
        from stanza_im.core import known_contacts
        entry = known_contacts.get(jid)
        if is_conference is None:
            is_conference = entry.get("is_conference", False)
        known_contacts.update(
            jid,
            name=name or entry.get("name", ""),
            groups=list(groups) if groups is not None else None,
            is_conference=is_conference)
        if is_conference:
            self._known_conferences.add(jid)

    def _history_catalog(self) -> list[dict]:
        """Build the contact catalog for the history manager.

        Merges the live roster (names/groups take precedence), the persisted
        known-contacts registry (removed contacts / inactive rooms) and the
        history files themselves (unrecognised JIDs).  Each entry carries
        ``{"jid", "name", "groups": [...], "is_conference": bool}``.
        """
        from stanza_im.core import history, known_contacts
        entries: dict[str, dict] = {}
        for user in self._roster._users:
            entry = entries.setdefault(user.jid, {
                "jid": user.jid,
                "name": user.name or user.jid,
                "groups": [],
                "is_conference": user.jid in self._conference_roster,
            })
            if user.name:
                entry["name"] = user.name or entry["name"]
            if user.group not in entry["groups"]:
                entry["groups"].append(user.group)
        for jid, data in known_contacts.all().items():
            entry = entries.setdefault(jid, {
                "jid": jid,
                "name": data.get("name") or jid.split("@", 1)[0],
                "groups": [],
                "is_conference": bool(data.get("is_conference")),
            })
            if jid in self._conference_roster:
                entry["is_conference"] = True
            if not entry["groups"]:
                entry["groups"] = list(data.get("groups", []))
            if entry["is_conference"] and tr("roster_group_conferences") \
                    not in entry["groups"]:
                entry["groups"].insert(0, tr("roster_group_conferences"))
        for jid in history.list_history_jids():
            contacts = {u.jid for u in self._roster._users}
            if jid not in entries and jid not in contacts:
                entries[jid] = {
                    "jid": jid,
                    "name": jid.split("@", 1)[0],
                    "groups": [],
                    "is_conference": False,
                }
        for entry in entries.values():
            if not entry["groups"]:
                entry["groups"] = [tr("category_personal")]
        return list(entries.values())

    def _on_history_manager(self):
        self._open_history_manager("")

    def _on_history_contact(self, jid: str):
        self._open_history_manager(jid)

    def _open_history_manager(self, jid: str):
        from stanza_im.ui.history_manager import HistoryManagerDialog
        if self._history_manager is None:
            self._history_manager = HistoryManagerDialog(
                self._history_catalog, parent=self,
                server_search=self._history_server_search,
                server_supported=self._history_server_supported,
                server_media=self._history_server_media_page,
                server_media_supported=self._history_server_media_supported,
                server_gap_sync=self._history_server_gap_sync,
                chat_jump_available=self._history_chat_jump_available,
                media_service=self._media_service)
            self._history_manager.media_open_requested.connect(
                self._on_history_media_open)
            self._history_manager.chat_jump_requested.connect(
                self._on_history_media_chat_jump)
        self._history_manager.open_for(jid)
        self._history_manager.show()
        self._history_manager.raise_()
        self._history_manager.activateWindow()

    def _history_server_archive_jid(self, jid: str) -> tuple[str, bool, bool]:
        """The archive target, MUC flag and whether that room is joined."""
        is_muc = (jid in self._conference_roster
                  or jid in self._muc_self_nicks
                  or self._is_conference_jid(jid))
        if not is_muc:
            return jid, False, False
        room = jid.split("/", 1)[0]
        return room, True, room in self._muc_self_nicks

    def _history_server_supported(self, jid: str) -> bool:
        if self._client is None or not jid:
            return False
        archive, is_muc, joined = self._history_server_archive_jid(jid)
        if is_muc and not joined:
            return False
        return bool(self._client.supports_mam_fulltext(
            archive, is_muc=is_muc))

    def _history_server_media_supported(self, jid: str) -> bool:
        if self._client is None or not jid:
            return False
        archive, is_muc, joined = self._history_server_archive_jid(jid)
        if is_muc and not joined:
            return False
        return bool(self._client.supports_mam_archive(
            archive, is_muc=is_muc))

    async def _history_server_gap_sync(self, jid: str, high_ts: str,
                                       high_id: str = ""):
        if self._client is None or not jid or not high_ts:
            return None
        archive, is_muc, joined = self._history_server_archive_jid(jid)
        if is_muc and not joined:
            return None
        return await self._client.fetch_history_mam_after_bounds(
            archive, start_ts=high_ts, after_id=high_id, limit=100,
            is_muc=is_muc, max_pages=20)

    async def _history_server_media_page(self, jid: str, before: str = ""):
        if self._client is None:
            return None
        archive, is_muc, joined = self._history_server_archive_jid(jid)
        if is_muc and not joined:
            return None
        result = await self._client.fetch_mam_media_page(
            archive, before=before, limit=100, is_muc=is_muc)
        if result is None:
            return None
        rows, complete, cursor = result
        if rows:
            from stanza_im.core import history
            try:
                await history.store_many_async(jid, rows)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Could not store media rows for %s: %s", jid, exc)
        return rows, complete, cursor

    def _history_chat_jump_available(self, jid: str) -> bool:
        if not jid:
            return False
        if "/" in jid:
            return jid.split("/", 1)[0] in self._muc_self_nicks
        if self._is_conference_jid(jid):
            return jid in self._muc_self_nicks
        return True

    def _on_history_media_chat_jump(self, jid: str, ref: str,
                                    timestamp: str = "") -> None:
        if not jid or not self._history_chat_jump_available(jid):
            return
        if self._chat_window.has_chat(jid):
            # Focus the existing tab without re-running the read-anchor load;
            # that used to reset the position before the jump.
            if jid in self._muc_self_nicks:
                self._chat_window.open_groupchat(
                    jid, self._muc_self_nicks[jid],
                    self._muc_display_name(jid))
            else:
                self._chat_window.open_chat(
                    jid, self._roster_name(jid) or jid.split("@")[0])
        else:
            self._on_contact_open(jid)
        self._raise_chat_area()
        chat = self._chat_window.get_chat(jid)
        if chat is not None:
            chat.jump_to_message(ref, timestamp)

    def _on_history_media_open(self, url: str, kind: str) -> None:
        if not url:
            return
        # Open immediately: prefetching a whole video/audio file made a click
        # look dead until the download finished.  MediaViewer itself resolves
        # the cache/original and reports a dead URL through ``load_failed``.
        viewer = self._on_media_view_requested(url, kind or "image")
        manager = self._history_manager
        if viewer is not None and manager is not None:
            viewer.load_failed.connect(
                lambda _url, m=manager, u=url: m.media_error(u))

    async def _history_server_search(self, jid: str, query: str,
                                     after: str = ""):
        if self._client is None:
            return None
        is_muc = (jid in self._conference_roster
                  or jid in self._muc_self_nicks
                  or self._is_conference_jid(jid))
        result = await self._client.search_mam_fulltext(
            jid, query, is_muc=is_muc, after=after, limit=100)
        if result is None:
            return None
        rows, complete, cursor = result
        if rows:
            from stanza_im.core import history
            for row in rows:
                row["archived"] = True
            try:
                await history.store_many_async(jid, rows)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Could not store server search rows for %s: %s",
                             jid, exc)
        return rows, complete, cursor

    def _on_server_history(self, jid: str, since: str = ""):
        """Load the whole server-side conversation into the chat window."""
        if not self._client:
            return
        chat = self._chat_window.get_chat(jid)
        features = self._muc_room_features.get(jid)
        no_archive = (jid in self._mam_unsupported
                      or (jid in self._muc_self_nicks
                          and features is not None
                          and "urn:xmpp:mam:2" not in features))
        if no_archive:
            self._mam_unsupported.add(jid)
            if chat:
                chat.set_server_archive_available(False)
                chat.mark_server_exhausted()
                chat.set_history_status(tr("history_server_unavailable"))
            return
        logger.info("Requesting MAM history for %s before %s", jid, since or "now")
        if chat:
            chat.set_server_archive_available(True)
            chat.set_history_status(tr("history_server_fetching"))
        self._start_task(self._fetch_server_history(jid, since or None))

    async def _fetch_server_history(self, jid: str, since):
        client = self._client
        if not client:
            return
        try:
            window = int(self._config.chat.history_limit)
        except (TypeError, ValueError):
            window = _HISTORY_PAGE
        # One network page per request; scrolling loads the next page.
        page = max(10, min(window, _HISTORY_PAGE))
        try:
            from stanza_im.core import history as history_store
            before_id = (await history_store.archive_id_for_timestamp_async(
                jid, since) if since else "")
            stored = await client.fetch_history_mam(
                jid, since, page, before_id=before_id)
        except Exception:
            stored = None
        chat = self._chat_window.get_chat(jid)
        if stored is None:
            logger.info("MAM request for %s skipped: another request is active",
                        jid)
            return
        if chat:
            logger.info("MAM history for %s stored %d messages", jid, stored or 0)
            chat.set_history_status(
                tr("history_server_loaded", n=stored or 0)
                if stored else tr("history_server_empty"))
            chat.server_fetch_done(stored or 0)
            # The fetched page may be newer than the window loaded at open (a
            # join-time replay was stored first, so the page counts as
            # duplicates): let the visible conversation merge the new tail.
            # A hidden tab records the need and merges on its next focus.
            schedule = getattr(chat, "schedule_tail_refresh", None)
            if callable(schedule):
                schedule(200)

    def _on_mam_parse_error(self, jid: str, results: int,
                            parsed: int, skipped: int):
        chat = self._chat_window.get_chat(jid)
        if chat:
            chat.set_history_status(tr("history_server_parse_error"))

    def _on_mam_unavailable(self, jid: str):
        self._mam_unsupported.add(jid)
        chat = self._chat_window.get_chat(jid)
        if not chat:
            return
        chat.set_server_archive_available(False)
        from stanza_im.include.utils import format_time
        chat.mark_server_exhausted()
        chat.set_history_status(tr("history_server_unavailable"))

    def _on_remove_contact(self, jid: str):
        if self._client:
            self._client.remove_contact(jid)
            self._roster.remove_user(jid)

    # ── Read state (unread + mention counters, read anchor) ──────────────

    @property
    def _unread_counts(self) -> dict[str, int]:
        """``{chat-key: unread}`` for conversations with unread messages."""
        return {key: entry["unread"] for key, entry in self._unread_chats.items()
                if entry["unread"]}

    @property
    def _unread_mentions(self) -> dict[str, int]:
        """``{chat-key: mentions}`` — unread messages naming our nickname."""
        return {key: entry["mentions"] for key, entry in self._unread_chats.items()
                if entry["mentions"]}

    @property
    def _unread_displayed(self) -> dict[str, str]:
        """``{chat-key: read-sid}`` — the last XEP-0490 point we published."""
        return {key: entry["read_sid"] for key, entry in self._unread_chats.items()
                if entry["read_sid"]}

    def _read_state(self, jid: str) -> dict:
        """Return a copy of the stored read state for *jid* (may be empty)."""
        entry = self._unread_chats.get(jid)
        return dict(entry) if entry is not None else unread_state.blank()

    def _store_read_state(self, jid: str, entry: dict) -> None:
        """Keep (or drop) the read-state record of *jid* and refresh totals."""
        record = unread_state.blank()
        for field, value in entry.items():
            if field in record:
                record[field] = value
        if any(record.values()):
            self._unread_chats[jid] = record
        else:
            self._unread_chats.pop(jid, None)
        # An anchor-only record (read state kept, nothing unread) must not
        # keep the conversation in the "has unread" set used for tray
        # cycling and tab suspension.  The shared recount also stops the tray
        # blink when this was the last unread conversation.
        self._recount_unread()

    def _restore_anchor_for(self, jid: str) -> dict:
        """The stored read anchor of *jid* when it has unread messages.

        The anchor is the message the user stopped reading at, and it is handed
        to the fresh view (`ChatWidget.set_restore_anchor`) so the unread
        conversation is shown from there instead of from its very end — with
        the unread divider right below and the "N unseen" button ready to jump.
        It stays valid while the counters stand: opening the chat no longer
        clears them (only reaching the newest message does,
        `_on_chat_reached_bottom`), so a chat that was opened and left
        unfinished resumes at the very same place.  A read conversation returns
        ``{}`` and keeps its normal opening behaviour; there is no age limit on
        the resume.
        """
        entry = self._read_state(jid)
        if entry["unread"] <= 0:
            return {}
        seen = {"ref": entry.get("seen_ref", ""),
                "ts": entry.get("seen_ts", ""),
                "sid": entry.get("seen_sid", "")}
        read = {"ref": entry.get("read_ref", ""),
                "ts": entry.get("read_ts", ""),
                "sid": entry.get("read_sid", "")}
        seen_ok = any(seen.values())
        read_ok = any(read.values())
        if seen_ok and read_ok:
            # The read anchor can be newer than the partial-progress point
            # when another device's displayed state was applied (or a stale
            # seen point survived).  Never resume before a point we already
            # advertised as read: unread messages before it are contradictory
            # and made walkbook show 64 while the other clients showed 33.
            if str(seen.get("ts") or "") >= str(read.get("ts") or ""):
                return seen
            return read
        if seen_ok:
            return seen
        if read_ok:
            return read
        # Unread but never read to the end: there is no read point.  A truthy
        # empty anchor makes set_history place the separator before the first
        # loaded row instead of treating the conversation as "no unread".
        return {"ref": "", "ts": "", "sid": ""}

    def _load_unread_for(self, jid: str) -> None:
        """(Re)load the persisted read state of the account *jid*.

        Called at startup and on every login so a profile switch never shows
        the previous account's counters.
        """
        self._unread_chats = unread_state.load_chats(jid)
        self._mds_remote.clear()
        self._load_known_conferences()
        self._load_notification_priorities()
        self._load_transports()
        self._load_servers()
        self._recount_unread()

    def _load_transports(self) -> None:
        """Seed the classified-transport set from the persisted cache.

        Done **before** the roster arrives so a gateway never flashes in the
        Contacts roster (and stays correctly placed on a slow/offline login).
        """
        from stanza_im.core import transports
        try:
            self._transport_jids = transports.load()
        except Exception:  # noqa: BLE001 - best effort
            self._transport_jids = set()

    def _load_servers(self) -> None:
        """Seed explicitly added server JIDs before the roster is rendered."""
        from stanza_im.core import servers
        try:
            self._server_jids = servers.load()
        except Exception:  # noqa: BLE001 - best effort
            self._server_jids = set()

    def _save_servers(self) -> None:
        """Persist the explicitly added server JIDs for the next login."""
        from stanza_im.core import servers
        try:
            servers.save(self._server_jids)
        except Exception:  # noqa: BLE001 - best effort
            pass

    def _load_notification_priorities(self) -> None:
        """Load the persisted per-contact notification priorities."""
        from stanza_im.core import notification_priorities
        try:
            self._notification_priorities = notification_priorities.all()
        except Exception:  # noqa: BLE001 - best effort
            self._notification_priorities = {}

    def _load_known_conferences(self) -> None:
        """Seed the conference set from the persisted known-contacts registry.

        A room with restored unread messages must be recognised as a conference
        before it is (re)joined — otherwise the Digest plugin counts its unread
        as a contact's.
        """
        from stanza_im.core import known_contacts
        try:
            self._known_conferences = {
                jid for jid, data in known_contacts.all().items()
                if data.get("is_conference")}
        except Exception:  # noqa: BLE001 - the registry is best-effort
            self._known_conferences = set()

    def _clear_inactive_conference_unread(self, room: str = "",
                                          *, clear_autojoin: bool = False,
                                          force: bool = False) -> list[str]:
        """Drop unread counts of conferences that are not running.

        A bookmarked room that is not joined has no visible unread badge (the
        Bookmarks list deliberately shows none), so keeping its restored
        counter only makes the tray blink with nothing the user can act on.
        The read/seen anchor is preserved: the next join starts from the last
        read point instead of resurrecting the old block.

        Auto-join bookmarks are kept until their join actually fails
        (*clear_autojoin*) or the caller explicitly names the room (a leave /
        failed join).  *force* bypasses the active-room guard for such a
        just-failed room.
        """
        if not room and not self._bookmarks_loaded:
            return []
        active = (set(self._muc_self_nicks) | set(self._muc_joined)
                  | set(self._conference_roster))
        keys = [room] if room else list(self._unread_chats)
        changed: list[str] = []
        for key in keys:
            entry = self._unread_chats.get(key)
            if entry is None or not any(int(entry.get(field) or 0)
                                        for field in ("unread", "mentions",
                                                      "important")):
                continue
            if not key or "/" in key:
                continue
            if not self._is_conference_jid(key):
                continue
            bookmark = self._bookmarks.get(key) or {}
            if (bookmark.get("autojoin") and not clear_autojoin
                    and not room):
                continue
            if key in active and not force:
                continue
            entry["unread"] = 0
            entry["mentions"] = 0
            entry["important"] = 0
            changed.append(key)
        if not changed:
            return []
        self._recount_unread()
        for key in changed:
            self._refresh_unread_badge(key)
        self._schedule_unread_save()
        logger.info("UNREAD[inactive] cleared=%s", ", ".join(changed))
        return changed

    def _recount_unread(self) -> None:
        """Recompute the aggregate counters from the stored records.

        This is the single place where ``_unread_total`` is derived from the
        per-chat records, so it also owns the tray-blink state.  Every path
        that clears or shrinks an unread block (history reconciliation,
        visible-message reconciliation, MDS, read actions) goes through here;
        a stale total must never leave the blink timer running.
        """
        started = time.monotonic()
        self._unread_jids = {key for key, entry in self._unread_chats.items()
                             if entry["unread"]}
        self._unread_total = sum(entry["unread"] for entry in
                                 self._unread_chats.values())
        tray_started = time.monotonic()
        self._sync_tray_blink()
        tray_ms = (time.monotonic() - tray_started) * 1000
        emit_started = time.monotonic()
        self.unread_changed.emit()
        emit_ms = (time.monotonic() - emit_started) * 1000
        tooltip_started = time.monotonic()
        MainWindow._update_tray_tooltip(self)
        tooltip_ms = (time.monotonic() - tooltip_started) * 1000
        logger.debug(
            "RECOUNT[unread] total=%d tray_ms=%.1f emit_ms=%.1f "
            "tooltip_ms=%.1f total_ms=%.1f",
            self._unread_total, tray_ms, emit_ms, tooltip_ms,
            (time.monotonic() - started) * 1000)

    def _refresh_unread_badge(self, jid: str) -> None:
        """Repaint the roster badge of *jid* from its stored counters."""
        entry = self._unread_chats.get(jid)
        self._roster.update_user(jid,
                                 unread_count=entry["unread"] if entry else 0,
                                 unread_mentions=entry["mentions"] if entry
                                 else 0)

    def _push_unread_to_chat(self, jid: str) -> None:
        """Mirror the conversation's unread counter on its jump-to-bottom button.

        The number is the same one the roster badge shows, so it ticks down as
        messages are seen; the first-click target is kept separately by the tab.
        """
        chat_window = getattr(self, "_chat_window", None)
        chat = chat_window.get_chat(jid) if chat_window is not None else None
        entry = self._unread_chats.get(jid)
        count = int(entry["unread"]) if entry else 0
        mentions = int(entry["mentions"]) if entry else 0
        changed = False
        if chat_window is not None:
            # Psi-style tab/title indicator (red for 1:1, mentions for MUC).
            changed = chat_window.set_unread(jid, count, mentions)
        if chat is None:
            if changed:
                logger.debug("UNREAD[push] jid=%s count=%d mentions=%d",
                             jid, count, mentions)
            return
        try:
            changed = chat.set_unread_count(count) or changed
            changed = chat.set_mention_count(mentions) or changed
        except (AttributeError, RuntimeError):
            pass
        if changed:
            logger.debug("UNREAD[push] jid=%s count=%d mentions=%d",
                         jid, count, mentions)

    def _bump_unread(self, jid: str, mention: bool = False,
                     important: bool = False, ts: str = "",
                     ref: str = ""):
        """Count an incoming message for *jid* (roster badge + tray blink).

        Chronological order is authoritative: a message whose timestamp is not
        newer than the read/seen point belongs to history (a delayed/replayed
        item) and must not create an unread tail entry.
        """
        state = self._read_state(jid)
        boundary = max(str(state.get("read_ts") or ""),
                       str(state.get("seen_ts") or ""))
        if ts and boundary and str(ts) <= boundary:
            logger.debug("UNREAD[late] jid=%s ts=%r boundary=%r ignored",
                         jid, ts, boundary)
            return
        entry = self._unread_chats.get(jid)
        if entry is None:
            entry = unread_state.blank()
            self._unread_chats[jid] = entry
        entry["unread"] += 1
        if mention:
            entry["mentions"] += 1
        if important:
            entry["important"] = int(entry.get("important", 0) or 0) + 1
        self._unread_jids.add(jid)
        self._unread_total += 1
        self._schedule_unread_save()
        self._refresh_unread_badge(jid)
        self._push_unread_to_chat(jid)
        self.unread_changed.emit()
        self._sync_tray_blink()
        # The fast path does not run ``_recount_unread``; without this the
        # tray tooltip stays at the last full recount (OSD/badge moved on).
        MainWindow._update_tray_tooltip(self)

    def _arm_unread_separator(self, jid: str, chat) -> None:
        """Tell an open but unfocused chat that its next message is unread.

        The separator is armed *before* ``add_message``, so the incoming entry
        renders with it; arming afterwards would be lost by the render pass.
        """
        if chat is not None:
            chat.note_unread_arrival()

    def _reset_unread(self, jid: str, anchor: dict | None = None):
        """Mark *jid* read: drop its counters and remember the read anchor.

        *anchor* is the ``{"ref", "ts", "sid"}`` triple of the newest message
        the user has seen; without it the open tab is asked for its own.
        """
        if not jid:
            return
        if anchor is None:
            chat = (self._chat_window.get_chat(jid)
                    if self._chat_window is not None else None)
            anchor = chat.read_anchor() if chat is not None else None
        entry = self._unread_chats.get(jid) or unread_state.blank()
        if anchor:
            target = {
                "read_ref": str(anchor.get("ref") or ""),
                "read_ts": str(anchor.get("ts") or ""),
                "read_sid": (str(anchor.get("sid") or "")
                             if anchor.get("sid")
                             else str(entry.get("read_sid") or "")),
                "seen_ref": str(anchor.get("ref") or ""),
                "seen_ts": str(anchor.get("ts") or ""),
                "seen_sid": (str(anchor.get("sid") or "")
                             if anchor.get("sid")
                             else str(entry.get("seen_sid") or "")),
            }
        else:
            target = {
                "read_ref": str(entry.get("read_ref") or ""),
                "read_ts": str(entry.get("read_ts") or ""),
                "read_sid": str(entry.get("read_sid") or ""),
                "seen_ref": str(entry.get("seen_ref") or ""),
                "seen_ts": str(entry.get("seen_ts") or ""),
                "seen_sid": str(entry.get("seen_sid") or ""),
            }
        counters_zero = not any(int(entry.get(field) or 0) for field in
                                ("unread", "mentions", "important"))
        if counters_zero and all(
                str(entry.get(field) or "") == value
                for field, value in target.items()):
            # Reaching the same bottom again and again (a held wheel) must
            # not re-run the digest, tray, badge and unread-state writes.
            return
        entry["unread"] = 0
        entry["mentions"] = 0
        entry["important"] = 0
        entry.update(target)
        started = time.monotonic()
        self._store_read_state(jid, entry)
        store_ms = (time.monotonic() - started) * 1000
        badge_started = time.monotonic()
        self._refresh_unread_badge(jid)
        badge_ms = (time.monotonic() - badge_started) * 1000
        self._schedule_unread_save()
        push_started = time.monotonic()
        self._push_unread_to_chat(jid)
        push_ms = (time.monotonic() - push_started) * 1000
        chat = (self._chat_window.get_chat(jid)
                if self._chat_window is not None else None)
        mentions_started = time.monotonic()
        if chat is not None:
            chat.mark_mentions_read()
        mentions_ms = (time.monotonic() - mentions_started) * 1000
        logger.debug(
            "READ[reset] jid=%s store_ms=%.1f badge_ms=%.1f push_ms=%.1f "
            "mentions_ms=%.1f total_ms=%.1f",
            jid, store_ms, badge_ms, push_ms, mentions_ms,
            (time.monotonic() - started) * 1000)

    def _note_unread_mention(self, jid: str, ref_id: str) -> None:
        """Hand an unread mention to the tab so its ``@`` button can jump."""
        chat = (self._chat_window.get_chat(jid)
                if self._chat_window is not None else None)
        if chat is not None:
            chat.note_unread_mention(ref_id)

    def _schedule_unread_save(self) -> None:
        """Coalesce unread-counter writes to disk."""
        timer = getattr(self, "_unread_save_timer", None)
        if timer is not None:
            timer.start()

    def _flush_unread(self) -> None:
        if self._client is not None:
            local = getattr(self._client, "_mds_local", {}) or {}
            for jid, entry in self._unread_chats.items():
                sid = local.get(jid, "")
                if sid:
                    entry["read_sid"] = sid
        unread_state.save_chats(self._unread_chats, account=self._config.jid or "")

    def _is_conference_jid(self, jid: str) -> bool:
        """True for a room conversation key (never a MUC private message).

        Rooms are recognised from the live/known/bookmarked registries, the
        configured conference services, or a conference-like domain.  The
        last two matter for an old unjoined room (``bimroom@conference.…``)
        that is neither a contact nor a bookmark but still has an MDS item.
        """
        if not jid or "/" in jid:
            return False
        known = set(self.__dict__.get("_conference_roster") or ())
        known |= set(self.__dict__.get("_muc_self_nicks") or {})
        known |= set(self.__dict__.get("_muc_joined") or ())
        known |= set(self.__dict__.get("_known_conferences") or ())
        known |= set(self.__dict__.get("_bookmarks") or ())
        if jid in known:
            return True
        if "@" not in jid:
            return False
        domain = jid.rsplit("@", 1)[-1].lower()
        config = self.__dict__.get("_config")
        connection = getattr(config, "connection", None)
        servers = {str(server).lower() for server in
                   (getattr(connection, "conference_servers", None) or [])}
        if domain in servers:
            return True
        return domain.startswith(("conference.", "muc.", "rooms."))

    def _conference_chat_keys(self) -> set[str]:
        """Conversation keys that represent conferences (not PMs)."""
        keys = set(self.__dict__.get("_conference_roster") or ())
        keys |= set(self.__dict__.get("_muc_self_nicks") or {})
        keys |= set(self.__dict__.get("_known_conferences") or ())
        keys |= set(self.__dict__.get("_bookmarks") or ())
        chats = self.__dict__.get("_unread_chats") or {}
        if not chats:
            return keys
        # Build the classification inputs once.  Calling _is_conference_jid
        # per chat rebuilt these sets for every key and made a read-state
        # recount quadratic on an account with many unread conversations.
        known = set(self.__dict__.get("_conference_roster") or ())
        known |= set(self.__dict__.get("_muc_self_nicks") or {})
        known |= set(self.__dict__.get("_muc_joined") or ())
        known |= set(self.__dict__.get("_known_conferences") or ())
        known |= set(self.__dict__.get("_bookmarks") or ())
        config = self.__dict__.get("_config")
        connection = getattr(config, "connection", None)
        servers = {str(server).lower() for server in
                   (getattr(connection, "conference_servers", None) or ())}
        for key in chats:
            if not key or "/" in key:
                continue
            if key in known:
                keys.add(key)
                continue
            if "@" not in key:
                continue
            domain = key.rsplit("@", 1)[-1].lower()
            if domain in servers or domain.startswith(
                    ("conference.", "muc.", "rooms.")):
                keys.add(key)
        return keys

    def _roster_jid_set(self) -> set[str]:
        roster = self.__dict__.get("_roster")
        return {user.jid for user in
                (getattr(roster, "_users", None) or ())}

    def _unread_stats(self) -> tuple[int, int, int, int, int]:
        """``(messages, contacts, mentions, conferences, events)``.

        The same summary the Digest plugin and the tray tooltip show: a
        conference counts only by its unread ``mentions`` and an invisible
        non-conference key (no roster row) is skipped, while the stored
        counters are kept.
        """
        chats = self.__dict__.get("_unread_chats") or {}
        conferences = MainWindow._conference_chat_keys(self)
        roster = self.__dict__.get("_roster")
        roster_jids = {user.jid for user in
                       (getattr(roster, "_users", None) or [])}
        messages = contacts = mentions = confs = 0
        for key, entry in chats.items():
            if key in conferences:
                count = int(entry.get("mentions", 0) or 0)
                if count > 0:
                    mentions += count
                    confs += 1
            else:
                if roster_jids and key not in roster_jids:
                    continue
                count = int(entry.get("unread", 0) or 0)
                if count > 0:
                    messages += count
                    contacts += 1
        events = int(self.__dict__.get("_event_unread", 0) or 0)
        return messages, contacts, mentions, confs, events

    def _update_tray_tooltip(self) -> None:
        """Show the account and the unread summary in the tray tooltip."""
        tray = self.__dict__.get("_tray")
        setter = getattr(tray, "set_tooltip", None)
        if not callable(setter):
            return
        lines = [APP_NAME]
        client = self.__dict__.get("_client")
        account = str(getattr(client, "jid_str", "") or "")
        if not account:
            # The account and its unread summary are login-only; the login
            # screen shows just the application name.
            setter(APP_NAME)
            return
        lines.append(tr("tray_tooltip_account", jid=account))
        messages, contacts, mentions, confs, events = \
            MainWindow._unread_stats(self)
        if messages:
            lines.append(tr("digest_contacts", n=messages, m=contacts))
        if mentions:
            lines.append(tr("digest_mentions", n=mentions, m=confs))
        if events:
            lines.append(tr("digest_events", n=events))
        setter("\n".join(lines))

    def _notification_unread_count(self, jid: str,
                                   conferences: set[str] | None = None,
                                   roster_jids: set[str] | None = None) -> int:
        """Unread count that is allowed to notify through the tray."""
        chats = self.__dict__.get("_unread_chats") or {}
        entry = chats.get(jid)
        if conferences is None:
            conferences = MainWindow._conference_chat_keys(self)
        is_conference = jid in conferences
        if entry is not None and not is_conference:
            if roster_jids is None:
                roster_jids = MainWindow._roster_jid_set(self)
            if roster_jids and jid not in roster_jids:
                # A key with no visible roster row (an old one-off chat or a
                # removed contact) must not keep the tray blinking forever:
                # middle-click only walks the roster and can never clear it.
                # The stored counter is kept, so a returning contact gets its
                # badge back.
                return 0
        fallback = None
        if entry is None:
            # The roster is normally mirrored from ``_unread_chats``; keep a
            # fallback for tests and for the brief window while a restored row
            # has not been reconciled yet.
            roster = self.__dict__.get("_roster")
            fallback = next((user for user in
                             (getattr(roster, "_users", None) or ())
                             if user.jid == jid), None)
            if fallback is None:
                return 0
        if is_conference:
            config = self.__dict__.get("_config")
            notifications = getattr(config, "notifications", None)
            mode = str(getattr(notifications, "tray_conference",
                               "mention") or "mention")
            if mode == "never":
                return 0
            if mode == "all":
                return int((entry or {}).get(
                    "unread", getattr(fallback, "unread_count", 0)) or 0)
            return int((entry or {}).get(
                "mentions", getattr(fallback, "unread_mentions", 0)) or 0)
        return int((entry or {}).get(
            "unread", getattr(fallback, "unread_count", 0)) or 0)

    def _notification_unread_total(self) -> int:
        chats = self.__dict__.get("_unread_chats") or {}
        if not chats:
            return 0
        conferences = MainWindow._conference_chat_keys(self)
        roster_jids = MainWindow._roster_jid_set(self)
        return sum(self._notification_unread_count(
            jid, conferences, roster_jids) for jid in chats)

    def _sync_tray_blink(self):
        """Blink the tray only while logged in and notifying messages exist."""
        # Use __dict__: a test may build MainWindow via __new__ without a Qt
        # super-class init, where getattr() raises on a missing QObject attr.
        tray = self.__dict__.get("_tray")
        if tray is None:
            # The unread state is loaded before the tray is built.
            return
        config = self.__dict__.get("_config")
        notifications = getattr(config, "notifications", None)
        if notifications is None:
            return
        enabled = bool(getattr(notifications, "tray_blink", True))
        logged_in = bool(self.__dict__.get("_tray_blink_allowed", False))
        counter = getattr(self, "_notification_unread_total", None)
        notify_total = (counter() if callable(counter)
                        else self._unread_total)
        should_blink = logged_in and notify_total > 0 and enabled
        active = bool(getattr(tray, "_blink_active", False))
        if should_blink != active:
            logger.debug("TRAY[blink] total=%d notify=%d enabled=%s "
                         "logged_in=%s active=%s",
                         self._unread_total, notify_total, enabled, logged_in,
                         should_blink)
        if should_blink:
            tray.start_blinking()
        else:
            tray.stop_blinking()

    def _focus_chat(self, jid: str, chat, *, is_new: bool = False) -> None:
        """Show *jid* the way the user left it.

        An unread conversation is resumed from its stored read anchor, so the
        view opens on the last message that was read instead of at the very
        end of the history (where a large unread block would be scrolled out
        of sight above).  Nothing is marked read here: merely opening or
        focusing a conversation says nothing about how much of it was seen, so
        the counters, the persisted read point (:meth:`_reset_unread`) and the
        XEP-0490 displayed state wait for :meth:`_on_chat_reached_bottom`.
        """
        anchor = self._restore_anchor_for(jid)
        if chat is None:
            return
        unread_state = self._unread_chats.get(jid) or {}
        needs_unread = bool(
            unread_state.get("unread") or unread_state.get("mentions")
            or _history_sync_state(self, jid))
        suspended = bool(getattr(chat, "suspended", False))
        has_window = bool(
            (getattr(chat, "_history", None) or getattr(chat, "_messages", None))
            and getattr(chat, "_initial_load_done", False))
        if suspended:
            # ChatWindow normally resumes before emitting tab_focused; keep
            # this path safe for direct callers too.
            if anchor:
                chat.set_restore_anchor(anchor)
            chat.resume()
            has_window = True
        elif anchor and not has_window:
            chat.set_restore_anchor(anchor)
            self._load_history(jid, anchor)
        elif is_new or not has_window:
            # A tab created by an incoming message (opened with focus=False)
            # never loaded its archive; do it when it is first shown.
            self._load_history(jid)
        else:
            # Only merge a tail that was actually marked dirty while this tab
            # was hidden; a plain tab switch must not query SQLite.
            taker = getattr(chat, "take_tail_refresh_on_focus", None)
            pending, force = ((False, False) if not callable(taker)
                              else taker())
            if pending:
                chat.schedule_tail_refresh(0, force=force)
        # Mirror the unread counter now (relevant for an already-loaded tab; a
        # scheduled reload re-pushes it once the window is applied).
        self._push_unread_to_chat(jid)
        # A focus/activation is one of the few points where the unread anchor
        # may move; a downward read keeps it static.
        if needs_unread:
            updater = getattr(chat, "request_anchor_update", None)
            if callable(updater):
                updater()
        refresh_scheduled = bool(has_window and needs_unread)
        if refresh_scheduled:
            # A current tab opened by an OSD may already have a rendered DOM
            # but a stale visible-ref list.  Re-read the viewport before the
            # visible-unread reconciliation below.
            QtCore.QTimer.singleShot(
                0, lambda key=jid: self._refresh_visible_state(key))
        if is_new or not has_window:
            self._schedule_mds_reconcile(jid)
        self._push_reaction_pending(jid)
        # An auto-joined room may have loaded its history in the background
        # without touching the counters.  Now that the user actually opened it,
        # reconcile the block and (only if it is empty) clear a stale counter.
        if (needs_unread and not refresh_scheduled
                and self._chat_area_available()
                and self._chat_window.current_jid() == jid):
            # Event-loop turn only; the view's viewport_settled/anchor_visible
            # signals drive the reconciliation once the DOM is actually ready.
            QtCore.QTimer.singleShot(
                0, lambda key=jid: self._apply_visible_unread(key))

    def _on_tab_focused(self, jid: str):
        self._touch_tab_activity(jid)
        QtCore.QTimer.singleShot(0, self._suspend_hidden_tabs)
        if self._opening_chat:
            # ``_on_contact_open`` (or a MUC/PM path) applies the anchor itself
            # for the tab it is opening.
            return
        self._focus_chat(jid, self._chat_window.get_chat(jid))

    def _on_anchor_settled(self, jid: str) -> None:
        """Reconcile visible unread once an automatic anchor resume ended."""
        if not jid:
            return
        # ``0`` only yields one event-loop turn; it is not a render-time guess.
        QtCore.QTimer.singleShot(
            0, lambda key=jid: self._apply_visible_unread(key))

    def _on_viewport_settled(self, jid: str) -> None:
        """The chat DOM/scroll state is settled; reconcile what is visible."""
        if not jid:
            return
        if not self._chat_area_available():
            logger.debug("UNREAD[seen] jid=%s ignored (chat not available)", jid)
            return
        try:
            current = self._chat_window.current_jid()
        except (AttributeError, RuntimeError):
            current = jid
        if current != jid:
            logger.debug("UNREAD[seen] jid=%s ignored (not current: %s)",
                         jid, current)
            return
        if self.__dict__.get("_reaction_pending"):
            self._clear_visible_reactions(jid)
        QtCore.QTimer.singleShot(
            0, lambda key=jid: self._apply_visible_unread(key))

    def _on_chat_reached_bottom(self, jid: str):
        """The active chat is scrolled to its newest message: it is read.

        This is the single point where a conversation stops being unread —
        opening it, switching to it or sending a message into it do not.  Only
        the conversation the user is actually looking at counts, so a background
        tab reaching the bottom (a render, a paging, a restore) never clears its
        counters.
        """
        if not jid or not self._chat_area_active():
            return
        if not self._chat_area_available():
            return
        if self._chat_window.current_jid() != jid:
            return
        if self.__dict__.get("_reaction_pending"):
            self._clear_visible_reactions(jid)
        if _history_sync_state(self, jid):
            logger.debug("UNREAD[bottom] jid=%s ignored (history sync)", jid)
            return
        chat = self._chat_window.get_chat(jid)
        if chat is not None:
            pending = getattr(chat, "anchor_restore_pending", None)
            if callable(pending) and pending():
                logger.debug(
                    "UNREAD[bottom] jid=%s ignored (anchor restore pending)",
                    jid)
                return
        entry = self._unread_chats.get(jid)
        has_unread = bool(entry and any(
            int(entry.get(field) or 0)
            for field in ("unread", "mentions", "important")))
        has_boundary = bool(chat is not None and (
            getattr(chat, "_unread_boundary", None)
            or getattr(chat, "_unread_marker_shown", False)))
        if not has_unread and not has_boundary:
            # Already read, but the newest message may have arrived while the
            # tab was at the bottom (e.g. a local MUC echo).  Keep the stored
            # read/displayed point current instead of leaving it stale.
            self._sync_active_read_point(jid)
            return
        started = time.monotonic()
        self._mark_chat_read(jid)
        logger.debug("BOTTOM[read] jid=%s elapsed=%.1fms", jid,
                     (time.monotonic() - started) * 1000)

    def _mark_chat_read(self, jid: str, *, whole: bool = False) -> None:
        """Mark *jid* read: clear its counters, divider and XEP-0490 state.

        Used both when the active chat reaches its newest message and by the
        explicit «Отметить прочитанным» actions, so the two never diverge.
        *whole* is set by the explicit actions: a closed chat has no
        ``read_anchor()``, and using no anchor here left the old ``read_ts`` in
        place, so the next MAM/reconcile pass counted the old archive again.
        """
        if not jid:
            return
        if self.__dict__.get("_reaction_pending"):
            self._clear_visible_reactions(jid)
        chat = (self._chat_window.get_chat(jid)
                if self._chat_window is not None else None)
        if not whole:
            entry = self._unread_chats.get(jid) or {}
            has_unread = any(int(entry.get(field) or 0)
                             for field in ("unread", "mentions", "important"))
            has_boundary = bool(chat is not None and (
                getattr(chat, "_unread_boundary", None)
                or getattr(chat, "_unread_marker_shown", False)))
            if not has_unread and not has_boundary:
                return
        anchor = None
        if chat is not None and not whole:
            anchor = chat.read_anchor()
        if not anchor or not any(anchor.values()):
            # Explicit mark-read covers every currently known row.  A current
            # UTC stamp is a safe boundary even without an open tab; the
            # newest-id path below still publishes the MDS point when known.
            anchor = {"ref": "", "ts": _current_timestamp(), "sid": ""}
        started = time.monotonic()
        self._reset_unread(jid, anchor)
        reset_elapsed = (time.monotonic() - started) * 1000
        if chat is not None:
            # The unread divider has served its purpose: it must not survive
            # into the next re-render now that the counters are gone.
            chat.mark_read()
            setter = getattr(chat, "set_read_point", None)
            if callable(setter):
                try:
                    setter(anchor)
                except Exception:  # noqa: BLE001 - optional widget hook
                    pass
        if self._client:
            sid = str(anchor.get("sid") or "")
            self._publish_mds_displayed(jid, sid)
        logger.debug("READ[mark] jid=%s reset_ms=%.1f total_ms=%.1f",
                     jid, reset_elapsed,
                     (time.monotonic() - started) * 1000)

    @staticmethod
    def _chat_anchor_newest(chat) -> dict:
        """The newest message anchor the tab can expose.

        Prefer ``read_anchor()`` (newest row, including our own MUC echo and
        1:1 outgoing copy); fall back to the conservative ``seen_anchor()``
        for lightweight test/probe widgets that only implement that method.
        """
        if chat is None:
            return {}
        for name in ("read_anchor", "seen_anchor"):
            getter = getattr(chat, name, None)
            if not callable(getter):
                continue
            try:
                anchor = getter()
            except Exception:  # noqa: BLE001 - optional widget hook
                continue
            if isinstance(anchor, dict) and any(
                    str(value or "") for value in anchor.values()):
                return dict(anchor)
        return {}

    @staticmethod
    def _apply_anchor_to_entry(entry: dict, anchor: dict,
                               *, seen_only: bool = False) -> bool:
        """Copy *anchor* into the persisted read/seen fields (monotonic)."""
        if not isinstance(entry, dict) or not isinstance(anchor, dict):
            return False
        ref = str(anchor.get("ref") or "")
        ts = str(anchor.get("ts") or "")
        sid = str(anchor.get("sid") or "")
        if not (ref or ts or sid):
            return False
        current_ts = max(str(entry.get("read_ts") or ""),
                         str(entry.get("seen_ts") or ""))
        if ts and current_ts and ts < current_ts:
            return False
        changed = False
        fields = ("seen",) if seen_only else ("read", "seen")
        for prefix in fields:
            if ref != str(entry.get(f"{prefix}_ref") or ""):
                entry[f"{prefix}_ref"] = ref
                changed = True
            if ts and ts != str(entry.get(f"{prefix}_ts") or ""):
                entry[f"{prefix}_ts"] = ts
                changed = True
            if sid and sid != str(entry.get(f"{prefix}_sid") or ""):
                entry[f"{prefix}_sid"] = sid
                changed = True
        return changed

    def _publish_mds_displayed(self, jid: str, sid: str = "") -> None:
        """Publish a displayed point immediately (best effort).

        A newer immediate publish supersedes any older queued (throttled)
        point for the same conversation, so the later timer flush cannot roll
        the server value back.
        """
        client = getattr(self, "_client", None)
        if not jid or client is None:
            return
        if self.__dict__.get("_mds_pending_jid") == jid:
            self._mds_pending_sid = ""
            self._mds_pending_jid = ""
        try:
            if sid:
                client.mds_mark_displayed(jid, str(sid))
            else:
                client.mds_mark_displayed(jid)
        except Exception:  # noqa: BLE001 - network publish is best effort
            logger.debug("MDS: could not publish %s for %s", sid, jid)

    def _sync_active_read_point(self, jid: str, *,
                                publish: bool = True) -> dict:
        """Advance read/seen to the newest row while the active chat is at bottom.

        A message sent from another device (e.g. a smartwatch through the
        phone client) must not reset unread state unless this desktop tab is
        itself active and scrolled to the real bottom.  When it is, the whole
        visible conversation is read up to the newest message and the server
        stanza-id is published through XEP-0490.
        """
        chat_window = getattr(self, "_chat_window", None)
        chat = (chat_window.get_chat(jid)
                if chat_window is not None else None)
        if chat is None:
            return {}
        if not (self._chat_area_available()
                and chat_window.current_jid() == jid):
            return {}
        at_bottom = getattr(chat, "at_bottom", None)
        if not callable(at_bottom):
            return {}
        try:
            if not at_bottom():
                return {}
        except Exception:  # noqa: BLE001 - optional widget hook
            return {}
        anchor = self._chat_anchor_newest(chat)
        if not anchor:
            return {}
        setter = getattr(chat, "set_read_point", None)
        if callable(setter):
            try:
                setter(anchor)
            except Exception:  # noqa: BLE001 - optional widget hook
                pass
        entry = self._unread_chats.get(jid)
        if entry is None:
            entry = unread_state.blank()
            self._unread_chats[jid] = entry
        changed = self._apply_anchor_to_entry(entry, anchor)
        if changed:
            self._schedule_unread_save()
        if publish and changed:
            sid = str(anchor.get("sid") or "")
            if sid:
                self._publish_mds_displayed(jid, sid)
        return anchor

    def _mark_all_chats_read(self) -> None:
        """Mark every conversation with unread messages read."""
        for jid in list(self._unread_chats):
            entry = self._unread_chats.get(jid)
            if entry and entry.get("unread"):
                self._mark_chat_read(jid, whole=True)


    def _queue_mds_displayed(self, jid: str, sid: str) -> None:
        """Publish a seen point through the throttled XEP-0490 timer."""
        if not jid or not sid:
            return
        self._mds_pending_sid = str(sid)
        self._mds_pending_jid = jid
        try:
            self._mds_throttle_timer.start(self._mds_throttle_ms)
        except Exception:
            pass

    def _publish_mds_point(self, jid: str, sid: str) -> None:
        """Publish a displayed point immediately (best effort)."""
        if not jid or not sid:
            return
        self._publish_mds_displayed(jid, sid)

    def _queue_seen_progress_mds(self, jid: str, chat, entry: dict,
                                 remaining: int) -> None:
        """Advertise progress made by the visibility reconciliation.

        Opening/focusing a chat at the bottom consumes the whole visible
        block: the newest row (not the topmost visible unread row) is the
        displayed point.  Partial reads still advertise only the topmost
        visible unread message, and a read conversation never republishes an
        older seen anchor over a newer read point.
        """
        at_bottom = getattr(chat, "at_bottom", None)
        try:
            is_bottom = bool(callable(at_bottom) and at_bottom())
        except Exception:  # noqa: BLE001 - optional widget hook
            is_bottom = False
        if is_bottom and remaining <= 0:
            anchor = MainWindow._chat_anchor_newest(chat)
            if anchor:
                MainWindow._apply_anchor_to_entry(entry, anchor)
                sid = str(anchor.get("sid") or "")
                if sid:
                    MainWindow._queue_mds_displayed(self, jid, sid)
            return
        seen = chat.seen_anchor() if callable(
            getattr(chat, "seen_anchor", None)) else {}
        seen_sid = str(seen.get("sid") or entry.get("seen_sid") or "")
        if remaining <= 0:
            # The divider deliberately stays until the user scrolls it away.
            # Choose the newer of read/seen so a stale seen point can never
            # roll the shared displayed state backwards.
            read_ts = str(entry.get("read_ts") or "")
            seen_ts = str(entry.get("seen_ts") or "")
            if read_ts and read_ts >= seen_ts:
                sid = str(entry.get("read_sid") or seen_sid or "")
            else:
                sid = seen_sid
            if sid:
                MainWindow._queue_mds_displayed(self, jid, sid)
            return
        seen_ts = str(seen.get("ts") or entry.get("seen_ts") or "")
        read_ts = str(entry.get("read_ts") or "")
        if seen_sid and seen_ts and (not read_ts or seen_ts > read_ts):
            MainWindow._queue_mds_displayed(self, jid, seen_sid)

    def _flush_mds_pending(self):
        if not self._mds_pending_sid or self._client is None:
            return
        sid = self._mds_pending_sid
        jid = self._mds_pending_jid
        self._mds_pending_sid = ""
        self._mds_pending_jid = ""
        self._publish_mds_point(jid, sid)

    def _on_chat_last_seen(self, jid: str, ref: str, ts: str, sid: str):
        """Record the newest message the view has scrolled into sight.

        The seen point advances the unread boundary (so a reopened chat opens
        at what was already looked at) and shrinks the unread badge by the
        messages that just became visible.  The XEP-0490 ``displayed`` update
        is throttled to one publish per ``chat.mds_displayed_throttle``
        seconds, carrying the newest seen stanza-id; reaching the bottom still
        publishes immediately through :meth:`_on_chat_reached_bottom`.
        """
        if not jid:
            return
        if not self._chat_area_available():
            logger.debug("UNREAD[seen] jid=%s ignored (chat not available)", jid)
            return
        try:
            current = self._chat_window.current_jid()
        except (AttributeError, RuntimeError):
            current = jid
        if current != jid:
            logger.debug("UNREAD[seen] jid=%s ignored (not current: %s)",
                         jid, current)
            return
        if self.__dict__.get("_reaction_pending"):
            self._clear_visible_reactions(jid)
        if _history_sync_state(self, jid):
            logger.debug("UNREAD[seen] jid=%s ignored (history sync)", jid)
            return
        entry = self._unread_chats.get(jid)
        if not entry:
            logger.debug("UNREAD[seen] jid=%s ref=%r ts=%r no-entry", jid, ref, ts)
            return
        prev_seen = str(entry.get("seen_ts") or "")
        prev_unread = int(entry.get("unread") or 0)
        prev_mentions = int(entry.get("mentions") or 0)
        # The seen point is monotonic: scrolling back up or re-showing an
        # already seen message must neither move it backwards nor subtract the
        # same messages again.
        advanced = bool(ts) and (not prev_seen or str(ts) > prev_seen)
        logger.debug(
            "UNREAD[seen] jid=%s ref=%r ts=%r prev_seen=%r prev_unread=%d "
            "prev_mentions=%d advanced=%s read_ts=%r",
            jid, ref, ts, prev_seen, prev_unread, prev_mentions, advanced,
            entry.get("read_ts") or "")
        chat = (self._chat_window.get_chat(jid)
                if self._chat_window is not None else None)
        at_bottom = False
        bottom_fn = getattr(chat, "at_bottom", None)
        if callable(bottom_fn):
            try:
                at_bottom = bool(bottom_fn())
            except Exception:  # noqa: BLE001 - optional widget hook
                at_bottom = False
        anchor_changed = False
        if advanced:
            import time
            entry["seen_at"] = time.time()
            if chat is not None:
                remaining = chat.mark_visible_unread(
                    move_divider=chat.take_seen_move())
                mentions = (chat.mark_visible_mentions()
                            if int(entry.get("mentions") or 0) > 0 else 0)
                if remaining == 0 and mentions == 0 and at_bottom:
                    chat.mark_read()
                    anchor = MainWindow._chat_anchor_newest(chat)
                    if anchor:
                        setter = getattr(chat, "set_read_point", None)
                        if callable(setter):
                            try:
                                setter(anchor)
                            except Exception:  # noqa: BLE001
                                pass
                        anchor_changed = MainWindow._apply_anchor_to_entry(
                            entry, anchor)
                else:
                    seen_fn = getattr(chat, "seen_anchor", None)
                    seen_anchor = seen_fn() if callable(seen_fn) else {}
                    if isinstance(seen_anchor, dict) and seen_anchor:
                        anchor_changed = MainWindow._apply_anchor_to_entry(
                            entry, seen_anchor, seen_only=True)
                logger.debug(
                    "UNREAD[seen] jid=%s remaining=%d mentions=%d "
                    "seen_ref=%r seen_ts=%r",
                    jid, remaining, mentions, entry.get("seen_ref"),
                    entry.get("seen_ts"))
                entry["unread"] = remaining
                entry["mentions"] = mentions
                self._recount_unread()
                self._refresh_unread_badge(jid)
        elif (at_bottom and chat is not None
              and int(entry.get("unread") or 0) == 0
              and int(entry.get("mentions") or 0) == 0):
            anchor = MainWindow._chat_anchor_newest(chat)
            if anchor:
                setter = getattr(chat, "set_read_point", None)
                if callable(setter):
                    try:
                        setter(anchor)
                    except Exception:  # noqa: BLE001
                        pass
                anchor_changed = MainWindow._apply_anchor_to_entry(
                    entry, anchor)
        # Keep the jump-to-bottom number equal to the roster badge as it ticks
        # down while the user reads.
        self._push_unread_to_chat(jid)
        fully_read_bottom = bool(
            at_bottom and int(entry.get("unread") or 0) == 0
            and int(entry.get("mentions") or 0) == 0)
        if fully_read_bottom and chat is not None:
            anchor = MainWindow._chat_anchor_newest(chat)
            if anchor:
                publish_sid = str(anchor.get("sid") or "")
            else:
                publish_sid = str(entry.get("read_sid") or sid or "")
        else:
            publish_sid = str(sid or "")
        if publish_sid:
            self._queue_mds_displayed(jid, publish_sid)
        self._schedule_unread_save()

    def _refresh_visible_state(self, jid: str) -> None:
        """Ask the active chat to re-read its viewport before reconciling."""
        chat = (self._chat_window.get_chat(jid)
                if self._chat_window is not None else None)
        if chat is None:
            return
        if not (self._chat_area_available()
                and self._chat_window.current_jid() == jid):
            return
        refresh = getattr(chat, "refresh_visible_state", None)
        if callable(refresh):
            refresh()
        else:
            self._apply_visible_unread(jid)

    def _apply_visible_unread(self, jid: str, attempt: int = 0) -> None:
        """Reconcile the counter with the unread messages now on screen.

        Called after the initial window is rendered and from every visible
        change.  Only genuinely visible messages are removed, so opening a
        chat with 44 unread and 3 visible leaves 41 (and 0 when the whole
        block fits).

        While the read-anchor resume is still in flight the view reports the
        page's transient bottom position, which would mark the newest unread
        messages as seen (walkbook cleared 13 unread on open).  The call is
        retried until the anchor scroll has been confirmed (bounded, so a
        missing target cannot loop forever).
        """
        entry = self._unread_chats.get(jid)
        chat = (self._chat_window.get_chat(jid)
                if self._chat_window is not None else None)
        if entry is None or chat is None:
            return
        if not (self._chat_area_available()
                and self._chat_window.current_jid() == jid):
            return
        if (getattr(chat, "_initial_load_done", True) is False
                and not getattr(chat, "_messages", None)):
            if attempt == 0:
                logger.debug("UNREAD[skip] jid=%s reason=not-loaded", jid)
            return
        if _history_sync_state(self, jid):
            # The first window can predate the rows a MAM gap sync is storing.
            # Its viewport is not the user's reading position; wait for the
            # final forced reload instead of clearing the badge (pravda 113->0).
            if attempt == 0:
                logger.debug("UNREAD[skip] jid=%s reason=history-sync", jid)
            if attempt < 32:
                QtCore.QTimer.singleShot(
                    150, lambda: self._apply_visible_unread(jid, attempt + 1))
            return
        if getattr(chat, "_unread_resolving", False):
            return
        view = getattr(chat, "_view", None)
        if view is not None and (
                getattr(view, "_scroll_suspended", False)
                or getattr(view, "_deferred_scroll", None) is not None):
            # The initial render or the read-anchor scroll is still in flight;
            # its transient viewport is not the user's reading position.
            if attempt == 0:
                logger.debug("UNREAD[skip] jid=%s reason=anchor-in-flight",
                             jid)
            if attempt < 16:
                QtCore.QTimer.singleShot(
                    150, lambda: self._apply_visible_unread(jid, attempt + 1))
            return
        remaining = chat.mark_visible_unread(move_divider=False)
        mentions = (chat.mark_visible_mentions()
                    if int(entry.get("mentions") or 0) > 0 else 0)
        old_unread = entry.get("unread")
        old_mentions = entry.get("mentions")
        at_bottom = False
        bottom_fn = getattr(chat, "at_bottom", None)
        if callable(bottom_fn):
            try:
                at_bottom = bool(bottom_fn())
            except Exception:  # noqa: BLE001 - optional widget hook
                at_bottom = False
        anchor_changed = False
        if remaining == 0 and mentions == 0 and at_bottom:
            # The whole unread block fits on screen at the real bottom: the
            # newest row is the displayed/read point, not the topmost visible
            # unread row stored by mark_visible_unread().
            chat.mark_read()
            anchor = MainWindow._chat_anchor_newest(chat)
            if anchor:
                setter = getattr(chat, "set_read_point", None)
                if callable(setter):
                    try:
                        setter(anchor)
                    except Exception:  # noqa: BLE001
                        pass
                anchor_changed = MainWindow._apply_anchor_to_entry(
                    entry, anchor)
        else:
            seen_fn = getattr(chat, "seen_anchor", None)
            seen_anchor = seen_fn() if callable(seen_fn) else {}
            if isinstance(seen_anchor, dict) and seen_anchor:
                anchor_changed = MainWindow._apply_anchor_to_entry(
                    entry, seen_anchor, seen_only=True)
        MainWindow._queue_seen_progress_mds(self, jid, chat, entry, remaining)
        if remaining == old_unread and mentions == old_mentions:
            if anchor_changed:
                self._schedule_unread_save()
            # The counters are unchanged, but ``_unread_total`` may still be
            # stale after an earlier history reconciliation.  Heal it before
            # leaving, so the tray cannot keep blinking for a zero block.
            total = sum(int(item.get("unread") or 0)
                        for item in self._unread_chats.values())
            if total != self._unread_total:
                self._recount_unread()
            else:
                self._sync_tray_blink()
            return
        logger.debug("UNREAD[reconcile] jid=%s old=%s new=%s mentions=%s",
                     jid, old_unread, remaining, mentions)
        entry["unread"] = remaining
        entry["mentions"] = mentions
        self._recount_unread()
        self._refresh_unread_badge(jid)
        self._push_unread_to_chat(jid)
        self._schedule_unread_save()

    def _chat_at_bottom(self, jid: str) -> bool:
        """Whether the conversation on screen is showing its newest message.

        A message arriving while the user reads further up has not been seen,
        so it must not be published as displayed (XEP-0490): the chat reports
        the bottom on its own, which marks the conversation read then.
        """
        chat = self._chat_window.get_chat(jid)
        return chat is None or chat.at_bottom()

    def _touch_tab_activity(self, jid: str) -> None:
        """Remember when a conversation last had real activity."""
        if jid:
            self._tab_activity[jid.split("/")[0]] = time.monotonic()

    def _suspend_hidden_tabs(self) -> None:
        """Suspend non-current QML tabs immediately after a switch."""
        if self._client is None or self._shutting_down:
            return
        chat_window = getattr(self, "_chat_window", None)
        if chat_window is None:
            return
        try:
            minutes = int(getattr(self._config.chat,
                                  "idle_unload_minutes", 10) or 0)
        except (TypeError, ValueError):
            minutes = 10
        if minutes <= 0:
            return
        current = chat_window.current_jid()
        previous = (
            chat_window.previous_jid()
            if callable(getattr(chat_window, "previous_jid", None)) else None)
        suspended = False
        for jid in chat_window.tabs():
            if jid in (current, previous):
                continue
            if chat_window.suspend_tab(jid):
                logger.debug("Suspended hidden tab %s", jid)
                suspended = True
        if suspended:
            self._trim_main_process_memory()

    def _maybe_suspend_tabs(self) -> None:
        """Unload the view of tabs that went cold (no unread, idle)."""
        if self._client is None or self._shutting_down:
            return
        try:
            minutes = int(getattr(self._config.chat,
                                  "idle_unload_minutes", 10) or 0)
        except (TypeError, ValueError):
            minutes = 10
        if minutes <= 0:
            return
        chat_window = getattr(self, "_chat_window", None)
        if chat_window is None:
            return
        now = time.monotonic()
        idle = minutes * 60
        keep = {chat_window.current_jid()}
        previous = (
            chat_window.previous_jid()
            if callable(getattr(chat_window, "previous_jid", None)) else None)
        if previous:
            keep.add(previous)
        suspended_any = False
        for jid in chat_window.tabs():
            if jid in keep or jid in self._unread_jids:
                continue
            if now - self._tab_activity.get(jid.split("/")[0], 0.0) < idle:
                continue
            if chat_window.suspend_tab(jid):
                logger.debug("Suspended idle tab %s", jid)
                suspended_any = True
        if suspended_any:
            self._trim_main_process_memory()

    def _maybe_trim_memory(self) -> None:
        """Trim the heap only when the process grew enough (adaptive)."""
        from stanza_im.core import memstats
        if memstats.should_trim(time.monotonic(), self._trim_at,
                                self._trim_rss, memstats.rss_kb()):
            self._trim_main_process_memory()

    def _trim_main_process_memory(self) -> None:
        """Return freed Python/Qt heap to the OS (glibc ``malloc_trim``).

        The WebEngine renderers run in separate processes and are not affected;
        this only shrinks the main process after cache/list churn.  The RSS at
        this point becomes the baseline for the adaptive policy.
        """
        from stanza_im.core import memstats
        memstats.trim_heap()
        self._trim_at = time.monotonic()
        self._trim_rss = memstats.rss_kb() or 0

    def _on_message_received(self, frm: str, body: str, ts,
                             unstyled: bool = False,
                             reply_able_id: str = "", reply_author: str = "",
                             reply_to: str = "", reply_id: str = "",
                             carbon: bool = False, media: dict | None = None,
                             encrypted: bool = False,
                             markup: dict | None = None,
                             urgency: str = "",
                             stanza_id: str = "",
                             quick_response: dict | None = None):
        bare_jid = frm.split("/")[0]
        self._touch_tab_activity(bare_jid)
        priority = self._effective_priority(bare_jid, urgency)
        sender_name = self._roster_name(bare_jid) or bare_jid.split("@")[0]
        self._remember_contact(bare_jid, name=sender_name,
                               is_conference=False)
        self._track_not_in_roster(bare_jid, sender_name)

        # Sound decision must run before the tab is opened (``carbon`` copies
        # from our other devices stay silent).
        if not carbon:
            self._notify_incoming_message(bare_jid, body, priority)

        if (not self._chat_window.has_chat(bare_jid)
                and self._should_open_incoming_tab(priority)):
            self._chat_window.open_chat(bare_jid, sender_name, focus=False)
            self._apply_call_support(bare_jid)
        self._chat_window.set_contact_status(
            bare_jid, self._contact_show(bare_jid) or "offline")

        # One timestamp for both the live row and the stored copy, so the two
        # de-duplicate (the same message must not render twice on reload).
        stamp = ts or _current_timestamp()
        chat = self._chat_window.get_chat(bare_jid)
        active = (self._chat_area_available()
                  and self._chat_window.current_jid() == bare_jid)
        if chat:
            if not active:
                self._arm_unread_separator(bare_jid, chat)
            chat.add_message(sender=sender_name, body=body,
                             timestamp=stamp,
                             direction="incoming", unstyled=unstyled,
                             reply_able_id=reply_able_id,
                             reply_author=reply_author or frm,
                             reply_to=reply_to, reply_id=reply_id,
                             media=media, encrypted=encrypted, markup=markup,
                             stanza_id=stanza_id,
                             quick_response=quick_response)

        from stanza_im.core import history
        self._start_task(history.store_message_async(
            bare_jid, "incoming", body,
            timestamp=stamp,
            sender=sender_name,
            origin_id=reply_able_id,
            message_id=reply_able_id,
            reply_to=reply_to, reply_id=reply_id, media=media,
            encrypted=encrypted, markup=markup, stanza_id=stanza_id,
            quick_response=quick_response))

        if encrypted:
            self._maybe_auto_enable_omemo(bare_jid)

        # Unread badge + tray blink (skip when conversation is on screen)
        if not active:
            self._bump_unread(bare_jid, important=(priority == "high"),
                              ts=stamp, ref=reply_able_id)
            self._sync_tray_blink()
        if active and self._client and self._chat_at_bottom(bare_jid):
            self._sync_active_read_point(bare_jid)
        if not active:
            popup_body = (f"* {sender_name} {body[4:]}"
                          if isinstance(body, str) and body.startswith("/me ")
                          else body)
            self._tray.show_message(sender_name, popup_body, kind="message")
        if priority != "low":
            self._maybe_osd_message(sender_name, body, bare_jid)
        if not carbon:
            self._request_vcard(bare_jid)

    def _on_message_carbon_sent(self, jid: str, body: str, ts,
                                stable_id: str = "", reply_to: str = "",
                                reply_id: str = "", media: dict | None = None,
                                markup: dict | None = None,
                                stanza_id: str = "",
                                encrypted: bool = False):
        """A message sent from another of our resources (XEP-0280 carbon).

        Shown as our own outgoing message in the target chat and stored in
        history, so every device keeps the same conversation view.
        """
        if not isinstance(jid, str) or not jid.strip():
            return
        stamp = ts or _current_timestamp()
        chat = self._chat_window.get_chat(jid)
        if chat:
            chat.add_message(
                sender="Me", body=body,
                timestamp=stamp, direction="outgoing",
                message_id=stable_id,
                reply_able_id=stable_id, reply_author=jid,
                reply_to=reply_to, reply_id=reply_id, media=media,
                markup=markup, stanza_id=stanza_id, encrypted=encrypted)
        self._remember_contact(jid)
        from stanza_im.core import history
        self._start_task(history.store_message_async(
            jid, "outgoing", body,
            timestamp=stamp, sender="Me",
            origin_id=stable_id, message_id=stable_id,
            reply_to=reply_to, reply_id=reply_id, media=media,
            markup=markup, stanza_id=stanza_id, encrypted=encrypted,
            encryption="omemo" if encrypted else ""))
        if chat is not None and self._client is not None:
            # A sent carbon from another own resource advances the displayed
            # point only if this Stanza tab is active and at the bottom.
            self._sync_active_read_point(jid)

    def _resolve_mds_key(self, chat_jid: str) -> str:
        """Map an incoming MDS chat JID onto one of our conversation keys.

        A 1:1 conversation and a conference are keyed by their bare JID, so a
        full address collapses onto it; a private message is keyed by its
        **sender** (the real JID when the room revealed one, otherwise
        ``room/nick``) and is matched verbatim first — dropping its
        resourcepart would clear the conference instead.
        """
        key = (chat_jid or "").strip()
        if not key:
            return ""
        if key in self._unread_chats or key in self._pm_targets:
            return key
        return key.split("/", 1)[0]

    def _on_mds_displayed(self, chat_jid: str, sid: str = "",
                          force: bool = False):
        """Another of our devices flagged *chat_jid* as displayed (XEP-0490).

        The remote state is clamped against our own position: what the other
        device read becomes read here too and the read anchor moves to it,
        while a device that is behind us leaves our counters alone.  A state
        for a conversation with no local unread is also the seed for the
        MDS+MAM unread reconstruction (variant A).
        """
        key = self._resolve_mds_key(chat_jid)
        if not key or not sid:
            return
        self._mds_remote[key] = sid
        if force and getattr(self, "_startup_sync_active", False):
            # The MDS catch-up is only collecting displayed points; the
            # account-wide MAM pass will decide which conversations changed.
            logger.debug("MDS[startup] jid=%s sid=%s deferred", key, sid)
            return
        if not self._mds_foreground(key):
            # Keep the point in memory only.  The account-wide MAM pass will
            # tell us whether anything newer exists; persisting a remote sid
            # before comparing it could overwrite a newer local read anchor.
            return
        self._start_task(self._run_mds_clamp(key, sid, force=force))

    def _on_mds_catchup_done(self) -> None:
        """Start the account-wide history catch-up after MDS is collected."""
        if self._client is None:
            return
        self._startup_sync_active = True
        task = self._startup_sync_task
        if task is not None and not task.done():
            return
        self._startup_sync_task = self._start_task(self._run_startup_sync())

    def _log_startup_memory(self, tag: str, **fields) -> None:
        """One compact startup-phase memory sample for -m/-l diagnostics."""
        try:
            from stanza_im.core import memstats
            snap = memstats.ui_snapshot()
            rss = memstats.rss_kb()
            extra = " ".join(f"{key}={value}"
                             for key, value in fields.items() if value)
            logger.info(
                "MEM[%s] rss=%s sqlite_open=%s qml_views=%s"
                " chat_widgets=%s widgets=%s%s",
                tag, "?" if rss is None else f"{rss / 1024:.1f}M",
                snap["sqlite_open"], snap["qml_views"], snap["chat_widgets"],
                snap["widgets"], (" " + extra) if extra else "")
        except Exception:  # noqa: BLE001 - diagnostics must never break login
            logger.debug("MEM[%s] sample failed", tag, exc_info=True)

    async def _local_newest_timestamp(self) -> str:
        """Newest timestamp across local histories (no server request)."""
        from stanza_im.core import history
        try:
            jids = history.list_history_jids()
        except Exception:  # noqa: BLE001
            return ""
        newest = ""
        for jid in jids:
            try:
                stamp = await history.newest_timestamp_async(jid)
            except Exception:  # noqa: BLE001
                continue
            if stamp and stamp > newest:
                newest = stamp
        return newest

    async def _apply_startup_mds_points(self) -> None:
        """Apply collected displayed points without per-chat MAM requests.

        The points are resolved against local history only.  A displayed point
        newer than the local read/seen point moves the anchor and recounts the
        local tail; an unresolved point is left for the chat-open path.
        """
        from stanza_im.core import history
        for key, sid in list(getattr(self, "_mds_remote", {}).items()):
            if not key or not sid:
                continue
            is_conf = getattr(self, "_is_conference_jid", None)
            if (callable(is_conf) and is_conf(key)
                    and key not in getattr(self, "_muc_joined", ())):
                continue
            try:
                remote_ts = await history.timestamp_for_server_ref_async(
                    key, sid)
            except Exception:  # noqa: BLE001 - local lookup only
                continue
            if not remote_ts:
                continue
            entry = self._unread_chats.get(key)
            local_ts = max(str((entry or {}).get("read_ts") or ""),
                           str((entry or {}).get("seen_ts") or ""))
            try:
                if remote_ts > local_ts:
                    await self._apply_mds_partial(key, sid, remote_ts)
                elif remote_ts < local_ts:
                    # Never roll a newer local point back to an older remote
                    # one; repair the shared node with our stanza-id instead.
                    local_sid = await self._mds_point_sid(
                        key, entry, local_ts)
                    if local_sid:
                        self._publish_mds_point(key, local_sid)
                elif not entry or not entry.get("read_sid"):
                    self._set_mds_anchor(key, sid, remote_ts)
            except Exception:  # noqa: BLE001 - one chat must not stop startup
                logger.debug("MDS startup point failed for %s", key,
                             exc_info=True)

    async def _finish_startup_sync(self, client) -> None:
        """Apply pending MDS points, close the SQLite pool and trim."""
        if self._client is not client:
            return
        try:
            await self._apply_startup_mds_points()
        except Exception:  # noqa: BLE001 - startup must never fail
            logger.debug("Startup MDS point application failed", exc_info=True)
        finally:
            self._startup_sync_active = False
        from stanza_im.core import history
        self._log_startup_memory("startup-sync-done")
        try:
            await asyncio.to_thread(history.close_all)
            await asyncio.to_thread(self._trim_main_process_memory)
        except Exception:  # noqa: BLE001 - housekeeping only
            logger.debug("Startup history cleanup failed", exc_info=True)
        self._log_startup_memory("startup-after-trim")

    async def _run_startup_sync(self) -> None:
        """One automatic offline catch-up; never a full history download.

        Startup is an event, not a user-selectable sync mode.  The account
        cursor determines the first message to fetch.  A fresh profile with
        server history seeds the cursor at the newest server point, so the old
        archive is treated as already read and is loaded lazily when a chat is
        opened.  A profile with local history but no cursor starts after its
        newest local row instead of walking every chat's old read anchor.
        """
        client = self._client
        if client is None:
            return
        from stanza_im.core import sync_state
        account = client.jid_str
        cursor = sync_state.load_cursor(account)
        archive_id = str(cursor.get("archive_id") or "")
        cursor_ts = str(cursor.get("ts") or "")
        logger.info("MAM[global] state path=%s migrated=%s id=%s ts=%s",
                    sync_state.path(), bool(cursor.get("migrated")),
                    archive_id, cursor_ts)
        self._log_startup_memory(
            "startup-sync-before",
            cursor_id=archive_id[:32],
            cursor_ts=cursor_ts)
        try:
            if not (archive_id or cursor_ts):
                local_ts = await self._local_newest_timestamp()
                if self._client is not client:
                    return
                if local_ts:
                    sync_state.save_cursor(
                        archive_id="", ts=local_ts, migrated=True,
                        account=account)
                    logger.info("MAM[global] seeded from local newest %s",
                                local_ts)
                else:
                    newest = await client.newest_global_mam_cursor()
                    if self._client is not client:
                        return
                    if newest is None:
                        # The server has no account-wide archive.  Keep the
                        # per-chat fallback only for a profile that already
                        # has local unread/read state.
                        if self._has_local_state():
                            await self._legacy_startup_reconcile()
                        return
                    sync_state.save_cursor(
                        archive_id=newest[0], ts=newest[1], migrated=True,
                        account=account)
                    logger.info(
                        "MAM[global] seeded from server newest id=%s ts=%s",
                        newest[0], newest[1])
                cursor = sync_state.load_cursor(account)
                if not cursor.get("migrated"):
                    sync_state.save_cursor(
                        archive_id=archive_id, ts=cursor_ts, migrated=True,
                        account=account)
            elif not cursor.get("migrated"):
                sync_state.save_cursor(
                    archive_id=archive_id, ts=cursor_ts, migrated=True,
                    account=account)
            if client._global_mam_unsupported:
                if self._has_local_state():
                    await self._legacy_startup_reconcile()
                return
            affected = await client.sync_global_mam()
            if self._client is not client:
                return
            if affected:
                await self._recompute_global_unread(
                    affected, client._global_sync_start_ts)
            if client._global_mam_unsupported and self._has_local_state():
                await self._legacy_startup_reconcile()
            QtCore.QTimer.singleShot(2000, self._schedule_render_warmup)
        finally:
            await self._finish_startup_sync(client)

    def _has_local_state(self) -> bool:
        """Whether this profile already has local history/read state."""
        if self._unread_chats:
            return True
        from stanza_im.core import history
        try:
            return bool(history.list_history_jids())
        except Exception:  # noqa: BLE001 - migration must not crash login
            return False

    async def _legacy_startup_reconcile(self) -> None:
        """One-time pre-global reconciliation for an existing profile."""
        keys = set(self._mds_remote)
        keys.update(
            key for key, entry in self._unread_chats.items()
            if any(int(entry.get(field) or 0)
                   for field in ("unread", "mentions", "important")))

        async def reconcile_one(key: str) -> None:
            if self._client is None:
                return
            if self._is_conference_jid(key) and key not in self._muc_joined:
                return
            try:
                async with self._mds_semaphore:
                    await self._reconcile_mds_unread(key, force=True)
            except Exception:  # noqa: BLE001 - one chat must not stop migration
                logger.debug("Legacy startup reconcile failed for %s", key,
                             exc_info=True)

        await asyncio.gather(*(reconcile_one(key) for key in sorted(keys)))

    async def _recompute_global_unread(self, keys, start_ts: str = "") -> None:
        """Count unread locally after the account-wide MAM pass.

        The archive now contains every message received while offline.  A
        remote displayed point, when resolvable, is the *effective* read point
        even when it lies in the middle of a block (partial read on another
        device); when it cannot be resolved the existing unread block is kept
        untouched instead of being declared read.
        """
        from stanza_im.core import history
        changed = False
        for key in sorted(keys):
            if not key:
                continue
            if self._is_conference_jid(key) and key not in self._muc_joined:
                # An unjoined room has no actionable badge; its join path
                # reconciles the room archive later.
                continue
            entry = self._unread_chats.get(key)
            current = int((entry or {}).get("unread") or 0)
            local_ts = max(str((entry or {}).get("read_ts") or ""),
                           str((entry or {}).get("seen_ts") or ""))
            remote_sid = self._mds_remote.get(key, "")
            remote_ts = ""
            if remote_sid:
                remote_ts = await history.timestamp_for_server_ref_async(
                    key, remote_sid)
                # An unresolved shared point is never treated as "everything
                # read".  It simply does not move the anchor; the local point
                # (or the start of this sync) still counts new offline rows.
            remote_ahead = bool(remote_ts and remote_ts > local_ts)
            if remote_sid and not remote_ahead and local_ts and entry:
                # Our own point is newer (or the remote one is unresolved):
                # repair the client's shared map so the later unread flush
                # cannot overwrite it with an older remote sid.
                local_sid = await self._mds_point_sid(key, entry, local_ts)
                if local_sid:
                    self._publish_mds_point(key, local_sid)
                    if self._client is not None:
                        self._client._mds_local[key] = local_sid
            anchor_ts = max(local_ts, remote_ts)
            if not anchor_ts:
                anchor_ts = str(start_ts or "")
            self_nick = self._muc_self_nicks.get(key, "")
            count = (await history.count_incoming_after_async(
                key, anchor_ts, exclude_sender=self_nick)
                if anchor_ts else 0)
            if remote_ahead:
                # The other device displayed further than us: its point is
                # authoritative and the prefix may be cleared.
                new_unread = count
            elif self_nick:
                # For a MUC the archive count is authoritative: our own relayed
                # message is stored as incoming and used to freeze a stale
                # one-message badge via max(count, current).
                new_unread = count
            else:
                # Our point is newer (or equal), so preserve an existing block
                # that predates this page rather than shrinking it.
                new_unread = max(count, current)
            record = entry or unread_state.blank()
            record["unread"] = max(0, int(new_unread))
            if remote_ahead:
                record["read_sid"] = remote_sid
                record["read_ts"] = remote_ts
                record["read_ref"] = ""
                record["seen_sid"] = remote_sid
                record["seen_ts"] = remote_ts
                record["seen_ref"] = ""
            if self_nick and anchor_ts:
                rows = await history.load_history_async(
                    key, limit=500, since=anchor_ts)
                mentions = sum(
                    1 for row in rows
                    if row.get("direction") != "outgoing"
                    and mentions_nick(str(row.get("body") or ""), self_nick))
            elif not anchor_ts:
                mentions = int((entry or {}).get("mentions") or 0)
            else:
                mentions = 0
            record["mentions"] = mentions
            if any(record.get(field) for field in record):
                self._unread_chats[key] = record
            else:
                self._unread_chats.pop(key, None)
            self._refresh_unread_badge(key)
            self._push_unread_to_chat(key)
            chat_window = getattr(self, "_chat_window", None)
            if chat_window is not None:
                chat = chat_window.get_chat(key)
                schedule = getattr(chat, "schedule_tail_refresh", None)
                if callable(schedule):
                    # Merge the newly stored offline tail; a hidden tab keeps
                    # the request until its next focus.
                    schedule(0)
            changed = True
            logger.debug(
                "UNREAD[global] jid=%s unread=%d mentions=%d local_ts=%s "
                "remote_ts=%s", key, record["unread"], mentions, local_ts,
                remote_ts)
        if changed:
            self._recount_unread()
            self._schedule_unread_save()
            self.unread_changed.emit()

    def _mds_foreground(self, key: str) -> bool:
        """Whether *key* deserves an immediate archive pass at startup."""
        chat_window = getattr(self, "_chat_window", None)
        if chat_window is not None and chat_window.has_chat(key):
            return True
        if key in getattr(self, "_muc_joined", set()):
            return True
        if key in getattr(self, "_bookmarks", {}):
            return True
        entry = (getattr(self, "_unread_chats", {}) or {}).get(key)
        return bool(entry and int(entry.get("unread") or 0))

    async def _run_mds_clamp(self, key: str, sid: str, *,
                             force: bool = False) -> None:
        """Apply a displayed point through the bounded MDS pool."""
        is_conf = getattr(self, "_is_conference_jid", None)
        if (callable(is_conf) and is_conf(key)
                and key not in getattr(self, "_muc_joined", ())):
            if hasattr(self, "_mds_remote"):
                self._mds_remote[key] = sid
            return
        if not self._mds_foreground(key):
            # Background displayed points are kept in memory by
            # _on_mds_displayed; the account-wide MAM pass handles their
            # messages.  Keep a delayed fallback only for callers that
            # explicitly want a clamp.
            if not force:
                if hasattr(self, "_mds_remote"):
                    self._mds_remote[key] = sid
                return
            await asyncio.sleep(_MDS_BACKGROUND_DELAY_S)
        async with self._mds_semaphore:
            await self._clamp_read_state(key, sid, force=force)

    def _set_mds_anchor(self, key: str, sid: str, ts: str = "") -> None:
        """Remember a remote displayed point even when nothing is unread."""
        entry = self._unread_chats.get(key)
        if entry is None:
            entry = unread_state.blank()
            self._unread_chats[key] = entry
        if entry.get("read_sid") == sid and (
                not ts or entry.get("read_ts") == ts):
            return
        current_ts = max(str(entry.get("read_ts") or ""),
                         str(entry.get("seen_ts") or ""))
        if ts and current_ts:
            if ts < current_ts:
                return
            if ts == current_ts and entry.get("read_sid"):
                # Same message/point already recorded locally: keep the local
                # stanza-id instead of letting a stale remote value replace it.
                return
        entry["read_sid"] = sid
        if ts:
            entry["read_ts"] = ts
        self._store_read_state(key, entry)
        self._schedule_unread_save()

    def _schedule_mds_reconcile(self, key: str, *,
                                force: bool = False) -> None:
        if not key:
            return
        self._history_sync_pending.add(key)
        self._start_task(self._run_mds_reconcile(key, force=force))

    async def _run_mds_reconcile(self, key: str, *,
                                 force: bool = False) -> None:
        """Run the MAM/MDS pass through the bounded pool."""
        async with self._mds_semaphore:
            await self._run_mds_reconcile_inner(key, force=force)

    async def _run_mds_reconcile_inner(self, key: str, *,
                                       force: bool = False) -> None:
        """Run the MAM/MDS pass and release the history-sync guard.

        Another request may arrive while the first pass is still inside
        ``_reconcile_mds_unread``; that pass owns the guard and releases it.
        """
        try:
            await self._reconcile_mds_unread(key, force=force)
        finally:
            if key not in self._mds_reconciling:
                self._history_sync_pending.discard(key)
                if (not _history_sync_state(self, key)
                        and self._chat_window is not None
                        and self._chat_area_available()
                        and self._chat_window.current_jid() == key):
                    # A long MAM query may have outlived the bounded retries of
                    # the initial visible-unread reconciliation.
                    QtCore.QTimer.singleShot(
                        0, lambda: self._apply_visible_unread(key))
                    chat = self._chat_window.get_chat(key)
                    retry = getattr(chat, "retry_pending_near_top", None)
                    if callable(retry):
                        QtCore.QTimer.singleShot(0, retry)

    def _reload_chat_after_sync(self, key: str) -> None:
        """Re-read the now-complete history window of the active chat.

        ``load_history`` may have read the archive before the MAM gap sync
        stored the unread tail.  Reloading with the refreshed anchor is what
        places the separator and shows the newest page; the guards in
        ``_apply_visible_unread`` keep the stale first window from clearing
        the badge meanwhile.
        """
        if key in self._history_reload_pending:
            return
        if self._chat_window is None:
            return
        chat = self._chat_window.get_chat(key)
        if chat is None:
            return
        if not (self._chat_area_available()
                and self._chat_window.current_jid() == key):
            # Keep the completed tail for the next focus instead of reloading
            # a hidden tab now.
            schedule = getattr(chat, "schedule_tail_refresh", None)
            if callable(schedule):
                schedule(0)
            return
        self._history_reload_pending.add(key)
        anchor = self._restore_anchor_for(key)
        if anchor:
            chat.set_restore_anchor(anchor)
        logger.debug("MDS[reload] jid=%s anchor=%s", key,
                     bool(anchor))
        self._load_history(key, anchor, force=True)

    async def _mds_point_sid(self, key: str, entry: dict | None,
                             ts: str) -> str:
        """The server stanza-id of the newest local message at *ts*.

        XEP-0490 only accepts an XEP-0359 stanza-id here.  In particular a
        local message/origin id must never become the shared point: another
        device would use it as an RSM cursor, and a client with a separate
        archive would not find it as a stanza-id.
        """
        from stanza_im.core import history
        candidates = [str((entry or {}).get("seen_sid") or ""),
                      str((entry or {}).get("read_sid") or "")]
        for sid in candidates:
            if sid and await history.timestamp_for_server_ref_async(
                    key, sid) == ts:
                return sid
        rows = await history.load_history_async(key, limit=1, until=ts)
        if rows:
            return str(rows[-1].get("stanza_id") or "")
        return ""

    async def _reconcile_mds_unread(self, key: str, *,
                                    force: bool = False) -> None:
        """Synchronise a chat forward and rebuild its unread block.

        MDS itself has no unread counter: a device that was offline only knows
        the last message another device displayed.  The archive is walked
        forward from the shared displayed point, or from the local read point
        when the shared id cannot be resolved (it may be an origin id from an
        older build, or an id this device never stored).  The same pass also
        fills the ordinary history gap — including outgoing copies written by
        another resource while this device was offline — and, for a chat with
        no read state yet, from its newest local message.
        """
        if not self._client or not key:
            return
        if self._is_conference_jid(key) and key not in self._muc_joined:
            # A room we are not in has no usable room archive yet; its join
            # path schedules the same reconstruction once the room is live.
            # This also keeps an old unjoined room (bimroom/psi-dev) from
            # being rebuilt as a 1:1 and becoming invisible unread.
            return
        from stanza_im.core import history
        open_chat = bool(self._chat_window is not None
                         and self._chat_window.has_chat(key))
        entry = self._unread_chats.get(key)
        sid = (getattr(self._client, "_mds_local", {}) or {}).get(key, "")
        if not sid and entry:
            sid = str(entry.get("read_sid") or "")
        if key in self._mds_reconciling:
            return
        force_key = (key, sid or "")
        if force:
            if force_key in self._mds_force_done:
                logger.debug("MDS[skip] jid=%s sid=%s reason=already-forced",
                             key, sid)
                return
            logger.debug("MDS[force] jid=%s sid=%s", key, sid)
        if sid and (key, sid) in self._mds_reconciled:
            if not force:
                logger.debug("MDS[skip] jid=%s sid=%s reason=reconciled",
                             key, sid)
                return
            self._mds_reconciled.discard((key, sid))
        if key not in self._muc_joined and not open_chat and not force:
            # A 1:1 chat reconstructs when it is actually opened.
            return
        shared_ts = await history.timestamp_for_server_ref_async(key, sid) \
            if sid else ""
        if sid and not shared_ts and await history.message_exists_async(key, sid):
            # The id exists locally only as an origin/local message id (the
            # old kkm4 point was our own OMEMO message's origin id).  It is not
            # a valid XEP-0359 archive cursor: ignore it instead of anchoring
            # unread at it or sending it as RSM ``after``.
            logger.debug("MDS[invalid] jid=%s sid=%s is a local id", key, sid)
            invalid_sid = sid
            sid = ""
            if entry:
                # An older build persisted the invalid origin id as our read
                # anchor; drop it (and the matching partial point) so it cannot
                # keep recreating unread from a non-archive cursor.
                cleared = False
                if str(entry.get("read_sid") or "") == invalid_sid:
                    entry["read_sid"] = ""
                    entry["read_ts"] = ""
                    entry["read_ref"] = ""
                    cleared = True
                if str(entry.get("seen_sid") or "") == invalid_sid:
                    entry["seen_sid"] = ""
                    entry["seen_ts"] = ""
                    entry["seen_ref"] = ""
                    cleared = True
                if cleared:
                    entry["unread"] = 0
                    entry["mentions"] = 0
                    entry["important"] = 0
                    self._refresh_unread_badge(key)
                    self._push_unread_to_chat(key)
                    self._recount_unread()
                self._schedule_unread_save()
        local_ts = max(str((entry or {}).get("read_ts") or ""),
                       str((entry or {}).get("seen_ts") or ""))
        if not sid:
            # A chat without a valid shared MDS point still needs the tail gap
            # filled when it is opened (outgoing messages from another
            # resource never reach this device through carbons).
            now = time.monotonic()
            last = self._history_gap_checked.get(key, 0.0)
            if not force and now - last < _HISTORY_GAP_INTERVAL_S:
                logger.debug("MDS[skip] jid=%s reason=gap-throttled", key)
                return
        # The ordinary history gap is the tail after the local point: a device
        # that was offline misses whatever another resource wrote there
        # (outgoing copies never come back through carbons).  Fetching from the
        # older shared/read point (never from the newer local tail) also keeps
        # the unread block complete when a live message arrived before this
        # reconciliation ran.
        local_newest = await history.newest_timestamp_async(key)
        gap_only = False
        local_wins = bool(local_ts) and bool(shared_ts) and local_ts > shared_ts
        if not local_ts and not shared_ts:
            if sid:
                # No local read point to anchor the gap at: keep the old
                # fallback, RSM ``after`` the shared id, and count its page.
                start_ts = ""
                after_id = sid
            else:
                # No displayed point at all: fill the tail from the newest
                # local row; this pass is history-only, never unread.
                start_ts = local_newest
                after_id = ""
                gap_only = bool(start_ts)
                if not start_ts:
                    return
        elif local_wins:
            # Everything up to the local point is already known/displayed;
            # only the tail after it can be new.
            start_ts = local_ts
            after_id = ""
        else:
            start_ts = shared_ts or local_ts
            after_id = ""
        if key not in self._muc_joined and not open_chat:
            # A forced startup pass also covers a device that was offline
            # while another client displayed new messages: an unresolved
            # shared id means this device never stored it, so the shared
            # point is ahead (rbook counted only the 5 live messages while
            # walkbook showed 30).
            local_unread = int((entry or {}).get("unread") or 0)
            # Equality still needs a rebuild: another device may have
            # displayed up to the same point while new messages after it
            # arrived only on the server (rbook counted just the 5 live
            # messages while walkbook had 24).
            shared_ahead = (not shared_ts or not local_ts
                            or shared_ts >= local_ts)
            if not local_unread and not shared_ahead:
                logger.debug(
                    "MDS[skip] jid=%s sid=%s reason=no-newer-shared "
                    "local_ts=%s shared_ts=%s", key, sid, local_ts,
                    shared_ts)
                return
        self._mds_reconciling.add(key)
        done = False
        history_changed = False
        try:
            ts = shared_ts
            if local_wins and not force:
                # Another device's state is behind ours: republish our point
                # and leave the local block alone.  The forward fetch still
                # runs below, so the newest tail is present locally.
                local_sid = await self._mds_point_sid(key, entry, local_ts)
            else:
                local_sid = ""
            if local_wins and force:
                # A throttled publish may have been lost (or an older build
                # never sent it).  Rebuild from our own point instead of
                # resurrecting messages this device already displayed, and
                # republish it so the other devices stop using the stale one.
                ts = local_ts
                sid = await self._mds_point_sid(key, entry, ts)
            incoming = 0
            if key not in self._mam_unsupported:
                is_muc = (key in self._muc_joined
                          or self._is_conference_jid(key))
                incoming = await self._client.fetch_history_mam_after(
                    key, start_ts=start_ts or None,
                    after_id=after_id, limit=500, is_muc=is_muc)
                if incoming is None:
                    # Another MAM query owns this conversation; retry later.
                    return
                self._history_gap_checked[key] = time.monotonic()
                history_changed = bool(incoming)
            chat = (self._chat_window.get_chat(key)
                    if self._chat_window is not None else None)
            if chat is not None and not history_changed:
                # The forward MAM page may contain only outgoing carbon
                # copies (not counted by ``incoming``).  Those still belong in
                # the open window, so compare the stored tail with what is on
                # screen.
                try:
                    stored_newest = await history.newest_timestamp_async(key)
                    history_changed = bool(
                        stored_newest and stored_newest > chat.newest_ts())
                except Exception:
                    history_changed = False

            if local_wins and not force:
                self._publish_mds_point(key, local_sid)
                logger.debug(
                    "MDS[skip] jid=%s sid=%s reason=local-newer local_ts=%s "
                    "ts=%s unread=%s", key, sid, local_ts, ts,
                    int((entry or {}).get("unread") or 0))
                done = True
                return
            if gap_only:
                # There is no read/displayed point to reconstruct unread
                # from; the forward fetch only filled the ordinary history.
                done = True
                return
            # An unresolved shared id has no timestamp of its own: count from
            # the local read point instead of the MAM page size, so an old or
            # pruned id cannot resurrect messages the user already read.
            anchor_ts = ts or local_ts
            self_nick = self._muc_self_nicks.get(key, "")
            if anchor_ts:
                count = await history.count_incoming_after_async(
                    key, anchor_ts, exclude_sender=self_nick)
            else:
                count = int(incoming or 0)
            anchor_sid = sid if ts else (
                str((entry or {}).get("seen_sid")
                    or (entry or {}).get("read_sid") or sid))
            current = int((self._unread_chats.get(key) or {}).get("unread") or 0)
            count = count if self_nick else max(count, current)
            self._set_mds_anchor(key, anchor_sid, anchor_ts)
            if local_wins:
                # Repair the shared node: it was behind this device's own
                # displayed point.
                self._publish_mds_point(key, sid)
            if count <= 0:
                done = True
                return
            if (chat is not None and self._chat_area_available()
                    and self._chat_window.current_jid() == key
                    and not history_changed
                    and self._chat_at_bottom(key)):
                # The user is already looking at the newest message; do not
                # resurrect a badge for a block that is fully on screen.  A
                # MAM pass that just stored rows must not trust the old
                # window's bottom: the final reload below places the real tail.
                self._sync_active_read_point(key)
                done = True
                return
            record = self._unread_chats.get(key) or unread_state.blank()
            record["unread"] = count
            record["read_sid"] = anchor_sid
            record["read_ref"] = ""
            if anchor_ts:
                record["read_ts"] = anchor_ts
            if local_wins:
                # Keep the local partial-read point (it is the effective
                # point) so the chat reopens there.
                record["seen_ref"] = str((entry or {}).get("seen_ref") or "")
                record["seen_ts"] = str(
                    (entry or {}).get("seen_ts") or anchor_ts or "")
                record["seen_sid"] = str(
                    (entry or {}).get("seen_sid") or anchor_sid)
            else:
                # Anchor the rebuilt block at the effective point (the shared
                # displayed point, or the local one when it cannot be
                # resolved).
                record["seen_ref"] = ""
                record["seen_ts"] = anchor_ts
                record["seen_sid"] = anchor_sid
            mentions = 0
            if self_nick and anchor_ts:
                rows = await history.load_history_async(
                    key, limit=500, since=anchor_ts)
                mentions = sum(
                    1 for row in rows
                    if row.get("direction") != "outgoing"
                    and mentions_nick(str(row.get("body") or ""), self_nick))
            record["mentions"] = mentions
            self._store_read_state(key, record)
            self._refresh_unread_badge(key)
            self._push_unread_to_chat(key)
            self._schedule_unread_save()
            done = True
            logger.debug("MDS[reconcile] jid=%s sid=%s unread=%d mentions=%d",
                         key, sid, count, mentions)
        except Exception:
            logger.debug("MDS unread reconstruction failed for %s", key,
                         exc_info=True)
        finally:
            self._mds_reconciling.discard(key)
            if done and sid:
                self._mds_reconciled.add((key, sid))
            if force and done:
                self._mds_force_done.add(force_key)
            if history_changed:
                self._reload_chat_after_sync(key)

    async def _clamp_read_state(self, key: str, sid: str,
                                force: bool = False) -> None:
        """Apply a remote displayed state to our own unread block (XEP-0490).

        The remote ``<displayed/>`` id is resolved against the local archive:
        when it points at a message newer than the newest one we know, the
        other device has seen everything and the counters are dropped with the
        read anchor moved to it; a device behind us leaves the unread block
        untouched.  An id we cannot resolve is never treated as "seen
        everything" — with separate local archives that would erase a valid
        unread block.
        """
        from stanza_im.core import history
        remote_ts = await history.timestamp_for_server_ref_async(key, sid)
        if not remote_ts and await history.message_exists_async(key, sid):
            # An id that only matches a local origin/message id is not a
            # XEP-0359 displayed point; never clear or re-anchor unread from it.
            logger.debug("MDS[invalid] jid=%s sid=%s is a local id", key, sid)
            if force:
                # Let the forced startup/rebuild path validate and drop the
                # persisted invalid anchor (the kkm4 phantom unread).
                await self._reconcile_mds_unread(key, force=True)
            return
        entry = self._unread_chats.get(key)
        if force:
            local_ts = max(str((entry or {}).get("read_ts") or ""),
                           str((entry or {}).get("seen_ts") or ""))
            if local_ts and remote_ts and local_ts > remote_ts:
                # The shared node is behind this device (a throttled publish
                # was lost).  Keep the newer local point and repair the node
                # instead of resurrecting messages we already displayed.
                # An unresolved shared id is NOT "local newer": this device
                # simply never stored that message, so the reconcile below
                # must fetch the gap (MAM after the id).
                local_sid = await self._mds_point_sid(key, entry, local_ts)
                self._publish_mds_point(key, local_sid)
                logger.debug(
                    "MDS[skip] jid=%s sid=%s reason=local-newer local_ts=%s "
                    "remote_ts=%s", key, sid, local_ts, remote_ts)
                return
            self._set_mds_anchor(key, sid, remote_ts)
            await self._reconcile_mds_unread(key, force=True)
            return
        has_unread = bool(entry and (entry["unread"] or entry["mentions"]))
        if not has_unread:
            self._set_mds_anchor(key, sid, remote_ts)
            await self._reconcile_mds_unread(key)
            return
        newest_ts = await history.newest_timestamp_async(key)
        if not remote_ts or not newest_ts:
            logger.debug("MDS[clamp] jid=%s sid=%s unresolved; reconciling",
                         key, sid)
            await self._reconcile_mds_unread(key)
            return
        if remote_ts < newest_ts:
            await self._apply_mds_partial(key, sid, remote_ts)
            return
        self._reset_unread(key, anchor={"ref": sid, "ts": remote_ts,
                                        "sid": sid})

    async def _apply_mds_partial(self, key: str, sid: str,
                                 remote_ts: str) -> None:
        """Move the read point to a remote device's *remote_ts*.

        The remote device may be behind our newest message: everything up to
        its displayed point is read there, while newer messages stay unread
        here.  This is the partial counterpart of the full clamp.
        """
        from stanza_im.core import history
        entry = self._unread_chats.get(key)
        local_ts = max(str((entry or {}).get("read_ts") or ""),
                       str((entry or {}).get("seen_ts") or ""))
        if local_ts and remote_ts <= local_ts:
            return
        self_nick = self._muc_self_nicks.get(key, "")
        count = await history.count_incoming_after_async(
            key, remote_ts, exclude_sender=self_nick)
        mentions = 0
        if self_nick:
            rows = await history.load_history_async(
                key, limit=500, since=remote_ts)
            mentions = sum(
                1 for row in rows
                if row.get("direction") != "outgoing"
                and mentions_nick(str(row.get("body") or ""), self_nick))
        chat = (self._chat_window.get_chat(key)
                if self._chat_window is not None else None)
        if count <= 0:
            self._reset_unread(key, anchor={"ref": sid, "ts": remote_ts,
                                            "sid": sid})
            if chat is not None:
                chat.mark_read()
            return
        record = entry or unread_state.blank()
        record["unread"] = count
        record["mentions"] = mentions
        record["read_sid"] = sid
        record["read_ts"] = remote_ts
        record["read_ref"] = sid
        record["seen_sid"] = sid
        record["seen_ts"] = remote_ts
        record["seen_ref"] = sid
        import time
        record["seen_at"] = time.time()
        self._store_read_state(key, record)
        self._refresh_unread_badge(key)
        self._push_unread_to_chat(key)
        self._schedule_unread_save()
        if chat is not None:
            chat.set_unread_boundary({"ref": sid, "ts": remote_ts,
                                      "sid": sid})
        logger.debug("MDS[partial] jid=%s sid=%s ts=%s unread=%d mentions=%d",
                     key, sid, remote_ts, count, mentions)

    def _on_muc_private_message(self, room: str, nick: str,
                                 body: str, ts, unstyled: bool = False,
                                 reply_able_id: str = "", reply_author: str = "",
                                 reply_to: str = "", reply_id: str = "",
                                  media: dict | None = None,
                                  encrypted: bool = False,
                                  markup: dict | None = None,
                                  urgency: str = "",
                                  stanza_id: str = "",
                                  quick_response: dict | None = None):
        info = self._participant_info(room, nick)
        # Conference PMs use the occupant identity in every room type; the real
        # JID (when the room reveals one) is metadata for status/avatar/vCard.
        target = f"{room}/{nick}"
        real_jid = info.get("real_jid")
        bare_real = (real_jid.split("/", 1)[0].strip()
                     if isinstance(real_jid, str) else "")
        sender_bare = (bare_real
                       if "@" in bare_real and "/" not in bare_real else "")
        priority = self._effective_priority(sender_bare, urgency)
        self._remember_contact(target, name=nick, is_conference=True)
        self._sync_pm_roster(target, room, nick)
        self._notify_incoming_message(target, body, priority)
        stamp = ts or _current_timestamp()
        chat = self._chat_window.get_chat(target)
        active = (self._chat_area_available()
                  and self._chat_window.current_jid() == target)
        if (chat is None
                and self._should_open_incoming_tab(priority)):
            chat = self._chat_window.open_chat(target, nick, focus=False)
            active = False
        if chat is not None:
            self._apply_pm_presence(target, room, nick, chat)
            self._apply_call_support(target)
            if not active:
                self._arm_unread_separator(target, chat)
            chat.add_message(sender=nick, body=body,
                             timestamp=stamp, direction="incoming",
                             unstyled=unstyled,
                             sender_jid=info.get("avatar_jid", "") or target,
                             reply_able_id=reply_able_id,
                             reply_author=reply_author or f"{room}/{nick}",
                             reply_to=reply_to, reply_id=reply_id, media=media,
                             encrypted=encrypted, markup=markup,
                             stanza_id=stanza_id,
                             quick_response=quick_response)
        from stanza_im.core import history
        self._start_task(history.store_message_async(
            target, "incoming", body,
            timestamp=stamp, sender=nick,
            origin_id=reply_able_id,
            message_id=reply_able_id,
            reply_to=reply_to, reply_id=reply_id, media=media,
            encrypted=encrypted, markup=markup, stanza_id=stanza_id,
            quick_response=quick_response))
        if priority != "low":
            self._maybe_osd_message(nick, body, target)
        # A private message is attributed to its sender: it counts as unread in
        # its own roster row (skipping a conversation that is on screen).
        if not active:
            self._bump_unread(target, important=(priority == "high"),
                              ts=stamp, ref=reply_able_id)
            self._refresh_unread_badge(target)
        if active and self._client and self._chat_at_bottom(target):
            self._sync_active_read_point(target)

    def _on_muc_private_carbon_sent(self, room: str, nick: str, body: str,
                                    ts, stable_id: str = "",
                                    reply_to: str = "", reply_id: str = "",
                                    media: dict | None = None,
                                    markup: dict | None = None,
                                    stanza_id: str = ""):
        """A MUC private message sent from another of our resources.

        XEP-0280 carbons address the recipient as ``room/nick``; before this
        handler the resource was stripped and the message appeared in the
        room's public chat instead of the private conversation.
        """
        target = f"{room}/{nick}"
        if not room or not nick or not target.strip("/"):
            return
        stamp = ts or _current_timestamp()
        self._remember_contact(target, name=nick, is_conference=True)
        self._sync_pm_roster(target, room, nick)
        chat = self._chat_window.get_chat(target)
        if chat is not None:
            chat.add_message(
                sender="Me", body=body, timestamp=stamp,
                direction="outgoing", message_id=stable_id,
                reply_able_id=stable_id, reply_author=target,
                reply_to=reply_to, reply_id=reply_id, media=media,
                markup=markup, stanza_id=stanza_id, encrypted=False)
        from stanza_im.core import history
        self._start_task(history.store_message_async(
            target, "outgoing", body, timestamp=stamp, sender="Me",
            origin_id=stable_id, message_id=stable_id,
            reply_to=reply_to, reply_id=reply_id, media=media,
            markup=markup, stanza_id=stanza_id))
        if chat is not None and self._client is not None:
            self._sync_active_read_point(target)
        logger.debug("MUC PM[out] room=%s nick=%s chat=%s", room, nick,
                     chat is not None)

    def _note_pm_message(self, target: str) -> None:
        """A PM was actually exchanged: show its row in the PM group."""
        room_nick = self._pm_targets.get(target)
        if room_nick and room_nick[0]:
            self._sync_pm_roster(target, room_nick[0], room_nick[1])

    def _on_quick_response_send(self, jid: str, value: str,
                                lang: str = "") -> None:
        """Send a XEP-0439 response (a normal plaintext message)."""
        if not (self._client and isinstance(jid, str) and jid.strip()
                and isinstance(value, str) and value):
            return
        jid = jid.strip()
        if jid in self._client.groupchats:
            self._client.send_muc_message(jid, value, lang=lang)
            self._play_sound("message_send", "sound_on_send")
            return
        if (getattr(self._client.omemo, "available", False)
                and self._client.omemo.chat_mode(jid) == "omemo"):
            self._start_task(self._send_omemo(jid, value, lang=lang))
            return
        message_id = self._client.send_message(jid, value, lang=lang)
        self._display_local_outgoing(jid, value, message_id)
        self._play_sound("message_send", "sound_on_send")

    def _on_quick_action_send(self, jid: str, action_id: str) -> None:
        """Send a XEP-0439 bodyless ``<action-selected/>``."""
        if not (self._client and isinstance(jid, str) and jid.strip()
                and isinstance(action_id, str) and action_id):
            return
        jid = jid.strip()
        mtype = "groupchat" if jid in self._client.groupchats else "chat"
        self._client.send_quick_action(jid, action_id, mtype=mtype)

    def _on_message_send(self, jid: str, body: str):
        if self._client and isinstance(jid, str) and jid.strip():
            jid = jid.strip()
            self._touch_tab_activity(jid)
            if (getattr(self._client.omemo, "available", False)
                    and self._client.omemo.chat_mode(jid) == "omemo"):
                self._start_task(self._send_omemo(jid, body))
                return
            message_id = self._client.send_message(jid, body)
            chat = self._chat_window.get_chat(jid)
            if chat:
                chat.add_message(sender="Me", body=body,
                                 timestamp=_current_timestamp(), direction="outgoing",
                                 message_id=message_id,
                                 reply_able_id=message_id,
                                 reply_author=jid)
            from stanza_im.core import history
            self._start_task(history.store_message_async(
                jid, "outgoing", body,
                timestamp=_current_timestamp(), sender="Me",
                origin_id=message_id, message_id=message_id))
            self._note_pm_message(jid)
            self._remember_contact(jid)
            self._play_sound("message_send", "sound_on_send")

    async def _send_omemo(self, jid: str, body: str, lang: str = "") -> None:
        """Encrypt and send a 1:1 message with OMEMO, then echo/store it."""
        try:
            message_id = await self._client.send_omemo_message(
                jid, body, lang=lang)
        except Exception as exc:  # noqa: BLE001
            logger.warning("OMEMO send to %s failed: %s", jid, exc)
            chat = self._chat_window.get_chat(jid)
            if chat:
                chat.add_status(
                    tr("omemo_send_failed", error=str(exc)),
                    _current_timestamp())
            return
        if not message_id:
            return
        chat = self._chat_window.get_chat(jid)
        if chat:
            chat.add_message(sender="Me", body=body,
                             timestamp=_current_timestamp(),
                             direction="outgoing", message_id=message_id,
                             reply_able_id=message_id, reply_author=jid,
                             encrypted=True)
        from stanza_im.core import history
        self._start_task(history.store_message_async(
            jid, "outgoing", body,
            timestamp=_current_timestamp(), sender="Me",
            origin_id=message_id, message_id=message_id,
            encrypted=True, encryption="omemo"))
        self._remember_contact(jid)
        self._play_sound("message_send", "sound_on_send")

    # ── Groupchat ─────────────────────────────────────────────────

    def _on_groupchat_message(self, room: str, nick: str, body: str,
                              ts, archived: bool = False,
                              archive_id: str = "", unstyled: bool = False,
                              reply_able_id: str = "", reply_author: str = "",
                              reply_to: str = "", reply_id: str = "",
                              media: dict | None = None,
                              encrypted: bool = False,
                              markup: dict | None = None,
                              urgency: str = "",
                              stanza_id: str = "",
                              quick_response: dict | None = None,
                              msg_id: str = ""):
        self._touch_tab_activity(room)
        if archived:
            self._buffer_muc_replay(room, nick, body, ts, archive_id,
                                    stanza_id, reply_able_id, reply_to,
                                    reply_id, markup, quick_response,
                                    msg_id=msg_id)
            return
        logger.debug("Live groupchat message: room=%s nick=%s archive_id=%s",
                     room, nick, archive_id or "none")
        reply_ref_id = reply_able_id or archive_id
        chat = self._chat_window.get_chat(room)
        logger.debug("Groupchat live: room=%s nick=%s chat_present=%s",
                     room, nick, chat is not None)
        # A conference counts unread too (skipped while the room is on screen).
        # The test is repeated below for the counters, but it is needed here as
        # well: an unread message of a backgrounded room carries the separator,
        # and it is armed before the entry is rendered.
        self_nick = self._muc_self_nick(room)
        room_active = (self._chat_area_available()
                       and self._chat_window.current_jid() == room)
        if chat and not room_active and nick != self_nick:
            self._arm_unread_separator(room, chat)
        stamp = ts or _current_timestamp()
        if chat:
            user = self._muc_users.get(room, {}).get(nick, {})
            chat.add_message(sender=nick, body=body,
                             timestamp=stamp,
                             direction="incoming",
                             unstyled=unstyled,
                             sender_jid=(user.get("avatar_jid", "")
                                         or user.get("real_jid", "")),
                             archive_id=archive_id,
                             reply_able_id=reply_ref_id,
                             reply_author=reply_author or f"{room}/{nick}",
                             reply_to=reply_to, reply_id=reply_id,
                             media=media, encrypted=encrypted, markup=markup,
                             stanza_id=stanza_id,
                             quick_response=quick_response)
        from stanza_im.core import history
        self._start_task(history.store_message_async(
            room, "incoming", body,
            timestamp=stamp, sender=nick,
            archive_id=archive_id,
            origin_id=reply_ref_id,
            message_id=msg_id or reply_ref_id,
            reply_to=reply_to, reply_id=reply_id, media=media,
            encrypted=encrypted, markup=markup, stanza_id=stanza_id,
            quick_response=quick_response))
        priority = self._effective_priority(room, urgency)
        if priority != "low":
            self._maybe_osd_groupchat(room, nick, body)
        is_mention = bool(self_nick and nick != self_nick
                          and mentions_nick(body, self_nick))
        if (is_mention
                and self._priority_sound_allowed(
                    priority, "sound_low_priority_muc")):
            self._play_sound("message", "sound_muc_mention")
        # A conference counts unread too (skipped while the room is on screen);
        # mentions are counted separately for the composite roster badge.
        active = (self._chat_area_available()
                  and self._chat_window.current_jid() == room)
        if not active and nick != self_nick:
            self._bump_unread(room, mention=is_mention,
                              important=(priority == "high"),
                              ts=stamp, ref=reply_ref_id or archive_id)
            self._refresh_unread_badge(room)
            if is_mention:
                self._note_unread_mention(room, reply_ref_id or archive_id)
        if self._client and active and self._chat_at_bottom(room):
            self._sync_active_read_point(room)
        self._remember_contact(room, name=self._muc_display_name(room),
                               groups=[tr("roster_group_conferences")],
                               is_conference=True)

    def _buffer_muc_replay(self, room: str, nick: str, body: str, ts,
                           archive_id: str, stanza_id: str,
                           origin_id: str, reply_to: str, reply_id: str,
                           markup, quick_response, *, msg_id: str = "",
                           replace_id: str = "") -> None:
        """Batch join-time history instead of one SQLite write per message."""
        row = {
            "direction": "incoming", "body": body,
            "timestamp": ts or _current_timestamp(), "sender": nick,
            "archive_id": archive_id, "stanza_id": stanza_id,
            "origin_id": origin_id, "reply_to": reply_to,
            "reply_id": reply_id, "message_id": msg_id or origin_id,
            "markup": markup, "quick_response": quick_response,
        }
        if replace_id:
            row["replace_id"] = replace_id
        self._muc_replay_buffers.setdefault(room, []).append(row)
        if room in self._muc_replay_timers:
            return
        self._muc_replay_timers[room] = True
        QtCore.QTimer.singleShot(
            400, lambda r=room: self._flush_muc_replay(r))

    def _flush_muc_replay(self, room: str) -> None:
        self._muc_replay_timers.pop(room, None)
        rows = self._muc_replay_buffers.pop(room, [])
        if not rows:
            return
        rows = self._replay_rows_to_store(room, rows)
        edits = [row for row in rows if row.get("replace_id")]
        rows = [row for row in rows if not row.get("replace_id")]
        if not rows and not edits:
            return
        self._start_task(self._store_muc_replay(room, rows, edits))

    async def _store_muc_replay(self, room: str, rows: list[dict],
                                edits: list[dict] | None = None) -> None:
        from stanza_im.core import history
        if rows:
            await history.store_many_async(room, rows)
        if edits:
            # A join replay can carry a correction before the local archive
            # has the original.  Store the originals first, then apply the
            # corrections, so `replace_message` can resolve the raw stanza id.
            if self._client is not None:
                await self._client._apply_mam_edits(room, edits)
            else:  # pragma: no cover - defensive for bare test windows
                for row in edits:
                    ref = str(row.get("replace_id") or "")
                    replaced = await history.replace_message_async(
                        room, ref, str(row.get("body") or ""),
                        markup=row.get("markup"))
                    if replaced:
                        continue
                    extra = {key: value for key, value in row.items()
                             if key != "replace_id"}
                    extra["edited"] = True
                    await history.store_many_async(room, [extra])
        chat = self._chat_window.get_chat(room)
        schedule = getattr(chat, "schedule_tail_refresh", None)
        if (callable(schedule)
                and not getattr(chat, "_user_scrolled_up", False)):
            # The timer marks a hidden tab for its next focus instead of
            # querying/rendering it in the background.
            schedule(force=(bool(edits)
                            or any(not row.get("archive_id")
                                   for row in rows)))

    def _replay_rows_to_store(self, room: str,
                              rows: list[dict]) -> list[dict]:
        """Trim old replay for minimized autojoin rooms without losing unread.

        A room that is open keeps the full replay.  For a minimized room the
        unread suffix is preserved: all rows when no read anchor exists, only
        rows after the read/seen point when one does.  A fully read room keeps
        a short tail as a local fallback for servers without MAM.
        """
        chat = self._chat_window.get_chat(room)
        if chat is not None or not self._should_minimize_muc(room):
            return rows
        entry = self._read_state(room)
        unread = int(entry.get("unread") or 0)
        anchor = max(str(entry.get("read_ts") or ""),
                     str(entry.get("seen_ts") or ""))
        if unread > 0:
            if not anchor:
                return rows
            return [row for row in rows
                    if str(row.get("timestamp") or "") > anchor]
        return rows[-50:]

    def _muc_caps_node(self, room: str, nick: str, previous: dict) -> str:
        """The occupant's XEP-0115 caps node (from the client's groupchat)."""
        if not self._client:
            return previous.get("caps_node", "")
        gi = self._client.groupchats.get(room)
        node = gi.users.get(nick, {}).get("caps_node", "") if gi else ""
        return node or previous.get("caps_node", "")

    @staticmethod
    def _muc_cached_avatar(room: str, nick: str,
                           previous: dict) -> tuple[str, str]:
        """``(avatar_path, avatar_jid)`` for an occupant, cache-first by nick.

        A previously cached avatar file is used without a vCard request; the
        card itself is fetched in the background by the client's participant
        queue (a large-room join must not issue one IQ per occupant).
        """
        path = str(previous.get("avatar_path") or "")
        avatar_jid = str(previous.get("avatar_jid") or "")
        if path:
            return path, avatar_jid
        virtual = f"{room}/{nick}"
        if has_avatar(virtual):
            return avatar_path(virtual), virtual
        return "", avatar_jid

    def _muc_occupant_id(self, room: str, nick: str) -> str:
        """The occupant's XEP-0421 occupant-id (from the client's groupchat)."""
        if not self._client:
            return ""
        gi = self._client.groupchats.get(room)
        if gi is None:
            return ""
        return str(gi.users.get(nick, {}).get("occupant_id") or "")

    def _on_groupchat_presence(self, room: str, nick: str, show: str,
                               status: str, role: str = "",
                               affiliation: str = "", real_jid: str = "",
                               hats=None, photo_hash: str = "",
                               moderation=None):
        from stanza_im.include.utils import escape_html, format_time
        self_nick = self._muc_self_nicks.get(room, "")
        is_self = bool(self_nick and nick == self_nick)
        moderation = moderation or {}
        moderation_kind = str(moderation.get("kind") or "")
        moderation_reason = (str(moderation.get("reason") or "")
                             .strip().replace("\n", " "))
        if show == "unavailable" and moderation_kind and is_self:
            html_text = tr(f"muc_self_{moderation_kind}",
                           room=escape_html(room))
            plain_text = tr(f"muc_self_{moderation_kind}", room=room)
            if moderation_reason:
                html_text += f" ({escape_html(moderation_reason)})"
                plain_text += f" ({moderation_reason})"
            chat = self._chat_window.get_chat(room)
            if chat is not None:
                chat.add_status(html_text, format_time())
            else:
                self._tray.show_message(APP_NAME, plain_text)
                if self._config.notifications.osd_enabled:
                    self._osd.show(self._menu_icon("muc.svg"), APP_NAME,
                                   plain_text)
            self._muc_autojoin_tries.pop(room, None)
            self._muc_user_nick_change_from.pop(room, None)
            if self._client is not None:
                self._client.autojoin_rooms.discard(room)
            self._drop_room_ui(room, close_chat=False)
            return
        users = self._muc_users.setdefault(room, {})
        was_present = nick in users
        previous_show = users.get(nick, {}).get("show", "")
        if show == "unavailable":
            users.pop(nick, None)
        else:
            previous = users.get(nick, {})
            occupant_id = self._muc_occupant_id(room, nick)
            avatar_path_value, avatar_jid_value = self._muc_cached_avatar(
                room, nick, previous)
            users[nick] = {
                "nick": nick, "show": show, "status": status,
                "role": role, "affiliation": affiliation,
                "real_jid": real_jid or previous.get("real_jid", ""),
                "avatar_jid": avatar_jid_value,
                "avatar_path": avatar_path_value,
                "client": previous.get("client", ""),
                "caps_node": self._muc_caps_node(room, nick, previous),
                "occupant_id": occupant_id or previous.get("occupant_id", ""),
                "hats": (list(hats) if hats is not None
                         else previous.get("hats", [])),
                "photo_hash": photo_hash or previous.get("photo_hash", ""),
                "status_updated": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            if self._client:
                # Cache first; a miss enters the client's rate-limited queue
                # (never one vCard IQ per presence).  A cached card with a
                # different vCard photo hash is re-validated in the background.
                self._client.queue_participant_vcard(
                    room, nick, photo_hash)
        chat = self._chat_window.get_chat(room)
        if chat:
            self_nick = self._muc_self_nicks.get(room, "")
            chat.update_muc_users(list(users.values()), self_nick=self_nick)
            self._apply_muc_admin(room)
            # Do not render the initial occupant dump as "X joined": only show
            # presence status lines once the join succeeded and the grace
            # window passed.
            ready = (room in self._muc_joined
                     and time.monotonic()
                     - self._muc_join_grace.get(room, 0.0) >= _MUC_JOIN_GRACE_S)
            if (ready and self._config.chat.muc_show_presence
                    and show == "unavailable" and moderation_kind
                    and not is_self):
                msg = tr(f"muc_user_{moderation_kind}",
                         nick=escape_html(nick))
                if moderation_reason:
                    msg += f" ({escape_html(moderation_reason)})"
                chat.add_status(msg, format_time())
            elif ready and self._config.chat.muc_show_presence and show == "unavailable":
                chat.add_status(tr("muc_user_left", nick=nick), format_time())
            elif ready and self._config.chat.muc_show_presence and not was_present:
                chat.add_status(tr("muc_user_joined", nick=nick), format_time())
            elif (ready and self._config.chat.muc_show_status and was_present
                  and previous_show != show):
                msg = tr("muc_status_changed",
                         nick=escape_html(nick),
                         status=tr(f"status_{show}"))
                if self._config.chat.muc_show_status_text and status.strip():
                    msg += f" ({escape_html(status.strip())})"
                chat.add_status(msg, format_time())
        if nick == self._muc_self_nicks.get(room):
            self._sync_conference_roster(room)
        # Keep the private-message row of this occupant in step with presence.
        # The row stays for the whole session: an occupant who left the room is
        # shown offline instead of being removed.
        for target, (target_room, target_nick) in list(self._pm_targets.items()):
            if target_room == room and target_nick == nick:
                if show == "unavailable":
                    if target in self._pm_roster:
                        self._roster.update_user(
                            target, status="offline",
                            icon_key=show_to_icon_key("offline"))
                        self._schedule_roster_repaint()
                    self._chat_window.set_contact_status(target, "offline")
                    pm_chat = self._chat_window.get_chat(target)
                    setter = getattr(pm_chat, "set_pm_peer_available", None)
                    if callable(setter):
                        setter(False)
                else:
                    if target in self._pm_roster:
                        self._sync_pm_roster(target, room, nick)
                    self._apply_pm_presence(target, room, nick)

    def _on_groupchat_presence_details(self, room: str, nick: str):
        """A participant's client (XEP-0092) arrived later — refresh tooltips."""
        if not self._client:
            return
        gi = self._client.groupchats.get(room)
        info = gi.users.get(nick, {}) if gi else {}
        client = info.get("client", "")
        if not client:
            return
        users = self._muc_users.setdefault(room, {})
        if nick in users:
            users[nick]["client"] = client
            users[nick]["client_version"] = info.get("client_version", "")
            users[nick]["client_os"] = info.get("client_os", "")
            users[nick]["client_tzo"] = info.get("client_tzo", "")
        chat = self._chat_window.get_chat(room)
        if chat:
            chat.update_muc_users(list(users.values()),
                                  self_nick=self._muc_self_nicks.get(room, ""))
        # Re-render an open participant vCard's client tree.
        occupant = self._muc_occupant_block(f"{room}/{nick}")
        if occupant is None:
            return
        occ_nick, occ = occupant
        clients = [self._client_block(
            occ_nick, occ.get("show"), occ.get("status"), occ.get("client"),
            occ.get("client_version"), occ.get("client_os"),
            occ.get("client_tzo"), occ.get("caps_node"),
            full_jid=f"{room}/{nick}",
            caps_ver=occ.get("caps_ver", ""),
            caps_hash=occ.get("caps_hash", ""),
            priority=occ.get("priority"))]
        for key in (f"{room}/{nick}", occ.get("real_jid", "")):
            dialog = self._find_open_vcard(key) if key else None
            if dialog is not None:
                dialog.update_status({"clients": clients})

    def _on_groupchat_send(self, room: str, body: str):
        self._touch_tab_activity(room)
        if not self._client:
            return
        if (getattr(self._client.omemo, "available", False)
                and self._client.omemo.chat_mode(room.split("/")[0]) == "omemo"):
            self._start_task(self._send_omemo_muc(room, body))
            return
        self._client.send_muc_message(room, body)
        self._play_sound("message_send", "sound_on_send")

    async def _send_omemo_muc(self, room: str, body: str) -> None:
        try:
            await self._client.send_omemo_muc_message(room, body)
            self._play_sound("message_send", "sound_on_send")
        except Exception as exc:  # noqa: BLE001
            logger.warning("OMEMO MUC send to %s failed: %s", room, exc)
            chat = self._chat_window.get_chat(room)
            if chat:
                chat.add_status(tr("omemo_send_failed", error=str(exc)),
                                _current_timestamp())

    # ── XEP-0461 reply sends ──────────────────────────────────────

    def _on_message_reply_send(self, jid: str, body: str, reply_to: str,
                               reply_id: str, ref_sender: str,
                               ref_body: str):
        if not (self._client and isinstance(jid, str) and jid.strip()):
            return
        jid = jid.strip()
        message_id = self._client.send_message(
            jid, body, reply_to=reply_to, reply_id=reply_id,
            reply_ref_sender=ref_sender, reply_ref_body=ref_body)
        chat = self._chat_window.get_chat(jid)
        if chat:
            chat.add_message(
                sender="Me", body=body,
                timestamp=_current_timestamp(), direction="outgoing",
                message_id=message_id,
                reply_able_id=message_id, reply_author=jid,
                reply_to=reply_to, reply_id=reply_id)
        from stanza_im.core import history
        self._start_task(history.store_message_async(
            jid, "outgoing", body,
            timestamp=_current_timestamp(), sender="Me",
            origin_id=message_id, message_id=message_id,
            reply_to=reply_to, reply_id=reply_id))
        self._remember_contact(jid)
        self._play_sound("message_send", "sound_on_send")

    def _on_groupchat_reply_send(self, room: str, body: str, reply_to: str,
                                 reply_id: str, ref_sender: str,
                                 ref_body: str):
        if self._client:
            self._client.send_muc_message(
                room, body, reply_to=reply_to, reply_id=reply_id,
                reply_ref_sender=ref_sender, reply_ref_body=ref_body)
            self._play_sound("message_send", "sound_on_send")

    def _on_message_edit_send(self, jid: str, body: str, edit_id: str):
        """Send a XEP-0308 correction (1:1) and replace it locally."""
        if not (self._client and isinstance(jid, str) and jid.strip()):
            return
        jid = jid.strip()
        self._client.edit_message(jid, body, edit_id)
        chat = self._chat_window.get_chat(jid)
        if chat:
            chat.edit_message_by_ref(edit_id, body)
        from stanza_im.core import history
        self._start_task(history.replace_message_async(
            jid, edit_id, body))
        self._remember_contact(jid)
        self._play_sound("message_send", "sound_on_send")

    def _on_groupchat_edit_send(self, room: str, body: str, edit_id: str):
        if self._client:
            self._client.edit_message(room, body, edit_id, mtype="groupchat")
            self._play_sound("message_send", "sound_on_send")
        self._remember_contact(room, name=self._muc_display_name(room),
                               groups=[tr("roster_group_conferences")],
                               is_conference=True)

    def _on_chat_vcard(self, jid: str):
        if jid in self._muc_self_nicks:
            self._show_muc_room_info(jid)
            return
        pm = self._pm_targets.get(jid)
        if pm:
            # The same path as the participant menu: a bare real JID (when the
            # room reveals one) or room/nick, plus the MUC context.
            room, nick = pm
            info = self._participant_info(room, nick)
            self._show_muc_participant_profile(
                room, nick, self._participant_real_jid(info))
            return
        self._show_profile(jid)

    def _on_input_height_changed(self, jid: str, height: int):
        self._config.chat.input_height = max(40, min(240, int(height)))
        self._config.save()

    def _on_roster_group_toggled(self, group: str, expanded: bool) -> None:
        """Persist a roster group's expanded/collapsed state."""
        names = {str(name) for name in (
            getattr(self._config.appearance, "roster_collapsed_groups", [])
            or []) if name}
        if expanded:
            names.discard(group)
        else:
            names.add(group)
        values = sorted(names)
        if values != list(getattr(
                self._config.appearance, "roster_collapsed_groups", []) or []):
            self._config.appearance.roster_collapsed_groups = values
            self._config.save()

    def _on_roster_font_zoom(self, size: int):
        self._config.appearance.roster_font_size = int(size)
        self._config.save()
        self._apply_roster_font()
        dlg = getattr(self, "_prefs_dialog", None)
        if dlg is not None and dlg.isVisible():
            dlg.sync_font_size("roster_font", int(size))

    def _on_sort_by_status_toggled(self, checked: bool) -> None:
        self._config.appearance.roster_sort_by_status = bool(checked)
        self._config.save()
        self._roster.set_sort_by_status(bool(checked))

    def _on_sort_by_unread_toggled(self, checked: bool) -> None:
        self._config.appearance.roster_sort_by_unread = bool(checked)
        self._config.save()
        self._roster.set_sort_by_unread(bool(checked))

    def _on_show_groups_toggled(self, checked: bool) -> None:
        self._config.appearance.roster_show_groups = bool(checked)
        self._config.save()
        self._roster.set_show_groups(bool(checked))

    def _on_show_offline_groups_toggled(self, checked: bool) -> None:
        self._config.appearance.roster_show_offline_groups = bool(checked)
        self._config.save()
        self._roster.set_show_offline_groups(bool(checked))

    def _on_show_offline_toggled(self, checked: bool) -> None:
        self._config.appearance.roster_show_offline = bool(checked)
        self._config.save()
        self._roster.set_show_offline(bool(checked))

    def _on_show_self_toggled(self, checked: bool) -> None:
        self._config.appearance.roster_show_self = bool(checked)
        self._config.save()
        self._sync_self_roster()

    def _on_input_font_zoom(self, size: int):
        size = int(size)
        family = getattr(self._config.appearance, "input_font", "") or ""
        self._config.appearance.input_font_size = size
        self._config.save()
        # Apply to every open tab and remember it for new ones.
        self._chat_window.set_input_font(family, size)
        self._applied_input_font = (family, size)
        dlg = getattr(self, "_prefs_dialog", None)
        if dlg is not None and dlg.isVisible():
            dlg.sync_font_size("input_font", size)

    def _on_participant_font_zoom(self, size: int):
        size = int(size)
        family = getattr(self._config.appearance, "participant_font", "") or ""
        self._config.appearance.participant_font_size = size
        self._config.save()
        # Apply to every open MUC tab and remember it for new ones.
        self._chat_window.set_participant_font(family, size)
        self._applied_participant_font = (family, size)
        dlg = getattr(self, "_prefs_dialog", None)
        if dlg is not None and dlg.isVisible():
            dlg.sync_font_size("participant_font", size)

    def _on_subject_font_zoom(self, size: int):
        size = int(size)
        family = getattr(self._config.appearance, "muc_subject_font", "") or ""
        self._config.appearance.muc_subject_font_size = size
        self._config.save()
        # Apply to every open MUC tab and remember it for new ones.
        self._chat_window.set_subject_font(family, size)
        self._applied_subject_font = (family, size)
        dlg = getattr(self, "_prefs_dialog", None)
        if dlg is not None and dlg.isVisible():
            dlg.sync_font_size("muc_subject_font", size)

    def _on_text_scale_changed(self, jid: str, factor: float):
        try:
            factor = max(0.5, min(3.0, float(factor)))
        except (TypeError, ValueError):
            factor = 1.0
        self._config.chat.text_scale = factor
        self._config.save()
        dlg = getattr(self, "_prefs_dialog", None)
        if dlg is not None and dlg.isVisible():
            dlg.sync_scale(factor)

    def _on_chat_window_closed(self):
        self._chat_window.save_geometry(self._config.chat_window)
        self._config.save()

    # ── Media previews ────────────────────────────────────────────

    def _prune_media_cache(self):
        try:
            self._media_cache.prune()
        except Exception:
            logger.debug("media cache prune failed", exc_info=True)

    def _on_media_thumbnail_ready(self, url: str, data_uri: str):
        self._chat_window.set_media_thumbnail(url, data_uri)

    def _on_hash_mismatch(self, url: str, algo: str) -> None:
        """Warn (as a chat service line) when a downloaded file's hash differs.

        Only shown when ``files.verify_hashes`` is on; the verification itself
        only runs when the sender announced a hash, so there is never a warning
        for files that carry none.
        """
        if not bool(getattr(self._config.files, "verify_hashes", True)):
            return
        text = tr("media_hash_mismatch", algo=algo)
        timestamp = _current_timestamp()
        self._chat_window.add_status_for_url(url, text, timestamp)

    def _on_image_load_requested(self, url: str) -> None:
        """Explicitly load an image that was gated by the per-chat limit."""
        if url:
            self._media_service.request(url, force=True)

    def _canonical_media_url(self, url: str) -> str:
        """Return the candidate URL that actually downloaded *url*."""
        url = str(url or "")
        if not url:
            return ""
        service = self.__dict__.get("_media_service")
        resolver = getattr(service, "resolved_url", None)
        if callable(resolver):
            try:
                resolved = resolver(url)
            except Exception:  # noqa: BLE001 - fall back to the supplied URL
                resolved = ""
            if resolved:
                return str(resolved)
        return url

    def _canonicalize_media_content(self, content: str) -> str:
        """Replace media primary URLs in shared/forwarded text with resolved ones."""
        text = str(content or "")
        if not text:
            return text
        try:
            from stanza_im.include.media import media_kind
            from stanza_im.include.utils import extract_urls
            for url in extract_urls(text):
                if media_kind(url) is None:
                    continue
                resolved = self._canonical_media_url(url)
                if resolved and resolved != url:
                    text = text.replace(url, resolved)
        except Exception:  # noqa: BLE001 - best effort
            pass
        return text

    def _on_media_copy_requested(self, url: str):
        QtWidgets.QApplication.clipboard().setText(
            self._canonical_media_url(url))

    # ── Share (forward a URL/media/selection to contacts & conferences) ──

    def _on_roster_exchange(self, sender: str, items: list, body: str = ""):
        """A XEP-0144 roster item exchange arrived."""
        if not self._client or not items:
            return
        from stanza_im.ui.roster_exchange_dialog import RosterExchangeDialog
        name = self._roster_name(str(sender).split("/", 1)[0]) or ""
        dlg = RosterExchangeDialog(sender, name, items, body, self)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        selected = dlg.selected_items()
        if not selected:
            return
        count = self._client.apply_roster_exchange(selected)
        if count:
            self._tray.show_message(APP_NAME,
                                    tr("rosterx_applied", count=count))

    def _on_send_contact(self, jid: str) -> None:
        """Offer one of our contacts to other contacts (XEP-0144)."""
        if not self._client or not jid:
            return
        bare = str(jid).split("/", 1)[0]
        name = self._roster_name(bare) or ""
        entry = self._client.roster.get(bare) or {}
        groups = [g for g in (entry.get("groups") or []) if g]
        item = {"action": "add", "jid": bare, "name": name, "groups": groups}
        contacts = [(j, n) for j, n in self._share_contacts() if j != bare]
        if not contacts:
            return
        from stanza_im.ui.share_dialog import ShareDialog
        preview = tr("rosterx_share_preview", name=name or bare, jid=bare)
        dlg = ShareDialog(contacts, [], preview, self)

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            sent = 0
            for target, _is_conf in dlg.selected_targets():
                self._client.send_roster_exchange(target, [item], preview)
                sent += 1
            if sent:
                self._tray.show_message(APP_NAME,
                                        tr("rosterx_sent", count=sent))
        dlg.finished.connect(finished)
        dlg.open()

    def _on_note_requested(self, chat_key: str, content: str) -> None:
        """Add a forwarded-format message to the Notes plugin as a new note."""
        content = (content or "").strip()
        page = getattr(self, "_notes_page", None)
        if not content or page is None or not getattr(self, "_notes_feature", False):
            return
        import datetime
        display = chat_key.split("/", 1)[0]
        if chat_key in self._muc_self_nicks or chat_key in self._conference_roster:
            display = self._muc_display_name(chat_key) or display
        else:
            display = (self._roster_name(display)
                       or display.split("@")[0] or display)
        # The content already carries "[YYYY-MM-DD HH:MM:SS] …"; reuse that
        # timestamp for the title, falling back to "now".
        stamp = ""
        if content.startswith("[") and "]" in content:
            stamp = content[1:content.index("]")].strip()
        if not stamp:
            stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        title = f"@{display} {stamp}"
        # The save is async; show the OSD only once it actually succeeded
        # (a one-shot connection so unrelated adds do not re-notify).
        try:
            page.note_added.disconnect(self._on_note_added_result)
        except TypeError:
            pass
        page.note_added.connect(self._on_note_added_result)
        page.add_note(title, content, _NOTES_TAG)

    def _on_note_added_result(self, ok: bool) -> None:
        page = getattr(self, "_notes_page", None)
        if page is not None:
            try:
                page.note_added.disconnect(self._on_note_added_result)
            except TypeError:
                pass
        if ok:
            self._notify_note_added()

    def _notify_note_added(self) -> None:
        """Show an OSD notice that a note was added (when OSD is on)."""
        if not getattr(self._config.notifications, "osd_enabled", False):
            return

        def _open_notes():
            index = self._tab_index("plugin:notes")
            if index >= 0:
                self._roster_tabs.setCurrentIndex(index)

        self._osd.show(self._menu_icon("draw-brush.png"),
                       tr("notes_added_osd_title"), tr("notes_added_osd"),
                       on_click=_open_notes)

    def _on_share_requested(self, content: str, parent=None, media=None) -> None:
        """Open the share window for a chat URL/media/selection or xmpp: body."""
        content = self._canonicalize_media_content((content or "").strip())
        if not self._client or not content:
            return
        if isinstance(media, dict) and media.get("url"):
            media = dict(media)
            media["url"] = self._canonical_media_url(media.get("url"))
        if media is None:
            media = self._resolve_share_media(content)
        from stanza_im.ui.share_dialog import ShareDialog
        contacts = self._share_contacts()
        conferences = self._share_conferences()
        if not contacts and not conferences:
            return
        dlg = ShareDialog(contacts, conferences, content, parent or self)

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            self._send_share(content, dlg.selected_targets(), media=media)
        dlg.finished.connect(finished)
        dlg.open()

    def _resolve_share_media(self, content: str) -> dict | None:
        """XEP-0385 metadata to attach when sharing a media URL (or ``None``).

        Prefers the original message's stored media dict (name/size/media-type/
        width/height/hashes), then the media cache (mime/size), then a
        URL-only descriptor (name/media-type from the extension).
        """
        from stanza_im.include.media import media_kind
        from stanza_im.include.utils import _URL_RE
        # The content may be a bare URL (media viewer / context menu) or a
        # composed forward ("[time] sender: <url>") — extract the first URL.
        match = _URL_RE.search(content or "")
        if not match:
            return None
        url = match.group(0).rstrip(").,;!?")
        if media_kind(url) is None:
            return None
        effective = self._canonical_media_url(url)
        media = self._chat_window.media_for_url(url)
        if media is None and effective != url:
            media = self._chat_window.media_for_url(effective)
        if media:
            out = dict(media)
            out["url"] = effective or url
            out.pop("fallback_urls", None)
            out.pop("resolved_url", None)
            out.pop("resolvedUrl", None)
            return out
        cached = {}
        if self._media_cache:
            cached = self._media_cache.info(url) or {}
            if not cached and effective != url:
                cached = self._media_cache.info(effective) or {}
        out: dict = {"url": effective or url, "name": filename_from_url(url)}
        if cached.get("mime"):
            out["media_type"] = cached["mime"]
        if cached.get("size"):
            out["size"] = cached["size"]
        return out

    def _share_contacts(self) -> list:
        """``(jid, name)`` pairs for the non-conference roster contacts."""
        skip_groups = _virtual_roster_groups()
        seen: set = set()
        out = []
        for user in self._roster._users:
            jid = user.jid
            if (not jid or jid in seen or jid in self._conference_roster
                    or user.group in skip_groups):
                continue
            seen.add(jid)
            out.append((jid, user.name or jid))
        out.sort(key=lambda item: item[1].casefold())
        return out

    def _share_conferences(self) -> list:
        """``(room, name)`` pairs for the conferences we are currently in."""
        rooms = sorted(self._muc_self_nicks,
                       key=lambda room: self._muc_display_name(room).casefold())
        return [(room, self._muc_display_name(room)) for room in rooms]

    def _send_share(self, content: str, targets: list, media=None) -> None:
        """Forward *content* (as a "Forwarded:" quote) to the chosen targets."""
        from stanza_im.core.client import compose_reply_body
        body = tr("share_forwarded") + "\n" + compose_reply_body(content)
        count = 0
        for jid, is_conference in targets:
            if is_conference:
                self._client.send_muc_message(jid, body, media=media)
            else:
                message_id = self._client.send_message(jid, body, media=media)
                self._display_local_outgoing(jid, body, message_id)
            count += 1
        if count:
            self._tray.show_message(
                APP_NAME, tr("share_sent", count=count))

    def _ensure_tile_cache(self):
        """Create the tile disk cache (and prune timer) on first use."""
        if self._tile_cache is None:
            self._tile_cache = TileCache(
                ttl_days=float(self._config.map.tile_cache_days or 14.0),
                max_bytes=int(self._config.map.tile_cache_mb or 64) * 1024 * 1024)
            try:
                self._tile_cache.prune()
            except Exception:
                logger.debug("tile cache prune failed", exc_info=True)
            self._tile_prune_timer = QtCore.QTimer(self)
            self._tile_prune_timer.setInterval(30 * 60 * 1000)
            self._tile_prune_timer.timeout.connect(self._prune_tile_cache)
            self._tile_prune_timer.start()
        return self._tile_cache

    def _prune_tile_cache(self):
        if self._tile_cache is None:
            return
        try:
            self._tile_cache.prune()
        except Exception:
            logger.debug("tile cache prune failed", exc_info=True)

    def _tile_url(self) -> str:
        url = (self._config.map.tiles_url or "").strip()
        if url and not url.startswith(("http://", "https://")):
            url = "https://" + url
        return url

    def _on_geo_view_requested(self, chat: str, ref: str, uri: str) -> None:
        """Open (or update) the map window for a ``geo:`` click."""
        parsed = parse_geo_uri(uri)
        if not parsed:
            return
        key = (chat or "", ref or "")
        win = self._geo_windows.get(key)
        if win is None:
            win = GeoMapWindow(
                self._tile_url(), self._ensure_tile_cache(),
                geometry_cfg=self._config.map.window,
                parent=self,
                follow=bool(getattr(self._config.map, "follow", True)))
            self._geo_windows[key] = win
            win.closed.connect(
                lambda *_, k=key: (self._geo_windows.pop(k, None),
                                   self._config.save()))
        win.update_position(parsed["lat"], parsed["lon"], parsed["accuracy"])
        win.show()
        win.raise_()
        win.activateWindow()

    def _whiteboard_dialog(self, jid: str):
        """Return (creating if needed) the whiteboard dialog for *jid*."""
        dialog = self._whiteboards.get(jid)
        if dialog is None:
            from stanza_im.ui.whiteboard_dialog import WhiteboardDialog
            is_muc = jid in self._muc_self_nicks
            # A top-level window (no parent): a dialog parented to the chat
            # window is a transient child on many WMs and gets no taskbar
            # entry, so an automatically opened board could not be found.
            dialog = WhiteboardDialog(jid, parent=None, client=self._client,
                                      is_muc=is_muc, config=self._config)
            dialog.share_requested.connect(self._on_whiteboard_share)
            dialog.share_png_requested.connect(
                lambda path, d=dialog: self._on_whiteboard_share_png(path, d))
            # The dialog hides (never closes) so the board and its session
            # survive a reopen; it is torn down by _reset_account_ui.
            self._whiteboards[jid] = dialog
        return dialog

    def _raise_whiteboard(self, dialog) -> None:
        """Show the board as its own top-level window (taskbar entry)."""
        if not getattr(dialog, "_placed", False):
            self._place_window_near_main(dialog)
            dialog._placed = True
        if dialog.isMinimized():
            dialog.showNormal()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _on_whiteboard_requested(self, jid: str) -> None:
        """Open, join or raise the whiteboard of the conversation *jid*."""
        if not jid:
            return
        session = (self._client.whiteboard.session_for_peer(jid)
                   if self._client is not None else None)
        if (session is not None and session.is_muc
                and not session.user_joined):
            # The room already has a board: pressing the toolbar button (or
            # the roster entry) joins that session instead of opening a local
            # board that would never reach the room.
            self._client.whiteboard.join_session(jid, session.sid, True)
            dialog = self._whiteboard_dialog(jid)
            dialog.attach_session(session.sid)
            self._raise_whiteboard(dialog)
            return
        dialog = self._whiteboard_dialog(jid)
        self._raise_whiteboard(dialog)

    def _on_whiteboard_share(self, jid: str, is_muc: bool) -> None:
        """Start a collaborative whiteboard session for *jid*."""
        if self._client is None or not jid:
            return
        dialog = self._whiteboard_dialog(jid)
        # A local drawing becomes the shared document: the joiner receives it
        # with the state snapshot, so pressing share never loses it.
        sid = self._client.whiteboard.start_session(
            jid, is_muc, shapes=dialog.board_shapes(),
            view_box=dialog.board_size())
        session = self._client.whiteboard.session(sid)
        if session is not None and session.failure:
            dialog.show_failed(session.failure)
            self._notify_whiteboard_failed(session.failure)
            return
        dialog.attach_session(sid)
        self._raise_whiteboard(dialog)
        if session is not None and session.local_only:
            dialog.set_local_only()
        elif not is_muc and not self._whiteboard_peer_supports(jid):
            dialog.show_warning(tr("whiteboard_peer_maybe_unsupported"))
            if self._config.notifications.osd_enabled:
                self._osd.show(self._menu_icon("whiteboard.svg"),
                               tr("whiteboard_title"),
                               tr("whiteboard_peer_maybe_unsupported"))

    def _on_whiteboard_share_png(self, path: str, parent=None) -> None:
        """Pick the recipients first, then upload the snapshot and share it."""
        if self._client is None or not path:
            self._remove_temp_file(path)
            return
        from stanza_im.ui.share_dialog import ShareDialog
        contacts = self._share_contacts()
        conferences = self._share_conferences()
        if not contacts and not conferences:
            self._remove_temp_file(path)
            return
        preselect = getattr(parent, "_jid", "") if parent is not None else ""
        dlg = ShareDialog(contacts, conferences, os.path.basename(path),
                          parent or self, preselect=preselect)

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                self._remove_temp_file(path)
                return
            self._start_task(
                self._whiteboard_share_png_async(path, dlg.selected_targets()))
        dlg.finished.connect(finished)
        dlg.open()

    @staticmethod
    def _remove_temp_file(path: str) -> None:
        try:
            os.remove(path)
        except OSError:
            pass

    async def _whiteboard_share_png_async(self, path: str,
                                          targets: list) -> None:
        from stanza_im.include.constants import (WHITEBOARD_HEIGHT,
                                                 WHITEBOARD_WIDTH)
        media = None
        try:
            media = await self._client.upload_http_media(
                path, WHITEBOARD_WIDTH, WHITEBOARD_HEIGHT)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Whiteboard snapshot upload failed: %s", exc)
            if self._config.notifications.osd_enabled:
                self._osd.show(self._menu_icon("whiteboard.svg"),
                               tr("whiteboard_title"),
                               tr("whiteboard_share_png_failed"))
            return
        finally:
            self._remove_temp_file(path)
        if media:
            self._send_share(media["url"], targets, media=media)

    def _whiteboard_peer_supports(self, bare: str) -> bool:
        """True when *bare* advertises the whiteboard or SXE feature."""
        if self._client is None:
            return False
        from stanza_im.xmpp.whiteboard import NS_WHITEBOARD
        from stanza_im.xmpp.sxe import NS_SXE
        return (self._client.supports_feature(bare, NS_WHITEBOARD)
                or self._client.supports_feature(bare, NS_SXE))

    def _notify_whiteboard_failed(self, reason: str) -> None:
        if reason == "unavailable":
            text = tr("whiteboard_failed_offline")
        else:
            text = tr("whiteboard_failed_error", condition=reason)
        if self._config.notifications.osd_enabled:
            self._osd.show(self._menu_icon("whiteboard.svg"),
                           tr("whiteboard_title"), text)

    def _on_whiteboard_failed(self, sid: str, reason: str) -> None:
        """A collaborative session could not be established."""
        for dialog in self._whiteboards.values():
            if dialog.session_id() == sid:
                dialog.show_failed(reason)
        self._notify_whiteboard_failed(reason)

    def _on_whiteboard_invite(self, sid: str, peer: str,
                              is_muc: bool) -> None:
        """Ask the user to join an incoming whiteboard session.

        The event fires from inside the Jingle dispatch coroutine, so the
        modal prompt is deferred to the next event-loop turn.
        """
        if self._client is None:
            return
        QtCore.QTimer.singleShot(
            0, lambda: self._prompt_whiteboard_invite(sid, peer, is_muc))

    def _prompt_whiteboard_invite(self, sid: str, peer: str,
                                  is_muc: bool) -> None:
        if self._client is None:
            return
        text = (tr("whiteboard_room_invite_text", jid=peer) if is_muc
                else tr("whiteboard_invite_text", jid=peer))
        answer = QtWidgets.QMessageBox.question(
            self, tr("whiteboard_invite_title"), text)
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            if is_muc:
                # The room's board keeps running for everyone else; the user
                # can join it later from the toolbar or the roster.
                self._client.whiteboard.decline_session(sid)
            else:
                # Tell the initiator we will not take part (a bare silence
                # would leave their Jingle session pending).
                self._client.whiteboard.refuse_session(sid)
            return
        self._client.whiteboard.join_session(peer, sid, is_muc)
        dialog = self._whiteboard_dialog(peer)
        dialog.attach_session(sid)
        self._raise_whiteboard(dialog)

    def _on_whiteboard_proposed(self, sid: str, peer: str, full: str) -> None:
        """An XEP-0353 whiteboard proposal arrived (the extended profile)."""
        if self._client is None:
            return
        QtCore.QTimer.singleShot(
            0, lambda: self._prompt_whiteboard_proposal(sid, peer))

    def _prompt_whiteboard_proposal(self, sid: str, peer: str) -> None:
        if self._client is None:
            return
        answer = QtWidgets.QMessageBox.question(
            self, tr("whiteboard_invite_title"),
            tr("whiteboard_invite_text", jid=peer))
        self._client.answer_proposal(
            sid, answer == QtWidgets.QMessageBox.StandardButton.Yes,
            kind="whiteboard")

    def _on_whiteboard_ready(self, sid: str) -> None:
        """A session became usable: attach it to its conversation dialog."""
        if self._client is None:
            return
        session = self._client.whiteboard.session(sid)
        if session is None:
            return
        dialog = self._whiteboard_dialog(session.peer)
        # A board drawn locally before joining is merged into the host's
        # document (read before attach_session reloads the canvas).
        local = dialog.board_shapes()
        if local and not session.is_host:
            self._client.whiteboard.seed_local_shapes(sid, local)
        dialog.attach_session(sid)
        dialog.set_participants(self._whiteboard_participants(session))
        if session.local_only:
            dialog.set_local_only()
        # An accepted invitation reaches the session via the XEP-0353
        # propose/proceed path (the session-initiate auto-joins), so open the
        # board here — otherwise the user must open it manually.
        self._raise_whiteboard(dialog)

    def _on_whiteboard_state(self, sid: str) -> None:
        """Remote edits arrived: refresh the open board."""
        if self._client is None:
            return
        session = self._client.whiteboard.session(sid)
        if session is None:
            return
        dialog = self._whiteboards.get(session.peer)
        if dialog is not None:
            dialog.refresh_from_session()
            dialog.set_participants(self._whiteboard_participants(session))

    def _own_avatar(self) -> str:
        """Our own avatar cache path (the default placeholder when none)."""
        if self._client is None or not self._client.jid_str:
            return default_avatar()
        bare = self._client.jid_str.split("/", 1)[0]
        path = usable_avatar(
            getattr(self._client.get_contact(bare), "avatar_path", ""))
        if not path and has_avatar(bare):
            path = avatar_path(bare)
        return path or default_avatar()

    def _muc_participant_avatar(self, info: dict) -> str:
        """A room occupant's cached avatar (the placeholder when none)."""
        path = usable_avatar(info.get("avatar_path"))
        real = str(info.get("real_jid") or "").split("/", 1)[0]
        if not path and real and has_avatar(real):
            path = avatar_path(real)
        return path or default_avatar()

    def _whiteboard_participants(self, session) -> list[tuple[str, str, str]]:
        """``(key, label, avatar)`` for the board's list (we come first)."""
        entries: list[tuple[str, str, str]] = [
            ("__me__", tr("whiteboard_you"), self._own_avatar())]
        seen: set[str] = set()
        for key in session.participants:
            if session.is_muc:
                room, _sep, nick = key.partition("/")
                info = self._muc_users.get(room, {}).get(nick, {})
                label = nick or key
                avatar = (info.get("avatar_path")
                          or self._muc_participant_avatar(info))
            else:
                key = key.split("/", 1)[0]
                label = self._roster_name(key) or key
                avatar = self._call_avatar(key) or default_avatar()
            if label in seen:
                continue
            seen.add(label)
            entries.append((key, label, avatar))
        entries[1:] = sorted(entries[1:], key=lambda item: item[1].casefold())
        return entries

    def _on_whiteboard_edit(self, sid: str, frm: str = "") -> None:
        """A participant edited (or joined) the board: refresh the list."""
        if self._client is None:
            return
        session = self._client.whiteboard.session(sid)
        if session is None:
            return
        dialog = self._whiteboards.get(session.peer)
        if dialog is not None:
            dialog.set_participants(
                self._whiteboard_participants(session), active=frm)

    def _on_whiteboard_senders(self, sid: str, editable: bool) -> None:
        """The peer switched the board's edit rights (Jingle senders)."""
        if self._client is None:
            return
        session = self._client.whiteboard.session(sid)
        if session is None:
            return
        dialog = self._whiteboards.get(session.peer)
        if dialog is not None:
            dialog.set_editable(editable)

    def _on_whiteboard_ended(self, sid: str) -> None:
        for dialog in self._whiteboards.values():
            if dialog.session_id() == sid:
                dialog.detach_session()

    def _on_whiteboard_activity(self, peer: str, active: bool) -> None:
        """A board session started/ended — a chat status line (like Muji)."""
        if not peer or not self._config.chat.whiteboard_show_status:
            return
        chat = self._chat_window.get_chat(peer)
        if chat is None:
            return
        from stanza_im.include.utils import format_time
        key = "whiteboard_started" if active else "whiteboard_ended_status"
        chat.add_status(tr(key), format_time())

    def _on_geo_message_corrected(self, chat: str, ref: str,
                                  new_body: str) -> None:
        """Live-track a XEP-0308 correction that carries geo: coordinates."""
        if not ref:
            return
        uris = extract_geo_uris(new_body or "")
        parsed = parse_geo_uri(uris[0]) if uris else None
        for (chat_key, ref_key), win in list(self._geo_windows.items()):
            if (chat_key, ref_key) != (chat or "", ref or ""):
                continue
            if parsed:
                win.update_position(parsed["lat"], parsed["lon"],
                                    parsed["accuracy"])
            else:
                win.mark_track_final()

    def _on_vcard_photo_requested(self, path: str) -> None:
        """Open a vCard photo's original file in the media viewer."""
        local = usable_avatar(str(path or ""))
        if not local:
            return
        url = QtCore.QUrl.fromLocalFile(os.path.abspath(local)).toString()
        self._on_media_view_requested(url, "image", local_source=True)

    def _on_media_gallery_requested(self, items, index: int = 0,
                                    restore_chat_focus: bool = False):
        gallery = [dict(item) for item in (items or [])
                   if isinstance(item, dict) and item.get("url")]
        if not gallery:
            return None
        try:
            index = max(0, min(len(gallery) - 1, int(index)))
        except (TypeError, ValueError):
            index = 0
        url = str(gallery[index].get("url") or "")
        return self._on_media_view_requested(
            url, "image", restore_chat_focus=restore_chat_focus,
            gallery=gallery, gallery_index=index)

    def _on_media_view_requested(self, url: str, kind: str,
                                 fullscreen: bool = False,
                                 restore_chat_focus: bool = False,
                                 local_source: bool = False,
                                 gallery: list[dict] | None = None,
                                 gallery_index: int = 0):
        if not url:
            return
        # Opening the external viewer takes over playback from the inline chat
        # players; pause them first.
        self._chat_window.pause_media()
        # Imported lazily so startup never pulls in QtWebEngine.
        from stanza_im.ui.media_viewer import MediaViewer
        viewer = MediaViewer(url, kind, self._media_service, self,
                             geometry_cfg=self._config.media_viewer,
                             local_source=local_source,
                             gallery=gallery,
                             gallery_index=gallery_index)
        viewer_id = id(viewer)
        viewer._restore_chat_focus = bool(restore_chat_focus)
        self._media_viewers[viewer_id] = viewer
        viewer.destroyed.connect(
            lambda *_, vid=viewer_id: self._media_viewers.pop(vid, None))
        viewer.closed.connect(
            lambda v=viewer: self._on_media_viewer_closed(v))
        # Parent the save/share dialogs to the viewer, not the main window.
        viewer.save_requested.connect(
            lambda url, v=viewer: self._on_media_save_requested(url, parent=v))
        viewer.copy_requested.connect(self._on_media_copy_requested)
        viewer.share_requested.connect(
            lambda content, v=viewer: self._on_share_requested(content, parent=v))
        if fullscreen and kind == "video":
            viewer.showFullScreen()
        else:
            viewer.show()
        viewer.raise_()
        return viewer

    async def _open_encrypted_audio(self, url: str) -> None:
        """Decrypt an aesgcm:// audio file and open it with the OS player."""
        try:
            local = await self._media_service.ensure_original(url)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not open encrypted audio %s: %s", url, exc)
            return
        if local:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(local))

    def _on_media_viewer_closed(self, viewer=None):
        self._config.save()
        if viewer is None or not getattr(
                viewer, "_restore_chat_focus", False):
            return
        if (QtWidgets.QApplication.applicationState()
                != QtCore.Qt.ApplicationState.ApplicationActive):
            return
        # The viewer is a separate top-level window; let its close finish
        # before activating the chat and restoring the composer focus.
        QtCore.QTimer.singleShot(0, self._restore_chat_input_focus)

    def _restore_chat_input_focus(self) -> None:
        """Return focus to the active chat composer after a chat media view."""
        chat_window = getattr(self, "_chat_window", None)
        if chat_window is None:
            return
        self._raise_chat_area()
        try:
            jid = chat_window.current_jid()
            chat = chat_window.get_chat(jid) if jid else None
        except (AttributeError, RuntimeError):
            chat = None
        if chat is not None:
            chat.focus_input()
        else:
            try:
                chat_window.activateWindow()
            except (AttributeError, RuntimeError):
                pass

    def _on_media_save_requested(self, url: str, parent=None):
        if not url:
            return
        suggested = filename_from_url(url)
        path, _filter = QtWidgets.QFileDialog.getSaveFileName(
            parent or self, tr("media_save"), suggested)
        if not path:
            return
        self._start_task(self._save_media_to(url, path))

    async def _save_media_to(self, url: str, path: str):
        import shutil
        try:
            local = await self._media_service.ensure_original(url)
            if not local:
                raise RuntimeError("could not download media")
            if os.path.abspath(local) == os.path.abspath(path):
                return
            await asyncio.to_thread(shutil.copyfile, local, path)
        except Exception as exc:  # noqa: BLE001 - surfaced in the log
            logger.warning("Could not save media %s: %s", url, exc)

    @staticmethod
    def _place_dialog_over(dlg, window) -> None:
        """Center *dlg* over *window* so it appears above the source window
        (some WM/style combinations do not center child dialogs on show)."""
        if window is None:
            return
        dlg.adjustSize()
        geo = window.geometry()
        dlg.move(geo.center() - dlg.rect().center())

    @staticmethod
    def _place_popup_above(popup, x: int, y: int, w: int = 0,
                           h: int = 0) -> None:
        """Anchor *popup* to the button whose screen rect is ``x, y, w, h``.

        Used for the XEP-0444 reaction picker and the unicode-smiley picker:
        the popup sits next to the button (above it, else below its bottom
        edge, never covering it) and stays horizontally attached to it.  See
        :func:`stanza_im.ui.popup_position.popup_position`.
        """
        from stanza_im.ui.popup_position import popup_position
        screen = QtWidgets.QApplication.screenAt(QtCore.QPoint(int(x), int(y)))
        if screen is None:
            screen = QtWidgets.QApplication.primaryScreen()
        area = screen.availableGeometry() if screen else QtCore.QRect(0, 0, 0, 0)
        anchor = QtCore.QRect(int(x), int(y), int(w), int(h))
        # Use the popup's real size once it is shown (its sizeHint may differ
        # from the laid-out size, which used to leave a fixed gap to the button).
        size = popup.frameSize() if popup.isVisible() else popup.size()
        pos = popup_position(anchor, size, area)
        popup.move(pos)
        geo = popup.geometry()
        logger.debug(
            "REACT[anchor] rect=(%d,%d,%d,%d) size=(%d,%d) pos=(%d,%d) "
            "geom=(%d,%d,%d,%d) area=(%d,%d,%d,%d)",
            x, y, w, h, size.width(), size.height(), pos.x(), pos.y(),
            geo.x(), geo.y(), geo.width(), geo.height(),
            area.x(), area.y(), area.width(), area.height())

    def _log_popup_actual(self, popup, jid: str, x: int, y: int, w: int,
                          h: int) -> None:
        """Diagnostic: report the popup's real on-screen geometry vs the anchor.

        Distinguishes "the window manager moved it" / "the position is relative
        to the parent" / "empty space inside the dialog" when the picker still
        looks offset from the button.
        """
        try:
            tl = popup.mapToGlobal(QtCore.QPoint(0, 0))
            geo = popup.geometry()
            fg = popup.frameGeometry()
            pos = popup.pos()
            parent = popup.parentWidget()
            pfg = parent.frameGeometry() if parent is not None else QtCore.QRect()
            page = None
            tabs = getattr(popup, "_tabs", None)
            if tabs is not None:
                page = tabs.currentWidget()
            vp = page.viewport().size() if hasattr(page, "viewport") else QtCore.QSize()
            inner = (page.widget().sizeHint()
                     if hasattr(page, "widget") and page.widget() is not None
                     else QtCore.QSize())
            view_tl = None
            chat_window = getattr(self, "_chat_window", None)
            chat = (chat_window.get_chat(jid) if chat_window is not None
                    else None)
            view = getattr(chat, "_view", None) if chat is not None else None
            if view is not None and hasattr(view, "mapToGlobal"):
                vtl = view.mapToGlobal(QtCore.QPoint(0, 0))
                view_tl = (vtl.x(), vtl.y(), view.width(), view.height())
            logger.debug(
                "REACT[actual] mapToGlobal=(%d,%d) geometry=(%d,%d,%d,%d) "
                "frame=(%d,%d,%d,%d) pos=(%d,%d) parent=(%d,%d,%d,%d) "
                "viewport=(%d,%d) innerHint=(%d,%d) view=(%s) anchor=(%d,%d,%d,%d)",
                tl.x(), tl.y(), geo.x(), geo.y(), geo.width(), geo.height(),
                fg.x(), fg.y(), fg.width(), fg.height(), pos.x(), pos.y(),
                pfg.x(), pfg.y(), pfg.width(), pfg.height(),
                vp.width(), vp.height(), inner.width(), inner.height(),
                view_tl, x, y, w, h)
        except RuntimeError:
            pass

    def _ensure_transfer_dialog(self):
        """Return the single transfer window, creating it once."""
        if self._transfer_dialog is None:
            from stanza_im.ui.upload_dialog import FileTransferDialog
            dlg = FileTransferDialog([], self)
            dlg.upload_started.connect(self._on_transfer_dialog_started)
            dlg.transfer_cancel_requested.connect(
                self._on_transfer_cancel_requested)
            self._transfer_dialog = dlg
        return self._transfer_dialog

    def _on_chat_files_upload(self, jid: str, paths: list, method: str,
                              parent=None):
        if not self._client:
            return
        paths = [str(p) for p in (paths or []) if p]
        if not paths:
            return
        parent = parent or self
        if method == "pasted-image":
            self._open_pasted_image(jid, paths[0], parent)
            return
        targets = []
        if method in ("p2p", "p2p-ibb"):
            bare = jid.split("/", 1)[0]
            if not self._client.groupchats.get(bare):
                try:
                    targets = self._client.file_transfer.targets(bare)
                except Exception:  # noqa: BLE001 - selector is best effort
                    targets = []
        dlg = self._ensure_transfer_dialog()
        dlg.prepare_send(paths, targets=targets, jid=jid, method=method)
        self._pending_transfer_send = (jid, list(paths), method)
        self._place_dialog_over(dlg, parent)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _on_transfer_dialog_started(self, caption: str):
        context = self._pending_transfer_send
        if not context or self._client is None:
            return
        jid, paths, method = context
        dlg = self._transfer_dialog
        pending = dlg.take_pending_paths() if dlg is not None else []
        if dlg is not None and not pending:
            # Every prepared file was removed from the queue before sending.
            self._pending_transfer_send = None
            dlg._ok_btn.setEnabled(False)
            dlg._ok_btn.setText(tr("dialog_ok"))
            dlg._cancel_btn.setText(tr("dialog_cancel"))
            return
        self._pending_transfer_send = None
        launch_paths = pending if dlg is not None else list(paths)
        self._launch_file_uploads(
            jid, launch_paths, method, caption, dlg,
            dlg.selected_target() if dlg is not None else "")

    def _launch_file_uploads(self, jid: str, paths: list, method: str,
                             caption: str, dlg, target: str = ""):
        """Start per-file transfers and update the dialog rows."""
        tasks = []
        p2p_paths = []
        bare_jid = jid.split("/", 1)[0]
        self._file_uploads[bare_jid] = (dlg, list(paths))
        for path in paths:
            path = str(path)
            row = dlg.row_for_path(path) if dlg is not None else None
            if row is None and dlg is not None:
                row = dlg.add_path(path)
            if row is not None:
                row._jid = jid
                row.set_status(tr("ft_status_waiting"))
                row.set_cancelable(method in ("p2p", "p2p-ibb"))
            self._file_upload_states[(bare_jid, path)] = (dlg, row)
            if method in ("p2p", "p2p-ibb"):
                p2p_paths.append(path)
                continue
            bare = jid.split("/")[0]
            omemo_mode = (getattr(self._client.omemo, "available", False)
                          and self._client.omemo.chat_mode(bare) == "omemo"
                          and not self._client.groupchats.get(bare))
            if omemo_mode:
                tasks.append(self._start_task(
                    self._client.send_omemo_file(jid, path, caption)))
            else:
                tasks.append(self._start_task(
                    self._client.upload_http(jid, path, caption)))
        if p2p_paths:
            tasks.append(self._start_task(
                self._run_p2p_batch(jid, p2p_paths, method, target, caption)))

    @staticmethod
    def _transfer_error_text(detail) -> str:
        """Map a transfer exception/detail to a short user-facing reason."""
        text = str(detail or "").strip()
        low = text.lower()
        if not text or low in ("transfer failed", "not a file"):
            return tr("ft_error_unknown")
        if "session not accepted" in low:
            return tr("ft_error_not_accepted")
        if low == "timeout":
            return tr("ft_error_timeout")
        if low == "connection lost":
            return tr("ft_error_connection")
        if low == "server error":
            return tr("ft_error_server")
        if "timeout" in low or "timed out" in low:
            return tr("ft_error_timeout")
        if ("connection" in low or "reset" in low or "not connected" in low
                or "broken" in low):
            return tr("ft_error_connection")
        if "out of order" in low or "sequence" in low:
            return tr("ft_error_out_of_order")
        if text.startswith("<") or "<error" in low or "<iq" in low:
            return tr("ft_error_server")
        if len(text) > 120:
            return text[:117] + "…"
        return text

    async def _run_p2p_batch(self, jid: str, paths: list, method: str,
                             target: str = "", caption: str = ""):
        """Send P2P files sequentially (one Jingle session at a time)."""
        for path in paths:
            try:
                await self._client.send_file_p2p(jid, str(path), method,
                                                 target=target,
                                                 caption=caption)
            except Exception as exc:  # noqa: BLE001 - shown in the dialog row
                logger.warning("P2P transfer failed for %s: %s", path, exc)
                bare_jid = jid.split("/", 1)[0]
                state = self._file_upload_states.get((bare_jid, str(path)))
                if state:
                    dlg, row = state
                    if row is not None:
                        row.fail(self._transfer_error_text(exc))
                self._file_upload_states.pop((bare_jid, str(path)), None)
                self._check_uploads_finished(bare_jid)

    def _open_pasted_image(self, jid: str, path: str, parent=None) -> None:
        """Open the single-image sender for a Ctrl+V clipboard image."""
        if not self._client or not path:
            return
        if self._image_send_dialog is not None:
            self._remove_temp_upload(path)
            self._image_send_dialog.raise_()
            self._image_send_dialog.activateWindow()
            return
        from stanza_im.ui.image_send_dialog import ImageSendDialog
        dlg = ImageSendDialog(path, parent or self)
        self._image_send_dialog = dlg
        self._image_send_context = (dlg, jid, str(path))

        def send(caption: str) -> None:
            self._send_pasted_image(dlg, jid, str(path), caption)

        def finished(_result: int) -> None:
            self._on_image_send_finished(dlg, str(path))

        dlg.send_requested.connect(send)
        dlg.finished.connect(finished)
        self._place_dialog_over(dlg, parent or self)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _send_pasted_image(self, dlg, jid: str, path: str,
                           caption: str) -> None:
        if not self._client:
            return
        dlg.set_sending()
        bare = jid.split("/", 1)[0]
        omemo_mode = (getattr(self._client.omemo, "available", False)
                      and self._client.omemo.chat_mode(bare) == "omemo"
                      and not self._client.groupchats.get(bare))
        try:
            if omemo_mode:
                self._start_task(
                    self._client.send_omemo_file(jid, path, caption))
            else:
                self._start_task(self._client.upload_http(jid, path, caption))
        except Exception as exc:  # noqa: BLE001 - shown in the dialog
            dlg.set_error(self._transfer_error_text(exc))

    def _on_image_send_finished(self, dlg, path: str) -> None:
        context = self._image_send_context
        if context is None or context[0] is not dlg:
            return
        self._image_send_context = None
        self._image_send_dialog = None
        self._remove_temp_upload(path)

    @staticmethod
    def _remove_temp_upload(path: str) -> None:
        if not path or not os.path.basename(str(path)).startswith("stanza-paste-"):
            return
        try:
            os.remove(str(path))
        except OSError:
            pass

    def _display_local_outgoing(self, jid: str, body: str, message_id: str,
                                encrypted: bool = False,
                                media: dict | None = None):
        """Show our own 1:1 message locally (no carbons echo reaches the
        sending resource, so the client renders the stanza itself)."""
        chat = self._chat_window.get_chat(jid)
        if chat:
            chat.add_message(
                sender="Me", body=body,
                timestamp=_current_timestamp(), direction="outgoing",
                message_id=message_id,
                reply_able_id=message_id, reply_author=jid,
                encrypted=encrypted, media=media)
        from stanza_im.core import history
        self._start_task(history.store_message_async(
            jid, "outgoing", body,
            timestamp=_current_timestamp(), sender="Me",
            origin_id=message_id, message_id=message_id,
            encrypted=encrypted, encryption="omemo" if encrypted else "",
            media=media))
        self._remember_contact(jid)

    def _check_uploads_finished(self, jid: str):
        batch = self._file_uploads.get(jid)
        if not batch:
            return
        dlg, paths = batch
        bare = jid.split("/", 1)[0]
        if any((bare, path) in self._file_upload_states for path in paths):
            return
        self._file_uploads.pop(bare, None)
        # Keep the shared transfer window open: another send may reuse it.

    def _on_file_upload_progress(self, jid: str, phase: str, detail: str = "",
                                 path: str = ""):
        bare = jid.split("/")[0]
        chat = self._chat_window.get_chat(bare) or self._chat_window.get_chat(jid)
        dlg, row = self._file_upload_states.get((bare, path), (None, None))
        image = self._image_send_context
        image_dlg = (image[0] if image is not None
                     and str(path) == image[2] else None)
        if image_dlg is not None:
            if phase == "progress":
                image_dlg.set_progress(int(detail or 0))
                return
            if phase == "start":
                image_dlg.set_sending()
            elif phase == "done":
                image_dlg.mark_success()
            elif phase == "error":
                image_dlg.set_error(self._transfer_error_text(detail))
        if phase == "progress":
            if row is not None:
                row.set_progress(int(detail or 0))
            return
        if phase == "start":
            encrypted = detail == "encrypted"
            if row is not None:
                row.set_status(tr("ft_status_transferring"))
                row.set_encrypted(encrypted)
            if chat and image_dlg is None:
                # The Ctrl+V image dialog already owns the progress UI; a
                # permanent status line in the chat would survive the upload.
                key = ("file_transfer_encrypted" if encrypted
                       else "ft_upload_started")
                chat.add_status(tr(key,
                                   file=os.path.basename(path or detail)),
                                time.strftime("%H:%M:%S"))
            return
        self._file_upload_states.pop((bare, path), None)
        if phase == "done":
            if row is not None:
                row.set_progress(100)
                row.finish()
            # Show the file URL as a real outgoing message (clickable link)
            # instead of a plain-text status line. In MUC the room echo
            # already renders it, so only do this for 1:1.
            target = jid.split("/")[0] if "/" in jid else jid
            if not (self._client and self._client.groupchats.get(target)):
                message_id, media = ("", None)
                if self._client is not None:
                    message_id, media = self._client.take_upload_result(
                        jid, path)
                self._display_local_outgoing(
                    target, detail, message_id or uuid.uuid4().hex,
                    encrypted=str(detail).startswith("aesgcm://"),
                    media=media)
        elif phase == "error":
            reason = self._transfer_error_text(detail)
            if row is not None:
                row.fail(reason)
            if chat and image_dlg is None:
                chat.add_status(tr("ft_upload_failed", error=reason),
                                time.strftime("%H:%M:%S"))
        self._check_uploads_finished(jid)

    # ── P2P (Jingle) file transfer ───────────────────────────────

    def _incoming_transfer_row(self, jid: str, path: str, name: str,
                               total: int = 0):
        """Get/create the shared progress row for an incoming transfer."""
        bare = jid.split("/", 1)[0]
        key = ("path", bare, str(path or ""))
        row = self._incoming_transfer_rows.get(key)
        if row is not None:
            return row
        dlg = self._ensure_transfer_dialog()
        row = dlg.add_transfer(
            "in:%s:%s" % (bare, path or name), path=path,
            name=name or os.path.basename(path) or "file", total=total,
            direction="in", status=tr("ft_status_waiting"), jid=jid,
            cancelable=True)
        dlg.set_incoming_mode(True)
        self._incoming_transfer_rows[key] = row
        return row

    def _remember_incoming_transfer(self, offer_id: str, jid: str,
                                    path: str, row) -> None:
        bare = jid.split("/", 1)[0]
        if path:
            self._incoming_transfer_rows[("path", bare, str(path))] = row
        if offer_id:
            self._incoming_transfer_rows[("offer", offer_id)] = row

    def _on_file_transfer_progress(self, jid: str, phase: str, detail: str = "",
                                   path: str = "", direction: str = "out"):
        """Progress of a Jingle file transfer (send or receive)."""
        bare = jid.split("/")[0]
        chat = (self._chat_window.get_chat(bare)
                or self._chat_window.get_chat(jid))
        row = None
        if direction == "out":
            _dlg, row = self._file_upload_states.get((bare, path),
                                                     (None, None))
        else:
            row = self._incoming_transfer_rows.get(
                ("path", bare, str(path or "")))
            if row is None and path:
                row = self._incoming_transfer_row(
                    jid, path, os.path.basename(path))
        name = os.path.basename(path or detail)
        if phase == "progress":
            if row is not None and not row.is_finished():
                row.set_status(tr("ft_status_transferring"))
                row.set_progress_bytes(int(float(detail or 0)))
            return
        if phase == "start":
            if row is not None and row.is_finished():
                return
            encrypted = detail == "encrypted"
            if row is None and direction == "in":
                row = self._incoming_transfer_row(jid, path, name)
            if row is not None:
                row.set_status(tr("ft_status_waiting") if direction == "out"
                               else tr("ft_status_transferring"))
                row.set_encrypted(encrypted)
            if chat and encrypted:
                chat.add_status(tr("file_transfer_encrypted", file=name),
                                time.strftime("%H:%M:%S"))
            elif chat and direction == "out":
                chat.add_status(tr("ft_p2p_started", file=name),
                                time.strftime("%H:%M:%S"))
            if direction == "in":
                self._play_sound("ft_start", "sound_ft_start")
            return
        if direction == "out":
            self._file_upload_states.pop((bare, path), None)
        if phase == "cancelled":
            if row is not None:
                row.set_status(tr("ft_status_cancelled"))
                row.mark_finished()
            if chat:
                chat.add_status(tr("ft_status_cancelled"),
                                time.strftime("%H:%M:%S"))
            if direction == "out":
                self._check_uploads_finished(jid)
            return
        if phase == "done":
            if row is not None and not row.is_finished():
                row.set_progress(100)
                row.finish()
            if chat:
                key = "ft_recv_saved" if direction == "in" else "ft_p2p_done"
                chat.add_status(tr(key, file=name), time.strftime("%H:%M:%S"))
            self._play_sound("ft_finish", "sound_ft_finish")
        elif phase == "error":
            reason = self._transfer_error_text(detail)
            if row is not None and not row.is_finished():
                row.fail(reason)
            if chat:
                chat.add_status(tr("ft_p2p_failed", error=reason),
                                time.strftime("%H:%M:%S"))
        if direction == "out":
            self._check_uploads_finished(jid)

    def _on_file_hash_mismatch(self, jid: str, path: str, algo: str) -> None:
        """A received Jingle file's hash differs from the offered one."""
        if not bool(getattr(self._config.files, "verify_hashes", True)):
            return
        bare = jid.split("/")[0]
        chat = (self._chat_window.get_chat(bare)
                or self._chat_window.get_chat(jid))
        if chat is None:
            return
        chat.add_status(tr("media_hash_mismatch", algo=algo),
                        time.strftime("%H:%M:%S"))

    def _on_file_offer_rejected(self, jid: str, reason: str) -> None:
        """An incoming file offer was refused for its encryption."""
        bare = jid.split("/")[0]
        key = ("ft_unencrypted_rejected" if reason == "strict"
               else "ft_undecryptable")
        chat = self._chat_window.get_chat(bare)
        if chat is not None:
            chat.add_status(tr(key), time.strftime("%H:%M:%S"))
        if self._config.notifications.osd_enabled:
            self._osd.show(self._menu_icon("lock.svg"), tr("ft_recv_offer_title"),
                           tr(key))

    def _on_file_transfer_status(self, jid: str, key: str):
        chat = (self._chat_window.get_chat(jid.split("/")[0])
                or self._chat_window.get_chat(jid))
        if chat and key == "s5b_fallback":
            chat.add_status(tr("ft_p2p_fallback"),
                            time.strftime("%H:%M:%S"))

    def _on_http_upload_oversize(self, jid: str, path: str):
        """The HTTP Upload slot was rejected for size — retry over P2P."""
        if not self._client:
            return
        self._start_task(self._client.send_file_p2p(jid, str(path), "p2p"))

    def _on_file_offer(self, offer_id: str, from_jid: str, meta: dict):
        """An incoming Jingle file offer arrived (XEP-0234)."""
        if not self._client:
            return
        from stanza_im.include.utils import (
            default_download_dir, safe_filename, unique_path)
        files = getattr(self._config, "files", None)
        auto_accept = bool(getattr(files, "auto_accept", False))
        name = safe_filename(meta.get("name") or "file")
        progress_dlg = self._ensure_transfer_dialog()
        progress_row = progress_dlg.add_transfer(
            "in:offer:%s" % offer_id, name=name,
            total=int(meta.get("size") or 0), direction="in",
            status=tr("ft_status_waiting"), offer_id=offer_id,
            jid=from_jid, cancelable=True)
        self._incoming_transfer_rows[("offer", offer_id)] = progress_row
        progress_dlg.set_incoming_mode(True)
        self._place_dialog_over(progress_dlg, self._chat_dialog_parent())
        progress_dlg.show()
        progress_dlg.raise_()
        if auto_accept:
            progress_dlg.activateWindow()
            directory = (getattr(files, "download_dir", "")
                         or default_download_dir())
            try:
                os.makedirs(directory, exist_ok=True)
            except OSError:
                directory = default_download_dir()
            save_path = unique_path(os.path.join(directory, name))
            progress_row._path = save_path
            self._remember_incoming_transfer(
                offer_id, from_jid, save_path, progress_row)
            self._client.answer_file_offer(offer_id, True, save_path)
            self._notify_file_offer(from_jid, name, accepted=True)
            return
        from stanza_im.ui.incoming_file_dialog import IncomingFileDialog
        dlg = IncomingFileDialog(from_jid, meta, self)
        dlg.decision.connect(
            lambda accept, save_path: self._on_file_offer_decision(
                offer_id, from_jid, name, accept, save_path))
        self._incoming_file_dialogs[offer_id] = dlg
        dlg.finished.connect(
            lambda _code, oid=offer_id:
                self._incoming_file_dialogs.pop(oid, None))
        self._place_dialog_over(dlg, self._chat_dialog_parent())
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _on_file_offer_cancelled(self, offer_id: str):
        """Another recipient client won the JMI proposal; close our prompt."""
        dlg = self._incoming_file_dialogs.pop(offer_id, None)
        if dlg is not None:
            try:
                dlg.close()
            except RuntimeError:
                pass
        row = self._incoming_transfer_rows.pop(("offer", offer_id), None)
        if row is not None:
            row.set_status(tr("ft_status_cancelled"))
            row.mark_finished()

    def _on_file_offer_decision(self, offer_id: str, from_jid: str,
                                name: str, accept: bool, save_path: str):
        row = self._incoming_transfer_rows.get(("offer", offer_id))
        if accept:
            if row is not None and save_path:
                row._path = save_path
            self._remember_incoming_transfer(
                offer_id, from_jid, save_path, row)
            self._notify_file_offer(from_jid, name, accepted=True)
        elif row is not None:
            row.set_status(tr("ft_status_cancelled"))
            row.mark_finished()
        if accept:
            dlg = self._ensure_transfer_dialog()
            self._place_dialog_over(dlg, self._chat_dialog_parent())
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
        self._client.answer_file_offer(offer_id, accept, save_path)

    def _on_transfer_cancel_requested(self, row) -> None:
        """Cancel an active transfer from its card's button."""
        if row is None:
            return
        if getattr(row, "_pending", False):
            dlg = self._transfer_dialog
            if dlg is not None:
                dlg.remove_pending_row(row)
            return
        if self._client is None:
            return
        if getattr(row, "_direction", "") == "in":
            offer_id = getattr(row, "_offer_id", "")
            if offer_id:
                if getattr(row, "_path", ""):
                    self._client.cancel_file_offer(offer_id)
                else:
                    self._client.answer_file_offer(offer_id, False)
            row.set_status(tr("ft_status_cancelled"))
            row.mark_finished()
            return
        path = getattr(row, "_path", "")
        jid = getattr(row, "_jid", "")
        if path and self._client.cancel_file_transfer(jid, path):
            row.set_status(tr("ft_status_cancelled"))
            row.mark_finished()

    def _notify_file_offer(self, from_jid: str, name: str,
                           accepted: bool) -> None:
        files = getattr(self._config, "files", None)
        if not bool(getattr(files, "download_notifications", True)):
            return
        if accepted:
            self._notify_osd_file(from_jid, name)

    def _show_muc_room_info(self, room: str):
        """Show the room's own vCard (not our occupant's real JID)."""
        self._show_profile(room)

    @staticmethod
    def _correction_target(frm: str, pm_targets) -> str:
        """Conversation key for a correction sender (PMs keep ``room/nick``)."""
        if frm in (pm_targets or {}):
            return frm
        return frm.split("/")[0]

    @staticmethod
    def _correction_sender(target: str, bare: str, direction: str,
                           roster_name) -> str:
        if direction == "outgoing":
            return "Me"
        if target != bare and "/" in target:
            return target.rsplit("/", 1)[-1]
        return roster_name(bare) or bare.split("@")[0]

    def _on_message_corrected(self, frm: str, ref_id: str, body: str, ts,
                              unstyled: bool = False,
                              stable_id: str = "", reply_to: str = "",
                              reply_id: str = "", media: dict | None = None,
                              markup: dict | None = None,
                              direction: str = "incoming"):
        """A 1:1/PM message correction (XEP-0308)."""
        target = MainWindow._correction_target(frm, self._pm_targets)
        bare = target.split("/")[0]
        chat = (self._chat_window.get_chat(target)
                or self._chat_window.get_chat(frm))
        applied = bool(chat and chat.edit_message_by_ref(
            ref_id, body, markup=markup))
        self._start_task(self._apply_or_append_correction(
            target, bare, frm, ref_id, body, ts, stable_id, reply_to,
            reply_id, media, markup, direction, applied))

    async def _apply_or_append_correction(self, target: str, bare: str,
                                          frm: str, ref_id: str, body: str,
                                          ts, stable_id: str, reply_to: str,
                                          reply_id: str, media, markup,
                                          direction: str, applied: bool):
        """Apply a correction; if its target is gone, keep it as a new message."""
        from stanza_im.core import history
        replaced = await history.replace_message_async(
            target, ref_id, body, markup=markup)
        if replaced or applied:
            return
        if stable_id and await history.message_exists_async(target, stable_id):
            return
        logger.info("EDIT[orphan-live] jid=%s ref=%s direction=%s -> "
                    "new edited message", target, ref_id, direction)
        sender = MainWindow._correction_sender(
            target, bare, direction, self._roster_name)
        stamp = ts or _current_timestamp()
        await history.store_message_async(
            target, direction, body, timestamp=stamp, sender=sender,
            origin_id=stable_id, message_id=stable_id,
            reply_to=reply_to, reply_id=reply_id, media=media,
            markup=markup, edited=True)
        chat = self._chat_window.get_chat(target)
        if chat is not None:
            chat.add_message(sender=sender, body=body, timestamp=stamp,
                             direction=direction, reply_able_id=stable_id,
                             reply_author=frm, reply_to=reply_to,
                             reply_id=reply_id, media=media, markup=markup,
                             edited=True)
        if direction == "incoming":
            active = (self._chat_area_available()
                      and self._chat_window.current_jid() == target)
            if not active:
                self._bump_unread(target, ts=stamp, ref=stable_id)
                self._refresh_unread_badge(target)
                self._sync_tray_blink()

    def _on_groupchat_message_corrected(self, room: str, ref_id: str,
                                        body: str, ts, unstyled: bool = False,
                                        stable_id: str = "", frm: str = "",
                                        reply_to: str = "",
                                        reply_id: str = "",
                                        media: dict | None = None,
                                        markup: dict | None = None,
                                        archived: bool = False,
                                        msg_id: str = ""):
        """A participant corrected their MUC message (XEP-0308)."""
        nick = frm.split("/", 1)[1] if "/" in frm else ""
        if archived:
            # A join-time replay can deliver the correction before the
            # original is in SQLite.  Keep it in the replay batch and apply it
            # after the originals are stored.
            self._buffer_muc_replay(
                room, nick, body, ts, "", "", stable_id, reply_to,
                reply_id, markup, None, msg_id=msg_id, replace_id=ref_id)
            return
        chat = self._chat_window.get_chat(room)
        applied = bool(chat and chat.edit_message_by_ref(
            ref_id, body, markup=markup))
        self._start_task(self._apply_or_append_muc_correction(
            room, ref_id, body, ts, stable_id, frm, nick, reply_to,
            reply_id, media, markup, applied, msg_id=msg_id))

    async def _apply_or_append_muc_correction(self, room: str, ref_id: str,
                                              body: str, ts, stable_id: str,
                                              frm: str, nick: str,
                                              reply_to: str, reply_id: str,
                                              media, markup, applied: bool,
                                              msg_id: str = ""):
        from stanza_im.core import history
        replaced = await history.replace_message_async(
            room, ref_id, body, markup=markup)
        if replaced or applied:
            return
        if stable_id and await history.message_exists_async(room, stable_id):
            return
        logger.info("EDIT[orphan-live] room=%s ref=%s -> new edited message",
                    room, ref_id)
        self_nick = self._muc_self_nicks.get(room, "")
        own = bool(nick and self_nick and nick == self_nick)
        direction = "outgoing" if own else "incoming"
        sender = "Me" if own else (nick or room)
        stamp = ts or _current_timestamp()
        await history.store_message_async(
            room, direction, body, timestamp=stamp, sender=sender,
            origin_id=stable_id, message_id=msg_id or stable_id,
            reply_to=reply_to, reply_id=reply_id, media=media,
            markup=markup, edited=True)
        chat = self._chat_window.get_chat(room)
        if chat is not None:
            chat.add_message(sender=sender, body=body, timestamp=stamp,
                             direction=direction, reply_able_id=stable_id,
                             reply_author=frm, reply_to=reply_to,
                             reply_id=reply_id, media=media, markup=markup,
                             edited=True)
        if not own and self_nick:
            active = (self._chat_area_available()
                      and self._chat_window.current_jid() == room)
            if not active:
                mention = mentions_nick(body, self_nick)
                self._bump_unread(room, mention=mention, ts=stamp,
                                  ref=stable_id)
                self._refresh_unread_badge(room)
                if mention:
                    self._note_unread_mention(room, stable_id)
                self._sync_tray_blink()

    # ── XEP-0444 Message Reactions ────────────────────────────────

    def _recent_emoji(self) -> list[str]:
        try:
            return [str(e) for e in (self._config.emoji.recent or []) if e]
        except (AttributeError, TypeError):
            return []

    def _remember_emoji(self, emoji: str) -> None:
        recent = [e for e in self._recent_emoji() if e != emoji]
        recent.insert(0, emoji)
        try:
            self._config.emoji.recent = recent[:24]
            self._config.save()
        except Exception:
            logger.debug("Could not persist emoji recent list",
                         exc_info=True)

    def _my_reaction_keys(self, jid: str) -> set[str]:
        """Keys identifying our own reactions for *jid* (occupant-id/nick/JID)."""
        keys: set[str] = set()
        if jid in self._muc_self_nicks:
            nick = self._muc_self_nicks.get(jid, "")
            if nick:
                keys.add(nick)
            info = self._muc_users.get(jid, {}).get(nick, {})
            occ = str(info.get("occupant_id") or "")
            if occ:
                keys.add(occ)
        else:
            keys.add("Me")
        return keys

    def _reaction_state(self, jid: str, ref_id: str) -> list[dict]:
        """The stored reaction entries for a message (from the open tab)."""
        chat = self._chat_window.get_chat(jid)
        if chat is None:
            return []
        for entry in list(chat._messages) + list(chat._history):
            if (str(entry.get("message_id") or "") == ref_id
                    or str(chat._reply_target_id(entry) or "") == ref_id):
                return list(entry.get("reactions") or [])
        return []

    def _on_reaction_requested(self, jid: str, ref_id: str, x: int = 0,
                               y: int = 0, w: int = 0, h: int = 0) -> None:
        from stanza_im.ui.emoji_picker_dialog import EmojiPickerDialog
        my_keys = self._my_reaction_keys(jid)
        existing = self._reaction_state(jid, ref_id)
        can_remove = any(
            (item.get("occupant_id") or item.get("by")) in my_keys
            for item in existing)
        parent = self._chat_dialog_parent()
        dlg = EmojiPickerDialog(self._recent_emoji(), can_remove=can_remove,
                                parent=parent)
        dlg.setWindowFlags(
            QtCore.Qt.WindowType.Popup | QtCore.Qt.WindowType.FramelessWindowHint)
        dlg.emoji_chosen.connect(
            lambda emoji: self._apply_reaction(jid, ref_id, emoji))
        dlg.remove_requested.connect(
            lambda: (dlg.reject(), self._unreact_all(jid, ref_id)))
        # Re-anchor on every show/resize: the dialog's real size settles only
        # after show(), so a one-shot move would leave a fixed gap to the button.
        dlg.reposition = lambda: self._place_popup_above(dlg, x, y, w, h)
        dlg.adjustSize()
        self._place_popup_above(dlg, x, y, w, h)
        dlg.show()
        QtCore.QTimer.singleShot(
            200, lambda: self._log_popup_actual(dlg, jid, x, y, w, h))

    def _on_emoji_picker_requested(self, jid: str, x: int = 0, y: int = 0,
                                   w: int = 0, h: int = 0) -> None:
        """Open the reaction-style emoji picker for a unicode-smiley chat."""
        from stanza_im.ui.emoji_picker_dialog import EmojiPickerDialog
        dlg = EmojiPickerDialog(self._recent_emoji(),
                                parent=self._chat_dialog_parent())
        dlg.setWindowFlags(
            QtCore.Qt.WindowType.Popup | QtCore.Qt.WindowType.FramelessWindowHint)
        dlg.emoji_chosen.connect(
            lambda emoji: self._insert_chat_emoji(jid, emoji))
        dlg.reposition = lambda: self._place_popup_above(dlg, x, y, w, h)
        dlg.adjustSize()
        self._place_popup_above(dlg, x, y, w, h)
        dlg.show()
        QtCore.QTimer.singleShot(
            200, lambda: self._log_popup_actual(dlg, jid, x, y, w, h))

    def _insert_chat_emoji(self, jid: str, emoji: str) -> None:
        """Insert *emoji* into the open chat of *jid* and remember it."""
        if not emoji:
            return
        self._remember_emoji(emoji)
        chat_window = getattr(self, "_chat_window", None)
        chat = chat_window.get_chat(jid) if chat_window is not None else None
        if chat is not None:
            chat.insert_smiley(emoji)

    def _apply_reaction(self, jid: str, ref_id: str, emoji: str) -> None:
        """Add *emoji* to our reaction set of the message *ref_id*."""
        if self._client is None or not ref_id or not emoji:
            return
        my_keys = self._my_reaction_keys(jid)
        entries = self._reaction_state(jid, ref_id)
        current = self._our_emojis(entries, my_keys)
        if emoji not in current:
            current.append(emoji)
        self._remember_emoji(emoji)
        self._send_reactions(jid, ref_id, current)

    def _on_reaction_like_requested(self, jid: str, ref_id: str,
                                    emoji: str) -> None:
        """A foreign reaction chip was clicked: add the same emoji from us."""
        self._apply_reaction(jid, ref_id, emoji)

    def _on_unreaction_requested(self, jid: str, ref_id: str,
                                 emoji: str) -> None:
        """Remove *emoji* from our reaction set of the message *ref_id*."""
        if self._client is None or not ref_id or not emoji:
            return
        my_keys = self._my_reaction_keys(jid)
        entries = self._reaction_state(jid, ref_id)
        current = [e for e in self._our_emojis(entries, my_keys) if e != emoji]
        logger.debug("REACT[on_unreact] jid=%s ref=%r emoji=%r keys=%r "
                     "entries=%r current=%r",
                     jid, ref_id, emoji, my_keys, entries, current)
        self._send_reactions(jid, ref_id, current)

    def _unreact_all(self, jid: str, ref_id: str) -> None:
        self._send_reactions(jid, ref_id, [])

    def _on_reactions_list_requested(self, jid: str, ref_id: str) -> None:
        """Show every reaction of a message in a flat newest-first list."""
        if not ref_id:
            return
        from stanza_im.ui.reactions_list_dialog import ReactionsListDialog
        from stanza_im.include.utils import ts_to_time
        rows: list[dict] = []
        for item in self._reaction_state(jid, ref_id):
            who = str(item.get("by") or item.get("occupant_id") or "")
            at = str(item.get("at") or "")
            for emoji in (item.get("emojis") or []):
                rows.append({
                    "emoji": str(emoji),
                    "who": who,
                    "at": ts_to_time(at) if at else "",
                })
        dlg = ReactionsListDialog(rows, self._chat_dialog_parent())
        self._place_dialog_over(dlg, self._chat_dialog_parent())
        dlg.show()

    @staticmethod
    def _our_emojis(entries: list[dict], my_keys: set[str]) -> list[str]:
        for item in entries:
            key = item.get("occupant_id") or item.get("by")
            if key in my_keys:
                return [str(e) for e in (item.get("emojis") or [])]
        return []

    def _send_reactions(self, jid: str, ref_id: str,
                        emojis: list[str]) -> None:
        self._client.send_reactions(jid, ref_id, emojis)
        # Local echo: the server never echoes our own resource's reaction in a
        # 1:1 chat; in a MUC the room echo will update it, but reflecting at
        # once keeps the UI responsive.
        key = self._muc_self_nicks.get(jid) or "Me"
        occ = ""
        if jid in self._muc_self_nicks:
            info = self._muc_users.get(jid, {}).get(
                self._muc_self_nicks.get(jid, ""), {})
            occ = str(info.get("occupant_id") or "")
        self._start_task(self._store_reactions(
            jid, ref_id, key, emojis, occ))

    async def _store_reactions(self, jid: str, ref_id: str, by: str,
                               emojis: list[str], occupant_id: str = "") -> None:
        from stanza_im.core import history
        before = await history.reactions_async(jid, ref_id)
        old_size = len(self._reactor_set(before, by, occupant_id))
        await history.set_reactions_async(
            jid, ref_id, by, emojis,
            at=time.strftime("%Y-%m-%dT%H:%M:%S"),
            occupant_id=occupant_id)
        await self._refresh_reactions(jid, ref_id)
        self._note_reaction_delta(
            jid, ref_id, by, occupant_id, old_size, len(emojis))

    @staticmethod
    def _reactor_set(entries: list[dict], by: str,
                     occupant_id: str) -> list[str]:
        """The emoji set a given reactor already had on a message."""
        for item in entries or []:
            if occupant_id and item.get("occupant_id") == occupant_id:
                return [str(e) for e in (item.get("emojis") or [])]
            if not occupant_id and item.get("by") == by:
                return [str(e) for e in (item.get("emojis") or [])]
        return []

    def _reaction_is_mine(self, jid: str, by: str,
                          occupant_id: str) -> bool:
        """True when the reacting resource is one of our own."""
        if jid in self._muc_self_nicks:
            self_nick = self._muc_self_nicks.get(jid, "")
            mine_occ = str(self._muc_users.get(jid, {}).get(
                self_nick, {}).get("occupant_id", ""))
            if occupant_id and mine_occ:
                return occupant_id == mine_occ
            return bool(self_nick) and by == self_nick
        if by == "Me":
            return True
        if self._client is not None:
            return by.split("/")[0] == self._client.jid_str
        return False

    def _is_own_message(self, jid: str, ref_id: str) -> bool:
        """True when the reacted message was sent by us."""
        from stanza_im.core import history
        entry = history.entry_by_ref(jid, ref_id)
        if not entry:
            return False
        if entry.get("direction") == "outgoing":
            return True
        if jid in self._muc_self_nicks:
            return entry.get("sender") == self._muc_self_nicks.get(jid)
        return False

    def _note_reaction_delta(self, jid: str, ref_id: str, by: str,
                             occupant_id: str, old_size: int,
                             new_size: int) -> None:
        """Count reactions others put on our own messages (or took back)."""
        delta = int(new_size) - int(old_size)
        if delta == 0:
            return
        if self._reaction_is_mine(jid, by, occupant_id):
            return
        if not self._is_own_message(jid, ref_id):
            return
        chat_window = getattr(self, "_chat_window", None)
        chat = chat_window.get_chat(jid) if chat_window is not None else None
        if chat is not None and chat.is_ref_visible(ref_id):
            # The user can already see the reaction; nothing to jump to.
            pending = self._reaction_pending.get(jid)
            if pending and ref_id in pending:
                pending.pop(ref_id, None)
                if not pending:
                    self._reaction_pending.pop(jid, None)
                self._push_reaction_pending(jid)
            return
        pending = self._reaction_pending.setdefault(jid, {})
        value = pending.get(ref_id, 0) + delta
        if value <= 0:
            pending.pop(ref_id, None)
            if not pending:
                self._reaction_pending.pop(jid, None)
        else:
            pending[ref_id] = value
        self._push_reaction_pending(jid)

    def _clear_visible_reactions(self, jid: str) -> None:
        """Forget pending reactions whose own messages are now on screen."""
        pending = self.__dict__.get("_reaction_pending", {}).get(jid)
        if not pending:
            return
        chat_window = self.__dict__.get("_chat_window")
        chat = chat_window.get_chat(jid) if chat_window is not None else None
        if chat is None:
            return
        removed = chat.clear_visible_reaction_refs(pending)
        if not removed:
            return
        for ref in removed:
            pending.pop(ref, None)
        if not pending:
            self._reaction_pending.pop(jid, None)
        logger.debug("REACT[visible] jid=%s cleared=%s", jid, removed)
        self._push_reaction_pending(jid)

    def _push_reaction_pending(self, jid: str) -> None:
        try:
            self._chat_window.set_reaction_pending(
                jid, self._reaction_pending.get(jid, {}))
        except (AttributeError, RuntimeError):
            pass

    def _on_reaction_seen(self, jid: str, ref: str, count: int) -> None:
        """The heart button jumped to *ref*; forget its pending reactions."""
        pending = self._reaction_pending.get(jid)
        if not pending:
            return
        pending.pop(ref, None)
        if not pending:
            self._reaction_pending.pop(jid, None)
        self._push_reaction_pending(jid)

    def _on_message_reactions(self, frm: str, target_id: str,
                              emojis: list[str]) -> None:
        """A 1:1 reaction arrived (XEP-0444)."""
        bare = frm.split("/")[0]
        by = "Me" if (self._client and bare == self._client.jid_str) else bare
        self._start_task(self._store_reactions(bare, target_id, by, emojis))

    def _on_groupchat_message_reactions(self, room: str, nick: str, frm: str,
                                        target_id: str, emojis: list[str],
                                        occupant_id: str = "") -> None:
        """A MUC reaction arrived (XEP-0444)."""
        if nick == self._muc_self_nicks.get(room):
            occ = occupant_id or str(
                self._muc_users.get(room, {}).get(nick, {}).get(
                    "occupant_id", ""))
            self._start_task(self._store_reactions(
                room, target_id, nick, emojis, occ))
            return
        self._start_task(self._store_reactions(
            room, target_id, nick, emojis, occupant_id))

    async def _refresh_reactions(self, jid: str, ref_id: str) -> None:
        from stanza_im.core import history
        entries = await history.reactions_async(jid, ref_id)
        self._chat_window.update_reactions(jid, ref_id, entries)

    # ── XEP-0424 Message Retraction ───────────────────────────────

    def _on_message_retract_send(self, jid: str, ref_id: str):
        """We retracted one of our own messages (menu item / inline ✕)."""
        if self._client is None or not ref_id:
            return
        self._client.send_retraction(jid, ref_id)
        chat = self._chat_window.get_chat(jid)
        if chat:
            chat.retract_message_by_ref(ref_id)
        from stanza_im.core import history
        self._start_task(history.retract_message_async(jid, ref_id))

    def _on_message_moderate_send(self, room: str, ref_id: str,
                                  reason: str = ""):
        """We retracted another participant's message (XEP-0425)."""
        if self._client is None or not room or not ref_id:
            return
        self._start_task(
            self._client.moderate_message(room, ref_id, reason))

    def _on_moderation_failed(self, room: str, ref_id: str, error: str = ""):
        """A XEP-0425 moderation request was rejected by the room."""
        logger.warning("Moderation of %s in %s failed: %s", ref_id, room, error)
        self._tray.show_message(APP_NAME, tr("moderate_failed"))

    def _apply_retraction(self, jid: str, ref_id: str, sender: str = "",
                          own: bool = False, moderated: bool = False,
                          moderator: str = "", reason: str = ""):
        marker = False
        if not own:
            if moderated:
                marker = not bool(getattr(self._config.chat,
                                          "allow_moderation", True))
            else:
                marker = not bool(getattr(self._config.chat,
                                          "allow_incoming_deletions", True))
        chat = self._chat_window.get_chat(jid)
        if chat:
            chat.retract_message_by_ref(ref_id, marker=marker,
                                        from_sender=sender,
                                        moderator=moderator, reason=reason)
        from stanza_im.core import history
        self._start_task(history.retract_message_async(
            jid, ref_id, marker, sender, reason, moderator))

    def _on_message_retracted(self, frm: str, ref_id: str):
        """A 1:1 retraction arrived (XEP-0424)."""
        room, sep, nick = frm.partition("/")
        if sep and self._client and room in self._client.groupchats:
            # Private MUC message: resolve the private chat target.
            info = self._participant_info(room, nick)
            real = info.get("real_jid")
            target = (real.split("/")[0] if isinstance(real, str) and real
                      else frm)
            self._apply_retraction(target, ref_id, sender=nick)
            return
        self._apply_retraction(room, ref_id, sender=room)

    def _on_message_retracted_own(self, jid: str, ref_id: str):
        """Our own retraction sent from another of our resources."""
        self._apply_retraction(jid, ref_id, own=True)

    def _on_groupchat_message_retracted(self, room: str, nick: str,
                                        frm: str = "", ref_id: str = "",
                                        moderator: str = "",
                                        reason: str = "",
                                        moderated: bool = False):
        """A participant retracted their MUC message (XEP-0424/0425)."""
        own = bool(nick) and nick == self._muc_self_nicks.get(room)
        moderated = bool(moderated or moderator or reason)
        self._apply_retraction(room, ref_id, sender="" if own else nick,
                               own=own, moderated=moderated,
                               moderator=moderator, reason=reason)

    def _participant_info(self, room: str, nick: str) -> dict:
        return self._muc_users.get(room, {}).get(nick, {})

    def _on_muc_participant_clicked(self, room: str, nick: str):
        # The occupant identity is the conversation key in every room type.
        target = f"{room}/{nick}"
        # Before the open: focusing the tab clears the counters, so the stored
        # read anchor of an unread private chat is captured by ``_focus_chat``
        # itself (the tab_focused handler is suppressed while opening).
        self._opening_chat = True
        try:
            chat = self._chat_window.open_chat(target, nick)
        finally:
            self._opening_chat = False
        self._apply_pm_presence(target, room, nick, chat)
        self._apply_call_support(target)
        self._focus_chat(target, chat)

    def _on_muc_participant_context(self, room: str, nick: str, pos):
        info = self._participant_info(room, nick)
        raw_real_jid = info.get("real_jid")
        real_jid = (raw_real_jid.split("/", 1)[0]
                    if isinstance(raw_real_jid, str) else "")
        own = self._participant_info(room, self._muc_self_nicks.get(room, ""))
        can_manage = (own.get("role") == "moderator"
                      or own.get("affiliation") in ("admin", "owner"))

        menu = QtWidgets.QMenu(self)
        profile = menu.addAction(self._menu_icon("v-card-48.svg"),
                                 tr("muc_user_view_vcard"))
        profile.triggered.connect(
            lambda: self._show_muc_participant_profile(room, nick, real_jid))
        command = menu.addAction(self._menu_icon("exec.png"),
                                 tr("muc_user_execute_command"))
        command.triggered.connect(
            lambda: self._muc_user_command(room, nick))
        if real_jid:
            self._build_invite_menu(menu, real_jid, exclude_room=room)
        menu.addSeparator()
        current_role = str(info.get("role") or "")
        roles = menu.addMenu(tr("muc_user_change_role"))
        for role in ("visitor", "participant", "moderator"):
            action = roles.addAction(tr(f"muc_role_{role}"))
            action.setCheckable(True)
            action.setChecked(role == current_role)
            action.setEnabled(can_manage)
            action.triggered.connect(
                lambda checked=False, value=role:
                self._change_muc_role(room, nick, value))
        # «Изменить ранг» (affiliation): per-JID, so it needs the real JID and
        # owner/admin rights (owner may set owner/admin; admin only member/
        # outcast/none).
        own_aff = self._muc_affiliation(room)
        current_aff = str(info.get("affiliation") or "")
        ranks = menu.addMenu(tr("muc_user_change_affiliation"))
        for aff in ("owner", "admin", "member", "outcast", "none"):
            action = ranks.addAction(tr(f"muc_affiliation_{aff}"))
            action.setCheckable(True)
            action.setChecked(aff == current_aff)
            action.setEnabled(bool(real_jid) and (
                own_aff == "owner"
                or (own_aff == "admin" and aff in ("member", "outcast",
                                                   "none"))))
            action.triggered.connect(
                lambda checked=False, value=aff:
                self._change_muc_affiliation(room, real_jid, value))
        can_hats = self._muc_affiliation(room) in ("owner", "admin")
        hats_menu = menu.addMenu(tr("muc_user_hats"))
        assign = hats_menu.addAction(tr("hats_assign"))
        assign.setEnabled(can_hats)
        assign.triggered.connect(
            lambda: self._show_hat_assign(room, nick))
        unassign = hats_menu.addAction(tr("hats_unassign"))
        unassign.setEnabled(can_hats)
        unassign.triggered.connect(
            lambda: self._show_hat_unassign(room, nick))
        menu.exec(pos)

    def _show_muc_participant_profile(self, room: str, nick: str,
                                      real_jid: str):
        target = real_jid or f"{room}/{nick}"
        self._vcard_muc_ctx[target] = True
        self._show_profile(target)

    def _muc_user_command(self, room: str, nick: str):
        chat = self._chat_window.get_chat(room)
        if chat:
            from stanza_im.include.utils import format_time
            chat.add_status(tr("muc_user_command_unavailable"), format_time())

    def _change_muc_role(self, room: str, nick: str, role: str):
        if not self._client:
            return
        self._client.set_muc_role(room, nick, role)

    def _change_muc_affiliation(self, room: str, jid: str, affiliation: str):
        if not self._client or not jid:
            return
        self._start_task(self._client.muc_set_affiliation(
            room, jid, affiliation))

    # ── XEP-0317 Hats ─────────────────────────────────────────────

    @staticmethod
    def _participant_real_jid(info: dict) -> str:
        raw = info.get("real_jid")
        if isinstance(raw, str) and "@" in raw:
            return raw.split("/", 1)[0].strip()
        return ""

    def _hats_participants(self, room: str) -> list[dict]:
        out = []
        for nick, info in self._muc_users.get(room, {}).items():
            out.append({"nick": nick,
                        "jid": self._participant_real_jid(info)})
        out.sort(key=lambda p: p["nick"].lower())
        return out

    def _notify_hats(self, message: str) -> None:
        self._tray.show_message(APP_NAME, message)

    def _show_hat_assign(self, room: str, nick: str):
        if self._muc_affiliation(room) not in ("owner", "admin"):
            return
        jid = self._participant_real_jid(self._participant_info(room, nick))
        if not jid:
            self._notify_hats(tr("hats_no_real_jid"))
            return
        self._start_task(self._prepare_hat_assign(room, jid))

    async def _prepare_hat_assign(self, room: str, jid: str):
        if self._client is None:
            return
        try:
            if not await self._client.room_supports_hats(room):
                self._notify_hats(tr("hats_unsupported"))
                return
            hats = await self._client.hats_list(room)
        except Exception as exc:
            self._notify_hats(tr("hats_error", error=str(exc)))
            return
        if not hats:
            self._notify_hats(tr("hats_no_hats"))
            return
        from stanza_im.ui.hats_dialog import HatAssignDialog
        dialog = HatAssignDialog(hats, self._hats_participants(room),
                                 preselect=[jid],
                                 parent=self._chat_dialog_parent())
        dialog.accepted.connect(lambda: self._start_task(
            self._assign_hats(room, dialog.hat_uri(), dialog.jids())))
        self._hats_assign_dialogs[room] = dialog
        dialog.finished.connect(
            lambda *_, r=room: self._hats_assign_dialogs.pop(r, None))
        self._place_dialog_over(dialog, self._chat_dialog_parent())
        dialog.show()

    async def _assign_hats(self, room: str, uri: str, jids: list[str]):
        if self._client is None or not uri:
            return
        for jid in jids:
            try:
                await self._client.hats_assign(room, jid, uri)
            except Exception as exc:
                self._notify_hats(tr("hats_error", error=str(exc)))

    def _show_hat_unassign(self, room: str, nick: str):
        if self._muc_affiliation(room) not in ("owner", "admin"):
            return
        info = self._participant_info(room, nick)
        jid = self._participant_real_jid(info)
        hats = info.get("hats") or []
        if not jid:
            self._notify_hats(tr("hats_no_real_jid"))
            return
        if not hats:
            self._notify_hats(tr("hats_user_none", nick=nick))
            return
        from stanza_im.ui.hats_dialog import HatUnassignDialog
        dialog = HatUnassignDialog(hats, nick,
                                   parent=self._chat_dialog_parent())

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            hat = dialog.hat()
            if not hat:
                return
            answer = QtWidgets.QMessageBox.question(
                self, tr("hats_unassign_title"),
                tr("hats_confirm_unassign", title=hat.get("title") or "",
                   user=nick))
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return
            self._start_task(
                self._unassign_hat(room, jid, hat.get("uri") or ""))
        show_modeless(dialog, finished)

    async def _unassign_hat(self, room: str, jid: str, uri: str):
        if self._client is None or not uri:
            return
        try:
            await self._client.hats_unassign(room, jid, uri)
        except Exception as exc:
            self._notify_hats(tr("hats_error", error=str(exc)))

    # ── XEP-0249 conference invitations ───────────────────────────

    def _joined_conferences(self) -> list[str]:
        """The rooms we are currently in, sorted by display name."""
        return sorted(self._muc_self_nicks,
                      key=lambda room: self._muc_display_name(room).casefold())

    def _build_invite_menu(self, parent, target_jid: str, exclude_room: str = ""):
        """Build the "Invite to" submenu; ``None`` when there is nothing to offer."""
        if not self._client or not target_jid:
            return None
        rooms = [room for room in self._joined_conferences()
                 if room != exclude_room]
        if not rooms:
            return None
        submenu = parent.addMenu(self._menu_icon("add-user.svg"),
                                 tr("ctx_invite_to"))
        for room in rooms:
            action = submenu.addAction(self._menu_icon("muc.svg"),
                                       self._muc_display_name(room))
            action.triggered.connect(
                lambda checked=False, r=room, t=target_jid:
                self._invite_to_conference(t, r))
        return submenu

    def _invite_to_conference(self, target_jid: str, room: str) -> None:
        """Send a XEP-0249 invitation to *target_jid* for *room*."""
        if not self._client or not target_jid or not room:
            return
        groupchats = getattr(self._client, "groupchats", None) or {}
        groupchat = groupchats.get(room)
        password = getattr(groupchat, "password", "") if groupchat else ""
        self._client.send_muc_invite(
            target_jid, room, reason=tr("muc_invite_default_reason"),
            password=password)
        self._tray.show_message(
            APP_NAME,
            tr("muc_invite_sent", room=self._muc_display_name(room)))

    def _transport_invite_bare(self, value: str) -> str:
        return str(value or "").split("/", 1)[0].strip().lower()

    def _is_transport_invite(self, inviter: str, room: str) -> bool:
        """Whether an invitation came from an added transport/gateway."""
        bare = self._transport_invite_bare(inviter)
        transports = {
            self._transport_invite_bare(jid)
            for jid in (set(getattr(self, "_transport_jids", set()))
                        | set(getattr(self, "_session_transports", set())))
        }
        if bare and bare in transports:
            return True
        domain = room.split("@", 1)[1].lower() if "@" in room else ""
        if domain:
            for jid in transports:
                if jid and (jid == domain or jid.endswith("." + domain)):
                    return True
            # A service/transport JID has no local part; a room on that
            # domain is also a transport room (e.g. group-…@tg…).
            if domain in transports:
                return True
        return bool(bare and "@" not in bare)

    def _push_transport_invite(self, inviter: str, room: str,
                               password: str, reason: str) -> None:
        item = self._insert_event_item(QtWidgets.QListWidgetItem())
        nick = self._client.jid_str.split("@", 1)[0] if self._client else ""
        widget = _TransportInviteRow(
            room, inviter, reason, password, nick, self._events_list)
        widget.join_requested.connect(self._on_transport_invite_join)
        item.setSizeHint(widget.sizeHint())
        self._events_list.setItemWidget(item, widget)
        self._bump_event_unread()

    def _on_transport_invite_join(self, room: str, password: str,
                                  nick: str) -> None:
        if room:
            self._join_muc(room, nick or "", password=password or "")

    def _on_muc_invite_received(self, inviter: str, room: str, password: str,
                                reason: str) -> None:
        """A MUC invitation arrived — events, OSD+prompt, or hidden."""
        chat_cfg = getattr(getattr(self, "_config", None), "chat", None)
        mode = str(getattr(chat_cfg, "transport_invite_display", "events")
                   or "events")
        if self._is_transport_invite(inviter, room):
            if mode == "ignore":
                logger.debug("Transport invitation ignored: %s -> %s",
                             inviter, room)
                return
            if mode == "events":
                self._push_transport_invite(inviter, room, password, reason)
                return
        from stanza_im.ui.conference_dialog import IncomingInviteDialog
        label = self._muc_invite_inviter_label(room, inviter)
        self._notify_osd_invite(label, room)
        nick = self._client.jid_str.split("@", 1)[0] if self._client else ""
        dlg = IncomingInviteDialog(label, room, reason, nick, self)

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            self._join_muc(room, dlg.nick(), password)
        show_modeless(dlg, finished)

    def _notify_osd_invite(self, label: str, room: str) -> None:
        """An OSD notification for an incoming conference invitation."""
        if label:
            body = tr("muc_invite_received_text", inviter=label, room=room)
        else:
            body = tr("muc_invite_received_unknown", room=room)
        self._osd.show(self._menu_icon("muc.svg"),
                       tr("muc_invite_received_title"), self._osd_body(body))

    def _muc_invite_inviter_label(self, room: str, inviter: str) -> str:
        """A ``"nick (jid)"`` label for an invitation's inviter, or "".

        The inviter's JID comes from the invitation itself; the nick is looked
        up in the room's occupant list (a co-occupant) and falls back to the
        XMPP roster name.  An empty *inviter* means the room relayed the
        invitation without naming one.
        """
        if not inviter:
            return ""
        jid = inviter.split("/", 1)[0]
        nick = ""
        for info in self._muc_users.get(room, {}).values():
            real = info.get("real_jid", "")
            if real and real.split("/", 1)[0] == jid:
                nick = info.get("nick", "")
                break
        if not nick:
            nick = self._roster_name(jid)
        if nick and nick != jid:
            return f"{nick} ({jid})"
        return jid

    # ── Status ────────────────────────────────────────────────────

    def _typing_chat_name(self, jid: str) -> str:
        """Display name for a typing target (1:1 JID or conference PM key)."""
        if "/" in jid:
            room, _sep, nick = jid.partition("/")
            info = self.__dict__.get("_muc_users", {}).get(room, {}).get(nick)
            if info:
                return str(info.get("nick") or nick)
            if jid in self.__dict__.get("_pm_targets", {}):
                return nick or room
            return nick or self._roster_name(room) or room
        return self._roster_name(jid) or jid.split("@")[0]

    def _on_typing(self, jid: str, is_typing: bool):
        """A contact started/stopped composing (XEP-0085)."""
        if not self._config.privacy.send_typing_notifications:
            return
        chat = self._chat_window.get_chat(jid)
        if chat:
            chat.set_typing(self._typing_chat_name(jid), is_typing)
        if not is_typing:
            self._typing_osd_seen.discard(jid)
            return
        if jid in self._typing_osd_seen:
            logger.debug("OSD[typing-skip] jid=%s", jid)
            return
        if self._maybe_osd_typing(jid):
            self._typing_osd_seen.add(jid)
            logger.debug("OSD[typing] jid=%s", jid)

    def _on_typing_local(self, jid: str, is_typing: bool):
        if self._client:
            self._client.send_chat_state(jid, "composing" if is_typing else "paused")

    def _on_chat_activity(self, jid: str, state: str):
        if self._client:
            self._client.send_chat_state(jid, state)

    def _on_chatstate_received(self, jid: str, state: str):
        if self._config.privacy.send_typing_notifications:
            chat = self._chat_window.get_chat(jid)
            if chat:
                chat.set_typing(self._typing_chat_name(jid),
                                state == "composing")
        if state in ("paused", "active", "inactive", "gone"):
            self._typing_osd_seen.discard(jid)
        if state in ("active", "inactive", "gone"):
            self._chat_window.set_remote_activity(jid, state)
        logger.debug("Chat state from %s: %s", jid, state)

    def _on_receipt_delivered(self, jid: str, message_id: str = ""):
        if not self._config.chat.show_receipts:
            return
        from stanza_im.include.utils import format_time
        chat = self._chat_window.get_chat(jid)
        if chat:
            chat.mark_delivered(message_id)

    def _on_chat_marker_displayed(self, sender: str, message_id: str = ""):
        """Apply a XEP-0333 displayed marker as a session-only read eye."""
        if not self._config.chat.show_receipts or not message_id:
            return
        sender = str(sender or "")
        if not sender:
            return
        bare, _sep, resource = sender.partition("/")
        target = bare
        viewer = resource or self._roster_name(bare) or bare
        # A room PM is keyed by room/nick; prefer that open conversation over
        # the room itself when the marker names the occupant directly.
        if sender in self._pm_targets and self._chat_window.get_chat(sender):
            target = sender
            pm = self._pm_targets.get(sender) or ("", "")
            viewer = resource or pm[1] or viewer
        elif (bare in self._muc_self_nicks
              or self._is_conference_jid(bare)):
            target = bare
            viewer = resource or self._roster_name(bare) or bare
        else:
            target = bare
            viewer = self._roster_name(bare) or resource or bare
        chat = self._chat_window.get_chat(target)
        if chat is not None:
            chat.mark_message_read(message_id, viewer)

    # ── OSD helpers ─────────────────────────────────────────────

    @staticmethod
    def _osd_body(text, limit: int = 180) -> str:
        text = " ".join((text or "").split())
        if len(text) > limit:
            text = text[:limit] + "…"
        return text

    def _osd_for(self, jid) -> bool:
        """True when the app is not focused on *jid*'s chat.

        The chat window may stay visible while the roster (or another app)
        is active, so gate on the actual active window, not mere visibility.
        """
        return not (self._chat_area_active()
                    and self._chat_window.current_jid() == jid)

    def _osd_click(self, jid, nick: str = ""):
        # During an anchor animation the same OSD could be clicked again; do
        # not restart the opening/anchor, only bring the chat forward.
        chat = self._chat_window.get_chat(jid)
        if self._chat_window.current_jid() == jid:
            self._raise_chat_area()
            logger.debug("OSD[click] jid=%s already-current", jid)
            QtCore.QTimer.singleShot(
                0, lambda key=jid: self._refresh_visible_state(key))
            return
        if chat is not None and getattr(chat, "_initial_load_done", False):
            # The tab is already open and loaded; activate it without
            # reopening (an anchor restore may still be in flight).
            self._raise_chat_area()
            activate = getattr(self._chat_window, "activate", None)
            if callable(activate) and activate(jid):
                logger.debug("OSD[click] jid=%s activated", jid)
                QtCore.QTimer.singleShot(
                    0, lambda key=jid: self._refresh_visible_state(key))
                return
        logger.debug("OSD[click] jid=%s", jid)
        self._raise_chat_area()
        self._on_contact_open(jid)

    # ── Notification priority (per-contact) ───────────────────────

    def _priority_for(self, jid: str) -> str:
        """The stored priority for *jid* (``"high"``/``"low"``/``""``=normal)."""
        if not jid:
            return ""
        return self._notification_priorities.get(str(jid).split("/", 1)[0], "")

    def _effective_priority(self, jid: str, urgency: str = "") -> str:
        """Priority applied to a message: the user setting over XEP-0131.

        Returns ``"high"``, ``"normal"`` or ``"low"``.  A stored user priority
        always wins; otherwise the SHIM ``Urgency`` header decides (``medium``
        maps to normal).
        """
        stored = self._priority_for(jid)
        if stored in ("high", "low"):
            return stored
        if urgency == "high":
            return "high"
        if urgency == "low":
            return "low"
        return "normal"

    def _set_notification_priority(self, jid: str, priority: str) -> None:
        from stanza_im.core import notification_priorities
        bare = str(jid or "").split("/", 1)[0]
        if not bare:
            return
        if priority in ("high", "low"):
            self._notification_priorities[bare] = priority
        else:
            self._notification_priorities.pop(bare, None)
        try:
            notification_priorities.set(bare, priority)
        except Exception:  # noqa: BLE001
            pass
        self._schedule_priority_publish()
        self._update_priority_sticky()

    def _set_group_priority(self, group: str, priority: str) -> None:
        """Apply *priority* to every contact of *group* (per-contact entries)."""
        from stanza_im.core import notification_priorities
        mapping: dict[str, str] = {}
        for jid in self._group_jids(group):
            bare = str(jid).split("/", 1)[0]
            if not bare:
                continue
            if priority in ("high", "low"):
                self._notification_priorities[bare] = priority
                mapping[bare] = priority
            else:
                self._notification_priorities.pop(bare, None)
                mapping[bare] = ""
        try:
            notification_priorities.set_many(mapping)
        except Exception:  # noqa: BLE001
            pass
        self._schedule_priority_publish()
        self._update_priority_sticky()

    def _schedule_priority_publish(self) -> None:
        if self._priority_publish_pending:
            return
        self._priority_publish_pending = True
        self._start_task(self._publish_notification_priorities())

    async def _publish_notification_priorities(self) -> None:
        try:
            if self._client is None:
                return
            entries = [{"jid": jid, "priority": priority}
                       for jid, priority in self._notification_priorities.items()]
            await self._client.set_notification_priorities(entries)
        except Exception:  # noqa: BLE001
            logger.debug("Notification priority publish failed", exc_info=True)
        finally:
            self._priority_publish_pending = False

    def _refresh_private_pep_state(self) -> None:
        """Refresh own private PEP nodes when the window becomes active."""
        client = self._client
        if client is None:
            return
        now = time.monotonic()
        if now - self._private_pep_refresh_at < 5.0:
            return
        self._private_pep_refresh_at = now
        if (getattr(client.omemo, "available", False)
                and getattr(client.omemo, "alias_sync", False)):
            self._start_task(client.omemo.sync_aliases())
        self._start_task(self._sync_notification_priorities())

    async def _sync_notification_priorities(self) -> None:
        """Merge the server-side priorities into the local map (server wins)."""
        if self._client is None:
            return
        try:
            entries = await self._client.get_notification_priorities()
        except Exception:  # noqa: BLE001
            return
        if entries is None:
            return
        changed = False
        server_jids: set[str] = set()
        for entry in entries:
            jid = str(entry.get("jid") or "").split("/", 1)[0]
            priority = str(entry.get("priority") or "")
            if not jid or priority not in ("high", "low"):
                continue
            server_jids.add(jid)
            if self._notification_priorities.get(jid) != priority:
                self._notification_priorities[jid] = priority
                changed = True
        if changed:
            from stanza_im.core import notification_priorities
            try:
                notification_priorities.save(self._notification_priorities)
            except Exception:  # noqa: BLE001
                pass
            self._update_priority_sticky()
        if set(self._notification_priorities) - server_jids:
            self._schedule_priority_publish()

    def _build_priority_menu(self, parent_menu, jid: str = "",
                             group: str = "") -> None:
        """Add the «Notification priority» submenu for a contact or a group."""
        submenu = parent_menu.addMenu(self._menu_icon("high-priority.svg"),
                                      tr("ctx_priority"))
        if group:
            members = [str(j).split("/", 1)[0] for j in self._group_jids(group)]
            values = {self._priority_for(j) or "normal" for j in members}
            current = values.pop() if len(values) == 1 else ""
        else:
            current = self._priority_for(jid) or "normal"
        for label_key, value in (("priority_high", "high"),
                                 ("priority_normal", "normal"),
                                 ("priority_low", "low")):
            action = submenu.addAction(tr(label_key))
            action.setCheckable(True)
            action.setChecked(current == value)
            if group:
                action.triggered.connect(
                    lambda checked=False, g=group, v=value:
                    self._set_group_priority(g, v))
            else:
                action.triggered.connect(
                    lambda checked=False, j=jid, v=value:
                    self._set_notification_priority(j, v))

    def _build_adhoc_menu(self, parent_menu, jid: str) -> None:
        """Add the «Execute command» submenu for a contact's resources."""
        if self._client is None:
            return
        bare = jid.split("/", 1)[0]
        contact = self._client.get_contact(bare)
        # A server JID (a gateway/transport, no localpart) runs its commands on
        # the bare JID; a resource-keyed command is never valid there.  An empty
        # resource (a bare presence) must not become a "bare/" target either.
        resources = []
        if "@" in bare:
            resources = sorted(r for r in (getattr(contact, "resources", {})
                                           or {}) if r)
        submenu = parent_menu.addMenu(self._menu_icon("exec.png"),
                                      tr("ctx_adhoc_command"))
        if resources:
            for resource in resources:
                target = f"{bare}/{resource}"
                submenu.addAction(
                    resource,
                    lambda checked=False, t=target: self._open_adhoc(t))
        else:
            submenu.addAction(
                tr("adhoc_no_resource"),
                lambda checked=False: self._open_adhoc(bare))

    def _open_adhoc(self, target: str) -> None:
        """Open the ad-hoc command dialog for *target* (non-modal)."""
        if self._client is None:
            return
        from stanza_im.ui.adhoc_dialog import AdhocDialog
        dialog = AdhocDialog(self._client, target, self)
        dialog.setModal(False)
        self._adhoc_dialogs.append(dialog)
        dialog.finished.connect(lambda _r, d=dialog: self._forget_adhoc(d))
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _forget_adhoc(self, dialog) -> None:
        try:
            self._adhoc_dialogs.remove(dialog)
        except ValueError:
            pass
        dialog.deleteLater()

    def _update_priority_sticky(self) -> None:
        """Show/update (or dismiss) the sticky «important messages» OSD."""
        osd = getattr(self, "_osd", None)
        if osd is None:
            return
        cfg = self._config.notifications
        if self._client is None or not cfg.osd_enabled:
            osd.dismiss_sticky("priority")
            return
        total = 0
        chats = 0
        for entry in self._unread_chats.values():
            count = int(entry.get("important", 0) or 0)
            if count > 0:
                total += count
                chats += 1
        if total <= 0:
            osd.dismiss_sticky("priority")
            self._priority_sticky_closed_at = None
            return
        # Respect a manual dismissal: stay hidden until the total grows again.
        closed_at = self._priority_sticky_closed_at
        if closed_at is not None and total <= closed_at:
            return
        self._priority_sticky_closed_at = None
        osd.show_sticky(
            "priority", QtGui.QIcon(find_icon("high-priority.svg")),
            tr("osd_priority_title"), tr("osd_priority_body", n=total, m=chats),
            on_click=self._on_priority_click,
            on_close=self._on_priority_sticky_closed)

    def _on_priority_sticky_closed(self) -> None:
        """Remember the current important total so it stays hidden until growth."""
        total = sum(int(entry.get("important", 0) or 0)
                    for entry in self._unread_chats.values())
        self._priority_sticky_closed_at = total

    def _on_priority_click(self) -> None:
        """Open the first conversation with unread important messages."""
        for key, entry in self._unread_chats.items():
            if int(entry.get("important", 0) or 0) > 0:
                self._osd_click(key)
                return

    def _maybe_osd_message(self, title: str, body: str, jid: str):
        cfg = self._config.notifications
        if not cfg.osd_enabled or not cfg.osd_message or not self._osd_for(jid):
            return
        self._osd.show(QtGui.QIcon(), title, self._osd_body(body),
                       on_click=lambda: self._osd_click(jid))

    def _maybe_osd_typing(self, jid: str) -> bool:
        cfg = self._config.notifications
        if not cfg.osd_enabled or not cfg.osd_typing or not self._osd_for(jid):
            return False
        name = self._typing_chat_name(jid)
        self._osd.show(QtGui.QIcon(), tr("osd_typing_title"),
                       tr("osd_typing", name=name),
                       on_click=lambda: self._osd_click(jid))
        return True

    def _is_own_jid(self, jid: str) -> bool:
        """True when *jid* belongs to the account itself (any resource)."""
        client = self.__dict__.get("_client")
        own = str(getattr(client, "jid_str", "") or "").split("/", 1)[0]
        return bool(own) and str(jid or "").split("/", 1)[0] == own

    def _maybe_osd_status(self, jid: str, new_show: str, old_show: str):
        cfg = self._config.notifications
        mode = getattr(cfg, "osd_status", "available")
        if not cfg.osd_enabled or mode == "never" or old_show == new_show:
            return
        # A status change of our own other client/resource is not a contact
        # event; notify only about other people (the roster self-row and the
        # connection state still update normally).
        if MainWindow._is_own_jid(self, jid):
            return
        if jid not in self._osd_status_seen:
            # First presence of this contact in the session (the server replay):
            # remember it and push the silence window out, so as long as new
            # contacts keep arriving the whole initial sync stays quiet.
            self._osd_status_seen.add(jid)
            self._presence_osd_grace_until = (
                time.monotonic() + _PRESENCE_OSD_TAIL_S)
            return
        # The server replays every contact's presence right after login; stay
        # silent for a short grace window so it is not a burst of OSDs.
        if time.monotonic() < self._presence_osd_grace_until:
            return

        def _available(show: str) -> bool:
            return show in ("online", "chat")

        if mode == "available" and _available(new_show) == _available(old_show):
            return
        name = self._roster_name(jid) or jid.split("@")[0]
        icon = QtGui.QIcon(self._icons.get_status_icon(new_show))
        self._osd.show(
            icon, name,
            tr("status_changed", status=tr(f"status_{new_show}")),
            on_click=lambda: self._osd_click(jid))

    def _maybe_osd_groupchat(self, room: str, nick: str, body: str):
        cfg = self._config.notifications
        mode = getattr(cfg, "osd_conference", "mention")
        if not cfg.osd_enabled or mode == "never" or not self._osd_for(room):
            return
        if mode == "mention":
            me = self._muc_self_nicks.get(room, "")
            if not me or me.lower() not in (body or "").lower():
                return
        title = nick or room
        if mode == "mention":
            title = self._muc_display_name(room) or room
            body = tr("osd_conference_mention", nick=nick, body=self._osd_body(body))
        self._osd.show(QtGui.QIcon(), title, self._osd_body(body),
                       on_click=lambda: self._osd_click(room, nick))

    def _notify_osd_file(self, sender: str, filename: str):
        """Entry point for incoming file-transfer notifications (used by the
        p2p file-transfer code once it is wired to incoming files)."""
        cfg = self._config.notifications
        if not cfg.osd_enabled or not cfg.osd_file:
            return
        self._osd.show(QtGui.QIcon(), sender or tr("osd_file"),
                       tr("osd_file", filename=filename or ""))

    # ── Sound notifications ───────────────────────────────────────

    def _sound_on(self, key: str) -> bool:
        return bool(getattr(self._config.notifications, key, False))

    def _play_sound(self, event: str, if_key: str = "") -> None:
        """Play *event* from the sound theme when the *if_key* option is on."""
        if if_key and not self._sound_on(if_key):
            return
        self._sounds.play(event)

    def _should_open_incoming_tab(self, priority: str) -> bool:
        """Apply ``chat.open_incoming_tab`` to an incoming 1:1/PM message."""
        chat = getattr(self._config, "chat", None)
        mode = getattr(chat, "open_incoming_tab", "except_low") or "except_low"
        if mode == "never":
            return False
        if mode == "except_low":
            return priority != "low"
        return True

    def _priority_sound_allowed(self, priority: str, low_key: str) -> bool:
        """Whether *priority* may play a sound, gated by the low-priority key."""
        return priority != "low" or self._sound_on(low_key)

    def _notify_incoming_message(self, target: str, body: str,
                                 priority: str = "normal") -> None:
        """Play the ``new_message``/``message`` sound for an incoming 1:1/PM.

        ``new_message`` (first message, no open tab) is preferred over
        ``message`` (tab open but not focused); a focused conversation is
        silent.  Must be called *before* the tab is opened/focused.  A
        low-priority contact is silent unless ``sound_low_priority_message``
        is enabled; the actual event is still gated by its parent option.
        """
        if not self._priority_sound_allowed(
                priority, "sound_low_priority_message"):
            return
        active = (self._chat_area_available()
                  and self._chat_window.current_jid() == target)
        if active:
            return
        if self._chat_window.has_chat(target):
            self._play_sound("message", "sound_any_message")
        else:
            self._play_sound("new_message", "sound_first_message")

    def _notify_presence_sound(self, jid: str, old_show: str,
                               new_show: str) -> None:
        """Play contact online/offline on a real transition.

        The first presence per JID after login is the server's initial sync and
        is recorded silently, so a login does not fire a burst of sounds.
        Our own other resources never produce a contact sound.
        """
        if MainWindow._is_own_jid(self, jid):
            return
        if jid not in self._presence_sound_seen:
            self._presence_sound_seen.add(jid)
            return
        if old_show == new_show:
            return
        was_offline = old_show == "offline"
        is_offline = new_show == "offline"
        if was_offline and not is_offline:
            self._play_sound("contact_online", "sound_contact_online")
        elif is_offline and not was_offline:
            self._play_sound("contact_offline", "sound_contact_offline")

    def _set_status_combo(self, show: str):
        """Sync the roster status combo without retriggering presence."""
        idx = self._status_combo.findData(show)
        if idx >= 0 and self._status_combo.currentIndex() != idx:
            self._status_combo.blockSignals(True)
            self._status_combo.setCurrentIndex(idx)
            self._status_combo.blockSignals(False)

    # ── Extended presence (mood / activity) + status message ──────

    def _send_presence(self, show: str) -> bool:
        """Send presence including the stored status message."""
        if not self._client:
            return False
        message = getattr(self._config.status, "message", "") or ""
        # Older/fake clients return None; only an explicit False is a failure.
        return self._client.send_presence(show=show, status=message) is not False

    def _pep_button_icon(self) -> QtGui.QIcon:
        path = pep.default_icon("mood")
        if path:
            return QtGui.QIcon(path)
        return self._menu_icon("edit.png")

    @staticmethod
    def _pep_icon(mapping: dict, key: str, kind: str) -> QtGui.QIcon:
        path = mapping.get(key) or pep.default_icon(kind)
        return QtGui.QIcon(path) if path else QtGui.QIcon()

    def _build_pep_menu(self) -> QtWidgets.QMenu:
        menu = QtWidgets.QMenu(self)
        mood_icons = pep.mood_icons()
        activity_icons = pep.activity_icons()
        self._mood_actions: dict[str, QtGui.QAction] = {}
        self._activity_actions: dict[tuple, QtGui.QAction] = {}
        self._activity_group_menus: dict[str, QtWidgets.QMenu] = {}

        mood_menu = menu.addMenu(self._pep_icon({}, "", "mood"), tr("pep_mood"))
        clear = mood_menu.addAction(self._pep_icon({}, "", "mood"),
                                    tr("pep_none"))
        clear.setCheckable(True)
        clear.triggered.connect(lambda: self._on_set_mood(""))
        self._mood_actions[""] = clear
        mood_menu.addSeparator()
        for key in MOODS:
            if key == "none":
                continue
            action = mood_menu.addAction(
                self._pep_icon(mood_icons, key, "mood"), tr("mood_%s" % key))
            action.setCheckable(True)
            action.triggered.connect(
                lambda checked=False, k=key: self._on_set_mood(k))
            self._mood_actions[key] = action

        activity_menu = menu.addMenu(
            self._pep_icon({}, "", "activity"), tr("pep_activity"))
        clear_act = activity_menu.addAction(
            self._pep_icon({}, "", "activity"), tr("pep_none"))
        clear_act.setCheckable(True)
        clear_act.triggered.connect(lambda: self._on_set_activity("", ""))
        self._activity_actions[("", "")] = clear_act
        activity_menu.addSeparator()
        for group in ACTIVITY_ORDER:
            submenu = activity_menu.addMenu(
                self._pep_icon(activity_icons, group, "activity"),
                tr("activity_group_%s" % group))
            # Highlight the first-level group entry (its icon) too.
            submenu.menuAction().setCheckable(True)
            self._activity_group_menus[group] = submenu
            group_action = submenu.addAction(
                self._pep_icon(activity_icons, group, "activity"),
                tr("activity_group_%s" % group))
            group_action.setCheckable(True)
            group_action.triggered.connect(
                lambda checked=False, g=group: self._on_set_activity(g, ""))
            self._activity_actions[(group, "")] = group_action
            subs = ACTIVITY_GROUPS.get(group, [])
            if subs:
                submenu.addSeparator()
            for sub in subs:
                action = submenu.addAction(
                    self._pep_icon(activity_icons, sub, "activity"),
                    tr("activity_%s" % sub))
                action.setCheckable(True)
                action.triggered.connect(
                    lambda checked=False, g=group, s=sub:
                    self._on_set_activity(g, s))
                self._activity_actions[(group, sub)] = action
        menu.aboutToShow.connect(self._sync_pep_checks)
        return menu

    def _sync_pep_checks(self) -> None:
        """Check the currently active mood/activity (extended status)."""
        mood = getattr(self._config.status, "mood", "") or ""
        for key, action in getattr(self, "_mood_actions", {}).items():
            action.setChecked(key == mood)
        value = getattr(self._config.status, "activity", "") or ""
        group, _, sub = value.partition("/")
        target = (group, sub) if group and sub else (group, "")
        for key, action in getattr(self, "_activity_actions", {}).items():
            action.setChecked(key == target)
        for name, submenu in getattr(self, "_activity_group_menus", {}).items():
            submenu.menuAction().setChecked(name == target[0])

    def _on_set_mood(self, key: str) -> None:
        self._config.status.mood = key or ""
        self._config.save()
        if self._client:
            self._client.publish_mood(key or "")

    def _on_set_activity(self, group: str, sub: str = "") -> None:
        value = f"{group}/{sub}" if group and sub else (group or "")
        self._config.status.activity = value
        self._config.save()
        if self._client:
            self._client.publish_activity(group or "", sub or "")

    def _on_edit_status_message(self) -> None:
        from stanza_im.ui.status_message_dialog import StatusMessageDialog
        current = getattr(self._config.status, "message", "") or ""
        dlg = StatusMessageDialog(current, self)

        def finished(result: int):
            if result != QtWidgets.QDialog.DialogCode.Accepted:
                return
            self._config.status.message = dlg.text()
            self._config.save()
            self._send_presence(self._config.last_status)
        show_modeless(dlg, finished)

    def _republish_pep(self) -> None:
        """Re-publish the stored mood/activity after a (re)connect."""
        if not self._client:
            return
        mood = getattr(self._config.status, "mood", "") or ""
        if mood:
            self._client.publish_mood(mood)
        activity = getattr(self._config.status, "activity", "") or ""
        if activity:
            group, _, sub = activity.partition("/")
            self._client.publish_activity(group, sub)

    def _apply_status(self, show: str):
        """Apply a status picked from the roster combo or the tray menu."""
        if show not in ("online", "chat", "away", "xa", "dnd", "offline"):
            return
        self._config.last_status = show
        self._set_status_combo(show)
        self._set_tray_status_icon(show)
        self._send_presence(show)
        self._last_activity = time.monotonic()
        self._auto_status_applied = None

    def _on_tray_status(self, show: str):
        self._apply_status(show)

    def _digest_unread_keys(self) -> list[str]:
        """Unread conversation keys using the digest's own counting rules."""
        chats = self.__dict__.get("_unread_chats") or {}
        conferences = MainWindow._conference_chat_keys(self)
        roster_jids = MainWindow._roster_jid_set(self)
        keys: list[str] = []
        for key, entry in chats.items():
            if key in conferences:
                count = int(entry.get("mentions", 0) or 0)
            else:
                if roster_jids and key not in roster_jids:
                    continue
                count = int(entry.get("unread", 0) or 0)
            if count > 0:
                keys.append(str(key))
        return keys

    def _top_digest_unread_key(self) -> str:
        """Top unread conversation using the digest's own counting rules."""
        keys = self._digest_unread_keys()
        return keys[0] if keys else ""

    def _next_digest_unread_key(self) -> str:
        """The unread key after the current chat, or "" when only it remains."""
        keys = self._digest_unread_keys()
        if not keys:
            return ""
        chat_window = self.__dict__.get("_chat_window")
        current = ""
        current_jid = getattr(chat_window, "current_jid", None)
        if callable(current_jid):
            current = str(current_jid() or "")
        if current in keys:
            if len(keys) == 1:
                logger.debug("DIGEST[click] only-current key=%s", current)
                return ""
            index = keys.index(current)
            return keys[(index + 1) % len(keys)]
        return keys[0]

    def _on_tray_cycle_unread(self):
        """Middle-click on the tray: open the next chat with unread mail.

        Opens the topmost roster contact that still has unread messages and
        marks it read, so each subsequent middle click advances to the next
        one until nothing is left.
        """
        unread = [user.jid for user in self._roster._users
                  if self._notification_unread_count(user.jid) > 0]
        logger.debug("TRAY[cycle] candidates=%d first=%s",
                     len(unread), unread[0] if unread else "")
        if not unread:
            return
        target = unread[0]
        # ``_on_contact_open`` resumes the conversation from its read anchor
        # and marks it read; a second reset here would overwrite the anchor
        # with the newest message.
        self._osd_click(target)

    def _on_status_change(self, index: int):
        self._apply_status(self._status_combo.currentData() or "")

    def eventFilter(self, obj, event):
        if event.type() in (QtCore.QEvent.Type.ShortcutOverride,
                            QtCore.QEvent.Type.KeyPress):
            if event.key() == QtCore.Qt.Key.Key_Escape \
                    and self._search_escape_allowed(obj):
                if event.type() == QtCore.QEvent.Type.ShortcutOverride:
                    event.accept()
                    return True
                if self._clear_active_search():
                    event.accept()
                    return True
        if event.type() in (QtCore.QEvent.Type.MouseMove,
                            QtCore.QEvent.Type.MouseButtonPress,
                            QtCore.QEvent.Type.KeyPress,
                            QtCore.QEvent.Type.Wheel):
            self._last_activity = time.monotonic()
            self._sync_pep_sweep_pause(0)
            if self._auto_status_applied is not None and self._client:
                self._send_presence(self._config.last_status)
                self._set_tray_status_icon(self._config.last_status)
                self._set_status_combo(self._config.last_status)
                self._auto_status_applied = None
        elif event.type() in (QtCore.QEvent.Type.ApplicationStateChange,
                              QtCore.QEvent.Type.WindowActivate,
                              QtCore.QEvent.Type.WindowDeactivate):
            self._update_csi()
            activating = (
                event.type() == QtCore.QEvent.Type.WindowActivate
                or (event.type() == QtCore.QEvent.Type.ApplicationStateChange
                    and QtWidgets.QApplication.applicationState()
                    == QtCore.Qt.ApplicationState.ApplicationActive))
            self._request_active_chat_anchor(activate=activating)
            if activating:
                self._refresh_private_pep_state()
        # Ctrl+wheel over the menu bar or a tab bar resizes that font (the same
        # gesture as the roster / chat / MUC widgets).
        if event.type() == QtCore.QEvent.Type.Wheel \
                and self._handle_widget_font_wheel(obj, event):
            return True
        return super().eventFilter(obj, event)

    def _request_active_chat_anchor(self, activate: bool = False) -> None:
        """Refresh the active chat's unread anchor after a focus change.

        Deferred by one event-loop turn so a minimize/hide has already updated
        the window state before the check runs.
        """
        QtCore.QTimer.singleShot(
            0, lambda: self._deferred_active_chat_anchor(activate))

    def _deferred_active_chat_anchor(self, activate: bool = False) -> None:
        window = getattr(self, "_chat_window", None)
        if window is None:
            return
        if not self._chat_area_on_screen():
            return
        jid = window.current_jid()
        chat = window.get_chat(jid) if jid else None
        if chat is None:
            return
        if activate and self._chat_area_active() \
                and self._chat_area_available():
            refresh = getattr(chat, "refresh_visible_state", None)
            if callable(refresh):
                refresh()
            else:
                self._apply_visible_unread(jid)
            if self._chat_at_bottom(jid):
                self._on_chat_reached_bottom(jid)
        if not self._chat_area_available():
            return
        updater = getattr(chat, "request_anchor_update", None)
        if callable(updater):
            updater()

    def _handle_widget_font_wheel(self, obj, event) -> bool:
        """Handle a Ctrl+wheel font zoom over a menu bar / tab bar."""
        if isinstance(obj, QtWidgets.QTabBar):
            key = "tab_font"
        elif isinstance(obj, QtWidgets.QMenuBar):
            key = "menu_font"
        else:
            return False
        from stanza_im.ui.font_zoom import wheel_font_size
        size = wheel_font_size(obj.font(), event)
        if size is None:
            return False
        self._set_widget_font_size(key, size)
        return True

    def _set_widget_font_size(self, key: str, size: int) -> None:
        """Persist and apply a menu / tab font size changed by Ctrl+wheel."""
        appearance = self._config.appearance
        if int(getattr(appearance, key + "_size", 0) or 0) == int(size):
            return
        setattr(appearance, key + "_size", int(size))
        self._config.save()
        self._apply_widget_fonts()
        dlg = getattr(self, "_prefs_dialog", None)
        if dlg is not None and dlg.isVisible():
            dlg.sync_font_size(key, int(size))

    def _on_system_suspend(self) -> None:
        """The computer is going to sleep: leave the network politely."""
        if self._suspend_active:
            return
        if not bool(getattr(self._config.connection,
                            "offline_on_suspend", True)):
            return
        client = self._client
        if client is None:
            return
        try:
            connected = client.xmpp.is_connected()
        except Exception:  # noqa: BLE001
            connected = False
        if not connected:
            return
        show = str(self._status_combo.currentData()
                   or self._config.last_status or "online")
        if show == "offline":
            return
        self._suspend_active = True
        self._suspend_show = show
        client.send_presence(show="offline", status=tr("status_suspend"))
        logger.info("System suspend: presence set offline (was %s)", show)

    def _on_system_resume(self) -> None:
        """The computer woke up: restore the status we had before sleep."""
        if not self._suspend_active:
            return
        self._suspend_active = False
        self._last_activity = time.monotonic()
        show = self._suspend_show or self._config.last_status or "online"
        self._suspend_show = ""
        client = self._client
        if client is None:
            return
        try:
            connected = client.xmpp.is_connected()
        except Exception:  # noqa: BLE001
            connected = False
        # Always defer the presence: immediately after wake the transport may
        # still look connected for a few milliseconds before the reset arrives.
        self._restore_status_after_session = show
        self._set_tray_status_icon(show)
        self._set_status_combo(show)
        if connected:
            QtCore.QTimer.singleShot(800, self._restore_suspended_presence)
            logger.info("System resume: status %s restore scheduled", show)
        else:
            logger.info("System resume: waiting for a live session (%s)", show)

    def _restore_suspended_presence(self) -> None:
        """Send the pre-sleep status once a live session can carry it."""
        show = self._restore_status_after_session
        client = self._client
        if not show or client is None:
            return
        try:
            connected = client.xmpp.is_connected()
        except Exception:  # noqa: BLE001
            connected = False
        if not connected:
            return
        self._set_tray_status_icon(show)
        self._set_status_combo(show)
        if not self._send_presence(show):
            return
        self._restore_status_after_session = ""
        logger.info("System resume: status %s restored", show)

    def _check_auto_status(self):
        if self._suspend_active:
            # Never turn the sleep presence into an auto-away transition.
            return
        if not self._client:
            return
        idle_minutes = (time.monotonic() - self._last_activity) / 60
        self._sync_pep_sweep_pause(idle_minutes)
        status = ""
        if self._config.status.auto_xa and idle_minutes >= self._config.status.xa_minutes:
            status = "xa"
        elif self._config.status.auto_away and idle_minutes >= self._config.status.away_minutes:
            status = "away"
        if status and status != self._auto_status_applied:
            message = (getattr(self._config.status, "auto_status_message", "")
                       or "")
            self._client.send_presence(show=status, status=message)
            self._set_tray_status_icon(status)
            self._set_status_combo(status)
            self._auto_status_applied = status

    def _sync_pep_sweep_pause(self, idle_minutes: float):
        """Pause the PEP sweep while idle, so traffic stays thrifty."""
        client = self._client
        if client is None:
            return
        threshold = getattr(self._config.status, "away_minutes", 0) or 0
        self._pep_sweep_active = bool(idle_minutes < threshold)
        client.set_pep_sweep_paused(not self._pep_sweep_active)

    def _on_search(self, text: str):
        self._roster.set_search_filter(text.lower())

    def _current_search_edit(self):
        """Return the search field of the active roster/plugin tab."""
        tabs = getattr(self, "_roster_tabs", None)
        if tabs is None:
            return None
        key = self._tab_key(tabs.currentIndex())
        builtins = {
            "roster": "_search_input",
            "bookmarks": "_bookmarks_search",
            "events": "_events_search",
        }
        attr = builtins.get(key)
        if attr:
            widget = getattr(self, attr, None)
            if isinstance(widget, QtWidgets.QLineEdit):
                return widget
        page = getattr(self, "_roster_tab_pages", {}).get(key)
        if page is None:
            return None
        for name in ("search_edit", "_search"):
            widget = getattr(page, name, None)
            if isinstance(widget, QtWidgets.QLineEdit):
                return widget
        # A plugin can expose a search field under another attribute; only
        # fields that advertise a clear button are treated as searches.
        for widget in page.findChildren(QtWidgets.QLineEdit):
            if widget.isVisible() and widget.isClearButtonEnabled():
                return widget
        return None

    def _active_search_has_text(self) -> bool:
        edit = self._current_search_edit()
        return bool(edit is not None and edit.text())

    def _clear_active_search(self) -> bool:
        """Clear the active tab's search; return whether anything was cleared."""
        edit = self._current_search_edit()
        if edit is None or not edit.text():
            return False
        edit.clear()
        return True

    def _search_escape_allowed(self, obj) -> bool:
        """Whether Esc should clear the active main-window search first."""
        if not self.isActiveWindow() or not self._active_search_has_text():
            return False
        if QtWidgets.QApplication.activePopupWidget() is not None:
            return False
        chat = getattr(self, "_chat_window", None)
        focus = QtWidgets.QApplication.focusWidget()
        if chat is not None and focus is not None and chat.isAncestorOf(focus):
            return False
        if chat is not None and isinstance(obj, QtWidgets.QWidget):
            if obj is chat or chat.isAncestorOf(obj):
                return False
        return True

    # ── Window management ─────────────────────────────────────────

    def _restore_window_geometry(self):
        """Restore window position/size from config (if any)."""
        win = self._config.window
        width = int(win.width or 300)
        height = int(win.height or 600)
        x, y = int(win.x or 0), int(win.y or 0)
        self.resize(max(width, 280), max(height, 500))
        if x or y:
            self.move(x, y)

    def _save_window_geometry(self):
        """Persist window geometry into config."""
        geo = self.geometry()
        self._config.window.x = geo.x()
        self._config.window.y = geo.y()
        self._config.window.width = geo.width()
        self._config.window.height = geo.height()
        self._config.window.maximized = self.isMaximized()
        self._config.save()

    def _on_chat_closed(self, jid: str):
        """A chat tab was closed — release its history DB connection."""
        from stanza_im.core import history
        history.close(jid)
        # A private-message row stays in the «Личные сообщения» group for the
        # whole session (see _sync_pm_roster); closing the tab does not drop it.
        self._trim_main_process_memory()

    def _toggle_visibility(self):
        if self._visible:
            self._visible = False
            self.hide()
        else:
            state = self.windowState()
            state &= ~QtCore.Qt.WindowState.WindowMinimized
            state |= QtCore.Qt.WindowState.WindowActive
            self.setWindowState(state)
            self.show()
            self.raise_()
            self.activateWindow()
            self._visible = True
        self._update_csi()

    def _logout(self):
        """Log out of the current account and return to the login form.

        The unread counters stay on disk (bound to this account), but the
        in-memory totals are cleared and the tray stops blinking, so the login
        screen never shows the previous account's activity.  The application
        itself keeps running.
        """
        if self._shutting_down or self._client is None:
            return
        self._flush_unread()
        client, self._client = self._client, None
        if client is not None:
            client.flush_roster_cache()
            # Silence the old instance before its asynchronous disconnect can
            # emit ``disconnected`` (which would show a stale offline status and
            # reconnect button over the next session's UI).
            detach = getattr(client, "detach", None)
            if callable(detach):
                detach()
            self._start_task(self._disconnect_for_logout(client))
        self._reset_account_ui()
        self._stack.setCurrentIndex(_PAGE_LOGIN)
        saved_password = (self._config.password
                          if getattr(self._config, "save_password", False)
                          else "")
        self._login.refresh_profiles()
        self._login.prefill(self._config.jid or "", saved_password)
        self._login.set_status_text("")

    async def _disconnect_for_logout(self, client):
        try:
            await asyncio.wait_for(client.disconnect(), timeout=3.0)
        except Exception:
            logger.debug("Logout disconnect did not finish cleanly",
                         exc_info=True)

    def _reset_account_ui(self) -> None:
        """Drop per-account UI state (roster, tabs, MUC maps, unread, tray)."""
        self._suspend_active = False
        self._suspend_show = ""
        self._restore_status_after_session = ""
        self._chat_window.set_own_jid("")
        self._chat_window.set_own_avatar("")
        # Unread counters remain on disk; clear only the live totals/blink.
        self._unread_total = 0
        self._unread_jids = set()
        self._tray_blink_allowed = False
        self._clear_status()
        self._tray.stop_blinking()
        self._tray.set_icon(QtGui.QIcon(self._icons.get_status_icon("offline")))
        self._tray.set_current_status("offline")
        self._presence_sound_seen.clear()
        self._typing_osd_seen.clear()
        self._blocked_jids = set()
        self._conference_roster = set()
        self._pm_roster = set()
        self._pm_targets = {}
        self._not_in_roster = set()
        self._server_jids = set()
        self._server_pending = set()
        self._session_transports = set()
        self._cached_roster_key = None
        self._roster_snapshot = None
        self._roster_initial_sync_done = False
        self._muc_self_nicks.clear()
        self._muc_users.clear()
        self._muc_vcard_names.clear()
        self._muc_avatar_paths.clear()
        self._muc_room_features.clear()
        self._omemo_probed.clear()
        self._omemo_probing.clear()
        self._muc_history_pending.clear()
        self._muc_replay_buffers.clear()
        self._muc_replay_timers.clear()
        self._render_warmup_scheduled = False
        self._render_warmup_queue = []
        self._render_warmup_active = False
        self._mam_unsupported.clear()
        self._mds_reconciling.clear()
        self._mds_reconciled.clear()
        self._mds_force_done.clear()
        self._startup_sync_active = False
        self._mds_remote.clear()
        task = self._startup_sync_task
        if task is not None and not task.done():
            task.cancel()
        self._startup_sync_task = None
        self._history_sync_pending.clear()
        self._history_reload_pending.clear()
        self._history_gap_checked.clear()
        self._bookmarks = {}
        self._bookmarks_loaded = False
        for view in list(self._omemo_views):
            try:
                view.close()
                view.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        self._omemo_views.clear()
        for dialog in self._whiteboards.values():
            dialog.deleteLater()
        self._whiteboards.clear()
        self._roster.clear()
        self._roster.sort_and_update()
        self._schedule_roster_repaint()
        self._chat_window.close_all()
        self._pending_transfer_send = None
        self._csi_ready_at = 0.0
        self._csi_last_sent = None
        self._presence_probed.clear()
        self._file_uploads.clear()
        self._file_upload_states.clear()
        self._incoming_transfer_rows.clear()
        image_context = self._image_send_context
        self._image_send_context = None
        if image_context is not None:
            self._remove_temp_upload(image_context[2])
        if self._image_send_dialog is not None:
            try:
                self._image_send_dialog.close()
                self._image_send_dialog.deleteLater()
            except RuntimeError:
                pass
            self._image_send_dialog = None
        if self._transfer_dialog is not None:
            try:
                self._transfer_dialog.close()
            except RuntimeError:
                pass
            self._transfer_dialog = None
        self._deactivate_plugins()
        MainWindow._update_tray_tooltip(self)

    def _deactivate_plugins(self) -> None:
        """Tear down every active plugin (logout / account switch)."""
        from stanza_im.plugins import discover
        for plugin in discover():
            if plugin.id in self._applied_plugins:
                try:
                    plugin.deactivate(self)
                except Exception:  # noqa: BLE001
                    logger.warning("Plugin %s deactivation failed", plugin.id,
                                   exc_info=True)
        self._applied_plugins = set()

    def _quit(self):
        if self._shutting_down:
            return
        self._shutting_down = True
        self._flush_unread()
        if self._client is not None:
            self._client.flush_roster_cache()
        self._tray.hide()
        self.hide()
        self._chat_window.close()
        self._start_task(self._shutdown_async())

    async def _shutdown_async(self):
        try:
            if self._client is not None and hasattr(self._client, "disconnect"):
                try:
                    await asyncio.wait_for(self._client.disconnect(), timeout=3.0)
                except Exception:
                    logger.debug("XMPP disconnect did not finish cleanly",
                                 exc_info=True)
        finally:
            current = asyncio.current_task()
            pending = [task for task in asyncio.all_tasks()
                       if task is not current and not task.done()]
            for task in pending:
                task.cancel()
            if pending:
                try:
                    await asyncio.wait_for(
                        asyncio.gather(*pending, return_exceptions=True),
                        timeout=1.0)
                except asyncio.TimeoutError:
                    logger.debug("Some background tasks did not cancel in time")
            self.app.quit()

    def keyPressEvent(self, event):
        if event.key() == QtCore.Qt.Key.Key_Escape:
            if self._clear_active_search():
                event.accept()
                return
            self._visible = False
            self.hide()
            self._update_csi()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        if self._shutting_down:
            event.accept()
            return
        self._save_window_geometry()
        if self._config.ui.close_to_tray:
            self.hide()
            self._visible = False
            event.ignore()
        else:
            self._quit()
            event.accept()
            event.accept()
        self._update_csi()

    def showEvent(self, event):
        super().showEvent(event)
        self._visible = True
        self._flush_roster_repaint()
        self._update_csi()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.WindowStateChange:
            if self.isMinimized() and not self.isHidden():
                self._visible = False
                self._save_window_geometry()
                QtCore.QTimer.singleShot(0, self.hide)
                self._update_csi()
