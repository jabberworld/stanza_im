"""Unread read/seen point and MDS publication regression tests.

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_read_point_sync.py
"""
import asyncio
import os
import sys
import tempfile
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_SCRATCH = tempfile.mkdtemp(prefix="stanza_read_point_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stanza_im.core import history, unread_state
from stanza_im.ui.chat_widget import ChatWidget
from stanza_im.ui.main_window import MainWindow

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


class _Chat:
    def __init__(self, newest, seen, *, remaining=0, bottom=True):
        self.newest = dict(newest)
        self.seen = dict(seen)
        self.remaining = remaining
        self.bottom = bottom
        self.read_marks = 0
        self.read_point = None
        self.moved = 0

    def mark_visible_unread(self, move_divider=True):
        return self.remaining

    def take_seen_move(self):
        return False

    def mark_visible_mentions(self):
        return 0

    def seen_anchor(self):
        return dict(self.seen)

    def read_anchor(self):
        return dict(self.newest)

    def at_bottom(self):
        return self.bottom

    def mark_read(self):
        self.read_marks += 1

    def set_read_point(self, anchor):
        self.moved += 1
        self.read_point = dict(anchor)
        self.seen = dict(anchor)


class _Client:
    def __init__(self):
        self.published = []

    def mds_mark_displayed(self, jid, sid=""):
        self.published.append((jid, sid))


def _probe(entry, chat, client, jid="room@example"):
    win = MainWindow.__new__(MainWindow)
    win._unread_chats = {jid: entry}
    win._chat_window = SimpleNamespace(
        get_chat=lambda _jid: chat, current_jid=lambda: jid)
    win._client = client
    win._mds_pending_sid = ""
    win._mds_pending_jid = ""
    win._mds_throttle_ms = 3000
    win._mds_throttle_timer = SimpleNamespace(
        start=lambda *_args: None)
    win._recount_unread = lambda: None
    win._refresh_unread_badge = lambda _jid: None
    win._push_unread_to_chat = lambda _jid: None
    win._schedule_unread_save = lambda: None
    win._sync_tray_blink = lambda: None
    win._chat_area_available = lambda: True
    win._chat_area_active = lambda: True
    win._unread_total = 0
    assert jid in win._unread_chats
    return win


# 1. Visible clearing at the bottom publishes the newest row, not the topmost
#    visible unread row (losslessclub/xenius/tren bug).
entry = dict(unread_state.blank(), unread=2,
             read_ref="old", read_ts="2026-10-02T10:00:00Z",
             read_sid="old-read",
             seen_ref="first-unread", seen_ts="2026-10-02T10:01:00Z",
             seen_sid="old-seen")
chat = _Chat(
    newest={"ref": "newest", "ts": "2026-10-02T10:03:00Z", "sid": "new-sid"},
    seen={"ref": "first-unread", "ts": "2026-10-02T10:01:00Z",
          "sid": "old-seen"},
    remaining=0)
client = _Client()
win = _probe(entry, chat, client)
MainWindow._apply_visible_unread(win, "room@example", 16)
check("clearing unread at the bottom advances through the newest row",
      entry["unread"] == 0 and entry["read_sid"] == "new-sid"
      and entry["seen_sid"] == "new-sid"
      and entry["read_ts"] == "2026-10-02T10:03:00Z")
check("the widget seen point is advanced too",
      chat.moved == 1 and chat.read_point["sid"] == "new-sid"
      and chat.read_marks == 1)
check("the newest stanza-id is queued for MDS, not the stale seen id",
      (win._mds_pending_jid, win._mds_pending_sid)
      == ("room@example", "new-sid"))

# 2. An already-read chat at the bottom still republishes the newest row; a
#    stale seen point must not roll the shared MDS node backwards.
entry = dict(unread_state.blank(), unread=0,
             read_ref="old", read_ts="2026-10-02T10:00:00Z",
             read_sid="old-read",
             seen_ref="old", seen_ts="2026-10-02T10:00:00Z",
             seen_sid="old-read")
chat = _Chat(
    newest={"ref": "own", "ts": "2026-10-02T10:05:00Z", "sid": "own-sid"},
    seen={"ref": "old", "ts": "2026-10-02T10:00:00Z", "sid": "old-read"},
    remaining=0)
client = _Client()
win = _probe(entry, chat, client)
saved = []
win._schedule_unread_save = lambda: saved.append(1)
MainWindow._apply_visible_unread(win, "room@example", 16)
check("a read chat at the bottom advances its stored displayed point",
      entry["read_sid"] == "own-sid" and entry["seen_sid"] == "own-sid"
      and chat.moved == 1)
check("the stale seen anchor is not republished",
      win._mds_pending_sid == "own-sid" and saved)

# 2b. At the bottom with older unread rows still above the viewport, the
#     partial topmost-visible-unread point is published, not the newest row.
entry = dict(unread_state.blank(), unread=5,
             read_ref="old", read_ts="2026-10-02T10:00:00Z",
             read_sid="old-read")
chat = _Chat(
    newest={"ref": "newest", "ts": "2026-10-02T10:09:00Z", "sid": "newest-sid"},
    seen={"ref": "visible-top", "ts": "2026-10-02T10:05:00Z",
          "sid": "partial-sid"},
    remaining=3)
client = _Client()
win = _probe(entry, chat, client)
MainWindow._apply_visible_unread(win, "room@example", 16)
check("a partially visible long block at the bottom keeps partial progress",
      entry["unread"] == 3 and entry["seen_sid"] == "partial-sid"
      and win._mds_pending_sid == "partial-sid"
      and chat.moved == 0)

# 3. Scroll-to-bottom report with our own newest MUC echo.
entry = dict(unread_state.blank(), unread=1,
             read_ref="am-old", read_ts="2026-10-02T10:00:00Z",
             read_sid="am-old")
chat = _Chat(
    newest={"ref": "own-reply", "ts": "2026-10-02T10:10:00Z",
            "sid": "own-sid"},
    seen={"ref": "am", "ts": "2026-10-02T10:05:00Z", "sid": "am-sid"},
    remaining=0)
client = _Client()
win = _probe(entry, chat, client)
MainWindow._on_chat_last_seen(
    win, "room@example", "own-reply", "2026-10-02T10:10:00Z", "own-sid")
check("a bottom seen report clears unread to the newest own reply",
      entry["unread"] == 0 and entry["read_sid"] == "own-sid"
      and entry["seen_sid"] == "own-sid"
      and chat.read_marks == 1)
check("the bottom report publishes the newest row's sid",
      win._mds_pending_sid == "own-sid")

# 4. Smartwatch/phone reply while the Stanza tab is inactive or scrolled up:
#    the local anchor and MDS stay untouched, and startup reconstruction keeps
#    the earlier AM message unread.
ROOM = "tren@example.org"
history.store_message(ROOM, "incoming", "previous", "2026-10-02T10:00:00Z",
                      sender="AM", archive_id="old-am", stanza_id="old-am",
                      message_id="old-am", skip_existing=True)
history.store_message(ROOM, "incoming", "AM message", "2026-10-02T10:05:00Z",
                      sender="AM", archive_id="am-1", stanza_id="am-1",
                      message_id="am-1", skip_existing=True)
history.store_message(ROOM, "incoming", "my reply", "2026-10-02T10:10:00Z",
                      sender="rain", archive_id="own-1", stanza_id="own-1",
                      message_id="own-1", skip_existing=True)
entry = dict(unread_state.blank(), unread=1,
             read_ref="old-am", read_ts="2026-10-02T10:00:00Z",
             read_sid="old-am")
chat = _Chat(
    newest={"ref": "own-1", "ts": "2026-10-02T10:10:00Z", "sid": "own-1"},
    seen={"ref": "old-am", "ts": "2026-10-02T10:00:00Z", "sid": "old-am"},
    bottom=False)
client = _Client()
win = _probe(entry, chat, client, jid=ROOM)
win._chat_area_available = lambda: False
check("an inactive/not-at-bottom tab never advances the read point",
      MainWindow._sync_active_read_point(win, ROOM) == {}
      and entry["read_sid"] == "old-am" and client.published == []
      and chat.read_point is None)


class _RecomputeProbe:
    def __init__(self, entry):
        self._unread_chats = {ROOM: entry}
        self._mds_remote = {ROOM: "old-am"}
        self._muc_self_nicks = {ROOM: "rain"}
        self._muc_joined = {ROOM}
        self._known_conferences = {ROOM}
        self._client = None
        self._chat_window = None
        self.unread_changed = SimpleNamespace(emit=lambda: None)
        self._is_conference_jid = lambda _key: True
        self.published = []
        self.saved = 0

    async def _mds_point_sid(self, _key, _entry, _ts):
        return "old-am"

    def _publish_mds_point(self, key, sid):
        self.published.append((key, sid))

    def _refresh_unread_badge(self, _key):
        pass

    def _push_unread_to_chat(self, _key):
        pass

    def _recount_unread(self):
        pass

    def _schedule_unread_save(self):
        self.saved += 1


rec = _RecomputeProbe(entry)
asyncio.run(MainWindow._recompute_global_unread(
    rec, {ROOM}, "2026-10-02T10:00:00Z"))
check("a reply sent elsewhere does not reset unread when the tab is inactive",
      rec._unread_chats[ROOM]["unread"] == 1
      and rec._unread_chats[ROOM]["read_sid"] == "old-am")

# 5. The same view active and at the bottom DOES move the point to the newest
#    own message and publishes its stanza-id through MDS.
entry = dict(unread_state.blank(), unread=0,
             read_ref="old-am", read_ts="2026-10-02T10:00:00Z",
             read_sid="old-am")
chat = _Chat(
    newest={"ref": "own-1", "ts": "2026-10-02T10:10:00Z", "sid": "own-1"},
    seen={"ref": "old-am", "ts": "2026-10-02T10:00:00Z", "sid": "old-am"},
    bottom=True)
client = _Client()
win = _probe(entry, chat, client, jid=ROOM)
win._mds_pending_jid = ROOM
win._mds_pending_sid = "old-am"
MainWindow._sync_active_read_point(win, ROOM)
check("an active bottom tab advances to the newest own reply",
      entry["read_sid"] == "own-1" and entry["seen_sid"] == "own-1"
      and chat.read_point["sid"] == "own-1")
check("the active bottom tab publishes that point immediately",
      client.published == [(ROOM, "own-1")])
check("a superseded queued MDS point cannot be flushed later",
      win._mds_pending_sid == "" and win._mds_pending_jid == "")
MainWindow._flush_mds_pending(win)
check("flushing after the immediate publish sends nothing stale",
      client.published == [(ROOM, "own-1")])

# 5b. A bottom report in an already-read active chat also advances the point.
entry = dict(unread_state.blank(), unread=0,
             read_ref="old-am", read_ts="2026-10-02T10:00:00Z",
             read_sid="old-am")
chat = _Chat(
    newest={"ref": "own-1", "ts": "2026-10-02T10:10:00Z", "sid": "own-1"},
    seen={"ref": "old-am", "ts": "2026-10-02T10:00:00Z", "sid": "old-am"},
    bottom=True)
client = _Client()
win = _probe(entry, chat, client, jid=ROOM)
MainWindow._on_chat_reached_bottom(win, ROOM)
check("an active bottom event in a read chat publishes the newest row",
      client.published == [(ROOM, "own-1")]
      and entry["read_sid"] == "own-1")

# 6. A newer displayed point published later by another client advances the
#    local anchor/unread state (for the room it moves through MDS).
history.store_message(ROOM, "incoming", "later", "2026-10-02T10:20:00Z",
                      sender="AM", archive_id="am-2", stanza_id="am-2",
                      message_id="am-2", skip_existing=True)
entry = dict(unread_state.blank(), unread=2,
             read_ref="old-am", read_ts="2026-10-02T10:00:00Z",
             read_sid="old-am")
rec2 = _RecomputeProbe(entry)
rec2._mds_remote = {ROOM: "am-2"}
asyncio.run(MainWindow._recompute_global_unread(
    rec2, {ROOM}, "2026-10-02T10:00:00Z"))
check("a remote MDS point moves the local read anchor forward",
      rec2._unread_chats[ROOM]["read_sid"] == "am-2"
      and rec2._unread_chats[ROOM]["read_ts"] == "2026-10-02T10:20:00Z"
      and rec2._unread_chats[ROOM]["unread"] == 0)

# 7. An older remote MDS point never rolls a newer local point back.
entry = dict(unread_state.blank(), unread=0,
             read_ref="own-1", read_ts="2026-10-02T10:10:00Z",
             read_sid="own-1",
             seen_ref="own-1", seen_ts="2026-10-02T10:10:00Z",
             seen_sid="own-1")
old_anchor = (entry["read_sid"], entry["read_ts"])
win = MainWindow.__new__(MainWindow)
win._unread_chats = {ROOM: entry}
win._store_read_state = lambda _key, _entry: None
win._schedule_unread_save = lambda: None
MainWindow._set_mds_anchor(win, ROOM, "old-am", "2026-10-02T10:00:00Z")
check("an older remote point is ignored",
      (entry["read_sid"], entry["read_ts"]) == old_anchor)

# 8. ChatWidget.set_read_point advances both seen and last-seen anchors.
cw = ChatWidget.__new__(ChatWidget)
cw._seen_ref = cw._seen_ts = cw._seen_sid = ""
cw._last_seen_ref = cw._last_seen_ts = cw._last_seen_sid = ""
cw._seen_at = 0.0
cw.set_read_point({"ref": "r1", "ts": "2026-10-02T10:10:00Z",
                   "sid": "s1"})
check("the widget's seen anchor points at the newest row",
      cw.seen_anchor() == {"ref": "r1", "ts": "2026-10-02T10:10:00Z",
                           "sid": "s1"}
      and cw._last_seen_sid == "s1")

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("All read-point sync tests passed.")
