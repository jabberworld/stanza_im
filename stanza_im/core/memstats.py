"""Memory statistics — RSS/PSS and a per-component breakdown.

Two levels, selected on the command line:

* ``-m`` (cheap): no tracing, near-zero overhead.  Reports the main process'
  RSS/PSS/peak, the Chromium child processes grouped by type, the Qt widget /
  WebEngine view counts and which heavy optional stacks are loaded.
* ``-mm`` (deep): additionally enables ``tracemalloc`` with a **single** frame
  and logs a package-grouped Python-heap breakdown.  The snapshot is taken in a
  worker thread, so the Qt event loop is never blocked by it.
"""
from __future__ import annotations

import gc
import logging
import os
import resource
import sys
import threading
import tracemalloc
from collections import Counter

logger = logging.getLogger("stanza_im.memstats")

_PAGE_SIZE = os.sysconf("SC_PAGE_SIZE") or 4096

#: Heavy optional stacks worth reporting when loaded (label -> import module).
_HEAVY_STACKS = (
    ("aiortc", "aiortc"),
    ("av", "av"),
    ("oldmemo", "oldmemo"),
    ("twomemo", "twomemo"),
    ("slixmpp_omemo", "slixmpp_omemo"),
    ("xmlschema", "xmlschema"),
    ("QtQuick", "PyQt6.QtQuick"),
    ("QtQml", "PyQt6.QtQml"),
    ("QtQuickWidgets", "PyQt6.QtQuickWidgets"),
    ("QtMultimedia", "PyQt6.QtMultimedia"),
    ("QtWebEngineCore", "PyQt6.QtWebEngineCore"),
    ("QtWebEngineWidgets", "PyQt6.QtWebEngineWidgets"),
)

_deep = False
_snapshot_in_flight = False
#: Every Nth report also takes the (expensive) deep snapshot and the gc scan.
_deep_every = 5
_report_count = 0
#: Package -> (bytes, objects) of the previous deep snapshot, for the growth
#: diff.  A few hundred entries, so no snapshot has to be kept alive.
_last_packages: dict[str, tuple[int, int]] = {}
#: The "no WebEngine view" hint is printed once per process, not every minute.
_no_view_logged = False

#: Adaptive housekeeping: hand freed heap back to the OS when the process grew
#: by this much since the last trim (rate-limited), or immediately on a big
#: jump (a runaway snapshot/leak must not double the footprint).
TRIM_THRESHOLD_KB = 200 * 1024
TRIM_URGENT_KB = 600 * 1024
TRIM_MIN_INTERVAL_S = 300.0

_libc = None


def start_tracking(nframe: int = 1) -> None:
    """Enable the deep Python-allocation tracing (``tracemalloc``).

    Called only for the deep (``-mm``) level; ``nframe=1`` keeps the overhead
    low (the default 12 frames is an order of magnitude slower).
    """
    global _deep, _report_count, _last_packages
    _deep = True
    _report_count = 0
    _last_packages = {}
    if not tracemalloc.is_tracing():
        tracemalloc.start(max(1, int(nframe)))


def is_deep() -> bool:
    """True when the deep (``tracemalloc``) level is enabled."""
    return _deep


def rss_kb() -> int | None:
    """The main process RSS in KiB (None when ``/proc`` is unavailable)."""
    return _proc_mem(os.getpid()).get("rss")


def trim_heap() -> bool:
    """Run ``gc.collect()`` and return freed pages to the OS (malloc_trim)."""
    global _libc
    try:
        gc.collect()
    except Exception:  # noqa: BLE001 - diagnostics must never crash
        pass
    try:
        if _libc is None:
            import ctypes
            _libc = ctypes.CDLL("libc.so.6")
        return bool(_libc.malloc_trim(0))
    except Exception:  # noqa: BLE001
        return False


def should_trim(now: float, last_trim: float | None,
                last_rss_kb: int | None, rss: int | None) -> bool:
    """Decide whether the freed heap should be returned to the OS now.

    *last_rss_kb* is the RSS measured right after the previous trim and
    *last_trim* its ``time.monotonic()`` stamp.  Trims are rate-limited to one
    per :data:`TRIM_MIN_INTERVAL_S`; growth of :data:`TRIM_URGENT_KB` is
    trimmed regardless.
    """
    if not rss:
        return False
    growth = int(rss) - int(last_rss_kb or 0)
    if growth >= TRIM_URGENT_KB:
        return True
    if growth < TRIM_THRESHOLD_KB:
        return False
    if last_trim is None:
        return True
    return (float(now) - float(last_trim)) >= TRIM_MIN_INTERVAL_S


# ── Process memory (cheap, from /proc) ────────────────────────────

def _proc_mem(pid: int) -> dict[str, int | None]:
    """Return memory figures (KiB) for *pid* from ``/proc``.

    ``rss``/``pss`` come from ``statm``/``smaps_rollup``; ``private_dirty``,
    ``anonymous`` and ``shared_clean`` help tell heap growth (private/anonymous)
    apart from shared-library growth (shared_clean).
    """
    info: dict[str, int | None] = {
        "rss": None, "pss": None, "private_dirty": None,
        "anonymous": None, "shared_clean": None,
    }
    try:
        with open(f"/proc/{pid}/statm", "r", encoding="ascii") as fh:
            info["rss"] = int(fh.read().split()[1]) * _PAGE_SIZE // 1024
    except (OSError, ValueError, IndexError):
        pass
    keys = {"Pss:": "pss", "Private_Dirty:": "private_dirty",
            "Anonymous:": "anonymous", "Shared_Clean:": "shared_clean"}
    try:
        with open(f"/proc/{pid}/smaps_rollup", "r", encoding="ascii") as fh:
            for line in fh:
                field = keys.get(line.split(":", 1)[0] + ":")
                if field is not None and info[field] is None:
                    info[field] = int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return info


def _classify_child(raw: bytes, comm: str = "") -> str:
    """Classify a Chromium child from its ``cmdline`` bytes and process name.

    QtWebEngine passes the process role as ``--type=renderer|gpu-process|
    utility|zygote`` (the network service is a ``utility`` with a
    ``--utility-sub-type=…network…``).  When no ``--type=`` is present the
    short process name (``/proc/<pid>/comm``) is used as a fallback.
    """
    if raw:
        if b"--type=renderer" in raw:
            return "renderer"
        if b"--type=gpu-process" in raw:
            return "gpu-process"
        if b"--type=zygote" in raw:
            return "zygote"
        if b"--type=utility" in raw:
            return "network" if b"network" in raw else "utility"
        marker = b"--type="
        index = raw.find(marker)
        if index >= 0:
            value = raw[index + len(marker):].split(b"\x00", 1)[0]
            value = value.decode("ascii", "replace").strip()
            if value:
                return value
    name = (comm or "").strip()
    if not name:
        return "other"
    lowered = name.lower()
    if "gpu" in lowered:
        return "gpu-process"
    if "renderer" in lowered:
        return "renderer"
    return name


def _read_cmdline(pid: int) -> bytes:
    """Raw ``/proc/<pid>/cmdline`` (empty when unreadable)."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            return fh.read()
    except OSError:
        return b""


def _read_comm(pid: int) -> str:
    """Short process name from ``/proc/<pid>/comm`` (``Name:`` fallback)."""
    try:
        with open(f"/proc/{pid}/comm", "r", encoding="ascii",
                  errors="replace") as fh:
            name = fh.read().strip()
            if name:
                return name
    except OSError:
        pass
    try:
        with open(f"/proc/{pid}/status", "r", encoding="ascii",
                  errors="replace") as fh:
            for line in fh:
                if line.startswith("Name:"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return ""


def _descendants_from(ppid_map: dict[int, list[int]], root: int) -> list[int]:
    """All descendants of *root* (breadth-first) from a ``ppid -> [pid]`` map.

    Chromium forks its renderer/GPU/network processes from a zygote, so they
    are *grandchildren* of the browser process; walking the whole tree (not
    only the direct children) is required to see the real WebEngine memory.
    """
    out: list[int] = []
    seen: set[int] = {root}  # the root is not its own descendant
    queue = list(ppid_map.get(root, []))
    while queue:
        pid = queue.pop()
        if pid in seen:
            continue
        seen.add(pid)
        out.append(pid)
        queue.extend(ppid_map.get(pid, []))
    return out


def _proc_tree() -> dict[int, list[int]]:
    """Build a ``ppid -> [pid]`` map for every readable process."""
    tree: dict[int, list[int]] = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return tree
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        try:
            with open(f"/proc/{pid}/stat", "r", encoding="ascii") as fh:
                stat = fh.read().split(") ")[-1].split()
            ppid = int(stat[1])
        except (OSError, ValueError, IndexError):
            continue
        tree.setdefault(ppid, []).append(pid)
    return tree


def _children() -> list[tuple[int, str, str, int | None, int | None]]:
    """``(pid, type, comm, rss_kb, pss_kb)`` for every descendant process."""
    pids = _descendants_from(_proc_tree(), os.getpid())
    out: list[tuple[int, str, str, int | None, int | None]] = []
    for pid in pids:
        comm = _read_comm(pid)
        ctype = _classify_child(_read_cmdline(pid), comm)
        mem = _proc_mem(pid)
        out.append((pid, ctype, comm, mem["rss"], mem["pss"]))
    return out


def _qt_counts() -> tuple[int, int]:
    """``(widget_count, webengine_view_count)``; widget count is -1 if no app."""
    try:
        from PyQt6 import QtWidgets
        app = QtWidgets.QApplication.instance()
        if app is None:
            return -1, 0
        widgets = app.allWidgets()
    except Exception as exc:  # noqa: BLE001
        logger.debug("widget count failed: %s", exc)
        return -1, 0
    # Count by class name only: importing QtWebEngineWidgets here would load
    # Chromium into the main process and make the memory report inflate itself.
    views = sum(1 for w in widgets
                if "WebEngineView" in type(w).__name__)
    if views == 0 and widgets:
        # Diagnostic: no WebEngine view found in allWidgets() although widgets
        # exist — log the classes that could be a chat view once per process
        # (an idle app legitimately has no views).
        global _no_view_logged
        if _no_view_logged:
            return len(widgets), views
        _no_view_logged = True
        interesting = sorted({
            type(w).__name__ for w in widgets
            if any(tag in type(w).__name__
                   for tag in ("View", "Chat", "Engine", "Web"))})
        logger.debug("no WebEngine view in allWidgets (%d widgets); "
                     "candidates=%s", len(widgets), interesting or "none")
    return len(widgets), views


def _ui_counts() -> tuple[int, int, int]:
    """``(qml_views, chat_widgets, suspended_chat_widgets)`` for diagnostics."""
    try:
        from PyQt6 import QtWidgets
        app = QtWidgets.QApplication.instance()
        if app is None:
            return 0, 0, 0
        widgets = app.allWidgets()
    except Exception:  # noqa: BLE001
        return 0, 0, 0
    qml = sum(1 for w in widgets if type(w).__name__ == "QmlChatView")
    chats = [w for w in widgets if type(w).__name__ == "ChatWidget"]
    suspended = sum(1 for w in chats
                    if bool(getattr(w, "suspended", False)))
    return qml, len(chats), suspended


_QML_TEXT_CLASSES = {"QQuickText"}
_QML_EDIT_CLASSES = {"QQuickPre64TextEdit", "QQuickTextEdit"}
_QML_IMAGE_CLASSES = {"QQuickImage"}
_QML_LOADER_CLASSES = {"QQuickLoader"}


def _qml_tree_stats(root) -> dict[str, int]:
    """Count QML objects in one view without importing QtQuick."""
    out = {"qml_items": 0, "qml_texts": 0, "qml_text_edits": 0,
           "qml_images": 0, "qml_loaders": 0}
    if root is None:
        return out
    stack = [root]
    while stack:
        item = stack.pop()
        try:
            cls = item.metaObject().className()
            out["qml_items"] += 1
            if cls in _QML_TEXT_CLASSES:
                out["qml_texts"] += 1
            elif cls in _QML_EDIT_CLASSES:
                out["qml_text_edits"] += 1
            elif cls in _QML_IMAGE_CLASSES:
                out["qml_images"] += 1
            elif cls in _QML_LOADER_CLASSES:
                out["qml_loaders"] += 1
            stack.extend(item.childItems())
        except (AttributeError, RuntimeError):
            continue
    return out


def ui_snapshot() -> dict:
    """Cheap Qt/QML/chat counters used by ``-m`` and lifecycle logs.

    QML objects are walked from each view's ``rootObject``; nothing here imports
    QtQuick/QtWebEngine, so taking a snapshot cannot add a new heavy stack to
    the process.  A QML view's model is inspected only for aggregate counters.
    """
    zeros = {
        "widgets": 0, "webengine_views": 0, "qml_views": 0,
        "qml_widgets": 0, "qml_windows": 0, "qml_items": 0, "qml_texts": 0,
        "qml_text_edits": 0, "qml_images": 0, "qml_loaders": 0,
        "qml_rows": 0, "qml_avatar_data": 0, "qml_media_data": 0,
        "qml_data_uri_bytes": 0, "qml_list_count": 0,
        "qml_content_height": 0, "qml_cache_buffer": 0,
        "qml_reuse_items": False, "qml_cached_tabs": 0,
        "qml_cached_rows": 0, "qml_cached_data_uri_bytes": 0,
        "chat_widgets": 0,
        "suspended_chats": 0, "chat_history": 0, "chat_messages": 0,
        "chat_status": 0, "chat_users": 0, "chat_muc_rows": 0,
        "chat_tabs": [], "widget_classes": {}, "sqlite_open": 0,
    }
    try:
        from PyQt6 import QtWidgets
        app = QtWidgets.QApplication.instance()
        if app is None:
            return zeros
        widgets = app.allWidgets()
    except Exception:  # noqa: BLE001
        return zeros
    out = dict(zeros)
    out["widgets"] = len(widgets)
    qml_widgets = [w for w in widgets
                   if "QQuickWidget" in type(w).__name__
                   or type(w).__name__ == "QmlChatView"]
    out["qml_widgets"] = len(qml_widgets)
    out["qml_views"] = sum(1 for w in qml_widgets
                           if type(w).__name__ == "QmlChatView")
    out["webengine_views"] = sum(1 for w in widgets
                                 if "WebEngineView" in type(w).__name__)
    out["widget_classes"] = dict(
        Counter(type(w).__name__ for w in widgets).most_common(12))
    for view in qml_widgets:
        try:
            root = view.rootObject()
        except (AttributeError, RuntimeError):
            root = None
        try:
            if view.quickWindow() is not None:
                out["qml_windows"] += 1
        except (AttributeError, RuntimeError):
            pass
        tree = _qml_tree_stats(root)
        for key, value in tree.items():
            out[key] += value
        try:
            for prop, key in (("listCount", "qml_list_count"),
                              ("listContentHeight", "qml_content_height"),
                              ("cacheBufferPx", "qml_cache_buffer"),
                              ("reuseItemsEnabled", "qml_reuse_items")):
                value = root.property(prop) if root is not None else None
                if key == "qml_reuse_items":
                    out[key] = bool(out[key] or value)
                elif isinstance(value, (int, float)):
                    out[key] = max(int(out[key]), int(value))
        except (AttributeError, RuntimeError, TypeError):
            pass
        model = getattr(view, "_model", None)
        if model is None:
            continue
        try:
            rows = model.rows()
        except (AttributeError, RuntimeError):
            continue
        out["qml_rows"] += len(rows)
        for row in rows:
            avatar = str(row.get("avatar") or "")
            if avatar.startswith("data:"):
                out["qml_avatar_data"] += 1
                out["qml_data_uri_bytes"] += len(avatar)
            media = row.get("media") or {}
            if str(media.get("thumbnailFile")
                   or media.get("thumbnail") or "").startswith("data:"):
                out["qml_media_data"] += 1
                out["qml_data_uri_bytes"] += len(
                    str(media.get("thumbnailFile")
                        or media.get("thumbnail") or ""))
    try:
        from stanza_im.core import history
        out["sqlite_open"] = int(history.open_connections())
    except Exception:  # noqa: BLE001 - diagnostics only
        pass
    chats = [w for w in widgets if type(w).__name__ == "ChatWidget"]
    out["chat_widgets"] = len(chats)
    tabs = []
    for chat in chats:
        history = len(getattr(chat, "_history", []) or [])
        messages = len(getattr(chat, "_messages", []) or [])
        status = len(getattr(chat, "_status_lines", []) or [])
        users = len(getattr(chat, "_users", []) or [])
        muc_rows = len(getattr(chat, "_muc_rows", {}) or {})
        suspended = bool(getattr(chat, "suspended", False))
        out["suspended_chats"] += int(suspended)
        out["chat_history"] += history
        out["chat_messages"] += messages
        out["chat_status"] += status
        out["chat_users"] += users
        out["chat_muc_rows"] += muc_rows
        tabs.append((str(getattr(chat, "jid", "") or ""), suspended,
                     history, messages, status, users, muc_rows))
        snapshot = getattr(chat, "_qml_snapshot", None)
        snapshot_rows = (snapshot.get("rows") or []
                         if isinstance(snapshot, dict) else [])
        if snapshot_rows:
            out["qml_cached_tabs"] += 1
            out["qml_cached_rows"] += sum(
                1 for row in snapshot_rows if isinstance(row, dict))
            for row in snapshot_rows:
                if not isinstance(row, dict):
                    continue
                avatar = str(row.get("avatar") or "")
                if avatar.startswith("data:"):
                    out["qml_cached_data_uri_bytes"] += len(avatar)
                media = row.get("media") or {}
                thumb = str(media.get("thumbnailFile")
                            or media.get("thumbnail") or "")
                if thumb.startswith("data:"):
                    out["qml_cached_data_uri_bytes"] += len(thumb)
    tabs.sort(key=lambda item: sum(item[2:]), reverse=True)
    out["chat_tabs"] = tabs
    return out


def _pixmap_cache_limit() -> int | None:
    """``QPixmapCache`` limit in KiB (None when Qt is unavailable)."""
    try:
        from PyQt6 import QtGui
        return int(QtGui.QPixmapCache.cacheLimit())
    except Exception:  # noqa: BLE001
        return None


def _loaded_stacks() -> list[str]:
    """Labels of the heavy optional stacks currently imported."""
    return [label for label, module in _HEAVY_STACKS if module in sys.modules]


# ── Deep (tracemalloc) breakdown ──────────────────────────────────

def _package_of(filename: str) -> str:
    """Map a source filename to a report group (package)."""
    if not filename:
        return "?"
    if filename.startswith("<"):
        return filename  # e.g. <frozen importlib._bootstrap>
    norm = filename.replace("\\", "/")
    if "/stanza_im/" in norm:
        tail = norm.split("/stanza_im/", 1)[1]
        parts = tail.split("/")
        return f"stanza_im.{parts[0]}" if len(parts) >= 2 else "stanza_im"
    if "/site-packages/" in norm:
        tail = norm.split("/site-packages/", 1)[1]
        return os.path.splitext(tail.split("/", 1)[0])[0]
    base = os.path.basename(norm)
    return os.path.splitext(base)[0] or "?"


def _log_deep(logger, top: int) -> None:
    """Take a snapshot (worker thread) and log the heap grouped by package."""
    global _snapshot_in_flight, _last_packages
    try:
        rss_before = _proc_mem(os.getpid())["rss"]
        snapshot = tracemalloc.take_snapshot()
        stats = snapshot.statistics("filename")
        groups: dict[str, list[int]] = {}
        for stat in stats:
            filename = stat.traceback[0].filename if stat.traceback else ""
            agg = groups.setdefault(_package_of(filename), [0, 0])
            agg[0] += stat.size
            agg[1] += stat.count
        rss_after = _proc_mem(os.getpid())["rss"]
        ordered = sorted(groups.items(), key=lambda kv: kv[1][0], reverse=True)
        lines = [f"    python heap by package (tracemalloc nframe=1;"
                 f" rss {_fmt(rss_before)} -> {_fmt(rss_after)}):"]
        for package, (size, count) in ordered[:top]:
            lines.append(f"      {_fmt_bytes(size)} x{count} {package}")
        if _last_packages:
            growth = []
            for package, (size, _count) in ordered:
                before = _last_packages.get(package, (0, 0))[0]
                if size > before:
                    growth.append((size - before, package, size))
            growth.sort(reverse=True)
            if growth:
                lines.append("    growth since the previous snapshot:")
                for delta, package, size in growth[:max(5, top // 2)]:
                    lines.append(f"      +{_fmt_bytes(delta)} -> "
                                 f"{_fmt_bytes(size)} {package}")
        _last_packages = {pkg: (size, count)
                          for pkg, (size, count) in groups.items()}
        del stats, snapshot, groups, ordered
        logger.info("\n".join(lines))
    except Exception as exc:  # noqa: BLE001 - diagnostics must never crash
        logger.debug("Memory snapshot failed: %s", exc)
    finally:
        _snapshot_in_flight = False
        # The snapshot itself churns tens of MB: give them back right away
        # instead of waiting for the periodic housekeeping.
        trim_heap()


def _schedule_deep(logger, top: int) -> None:
    """Start a background snapshot unless one is already running."""
    global _snapshot_in_flight
    if _snapshot_in_flight:
        return
    _snapshot_in_flight = True
    threading.Thread(target=_log_deep, args=(logger, top), daemon=True,
                     name="memstat-snapshot").start()


# ── gc object counts (cheap component view, no tracemalloc) ───────

#: The gc scan walks every tracked object; it runs on every report, in a
#: worker thread, guarded so two scans never overlap.
_gc_in_flight = False


def _gc_counts(top: int = 15) -> list[tuple[str, int]]:
    """Return the *top* object types by live count (from the garbage collector).

    Only **GC-tracked** objects are counted (instances, containers holding
    other containers, …); plain dicts/lists of atomic values may be untracked
    by CPython and are therefore missing.  It is still a good leak indicator
    for widgets, message objects and other complex types — and it never
    inflates memory the way ``tracemalloc`` does.
    """
    try:
        objects = gc.get_objects()
    except Exception:  # noqa: BLE001 - diagnostics must never crash
        return []
    counts: dict[str, int] = {}
    for obj in objects:
        try:
            name = type(obj).__name__
        except Exception:  # noqa: BLE001
            name = "?"
        counts[name] = counts.get(name, 0) + 1
    return sorted(counts.items(), key=lambda kv: kv[1], reverse=True)[:top]


def _log_gc(logger, top: int) -> None:
    """Log the gc object-type counts (worker thread)."""
    global _gc_in_flight
    try:
        counts = _gc_counts(top)
        if counts:
            joined = ", ".join(f"{name} x{count}" for name, count in counts)
            logger.info("    gc objects: %s", joined)
    except Exception as exc:  # noqa: BLE001
        logger.debug("gc object scan failed: %s", exc)
    finally:
        _gc_in_flight = False
        trim_heap()


def _schedule_gc(logger, top: int) -> None:
    """Run the gc scan in a worker thread (skipped while one is in flight)."""
    global _gc_in_flight
    if _gc_in_flight:
        return
    _gc_in_flight = True
    threading.Thread(target=_log_gc, args=(logger, top), daemon=True,
                     name="memstat-gc").start()


# ── Report ────────────────────────────────────────────────────────

def _deep_due(count: int) -> bool:
    """True when the *count*-th report should take the deep snapshot."""
    return count <= 1 or count % max(1, _deep_every) == 0


def report(logger, top: int = 12, deep: bool | None = None) -> None:
    """Log a compact memory snapshot (cheap; the deep part is threaded)."""
    global _report_count
    _report_count += 1
    deep_due = _deep_due(_report_count)
    if deep is None:
        deep = _deep
    try:
        peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except (OSError, AttributeError):
        peak_kb = None

    main = _proc_mem(os.getpid())
    children = _children()
    widgets, views = _qt_counts()
    ui = ui_snapshot()
    qml_views = ui["qml_views"]
    chat_widgets = ui["chat_widgets"]
    suspended_chats = ui["suspended_chats"]
    pixmap_limit = _pixmap_cache_limit()
    stacks = _loaded_stacks()
    traced, _peak = (tracemalloc.get_traced_memory()
                     if tracemalloc.is_tracing() else (0, 0))

    lines = [f"--- memory: rss={_fmt(main['rss'])} pss={_fmt(main['pss'])}"
             f" peak={_fmt(peak_kb)} traced={_fmt_bytes(traced)}"]
    lines.append(f"    main: private_dirty={_fmt(main['private_dirty'])}"
                 f" anonymous={_fmt(main['anonymous'])}"
                 f" shared_clean={_fmt(main['shared_clean'])}")

    by_type: dict[str, list[int]] = {}
    for _pid, ctype, _comm, crss, cpss in children:
        agg = by_type.setdefault(ctype, [0, 0])
        agg[0] += 1
        agg[1] += cpss if cpss is not None else (crss or 0)
    total_child = sum(kb for _count, kb in by_type.values())
    lines.append(f"    children: {len(children)} procs"
                 f" total={_fmt(total_child)}")
    for ctype, (count, kb) in sorted(by_type.items(),
                                     key=lambda kv: kv[1][1], reverse=True):
        lines.append(f"      {ctype}: {count} proc {_fmt(kb)}")
    # Per-process lines (top by memory) so a zygote fork's role and name are
    # visible even when the cmdline is inherited from the zygote.
    ranked = sorted(children,
                    key=lambda c: (c[4] if c[4] is not None else (c[3] or 0)),
                    reverse=True)
    for pid, ctype, comm, crss, cpss in ranked[:top]:
        lines.append(f"      child pid={pid} type={ctype}"
                     f" comm={comm or '?'} rss={_fmt(crss)} pss={_fmt(cpss)}")
    lines.append(f"    qt: widgets={widgets} webengine_views={views}"
                 f" qml_views={qml_views} qml_widgets={ui['qml_widgets']}"
                 f" qml_windows={ui['qml_windows']}"
                 f" qml_items={ui['qml_items']} qml_texts={ui['qml_texts']}"
                 f" qml_edits={ui['qml_text_edits']}"
                 f" qml_images={ui['qml_images']}"
                 f" qml_loaders={ui['qml_loaders']}"
                 f" chat_widgets={chat_widgets}"
                 f" suspended_chats={suspended_chats}"
                 f" pixmap_cache_limit={pixmap_limit}K")
    lines.append(f"    qml: rows={ui['qml_rows']} list={ui['qml_list_count']}"
                 f" content_h={ui['qml_content_height']}"
                 f" cacheBuffer={ui['qml_cache_buffer']}"
                 f" reuseItems={ui['qml_reuse_items']}"
                 f" avatar_data={ui['qml_avatar_data']}"
                 f" media_data={ui['qml_media_data']}"
                 f" data_bytes={_fmt_bytes(ui['qml_data_uri_bytes'])}"
                 f" cached_tabs={ui['qml_cached_tabs']}"
                 f" cached_rows={ui['qml_cached_rows']}"
                 f" cached_uris="
                 f"{_fmt_bytes(ui['qml_cached_data_uri_bytes'])}")
    lines.append(f"    chats: history={ui['chat_history']}"
                 f" messages={ui['chat_messages']}"
                 f" status={ui['chat_status']} users={ui['chat_users']}"
                 f" muc_rows={ui['chat_muc_rows']}"
                 f" sqlite_open={ui['sqlite_open']}")
    for jid, suspended, history, messages, status, users, muc_rows in \
            ui["chat_tabs"][:8]:
        lines.append(f"      chat jid={jid or '?'}"
                     f" suspended={int(suspended)} history={history}"
                     f" messages={messages} status={status}"
                     f" users={users} muc_rows={muc_rows}")
    classes = " ".join(f"{name}={count}"
                       for name, count in ui["widget_classes"].items())
    lines.append(f"    widget_classes: {classes or 'none'}")
    lines.append(f"    python: modules={len(sys.modules)}"
                 f" heavy=[{', '.join(stacks)}]")
    logger.info("\n".join(lines))

    if deep_due and deep and tracemalloc.is_tracing():
        _schedule_deep(logger, top)
    # A gc object-type breakdown is useful in both levels and does not inflate
    # memory; it follows the deep cadence and runs in a worker thread.
    if deep_due:
        _schedule_gc(logger, top)


def _fmt(kb):
    """Format a KiB value as MiB."""
    if kb is None:
        return "?"
    return f"{kb / 1024:.1f}M"


def _fmt_bytes(nbytes: int) -> str:
    """Format a byte value as MiB."""
    return f"{nbytes / (1024 * 1024):.1f}M"
