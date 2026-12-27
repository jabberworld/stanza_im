"""Application entry point and asyncio+Qt event loop integration (via qasync)."""
import asyncio
import argparse
import re
import socket
import sys
import logging
import os

from PyQt6 import QtCore, QtWidgets

from stanza_im.include.constants import (APP_NAME, APP_LOG_FILE,
                                         APP_LOG_FILE_1, VERSION_DISPLAY)

logger = logging.getLogger(__name__)

_loop: asyncio.AbstractEventLoop | None = None


def sanitize_log_suffix(value) -> str:
    """Return a filesystem-safe suffix for per-machine log file names."""
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("._-")
    return text[:80]


def log_paths(suffix: str = "") -> tuple[str, str]:
    """Return ``(current, previous)`` log paths for *suffix*.

    With no suffix the historical ``stanza-im.log`` / ``stanza-im.1.log``
    layout is kept.  Otherwise both files carry the machine/session suffix so
    two clients can write into the same project directory without fighting
    over one file.
    """
    clean = sanitize_log_suffix(suffix)
    if not clean:
        return APP_LOG_FILE, APP_LOG_FILE_1
    base = os.path.dirname(APP_LOG_FILE)
    return (os.path.join(base, f"stanza-im.{clean}.log"),
            os.path.join(base, f"stanza-im.{clean}.1.log"))

#: Chromium memory-tuning flag sets for ``QTWEBENGINE_CHROMIUM_FLAGS`` (see
#: Preferences → «Stanza IM» → «Производительность» → «Веб-движок»).
_CHROMIUM_MODERATE = (
    "--renderer-process-limit=1",
    "--js-flags=--max-old-space-size=128",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-domain-reliability",
    "--disable-sync",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-features=OptimizationHints,MediaRouter,Translate,"
    "CalculateNativeWinOcclusion",
)
_CHROMIUM_AGGRESSIVE = _CHROMIUM_MODERATE + (
    "--disable-gpu", "--disable-gpu-compositing",
)
_CHROMIUM_MODES = {
    "off": (),
    "moderate": _CHROMIUM_MODERATE,
    "aggressive": _CHROMIUM_AGGRESSIVE,
}


def chromium_flags_for(mode: str) -> tuple[str, ...]:
    """Return the Chromium flag tuple for *mode* (defaults to moderate)."""
    return _CHROMIUM_MODES.get(str(mode or "moderate").lower(),
                               _CHROMIUM_MODERATE)


def apply_memory_flags() -> None:
    """Keep glibc from retaining a huge arena per worker thread.

    The app runs many short Qt/asyncio/media worker threads; glibc's default
    arena-per-thread policy can keep hundreds of MiB of freed image buffers.
    ``mallopt(M_ARENA_MAX, 2)`` must run before those threads are created;
    an explicit user environment setting is respected.
    """
    if os.environ.get("MALLOC_ARENA_MAX"):
        return
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6")
        libc.mallopt(-8, 2)  # M_ARENA_MAX = -8
        logger.info("glibc arena limit: 2")
    except Exception:  # noqa: BLE001 - optional platform tuning
        pass


def apply_chromium_flags(mode: str) -> None:
    """Set ``QTWEBENGINE_CHROMIUM_FLAGS`` for *mode* (before QApplication).

    An already-set environment variable (the user's own choice) is respected
    and never overwritten.
    """
    if os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS"):
        return
    flags = chromium_flags_for(mode)
    if flags:
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = " ".join(flags)
        logger.info("WebEngine flags (%s): %s", mode, " ".join(flags))


def install_qt_message_filter() -> None:
    """Suppress the Qt6CT platform theme's palette debug spam.

    Qt6CT prints one uncategorised debug line per palette query, which floods
    the console without any diagnostic value.  Keep every other Qt message;
    the handler is installed before ``QApplication`` so the platform theme's
    startup output is filtered as well.
    """
    try:
        from PyQt6 import QtCore
    except Exception:  # noqa: BLE001 - diagnostics must never block startup
        return

    def handler(mode, context, message) -> None:
        text = str(message or "")
        if "Qt6CTPlatformTheme::palette" in text:
            return
        try:
            sys.stderr.write(text + "\n")
            sys.stderr.flush()
        except Exception:  # noqa: BLE001 - never fail while logging
            return

    try:
        QtCore.qInstallMessageHandler(handler)
    except Exception:  # noqa: BLE001 - keep the default handler on failure
        return


def apply_media_flags(hw_decode: bool) -> None:
    """Select Qt Multimedia FFmpeg software/hardware video decoding.

    ``QT_FFMPEG_DECODING_HW_DEVICE_TYPES=,`` is Qt's documented empty list:
    it disables every hardware decoding backend.  This avoids the VAAPI HEVC
    seek crash (AVHWFramesContext mapping) in the media viewer.  An explicit
    environment override wins, so power users can still test hardware decode.
    Must be called before QApplication loads the multimedia plugin.
    """
    env = os.environ.get("QT_FFMPEG_DECODING_HW_DEVICE_TYPES")
    if env is not None:
        logger.info("Qt Multimedia decoding: hardware (env override: %s)", env)
        return
    if hw_decode:
        logger.info("Qt Multimedia decoding: hardware (config)")
        return
    os.environ["QT_FFMPEG_DECODING_HW_DEVICE_TYPES"] = ","
    logger.info("Qt Multimedia decoding: software (hardware disabled)")


def build_parser(argv: list[str] | None = None) -> argparse.ArgumentParser:
    prog = os.path.basename((argv or sys.argv)[0] or "stanza-im")
    parser = argparse.ArgumentParser(
        prog=prog,
        description="%s %s — XMPP/Jabber desktop client" % (
            APP_NAME, VERSION_DISPLAY))
    parser.add_argument("-d", "--debug", action="store_true",
                        help="show debug messages in the console")
    parser.add_argument("-x", "--xml", action="store_true",
                        help="dump raw SEND/RECV XML to the console")
    parser.add_argument("-l", "--log", action="store_true",
                        help="write a full debug log (messages and XML) to a file")
    parser.add_argument("--log-suffix", default=None, metavar="NAME",
                        help="log file suffix (default: hostname; "
                             "STANZA_LOG_SUFFIX is also honoured)")
    parser.add_argument("-m", "--memstat", action="count", default=0,
                        help="print periodic memory statistics (repeat: -mm "
                             "for the deep Python-heap breakdown)")
    parser.add_argument("-C", "--cpustat", action="count", default=0,
                        help="print periodic CPU statistics (repeat: -CC "
                             "for per-child process detail)")
    return parser


def parse_args(argv: list[str] | None = None):
    """Parse the command line; returns ``(options, leftover_argv)``.

    ``-h``/``--help`` prints the option list and raises ``SystemExit(0)``.
    The leftover argv (original order, our flags removed) is meant for Qt.
    """
    return build_parser(argv).parse_known_args(argv)


def extract_xmpp_uris(args: list[str]) -> tuple[list[str], list[str]]:
    """Split ``xmpp:`` URIs out of the command line (they stay app data)."""
    uris: list[str] = []
    rest: list[str] = []
    for arg in args or ():
        text = str(arg)
        if text.lower().startswith("xmpp:"):
            uris.append(text)
        else:
            rest.append(text)
    return uris, rest


def prepare_qt_argv(leftover: list[str]) -> list[str]:
    """Return the argv handed to Qt, keeping the program name.

    ``parse_args()`` strips the program name, but QWebEngine refuses to start
    when the argument list is empty (``base::CommandLine``).  Re-prepend it so
    Qt flags and positionals (``-platform``, ``-style``, …) still pass through.
    """
    return ([sys.argv[0]] + leftover) if sys.argv else leftover


class _ConsoleFilter(logging.Filter):
    """Route DEBUG output to the console only for the enabled keys.

    INFO/WARNING/ERROR records are always shown (as before); DEBUG records
    from the ``slixmpp.xmlstream`` logger (the SEND/RECV raw dump) appear
    only with ``-x``, any other DEBUG only with ``-d``.  ``-l`` never widens
    the console output — it only fills the log file.
    """

    def __init__(self, debug: bool, xml_dump: bool):
        super().__init__()
        self._debug = debug
        self._xml_dump = xml_dump

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno >= logging.WARNING or record.levelno == logging.INFO:
            return True
        if record.name.startswith("slixmpp.xmlstream"):
            return self._xml_dump
        return self._debug


class _XmlRedactFilter(logging.Filter):
    """Keep bulky binary payloads out of the diagnostic file log.

    A roster refresh can log hundreds of vCards with base64 PHOTO data, and
    message previews carry base64 images in ``data:`` URIs.  Those blocks
    dominate diagnostic logs and add disk I/O without helping protocol
    diagnosis; replace only large payloads so ordinary short values stay
    readable.
    """

    _binval = re.compile(r"<BINVAL>.*?</BINVAL>", re.DOTALL)
    _data_uri = re.compile(
        r"(data:[^;,\s<>]+(?:;[^,<>\s]+)*;base64,)"
        r"([A-Za-z0-9+/=\s]{512,})", re.IGNORECASE)

    @classmethod
    def _redact_text(cls, text: str) -> str:
        if "<BINVAL>" in text:
            text = cls._binval.sub("<BINVAL>[omitted]</BINVAL>", text)
        if "base64," in text:
            text = cls._data_uri.sub(
                lambda m: m.group(1) + "[omitted %d chars]"
                % len(m.group(2)), text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.msg
        needs = isinstance(msg, str) and (
            "<BINVAL>" in msg or "base64," in msg)
        if not needs and isinstance(record.args, tuple):
            needs = any(
                isinstance(value, str)
                and ("<BINVAL>" in value or "base64," in value)
                for value in record.args)
        if needs:
            # Format once so a header in msg and a payload in args are
            # redacted together, then keep the already-redacted text.
            text = record.getMessage()
            redacted = self._redact_text(text)
            if redacted != text:
                record.msg = redacted
                record.args = ()
        return True


class _BinaryResultFilter(logging.Filter):
    """Keep qasync's worker-result debug output small.

    ``qasync._QThreadWorker`` logs the whole worker result with ``%s``.  A
    media-preview worker returning a JPEG therefore used to write a
    multi-hundred-kilobyte binary blob into the log on every image.  The
    result is irrelevant for diagnostics; log its size instead.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if not str(record.name or "").startswith("qasync"):
            return True
        if not str(record.msg or "").startswith("Setting Future result:"):
            return True
        args = record.args if isinstance(record.args, tuple) else ()
        for value in args:
            if isinstance(value, (bytes, bytearray, memoryview)):
                record.msg = "Setting Future result: <binary %d bytes>"
                record.args = (len(bytes(value)),)
                break
        return True


class _SlixmppNoiseFilter(logging.Filter):
    """Trim slixmpp's noisy records.

    * "Unknown stanza interface" notices are downgraded to DEBUG — slixmpp logs
      them through the root logger when an IQ matcher is tested against a stanza
      with no ``from``/``id`` interface (e.g. the stream-management ``<r/>``/
      ``<a/>``), which floods the log at login.  The information stays available
      with ``-d``/``-l`` without the warning noise.
    * "Malformed device list" warnings keep their one line but lose the
      ``xmlschema`` traceback: a peer's broken OMEMO device list is already
      handled ("treating as empty"), so the traceback is pure noise.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        if message.startswith("Unknown stanza interface"):
            record.levelno = logging.DEBUG
            record.levelname = "DEBUG"
        elif message.startswith("Malformed device list"):
            record.exc_info = None
            record.exc_text = None
        return True


def configure_logging(debug: bool, xml_dump: bool,
                      file_log: bool = False,
                      log_suffix: str | None = None) -> None:
    """Set up logging levels and destinations.

    ``debug`` enables slixmpp/plugin debug output to the console; ``xml_dump``
    enables the raw SEND/RECV XML stream output to the console.  ``file_log``
    mirrors ALL debug output (messages and XML) into the per-session log path,
    regardless of ``debug``/``xml_dump``.  ``log_suffix`` selects a
    ``stanza-im.<suffix>.log`` name; ``None`` keeps the historical
    ``stanza-im.log`` layout.
    """
    # What gets generated: the full debug/message width needed by the file or
    # by a console switch.  Per-logger levels gate record creation; handler
    # filters below decide where each record is shown.
    root_level = logging.DEBUG if (debug or file_log) else logging.INFO
    if debug or file_log:
        logging.getLogger("slixmpp").setLevel(logging.DEBUG)
    if xml_dump or file_log:
        logging.getLogger("slixmpp.xmlstream").setLevel(logging.DEBUG)
    else:
        # Keep the raw stream quiet even when slixmpp debug is on.
        logging.getLogger("slixmpp.xmlstream").setLevel(logging.INFO)

    handlers: list[logging.Handler] = []
    console = logging.StreamHandler()
    console.addFilter(_ConsoleFilter(debug, xml_dump))
    handlers.append(console)

    if file_log:
        # Keep the previous session's log (rotated to the sibling .1 name) so
        # two sessions can be compared side by side.
        log_path, previous_path = (
            (APP_LOG_FILE, APP_LOG_FILE_1) if log_suffix is None
            else log_paths(log_suffix))
        try:
            os.replace(log_path, previous_path)
        except FileNotFoundError:
            pass
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.addFilter(_XmlRedactFilter())
        handlers.append(file_handler)

    logging.basicConfig(
        level=root_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    root = logging.getLogger()
    for existing in list(root.filters):
        if isinstance(existing, _SlixmppNoiseFilter):
            root.removeFilter(existing)
    root.addFilter(_SlixmppNoiseFilter())
    for name in ("qasync", "qasync._QThreadWorker"):
        qlog = logging.getLogger(name)
        for existing in list(qlog.filters):
            if isinstance(existing, _BinaryResultFilter):
                qlog.removeFilter(existing)
        qlog.addFilter(_BinaryResultFilter())


def get_event_loop() -> asyncio.AbstractEventLoop:
    """Return the shared asyncio event loop (qasync QEventLoop)."""
    if _loop is None:
        raise RuntimeError("Application not initialised yet")
    return _loop


def run() -> int:
    """Initialise Qt, install the qasync event loop, show the main window and
    enter the event loop.  Returns the exit code."""
    global _loop

    # Native crashes (QtWebEngine/Mesa/PyAV) otherwise leave no Python
    # traceback at all; faulthandler prints the Python stacks on SIGSEGV.
    try:
        import faulthandler
        faulthandler.enable(all_threads=True)
    except Exception:  # noqa: BLE001 - diagnostics must never block startup
        pass

    args, leftover = parse_args()
    initial_uris, leftover = extract_xmpp_uris(leftover)
    sys.argv = prepare_qt_argv(leftover)
    debug = args.debug
    xml_dump = args.xml
    file_log = args.log
    memstat = args.memstat
    cpustat = args.cpustat
    log_suffix = (args.log_suffix
                  or os.environ.get("STANZA_LOG_SUFFIX", "")
                  or socket.gethostname())

    from stanza_im.core import memstats, cpustats
    if cpustat:
        cpustats.start()
    # Level 1 (-m) is the cheap report; level 2 (-mm) adds tracemalloc.  The
    # deep tracing must start early to capture the whole session's allocations,
    # but it is only enabled when explicitly requested.
    if memstat >= 2:
        memstats.start_tracking()

    configure_logging(debug, xml_dump, file_log, log_suffix=log_suffix)
    # Read the [performance] tuning before Qt/WebEngine initialise (the flags
    # must be in the environment before the first QWebEngineProfile is used).
    from stanza_im.core.storage import Config
    startup_cfg = Config()
    perf = startup_cfg.performance
    apply_memory_flags()
    apply_media_flags(bool(getattr(perf, "qtmm_hw_decode", False)))
    defer_build = bool(getattr(perf, "defer_ui_build", True))
    omemo_mode = str(getattr(perf, "omemo_load_mode", "lazy") or "lazy")
    # Turn the heavy subsystems off entirely before anything imports them.
    # The QML chat renderer disables WebEngine everywhere, not only in chat.
    webengine_mode = str(getattr(perf, "webengine_mode", "full") or "full")
    renderer = str(getattr(startup_cfg.chat, "renderer", "webengine")
                   or "webengine")
    from stanza_im.include import constants
    use_webengine = constants.resolve_webengine_enabled(
        webengine_mode, renderer)
    if use_webengine:
        apply_chromium_flags(getattr(perf, "webengine_memory_mode",
                                     "moderate"))
    constants.set_webengine_enabled(use_webengine)
    if omemo_mode == "off":
        from stanza_im.xmpp.omemo import availability
        availability.set_disabled(True)
    if debug:
        logger.info("Debug logging enabled (-d)")
    if xml_dump:
        logger.info("Raw XML message dump enabled (-x)")
    if memstat >= 2:
        logger.info("Memory statistics enabled (-mm, deep tracemalloc)")
    elif memstat:
        logger.info("Memory statistics enabled (-m)")
    if cpustat:
        logger.info("CPU statistics enabled (%s)", "-CC" if cpustat >= 2
                    else "-C")
    if file_log:
        logger.info("Detailed file logging enabled (-l): %s",
                    log_paths(log_suffix)[0])

    # Keep Qt's own cache/data paths in the same XDG directory as our stores.
    # Using the display name ("Stanza IM") here made Qt create a second
    # ~/.cache/Stanza IM tree (qtpipelinecache, WebEngine profile).
    install_qt_message_filter()
    QtCore.QCoreApplication.setApplicationName("stanza-im")
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("stanza-im")
    app.setApplicationDisplayName(APP_NAME)
    app.setApplicationVersion(VERSION_DISPLAY)
    app.setQuitOnLastWindowClosed(False)

    from stanza_im.single_instance import SingleInstance
    instance = SingleInstance()
    if instance.forward(initial_uris, raise_window=True, timeout_ms=400):
        return 0
    if not instance.listen():
        # A race with another starting instance: try forwarding once more.
        if instance.forward(initial_uris, raise_window=True, timeout_ms=400):
            return 0
        logger.warning("Single-instance socket unavailable; continuing alone")
        instance = None

    import qasync
    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)
    _loop = loop

    from stanza_im.ui.main_window import MainWindow

    window = MainWindow(app, defer=defer_build, initial_uris=initial_uris)
    if instance is not None:
        instance.uris_received.connect(window.enqueue_uris)
        window._single_instance = instance
        app.aboutToQuit.connect(instance.close)
    window.show()
    if defer_build:
        # Build the heavy widgets only after the login window is on screen.
        QtCore.QTimer.singleShot(0, window.build_deferred)

    # Ctrl+C: run the same graceful shutdown as the tray/menu Quit (flush the
    # unread/roster state, disconnect, cancel tasks, quit) instead of letting
    # KeyboardInterrupt escape the Qt/qasync loop (which printed a traceback in
    # eventFilter and aborted Qt).  add_signal_handler is available because
    # qasync.QEventLoop subclasses the Unix selector loop.
    import signal

    def _on_sigint():
        if getattr(window, "_shutting_down", False):
            # A second Ctrl+C during a slow shutdown forces an immediate exit.
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            os._exit(130)
        window._quit()

    try:
        loop.add_signal_handler(signal.SIGINT, _on_sigint)
    except (NotImplementedError, RuntimeError, ValueError):
        # Fallback: a plain handler plus a keep-alive timer, so Python gets a
        # chance to run it while the Qt loop is otherwise idle.
        signal.signal(signal.SIGINT, lambda *_: _on_sigint())
        _sigint_timer = QtCore.QTimer()
        _sigint_timer.timeout.connect(lambda: None)
        _sigint_timer.start(200)

    def _probe_omemo():
        # Importing the OMEMO backends pulls in xmlschema/oldmemo/twomemo
        # (hundreds of ms up to a few seconds cold).  Run it after the window
        # is up so it never starves the login window's construction/paint; in
        # the "load at startup" mode it also does the real import now, in the
        # default "lazy" mode the real import happens at login.
        from stanza_im.xmpp.omemo import availability
        if omemo_mode == "startup":
            availability.verify()
        availability.log_availability()

    QtCore.QTimer.singleShot(200, _probe_omemo)

    if memstat:
        # Report off the startup path, then periodically.  The cheap report is
        # near-free; the deep (tracemalloc) snapshot runs in a worker thread.
        QtCore.QTimer.singleShot(1000, lambda: memstats.report(logger))
        timer = QtCore.QTimer()
        timer.timeout.connect(lambda: memstats.report(logger))
        timer.start(60_000)
    if cpustat:
        # CPU reporting is independent of -m and uses the same cadence.
        QtCore.QTimer.singleShot(
            1000, lambda: cpustats.report(logger, detailed=cpustat >= 2))
        cpu_timer = QtCore.QTimer()
        cpu_timer.timeout.connect(
            lambda: cpustats.report(logger, detailed=cpustat >= 2))
        cpu_timer.start(60_000)

    logger.info("%s %s started", APP_NAME, VERSION_DISPLAY)

    with loop:
        exit_code = loop.run_forever()

    logger.info("Shutting down (exit code %d)", exit_code)
    return exit_code
