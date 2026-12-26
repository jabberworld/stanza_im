"""Offscreen smoke tests for XEP-0490 Message Displayed Synchronization.

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_mds.py
"""
import asyncio
import os
import sys
import tempfile
from xml.etree import ElementTree as ET

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_SCRATCH = tempfile.mkdtemp(prefix="stanza_mds_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtWidgets

import slixmpp

from stanza_im.core.client import (
    JabberClient, NS_MDS, NS_PUBSUB, NS_PUBSUB_EVENT, NS_MDS_ASSIST,
)

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


c = JabberClient("me@example.com/res", "pw", message_displayed_sync=True)
c._mds_pubsub_options = True
c._mds_server_assist = True

mds_events = []
c.on("mds_displayed", lambda *a: mds_events.append(a[:2]))

# 1. PEP publish IQ shape ------------------------------------------------------
iq = c._mds_build_pep("bob@example.com", "sid-123")
xml = iq.xml
item = next(it for it in xml.iter(f"{{{NS_PUBSUB}}}item"))
check("pep item id is chat jid", item.get("id") == "bob@example.com")
publish = next(xml.iter(f"{{{NS_PUBSUB}}}publish"))
check("pep node", publish.get("node") == NS_MDS)
disp = next(xml.iter(f"{{{NS_MDS}}}displayed"))
sid_el = next(disp.iter("{urn:xmpp:sid:0}stanza-id"))
check("pep stanza-id by/id",
      sid_el.get("by") == c.jid_str and sid_el.get("id") == "sid-123")
opts = list(xml.iter(f"{{{NS_PUBSUB}}}publish-options"))
check("pep publish-options", len(opts) == 1)

# without publish-options support -------------------------------------------
c._mds_pubsub_options = False
iq2 = c._mds_build_pep("bob@example.com", "sid-2")
check("no options when unsupported",
      len(list(iq2.xml.iter(f"{{{NS_PUBSUB}}}publish-options"))) == 0)
c._mds_pubsub_options = True

# 2. server-assist message shape ------------------------------------------------
msg = c._mds_build_message("bob@example.com", "sid-3", "msgid-9")
mxml = msg.xml
marker = next(mxml.iter("{urn:xmpp:chat-markers:0}displayed"))
check("assist chat-marker id", marker.get("id") == "msgid-9")
s2 = next(mxml.iter(f"{{{NS_MDS}}}displayed"))
st2 = next(s2.iter("{urn:xmpp:sid:0}stanza-id"))
check("assist mds sid", st2.get("id") == "sid-3")

# 3. remote apply dedup + emit -------------------------------------------------
c._mds_apply_remote("bob@example.com", "sid-10", by=c.jid_str)
check("apply emits with the remote sid",
      len(mds_events) == 1
      and mds_events[0] == ("bob@example.com", "sid-10"))
c._mds_apply_remote("bob@example.com", "sid-10", by=c.jid_str)
check("apply dedups", len(mds_events) == 1)
c._mds_apply_remote("", "")
check("apply ignores empties", len(mds_events) == 1)

# 4. scan PEP result items -------------------------------------------------------
root = ET.Element("root")
items = ET.SubElement(root, f"{{{NS_PUBSUB}}}items")
items.set("node", NS_MDS)
item = ET.SubElement(items, f"{{{NS_PUBSUB}}}item")
item.set("id", "alice@example.com")
disp = ET.SubElement(item, f"{{{NS_MDS}}}displayed")
st = ET.SubElement(disp, "{urn:xmpp:sid:0}stanza-id")
st.set("by", c.jid_str)
st.set("id", "sid-alice")
found = list(c._mds_scan_result(root))
check("scan result", found == [("alice@example.com", "sid-alice", c.jid_str)])

# 5. notification event handling -----------------------------------------------
headline = slixmpp.Message()
headline["type"] = "headline"
headline["from"] = "me@example.com"
headline["to"] = "me@example.com/res"
event = ET.SubElement(headline.xml, f"{{{NS_PUBSUB_EVENT}}}event")
ev_items = ET.SubElement(event, f"{{{NS_PUBSUB_EVENT}}}items")
ev_items.set("node", NS_MDS)
ev_item = ET.SubElement(ev_items, f"{{{NS_PUBSUB_EVENT}}}item")
ev_item.set("id", "carol@example.com")
edisp = ET.SubElement(ev_item, f"{{{NS_MDS}}}displayed")
est = ET.SubElement(edisp, "{urn:xmpp:sid:0}stanza-id")
est.set("by", c.jid_str)
est.set("id", "sid-carol")

_before = list(mds_events)
c._on_message(headline)
check("notification applies", len(mds_events) == len(_before) + 1
      and mds_events[-1] == ("carol@example.com", "sid-carol"))

# notification from a third party is ignored ------------------------------------
h2 = slixmpp.Message()
h2["type"] = "headline"
h2["from"] = "evil@elsewhere.im"
h2["to"] = "me@example.com/res"
ev2 = ET.SubElement(h2.xml, f"{{{NS_PUBSUB_EVENT}}}event")
it2 = ET.SubElement(ET.SubElement(
    ev2, f"{{{NS_PUBSUB_EVENT}}}items"),
    f"{{{NS_PUBSUB_EVENT}}}item")
it2.set("id", "dave@example.com")
d2 = ET.SubElement(it2, f"{{{NS_MDS}}}displayed")
st2b = ET.SubElement(d2, "{urn:xmpp:sid:0}stanza-id")
st2b.set("by", "evil@elsewhere.im")
st2b.set("id", "sid-dave")
_before2 = list(mds_events)
c._on_message(h2)
check("foreign notification ignored", list(mds_events) == _before2)

# 6. mark-displayed uses tracked sid -------------------------------------------
c._mds_track("eve@example.com", slixmpp.Message(), "sid-track")
check("track sid", c._mds_last_sid.get("eve@example.com") == "sid-track")
c.mds_mark_displayed("eve@example.com")
check("mark updates local", c._mds_local.get("eve@example.com") == "sid-track")

# 6b. our own PEP echo is never "another device" -------------------------------
c_own = JabberClient("me@example.com/res", "pw", message_displayed_sync=True)
own_events = []
c_own.on("mds_displayed", lambda *a: own_events.append(a[:2]))
c_own._mds_track("eve@example.com", slixmpp.Message(), "own-old")
c_own.mds_mark_displayed("eve@example.com")
c_own._mds_apply_remote("eve@example.com", "own-old",
                        by=c_own.jid_str)
check("an immediate echo of our own publish is ignored", not own_events)
c_own._mds_track("eve@example.com", slixmpp.Message(), "own-new")
c_own.mds_mark_displayed("eve@example.com")
c_own._mds_apply_remote("eve@example.com", "own-old",
                        by=c_own.jid_str)
check("a delayed echo of an older own publish is ignored", not own_events)
c_own._mds_apply_remote("eve@example.com", "remote-side",
                        by=c_own.jid_str)
check("another device's state still applies",
      own_events == [("eve@example.com", "remote-side")])

# 6aa. authority is per conversation kind (XEP-0490 §4.2/§5.1) ------------
c_room = JabberClient("me@example.com/res", "pw", message_displayed_sync=True)
room_jid = "room@conference.example"
c_room._known_rooms.add(room_jid)
room_events = []
c_room.on("mds_displayed", lambda *a: room_events.append(a[:2]))

room_pep = c_room._mds_build_pep(room_jid, "room-sid-1")
room_sid_el = next(room_pep.xml.iter("{urn:xmpp:sid:0}stanza-id"))
check("MUC PEP publish uses the room as stanza-id authority",
      room_sid_el.get("by") == room_jid
      and room_sid_el.get("id") == "room-sid-1")
room_assist = c_room._mds_build_message(room_jid, "room-sid-2", "marker-2")
room_assist_sid = next(room_assist.xml.iter("{urn:xmpp:sid:0}stanza-id"))
check("MUC server-assist uses the room as stanza-id authority",
      room_assist_sid.get("by") == room_jid)

c_room._mds_apply_remote(room_jid, "room-sid-1", by=room_jid)
check("a room point with by=room applies",
      room_events == [(room_jid, "room-sid-1")])
room_events.clear()
c_room._mds_apply_remote(room_jid, "room-sid-2", by=c_room.jid_str)
check("a room point with by=self is rejected", not room_events)
c_room._mds_apply_remote(room_jid, "room-sid-3", by="other@example.com")
check("a room point with a foreign by is rejected", not room_events)
c_room._mds_apply_remote(room_jid, "room-sid-4")
check("a point without by is rejected", not room_events)
c._mds_apply_remote("bob@example.com", "peer-sid", by="bob@example.com")
check("a 1:1 point with by=peer is rejected",
      ("bob@example.com", "peer-sid") not in mds_events)

# malformed payloads: displayed must contain exactly one stanza-id ----------
bad_item = ET.Element(f"{{{NS_PUBSUB_EVENT}}}item", {"id": "bob@example.com"})
bad_disp = ET.SubElement(bad_item, f"{{{NS_MDS}}}displayed")
ET.SubElement(bad_disp, "{urn:xmpp:sid:0}stanza-id",
              {"by": c.jid_str, "id": "one"})
ET.SubElement(bad_disp, "{urn:xmpp:sid:0}stanza-id",
              {"by": c.jid_str, "id": "two"})
check("two stanza-ids in one displayed item are rejected",
      c._mds_payload(bad_item) == ("", ""))

# 6ab. MUC tracking requires a real stanza-id, never a message/origin id ----
c_muc = JabberClient("me@example.com/res", "pw", message_displayed_sync=True)
c_muc._known_rooms.add(room_jid)
gm = slixmpp.Message()
gm["from"] = f"{room_jid}/alice"
gm["type"] = "groupchat"
gm["body"] = "no server id"
gm["id"] = "purple-local-id"
c_muc._on_groupchat_message(gm)
check("MUC message without stanza-id is not tracked for MDS",
      room_jid not in c_muc._mds_last_sid)
c_muc.mds_mark_displayed(room_jid)
check("MUC without stanza-id publishes nothing",
      room_jid not in c_muc._mds_local)
gm2 = slixmpp.Message()
gm2["from"] = f"{room_jid}/alice"
gm2["type"] = "groupchat"
gm2["body"] = "server id"
gm2["id"] = "client-id-2"
ET.SubElement(gm2.xml, "{urn:xmpp:sid:0}stanza-id",
              {"by": room_jid, "id": "room-server-sid-2"})
c_muc._on_groupchat_message(gm2)
check("MUC message with stanza-id is tracked",
      c_muc._mds_last_sid.get(room_jid) == "room-server-sid-2")

# 6ac. room PEP event and embedded MDS are accepted only with by=room --------
peprov = slixmpp.Message()
peprov["type"] = "headline"
peprov["from"] = "me@example.com"
peprov["to"] = "me@example.com/res"
event = ET.SubElement(peprov.xml, f"{{{NS_PUBSUB_EVENT}}}event")
ev_items = ET.SubElement(event, f"{{{NS_PUBSUB_EVENT}}}items")
ev_items.set("node", NS_MDS)
ev_item = ET.SubElement(ev_items, f"{{{NS_PUBSUB_EVENT}}}item")
ev_item.set("id", room_jid)
edisp = ET.SubElement(ev_item, f"{{{NS_MDS}}}displayed")
est = ET.SubElement(edisp, "{urn:xmpp:sid:0}stanza-id")
est.set("by", room_jid)
est.set("id", "room-sid-event")
c_room._on_message(peprov)
check("a PEP event with room authority applies",
      room_events == [(room_jid, "room-sid-event")])

embedded = slixmpp.Message()
embedded["from"] = "me@example.com/res"
embedded["to"] = "bob@example.com"
embedded["type"] = "chat"
em_disp = ET.SubElement(embedded.xml, f"{{{NS_MDS}}}displayed")
em_sid = ET.SubElement(em_disp, "{urn:xmpp:sid:0}stanza-id")
em_sid.set("by", "me@example.com")
em_sid.set("id", "embedded-self")
sid, by = c._embedded_mds(embedded)
check("embedded MDS exposes id and authority",
      (sid, by) == ("embedded-self", "me@example.com"))

# 6c. no "displayed on another device" status line ---------------------------
import inspect

from stanza_im.i18n import en, ru
from stanza_im.ui.main_window import MainWindow

_mds_src = inspect.getsource(MainWindow._on_mds_displayed)
check("the MDS handler adds no chat status line",
      "add_status" not in _mds_src
      and "mds_displayed_elsewhere" not in _mds_src)
check("the status text is gone from the dictionaries",
      "mds_displayed_elsewhere" not in en.STRINGS
      and "mds_displayed_elsewhere" not in ru.STRINGS)
check("en and ru dictionaries stay in sync", set(en.STRINGS) == set(ru.STRINGS))


# 6d. server-assist marker carries the MDS payload in the same message -------
assist = slixmpp.Message()
assist["type"] = "chat"
assist["from"] = c.jid_str
assist["to"] = "room@conf.example"
marker = ET.SubElement(assist.xml, "{urn:xmpp:chat-markers:0}displayed")
marker.set("id", "msg-1")
disp = ET.SubElement(assist.xml, f"{{{NS_MDS}}}displayed")
sid_el = ET.SubElement(disp, "{urn:xmpp:sid:0}stanza-id")
sid_el.set("by", c.jid_str)
sid_el.set("id", "sid-assist")
_before3 = list(mds_events)
asyncio.get_event_loop().run_until_complete(
    c._on_bodyless_chat_marker_stanza(assist))
check("server-assist marker applies embedded MDS",
      mds_events[-1:] == [("room@conf.example", "sid-assist")]
      and len(mds_events) == len(_before3) + 1)


# 6e. the view keeps the control ref and the MDS stanza-id separate ----------
from stanza_im.ui.chat_view import ChatView  # noqa: E402

if hasattr(ChatView, "_mark_message"):
    _html = ChatView._mark_message(
        "body", "Bob", message_id="msg-control", stanza_id="sid-mds")
    check("the view renders a separate data-stanza-sid",
          'data-stanza-id="msg-control"' in _html
          and 'data-stanza-sid="sid-mds"' in _html)

# 7. seeded displayed state suppresses stale catch-up --------------------------
c_seed = JabberClient("me@example.com/res", "pw", message_displayed_sync=True)
seed_events = []
c_seed.on("mds_displayed", lambda *a: seed_events.append(a[:2]))
c_seed.set_displayed_state({"frank@example.com": "sid-old", "": "x",
                            "g@example.com": ""})
c_seed._mds_apply_remote("frank@example.com", "sid-old",
                         by=c_seed.jid_str)
check("seeded state suppresses stale apply", not seed_events)
c_seed._mds_apply_remote("frank@example.com", "sid-new",
                         by=c_seed.jid_str)
check("newer state still applies after seeding",
      seed_events == [("frank@example.com", "sid-new")])
c_seed._mds_apply_remote("frank@example.com", "sid-old", force=True,
                         by=c_seed.jid_str)
check("a forced catch-up re-applies an equal seeded state",
      seed_events[-1] == ("frank@example.com", "sid-old"))
check("seed ignores blank jids/sids",
      "" not in c_seed._mds_local and "g@example.com" not in c_seed._mds_local)

# 7. toggle off ----------------------------------------------------------------
c_off = JabberClient("me@example.com/r", "pw", message_displayed_sync=False)
c_off.mds_mark_displayed("any@example.com")
check("disabled does nothing", not c_off._mds_local)

print("FAILURES:", FAILURES if FAILURES else "none")
sys.exit(1 if FAILURES else 0)