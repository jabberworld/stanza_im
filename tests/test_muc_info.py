"""Tests for the per-profile MUC name/features cache.

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_muc_info.py
"""
import os
import sys
import tempfile
import time

_SCRATCH = tempfile.mkdtemp(prefix="stanza_mucinfo_")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stanza_im.core import muc_info

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


now = time.time()
muc_info.save({
    "fresh@conf": {
        "name": "Fresh",
        "features": ["urn:xmpp:mam:2", "muc_nonanonymous"],
        "name_updated": now - 3600,
        "features_updated": now - 3600,
    },
    "stale-name@conf": {
        "name": "Old",
        "features": ["muc_membersonly"],
        "name_updated": now - 3 * 24 * 3600,
        "features_updated": now - 3600,
    },
    "stale-features@conf": {
        "name": "Name",
        "features": ["muc_moderated"],
        "name_updated": now - 3600,
        "features_updated": now - 2 * 24 * 3600,
    },
})

fresh = muc_info.get("fresh@conf")
check("the cache returns the stored name and features",
      fresh["name"] == "Fresh"
      and set(fresh["features"]) == {"urn:xmpp:mam:2", "muc_nonanonymous"})
check("a one-hour-old name is fresh", muc_info.name_fresh(fresh, now=now))
check("a one-hour-old feature set is fresh",
      muc_info.features_fresh(fresh, now=now))

# A fresh entry is published without touching the network (no event loop).
from stanza_im.core.client import JabberClient


class _DummyClient:
    def __init__(self):
        self._muc_room_features = {}
        self.emitted = []

    def emit(self, *args):
        self.emitted.append(args)


dummy = _DummyClient()
JabberClient.get_muc_info(dummy, "fresh@conf")
check("a fresh room info is published from the cache",
      dummy.emitted == [("muc_info_received", "fresh@conf", "Fresh",
                         ["urn:xmpp:mam:2", "muc_nonanonymous"])]
      and "urn:xmpp:mam:2" in dummy._muc_room_features["fresh@conf"])

stale_name = muc_info.get("stale-name@conf")
check("a three-day-old name is not fresh",
      not muc_info.name_fresh(stale_name, now=now))
check("stale name keeps fresh features",
      muc_info.features_fresh(stale_name, now=now))

stale_features = muc_info.get("stale-features@conf")
check("a two-day-old feature set is not fresh",
      not muc_info.features_fresh(stale_features, now=now))
check("stale features keep a fresh name",
      muc_info.name_fresh(stale_features, now=now))

muc_info.update("stale-name@conf", features=["urn:xmpp:mam:2"])
updated = muc_info.get("stale-name@conf")
check("updating features does not refresh the name age",
      updated["name"] == "Old"
      and not muc_info.name_fresh(updated, now=now)
      and updated["features_updated"] > stale_name["features_updated"])

muc_info.update("stale-features@conf", name="Renamed")
updated = muc_info.get("stale-features@conf")
check("updating a name keeps the feature age independent",
      updated["name"] == "Renamed"
      and muc_info.name_fresh(updated, now=now)
      and not muc_info.features_fresh(updated, now=now))

check("an unknown room returns an empty entry",
      muc_info.get("missing@conf") == {})

print()
if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
print("All MUC-info tests passed.")
