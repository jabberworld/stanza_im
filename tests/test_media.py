"""Offscreen smoke tests for media previews (kind/cache/markup/settings).

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_media.py
"""
import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_SCRATCH = tempfile.mkdtemp(prefix="stanza_media_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtCore, QtGui, QtWidgets

from stanza_im.i18n import load as i18n_load
from stanza_im.include import media as media_mod
from stanza_im.include import images as images_mod
from stanza_im.include.media import (MediaCache, media_candidate_urls,
                                      media_effective_url, media_kind,
                                      quote_http_url, strip_media_urls)
from stanza_im.include.utils import tokenize_urls, restore_url_tokens
from stanza_im.ui import chat_themes
from stanza_im.ui.chat_themes import ChatThemeFactory
from stanza_im.ui.media_preview import MediaPreviewService, mode_allows
from stanza_im.ui.media_meta import MediaMetadataService
from stanza_im.core.storage import Config
from stanza_im.core.client import message_media
from stanza_im.ui.media_viewer import MediaViewer
import stanza_im.ui.media_viewer as _mv_mod

i18n_load("en")
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


check("importing media_viewer does not import QtWebEngine",
      "PyQt6.QtWebEngineCore" not in sys.modules
      and "PyQt6.QtWebEngineWidgets" not in sys.modules)

class _EarlyStubService:
    def ensure_original_async(self, url, on_ready, on_error=None):
        return

_early_viewer = MediaViewer("https://h/p/photo.png", "image",
                            _EarlyStubService())
_early_viewer.close()
_early_viewer.deleteLater()
app.processEvents()
check("opening an image viewer does not import QtWebEngine",
      "PyQt6.QtWebEngineCore" not in sys.modules
      and "PyQt6.QtWebEngineWidgets" not in sys.modules)


def _png_bytes():
    return _png_size(6, 4)


def _png_size(width, height):
    image = QtGui.QImage(width, height, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtCore.Qt.GlobalColor.red)
    buf = QtCore.QBuffer()
    buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
    image.save(buf, "PNG")
    return bytes(buf.data())


def _webp_size(width, height):
    image = QtGui.QImage(width, height, QtGui.QImage.Format.Format_ARGB32)
    image.fill(QtGui.QColor("#336699"))
    buf = QtCore.QBuffer()
    buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
    image.save(buf, "WEBP")
    return bytes(buf.data())


def _image_size(raw):
    image = QtGui.QImage()
    image.loadFromData(raw)
    return image.width(), image.height()


_original_errors = []
_orig_cache = MediaCache(
    directory=os.path.join(_SCRATCH, "mediacache-original-error"),
    ttl_days=30, max_bytes=10 * 1024 * 1024)
_orig_svc = MediaPreviewService(_orig_cache)
_orig_svc._download_with_url = lambda _url: (_ for _ in ()).throw(
    RuntimeError("original download failed"))
_orig_svc.ensure_original_async(
    "https://h/v/broken.webm", lambda _path: None,
    lambda exc: _original_errors.append(str(exc)))
_orig_deadline = time.time() + 5
while not _original_errors and time.time() < _orig_deadline:
    app.processEvents()
    time.sleep(0.01)
check("ensure_original_async delivers the real download error",
      _original_errors == ["original download failed"])

# 1. kind detection -----------------------------------------------------------
check("default image limits are 5 MB chats / 2 MB conferences",
      Config.defaults().chat.image_limit_chat_mb == 5
      and Config.defaults().chat.image_limit_conference_mb == 2)
check("image ext", media_kind("https://h/p/photo.JPG?x=1") == "image")
check("audio ext", media_kind("https://h/a/song.mp3") == "audio")
check("video ext", media_kind("https://h/v/clip.webm#t=1") == "video")
check("non-media url", media_kind("https://h/doc/report.pdf") is None)
check("encoded name", media_kind("https://h/a/my%20photo.png") == "image")
_cyr = quote_http_url("https://h/a/Снимок.png")
check("non-ASCII URL paths are percent-encoded",
      "Снимок" not in _cyr and "%D0%A1" in _cyr)
check("existing percent escapes are preserved",
      quote_http_url("https://h/a/%D0%A1.png") == "https://h/a/%D0%A1.png")

# 2. mode gating --------------------------------------------------------------
check("none gates all", not any(mode_allows("none", k)
      for k in ("image", "audio", "video")))
check("images only", mode_allows("images", "image")
      and not mode_allows("images", "audio"))
check("images_audio", mode_allows("images_audio", "image")
      and mode_allows("images_audio", "audio")
      and not mode_allows("images_audio", "video"))
check("all allows all", all(mode_allows("all", k)
      for k in ("image", "audio", "video")))

# 3. cache store / lookup -----------------------------------------------------
cache_dir = os.path.join(_SCRATCH, "mediacache")
cache = MediaCache(directory=cache_dir, ttl_days=30, max_bytes=10 * 1024 * 1024)
url = "https://h/p/photo.png"
cache.store(url, original_bytes=b"ORIGINAL", thumb_bytes=_png_bytes(),
            kind="image")
check("thumb cached", cache.has_thumb(url))
check("thumb path exists", os.path.isfile(cache.thumb_path(url) or ""))
check("original path exists", os.path.isfile(cache.original_path(url) or ""))
corrupt_url = "https://h/p/corrupt-thumb.png"
cache.store(corrupt_url, thumb_bytes=_png_bytes(), kind="image")
corrupt_path = cache.thumb_path(corrupt_url)
with open(corrupt_path, "wb") as _fh:
    _fh.write(b"not-a-png")
check("a corrupt cached thumbnail is rejected and removed",
      cache.thumb_path(corrupt_url) is None
      and not os.path.isfile(corrupt_path))
cache.store("https://h/v/clip.mp4", thumb_bytes=_png_bytes(),
            kind="video", duration=12.5)
check("media duration is cached",
      cache.info("https://h/v/clip.mp4").get("duration") == 12.5)

try:
    import av  # noqa: F401 - optional calls extra
except ImportError:
    av = None
if av is not None:
    wav = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "resources", "sounds", "effects",
        "door_bell.wav")
    wav_url = "https://h/a/door_bell.wav"
    with open(wav, "rb") as handle:
        cache.store(wav_url, original_bytes=handle.read(), kind="audio")
    meta_service = MediaMetadataService(cache)
    meta_seen = []
    meta_service.meta_ready.connect(
        lambda url, duration, uri: meta_seen.append((url, duration, uri)))
    meta_service.request(wav_url, "audio")
    deadline = time.time() + 10
    while not meta_seen and time.time() < deadline:
        app.processEvents()
        time.sleep(0.05)
    check("audio duration is extracted in the background",
          bool(meta_seen) and meta_seen[0][1] > 0)

# 3b. preview downloads are concurrency-bounded -------------------------------
import asyncio
import threading


async def _concurrency_probe():
    probe_cache = MediaCache(
        directory=os.path.join(_SCRATCH, "mediacache-concurrency"),
        ttl_days=30, max_bytes=10 * 1024 * 1024)
    svc = MediaPreviewService(probe_cache)
    lock = threading.Lock()
    active = [0]
    peak = [0]
    done = []

    def _slow_download(url):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.05)
        with lock:
            active[0] -= 1
            done.append(url)
        return b"raw"

    svc._download_with_url = lambda url: (_slow_download(url), url)
    svc._make_thumb = lambda _raw: _png_bytes()
    for index in range(8):
        svc.request("https://h/p/concurrency-%d.png" % index)
    deadline = time.time() + 10
    while svc._pending and time.time() < deadline:
        await asyncio.sleep(0.02)
    return peak[0], len(done), len(svc._pending)


_peak, _done, _pending = asyncio.run(_concurrency_probe())
check("preview downloads are concurrency-bounded",
      _peak <= 2 and _done == 8 and _pending == 0)

# 4. TTL pruning --------------------------------------------------------------
old_url = "https://h/old.png"
cache.store(old_url, original_bytes=b"OLD", thumb_bytes=_png_bytes())
cache._ttl = 1.0  # 1 second
cache._index[media_mod.url_key(old_url)]["last_access"] = time.time() - 60
removed = cache.prune()
check("ttl prune removed stale", removed >= 1 and not cache.has_thumb(old_url))

# 5. size-cap LRU pruning -----------------------------------------------------
cache2 = MediaCache(directory=os.path.join(_SCRATCH, "mediacache2"),
                    ttl_days=30, max_bytes=1000000)
u_old = "https://h/a.png"
u_new = "https://h/b.png"
cache2.store(u_old, original_bytes=b"x" * 2000)
cache2.store(u_new, original_bytes=b"y" * 2000)
keys = {k: media_mod.url_key(u) for k, u in (("old", u_old), ("new", u_new))}
cache2._index[keys["old"]]["last_access"] = time.time() - 100
cache2._index[keys["new"]]["last_access"] = time.time()
cache2._max_bytes = 2500
cache2.prune()
check("size cap evicts LRU", not cache2.original_path(u_old)
      and cache2.original_path(u_new))

# 6. service markup -----------------------------------------------------------
service = MediaPreviewService(cache)
service.set_size(180)
service.set_mode("all")
img_html = service.markup(url)
check("image markup embed", img_html and "stanza:view:image/" in img_html
      and "data:image/png;base64," in img_html
      and 'width="180"' not in img_html
      and 'max-width:180px' in img_html and 'max-height:180px' in img_html
      and "width:auto;height:auto" in img_html)
check("landscape thumbnails keep their aspect ratio",
      _image_size(service._make_thumb(_png_size(600, 300))) == (180, 90))
check("portrait thumbnails keep their aspect ratio",
      _image_size(service._make_thumb(_png_size(300, 600))) == (90, 180))
_webp_raw = _webp_size(240, 120)
check("WebP bytes are valid images",
      images_mod.is_webp_bytes(_webp_raw)
      and images_mod.valid_image_bytes(_webp_raw))
check("WebP thumbnails are generated as PNG",
      _image_size(service._make_thumb(_webp_raw)) == (180, 90))
_webp_image = images_mod.decode_image_bytes(_webp_raw)
check("decode_image_bytes handles WebP", not _webp_image.isNull()
      and (_webp_image.width(), _webp_image.height()) == (240, 120))
try:
    import av as _av_check  # noqa: F401 - optional calls extra
except ImportError:
    _av_check = None
if _av_check is not None:
    _webp_fallback = images_mod._decode_webp_pyav(_webp_raw)
    check("PyAV decodes WebP when the Qt plugin is unavailable",
          _webp_fallback is not None and not _webp_fallback.isNull()
          and (_webp_fallback.width(), _webp_fallback.height()) == (240, 120))
audio_html = service.markup("https://h/a/song.mp3")
check("audio markup", audio_html and "<audio" in audio_html
      and 'data-media-url="https://h/a/song.mp3"' in audio_html)
video_html = service.markup("https://h/v/clip.mp4")
check("video markup", video_html and "<video" in video_html
      and "stanza:view:video/" in video_html)
check("inline video wrapped in .stanza-media-video",
      'class="stanza-media stanza-media-video"' in video_html)
check("inline video keeps native controls",
      "<video controls" in video_html)
check("a cached video frame becomes the poster",
      'poster="data:image/png;base64,' in video_html)
_bad_url = "https://h/a/missing-preview.png"
service._remember_failure(_bad_url)
service.request(_bad_url)
check("a failed preview URL is not re-queued",
      _bad_url not in service._pending)

# A broken SIMS source URL may have a working OOB/body URL on the same file.
fallback_service = MediaPreviewService(cache)
_primary = "https://h/p/primary.jpg"
_fallback = "https://h/p/fallback.jpg"
fallback_calls = []
fallback_service.register_media(
    {"url": _primary, "fallback_urls": [_fallback]})


def _fallback_download(url):
    fallback_calls.append(url)
    if url == _primary:
        raise OSError("404")
    return _png_bytes(), True


fallback_service._download_one = _fallback_download
check("a broken primary URL retries the OOB/body fallback",
      bool(fallback_service._download(_primary))
      and fallback_calls == [_primary, _fallback])
check("the working fallback URL is remembered as resolved",
      fallback_service.resolved_url(_primary) == _fallback
      and media_effective_url(
          {"url": _primary, "resolved_url": _fallback}) == _fallback)

_resolved_cache = MediaCache(
    directory=os.path.join(_SCRATCH, "mediacache-resolved"),
    ttl_days=30, max_bytes=10 * 1024 * 1024)
_resolved_cache.store(_primary, original_bytes=b"WEBP", thumb_bytes=_png_bytes(),
                      kind="image", resolved_url=_fallback)
_resolved_loaded = MediaCache(
    directory=os.path.join(_SCRATCH, "mediacache-resolved"),
    ttl_days=30, max_bytes=10 * 1024 * 1024)
check("the resolved URL persists in the media cache index",
      _resolved_loaded.info(_primary).get("resolved_url") == _fallback
      and MediaPreviewService(_resolved_loaded).resolved_url(_primary)
      == _fallback)
check("media candidate URLs list primary, resolved and fallback once",
      media_candidate_urls({
          "url": _primary, "resolved_url": _fallback,
          "fallback_urls": [_fallback, "https://h/p/third.jpg"]})
      == [_primary, _fallback, "https://h/p/third.jpg"])
_stripped_media_body = strip_media_urls(
    "подпись %s и %s хвост" % (_primary, _fallback),
    {"url": _primary, "fallback_urls": [_fallback]})
check("strip_media_urls removes all media candidates and keeps captions",
      _primary not in _stripped_media_body
      and _fallback not in _stripped_media_body
      and "подпись" in _stripped_media_body
      and "хвост" in _stripped_media_body)

_legacy_cache = MediaCache(
    directory=os.path.join(_SCRATCH, "mediacache-legacy"),
    ttl_days=30, max_bytes=10 * 1024 * 1024)
_legacy_cache.store(_primary, original_bytes=b"OLD", thumb_bytes=_png_bytes(),
                    kind="image")
_legacy_service = MediaPreviewService(_legacy_cache)
_legacy_requests = []
_legacy_service.request = (
    lambda url, force=False: _legacy_requests.append((url, force)))
_legacy_media = {"url": _primary, "fallback_urls": [_fallback],
                 "media_type": "image/jpeg"}
_legacy_service.register_media(_legacy_media)
_legacy_service.register_media(_legacy_media)
check("a legacy cached fallback entry is revalidated once",
      _legacy_requests == [(_primary, True)])

fallback_calls.clear()
fallback_service.register_media({
    "url": _primary, "fallback_urls": [_fallback],
    "hashes": {"sha-256": "not-the-fallback-hash"}})


def _bad_fallback_download(url):
    fallback_calls.append(url)
    if url == _primary:
        raise OSError("404")
    return _png_bytes(), False


fallback_service._download_one = _bad_fallback_download
_fallback_failed = False
try:
    fallback_service._download(_primary)
except Exception:
    _fallback_failed = True
check("a fallback with a mismatching hash is rejected",
      _fallback_failed and fallback_calls == [_primary, _fallback])

# A SIMS message keeps its source URL primary but exposes the OOB/body URL.
import xml.etree.ElementTree as ET  # noqa: E402

_sims_xml = ET.fromstring(
    '<message xmlns="jabber:client">'
    '<body>https://h/p/fallback.jpg</body>'
    '<reference xmlns="urn:xmpp:reference:0" type="data">'
    '<media-sharing xmlns="urn:xmpp:sims:1"><sources>'
    '<reference xmlns="urn:xmpp:reference:0" type="data" '
    'uri="https://h/p/primary.jpg"/>'
    '</sources><file xmlns="urn:xmpp:jingle:apps:file-transfer:5">'
    '<media-type>image/jpeg</media-type><name>x.jpg</name><size>1</size>'
    '</file></media-sharing></reference>'
    '<x xmlns="jabber:x:oob"><url>https://h/p/fallback.jpg</url></x>'
    '</message>')


class _SimsMsg:
    def __init__(self, xml):
        self.xml = xml

    def get(self, _key, _default=None):
        return None


_sims_media = message_media(_SimsMsg(_sims_xml)) or {}
check("SIMS keeps its source URL and records the OOB/body fallback",
      _sims_media.get("url") == _primary
      and _sims_media.get("fallback_urls") == [_fallback])
_media_factory = ChatThemeFactory()
_media_body_text, _primary_visible = _media_factory._media_body(
    "подпись %s" % _fallback,
    {"url": _primary, "fallback_urls": [_fallback]})
check("WebEngine media body hides the fallback URL behind the card",
      _primary_visible is False
      and _fallback not in _media_body_text
      and "подпись" in _media_body_text)
_both_body, _both_primary = _media_factory._media_body(
    "%s и %s" % (_primary, _fallback),
    {"url": _primary, "fallback_urls": [_fallback]})
check("WebEngine keeps one preview URL when both candidates are in the body",
      _both_primary is True
      and _primary in _both_body
      and _fallback not in _both_body)

# Inline-video click handling: the class is on the wrapper, so the JS branch
# must look the video up from .stanza-media-video (regression: it used
# ``video.stanza-media``, which never matched).
_cv_src = open(os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "stanza_im", "ui", "chat_view.py"),
    encoding="utf-8").read()
check("action JS matches the video wrapper", ".stanza-media-video" in _cv_src)
check("action JS toggles play/pause",
      "vid.paused" in _cv_src and "vid.play()" in _cv_src)
check("an undecodable video falls back to the thumbnail card",
      "stanzaVideoFallback" in _cv_src and "videoWidth" in _cv_src
      and "loadedmetadata" in _cv_src)
check("the fallback preview updates its video poster",
      "vid.poster = " in _cv_src and "data-media-url" in _cv_src)
check("action JS relays fullscreen", "__stanzaMediaFsRef" in _cv_src)
check("action JS defers the inline toggle and cancels it on dblclick",
      "__stanzaVideoClickTimer" in _cv_src
      and "clearTimeout(window.__stanzaVideoClickTimer)" in _cv_src
      and "addEventListener('dblclick'" in _cv_src)
service.set_mode("none")
check("none mode -> no markup", service.markup(url) is None)
service.set_mode("images")
check("images mode gates audio", service.markup("https://h/a/song.mp3") is None)
service.request = lambda _u: None
placeholder = service.markup("https://h/p/uncached.png")
check("uncached image placeholder", placeholder
      and "stanza-media-loading" in placeholder
      and "data:image/png;base64," not in placeholder
      and 'max-width:180px' in placeholder
      and 'max-height:180px' in placeholder)
_fetch_calls = []
service.request = lambda u: _fetch_calls.append(u)
_no_fetch = service.markup("https://h/p/qml-only.png", fetch=False)
check("fetch=False returns markup without starting a download",
      bool(_no_fetch) and _fetch_calls == [])
service.markup("https://h/p/qml-only.png", fetch=True)
check("fetch=True still starts the download",
      _fetch_calls == ["https://h/p/qml-only.png"])

# Per-chat image limit: known oversized images are gated; unknown sizes load.
_gated = service.markup("https://h/p/large.png",
                        {"size": 6 * 1024 * 1024, "width": 800,
                         "height": 600}, limit_mb=5)
check("an oversized image is gated without downloading",
      _gated and "stanza-media-gated" in _gated
      and "stanza:image-load/" in _gated
      and 'style="width:180px;height:135px"' in _gated)
_allowed = service.markup("https://h/p/small.png",
                          {"size": 4 * 1024 * 1024}, limit_mb=5)
check("an image under the limit is not gated",
      _allowed and "stanza-media-gated" not in _allowed)
_unknown = service.markup("https://h/p/unknown.png", limit_mb=1)
check("an image with an unknown size is allowed",
      _unknown and "stanza-media-gated" not in _unknown)

# 7. theme integration --------------------------------------------------------
factory = ChatThemeFactory()
factory.set_message_styling(False)
factory.set_media_preview(service, "images", 180)
html = factory.render_message("Bob", f"look {url}", "12:00:00", "incoming")
check("theme embeds preview", "stanza-media" in html and "<img" in html)
factory.set_media_preview(service, "images", 180, 1)
gated_html = factory.render_message(
    "Bob", "", "12:00:00", "incoming",
    media={"url": "https://h/p/big.png", "size": 2 * 1024 * 1024,
           "width": 800, "height": 600})
check("theme applies the per-chat image limit",
      "stanza-media-gated" in gated_html)
factory.set_media_preview(service, "none", 180)
plain = factory.render_message("Bob", f"look {url}", "12:00:00", "incoming")
check("theme plain link when off", 'stanza-media' not in plain
      and f'<a href="{url}">' in plain)

# 7b. startup wiring: the factory pushes the mode into the service ------------
#     (regression: MainWindow passed the mode only to the factory, so the
#      service kept its "images" default and dropped audio/video embeds)
startup_svc = MediaPreviewService(cache)
startup_factory = ChatThemeFactory()
startup_factory.set_message_styling(False)
startup_factory.set_media_preview(startup_svc, "all", 180)
check("startup service mode synced", startup_svc.mode == "all")
mp3_html = startup_factory.render_message(
    "Bob", "https://h/a/song.mp3", "12:00:00", "incoming")
check("startup audio embed", "<audio" in mp3_html)
mp4_html = startup_factory.render_message(
    "Bob", "https://h/v/clip.mp4", "12:00:00", "incoming")
check("startup video embed", "<video" in mp4_html)

# 7c. a URL query string is HTML-escaped exactly once -------------------------
q_url = "https://h/a/song.mp3?token=abc&x=1"
q_html = startup_factory.render_message("Bob", q_url, "12:00:00", "incoming")
check("query '&' single-escaped", "&amp;amp;" not in q_html
      and "?token=abc&amp;x=1" in q_html)

# 7d. thumbnail data-URI cache is bounded (LRU by bytes) ---------------------
from stanza_im.ui import media_preview as media_preview_mod

thumb_svc = MediaPreviewService(cache)
saved_thumb_budget = media_preview_mod._THUMB_CACHE_BYTES
media_preview_mod._THUMB_CACHE_BYTES = 40
try:
    for i in range(10):
        thumb_svc._remember_thumb("u%d" % i, "x" * 10)
    check("thumbnail cache respects the byte budget",
          thumb_svc._thumb_bytes <= media_preview_mod._THUMB_CACHE_BYTES)
    check("thumbnail cache evicts the oldest",
          "u9" in thumb_svc._thumb_uris and "u0" not in thumb_svc._thumb_uris)
finally:
    media_preview_mod._THUMB_CACHE_BYTES = saved_thumb_budget

# 7e. per-tab in-memory bounds (history / status lines / DOM) ----------------
from stanza_im.ui.chat_widget import ChatWidget, _STATUS_MAX
from stanza_im.ui import chat_widget as chat_widget_mod

tab = ChatWidget("bounds@example.com", "Bounds", ChatThemeFactory())
for i in range(_STATUS_MAX + 50):
    tab.add_status("s%d" % i, "12:00:00")
check("status lines bounded", len(tab._status_lines) == _STATUS_MAX)

tab._window_size = 50
hist_cap = max(chat_widget_mod._HISTORY_MAX, 50 * 10)
tab._messages = [
    {"sender": "A", "body": "m%d" % i, "direction": "incoming",
     "timestamp": "2026-01-01T00:00:00", "id": i}
    for i in range(hist_cap + 200)]
tab._merge_live_history()
check("history window bounded", len(tab._history) <= hist_cap)
tab.detach()

_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_cv_src = open(os.path.join(_root, "stanza_im", "ui", "chat_view.py"),
               encoding="utf-8").read()
check("DOM message cap present",
      "_MAX_DOM_MESSAGES" in _cv_src and "removeChild" in _cv_src)

_mw_src = open(os.path.join(_root, "stanza_im", "ui", "main_window.py"),
               encoding="utf-8").read()
check("media cache is pruned only via the timer",
      _mw_src.count("self._media_cache.prune()") == 1)
check("tile cache is created lazily",
      "_ensure_tile_cache" in _mw_src and "self._tile_cache = None" in _mw_src)

# 8. tokenize_urls media hook -------------------------------------------------
_tmp, anchors = tokenize_urls("see https://h/p/x.png now")
check("default anchor", anchors and anchors[0].startswith("<a href="))
_tmp, anchors2 = tokenize_urls("see https://h/p/x.png now",
                               lambda u: "<b>EMBED</b>")
check("media_render hook", anchors2 == ["<b>EMBED</b>"])

# 9. config defaults + roundtrip ---------------------------------------------
cfg = Config()
check("default media_preview", cfg.chat.media_preview == "images")
check("default preview size", cfg.appearance.media_preview_size == 200)
check("default cache days", cfg.appearance.media_cache_days == 30)
check("default cache mb", cfg.appearance.media_cache_mb == 128)
cfg.chat.media_preview = "all"
cfg.appearance.media_preview_size = 320
cfg.appearance.media_cache_days = 7
cfg.appearance.media_cache_mb = 64
cfg.save()
cfg2 = Config()
check("media settings persisted",
      cfg2.chat.media_preview == "all"
      and cfg2.appearance.media_preview_size == 320
      and cfg2.appearance.media_cache_days == 7
      and cfg2.appearance.media_cache_mb == 64)

# 10. preferences controls ----------------------------------------------------
from stanza_im.ui.preferences import PreferencesDialog
prefs_cfg = Config()
prefs_cfg.chat.media_preview = "images"
dlg = PreferencesDialog(prefs_cfg, ChatThemeFactory())
for key in ("media_preview", "media_preview_size",
            "media_cache_days", "media_cache_mb"):
    check(f"prefs control {key}", key in dlg._controls)
check("prefs media_preview default",
      dlg._controls["media_preview"].currentData() == "images")

# 10a. Devices tab self-test controls ----------------------------------------
check("devices mic test control present",
      getattr(dlg, "_mic_test_button", None) is not None
      and getattr(dlg, "_mic_level", None) is not None)
check("devices speaker/camera test controls present",
      getattr(dlg, "_speaker_test_button", None) is not None
      and getattr(dlg, "_camera_test_button", None) is not None)
check("device tests enabled without a call", not dlg._call_active()
      and dlg._mic_test_button.isEnabled())
dlg._stop_device_tests()

# 11. media click relay (Python side of the scroll-poll delivery) -------------
from urllib.parse import quote
from stanza_im.ui.chat_widget import ChatWidget

cw = ChatWidget("bob@example.com", "Bob", ChatThemeFactory())
events = []
cw.media_view_requested.connect(lambda u, k, fs: events.append((u, k, fs)))
target = "https://upload.example.com/get/a/photo.png"
cw._handle_media_view_uri("stanza:view:image/" + quote(target, safe=""))
check("media uri -> image viewer",
      events == [(target, "image", False)])
events.clear()
cw._on_media_open_requested(target, "video")
check("media context menu video", events == [(target, "video", False)])
events.clear()
cw._on_media_open_requested(target, "video_fs")
check("media context menu fullscreen", events == [(target, "video", True)])

# 12. navigation routing regression (WebEngine path; static check, the page
#     cannot be instantiated in this sandbox) --------------------------------
_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_src = open(os.path.join(_root, "stanza_im", "ui", "chat_view.py"),
            encoding="utf-8").read()
check("data: navigation allowed (setHtml page load)",
      'if scheme == "data"' not in _src)
check("reload retry guard present", "_LOAD_RETRY_LIMIT" in _src)

# 13. media viewer render + geometry ------------------------------------------
_mv_src = open(os.path.join(_root, "stanza_im", "ui", "media_viewer.py"),
               encoding="utf-8").read()
check("viewer defers initial image fit",
      "def showEvent" in _mv_src
      and "QtCore.QTimer.singleShot(0, self._fit_image)" in _mv_src)
check("viewer wires a WebChannel fullscreen bridge",
      "_VideoBridge" in _mv_src and "setWebChannel" in _mv_src
      and 'registerObject("bridge"' in _mv_src)
check("viewer matches viewer-fs by whole URL (not path)",
      "url.toString()" in _mv_src and "viewer-fs" in _mv_src)
check("viewer toggles play/pause on a single click",
      'addEventListener("click",clk)' in _mv_src
      and "v.paused" in _mv_src and "v.play()" in _mv_src)
check("viewer cancels the click toggle on a double click",
      "clearTimeout(clickTimer)" in _mv_src
      and "clickTimer=setTimeout" in _mv_src)
check("viewer reports dead media to the history manager",
      "load_failed" in _mv_src and "_fail_once" in _mv_src
      and 'addEventListener("error"' in _mv_src)
check("viewer retries an undecodable video with Qt Multimedia",
      "_try_multimedia_video" in _mv_src and "QVideoWidget" in _mv_src
      and "ensure_original_async" in _mv_src)
check("viewer detects audio-only HEVC metadata as unsupported video",
      'addEventListener("loadedmetadata",checkVideoTrack)' in _mv_src
      and "videoWidth<=0" in _mv_src and "checkVideoTrack" in _mv_src)
check("viewer queues an early video failure until the WebChannel is ready",
      "videoFailurePending" in _mv_src
      and "if(videoFailurePending&&window.bridge" in _mv_src)
check("viewer ignores duplicate WebEngine failures during fallback",
      "if self._video_error_shown or self._video_retry_started:" in _mv_src)
_fake_video_viewer = MediaViewer.__new__(MediaViewer)
_fake_video_viewer._url = "https://example.com/test.mp4"
_fake_video_viewer._video_error_shown = False
_fake_video_viewer._video_retry_started = False
_video_fallback_calls = []
_fake_video_viewer._try_multimedia_video = (
    lambda: _video_fallback_calls.append("fallback") or True)
_fake_video_viewer._show_video_error = (
    lambda **kwargs: _video_fallback_calls.append(kwargs))
MediaViewer._video_failed(_fake_video_viewer)
MediaViewer._video_failed(_fake_video_viewer)
check("viewer starts Qt Multimedia fallback once per failed video",
      _video_fallback_calls == ["fallback"])
check("viewer separates playback errors from missing files",
      "media_playback_failed" in _mv_src
      and "media_open_external" in _mv_src
      and "_show_video_error(missing=False)" in _mv_src)
check("viewer queues seeks until the media is seekable",
      "_video_pending_seek" in _mv_src and "isSeekable()" in _mv_src
      and "apply_pending_seek" in _mv_src)
check("viewer seeks on release and keyboard actions",
      "sliderReleased" in _mv_src and "actionTriggered" in _mv_src)

class _StubService:
    def ensure_original_async(self, url, on_ready, on_error=None):
        return


check("media_viewer config default", cfg.media_viewer.width == 900
      and cfg.media_viewer.height == 680)
geo_cfg = {"width": 700, "height": 500, "x": 50, "y": 40, "maximized": False}
v1 = MediaViewer("https://h/p/photo.png", "image", _StubService(),
                 geometry_cfg=geo_cfg)
_overlay = getattr(v1, "_overlay", None)
check("the media viewer floats save/copy/share buttons (no panel)",
      _overlay is not None
      and len(_overlay.findChildren(QtWidgets.QToolButton)) == 3
      and hasattr(v1, "save_requested") and hasattr(v1, "copy_requested")
      and hasattr(v1, "share_requested"))
v1.resize(700, 500)
v1.move(50, 40)
v1.save_geometry()
check("viewer geometry saved",
      geo_cfg["width"] == 700 and geo_cfg["height"] == 500
      and abs(geo_cfg["x"] - 50) <= 4 and abs(geo_cfg["y"] - 40) <= 4)

v2 = MediaViewer("https://h/p/photo.png", "image", _StubService(),
                 geometry_cfg=dict(geo_cfg))
g = v2.geometry()
check("viewer geometry restored",
      g.width() == 700 and g.height() == 500
      and abs(g.x() - 50) <= 4 and abs(g.y() - 40) <= 4)

closed = []
v3 = MediaViewer("https://h/p/photo.png", "image", _StubService(),
                 geometry_cfg=dict(geo_cfg))
v3.closed.connect(lambda: closed.append(True))
v3.close()
check("viewer closed signal", closed == [True])

# A viewer opened from a chat must hand focus back to that chat's composer.
class _FocusChat:
    def __init__(self):
        self.focused = 0

    def focus_input(self):
        self.focused += 1


class _FocusWindow:
    def __init__(self, chat):
        self.chat = chat

    def current_jid(self):
        return "room@conference.example"

    def get_chat(self, jid):
        return self.chat

    def activateWindow(self):
        return


from stanza_im.ui.main_window import MainWindow  # noqa: E402

_focus_chat = _FocusChat()
_focus_window = _FocusWindow(_focus_chat)
_focus_win = MainWindow.__new__(MainWindow)
_focus_win._unified = False
_focus_win._chat_window = _focus_window
_focus_win._raise_chat_area = lambda: None
MainWindow._restore_chat_input_focus(_focus_win)
check("closing a chat media viewer restores the composer focus",
      _focus_chat.focused == 1)
check("chat media view requests focus restoration",
      "restore_chat_focus=True" in _mw_src
      and "self._restore_chat_input_focus" in _mw_src
      and "_on_media_viewer_closed(v)" in _mw_src)

# Copy/share canonicalize the primary URL to the candidate that worked.
class _ResolvedServiceStub:
    def resolved_url(self, url):
        return _fallback if url == _primary else ""


class _ShareWindowStub:
    def media_for_url(self, url):
        if url in (_primary, _fallback):
            return {"url": _primary, "fallback_urls": [_fallback],
                    "name": "sticker.webp", "media_type": "image/webp"}
        return None


_copy_win = MainWindow.__new__(MainWindow)
_copy_win._media_service = _ResolvedServiceStub()
_copy_win._media_cache = None
_copy_win._chat_window = _ShareWindowStub()
QtWidgets.QApplication.clipboard().clear()
MainWindow._on_media_copy_requested(_copy_win, _primary)
check("copying a media link uses the resolved URL",
      QtWidgets.QApplication.clipboard().text() == _fallback)
check("shared media content uses the resolved URL",
      MainWindow._canonicalize_media_content(
          _copy_win, "look: %s" % _primary)
      == "look: %s" % _fallback)
_share_media = MainWindow._resolve_share_media(_copy_win, _fallback)
check("shared media metadata carries the working URL",
      bool(_share_media) and _share_media.get("url") == _fallback
      and "fallback_urls" not in _share_media)
_share_viewer = MediaViewer.__new__(MediaViewer)
_share_viewer._url = _primary
_share_viewer._service = _ResolvedServiceStub()
check("MediaViewer displays/copies the resolved URL",
      _share_viewer._display_url() == _fallback)

# 13b. Esc closes the media viewer -------------------------------------------
v4 = MediaViewer("https://h/p/photo.png", "image", _StubService())
_shortcuts = v4.findChildren(QtGui.QShortcut)
check("viewer has an Esc shortcut",
      any(s.key().toString() == "Esc" for s in _shortcuts))
check("Esc shortcut closes the viewer",
      "esc.activated.connect(self.close)" in _mv_src)
check("Esc no longer handled as fullscreen-only in keyPressEvent",
      "Key_Escape and self.isFullScreen()" not in _mv_src)

# 13c. Ctrl+wheel image zoom --------------------------------------------------
from stanza_im.ui.media_viewer import _ImageScroll

v4._pixmap = QtGui.QPixmap(100, 100)
v4._reset_zoom()
v4._on_zoom_step(1)
check("ctrl+wheel zooms in", v4._zoom > 1.0)
v4._on_zoom_step(-1)
check("ctrl+wheel zooms out", abs(v4._zoom - 1.0) < 1e-6)
v4._set_zoom(100.0)
check("zoom clamps at max", abs(v4._zoom - 8.0) < 1e-6)
v4._set_zoom(0.0)
check("zoom clamps at min", abs(v4._zoom - 0.1) < 1e-6)
v4._reset_zoom()
check("zoom resets to fit", abs(v4._zoom - 1.0) < 1e-6)
check("scroll area forwards Ctrl+wheel as a zoom step",
      hasattr(_ImageScroll, "zoom_step") and hasattr(_ImageScroll, "wheelEvent"))

# Fit downscales large images only; a small image stays at its original size,
# including on window resize and fullscreen (same viewport fit path).
fit_viewer = MediaViewer("https://h/p/photo.png", "image", _StubService())
fit_viewer.resize(700, 500)
fit_viewer.show()
app.processEvents()
fit_target = fit_viewer._scroll.viewport().size()
fit_viewer._zoom = 1.0
fit_viewer._pixmap = QtGui.QPixmap(120, 80)
fit_viewer._fit_image()
check("a small image keeps its original size in the viewer",
      fit_viewer._label.pixmap().size() == QtCore.QSize(120, 80)
      and fit_viewer._label.size() == QtCore.QSize(120, 80)
      and fit_target.width() > 120 and fit_target.height() > 80
      and fit_viewer._pannable() is False)
fit_viewer._set_zoom(2.0)
check("zooming a small image scales relative to its original size",
      fit_viewer._label.size() == QtCore.QSize(240, 160))
fit_viewer._set_zoom(8.0)
app.processEvents()
check("an enlarged small image becomes pannable",
      fit_viewer._label.size() == QtCore.QSize(960, 640)
      and fit_viewer._pannable() is True)
fit_viewer._reset_zoom()
check("reset returns a small image to its original size",
      fit_viewer._label.size() == QtCore.QSize(120, 80)
      and fit_viewer._pannable() is False)
fit_viewer.resize(360, 260)
app.processEvents()
check("resizing the viewer never upscales a small image",
      fit_viewer._label.size() == QtCore.QSize(120, 80))
fit_viewer._pixmap = QtGui.QPixmap(2400, 1600)
fit_viewer.resize(700, 500)
app.processEvents()
fit_large = fit_viewer._label.pixmap().size()
fit_viewer.resize(360, 260)
app.processEvents()
fit_small_window = fit_viewer._label.pixmap().size()
fit_viewer.resize(800, 600)
app.processEvents()
fit_large_window = fit_viewer._label.pixmap().size()
fit_viewer_target = fit_viewer._scroll.viewport().size()
check("a large image still scales down to fit the viewport",
      fit_large.width() <= fit_viewer_target.width() + 1
      and fit_large.height() <= fit_viewer_target.height() + 1
      and fit_large.width() < 2400 and fit_large.height() < 1600
      and abs(fit_large.width() * 1600
              - fit_large.height() * 2400) <= 2400 + 1600)
check("a large image follows viewer resizes without upscaling",
      fit_small_window.width() < fit_large.width()
      and fit_large_window.width() > fit_large.width()
      and fit_large_window.width() <= fit_viewer_target.width() + 1
      and fit_large_window.height() <= fit_viewer_target.height() + 1)
fit_viewer.close()
fit_viewer.deleteLater()
app.processEvents()

# 13d. drag-to-pan -----------------------------------------------------------
_hbar = v4._scroll.horizontalScrollBar()
_vbar = v4._scroll.verticalScrollBar()
_hbar.setRange(0, 300)
_hbar.setValue(150)
_vbar.setRange(0, 300)
_vbar.setValue(150)
check("viewer is pannable when zoomed past fit", v4._pannable() is True)
v4._begin_pan(QtCore.QPoint(100, 100))
v4._pan_to(QtCore.QPoint(120, 80))
check("drag moves the viewport", _hbar.value() == 130 and _vbar.value() == 170)
v4._pan_to(QtCore.QPoint(600, 600))
check("pan clamps to the scroll range", _hbar.value() == 0 and _vbar.value() == 0)
v4._end_pan()
_press = QtGui.QMouseEvent(
    QtCore.QEvent.Type.MouseButtonPress, QtCore.QPointF(10, 10),
    QtCore.QPointF(110, 110), QtCore.Qt.MouseButton.LeftButton,
    QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier)
_move = QtGui.QMouseEvent(
    QtCore.QEvent.Type.MouseMove, QtCore.QPointF(20, 20),
    QtCore.QPointF(130, 120), QtCore.Qt.MouseButton.NoButton,
    QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier)
_hbar.setValue(50)
_vbar.setValue(50)
check("press is consumed while pannable",
      v4.eventFilter(v4._label, _press) is True)
v4.eventFilter(v4._label, _move)
check("move event pans the viewport",
      _hbar.value() == 30 and _vbar.value() == 40)
v4._end_pan()
_hbar.setRange(0, 0)
_vbar.setRange(0, 0)
check("drag does nothing when the image fits", v4._pannable() is False)
check("press is not consumed when not pannable",
      v4.eventFilter(v4._label, _press) is False)

# The scheme check must fire for the URL Chromium actually delivers.  It is
# loaded only here, on the explicit video/WebEngine path.
if _mv_mod._ensure_webengine():
    _fired = []
    _page = _mv_mod._VideoPage(None, lambda: _fired.append(1))
    _allowed = _page.acceptNavigationRequest(
        QtCore.QUrl("stanza:viewer-fs"), None, True)
    check("viewer-fs navigation is denied and toggles fullscreen",
          _allowed is False and _fired == [1])
    _allowed2 = _page.acceptNavigationRequest(
        QtCore.QUrl("stanza://viewer-fs"), None, True)
    check("viewer-fs with an authority still denied",
          _allowed2 is False and _fired == [1, 1])

print("FAILURES:", FAILURES if FAILURES else "none")
sys.exit(1 if FAILURES else 0)
