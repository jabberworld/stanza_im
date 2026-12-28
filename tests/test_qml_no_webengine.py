"""Tests for the QML renderer disabling WebEngine everywhere (restart mode).

Run with:
    QT_QPA_PLATFORM=offscreen python3 tests/test_qml_no_webengine.py
"""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_SCRATCH = tempfile.mkdtemp(prefix="stanza_qml_no_webengine_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from PyQt6 import QtWidgets

from stanza_im.core.storage import Config
from stanza_im.i18n import (en as i18n_en, load as i18n_load, ru as i18n_ru,
                            uk as i18n_uk)
from stanza_im.include import constants
from stanza_im.ui import media_viewer

i18n_load("en")
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


check("WebEngine resolver allows the default WebEngine chat",
      constants.resolve_webengine_enabled("full", "webengine") is True)
check("QML renderer disables WebEngine in every web-engine mode",
      constants.resolve_webengine_enabled("full", "qml") is False
      and constants.resolve_webengine_enabled("no_preview", "qml") is False
      and constants.resolve_webengine_enabled("off", "qml") is False)
check("the off mode still disables the WebEngine renderer",
      constants.resolve_webengine_enabled("off", "webengine") is False)

from stanza_im.ui.main_window import MainWindow  # noqa: E402

cfg = Config.defaults()
cfg.chat.renderer = "qml"
cfg.chat.media_preview = "all"
cfg.performance.webengine_mode = "full"

_was_enabled = constants._WEBENGINE_ENABLED
try:
    constants.set_webengine_enabled(False)
    win = MainWindow.__new__(MainWindow)
    win._config = cfg
    win._chat_window = None
    win._active_chat_renderer = "qml"
    check("QML media previews do not depend on WebEngine",
          MainWindow._media_preview_mode(win) == "all")
    win._active_chat_renderer = "webengine"
    check("the WebEngine renderer with WebEngine off has no previews",
          MainWindow._media_preview_mode(win) == "none")
    win._active_chat_renderer = "qml"
    check("QML renderer is detected at startup",
          MainWindow._qml_renderer_active(win) is True)
finally:
    constants.set_webengine_enabled(_was_enabled)

# A renderer change in Preferences is saved for the next restart only.
cfg.chat.renderer = "qml"
win = MainWindow.__new__(MainWindow)
win._config = cfg
win._chat_window = None
win._active_chat_renderer = "webengine"
check("a live renderer change is not applied to new chat tabs",
      MainWindow._chat_options(win)["renderer"] == "webengine"
      and MainWindow._qml_renderer_active(win) is False)
cfg.chat.renderer = "webengine"
win._active_chat_renderer = "qml"
check("switching back to WebEngine also waits for a restart",
      MainWindow._chat_options(win)["renderer"] == "qml"
      and MainWindow._qml_renderer_active(win) is True)

# MediaViewer must not reuse a cached WebEngine module tuple after a switch.
_saved_modules = media_viewer._WEBENGINE_MODULES
try:
    media_viewer._WEBENGINE_MODULES = ("stale", "webengine", "modules")
    constants.set_webengine_enabled(False)
    check("MediaViewer checks availability before its module cache",
          media_viewer._ensure_webengine() is False)
    viewer = media_viewer.MediaViewer.__new__(media_viewer.MediaViewer)
    viewer._url = "https://example.com/clip.webm"
    fallback = []
    viewer._try_multimedia_video = (
        lambda: fallback.append("qtmm") or True)
    media_viewer.MediaViewer._build_video(viewer)
    check("QML/off video viewing goes straight to Qt Multimedia",
          fallback == ["qtmm"])
finally:
    media_viewer._WEBENGINE_MODULES = _saved_modules
    constants.set_webengine_enabled(_was_enabled)

_app_src = open(os.path.join(_ROOT, "stanza_im", "app.py"),
                encoding="utf-8").read()
check("app startup resolves WebEngine from the chat renderer",
      "constants.resolve_webengine_enabled" in _app_src
      and "use_webengine" in _app_src)
check("the renderer setting carries a restart hint",
      all("prefs_chat_renderer_tip" in mod.STRINGS
          and "prefs_webengine_qml_disabled" in mod.STRINGS
          for mod in (i18n_en, i18n_ru, i18n_uk)))
check("no WebEngine module was imported by the QML/off checks",
      "PyQt6.QtWebEngineWidgets" not in sys.modules
      and "PyQt6.QtWebEngineCore" not in sys.modules)

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("All QML no-WebEngine tests passed.")
