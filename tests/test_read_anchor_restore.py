"""Offscreen tests for resuming an unread chat on its read anchor.

A conversation with unread messages must open with **all** of the new messages
already on screen — there is no forward pager any more.  The persisted read
anchor then only does two things: it places the "unread messages" separator
above the first unseen message and it is the position the window opens at.  The
separator stays in the window until the chat is reopened.

Run with:
    LD_LIBRARY_PATH=$HOME/.local/qtlibs/usr/lib/x86_64-linux-gnu \
    QT_QPA_PLATFORM=offscreen python3 tests/test_read_anchor_restore.py
"""
import asyncio
import os
import sys
import tempfile

_SCRATCH = tempfile.mkdtemp(prefix="stanza_anchor_")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtCore, QtWidgets  # noqa: E402

from stanza_im.core import history  # noqa: E402
from stanza_im.i18n import load as i18n_load  # noqa: E402
from stanza_im.ui import chat_themes  # noqa: E402
from stanza_im.ui.chat_themes import ChatThemeFactory  # noqa: E402
from stanza_im.ui.chat_widget import ChatWidget  # noqa: E402

i18n_load("en")

_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_mw_src = open(os.path.join(_root, "stanza_im", "ui", "main_window.py"),
               encoding="utf-8").read()
_cw_src = open(os.path.join(_root, "stanza_im", "ui", "chat_widget.py"),
               encoding="utf-8").read()
_cv_src = open(os.path.join(_root, "stanza_im", "ui", "chat_view.py"),
               encoding="utf-8").read()
_ct_src = open(os.path.join(_root, "stanza_im", "ui", "chat_themes.py"),
               encoding="utf-8").read()

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


def method_source(src, name):
    """The body of ``<class>.<name>`` from the bundled source."""
    start = src.index(f"def {name}(")
    end = src.find("\n    def ", start + 1)
    return src[start:end if end > 0 else len(src)]


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class _View:
    """Recording ChatView stand-in (no WebEngine, no layout)."""

    is_qml = False
    supports_prepared = False

    def __init__(self):
        self.messages = []
        self.statuses = []
        self.scrolled = []
        self.cleared = 0
        self.seeded = []
        self.highlighted = []
        self.flashed = 0
        self.separators_cleared = 0
        self.bottom_scrolls = 0
        self.bottom = False
        self.mention_count = 0
        self.unseen_count = None
        self.unseen_target = None
        self._deferred_scroll = None
        self._anchor_scroll = None
        self._anchor_restore_pending = False
        self._pending_anchor_ref = ""
        self._scroll_suspended = False
        self._ready = True
        self._near_top_hit = False
        self._bottom_locked = False

    def reports_seen_allowed(self):
        return True

    def consume_anchor_move(self):
        return False

    def clear(self):
        self.cleared += 1
        self.messages = []
        self.statuses = []

    def add_message(self, **kwargs):
        self.messages.append(kwargs)

    def add_status(self, text, ts=""):
        self.statuses.append(text)

    def scroll_to_message(self, message_id, highlight=True, timestamp="",
                          anchor_restore=False):
        self.scrolled.append(message_id)

    def scroll_to_time(self, timestamp, anchor_restore=False):
        self.scrolled.append(timestamp)

    def scroll_to_bottom(self):
        self.bottom_scrolls += 1

    def highlight_message(self, message_id):
        self.highlighted.append(message_id)

    def flash_unread_separator(self):
        self.flashed += 1

    def scroll_fraction(self):
        return 1.0

    def is_scrolled_up(self):
        return self.bottom

    def seed_unseen(self, count, target_id=""):
        if count:
            self.seeded.append((count, target_id))

    def clear_unread_separator(self):
        self.separators_cleared += 1
        return True

    def set_mention_count(self, count):
        self.mention_count = int(count or 0)

    def set_unseen_count(self, count, target_id=None):
        self.unseen_count = int(count or 0)
        if target_id is not None:
            self.unseen_target = target_id

    def set_unseen_target(self, target_id):
        self.unseen_target = target_id

    def __getattr__(self, name):
        return lambda *a, **k: None


def row(stamp, body, mid, direction="incoming", sender="Bob"):
    return {"sender": sender, "body": body, "timestamp": stamp,
            "direction": direction, "origin_id": mid, "message_id": mid}


class _Emitter:
    """A stand-in for a pyqtBoundSignal on an uninitialised widget."""

    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        for slot in self.slots:
            slot(*args)


class _Widget(ChatWidget):
    """ChatWidget with a recordable ``bottom_reached`` (no QWidget init)."""

    bottom_reached = _Emitter()


def widget(jid="bob@example.com"):
    w = _Widget.__new__(_Widget)
    w.jid = jid
    w.display_name = "Bob"
    w.is_muc = False
    w._view = _View()
    w._history = []
    w._messages = []
    w._status_lines = []
    w._cleared = False
    w._preserve_fraction = None
    w._restore_anchor = {}
    w._released = False
    w._unread_boundary = {}
    w._unread_marker_shown = False
    w._unread_armed = False
    w._unread_passed = False
    w._unread_resolving = False
    w._mention_refs = []
    w._self_nick = ""
    w._seen_ref = ""
    w._seen_ts = ""
    w._seen_sid = ""
    w._seen_at = 0.0
    w._last_seen_ref = ""
    w._last_seen_ts = ""
    w._last_seen_sid = ""
    w._anchor_bottom = False
    w._moderation_enabled = False
    w._show_muc_hats = False
    w._colored_muc_nicks = False
    w._users = {}
    w._subjects = {}
    w._last_sender = None
    w._show_avatars = False
    w._jump_pending = ""
    w._jump_pages = 0
    w._db_exhausted = False
    w._server_exhausted = False
    w._hist_loading = False
    w._server_fetching = False
    w._window_size = 50
    w._start_task = lambda coro: None
    return w


def muc_widget(jid="room@conf.example", nick="me"):
    """A ``widget()`` marked as a conference with our own nickname known."""
    w = widget(jid)
    w.is_muc = True
    w._self_nick = nick
    return w


ANCHOR = {"ref": "m-3", "ts": "2026-10-02T10:03:00Z", "sid": "sid-3"}

# 0b. the server stanza-id reaches the rendered row and the MDS anchor ---------
w = widget()
w.add_message(sender="Bob", body="with sid",
              timestamp="2026-10-02T10:01:00Z", direction="incoming",
              reply_able_id="m-1", stanza_id="sid-1")
check("the server stanza-id reaches the rendered row",
      w._view.messages[-1]["stanza_id"] == "sid-1")
check("the read anchor publishes the server stanza-id",
      w.read_anchor()["sid"] == "sid-1")

# 1. the window holds every message, the anchor only separates the block -------
w = widget()
w.set_history([row("2026-10-02T10:01:00Z", "one", "m-1"),
               row("2026-10-02T10:02:00Z", "two", "m-2"),
               row("2026-10-02T10:03:00Z", "three", "m-3"),
               row("2026-10-02T10:04:00Z", "four", "m-4")],
              50, False, anchor=ANCHOR)
check("the whole window is rendered up front",
      [m["body"] for m in w._view.messages]
      == ["one", "two", "three", "four"])
check("the separator lands above the first message past the anchor",
      [m["body"] for m in w._view.messages if m["unread_marker"]] == ["four"])
check("the boundary is kept for the reopening",
      w.unread_boundary.get("ref") == "m-3")

# 2. no anchor → no separator ---------------------------------------------------
w = widget()
w.set_history([row("2026-10-02T10:01:00Z", "one", "m-1")], 50, False)
check("a re-read conversation carries no separator",
      not any(m["unread_marker"] for m in w._view.messages))
check("the window opens at the newest message", w._anchor_bottom)

# 3. a read point older than the window waits for the archive -------------------
w = widget()
w.set_history([row("2026-10-02T10:04:00Z", "four", "m-4"),
               row("2026-10-02T10:05:00Z", "five", "m-5")],
              50, False, anchor=ANCHOR)
check("an unread block larger than the window defers the separator",
      w._unread_resolving
      and not any(m["unread_marker"] for m in w._view.messages))
w._history = [row("2026-10-02T10:02:00Z", "read", "m-2"),
              row("2026-10-02T10:03:00Z", "last read", "m-3"),
              row("2026-10-02T10:04:00Z", "four", "m-4"),
              row("2026-10-02T10:05:00Z", "five", "m-5")]
w._view.messages = []
w._finish_unread_resolve(w._history[1])
check("the separator is placed once the window is complete",
      [m["body"] for m in w._view.messages if m["unread_marker"]] == ["four"])
check("the resume scrolls to the read point",
      w._view.scrolled == ["m-3"] and not w._unread_resolving)

# 3b. an unresolvable read point falls back to the first message ---------------
w = widget()
w.set_history([row("2026-10-02T10:04:00Z", "four", "m-4")],
              50, False, anchor=ANCHOR)
w._view.messages = []
w._finish_unread_resolve(None)
check("a read point the archive cannot reach marks the first message",
      [m["body"] for m in w._view.messages if m["unread_marker"]] == ["four"])

# 3b2. a timestamp-only read point never waits ---------------------------------
w = widget()
w.set_restore_anchor({"ref": "", "ts": ANCHOR["ts"], "sid": ""})
w.set_history([row("2026-10-02T10:04:00Z", "four", "m-4")],
              50, False, anchor={"ref": "", "ts": ANCHOR["ts"]})
check("a timestamp-only read point also waits for its page",
      w._unread_resolving)
w._view.messages = []
w._restore_from_anchor()
check("a timestamp-only read point places the separator anyway",
      not w._unread_resolving
      and [m["body"] for m in w._view.messages if m["unread_marker"]] == ["four"])
check("the unread divider (not the message) is flashed",
      w._view.flashed == 1 and w._view.highlighted == [])
_restore_src = method_source(_cw_src, "_restore_from_anchor")
check("a missing anchor ref is paged before its timestamp fallback",
      _restore_src.index("_jump_to_message(ref") <
      _restore_src.index("_entry_before_or_at("))
check("the anchor scroll itself never flashes a message",
      "highlight=False" in method_source(_cw_src, "_restore_from_anchor"))
check("an anchor found after paging does not flash a message",
      "highlight=not fallback_unread" in
      method_source(_cw_src, "_finish_unread_resolve")
      and "fallback_unread=fallback_unread"
      in method_source(_cw_src, "_load_jump_pages_async"))

# 3c. the separator is emitted once per render ---------------------------------
w = widget()
w.set_history([row("2026-10-02T10:02:00Z", "two", "m-2"),
               row("2026-10-02T10:03:00Z", "three", "m-3"),
               row("2026-10-02T10:04:00Z", "four", "m-4")],
              50, False, anchor=ANCHOR)
check("a reachable read point separates immediately",
      [m["body"] for m in w._view.messages if m["unread_marker"]] == ["four"])
w._view.messages = []
w._render_all()
check("a re-render re-emits the separator exactly once",
      len([m for m in w._view.messages if m["unread_marker"]]) == 1)

# 3d. a never-read conversation treats the whole window as unread --------------
w = muc_widget()
w.set_history([row("2026-10-02T10:01:00Z", "one", "m-1"),
               row("2026-10-02T10:02:00Z", "hey me", "m-2"),
               row("2026-10-02T10:03:00Z", "three", "m-3")],
              50, False, anchor={"ref": "", "ts": "", "sid": ""})
check("a never-read conversation does not wedge the separator",
      not w._unread_resolving
      and [m["body"] for m in w._view.messages if m["unread_marker"]] == ["one"])
check("the whole window is counted as unread",
      w._view.seeded and w._view.seeded[0][0] == 3)
check("its mentions are rebuilt for the @ button",
      bool(w._mention_refs))
check("it opens at the start of the unread block",
      w._restore_anchor.get("ref") == "m-1")

# 3e. mentions are rebuilt once the archive reaches the read point -------------
w = muc_widget()
w.set_history([row("2026-10-02T10:04:00Z", "four", "m-4"),
               row("2026-10-02T10:05:00Z", "hey me", "m-5")],
              50, False, anchor=ANCHOR)
check("a block past the window defers its mentions",
      w._unread_resolving and not w._mention_refs)
w._history = [row("2026-10-02T10:02:00Z", "read", "m-2"),
              row("2026-10-02T10:03:00Z", "last read", "m-3"),
              row("2026-10-02T10:04:00Z", "four", "m-4"),
              row("2026-10-02T10:05:00Z", "hey me", "m-5")]
w._view.messages = []
w._finish_unread_resolve(w._history[1])
check("the mentions are rebuilt after the deferred resolve",
      bool(w._mention_refs))

# 3f. last-seen never advances while the view sits at the bottom ---------------
w = muc_widget()
w.set_history([row("2026-10-02T10:03:00Z", "three", "m-3"),
               row("2026-10-02T10:04:00Z", "four", "m-4")],
              50, False, anchor=ANCHOR)
w._view.bottom = False
w._on_last_seen("m-4", "2026-10-02T10:04:00Z", "sid-4")
check("a bottom view does not advance the seen point",
      w._seen_ref == "" and w._seen_ts == "")
w._view.bottom = True
w._on_last_seen("m-4", "2026-10-02T10:05:00Z", "sid-4")
check("a scrolled-up view records the seen point",
      w._seen_ts == "2026-10-02T10:05:00Z")

# A mention/jump can leave QML falsely reporting the bottom while the viewport
# still shows an older row.  That must advance partial progress, not freeze it.
w = muc_widget()
w.set_history([row("2026-10-02T10:03:00Z", "three", "m-3"),
               row("2026-10-02T10:04:00Z", "four", "m-4"),
               row("2026-10-02T10:05:00Z", "five", "m-5")],
              50, False, anchor=ANCHOR)
w._view.bottom = False
w._on_last_seen("m-4", "2026-10-02T10:04:00Z", "sid-4")
check("an older row on a false bottom advances the seen point",
      w._seen_ts == "2026-10-02T10:04:00Z")

w = muc_widget()
w.set_history([row("2026-10-02T10:03:00Z", "three", "m-3"),
               row("2026-10-02T10:04:00Z", "four", "m-4"),
               row("2026-10-02T10:05:00Z", "five", "m-5")],
              50, False, anchor=ANCHOR)
w._view.bottom = False
w._on_last_seen("m-5", "2026-10-02T10:05:00Z", "sid-5", force=True)
check("an explicit mention jump can advance even on a bottom report",
      w._seen_ts == "2026-10-02T10:05:00Z")

# 3g. the jump number mirrors the unread counter, the target the block ---------
w = widget()
w.set_history([row("2026-10-02T10:03:00Z", "three", "m-3"),
               row("2026-10-02T10:04:00Z", "four", "m-4"),
               row("2026-10-02T10:05:00Z", "five", "m-5")],
              50, False, anchor=ANCHOR)
w.set_unread_count(9)
check("the jump button takes the pushed unread count",
      w._view.unseen_count == 9)
w._view.bottom = True
w._on_last_seen("m-4", "2026-10-02T10:04:00Z", "sid-4")
check("scrolling moves the first-unseen target to the next message",
      w._view.unseen_target == "m-5")
# Re-showing the same message (scroll up then down) must not re-report it.
w._view.unseen_target = None
w._on_last_seen("m-4", "2026-10-02T10:04:00Z", "sid-4")
check("re-showing an already seen message is ignored",
      w._view.unseen_target is None)
check("scrolling does not overwrite the pushed unread count",
      w._view.unseen_count == 9)
w.set_unread_count(0)
check("a zero pushed count is applied",
      w._view.unseen_count == 0)
w._view.set_unseen_count(0, "")
check("a zero pushed count with a target clears it",
      w._view.unseen_target == "")

# 3h. shown mentions leave the @ first-click target list ----------------------
w = muc_widget()
w.set_history([row("2026-10-02T10:03:00Z", "read", "m-3"),
               row("2026-10-02T10:04:00Z", "hey me", "m-4"),
               row("2026-10-02T10:05:00Z", "hey me again", "m-5")],
              50, False, anchor=ANCHOR)
check("both mentions are targets on open",
      w._mention_refs == ["m-4", "m-5"])
w._view.bottom = True
w._on_last_seen("m-4", "2026-10-02T10:04:00Z", "sid-4")
check("the shown mention leaves the @ target list",
      w._mention_refs == ["m-5"])

# 4. a timestamp-only anchor falls back to time ---------------------------------
w = widget()
w.set_history([row("2026-10-02T10:01:00Z", "one", "m-1"),
               row("2026-10-02T10:02:00Z", "two", "m-2")],
              50, False, anchor={"ts": "2026-10-02T10:01:30Z"})
check("without a reference the timestamp decides the separator",
      [m["body"] for m in w._view.messages if m["unread_marker"]] == ["two"])
w.set_restore_anchor({"ts": "2026-10-02T10:01:30Z"})
w._restore_from_anchor()
check("a timestamp-only anchor lands on the newest older message",
      w._view.scrolled == ["m-1"])

# 4b. the anchor request survives until the view confirms it -------------------
w = widget()
w._history = [row("2026-10-02T10:01:00Z", "one", "m-1"),
              row("2026-10-02T10:02:00Z", "two", "m-2")]
w.set_restore_anchor({"ts": "2026-10-02T10:01:30Z"})
w._restore_from_anchor()
check("the anchor request is kept until the scroll is confirmed",
      w._restore_anchor.get("ts") == "2026-10-02T10:01:30Z")
w._on_anchor_visible()
check("a confirmed anchor drops the request",
      not w._restore_anchor)

# 5. unread arriving in a background tab gets its own separator ------------------
w = widget()
w.set_history([row("2026-10-02T10:01:00Z", "one", "m-1")], 50, False)
check("a read tab starts without a boundary", not w.unread_boundary)
w.add_message("Bob", "live", "2026-10-02T10:02:00Z", message_id="m-9")
check("a read tab renders without a separator",
      not any(m["unread_marker"] for m in w._view.messages))
w.note_unread_arrival()
check("a read tab takes the newest message on screen as its boundary",
      w.unread_boundary.get("ts") == "2026-10-02T10:02:00Z")
w.add_message("Bob", "live", "2026-10-02T10:06:00Z", message_id="m-9")
check("an armed tab separates the message that just arrived",
      [m["body"] for m in w._view.messages if m["unread_marker"]] == ["live"])
w.add_message("Bob", "again", "2026-10-02T10:07:00Z", message_id="m-10")
check("later messages are not separated again",
      len([m for m in w._view.messages if m["unread_marker"]]) == 1)
w._view.messages = []
w._render_all()
check("the separator survives a re-render of a background tab",
      [m["body"] for m in w._view.messages if m["unread_marker"]] == ["again"])
w.set_unread_boundary(ANCHOR)
check("the boundary can be dropped again", w.unread_boundary == ANCHOR)

# 6. our own message keeps the separator where it is ----------------------------
w = widget()
w.set_history([row("2026-10-02T10:03:00Z", "three", "m-3")],
              50, False, anchor=ANCHOR)
w.add_message("me", "mine", "2026-10-02T10:06:00Z", direction="outgoing",
              message_id="m-10")
check("our reply stays inside the unread block",
      [m["body"] for m in w._view.messages if m["unread_marker"]] == ["mine"])

# 7. reaching the bottom takes the separator away ------------------------------
w = widget()
w.set_history([row("2026-10-02T10:03:00Z", "three", "m-3"),
               row("2026-10-02T10:04:00Z", "four", "m-4")],
              50, False, anchor=ANCHOR)
check("the divider is rendered while the block is unread",
      [m["body"] for m in w._view.messages if m["unread_marker"]] == ["four"])
w.mark_read()
check("reaching the bottom clears the boundary", not w.unread_boundary)
check("the rendered divider stays in place after marking read",
      w._view.separators_cleared == 0 and w._view.cleared == 1
      and [m["body"] for m in w._view.messages if m["unread_marker"]]
      == ["four"])
check("the visual marker stays tracked after marking read",
      w._divider_visible is True)
w._on_divider_passed()
check("a passed marker is removed once it scrolls out",
      w._view.separators_cleared == 1 and w._divider_visible is False)
w._render_all()
check("a re-render cannot resurrect the divider",
      not any(m["unread_marker"] for m in w._view.messages))
check("a re-render does not keep a stale visual marker",
      w._divider_visible is False)

# 8. a hidden first open re-arms the consumed anchor on show ------------------
w = widget()
w.set_history([row("2026-10-02T10:03:00Z", "three", "m-3"),
               row("2026-10-02T10:04:00Z", "four", "m-4")],
              50, False, anchor=ANCHOR)
w._restore_anchor = {}
w._view._anchor_restore_pending = True
w._view.scrolled.clear()
_single = QtCore.QTimer.singleShot
QtCore.QTimer.singleShot = staticmethod(lambda *a, **k: None)
try:
    w._replay_pending_anchor()
finally:
    QtCore.QTimer.singleShot = _single
check("show re-arms the anchor from the unread boundary",
      w._restore_anchor.get("ref") == "m-3")
w._restore_from_anchor()
check("the re-armed anchor actually scrolls to the read point",
      "m-3" in w._view.scrolled)
w = widget()
w.set_history([row("2026-10-02T10:04:00Z", "four", "m-4")],
              50, False, anchor=ANCHOR)
w.set_unread_boundary({})
check("clearing the boundary drops it", not w.unread_boundary)

# 7b. the jump button counts the block that is already on screen ----------------
w = widget()
w.set_history([row("2026-10-02T10:03:00Z", "three", "m-3"),
               row("2026-10-02T10:04:00Z", "four", "m-4"),
               row("2026-10-02T10:05:00Z", "five", "m-5"),
               row("2026-10-02T10:06:00Z", "six", "m-6")],
              50, False, anchor=ANCHOR)
check("the unseen block reaches the jump button with its first message",
      w._view.seeded == [(3, "m-4")])
w2 = widget()
w2.set_history([row("2026-10-02T10:01:00Z", "one", "m-1")], 50, False)
check("a read conversation seeds nothing", w2._view.seeded == [])
w3 = widget()
w3.set_history([row("2026-10-02T10:01:00Z", "one", "m-1"),
                row("2026-10-02T10:02:00Z", "two", "m-2")], 50, False)
w3._render_all()
check("a re-render does not recount the block", w3._view.seeded == [])

w4 = widget()
w4._unread_boundary = {"ref": "m-1", "ts": "2026-10-02T10:00:00Z"}
w4._unread_resolving = True
w4._seed_unseen([row("2026-10-02T10:04:00Z", "four", "m-4")])
check("the floating count is seeded while an anchor is resolving",
      w4._view.seeded == [(1, "m-4")])

# 7c. the @ button is rebuilt from the window -----------------------------------
w = widget()
w.is_muc = True
w._self_nick = "me"
w.set_history([row("2026-10-02T10:03:00Z", "read that", "m-3"),
               row("2026-10-02T10:04:00Z", "hey me, look", "m-4"),
               row("2026-10-02T10:05:00Z", "nothing here", "m-5"),
               row("2026-10-02T10:06:00Z", "me: ping?", "m-6")],
              50, False, anchor=ANCHOR)
check("mentions inside the unread block reach the @ button",
      w._mention_refs == ["m-4", "m-6"]
      and len(w._mention_refs) == 2)
w.mark_mentions_read()
check("reading the chat clears the @ button",
      w._mention_refs == [] and w._view.mention_count == 0)
w.mark_read()
w2 = widget()
w2.set_history([row("2026-10-02T10:04:00Z", "hey me", "m-4")], 50, False)
check("a read conversation has nothing to jump to", w2._mention_refs == [])

# 8. reaching the bottom marks the conversation read ---------------------------
w = widget()
w.set_history([row("2026-10-02T10:04:00Z", "four", "m-4")],
              50, False, anchor=ANCHOR)
emitted = []
w.bottom_reached.connect(lambda: emitted.append(True))
w.bottom_reached.emit()
check("the bottom of the full window marks the chat read", emitted == [True])
check("the view reports the bottom straight through",
      "view.bottom_reached.connect(self.bottom_reached)" in _cw_src)
check("there is no forward pager left in the widget",
      "load_newer" not in _cw_src and "stanza:newer" not in _cw_src
      and "_forward_bottom_reached" not in _cw_src)
check("there is no forward pager left in the view",
      "stanza-newer" not in _cv_src and "__stanzaNewerRef" not in _cv_src)
check("the archive forward pager is gone",
      not hasattr(history, "load_newer_timestamp")
      and not hasattr(history, "newer_available_timestamp"))

# 9. the theme renders the separator -------------------------------------------
factory = ChatThemeFactory()
html = factory.render_message(sender="Bob", body="hi", timestamp="12:00",
                              direction="incoming", unread_marker=True)
check("the separator is prepended to the message",
      html.startswith('<div class="stanza-unread">'))
check("the separator is not emitted without the flag",
      "stanza-unread" not in factory.render_message(
          sender="Bob", body="hi", timestamp="12:00", direction="incoming"))
check("an action line carries no separator",
      "stanza-unread" not in factory.render_action("Bob", "waves", "12:00"))
check("the separator size is relative, so it follows the chat font",
      "font-size: 0.85em" in chat_themes._UNREAD_CSS)
check("both chat pages carry the separator rule",
      _ct_src.count("{_UNREAD_CSS}") == 2)

# 10. the main window loads the tail and arms background tabs ------------------
load_async = method_source(_mw_src, "_load_history_async")
check("the window is the ordinary tail of the conversation",
      "history.load_history_async(jid, limit=window)" in load_async
      and "until=" not in load_async
      and "newer_available" not in load_async)
check("the anchor only reaches the separator", "anchor=anchor" in load_async)
arm = method_source(_mw_src, "_arm_unread_separator")
check("an unread message arms the separator of an open tab",
      "note_unread_arrival()" in arm
      and "note_unread_arrival()" not in method_source(_mw_src,
                                                       "_bump_unread"))
for handler in ("_on_message_received", "_on_muc_private_message",
                "_on_groupchat_message"):
    body = method_source(_mw_src, handler)
    check(f"{handler} arms the separator before the entry is rendered",
          body.index("_arm_unread_separator") < body.index("add_message"))
for handler in ("_on_message_received", "_on_muc_private_message"):
    body = method_source(_mw_src, handler)
    check(f"{handler} arms the separator only for background chats",
          "if not active:" in body
          and body.index("if not active:")
          < body.index("_arm_unread_separator"))

# 11. opening a conversation says nothing about what was read ------------------
focus_chat = method_source(_mw_src, "_focus_chat")
contact_open = method_source(_mw_src, "_on_contact_open")
check("opening a tab does not mark it read",
      "self._reset_unread(" not in focus_chat
      and "mds_mark_displayed(" not in focus_chat)
check("opening a contact does not mark it read either",
      "self._reset_unread(" not in contact_open
      and "mds_mark_displayed(" not in contact_open)
check("an unread tab is still resumed from its anchor",
      "if anchor:" in focus_chat
      and "chat.set_restore_anchor(anchor)" in focus_chat
      and "self._load_history(jid, anchor)" in focus_chat)
check("a hidden tab loads its archive when it is first shown",
      "elif is_new or not has_window:" in focus_chat
      and "self._load_history(jid)" in focus_chat)
check("repeated loads of one conversation are collapsed",
      "if jid in self._history_loading:" in
      method_source(_mw_src, "_load_history"))
check("a newer anchored load supersedes an anchor-less one",
      'anchor_ts == self._history_loading.get(jid, "")'
      in method_source(_mw_src, "_load_history")
      and "self._history_load_seq.get(jid) != seq"
      in method_source(_mw_src, "_load_history"))
_joined = method_source(_mw_src, "_on_muc_joined")
check("a joined room is restored in the background from its anchor",
      "anchor = self._restore_anchor_for(room)" in _joined
      and "if anchor:" in _joined
      and "self._load_history(room, anchor, background=True)" in _joined)

reached = method_source(_mw_src, "_on_chat_reached_bottom")
check("reaching the newest message is the one point that marks it read",
      "self._mark_chat_read(jid)" in reached)
_mark_read = method_source(_mw_src, "_mark_chat_read")
check("marking read clears the counters, divider and MDS state",
      "self._reset_unread(jid, anchor)" in _mark_read
      and '_current_timestamp()' in _mark_read
      and "chat.mark_read()" in _mark_read
      and "_publish_mds_displayed(jid, sid)" in _mark_read)
check("a background tab reaching the bottom stays unread",
      "if not jid or not self._chat_area_active():" in reached
      and "self._chat_window.current_jid() != jid" in reached)
check("a remote displayed state does not re-anchor a read conversation",
      "_reset_unread(key)" not in method_source(_mw_src, "_on_mds_displayed"))
for handler in ("_on_message_received", "_on_muc_private_message",
                "_on_groupchat_message"):
    body = method_source(_mw_src, handler)
    check(f"{handler} publishes displayed only at the bottom",
          "self._chat_at_bottom(" in body)
check("sending a message scrolls to the bottom, so it marks the chat read",
      "self._view.scroll_to_bottom()" in
      method_source(_cw_src, "add_message"))

# 11b. the jump number mirrors the roster unread counter -----------------------
_push = method_source(_mw_src, "_push_unread_to_chat")
check("the jump number comes from the conversation's unread counter",
      'entry["unread"]' in _push and "chat.set_unread_count(count)" in _push)
check("unread is not cleared before the first history window",
      "reason=not-loaded" in method_source(_mw_src, "_apply_visible_unread")
      and "_initial_load_done" in
      method_source(_mw_src, "_apply_visible_unread"))
check("the unread counter is pushed whenever it changes",
      "self._push_unread_to_chat(jid)" in method_source(_mw_src, "_bump_unread")
      and "self._push_unread_to_chat(jid)" in method_source(_mw_src, "_reset_unread")
      and "self._push_unread_to_chat(jid)" in
      method_source(_mw_src, "_on_chat_last_seen")
      and "self._push_unread_to_chat(jid)" in
      method_source(_mw_src, "_load_history"))
check("the widget forwards the count and refreshes the click target",
      "self._view.set_unseen_count(value)" in
      method_source(_cw_src, "set_unread_count")
      and "self._view.set_unseen_target(first)" in
      method_source(_cw_src, "_sync_jump_target_from_block")
      and "self._sync_jump_target_from_block()" in
      method_source(_cw_src, "_on_last_seen"))

# 12. a message arriving above the fold is not published as displayed ----------
at_bottom = method_source(_mw_src, "_chat_at_bottom")
check("the bottom test asks the tab, not the counters",
      "chat.at_bottom()" in at_bottom and "_view.is_scrolled_up()" in
      method_source(_cw_src, "at_bottom"))

# 13. the anchor survives a WebEngine document reset ---------------------------
scroll_to_message = method_source(_cv_src, "scroll_to_message")
on_load = method_source(_cv_src, "_on_load_finished")
check("a scroll to the anchor waits for a loaded page",
      "if not self._ready or self._pending:" in scroll_to_message
      and 'self._deferred_scroll = ("message"' in scroll_to_message)
check("the deferred scroll is replayed once the page finished loading",
      "self._flush_deferred_scroll()" in on_load)
check("buffered messages are in the DOM before the scroll is replayed",
      on_load.index('self._append_chunk("".join(pending))')
      < on_load.index("self._flush_deferred_scroll()"))

# 14. the floating mention button mirrors the jump button ----------------------
from stanza_im.ui.chat_view import ChatView as _CV  # noqa: E402

check("the mention label mirrors the jump label",
      _CV._mention_label(0) == "@"
      and _CV._mention_label(3) == "@ 3"
      and _CV._mention_label(120) == "@ 99+")
check("the floating buttons share a centred row container",
      "id = 'stanza-fabs'" in _cv_src
      and "id = 'stanza-jump'" in _cv_src
      and "id = 'stanza-mention'" in _cv_src)
check("the mention button is ordered left of the jump button",
      "d.style.order = '0'" in _cv_src and "d.style.order = '1'" in _cv_src)
check("the mention press is relayed by the scroll poll",
      "window.__stanzaMentionPress ? 1 : 0" in _cv_src
      and "self._on_mention_clicked()" in _cv_src)
check("every floating label is replayed once the page is loaded",
      "_update_jump_label()" in on_load
      and "_update_mention_label()" in on_load
      and "_install_mention_js()" in on_load)
check("the floating click asks the widget to jump",
      "def _on_mention_clicked" in _cv_src
      and "mention_jump_requested.emit()" in _cv_src)
_create_view = method_source(_cw_src, "_create_view")
_connect_signals = method_source(_cw_src, "_connect_view_signals")
check("the widget wires the mention signal and count",
      "view.mention_jump_requested.connect(self._jump_to_next_mention)"
      in _connect_signals
      and "view.set_mention_count(self._mention_count)" in _create_view)
check("the widget takes the @ number from the pushed count",
      "value = max(0, int(count or 0))"
      in method_source(_cw_src, "set_mention_count")
      and "self._view.set_mention_count(value)"
      in method_source(_cw_src, "set_mention_count"))
check("the @ target list drops the mentions already shown",
      "self._drop_seen_mentions()" in method_source(_cw_src, "_on_last_seen")
      and "ts <= self._seen_ts" in method_source(_cw_src, "_drop_seen_mentions"))

# 15. the scroll poll only runs while the view is on screen --------------------
check("the scroll poll stops while the tab is hidden",
      "poll.stop()" in method_source(_cv_src, "hideEvent"))
check("the scroll poll starts when the tab is shown",
      "poll.start()" in method_source(_cv_src, "showEvent"))
check("the scroll poll starts on load only when visible",
      "if self.isVisible():" in on_load)
check("last-seen is not searched while the view sits at the bottom",
      "if not force and not self.is_scrolled_up():" in
      method_source(_cv_src, "_maybe_emit_last_seen"))

# 16. the divider-removal JS is a function (no top-level `return`) -------------
check("the divider-removal JS is wrapped in an IIFE",
      '"(function () {"' in _cv_src
      and '" if (!chat) return 0;"' in _cv_src)

# 17. the read-anchor scroll guard is held until the target is visible --------
_release = method_source(_cv_src, "_release_scroll_suspend")
check("the scroll guard waits for the anchor target",
      "anchor_scroll_guard_open(" in _release
      and "self._visible_refs" in _release
      and "self._deferred_scroll is not None" in _release)
check("a jump arms the anchor guard",
      "_arm_anchor_scroll(" in method_source(_cv_src, "scroll_to_message"))
_flush_start = _cv_src.index("def _flush_deferred_scroll(")
_flush = _cv_src[_flush_start:_cv_src.index("\n        def ", _flush_start + 1)]
check("the deferred anchor scroll keeps the guard",
      "_run_scroll_to_message(" in _flush
      and "_release_scroll_suspend" not in _flush)
check("the anchor scroll reports the resolved node ref",
      "self._anchor_scroll_resolved" in
      method_source(_cv_src, "_run_scroll_to_message"))
check("a missing anchor id falls back to its timestamp",
      "timestamp=stamp" in method_source(_cw_src, "_scroll_to_entry"))

# 18. an unreachable read anchor opens at the first unread message -----------
w = widget()
w.set_restore_anchor({"ref": "", "ts": "2026-10-01T00:00:00Z",
                      "sid": "old-sid"})
w.set_history([row("2026-10-02T10:04:00Z", "four", "m-4"),
               row("2026-10-02T10:05:00Z", "five", "m-5")],
              50, False, anchor=ANCHOR)
w._restore_from_anchor()
check("an unreachable anchor opens at the first unread message",
      w._view.scrolled == ["m-4"])
check("an unreachable anchor never scrolls to the bottom",
      w._view.bottom_scrolls == 0)
_finish = method_source(_cw_src, "_finish_unread_resolve")
check("the deferred resolve can fall back to the unread start",
      "_first_unread_entry()" in _finish
      and "fallback_unread" in _finish)
check("the deferred resolve notifies the owner that the anchor settled",
      "anchor_settled.emit" in _finish
      and "_on_anchor_settled" in _mw_src)
check("the view reports the anchor only after it is visible",
      "anchor_visible" in _cv_src
      and "anchor_visible.emit" in _cv_src)
check("the view reports a settled viewport after load",
      "viewport_settled" in _cv_src
      and "viewport_settled.emit" in _cv_src)

# 18b. a failed anchor scroll opens at the first unread, never the bottom -----
w = widget()
w.set_history([row("2026-10-02T10:03:00Z", "three", "m-3"),
               row("2026-10-02T10:04:00Z", "four", "m-4"),
               row("2026-10-02T10:05:00Z", "five", "m-5")],
              50, False, anchor=ANCHOR)
w._on_anchor_scroll_failed()
check("a failed anchor restore opens at the first unread message",
      w._view.scrolled == ["m-4"])
check("a failed anchor restore does not jump to the end",
      w._view.bottom_scrolls == 0)
w._on_anchor_scroll_failed()
check("a repeated anchor failure does not recurse into another fallback",
      w._view.scrolled == ["m-4"])
check("the anchor-failure fallback is wired to the widget",
      "view.anchor_scroll_failed.connect(self._on_anchor_scroll_failed)"
      in _connect_signals)
check("the bottom report is ignored while the anchor restore is pending",
      "anchor_restore_pending" in reached)

# 18c. an unread render does not scroll its buffered chunks to the bottom ----
_append = method_source(_cv_src, "_append_chunk")
_sticks = method_source(_cv_src, "_sticks_to_bottom")
check("buffered chunks use the bottom-following guard",
      "self._sticks_to_bottom()" in _append)
check("buffered chunks do not chase the bottom during anchor restore",
      "not self._scroll_suspended" in _sticks
      and "self._follow_bottom" in _sticks
      and "not self._anchor_restore_pending" in _sticks
      and "self._deferred_scroll is None" in _sticks
      and "self._anchor_scroll is None" in _sticks)
_render_all = method_source(_cw_src, "_render_all")
check("an unread render prepares the anchor restore before rendering",
      '"prepare_anchor_restore"' in _render_all
      and "prepare()" in _render_all
      and "elif anchor_restore:" in _render_all
      and "view.set_scroll_fraction(keep)" in _render_all)
check("a boundary re-render without an anchor resumes scroll reports",
      "RENDER[resume]" in _render_all
      and "_resume_render_scroll_reports" in _render_all)
_time_scroll = method_source(_cv_src, "_run_scroll_to_time")
check("a missing timestamp anchor falls back to the first message",
      "nodes[0]" in _time_scroll
      and "nodes[nodes.length - 1]" not in _time_scroll)
check("the restored view clears its pending-anchor flag",
      "_anchor_restore_pending = False" in _release
      and "anchor_scroll_failed.emit()" in _release)

# 18d. explicit History Manager jumps survive the initial history load -------
w = widget()
w._initial_load_done = False
w._suspended = False
w._pending_jump = {}
w._pending_bottom = False
w.jump_to_message("m-2", "2026-10-02T10:02:00Z")
check("a jump before history load is parked",
      w._pending_jump.get("ref") == "m-2" and not w._view.scrolled)
w._history = [row("2026-10-02T10:01:00Z", "one", "m-1"),
              row("2026-10-02T10:02:00Z", "two", "m-2")]
w._initial_load_done = True
w._apply_pending_navigation()
check("the parked jump is applied after history loads",
      w._view.scrolled == ["m-2"])

w2 = widget()
w2._initial_load_done = False
w2._suspended = False
w2._pending_jump = {}
w2._pending_bottom = False
w2.jump_to_bottom()
check("a bottom request before load is parked", w2._pending_bottom)
w2._history = [row("2026-10-02T10:02:00Z", "two", "m-2")]
w2._initial_load_done = True
w2._apply_pending_navigation()
check("the parked bottom request reaches the end",
      w2._view.bottom_scrolls == 1)

# 18e. reopening a read conversation does not restore a stale mid position --
w3 = widget()
w3._preserve_fraction = 0.5
w3._anchor_bottom = False
w3._user_scrolled_up = False
w3._pending_jump = {}
w3._pending_bottom = False
w3._tail_refresh_on_resume = False
w3._render_after_resume()
check("a resumed read conversation opens at the bottom",
      w3._anchor_bottom and w3._view.bottom_scrolls == 1)

# A read conversation left scrolled up in a suspended/shared QML tab must
# resume at its reading position, not jump to the newest message.
w5 = widget()
w5._preserve_fraction = 0.42
w5._anchor_bottom = True
w5._bottom_user_requested = True
w5._user_scrolled_up = True
w5._suspended_ref = "m-2"
w5._suspended_offset = 18.0
w5._pending_jump = {}
w5._pending_bottom = False
w5._tail_refresh_on_resume = False
w5._render_after_resume()
check("a scrolled-up read resume keeps its reading position",
      not w5._anchor_bottom and not w5._bottom_user_requested
      and w5._view.bottom_scrolls == 0
      and w5._suspended_ref == "")

# 18f. a stale bottom state must not override an unread resume anchor --------
w4 = widget()
w4._unread_boundary = dict(ANCHOR)
w4._restore_anchor = {}
w4._anchor_bottom = True
w4._bottom_user_requested = True
w4._user_scrolled_up = False
w4._pending_jump = {}
w4._pending_bottom = False
w4._tail_refresh_on_resume = False
w4._initial_load_done = True
w4._history = [row("2026-10-02T10:03:00Z", "three", "m-3")]
w4._render_after_resume()
check("an unread resume resets stale bottom flags and keeps the anchor",
      not w4._anchor_bottom and not w4._bottom_user_requested
      and w4._view.bottom_scrolls == 0
      and bool(w4._restore_anchor))

_sb = method_source(_cv_src, "scroll_to_bottom")
check("bottom scroll waits for the page to become ready",
      'self._deferred_scroll = ("bottom",)' in _sb)
check("opening the media viewer pauses inline chat media",
      "self._chat_window.pause_media()" in _mw_src
      and "def pause_media" in _cv_src and "def pause_media" in _cw_src)

# 19. a transient bottom during a programmatic scroll is not "read" ----------
class _AtBottomView:
    _scroll_suspended = False
    _deferred_scroll = None
    _anchor_scroll = None

    def is_scrolled_up(self):
        return False


_bw = ChatWidget.__new__(ChatWidget)
_bw._view = _AtBottomView()
check("a settled view at the bottom is at bottom", _bw.at_bottom())
_bw._view._scroll_suspended = True
check("a suspended scroll is not at bottom", not _bw.at_bottom())
_bw._view._scroll_suspended = False
_bw._view._anchor_scroll = {"kind": "message", "ref": "m-1", "until": 0.0}
check("a pending anchor scroll is not at bottom", not _bw.at_bottom())
_bw._view._anchor_scroll = None
_bw._view._deferred_scroll = ("message", "m-1", False, "")
check("a parked document scroll is not at bottom", not _bw.at_bottom())

# 20. near-top paging must not move the viewport during the anchor restore --
_older_src = method_source(_cw_src, "_load_older_batch")
_near_src = method_source(_cw_src, "_on_near_top")
check("older paging yields to the anchor restore",
      "anchor_restore_pending" in _older_src)
check("near-top paging yields to the anchor restore",
      "anchor_restore_pending" in _near_src)
check("near-top is emitted only for a user scroll",
      "st <= ih && window.__stanzaUserScrolled" in _cv_src)
check("programmatic scrolls are marked separately",
      "__stanzaProgrammaticScroll" in _cv_src)

_aw = widget()
_aw._initial_load_done = True
_aw._hist_loading = False
_aw._server_fetching = False
_aw._db_exhausted = False
_aw._restore_anchor = {"ts": "2026-10-02T10:03:00Z"}
_aw._started = []
_aw._start_task = lambda coro: _aw._started.append(coro)
_aw._load_older_batch()
check("older paging waits while the anchor is still restoring",
      _aw._started == [])

_aw._restore_anchor = {}
_aw._view._scroll_suspended = True
_aw._load_older_batch()
check("older paging waits while a programmatic scroll is suspended",
      _aw._started == [])

_aw._view._scroll_suspended = False
_aw._view._anchor_restore_pending = False
_aw._view._anchor_scroll = None
_aw._server_archive_available = False
_aw._restore_anchor = {"ts": "2026-10-02T10:03:00Z"}
_aw._on_near_top()
check("a near-top page is remembered while the anchor settles",
      _aw._near_top_pending is True)
_aw._started = []
_aw._load_older_batch = lambda: _aw._started.append("older")
_aw._restore_anchor = {}
_aw._hist_loading = False
_aw._server_fetching = False
_aw.retry_pending_near_top()
check("a pending near-top page is retried after the anchor settles",
      _aw._started == ["older"] and _aw._near_top_pending is False)

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("All read-anchor tests passed.")
sys.exit(0)