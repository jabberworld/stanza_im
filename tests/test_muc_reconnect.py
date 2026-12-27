"""Offscreen tests for MUC restoration after a new XMPP session.

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_muc_reconnect.py
"""
import asyncio
import inspect
import os
import sys
import tempfile
from types import SimpleNamespace

_SCRATCH = tempfile.mkdtemp(prefix="stanza_mucreconnect_")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtWidgets

from stanza_im.i18n import load as i18n_load
from stanza_im.core.client import GroupChatInfo, JabberClient
from stanza_im.ui.main_window import MainWindow

i18n_load("en")
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if cond:
        return
    FAILURES.append(name)


class _DummyTask:
    def __init__(self, done=False):
        self._done = done
        self.cancelled = False

    def done(self):
        return self._done

    def cancel(self):
        self.cancelled = True
        self._done = True


class _MucPlugin:
    def __init__(self):
        self.rooms = {None: {"old@conf.example": {"old": {}}}}
        self.our_nicks = {None: {"old@conf.example": "me"}}


def _client(connected=True):
    c = JabberClient.__new__(JabberClient)
    c.jid_str = "me@example.com/res"
    c.groupchats = {}
    c.autojoin_rooms = set()
    c._muc_join_tasks = {}
    c._muc_last_activity = {}
    c._muc_self_ping_task = None
    c._muc_self_ping_busy = set()
    c._muc_rejoin_rooms = []
    c._muc_pending_messages = {}
    c._destroyed_rooms = set()
    c._known_rooms = set()
    c._muc_room_features = {}
    c.emitted = []
    c.emit = lambda *args: c.emitted.append(args)
    c.xmpp = SimpleNamespace(
        is_connected=lambda: connected,
        plugin={"xep_0045": _MucPlugin()})
    c._stop_muc_self_ping = lambda: None
    c._join_autojoin_rooms_orig = None
    return c


def _gi(nick="me", password="pw", joined=True, users=None):
    gi = GroupChatInfo("room@conf.example", nick)
    gi.password = password
    gi.joined = joined
    if users:
        gi.users.update(users)
    return gi


# 1. New session resets stale memberships but remembers every joined room ----
c = _client()
c.groupchats = {
    "joined@conf.example": _gi(
        nick="me1", password="p1", joined=True,
        users={"old": {"show": "online"}}),
    "stale@conf.example": _gi(nick="me2", joined=False,
                              users={"ghost": {"show": "online"}}),
    "pending@conf.example": _gi(nick="me3", joined=False),
}
c.groupchats["joined@conf.example"].pending_history = [{"x": 1}]
c.autojoin_rooms = {"joined@conf.example", "removed@conf.example"}
c._muc_last_activity = {"joined@conf.example": 123.0}
c._muc_self_ping_busy = {"joined@conf.example"}
task = _DummyTask()
c._muc_join_tasks["joined@conf.example"] = task
c._muc_pending_messages["pending@conf.example"] = [{"body": "queued"}]
recorded_joins = []
c.join_muc = lambda room, nick, password="", save_bookmark=False: (
    recorded_joins.append((room, nick, password, save_bookmark)))

c._reset_muc_session_state()
check("new session clears joined flags and client occupants",
      all(not gi.joined for gi in c.groupchats.values())
      and all(not gi.users for gi in c.groupchats.values())
      and c.groupchats["joined@conf.example"].pending_history == [])
check("new session cancels old joins and clears ping/activity state",
      task.cancelled and c._muc_join_tasks == {}
      and c._muc_last_activity == {} and not c._muc_self_ping_busy)
check("new session clears the stale xep_0045 registry",
      c.xmpp.plugin["xep_0045"].rooms == {}
      and c.xmpp.plugin["xep_0045"].our_nicks == {})
check("new session clears stale autojoin set",
      c.autojoin_rooms == set() and
      c.emitted == [("muc_session_reset", list(c.groupchats))])

c._restore_previous_muc_rooms()
check("every previously joined room and queued target is restored",
      recorded_joins == [
          ("joined@conf.example", "me1", "p1", False),
          ("pending@conf.example", "me3", "pw", False)])
check("an unjoined room without queued mail is not restored",
      "stale@conf.example" not in c.autojoin_rooms
      and all(j[0] != "stale@conf.example" for j in recorded_joins))
check("restored rooms are tracked for retry",
      {"joined@conf.example", "pending@conf.example"}
      <= c.autojoin_rooms and c._muc_rejoin_rooms == [])

# 2. Bookmark autojoin does not duplicate an in-flight restored join --------
c2 = _client()
c2.auto_join_conferences = True
c2.groupchats = {"room@conf.example": _gi(joined=False)}
active = _DummyTask()
c2._muc_join_tasks["room@conf.example"] = active
c2.joined = []
c2.join_muc = lambda room, nick, password="", save_bookmark=False: (
    c2.joined.append((room, nick, password)))
c2._join_autojoin_rooms([{"jid": "room@conf.example", "autojoin": True,
                          "nick": "book_nick", "password": "bp"}])
check("bookmark autojoin skips a restored join in flight",
      c2.joined == [])
active._done = True
c2._join_autojoin_rooms([{"jid": "room@conf.example", "autojoin": True,
                          "nick": "book_nick", "password": "bp"}])
check("bookmark autojoin runs once the restored join finished",
      c2.joined == [("room@conf.example", "book_nick", "bp")])

# 3. Sending while not joined queues, rejoins, then flushes in order ---------
c3 = _client()
room = "room@conf.example"
c3.groupchats[room] = _gi(nick="me", password="pw", joined=False)
sent = []
def _join3(room, nick, password="", save_bookmark=False):
    sent.append(("join", room, nick, password))
    c3._muc_join_tasks[room] = _DummyTask()


c3.join_muc = _join3
c3._compose_message = lambda room, body, **kw: (
    SimpleNamespace(send=lambda b=body: sent.append(("msg", b))), "id")
c3.send_muc_message(room, "first")
c3.send_muc_message(room, "second")
check("messages to an unjoined room are queued, not sent",
      [x for x in sent if x[0] == "msg"] == []
      and [x["body"] for x in c3._muc_pending_messages[room]]
      == ["first", "second"])
check("sending to an unjoined room starts its rejoin once",
      [x for x in sent if x[0] == "join"]
      == [("join", room, "me", "pw")]
      and room in c3.autojoin_rooms)
c3.groupchats[room].joined = True
c3._flush_muc_outbox(room)
check("queued messages flush in order after muc_joined",
      sent[-2:] == [("msg", "first"), ("msg", "second")]
      and room not in c3._muc_pending_messages)

# 4. Disconnected joined room: queue now, reset+restore on next session ----
c4 = _client(connected=False)
c4.groupchats[room] = _gi(nick="me4", password="p4", joined=True)
sent4 = []
c4.join_muc = lambda room, nick, password="", save_bookmark=False: (
    sent4.append(("join", room, nick, password)))
c4._compose_message = lambda room, body, **kw: (
    SimpleNamespace(send=lambda b=body: sent4.append(("msg", b))), "id")
c4.send_muc_message(room, "offline")
check("sending while disconnected queues without contacting the room",
      sent4 == [] and len(c4._muc_pending_messages[room]) == 1)
c4._reset_muc_session_state()
c4.xmpp.is_connected = lambda: True
c4._restore_previous_muc_rooms()
check("queued offline message survives reset and restores the room",
      sent4 == [("join", room, "me4", "p4")])
c4.groupchats[room].joined = True
c4._flush_muc_outbox(room)
check("offline queued message is delivered after the restore join",
      sent4[-1] == ("msg", "offline"))

# 5. Final failure drops the queue with a visible client event ------------
c5 = _client()
c5.groupchats[room] = _gi(joined=False)
c5.join_muc = lambda *a, **k: None
c5.send_muc_message(room, "doomed")
c5.emitted.clear()
dropped = c5.drop_muc_outbox(room, "forbidden")
check("dropping a failed outbox reports the lost messages",
      dropped == 1 and room not in c5._muc_pending_messages
      and c5.emitted == [("muc_send_failed", room, "forbidden", 1)])

# 6. MainWindow clears stale participant rows on session reset/join --------
win = MainWindow(app)
win._idle_timer.stop()
win._suspend_timer.stop()
win._memory_timer.stop()
win._client = None


class _FakeChat:
    def __init__(self):
        self._history = [{"body": "existing"}]
        self.updates = []
        self.statuses = []
        self.self_nicks = []

    def update_muc_users(self, users, self_nick=""):
        self.updates.append((list(users), self_nick))

    def set_self_nick(self, nick):
        self.self_nicks.append(nick)

    def set_subject(self, subjects):
        pass

    def set_bookmarked(self, value):
        pass

    def add_status(self, text, ts):
        self.statuses.append(text)


fake_chat = _FakeChat()
room2 = "obshenie@conference.jabberworld.info"
win._muc_users = {room2: {"old": {"nick": "old", "show": "online"}}}
win._muc_joined = {room2}
win._muc_join_grace = {room2: 1.0}
win._muc_join_tries = {room2: 2}
win._muc_autojoin_tries = {room2: 2}
win._muc_user_nick_change_from = {room2: "old"}
win._muc_self_nicks = {room2: "me"}
win._muc_moderation = {room2: {"ignored": True}}
win._muc_moderation_pending = {room2}
win._chat_window.get_chat = lambda r: fake_chat if r == room2 else None
win._chat_window.set_chat_title = lambda *a, **k: None
win._apply_muc_admin = lambda r: None
win._apply_muji_support = lambda r: None
win._apply_omemo_support = lambda r: None
win._sync_conference_roster = lambda r: None
win._schedule_mds_reconcile = lambda r, force=False: None

win._on_muc_session_reset([room2])
check("session reset clears stale MainWindow occupants and join flags",
      room2 not in win._muc_users and room2 not in win._muc_joined
      and room2 not in win._muc_join_grace
      and room2 not in win._muc_join_tries
      and room2 not in win._muc_autojoin_tries
      and room2 not in win._muc_user_nick_change_from
      and fake_chat.updates[-1] == ([], "me"))
win._on_muc_session_reset([room2])
win._chat_window.get_chat = lambda r: fake_chat if r == room2 else None
win._muc_self_nicks[room2] = "me"
win._muc_users[room2] = {"ghost": {"nick": "ghost"}}
win._muc_joined.discard(room2)
win._on_muc_joined(room2, "Topic", ["alice", "bob"])
check("fresh muc_joined replaces old occupants instead of merging",
      set(win._muc_users[room2]) == {"alice", "bob"}
      and {u["nick"] for u in fake_chat.updates[-1][0]} == {"alice", "bob"})
check("muc_send_failed adds a visible status line",
      (win._on_muc_send_failed(room2, "forbidden", 2),
       any("forbidden" in s and "2" in s for s in fake_chat.statuses))[1])

# 7. only a new session resets; SM resume keeps memberships ---------------
start_src = inspect.getsource(JabberClient._on_session_start)
resume_src = inspect.getsource(JabberClient._on_session_resumed)
check("new session resets MUC state after binding",
      start_src.index("self._reset_muc_session_state()")
      < start_src.index("self.send_presence()"))
check("session start restores rooms after initial presence before bookmarks",
      start_src.index("self.send_presence()")
      < start_src.index("self._restore_previous_muc_rooms()")
      < start_src.index("self._autojoin_bookmarks()"))
check("SM resume keeps the live MUC memberships",
      "_reset_muc_session_state" not in resume_src
      and "_restore_previous_muc_rooms" not in resume_src)

win.close()
print("FAILURES:", FAILURES if FAILURES else "none")
sys.exit(1 if FAILURES else 0)
