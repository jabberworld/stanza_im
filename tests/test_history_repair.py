"""Tests for the post-migration MAM repair hook (no display required).

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_history_repair.py
"""
import asyncio
import os
import sys
import tempfile
from types import SimpleNamespace

_SCRATCH = tempfile.mkdtemp(prefix="stanza_hist_repair_")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stanza_im.core import history  # noqa: E402
from stanza_im.ui.main_window import MainWindow  # noqa: E402

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


_SRC = open(os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "stanza_im", "ui", "main_window.py"), encoding="utf-8").read()


def method_source(src, name):
    start = src.index(f"def {name}(")
    end = src.find("\n    def ", start + 1)
    return src[start:end if end > 0 else len(src)]


check("history load queues the pending MAM repair",
      "history_repair_start_async(jid)" in method_source(
          _SRC, "_load_history_async")
      and "_queue_history_repair(jid, repair_start)" in method_source(
          _SRC, "_load_history_async"))

jid = "repair-hook@example.com"
conn = history._connection(jid)
conn.execute(
    "INSERT OR REPLACE INTO history_repair (id, start_ts, updated_at) "
    "VALUES (1, ?, 0)", ("2026-12-23T10:00:00.000000Z",))
conn.commit()
check("the repair marker is visible",
      history.history_repair_start(jid) == "2026-12-23T10:00:00.000000Z")

calls = []
reloads = []
tail = []


class FakeClient:
    async def fetch_history_mam_after_bounds(self, room, start_ts=None,
                                             limit=100, is_muc=None,
                                             max_pages=20):
        calls.append((room, start_ts, limit, is_muc, max_pages))
        return (2, "2026-12-23T12:00:00.000000Z", "sid-2", True)


chat = SimpleNamespace(
    schedule_tail_refresh=lambda delay=0, force=False: tail.append(
        (delay, force)))
window = SimpleNamespace(
    get_chat=lambda key: chat if key == jid else None,
    current_jid=lambda: jid)
probe = SimpleNamespace(
    _client=FakeClient(),
    _chat_window=window,
    _is_conference_jid=lambda key: False,
    _chat_area_available=lambda: False,
    _reload_chat_after_sync=lambda key: reloads.append(key),
)
running = {jid}
tried = {jid}
ok = asyncio.new_event_loop().run_until_complete(
    MainWindow._repair_history_from_mam(
        probe, jid, "2026-12-23T10:00:00.000000Z", running, tried))
check("a completed forward MAM walk clears the marker",
      ok is True and history.history_repair_start(jid) == "")
check("the repair asks for the full forward archive from the saved start",
      calls == [(jid, "2026-12-23T10:00:00.000000Z", 200, False, 200)])
check("an inactive chat gets a forced tail refresh instead of a reload",
      tail == [(0, True)] and reloads == []
      and not running and not tried)

# Incomplete walks keep the marker and allow a later attempt.
history._connection(jid).execute(
    "INSERT OR REPLACE INTO history_repair (id, start_ts, updated_at) "
    "VALUES (1, ?, 0)", ("2026-12-23T11:00:00.000000Z",))
history._connection(jid).commit()


class PartialClient:
    async def fetch_history_mam_after_bounds(self, *args, **kwargs):
        return (1, "", "", False)


probe._client = PartialClient()
probe._chat_area_available = lambda: True
running = {jid}
tried = {jid}
ok = asyncio.new_event_loop().run_until_complete(
    MainWindow._repair_history_from_mam(
        probe, jid, "2026-12-23T11:00:00.000000Z", running, tried))
check("an incomplete MAM walk leaves the repair pending for retry",
      ok is False
      and history.history_repair_start(jid) == "2026-12-23T11:00:00.000000Z"
      and not running and jid not in tried)

# An active chat reloads instead of a background tail refresh.
done = []
probe._client = FakeClient()
probe._chat_area_available = lambda: True
probe._reload_chat_after_sync = lambda key: done.append(key)
running = {jid}
tried = {jid}
ok = asyncio.new_event_loop().run_until_complete(
    MainWindow._repair_history_from_mam(
        probe, jid, "2026-12-23T11:00:00.000000Z", running, tried))
check("an active repaired chat reloads with its anchor",
      ok is True and done == [jid]
      and history.history_repair_start(jid) == "")

# A user reading older history must not be yanked back to the tail when the
# repair finishes; the forced tail refresh is deferred instead.
history._connection(jid).execute(
    "INSERT OR REPLACE INTO history_repair (id, start_ts, updated_at) "
    "VALUES (1, ?, 0)", ("2026-12-23T11:30:00.000000Z",))
history._connection(jid).commit()
done.clear()
deferred_tail = []
scrolled_chat = SimpleNamespace(
    _user_scrolled_up=True,
    schedule_tail_refresh=lambda delay=0, force=False:
        deferred_tail.append((delay, force)))
probe._chat_window.get_chat = lambda key: (
    scrolled_chat if key == jid else None)
running = {jid}
tried = {jid}
ok = asyncio.new_event_loop().run_until_complete(
    MainWindow._repair_history_from_mam(
        probe, jid, "2026-12-23T11:30:00.000000Z", running, tried))
check("an active scrolled-up chat defers the repair reload",
      ok is True and done == [] and deferred_tail == [(0, True)]
      and history.history_repair_start(jid) == "")

history.close_all()
print("FAILURES:", FAILURES if FAILURES else "none")
sys.exit(1 if FAILURES else 0)
