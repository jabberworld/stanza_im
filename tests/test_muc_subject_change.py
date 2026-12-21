"""Offscreen tests: MUC subject changes are sent to the room and surfaced."""
import asyncio
import os
import sys
import time
from xml.etree import ElementTree as ET

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtWidgets
import slixmpp

from stanza_im.core.client import GroupChatInfo, JabberClient
from stanza_im.i18n import load as i18n_load, en, ru, uk
from stanza_im.ui.main_window import MainWindow

i18n_load("en")
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


def _msg(frm: str, inner: str, mtype: str = "groupchat"):
    raw = (f"<message xmlns='jabber:client' type='{mtype}' "
           f"from='{frm}' to='me'>{inner}</message>")
    return slixmpp.Message(xml=ET.fromstring(raw))


class _FakeMessage(dict):
    def __init__(self):
        super().__init__()
        self.xml = ET.Element("{jabber:client}message")
        self.sent = False

    def send(self):
        self.sent = True


class _FakeXmpp:
    def __init__(self):
        self.msg = None

    def Message(self):
        self.msg = _FakeMessage()
        return self.msg


class _FakeChat:
    def __init__(self):
        self.subjects = []
        self.statuses = []

    def set_subject(self, subjects):
        self.subjects = list(subjects or [])

    def add_status(self, text, timestamp=""):
        self.statuses.append((text, timestamp))


class _FakeChatWindow:
    def __init__(self, chat):
        self.chat = chat

    def get_chat(self, _room):
        return self.chat


ROOM = "room@conference.example"

# 1. set_muc_subject addresses the bare room and waits for server echo --------
client = JabberClient.__new__(JabberClient)
client.xmpp = _FakeXmpp()
client.groupchats = {ROOM: GroupChatInfo(ROOM, "me")}
client.groupchats[ROOM].subject = "Old"
client._muc_subjects = {ROOM: [("", "Old")]}
client.set_muc_subject(ROOM, "New topic", langs=[("en", "New EN")])
sent = client.xmpp.msg
check("MUC subject is sent to the bare room JID",
      sent is not None and sent.get("to") == ROOM
      and sent.get("type") == "groupchat" and sent.sent)
check("MUC subject carries default and language variants",
      sent.get("subject") == "New topic"
      and len(sent.xml.findall("{jabber:client}subject")) == 1
      and sent.xml.find(
          "{jabber:client}subject").get(
              "{http://www.w3.org/XML/1998/namespace}lang") == "en")
check("MUC subject state is not changed before the server confirms it",
      client.groupchats[ROOM].subject == "Old"
      and client._muc_subjects[ROOM] == [("", "Old")])

# 2. Incoming subject broadcasts resolve actor and real changes ---------------
events = []
client.emit = lambda *args: events.append(args)
client._muc_subjects = {ROOM: [("", "Old")]}
client.groupchats[ROOM].subject = "Old"
client._on_groupchat_subject(
    _msg(f"{ROOM}/Alice", "<subject>New topic</subject>"))
check("an incoming subject change updates state and identifies the actor",
      client.groupchats[ROOM].subject == "New topic"
      and client._muc_subjects[ROOM] == [("", "New topic")]
      and events[-1] == ("muc_subject_changed", ROOM,
                         [("", "New topic")], "Alice", True))
client._on_groupchat_subject(
    _msg(f"{ROOM}/Alice", "<subject>New topic</subject>"))
check("a repeated subject announcement is not a change",
      events[-1] == ("muc_subject_changed", ROOM,
                     [("", "New topic")], "Alice", False))
client._on_groupchat_subject(
    _msg(f"{ROOM}/Bob", "<subject/>"))
check("a cleared subject is delivered as an empty change",
      client.groupchats[ROOM].subject == ""
      and events[-1] == ("muc_subject_changed", ROOM,
                         [("", "")], "Bob", True))
# Occupant-id fallback when the subject stanza comes from the bare room.
client.groupchats[ROOM].users["Alice"] = {"occupant_id": "occ-1"}
client._muc_subjects[ROOM] = [("", "Old")]
client._on_groupchat_subject(_msg(
    ROOM, "<subject>By id</subject>"
          "<occupant-id xmlns='urn:xmpp:occupant-id:0' id='occ-1'/>"))
check("an occupant id resolves the actor when from has no nick",
      events[-1][3] == "Alice" and events[-1][4] is True)

# 3. Chat status line shows who changed the topic ----------------------------
chat = _FakeChat()
mw = MainWindow.__new__(MainWindow)
mw._client = None
mw._chat_window = _FakeChatWindow(chat)
mw._muc_joined = {ROOM}
mw._muc_join_grace = {ROOM: time.monotonic() - 10.0}
mw._on_muc_subject_changed(ROOM, [("", "Fresh topic")], "Alice", True)
check("a subject change adds a chat status line",
      chat.subjects == [("", "Fresh topic")]
      and len(chat.statuses) == 1
      and "Alice" in chat.statuses[0][0]
      and "Fresh topic" in chat.statuses[0][0])
count = len(chat.statuses)
mw._on_muc_subject_changed(ROOM, [("", "Fresh topic")], "Alice", False)
check("an unchanged/initial subject adds no chat status line",
      len(chat.statuses) == count)
mw._on_muc_subject_changed(ROOM, [], "Alice", True)
check("clearing the subject adds a cleared status line",
      len(chat.statuses) == count + 1
      and "Alice" in chat.statuses[-1][0])
check("subject change strings exist for ru/en/uk",
      all("muc_subject_changed" in mod.STRINGS
          and "muc_subject_cleared" in mod.STRINGS
          and "muc_subject_change_failed" in mod.STRINGS
          for mod in (ru, en, uk)))

# 4. Subject error responses are not mistaken for a voice rejection ----------
err_client = JabberClient.__new__(JabberClient)
err_client.groupchats = {ROOM: GroupChatInfo(ROOM, "me")}
err_events = []
err_client.emit = lambda *args: err_events.append(args)
subject_error = _msg(
    ROOM,
    "<error code='403' type='auth'>"
    "<forbidden xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'/>"
    "<text xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'>Not allowed</text>"
    "</error><subject>Denied topic</subject>",
    mtype="error")
asyncio.run(err_client._on_muc_message_error_stanza(subject_error))
check("a rejected subject change emits muc_subject_failed",
      err_events == [("muc_subject_failed", ROOM, "forbidden",
                      "Not allowed")])
voice_error = _msg(
    ROOM,
    "<error code='403' type='auth'>"
    "<forbidden xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'/>"
    "<text xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'>No voice</text>"
    "</error><body>hello</body>", mtype="error")
err_events.clear()
asyncio.run(err_client._on_muc_message_error_stanza(voice_error))
check("a normal forbidden message still emits muc_send_forbidden",
      err_events == [("muc_send_forbidden", ROOM, "No voice")])

print()
if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
print("All MUC subject-change tests passed")
