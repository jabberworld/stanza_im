"""Offscreen tests for the redesigned roster contact tooltip.

Run with:
    LD_LIBRARY_PATH=$HOME/.local/qtlibs/usr/lib/x86_64-linux-gnu \
    QT_QPA_PLATFORM=offscreen python3 tests/test_roster_tooltip.py
"""
import os
import re
import sys
import tempfile

_SCRATCH = tempfile.mkdtemp(prefix="stanza_tooltip_")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtCore, QtGui, QtTest, QtWidgets

from stanza_im.i18n import load as i18n_load
from stanza_im.i18n import tr
from stanza_im.ui.main_window import MainWindow
from stanza_im.ui.roster_style import UserItem
from stanza_im.ui.roster_widget import RosterWidget
from stanza_im.ui import tooltip as tooltip_mod

i18n_load("en")

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


_STAMP = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")


class _Contact:
    def __init__(self):
        self.resources = {
            "laptop": {"show": "online", "status": "Working now",
                       "priority": 5, "client": "Gajim",
                       "client_version": "1.5.0", "client_tzo": "+03:00",
                       "caps_node": ""},
        }
        self.status = ""
        self.avatar_path = None


class _FakeOmemo:
    available = False
    alias_sync = False


class _FakeClient:
    def __init__(self):
        self.pep_data = {"bob@example.com": {"mood": {"key": "happy"}}}
        self.omemo = _FakeOmemo()

    def set_pep_sweep_paused(self, paused):
        self.pep_sweep_paused = bool(paused)

    def send_presence(self, **kwargs):
        return True

    def get_contact(self, jid):
        return _Contact()

    def subscription(self, jid):
        return "both"


app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

win = MainWindow(app)
win._idle_timer.stop()
win._suspend_timer.stop()
win._memory_timer.stop()
win._client = _FakeClient()
win._roster_name = lambda jid: "Bob"
win._conference_roster = set()
win._muc_self_nicks = {}

html, _avatar = win._roster_tooltip("bob@example.com")

check("header has the name", "<b>Bob</b>" in html)
check("header has the JID", "bob@example.com" in html)
check("subscription shown", tr("tooltip_subscription") in html)
check("status icon before the resource", "jabber-online.png" in html)
check("resource name in bold", "<b>laptop</b>" in html)
check("clock icon shown", "clock.svg" in html)
check("local time formatted", bool(_STAMP.search(html)))
check("client name and version", "Gajim 1.5.0" in html)
check("client label", tr("tooltip_client") in html)
check("status label", tr("tooltip_status") in html)
check("status message shown", "Working now" in html)
check("PEP mood line present", tr("pep_mood") in html)

check("PEP statuses above the resource block",
      html.index(tr("pep_mood")) < html.index("<b>laptop</b>"))
check("resource tree is a table", "<table" in html)
check("time sits on its own row after the resource",
      html.index("<b>laptop</b>") < html.index("clock.svg"))
check("client line after the resource line",
      html.index("<b>laptop</b>") < html.index("Gajim 1.5.0"))
check("status after the client line",
      html.index("Gajim 1.5.0") < html.index("Working now"))

# Conference rows with a Cyrillic-only display name must get the same hover
# tooltip as every other row.  This used to be reported as "no tooltip" only
# for names like «Общение» and «Тренировка».
tooltip_mod.hide()
roster = RosterWidget()
roster.resize(320, 240)
roster.add_group("Conferences")
for jid, name in (
        ("obshenie@conference.jabberworld.info", "Общение"),
        ("tren@conference.jabberworld.info", "Тренировка")):
    roster.add_user(UserItem(jid=jid, name=name, group="Conferences",
                             status="online", icon_key="online"))
roster._rebuild_sorted()
_names = {item.jid: item.name for item in roster._users}
roster.set_tooltip_provider(
    lambda jid: (f"<b>{_names.get(jid, jid)}</b><br>JID: {jid}", None))
roster.show()
app.processEvents()


def _hover_roster(y: int) -> None:
    local = QtCore.QPointF(24, y)
    global_pos = QtCore.QPointF(roster.mapToGlobal(local.toPoint()))
    event = QtGui.QMouseEvent(
        QtCore.QEvent.Type.MouseMove, local, global_pos,
        QtCore.Qt.MouseButton.NoButton, QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.KeyboardModifier.NoModifier)
    app.sendEvent(roster, event)


item_index = next(
    index for index, (kind, item) in enumerate(roster._visible_items())
    if kind == "user" and item.name == "Общение")
row_y = roster._item_rect(item_index).center().y()
for _ in range(6):
    _hover_roster(row_y)
    app.processEvents()
    QtTest.QTest.qWait(80)
QtTest.QTest.qWait(250)
app.processEvents()
check("a Cyrillic-only conference row shows a tooltip",
      tooltip_mod.is_visible()
      and "Общение" in tooltip_mod._WINDOW._label.text())
tooltip_mod.hide()
roster.close()
roster.deleteLater()
app.processEvents()

print()
if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
print("All roster-tooltip tests passed.")
