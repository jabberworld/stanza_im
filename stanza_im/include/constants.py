"""Project-wide constants."""
import functools
import os
import re

APP_NAME = "Stanza IM"
VERSION = "1.0.0"

# Logical size (the SVG viewBox) of the collaborative whiteboard document.
WHITEBOARD_WIDTH = 1280
WHITEBOARD_HEIGHT = 720

# Path to the resources/ directory.  When running from a source checkout the
# package lives in <project>/stanza_im and resources are a sibling
# (<project>/resources).  When installed site-packages/<pkg>/stanza_im may
# carry its own resources/ copy — prefer that if it exists.
_PKG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))          # .../stanza_im
_PROJECT_ROOT = os.path.dirname(_PKG_DIR)                                        # .../ (source checkout)
PROJECT_ROOT = _PROJECT_ROOT


def _git_commit() -> str:
    """Short HEAD commit of the running checkout (``""`` outside a git repo).

    Appended to the advertised version so builds of the same version can be
    told apart while developing (two machines sharing one working directory, a
    stale process, …).
    """
    if not os.path.isdir(os.path.join(PROJECT_ROOT, ".git")):
        return ""
    try:
        import subprocess
        result = subprocess.run(
            ["git", "-C", PROJECT_ROOT, "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=2)
    except Exception:  # noqa: BLE001 - git missing, timeout, permission, …
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout.strip()


GIT_COMMIT = _git_commit()
# Version shown to users and to other clients: the plain version outside a git
# checkout, with the short commit appended when running from one.
VERSION_DISPLAY = f"{VERSION} ({GIT_COMMIT})" if GIT_COMMIT else VERSION

_SIBLING_RESOURCES = os.path.join(_PROJECT_ROOT, "resources")
_PKG_RESOURCES = os.path.join(_PKG_DIR, "resources")
RESOURCES_DIR = (_PKG_RESOURCES if os.path.isdir(_PKG_RESOURCES)
                 else _SIBLING_RESOURCES)

IMAGES_DIR = os.path.join(RESOURCES_DIR, "images")
CHATSKINS_DIR = os.path.join(RESOURCES_DIR, "chatskins")
EMOTICONS_DIR = os.path.join(RESOURCES_DIR, "emoticons")
MOODS_DIR = os.path.join(RESOURCES_DIR, "moods")
ACTIVITIES_DIR = os.path.join(RESOURCES_DIR, "activities")
SOUNDS_DIR = os.path.join(RESOURCES_DIR, "sounds")
THEMES_DIR = os.path.join(RESOURCES_DIR, "themes")
# Optional list of suggested registration servers (one domain per line).
SERVERS_FILE = os.path.join(RESOURCES_DIR, "servers.txt")

# Jabber client icons (16x16/22x22/32x32/64x64) and the caps mapping file.
CLIENTS_DIR = os.path.join(RESOURCES_DIR, "clients")
CLIENTS_FILE = os.path.join(CLIENTS_DIR, "clients.txt")

STATUS_DIR_16 = os.path.join(IMAGES_DIR, "16x16", "status")
STATUS_DIR_32 = os.path.join(IMAGES_DIR, "32x32", "status")
STATUS_DIR_48 = os.path.join(IMAGES_DIR, "48x48", "status")

ACTIONS_DIR_16 = os.path.join(IMAGES_DIR, "16x16", "actions")
ACTIONS_DIR_22 = os.path.join(IMAGES_DIR, "22x22", "actions")
ACTIONS_DIR_32 = os.path.join(IMAGES_DIR, "32x32", "actions")
CATEGORIES_DIR_16 = os.path.join(IMAGES_DIR, "16x16", "categories")
CATEGORIES_DIR_32 = os.path.join(IMAGES_DIR, "32x32", "categories")
CATEGORIES_DIR_48 = os.path.join(IMAGES_DIR, "48x48", "categories")

PLACES_DIR_16 = os.path.join(IMAGES_DIR, "16x16", "places")
PLACES_DIR_22 = os.path.join(IMAGES_DIR, "22x22", "places")
PLACES_DIR_32 = os.path.join(IMAGES_DIR, "32x32", "places")

APP_ICON_16 = os.path.join(IMAGES_DIR, "16x16", "apps")
APP_ICON_22 = os.path.join(IMAGES_DIR, "22x22", "apps")
APP_ICON_32 = os.path.join(IMAGES_DIR, "32x32", "apps")
APP_ICON_48 = os.path.join(IMAGES_DIR, "48x48", "apps")

# Scalable (SVG) source icons.  Icons authored for the project live here under
# a category matching the sized directories; the sized directories keep the
# rasterised/legacy art.  ``find_icon`` prefers the scalable copy.
SCALABLE_DIR = os.path.join(IMAGES_DIR, "scalable")
SCALABLE_ACTIONS_DIR = os.path.join(SCALABLE_DIR, "actions")
SCALABLE_CATEGORIES_DIR = os.path.join(SCALABLE_DIR, "categories")
SCALABLE_PLACES_DIR = os.path.join(SCALABLE_DIR, "places")
SCALABLE_APPS_DIR = os.path.join(SCALABLE_DIR, "apps")

APP_ICON_SVG = os.path.join(SCALABLE_APPS_DIR, "stanza-im.svg")

# Ordered icon search paths (scalable first, then the sized directories).
ICON_DIRS_ACTIONS = (SCALABLE_ACTIONS_DIR, ACTIONS_DIR_32, ACTIONS_DIR_16,
                     ACTIONS_DIR_22)
ICON_DIRS_CATEGORIES = (SCALABLE_CATEGORIES_DIR, CATEGORIES_DIR_32,
                        CATEGORIES_DIR_48, CATEGORIES_DIR_16,
                        SCALABLE_APPS_DIR, APP_ICON_16)
# Larger raster sources come before the 16/22 art so legacy callers get a
# sharper source (Qt scales it down); SVG still wins for vector art.
ICON_DIRS_ALL = (SCALABLE_ACTIONS_DIR, ACTIONS_DIR_32, ACTIONS_DIR_16,
                 ACTIONS_DIR_22, SCALABLE_CATEGORIES_DIR, CATEGORIES_DIR_32,
                 CATEGORIES_DIR_48, CATEGORIES_DIR_16,
                 SCALABLE_PLACES_DIR, PLACES_DIR_32, PLACES_DIR_22,
                 PLACES_DIR_16, STATUS_DIR_32, STATUS_DIR_16)


def find_icon(filename: str, directories=ICON_DIRS_ALL) -> str:
    """Return the first existing icon path for *filename*, or ""."""
    if not filename:
        return ""
    for directory in directories:
        path = os.path.join(directory, filename)
        if os.path.isfile(path):
            return path
    return ""


@functools.lru_cache(maxsize=1)
def _icon_index() -> tuple[dict, dict]:
    """Map icon file name → [(size, path)] plus scalable name → path."""
    sized: dict[str, list[tuple[int, str]]] = {}
    scalable: dict[str, str] = {}
    size_re = re.compile(r"^(\d+)x(\d+)$")
    for root, _dirs, files in os.walk(IMAGES_DIR):
        rel = os.path.relpath(root, IMAGES_DIR)
        parts = rel.split(os.sep)
        if parts[0] == "scalable":
            for name in files:
                scalable.setdefault(name, os.path.join(root, name))
            continue
        match = size_re.match(parts[0])
        if not match:
            continue
        dimension = int(match.group(1))
        for name in files:
            sized.setdefault(name, []).append(
                (dimension, os.path.join(root, name)))
    return sized, scalable


def _pick_icon_size(candidates: list[tuple[int, str]], target: int) -> str:
    """Smallest source >= *target*, else the largest available."""
    larger = sorted(item for item in candidates if item[0] >= target)
    if larger:
        return larger[0][1]
    return max(candidates, key=lambda item: item[0])[1]


def find_icon_sized(filename: str, size: int = 16, dpr: float = 1.0) -> str:
    """Return the best icon source for a logical *size* on a *dpr* screen.

    SVG wins (it renders at any size), then the smallest raster source that is
    at least ``size * dpr`` pixels, then the largest available source.  Used
    by the icon cache, the service browser zoom and the preferences navigation.
    """
    name = str(filename or "")
    if not name:
        return ""
    sized, scalable = _icon_index()
    stem, ext = os.path.splitext(name)
    names = [name]
    if not ext:
        names = [stem + ".svg", stem + ".png"]
    target = max(1, int(round(int(size or 16) * float(dpr or 1.0))))
    for candidate in names:
        path = scalable.get(candidate)
        if path:
            return path
        sources = sized.get(candidate)
        if sources:
            return _pick_icon_size(sources, target)
    # Resources outside the sized/scalable trees (clients, legacy dirs).
    return find_icon(name)


# ── XDG Base Directory Specification ───────────────────────────────
# https://specifications.freedesktop.org/basedir-spec/basedir-spec-latest.html
#
# Config:   $XDG_CONFIG_HOME/stanza-im   (default ~/.config/stanza-im)
# Data:     $XDG_DATA_HOME/stanza-im     (default ~/.local/share/stanza-im)   — history
# Cache:    $XDG_CACHE_HOME/stanza-im    (default ~/.cache/stanza-im)

_APP_DIR_NAME = "stanza-im"


def _xdg_dir(env_var: str, default: str) -> str:
    value = os.environ.get(env_var, "").strip()
    base = value if value and os.path.isabs(value) else default
    return os.path.join(base, _APP_DIR_NAME)


CONFIG_DIR = _xdg_dir("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
DATA_DIR = _xdg_dir("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))
CACHE_DIR = _xdg_dir("XDG_CACHE_HOME", os.path.expanduser("~/.cache"))

CONFIG_FILE = os.path.join(CONFIG_DIR, "config.toml")
APP_LOG_FILE = os.path.join(_PROJECT_ROOT, "stanza-im.log")
# The previous session's log (rotated to on startup with ``-l``).
APP_LOG_FILE_1 = os.path.join(_PROJECT_ROOT, "stanza-im.1.log")

HISTORY_DIR = os.path.join(DATA_DIR, "history")
AVATARS_DIR = os.path.join(CACHE_DIR, "avatars")

# ── Active profile ─────────────────────────────────────────────────
# A profile is an account (Jabber ID).  Its per-account data (history, roster
# cache, unread counters, known contacts) lives in ``DATA_DIR/<jid>/`` so two
# accounts never share state.  ``set_active_profile`` selects the subdirectory;
# with no profile (or before the first login) the unscoped ``DATA_DIR`` is used,
# which keeps the historical single-account layout and the test fixtures working.

_ACTIVE_PROFILE = ""


def _safe_profile_name(name: str) -> str:
    """Sanitize a Jabber ID into a single directory name."""
    safe = str(name or "").split("/")[0].strip()
    return safe.replace(os.sep, "_").replace("/", "_")


def set_active_profile(jid: str) -> None:
    """Select the data subdirectory for the active account ("" = unscoped)."""
    global _ACTIVE_PROFILE
    _ACTIVE_PROFILE = _safe_profile_name(jid)


def active_profile() -> str:
    """The currently selected profile JID ("" when none)."""
    return _ACTIVE_PROFILE


def profile_data_dir() -> str:
    """``DATA_DIR`` scoped to the active profile (``DATA_DIR`` when none)."""
    safe = _safe_profile_name(_ACTIVE_PROFILE)
    return os.path.join(DATA_DIR, safe) if safe else DATA_DIR


def history_dir() -> str:
    """Per-profile chat-history directory."""
    return os.path.join(profile_data_dir(), "history")


#: Whether the embedded web engine may be used.  Set from the settings
#: (``performance.webengine_mode``) before the window is built; Chromium is the
#: single biggest memory consumer, so it can be turned off entirely.
_WEBENGINE_ENABLED = True


def resolve_webengine_enabled(webengine_mode: str = "full",
                              renderer: str = "webengine") -> bool:
    """Whether WebEngine may be used for the startup settings.

    The QML chat renderer is a WebEngine-free mode everywhere (chat, media
    viewer and previews); the ``off`` web-engine mode also disables it for
    the WebEngine renderer.  Both are applied only after a restart.
    """
    mode = str(webengine_mode or "full").strip().lower()
    chosen = str(renderer or "webengine").strip().lower()
    return chosen != "qml" and mode != "off"


def set_webengine_enabled(enabled: bool) -> None:
    """Allow/disallow QtWebEngine (the startup web-engine mode)."""
    global _WEBENGINE_ENABLED
    _WEBENGINE_ENABLED = bool(enabled)


def webengine_available() -> bool:
    """Whether QtWebEngine may be used, without importing it.

    ``False`` when the settings disable it, otherwise only the presence of
    ``PyQt6.QtWebEngineWidgets`` is checked (``find_spec``) — importing it is
    expensive.  The chat view imports WebEngine lazily and falls back to
    ``QTextBrowser`` when it is unavailable.
    """
    if not _WEBENGINE_ENABLED:
        return False
    import importlib.util
    return importlib.util.find_spec("PyQt6.QtWebEngineWidgets") is not None
