"""Minimized chat windows count as unavailable for unread purposes.

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_window_state.py
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from types import SimpleNamespace

from stanza_im.ui.main_window import MainWindow


FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


def _win(minimized: bool, visible: bool = True, active: bool = True,
         unfocused_reads: bool = True):
    win = SimpleNamespace(
        _unified=False,
        _chat_window=SimpleNamespace(
            isMinimized=lambda: minimized,
            isActiveWindow=lambda: active),
        _chat_area_visible=lambda: visible,
        _config=SimpleNamespace(chat=SimpleNamespace(
            unfocused_counts_as_read=unfocused_reads)),
    )
    win._chat_area_on_screen = lambda: MainWindow._chat_area_on_screen(win)
    win._chat_area_active = lambda: MainWindow._chat_area_active(win)
    win._chat_area_requires_focus = lambda: MainWindow._chat_area_requires_focus(win)
    return win


check("a visible, restored chat is available",
      MainWindow._chat_area_available(_win(False)) is True)
check("a minimized chat is not treated as read on screen",
      MainWindow._chat_area_available(_win(True)) is False)
check("a hidden chat is unavailable",
      MainWindow._chat_area_available(_win(False, visible=False)) is False)
check("a visible unfocused chat stays available by default",
      MainWindow._chat_area_available(_win(False, active=False)) is True)
check("unfocused counting can require focus",
      MainWindow._chat_area_available(
          _win(False, active=False, unfocused_reads=False)) is False)
check("an active chat stays available when focus is required",
      MainWindow._chat_area_available(
          _win(False, active=True, unfocused_reads=False)) is True)
check("a minimized active chat is never available",
      MainWindow._chat_area_available(
          _win(True, active=True, unfocused_reads=False)) is False)

# Seen/bottom reports from an unavailable chat must be ignored completely.
_seen = {"unread": 2, "mentions": 0, "seen_ts": "", "read_ts": ""}
_blocked = SimpleNamespace(
    _unread_chats={"bob@example.com": _seen},
    _chat_window=SimpleNamespace(current_jid=lambda: "bob@example.com"),
    _chat_area_available=lambda: False,
    _chat_area_active=lambda: True,
    _chat_area_on_screen=lambda: False,
    _reconcile_active_chat=lambda _jid: None,
)
MainWindow._on_chat_last_seen(
    _blocked, "bob@example.com", "m-1", "2026-12-01T10:00:00Z", "sid-1")
check("a minimized chat ignores seen reports",
      _seen == {"unread": 2, "mentions": 0, "seen_ts": "", "read_ts": ""})
MainWindow._on_chat_reached_bottom(_blocked, "bob@example.com")
check("a minimized chat ignores bottom reports", _seen["unread"] == 2)

_calls = []
_active_fake = SimpleNamespace(
    _chat_area_on_screen=lambda: True,
    _chat_area_active=lambda: True,
    _chat_area_available=lambda: True,
    _chat_window=SimpleNamespace(
        current_jid=lambda: "bob@example.com",
        get_chat=lambda _jid: SimpleNamespace(
            refresh_visible_state=lambda: _calls.append("refresh"),
            request_anchor_update=lambda: _calls.append("anchor"))),
    _chat_at_bottom=lambda _jid: True,
    _apply_visible_unread=lambda _jid: _calls.append("visible"),
    _on_chat_reached_bottom=lambda _jid: _calls.append("bottom"),
)
MainWindow._deferred_active_chat_anchor(_active_fake, activate=True)
check("activating an available chat reconciles and marks the bottom read",
      _calls == ["refresh", "bottom", "anchor"])

if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
print("All window-state tests passed.")
