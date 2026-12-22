"""MUC kick/ban statuses (XEP-0045) and their roster/chat UI reporting.

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_muc_moderation.py
"""
import asyncio
import os
import re
import sys
import tempfile
import types
from xml.etree import ElementTree as etree

_SCRATCH = tempfile.mkdtemp(prefix="stanza_mucmod_")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtWidgets

from stanza_im.core.client import (
    JabberClient, NS_MUC_USER, _muc_moderation_info)
from stanza_im.i18n import load as i18n_load
from stanza_im.i18n import tr
from stanza_im.ui.main_window import MainWindow

i18n_load("en")
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name, flush=True)
    if not cond:
        FAILURES.append(name)


_MUC = NS_MUC_USER


class _Pres:
    def __init__(self, body="", frm="room@conf.example/me",
                 ptype="unavailable", error=None):
        self.xml = etree.fromstring(
            "<presence xmlns='jabber:client' from='%s' type='%s'>%s%s</presence>"
            % (frm, ptype, error or "", body))
        self._fields = {"from": frm, "type": ptype}

    def __getitem__(self, key):
        if key == "error":
            root = self.xml.find("{jabber:client}error")
            if root is None:
                raise KeyError(key)
            condition = ""
            for child in root:
                tag = str(child.tag).rsplit("}", 1)[-1]
                if tag not in ("text",):
                    condition = tag
                    break
            return {"condition": condition,
                    "code": root.get("code") or "",
                    "text": "", "type": root.get("type") or "auth"}
        return self._fields.get(key, "")

    def get(self, key, default=None):
        if key == "muc":
            return None
        if key == "show":
            return ""
        if key == "status":
            return ""
        return self._fields.get(key, default)


def _muc_x(item, reason="", actor="", code=None, affiliation="none",
           role="none"):
    payload = ["<x xmlns='%s'><item affiliation='%s' role='%s'>"
               % (_MUC, affiliation, role)]
    if actor:
        payload.append("<actor nick='%s'/>" % actor)
    if reason:
        payload.append("<reason>%s</reason>" % reason)
    payload.append("</item>")
    if code is not None:
        payload.append("<status code='%s'/>" % code)
    payload.append("</x>")
    return "".join(payload)


# 1. XEP-0045 moderation parser ---------------------------------------------
_kick = _muc_moderation_info(_Pres(
    _muc_x("", reason="Spam", actor="mod", code=307)))
check("a kick carries kind/reason/actor",
      _kick == {"kind": "kicked", "reason": "Spam", "actor": "mod",
                "codes": [307]})
_ban = _muc_moderation_info(_Pres(
    _muc_x("", reason="Rude", actor="owner", code=301,
           affiliation="outcast")))
check("a ban is detected from status code 301",
      _ban == {"kind": "banned", "reason": "Rude", "actor": "owner",
               "codes": [301]})
_ban_no_code = _muc_moderation_info(_Pres(
    _muc_x("", reason="", actor="", affiliation="outcast")))
check("an outcast affiliation is a ban even without a status code",
      _ban_no_code is not None and _ban_no_code["kind"] == "banned")
check("a normal unavailable presence is not moderation",
      _muc_moderation_info(_Pres(
          "<x xmlns='%s'><item affiliation='none' role='participant'/></x>"
          % _MUC)) is None)


# 2. client presence/join-error events --------------------------------------
class _Whiteboard:
    def drop_room(self, room):
        pass


class _Muji:
    def handle_presence(self, *a, **k):
        pass


class _Client(JabberClient):
    def __init__(self):
        self.groupchats = {}
        self._known_rooms = set()
        self._destroyed_rooms = set()
        self._muc_version_probed = set()
        self._muc_join_banned_seen = set()
        self.whiteboard = _Whiteboard()
        self.muji = _Muji()
        self.events = []

    def _mark_muc_activity(self, room):
        pass

    def emit(self, *args):
        self.events.append(args)


client = _Client()
gi = types.SimpleNamespace(nick="me", joined=True,
                           users={"me": {"show": "online"}})
client.groupchats["room@conf.example"] = gi
client._on_groupchat_presence(_Pres(
    _muc_x("", reason="Spam", actor="mod", code=307),
    frm="room@conf.example/me", ptype="unavailable"))
ev = [e for e in client.events if e[0] == "groupchat_presence"]
check("a self kick is emitted with its moderation details",
      len(ev) == 1 and ev[-1][1] == "room@conf.example"
      and ev[-1][2] == "me"
      and ev[-1][-1] == {"kind": "kicked", "reason": "Spam",
                         "actor": "mod", "codes": [307]})
check("a self kick marks the client conversation unjoined",
      gi.joined is False)

client.events.clear()
gi.users["bob"] = {"show": "online"}
client._on_groupchat_presence(_Pres(
    _muc_x("", reason="Bye", actor="owner", code=301,
           affiliation="outcast"),
    frm="room@conf.example/bob", ptype="unavailable"))
ev = [e for e in client.events if e[0] == "groupchat_presence"]
check("another participant's moderation is emitted too",
      ev and ev[-1][2] == "bob"
      and ev[-1][-1]["kind"] == "banned")

# Join rejection with an outcast/301 item emits muc_join_banned (once).
client = _Client()
join_error = _Pres(
    _muc_x("", reason="Banned here", actor="owner", code=301,
           affiliation="outcast"),
    frm="room@conf.example", ptype="error",
    error="<error code='403' type='auth'>"
          "<forbidden xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'/>"
          "</error>")
client._on_muc_join_error_stanza(join_error)
client._on_muc_join_error_stanza(join_error)
check("a banned join emits muc_join_banned once with reason",
      [e for e in client.events if e[0] == "muc_join_banned"]
      == [("muc_join_banned", "room@conf.example", "Banned here", "owner")])
check("a banned join is not also a generic muc_join_error",
      not [e for e in client.events if e[0] == "muc_join_error"])

client.events.clear()
client._on_muc_join_error_stanza(_Pres(
    "", frm="room@conf.example", ptype="error",
    error="<error code='403' type='auth'>"
          "<forbidden xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'/>"
          "</error>"))
check("an ordinary forbidden join remains a generic join error",
      client.events == [("muc_join_error", "room@conf.example",
                         "forbidden", "403")])

# The join task's PresenceError path carries the same presence payload.
import slixmpp.exceptions  # noqa: E402


class _RaisingMuc:
    async def join_muc_wait(self, **_kwargs):
        raise slixmpp.exceptions.PresenceError(join_error)


task_client = _Client()
task_client.xmpp = types.SimpleNamespace(
    plugin={"xep_0045": _RaisingMuc()})
task_client._captcha_form = lambda pres: None
asyncio.run(task_client._join_muc_task("room@conf.example", "me", ""))
check("a banned PresenceError from join_muc_wait emits muc_join_banned",
      task_client.events == [("muc_join_banned", "room@conf.example",
                              "Banned here", "owner")])


# 3. MainWindow statuses -----------------------------------------------------
class _Chat:
    def __init__(self):
        self.statuses = []

    def add_status(self, text, timestamp):
        self.statuses.append((text, timestamp))

    def update_muc_users(self, users, self_nick=""):
        pass


class _ChatWindow:
    def __init__(self, chats):
        self.chats = chats
        self.closed = []

    def get_chat(self, jid):
        return self.chats.get(jid)

    def has_chat(self, jid):
        return jid in self.chats

    def close_chat(self, jid):
        self.closed.append(jid)
        self.chats.pop(jid, None)

    def set_muc_admin(self, *a, **k):
        pass

    def set_muc_participant_options(self, *a, **k):
        pass

    def set_contact_status(self, *a, **k):
        pass


class _Tray:
    def __init__(self):
        self.messages = []

    def show_message(self, *args):
        self.messages.append(args)


class _FakeClient:
    def __init__(self):
        self.autojoin_rooms = set()
        self._muc_join_tasks = {}


win = MainWindow(app)
for timer in (win._idle_timer, win._suspend_timer, win._memory_timer):
    timer.stop()
win._client = _FakeClient()
win._tray = _Tray()
win._config.notifications.osd_enabled = False
win._apply_muc_admin = lambda room: None
win._config.chat.muc_show_presence = True
room = "room@conf.example"
chat = _Chat()
win._chat_window = _ChatWindow({room: chat})
win._muc_self_nicks = {room: "me"}
win._muc_joined = {room}
win._muc_join_grace = {room: __import__("time").monotonic() - 10.0}
win._muc_users = {room: {"me": {"nick": "me", "show": "online"},
                         "bob": {"nick": "bob", "show": "online"}}}
win._conference_roster = set()
win._pm_targets = {}
win._pm_roster = set()

win._on_groupchat_presence(
    room, "me", "unavailable", "", moderation={
        "kind": "kicked", "reason": "Spam", "actor": "mod"})
check("a self kick adds a timestamped status and keeps the tab",
      len(chat.statuses) == 1
      and tr("muc_self_kicked", room=room) in chat.statuses[0][0]
      and "(Spam)" in chat.statuses[0][0]
      and re.fullmatch(r"\d{2}:\d{2}:\d{2}", chat.statuses[0][1]) is not None
      and room in win._chat_window.chats
      and room not in win._muc_self_nicks
      and room not in win._muc_joined)

win._chat_window = _ChatWindow({room: chat})
chat.statuses.clear()
win._muc_self_nicks = {room: "me"}
win._muc_joined = {room}
win._muc_join_grace = {room: __import__("time").monotonic() - 10.0}
win._muc_users = {room: {"me": {"nick": "me", "show": "online"},
                         "bob": {"nick": "bob", "show": "online"}}}
win._on_groupchat_presence(
    room, "bob", "unavailable", "", moderation={
        "kind": "banned", "reason": "Rude", "actor": "owner"})
check("another participant's ban replaces the generic left line",
      len(chat.statuses) == 1
      and tr("muc_user_banned", nick="bob") in chat.statuses[0][0]
      and "(Rude)" in chat.statuses[0][0]
      and "left the room" not in chat.statuses[0][0])

# Manual banned join: keep the optimistic room tab with the status line.
win._chat_window = _ChatWindow({room: chat})
chat.statuses.clear()
win._muc_self_nicks = {room: "me"}
win._muc_joined = {room}
win._muc_join_grace = {room: __import__("time").monotonic() - 10.0}
win._muc_users = {room: {"me": {"nick": "me", "show": "online"}}}
win._on_muc_join_banned(room, "Banned here", "owner")
check("a manual banned join keeps the tab with a status line",
      len(chat.statuses) == 1
      and tr("muc_self_banned", room=room) in chat.statuses[0][0]
      and "(Banned here)" in chat.statuses[0][0]
      and re.fullmatch(r"\d{2}:\d{2}:\d{2}", chat.statuses[0][1]) is not None
      and room in win._chat_window.chats
      and not win._chat_window.closed
      and room not in win._muc_joined
      and room not in win._muc_self_nicks)

# Auto-join banned path: close the hidden tab and notify via tray.
win._chat_window = _ChatWindow({room: chat})
chat.statuses.clear()
win._tray.messages.clear()
win._client.autojoin_rooms = {room}
win._muc_self_nicks = {room: "me"}
win._muc_joined = set()
win._on_muc_join_banned(room, "", "")
check("an auto-join ban closes the tab and uses a tray notice",
      win._chat_window.closed == [room]
      and len(win._tray.messages) == 1
      and tr("muc_self_banned", room=room) in win._tray.messages[0][1]
      and not chat.statuses)

print()
if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
print("All MUC moderation tests passed.")
