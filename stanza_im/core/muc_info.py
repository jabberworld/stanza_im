"""Per-profile cache of conference ``disco#info`` names and features.

A room name changes rarely and an advertised feature set (MAM, members-only,
non-anonymous) is stable for long periods, but the client used to issue a
``disco#info`` request on every join.  The cache keeps the two values with
independent ages: a displayed name may be reused for two days, while the
behavioural feature set is refreshed daily.

Stored as JSON at ``$XDG_DATA_HOME/stanza-im/<jid>/muc_info.json`` (0600).
"""
from __future__ import annotations

import json
import logging
import os
import time

from stanza_im.include.constants import DATA_DIR

logger = logging.getLogger(__name__)

_FILE = "muc_info.json"
NAME_TTL = 2 * 24 * 60 * 60
FEATURES_TTL = 24 * 60 * 60


def set_profile(jid: str) -> None:
    """Point ``DATA_DIR`` at the active profile's data directory."""
    global DATA_DIR
    from stanza_im.include import constants
    constants.set_active_profile(jid)
    DATA_DIR = constants.profile_data_dir()


def path() -> str:
    return os.path.join(DATA_DIR, _FILE)


def _load() -> dict:
    try:
        with open(path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError) as exc:
        logger.debug("Could not read %s: %s", path(), exc)
    return {}


def save(data: dict) -> None:
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path())
        os.chmod(path(), 0o600)
    except OSError as exc:
        logger.warning("Could not save %s: %s", path(), exc)


def get(room: str) -> dict:
    """Return the cached entry for *room* (empty when unknown).

    The returned dict has ``name``, ``features``, ``name_updated`` and
    ``features_updated`` keys; timestamps are Unix seconds.
    """
    room = str(room or "").split("/", 1)[0].strip()
    if not room:
        return {}
    entry = _load().get(room)
    if not isinstance(entry, dict):
        return {}
    try:
        updated = float(entry.get("name_updated", 0) or 0)
    except (TypeError, ValueError):
        updated = 0.0
    try:
        features_updated = float(entry.get("features_updated", 0) or 0)
    except (TypeError, ValueError):
        features_updated = 0.0
    return {
        "name": str(entry.get("name") or ""),
        "features": [str(v) for v in (entry.get("features") or [])
                     if str(v)],
        "name_updated": updated,
        "features_updated": features_updated,
    }


def is_fresh(value: float, ttl: int, now: float | None = None) -> bool:
    """Whether a timestamp is inside *ttl* seconds."""
    stamp = float(value or 0)
    if stamp <= 0:
        return False
    current = time.time() if now is None else float(now)
    return current - stamp < ttl


def name_fresh(entry: dict, now: float | None = None) -> bool:
    return is_fresh(entry.get("name_updated", 0), NAME_TTL, now)


def features_fresh(entry: dict, now: float | None = None) -> bool:
    return is_fresh(entry.get("features_updated", 0), FEATURES_TTL, now)


def update(room: str, name: str | None = None,
           features=None) -> bool:
    """Update one room's cached name and/or features.

    ``None`` means "do not change this part"; an empty string/list is a real
    value (a room may have no advertised name or features).  Returns whether
    anything was written.
    """
    room = str(room or "").split("/", 1)[0].strip()
    if not room:
        return False
    data = _load()
    entry = data.get(room)
    if not isinstance(entry, dict):
        entry = {}
        data[room] = entry
    changed = False
    now = time.time()
    if name is not None:
        value = str(name or "")
        if entry.get("name") != value:
            entry["name"] = value
            changed = True
        entry["name_updated"] = now
        changed = True
    if features is not None:
        value = sorted({str(v) for v in (features or []) if str(v)})
        if entry.get("features") != value:
            entry["features"] = value
            changed = True
        entry["features_updated"] = now
        changed = True
    if changed:
        save(data)
    return changed
