"""QML-facing message list model for the native chat renderer.

The WebEngine chat view receives a complete HTML document.  The QML view keeps
one row per rendered item and lets Qt Quick virtualize the visible delegates.
This module intentionally contains no theme/rendering policy: ``ChatWidget``
passes already prepared view dictionaries, and ``QmlChatView`` adds the
QML-specific fields (rich body HTML, reply quote shape, ...).
"""
from __future__ import annotations

from PyQt6 import QtCore

_ROLE_NAMES = (
    "kind",
    "sender",
    "senderColor",
    "body",
    "bodyHtml",
    "displayHtml",
    "displayText",
    "time",
    "rawTime",
    "stanzaId",
    "avatar",
    "direction",
    "isNext",
    "messageId",
    "replyAbleId",
    "replyAuthor",
    "replyQuote",
    "reactions",
    "edited",
    "retracted",
    "retractMarker",
    "retractReason",
    "retractBy",
    "moderatable",
    "encrypted",
    "media",
    "mediaItems",
    "mediaGallery",
    "mediaInlineShown",
    "unreadMarker",
    "outgoing",
    "delivered",
    "readTitle",
    "hats",
    "quickResponse",
    "quickResponseRef",
    "quickResponseActive",
    "ref",
)
_ROLE_OFFSET = int(QtCore.Qt.ItemDataRole.UserRole) + 1
_ROLE_BY_NAME = {name: _ROLE_OFFSET + index
                 for index, name in enumerate(_ROLE_NAMES)}
_REF_KEYS = (
    "ref", "replyAbleId", "messageId", "stanzaId",
    "origin_id", "message_id", "stanza_id", "archive_id",
)


def _reply_quote(value):
    if not value:
        return {}
    try:
        sender, snippet, target = value
    except (TypeError, ValueError):
        return {}
    return {"sender": str(sender or ""), "snippet": str(snippet or ""),
            "target": str(target or "")}


class MessageListModel(QtCore.QAbstractListModel):
    """Flat, append/prepend-friendly model consumed by ``ChatView.qml``."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list[dict] = []
        self._index: dict[str, int] = {}
        self.replace_resets = 0
        self.replace_incremental = 0

    def roleNames(self):  # noqa: N802 - Qt API
        return {role: name.encode("utf-8")
                for name, role in _ROLE_BY_NAME.items()}

    def rowCount(self, parent=QtCore.QModelIndex()):  # noqa: N802
        if parent.isValid():
            return 0
        return len(self._rows)

    def data(self, index, role=QtCore.Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        row = self._rows[index.row()]
        for name, value in _ROLE_BY_NAME.items():
            if value == role:
                if name == "replyQuote":
                    return row.get("replyQuote") or {}
                if name == "reactions":
                    return row.get("reactions") or []
                if name == "hats":
                    return row.get("hats") or []
                if name == "media":
                    return row.get("media") or {}
                if name == "mediaItems":
                    return row.get("mediaItems") or []
                if name == "mediaGallery":
                    return row.get("mediaGallery") or []
                if name == "mediaInlineShown":
                    return bool(row.get("mediaInlineShown"))
                return row.get(name)
        if role == QtCore.Qt.ItemDataRole.DisplayRole:
            return row.get("body") or row.get("bodyHtml") or ""
        return None

    def row(self, index: int) -> dict | None:
        if 0 <= index < len(self._rows):
            return dict(self._rows[index])
        return None

    def rows(self) -> list[dict]:
        return list(self._rows)

    def clear(self) -> None:
        if not self._rows:
            return
        self.beginResetModel()
        self._rows = []
        self._index = {}
        self.endResetModel()

    def replace_rows(self, rows: list[dict],
                     force_reset: bool = True) -> None:
        """Replace the complete window.

        A complete source swap (a tab switch or snapshot restore) changes the
        delegates' conversation and row heights, so it must reset the model:
        incremental ``dataChanged``/remove/insert updates leave Qt Quick's
        ListView with stale delegate geometry (collapsed rows, negative last
        item positions, a bogus bottom).  ``force_reset=False`` is an explicit
        opt-in for an in-place update of the *same* chat's overlapping rows.
        """
        new = [dict(row) for row in (rows or [])]
        old_len = len(self._rows)
        new_len = len(new)
        if not old_len and not new_len:
            return
        if force_reset or not old_len or not new_len:
            self.replace_resets += 1
            self.beginResetModel()
            self._rows = new
            self._rebuild_index()
            self.endResetModel()
            return
        self.replace_incremental += 1
        overlap = min(old_len, new_len)
        if new_len < old_len:
            self.beginRemoveRows(QtCore.QModelIndex(), new_len, old_len - 1)
            del self._rows[new_len:]
            self._rows[:overlap] = new[:overlap]
            self._rebuild_index()
            self.endRemoveRows()
            if overlap:
                self.dataChanged.emit(self.index(0, 0),
                                      self.index(overlap - 1, 0),
                                      self._all_roles())
            return
        if new_len > old_len:
            self._rows[:old_len] = new[:old_len]
            self._rebuild_index()
            if old_len:
                self.dataChanged.emit(self.index(0, 0),
                                      self.index(old_len - 1, 0),
                                      self._all_roles())
            self.beginInsertRows(QtCore.QModelIndex(), old_len, new_len - 1)
            self._rows.extend(new[old_len:])
            self._rebuild_index()
            self.endInsertRows()
            return
        self._rows[:] = new
        self._rebuild_index()
        self.dataChanged.emit(self.index(0, 0),
                              self.index(new_len - 1, 0),
                              self._all_roles())

    def append(self, row: dict) -> int:
        index = len(self._rows)
        self.beginInsertRows(QtCore.QModelIndex(), index, index)
        self._rows.append(dict(row))
        self._remember(index, row)
        self.endInsertRows()
        return index

    def prepend(self, rows: list[dict]) -> None:
        rows = [dict(row) for row in (rows or [])]
        if not rows:
            return
        self.beginInsertRows(QtCore.QModelIndex(), 0, len(rows) - 1)
        self._rows[0:0] = rows
        self._rebuild_index()
        self.endInsertRows()

    def append_rows(self, rows: list[dict]) -> None:
        """Append several rows in one model notification."""
        rows = [dict(row) for row in (rows or [])]
        if not rows:
            return
        start = len(self._rows)
        self.beginInsertRows(QtCore.QModelIndex(), start,
                             start + len(rows) - 1)
        self._rows.extend(rows)
        self._rebuild_index()
        self.endInsertRows()

    def remove_prefix(self, count: int) -> int:
        """Remove *count* rows from the start; return the removed count."""
        count = max(0, min(int(count or 0), len(self._rows)))
        if not count:
            return 0
        self.beginRemoveRows(QtCore.QModelIndex(), 0, count - 1)
        del self._rows[:count]
        self._rebuild_index()
        self.endRemoveRows()
        return count

    def remove_suffix(self, count: int) -> int:
        """Remove *count* rows from the end; return the removed count."""
        count = max(0, min(int(count or 0), len(self._rows)))
        if not count:
            return 0
        start = len(self._rows) - count
        self.beginRemoveRows(QtCore.QModelIndex(), start,
                             len(self._rows) - 1)
        del self._rows[start:]
        self._rebuild_index()
        self.endRemoveRows()
        return count

    @staticmethod
    def _all_roles() -> list[int]:
        return list(_ROLE_BY_NAME.values())

    def _rebuild_index(self) -> None:
        self._index = {}
        for index, row in enumerate(self._rows):
            self._remember(index, row)

    @QtCore.pyqtSlot(int, result=str)
    def refAt(self, index: int) -> str:
        row = self.row(int(index))
        return str((row or {}).get("ref") or "")

    @QtCore.pyqtSlot(int, result=str)
    def displayTextAt(self, index: int) -> str:
        row = self.row(int(index))
        if not row:
            return ""
        return str(row.get("displayText") or row.get("body") or "")

    @QtCore.pyqtSlot(int, str, result=str)
    def segmentTextAt(self, index: int, segment: str) -> str:
        """Plain text of one selectable message segment.

        The QML selection controller needs the same text the delegate renders,
        even when a row is temporarily outside the visible delegate cache.
        """
        row = self.row(int(index))
        if not row:
            return ""
        segment = str(segment or "")
        if segment == "sender":
            return str(row.get("sender") or "")
        if segment == "time":
            return str(row.get("time") or "")
        if segment == "quote":
            quote = row.get("replyQuote") or {}
            sender = str(quote.get("sender") or "")
            snippet = str(quote.get("snippet") or "")
            if not sender and not snippet:
                return ""
            return "↰ " + sender + (": " + snippet if snippet else "")
        return str(row.get("displayText") or row.get("body") or "")

    def find_index(self, ref: str) -> int:
        ref = str(ref or "")
        if not ref:
            return -1
        index = self._index.get(ref)
        if index is not None and 0 <= index < len(self._rows):
            return index
        for index, row in enumerate(self._rows):
            if self._matches(row, ref):
                self._remember(index, row)
                return index
        return -1

    def update_ref(self, ref: str, values: dict) -> bool:
        index = self.find_index(ref)
        if index < 0:
            return False
        row = self._rows[index]
        row.update(values or {})
        self._index = {}
        for pos, item in enumerate(self._rows):
            self._remember(pos, item)
        self.dataChanged.emit(self.index(index, 0), self.index(index, 0))
        return True

    def update_media(self, url: str, values: dict) -> bool:
        url = str(url or "")
        if not url:
            return False
        changed = False
        for index, row in enumerate(self._rows):
            media = row.get("media") or {}
            if str(media.get("url") or "") != url:
                continue
            merged = dict(media)
            merged.update(values or {})
            row["media"] = merged
            self.dataChanged.emit(self.index(index, 0), self.index(index, 0))
            changed = True
        return changed

    @staticmethod
    def _matches(row: dict, ref: str) -> bool:
        return any(str(row.get(key) or "") == ref for key in _REF_KEYS)

    def _remember(self, index: int, row: dict) -> None:
        for key in _REF_KEYS:
            value = str(row.get(key) or "")
            if value:
                self._index[value] = index


__all__ = ["MessageListModel"]
