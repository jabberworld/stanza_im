"""Tests for focusing an already-open chat (window raise/restore).

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_chat_focus.py
"""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_SCRATCH = tempfile.mkdtemp(prefix="stanza_focus_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtWidgets

from stanza_im.i18n import load as i18n_load
from stanza_im.include import constants
from stanza_im.ui.chat_themes import ChatThemeFactory
from stanza_im.ui.chat_window import ChatWindow

# These tests exercise tab focus/history, not Chromium; keep several short-lived
# ChatWindow instances on the lightweight QTextBrowser fallback.
constants.set_webengine_enabled(False)
i18n_load("en")
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["stanza"])

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


window = ChatWindow(ChatThemeFactory())
window.open_chat("bob@example.com", "Bob")
window.open_chat("carol@example.com", "Carol")

# An existing tab is focused and the minimized window is restored, so the
# user notices that the conversation is already open.
window.showMinimized()
window._focus_tab("bob@example.com")
check("focusing an existing tab restores a minimized window",
      not window.isMinimized() and window.isVisible())
check("focusing an existing tab switches to it",
      window.current_jid() == "bob@example.com")

window.showMinimized()
window.open_chat("carol@example.com", "Carol")
check("opening an already-open chat restores the window too",
      not window.isMinimized()
      and window.current_jid() == "carol@example.com")

# Reordering tabs changes their indices but must not re-run focus work for the
# same conversation (that used to fire tail/JS/unread work on every move).
focused = []
window.tab_focused.connect(focused.append)
window._tab_widget.tabBar().moveTab(0, 1)
check("dragging a tab does not re-focus the same conversation",
      focused == [] and window.current_jid() == "carol@example.com")
check("the reordered tab remains the same widget",
      window._tab_order == ["carol@example.com", "bob@example.com"])
check("activate brings an existing tab forward",
      window.activate("bob@example.com")
      and window.current_jid() == "bob@example.com")

# Closing the current tab restores the previously active tab (activation
# history), not merely the index neighbour left of the removed tab.
history_window = ChatWindow(ChatThemeFactory())
for jid, name in (("a@example.com", "A"), ("b@example.com", "B"),
                  ("c@example.com", "C")):
    history_window.open_chat(jid, name)
history_window._focus_tab("b@example.com")
history_window.open_chat("d@example.com", "D")
check("opening a new tab makes it current",
      history_window.current_jid() == "d@example.com")
check("new tab records the previously active tab",
      history_window.previous_jid() == "b@example.com")
history_window._close_tab(history_window._tab_widget.currentIndex())
check("closing a newly opened tab returns to the previously active tab",
      history_window.current_jid() == "b@example.com"
      and history_window.has_chat("c@example.com"))
check("closing the restored tab continues down the activation history",
      history_window.previous_jid() == "c@example.com")
history_window.close_chat("b@example.com")
check("restored previous tab closes to the next activation entry",
      history_window.current_jid() == "c@example.com")

# Nested opens walk the MRU history back (A -> B -> C -> D, close back up).
nested_window = ChatWindow(ChatThemeFactory())
for jid, name in (("a@example.com", "A"), ("b@example.com", "B"),
                  ("c@example.com", "C"), ("d@example.com", "D")):
    nested_window.open_chat(jid, name)
check("nested opening tracks activation history",
      nested_window.previous_jid() == "c@example.com")
nested_window.close_chat("d@example.com")
check("closing nested tab returns to its predecessor",
      nested_window.current_jid() == "c@example.com"
      and nested_window.previous_jid() == "b@example.com")
nested_window.close_chat("c@example.com")
check("closing the next tab keeps walking back",
      nested_window.current_jid() == "b@example.com"
      and nested_window.previous_jid() == "a@example.com")
nested_window.close_chat("b@example.com")
check("closing down to the first tab works",
      nested_window.current_jid() == "a@example.com"
      and nested_window.previous_jid() is None)
nested_window.close_chat("a@example.com")
check("closing the last tab leaves no current tab",
      nested_window.current_jid() is None
      and nested_window.tab_count() == 0)

# Closing an inactive tab does not switch the active one; only closes from
# the activation history are removed.
inactive_window = ChatWindow(ChatThemeFactory())
for jid, name in (("a@example.com", "A"), ("b@example.com", "B"),
                  ("c@example.com", "C")):
    inactive_window.open_chat(jid, name)
inactive_window._focus_tab("b@example.com")
inactive_window.close_chat("a@example.com")
check("closing an inactive tab keeps the current tab",
      inactive_window.current_jid() == "b@example.com"
      and inactive_window.previous_jid() == "c@example.com")
unfocused_window = ChatWindow(ChatThemeFactory())
unfocused_window.open_chat("a@example.com", "A")
unfocused_window.open_chat("b@example.com", "B")
unfocused_window.open_chat("c@example.com", "C", focus=False)
check("opening focus=False keeps the current and previous tabs",
      unfocused_window.current_jid() == "b@example.com"
      and unfocused_window.previous_jid() == "a@example.com")
unfocused_window._focus_tab("c@example.com")
unfocused_window.close_chat("c@example.com")
check("focusing then closing focus=False tab returns to previous active",
      unfocused_window.current_jid() == "b@example.com")

# Bulk close (logout/profile switch) must not bind/focus intermediate tabs.
bulk_window = ChatWindow(ChatThemeFactory())
for jid, name in (("a@example.com", "A"), ("b@example.com", "B"),
                  ("c@example.com", "C")):
    bulk_window.open_chat(jid, name)
bulk_focus = []
bulk_window.tab_focused.connect(bulk_focus.append)
bulk_window.close_all()
check("close_all tears down tabs without intermediate focus",
      bulk_window.tab_count() == 0
      and bulk_window.current_jid() is None
      and bulk_window.previous_jid() is None
      and bulk_focus == [])
for _extra_window in (history_window, nested_window, inactive_window,
                      unfocused_window, bulk_window):
    _extra_window.close_all()
    _extra_window.close()
    _extra_window.deleteLater()
app.processEvents()

_source = open(os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "stanza_im", "ui", "chat_window.py"),
    encoding="utf-8").read()
_focus = _source.split("def _focus_tab", 1)[1].split("\n    def ", 1)[0]
check("focusing a tab goes through the shared raise helper",
      "_raise_window(" in _focus
      and "self.show()" not in _focus and "self.raise_()" not in _focus)
_raise = _source.split("def _raise_window", 1)[1].split("\n    def ", 1)[0]
check("the raise helper restores and activates the window",
      "showNormal()" in _raise and "raise_()" in _raise
      and "activateWindow()" in _raise)

window.close()

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("All chat-focus tests passed.")
