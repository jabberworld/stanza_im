"""Offscreen tests for the persistent prepared-chat render cache.

Run with:
    LD_LIBRARY_PATH=$HOME/.local/qtlibs/usr/lib/x86_64-linux-gnu \
    QT_QPA_PLATFORM=offscreen python3 tests/test_chat_render_cache.py
"""
import os
import sys
import tempfile

os.environ["XDG_CACHE_HOME"] = os.path.join(tempfile.mkdtemp(), "cache")
os.environ["XDG_CONFIG_HOME"] = os.path.join(tempfile.mkdtemp(), "config")
os.environ["XDG_DATA_HOME"] = os.path.join(tempfile.mkdtemp(), "data")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stanza_im.core import chat_render_cache as cache
from stanza_im.ui.chat_themes import ChatThemeFactory
from stanza_im.ui.chat_widget import ChatWidget

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


cache.clear()
refs = ["r1", "r2"]
html = ["<div>one</div>", "<div>two</div>"]
cache.put("me@example.com", "bob@example.com", "settings-a", refs, html, 50)
check("a matching window is returned",
      cache.get("me@example.com", "bob@example.com", "settings-a", refs) == html)
check("a changed settings hash misses",
      cache.get("me@example.com", "bob@example.com", "settings-b", refs) is None)
check("changed message refs miss",
      cache.get("me@example.com", "bob@example.com", "settings-a",
                ["r1", "r3"]) is None)
check("another account does not see the window",
      cache.get("other@example.com", "bob@example.com", "settings-a",
                refs) is None)
check("the database stores one entry", cache.count() == 1)

cache.invalidate("me@example.com", "bob@example.com")
check("invalidate removes one chat", cache.count() == 0)

for index in range(105):
    cache.put("me@example.com", f"u{index}@example.com", "s",
              ["r"], [f"<div>{index}</div>"], 1)
check("the count limit is enforced", cache.count() <= cache.MAX_CHATS)
check("the newest entries survive",
      cache.get("me@example.com", "u104@example.com", "s", ["r"]) == ["<div>104</div>"])
check("the oldest entries were evicted",
      cache.get("me@example.com", "u0@example.com", "s", ["r"]) is None)

cache.clear()
check("clear empties the cache", cache.count() == 0)

# ChatWidget reads a prepared window using its content-sensitive refs.
w = ChatWidget.__new__(ChatWidget)
w.jid = "bob@example.com"
w.is_muc = False
w._own_jid = "me@example.com"
w._own_avatar = ""
w._peer_avatar = ""
w._avatar_radius = 20
w._colored_muc_nicks = True
w._show_muc_hats = True
w._show_avatars = True
w._text_scale = 1.0
w._users = []
w._theme = ChatThemeFactory()
w._view = type("V", (), {"supports_prepared": True})()
entry = {"sender": "Bob", "body": "hello", "direction": "incoming",
         "timestamp": "2026-10-21T11:00:00Z", "origin_id": "m1"}
refs = [w._render_ref(entry)]
settings = w._render_settings_hash()
cache.put("me@example.com", "bob@example.com", settings, refs,
          ["<div class='stanza-message'>hello</div>"], 50)
check("ChatWidget loads its prepared window",
      w.load_prepared([entry]) == ["<div class='stanza-message'>hello</div>"])
entry["body"] = "edited"
check("an edited row invalidates the prepared window",
      w.load_prepared([entry]) is None)

# Prepared timestamp labels depend on the local day, so a cache prepared on a
# previous day must not be reused after midnight.
import stanza_im.include.utils as _utils
_old_today = _utils.local_today
_utils.local_today = lambda: "2099-01-01"
try:
    _next_day_settings = w._render_settings_hash()
finally:
    _utils.local_today = _old_today
check("the prepared cache hash includes the local day",
      _next_day_settings != settings)

_day_widget = ChatWidget.__new__(ChatWidget)
_day_widget.jid = "bob@example.com"
_day_widget._rendered_day = "2000-01-01"
_day_widget._released = False
_day_widget._suspended = False
_day_widget._unread_resolving = False
_day_widget.anchor_restore_pending = lambda: False
_day_calls = []


def _record_day_render(reason):
    _day_calls.append(reason)
    _day_widget._rendered_day = _utils.local_today()


_day_widget._render_all = _record_day_render
check("showing a tab on a later day re-renders it once",
      _day_widget._refresh_day_if_needed() is True
      and _day_calls == ["day-change"]
      and _day_widget._refresh_day_if_needed() is False
      and _day_calls == ["day-change"])

# Ordered-entry cache: scrolling asks for this list repeatedly.
from stanza_im.ui.chat_widget import ChatWidget as _CW
w2 = _CW.__new__(_CW)
w2._history = [{"origin_id": "a", "timestamp": "1", "body": "a"}]
w2._messages = []
first = w2._ordered_entries()
check("the ordered list is cached", w2._ordered_entries() is first)
w2._messages.append({"origin_id": "b", "timestamp": "2", "body": "b"})
second = w2._ordered_entries()
check("a new message invalidates the ordered cache",
      second is not first and [e["origin_id"] for e in second] == ["a", "b"])

if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
print("All chat render cache tests passed.")
