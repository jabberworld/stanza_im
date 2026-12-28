"""Media preview helpers: URL kind detection and an on-disk preview cache.

Originals and generated thumbnails live in ``$XDG_CACHE_HOME/stanza-im/media/``
(``<sha1>.orig`` / ``<sha1>.thumb.png``) together with an ``index.json`` that
tracks the last access time and file sizes.  Unused previews are evicted by a
TTL and a total-size (LRU) cap.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from stanza_im.include.constants import CACHE_DIR
from stanza_im.include.images import (forget_invalid, valid_image_bytes,
                                      valid_image_file)

logger = logging.getLogger(__name__)

MEDIA_DIR = os.path.join(CACHE_DIR, "media")

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg",
              ".svgz", ".tif", ".tiff", ".ico", ".avif", ".heic"}
AUDIO_EXTS = {".mp3", ".ogg", ".oga", ".opus", ".wav", ".m4a", ".aac",
              ".flac", ".weba", ".mka"}
VIDEO_EXTS = {".mp4", ".webm", ".ogv", ".mkv", ".mov", ".avi", ".m4v",
              ".mpeg", ".mpg", ".ts", ".3gp"}


def url_path(url: str) -> str:
    """Return the URL path component (query/fragment stripped)."""
    try:
        return urlsplit(url).path or ""
    except ValueError:
        return url or ""


def quote_http_url(url: str) -> str:
    """Percent-encode non-ASCII HTTP path/query characters.

    ``urllib`` and some FFmpeg/PyAV paths encode the whole URL as ASCII and fail
    on Cyrillic filenames.  Existing ``%XX`` escapes are preserved (``%`` is in
    the safe set), so an already encoded URL is returned unchanged.
    """
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return str(url or "")
    if parts.scheme.lower() not in ("http", "https"):
        return str(url or "")
    path = quote(parts.path, safe="/%:@!$&'()*+,;=-._~")
    query = quote(parts.query, safe="=&?/:@%+,;!$'()*.-_~")
    fragment = quote(parts.fragment, safe="/%:@!$&'()*+,;=-._~")
    return urlunsplit((parts.scheme, parts.netloc, path, query, fragment))


def url_extension(url: str) -> str:
    """Lower-cased file extension of *url*'s path ('' when unknown)."""
    return os.path.splitext(unquote(url_path(url)))[1].lower()


def media_kind(url: str, media_type: str | None = None) -> str | None:
    """Classify *url* as ``"image"``, ``"audio"``, ``"video"`` or ``None``.

    An announced MIME *media_type* (XEP-0385 SIMS) wins over the URL extension,
    so uploads with opaque paths are still previewed.
    """
    if media_type:
        mime = media_type.lower()
        if mime.startswith("image/"):
            return "image"
        if mime.startswith("audio/"):
            return "audio"
        if mime.startswith("video/"):
            return "video"
    ext = url_extension(url)
    if ext in IMAGE_EXTS:
        return "image"
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in VIDEO_EXTS:
        return "video"
    return None


def media_candidate_urls(media: dict | None) -> list[str]:
    """All URLs that may represent *media*: primary, resolved and fallbacks."""
    media = media or {}
    found: list[str] = []
    for key in ("url", "resolved_url", "resolvedUrl"):
        value = str(media.get(key) or "").strip()
        if value and value not in found:
            found.append(value)
    for value in media.get("fallback_urls") or []:
        value = str(value or "").strip()
        if value and value not in found:
            found.append(value)
    return found


def media_effective_url(media: dict | None) -> str:
    """The user-facing media URL: the resolved candidate when known."""
    media = media or {}
    return str(media.get("resolved_url") or media.get("resolvedUrl")
               or media.get("url") or "")


def extract_url_spans(text: str) -> list[tuple[str, int, int]]:
    """Return cleaned ``(url, start, end)`` occurrences in *text*."""
    from stanza_im.include.utils import _URL_RE, _URL_TRAILING_PUNCT
    found: list[tuple[str, int, int]] = []
    for match in _URL_RE.finditer(str(text or "")):
        raw = match.group(0)
        url = _URL_TRAILING_PUNCT.sub("", raw)
        if url:
            found.append((url, match.start(), match.start() + len(url)))
    return found


def _same_media_name(left: str, right: str) -> bool:
    return (filename_from_url(left).casefold()
            == filename_from_url(right).casefold())


def media_fallback_urls(media: dict | None, body: str = "") -> list[str]:
    """Return same-file fallback URLs, excluding separate images in *body*."""
    media = media or {}
    primary = str(media.get("url") or "")
    if not primary:
        return []
    resolved = str(media.get("resolved_url")
                   or media.get("resolvedUrl") or "")
    body_urls: list[str] = []
    for url, _start, _end in extract_url_spans(body):
        if media_kind(url) and url not in body_urls:
            body_urls.append(url)
    raw = [str(url) for url in (media.get("fallback_urls") or [])
           if str(url) and str(url) != primary]
    out: list[str] = []
    for url in raw:
        if url in out:
            continue
        if (url in body_urls and len(body_urls) > 1
                and url != resolved
                and not _same_media_name(primary, url)):
            continue
        out.append(url)
    return out


def media_items_for_body(body: str, media: dict | None) -> list[dict]:
    """Build the ordered image/media list for a message body + SIMS dict.

    Body URLs are mapped to inline spans; the SIMS/OOB image is merged with
    matching body occurrences, while distinct body image URLs stay separate
    gallery items.  Same-file fallback aliases are attached to the primary
    item instead of becoming duplicate cards.
    """
    body = str(body or "")
    media = dict(media or {})
    primary = str(media.get("url") or "")
    resolved = str(media.get("resolved_url")
                   or media.get("resolvedUrl") or "")
    fallbacks = media_fallback_urls(media, body)
    if primary and "fallback_urls" in media:
        media["fallback_urls"] = fallbacks
    entries: list[dict] = []
    by_url: dict[str, dict] = {}
    for url, start, end in extract_url_spans(body):
        media_type = (str(media.get("media_type") or "") or None
                      if primary and url == primary else None)
        kind = media_kind(url, media_type)
        if not kind:
            continue
        if url in by_url:
            by_url[url]["spans"].append((start, end))
        else:
            entry = {"url": url, "kind": kind, "spans": [(start, end)]}
            entries.append(entry)
            by_url[url] = entry
    alt_urls = set(fallbacks)
    if resolved and resolved != primary:
        alt_urls.add(resolved)
    if primary:
        for entry in entries:
            if entry["url"] == primary:
                continue
            if (len(entries) == 1
                    or _same_media_name(primary, entry["url"])):
                alt_urls.add(entry["url"])
    items: list[dict] = []
    primary_item = None
    if primary:
        primary_item = dict(media)
        primary_item["url"] = primary
        primary_item["kind"] = media_kind(
            primary, str(media.get("media_type") or "") or None) \
            or str(media.get("kind") or "file")
        primary_item["fallback_urls"] = fallbacks
        primary_item["spans"] = []
        primary_item["primary"] = True
        if not primary_item.get("name"):
            primary_item["name"] = filename_from_url(primary)
        items.append(primary_item)
    for entry in entries:
        url = entry["url"]
        if primary_item is not None and (url == primary or url in alt_urls):
            primary_item["spans"].extend(entry["spans"])
            continue
        items.append({
            "url": url,
            "kind": entry["kind"],
            "name": filename_from_url(url),
            "spans": list(entry["spans"]),
            "primary": False,
            "fallback_urls": [],
        })

    def _order(pair):
        pos, item = pair
        spans = item.get("spans") or []
        if spans:
            return (spans[0][0], 0 if item.get("primary") else 1, pos)
        if item.get("primary"):
            return (-1, 0, pos)
        return (1 << 60, 1, pos)

    items = [item for _pos, item in sorted(
        enumerate(items), key=_order)]
    for pos, item in enumerate(items):
        item["index"] = pos
    return items


def strip_media_urls(text: str, media: dict | None,
                     keep: tuple[str, ...] | list[str] = ()) -> str:
    """Remove media candidate URLs from visible body text.

    Used when a preview card replaces the raw link.  Other text, captions and
    unrelated links stay intact; the returned text has runs of spaces
    collapsed only when something was removed.
    """
    out = str(text or "")
    kept = {str(url) for url in (keep or ()) if url}
    candidates = [url for url in media_candidate_urls(media)
                  if url not in kept]
    candidates.sort(key=len, reverse=True)
    changed = False
    for url in candidates:
        if url and url in out:
            out = out.replace(url, "")
            changed = True
    if changed:
        out = re.sub(r"[ \t]{2,}", " ", out).strip()
    return out


def verify_hash_details(raw: bytes, expected: dict | None) -> list[dict]:
    """Return structured XEP-0300 mismatches for diagnostic logging.

    Each entry carries the algorithm plus expected/actual base64 and hex
    digests, so a mismatch can be compared directly with the server's file.
    """
    import base64
    bad: list[dict] = []
    for algo, value in (expected or {}).items():
        if not algo or not value:
            continue
        try:
            hasher = hashlib.new(str(algo).replace("-", ""))
        except ValueError:
            continue
        hasher.update(raw)
        actual_b64 = base64.b64encode(hasher.digest()).decode("ascii")
        if actual_b64 == value:
            continue
        expected_b64 = str(value)
        try:
            expected_hex = base64.b64decode(expected_b64, validate=True).hex()
        except Exception:
            expected_hex = ""
        bad.append({
            "algo": str(algo),
            "expected_b64": expected_b64,
            "actual_b64": actual_b64,
            "expected_hex": expected_hex,
            "actual_hex": hasher.hexdigest(),
        })
    return bad


def verify_hashes(raw: bytes, expected: dict | None) -> list[str]:
    """Return the XEP-0300 algorithms of *expected* whose base64 hash differs.

    Algorithms that Python's ``hashlib`` does not know are skipped, and an
    empty *expected* yields an empty list (nothing to verify).
    """
    return [item["algo"] for item in verify_hash_details(raw, expected)]


def human_size(size) -> str:
    """Human-readable byte size (e.g. ``132.5 KB``), '' for a non-positive value."""
    try:
        size = int(size)
    except (TypeError, ValueError):
        return ""
    if size <= 0:
        return ""
    units = ("B", "KB", "MB", "GB", "TB")
    value = float(size)
    index = 0
    while value >= 1024 and index < len(units) - 1:
        value /= 1024.0
        index += 1
    if index == 0:
        return f"{int(value)} {units[index]}"
    return f"{value:.1f} {units[index]}"


def url_key(url: str) -> str:
    """Stable cache key (SHA-1) for *url*."""
    return hashlib.sha1(str(url).encode("utf-8", "replace")).hexdigest()


def filename_from_url(url: str, default: str = "file") -> str:
    """Best-effort original filename for a URL (used by "Save as...")."""
    name = os.path.basename(unquote(url_path(url)))
    return name or default


def media_items_from_entry(entry: dict, jid: str = "",
                           sender_name: str = "") -> list[dict]:
    """Return one item per media URL carried by a history row.

    SIMS metadata wins; a bare URL in the message body is still accepted so
    old/bridged history and OMEMO XEP-0454 plaintext links are not lost.
    """
    from stanza_im.include.utils import extract_urls

    media = entry.get("media") if isinstance(entry.get("media"), dict) else {}
    media_url = str((media or {}).get("url") or "")
    media_type = str((media or {}).get("media_type") or "")
    timestamp = str(entry.get("timestamp") or "")
    direction = str(entry.get("direction") or "")
    sender = sender_name or str(entry.get("sender") or "")
    found: list[dict] = []
    seen: set[str] = set()

    def add(url: str, meta: dict) -> None:
        url = str(url or "").strip()
        if not url or url in seen:
            return
        kind = media_kind(url, str(meta.get("media_type") or "") or None)
        if not kind:
            return
        seen.add(url)
        name = str(meta.get("name") or "").strip() or filename_from_url(url)
        found.append({
            "url": url,
            "kind": kind,
            "name": name,
            "jid": jid,
            "timestamp": timestamp,
            "sender": sender,
            "direction": direction,
            "size": int(meta.get("size") or 0),
            "width": int(meta.get("width") or 0),
            "height": int(meta.get("height") or 0),
            "media_type": str(meta.get("media_type") or media_type),
            "duration": float(meta.get("duration") or 0.0),
            "archive_id": str(entry.get("archive_id") or ""),
            "stanza_id": str(entry.get("stanza_id") or ""),
            "origin_id": str(entry.get("origin_id") or ""),
            "message_id": str(entry.get("message_id") or ""),
        })

    if media_url:
        add(media_url, media)
    for url in extract_urls(entry.get("body") or ""):
        add(url, media if media_url and url == media_url else {})
    return found


def media_item_tokens(item: dict) -> set[tuple]:
    """Identity tokens for local/server media deduplication.

    The same message can carry different id fields in a live row and in its
    MAM copy, so intersection of *any* token (or the URL/timestamp fallback)
    is used instead of one privileged id.
    """
    item = item or {}
    tokens = {("url", str(item.get("url") or ""),
               str(item.get("timestamp") or ""),
               str(item.get("jid") or ""))}
    for name in ("archive_id", "stanza_id", "origin_id", "message_id"):
        value = str(item.get(name) or "")
        if value:
            tokens.add((name, value))
    return tokens


class MediaCache:
    """Disk-backed cache for media originals and thumbnails."""

    def __init__(self, directory: str = MEDIA_DIR, ttl_days: float = 30.0,
                 max_bytes: int = 128 * 1024 * 1024):
        self._dir = directory
        self._index_file = os.path.join(directory, "index.json")
        self._ttl = max(0.0, float(ttl_days)) * 86400.0
        self._max_bytes = max(0, int(max_bytes))
        self._index: dict[str, dict] = {}
        self._dirty = False
        self._load()

    # ── Configuration ─────────────────────────────────────────────

    def set_limits(self, ttl_days: float, max_bytes: int) -> None:
        self._ttl = max(0.0, float(ttl_days)) * 86400.0
        self._max_bytes = max(0, int(max_bytes))

    @property
    def directory(self) -> str:
        return self._dir

    # ── Internal paths / index ────────────────────────────────────

    def _original_path(self, key: str) -> str:
        return os.path.join(self._dir, key + ".orig")

    def _thumb_path(self, key: str) -> str:
        return os.path.join(self._dir, key + ".thumb.png")

    def _load(self) -> None:
        try:
            with open(self._index_file, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            self._index = {k: v for k, v in data.items()
                           if isinstance(v, dict)}

    def _save_index(self) -> None:
        if not self._dirty:
            return
        try:
            os.makedirs(self._dir, exist_ok=True)
            tmp = self._index_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self._index, fh)
            os.replace(tmp, self._index_file)
            self._dirty = False
        except OSError as exc:
            logger.warning("Could not write media index: %s", exc)

    def _entry_size(self, key: str) -> int:
        total = 0
        for path in (self._original_path(key), self._thumb_path(key)):
            try:
                total += os.path.getsize(path)
            except OSError:
                pass
        return total

    def _delete_entry(self, key: str) -> None:
        for path in (self._original_path(key), self._thumb_path(key)):
            try:
                os.remove(path)
            except OSError:
                pass
        self._index.pop(key, None)

    # ── Lookups ───────────────────────────────────────────────────

    def has_thumb(self, url: str) -> bool:
        return self.thumb_path(url) is not None

    def thumb_path(self, url: str) -> str | None:
        key = url_key(url)
        entry = self._index.get(key)
        if not entry or not entry.get("thumb"):
            return None
        path = self._thumb_path(key)
        if not os.path.isfile(path):
            return None
        if not valid_image_file(path):
            entry.pop("thumb", None)
            self._dirty = True
            return None
        self._touch(key)
        return path

    def original_path(self, url: str) -> str | None:
        key = url_key(url)
        entry = self._index.get(key)
        if not entry or not entry.get("original"):
            return None
        path = self._original_path(key)
        if not os.path.isfile(path):
            return None
        self._touch(key)
        return path

    def info(self, url: str) -> dict:
        """Return cached ``{mime, size, kind, duration, resolved_url}``."""
        entry = self._index.get(url_key(url))
        if not entry:
            return {}
        out: dict = {}
        if entry.get("mime"):
            out["mime"] = str(entry["mime"])
        if entry.get("size"):
            out["size"] = int(entry["size"])
        if entry.get("kind"):
            out["kind"] = str(entry["kind"])
        if entry.get("duration"):
            out["duration"] = float(entry["duration"])
        if entry.get("resolved_url"):
            out["resolved_url"] = str(entry["resolved_url"])
        return out

    def resolved_url(self, url: str) -> str:
        """Return the candidate URL that last downloaded *url*, if known."""
        entry = self._index.get(url_key(str(url or "")))
        if not entry:
            return ""
        return str(entry.get("resolved_url") or "")

    def _touch(self, key: str) -> None:
        entry = self._index.get(key)
        if entry is not None:
            entry["last_access"] = time.time()
            self._dirty = True

    def touch(self, url: str) -> None:
        self._touch(url_key(url))

    # ── Store ─────────────────────────────────────────────────────

    def store(self, url: str, original_bytes: bytes | None = None,
              thumb_bytes: bytes | None = None, mime: str = "",
              kind: str = "", duration: float = 0.0,
              resolved_url: str = "") -> str | None:
        """Persist originals/thumbnails for *url*; returns the written path."""
        try:
            os.makedirs(self._dir, exist_ok=True)
        except OSError as exc:
            logger.warning("Could not create media cache dir: %s", exc)
            return None
        key = url_key(url)
        entry = self._index.get(key) or {}
        entry["url"] = url
        if kind:
            entry["kind"] = kind
        if mime:
            entry["mime"] = mime
        if duration:
            entry["duration"] = float(duration)
        if resolved_url:
            entry["resolved_url"] = str(resolved_url)
        written = None
        if original_bytes is not None:
            path = self._original_path(key)
            with open(path, "wb") as fh:
                fh.write(original_bytes)
            entry["original"] = True
            entry["size"] = len(original_bytes)
            written = path
        if thumb_bytes is not None:
            if not valid_image_bytes(thumb_bytes):
                logger.warning("MEDIA[invalid] ignored corrupt thumbnail for %s",
                               url)
                thumb_bytes = None
                entry.pop("thumb", None)
                self._dirty = True
        if thumb_bytes is not None:
            path = self._thumb_path(key)
            with open(path, "wb") as fh:
                fh.write(thumb_bytes)
            forget_invalid(path)
            entry["thumb"] = True
            written = path
        entry["last_access"] = time.time()
        self._index[key] = entry
        self._dirty = True
        self._enforce_size()
        self._save_index()
        return written

    # ── Eviction ──────────────────────────────────────────────────

    def total_bytes(self) -> int:
        return sum(self._entry_size(key) for key in self._index)

    def clear(self) -> int:
        """Remove every cached preview and its index (returns the row count)."""
        removed = len(self._index)
        for key in list(self._index):
            self._delete_entry(key)
        try:
            for name in os.listdir(self._dir):
                if name == "index.json":
                    continue
                path = os.path.join(self._dir, name)
                if os.path.isfile(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
        except OSError:
            pass
        try:
            os.remove(self._index_file)
        except OSError:
            pass
        self._dirty = False
        return removed

    def prune(self) -> int:
        """Drop entries unused longer than the TTL and enforce the size cap."""
        removed = 0
        if self._ttl > 0:
            now = time.time()
            for key, entry in list(self._index.items()):
                try:
                    last = float(entry.get("last_access") or 0)
                except (TypeError, ValueError):
                    last = 0.0
                if now - last > self._ttl:
                    self._delete_entry(key)
                    removed += 1
        removed += self._enforce_size()
        self._dirty = True
        self._save_index()
        return removed

    def _enforce_size(self) -> int:
        if self._max_bytes <= 0:
            return 0
        total = self.total_bytes()
        if total <= self._max_bytes:
            return 0
        removed = 0
        for key, entry in sorted(
                self._index.items(),
                key=lambda kv: float(kv[1].get("last_access") or 0)):
            if total <= self._max_bytes:
                break
            total -= self._entry_size(key)
            self._delete_entry(key)
            removed += 1
        if removed:
            self._dirty = True
        return removed
