"""Roster style — QPainter-based rendering of roster items.

This is the pluggable rendering strategy for the roster widget.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass

from PyQt6 import QtCore, QtGui, QtWidgets

from stanza_im.include import pep
from stanza_im.include.avatars import rounded_avatar
from stanza_im.ui import icons as icons_mod
from stanza_im.ui import theme


@dataclass
class GroupItem:
    """A roster group (expandable section)."""
    name: str
    expanded: bool = True
    online_count: int = 0
    total_count: int = 0
    single_count: bool = False
    height: int = 24


@dataclass
class UserItem:
    """A single contact in the roster."""
    jid: str
    name: str
    group: str
    status: str = "offline"
    status_message: str = ""
    icon_key: str = "offline"
    avatar_path: str | None = None
    is_hidden: bool = False
    unread_count: int = 0
    unread_mentions: int = 0
    mood: str = ""
    activity: str = ""
    tune: str = ""
    location: str = ""
    blocked: bool = False
    client_icon: str = ""
    meta_parent_jid: str | None = None
    meta_children: list | None = None

    def __post_init__(self):
        if self.meta_children is None:
            self.meta_children = []


class RosterStyle:
    """Default QPainter roster renderer.

    Draws group headers and user items with avatar, name, status icon and
    status message.  The height of user items is dynamic: taller when a
    status message is present.

    Background colors are configurable via :meth:`set_colors`; unset values
    fall back to the application palette (``Base`` for the list, ``Window`` for
    the group stripe) so light and dark desktop themes are both readable.
    """

    GROUP_HEIGHT = 26
    USER_HEIGHT_SHORT = 32
    USER_HEIGHT_TALL = 52
    ICON_SIZE = 16
    STATUS_ICON_DRAW = 24        # rendered status icon size (source 32x32)
    AVATAR_SIZE = 24
    MOOD_ACTIVITY_SIZE = 16
    CLIENT_ICON_SIZE = 16
    MARGIN_LEFT = 6
    STATUS_MSG_MAX_WIDTH = 180

    def __init__(self, bg_color: str = "", group_bg_color: str = "",
                 show_avatars: bool = True, show_activity: bool = True,
                 show_mood: bool = True, show_clients: bool = True):
        self._bg_color: QtGui.QColor | None = None
        self._group_bg_color: QtGui.QColor | None = None
        self._show_avatars = bool(show_avatars)
        self._show_activity = bool(show_activity)
        self._show_mood = bool(show_mood)
        self._show_clients = bool(show_clients)
        self._avatar_radius_pct = 20
        # Scaled/rounded pixmaps are created once per (file, size, radius)
        # instead of on every paint: a roster repaint otherwise churns a native
        # QPixmap per avatar/icon row, which glibc keeps until the next trim.
        self._pixmaps: dict[tuple, QtGui.QPixmap] = {}
        self.set_colors(bg_color, group_bg_color)

    def set_options(self, show_avatars: bool = True,
                    show_activity: bool = True, show_mood: bool = True,
                    show_clients: bool = True) -> None:
        """Configure which roster elements are rendered: vCard avatar, PEP
        activity and mood icons, and the client (XEP-0115 caps) icon."""
        self._show_avatars = bool(show_avatars)
        self._show_activity = bool(show_activity)
        self._show_mood = bool(show_mood)
        self._show_clients = bool(show_clients)

    def set_avatar_radius(self, radius_pct: int) -> None:
        """Set the roster avatar corner rounding (0 = square, 100 = circle)."""
        self._avatar_radius_pct = max(0, min(100, int(radius_pct or 0)))

    _PIXMAP_CACHE_LIMIT = 256

    def clear_pixmaps(self) -> None:
        """Drop the scaled-icon cache (e.g. after an avatar changed)."""
        self._pixmaps.clear()

    def invalidate_avatar(self, path: str) -> None:
        """Drop cached scaled variants of one avatar file only."""
        path = str(path or "")
        if not path:
            return
        stale = [
            key for key in self._pixmaps
            if key and key[0] and key[0][0] == "avatar" and key[0][1] == path
        ]
        for key in stale:
            self._pixmaps.pop(key, None)

    def _scaled(self, key: tuple, pixmap: QtGui.QPixmap, size: int,
                radius: int | None = None) -> QtGui.QPixmap:
        """Scale (and optionally round) *pixmap*, caching the result."""
        cache_key = (key, int(size),
                     None if radius is None else int(radius))
        cached = self._pixmaps.get(cache_key)
        if cached is not None and not cached.isNull():
            return cached
        if radius is None:
            scaled = pixmap.scaled(
                size, size, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation)
        else:
            scaled = rounded_avatar(pixmap, size, radius)
        if len(self._pixmaps) >= self._PIXMAP_CACHE_LIMIT:
            # A simple FIFO bound; a roster shows far fewer icons at once.
            self._pixmaps.pop(next(iter(self._pixmaps)))
        self._pixmaps[cache_key] = scaled
        return scaled

    @staticmethod
    def _parse(value) -> QtGui.QColor | None:
        color = QtGui.QColor(str(value or ""))
        return color if color.isValid() else None

    def set_colors(self, bg_color: str = "", group_bg_color: str = "") -> None:
        """Configure the roster background and group-stripe colors."""
        self._bg_color = self._parse(bg_color)
        self._group_bg_color = self._parse(group_bg_color)

    def bg_color(self) -> QtGui.QColor | None:
        """The explicit roster background colour (None = use the palette)."""
        return self._bg_color

    def group_bg_color(self) -> QtGui.QColor | None:
        """The group-stripe color (None = keep the palette ``Window``)."""
        return self._group_bg_color

    def _palette(self) -> QtGui.QPalette:
        """Return the application default palette (available without a widget)."""
        return theme.app_palette()

    def fill_color(self) -> QtGui.QColor:
        """The roster background: the custom colour or palette ``Base``."""
        return self._bg_color or self._palette().color(
            QtGui.QPalette.ColorRole.Base)

    def group_fill_color(self) -> QtGui.QColor:
        """The group stripe: the custom colour or palette ``Window``."""
        return self._group_bg_color or self._palette().color(
            QtGui.QPalette.ColorRole.Window)

    def _text_on(self, background: QtGui.QColor,
                 role: QtGui.QPalette.ColorRole
                 = QtGui.QPalette.ColorRole.Text,
                 custom: bool = False) -> QtGui.QColor:
        """Text colour for *background* (custom colours use contrast)."""
        if custom:
            return theme.contrasting_text(background)
        return self._palette().color(role)

    @staticmethod
    def _secondary_on(background: QtGui.QColor,
                      text: QtGui.QColor) -> QtGui.QColor:
        """Dimmed secondary text that remains readable on *background*."""
        return theme.muted_color(text, background)

    @staticmethod
    def _status_font(base: QtGui.QFont) -> QtGui.QFont:
        """The smaller italic font used for the status message."""
        font = QtGui.QFont(base)
        font.setItalic(True)
        font.setPointSize(max(font.pointSize() - 1, 7))
        return font

    @staticmethod
    def _body_height(metrics: QtGui.QFontMetricsF,
                     text: str) -> float:
        """Visual letter body height: no ascenders or descenders.

        Mixed/upper-case strings use the cap height (``Bob``), while a fully
        lower-case string uses the x-height (``bob``).  This keeps the
        descender of ``р``/``g`` and the ascender of ``b`` out of the
        vertical alignment.
        """
        text = str(text or "")
        if any(char.isupper() or char.isdigit() for char in text):
            height = metrics.capHeight()
        else:
            height = metrics.xHeight()
        if height <= 0:
            height = metrics.height() * 0.7
        return max(1.0, height)

    @classmethod
    def name_baseline(cls, icon_top: float, icon_height: float,
                      metrics: QtGui.QFontMetricsF, text: str,
                      has_status: bool) -> float:
        """Baseline for the contact name relative to the status icon."""
        body = cls._body_height(metrics, text)
        if has_status:
            return float(icon_top) + body
        return float(icon_top) + (float(icon_height) + body) / 2.0

    @staticmethod
    def status_baseline(icon_top: float, icon_height: float) -> float:
        """Baseline for the status message (its body bottom = icon bottom)."""
        return float(icon_top) + float(icon_height)

    def user_height(self, item: UserItem,
                    font: QtGui.QFont | None = None) -> int:
        """Row height for *item*, growing with the configured roster font."""
        base = font or QtWidgets.QApplication.font()
        metrics = QtGui.QFontMetricsF(base)
        name = item.name or item.jid
        body = self._body_height(metrics, name)
        first_line = (item.status_message.splitlines() or [""])[0]
        if first_line:
            status = QtGui.QFontMetricsF(self._status_font(base))
            # The icon is vertically centred; include room for the name's
            # full ascender/descender and the status line's ascender/descender.
            need = max(
                24.0,
                24 + 2 * (metrics.ascent() - body),
                2 * (body + metrics.descent()) - 24,
                2 * status.ascent() - 24,
                24 + 2 * status.descent(),
            ) + 2
            return max(self.USER_HEIGHT_TALL, int(math.ceil(need)))
        need = max(
            24.0,
            2 * metrics.ascent() - body,
            body + 2 * metrics.descent(),
            metrics.height() + 2,
        )
        return max(self.USER_HEIGHT_SHORT, int(math.ceil(need)))

    @staticmethod
    def badge_text(item: UserItem) -> str:
        """Unread badge label: ``N``, or ``N / M`` with mention counters.

        In a conference the second number counts the unread messages that
        mention our own nickname, so a busy room stays readable at a glance.
        """
        mentions = getattr(item, "unread_mentions", 0) or 0
        if mentions > 0:
            return "%d / %d" % (item.unread_count, mentions)
        return str(item.unread_count)

    def group_height(self, font: QtGui.QFont | None = None) -> int:
        base = font or QtWidgets.QApplication.font()
        group_font = QtGui.QFont(base)
        group_font.setBold(True)
        group_font.setPointSize(group_font.pointSize() - 1)
        metrics = QtGui.QFontMetricsF(group_font)
        return max(self.GROUP_HEIGHT, int(math.ceil(metrics.height() + 6)))

    def paint_group(self, painter: QtGui.QPainter, item: GroupItem,
                    rect: QtCore.QRect, is_selected: bool) -> None:
        """Draw a group header stripe."""
        painter.save()

        # Background stripe
        bg = self.group_fill_color()
        painter.fillRect(rect, bg)
        text_color = self._text_on(
            bg, QtGui.QPalette.ColorRole.WindowText,
            custom=self._group_bg_color is not None)
        secondary_color = self._secondary_on(bg, text_color)
        # Drop-target highlight (drag a contact onto this group).
        if is_selected:
            painter.fillRect(rect, QtGui.QColor(60, 120, 216, 70))
            painter.setPen(QtGui.QPen(QtGui.QColor(60, 120, 216), 1))
            painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            painter.drawRect(rect.adjusted(0, 0, -1, -1))

        # Expand/collapse arrow
        arrow_x = rect.left() + 4
        arrow_y = rect.top() + rect.height() // 2
        if item.expanded:
            points = [
                QtCore.QPoint(arrow_x, arrow_y - 3),
                QtCore.QPoint(arrow_x + 5, arrow_y - 3),
                QtCore.QPoint(arrow_x + 2, arrow_y + 2),
            ]
        else:
            points = [
                QtCore.QPoint(arrow_x, arrow_y - 3),
                QtCore.QPoint(arrow_x + 5, arrow_y),
                QtCore.QPoint(arrow_x, arrow_y + 3),
            ]
        painter.setBrush(text_color)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.drawPolygon(QtGui.QPolygon(points))

        # Group name
        font = painter.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() - 1)
        painter.setFont(font)
        painter.setPen(text_color)
        text_rect = QtCore.QRect(rect.left() + 16, rect.top(),
                                 rect.width() - 16, rect.height())
        painter.drawText(text_rect,
                         QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft,
                         item.name)

        # Online/total count "(3/7)" on the right
        count_text = (str(item.total_count) if item.single_count
                      else f"({item.online_count}/{item.total_count})")
        painter.setPen(secondary_color)
        count_rect = QtCore.QRect(rect.right() - 60, rect.top(),
                                  56, rect.height())
        painter.drawText(count_rect,
                         QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignRight,
                         count_text)

        painter.restore()

    def paint_user(self, painter: QtGui.QPainter, item: UserItem,
                   rect: QtCore.QRect, is_selected: bool) -> None:
        """Draw a contact row: status icon (left), name, status message and,
        when available, the vCard avatar (right)."""
        painter.save()
        base_font = painter.font()

        pal = self._palette()

        # Selection highlight
        row_bg = self.fill_color()
        if is_selected:
            row_bg = pal.color(QtGui.QPalette.ColorRole.Highlight)
            painter.fillRect(rect, row_bg)
            text_color = pal.color(QtGui.QPalette.ColorRole.HighlightedText)
        else:
            text_color = self._text_on(
                row_bg, custom=self._bg_color is not None)
        secondary_color = self._secondary_on(row_bg, text_color)

        x = rect.left() + self.MARGIN_LEFT
        y = rect.top()
        icon_y = y + (rect.height() - self.STATUS_ICON_DRAW) // 2

        # Status icon (always, left-aligned).  Source is 32x32, drawn at
        # STATUS_ICON_DRAW px.
        icons = icons_mod.icons
        if icons:
            status_pixmap = icons.get_status_icon(item.icon_key, "32x32")
            if not status_pixmap.isNull():
                scaled = self._scaled(("status", item.icon_key),
                                      status_pixmap, self.STATUS_ICON_DRAW)
                painter.drawPixmap(x, icon_y, scaled)

        # Text block (name + status message) between status icon and avatar.
        name_x = x + self.STATUS_ICON_DRAW + 8
        avail_right = rect.right() - 8
        if self._show_avatars and item.avatar_path and icons:
            ipix = icons.get(item.avatar_path)
            if not ipix.isNull():
                scaled = self._scaled(("avatar", item.avatar_path), ipix,
                                      self.AVATAR_SIZE,
                                      self._avatar_radius_pct)
                ax = avail_right - self.AVATAR_SIZE
                ay = y + (rect.height() - self.AVATAR_SIZE) // 2
                painter.drawPixmap(ax, ay, scaled)
                avail_right -= self.AVATAR_SIZE + 6

        # Client (XEP-0115 caps) icon, between the avatar and the other icons.
        if self._show_clients and item.client_icon and icons:
            cpix = icons.get(item.client_icon)
            if not cpix.isNull():
                scaled = self._scaled(("client", item.client_icon), cpix,
                                      self.CLIENT_ICON_SIZE)
                cx = avail_right - self.CLIENT_ICON_SIZE
                cy = y + (rect.height() - self.CLIENT_ICON_SIZE) // 2
                painter.drawPixmap(cx, cy, scaled)
                avail_right -= self.CLIENT_ICON_SIZE + 4

        # PEP activity/mood icons: drawn between the text and the avatar
        # (visible order: name, badge, mood, activity, client, avatar).
        for enabled, value, path_getter in (
                (self._show_activity, item.activity, pep.activity_icon_path),
                (self._show_mood, item.mood, pep.mood_icon_path)):
            if enabled and value and icons:
                el_path = path_getter(value)
                if el_path:
                    el_pix = icons.get(el_path)
                    if not el_pix.isNull():
                        scaled = self._scaled(("pep", el_path), el_pix,
                                              self.MOOD_ACTIVITY_SIZE)
                        ex = avail_right - self.MOOD_ACTIVITY_SIZE
                        ey = y + (rect.height() - self.MOOD_ACTIVITY_SIZE) // 2
                        painter.drawPixmap(ex, ey, scaled)
                        avail_right -= self.MOOD_ACTIVITY_SIZE + 4

        # Unread badge: leftmost of the right-side icons, right after the name
        # (drawn after the mood/activity loop, so it sits closest to the text).
        if item.unread_count > 0:
            badge_text = self.badge_text(item)
            badge_font = painter.font()
            badge_font.setBold(True)
            badge_font.setPointSize(8)
            painter.setFont(badge_font)
            badge_w = max(16, painter.fontMetrics().horizontalAdvance(badge_text) + 8)
            badge_rect = QtCore.QRect(avail_right - badge_w - 4,
                                      y + (rect.height() - 14) // 2,
                                      badge_w, 14)
            painter.setPen(QtCore.Qt.GlobalColor.white)
            painter.setBrush(QtGui.QColor(220, 50, 50))
            painter.drawRoundedRect(badge_rect, 7, 7)
            painter.drawText(badge_rect, QtCore.Qt.AlignmentFlag.AlignCenter, badge_text)
            avail_right -= badge_w + 6
            # Restore the widget font: otherwise the badge's small bold font
            # would be used for the name/status (the roster font settings
            # would be ignored for contacts with unread messages).
            painter.setFont(base_font)

        display_name = item.name if item.name else item.jid
        first_line = (item.status_message.splitlines() or [""])[0]
        name_font = QtGui.QFont(base_font)
        if getattr(item, "blocked", False):
            name_font.setStrikeOut(True)
        painter.setFont(name_font)
        name_metrics = QtGui.QFontMetricsF(name_font)
        baseline = self.name_baseline(
            icon_y, self.STATUS_ICON_DRAW, name_metrics, display_name,
            bool(first_line))
        name_clip = QtCore.QRectF(
            name_x, rect.top(), max(0, avail_right - name_x),
            rect.height())
        painter.save()
        painter.setClipRect(name_clip)
        painter.setPen(text_color)
        painter.drawText(QtCore.QPointF(name_x, baseline), display_name)
        painter.restore()

        # Status message (if present): first line only.  Its body bottom sits
        # on the icon bottom; descenders extend below it intentionally.
        if first_line:
            painter.setPen(secondary_color)
            sm_font = self._status_font(base_font)
            painter.setFont(sm_font)
            sm_baseline = self.status_baseline(
                icon_y, self.STATUS_ICON_DRAW)
            sm_width = min(self.STATUS_MSG_MAX_WIDTH, avail_right - name_x)
            clipped = first_line[:40] + ("…" if len(first_line) > 40 else "")
            painter.save()
            painter.setClipRect(QtCore.QRectF(
                name_x, rect.top(), max(0, sm_width), rect.height()))
            painter.drawText(QtCore.QPointF(name_x, sm_baseline), clipped)
            painter.restore()

        painter.restore()
