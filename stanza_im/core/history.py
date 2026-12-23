"""Per-JID chat history stored in SQLite databases.

One ``<safe_bare_jid>.sqlite3`` file per contact under
``$XDG_DATA_HOME/stanza-im/history/``.  Connections are pooled so only the
databases of recently used conversations stay open (WAL mode, safe for
querying by time range and future MAM backfills).

The old JSON-lines history (``.jsonl``) is migrated lazily on first open.

Threading model: a single module-level ``threading.RLock`` guards every pooled
connection, and connections are opened with ``check_same_thread=False`` so the
(usually sync) public API and the ``*_async`` wrappers (which run the same
functions in the default ThreadPoolExecutor via ``asyncio.to_thread``) share
the pool safely.  All blocking fsync'd I/O therefore happens off the event
loop while the synchronous API keeps working unchanged for UI-side callers.
"""
from __future__ import annotations

import asyncio
import datetime
import json
import logging
import os
import sqlite3
import threading
import time
from collections import OrderedDict

from stanza_im.include.constants import HISTORY_DIR
from stanza_im.include.utils import local_date

logger = logging.getLogger(__name__)


def set_profile(jid: str) -> None:
    """Point ``HISTORY_DIR`` at the active profile's data directory.

    Kept as a module global (rather than calling ``constants`` on every path
    lookup) so tests can still override ``history.HISTORY_DIR`` directly.
    """
    global HISTORY_DIR
    from stanza_im.include import constants
    constants.set_active_profile(jid)
    HISTORY_DIR = constants.history_dir()


_MAX_CONNECTIONS = 4
_CONN_TTL = 300.0

# Serialises all access to the connection pool and every pooled connection.
# RLock (not Lock): _connection() re-enters close()/_evict_expired().
_lock = threading.RLock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    direction TEXT NOT NULL,
    sender TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    timestamp TEXT NOT NULL,
    archive_id TEXT,
    origin_id TEXT,
    reply_to TEXT,
    reply_id TEXT,
    message_id TEXT,
    edited INTEGER NOT NULL DEFAULT 0,
    retracted INTEGER NOT NULL DEFAULT 0,
    retract_marker INTEGER NOT NULL DEFAULT 0,
    retract_reason TEXT,
    retract_by TEXT,
    media TEXT,
    markup TEXT,
    quick_response TEXT,
    encrypted INTEGER NOT NULL DEFAULT 0,
    encryption TEXT,
    stanza_id TEXT,
    source TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_messages_timestamp ON messages(timestamp);
CREATE TABLE IF NOT EXISTS mam_sync (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    low_archive_id TEXT NOT NULL DEFAULT '',
    low_ts TEXT NOT NULL DEFAULT '',
    high_archive_id TEXT NOT NULL DEFAULT '',
    high_ts TEXT NOT NULL DEFAULT '',
    complete_down INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS history_repair (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    start_ts TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL DEFAULT 0
);
"""

_REACTION_ID_SQL = ("(message_id = ? OR origin_id = ? "
                    "OR stanza_id = ? OR archive_id = ?)")
#: SQL predicate for a row that carries no stable id at all.
_NO_IDS_SQL = ("(archive_id IS NULL OR archive_id = '') "
               "AND (stanza_id IS NULL OR stanza_id = '') "
               "AND (origin_id IS NULL OR origin_id = '') "
               "AND (message_id IS NULL OR message_id = '')")

_ROW_FIELDS = ("id, archive_id, stanza_id, origin_id, message_id, timestamp, "
               "body, encrypted, reply_to, reply_id, media, markup, encryption, "
               "quick_response, source")

# jid -> (connection, last_use_monotonic)
_pool: OrderedDict[str, tuple[sqlite3.Connection, float]] = OrderedDict()


def _local_day_sql(value) -> str:
    """SQLite ``local_day`` function shared with the UI's local_date()."""
    try:
        return local_date(value) or ""
    except Exception:  # noqa: BLE001 - malformed legacy timestamp
        return ""


def _path(jid: str) -> str:
    safe = jid.lower().replace("/", "_") if isinstance(jid, str) else ""
    if not safe.strip():
        # An empty JID must never map to the nameless ``<HISTORY_DIR>/.sqlite3``
        # file; return a path that cannot collide with a real store.
        safe = "__invalid__"
    return os.path.join(HISTORY_DIR, f"{safe}.sqlite3")


def _evict_expired(now: float) -> None:
    with _lock:
        stale = [jid for jid, (_, t) in _pool.items() if now - t > _CONN_TTL]
        for jid in stale:
            close(jid)


def _merge_live_mam_duplicates(conn: sqlite3.Connection) -> int:
    """Collapse legacy live+MAM copies that have no shared id.

    A live MUC row can carry the sender's UUID while its MAM copy carries only
    server numbers.  Exact direction/sender/body/timestamp groups with one
    live-like row (no archive/stanza) and at least one archived row are safe to
    merge; groups of only archived rows (distinct archive ids) are left alone.
    Returns the number of removed rows.
    """
    rows = conn.execute(
        "SELECT " + _ROW_FIELDS + ", direction, sender "
        "FROM messages ORDER BY id").fetchall()
    groups: dict[tuple, list] = {}
    for row in rows:
        groups.setdefault((row[15], row[16], row[6], row[5]), []).append(row)
    removed = 0
    for group in groups.values():
        if len(group) < 2:
            continue
        live = [row for row in group
                if not (row[1] or "") and not (row[2] or "")]
        archived = [row for row in group
                    if (row[1] or "") or (row[2] or "")]
        if not live or len(archived) != 1:
            # Multiple archived ids are distinct messages, not copies.
            continue
        survivor = min(live, key=lambda row: row[0])
        for other in group:
            if other[0] == survivor[0]:
                continue
            conn.execute("DELETE FROM messages WHERE id = ?", (other[0],))
            removed += 1
            current = conn.execute(
                "SELECT " + _ROW_FIELDS + " FROM messages WHERE id = ?",
                (survivor[0],)).fetchone()
            if current is None:
                continue
            _merge_existing(
                conn, current,
                archive_id=str(other[1] or ""),
                stanza_id=str(other[2] or ""),
                origin_id=str(other[3] or ""),
                message_id=str(other[4] or ""),
                timestamp=str(other[5] or ""),
                body=str(other[6] or ""),
                reply_to=str(other[8] or ""),
                reply_id=str(other[9] or ""),
                media=str(other[10] or ""),
                markup=str(other[11] or ""),
                encrypted=bool(other[7]),
                encryption=str(other[12] or ""),
                quick_response=str(other[13] or ""),
                source=str(other[14] or ""))
    return removed


def _merge_idless_near_duplicates(conn: sqlite3.Connection) -> int:
    """Collapse conservative live/archive pairs without stable ids.

    Old MUC servers can omit every stable id.  A live row then has the local
    receive time (microseconds), while its join replay/MAM copy has the server
    stamp (often milliseconds).  Only a single live/archive candidate within
    0.2 s is merged; two rows of the same provenance or an ambiguous group are
    left untouched.
    """
    rows = conn.execute(
        "SELECT " + _ROW_FIELDS + ", direction, sender "
        "FROM messages ORDER BY id").fetchall()
    groups: dict[tuple, list] = {}
    for row in rows:
        if not _row_is_idless(row):
            continue
        groups.setdefault((str(row[15] or ""), str(row[16] or ""),
                           str(row[6] or "")), []).append(row)
    removed = 0
    for group in groups.values():
        if len(group) < 2:
            continue
        pairs = []
        for first in range(len(group)):
            for second in range(first + 1, len(group)):
                if _rows_can_merge_near(group[first], group[second]):
                    pairs.append((group[first], group[second]))
        if len(pairs) != 1:
            if len(pairs) > 1:
                logger.debug("HISTORY[dedup-skip] reason=ambiguous")
            continue
        first, second = pairs[0]
        first_source = str(first[14] or "")
        second_source = str(second[14] or "")
        if first_source == "archive" or second_source == "live":
            survivor, other = first, second
        elif second_source == "archive" or first_source == "live":
            survivor, other = second, first
        elif _is_millisecond_stamp(str(first[5] or "")) != _is_millisecond_stamp(
                str(second[5] or "")):
            # Legacy rows have no provenance: keep the server-shaped stamp.
            survivor, other = (
                (first, second)
                if _is_millisecond_stamp(str(first[5] or ""))
                else (second, first))
        else:
            survivor, other = first, second
        conn.execute("DELETE FROM messages WHERE id = ?", (other[0],))
        if not survivor[14] and other[14]:
            conn.execute("UPDATE messages SET source = ? WHERE id = ?",
                         (other[14], survivor[0]))
        removed += 1
        logger.debug(
            "HISTORY[dedup-provenance] removed=%s kept=%s source=%s/%s",
            other[0], survivor[0], first_source or "?",
            second_source or "?")
    return removed


def _repair_collided_server_rows(conn: sqlite3.Connection) -> int:
    """Repair rows overwritten by a reused XMPP message_id collision.

    A previous dedup implementation matched incoming live messages by
    ``message_id`` against old archived rows (bots reuse ``request_N`` ids),
    moving the new timestamp/markup onto the old body.  Numeric microsecond
    server ids reveal the original archived time; restore it, clear fields
    copied from the colliding message and queue a MAM refill from the earliest
    wrong timestamp so the lost messages themselves come back from the server.
    """
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS history_repair ("
            "id INTEGER PRIMARY KEY CHECK (id = 1), "
            "start_ts TEXT NOT NULL DEFAULT '', "
            "updated_at REAL NOT NULL DEFAULT 0)")
    except sqlite3.Error:
        pass
    rows = conn.execute(
        "SELECT id, timestamp, archive_id, stanza_id, origin_id, message_id, "
        "body FROM messages ORDER BY id").fetchall()
    wrong_stamps: list[datetime.datetime] = []
    repaired = 0
    for row_id, timestamp, archive_id, stanza_id, origin_id, message_id, \
            body in rows:
        archive = str(archive_id or "")
        stanza = str(stanza_id or "")
        server_id = archive or stanza
        server_dt = _server_id_time(server_id)
        if server_dt is None and archive and stanza:
            server_id = stanza
            server_dt = _server_id_time(server_id)
        if server_dt is None or not str(message_id or ""):
            continue
        old_origin = str(origin_id or "")
        if (not old_origin or old_origin in (archive, stanza)
                or _server_id_time(old_origin) is None):
            continue
        stored = _parse_timestamp(timestamp)
        if stored is None or abs((stored - server_dt).total_seconds()) <= 300:
            continue
        fixed_ts = _format_utc(server_dt)
        try:
            conn.execute(
                "UPDATE messages SET timestamp = ?, archive_id = ?, "
                "stanza_id = ?, origin_id = ?, markup = NULL, "
                "quick_response = NULL, reply_to = NULL, reply_id = NULL, "
                "media = NULL WHERE id = ?",
                (fixed_ts, server_id, server_id, server_id, row_id))
        except sqlite3.IntegrityError:
            # A unique archive/stanza id belongs to another row: keep the
            # original ids, still restore the timestamp/origin and clear
            # metadata copied by the collision.
            conn.execute(
                "UPDATE messages SET timestamp = ?, origin_id = ?, "
                "markup = NULL, quick_response = NULL, reply_to = NULL, "
                "reply_id = NULL, media = NULL WHERE id = ?",
                (fixed_ts, server_id, row_id))
        wrong_stamps.append(stored)
        repaired += 1
    if repaired and wrong_stamps:
        earliest = min(wrong_stamps) - datetime.timedelta(seconds=60)
        start_ts = _format_utc(earliest)
        try:
            existing = conn.execute(
                "SELECT start_ts FROM history_repair WHERE id = 1"
            ).fetchone()
            previous = _parse_timestamp(existing[0]) if existing else None
            if previous is not None and previous <= earliest:
                start_ts = _format_utc(previous)
            conn.execute(
                "INSERT INTO history_repair (id, start_ts, updated_at) "
                "VALUES (1, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                "start_ts = excluded.start_ts, updated_at = excluded.updated_at",
                (start_ts, time.time()))
        except sqlite3.Error:
            logger.debug("History repair marker write failed", exc_info=True)
        logger.info(
            "HISTORY[repair] corrected=%d rows queued MAM refill from=%s",
            repaired, start_ts)
    return repaired


def _migrate_dedup(conn: sqlite3.Connection) -> None:
    """One-time maintenance: drop duplicate rows and add unique indexes.

    Existing databases may hold rows that are identical except for the
    autoincrement ``id`` (e.g. the same MAM/archived message stored twice).
    Keep the oldest row of each group and create partial unique indexes so the
    duplicates cannot come back.  Tracked via ``PRAGMA user_version``.
    """
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    except (sqlite3.Error, TypeError):
        version = 0
    no_ids = _NO_IDS_SQL
    if version < 1:
        try:
            conn.execute(
                "DELETE FROM messages WHERE archive_id IS NOT NULL "
                "AND archive_id <> '' AND id NOT IN ("
                "SELECT MIN(id) FROM messages WHERE archive_id IS NOT NULL "
                "AND archive_id <> '' GROUP BY archive_id)")
            conn.execute(
                "DELETE FROM messages WHERE " + no_ids + " AND id NOT IN ("
                "SELECT MIN(id) FROM messages WHERE " + no_ids + " "
                "GROUP BY direction, sender, body, timestamp)")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_archive_unique "
                "ON messages(archive_id) WHERE archive_id IS NOT NULL "
                "AND archive_id <> ''")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_content_unique "
                "ON messages(direction, sender, body, timestamp) WHERE " + no_ids)
        except sqlite3.Error as exc:
            logger.warning("History dedup migration failed: %s", exc)
    if version < 2:
        try:
            conn.execute(
                "DELETE FROM messages WHERE stanza_id IS NOT NULL "
                "AND stanza_id <> '' AND id NOT IN ("
                "SELECT MIN(id) FROM messages WHERE stanza_id IS NOT NULL "
                "AND stanza_id <> '' GROUP BY stanza_id)")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_stanza_unique "
                "ON messages(stanza_id) WHERE stanza_id IS NOT NULL "
                "AND stanza_id <> ''")
        except sqlite3.Error as exc:
            logger.warning("History stanza-id migration failed: %s", exc)
    if version < 3:
        try:
            removed = _merge_live_mam_duplicates(conn)
            if removed:
                logger.info("HISTORY[dedup] merged %d legacy live/MAM rows",
                            removed)
        except sqlite3.Error as exc:
            logger.warning("History live/MAM dedup migration failed: %s", exc)
    if version < 4:
        try:
            removed = _merge_idless_near_duplicates(conn)
            if removed:
                logger.info("HISTORY[dedup] merged %d live/archive id-less rows",
                            removed)
        except sqlite3.Error as exc:
            logger.warning("History live/archive dedup migration failed: %s",
                           exc)
    if version < 5:
        try:
            _repair_collided_server_rows(conn)
        except sqlite3.Error as exc:
            logger.warning("History collision repair migration failed: %s",
                           exc)
    try:
        conn.execute("PRAGMA user_version = 5")
    except sqlite3.Error:
        pass


def history_repair_start(jid: str) -> str:
    """Start timestamp of a pending post-migration MAM refill, or ``""``."""
    if not jid:
        return ""
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute(
                "SELECT start_ts FROM history_repair WHERE id = 1").fetchone()
            return str(row[0] or "") if row else ""
    except sqlite3.Error:
        return ""


def finish_history_repair(jid: str, start_ts: str = "") -> None:
    """Clear the pending refill marker once the forward MAM walk finished."""
    if not jid:
        return
    try:
        with _lock:
            conn = _connection(jid)
            if start_ts:
                conn.execute(
                    "DELETE FROM history_repair WHERE id = 1 AND start_ts = ?",
                    (str(start_ts),))
            else:
                conn.execute("DELETE FROM history_repair WHERE id = 1")
            conn.commit()
    except sqlite3.Error:
        logger.debug("History repair marker clear failed", exc_info=True)


async def history_repair_start_async(jid: str) -> str:
    return await asyncio.to_thread(history_repair_start, jid)


async def finish_history_repair_async(jid: str, start_ts: str = "") -> None:
    await asyncio.to_thread(finish_history_repair, jid, start_ts)


def _connection(jid: str) -> sqlite3.Connection:
    if not isinstance(jid, str) or not jid.strip():
        # Never create the nameless ``.sqlite3`` store for an empty JID; the
        # caller has no conversation to attach the history to.  Raised as a
        # sqlite3 error so every existing handler degrades gracefully.
        raise sqlite3.OperationalError("history: empty JID")
    with _lock:
        now = time.monotonic()
        _evict_expired(now)
        entry = _pool.get(jid)
        if entry is not None:
            _pool.move_to_end(jid)
            _pool[jid] = (entry[0], now)
            return entry[0]

        os.makedirs(HISTORY_DIR, exist_ok=True)
        conn = sqlite3.connect(_path(jid), timeout=5,
                               check_same_thread=False)
        # Keep each contact database's page cache small: the pool is an LRU
        # for the few chats the UI is using, not a bulk-import cache.  A MAM
        # catch-up can touch dozens of stores in one pass and the default
        # 2 MiB per connection adds up quickly across separate contact DBs.
        try:
            conn.execute("PRAGMA cache_size=-512")
        except sqlite3.Error:
            pass
        # ``localtime`` would treat legacy naive timestamps (stored as local
        # wall-clock strings) as UTC.  Use the same Python conversion as the
        # UI instead, so aware and legacy rows agree on their local day.
        conn.create_function("local_day", 1, _local_day_sql)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(_SCHEMA)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
            if "archive_id" not in columns:
                conn.execute("ALTER TABLE messages ADD COLUMN archive_id TEXT")
            for col in ("origin_id", "reply_to", "reply_id"):
                if col not in columns:
                    conn.execute(f"ALTER TABLE messages ADD COLUMN {col} TEXT")
            for col in ("message_id",):
                if col not in columns:
                    conn.execute(f"ALTER TABLE messages ADD COLUMN {col} TEXT")
            if "edited" not in columns:
                conn.execute("ALTER TABLE messages ADD COLUMN edited "
                             "INTEGER NOT NULL DEFAULT 0")
            for col in ("retracted", "retract_marker"):
                if col not in columns:
                    conn.execute(f"ALTER TABLE messages ADD COLUMN {col} "
                                 "INTEGER NOT NULL DEFAULT 0")
            for col in ("retract_reason", "retract_by"):
                if col not in columns:
                    conn.execute(f"ALTER TABLE messages ADD COLUMN {col} TEXT")
            if "reactions" not in columns:
                conn.execute("ALTER TABLE messages ADD COLUMN reactions TEXT")
            if "media" not in columns:
                conn.execute("ALTER TABLE messages ADD COLUMN media TEXT")
            if "markup" not in columns:
                conn.execute("ALTER TABLE messages ADD COLUMN markup TEXT")
            if "quick_response" not in columns:
                conn.execute("ALTER TABLE messages ADD COLUMN quick_response TEXT")
            if "encrypted" not in columns:
                conn.execute("ALTER TABLE messages ADD COLUMN encrypted "
                             "INTEGER NOT NULL DEFAULT 0")
            if "encryption" not in columns:
                conn.execute("ALTER TABLE messages ADD COLUMN encryption TEXT")
            if "stanza_id" not in columns:
                conn.execute("ALTER TABLE messages ADD COLUMN stanza_id TEXT")
            if "source" not in columns:
                conn.execute("ALTER TABLE messages ADD COLUMN source TEXT "
                             "NOT NULL DEFAULT ''")
            _migrate_dedup(conn)
            conn.commit()
        except sqlite3.Error:
            conn.close()
            raise
        _pool[jid] = (conn, now)

        while len(_pool) > _MAX_CONNECTIONS:
            oldest = next(iter(_pool))
            if oldest == jid:
                break
            close(oldest)
        return conn


def _parse_media(raw) -> dict | None:
    """Decode the stored ``media`` JSON (a XEP-0385 media dict), or ``None``."""
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) and value else None


def _parse_markup(raw) -> dict | None:
    """Decode the stored ``markup`` JSON (a XEP-0394 dict), or ``None``."""
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) and value else None


def _parse_quick_response(raw) -> dict | None:
    """Decode the stored ``quick_response`` JSON (XEP-0439), or ``None``."""
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    responses = [item for item in (value.get("responses") or [])
                 if isinstance(item, dict) and item.get("value")]
    actions = [item for item in (value.get("actions") or [])
               if isinstance(item, dict) and item.get("id")]
    if not responses and not actions:
        return None
    return {"responses": responses, "actions": actions}


def _row_to_entry(row) -> dict:
    _id, direction, sender, body, timestamp, archive_id, origin_id, \
        reply_to, reply_id, message_id, edited, retracted, retract_marker, \
        retract_reason, retract_by, reactions, media, markup, encrypted, \
        encryption, stanza_id, quick_response, source = row
    return {
        "id": _id,
        "direction": direction,
        "sender": sender,
        "body": body,
        "timestamp": timestamp,
        "archive_id": archive_id or "",
        "origin_id": origin_id or "",
        "reply_to": reply_to or "",
        "reply_id": reply_id or "",
        "message_id": message_id or "",
        "edited": bool(edited),
        "retracted": bool(retracted),
        "retract_marker": bool(retract_marker),
        "retract_reason": retract_reason or "",
        "retract_by": retract_by or "",
        "reactions": _parse_reactions(reactions),
        "media": _parse_media(media),
        "markup": _parse_markup(markup),
        "encrypted": bool(encrypted),
        "encryption": encryption or "",
        "stanza_id": stanza_id or "",
        "quick_response": _parse_quick_response(quick_response),
        "source": source or "",
    }


def _uuid_like(value: str) -> bool:
    text = str(value or "").replace("-", "").lower()
    return (len(text) == 32
            and all(char in "0123456789abcdef" for char in text))


def _entry_key(entry: dict) -> tuple:
    """Stable identity for a stored entry (never XMPP message_id alone)."""
    if entry.get("stanza_id"):
        return ("stanza", entry["stanza_id"])
    if entry.get("archive_id"):
        return ("archive", entry["archive_id"])
    origin = str(entry.get("origin_id") or "")
    message = str(entry.get("message_id") or "")
    if origin and (origin != message or _uuid_like(origin)):
        return ("origin", origin)
    return ("content", entry.get("direction", ""), entry.get("sender", ""),
            entry.get("body", ""), entry.get("timestamp", ""),
            origin, message)


def _timestamp_seconds(value: str) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.timestamp()


def _is_millisecond_stamp(value: str) -> bool:
    """True for a server stamp stored as ``.123`` or ``.123000``."""
    text = str(value or "").strip()
    dot = text.find(".")
    if dot < 0:
        return False
    end = len(text)
    for sep in ("Z", "+", "-"):
        pos = text.find(sep, dot + 1)
        if pos >= 0:
            end = min(end, pos)
    fraction = text[dot + 1:end]
    return (len(fraction) == 3
            or (len(fraction) > 3 and fraction.endswith("000")))


def _row_is_idless(row) -> bool:
    return not any(str(row[index] or "") for index in (1, 2, 3, 4))


def _sources_can_merge(left: str, right: str, left_ts: str = "",
                       right_ts: str = "") -> bool:
    left = str(left or "")
    right = str(right or "")
    if left and right:
        return {left, right} == {"live", "archive"}
    # Legacy rows have no provenance.  Only the common server-stamp shape
    # (millisecond precision) paired with a local microsecond receive time is
    # safe enough to collapse; two equally precise rows stay distinct.
    return (_is_millisecond_stamp(left_ts)
            != _is_millisecond_stamp(right_ts))


def _rows_can_merge_near(left, right, window: float = 0.2) -> bool:
    if not _row_is_idless(left) or not _row_is_idless(right):
        return False
    if str(left[15] or "") != str(right[15] or ""):
        return False
    if str(left[16] or "") != str(right[16] or ""):
        return False
    if str(left[6] or "") != str(right[6] or ""):
        return False
    if not _sources_can_merge(str(left[14] or ""), str(right[14] or ""),
                              str(left[5] or ""), str(right[5] or "")):
        return False
    first = _timestamp_seconds(str(left[5] or ""))
    second = _timestamp_seconds(str(right[5] or ""))
    return (first is not None and second is not None
            and abs(first - second) <= window)


def _find_near_idless(conn: sqlite3.Connection, direction: str, sender: str,
                      body: str, timestamp: str, source: str,
                      window: float = 0.2):
    rows = conn.execute(
        "SELECT " + _ROW_FIELDS + ", direction, sender FROM messages WHERE "
        + _NO_IDS_SQL + " AND direction = ? AND sender = ? AND body = ? "
        "ORDER BY id", (direction, sender, body)).fetchall()
    incoming_ts = _timestamp_seconds(timestamp)
    if incoming_ts is None:
        return None
    candidates = []
    for row in rows:
        if not _sources_can_merge(str(row[14] or ""), source,
                                  str(row[5] or ""), timestamp):
            continue
        other_ts = _timestamp_seconds(str(row[5] or ""))
        if other_ts is not None and abs(other_ts - incoming_ts) <= window:
            candidates.append(row)
    return tuple(candidates[0][:15]) if len(candidates) == 1 else None


def _log_page(label: str, jid: str, raw: list[dict],
              entries: list[dict]) -> None:
    """Log page boundaries and dropped identities for the -l diagnostic run."""
    if not logger.isEnabledFor(logging.DEBUG):
        return
    first = str(entries[0].get("timestamp", "")) if entries else ""
    last = str(entries[-1].get("timestamp", "")) if entries else ""
    logger.debug("HIST[%s] jid=%s raw=%d rows=%d first=%s last=%s dropped=%d",
                 label, jid, len(raw), len(entries), first, last,
                 max(0, len(raw) - len(entries)))


def _entry_is_idless(entry: dict) -> bool:
    return not any(str(entry.get(key) or "") for key in
                   ("archive_id", "stanza_id", "origin_id", "message_id"))


def _entries_can_merge_near(left: dict, right: dict,
                            window: float = 0.2) -> bool:
    if not _entry_is_idless(left) or not _entry_is_idless(right):
        return False
    if str(left.get("direction") or "") != str(right.get("direction") or ""):
        return False
    if str(left.get("sender") or "") != str(right.get("sender") or ""):
        return False
    if str(left.get("body") or "") != str(right.get("body") or ""):
        return False
    left_ts = str(left.get("timestamp") or "")
    right_ts = str(right.get("timestamp") or "")
    if not _sources_can_merge(str(left.get("source") or ""),
                              str(right.get("source") or ""),
                              left_ts, right_ts):
        return False
    first = _timestamp_seconds(left_ts)
    second = _timestamp_seconds(right_ts)
    return (first is not None and second is not None
            and abs(first - second) <= window)


def _dedup(entries: list[dict]) -> list[dict]:
    """Drop entries that share the same identity (defensive read-side guard).

    Id-less live/archive pairs are also collapsed when their content matches
    and the timestamps are within 0.2 s.  The provenance check keeps two live
    or two archive messages with identical text distinct.
    """
    seen: set = set()
    near: dict[tuple, list[dict]] = {}
    out: list[dict] = []
    for entry in entries:
        key = _entry_key(entry)
        if key in seen:
            continue
        if _entry_is_idless(entry):
            content_key = (str(entry.get("direction") or ""),
                           str(entry.get("sender") or ""),
                           str(entry.get("body") or ""))
            group = near.setdefault(content_key, [])
            if any(_entries_can_merge_near(previous, entry)
                   for previous in group):
                continue
            group.append(entry)
        seen.add(key)
        out.append(entry)
    return out


def _is_omemo_fallback_body(body: str) -> bool:
    """True for the placeholder text of an undecrypted OMEMO message."""
    text = str(body or "").lower()
    return ("omemo encrypted" in text
            or "does not seem to support" in text)


def _server_id_time(value: str) -> datetime.datetime | None:
    """Decode a numeric microsecond server-id timestamp when plausible.

    Some archives (the one seeing this corruption) use 16-digit epoch
    microseconds as XEP-0359 stanza/archive ids.  Only used for diagnostics
    and the one-time v5 repair of rows damaged by ``message_id`` collisions;
    ordinary rendering treats ids as opaque strings.
    """
    text = str(value or "").strip()
    if not text.isdigit() or not (15 <= len(text) <= 16):
        return None
    micros = int(text)
    seconds = micros / 1_000_000.0
    if not (946_684_800 <= seconds <= 4_102_444_800):
        return None
    try:
        return datetime.datetime.fromtimestamp(
            seconds, datetime.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _parse_timestamp(value: str) -> datetime.datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def _timestamp_delta(first: str, second: str) -> float | None:
    left = _parse_timestamp(first)
    right = _parse_timestamp(second)
    if left is None or right is None:
        return None
    return abs((left - right).total_seconds())


def _format_utc(value: datetime.datetime) -> str:
    return value.astimezone(datetime.timezone.utc).replace(
        tzinfo=None).isoformat(timespec="microseconds") + "Z"


_CONTENT_NEAR_WINDOW_S = 5.0
_ORIGIN_REUSE_WINDOW_S = 300.0


def _body_compatible(old_body: str, new_body: str, encrypted: bool) -> bool:
    """Whether *new_body* may describe the same row as *old_body*."""
    old = str(old_body or "")
    incoming = str(new_body or "")
    if old == incoming:
        return True
    # An encrypted fallback body can be upgraded in place by the decrypted
    # plaintext; every other body difference means a different message.
    return (bool(encrypted) and _is_omemo_fallback_body(old)
            and not _is_omemo_fallback_body(incoming))


def _row_body_compatible(row, body: str, encrypted: bool) -> bool:
    return _body_compatible(str(row[6] or ""), body, encrypted)


def _ids_match(row, values) -> bool:
    stored = (str(row[1] or ""), str(row[2] or ""), str(row[3] or ""))
    return any(value and value in stored for value in values)


def _merge_existing(conn: sqlite3.Connection, row, *,
                    archive_id: str, stanza_id: str, origin_id: str,
                    message_id: str, timestamp: str, body: str,
                    reply_to: str, reply_id: str, media: str, markup: str,
                    encrypted: bool, encryption: str,
                    quick_response: str = "", source: str = "",
                    timestamp_override: bool = False) -> bool:
    """Merge missing ids/metadata into an existing matching row.

    Never merges unrelated content: a different body (apart from the OMEMO
    fallback upgrade) rejects the merge instead of moving another message's
    timestamp/markup onto this row.  ``timestamp_override`` is supplied only
    by the caller after validating identity/content compatibility.
    """
    (row_id, old_archive, old_stanza, old_origin, old_message, old_ts,
     old_body, old_encrypted, old_reply_to, old_reply_id, old_media,
     old_markup, old_encryption, old_quick_response, old_source) = row
    incoming_body = str(body or "")
    old_body = str(old_body or "")
    body_ok = old_body == incoming_body
    omemo_upgrade = (bool(encrypted) and _is_omemo_fallback_body(old_body)
                     and not _is_omemo_fallback_body(incoming_body))
    if not body_ok and not omemo_upgrade:
        logger.debug(
            "HISTORY[dedup-conflict] row=%s old_body=%r new_body=%r",
            row_id, old_body[:80], incoming_body[:80])
        return False
    updates: dict[str, object] = {}
    old_archive = str(old_archive or "")
    old_stanza = str(old_stanza or "")
    old_origin = str(old_origin or "")
    old_message = str(old_message or "")

    if archive_id and not old_archive:
        updates["archive_id"] = archive_id
    if stanza_id and not old_stanza:
        updates["stanza_id"] = stanza_id
    if origin_id:
        # A live row carries the sender's UUID; a MAM row may only know the
        # server number.  Prefer the live UUID, but fill a missing/plain
        # server-number origin as well.
        if (not old_origin
                or (old_origin in (old_archive, old_stanza)
                    and origin_id != old_origin)):
            updates["origin_id"] = origin_id
    if message_id and not old_message:
        updates["message_id"] = message_id
    if source and (not old_source or source == "archive"):
        updates["source"] = source
    if (timestamp and timestamp != (old_ts or "")
            and timestamp_override):
        updates["timestamp"] = timestamp
    if reply_to and not (old_reply_to or ""):
        updates["reply_to"] = reply_to
    if reply_id and not (old_reply_id or ""):
        updates["reply_id"] = reply_id
    if media and not (old_media or ""):
        updates["media"] = media
    if markup and not (old_markup or ""):
        updates["markup"] = markup
    if quick_response and not (old_quick_response or ""):
        updates["quick_response"] = quick_response
    if encrypted and not old_encrypted:
        updates["encrypted"] = 1
        if encryption and not (old_encryption or ""):
            updates["encryption"] = encryption
    if omemo_upgrade:
        updates["body"] = incoming_body
        updates["encrypted"] = 1
        if media:
            updates["media"] = media
        if markup:
            updates["markup"] = markup
        if encryption:
            updates["encryption"] = encryption
    if not updates:
        return False
    assignments = ", ".join(f"{name} = ?" for name in updates)
    conn.execute(f"UPDATE messages SET {assignments} WHERE id = ?",
                 [*updates.values(), row_id])
    logger.debug("HISTORY[dedup] merged row id=%s updates=%s",
                 row_id, ",".join(updates))
    return True


def _content_near_row(conn: sqlite3.Connection, direction: str, sender: str,
                      body: str, timestamp: str, archive_like: bool,
                      window: float):
    """Find the unique live/archive copy of one message by content + time."""
    rows = conn.execute(
        "SELECT " + _ROW_FIELDS + " FROM messages WHERE "
        "direction = ? AND sender = ? AND body = ? ORDER BY id",
        (direction, sender, body)).fetchall()
    candidates = []
    for row in rows:
        has_server_id = bool(str(row[1] or "") or str(row[2] or ""))
        # An archive-like copy may adopt a live row with no server ids; a
        # live copy may merge into an already archived row.
        if archive_like and has_server_id:
            continue
        if not archive_like and not has_server_id:
            continue
        delta = _timestamp_delta(timestamp, str(row[5] or ""))
        if delta is None or delta > window:
            continue
        candidates.append(row)
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        logger.debug("HISTORY[dedup-ambiguous] near candidates=%d",
                     len(candidates))
    return None


def _insert(conn: sqlite3.Connection, direction: str, body: str, ts: str,
            sender: str, archive_id: str, stanza_id: str, origin_id: str,
            reply_to: str, reply_id: str, message_id: str, edited: bool,
            retracted: bool, retract_marker: bool,
            skip_existing: bool,
            retract_reason: str = "", retract_by: str = "",
            media: str = "", markup: str = "", encrypted: bool = False,
            encryption: str = "", archived: bool = False,
            quick_response: str = "", source: str = "") -> bool:
    """Insert one row; returns True when a row was actually written.

    Stable identities are server archive/stanza ids and validated origin ids;
    XMPP ``message_id`` is a per-stream stanza id (bots reuse ``request_N``)
    and is never an identity.  Content is checked before any metadata merge.
    """
    effective_source = str(source or ("archive" if archived else "live"))
    archive_like = bool(archived or archive_id)
    if skip_existing:
        server_ids = [value for value in
                      (str(archive_id or ""), str(stanza_id or "")) if value]
        origin = str(origin_id or "")
        message = str(message_id or "")
        match_ids = list(dict.fromkeys(
            server_ids + ([origin] if origin else [])))
        strong: list[tuple] = []
        weak: list[tuple] = []
        conflict = False
        if match_ids:
            clauses = []
            params: list[str] = []
            for value in match_ids:
                clauses.append(
                    "(archive_id = ? OR stanza_id = ? OR origin_id = ?)")
                params.extend((value, value, value))
            rows = conn.execute(
                "SELECT " + _ROW_FIELDS + " FROM messages WHERE ("
                + " OR ".join(clauses) + ") ORDER BY id", params).fetchall()
            for row in rows:
                is_strong = any(value in (
                    str(row[1] or ""), str(row[2] or ""),
                    str(row[3] or "")) for value in server_ids)
                is_origin = origin and origin in (
                    str(row[1] or ""), str(row[2] or ""),
                    str(row[3] or ""))
                if is_strong:
                    if _row_body_compatible(row, body, encrypted):
                        strong.append(row)
                    else:
                        conflict = True
                    continue
                if is_origin:
                    if not _row_body_compatible(row, body, encrypted):
                        continue
                    delta = _timestamp_delta(ts, str(row[5] or ""))
                    if origin == message:
                        # A fallback origin is the mutable stanza id; only
                        # near-in-time copies of the same message may merge.
                        if delta is None or delta > _ORIGIN_REUSE_WINDOW_S:
                            continue
                    weak.append(row)
        if strong:
            unique = {int(row[0]): row for row in strong}
            if len(unique) == 1:
                row = next(iter(unique.values()))
                return _merge_existing(
                    conn, row, archive_id=archive_id, stanza_id=stanza_id,
                    origin_id=origin_id, message_id=message_id,
                    timestamp=ts, body=body, reply_to=reply_to,
                    reply_id=reply_id, media=media, markup=markup,
                    encrypted=encrypted, encryption=encryption,
                    quick_response=quick_response,
                    source=effective_source, timestamp_override=True)
            logger.debug("HISTORY[dedup-ambiguous] strong rows=%d",
                         len(unique))
            return False
        if conflict:
            logger.debug("HISTORY[dedup-conflict] server id body mismatch "
                         "ids=%r body=%r", server_ids, str(body or "")[:80])
            return False
        if weak:
            unique = {int(row[0]): row for row in weak}
            if len(unique) == 1:
                row = next(iter(unique.values()))
                return _merge_existing(
                    conn, row, archive_id=archive_id, stanza_id=stanza_id,
                    origin_id=origin_id, message_id=message_id,
                    timestamp=ts, body=body, reply_to=reply_to,
                    reply_id=reply_id, media=media, markup=markup,
                    encrypted=encrypted, encryption=encryption,
                    quick_response=quick_response,
                    source=effective_source, timestamp_override=True)
            logger.debug("HISTORY[dedup-ambiguous] origin rows=%d",
                         len(unique))
            return False

        if not match_ids:
            near = _find_near_idless(
                conn, direction, sender, body, ts, effective_source)
            if near is not None:
                return _merge_existing(
                    conn, near, archive_id=archive_id, stanza_id=stanza_id,
                    origin_id=origin_id, message_id=message_id,
                    timestamp=ts, body=body, reply_to=reply_to,
                    reply_id=reply_id, media=media, markup=markup,
                    encrypted=encrypted, encryption=encryption,
                    quick_response=quick_response,
                    source=effective_source,
                    timestamp_override=effective_source == "archive")

        # Legacy join replay (no server ids in the replay) adopting an older
        # live copy with no ids at all: body/sender/direction must match.
        if (archive_like and (archive_id or stanza_id
                              or origin_id or message_id)):
            legacy_rows = conn.execute(
                "SELECT " + _ROW_FIELDS + " FROM messages WHERE "
                + _NO_IDS_SQL + " AND direction = ? AND sender = ? "
                "AND body = ? ORDER BY id", (direction, sender, body)
            ).fetchall()
            exact = [row for row in legacy_rows
                     if str(row[5] or "") == str(ts or "")]
            candidates = exact if exact else legacy_rows
            if len(candidates) == 1:
                return _merge_existing(
                    conn, candidates[0], archive_id=archive_id,
                    stanza_id=stanza_id, origin_id=origin_id,
                    message_id=message_id, timestamp=ts, body=body,
                    reply_to=reply_to, reply_id=reply_id, media=media,
                    markup=markup, encrypted=encrypted,
                    encryption=encryption, quick_response=quick_response,
                    source=effective_source, timestamp_override=True)
            if len(candidates) > 1:
                logger.debug("HISTORY[dedup-ambiguous] legacy rows=%d",
                             len(candidates))

        incoming_idless = not (archive_id or stanza_id or origin_id
                               or message_id)
        window = (0.2 if incoming_idless else _CONTENT_NEAR_WINDOW_S)
        near = _content_near_row(
            conn, direction, sender, body, ts, archive_like, window)
        if near is not None:
            return _merge_existing(
                conn, near, archive_id=archive_id, stanza_id=stanza_id,
                origin_id=origin_id, message_id=message_id, timestamp=ts,
                body=body, reply_to=reply_to, reply_id=reply_id, media=media,
                markup=markup, encrypted=encrypted, encryption=encryption,
                quick_response=quick_response, source=effective_source,
                timestamp_override=archive_like)
    try:
        conn.execute(
            "INSERT INTO messages "
            "(direction, sender, body, timestamp, archive_id, stanza_id, "
            "origin_id, reply_to, reply_id, message_id, edited, "
            "retracted, retract_marker, retract_reason, retract_by, media, "
            "markup, quick_response, encrypted, encryption, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (direction, sender, body, ts, archive_id or None,
             stanza_id or None, origin_id or None, reply_to or None,
             reply_id or None, message_id or None, 1 if edited else 0,
             1 if retracted else 0, 1 if retract_marker else 0,
             retract_reason or None, retract_by or None, media or None,
             markup or None, quick_response or None,
             1 if encrypted else 0, encryption or None, effective_source),
        )
    except sqlite3.IntegrityError as exc:
        logger.debug("HISTORY[dedup-unique] rejected duplicate %s: %s",
                     str(body or "")[:80], exc)
        return False
    return True


def store_message(jid: str, direction: str, body: str,
                  timestamp: str | None = None, sender: str = "",
                  skip_existing: bool = True, archive_id: str = "",
                  stanza_id: str = "", origin_id: str = "", reply_to: str = "",
                  reply_id: str = "", message_id: str = "",
                  edited: bool = False, retracted: bool = False,
                  retract_marker: bool = False,
                  retract_reason: str = "", retract_by: str = "",
                  media: dict | None = None, markup: dict | None = None,
                  quick_response: dict | None = None,
                  encrypted: bool = False, encryption: str = "",
                  archived: bool = False) -> bool:
    """Append a message to *jid*'s history.

    By default (``skip_existing``) an already stored message is not duplicated.
    A row counts as the same when it shares any non-empty stable id
    (``archive_id``/``origin_id``/``message_id``) or, for rows that carry no
    ids at all, when direction/sender/body/timestamp match.  The content match
    only ever compares against id-less rows, so two distinct archived messages
    are never collapsed into one.  Pass ``skip_existing=False`` for an
    unconditional insert.
    """
    try:
        with _lock:
            conn = _connection(jid)
            ts = timestamp or time.strftime("%Y-%m-%dT%H:%M:%S")
            inserted = _insert(conn, direction, body, ts, sender, archive_id,
                               stanza_id, origin_id, reply_to, reply_id,
                               message_id, edited, retracted, retract_marker,
                               skip_existing, retract_reason, retract_by,
                               json.dumps(media, ensure_ascii=False)
                               if media else "",
                               json.dumps(markup, ensure_ascii=False)
                               if markup else "",
                               encrypted, encryption, archived,
                               json.dumps(quick_response, ensure_ascii=False)
                               if quick_response else "")
            conn.commit()
            return inserted
    except sqlite3.Error as exc:
        logger.warning("Could not save history for %s: %s", jid, exc)
        return False


def store_many(jid: str, rows: list[dict], skip_existing: bool = True) -> int:
    """Batch-append rows to *jid*'s history in a single transaction.

    Each row is a dict carrying the same optional fields as
    :func:`store_message` (``direction``, ``body``, ``sender``, ``timestamp``,
    ``archive_id``, ``origin_id``, ``reply_to``, ``reply_id``,
    ``message_id``, ``edited``).  Per-row identity dedup behaves exactly like
    ``store_message`` with ``skip_existing=True``.  Returns the number of
    rows inserted.
    """
    if not rows:
        return 0
    inserted = 0
    try:
        with _lock:
            conn = _connection(jid)
            for entry in rows:
                direction = entry.get("direction", "incoming")
                body = entry.get("body", "")
                ts = entry.get("timestamp") \
                    or time.strftime("%Y-%m-%dT%H:%M:%S")
                if _insert(conn, direction, body, ts,
                           entry.get("sender", ""),
                           entry.get("archive_id", ""),
                           entry.get("stanza_id", ""),
                           entry.get("origin_id", ""),
                           entry.get("reply_to", ""),
                           entry.get("reply_id", ""),
                           entry.get("message_id", ""),
                           bool(entry.get("edited", False)),
                           bool(entry.get("retracted", False)),
                           bool(entry.get("retract_marker", False)),
                           skip_existing,
                           entry.get("retract_reason", ""),
                           entry.get("retract_by", ""),
                           json.dumps(entry.get("media"), ensure_ascii=False)
                           if entry.get("media") else "",
                           json.dumps(entry.get("markup"), ensure_ascii=False)
                           if entry.get("markup") else "",
                           bool(entry.get("encrypted", False)),
                           entry.get("encryption", ""),
                           archived=True,
                           quick_response=json.dumps(
                               entry.get("quick_response"),
                               ensure_ascii=False)
                           if entry.get("quick_response") else ""):
                    inserted += 1
            conn.commit()
        return inserted
    except sqlite3.Error as exc:
        logger.warning("Could not save history batch for %s: %s", jid, exc)
        return 0


def _parse_reactions(raw) -> list[dict]:
    """Decode the stored ``reactions`` JSON (a list of reactor entries)."""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    out: list[dict] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        emojis = [str(e) for e in (entry.get("emojis") or []) if str(e)]
        if not emojis:
            continue
        out.append({
            "by": str(entry.get("by") or ""),
            "occupant_id": str(entry.get("occupant_id") or ""),
            "emojis": emojis,
            "at": str(entry.get("at") or ""),
        })
    return out


def _reaction_identity(by: str, occupant_id: str = "") -> str:
    """The stable reactor key for a 1:1 bare/full JID or a MUC occupant."""
    occupant_id = str(occupant_id or "")
    if occupant_id:
        return occupant_id
    value = str(by or "")
    bare, sep, _resource = value.partition("/")
    if sep and "@" in bare:
        return bare
    return value


def _reaction_time(value: str) -> float:
    """Best-effort ordering for stored reaction timestamps."""
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        parsed = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.timestamp()


def _merge_reactions(jid: str, entries: list[dict]) -> list[dict]:
    """Collapse legacy bare/full-JID reactor duplicates into one entry."""
    merged: list[dict] = []
    positions: dict[str, int] = {}
    for entry in entries or []:
        occupant_id = str(entry.get("occupant_id") or "")
        identity = _reaction_identity(entry.get("by"), occupant_id)
        if not identity:
            continue
        normalized = dict(entry)
        normalized["by"] = _reaction_identity(entry.get("by"), "")
        index = positions.get(identity)
        if index is None:
            positions[identity] = len(merged)
            merged.append(normalized)
        elif (_reaction_time(normalized.get("at"))
              >= _reaction_time(merged[index].get("at"))):
            merged[index] = normalized
    return merged


def set_reactions(jid: str, ref_id: str, by: str, emojis: list[str],
                  at: str = "", occupant_id: str = "") -> bool:
    """Store *by*'s XEP-0444 reaction *emojis* for the message *ref_id*.

    The set replaces any previous set by the same reactor (matched by
    ``occupant_id`` when known, else by ``by``); an empty *emojis* removes the
    reactor's entry.  Matches any stored id: ``message_id``, ``origin_id``,
    ``stanza_id`` or ``archive_id``.
    """
    if not ref_id or not by:
        return False
    clean = [str(e).strip() for e in (emojis or []) if str(e).strip()]
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute(
                "SELECT reactions FROM messages WHERE "
                + _REACTION_ID_SQL +
                " ORDER BY id LIMIT 1",
                (ref_id, ref_id, ref_id, ref_id)).fetchone()
            if row is None:
                return False
            entries = _parse_reactions(row[0])
            stored_by = _reaction_identity(by, "")
            key = _reaction_identity(by, occupant_id)
            entries = [e for e in entries
                       if _reaction_identity(
                           e.get("by"), e.get("occupant_id")) != key]
            if clean:
                entries.append({"by": stored_by, "occupant_id": occupant_id,
                                "emojis": clean, "at": at})
            payload = json.dumps(entries, ensure_ascii=False) if entries else None
            conn.execute(
                "UPDATE messages SET reactions = ? WHERE "
                + _REACTION_ID_SQL,
                (payload, ref_id, ref_id, ref_id, ref_id))
            conn.commit()
            return True
    except sqlite3.Error as exc:
        logger.warning("Could not store reactions for %s: %s", jid, exc)
        return False


def reactions(jid: str, ref_id: str) -> list[dict]:
    """Return the stored XEP-0444 reaction entries for the message *ref_id*."""
    if not ref_id:
        return []
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute(
                "SELECT reactions FROM messages WHERE "
                + _REACTION_ID_SQL +
                " ORDER BY id LIMIT 1",
                (ref_id, ref_id, ref_id, ref_id)).fetchone()
    except sqlite3.Error as exc:
        logger.warning("Could not read reactions for %s: %s", jid, exc)
        return []
    if row is None:
        return []
    return _merge_reactions(jid, _parse_reactions(row[0]))


def retract_message(jid: str, ref_id: str, marker: bool = False,
                    sender: str = "", reason: str = "",
                    by: str = "") -> bool:
    """Apply a XEP-0424 retraction to the stored message *ref_id*.

    With *marker* the body is kept and only ``retract_marker`` is set (the
    user disabled incoming deletions); otherwise the body is cleared and
    ``retracted`` is set.  *sender*, when given, restricts the update to rows
    from that sender (a retraction must come from the original author).
    *reason*/*by* carry the XEP-0425 moderation details when present.
    """
    if not ref_id:
        return False
    try:
        with _lock:
            conn = _connection(jid)
            where = "(message_id = ? OR origin_id = ?)"
            params: list = [ref_id, ref_id]
            if sender:
                where += " AND sender = ?"
                params.append(sender)
            if marker:
                sql = (f"UPDATE messages SET retract_marker = 1, "
                       f"retracted = 0, retract_reason = ?, retract_by = ? "
                       f"WHERE {where}")
            else:
                sql = (f"UPDATE messages SET retracted = 1, body = '', "
                       f"retract_marker = 0, retract_reason = ?, "
                       f"retract_by = ? WHERE {where}")
            params = [reason or None, by or None] + params
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.rowcount > 0
    except sqlite3.Error as exc:
        logger.warning("Could not retract history for %s: %s", jid, exc)
        return False


def replace_message(jid: str, ref_id: str, new_body: str,
                    markup: dict | None = None) -> bool:
    """Replace the body of a stored message referenced by *ref_id* and mark
    it as edited (XEP-0308 corrections).  Matches any stable id a peer may use
    (``message_id``/``origin_id``/``archive_id``/``stanza_id``).  The XEP-0394
    *markup* replaces any stored one (``None`` clears it)."""
    if not ref_id:
        return False
    try:
        with _lock:
            conn = _connection(jid)
            cur = conn.execute(
                "UPDATE messages SET body = ?, markup = ?, edited = 1 "
                "WHERE message_id = ? OR origin_id = ? "
                "OR archive_id = ? OR stanza_id = ?",
                (new_body,
                 json.dumps(markup, ensure_ascii=False) if markup else None,
                 ref_id, ref_id, ref_id, ref_id))
            conn.commit()
            return cur.rowcount > 0
    except sqlite3.Error as exc:
        logger.warning("Could not replace history for %s: %s", jid, exc)
        return False


def load_history(jid: str, limit: int = 200, since: str | None = None,
                 until: str | None = None) -> list[dict]:
    """Read the most recent history entries (oldest first), optionally
    filtered by a time range (inclusive; matches stored ``YYYY-MM-DD...``
    timestamps).  Limiting applies to the newest rows so ``load_history``
    always returns the tail of the conversation."""
    try:
        with _lock:
            conn = _connection(jid)
            where = []
            params: list[str] = []
            if since:
                where.append("timestamp >= ?")
                params.append(since)
            if until:
                where.append("timestamp <= ?")
                params.append(until)
            clause = (" WHERE " + " AND ".join(where)) if where else ""
            params.append(str(int(limit)))
            cur = conn.execute(
                f"SELECT * FROM ("
                f"SELECT id, direction, sender, body, timestamp, archive_id,"
                f" origin_id, reply_to, reply_id, message_id, edited,"
                f" retracted, retract_marker, retract_reason, retract_by,"
                f" reactions, media, markup, encrypted, encryption, stanza_id, quick_response, source"
                f" FROM messages"
                f"{clause} ORDER BY timestamp DESC, id DESC LIMIT ?) "
                f"ORDER BY timestamp ASC, id ASC",
                params)
            rows = cur.fetchall()
        raw = [_row_to_entry(r) for r in rows]
        entries = _dedup(raw)
        _log_page("load", jid, raw, entries)
        return entries
    except sqlite3.Error as exc:
        logger.warning("Could not read history for %s: %s", jid, exc)
        return []


def load_older(jid: str, before_id: int, limit: int = 200) -> list[dict]:
    """Load rows stored strictly before ``before_id`` (oldest first).

    Used to extend the on-screen history window backwards when the user
    scrolls towards the top of the conversation."""
    try:
        with _lock:
            conn = _connection(jid)
            cur = conn.execute(
                "SELECT * FROM ("
                "SELECT id, direction, sender, body, timestamp, archive_id,"
                " origin_id, reply_to, reply_id, message_id, edited,"
                " retracted, retract_marker, retract_reason, retract_by,"
                " reactions, media, markup, encrypted, encryption, stanza_id, quick_response, source"
                " FROM messages "
                "WHERE id < ? ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
                (str(int(before_id)), str(int(limit))))
            rows = cur.fetchall()
        return _dedup([_row_to_entry(r) for r in rows])
    except sqlite3.Error as exc:
        logger.warning("Could not load older history for %s: %s", jid, exc)
        return []


def load_older_timestamp(jid: str, before: str, limit: int = 200) -> list[dict]:
    """Load messages older than timestamp *before*, chronologically."""
    try:
        with _lock:
            conn = _connection(jid)
            cur = conn.execute(
                "SELECT * FROM (SELECT id, direction, sender, body, timestamp, archive_id,"
                " origin_id, reply_to, reply_id, message_id, edited,"
                " retracted, retract_marker, retract_reason, retract_by,"
                " reactions, media, markup, encrypted, encryption, stanza_id, quick_response, source"
                " FROM messages WHERE timestamp < ? "
                "ORDER BY timestamp DESC, id DESC LIMIT ?) "
                "ORDER BY timestamp ASC, id ASC", (before, int(limit)))
            rows = cur.fetchall()
        raw = [_row_to_entry(r) for r in rows]
        entries = _dedup(raw)
        _log_page("older", jid, raw, entries)
        return entries
    except sqlite3.Error as exc:
        logger.warning("Could not load older timestamp history for %s: %s",
                       jid, exc)
        return []


def older_available_timestamp(jid: str, before: str) -> bool:
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute(
                "SELECT 1 FROM messages WHERE timestamp < ? LIMIT 1",
                (before,)).fetchone()
            return row is not None
    except sqlite3.Error:
        return False


def has_history(jid: str) -> bool:
    """True when *jid* has a history store (SQLite db or legacy JSONL)."""
    return os.path.isfile(_path(jid)) or _jsonl_exists(jid)


def _jsonl_exists(jid: str) -> bool:
    try:
        from stanza_im.core.storage import history_path
        return os.path.isfile(history_path(jid))
    except ImportError:
        return False


def list_history_jids() -> set[str]:
    """Return the set of JIDs that have a local history store.

    JIDs are recovered from ``.sqlite3`` filenames; safely recoverable ones
    (those containing a ``@``) are returned as-is, ambiguous slugs are kept
    verbatim.  The slash character in ``room/nick`` is stored as ``_`` so such
    legacy files can only be recovered against the known-contacts registry.
    """
    jids: set[str] = set()
    try:
        files = os.listdir(HISTORY_DIR)
    except OSError:
        return jids
    for name in files:
        if not name.endswith(".sqlite3"):
            continue
        slug = name[:-len(".sqlite3")]
        if "@" in slug:
            jids.add(slug)
    return jids


def dates(jid: str) -> list[str]:
    """Return the sorted list of local ``YYYY-MM-DD`` dates with messages."""
    try:
        with _lock:
            conn = _connection(jid)
            rows = conn.execute(
                "SELECT DISTINCT local_day(timestamp) AS d "
                "FROM messages WHERE d != '' ORDER BY d").fetchall()
            return [row[0] for row in rows if row[0]]
    except sqlite3.Error as exc:
        logger.warning("Could not read history dates for %s: %s", jid, exc)
        return []


def load_day(jid: str, date: str) -> list[dict]:
    """Read every message stored on *date* (``YYYY-MM-DD``), oldest first."""
    try:
        with _lock:
            conn = _connection(jid)
            cur = conn.execute(
                "SELECT id, direction, sender, body, timestamp, archive_id,"
                " origin_id, reply_to, reply_id, message_id, edited,"
                " retracted, retract_marker, retract_reason, retract_by,"
                " reactions, media, markup, encrypted, encryption, stanza_id, quick_response, source "
                "FROM messages "
                "WHERE local_day(timestamp) = ? "
                "ORDER BY timestamp ASC, id ASC", (date,))
            rows = cur.fetchall()
        return _dedup([_row_to_entry(r) for r in rows])
    except sqlite3.Error as exc:
        logger.warning("Could not read history day %s for %s: %s",
                       date, jid, exc)
        return []


def media_entries(jid: str, date: str = "") -> list[dict]:
    """Read messages that may carry media (SIMS or a URL in the body).

    With *date* (``YYYY-MM-DD``) only that day is returned; otherwise every
    media message of the conversation is returned.  Retracted rows are left
    out: their media must not reappear in the calendar.
    """
    try:
        with _lock:
            conn = _connection(jid)
            sql = (
                "SELECT id, direction, sender, body, timestamp, archive_id,"
                " origin_id, reply_to, reply_id, message_id, edited,"
                " retracted, retract_marker, retract_reason, retract_by,"
                " reactions, media, markup, encrypted, encryption, stanza_id, quick_response, source "
                "FROM messages WHERE retracted = 0 "
                "AND ((media IS NOT NULL AND media != '') "
                "     OR body LIKE '%://%')")
            params: list[str] = []
            if date:
                sql += " AND local_day(timestamp) = ?"
                params.append(date)
            sql += " ORDER BY timestamp ASC, id ASC"
            rows = conn.execute(sql, params).fetchall()
        return _dedup([_row_to_entry(r) for r in rows])
    except sqlite3.Error as exc:
        logger.warning("Could not read media history for %s: %s", jid, exc)
        return []


def media_dates(jid: str, kind: str = "") -> list[str]:
    """Dates with media (optionally only *kind*) for the calendar."""
    from stanza_im.include.media import media_items_from_entry
    dates: set[str] = set()
    for entry in media_entries(jid):
        timestamp = str(entry.get("timestamp") or "")
        if len(timestamp) < 10:
            continue
        if kind and not any(item.get("kind") == kind
                           for item in media_items_from_entry(entry)):
            continue
        day = local_date(timestamp)
        if day:
            dates.add(day)
    return sorted(dates)


def archive_id_for_timestamp(jid: str, timestamp: str) -> str:
    """Archive id of the stored row at *timestamp*, or ``""``.

    Used as the RSM ``before`` cursor for the page immediately older than the
    visible history window.  Sending only the form ``end`` timestamp makes
    some MUC archives return their first (oldest) page instead.
    """
    if not timestamp:
        return ""
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute(
                "SELECT archive_id FROM messages "
                "WHERE timestamp = ? AND archive_id IS NOT NULL "
                "AND archive_id != '' ORDER BY id DESC LIMIT 1",
                (str(timestamp),)).fetchone()
            return str(row[0] or "") if row else ""
    except sqlite3.Error as exc:
        logger.warning("Could not read archive id for %s at %s: %s",
                       jid, timestamp, exc)
        return ""


def oldest_archive_id(jid: str) -> str:
    """Archive id of the oldest stored MAM row, or ``""``."""
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute(
                "SELECT archive_id FROM messages "
                "WHERE archive_id IS NOT NULL AND archive_id != '' "
                "ORDER BY timestamp ASC, id ASC LIMIT 1").fetchone()
            return str(row[0] or "") if row else ""
    except sqlite3.Error as exc:
        logger.warning("Could not read oldest archive id for %s: %s", jid, exc)
        return ""


def newest_archive_id(jid: str) -> str:
    """Archive id of the newest stored MAM row, or ``""``."""
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute(
                "SELECT archive_id FROM messages "
                "WHERE archive_id IS NOT NULL AND archive_id != '' "
                "ORDER BY timestamp DESC, id DESC LIMIT 1").fetchone()
            return str(row[0] or "") if row else ""
    except sqlite3.Error as exc:
        logger.warning("Could not read newest archive id for %s: %s", jid, exc)
        return ""


def load_mam_sync(jid: str) -> dict:
    """Return the persisted continuous MAM interval (empty when absent)."""
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute(
                "SELECT low_archive_id, low_ts, high_archive_id, high_ts, "
                "complete_down FROM mam_sync WHERE id = 1").fetchone()
        if not row:
            return {}
        return {
            "low_archive_id": str(row[0] or ""),
            "low_ts": str(row[1] or ""),
            "high_archive_id": str(row[2] or ""),
            "high_ts": str(row[3] or ""),
            "complete_down": bool(row[4]),
        }
    except sqlite3.Error as exc:
        logger.warning("Could not read MAM sync state for %s: %s", jid, exc)
        return {}


def save_mam_sync(jid: str, *, low_archive_id: str = "", low_ts: str = "",
                 high_archive_id: str = "", high_ts: str = "",
                 complete_down: bool = False) -> None:
    """Persist the continuous MAM interval for *jid*."""
    try:
        with _lock:
            conn = _connection(jid)
            conn.execute(
                "INSERT INTO mam_sync (id, low_archive_id, low_ts, "
                "high_archive_id, high_ts, complete_down, updated_at) "
                "VALUES (1, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "low_archive_id=excluded.low_archive_id, "
                "low_ts=excluded.low_ts, "
                "high_archive_id=excluded.high_archive_id, "
                "high_ts=excluded.high_ts, "
                "complete_down=excluded.complete_down, "
                "updated_at=excluded.updated_at",
                (str(low_archive_id or ""), str(low_ts or ""),
                 str(high_archive_id or ""), str(high_ts or ""),
                 int(bool(complete_down)), time.time()))
            conn.commit()
    except sqlite3.Error as exc:
        logger.warning("Could not save MAM sync state for %s: %s", jid, exc)


def clear_mam_sync(jid: str) -> None:
    try:
        with _lock:
            conn = _connection(jid)
            conn.execute("DELETE FROM mam_sync")
            conn.commit()
    except sqlite3.Error as exc:
        logger.warning("Could not clear MAM sync state for %s: %s", jid, exc)


def search_dates(jid: str, query: str) -> list[tuple[str, int]]:
    """Return ``[(date, count)]`` of days containing a case-insensitive
    substring match of *query* in the message body, newest first."""
    try:
        with _lock:
            conn = _connection(jid)
            cur = conn.execute(
                "SELECT local_day(timestamp) AS d, COUNT(*) "
                "FROM messages WHERE body LIKE ? ESCAPE '\\' GROUP BY d "
                "ORDER BY d DESC", (f"%{_like_escape(query)}%",))
            rows = cur.fetchall()
        return [(row[0], int(row[1])) for row in rows if row[0]]
    except sqlite3.Error as exc:
        logger.warning("Could not search history for %s: %s", jid, exc)
        return []


def _like_escape(query: str) -> str:
    return query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def count_messages(jid: str) -> int:
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute("SELECT COUNT(*) FROM messages").fetchone()
            return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0


def count_incoming_after(jid: str, timestamp: str,
                         exclude_sender: str = "") -> int:
    """Incoming messages stored strictly after *timestamp* (unread block).

    *exclude_sender* drops our own MUC echo: a conference server relays our
    groupchat message back as ``direction='incoming'`` with our nick as sender,
    and it must never create an unread block.
    """
    if not timestamp:
        return 0
    try:
        with _lock:
            conn = _connection(jid)
            sender = str(exclude_sender or "")
            row = conn.execute(
                "SELECT COUNT(*) FROM messages "
                "WHERE direction = 'incoming' AND timestamp > ? "
                "AND (? = '' OR sender <> ?)",
                (str(timestamp), sender, sender)).fetchone()
            return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0


def message_exists(jid: str, stable_id: str) -> bool:
    """True when a locally stored message carries *stable_id*.

    *stable_id* may be any of the reference ids a XEP-0461 ``<reply/>`` can
    target (``origin_id``/``archive_id``/``message_id``).
    """
    if not stable_id:
        return False
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute(
                "SELECT 1 FROM messages WHERE archive_id = ? "
                "OR stanza_id = ? OR origin_id = ? OR message_id = ? LIMIT 1",
                (stable_id, stable_id, stable_id, stable_id)).fetchone()
            return row is not None
    except sqlite3.Error:
        return False


def newest_timestamp(jid: str) -> str:
    """Timestamp of the newest stored message ("" when there is none)."""
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute(
                "SELECT timestamp FROM messages "
                "ORDER BY timestamp DESC, id DESC LIMIT 1").fetchone()
            return str(row[0] or "") if row else ""
    except sqlite3.Error:
        return ""


def timestamp_for_ref(jid: str, stable_id: str) -> str:
    """Timestamp of the stored message carrying *stable_id* ("" when unknown).

    *stable_id* matches the same references as :func:`message_exists`.
    """
    if not stable_id:
        return ""
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute(
                "SELECT timestamp FROM messages WHERE archive_id = ? "
                "OR stanza_id = ? OR origin_id = ? OR message_id = ? LIMIT 1",
                (stable_id, stable_id, stable_id, stable_id)).fetchone()
            return str(row[0] or "") if row else ""
    except sqlite3.Error:
        return ""


def timestamp_for_server_ref(jid: str, stable_id: str) -> str:
    """Timestamp of a message whose **server** id equals *stable_id*.

    XEP-0490 ``displayed`` points must be XEP-0359 server stanza ids
    (``archive_id``/``stanza_id``).  A local ``origin_id``/``message_id`` is
    never a valid archive cursor: another device sending it back as an RSM
    ``after`` makes the server return its first page.  An empty result with
    :func:`message_exists` true means the id exists only as a local id.
    """
    if not stable_id:
        return ""
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute(
                "SELECT timestamp FROM messages WHERE archive_id = ? "
                "OR stanza_id = ? ORDER BY timestamp DESC, id DESC LIMIT 1",
                (stable_id, stable_id)).fetchone()
            return str(row[0] or "") if row else ""
    except sqlite3.Error:
        return ""


def entry_by_ref(jid: str, stable_id: str) -> dict | None:
    """The stored entry carrying *stable_id*, or ``None``.

    *stable_id* matches the same references as :func:`message_exists`.
    """
    if not stable_id:
        return None
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute(
                "SELECT id, direction, sender, body, timestamp, archive_id,"
                " origin_id, reply_to, reply_id, message_id, edited,"
                " retracted, retract_marker, retract_reason, retract_by,"
                " reactions, media, markup, encrypted, encryption, stanza_id, quick_response, source"
                " FROM messages WHERE archive_id = ? "
                "OR stanza_id = ? OR origin_id = ? OR message_id = ? "
                "ORDER BY timestamp DESC, id DESC LIMIT 1",
                (stable_id, stable_id, stable_id, stable_id)).fetchone()
        return _row_to_entry(row) if row else None
    except sqlite3.Error:
        return None


def first_id(jid: str) -> int | None:
    """Return the smallest stored message id for *jid*, or ``None``."""
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute("SELECT MIN(id) FROM messages").fetchone()
            return int(row[0]) if row and row[0] is not None else None
    except sqlite3.Error:
        return None


def last_id(jid: str) -> int | None:
    """Return the largest stored message id for *jid*, or ``None``."""
    try:
        with _lock:
            conn = _connection(jid)
            row = conn.execute("SELECT MAX(id) FROM messages").fetchone()
            return int(row[0]) if row and row[0] is not None else None
    except sqlite3.Error:
        return None


def older_available(jid: str, before_id: int) -> bool:
    """True when rows exist that were stored before ``before_id``."""
    fid = first_id(jid)
    return fid is not None and fid < int(before_id)


def clear(jid: str) -> None:
    """Delete all locally stored history for *jid*.

    Wipes the SQLite messages and removes the legacy JSON-lines file, so a
    reopened chat cannot reload the deleted history from disk (the server
    archive may still refill it via MAM).
    """
    try:
        with _lock:
            conn = _connection(jid)
            conn.execute("DELETE FROM messages")
            conn.execute("DELETE FROM mam_sync")
            conn.commit()
    except sqlite3.Error as exc:
        logger.warning("Could not clear history for %s: %s", jid, exc)
    try:
        from stanza_im.core.storage import history_path
        legacy = history_path(jid)
        if os.path.isfile(legacy):
            os.remove(legacy)
    except OSError as exc:
        logger.warning("Could not remove legacy history for %s: %s", jid, exc)


def clear_all() -> int:
    """Delete the local history of every conversation (all store files)."""
    close_all()
    removed = 0
    try:
        names = os.listdir(HISTORY_DIR)
    except OSError:
        return 0
    for name in names:
        if not (name.endswith(".sqlite3") or name.endswith(".sqlite3-wal")
                or name.endswith(".sqlite3-shm") or name.endswith(".jsonl")):
            continue
        try:
            os.remove(os.path.join(HISTORY_DIR, name))
            removed += 1
        except OSError as exc:
            logger.warning("Could not remove history file %s: %s", name, exc)
    return removed


def open_connections() -> int:
    """Number of SQLite connections currently held by the pool."""
    with _lock:
        return len(_pool)


def close(jid: str) -> None:
    """Close and drop *jid*'s pooled connection (call on tab close)."""
    with _lock:
        entry = _pool.pop(jid, None)
        if entry is not None:
            try:
                entry[0].close()
            except sqlite3.Error:
                pass


def close_all() -> None:
    with _lock:
        jids = list(_pool)
        for jid in jids:
            close(jid)


def migrate_from_jsonl(jid: str) -> bool:
    """Import a legacy ``.jsonl`` history file if a fresh SQLite DB exists.

    Returns True when an import happened (call once per JID)."""
    if os.path.isfile(_path(jid)):
        return False
    try:
        from stanza_im.core.storage import history_path
        jsonl = history_path(jid)
    except ImportError:
        return False
    if not os.path.isfile(jsonl):
        return False
    imported = 0
    try:
        with _lock:
            conn = _connection(jid)
            with open(jsonl, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        import json
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    conn.execute(
                        "INSERT INTO messages (direction, sender, body, timestamp) "
                        "VALUES (?, ?, ?, ?)",
                        (entry.get("direction", "incoming"),
                         entry.get("sender", ""),
                         entry.get("body", ""),
                         entry.get("timestamp", "")),
                    )
                    imported += 1
            conn.commit()
        if imported:
            logger.info("Migrated %d entries from %s", imported, jsonl)
        return True
    except (OSError, sqlite3.Error) as exc:
        logger.warning("JSONL migration failed for %s: %s", jid, exc)
        return False


# ── Async wrappers ───────────────────────────────────────────────────────────
# Each runs the synchronous pool function in the default executor so the heavy
# sqlite I/O happens off the event loop; the RLock keeps the pool safe.


async def store_message_async(jid: str, direction: str, body: str,
                              timestamp: str | None = None, sender: str = "",
                              skip_existing: bool = True,
                              archive_id: str = "", stanza_id: str = "",
                              origin_id: str = "", reply_to: str = "",
                              reply_id: str = "",
                              message_id: str = "",
                              edited: bool = False,
                              media: dict | None = None,
                              markup: dict | None = None,
                              quick_response: dict | None = None,
                              encrypted: bool = False,
                              encryption: str = "",
                              archived: bool = False) -> bool:
    return await asyncio.to_thread(
        store_message, jid, direction, body, timestamp=timestamp,
        sender=sender, skip_existing=skip_existing, archive_id=archive_id,
        stanza_id=stanza_id, origin_id=origin_id, reply_to=reply_to,
        reply_id=reply_id,
        message_id=message_id, edited=edited, media=media, markup=markup,
        quick_response=quick_response,
        encrypted=encrypted, encryption=encryption, archived=archived)


async def store_many_async(jid: str, rows: list[dict]) -> int:
    return await asyncio.to_thread(store_many, jid, rows)


async def replace_message_async(jid: str, ref_id: str,
                                new_body: str,
                                markup: dict | None = None) -> bool:
    return await asyncio.to_thread(replace_message, jid, ref_id, new_body,
                                   markup)


async def retract_message_async(jid: str, ref_id: str, marker: bool = False,
                                sender: str = "", reason: str = "",
                                by: str = "") -> bool:
    return await asyncio.to_thread(retract_message, jid, ref_id, marker,
                                   sender, reason, by)


async def set_reactions_async(jid: str, ref_id: str, by: str,
                              emojis: list[str], at: str = "",
                              occupant_id: str = "") -> bool:
    return await asyncio.to_thread(set_reactions, jid, ref_id, by, emojis,
                                   at, occupant_id)


async def reactions_async(jid: str, ref_id: str) -> list[dict]:
    return await asyncio.to_thread(reactions, jid, ref_id)


async def load_history_async(jid: str, limit: int = 200,
                             since: str | None = None,
                             until: str | None = None) -> list[dict]:
    return await asyncio.to_thread(load_history, jid, limit=limit,
                                   since=since, until=until)


async def older_available_timestamp_async(jid: str, before: str) -> bool:
    return await asyncio.to_thread(older_available_timestamp, jid, before)


async def load_older_timestamp_async(jid: str, before: str,
                                     limit: int = 200) -> list[dict]:
    return await asyncio.to_thread(load_older_timestamp, jid, before,
                                   limit=limit)


async def newest_timestamp_async(jid: str) -> str:
    return await asyncio.to_thread(newest_timestamp, jid)


async def timestamp_for_ref_async(jid: str, stable_id: str) -> str:
    return await asyncio.to_thread(timestamp_for_ref, jid, stable_id)


async def timestamp_for_server_ref_async(jid: str, stable_id: str) -> str:
    return await asyncio.to_thread(timestamp_for_server_ref, jid, stable_id)


async def count_incoming_after_async(jid: str, timestamp: str,
                                     exclude_sender: str = "") -> int:
    return await asyncio.to_thread(
        count_incoming_after, jid, timestamp, exclude_sender)


async def message_exists_async(jid: str, stable_id: str) -> bool:
    return await asyncio.to_thread(message_exists, jid, stable_id)


async def load_day_async(jid: str, date: str) -> list[dict]:
    return await asyncio.to_thread(load_day, jid, date)


async def search_dates_async(jid: str, query: str) -> list[tuple[str, int]]:
    return await asyncio.to_thread(search_dates, jid, query)


async def media_entries_async(jid: str, date: str = "") -> list[dict]:
    return await asyncio.to_thread(media_entries, jid, date)


async def media_dates_async(jid: str, kind: str = "") -> list[str]:
    return await asyncio.to_thread(media_dates, jid, kind)


async def archive_id_for_timestamp_async(jid: str, timestamp: str) -> str:
    return await asyncio.to_thread(archive_id_for_timestamp, jid, timestamp)


async def oldest_archive_id_async(jid: str) -> str:
    return await asyncio.to_thread(oldest_archive_id, jid)


async def newest_archive_id_async(jid: str) -> str:
    return await asyncio.to_thread(newest_archive_id, jid)


async def load_mam_sync_async(jid: str) -> dict:
    return await asyncio.to_thread(load_mam_sync, jid)


async def save_mam_sync_async(jid: str, **kwargs) -> None:
    await asyncio.to_thread(save_mam_sync, jid, **kwargs)


async def clear_mam_sync_async(jid: str) -> None:
    await asyncio.to_thread(clear_mam_sync, jid)


async def dates_async(jid: str) -> list[str]:
    return await asyncio.to_thread(dates, jid)


async def migrate_from_jsonl_async(jid: str) -> bool:
    return await asyncio.to_thread(migrate_from_jsonl, jid)