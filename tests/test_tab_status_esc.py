"""Chat-tab status icons and Esc hiding for MainWindow.

Run with:
    LD_LIBRARY_PATH=$HOME/.local/qtlibs/usr/lib/x86_64-linux-gnu \
    QT_QPA_PLATFORM=offscreen python3 tests/test_tab_status_esc.py
"""
import os
import sys
import tempfile

_SCRATCH = tempfile.mkdtemp(prefix="stanza_tab_")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtCore, QtGui, QtTest, QtWidgets

from stanza_im.ui.chat_window import ChatWindow
from stanza_im.ui.chat_themes import ChatThemeFactory
from stanza_im.ui.icons import init_icons
from stanza_im.ui.main_window import MainWindow, _PAGE_ROSTER

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
theme = ChatThemeFactory()
icons = init_icons()


def _tab_status_widget(cw, jid):
    idx = cw._tab_widget.indexOf(cw._tabs[jid])
    if idx < 0:
        return None
    return cw._tab_widget.tabBar().tabButton(
        idx, QtWidgets.QTabBar.ButtonPosition.LeftSide)


def _tab_has_status(cw, jid):
    widget = _tab_status_widget(cw, jid)
    return bool(widget is not None and widget.has_status())


def _tab_has_audio(cw, jid):
    widget = _tab_status_widget(cw, jid)
    return bool(widget is not None and widget.has_audio_indicator())


def _tab_geometry(cw, jid):
    index = cw._tab_widget.indexOf(cw._tabs[jid])
    bar = cw._tab_widget.tabBar()
    option = QtWidgets.QStyleOptionTab()
    bar.initStyleOption(option, index)
    text_rect = bar.style().subElementRect(
        QtWidgets.QStyle.SubElement.SE_TabBarTabText, option, bar)
    return bar.tabRect(index), text_rect


# ── 1:1 chat tab status icons ──────────────────────────────────────

cw = ChatWindow(theme, icons=icons)
cw.open_chat("alice@example.com", "Alice")
cw.open_chat("bob@example.com", "Bob")

# ── 1. each show key → non-empty icon
for show in ("online", "chat", "away", "xa", "dnd", "offline"):
    cw.set_contact_status("alice@example.com", show)
    check(f"1:1 tab icon non-empty [{show}]",
          _tab_has_status(cw, "alice@example.com"))

# ── 2. None → icon cleared
cw.set_contact_status("alice@example.com", None)
check("1:1 tab icon cleared for None",
      not _tab_has_status(cw, "alice@example.com"))

# ── 3. status set before open_chat is applied on open
cw2 = ChatWindow(theme, icons=icons)
cw2.set_contact_status("charlie@example.com", "away")
cw2.open_chat("charlie@example.com", "Charlie")
check("pre-seeded status applied on open",
      _tab_has_status(cw2, "charlie@example.com"))

# ── 4. set_contact_status on unknown JID → no crash, stored until opened
cw3 = ChatWindow(theme, icons=icons)
cw3.set_contact_status("dave@example.com", "dnd")
cw3.open_chat("dave@example.com", "Dave")
check("unknown JID status stored and applied on open",
      _tab_has_status(cw3, "dave@example.com"))

# ── 5. MUC tab gets a status icon
cw4 = ChatWindow(theme, muc_theme_factory=theme, icons=icons)
cw4.open_groupchat("room@example.com", "admin", "Room")
cw4.set_contact_status("room@example.com", "online")
check("MUC tab icon set", _tab_has_status(cw4, "room@example.com"))

# ── 6. MUC status set before open works
cw5 = ChatWindow(theme, muc_theme_factory=theme, icons=icons)
cw5.set_contact_status("room2@example.com", "chat")
cw5.open_groupchat("room2@example.com", "admin", "Room2")
check("MUC pre-seeded status applied on open",
      _tab_has_status(cw5, "room2@example.com"))

# ── 7. no icons param → no crash, icon empty (fallback)
cw_no_icons = ChatWindow(theme)
cw_no_icons.open_chat("eve@example.com", "Eve")
cw_no_icons.set_contact_status("eve@example.com", "online")
check("no icons param: icon empty (fallback)",
      not _tab_has_status(cw_no_icons, "eve@example.com"))

# ── 8. speaker indicator while inline audio is playing ───────────────
cw.set_contact_status("alice@example.com", "online")
cw.set_contact_status("bob@example.com", "away")
check("status tabs start without an audio indicator",
      _tab_has_status(cw, "alice@example.com")
      and not _tab_has_audio(cw, "alice@example.com")
      and _tab_has_status(cw, "bob@example.com")
      and not _tab_has_audio(cw, "bob@example.com"))
_status_rect, _status_text = _tab_geometry(cw, "alice@example.com")
cw._set_tab_audio_state("alice@example.com", True, True)
_alice_button = _tab_status_widget(cw, "alice@example.com")
_play_rect, _play_text = _tab_geometry(cw, "alice@example.com")
check("playing audio adds the speaker immediately after status",
      _alice_button.has_status() and _alice_button.has_audio_indicator()
      and _alice_button.width() == 34
      and _alice_button.speaker_pixmap().width() > 0)
check("the speaker expands the tab instead of overlapping the nick",
      _play_rect.width() == _status_rect.width() + 18
      and _alice_button.geometry().right() < _play_text.left()
      and _play_text.width() == _status_text.width())
check("the speaker does not appear on the other tab",
      not _tab_has_audio(cw, "bob@example.com"))
cw._set_tab_audio_state("alice@example.com", True, False)
_alice_paused = _tab_status_widget(cw, "alice@example.com")
_paused_rect, _paused_text = _tab_geometry(cw, "alice@example.com")
check("pausing hides the speaker but keeps the status icon",
      _alice_paused is not None and _alice_paused.has_status()
      and not _alice_paused.has_audio_indicator()
      and _alice_paused.width() == 16)
check("pausing restores the original tab width and text position",
      _paused_rect == _status_rect and _paused_text == _status_text
      and _alice_paused.geometry().right() < _paused_text.left())
cw._set_tab_audio_state("alice@example.com", True, True)
check("resuming shows the speaker again",
      _tab_has_status(cw, "alice@example.com")
      and _tab_has_audio(cw, "alice@example.com"))
cw._set_tab_audio_state("bob@example.com", True, True)
check("a new audio owner moves the speaker badge",
      not _tab_has_audio(cw, "alice@example.com")
      and _tab_has_status(cw, "alice@example.com")
      and _tab_has_audio(cw, "bob@example.com"))
cw._set_tab_audio_state("bob@example.com", False, False)
check("stopping audio removes the speaker",
      not _tab_has_audio(cw, "bob@example.com")
      and _tab_has_status(cw, "bob@example.com"))
# Stop the owner while a different tab is active: the old tab must shrink
# and repaint without leaving the speaker area over stale text.
cw._set_tab_audio_state("alice@example.com", True, True)
cw._tab_widget.setCurrentIndex(
    cw._tab_widget.indexOf(cw._tabs["bob@example.com"]))
cw._set_tab_audio_state("alice@example.com", False, False)
_bg_rect, _bg_text = _tab_geometry(cw, "alice@example.com")
check("stopping background audio restores the owner tab geometry",
      not _tab_has_audio(cw, "alice@example.com")
      and _bg_rect == _status_rect and _bg_text == _status_text
      and _tab_status_widget(cw, "alice@example.com").geometry().right()
      < _bg_text.left())
cw.set_contact_status("alice@example.com", None)
cw._set_tab_audio_state("alice@example.com", True, True)
check("audio without a status icon shows only the speaker",
      not _tab_has_status(cw, "alice@example.com")
      and _tab_has_audio(cw, "alice@example.com")
      and _tab_status_widget(cw, "alice@example.com").width() == 16)
cw._set_tab_audio_state("alice@example.com", False, False)
check("clearing audio with no status leaves no tab button",
      _tab_status_widget(cw, "alice@example.com") is None)
cw.set_contact_status("alice@example.com", "online")
cw._set_tab_audio_state("alice@example.com", True, True)
_moving_button = _tab_status_widget(cw, "alice@example.com")
_tab_bar = cw._tab_widget.tabBar()
_first = cw._tab_widget.indexOf(cw._tabs["alice@example.com"])
_tab_bar.moveTab(_first, 1 if _first == 0 else 0)
_new = cw._tab_widget.indexOf(cw._tabs["alice@example.com"])
_moved = _tab_bar.tabButton(
    _new, QtWidgets.QTabBar.ButtonPosition.LeftSide)
check("the status/audio widget follows a reordered tab",
      _moved is not None and _moved is _moving_button
      and _moved.has_status() and _moved.has_audio_indicator())
cw.close_chat("alice@example.com")
check("closing the tab drops its status/audio widget",
      "alice@example.com" not in cw._tabs
      and "alice@example.com" not in cw._tab_status_icons)

# ── MainWindow Esc hides to tray ───────────────────────────────────

win = MainWindow(app)
win._idle_timer.stop()
win._tray.hide()   # no real systray in tests
win.show()

esc = QtGui.QKeyEvent(QtCore.QEvent.Type.KeyPress,
                      QtCore.Qt.Key.Key_Escape,
                      QtCore.Qt.KeyboardModifier.NoModifier)
QtWidgets.QApplication.sendEvent(win, esc)

check("Esc: window hidden", not win.isVisible())
check("Esc: _visible is False", win._visible is False)
check("Esc accepted", esc.isAccepted())

# non-Esc key: super() path, window stays visible
win.show()
non_esc = QtGui.QKeyEvent(QtCore.QEvent.Type.KeyPress,
                          QtCore.Qt.Key.Key_A,
                          QtCore.Qt.KeyboardModifier.NoModifier)
QtWidgets.QApplication.sendEvent(win, non_esc)
check("non-Esc: window still visible", win.isVisible())

# ── Esc first clears the active search, then hides ─────────────────
win.show()
win.activateWindow()
app.processEvents()
win._roster_tabs.setCurrentIndex(win._tab_index("roster"))
win._search_input.setText("alice")
win._search_input.setFocus()
app.processEvents()
QtTest.QTest.keyClick(win._search_input, QtCore.Qt.Key.Key_Escape)
check("Esc clears the roster search first",
      win.isVisible() and win._search_input.text() == "")
QtTest.QTest.keyClick(win._search_input, QtCore.Qt.Key.Key_Escape)
check("a second Esc hides the main window", not win.isVisible())

# ── digest Events click brings a hidden main window back ────────────────────
win.show()
win._roster_tabs.setCurrentIndex(win._tab_index("roster"))
win.hide()
win._show_events_tab()
app.processEvents()
check("digest Events click shows the main window", win.isVisible())
check("digest Events click selects the Events tab",
      win._roster_tabs.currentIndex() == win._tab_index("events"))
check("digest Events click shows the roster page",
      win._stack.currentIndex() == _PAGE_ROSTER)

# bookmarks have their own search field
win.show()
win.activateWindow()
app.processEvents()
win._roster_tabs.setCurrentIndex(win._tab_index("bookmarks"))
win._bookmarks_search.setText("room")
win._bookmarks_search.setFocus()
app.processEvents()
QtTest.QTest.keyClick(win._bookmarks_search, QtCore.Qt.Key.Key_Escape)
check("Esc clears the bookmarks search first",
      win.isVisible() and win._bookmarks_search.text() == "")

# events have their own search field
win._roster_tabs.setCurrentIndex(win._tab_index("events"))
win._events_search.setText("event")
win._events_search.setFocus()
app.processEvents()
QtTest.QTest.keyClick(win._events_search, QtCore.Qt.Key.Key_Escape)
check("Esc clears the events search first",
      win.isVisible() and win._events_search.text() == "")

# notes expose the same protocol
from stanza_im.ui.notes_widget import NotesWidget  # noqa: E402
notes = NotesWidget(lambda: None, lambda coro: None)
notes._search.setText("note")
check("NotesWidget reports and clears its search",
      notes.search_text() == "note" and notes.clear_search()
      and notes.search_text() == "" and not notes.clear_search())
notes.deleteLater()

win.close()
cw.close()
cw2.close()
cw3.close()
cw4.close()
cw5.close()
cw_no_icons.close()

print("\nAll tests passed ✓" if not FAILURES
      else f"\n{len(FAILURES)} failures")
sys.exit(1 if FAILURES else 0)