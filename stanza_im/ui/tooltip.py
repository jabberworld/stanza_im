"""Shared rich-text tooltip popup.

A small frameless, click-through window used wherever a tooltip needs rich
content or an avatar image (the built-in Qt tooltips are plain-text only).
"""
from __future__ import annotations

from PyQt6 import QtCore, QtGui, QtWidgets

from stanza_im.ui import theme
from stanza_im.include.avatars import usable_avatar

_SHOW_DELAY_MS = 350
_OFFSET = QtCore.QPoint(16, 14)
_MARGIN = 8

# Avatar size in logical px (configurable via ``set_avatar_size``).
_AVATAR_SIZE = [64]

# Popup text font (configurable via ``set_font``; ""/0 = the system default).
_FONT = [("", 0)]


def set_avatar_size(size: int) -> None:
    """Set the avatar size (px) used by the shared tooltip popup."""
    value = int(size or 0)
    _AVATAR_SIZE[0] = value if value >= 16 else 64


def set_font(family: str, size: int) -> None:
    """Set the popup's font family/point size ("" / 0 = the system default)."""
    _FONT[0] = (str(family or ""), int(size or 0))


class _ToolTipWindow(QtWidgets.QWidget):
    """Frameless rich-text popup with an optional avatar image."""

    def __init__(self):
        super().__init__(None,
                         QtCore.Qt.WindowType.ToolTip
                         | QtCore.Qt.WindowType.FramelessWindowHint
                         | QtCore.Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)

        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(8, 6, 8, 6)
        row.setSpacing(8)
        self._avatar = QtWidgets.QLabel(self)
        self._avatar.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        self._avatar.hide()
        row.addWidget(self._avatar)
        self._label = QtWidgets.QLabel(self)
        self._label.setTextFormat(QtCore.Qt.TextFormat.RichText)
        self._label.setWordWrap(False)
        row.addWidget(self._label, 1)

    def _apply_style(self) -> None:
        pal = theme.app_palette()
        base = pal.color(QtGui.QPalette.ColorRole.ToolTipBase)
        text = pal.color(QtGui.QPalette.ColorRole.ToolTipText)
        # Some platform themes leave the ToolTip roles light even when the
        # window palette is dark; keep the popup consistent with the active
        # scheme.  Explicit custom tooltip colours are not configurable here.
        if theme.is_dark(pal) and base.lightnessF() >= 0.5:
            base = pal.color(QtGui.QPalette.ColorRole.Base)
            text = pal.color(QtGui.QPalette.ColorRole.Text)
        if base.lightnessF() < 0.5 and text.lightnessF() < 0.5:
            text = theme.contrasting_text(base)
        elif base.lightnessF() >= 0.5 and text.lightnessF() >= 0.5:
            text = theme.contrasting_text(base)
        self.setStyleSheet(
            f"QWidget {{ background-color: {base.name()}; "
            f"color: {text.name()}; border: none; }}")
        family, size = _FONT[0]
        font = QtGui.QFont()
        if family:
            font.setFamily(family)
        if size:
            font.setPointSize(int(size))
        self._label.setFont(font)
        self._avatar.setFont(font)

    def set_content(self, html: str, avatar_path: str | None,
                    wrap: bool = False, max_width: int = 0) -> None:
        self._apply_style()
        # Undo a width clamp left by a previous, very wide tooltip.
        self.setMinimumWidth(0)
        self.setMaximumWidth(16777215)
        self._label.setWordWrap(bool(wrap))
        if wrap and max_width > 0:
            self._label.setMaximumWidth(int(max_width))
        else:
            self._label.setMaximumWidth(16777215)  # QWIDGETSIZE_MAX
        self._label.setText(html)
        avatar_path = usable_avatar(avatar_path)
        if avatar_path:
            pix = QtGui.QPixmap(avatar_path)
            size = _AVATAR_SIZE[0]
            avatar = pix if pix.isNull() else pix.scaled(
                size, size, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation)
            self._avatar.setPixmap(avatar)
            self._avatar.show()
        else:
            self._avatar.clear()
            self._avatar.hide()


_WINDOW: _ToolTipWindow | None = None
_TIMER: QtCore.QTimer | None = None
# global_pos, html, avatar_path, wrap, max_width
_PENDING: list = [QtCore.QPoint(), "", None, False, 0]
# The row/widget that owns the pending popup.  Re-arming the same owner on
# every mouse-move event must not restart the delay, otherwise a slightly
# jittery pointer can keep a tooltip from ever appearing.
_PENDING_KEY: list = [None]


def _window() -> _ToolTipWindow:
    global _WINDOW
    if _WINDOW is None:
        _WINDOW = _ToolTipWindow()
    return _WINDOW


def _place(pos: QtCore.QPoint) -> QtCore.QPoint:
    """Place the popup near *pos* without covering the pointer or the screen edge."""
    win = _window()
    win.adjustSize()
    size = win.size()
    screen = QtWidgets.QApplication.screenAt(pos) \
        or QtWidgets.QApplication.primaryScreen()
    if screen is None:
        return pos + _OFFSET
    area = screen.availableGeometry()
    # Never let a wide (unwrapped) tooltip fall off the screen sideways.
    limit_w = max(120, area.width() - 2 * _MARGIN)
    limit_h = max(60, area.height() - 2 * _MARGIN)
    if size.width() > limit_w:
        # Pin the width (the label clips or wraps): a plain resize is
        # ignored because the label's minimum hint is the huge text width.
        win.setFixedWidth(limit_w)
        win.adjustSize()
        size = win.size()
    if size.height() > limit_h:
        win.resize(size.width(), limit_h)
        size = win.size()

    min_x = area.left() + _MARGIN
    max_x = area.left() + area.width() - size.width() - _MARGIN
    min_y = area.top() + _MARGIN
    max_y = area.top() + area.height() - size.height() - _MARGIN
    if max_x < min_x:
        max_x = min_x
    if max_y < min_y:
        max_y = min_y

    offset_x, offset_y = _OFFSET.x(), _OFFSET.y()
    candidates = [
        QtCore.QPoint(pos.x() + offset_x, pos.y() + offset_y),
        QtCore.QPoint(pos.x() + offset_x,
                      pos.y() - offset_y - size.height()),
        QtCore.QPoint(pos.x() - offset_x - size.width(),
                      pos.y() + offset_y),
        QtCore.QPoint(pos.x() - offset_x - size.width(),
                      pos.y() - offset_y - size.height()),
    ]

    def _clamp(point: QtCore.QPoint) -> QtCore.QPoint:
        return QtCore.QPoint(
            min(max(min_x, point.x()), max_x),
            min(max(min_y, point.y()), max_y),
        )

    for point in candidates:
        if (min_x <= point.x() <= max_x
                and min_y <= point.y() <= max_y):
            return point

    for point in candidates:
        placed = _clamp(point)
        if not QtCore.QRect(placed, size).contains(pos):
            return placed
    return _clamp(candidates[0])


def _show_now(global_pos: QtCore.QPoint, html: str,
              avatar_path: str | None, wrap: bool = False,
              max_width: int = 0) -> None:
    win = _window()
    win.set_content(html, avatar_path, wrap=wrap, max_width=max_width)
    win.move(_place(global_pos))
    win.show()
    win.raise_()


def show(global_pos: QtCore.QPoint, html: str,
         avatar_path: str | None = None, wrap: bool = False,
         max_width: int = 0, key=None) -> None:
    """Schedule a popup near *global_pos*.

    *key* identifies the hovered owner (e.g. a roster JID).  Repeated calls
    for the same key keep the already running delay instead of restarting it.

    *wrap* breaks long lines at *max_width* px (0 = leave the label's own
    maximum), which keeps a long conference subject readable instead of
    producing a tooltip wider than the screen.
    """
    global _TIMER
    if _TIMER is None:
        _TIMER = QtCore.QTimer()
        _TIMER.setSingleShot(True)
        _TIMER.timeout.connect(
            lambda: _show_now(*_PENDING))
    if (key is not None and _PENDING_KEY[0] == key
            and _TIMER.isActive()):
        return
    _PENDING_KEY[0] = key
    _PENDING[:] = [global_pos, html, avatar_path, bool(wrap), int(max_width)]
    _TIMER.start(_SHOW_DELAY_MS)


def is_visible() -> bool:
    """Whether the rich-text popup is currently on screen."""
    return bool(_WINDOW is not None and _WINDOW.isVisible())


def is_pending(key) -> bool:
    """Whether *key* still owns the running show-delay timer."""
    return bool(_TIMER is not None and _TIMER.isActive()
                and _PENDING_KEY[0] == key)


def hide() -> None:
    """Cancel any pending popup and hide the current one."""
    if _TIMER is not None:
        _TIMER.stop()
    if _WINDOW is not None:
        _WINDOW.hide()