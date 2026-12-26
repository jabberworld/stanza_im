"""Offscreen tests for opening a vCard photo in the media viewer.

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_vcard_photo.py
"""
import asyncio
import os
import sys
import tempfile

_SCRATCH = tempfile.mkdtemp(prefix="stanza_vcard_photo_")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtTest import QTest

from stanza_im.i18n import load as i18n_load, tr
from stanza_im.include.media import MediaCache
from stanza_im.ui.media_preview import MediaPreviewService
from stanza_im.ui.media_viewer import MediaViewer
from stanza_im.ui.main_window import MainWindow
from stanza_im.ui.vcard_dialog import VCardInfoDialog

i18n_load("en")
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


def _image(path, color="#336699", size=(640, 480)):
    pix = QtGui.QPixmap(*size)
    pix.fill(QtGui.QColor(color))
    assert pix.save(path, "PNG")
    return path


photo = _image(os.path.join(_SCRATCH, "photo.png"))
other_photo = _image(os.path.join(_SCRATCH, "other.png"), "#cc3366",
                     (320, 240))
file_url = QtCore.QUrl.fromLocalFile(photo).toString()
missing = os.path.join(_SCRATCH, "missing.png")
missing_url = QtCore.QUrl.fromLocalFile(missing).toString()

# 1. The vCard header photo is clickable and emits its local original path.
dlg = VCardInfoDialog("bob@example.com", {
    "jid": "bob@example.com", "fn": "Bob", "avatar_path": photo})
clicked = []
dlg.photo_requested.connect(clicked.append)
dlg.show()
app.processEvents()
label = dlg._photo_label
check("a vCard photo with a cached original is clickable",
      label._clickable
      and label.toolTip() == tr("vcard_open_photo")
      and label.cursor().shape() == QtCore.Qt.CursorShape.PointingHandCursor)
QTest.mouseClick(label, QtCore.Qt.MouseButton.LeftButton,
                 QtCore.Qt.KeyboardModifier.NoModifier,
                 label.rect().center())
app.processEvents()
check("clicking the vCard photo emits the original file path",
      clicked == [photo])

clicked.clear()
label.setFocus()
QTest.keyClick(label, QtCore.Qt.Key.Key_Return)
app.processEvents()
check("Enter on the focused photo opens it too", clicked == [photo])

# 2. In-place refresh changes the target and removes the click on no photo.
clicked.clear()
dlg.update_card({"jid": "bob@example.com", "fn": "Bob",
                 "avatar_path": other_photo})
app.processEvents()
QTest.mouseClick(label, QtCore.Qt.MouseButton.LeftButton,
                 QtCore.Qt.KeyboardModifier.NoModifier,
                 label.rect().center())
app.processEvents()
check("update_card retargets the photo click in place",
      clicked == [other_photo])
clicked.clear()
dlg.update_card({"jid": "bob@example.com", "fn": "Bob"})
app.processEvents()
check("a card without a photo is not clickable",
      not label._clickable and not label.toolTip()
      and label.cursor().shape() == QtCore.Qt.CursorShape.ArrowCursor)
QTest.mouseClick(label, QtCore.Qt.MouseButton.LeftButton,
                 QtCore.Qt.KeyboardModifier.NoModifier,
                 label.rect().center())
app.processEvents()
check("clicking the placeholder emits nothing", not clicked)
dlg.close()
dlg.deleteLater()
app.processEvents()

# 3. MainWindow wires the dialog and converts the path to a file URL.
_mw_src = open(os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "stanza_im", "ui", "main_window.py"),
    encoding="utf-8").read()
check("the vCard dialog photo signal is wired in MainWindow",
      "dlg.photo_requested.connect(self._on_vcard_photo_requested)"
      in _mw_src)


class _MediaProbe:
    def __init__(self):
        self.calls = []

    def _on_media_view_requested(self, *args, **kwargs):
        self.calls.append((args, kwargs))


probe = _MediaProbe()
MainWindow._on_vcard_photo_requested(probe, photo)
check("MainWindow opens the photo as a local image source",
      probe.calls == [((file_url, "image"), {"local_source": True})])
probe.calls.clear()
MainWindow._on_vcard_photo_requested(probe, missing)
check("a missing vCard photo is ignored", not probe.calls)

# 4. MediaPreviewService resolves local files without HTTP or disk cache.
cache = MediaCache(os.path.join(_SCRATCH, "media"))
service = MediaPreviewService(cache)
check("ensure_original resolves a file URL",
      asyncio.run(service.ensure_original(file_url)) == photo)
check("ensure_original resolves an absolute local path",
      asyncio.run(service.ensure_original(photo)) == photo)
ready = []
service.ensure_original_async(file_url, ready.append,
                              lambda _exc: ready.append("error"))
check("ensure_original_async resolves a local file immediately",
      ready == [photo])
check("local sources do not populate the media cache",
      cache.total_bytes() == 0)
try:
    asyncio.run(service.ensure_original(missing_url))
    missing_raised = False
except FileNotFoundError:
    missing_raised = True
check("ensure_original rejects a missing local file", missing_raised)
failures = []
service.ensure_original_async(missing_url, lambda _p: None,
                              failures.append)
for _ in range(4):
    app.processEvents()
check("ensure_original_async reports a missing local file",
      len(failures) == 1 and isinstance(failures[0], FileNotFoundError))

# 5. A local image viewer shows the original and only offers Save As.
viewer = MediaViewer(file_url, "image", service, local_source=True)
viewer.resize(520, 420)
viewer.show()
for _ in range(6):
    app.processEvents()
    QTest.qWait(20)
check("the local viewer loads the original image at full decode size",
      not viewer._pixmap.isNull()
      and viewer._pixmap.width() == 640 and viewer._pixmap.height() == 480)
local_buttons = viewer._overlay.findChildren(QtWidgets.QToolButton)
check("a local image viewer keeps only Save as",
      len(local_buttons) == 1
      and local_buttons[0].toolTip() == tr("media_save"))
save_events = []
viewer.save_requested.connect(save_events.append)
local_buttons[0].click()
app.processEvents()
check("the local Save as action emits the file URL",
      save_events == [file_url])
viewer._set_zoom(2.0)
check("a local photo can be zoomed in the viewer",
      viewer._label.pixmap().width() > 640)
viewer.close()
viewer.deleteLater()
app.processEvents()

# 6. Remote images still show the full save/copy/share overlay.
class _StubService:
    def ensure_original_async(self, _url, _on_ready, _on_error=None):
        return


remote = MediaViewer("https://example.com/photo.png", "image",
                     _StubService())
remote_buttons = remote._overlay.findChildren(QtWidgets.QToolButton)
check("a remote image still has save, copy-link and share",
      len(remote_buttons) == 3)
remote.close()
remote.deleteLater()
app.processEvents()

# 7. A missing local image reports the viewer load failure.
bad_viewer = MediaViewer(missing_url, "image", service, local_source=True)
load_failures = []
bad_viewer.load_failed.connect(load_failures.append)
for _ in range(5):
    app.processEvents()
    QTest.qWait(10)
check("a missing local image reports load_failed",
      load_failures == [missing_url])
bad_viewer.close()
bad_viewer.deleteLater()
app.processEvents()

# 8. Saving a local photo copies its bytes to the selected destination.
dst = os.path.join(_SCRATCH, "saved-photo.png")
probe._media_service = service
asyncio.run(MainWindow._save_media_to(probe, file_url, dst))
check("Save as copies the original local photo bytes",
      os.path.isfile(dst)
      and open(dst, "rb").read() == open(photo, "rb").read())

print("FAILURES:", FAILURES if FAILURES else "none")
sys.exit(1 if FAILURES else 0)
