"""Offscreen tests for XEP-0084 / XEP-0153 / XEP-0398 avatars.

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_avatars.py
"""
import asyncio
import base64
import os
import struct
import sys
import tempfile
import zlib
from xml.etree import ElementTree as ET

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_SCRATCH = tempfile.mkdtemp(prefix="stanza_avatars_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

asyncio.set_event_loop(asyncio.new_event_loop())

import slixmpp
from PyQt6 import QtCore, QtGui, QtWidgets

from stanza_im.i18n import load as i18n_load
from stanza_im.core.client import JabberClient, _avatar_data_from_iq
from stanza_im.include.avatars import image_mime, image_size
from stanza_im.include.images import valid_image_bytes

i18n_load("en")
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAACXBIWXMAAA7EAAAOxAGV"
    "Kw4bAAAAFklEQVQImWP8z8DAwMDAxMDAwMDAAAANHQEDDMfniQAAAABJRU5ErkJggg==")
_PNG_B64 = base64.b64encode(_PNG).decode("ascii")


# ── image sniffing ───────────────────────────────────────────────
check("PNG mime sniffed", image_mime(_PNG) == "image/png")
check("JPEG mime sniffed", image_mime(b"\xff\xd8\xff\xe0rest") == "image/jpeg")
check("unknown mime", image_mime(b"nonsense") == "application/octet-stream")
check("image size read", image_size(_PNG) == (2, 2))
check("broken image size is zero", image_size(b"nonsense") == (0, 0))

# Qt can accept a PNG while libpng only logs a warning (a bad iCCP profile, or
# a partially damaged IDAT stream).  Feeding such a file to QML repeats those
# warnings and can wedge it, so the shared validator must inspect PNG chunks.
def _png_chunk(kind, data):
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def _png_bytes(extra=b"", idat=None):
    width = height = 8
    pixels = b"".join(b"\x00" + bytes([255, 0, 0, 255]) * width
                      for _ in range(height))
    compressed = zlib.compress(pixels) if idat is None else idat
    return (b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", struct.pack(
                ">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + extra
            + _png_chunk(b"IDAT", compressed)
            + _png_chunk(b"IEND", b""))


valid_png = _png_bytes()
check("the strict PNG validator accepts a valid PNG",
      valid_image_bytes(valid_png))
bad_iccp = _png_bytes(extra=_png_chunk(b"iCCP", b"p\x00\x00not-zlib"))
check("Qt alone accepts a PNG with a broken iCCP profile",
      bool(QtGui.QImage().loadFromData(bad_iccp)))
check("the strict PNG validator rejects a broken iCCP profile",
      not valid_image_bytes(bad_iccp))
compressed = bytearray(zlib.compress(
    b"".join(b"\x00" + bytes([255, 0, 0, 255]) * 8 for _ in range(8))))
compressed[0] ^= 0x55
check("the strict PNG validator rejects a corrupt IDAT stream",
      not valid_image_bytes(_png_bytes(idat=bytes(compressed))))


# ── avatar data payload parsing ──────────────────────────────────
iq = slixmpp.Iq()
pubsub = ET.SubElement(iq.xml, "{http://jabber.org/protocol/pubsub}pubsub")
items = ET.SubElement(pubsub, "{http://jabber.org/protocol/pubsub}items")
item = ET.SubElement(items, "{http://jabber.org/protocol/pubsub}item")
data = ET.SubElement(item, "{urn:xmpp:avatar:data}data")
data.text = _PNG_B64
check("avatar data decoded from IQ", _avatar_data_from_iq(iq) == _PNG)


# ── client behaviour ─────────────────────────────────────────────
client = JabberClient("me@example.com/r", "pw")
check("xep_0153 registered", "xep_0153" in client.xmpp.plugin)
check("xep_0084 registered", "xep_0084" in client.xmpp.plugin)

updates = []
client.on("avatar_updated", lambda jid, path: updates.append((jid, path)))

check("avatar applied", client._apply_avatar("bob@example.com", _PNG) is True)
check("avatar_updated emitted", updates and updates[-1][0] == "bob@example.com")
check("avatar cached on disk", os.path.isfile(updates[-1][1]))
check("identical avatar is deduplicated",
      client._apply_avatar("bob@example.com", _PNG) is False)


# ── XEP-0153 presence hash ───────────────────────────────────────
fetched = []
client.get_vcard = lambda jid, force=False: fetched.append((jid, force))

pres = slixmpp.Presence()
pres["from"] = "bob@example.com/phone"
pres["vcard_temp_update"]["photo"] = "newhash"
client._on_vcard_avatar_update(pres)
check("changed vCard hash refetches the card",
      fetched == [("bob@example.com", True)])

fetched.clear()
client._avatar_ids["bob@example.com"] = "samehash"
pres["vcard_temp_update"]["photo"] = "samehash"
client._on_vcard_avatar_update(pres)
check("unchanged vCard hash is ignored", fetched == [])


# ── XEP-0084 metadata handling ───────────────────────────────────
scheduled = []
client._start_task = lambda coro: (scheduled.append(coro), coro.close())
items = ET.fromstring(
    "<items xmlns='http://jabber.org/protocol/pubsub#event' "
    "node='urn:xmpp:avatar:metadata'><item>"
    "<metadata xmlns='urn:xmpp:avatar:metadata'>"
    "<info id='sha1xyz' type='image/png' bytes='123'/></metadata>"
    "</item></items>")
client._avatar_ids.pop("carol@example.com", None)
client._handle_avatar_metadata("carol@example.com", items)
check("metadata schedules an avatar retrieval", len(scheduled) == 1)

scheduled.clear()
client._avatar_ids["carol@example.com"] = "sha1xyz"
client._handle_avatar_metadata("carol@example.com", items)
check("unchanged metadata id is ignored", scheduled == [])


# ── XEP-0084/0398 publishing our avatar ──────────────────────────
class _FakeAvatar:
    def __init__(self):
        self.published = []
        self.metadata = []

    async def publish_avatar(self, raw):
        self.published.append(raw)

    async def publish_avatar_metadata(self, items, **kwargs):
        self.metadata.append(items)


fake = _FakeAvatar()
plugin = client.xmpp.plugin["xep_0084"]
plugin.publish_avatar = fake.publish_avatar
plugin.publish_avatar_metadata = fake.publish_avatar_metadata
hashes = []
client._set_vcard_avatar_hash = lambda digest: hashes.append(digest)
asyncio.get_event_loop().run_until_complete(
    client._publish_own_avatar_async(_PNG))
check("own avatar published to PEP", fake.published == [_PNG])
check("own avatar metadata has dimensions",
      fake.metadata and fake.metadata[0][0]["width"] == 2
      and fake.metadata[0][0]["height"] == 2
      and fake.metadata[0][0]["type"] == "image/png")
check("XEP-0153 hash updated after publishing",
      hashes and hashes[0] == __import__("hashlib").sha1(_PNG).hexdigest())


# ── PEP event routing ────────────────────────────────────────────
msg = slixmpp.Message()
msg["from"] = "dave@example.com"
event = ET.SubElement(
    msg.xml, "{http://jabber.org/protocol/pubsub#event}event")
node = ET.SubElement(
    event, "{http://jabber.org/protocol/pubsub#event}items")
node.set("node", "urn:xmpp:avatar:metadata")
entry = ET.SubElement(
    node, "{http://jabber.org/protocol/pubsub#event}item")
metadata = ET.SubElement(entry, "{urn:xmpp:avatar:metadata}metadata")
info = ET.SubElement(metadata, "{urn:xmpp:avatar:metadata}info")
info.set("id", "sha1dave")
info.set("type", "image/png")
handled = []
client._handle_avatar_metadata = lambda jid, it: handled.append(jid)
client._maybe_pep_event(msg)
check("avatar metadata PEP event routed", handled == ["dave@example.com"])

# XEP-0033 replyto attribution: a PEP event relayed from a service JID is
# attributed to the real sender carried in <addresses/>.
from stanza_im.core.client import _replyto_address

relayed = slixmpp.Message()
relayed["from"] = "pubsub.example.com"
event = ET.SubElement(
    relayed.xml, "{http://jabber.org/protocol/pubsub#event}event")
node = ET.SubElement(
    event, "{http://jabber.org/protocol/pubsub#event}items")
node.set("node", "urn:xmpp:avatar:metadata")
entry = ET.SubElement(
    node, "{http://jabber.org/protocol/pubsub#event}item")
metadata = ET.SubElement(entry, "{urn:xmpp:avatar:metadata}metadata")
info = ET.SubElement(metadata, "{urn:xmpp:avatar:metadata}info")
info.set("id", "sha1relay")
addrs = ET.SubElement(relayed.xml, "{http://jabber.org/protocol/address}addresses")
addr = ET.SubElement(addrs, "{http://jabber.org/protocol/address}address")
addr.set("type", "replyto")
addr.set("jid", "real@example.com/bot")
check("replyto address parsed", _replyto_address(relayed) == "real@example.com")
handled2 = []
client._handle_avatar_metadata = lambda jid, it: handled2.append(jid)
client._maybe_pep_event(relayed)
check("relayed PEP event attributed to the replyto JID",
      handled2 == ["real@example.com"])
check("no replyto address yields empty", _replyto_address(slixmpp.Message()) == "")

# The avatar fetch logs expected failures (IqError/timeout) without a traceback.
_src = open(os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "stanza_im", "core", "client.py"), encoding="utf-8").read()
check("avatar fetch handles expected failures without a traceback",
      "except (slixmpp.exceptions.IqError, asyncio.TimeoutError) as exc:" in _src
      and 'logger.debug("Avatar retrieval for %s failed: %s", jid, exc)' in _src)

# ── avatar cache file names ──────────────────────────────────────
from stanza_im.include import avatars as avatars_mod

room = "obshenie@conference.jabberworld.info"
paths = {nick: avatars_mod.avatar_path(f"{room}/{nick}")
         for nick in ("Мария", "Ольга", "Дарья", "Иван", "Пётр")}
check("non-ASCII nicknames get distinct avatar files",
      len(set(paths.values())) == len(paths))
check("the readable room prefix is kept",
      all(os.path.basename(path).startswith(
          "obshenie@conference.jabberworld.info_")
          for path in paths.values()))
check("the same key always maps to the same file",
      avatars_mod.avatar_path(f"{room}/Мария") == paths["Мария"])
check("an ASCII JID keeps its plain file name",
      os.path.basename(avatars_mod.avatar_path("bob@example.com"))
      == "bob@example.com.png")
long_a = f"{room}/" + "ю" * 250
long_b = f"{room}/" + "я" * 250
check("long non-ASCII keys stay within the file-name limit and differ",
      len(os.path.basename(avatars_mod.avatar_path(long_a))) <= 200
      and avatars_mod.avatar_path(long_a) != avatars_mod.avatar_path(long_b))

img = QtGui.QImage(3, 3, QtGui.QImage.Format.Format_RGB32)
img.fill(QtGui.QColor("#cc0000"))
buffer = QtCore.QBuffer()
buffer.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
img.save(buffer, "PNG")
_png2 = bytes(buffer.data())
saved_a = avatars_mod.save_avatar(f"{room}/Мария", _PNG)
saved_b = avatars_mod.save_avatar(f"{room}/Ольга", _png2)
check("colliding nicknames are stored in different files", saved_a != saved_b)
check("both cached avatar files exist",
      os.path.isfile(saved_a) and os.path.isfile(saved_b))
check("the cached avatars stay distinct",
      avatars_mod.avatar_data_uri(f"{room}/Мария")
      != avatars_mod.avatar_data_uri(f"{room}/Ольга"))

# A corrupt cached PNG used to be decoded for every message; libpng then
# emitted "invalid distance" / "bad header" repeatedly and could wedge the
# QML image reader.  It must be rejected and removed once.
bad_jid = f"{room}/Corrupt"
bad_path = avatars_mod.avatar_path(bad_jid)
avatars_mod.ensure_dirs()
with open(bad_path, "wb") as fh:
    fh.write(_PNG[:24] + b"\x00" * 8)
check("a corrupt cached avatar is not reported as present",
      avatars_mod.has_avatar(bad_jid) is False)
check("a corrupt cached avatar is removed",
      not os.path.isfile(bad_path))
check("a corrupt cached avatar has no data URI",
      avatars_mod.avatar_data_uri(bad_jid) is None)
check("a corrupt avatar is not accepted when saved",
      avatars_mod.save_avatar("bad@example.com", b"not-an-image") == ""
      and not os.path.isfile(avatars_mod.avatar_path("bad@example.com")))
check("a corrupt file is not migrated by ensure_avatar",
      avatars_mod.ensure_avatar("bad@example.com", bad_path) == "")

# ── old cache names are migrated to the current scheme ──────────
legacy_nick = "Миграция"
legacy_jid = f"{room}/{legacy_nick}"
avatars_mod.ensure_dirs()
legacy_path = os.path.join(
    avatars_mod.AVATARS_DIR,
    avatars_mod._SAFE_RE.sub("_", legacy_jid) + ".png")
with open(legacy_path, "wb") as fh:
    fh.write(_PNG)
canonical = avatars_mod.avatar_path(legacy_jid)
check("an old avatar file name is migrated",
      avatars_mod.ensure_avatar(legacy_jid, legacy_path) == canonical
      and os.path.isfile(canonical))
check("the old file is kept for a stale list path",
      os.path.isfile(legacy_path))
check("the migrated avatar is readable by JID",
      avatars_mod.avatar_data_uri(legacy_jid) is not None)
check("a canonical path is returned unchanged",
      avatars_mod.ensure_avatar(legacy_jid, canonical) == canonical)
check("a missing path falls back to the cached file",
      avatars_mod.ensure_avatar(legacy_jid, "/no/such/avatar.png") == canonical)
check("an unknown JID without a file yields an empty path",
      avatars_mod.ensure_avatar("unknown@example.com", "") == "")

# The default placeholder is an avatar too: a corrupt _default.png used to be
# handed to every participant without a vCard photo, flooding libpng and
# wedging QML.  It must self-heal instead.
default_path = avatars_mod.default_avatar()
check("the default avatar is a valid image",
      os.path.isfile(default_path)
      and not QtGui.QImage(default_path).isNull())
with open(default_path, "wb") as fh:
    fh.write(b"not-a-png")
avatars_mod._DEFAULT_AVATAR_OK = False
avatars_mod._URI_CACHE.pop("__default__", None)
regenerated = avatars_mod.default_avatar()
check("a corrupt default avatar is regenerated",
      regenerated == default_path
      and not QtGui.QImage(regenerated).isNull())
default_uri = avatars_mod.default_avatar_uri()
check("the default avatar data URI is valid",
      default_uri.startswith("data:image/png;base64,")
      and bool(QtGui.QImage().loadFromData(
          base64.b64decode(default_uri.split(",", 1)[1]))))
check("the safe avatar loader returns a placeholder for a bad path",
      not avatars_mod.load_avatar_pixmap("/no/such/avatar.png").isNull())

print("FAILURES:", FAILURES if FAILURES else "none")
sys.exit(1 if FAILURES else 0)
