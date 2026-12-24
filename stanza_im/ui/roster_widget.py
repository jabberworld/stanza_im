"""Custom-painted roster widget (QPainter-based, no QTreeView)."""
from __future__ import annotations

import logging

from PyQt6 import QtCore, QtGui, QtWidgets

from stanza_im.include.enumerators import SHOW_ORDER
from stanza_im.ui import tooltip as tooltip_mod
from stanza_im.ui.font_zoom import FontZoomMixin, wheel_font_size
from stanza_im.ui.roster_style import RosterStyle, GroupItem, UserItem

logger = logging.getLogger(__name__)


class RosterWidget(FontZoomMixin, QtWidgets.QWidget):
    """A fully custom-painted contact list.

    Renders groups and contacts using QPainter.  Supports:
    - Expand/collapse groups
    - Click, double-click, context menu (contact and group)
    - Keyboard navigation
    - Drag-and-drop a contact onto a group
    - Dynamic item heights
    """

    contact_clicked = QtCore.pyqtSignal(str)         # jid
    contact_double_clicked = QtCore.pyqtSignal(str)   # jid
    contact_context_menu = QtCore.pyqtSignal(str, QtCore.QPoint)  # jid, global_pos
    group_context_menu = QtCore.pyqtSignal(str, QtCore.QPoint)    # group, global_pos
    contact_dropped_on_group = QtCore.pyqtSignal(str, str)  # jid, target group
    group_toggled = QtCore.pyqtSignal(str, bool)  # group name, expanded
    roster_font_zoom_requested = QtCore.pyqtSignal(int)  # new size (pt)
    selection_changed = QtCore.pyqtSignal(str)  # selected jid, or "" when cleared

    def __init__(self, parent=None):
        super().__init__(parent)
        self._style = RosterStyle()
        self._groups: dict[str, GroupItem] = {}
        self._users: list[UserItem] = []
        self._sorted_groups: list[str] = []
        self._sorted_users: dict[str, list[UserItem]] = {}
        self._leading_groups: set[str] = set()
        self._trailing_groups: set[str] = set()
        self._collapsed_groups: set[str] = set()
        self._selected_jid: str | None = None
        self._hover_jid: str | None = None
        self._search_text: str = ""
        self._filter: str = ""
        self._show_offline = True
        self._show_offline_groups = False
        self._sort_by_status = True
        self._sort_by_unread = True
        self._show_groups = True
        self._flat_sorted: list[UserItem] = []
        self._press_pos: QtCore.QPoint | None = None
        self._press_jid: str | None = None
        self._drop_group: str | None = None
        self._batch_depth = 0

        self.setMouseTracking(True)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(True)
        self._tooltip_provider = None

    def setFont(self, font: QtGui.QFont) -> None:
        """Apply a new roster font and recompute font-dependent row heights."""
        super().setFont(font)
        if getattr(self, "_style", None) is not None:
            self._recalc_heights()
            self.update()

    # Drag-and-drop: move a contact onto a target group (header or row).
    _DRAG_MIME = "application/x-stanza-roster-jid"

    # ── Public API ────────────────────────────────────────────────

    def set_style(self, style: RosterStyle) -> None:
        self._style = style
        self._recalc_heights()
        self.update()

    def clear_pixmaps(self) -> None:
        """Drop the renderer's scaled-icon cache (an avatar changed)."""
        clear = getattr(self._style, "clear_pixmaps", None)
        if callable(clear):
            clear()
        self.update()

    def invalidate_avatar(self, path: str) -> None:
        """Drop only one avatar's scaled variants before repainting."""
        invalidate = getattr(self._style, "invalidate_avatar", None)
        if callable(invalidate):
            invalidate(path)
        else:
            clear = getattr(self._style, "clear_pixmaps", None)
            if callable(clear):
                clear()
        self.update()

    def set_tooltip_provider(self, provider) -> None:
        """Set a callable ``(jid) -> (html, avatar_path|None)`` used for
        contact tooltips (default: no tooltips)."""
        self._tooltip_provider = provider

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        """Ctrl+wheel over the roster changes the roster font size."""
        size = wheel_font_size(self.font(), event)
        if size is not None:
            self.roster_font_zoom_requested.emit(size)
            event.accept()
            return
        super().wheelEvent(event)

    def _group_sort_key(self, name: str):
        """Leading groups first, then contact groups, then trailing groups."""
        if name in self._leading_groups:
            rank = 0
        elif name in self._trailing_groups:
            rank = 2
        else:
            rank = 1
        return (rank, name.casefold())

    def _virtual_groups(self) -> set[str]:
        """Groups rendered by the app itself (leading + trailing)."""
        return self._leading_groups | self._trailing_groups

    def set_leading_groups(self, names) -> None:
        """Groups (e.g. the self-contact) that always sort before the rest."""
        self._leading_groups = set(names or ())
        self._sorted_groups.sort(key=self._group_sort_key)
        self.update()

    def set_trailing_groups(self, names) -> None:
        """Groups (e.g. conferences) that always sort after the rest."""
        self._trailing_groups = set(names or ())
        self._sorted_groups.sort(key=self._group_sort_key)
        self.update()

    def set_collapsed_groups(self, names) -> None:
        """Restore persisted collapsed group names."""
        self._collapsed_groups = {str(name) for name in (names or ()) if name}
        for name, item in self._groups.items():
            item.expanded = name not in self._collapsed_groups
        self._recalc_heights()
        self.update()

    def collapsed_groups(self) -> list[str]:
        """Names of the currently collapsed groups."""
        return sorted(self._collapsed_groups)

    def add_group(self, name: str) -> GroupItem:
        if name not in self._groups:
            item = GroupItem(name=name,
                             expanded=name not in self._collapsed_groups)
            self._groups[name] = item
            self._sorted_groups.append(name)
            self._sorted_groups.sort(key=self._group_sort_key)
        return self._groups[name]

    def begin_batch(self) -> None:
        """Defer sorting, height recalculation and repaints for a bulk load."""
        self._batch_depth += 1

    def end_batch(self) -> None:
        """Finish a :meth:`begin_batch` block and repaint once."""
        if self._batch_depth <= 0:
            return
        self._batch_depth -= 1
        if self._batch_depth:
            return
        self._rebuild_sorted()
        self._recalc_heights()
        self.update()

    def add_user(self, user: UserItem) -> None:
        self._users.append(user)
        self.add_group(user.group)
        self._sorted_users.setdefault(user.group, []).append(user)
        if not self._batch_depth:
            self._recalc_heights()
            self.update()

    def update_user(self, jid: str, **kwargs) -> None:
        for user in self._users:
            if user.jid == jid:
                for k, v in kwargs.items():
                    if hasattr(user, k):
                        setattr(user, k, v)
                if not self._batch_depth:
                    self._recalc_heights()
                    self.update()
                return

    def set_blocked(self, jid: str, blocked: bool) -> None:
        """Mark every row of *jid* (all groups) as blocked and repaint."""
        changed = False
        for user in self._users:
            if user.jid == jid and user.blocked != blocked:
                user.blocked = blocked
                changed = True
        if changed:
            self.update()

    def set_client_icon(self, jid: str, path: str) -> None:
        """Set the client (caps) icon on every row of *jid* and repaint."""
        changed = False
        for user in self._users:
            if user.jid == jid and user.client_icon != path:
                user.client_icon = path
                changed = True
        if changed:
            self.update()

    def remove_user(self, jid: str) -> None:
        self._users = [u for u in self._users if u.jid != jid]
        if not self._batch_depth:
            self._rebuild_sorted()
            self._recalc_heights()
            self.update()

    def remove_group(self, name: str) -> None:
        """Drop an empty group (e.g. the virtual private-messages group)."""
        if name not in self._groups:
            return
        del self._groups[name]
        if name in self._sorted_groups:
            self._sorted_groups.remove(name)
        self._sorted_users.pop(name, None)
        self._recalc_heights()
        self.update()

    def clear(self) -> None:
        self._groups.clear()
        self._users.clear()
        self._sorted_groups.clear()
        self._sorted_users.clear()
        self._selected_jid = None
        self.update()

    def set_search_filter(self, text: str) -> None:
        self._filter = text.lower()
        self._recalc_heights()
        self.update()

    def set_show_offline(self, value: bool) -> None:
        """Show or hide contacts whose current presence is offline."""
        self._show_offline = value
        self._recalc_heights()
        self.update()

    def set_show_offline_groups(self, value: bool) -> None:
        """Show or hide contact groups whose members are all offline."""
        self._show_offline_groups = bool(value)
        self._recalc_heights()
        self.update()

    def set_sort_by_status(self, value: bool) -> None:
        """Sort contacts by presence first (chat→online→away→xa→dnd→offline)
        instead of alphabetically inside each group."""
        self._sort_by_status = value
        self._rebuild_sorted()
        self._recalc_heights()
        self.update()

    def set_sort_by_unread(self, value: bool) -> None:
        """Give contacts with unread messages priority in the sort order."""
        self._sort_by_unread = value
        self._rebuild_sorted()
        self._recalc_heights()
        self.update()

    def set_show_groups(self, value: bool) -> None:
        """Show real contacts as group sections, or as one flat list.

        With groups off the real contacts form a single list (sorted by the
        active options); the virtual groups (conferences, private messages)
        keep their headers.
        """
        self._show_groups = value
        self._rebuild_sorted()
        self._recalc_heights()
        self.update()

    def sort_and_update(self) -> None:
        self._rebuild_sorted()
        self._recalc_heights()
        self.update()

    # ── Geometry helpers ──────────────────────────────────────────

    def _sort_key(self, user: UserItem) -> tuple:
        """Sort key: unread first (optional), then presence or name, then name.

        With ``_sort_by_unread`` a contact carrying unread messages always
        precedes a read one; inside each part the presence rank (when
        ``_sort_by_status``) or the name orders them.
        """
        keys: list = []
        if self._sort_by_unread:
            keys.append(0 if user.unread_count > 0 else 1)
        if self._sort_by_status:
            status = user.status or "online"
            keys.append(SHOW_ORDER.get(status, SHOW_ORDER["offline"]))
        keys.append(user.name.casefold())
        return tuple(keys)

    def _rebuild_sorted(self) -> None:
        self._sorted_users.clear()
        for user in self._users:
            self._sorted_users.setdefault(user.group, []).append(user)
        for group in self._sorted_users:
            self._sorted_users[group].sort(key=self._sort_key)
        # Flat list of the real contacts (one row per JID, virtual groups
        # excluded) for the "groups off" display.
        flat: list[UserItem] = []
        seen: set[str] = set()
        virtual = self._virtual_groups()
        for user in self._users:
            if user.group in virtual or user.jid in seen:
                continue
            seen.add(user.jid)
            flat.append(user)
        flat.sort(key=self._sort_key)
        self._flat_sorted = flat

    def _filtered(self, users: list[UserItem]) -> list[UserItem]:
        """Apply the show-offline flag and the search filter to *users*.

        A search is an explicit request to find a contact, so it must not hide
        an offline match just because «Показывать оффлайн-контакты» is off.
        """
        if self._filter:
            return [u for u in users if self._filter in u.name.lower()
                    or self._filter in u.jid.lower()]
        if not self._show_offline:
            return [u for u in users if u.status != "offline"]
        return users

    def _visible_items(self) -> list[tuple[str, GroupItem | UserItem]]:
        """Return the list of items currently visible (respecting group
        expansion and search filter).

        With «Показывать группы» off the real contacts are drawn as one flat
        list and only the virtual groups (conferences, private messages) keep
        their header.
        """
        result: list[tuple[str, GroupItem | UserItem]] = []
        if not self._show_groups:
            for user in self._filtered(self._flat_sorted):
                result.append(("user", user))
        virtual = self._virtual_groups()
        for group_name in self._sorted_groups:
            if not self._show_groups and group_name not in virtual:
                continue
            group = self._groups[group_name]
            all_users = self._sorted_users.get(group_name, [])
            users = self._filtered(all_users)
            if self._filter and not users:
                continue
            if (self._show_groups and not self._show_offline_groups
                    and group_name not in virtual and not self._filter
                    and all_users
                    and all((u.status or "online") == "offline"
                            for u in all_users)
                    and not any(u.unread_count for u in all_users)):
                continue
            result.append(("group", group))
            if group.expanded:
                for user in users:
                    result.append(("user", user))
        return result

    def _total_height(self) -> int:
        h = 0
        for kind, item in self._visible_items():
            if kind == "group":
                h += self._style.group_height(self.font())
            else:
                h += self._style.user_height(item, self.font())
        return h

    def _item_rect(self, index: int) -> QtCore.QRect:
        y = 0
        for i, (kind, item) in enumerate(self._visible_items()):
            h = (self._style.group_height(self.font())
                 if kind == "group"
                 else self._style.user_height(item, self.font()))
            if i == index:
                return QtCore.QRect(0, y, self.width(), h)
            y += h
        return QtCore.QRect(0, y, self.width(), 0)

    def _item_at(self, y: int) -> tuple[str, GroupItem | UserItem] | None:
        cy = 0
        for kind, item in self._visible_items():
            h = (self._style.group_height(self.font())
                 if kind == "group"
                 else self._style.user_height(item, self.font()))
            if cy <= y < cy + h:
                return (kind, item)
            cy += h
        return None

    def _recalc_heights(self) -> None:
        if self._batch_depth:
            return
        h = self._total_height()
        self.setMinimumHeight(h)
        self.setMaximumHeight(16777215)
        self.updateGeometry()

    def _visible_user_jids(self) -> list[str]:
        """JIDs of users currently visible (group expansion + search filter)."""
        return [item.jid for kind, item in self._visible_items()
                if kind == "user"]

    def _select_jid(self, jid: str) -> None:
        self._selected_jid = jid
        self.update()
        self._scroll_to_jid(jid)

    def _scroll_to_jid(self, jid: str) -> None:
        """Best-effort: scroll the enclosing QScrollArea to reveal *jid*."""
        idx = next((i for i, (kind, item) in enumerate(self._visible_items())
                    if kind == "user" and item.jid == jid), -1)
        if idx < 0:
            return
        rect = self._item_rect(idx)
        scroll = self.parentWidget()
        while scroll is not None and not isinstance(scroll, QtWidgets.QScrollArea):
            scroll = scroll.parentWidget()
        if scroll is not None:
            scroll.verticalScrollBar().setValue(rect.y())

    # ── QWidget overrides ─────────────────────────────────────────

    def sizeHint(self) -> QtCore.QSize:
        return QtCore.QSize(200, self._total_height())

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing)

        dirty = event.rect()
        painter.fillRect(dirty, self._style.fill_color())
        cy = 0
        for kind, item in self._visible_items():
            if kind == "group":
                h = self._style.group_height(self.font())
                rect = QtCore.QRect(0, cy, self.width(), h)
                if rect.intersects(dirty):
                    self._style.paint_group(
                        painter, item, rect, item.name == self._drop_group)
                cy += h
            else:
                h = self._style.user_height(item, self.font())
                rect = QtCore.QRect(0, cy, self.width(), h)
                if rect.intersects(dirty):
                    is_sel = (item.jid == self._selected_jid)
                    self._style.paint_user(painter, item, rect, is_sel)
                cy += h

        painter.end()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        tooltip_mod.hide()
        self._press_pos = event.position().toPoint()
        self._press_jid = None
        hit = self._item_at(int(event.position().y()))
        if hit is None:
            if self._selected_jid is not None:
                self._selected_jid = None
                self.selection_changed.emit("")
            self.update()
            return
        kind, item = hit
        if kind == "group":
            # Only the left button toggles the group; a right click must open
            # the group menu without also collapsing/expanding it.
            if event.button() == QtCore.Qt.MouseButton.LeftButton:
                item.expanded = not item.expanded
                if item.expanded:
                    self._collapsed_groups.discard(item.name)
                else:
                    self._collapsed_groups.add(item.name)
                self._recalc_heights()
                self.update()
                self.group_toggled.emit(item.name, item.expanded)
        elif kind == "user":
            if self._selected_jid != item.jid:
                self._selected_jid = item.jid
                self.selection_changed.emit(item.jid)
            self._press_jid = item.jid
            self.update()
            if event.button() == QtCore.Qt.MouseButton.LeftButton:
                self.contact_clicked.emit(item.jid)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        tooltip_mod.hide()
        hit = self._item_at(int(event.position().y()))
        if hit and hit[0] == "user":
            self.contact_double_clicked.emit(hit[1].jid)

    def _start_drag(self, jid: str) -> None:
        """Begin dragging *jid* so it can be dropped onto another group."""
        self._press_jid = None
        drag = QtGui.QDrag(self)
        mime = QtCore.QMimeData()
        mime.setData(self._DRAG_MIME, jid.encode("utf-8"))
        drag.setMimeData(mime)
        drag.exec(QtCore.Qt.DropAction.MoveAction)

    def _drop_target_group(self, y: int) -> str | None:
        hit = self._item_at(int(y))
        if not hit:
            return None
        kind, item = hit
        return item.name if kind == "group" else item.group

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        if event.mimeData().hasFormat(self._DRAG_MIME):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event: QtGui.QDragMoveEvent) -> None:
        if not event.mimeData().hasFormat(self._DRAG_MIME):
            event.ignore()
            return
        group = self._drop_target_group(event.position().y())
        if group != self._drop_group:
            self._drop_group = group
            self.update()
        event.acceptProposedAction()

    def dragLeaveEvent(self, event: QtGui.QDragLeaveEvent) -> None:
        self._drop_group = None
        self.update()

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        jid = bytes(event.mimeData().data(self._DRAG_MIME)).decode(
            "utf-8", "replace")
        group = self._drop_target_group(event.position().y())
        self._drop_group = None
        self.update()
        if jid and group:
            self.contact_dropped_on_group.emit(jid, group)
            event.acceptProposedAction()
        else:
            event.ignore()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if (self._press_jid is not None and self._press_pos is not None
                and event.buttons() & QtCore.Qt.MouseButton.LeftButton
                and (event.position().toPoint() - self._press_pos)
                .manhattanLength() >= QtWidgets.QApplication.startDragDistance()):
            self._start_drag(self._press_jid)
            return
        hit = self._item_at(int(event.position().y()))
        if hit is not None and hit[0] == "user":
            jid = hit[1].jid
            changed = jid != self._hover_jid
            if changed:
                self._hover_jid = jid
                tooltip_mod.hide()
            # Re-arm the delayed popup when the pointer stays in the same row
            # after the popup was dismissed: the old code only reacted to a row
            # change, so hovering a nick/status could silently do nothing until
            # the pointer crossed a row boundary.
            if (self._tooltip_provider is not None
                    and (changed
                         or (not tooltip_mod.is_visible()
                             and not tooltip_mod.is_pending(jid)))):
                try:
                    html, avatar = self._tooltip_provider(jid)
                except Exception:  # noqa: BLE001 - hover must keep working
                    logger.exception("ROSTER[tooltip] provider failed jid=%s",
                                     jid)
                    html, avatar = "", None
                if changed and logger.isEnabledFor(logging.DEBUG):
                    logger.debug(
                        "ROSTER[tooltip] jid=%s len=%d",
                        jid, len(str(html or "")))
                if html:
                    tooltip_mod.show(event.globalPosition().toPoint(),
                                     html, avatar, key=jid)
                else:
                    # The rich popup needs content; a broken provider must
                    # still leave the basic address discoverable.
                    QtWidgets.QToolTip.showText(
                        event.globalPosition().toPoint(), str(jid))
        elif self._hover_jid is not None:
            self._hover_jid = None
            tooltip_mod.hide()

    def leaveEvent(self, event) -> None:
        self._hover_jid = None
        tooltip_mod.hide()
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:
        tooltip_mod.hide()
        super().hideEvent(event)

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        hit = self._item_at(event.pos().y())
        if not hit:
            return
        if hit[0] == "user":
            self.contact_context_menu.emit(hit[1].jid, event.globalPos())
        else:
            self.group_context_menu.emit(hit[1].name, event.globalPos())

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        key = event.key()
        if key in (QtCore.Qt.Key.Key_Delete, QtCore.Qt.Key.Key_Backspace) and self._selected_jid:
            self.contact_context_menu.emit(
                self._selected_jid, self.mapToGlobal(QtCore.QPoint(self.width() // 2, 0))
            )
        elif key in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter):
            if self._selected_jid:
                self.contact_double_clicked.emit(self._selected_jid)
        elif key in (QtCore.Qt.Key.Key_Up, QtCore.Qt.Key.Key_Down,
                     QtCore.Qt.Key.Key_Home, QtCore.Qt.Key.Key_End):
            self._move_selection(key)
        else:
            super().keyPressEvent(event)

    def _move_selection(self, key: QtCore.Qt.Key) -> None:
        jids = self._visible_user_jids()
        if not jids:
            return
        current = self._selected_jid
        idx = jids.index(current) if current in jids else -1
        if key == QtCore.Qt.Key.Key_Up:
            idx = idx - 1 if idx > 0 else 0
        elif key == QtCore.Qt.Key.Key_Down:
            idx = idx + 1 if 0 <= idx < len(jids) - 1 else (0 if idx < 0 else idx)
        elif key == QtCore.Qt.Key.Key_Home:
            idx = 0
        elif key == QtCore.Qt.Key.Key_End:
            idx = len(jids) - 1
        self._select_jid(jids[idx])
