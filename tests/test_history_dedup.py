"""Dedup tests for the SQLite chat history (no Qt required).

Run with:
    python3 tests/test_history_dedup.py
"""
import os
import sys
import tempfile

_SCRATCH = tempfile.mkdtemp(prefix="stanza_hist_")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stanza_im.core import history

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


# 1. same archive_id is not duplicated ---------------------------------------
jid = "dedup-archive@example.com"
first = history.store_message(jid, "incoming", "hello",
                              timestamp="2026-01-01T10:00:00.000000Z",
                              sender="Bob", archive_id="arch-1")
second = history.store_message(jid, "incoming", "hello",
                               timestamp="2026-01-01T10:00:00.000000Z",
                               sender="Bob", archive_id="arch-1")
check("archive dup: first stored", first is True)
check("archive dup: second skipped", second is False)
check("archive dup: count==1", history.count_messages(jid) == 1)


# 1c. server stanza-id is stored and dedups live/MAM copies ------------------
jid_stanza = "dedup-stanza@example.com"
history.store_message(
    jid_stanza, "incoming", "server id", sender="Bob",
    timestamp="2026-01-01T10:00:00.000000Z",
    stanza_id="server-sid-1", origin_id="origin-1")
history.store_message(
    jid_stanza, "incoming", "server id", sender="Bob",
    timestamp="2026-01-01T10:00:00.000000Z",
    stanza_id="server-sid-1", archive_id="arch-1", origin_id="origin-1")
rows = history.load_history(jid_stanza, 10)
check("a live/MAM copy dedups by stanza-id",
      history.count_messages(jid_stanza) == 1
      and rows[0]["stanza_id"] == "server-sid-1")
check("stanza-id resolves to the stored timestamp",
      history.timestamp_for_ref(jid_stanza, "server-sid-1")
      == "2026-01-01T10:00:00.000000Z")

# 1b. a stale archive timestamp is repaired without touching the body -------
jid1b = "dedup-archive-repair@example.com"
history.store_message(jid1b, "incoming", "fixed", sender="Bob",
                      timestamp="2026-10-21T15:14:13.000000Z",
                      archive_id="arch-repair")
repaired = history.store_message(jid1b, "incoming", "fixed", sender="Bob",
                                 timestamp="2026-10-22T13:09:08.000000Z",
                                 archive_id="arch-repair")
rows = history.load_history(jid1b, 10)
check("archive repair updates the timestamp", repaired is True
      and len(rows) == 1
      and rows[0]["timestamp"] == "2026-10-22T13:09:08.000000Z")
rewritten = history.store_message(jid1b, "incoming", "changed", sender="Bob",
                                  timestamp="2026-10-22T13:09:08.000000Z",
                                  archive_id="arch-repair")
rows = history.load_history(jid1b, 10)
check("archive repair never rewrites the body",
      rewritten is False and rows[0]["body"] == "fixed")

# 2. id-less identical content is not duplicated -----------------------------
jid2 = "dedup-content@example.com"
history.store_message(jid2, "incoming", "same", sender="Ann",
                      timestamp="2026-01-01T10:00:00")
dup = history.store_message(jid2, "incoming", "same", sender="Ann",
                            timestamp="2026-01-01T10:00:00")
check("content dup skipped", dup is False and history.count_messages(jid2) == 1)

# 3. identical text with a different timestamp is stored ---------------------
history.store_message(jid2, "incoming", "same", sender="Ann",
                      timestamp="2026-01-01T10:00:05")
check("different timestamp kept", history.count_messages(jid2) == 2)

# 4. live (no ids) then MAM row (archive_id) -> no duplicate -----------------
jid3 = "dedup-live-mam@example.com"
history.store_message(jid3, "incoming", "msg", sender="Cid",
                      timestamp="2026-01-01T11:00:00.000000Z")
history.store_message(jid3, "incoming", "msg", sender="Cid",
                      timestamp="2026-01-01T11:00:00.000000Z",
                      archive_id="arch-9")
check("live+mam deduped", history.count_messages(jid3) == 1)

# 4b. a delayed replay adopts the older live copy (receive time) -----------
jid4 = "dedup-replay-legacy@example.com"
history.store_message(jid4, "incoming", "replayed", sender="Dan",
                      timestamp="2026-01-01T12:05:00.000000Z")
adopted = history.store_message(
    jid4, "incoming", "replayed", sender="Dan",
    timestamp="2026-01-01T11:00:00.000000Z",
    origin_id="orig-1", archived=True)
rows = history.load_history(jid4, 10)
check("an archived replay adopts the live copy", adopted is True
      and len(rows) == 1
      and rows[0]["timestamp"] == "2026-01-01T11:00:00.000000Z"
      and rows[0].get("origin_id") == "orig-1")

# 4c. a live row never adopts an id-less one --------------------------------
jid5 = "dedup-live-no-adopt@example.com"
history.store_message(jid5, "incoming", "live same", sender="Eve",
                      timestamp="2026-01-01T12:05:00.000000Z")
history.store_message(jid5, "incoming", "live same", sender="Eve",
                      timestamp="2026-01-01T12:05:10.000000Z",
                      origin_id="orig-2")
check("two live copies are kept", history.count_messages(jid5) == 2)

# 4c2. id-less live/archive copies within 0.2 s are merged -------------------
jid_near = "dedup-live-archive-near@example.com"
history.store_message(
    jid_near, "incoming", "same near", sender="Nia",
    timestamp="2026-01-01T12:05:00.180508Z")
history.store_message(
    jid_near, "incoming", "same near", sender="Nia",
    timestamp="2026-01-01T12:05:00.127000Z", archived=True)
rows_near = history.load_history(jid_near, 10)
check("id-less live/archive near copies are merged",
      len(rows_near) == 1
      and rows_near[0]["timestamp"] == "2026-01-01T12:05:00.127000Z")

jid_near_live = "dedup-live-live-near@example.com"
history.store_message(
    jid_near_live, "incoming", "same live", sender="Nia",
    timestamp="2026-01-01T12:05:00.180508Z")
history.store_message(
    jid_near_live, "incoming", "same live", sender="Nia",
    timestamp="2026-01-01T12:05:00.127000Z")
check("two id-less live near copies remain distinct",
      history.count_messages(jid_near_live) == 2)

jid_near_far = "dedup-live-archive-far@example.com"
history.store_message(
    jid_near_far, "incoming", "same far", sender="Nia",
    timestamp="2026-01-01T12:05:02.000000Z")
history.store_message(
    jid_near_far, "incoming", "same far", sender="Nia",
    timestamp="2026-01-01T12:05:00.127000Z", archived=True)
check("id-less copies beyond 0.2 s remain distinct",
      history.count_messages(jid_near_far) == 2)

# 4d. the same replay re-stored with a stable id is not duplicated ---------
jid6 = "dedup-replay-repeat@example.com"
history.store_message(jid6, "incoming", "again", sender="Fay",
                      timestamp="2026-01-01T13:00:00.000000Z",
                      origin_id="orig-3")
history.store_message(jid6, "incoming", "again", sender="Fay",
                      timestamp="2026-01-01T13:00:05.000000Z",
                      origin_id="orig-3")
rows = history.load_history(jid6, 10)
check("a stable-id replay dedups across the wrong timestamp",
      len(rows) == 1
      and rows[0]["timestamp"] == "2026-01-01T13:00:05.000000Z")

# 5. distinct archived rows with same text/time are kept --------------------
jid4 = "dedup-distinct-archive@example.com"
history.store_message(jid4, "incoming", "ping", sender="Dan",
                      timestamp="2026-01-01T12:00:00.000000Z",
                      archive_id="arch-a")
history.store_message(jid4, "incoming", "ping", sender="Dan",
                      timestamp="2026-01-01T12:00:00.000000Z",
                      archive_id="arch-b")
check("distinct archives kept", history.count_messages(jid4) == 2)

# 6. migration cleans a pre-existing duplicate DB ---------------------------
import sqlite3
jid5 = "dedup-migrate@example.com"
path = history._path(jid5)
os.makedirs(os.path.dirname(path), exist_ok=True)
raw = sqlite3.connect(path)
raw.execute(
    "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "direction TEXT NOT NULL, sender TEXT NOT NULL DEFAULT '', "
    "body TEXT NOT NULL DEFAULT '', timestamp TEXT NOT NULL, "
    "archive_id TEXT, origin_id TEXT, reply_to TEXT, reply_id TEXT, "
    "message_id TEXT, edited INTEGER NOT NULL DEFAULT 0)")
for _ in range(3):
    raw.execute(
        "INSERT INTO messages (direction, sender, body, timestamp, "
        "archive_id, origin_id) VALUES "
        "('incoming','Eve','dup','2026-01-01T13:00:00.000000Z','m1','m1')")
raw.commit()
raw.close()

entries = history.load_history(jid5)  # triggers _connection migration
check("migration collapsed dups", len(entries) == 1
      and history.count_messages(jid5) == 1)
conn = history._connection(jid5)
indexes = {row[1] for row in conn.execute("PRAGMA index_list(messages)")}
check("archive unique index created",
      "idx_messages_archive_unique" in indexes)
check("content unique index created",
      "idx_messages_content_unique" in indexes)
check("stanza-id unique index created",
      "idx_messages_stanza_unique" in indexes)
check("user_version bumped",
      conn.execute("PRAGMA user_version").fetchone()[0] == 5)

# 6b. live UUID + MAM server numbers are one message --------------------------
jid7 = "dedup-live-uuid-mam@example.com"
history.store_message(
    jid7, "incoming", "uuid live", sender="Gus",
    timestamp="2026-01-01T14:00:00.000000Z",
    origin_id="uuid-origin-1", message_id="uuid-origin-1")
history.store_message(
    jid7, "incoming", "uuid live", sender="Gus",
    timestamp="2026-01-01T14:00:00.000000Z",
    archive_id="server-1", stanza_id="server-1", origin_id="server-1")
rows7 = history.load_history(jid7, 10)
check("live UUID and MAM server numbers dedup",
      len(rows7) == 1
      and rows7[0]["archive_id"] == "server-1"
      and rows7[0]["origin_id"] == "uuid-origin-1"
      and rows7[0]["message_id"] == "uuid-origin-1")

# 6c. MAM first, live copy later ---------------------------------------------
jid8 = "dedup-mam-then-live@example.com"
history.store_message(
    jid8, "incoming", "uuid live", sender="Gus",
    timestamp="2026-01-01T15:00:00.000000Z",
    archive_id="server-2", stanza_id="server-2", origin_id="server-2")
history.store_message(
    jid8, "incoming", "uuid live", sender="Gus",
    timestamp="2026-01-01T15:00:00.000000Z",
    origin_id="uuid-origin-2", message_id="uuid-origin-2")
rows8 = history.load_history(jid8, 10)
check("a later live copy merges into the MAM row",
      len(rows8) == 1
      and rows8[0]["archive_id"] == "server-2"
      and rows8[0]["origin_id"] == "uuid-origin-2")

# 6d. the same numeric id in different columns -------------------------------
jid9 = "dedup-cross-column@example.com"
history.store_message(
    jid9, "incoming", "cross", sender="Gus",
    timestamp="2026-01-01T16:00:00.000000Z",
    origin_id="server-3", message_id="server-3")
history.store_message(
    jid9, "incoming", "cross", sender="Gus",
    timestamp="2026-01-01T16:00:00.000000Z",
    archive_id="server-3", origin_id="uuid-origin-3")
rows9 = history.load_history(jid9, 10)
check("ids are matched across all four columns",
      len(rows9) == 1 and rows9[0]["archive_id"] == "server-3")

# 6e. migration merges a pre-existing live/MAM duplicate ---------------------
jid10 = "dedup-migrate-live-mam@example.com"
path10 = history._path(jid10)
raw10 = sqlite3.connect(path10)
raw10.execute(
    "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "direction TEXT NOT NULL, sender TEXT NOT NULL DEFAULT '', "
    "body TEXT NOT NULL DEFAULT '', timestamp TEXT NOT NULL, "
    "archive_id TEXT, stanza_id TEXT, origin_id TEXT, reply_to TEXT, "
    "reply_id TEXT, message_id TEXT, edited INTEGER NOT NULL DEFAULT 0, "
    "retracted INTEGER NOT NULL DEFAULT 0, "
    "retract_marker INTEGER NOT NULL DEFAULT 0, retract_reason TEXT, "
    "retract_by TEXT, reactions TEXT, media TEXT, "
    "encrypted INTEGER NOT NULL DEFAULT 0, encryption TEXT, markup TEXT)")
raw10.execute(
    "INSERT INTO messages (direction,sender,body,timestamp,archive_id,"
    "stanza_id,origin_id,message_id) VALUES "
    "('incoming','Gus','migrate live','2026-01-01T17:00:00.000000Z',"
    "NULL,NULL,'uuid-migrate','uuid-migrate')")
raw10.execute(
    "INSERT INTO messages (direction,sender,body,timestamp,archive_id,"
    "stanza_id,origin_id,message_id) VALUES "
    "('incoming','Gus','migrate live','2026-01-01T17:00:00.000000Z',"
    "'server-migrate','server-migrate','server-migrate',NULL)")
raw10.execute("PRAGMA user_version = 2")
raw10.commit()
raw10.close()
rows10 = history.load_history(jid10, 10)
check("v3 migration merges the live/MAM copy",
      len(rows10) == 1
      and rows10[0]["archive_id"] == "server-migrate"
      and rows10[0]["origin_id"] == "uuid-migrate")

# 6f. migration merges id-less live/archive near copies ----------------------
jid11 = "dedup-migrate-idless-near@example.com"
path11 = history._path(jid11)
raw11 = sqlite3.connect(path11)
raw11.execute(
    "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "direction TEXT NOT NULL, sender TEXT NOT NULL DEFAULT '', "
    "body TEXT NOT NULL DEFAULT '', timestamp TEXT NOT NULL, "
    "archive_id TEXT, stanza_id TEXT, origin_id TEXT, reply_to TEXT, "
    "reply_id TEXT, message_id TEXT, edited INTEGER NOT NULL DEFAULT 0, "
    "retracted INTEGER NOT NULL DEFAULT 0, "
    "retract_marker INTEGER NOT NULL DEFAULT 0, retract_reason TEXT, "
    "retract_by TEXT, reactions TEXT, media TEXT, "
    "encrypted INTEGER NOT NULL DEFAULT 0, encryption TEXT, markup TEXT)")
for ts in ("2026-01-01T18:00:00.180508Z", "2026-01-01T18:00:00.127000Z"):
    raw11.execute(
        "INSERT INTO messages (direction,sender,body,timestamp) VALUES "
        "('incoming','Nia','migrate near',?)", (ts,))
raw11.execute("PRAGMA user_version = 3")
raw11.commit()
raw11.close()
rows11 = history.load_history(jid11, 10)
check("v4 migration merges id-less near copies",
      len(rows11) == 1
      and rows11[0]["timestamp"] == "2026-01-01T18:00:00.127000Z"
      and history.count_messages(jid11) == 1)

# 6g. a reused XMPP message_id never merges unrelated messages ---------------
jid_reuse = "dedup-reused-message-id@example.com"
history.store_message(
    jid_reuse, "incoming", "Admin: 4209 км", sender="NemIsida",
    timestamp="2026-11-23T21:15:43.428698Z",
    archive_id="1795468543428698", stanza_id="1795468543428698",
    origin_id="1795468543428698", message_id="request_47", archived=True)
new_reply = history.store_message(
    jid_reuse, "incoming", "Всего команд: 234", sender="NemIsida",
    timestamp="2026-12-23T20:38:27.826418Z",
    stanza_id="1798058307533834", origin_id="1798058307533834",
    message_id="request_47")
reuse_rows = history.load_history(jid_reuse, 10)
check("a reused message_id keeps both messages",
      new_reply is True and len(reuse_rows) == 2
      and {row["body"] for row in reuse_rows} == {
          "Admin: 4209 км", "Всего команд: 234"}
      and reuse_rows[0]["timestamp"] == "2026-11-23T21:15:43.428698Z"
      and reuse_rows[1]["timestamp"] == "2026-12-23T20:38:27.826418Z")

# 6h. a reused fallback origin_id with a different body stays distinct ---------
jid_origin_reuse = "dedup-reused-origin@example.com"
history.store_message(
    jid_origin_reuse, "incoming", "first fallback", sender="Bot",
    timestamp="2026-11-23T10:00:00.000000Z",
    origin_id="request_99", message_id="request_99")
history.store_message(
    jid_origin_reuse, "incoming", "second fallback", sender="Bot",
    timestamp="2026-12-23T10:00:00.000000Z",
    origin_id="request_99", message_id="request_99")
check("a reused fallback origin with another body is not merged",
      history.count_messages(jid_origin_reuse) == 2
      and len(history.load_history(jid_origin_reuse, 10)) == 2)

# 6i. the same fallback id with an identical body far apart is also distinct ---
jid_origin_same = "dedup-reused-origin-same@example.com"
history.store_message(
    jid_origin_same, "incoming", ".test", sender="Bot",
    timestamp="2026-11-23T10:00:00.000000Z",
    origin_id="request_98", message_id="request_98")
history.store_message(
    jid_origin_same, "incoming", ".test", sender="Bot",
    timestamp="2026-12-23T10:00:00.000000Z",
    origin_id="request_98", message_id="request_98")
check("a reused fallback id across days keeps both identical bodies",
      history.count_messages(jid_origin_same) == 2
      and len(history.load_history(jid_origin_same, 10)) == 2)

# 6j. v5 migration repairs a message_id-collision row and queues a MAM refill --
jid_repair = "dedup-migrate-collision@example.com"
path_repair = history._path(jid_repair)
raw_repair = sqlite3.connect(path_repair)
raw_repair.executescript(history._SCHEMA)
raw_repair.execute(
    "INSERT INTO messages (direction, sender, body, timestamp, archive_id, "
    "stanza_id, origin_id, message_id, markup, source) VALUES "
    "('incoming', 'NemIsida', 'Admin: 4209 км', "
    "'2026-12-23T20:38:27.826418Z', '1795468543428698', "
    "'1795468543428698', '1795610555158319', 'request_47', "
    "'{\"spans\":[{\"start\":76,\"end\":86}]}', 'archive')")
raw_repair.execute(
    "INSERT INTO messages (direction, sender, body, timestamp, archive_id, "
    "stanza_id, origin_id, message_id, source) VALUES "
    "('incoming', 'Ultranix', '.ping', '2026-10-14T06:31:35.533000Z', "
    "'1791963914249187', '1791963914249187', '1791963914249187', "
    "'1791963914249187', '')")
raw_repair.execute("PRAGMA user_version = 4")
raw_repair.commit()
raw_repair.close()
repair_rows = history.load_history(jid_repair, 10)
by_body = {row["body"]: row for row in repair_rows}
check("v5 migration restores the archived timestamp and origin fallback",
      by_body["Admin: 4209 км"]["timestamp"]
      == "2026-11-23T21:15:43.428698Z"
      and by_body["Admin: 4209 км"]["origin_id"]
      == "1795468543428698"
      and by_body["Admin: 4209 км"].get("markup") is None)
check("v5 migration leaves a legitimate non-collision row untouched",
      by_body[".ping"]["timestamp"] == "2026-10-14T06:31:35.533000Z")
repair_start = history.history_repair_start(jid_repair)
check("v5 migration queues a MAM refill from the wrong timestamp",
      repair_start == "2026-12-23T20:37:27.826418Z")
history.finish_history_repair(jid_repair, repair_start)
check("finishing the repair clears the marker",
      history.history_repair_start(jid_repair) == ""
      and history._connection(jid_repair).execute(
          "PRAGMA user_version").fetchone()[0] == 5)
history._connection(jid_repair).execute(
    "PRAGMA user_version = 5")
# The old collision row and the refetched replacement can now coexist.
history.store_message(
    jid_repair, "incoming", "Всего команд: 234", sender="NemIsida",
    timestamp="2026-12-23T20:38:27.826418Z",
    stanza_id="1798058307533834", origin_id="1798058307533834",
    message_id="request_47")
repair_rows = history.load_history(jid_repair, 10)
check("the refetched lost reply stores beside the repaired old row",
      len(repair_rows) == 3
      and {row["body"] for row in repair_rows} == {
          "Admin: 4209 км", "Всего команд: 234", ".ping"})

# 7. load_day returns no duplicates ------------------------------------------
day = history.load_day(jid5, "2026-01-01")
check("load_day deduped", len(day) == 1)

history.close_all()
print("FAILURES:", FAILURES if FAILURES else "none")
sys.exit(1 if FAILURES else 0)
