"""Tests for incremental roster updates and cached avatars.

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_roster_incremental.py
"""
import os
import sys
import tempfile
from types import MethodType, SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_SCRATCH = tempfile.mkdtemp(prefix="stanza_roster_inc_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtCore, QtGui, QtWidgets  # noqa: E402

from stanza_im.core import known_contacts  # noqa: E402
from stanza_im.include import avatars  # noqa: E402
from stanza_im.ui.main_window import MainWindow  # noqa: E402
from stanza_im.ui.roster_style import RosterStyle  # noqa: E402
from stanza_im.ui.roster_widget import RosterWidget  # noqa: E402

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


def _save_png(jid, color):
    image = QtGui.QImage(8, 8, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(color))
    buffer = QtCore.QBuffer()
    buffer.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    avatars.save_avatar(jid, bytes(buffer.data()))


ALICE = "alice@example.com"
BOB = "bob@example.com"
CAROL = "carol@example.com"
for jid, color in ((ALICE, "#3366cc"), (BOB, "#cc3333"),
                   (CAROL, "#33aa55")):
    _save_png(jid, color)

remembered = []
known_contacts.update_many = lambda entries: remembered.extend(entries)

roster = RosterWidget()
win = SimpleNamespace(
    _roster=roster,
    _client=None,
    _login_jid="me@example.com",
    _transport_jids=set(),
    _server_jids=set(),
    _not_in_roster=set(),
    _unread_counts={},
    _unread_mentions={},
    _blocked_jids=set(),
    _roster_snapshot=None,
    _roster_initial_sync_done=False,
    _cached_roster_key=None,
)
for name in ("_rebuild_roster", "_add_roster_item", "_apply_roster_changes",
             "_sync_roster_rows", "_on_roster_received"):
    setattr(win, name, MethodType(getattr(MainWindow, name), win))
win._roster_state_map = MainWindow._roster_state_map

items = [
    {"jid": ALICE, "name": "Alice", "groups": ["Friends"]},
    {"jid": BOB, "name": "Bob", "groups": ["Friends"]},
    {"jid": CAROL, "name": "Carol", "groups": ["Work"]},
]
win._sync_roster_rows(items)
rows = {user.jid: user for user in roster._users}
check("initial roster rows get cached avatars immediately",
      set(rows) == {ALICE, BOB, CAROL}
      and all(rows[jid].avatar_path == avatars.avatar_path(jid)
              for jid in rows))

alice_row = rows[ALICE]
bob_row = rows[BOB]
carol_row = rows[CAROL]
alice_avatar = alice_row.avatar_path
bob_avatar = bob_row.avatar_path
carol_avatar = carol_row.avatar_path

# A group move only changes Bob's display state.  Other contacts must keep
# their exact UserItem objects and cached avatars; no full rebuild.
real_rebuild = win._rebuild_roster
rebuild_calls = []


def _counting_rebuild(entries):
    rebuild_calls.append(entries)
    return real_rebuild(entries)


win._rebuild_roster = _counting_rebuild
vcards = []
win._request_vcard = lambda jid, force=False: vcards.append(jid)
moved = [
    items[0],
    {"jid": BOB, "name": "Bob", "groups": ["misc"]},
    items[2],
]
changed = win._sync_roster_rows(moved)
moved_rows = [user for user in roster._users if user.jid == BOB]
check("a group move updates only the affected contact in place",
      changed is True and rebuild_calls == [] and vcards == []
      and len(moved_rows) == 1
      and moved_rows[0].group == "misc"
      and moved_rows[0] is not bob_row
      and moved_rows[0].avatar_path == bob_avatar)
check("other contacts keep their rows and cached avatars",
      any(user is alice_row for user in roster._users)
      and any(user is carol_row for user in roster._users)
      and next(u for u in roster._users if u is alice_row).avatar_path
      == alice_avatar
      and next(u for u in roster._users if u is carol_row).avatar_path
      == carol_avatar)
check("the roster snapshot records the new group",
      win._roster_snapshot[BOB] == ("Bob", ("misc",)))

# An identical push must do nothing at all (same row objects, no updates).
unchanged = win._sync_roster_rows(moved)
check("an identical roster push is a no-op",
      unchanged is False and rebuild_calls == []
      and any(user is alice_row for user in roster._users)
      and any(user is carol_row for user in roster._users))

# Multiple group memberships create/remove only Bob's rows, preserving his
# cached avatar and the other rows.
multi = [
    items[0],
    {"jid": BOB, "name": "Bob", "groups": ["misc", "Friends"]},
    items[2],
]
win._sync_roster_rows(multi)
multi_rows = [user for user in roster._users if user.jid == BOB]
check("a multi-group update replaces only that contact's rows",
      len(multi_rows) == 2
      and {user.group for user in multi_rows} == {"misc", "Friends"}
      and all(user.avatar_path == bob_avatar for user in multi_rows)
      and any(user is alice_row for user in roster._users)
      and any(user is carol_row for user in roster._users))

# Per-avatar pixmap invalidation must not wipe other avatars' scaled cache.
style = RosterStyle()
roster.set_style(style)
pix = QtGui.QPixmap(16, 16)
pix.fill(QtGui.QColor("#3366cc"))
style._scaled(("avatar", "/tmp/a.png"), pix, 24, 20)
style._scaled(("avatar", "/tmp/b.png"), pix, 24, 20)
style._scaled(("status", "online"), pix, 24)
roster.invalidate_avatar("/tmp/a.png")
keys = set(style._pixmaps)
check("invalidating one avatar keeps other pixmap caches",
      ("avatar", "/tmp/a.png") not in {key[0] for key in keys}
      and ("avatar", "/tmp/b.png") in {key[0] for key in keys}
      and ("status", "online") in {key[0] for key in keys})

# The one-time initial vCard prefetch must not run again for later pushes.
win._rebuild_roster = real_rebuild
for name in ("_sync_all_conference_roster", "_sync_all_pm_roster",
             "_sync_self_roster", "_sync_all_server_roster"):
    setattr(win, name, lambda: None)
for name in ("_prune_transports", "_prune_servers", "_recount_groups",
             "_resolve_pending_subscriptions"):
    setattr(win, name, lambda *args, **kwargs: None)


async def _no_bookmarks():
    return []


win._load_bookmarks = _no_bookmarks
win._start_task = lambda coro: coro.close()
win._stack = SimpleNamespace(currentIndex=lambda: -1)
prefetches = []
win._schedule_roster_vcard_prefetch = (
    lambda entries: prefetches.append([item["jid"] for item in entries]))
win._roster_initial_sync_done = False
win._on_roster_received(multi)
first_prefetch = len(prefetches)
win._on_roster_received(multi)
check("vCard prefetch runs once for the initial roster sync",
      first_prefetch == 1 and len(prefetches) == 1)

print("FAILURES:", FAILURES if FAILURES else "none")
sys.exit(1 if FAILURES else 0)
