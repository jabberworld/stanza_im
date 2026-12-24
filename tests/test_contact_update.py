"""Tests for partial roster updates via JabberClient.update_contact.

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_contact_update.py
"""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_SCRATCH = tempfile.mkdtemp(prefix="stanza_contact_update_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stanza_im.core.client import JabberClient  # noqa: E402

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


class _FakeXmpp:
    """Mimics ClientXMPP.update_roster's current-value fallback."""

    def __init__(self):
        self.roster = {
            "fluux@example.com": {
                "name": "Old", "groups": ["misc"], "subscription": "both",
            },
        }
        self.calls = []

    def update_roster(self, jid, **kwargs):
        self.calls.append((jid, dict(kwargs)))
        current = self.roster.setdefault(
            jid, {"name": "", "groups": [], "subscription": "none"})
        if "name" in kwargs:
            current["name"] = kwargs["name"]
        if "groups" in kwargs:
            current["groups"] = list(kwargs["groups"])


jid = "fluux@example.com"
xmpp = _FakeXmpp()
client = JabberClient.__new__(JabberClient)
client.xmpp = xmpp
roster_requests = []
client.request_roster = lambda: roster_requests.append(True)

# Rename only: the roster IQ must omit groups so slixmpp keeps the current
# groups instead of sending groups=[] (which removes every group on the server).
client.update_contact(jid, name="Fluux")
check("rename sends only the new nickname",
      xmpp.calls == [(jid, {"name": "Fluux"})])
check("rename preserves the contact's groups",
      xmpp.roster[jid]["groups"] == ["misc"]
      and xmpp.roster[jid]["name"] == "Fluux"
      and roster_requests == [True])

# Moving to another group must not send an empty name and clear the nickname.
xmpp.calls.clear()
roster_requests.clear()
client.update_contact(jid, groups=["Friends"])
check("a group-only update sends only groups",
      xmpp.calls == [(jid, {"groups": ["Friends"]})])
check("a group-only update preserves the nickname",
      xmpp.roster[jid]["name"] == "Fluux"
      and xmpp.roster[jid]["groups"] == ["Friends"]
      and roster_requests == [True])

# Explicit empty values still clear the corresponding roster fields.
xmpp.calls.clear()
roster_requests.clear()
client.update_contact(jid, name="", groups=[])
check("an explicit update forwards empty name and groups",
      xmpp.calls == [(jid, {"name": "", "groups": []})])
check("explicit empty values clear roster fields",
      xmpp.roster[jid]["name"] == ""
      and xmpp.roster[jid]["groups"] == []
      and roster_requests == [True])

# No fields means no roster-set and no roster request.
xmpp.calls.clear()
roster_requests.clear()
client.update_contact(jid)
check("an empty update is a no-op", xmpp.calls == [] and roster_requests == [])

# The rename and group-move UI paths use the partial update API correctly.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_MAIN_SRC = open(os.path.join(_ROOT, "stanza_im", "ui", "main_window.py"),
                 encoding="utf-8").read()


def _method(name):
    start = _MAIN_SRC.index(f"def {name}(")
    end = _MAIN_SRC.find("\n    def ", start + 1)
    return _MAIN_SRC[start:end if end > 0 else len(_MAIN_SRC)]


_rename = _method("_rename_contact")
check("the rename action updates only the contact name",
      "update_contact(jid, name=name)" in _rename
      and "groups=" not in _rename)
_groups = _method("_set_contact_groups")
check("the group-move action updates only the contact groups",
      "update_contact(jid, groups=groups)" in _groups
      and "name=" not in _groups)

print("FAILURES:", FAILURES if FAILURES else "none")
sys.exit(1 if FAILURES else 0)
