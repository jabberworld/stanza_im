"""vCard (XEP-0054) display and editing dialogs."""
from __future__ import annotations

import os

from PyQt6 import QtCore, QtGui, QtWidgets

from stanza_im.i18n import tr
from stanza_im.include.avatars import usable_avatar
from stanza_im.include.constants import find_icon
from stanza_im.include.utils import format_local_datetime
from stanza_im.ui.resource_tree import resource_tree_html

# Scalar fields of the Status tab (rendered as a QFormLayout); the per-resource
# client blocks follow them in a dedicated "Clients" row.
_STATUS_SCALARS = (
    "jid", "presence", "subscription", "status_message", "mood", "activity",
    "tune", "location", "status_updated", "last_seen", "last_status", "ping",
    "vcard_updated")


def _photo_source(card: dict) -> str:
    """The validated on-disk original of *card*'s photo ('' when absent)."""
    return usable_avatar(str(card.get("avatar_path") or ""))


def _photo_pixmap(card: dict, size: int = 96) -> QtGui.QIcon:
    photo = card.get("photo")
    if isinstance(photo, str):
        import base64
        try:
            photo = base64.b64decode(photo)
        except Exception:
            photo = None
    if isinstance(photo, (bytes, bytearray)):
        pix = QtGui.QPixmap()
        if pix.loadFromData(bytes(photo)):
            return QtGui.QIcon(pix.scaled(
                size, size,
                QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation))
    path = _photo_source(card)
    if path:
        pix = QtGui.QPixmap(path)
        if not pix.isNull():
            return QtGui.QIcon(pix.scaled(
                size, size,
                QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation))
    style = QtWidgets.QApplication.style()
    return style.standardIcon(
        QtWidgets.QStyle.StandardPixmap.SP_FileDialogDetailedView)


class _ClickablePhoto(QtWidgets.QLabel):
    """Header photo that opens the original in the media viewer when clicked."""

    clicked = QtCore.pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._clickable = False
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)

    def set_clickable(self, clickable: bool) -> None:
        self._clickable = bool(clickable)
        if self._clickable:
            self.setCursor(QtGui.QCursor(
                QtCore.Qt.CursorShape.PointingHandCursor))
            self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        else:
            self.unsetCursor()
            self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)

    def mousePressEvent(self, event):  # noqa: N802 - Qt API
        if (self._clickable and event.button()
                == QtCore.Qt.MouseButton.LeftButton):
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt API
        if (self._clickable and event.button()
                == QtCore.Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):  # noqa: N802 - Qt API
        if self._clickable and event.key() in (
                QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter,
                QtCore.Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class VCardInfoDialog(QtWidgets.QDialog):
    """Read-only summary of a contact's vCard."""

    edit_requested = QtCore.pyqtSignal(str)   # jid
    refresh_requested = QtCore.pyqtSignal(str)  # jid
    features_requested = QtCore.pyqtSignal(str)  # full resource JID
    photo_requested = QtCore.pyqtSignal(str)  # local original image path

    def __init__(self, jid: str, card: dict, status: dict | None = None,
                 parent=None, show_edit: bool = False,
                 can_edit: bool = False, conference: bool = False):
        super().__init__(parent)
        self.setWindowTitle(tr("vcard_info_title"))
        self.setMinimumWidth(360)
        self._jid = card.get("jid") or jid
        self._conference = bool(conference)
        # ``{field key: value QLabel}`` and its owning form, so a refresh
        # updates the text/visibility in place instead of rebuilding.
        self._field_labels: dict[str, QtWidgets.QLabel] = {}
        self._field_forms: dict[str, QtWidgets.QFormLayout] = {}
        self._photo_path = ""
        self._photo_label: _ClickablePhoto | None = None

        layout = QtWidgets.QVBoxLayout(self)
        self._content = self._build_content(card, status or {})
        layout.addWidget(self._content, 1)

        btn = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Close)
        # Accept only on the Close button itself: ``QDialogButtonBox.clicked``
        # fires for *every* button (Refresh/Edit included), so connecting it
        # wholesale would close the dialog on a refresh.
        close_btn = btn.button(
            QtWidgets.QDialogButtonBox.StandardButton.Close)
        close_btn.setText(tr("dialog_ok"))
        close_btn.clicked.connect(self.accept)
        self._refresh_btn = btn.addButton(
            tr("vcard_refresh"),
            QtWidgets.QDialogButtonBox.ButtonRole.ActionRole)
        self._refresh_btn.setIcon(QtGui.QIcon(find_icon("reload.png")))
        self._refresh_btn.clicked.connect(
            lambda: self.refresh_requested.emit(self._jid))
        self._edit_btn = btn.addButton(
            tr("vcard_edit"), QtWidgets.QDialogButtonBox.ButtonRole.ActionRole)
        self._edit_btn.setIcon(QtGui.QIcon(find_icon("edit.png")))
        self._edit_btn.setVisible(bool(show_edit))
        self._edit_btn.setEnabled(bool(can_edit))
        self._edit_btn.clicked.connect(
            lambda: self.edit_requested.emit(self._jid))
        layout.addWidget(btn)
        self._apply_default_size()

    def _apply_default_size(self) -> None:
        """Open with a little headroom so late-arriving values (a long last
        status, a last-seen time) do not immediately force a scrollbar."""
        width, height = 700, 550
        screen = self.screen() or QtWidgets.QApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            width = min(width, int(area.width() * 0.9))
            height = min(height, int(area.height() * 0.9))
        self.resize(width, height)

    def _build_content(self, card: dict,
                       status: dict) -> QtWidgets.QWidget:
        """Build the head + tabs block (rebuilt in place by update_card)."""
        content = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)

        head = QtWidgets.QHBoxLayout()
        pic = _ClickablePhoto()
        pic.setFixedSize(96, 96)
        pic.clicked.connect(self._on_photo_clicked)
        self._photo_label = pic
        head.addWidget(pic, 0, QtCore.Qt.AlignmentFlag.AlignTop)

        title = QtWidgets.QLabel(card.get("fn") or self._jid)
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        self._title_label = title
        subtitle = QtWidgets.QLabel(card.get("jid") or self._jid)
        subtitle.setStyleSheet("color: palette(mid);")
        self._subtitle_label = subtitle
        copy_btn = QtWidgets.QToolButton()
        copy_btn.setIcon(QtGui.QIcon(find_icon("copy.svg")))
        copy_btn.setIconSize(QtCore.QSize(16, 16))
        copy_btn.setAutoRaise(True)
        copy_btn.setToolTip(tr("vcard_copy_jid"))
        copy_btn.clicked.connect(self._copy_jid)
        jid_row = QtWidgets.QHBoxLayout()
        jid_row.addWidget(subtitle)
        jid_row.addWidget(copy_btn)
        jid_row.addStretch(1)
        head_col = QtWidgets.QVBoxLayout()
        head_col.addWidget(title)
        head_col.addLayout(jid_row)
        head.addLayout(head_col, 1)
        layout.addLayout(head)

        tabs = QtWidgets.QTabWidget()
        self._tabs = tabs
        self._general_index = tabs.addTab(self._fields_page(card, (
            "fn", "nickname", "bday", "tel", "url", "email")),
            tr("vcard_tab_general"))
        tabs.addTab(self._fields_page(card, (
            "org", "orgunit", "title", "role")),
            tr("vcard_tab_work"))
        tabs.addTab(self._fields_page(card, (
            "street", "locality", "region", "pcode", "country")),
            tr("vcard_tab_address"))
        tabs.addTab(self._fields_page(card, ("description",)),
                    tr("vcard_tab_about"))
        status_data = dict(status or {})
        status_data.setdefault("jid", card.get("jid") or self._jid)
        status_data.setdefault(
            "vcard_updated",
            format_local_datetime(card.get("fetched_at", "")))
        self._status_data = status_data
        self._status_index = tabs.addTab(
            self._status_page(status_data), tr("vcard_tab_status"))
        layout.addWidget(tabs, 1)
        self._set_photo(card)
        return content

    def update_card(self, card: dict, status: dict | None = None) -> None:
        """Refresh the open dialog **in place** (no rebuild, no tab jump)."""
        self._jid = card.get("jid") or self._jid
        # Header: avatar, title and address.
        self._set_photo(card)
        self._title_label.setText(card.get("fn") or self._jid)
        self._subtitle_label.setText(card.get("jid") or self._jid)
        # General/work/address/about fields.
        for key in ("fn", "nickname", "bday", "tel", "url", "email",
                    "org", "orgunit", "title", "role",
                    "street", "locality", "region", "pcode", "country",
                    "description"):
            self._set_field(key, card.get(key))
        if status:
            self.update_status(status)

    def _set_photo(self, card: dict) -> None:
        path = _photo_source(card)
        self._photo_path = path
        self._photo_label.setPixmap(_photo_pixmap(card).pixmap(96, 96))
        self._photo_label.set_clickable(bool(path))
        self._photo_label.setToolTip(
            tr("vcard_open_photo") if path else "")

    def _on_photo_clicked(self) -> None:
        if self._photo_path:
            self.photo_requested.emit(self._photo_path)

    def _copy_jid(self):
        from stanza_im.include.xmpp_uri import make_xmpp_uri
        action = "join" if getattr(self, "_conference", False) else ""
        QtWidgets.QApplication.clipboard().setText(
            make_xmpp_uri(self._jid, action))

    def update_status(self, values: dict):
        """Merge *values* and refresh the Status tab in place (no tab switch)."""
        self._status_data.update({key: value for key, value in values.items()
                                  if value not in (None, "")})
        for key in _STATUS_SCALARS:
            self._set_field(key, self._status_data.get(key),
                            hide_empty=(key != "jid"
                                        and key != "vcard_updated"))
        if "clients" in values:
            self._render_clients(values.get("clients") or [])

    @staticmethod
    def _field_html(key: str, value) -> str:
        """Escape a field value and linkify the web/email fields."""
        import html as html_mod
        text = str(value) if value not in (None, "") else "-"
        escaped = html_mod.escape(text).replace("\n", "<br>")
        if value in (None, "") or text == "-":
            return escaped
        if key == "url":
            href = text if text.lower().startswith(
                ("http://", "https://")) else "https://" + text
            return (f'<a href="{html_mod.escape(href, quote=True)}">'
                    f'{escaped}</a>')
        if key == "email":
            return (f'<a href="mailto:{html_mod.escape(text, quote=True)}">'
                    f'{escaped}</a>')
        return escaped

    @staticmethod
    def _open_link(url: str) -> None:
        QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))

    def _make_value_label(self, key: str, value) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel()
        label.setTextFormat(QtCore.Qt.TextFormat.RichText)
        label.setOpenExternalLinks(False)
        label.setTextInteractionFlags(
            QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
            | QtCore.Qt.TextInteractionFlag.TextSelectableByKeyboard
            | QtCore.Qt.TextInteractionFlag.LinksAccessibleByMouse)
        label.setText(self._field_html(key, value))
        label.linkActivated.connect(self._open_link)
        return label

    def _set_field(self, key: str, value, hide_empty: bool = False) -> None:
        """Update a field label in place (toggle its row for the Status tab)."""
        label = self._field_labels.get(key)
        if label is None:
            return
        has_value = bool(value) and str(value) != "-"
        label.setText(self._field_html(key, value))
        form = self._field_forms.get(key)
        if form is not None:
            form.setRowVisible(label, has_value if hide_empty else True)

    @staticmethod
    def _scrolled(inner: QtWidgets.QWidget) -> QtWidgets.QScrollArea:
        """Wrap *inner* in a frame-less scroll area so long wrapped text is
        never clipped when the dialog is smaller than its content."""
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setWidget(inner)
        return scroll

    def _status_page(self, values: dict) -> QtWidgets.QWidget:
        """Status tab: scalar fields plus per-resource client blocks."""
        inner = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(inner)
        form = QtWidgets.QFormLayout()
        outer.addLayout(form)
        self._status_form = form
        for key in _STATUS_SCALARS:
            label = self._make_value_label(key, values.get(key))
            label.setWordWrap(True)
            form.addRow(f"{tr(f'vcard_field_{key}')}:", label)
            self._field_labels[key] = label
            self._field_forms[key] = form
            has_value = bool(values.get(key))
            if not has_value and key not in ("jid", "vcard_updated"):
                form.setRowVisible(label, False)
        self._clients_label = QtWidgets.QLabel()
        self._clients_label.setTextFormat(QtCore.Qt.TextFormat.RichText)
        self._clients_label.setWordWrap(True)
        self._clients_label.setOpenExternalLinks(False)
        self._clients_label.setTextInteractionFlags(
            QtCore.Qt.TextInteractionFlag.LinksAccessibleByMouse
            | QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self._clients_label.linkActivated.connect(self._on_clients_link)
        clients_caption = QtWidgets.QLabel(f"{tr('vcard_field_clients')}:")
        clients_caption.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignLeft
            | QtCore.Qt.AlignmentFlag.AlignTop)
        form.addRow(clients_caption, self._clients_label)
        outer.addStretch(1)
        self._render_clients(values.get("clients") or [])
        return self._scrolled(inner)

    def _render_clients(self, clients: list) -> None:
        """Render the per-resource client blocks (mirrors the roster tooltip)."""
        linkable = any(str(item.get("full_jid") or "") for item in clients)
        html = (resource_tree_html(
            clients, link_prefix="stanza-features:",
            link_title=tr("vcard_clients_click_hint")) if clients else "")
        self._clients_label.setText(html)
        self._clients_label.setVisible(bool(html))
        self._clients_label.setToolTip(
            tr("vcard_clients_click_hint") if linkable else "")
        form = getattr(self, "_status_form", None)
        if form is not None:
            form.setRowVisible(self._clients_label, bool(html))

    def _on_clients_link(self, href: str) -> None:
        """A click on a resource row opens its client capabilities."""
        prefix = "stanza-features:"
        if not href.startswith(prefix):
            return
        from urllib.parse import unquote
        full_jid = unquote(href[len(prefix):])
        if full_jid:
            self.features_requested.emit(full_jid)

    def _fields_page(self, values: dict, keys: tuple[str, ...],
                     hide_empty: bool = False) -> QtWidgets.QWidget:
        inner = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(inner)
        for key in keys:
            label = self._make_value_label(key, values.get(key))
            label.setWordWrap(True)
            form.addRow(f"{tr(f'vcard_field_{key}')}:", label)
            self._field_labels[key] = label
            self._field_forms[key] = form
            has_value = bool(values.get(key))
            if (hide_empty and not has_value
                    and key not in ("jid", "vcard_updated")):
                form.setRowVisible(label, False)
        form.addItem(QtWidgets.QSpacerItem(
            1, 1, QtWidgets.QSizePolicy.Policy.Minimum,
            QtWidgets.QSizePolicy.Policy.Expanding))
        return self._scrolled(inner)


class VCardEditDialog(QtWidgets.QDialog):
    """Edit your own vCard; ``collect()`` returns a :mod:`~stanza_im.include.
    vcard`-compatible dict."""

    def __init__(self, card: dict, parent=None,
                 title_key: str = "vcard_edit_title"):
        super().__init__(parent)
        self.setWindowTitle(tr(title_key))
        self.setMinimumSize(520, 430)
        self._card = card

        self._photo: bytes | None = (card.get("photo")
                                     if isinstance(card.get("photo"), bytes)
                                     else None)
        if isinstance(card.get("photo"), str):
            import base64
            try:
                self._photo = base64.b64decode(card["photo"])
            except Exception:
                self._photo = None
        if self._photo is None and card.get("avatar_path"):
            # The client keeps PHOTO bytes only in the avatar cache; reload the
            # file so editing an existing card does not silently drop its photo.
            try:
                with open(card["avatar_path"], "rb") as fh:
                    self._photo = fh.read()
            except OSError:
                self._photo = None

        layout = QtWidgets.QVBoxLayout(self)

        head = QtWidgets.QHBoxLayout()
        self._pic_label = QtWidgets.QLabel()
        self._pic_label.setFixedSize(96, 96)
        self._refresh_pic()
        head.addWidget(self._pic_label, 0, QtCore.Qt.AlignmentFlag.AlignTop)

        pic_col = QtWidgets.QVBoxLayout()
        title = QtWidgets.QLabel(card.get("fn") or card.get("jid") or "")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        self._title_label = title
        subtitle = QtWidgets.QLabel(card.get("jid") or "")
        subtitle.setStyleSheet("color: palette(mid);")
        pic_col.addWidget(title)
        pic_col.addWidget(subtitle)
        pic_col.addSpacing(8)
        self._pick_btn = QtWidgets.QPushButton(tr("vcard_pick_photo"))
        self._pick_btn.clicked.connect(self._pick_photo)
        self._remove_btn = QtWidgets.QPushButton(tr("vcard_remove_photo"))
        self._remove_btn.clicked.connect(self._remove_photo)
        pic_col.addWidget(self._pick_btn)
        pic_col.addWidget(self._remove_btn)
        pic_col.addStretch()
        head.addLayout(pic_col)
        layout.addLayout(head)

        self._fields: dict[str, QtWidgets.QLineEdit] = {}
        tabs = QtWidgets.QTabWidget()
        tabs.addTab(self._edit_fields_page((
            "fn", "nickname", "bday", "tel", "url", "email")),
            tr("vcard_tab_general"))
        tabs.addTab(self._edit_fields_page((
            "org", "orgunit", "title", "role")),
            tr("vcard_tab_work"))
        tabs.addTab(self._edit_fields_page((
            "street", "locality", "region", "pcode", "country")),
            tr("vcard_tab_address"))
        tabs.addTab(self._edit_fields_page(("description",), multiline=True),
                    tr("vcard_tab_about"))
        layout.addWidget(tabs)

        self._fields["fn"].textChanged.connect(
            lambda value: self._title_label.setText(value or self._card.get("jid", "")))

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Save
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Cancel).setText(
            tr("dialog_cancel"))
        buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Save).setText(
            tr("vcard_publish"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _edit_fields_page(self, keys: tuple[str, ...],
                          multiline: bool = False) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(page)
        for key in keys:
            if multiline:
                edit = QtWidgets.QPlainTextEdit(self._card.get(key) or "")
                edit.setMinimumHeight(180)
            else:
                edit = QtWidgets.QLineEdit(self._card.get(key) or "")
            self._fields[key] = edit
            form.addRow(tr(f"vcard_field_{key}"), edit)
        form.addItem(QtWidgets.QSpacerItem(
            1, 1, QtWidgets.QSizePolicy.Policy.Minimum,
            QtWidgets.QSizePolicy.Policy.Expanding))
        return page

    def _refresh_pic(self):
        if self._photo:
            pix = QtGui.QPixmap()
            pix.loadFromData(self._photo)
            self._pic_label.setPixmap(pix.scaled(
                96, 96, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation))
        else:
            style = QtWidgets.QApplication.style()
            self._pic_label.setPixmap(
                style.standardIcon(
                    QtWidgets.QStyle.StandardPixmap.SP_FileDialogDetailedView)
                .pixmap(96, 96))

    def _pick_photo(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, tr("vcard_pick_photo"), "",
            tr("vcard_photo_filter"))
        if not path:
            return
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            return
        pix = QtGui.QPixmap()
        if not pix.loadFromData(data):
            return
        self._photo = data
        self._refresh_pic()

    def _remove_photo(self):
        self._photo = None
        self._refresh_pic()

    def collect(self) -> dict:
        card = {}
        for key, edit in self._fields.items():
            value = (edit.toPlainText() if isinstance(edit, QtWidgets.QPlainTextEdit)
                     else edit.text())
            card[key] = value.strip()
        card["photo"] = self._photo
        card["jid"] = self._card.get("jid", "")
        return card
