"""Offscreen tests for the Notifications Digest plugin.

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_digest.py
"""
import os
import sys
import tempfile
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_SCRATCH = tempfile.mkdtemp(prefix="stanza_digest_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtCore, QtWidgets

from stanza_im.core.storage import Config
from stanza_im.i18n import load as i18n_load, tr
from stanza_im.plugins import digest
from stanza_im.ui.osd import OsdManager

i18n_load("en")
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


class _FakeApp(QtCore.QObject):
    unread_changed = QtCore.pyqtSignal()
    events_changed = QtCore.pyqtSignal()

    def __init__(self, osd):
        super().__init__()
        self._osd = osd
        # A non-None client means "logged in" (the digest is gated on it).
        self._client = object()
        self._unread_chats = {}
        self._conference_roster = set()
        self._muc_self_nicks = {}
        # Persisted conference JIDs (a room with restored unread, not joined).
        self._known_conferences = set()
        self._event_unread = 0
        self.opened = []
        self.opened_keys = []
        self.events_shown = []
        self.next_key = ""

    def _next_digest_unread_key(self):
        return self.next_key

    def _osd_click(self, jid):
        self.opened_keys.append(jid)
        self.opened.append(True)

    def _on_tray_cycle_unread(self):
        self.opened.append(True)

    def _show_events_tab(self):
        self.events_shown.append(True)


def _cfg():
    cfg = Config()
    cfg.notifications.osd_enabled = True
    cfg.notifications.osd_duration = 5
    return cfg


# 0. before login (no client) the digest never appears -----------------------
mgr0 = OsdManager(_cfg())
fake0 = _FakeApp(mgr0)
fake0._client = None
fake0._unread_chats = {"alice@example.com": {"unread": 5, "mentions": 0}}
digest.activate(fake0)
check("no digest before login", len(mgr0._windows) == 0)
fake0.unread_changed.emit()
check("a pre-login unread change still shows nothing", len(mgr0._windows) == 0)
fake0._client = object()
fake0.unread_changed.emit()
check("the digest appears once logged in", len(mgr0._windows) == 1)
digest.deactivate(fake0)

# 0b. a conference with restored unread is not counted as a contact ----------
mgr_b = OsdManager(_cfg())
fake_b = _FakeApp(mgr_b)
# Only the persisted registry knows the room is a conference (not joined yet).
fake_b._known_conferences = {"room@conf.example"}
fake_b._unread_chats = {
    "alice@example.com": {"unread": 33, "mentions": 0},
    "room@conf.example": {"unread": 31, "mentions": 0},
}
digest.activate(fake_b)
fake_b.unread_changed.emit()
_body_b = mgr_b._windows[0]["window"]._body_label.text()
check("a restored conference unread is not counted as a contact",
      "33 new messages from 1 contacts" in _body_b)
check("the restored conference unread adds no messages",
      "64" not in _body_b and "from 2 contacts" not in _body_b)
fake_b._unread_chats["room@conf.example"]["mentions"] = 2
fake_b.unread_changed.emit()
check("a mention in a known conference is counted",
      "2 mentions in 1 conferences"
      in mgr_b._windows[0]["window"]._body_label.text())
digest.deactivate(fake_b)

# 0c. invisible/old-room unread is not reported as a contact -----------------
mgr_c = OsdManager(_cfg())
fake_c = _FakeApp(mgr_c)
fake_c._roster = SimpleNamespace(
    _users=[SimpleNamespace(jid="alice@example.com")])
fake_c._conference_chat_keys = lambda: {"bimroom@conference.example"}
fake_c._unread_chats = {
    "alice@example.com": {"unread": 5, "mentions": 0},
    "old@example.com": {"unread": 7, "mentions": 0},
    "bimroom@conference.example": {"unread": 2, "mentions": 0},
}
digest.activate(fake_c)
fake_c.unread_changed.emit()
_body_c = mgr_c._windows[0]["window"]._body_label.text()
check("an unjoined room is not a contact in the digest",
      "5 new messages from 1 contacts" in _body_c)
check("an invisible 1:1 key is not reported",
      "7" not in _body_c and "12" not in _body_c)
digest.deactivate(fake_c)

# 1. activation shows a sticky digest ----------------------------------------
mgr = OsdManager(_cfg())
fake = _FakeApp(mgr)
digest.activate(fake)
check("no digest while nothing is unread", len(mgr._windows) == 0)

fake._unread_chats = {
    "alice@example.com": {"unread": 30, "mentions": 0},
    "bob@example.com": {"unread": 20, "mentions": 0},
    "room@conf.example": {"unread": 5, "mentions": 3},
    "other@conf.example": {"unread": 2, "mentions": 0},
}
fake._conference_roster = {"room@conf.example", "other@conf.example"}
fake.unread_changed.emit()
check("a sticky digest appears", len(mgr._windows) == 1)
_rec = mgr._windows[0]
check("the digest is sticky", _rec.get("sticky") is True)
_win = _rec["window"]
check("the digest title is the summary header",
      _win._title_label.text() == tr("digest_title"))
_body = _win._body_label.text()
check("the digest counts contact messages",
      "50 new messages from 2 contacts" in _body)
check("the digest counts conference mentions",
      "3 mentions in 1 conferences" in _body)
check("a non-mention conference message is not counted",
      "55" not in _body and "from 3 contacts" not in _body)

# 2. it updates in place when the counters change ----------------------------
fake._unread_chats["alice@example.com"]["unread"] = 31
fake.unread_changed.emit()
check("the digest updates in place", len(mgr._windows) == 1
      and "51" in _win._body_label.text())

# 3. clicking opens the next unread chat, keeps the digest -------------------
fake.next_key = "bob@example.com"
_win._click()
check("clicking the digest opens the next unread chat",
      fake.opened_keys == ["bob@example.com"])
check("clicking the digest keeps it on screen", len(mgr._windows) == 1)
fake.next_key = ""
_win._click()
check("a click with only the current unread chat does nothing",
      fake.opened_keys == ["bob@example.com"])

# 3b. a digest key with no normal roster row still opens via the fallback ----
mgr_pm = OsdManager(_cfg())
fake_pm = _FakeApp(mgr_pm)
fake_pm._unread_chats = {
    "room@conf.example/nick": {"unread": 2, "mentions": 0},
}
fake_pm._top_digest_unread_key = lambda: "ignored@example.com"
fake_pm._next_digest_unread_key = lambda: "room@conf.example/nick"
digest.activate(fake_pm)
fake_pm.unread_changed.emit()
check("a PM/room unread key shows a digest", len(mgr_pm._windows) == 1)
mgr_pm._windows[0]["window"]._click()
check("a digest click opens a key with no roster row",
      fake_pm.opened_keys == ["room@conf.example/nick"])
digest.deactivate(fake_pm)

# 3c. MainWindow chooses the same top key as the digest ----------------------
from stanza_im.ui.main_window import MainWindow
state = SimpleNamespace(
    _unread_chats={
        "old@example.com": {"unread": 4, "mentions": 0},
        "alice@example.com": {"unread": 1, "mentions": 0},
        "room@conf.example": {"unread": 3, "mentions": 2},
    },
    _conference_roster={"room@conf.example"},
    _muc_self_nicks={},
    _known_conferences=set(),
    _bookmarks=set(),
    _roster=SimpleNamespace(_users=[SimpleNamespace(jid="alice@example.com")]),
    _config=SimpleNamespace(connection=SimpleNamespace(conference_servers=[])),
)
state._digest_unread_keys = lambda: MainWindow._digest_unread_keys(state)
check("MainWindow skips an invisible 1:1 key",
      MainWindow._top_digest_unread_key(state) == "alice@example.com")
state._chat_window = SimpleNamespace(
    current_jid=lambda: "alice@example.com")
check("MainWindow cycles to the next unread chat",
      MainWindow._next_digest_unread_key(state) == "room@conf.example")
state._chat_window = SimpleNamespace(
    current_jid=lambda: "room@conf.example")
check("MainWindow wraps the unread cycle",
      MainWindow._next_digest_unread_key(state) == "alice@example.com")
state._unread_chats = {
    "alice@example.com": {"unread": 1, "mentions": 0},
}
state._chat_window = SimpleNamespace(
    current_jid=lambda: "alice@example.com")
check("only the current unread chat yields no next key",
      MainWindow._next_digest_unread_key(state) == "")
state._unread_chats = {
    "room@conf.example": {"unread": 3, "mentions": 2},
}
check("MainWindow falls back to a conference mention",
      MainWindow._top_digest_unread_key(state) == "room@conf.example")

# 4. manual close hides it until the counters grow ---------------------------
_win._close()
check("closing the digest hides it", len(mgr._windows) == 0)
fake.unread_changed.emit()   # same counts: stays hidden
check("a same-count refresh does not re-show the digest", len(mgr._windows) == 0)
fake._unread_chats["alice@example.com"]["unread"] = 32
fake.unread_changed.emit()
check("a grown count re-shows the digest", len(mgr._windows) == 1)

# 5. clearing the counters dismisses it --------------------------------------
fake._unread_chats = {}
fake.unread_changed.emit()
check("no unread dismisses the digest", len(mgr._windows) == 0)

# 6. deactivation removes the digest and the subscription --------------------
fake._unread_chats = {"alice@example.com": {"unread": 1, "mentions": 0}}
fake.unread_changed.emit()
check("the digest is back before deactivation", len(mgr._windows) == 1)
digest.deactivate(fake)
check("deactivation dismisses the digest", len(mgr._windows) == 0)
check("deactivation clears the plugin state",
      getattr(fake, digest._STATE, None) is None)

# 7. unread events add a line and steer the click to the Events tab ----------
mgr_e = OsdManager(_cfg())
fake_e = _FakeApp(mgr_e)
digest.activate(fake_e)
fake_e._event_unread = 2
fake_e.events_changed.emit()
check("unread events show a digest", len(mgr_e._windows) == 1)
check("the digest counts events",
      "2 new events" in mgr_e._windows[0]["window"]._body_label.text())
mgr_e._windows[0]["window"]._click()
check("clicking with unread events opens the Events tab",
      fake_e.events_shown == [True] and fake_e.opened == [])
digest.deactivate(fake_e)

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("All digest tests passed.")
