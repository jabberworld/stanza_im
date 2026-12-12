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

print()
if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
print("All mention-click tests passed.")
