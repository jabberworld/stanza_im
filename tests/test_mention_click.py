"""The floating @ button must not be a no-op when its target list is stale.

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_mention_click.py
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtWidgets

from stanza_im.ui.chat_widget import ChatWidget

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


class _View:
    def __init__(self):
        self.scrolled = []
        self.mention_count = 0

    def scroll_to_message(self, message_id, highlight=True, timestamp="",
                          anchor_restore=False):
        self.scrolled.append(message_id)

    def set_mention_count(self, count):
        self.mention_count = int(count or 0)


widget = ChatWidget.__new__(ChatWidget)
widget.jid = "room@conference.example"
widget.is_muc = True
widget._self_nick = "me"
widget._released = False
widget._history = [{
    "timestamp": "2026-10-02T10:01:00Z",
    "origin_id": "m-mention",
    "direction": "incoming",
    "body": "hey me, look",
}]
widget._messages = []
widget._order_revision = 0
widget._mention_refs = []
widget._mention_count = 1
widget._seen_ts = ""
widget._last_seen_ts = ""
widget._last_seen_ref = ""
widget._last_seen_sid = ""
widget._unread_boundary = {"ts": "2026-10-02T10:00:00Z", "ref": ""}
widget._unread_resolving = False
widget._unread_armed = False
widget._unread_passed = False
widget._unread_marker_shown = False
widget._jump_pending = ""
widget._view = _View()

widget._jump_to_next_mention()
check("an empty target list is rebuilt from the unread block",
      widget._view.scrolled == ["m-mention"])
check("the rebuilt mention is consumed after the jump",
      widget.unread_mention_count() == 0)

widget._mention_refs = []
widget._mention_count = 1
widget._unread_boundary = {}
widget._seen_ts = "2026-10-02T10:00:00Z"
widget._view.scrolled = []
widget._jump_to_next_mention()
check("a boundary-less stale count still finds the mention after seen",
      widget._view.scrolled == ["m-mention"])

# A deliberate mention jump also clears the older unread rows it skipped.
widget = ChatWidget.__new__(ChatWidget)
widget.jid = "room@conference.example"
widget.is_muc = True
widget._self_nick = "me"
widget._released = False
widget._messages = []
widget._order_revision = 0
widget._seen_unread_refs = set()
widget._seen_mention_refs = set()
widget._seen_ref = ""
widget._seen_ts = ""
widget._seen_sid = ""
widget._unread_boundary = {"ts": "2026-10-02T10:00:00Z", "ref": ""}
widget._unread_armed = False
widget._unread_passed = False
widget._unread_marker_shown = False
widget._history = [{
    "timestamp": "2026-10-02T10:%02d:00Z" % index,
    "origin_id": "m-%02d" % index,
    "direction": "incoming",
    "body": "message %d" % index,
} for index in range(1, 10)]
remaining = widget.mark_unread_through(ts="2026-10-02T10:08:00Z")
check("a deliberate mention jump clears older unread rows", remaining == 1)
widget._seen_unread_refs = set()
widget._seen_ref = ""
widget._seen_ts = ""
widget._seen_sid = ""
remaining = widget.mark_unread_through(ref="m-08")
check("a mention ref also clears older unread rows", remaining == 1)

# After a restored anchor has no unread left, the chat should finish at the
# real bottom instead of leaving the ▼ button a few pixels above it.
snap_widget = ChatWidget.__new__(ChatWidget)
snap_widget.jid = "room@conference.example"
snap_widget._released = False
snap_widget._anchor_bottom_snap = True
snap_widget._unread_boundary = {}
snap_widget._history = []
snap_widget._messages = []
snap_widget._order_revision = 0
snap_widget._seen_unread_refs = set()
snap_widget._view = _View()
snap_widget._suspended = False
snap_widget.isVisible = lambda: True
snap_calls = []
snap_widget.jump_to_bottom = lambda: snap_calls.append(True)
count = snap_widget.mark_visible_unread()
check("an empty anchor block clears the snap flag",
      count == 0 and snap_widget._anchor_bottom_snap is False)
snap_widget._snap_anchor_to_bottom()
check("an empty anchor block snaps to the bottom", snap_calls == [True])

# A forced MAM/MDS reload resets the flag in set_history; a timestamp-only
# anchor restore must arm it again (the second restore has no ref).
ts_widget = ChatWidget.__new__(ChatWidget)
ts_widget.jid = "room@conference.example"
ts_widget._released = False
ts_widget._restore_anchor = {
    "ref": "", "ts": "2026-12-14T09:38:35.480655Z"}
ts_widget._anchor_restore_queued = False
ts_widget._unread_boundary = {"ts": "2026-12-14T09:38:35.480655Z"}
ts_widget._anchor_bottom_snap = False
ts_widget._history = []
ts_widget._messages = []
ts_widget._order_revision = 0
ts_widget._view = _View()
ts_widget._entry_before_or_at = lambda ts: {"timestamp": ts}
ts_widget._scroll_to_entry = lambda *args, **kwargs: True
ts_widget._flash_first_unread = lambda: None
ts_widget._restore_from_anchor()
check("a timestamp-only anchor restore re-arms the bottom snap",
      ts_widget._anchor_bottom_snap is True)

print()
if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
print("All mention-click tests passed.")
