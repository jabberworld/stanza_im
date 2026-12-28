"""Offscreen tests for multi-image media items, inline thumbnails and gallery.

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_media_gallery.py
"""
import os
import shutil
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_SCRATCH = tempfile.mkdtemp(prefix="stanza_gallery_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtCore, QtGui, QtTest, QtWidgets

from stanza_im.i18n import load as i18n_load
from stanza_im.include.media import (MediaCache, extract_url_spans,
                                      media_fallback_urls,
                                      media_items_for_body)
from stanza_im.ui import chat_themes
from stanza_im.ui.chat_themes import ChatThemeFactory
from stanza_im.ui.media_preview import MediaPreviewService
from stanza_im.ui.media_viewer import MediaViewer

i18n_load("en")
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


check("url spans keep only the URL", extract_url_spans(
    "a https://h/x.png. b") == [("https://h/x.png", 2, 17)])

body3 = "look https://a/x.png https://b/y.jpg https://c/z.png end"
items3 = media_items_for_body(body3, None)
check("three body images become three ordered items", [
    item["url"] for item in items3
] == ["https://a/x.png", "https://b/y.jpg", "https://c/z.png"])
check("distinct body images keep their spans", [
    len(item["spans"]) for item in items3
] == [1, 1, 1] and [item["index"] for item in items3] == [0, 1, 2])

body_fb = "https://broken/a.png https://ok/a.png text"
check("same-file fallback stays attached to the primary", media_fallback_urls(
    {"url": "https://broken/a.png",
     "fallback_urls": ["https://ok/a.png"]}, body_fb) == [
         "https://ok/a.png"])
items_fb = media_items_for_body(
    body_fb, {"url": "https://broken/a.png", "kind": "image",
              "fallback_urls": ["https://ok/a.png"]})
check("fallback URL is not a duplicate gallery item", len(items_fb) == 1
      and items_fb[0]["url"] == "https://broken/a.png"
      and len(items_fb[0]["spans"]) == 2)

body_mix = ("https://broken/a.png https://other/b.png "
            "https://ok/a.png")
items_mix = media_items_for_body(
    body_mix, {"url": "https://broken/a.png", "kind": "image",
               "fallback_urls": ["https://ok/a.png"]})
check("separate images survive with a fallback primary", [
    item["url"] for item in items_mix
] == ["https://broken/a.png", "https://other/b.png"])

# ── WebEngine theme rendering ────────────────────────────────────
cache = MediaCache(os.path.join(_SCRATCH, "media"))
service = MediaPreviewService(cache)
service.set_mode("images")
service.request = lambda url, force=False: None      # no network in tests
factory = ChatThemeFactory()
factory.set_media_preview(service, "images", 200, 0)

single = factory.render_message(
    sender="A", body="look https://h/a.png please",
    timestamp="12:00:00", direction="incoming",
    gallery_ref="ref1")
check("single URL in text renders as an inline thumbnail",
      "stanza-inline-thumb" in single
      and "stanza:gallery:ref1/0" in single
      and "look " in single and " please" in single)
check("single inline image does not add a gallery block",
      "stanza-gallery" not in single)

multi = factory.render_message(
    sender="A", body="one https://h/a.png two https://h/b.jpg three",
    timestamp="12:00:00", direction="incoming",
    gallery_ref="ref2")
check("multiple URLs in text render numbered inline chips",
      multi.count("stanza-inline-chip") == 2
      and "stanza:gallery:ref2/0" in multi
      and "stanza:gallery:ref2/1" in multi
      and "one " in multi and " two " in multi)
check("multiple URLs also render a gallery below the text",
      "stanza-gallery" in multi
      and multi.count("stanza-gallery-item") == 2)
check("gallery cells carry 1-based hover numbers",
      'stanza-gallery-index">1</span>' in multi
      and 'stanza-gallery-index">2</span>' in multi
      and ".stanza-gallery-item:hover .stanza-gallery-index"
      in chat_themes._MEDIA_CSS
      and ".stanza-gallery-item:focus-within .stanza-gallery-index"
      in chat_themes._MEDIA_CSS)

only_images = factory.render_message(
    sender="A", body="https://h/a.png https://h/b.jpg",
    timestamp="12:00:00", direction="incoming", gallery_ref="ref3")
check("image-only message renders a gallery without inline chips",
      "stanza-gallery" in only_images
      and "stanza-inline-chip" not in only_images
      and only_images.count("stanza-gallery-item") == 2)

one_image = factory.render_message(
    sender="A", body="https://h/only.png",
    timestamp="12:00:00", direction="incoming", gallery_ref="ref4")
check("single image-only message keeps one preview card",
      "stanza-media" in one_image
      and "stanza-inline-chip" not in one_image
      and "stanza-gallery" not in one_image)

factory.set_media_preview(service, "none", 200, 0)
off = factory.render_message(
    sender="A", body="one https://h/a.png two https://h/b.jpg",
    timestamp="12:00:00", direction="incoming", gallery_ref="ref5")
check("media preview off keeps plain links",
      "stanza-inline-chip" not in off and "stanza-gallery" not in off
      and "https://h/a.png" in off and "https://h/b.jpg" in off)

# ── Viewer gallery navigation ────────────────────────────────────
img_dir = os.path.join(_SCRATCH, "img")
os.makedirs(img_dir, exist_ok=True)
paths = {}
for index, name in enumerate(("one.png", "two.png", "three.png")):
    image = QtGui.QImage(8 + index, 6, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(40 + index * 50, 80, 120))
    path = os.path.join(img_dir, name)
    image.save(path)
    paths[f"https://h/{name}"] = path


class _FakeService:
    def ensure_original_async(self, url, on_ready, on_error=None):
        path = paths.get(url)
        if path:
            on_ready(path)
        elif on_error:
            on_error(FileNotFoundError(url))

    def resolved_url(self, url):
        return url.replace("https://h/", "https://cdn/")

    def ensure_original(self, url):
        return paths[url]


gallery = [
    {"url": "https://h/one.png", "resolved_url": "https://cdn/one.png"},
    {"url": "https://h/two.png", "resolved_url": "https://cdn/two.png"},
    {"url": "https://h/three.png", "resolved_url": "https://cdn/three.png"},
]
viewer = MediaViewer("https://h/one.png", "image", _FakeService(),
                     gallery=gallery, gallery_index=1)
app.processEvents()
check("viewer opens on the gallery item at the requested index",
      viewer._gallery_index == 1
      and viewer._url == "https://h/two.png"
      and viewer._display_url() == "https://cdn/two.png")
check("viewer enables both arrows in the middle",
      viewer._gallery_prev.isEnabled() and viewer._gallery_next.isEnabled()
      and viewer._gallery_label.text() == "2 / 3")
_shortcuts = viewer._gallery_shortcuts
check("gallery installs window-level Left/Right shortcuts",
      set(_shortcuts) == {"left", "right"}
      and _shortcuts["left"].key() == QtGui.QKeySequence(
          QtCore.Qt.Key.Key_Left)
      and _shortcuts["right"].key() == QtGui.QKeySequence(
          QtCore.Qt.Key.Key_Right)
      and _shortcuts["left"].context()
      == QtCore.Qt.ShortcutContext.WindowShortcut
      and _shortcuts["right"].context()
      == QtCore.Qt.ShortcutContext.WindowShortcut)

viewer._step_gallery(1)
app.processEvents()
check("next moves to the last image and disables next",
      viewer._gallery_index == 2
      and viewer._url == "https://h/three.png"
      and viewer._display_url() == "https://cdn/three.png"
      and viewer._gallery_prev.isEnabled()
      and not viewer._gallery_next.isEnabled()
      and viewer._gallery_label.text() == "3 / 3")

viewer._step_gallery(1)
check("next at the edge is a no-op", viewer._gallery_index == 2)

key_event = QtGui.QKeyEvent(
    QtCore.QEvent.Type.KeyPress, QtCore.Qt.Key.Key_Left,
    QtCore.Qt.KeyboardModifier.NoModifier)
viewer.keyPressEvent(key_event)
app.processEvents()
check("Left key moves to the previous image",
      viewer._gallery_index == 1
      and viewer._url == "https://h/two.png")

viewer._set_zoom(2.0)
viewer._step_gallery(-1)
app.processEvents()
check("switching images resets zoom",
      viewer._gallery_index == 0 and abs(viewer._zoom - 1.0) < 1e-6)
check("previous at the first image is disabled",
      not viewer._gallery_prev.isEnabled()
      and viewer._gallery_next.isEnabled()
      and viewer._gallery_label.text() == "1 / 3")
_shortcuts["right"].activated.emit()
app.processEvents()
check("the Right shortcut moves to the next image",
      viewer._gallery_index == 1
      and viewer._url == "https://h/two.png")
_shortcuts["left"].activated.emit()
app.processEvents()
check("the Left shortcut moves to the previous image",
      viewer._gallery_index == 0
      and viewer._url == "https://h/one.png")

viewer.show()
app.processEvents()
viewer._focus_viewer()
app.processEvents()
check("the viewer focuses its image area for keyboard navigation",
      viewer.focusWidget() is viewer._scroll)

_single_viewer = MediaViewer("https://h/one.png", "image", _FakeService())
check("a single image viewer has no gallery arrow shortcuts",
      not _single_viewer._gallery_shortcuts)
_single_viewer.close()
_single_viewer.deleteLater()
viewer.close()
viewer.deleteLater()
app.processEvents()
if FAILURES:
    print("FAILURES:", FAILURES)
    shutil.rmtree(_SCRATCH, ignore_errors=True)
    sys.exit(1)
print("All tests passed")
shutil.rmtree(_SCRATCH, ignore_errors=True)
