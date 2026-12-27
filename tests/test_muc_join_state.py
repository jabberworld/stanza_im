"""Regression tests for MUC join participant state and cached avatars.

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_muc_join_state.py
"""
import os
import sys
import tempfile
from types import SimpleNamespace

_SCRATCH = tempfile.mkdtemp(prefix="stanza_mucjoinst_")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtCore, QtGui, QtWidgets

from stanza_im.core.client import JabberClient
from stanza_im.i18n import load as i18n_load
from stanza_im.include import avatars as avatars_mod
from stanza_im.ui.chat_widget import ChatWidget
from stanza_im.ui.main_window import MainWindow

i18n_load("en")
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name, flush=True)
    if not cond:
        FAILURES.append(name)


ROOM = "linuxoid@conference.linuxoid.in"
ISIDA = "isida-bot@jabberworld.info/isida-bot"
FLUUX = "fluux-cloud@linuxoid.in/ai-agent"

# 1. Client join snapshot carries rich presence fields, not bare nicks -------
gi = SimpleNamespace(
    nick="rain", subject="Topic", joined=False, pending_history=[],
    users={
        "Isida": {
            "show": "online", "status": "bot", "role": "moderator",
            "affiliation": "admin", "real_jid": ISIDA,
            "occupant_id": "occ-isida",
        },
        "Fluux": {
            "show": "online", "status": "", "role": "participant",
            "affiliation": "member", "real_jid": FLUUX,
            "occupant_id": "occ-fluux",
        },
    })
client = JabberClient.__new__(JabberClient)
client.groupchats = {ROOM: gi}
client._muc_subjects = {ROOM: [("", "Topic")]}
client._muc_pending_messages = {}
emitted = []
client.emit = lambda *args: emitted.append(args)
client._flush_muc_outbox = lambda *_a, **_k: None
client._emit_muc_joined(ROOM, "Topic")
joined_event = next((e for e in emitted if e and e[0] == "muc_joined"), None)
snapshot = joined_event[3] if joined_event else []
check("client muc_joined snapshot carries rich occupant dicts",
      len(snapshot) == 2
      and all(isinstance(item, dict) for item in snapshot)
      and any(item.get("nick") == "Isida"
              and item.get("role") == "moderator"
              and item.get("affiliation") == "admin"
              and item.get("real_jid") == ISIDA
              for item in snapshot))

# 2. MainWindow join merges live/previous fields and keeps avatars -----------
image = QtGui.QImage(8, 8, QtGui.QImage.Format.Format_RGB32)
image.fill(QtGui.QColor("#1565c0"))
buf = QtCore.QBuffer()
buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
image.save(buf, "PNG")
png = bytes(buf.data())
isida_avatar = avatars_mod.save_avatar(f"{ROOM}/Isida", png)
fluux_avatar = avatars_mod.save_avatar(f"{ROOM}/Fluux", png)
check("test avatars are cached", bool(isida_avatar and fluux_avatar))

win = MainWindow(app)
win._idle_timer.stop()
win._suspend_timer.stop()
win._memory_timer.stop()


class _Chat:
    def __init__(self):
        self._history = [{"body": "old"}]
        self.updates = []
        self.statuses = []

    def update_muc_users(self, users, self_nick=""):
        self.updates.append((list(users), self_nick))

    def set_self_nick(self, nick):
        pass

    def set_subject(self, subjects):
        pass

    def set_bookmarked(self, value):
        pass

    def add_status(self, text, ts):
        self.statuses.append(text)


class _Client:
    def __init__(self):
        self.jid_str = "rain@jabberworld.info/walkbook"
        self.autojoin_rooms = set()
        self.groupchats = {ROOM: SimpleNamespace(
            nick="rain", joined=False, users={
                "Isida": {
                    "show": "online", "status": "bot",
                    "role": "moderator", "affiliation": "admin",
                    "real_jid": ISIDA, "occupant_id": "occ-isida",
                    "client": "", "client_version": "", "client_os": "",
                    "client_tzo": "", "caps_node": "", "hats": [],
                    "photo_hash": "",
                },
                "Fluux": {
                    "show": "online", "status": "",
                    "role": "participant", "affiliation": "member",
                    "real_jid": FLUUX, "occupant_id": "occ-fluux",
                    "client": "", "client_version": "", "client_os": "",
                    "client_tzo": "", "caps_node": "", "hats": [],
                    "photo_hash": "",
                },
            })}
        self.vcards = []

    def queue_participant_vcard(self, room, nick, photo_hash=""):
        self.vcards.append((room, nick))

    def get_muc_info(self, room):
        pass

    def get_muc_subjects(self, room):
        return []


fake_chat = _Chat()
win._client = _Client()
win._chat_window.get_chat = lambda r: fake_chat if r == ROOM else None
win._should_minimize_muc = lambda r: True
win._apply_muc_admin = lambda r: None
win._apply_muji_support = lambda r: None
win._apply_omemo_support = lambda r: None
win._sync_conference_roster = lambda r: None
win._schedule_mds_reconcile = lambda r, force=False: None
win._muc_self_nicks = {ROOM: "rain"}
win._muc_joined = set()
win._muc_join_grace = {}
win._muc_join_tries = {}
win._muc_autojoin_tries = {}
win._muc_user_nick_change_from = {}
win._muc_moderation = {}
win._muc_moderation_pending = set()
win._muc_bookmarks = {}
win._bookmarks = {}
win._muc_room_features = {}
win._muc_users = {ROOM: {
    "ghost": {"nick": "ghost", "show": "online"},
    "Isida": {
        "nick": "Isida", "show": "online", "status": "old",
        "role": "participant", "affiliation": "member",
        "real_jid": "", "avatar_path": isida_avatar,
        "avatar_jid": f"{ROOM}/Isida",
    },
}}
win._on_muc_joined(ROOM, "Topic", ["Isida", "Fluux"])
users = win._muc_users.get(ROOM, {})
isida = users.get("Isida", {})
fluux = users.get("Fluux", {})
check("fresh join drops ghost but keeps current occupants",
      set(users) == {"Isida", "Fluux"})
check("pre-self-presence role/affiliation/real JID survive the join",
      isida.get("role") == "moderator"
      and isida.get("affiliation") == "admin"
      and isida.get("real_jid") == ISIDA
      and fluux.get("real_jid") == FLUUX
      and fluux.get("role") == "participant"
      and fluux.get("affiliation") == "member")
check("participant grouping respects restored moderator state",
      ChatWidget._muc_section(isida) == "moderators"
      and ChatWidget._muc_section(fluux) == "participants")
check("cached avatars survive the join reset",
      isida.get("avatar_path") == isida_avatar
      and fluux.get("avatar_path") == fluux_avatar)
check("join updates the chat with the merged occupant state",
      bool(fake_chat.updates)
      and {u["nick"] for u in fake_chat.updates[-1][0]}
      == {"Isida", "Fluux"})
check("participant vCards are still queued after the join",
      {(r, n) for r, n in win._client.vcards} == {
          (ROOM, "Isida"), (ROOM, "Fluux")})

win.close()
print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("All MUC join-state tests passed.")
