"""Offscreen tests for XEP-0385 SIMS / XEP-0372 references / XEP-0300 hashes.

Parses the auxiliary media metadata a Monocles-style client attaches to an
HTTP-uploaded image and the XEP-0428 fallback / XEP-0066 OOB companions.

Run with:
    LD_LIBRARY_PATH=$HOME/.local/qtlibs/usr/lib/x86_64-linux-gnu \
    QT_QPA_PLATFORM=offscreen python3 tests/test_media_sharing.py
"""
import logging
import os
import sys
import tempfile
from types import SimpleNamespace
from xml.etree import ElementTree as ET

_SCRATCH = tempfile.mkdtemp(prefix="stanza_sims_")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stanza_im.core.client import message_media  # noqa: E402

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


class _Msg:
    """Minimal stanza stand-in exposing only ``.xml``."""

    def __init__(self, xml):
        self.xml = xml


DUMP = """
<message id="a041882f" type="groupchat" to="rain@jabberworld.info/walkbook"
         from="rpng@conference.linuxoid.in/rain">
  <reference xmlns="urn:xmpp:reference:0" type="data">
    <media-sharing xmlns="urn:xmpp:sims:1">
      <file xmlns="urn:xmpp:jingle:apps:file-transfer:5">
        <name>IMG_20261001_155153.jpg</name>
        <hash xmlns="urn:xmpp:hashes:2" algo="sha-256">HXADAAwoYmV1E7hGFR2d5pbcWqWtSCYCVfHmCjCT9S0=</hash>
        <hash xmlns="urn:xmpp:hashes:2" algo="sha-1">0WRCrAkGZ2DIQyKQ7tQ0yAW+D8g=</hash>
        <hash xmlns="urn:xmpp:hashes:2" algo="sha-512">vBMqTL2B0QNsQKM8AelGVgXFbhaDkfYJI/0XAEw3eIQiUrbjU5T8h4ukIG9mwqDXJ4hg7AwRoJYaMj3ACfeshQ==</hash>
        <media-type>image/jpeg</media-type>
        <size>132534</size>
        <width xmlns="https://schema.org/">1920</width>
        <height xmlns="https://schema.org/">1079</height>
      </file>
      <sources>
        <reference xmlns="urn:xmpp:reference:0" type="data"
                   uri="https://upload.jabberworld.info/u/ec27/Ukq/IMG.jpg"/>
      </sources>
    </media-sharing>
  </reference>
  <fallback xmlns="urn:xmpp:fallback:0" for="jabber:x:oob">
    <body end="110" start="1"/>
  </fallback>
  <fallback xmlns="urn:xmpp:fallback:0" for="urn:xmpp:sims:1">
    <body end="110" start="1"/>
  </fallback>
  <x xmlns="jabber:x:oob">
    <url>https://upload.jabberworld.info/u/ec27/Ukq/IMG.jpg</url>
  </x>
  <body> https://upload.jabberworld.info/u/ec27/Ukq/IMG.jpg</body>
</message>
"""

# 1. SIMS metadata ------------------------------------------------------------
media = message_media(_Msg(ET.fromstring(DUMP)))
check("SIMS metadata is parsed", media is not None)
check("the file name is read",
      media and media["name"] == "IMG_20261001_155153.jpg")
check("the file size is read", media and media["size"] == 132534)
check("the media type is read", media and media["media_type"] == "image/jpeg")
check("the dimensions are read",
      media and media["width"] == 1920 and media["height"] == 1079)
check("all three hashes are read",
      media and media["hashes"] == {
          "sha-256": "HXADAAwoYmV1E7hGFR2d5pbcWqWtSCYCVfHmCjCT9S0=",
          "sha-1": "0WRCrAkGZ2DIQyKQ7tQ0yAW+D8g=",
          "sha-512": "vBMqTL2B0QNsQKM8AelGVgXFbhaDkfYJI/0XAEw3eIQiUrbjU5T8h4ukIG9mwqDXJ4hg7AwRoJYaMj3ACfeshQ==",
      })
check("the source URL is read",
      media and media["url"].endswith("/IMG.jpg"))
check("the SIMS fallback body range is read",
      media and media["hide_body"] == (1, 110))
check("a message without OOB desc has an empty description",
      media and media["description"] == "")

# 2. OOB-only message ---------------------------------------------------------
oob = _Msg(ET.fromstring(
    '<message><x xmlns="jabber:x:oob">'
    '<url>https://host/pic.png</url></x></message>'))
check("an OOB-only message yields media",
      message_media(oob) == {
          "name": "", "size": 0, "media_type": "", "width": 0, "height": 0,
          "hashes": {}, "url": "https://host/pic.png",
          "description": "", "hide_body": None})

oob_desc = _Msg(ET.fromstring(
    '<message><x xmlns="jabber:x:oob">'
    '<url>https://host/pic.png</url>'
    '<desc>A caption</desc></x></message>'))
check("an OOB desc is read",
      message_media(oob_desc)["description"] == "A caption")

# 3. a bare XEP-0372 data reference -------------------------------------------
ref = _Msg(ET.fromstring(
    '<message><reference xmlns="urn:xmpp:reference:0" type="data" '
    'uri="https://host/clip.mp4"/></message>'))
check("a bare data reference yields media",
      message_media(ref) and message_media(ref)["url"] == "https://host/clip.mp4")

# 4. a plain message has no media ---------------------------------------------
check("a plain message has no media",
      message_media(_Msg(ET.fromstring("<message><body>hi</body></message>")))
      is None)

# 5. outgoing build round-trips through the parser ----------------------------
import slixmpp  # noqa: E402
from stanza_im.core.client import JabberClient, file_hashes_b64  # noqa: E402

_url = "https://upload.example/u/ab/cd/pic.jpg"
msg = slixmpp.Message()
msg["to"] = "room@conf.example"
msg["type"] = "groupchat"
msg["body"] = _url
JabberClient._attach_media_sharing(msg, {
    "name": "pic.jpg", "size": 2048, "media_type": "image/jpeg",
    "width": 800, "height": 600,
    "hashes": {"sha-256": "AAAA", "sha-1": "BBBB"}, "url": _url,
    "description": "A caption",
})
built = message_media(_Msg(msg.xml))
check("the built SIMS block round-trips", built is not None)
check("the built name/size/type round-trip",
      built and built["name"] == "pic.jpg" and built["size"] == 2048
      and built["media_type"] == "image/jpeg")
check("the built hashes round-trip",
      built and built["hashes"] == {"sha-256": "AAAA", "sha-1": "BBBB"})
check("the built dimensions round-trip",
      built and built["width"] == 800 and built["height"] == 600)
check("the built source URL round-trips", built and built["url"] == _url)
check("the built description round-trips",
      built and built["description"] == "A caption")
check("the built fallback range marks the body URL",
      built and built["hide_body"] == (0, len(_url)))
check("an OOB url is attached as a fallback",
      msg.xml.find("{jabber:x:oob}x") is not None)
check("the OOB desc is attached",
      msg.xml.find("{jabber:x:oob}x/{jabber:x:oob}desc").text
      == "A caption")

# 6. XEP-0300 hashes ----------------------------------------------------------
import tempfile as _tf  # noqa: E402
from stanza_im.include import media as _media_mod  # noqa: E402

_fd, _path = _tf.mkstemp()
os.write(_fd, b"hello")
os.close(_fd)
_hashes = file_hashes_b64(_path)
os.unlink(_path)
check("sha-256 and sha-1 are computed",
      _hashes.get("sha-256")
      == "LPJNul+wow4m6DsqxbninhsWHlwfp0JecwQzYpOLmCQ="
      and _hashes.get("sha-1") == "qvTGHdzF6KLavt4PO0gs2a6pQ00=")
check("a matching hash verifies",
      _media_mod.verify_hashes(b"hello", _hashes) == [])
check("a wrong hash is reported",
      _media_mod.verify_hashes(b"other", _hashes)
      == ["sha-256", "sha-1"])
check("no announced hash means nothing to verify",
      _media_mod.verify_hashes(b"hello", {}) == []
      and _media_mod.verify_hashes(b"hello", None) == [])
check("an unknown algorithm is skipped",
      _media_mod.verify_hashes(b"hello", {"not-a-real-algo": "x"}) == [])
_details = _media_mod.verify_hash_details(b"other", _hashes)
check("hash mismatch details include expected/actual base64 and hex",
      len(_details) == 2
      and all(item["algo"] in ("sha-1", "sha-256")
              and item["expected_b64"] and item["actual_b64"]
              and item["expected_hex"] and item["actual_hex"]
              and item["expected_b64"] != item["actual_b64"]
              for item in _details))

# Logging the full mismatch context for future server-side comparison.
from PyQt6 import QtWidgets as _QtWidgets  # noqa: E402
from stanza_im.ui.media_preview import MediaPreviewService as _MPS  # noqa: E402

_app = _QtWidgets.QApplication.instance() or _QtWidgets.QApplication(
    ["test"])
_log_dir = os.path.join(_SCRATCH, "media-log-test")
_service = _MPS(_media_mod.MediaCache(directory=_log_dir))


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


_media_handler = _Capture()
_media_logger = logging.getLogger("stanza_im.ui.media_preview")
_old_media_level = _media_logger.level
_media_logger.setLevel(logging.WARNING)
_media_logger.addHandler(_media_handler)
try:
    _url = "https://example.test/57398.jpg"
    _service.register_media({
        "url": _url, "name": "57398.jpg", "size": 139432,
        "media_type": "image/jpeg", "hashes": _hashes})
    _mismatch_events = []
    _service.hash_mismatch.connect(
        lambda url, algo: _mismatch_events.append((url, algo)))
    _verified = _service._verify(_url, b"other")
finally:
    _media_logger.removeHandler(_media_handler)
    _media_logger.setLevel(_old_media_level)
check("media preview rejects a hash mismatch",
      _verified is False
      and _mismatch_events == [(_url, "sha-256"), (_url, "sha-1")])
check("media mismatch log names file, URL and both digest forms",
      len(_media_handler.lines) == 2
      and all("media hash mismatch" in line
              and _url in line and "57398.jpg" in line
              and "bytes=5" in line and "declared_size=139432" in line
              and "expected_b64=" in line and "actual_b64=" in line
              and "expected_hex=" in line and "actual_hex=" in line
              for line in _media_handler.lines)
      and "algo=sha-256" in _media_handler.lines[0]
      and "algo=sha-1" in _media_handler.lines[1])

# The Jingle receive verifier logs the same details.
_jingle_handler = _Capture()
_jingle_logger = logging.getLogger("stanza_im.xmpp.jingle")
_old_jingle_level = _jingle_logger.level
_jingle_logger.setLevel(logging.WARNING)
_jingle_logger.addHandler(_jingle_handler)
_jingle_events = []
_fd, _jpath = _tf.mkstemp()
try:
    os.write(_fd, b"other")
    os.close(_fd)
    from stanza_im.xmpp import jingle as _jingle_mod  # noqa: E402
    _fake = SimpleNamespace(_emit=lambda *a: _jingle_events.append(a))
    _session = SimpleNamespace(
        peer_bare="alice@example.com", path=_jpath,
        meta=_jingle_mod.FileMeta(name="broken.bin", size=5,
                                  hashes=_hashes))
    _jingle_mod.JingleFileTransferManager._verify_received(_fake, _session)
finally:
    _jingle_logger.removeHandler(_jingle_handler)
    _jingle_logger.setLevel(_old_jingle_level)
    os.unlink(_jpath)
check("Jingle hash mismatch emits and logs full details",
      [item[0] for item in _jingle_events]
      == ["hash_mismatch", "hash_mismatch"]
      and len(_jingle_handler.lines) == 2
      and all("file hash mismatch" in line
              and "alice@example.com" in line and "broken.bin" in line
              and "bytes=5" in line and "declared_size=5" in line
              and "expected_b64=" in line and "actual_b64=" in line
              and "expected_hex=" in line and "actual_hex=" in line
              for line in _jingle_handler.lines))
check("the hash verification setting defaults to on",
      __import__("stanza_im.core.storage",
                 fromlist=["Config"]).Config().files.verify_hashes is True)

# 7. Jingle file description multi-hash (XEP-0300) ----------------------------
from stanza_im.xmpp import jingle as _jingle  # noqa: E402

_meta = _jingle.FileMeta(name="f.bin", size=3,
                         hashes={"sha-256": "AA", "sha-1": "BB"})
_el = _jingle.build_file_element(_meta)
_parsed = _jingle.parse_file_element(_el)
check("Jingle file hashes round-trip",
      _parsed.hashes == {"sha-256": "AA", "sha-1": "BB"})
check("the legacy single hash mirrors the first",
      _parsed.hash_algo in ("sha-256", "sha-1") and _parsed.hash_value)

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("All media-sharing tests passed.")
