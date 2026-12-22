"""Error replies must not be mistaken for a peer's XEP-0085 activity."""
import asyncio
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["XDG_DATA_HOME"] = tempfile.mkdtemp(prefix="stanza_chat_activity_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(os.environ["XDG_DATA_HOME"], "c")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stanza_im.core.client import JabberClient


class _Msg:
    def __init__(self, frm, mtype, state, xml=None):
        self._values = {"from": frm, "to": "me@example.com/res",
                        "type": mtype, "chat_state": state}
        self.xml = xml

    def __getitem__(self, key):
        return self._values.get(key, "")

    def get(self, key, default=None):
        return self._values.get(key, default)


async def _case():
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())
    client = JabberClient("me@example.com/res", "pw")
    events = []
    typing_events = []
    client.on("chatstate_received", lambda *args: events.append(args))
    client.on("typing", lambda *args: typing_events.append(args))

    client._on_chatstate(_Msg("alex@example.com", "error", "active"))
    client._on_chatstate(_Msg("bob@example.com", "chat", "active"))
    client._on_chatstate(_Msg("bob@example.com/phone", "chat", "active"))
    room = "room@conference.example.com"
    client.groupchats[room] = type("_Room", (), {
        "users": {"alice": {"real_jid": "alice@example.com"}}})()
    client._on_chatstate(_Msg(
        f"{room}/alice", "chat", "composing"))
    client._on_chatstate(_Msg(
        f"{room}/bob", "groupchat", "composing"))
    x_ns = "http://jabber.org/protocol/muc#user"
    from xml.etree import ElementTree as ET
    xml = ET.fromstring(
        f"<message xmlns='jabber:client'><x xmlns='{x_ns}'/></message>")
    client._on_chatstate(_Msg(
        "alice@example.com/laptop", "chat", "composing", xml=xml))
    return events, typing_events


events, typing_events = asyncio.run(_case())
room = "room@conference.example.com"
room_key = room + "/alice"
checks = [
    ("an error chat state is ignored",
     all(frm != "alex@example.com" for frm, _ in events)),
    ("a normal chat state still reaches the UI",
     ("bob@example.com", "active") in events),
    ("a full 1:1 JID still maps to the bare contact",
     ("bob@example.com", "active") in events),
    ("a room PM chat state keeps its occupant room/nick key",
     (room_key, "composing") in events
     and ("room@conference.example.com", "composing") not in events),
    ("a real-JID room PM state maps back to room/nick",
     events.count((room_key, "composing")) == 2
     and typing_events.count((room_key, True)) == 2),
    ("groupchat chat states remain ignored",
     all(frm != f"{room}/bob" for frm, _state in events)
     and all(frm != f"{room}/bob" for frm, _flag in typing_events)),
    ("typing events use the room PM conversation key",
     (room_key, True) in typing_events),
]
failures = []
for name, ok in checks:
    print(("PASS" if ok else "FAIL") + ": " + name)
    if not ok:
        failures.append(name)
if failures:
    print("FAILURES:", failures)
    sys.exit(1)
print("All chat-activity tests passed.")
