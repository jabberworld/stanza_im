"""Typing-chat-state OSD de-duplication tests.

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_typing_osd.py
"""
import os
import sys
import tempfile
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_SCRATCH = tempfile.mkdtemp(prefix="stanza_typing_osd_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stanza_im.i18n import load as i18n_load
from stanza_im.ui.main_window import MainWindow

i18n_load("en")
FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


class _FakeWindow:
    def __init__(self):
        self._typing_osd_seen = set()
        self.calls = []
        self.show = True
        self._config = SimpleNamespace(
            privacy=SimpleNamespace(send_typing_notifications=True))
        self._chat_window = SimpleNamespace(
            get_chat=lambda _jid: None,
            set_remote_activity=lambda *_args: None)

    def _roster_name(self, _jid):
        return "Bob"

    def _maybe_osd_typing(self, jid):
        self.calls.append(jid)
        return self.show


jid = "bob@example.com"
win = _FakeWindow()
for _ in range(10):
    MainWindow._on_typing(win, jid, True)
check("repeated composing shows one OSD", win.calls == [jid])

MainWindow._on_typing(win, jid, False)
MainWindow._on_typing(win, jid, True)
check("a paused state starts a new typing episode",
      win.calls == [jid, jid])

MainWindow._on_typing(win, jid, False)
MainWindow._on_typing(win, jid, True)
MainWindow._on_chatstate_received(win, jid, "active")
MainWindow._on_typing(win, jid, True)
check("active ends the episode and allows another OSD",
      win.calls == [jid, jid, jid, jid])

MainWindow._on_chatstate_received(win, jid, "gone")
MainWindow._on_typing(win, jid, True)
check("gone ends the episode and allows another OSD",
      win.calls == [jid, jid, jid, jid, jid])

other = _FakeWindow()
for _ in range(5):
    MainWindow._on_typing(other, "alice@example.com", True)
    MainWindow._on_typing(other, "carol@example.com", True)
check("each contact gets its own OSD",
      other.calls == ["alice@example.com", "carol@example.com"])

focused = _FakeWindow()
focused.show = False
for _ in range(5):
    MainWindow._on_typing(focused, jid, True)
check("an OSD suppressed by focus does not mark the contact",
      focused.calls == [jid] * 5 and jid not in focused._typing_osd_seen)
focused.show = True
MainWindow._on_typing(focused, jid, True)
check("the first shown OSD marks the contact",
      focused.calls == [jid] * 6 and jid in focused._typing_osd_seen)

# A conference PM typing target must update exactly its room/nick tab with the
# occupant nick, leaving the room and unrelated 1:1 tabs alone.
class _TypingChat:
    def __init__(self, jid):
        self.jid = jid
        self.typing = []

    def set_typing(self, name, is_typing):
        self.typing.append((name, is_typing))


room = "room@conference.example.com"
room_nick = room + "/alice"
pm_chat = _TypingChat(room_nick)
room_chat = _TypingChat(room)
other_chat = _TypingChat("other@example.com")
chats = {room_nick: pm_chat, room: room_chat,
         "other@example.com": other_chat}
route_win = SimpleNamespace(
    _config=SimpleNamespace(
        privacy=SimpleNamespace(send_typing_notifications=True)),
    _typing_osd_seen=set(),
    _typing_active=set(),
    _muc_users={room: {"alice": {"nick": "Alice"}}},
    _pm_targets={room_nick: (room, "alice")},
    _chat_window=SimpleNamespace(
        get_chat=lambda jid: chats.get(jid),
        set_remote_activity=lambda *_args: None),
    _osd_for=lambda _jid: False,
    _maybe_osd_typing=lambda _jid: False,
    _roster_name=lambda _jid: "Other",
)
route_win._typing_chat_name = (
    lambda jid: MainWindow._typing_chat_name(route_win, jid))
MainWindow._on_typing(route_win, room_nick, True)
MainWindow._on_chatstate_received(route_win, room_nick, "composing")
check("a room PM typing state targets only the room/nick chat with its nick",
      pm_chat.typing == [("Alice", True), ("Alice", True)]
      and room_chat.typing == [] and other_chat.typing == [])
MainWindow._on_typing(route_win, "other@example.com", True)
check("a normal typing state still targets the bare contact",
      other_chat.typing == [("Other", True)]
      and room_chat.typing == [])

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("All typing OSD tests passed.")
