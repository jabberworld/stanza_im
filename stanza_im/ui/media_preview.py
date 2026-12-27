"""Media preview service: markup generation and async thumbnail fetching.

The service decides, for a given URL and the configured *mode*, whether to
replace its plain link with an embedded preview (image) or player (audio /
video).  Image originals are downloaded in a worker thread, resized to the
configured preview size and cached on disk; the resulting PNG is handed to the
chat page as a data-URI (no local-file access needed).
"""
from __future__ import annotations

import asyncio
import base64
import html
import logging
import os
import time
from urllib.parse import quote

from PyQt6 import QtCore, QtGui

from stanza_im.i18n import tr
from stanza_im.include import media as media_mod
from stanza_im.include.images import (decode_image_bytes, is_webp_bytes,
                                      valid_image_bytes, valid_image_file)

logger = logging.getLogger(__name__)

MODES = ("none", "images", "images_audio", "all")

_THUMB_CACHE_BYTES = 16 << 20   # in-memory thumbnail data-URI LRU budget
_FAILED_TTL_S = 600.0            # do not retry a dead URL for 10 minutes
_DOWNLOAD_TIMEOUT_S = 15.0       # a preview must not pin a worker for 30 s
_PREVIEW_CONCURRENCY = 2         # active download+decode jobs at once
_MAX_PREVIEW_PIXELS = 40_000_000  # reject absurd originals before decoding

__all__ = ["MODES", "mode_allows", "MediaPreviewService"]


def mode_allows(mode: str, kind: str) -> bool:
    """Return True when *kind* should be previewed under *mode*."""
    if mode == "all":
        return kind in ("image", "audio", "video")
    if mode == "images_audio":
        return kind in ("image", "audio")
    if mode == "images":
        return kind == "image"
    return False


class MediaPreviewService(QtCore.QObject):
    """Owns the preview policy, the download/thumbnail workers and the cache."""

    thumbnail_ready = QtCore.pyqtSignal(str, str)  # url, png data-URI
    failed = QtCore.pyqtSignal(str)                # url
    image_gated = QtCore.pyqtSignal(str, int, int) # url, width, height
    hash_mismatch = QtCore.pyqtSignal(str, str)    # url, algo
    _original_ready = QtCore.pyqtSignal(object, str)
    _original_failed = QtCore.pyqtSignal(object, object)

    MAX_DOWNLOAD = 64 * 1024 * 1024
    _UA = "StanzaIM/1.0 (media preview)"

    def __init__(self, cache: media_mod.MediaCache, parent=None):
        super().__init__(parent)
        self._cache = cache
        self._mode = "images"
        self._size = 200
        self._pending: set[str] = set()
        self._failed: dict[str, float] = {}
        self._video_pending: set[str] = set()
        self._meta_service = None
        self._thumb_uris: dict[str, str] = {}
        self._thumb_bytes = 0
        self._hashes: dict[str, dict[str, str]] = {}
        self._media_info: dict[str, dict] = {}
        self._media_info_order: list[str] = []
        self._MAX_MEDIA_INFO = 1000
        self._reported_mismatch: set[tuple[str, str]] = set()
        # Primary media URL -> alternate OOB/body URLs.  A bridge may publish
        # a broken SIMS source while the OOB/body URL still points at the same
        # file; the alternates are tried only when the primary fails.
        self._fallbacks: dict[str, list[str]] = {}
        self._fallback_order: list[str] = []
        self._MAX_FALLBACKS = 500
        self._resolved: dict[str, str] = {}
        self._legacy_resolution_tried: set[str] = set()
        self._preview_sem = None
        self._preview_loop = None
        self._original_ready.connect(self._deliver_original_ready)
        self._original_failed.connect(self._deliver_original_failed)

    # ── Policy ────────────────────────────────────────────────────

    def set_mode(self, mode: str) -> None:
        self._mode = mode if mode in MODES else "images"

    def clear_memory(self) -> None:
        """Drop the in-memory thumbnail LRU (the disk cache was cleared)."""
        self._thumb_uris.clear()
        self._thumb_bytes = 0
        self._failed.clear()

    def _is_failed(self, url: str) -> bool:
        stamp = self._failed.get(url)
        if stamp is None:
            return False
        if time.monotonic() - stamp > _FAILED_TTL_S:
            self._failed.pop(url, None)
            return False
        return True

    def _remember_failure(self, url: str) -> None:
        if url:
            self._failed[url] = time.monotonic()

    def set_size(self, size) -> None:
        try:
            size = int(size or 200)
        except (TypeError, ValueError):
            size = 200
        self._size = max(32, min(1024, size))
        self._thumb_uris.clear()
        self._thumb_bytes = 0

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def size(self) -> int:
        return self._size

    @property
    def cache(self) -> media_mod.MediaCache:
        return self._cache

    def previewable(self, url: str, media: dict | None = None) -> str | None:
        kind = media_mod.media_kind(url, (media or {}).get("media_type"))
        if kind and mode_allows(self._mode, kind):
            return kind
        return None

    # ── Markup ────────────────────────────────────────────────────

    def cached_thumb_uri(self, url: str) -> str | None:
        uri = self._thumb_uris.get(url)
        if uri is not None:
            self._thumb_uris.pop(url)
            self._thumb_uris[url] = uri     # LRU refresh
            return uri
        path = self._cache.thumb_path(url)
        if not path:
            return None
        uri = self._file_data_uri(path)
        if uri:
            self._remember_thumb(url, uri)
        return uri

    def _remember_thumb(self, url: str, uri: str) -> None:
        """Cache a thumbnail data-URI under a bounded in-memory LRU."""
        old = self._thumb_uris.pop(url, None)
        if old is not None:
            self._thumb_bytes -= len(old)
        self._thumb_uris[url] = uri
        self._thumb_bytes += len(uri)
        while (self._thumb_bytes > _THUMB_CACHE_BYTES
               and len(self._thumb_uris) > 1):
            key, value = next(iter(self._thumb_uris.items()))
            self._thumb_uris.pop(key, None)
            self._thumb_bytes -= len(value)

    def markup(self, url: str, media: dict | None = None,
               limit_mb: int = 0, fetch: bool = True) -> str | None:
        """Return embed HTML for *url*, or ``None`` to keep the plain link.

        *media* is the XEP-0385 SIMS dict (announced media-type/dimensions),
        used to classify URLs with no useful extension.  *limit_mb* gates
        images whose announced/cached size exceeds the user limit.  With
        *fetch* false the markup is side-effect free: QML rows request their
        preview only when the row becomes visible.
        """
        if media:
            self.register_media(media)
        kind = self.previewable(url, media)
        if not kind:
            return None
        if kind == "image":
            size = int((media or {}).get("size", 0) or 0)
            if not size:
                size = int(self._cache.info(url).get("size", 0) or 0)
            try:
                limit = max(0, int(limit_mb or 0)) * 1024 * 1024
            except (TypeError, ValueError):
                limit = 0
            if limit and size > limit:
                return self._gated_markup(url, media)
        # Callers pass the already HTML-escaped body text, so undo that first
        # and escape exactly once below; otherwise a URL query would come out
        # as ``&amp;amp;`` and remote players would request a wrong address.
        url = html.unescape(url)
        data = html.escape(url, quote=True)
        enc = quote(url, safe="")
        if kind == "image":
            uri = self.cached_thumb_uri(url)
            if uri:
                return (
                    f'<a class="stanza-media stanza-media-image" '
                    f'href="stanza:view:image/{enc}" data-media-url="{data}">'
                    f'<img class="stanza-media-thumb" data-media-url="{data}" '
                    f'src="{uri}" '
                    f'style="max-width:{self._size}px;max-height:{self._size}px;'
                    f'width:auto;height:auto" alt=""></a>')
            if fetch:
                self.request(url)
            return (
                f'<a class="stanza-media stanza-media-image stanza-media-loading" '
                f'href="stanza:view:image/{enc}" data-media-url="{data}">'
                f'<img class="stanza-media-thumb" data-media-url="{data}" '
                f'width="{self._size}" '
                f'style="max-width:{self._size}px;max-height:{self._size}px" '
                f'alt=""></a>')
        if url.startswith("aesgcm://"):
            # Encrypted media can't be played inline (the browser can't read
            # the aesgcm: scheme); decrypt and open it in the viewer instead.
            return (
                f'<span class="stanza-media stanza-media-file">'
                f'<a class="stanza-media-open" href="stanza:view:{kind}/{enc}">'
                f'{html.escape(tr("media_open_viewer"))}</a></span>')
        if kind == "audio":
            return (
                f'<span class="stanza-media stanza-media-audio">'
                f'<audio controls preload="metadata" src="{data}" '
                f'data-media-url="{data}"></audio></span>')
        width = min(max(self._size, 160), 480)
        poster = self.cached_thumb_uri(url)
        if not poster:
            # The first frame is decoded by PyAV, which handles HEVC/H.265 even
            # when QtWebEngine cannot.  It becomes the poster (and the fallback
            # card when only the audio track is playable inline).
            if fetch:
                self.request_video(url)
            poster_attr = ""
        else:
            poster_attr = f' poster="{poster}"'
        return (
            f'<span class="stanza-media stanza-media-video">'
            f'<video controls preload="metadata" src="{data}" '
            f'data-media-url="{data}" width="{width}"{poster_attr}></video>'
            f'<a class="stanza-media-open" href="stanza:view:video/{enc}">'
            f'{html.escape(tr("media_open_viewer"))}</a></span>')

    def request_video(self, url: str) -> None:
        """Queue a PyAV first-frame thumbnail for a video URL."""
        if not url or url in self._video_pending:
            return
        self._video_pending.add(url)
        self._ensure_meta().request(url, "video")

    def _ensure_meta(self):
        if self._meta_service is None:
            from stanza_im.ui.media_meta import MediaMetadataService
            self._meta_service = MediaMetadataService(
                self._cache, downloader=self, parent=self)
            self._meta_service.meta_ready.connect(self._on_video_meta)
            self._meta_service.failed.connect(self._on_video_meta_failed)
        return self._meta_service

    def _on_video_meta(self, url: str, _duration: float, uri: str) -> None:
        self._video_pending.discard(url)
        if not uri:
            return
        self._remember_thumb(url, uri)
        self.thumbnail_ready.emit(url, uri)

    def _on_video_meta_failed(self, url: str) -> None:
        self._video_pending.discard(url)

    def _gated_markup(self, url: str, media: dict | None = None) -> str:
        """A fixed-size placeholder with an explicit load link."""
        width = int((media or {}).get("width", 0) or 0)
        height = int((media or {}).get("height", 0) or 0)
        if width <= 0 or height <= 0:
            width = self._size
            height = max(2, int(round(width * 3 / 4)))
        else:
            scale = min(1.0, self._size / float(width),
                        self._size / float(height))
            width = max(2, int(round(width * scale)))
            height = max(2, int(round(height * scale)))
        enc = quote(url, safe="")
        data = html.escape(url)
        label = html.escape(tr("media_load_image"))
        return (
            f'<span class="stanza-media stanza-media-image stanza-media-gated" '
            f'data-media-url="{data}" style="width:{width}px;height:{height}px">'
            f'<a class="stanza-media-load" href="stanza:image-load/{enc}">'
            f'{label}</a></span>')

    # ── Download / thumbnail ──────────────────────────────────────

    def request(self, url: str, force: bool = False) -> None:
        """Queue a thumbnail download for an image URL (idempotent)."""
        if not url:
            return
        candidates = self._candidate_urls(url)
        if force:
            for candidate in candidates:
                self._failed.pop(candidate, None)
        elif all(self._is_failed(candidate) for candidate in candidates):
            return
        if url in self._pending:
            return
        if not force and self._cache.has_thumb(url):
            return
        self._pending.add(url)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            loop.create_task(self._fetch(url))
        else:
            import threading
            threading.Thread(target=self._fetch_thread, args=(url,),
                             daemon=True).start()

    def _preview_semaphore(self):
        loop = asyncio.get_running_loop()
        if self._preview_sem is None or self._preview_loop is not loop:
            self._preview_sem = asyncio.Semaphore(_PREVIEW_CONCURRENCY)
            self._preview_loop = loop
        return self._preview_sem

    async def _fetch(self, url: str) -> None:
        try:
            async with self._preview_semaphore():
                try:
                    raw, resolved = await asyncio.to_thread(
                        self._download_with_url, url)
                except Exception as exc:  # noqa: BLE001
                    self._remember_failure(url)
                    logger.debug("media preview download failed for %s: %s",
                                 url, exc)
                    self.failed.emit(url)
                    return
                self._note_resolved(url, resolved)
                try:
                    thumb = await asyncio.to_thread(self._make_thumb, raw)
                except Exception as exc:  # noqa: BLE001
                    self._remember_failure(url)
                    logger.debug("media preview decode failed for %s: %s",
                                 url, exc)
                    self.failed.emit(url)
                    return
                if not valid_image_bytes(thumb):
                    raise RuntimeError("invalid generated thumbnail")
                self._cache.store(url, original_bytes=raw, thumb_bytes=thumb,
                                  kind="image", resolved_url=resolved)
            uri = self._data_uri(thumb)
            self._remember_thumb(url, uri)
            self.thumbnail_ready.emit(url, uri)
        except Exception as exc:  # noqa: BLE001 - reported via signal
            self._remember_failure(url)
            logger.debug("media preview failed for %s: %s", url, exc)
            self.failed.emit(url)
        finally:
            self._pending.discard(url)

    def _fetch_thread(self, url: str) -> None:
        try:
            try:
                raw, resolved = self._download_with_url(url)
            except Exception as exc:  # noqa: BLE001
                self._remember_failure(url)
                logger.debug("media preview download failed for %s: %s",
                             url, exc)
                QtCore.QTimer.singleShot(
                    0, lambda: self.failed.emit(url))
                return
            self._note_resolved(url, resolved)
            try:
                thumb = self._make_thumb(raw)
            except Exception as exc:  # noqa: BLE001
                self._remember_failure(url)
                logger.debug("media preview decode failed for %s: %s",
                             url, exc)
                QtCore.QTimer.singleShot(
                    0, lambda: self.failed.emit(url))
                return
            if not valid_image_bytes(thumb):
                raise RuntimeError("invalid generated thumbnail")
            self._cache.store(url, original_bytes=raw, thumb_bytes=thumb,
                              kind="image", resolved_url=resolved)
            uri = self._data_uri(thumb)
            self._remember_thumb(url, uri)
            QtCore.QTimer.singleShot(
                0, lambda: self.thumbnail_ready.emit(url, uri))
        except Exception as exc:  # noqa: BLE001
            self._remember_failure(url)
            logger.debug("media preview failed for %s: %s", url, exc)
            QtCore.QTimer.singleShot(0, lambda: self.failed.emit(url))
        finally:
            self._pending.discard(url)

    def _remember_media_info(self, url: str, media: dict) -> None:
        """Keep small file metadata for hash-mismatch diagnostic logs."""
        if not url:
            return
        info = self._media_info.get(url)
        if info is None:
            if len(self._media_info_order) >= self._MAX_MEDIA_INFO:
                old = self._media_info_order.pop(0)
                self._media_info.pop(old, None)
            info = {}
            self._media_info[url] = info
            self._media_info_order.append(url)
        for key in ("name", "size", "media_type"):
            value = media.get(key)
            if value not in (None, ""):
                info[key] = value

    def register_hashes(self, url: str, hashes: dict | None) -> None:
        """Remember the announced XEP-0300 hashes of *url* for verification."""
        if url and hashes:
            self._hashes[url] = dict(hashes)

    def register_media(self, media: dict | None) -> None:
        """Remember file metadata, hashes and fallback URLs for *media*."""
        media = media or {}
        primary = str(media.get("url") or "")
        if not primary:
            return
        self._remember_media_info(primary, media)
        hashes = media.get("hashes")
        if hashes:
            self._hashes[primary] = dict(hashes)
        fallbacks = []
        for value in media.get("fallback_urls") or []:
            url = str(value or "").strip()
            if url and url != primary and url not in fallbacks:
                fallbacks.append(url)
        for url in fallbacks:
            self._remember_media_info(url, media)
            if hashes:
                self._hashes.setdefault(url, dict(hashes))
        if not fallbacks:
            return
        if primary not in self._fallbacks:
            self._fallback_order.append(primary)
        self._fallbacks[primary] = fallbacks
        while len(self._fallback_order) > self._MAX_FALLBACKS:
            old = self._fallback_order.pop(0)
            self._fallbacks.pop(old, None)
        self._maybe_revalidate_legacy(primary, media)

    def _candidate_urls(self, url: str) -> list[str]:
        candidates = [url]
        for value in self._fallbacks.get(url, ()):
            candidate = str(value or "")
            if candidate and candidate not in candidates:
                candidates.append(candidate)
        return candidates

    def resolved_url(self, url: str) -> str:
        """Return the candidate URL that last downloaded *url*, if known."""
        url = str(url or "")
        if not url:
            return ""
        value = self._resolved.get(url)
        if value:
            return value
        try:
            value = self._cache.resolved_url(url) or ""
        except Exception:  # noqa: BLE001 - best effort lookup
            value = ""
        if value:
            self._resolved[url] = value
        return value

    def _note_resolved(self, url: str, candidate: str) -> None:
        if url and candidate:
            self._resolved[str(url)] = str(candidate)

    def _maybe_revalidate_legacy(self, url: str, media: dict) -> None:
        """Re-resolve old fallback cache entries that lack ``resolved_url``."""
        url = str(url or "")
        if not url or url in self._legacy_resolution_tried:
            return
        if self.resolved_url(url):
            return
        fallbacks = [str(value) for value in (media.get("fallback_urls") or [])
                     if str(value)]
        if not fallbacks:
            return
        if media_mod.media_kind(url, media.get("media_type")) != "image":
            return
        if not mode_allows(self._mode, "image"):
            return
        try:
            cached = bool(self._cache.has_thumb(url)
                          or self._cache.original_path(url))
        except Exception:  # noqa: BLE001
            cached = False
        if not cached:
            return
        self._legacy_resolution_tried.add(url)
        logger.debug("media legacy cache without resolved URL: %s", url)
        self.request(url, force=True)

    def _verify(self, url: str, raw: bytes) -> bool:
        """Verify announced hashes; return False when a mismatch was found."""
        expected = self._hashes.get(url)
        if not expected:
            return True
        mismatches = media_mod.verify_hash_details(raw, expected)
        info = self._media_info.get(url, {})
        for detail in mismatches:
            algo = detail["algo"]
            key = (url, algo)
            if key in self._reported_mismatch:
                continue
            self._reported_mismatch.add(key)
            logger.warning(
                "media hash mismatch url=%s file=%r media_type=%s "
                "declared_size=%s bytes=%d algo=%s "
                "expected_b64=%s actual_b64=%s "
                "expected_hex=%s actual_hex=%s",
                url, info.get("name") or media_mod.filename_from_url(url),
                info.get("media_type", ""), info.get("size", ""), len(raw),
                algo, detail["expected_b64"], detail["actual_b64"],
                detail["expected_hex"], detail["actual_hex"])
            self.hash_mismatch.emit(url, algo)
        return not mismatches

    def _download_one(self, url: str) -> tuple[bytes, bool]:
        if url.startswith("aesgcm://"):
            return self._download_aesgcm(url), True
        import urllib.request
        request_url = media_mod.quote_http_url(url)
        request = urllib.request.Request(request_url,
                                         headers={"User-Agent": self._UA})
        with urllib.request.urlopen(
                request, timeout=_DOWNLOAD_TIMEOUT_S) as response:
            length = response.headers.get("Content-Length")
            if length:
                try:
                    if int(length) > self.MAX_DOWNLOAD:
                        raise RuntimeError("file too large")
                except ValueError:
                    pass
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > self.MAX_DOWNLOAD:
                    raise RuntimeError("file too large")
                chunks.append(chunk)
            raw = b"".join(chunks)
        return raw, self._verify(url, raw)

    def _download_with_url(self, url: str) -> tuple[bytes, str]:
        last_exc = None
        for candidate in self._candidate_urls(url):
            try:
                raw, verified = self._download_one(candidate)
                if not verified and candidate != url:
                    logger.debug(
                        "media fallback hash mismatch for %s via %s",
                        url, candidate)
                    continue
                if candidate != url:
                    logger.debug("media fallback used for %s: %s",
                                 url, candidate)
                self._note_resolved(url, candidate)
                return raw, candidate
            except Exception as exc:  # noqa: BLE001 - try the next candidate
                last_exc = exc
                if candidate != url:
                    logger.debug("media fallback failed for %s via %s: %s",
                                 url, candidate, exc)
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("media download failed")

    def _download(self, url: str) -> bytes:
        raw, _resolved = self._download_with_url(url)
        return raw

    def _download_aesgcm(self, url: str) -> bytes:
        """Download an XEP-0454 ``aesgcm://`` file and decrypt it."""
        import io
        import urllib.request
        from urllib.parse import urlsplit
        from slixmpp.plugins.xep_0454 import XEP_0454
        parts = urlsplit(url)
        https = media_mod.quote_http_url(
            "https://" + parts.netloc + parts.path)
        request = urllib.request.Request(https,
                                         headers={"User-Agent": self._UA})
        with urllib.request.urlopen(
                request, timeout=_DOWNLOAD_TIMEOUT_S) as response:
            length = response.headers.get("Content-Length")
            if length:
                try:
                    if int(length) > self.MAX_DOWNLOAD:
                        raise RuntimeError("file too large")
                except ValueError:
                    pass
            ciphertext = response.read()
        return XEP_0454.decrypt(io.BytesIO(ciphertext), parts.fragment)

    def _make_thumb(self, raw: bytes) -> bytes:
        size = self._size
        buffer = QtCore.QBuffer()
        buffer.setData(QtCore.QByteArray(raw))
        buffer.open(QtCore.QIODevice.OpenModeFlag.ReadOnly)
        reader = QtGui.QImageReader(buffer)
        reader.setAutoTransform(True)
        source = reader.size()
        if source.isValid():
            if source.width() * source.height() > _MAX_PREVIEW_PIXELS:
                raise RuntimeError("image too large")
            if source.width() > size or source.height() > size:
                reader.setScaledSize(source.scaled(
                    size, size,
                    QtCore.Qt.AspectRatioMode.KeepAspectRatio))
        image = reader.read()
        if image.isNull():
            # Some readers/formats cannot scale during decode; fall back to a
            # guarded full decode.  WebP also has a PyAV fallback when the Qt
            # imageformat plugin is unavailable.
            image = decode_image_bytes(
                raw, max_pixels=_MAX_PREVIEW_PIXELS)
            if image.isNull():
                if is_webp_bytes(raw):
                    raise RuntimeError(
                        "unsupported image data (WebP decoder unavailable)")
                raise RuntimeError("unsupported image data")
            if image.width() * image.height() > _MAX_PREVIEW_PIXELS:
                raise RuntimeError("image too large")
            if image.width() > size or image.height() > size:
                image = image.scaled(
                    size, size,
                    QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                    QtCore.Qt.TransformationMode.SmoothTransformation)
        elif image.width() > size or image.height() > size:
            image = image.scaled(
                size, size,
                QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation)
        buf = QtCore.QBuffer()
        buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buf, "PNG"):
            raise RuntimeError("could not encode thumbnail")
        return bytes(buf.data())

    # ── Originals (viewer / "Save as...") ─────────────────────────

    @staticmethod
    def _local_file(url: str) -> tuple[bool, str]:
        """Return ``(is_local, existing_path)`` for a local file URL/path."""
        text = str(url or "").strip()
        if not text:
            return False, ""
        parsed = QtCore.QUrl(text)
        if parsed.scheme().lower() == "file":
            path = parsed.toLocalFile()
        elif not parsed.scheme() and os.path.isabs(text):
            path = text
        else:
            return False, ""
        return True, path if path and os.path.isfile(path) else ""

    async def ensure_original(self, url: str) -> str | None:
        local, path = self._local_file(url)
        if local:
            if not path:
                raise FileNotFoundError(url)
            return path
        path = self._cache.original_path(url)
        if path:
            return path
        raw, resolved = await asyncio.to_thread(self._download_with_url, url)
        self._note_resolved(url, resolved)
        return self._cache.store(url, original_bytes=raw,
                                 resolved_url=resolved)

    @QtCore.pyqtSlot(object, str)
    def _deliver_original_ready(self, callback, path: str) -> None:
        if callable(callback):
            try:
                callback(path)
            except Exception:  # noqa: BLE001 - a UI callback must not crash
                logger.debug("media original ready callback failed",
                             exc_info=True)

    @QtCore.pyqtSlot(object, object)
    def _deliver_original_failed(self, callback, error) -> None:
        if callable(callback):
            try:
                callback(error)
            except Exception:  # noqa: BLE001
                logger.debug("media original error callback failed",
                             exc_info=True)

    def ensure_original_async(self, url: str, on_ready, on_error=None) -> None:
        """Resolve the cached original without blocking the UI thread."""
        local, path = self._local_file(url)
        if local:
            if path:
                on_ready(path)
            elif on_error is not None:
                QtCore.QTimer.singleShot(
                    0, lambda: on_error(FileNotFoundError(url)))
            return
        path = self._cache.original_path(url)
        if path:
            on_ready(path)
            return

        def _work():
            try:
                raw, resolved_url = self._download_with_url(url)
                self._note_resolved(url, resolved_url)
                resolved_path = self._cache.store(
                    url, original_bytes=raw, resolved_url=resolved_url)
                if not resolved_path:
                    raise RuntimeError("could not cache media file")
                self._original_ready.emit(on_ready, resolved_path)
            except Exception as exc:  # noqa: BLE001
                if on_error is not None:
                    self._original_failed.emit(on_error, exc)

        import threading
        threading.Thread(target=_work, daemon=True).start()

    @staticmethod
    def _data_uri(raw: bytes) -> str:
        return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")

    @staticmethod
    def _file_data_uri(path: str) -> str | None:
        if not valid_image_file(path):
            return None
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except OSError:
            return None
        if not valid_image_bytes(raw):
            return None
        return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
