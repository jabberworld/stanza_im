"""Offscreen tests for the QML chat renderer foundation.

Run with:
    QT_QUICK_BACKEND=software QSG_RHI_BACKEND=software \
    QT_QPA_PLATFORM=offscreen python3 tests/test_qml_chat_view.py
"""
import base64
import json
import os
import sys
import tempfile
import wave

_SCRATCH = tempfile.mkdtemp(prefix="stanza_qml_chat_")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QSG_RHI_BACKEND", "software")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from PyQt6 import QtCore, QtGui, QtTest, QtWidgets

from stanza_im.core.storage import Config
from stanza_im.i18n import load as i18n_load
from stanza_im.include.images import image_file_size
from stanza_im.include.media import MediaCache
from stanza_im.include.utils import ts_to_time
from stanza_im.ui.chat_themes import ChatThemeFactory
from stanza_im.ui.chat_qml_bridge import ChatQmlBridge
from stanza_im.ui.chat_view_qml import QmlChatView
from stanza_im.ui.chat_widget import ChatWidget
from stanza_im.ui.chat_window import ChatWindow
from stanza_im.ui.chat_message_model import MessageListModel
from stanza_im.ui.media_preview import MediaPreviewService

i18n_load("en")
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


def _find_class(item, class_name):
    if item.metaObject().className() == class_name:
        return item
    for child in item.childItems():
        found = _find_class(child, class_name)
        if found is not None:
            return found
    return None


def _find_class_contains(item, token):
    if token in item.metaObject().className():
        return item
    for child in item.childItems():
        found = _find_class_contains(child, token)
        if found is not None:
            return found
    return None


def _find_object_name(item, name):
    if item.objectName() == name:
        return item
    for child in item.childItems():
        found = _find_object_name(child, name)
        if found is not None:
            return found
    return None


def _find_object_names(item, name):
    found = [item] if item.objectName() == name else []
    for child in item.childItems():
        found.extend(_find_object_names(child, name))
    return found


def _item_map(item, ancestor, x=0.0, y=0.0):
    point = item.mapToItem(ancestor, QtCore.QPointF(float(x), float(y)))
    return float(point.x()), float(point.y())


def _count_object_name(item, name):
    count = 1 if item.objectName() == name else 0
    for child in item.childItems():
        count += _count_object_name(child, name)
    return count


view = QmlChatView(ChatThemeFactory())
view.resize(520, 360)
view.show()
app.processEvents()

view.add_message(
    sender="Alice", body="hello https://example.com",
    timestamp="12:00", direction="incoming", message_id="m1",
    raw_timestamp="2026-11-22T12:00:00Z", outgoing=False)
check("a message becomes a model row", view._model.rowCount() == 1)
row = view._model.row(0)
check("the row keeps the sender and stable id",
      row["sender"] == "Alice" and row["ref"] == "m1")
check("the body is prepared for QML rich text",
      "example.com" in row["bodyHtml"])

from stanza_im.include.emoticons import UNICODE_SKIN
from stanza_im.ui.chat_view_qml import wrap_emoji_html

check("emoji are wrapped with the colour-emoji font",
      '<font face="Noto Color Emoji">😀</font>' in
      wrap_emoji_html('hi 😀 <a href="x">🙂</a>', "Noto Color Emoji"))
check("emoji wrapping leaves ordinary text untouched",
      "hi " in wrap_emoji_html("hi there", "Noto Color Emoji"))
check("emoji wrapping ignores attributes",
      'href="x"' in wrap_emoji_html('<a href="x">🙂</a>',
                                    "Noto Color Emoji"))

unicode_theme = ChatThemeFactory()
unicode_theme.set_emoticon_skin(UNICODE_SKIN)
unicode_theme.set_unicode_smiley_replace(True)
unicode_view = QmlChatView(unicode_theme)
unicode_view.resize(520, 360)
unicode_view.show()
app.processEvents()
unicode_view.add_message(
    sender="Alice", body="hello :)", timestamp="12:00",
    direction="incoming", message_id="unicode-1",
    raw_timestamp="2026-11-22T12:00:00Z")
check("the QML renderer replaces text smileys in the Unicode theme",
      "🙂" in unicode_view._model.row(0)["bodyHtml"])
unicode_view.shutdown()
unicode_view.deleteLater()
app.processEvents()

view.prepend_messages([{
    "sender": "Bob", "body": "older", "timestamp": "11:00",
    "direction": "incoming", "message_id": "m0",
    "raw_timestamp": "2026-11-22T11:00:00Z",
}])
check("prepend inserts before the current rows",
      view._model.rowCount() == 2
      and view._model.row(0)["ref"] == "m0")

view.add_status("joined the room", "12:01")
check("status lines use a separate row kind",
      view._model.row(2)["kind"] == "status")

for index in range(20):
    view.add_message(
        sender="Alice", body="filler %d" % index,
        timestamp="12:02", direction="incoming",
        message_id="fill-%d" % index,
        raw_timestamp="2026-11-22T12:02:%02dZ" % index)
app.processEvents()
view.scroll_to_bottom()
app.processEvents()
check("scrolling to the bottom reaches the end",
      view.rootObject().property("atBottom") is True)
view.scroll_to_message("m0")
app.processEvents()
check("scrolling to a stable message ref works",
      view.rootObject().property("atBottom") is False)

view.set_unseen_count(3)
view.set_mention_count(2)
view.set_reaction_count(1)
check("the view accepts the ChatView counter API",
      (view._unread_count, view._mention_count, view._reaction_count)
      == (3, 2, 1))

_action_width = int(view.rootObject().property("actionWidth"))
_action_height = int(view.rootObject().property("actionHeight"))
_action_bar_height = int(view.rootObject().property("actionBarHeight"))
_fab_size = int(view.rootObject().property("fabSize"))
_action_slot_width = int(view.rootObject().property("actionSlotWidth"))
view.clear()
check("clear resets the model", view._model.rowCount() == 0)
view.shutdown()
check("shutdown unloads the QML root", view._root is None)
view.shutdown()   # idempotent
view.deleteLater()
app.processEvents()

check("the new renderer is a per-chat option",
      Config().chat.renderer == "webengine")

widget = ChatWidget("bob@example.com", "Bob", ChatThemeFactory(),
                    renderer="qml")
widget.resize(520, 360)
widget.show()
app.processEvents()
check("ChatWidget selects the QML backend",
      isinstance(widget._view, QmlChatView))
widget.add_message(sender="Bob", body="hi", timestamp="12:00",
                   direction="incoming", message_id="m1")
app.processEvents()
check("ChatWidget messages reach the QML model",
      widget._view._model.rowCount() == 1)
check("ChatWidget edits update the QML row",
      widget.edit_message_by_ref("m1", "edited")
      and widget._view._model.row(0)["body"] == "edited"
      and widget._view._model.row(0)["edited"] is True)
check("ChatWidget reactions update the QML row",
      widget.set_reactions("m1", [{"by": "Bob", "emojis": ["👍"]}])
      and widget._view._model.row(0)["reactions"])
check("QML reaction chips carry the reactor tooltip",
      "Bob" in (widget._view._model.row(0)["reactions"][0].get("title")
                or ""))
check("ChatWidget retractions update the QML row",
      widget.retract_message_by_ref("m1")
      and widget._view._model.row(0)["retracted"] is True)
widget._unread_boundary = {"ts": "2026-11-22T12:00:00Z"}
widget._bottom_user_requested = False
widget._anchor_bottom = False
widget.add_message(
    sender="Bob", body="while anchored", timestamp="12:01",
    direction="incoming", message_id="anchor-live")
check("a live message keeps an unread anchor from following the bottom",
      widget._anchor_bottom is False)
widget._bottom_user_requested = True
widget.add_message(
    sender="Bob", body="after user bottom", timestamp="12:02",
    direction="incoming", message_id="anchor-bottom")
check("a live message follows the bottom after the user reached it",
      widget._anchor_bottom is True)
_old_qml_view = widget._view
check("ChatWidget suspends a QML tab",
      widget.suspend() is True and widget.suspended)
check("suspend unloads the QML root", _old_qml_view._root is None)
QtTest.QTest.qWait(350)
check("ChatWidget resumes a QML tab",
      widget.resume() is True and not widget.suspended
      and isinstance(widget._view, QmlChatView))
widget.add_message(sender="Bob", body="after resume", timestamp="12:03",
                   direction="incoming", message_id="after-resume")
check("a resumed QML tab accepts messages",
      any(row.get("ref") == "after-resume"
          for row in widget._view._model.rows()))
_detached_qml_view = widget._view
widget.detach()
check("detach unloads the QML root", _detached_qml_view._root is None)
QtTest.QTest.qWait(300)
widget.close()

# A ChatWindow shares one QML scene between all its QML tabs.
shared_window = ChatWindow(ChatThemeFactory())
shared_window.set_chat_options({"renderer": "qml"})
shared_a = shared_window.open_chat("a@example.com", "A")
shared_b = shared_window.open_chat("b@example.com", "B")
shared_c = shared_window.open_chat("c@example.com", "C")
app.processEvents()
check("QML tabs share one QML scene",
      len(shared_window.findChildren(QmlChatView)) == 1)
check("only the active QML tab owns the shared scene",
      shared_c._view is shared_window._qml_host
      and not isinstance(shared_a._view, QmlChatView)
      and not isinstance(shared_b._view, QmlChatView))
shared_host = shared_window._qml_host
shared_container = shared_window._qml_container
check("the shared QQuickWidget lives in a stable wrapper",
      shared_container is not None
      and shared_host.parentWidget() is shared_container)


class _QmlParentChangeFilter(QtCore.QObject):
    def __init__(self):
        super().__init__()
        self.count = 0

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.Type.ParentChange:
            self.count += 1
        return False


shared_parent_changes = _QmlParentChangeFilter()
shared_host.installEventFilter(shared_parent_changes)
shared_window._focus_tab("a@example.com")
app.processEvents()
check("switching QML tabs reuses the same scene",
      len(shared_window.findChildren(QmlChatView)) == 1
      and shared_a._view is shared_window._qml_host
      and not isinstance(shared_c._view, QmlChatView)
      and shared_window._qml_host is shared_host
      and shared_host.parentWidget() is shared_container
      and shared_parent_changes.count == 0)
shared_a.set_history([{
    "body": "hello A", "sender": "A",
    "timestamp": "2026-01-01T12:00:00Z", "direction": "incoming",
    "sender_jid": "a@example.com",
}], 50, True)
shared_b.set_history([{
    "body": "hello B", "sender": "B",
    "timestamp": "2026-01-01T12:01:00Z", "direction": "incoming",
    "sender_jid": "b@example.com",
}], 50, True)
shared_window._focus_tab("b@example.com")
app.processEvents()
check("a shared QML scene repopulates the selected tab",
      shared_window._qml_host._model.rowCount() == 1
      and "hello B" in shared_window._qml_host._model.row(0)["body"])
check("the second switch moves only the wrapper to the new slot",
      shared_window._qml_host is shared_host
      and shared_host.parentWidget() is shared_container
      and shared_container.parent() is shared_b._view_slot
      and shared_parent_changes.count == 0)
shared_host.removeEventFilter(shared_parent_changes)
long_rows = [{
    "body": "long %d" % i, "sender": "A",
    "timestamp": "2026-01-01T13:%02d:00Z" % (i % 60),
    "direction": "incoming", "sender_jid": "a@example.com",
} for i in range(80)]
shared_a.set_history(long_rows, 80, True)
shared_window._focus_tab("a@example.com")
app.processEvents()
app.processEvents()
shared_window._focus_tab("b@example.com")
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
_shared_root = shared_window._qml_host.rootObject()
_shared_list = _find_class(_shared_root, "QQuickListView")
_shared_content = float(_shared_list.property("contentHeight"))
_shared_view = float(_shared_list.property("height"))
check("switching a shared scene resets the old scroll extent",
      float(_shared_root.property("_scrollExtent"))
      <= _shared_content + 1.0
      and float(_shared_root.property("scrollFraction")) == 1.0)
check("switching a shared scene keeps the viewport inside the content",
      float(_shared_list.property("contentY"))
      <= max(0.0, _shared_content - _shared_view) + 2.0)
shared_window.close_all()
shared_window.close()
app.processEvents()
check("closing every QML tab releases the shared scene",
      shared_window._qml_host is None
      and len(shared_window.findChildren(QmlChatView)) == 0)

# Opening a second QML chat with an unread anchor must restore the anchor
# without reparenting the shared QQuickWidget (fail6).
anchor_switch = ChatWindow(ChatThemeFactory())
anchor_switch.set_chat_options({"renderer": "qml"})
anchor_room = anchor_switch.open_chat(
    "anchor-room@conference.example.com", "Anchor Room")
anchor_room_rows = [{
    "sender": "Alice", "body": "room row %d" % index,
    "timestamp": "2026-12-26T09:%02d:00Z" % (index % 60),
    "direction": "incoming", "sender_jid": "alice@example.com",
    "message_id": "anchor-room-%d" % index,
} for index in range(30)]
anchor_room.set_history(anchor_room_rows, 50, True)
anchor_switch._focus_tab(anchor_room.jid)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
anchor_host = anchor_switch._qml_host
anchor_container = anchor_switch._qml_container
anchor_parent_changes = _QmlParentChangeFilter()
anchor_host.installEventFilter(anchor_parent_changes)
anchor_chat = anchor_switch.open_chat(
    "1234060895@tg.jabberworld.info", "TG")
anchor_chat_rows = [{
    "sender": "1234060895", "body": "message %d " % index + "text " * 30,
    "timestamp": "2026-12-26T11:%02d:00Z" % index,
    "direction": "incoming",
    "sender_jid": "1234060895@tg.jabberworld.info",
    "message_id": "anchor-chat-%d" % index,
    "stanza_id": str(1798293878072000 + index),
} for index in range(37)]
anchor_boundary = {
    "ref": "anchor-chat-15", "ts": anchor_chat_rows[15]["timestamp"],
    "sid": anchor_chat_rows[15]["stanza_id"]}
anchor_chat.set_restore_anchor(anchor_boundary)
anchor_chat.set_history(anchor_chat_rows, 50, True,
                        anchor=anchor_boundary)
for _ in range(20):
    app.processEvents()
    QtTest.QTest.qWait(30)
check("an unread anchor restores after switching to a new QML tab",
      anchor_switch._qml_host is anchor_host
      and anchor_switch._qml_bound_widget is anchor_chat
      and anchor_chat._view is anchor_host
      and anchor_host.parentWidget() is anchor_container
      and anchor_container.parent() is anchor_chat._view_slot
      and anchor_parent_changes.count == 0
      and not anchor_host.anchor_restore_pending()
      and anchor_host._model.rowCount() == 37)
anchor_host.removeEventFilter(anchor_parent_changes)
anchor_switch.close_all()
anchor_switch.close()
app.processEvents()

# Returning to a QML tab after scrolling up history must keep the same
# reading position (not jump to the newest message).  The shared scene saves
# the live first-visible ref + viewport offset on detach and restores it after
# the model-replace settle on return; new messages in the inactive tab must
# not move that anchor.
scroll_tabs = ChatWindow(ChatThemeFactory())
scroll_tabs.set_chat_options({"renderer": "qml"})
scroll_a = scroll_tabs.open_chat("scroll-a@example.com", "A")
scroll_b = scroll_tabs.open_chat("scroll-b@example.com", "B")
rows_a = [{
    "body": "history %d " % i + "long text " * 8,
    "sender": "Alice", "timestamp": "2026-01-02T10:%02d:00Z" % (i % 60),
    "direction": "incoming", "sender_jid": "scroll-a@example.com",
    "message_id": "scroll-a-%d" % i,
} for i in range(80)]
rows_b = [{
    "body": "other tab %d" % i,
    "sender": "Bob", "timestamp": "2026-01-02T11:%02d:00Z" % (i % 60),
    "direction": "incoming", "sender_jid": "scroll-b@example.com",
    "message_id": "scroll-b-%d" % i,
} for i in range(4)]
scroll_a.set_history(rows_a, 80, True)
scroll_b.set_history(rows_b, 80, True)
scroll_tabs._focus_tab("scroll-a@example.com")
for _ in range(10):
    app.processEvents()
    QtTest.QTest.qWait(25)
scroll_host = scroll_tabs._qml_host
scroll_root = scroll_host.rootObject()
scroll_list = _find_class(scroll_root, "QQuickListView")
for _ in range(4):
    wheel = QtGui.QWheelEvent(
        QtCore.QPointF(250, 150), QtCore.QPointF(250, 150),
        QtCore.QPoint(0, 0), QtCore.QPoint(0, 120),
        QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.NoModifier,
        QtCore.Qt.ScrollPhase.ScrollUpdate, False)
    QtWidgets.QApplication.sendEvent(scroll_host, wheel)
    app.processEvents()
    QtTest.QTest.qWait(30)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(30)
before_y = float(scroll_list.property("contentY"))
before_anchor = scroll_host.scroll_anchor()
check("QML tab scroll-up during history records live anchor",
      scroll_a._user_scrolled_up is True
      and before_anchor[0] != ""
      and before_y > 1.0
      and scroll_root.property("atBottom") is False)
scroll_tabs._focus_tab("scroll-b@example.com")
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(25)
scroll_a.add_message(
    sender="Alice", body="arrived while inactive",
    timestamp="2026-01-02T12:00:00Z", direction="incoming",
    message_id="scroll-a-live")
scroll_tabs._focus_tab("scroll-a@example.com")
for _ in range(14):
    app.processEvents()
    QtTest.QTest.qWait(30)
after_y = float(scroll_list.property("contentY"))
after_anchor = scroll_host.scroll_anchor()
check("returning to a scrolled-up QML tab restores its reading position",
      abs(after_y - before_y) <= 3.0
      and scroll_root.property("atBottom") is False
      and after_anchor[0] == before_anchor[0]
      and abs(after_anchor[1] - before_anchor[1]) <= 2.0)
scroll_tabs.close_all()
scroll_tabs.close()
app.processEvents()

# Closing the current shared-QML tab restores the previously active tab and
# moves the single QML scene to it (not the tab left of the removed index).
close_tabs = ChatWindow(ChatThemeFactory())
close_tabs.set_chat_options({"renderer": "qml"})
close_a = close_tabs.open_chat("close-a@example.com", "A")
close_b = close_tabs.open_chat("close-b@example.com", "B")
close_c = close_tabs.open_chat("close-c@example.com", "C")
close_tabs._focus_tab("close-b@example.com")
close_d = close_tabs.open_chat("close-d@example.com", "D")
check("new QML tab records the previously active tab",
      close_tabs.current_jid() == "close-d@example.com"
      and close_tabs.previous_jid() == "close-b@example.com")
close_tabs._close_tab(close_tabs._tab_widget.currentIndex())
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
close_host = close_tabs._qml_host
close_container = close_tabs._qml_container
check("closing a new QML tab restores the previous active one",
      close_tabs.current_jid() == "close-b@example.com"
      and close_tabs._qml_bound_widget is close_b
      and close_b._view is close_host
      and close_host.parentWidget() is close_container
      and close_container.parent() is close_b._view_slot
      and len(close_tabs.findChildren(QmlChatView)) == 1)
close_tabs.close_chat("close-b@example.com")
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("the shared QML scene follows the next activation-history tab",
      close_tabs.current_jid() == "close-c@example.com"
      and close_tabs._qml_bound_widget is close_c
      and close_c._view is close_host
      and close_host.parentWidget() is close_container
      and close_container.parent() is close_c._view_slot
      and len(close_tabs.findChildren(QmlChatView)) == 1)
close_tabs.close_all()
close_tabs.close()
app.processEvents()

# Typing indicators belong to one conversation: the shared QML scene must not
# leak one tab's footer into the next, and a tab stopped while inactive must
# come back clean.
typing_tabs = ChatWindow(ChatThemeFactory())
typing_tabs.set_chat_options({"renderer": "qml"})
type_a = typing_tabs.open_chat("type-a@example.com", "Type A")
type_b = typing_tabs.open_chat("type-b@example.com", "Type B")
type_room = typing_tabs.open_groupchat(
    "type-room@conference.example.com", "me", "Type Room")
type_a.set_history([{
    "body": "A message", "sender": "Alice",
    "timestamp": "2026-01-02T10:00:00Z", "direction": "incoming",
    "sender_jid": "type-a@example.com", "message_id": "type-a-1",
}], 50, True)
type_b.set_history([{
    "body": "B message", "sender": "Bob",
    "timestamp": "2026-01-02T10:01:00Z", "direction": "incoming",
    "sender_jid": "type-b@example.com", "message_id": "type-b-1",
}], 50, True)
type_room.set_history([{
    "body": "Room message", "sender": "Carol",
    "timestamp": "2026-01-02T10:02:00Z", "direction": "incoming",
    "sender_jid": "type-room@conference.example.com/member",
    "message_id": "type-room-1",
}], 50, True)


def _focus_typing_tab(jid):
    typing_tabs._focus_tab(jid)
    for _ in range(8):
        app.processEvents()
        QtTest.QTest.qWait(25)


def _typing_text():
    return str(typing_tabs._qml_host.rootObject().property("typingText") or "")


_focus_typing_tab("type-a@example.com")
type_a.set_typing("Alice", True)
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("a typing indicator appears in its own QML tab",
      _typing_text() == "Alice is typing...")
_focus_typing_tab("type-b@example.com")
check("switching QML tabs clears the previous typing indicator",
      _typing_text() == "")
type_b.set_typing("Bob", True)
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("another QML tab shows only its own typing indicator",
      _typing_text() == "Bob is typing...")
_focus_typing_tab("type-room@conference.example.com")
check("a conference does not inherit a previous tab's typing indicator",
      _typing_text() == "")
_focus_typing_tab("type-a@example.com")
check("returning restores only that tab's stored typing state",
      _typing_text() == "Alice is typing...")
_focus_typing_tab("type-b@example.com")
type_a.set_typing("Alice", False)
_focus_typing_tab("type-a@example.com")
check("typing stopped while inactive leaves no stale QML indicator",
      _typing_text() == "")
type_b.set_typing("Bob", False)
_focus_typing_tab("type-b@example.com")
type_a.set_typing("Alice", True)
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("typing arriving for another inactive tab does not appear here",
      _typing_text() == "")
_focus_typing_tab("type-a@example.com")
check("the inactive tab's typing state appears when it is shown",
      _typing_text() == "Alice is typing...")
typing_tabs.close_all()
typing_tabs.close()
app.processEvents()

# An exact materialized range must shrink when contentHeight does; otherwise a
# stale estimate keeps a blank footer and lets the wheel scroll past the end.
stale_extent_view = QmlChatView(ChatThemeFactory())
stale_extent_view.resize(420, 260)
stale_extent_view.show()
for index in range(30):
    stale_extent_view.add_message(
        sender="Alice", body="stale %d " % index + "long " * 30,
        timestamp="12:04", direction="incoming",
        message_id="stale-extent-%d" % index,
        raw_timestamp="2026-11-22T12:04:%02dZ" % index)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
_stale_root = stale_extent_view.rootObject()
_stale_root.setProperty("_scrollExtent", 99999.0)
QtCore.QMetaObject.invokeMethod(
    _stale_root, "_acceptScrollExtent",
    QtCore.Qt.ConnectionType.DirectConnection,
    QtCore.Q_ARG("QVariant", False))
_stale_height = float(_stale_root.property("listContentHeight"))
check("an exact materialized range shrinks with its content",
      float(_stale_root.property("_scrollExtent")) <= _stale_height + 1.0)
# A stale footer pad must not survive as an empty strip below the newest
# message: the effective range ends at the real last delegate.
stale_extent_view.scroll_to_bottom()
for _ in range(5):
    app.processEvents()
    QtTest.QTest.qWait(30)
_stale_root.setProperty("_bottomPad", 446.0)
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(30)
_stale_last_bottom = float(_stale_root.property("lastItemBottomPx"))
QtCore.QMetaObject.invokeMethod(
    _stale_root, "_acceptScrollExtent",
    QtCore.Qt.ConnectionType.DirectConnection,
    QtCore.Q_ARG("QVariant", False))
check("a stale footer pad is trimmed to the last delegate",
      _stale_last_bottom > 0
      and float(_stale_root.property("_scrollExtent"))
          <= _stale_last_bottom + 1.0
      and float(_stale_root.property("_bottomPad")) <= 1.0)
stale_extent_view.shutdown()
stale_extent_view.deleteLater()
app.processEvents()

scaled_window = ChatWindow(ChatThemeFactory())
scaled_window.set_chat_options({"renderer": "qml", "text_scale": 2.0})
scaled_window.open_chat("scaled@example.com", "Scaled")
app.processEvents()
check("a shared QML scene receives the saved text scale",
      scaled_window._qml_host._zoom == 2.0
      and int(scaled_window._qml_host.rootObject().property("bodyFontSize"))
      > 16)
zoom_events = []
scaled_window._qml_host.zoom_changed.connect(zoom_events.append)
scaled_window._qml_host._on_zoom_step(1)
check("QML wheel zoom changes the shared scene scale",
      abs(scaled_window._qml_host._zoom - 2.0) > 0.01
      and zoom_events)
scaled_window.close_all()
scaled_window.close()
app.processEvents()

# The QML renderer keeps WebEngine's CSS defaults: 16px body, 11px sender,
# 9px timestamp.  The old 11px body made every chat look different.
theme = ChatThemeFactory()
view2 = QmlChatView(theme)
view2.resize(520, 360)
view2.show()
app.processEvents()
root2 = view2.rootObject()
check("QML body default matches WebEngine",
      root2.property("bodyFontSize") == 16
      and root2.property("senderFontSize") == 11
      and root2.property("timeFontSize") == 9)

view2.add_message(
    sender="Alice", body="/me waves", timestamp="12:00",
    direction="outgoing", message_id="me1",
    raw_timestamp="2026-11-22T12:00:00Z", outgoing=True)
me_row = view2._model.row(0)
check("/me renders as an action row",
      me_row["kind"] == "action"
      and me_row["body"] == "waves"
      and me_row["displayHtml"].startswith("* Alice "))


seen = []
view2.last_seen_changed.connect(
    lambda ref, ts, sid: seen.append((ref, ts, sid)))
view2.add_message(
    sender="Bob", body="second", timestamp="12:01",
    direction="incoming", message_id="m2",
    stanza_id="sid-2", raw_timestamp="2026-11-22T12:01:00Z")
view2._on_visible_refs(json.dumps(["m2"]))
check("visible refs report the bottom message as seen",
      seen and seen[-1] == ("m2", "2026-11-22T12:01:00Z", "sid-2"))

for index in range(20):
    view2.add_message(
        sender="Bob", body="filler %d" % index, timestamp="12:03",
        direction="incoming", message_id="qf-%d" % index,
        raw_timestamp="2026-11-22T12:03:%02dZ" % index)
view2.resize(320, 200)
app.processEvents()

view2.seed_unseen(3, "qf-10")
view2.scroll_to_message("qf-2", highlight=False)
app.processEvents()
app.processEvents()
view2._jump_to_unseen_or_bottom()
app.processEvents()
app.processEvents()
check("above the anchor the floating jump returns to it",
      view2._unseen_anchor == "qf-10"
      and "qf-10" in view2.visible_refs()
      and root2.property("atBottom") is False)
view2._jump_to_unseen_or_bottom()
app.processEvents()
app.processEvents()
check("at the anchor the floating jump goes to the bottom",
      view2._unseen_target == "" and view2._unseen_anchor == ""
      and root2.property("atBottom") is True)
view2.seed_unseen(3, "qf-10")
view2.scroll_to_message("qf-2", highlight=False)
app.processEvents()
app.processEvents()
view2.set_unseen_target("qf-15")
check("the stable anchor is not moved by a seen target",
      view2._unseen_anchor == "qf-10")
view2._jump_to_unseen_or_bottom()
app.processEvents()
app.processEvents()
check("a later upward scroll returns to the same anchor",
      "qf-10" in view2.visible_refs()
      and "qf-15" not in view2.visible_refs())
view2.scroll_to_time("2026-11-22T12:03:05Z")
check("a timestamp scroll does not raise",
      view2._model.rowCount() == 22)
view2.scroll_to_message("me1", anchor_restore=True)
view2._on_visible_refs(json.dumps(["me1"]))
check("a visible anchor clears the pending restore",
      not view2.anchor_restore_pending()
      and view2.is_scrolled_up() is True)

cache = MediaCache(os.path.join(_SCRATCH, "media"))
cache.store("https://example.com/pic.png",
            thumb_bytes=base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAACXBIWXMAAA7E"
                "AAAOxAGVKw4bAAAAFklEQVQImWP8z8DAwMDAxMDAwMDAAAANHQEDDMfniQ"
                "AAAABJRU5ErkJggg=="),
            mime="image/png", kind="image")
media_theme = ChatThemeFactory()
media_service = MediaPreviewService(cache)
media_theme.set_media_preview(media_service, "images", 200)
media_view = QmlChatView(media_theme)
media_view.resize(320, 240)
media_view.add_message(
    sender="Bob", body="https://example.com/pic.png", timestamp="12:02",
    direction="incoming", message_id="pic1",
    raw_timestamp="2026-11-22T12:02:00Z")
pic_row = media_view._model.row(0)
pic_media = pic_row["media"]
check("cached image previews expose a local file for QML",
      bool(pic_media.get("thumbnailFile"))
      and str(pic_media["thumbnailFile"]).startswith("file://"))
check("QML rich text does not inline the media thumbnail a second time",
      "stanza-media" not in pic_row["bodyHtml"]
      and "data:image" not in pic_row["bodyHtml"])
check("QML hides the image URL behind its preview",
      "example.com" not in pic_row["bodyHtml"]
      and pic_media.get("preview") is True)
check("the QML media card still carries the thumbnail file",
      bool(pic_media.get("thumbnailFile")))
check("the QML preview box follows the cached thumbnail aspect ratio",
      pic_media.get("previewWidth") == 2
      and pic_media.get("previewHeight") == 2
      and pic_media.get("previewDimsKnown") is True)
wide_view = QmlChatView(media_theme)
wide_view.add_message(
    sender="Bob", body="wide", timestamp="12:02", direction="incoming",
    message_id="wide1", raw_timestamp="2026-11-22T12:02:00Z",
    media={"url": "https://example.com/wide.jpg", "width": 1600,
           "height": 800, "kind": "image", "media_type": "image/jpeg",
           "name": "wide.jpg"})
wide_media = wide_view._model.row(0)["media"]
check("SIMS image dimensions reserve a proportional QML preview box",
      wide_media.get("previewWidth") == 200
      and wide_media.get("previewHeight") == 100
      and wide_media.get("previewDimsKnown") is True)
# A real wide thumbnail file gives the same compact box when SIMS dimensions
# are absent (e.g. an older upload).
wide_image = QtGui.QImage(80, 20, QtGui.QImage.Format.Format_RGB32)
wide_image.fill(QtGui.QColor("#336699"))
wide_buffer = QtCore.QBuffer()
wide_buffer.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
wide_image.save(wide_buffer, "PNG")
wide_bytes = bytes(wide_buffer.data())
unknown_view = QmlChatView(media_theme)
unknown_view.add_message(
    sender="Bob", body="unknown", timestamp="12:03",
    direction="incoming", message_id="wide2",
    raw_timestamp="2026-11-22T12:03:00Z",
    media={"url": "https://example.com/wide2.jpg", "kind": "image",
           "media_type": "image/jpeg", "name": "wide2.jpg"})
unknown_before = unknown_view._model.row(0)["media"]
check("an uncached image without dimensions starts with a compact box",
      unknown_before.get("previewDimsKnown") is False
      and unknown_before.get("previewHeight", 0) < 200)
cache.store("https://example.com/wide2.jpg",
            thumb_bytes=wide_bytes, mime="image/png", kind="image")
unknown_view.set_media_thumbnail(
    "https://example.com/wide2.jpg", "data:image/png;base64,AAAA")
unknown_after = unknown_view._model.row(0)["media"]
check("a thumbnail update supplies the missing preview dimensions",
      unknown_after.get("previewWidth") == 80
      and unknown_after.get("previewHeight") == 20
      and unknown_after.get("previewDimsKnown") is True)
_tmp_wide = os.path.join(_SCRATCH, "wide-size.png")
with open(_tmp_wide, "wb") as fh:
    fh.write(wide_bytes)
check("image_file_size reads dimensions from the header",
      image_file_size(_tmp_wide) == (80, 20))
_client_src = open(os.path.join(_ROOT, "stanza_im/core/client.py"),
                   encoding="utf-8").read()
check("HTTP uploads include image dimensions in the SIMS media dict",
      "_http_upload_flow" in _client_src
      and 'if content_type.startswith("image/"):' in _client_src
      and '"width": int(width or 0), "height": int(height or 0)'
      in _client_src)
wide_view.deleteLater()
unknown_view.deleteLater()
app.processEvents()
check("a cached thumbnail does not duplicate its data URI in the QML model",
      not pic_media.get("thumbnail"))
media_view.set_media_thumbnail(
    "https://example.com/pic.png",
    "data:image/png;base64,AAAA")
updated_media = media_view._model.row(0)["media"]
check("a thumbnail update keeps the cached file without the data URI",
      bool(updated_media.get("thumbnailFile"))
      and not updated_media.get("thumbnail"))

_resolved_primary = "https://example.com/resolved-primary.jpg"
_resolved_fallback = "https://example.com/resolved-fallback.jpg"
cache.store(_resolved_primary,
            original_bytes=b"resolved-original",
            thumb_bytes=base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAACXBIWXMAAA7E"
                "AAAOxAGVKw4bAAAAFklEQVQImWP8z8DAwMDAxMDAwMDAAAANHQEDDMfniQ"
                "AAAABJRU5ErkJggg=="),
            kind="image", resolved_url=_resolved_fallback)
resolved_view = QmlChatView(media_theme)
resolved_view.add_message(
    sender="Bob", body="подпись %s" % _resolved_fallback,
    timestamp="12:04", direction="incoming", message_id="resolved1",
    raw_timestamp="2026-11-22T12:04:00Z",
    media={"url": _resolved_primary,
           "fallback_urls": [_resolved_fallback],
           "kind": "image", "media_type": "image/jpeg",
           "name": "sticker.jpg"})
resolved_row = resolved_view._model.row(0)
resolved_media = resolved_row["media"]
check("QML media carries the resolved candidate URL",
      resolved_media.get("resolvedUrl") == _resolved_fallback
      and resolved_media.get("url") == _resolved_primary)
check("QML hides both primary and fallback media URLs behind the preview",
      _resolved_primary not in resolved_row["bodyHtml"]
      and _resolved_fallback not in resolved_row["bodyHtml"]
      and "подпись" in resolved_row["bodyHtml"])
resolved_view.deleteLater()
app.processEvents()

# A media preview must sit where the hidden URL was (the empty body collapses)
# and before reactions / quick responses, matching the WebEngine order.
_chat_qml_for_order = open(os.path.join(
    _ROOT, "resources/qml/chat/ChatView.qml"), encoding="utf-8").read()
check("QML renders media previews before reactions and quick responses",
      _chat_qml_for_order.index("id: bodyBox")
      < _chat_qml_for_order.index("id: inlineMedia\n")
      < _chat_qml_for_order.index("id: mediaImageLoader\n")
      < _chat_qml_for_order.index("id: reactionsLoader\n")
      < _chat_qml_for_order.index("id: quickLoader\n"))
_stack_view = QmlChatView(media_theme)
_stack_view.resize(520, 360)
_stack_view.show()
_stack_reaction = [{"emoji": "👍", "count": 1, "mine": False,
                    "title": "Bob"}]
_stack_view.add_message(
    sender="Bob", body="https://example.com/pic.png", timestamp="12:20",
    direction="incoming", message_id="stack-media",
    raw_timestamp="2026-11-22T12:20:00Z", reactions=_stack_reaction)
_stack_view.add_message(
    sender="Bob", body="caption https://example.com/pic.png",
    timestamp="12:21", direction="incoming", message_id="stack-caption",
    raw_timestamp="2026-11-22T12:21:00Z", reactions=_stack_reaction)
for _ in range(8):
    app.processEvents()
    QtTest.QTest.qWait(25)
_stack_root = _stack_view.rootObject()
_stack_list = _find_class(_stack_root, "QQuickListView")
_stack_items = []
if _stack_list is not None:
    for _index in (0, 1):
        _item = _stack_list.itemAtIndex(_index)
        if _item is not None:
            _stack_items.append((_item,
                _find_object_name(_item, "messageBodyBox"),
                _find_object_name(_item, "mediaImageLoader"),
                _find_object_name(_item, "reactionSlot")))
check("both QML media rows are materialized for layout checks",
      len(_stack_items) == 2
      and all(body is not None and media is not None
              and reactions is not None
              for _item, body, media, reactions in _stack_items))
if len(_stack_items) == 2:
    _plain_item, _plain_body, _plain_media, _plain_reactions = _stack_items[0]
    _cap_item, _cap_body, _cap_media, _cap_reactions = _stack_items[1]
    check("a media-only QML body collapses instead of leaving blank space",
          _plain_body.property("visible") is False
          and float(_plain_body.property("height")) == 0
          and float(_plain_media.property("height")) > 0
          and float(_plain_media.property("y"))
              <= float(_plain_reactions.property("y")))
    _caption_text = _find_object_name(_cap_body, "bodyText")
    _caption_row = _stack_view._model.row(1)
    check("a media caption stays above its inline preview and reactions",
          _cap_body.property("visible") is True
          and "caption" in str(_caption_text.property("text") or "")
          and "example.com" not in str(_caption_text.property("text") or "")
          and _caption_row.get("mediaInlineShown") is True
          and not _caption_row.get("mediaGallery")
          and float(_cap_body.property("y"))
              < float(_cap_reactions.property("y")))
    check("a media attachment caption keeps its preview below the text",
          _plain_body.property("visible") is False
          and float(_plain_media.property("y"))
              <= float(_plain_reactions.property("y")))
_stack_view.shutdown()
_stack_view.deleteLater()
app.processEvents()

# Every message reserves one reaction row under its content: adding/removing
# chips must not change any delegate height, scroll position or last bottom.
reserve_view = QmlChatView(ChatThemeFactory())
reserve_view.resize(520, 320)
reserve_view.show()
reserve_rows = [{
    "sender": "Bob", "body": "reserve %d " % index + "long text " * 8,
    "timestamp": "12:%02d" % index, "direction": "incoming",
    "message_id": "reserve-%d" % index,
    "raw_timestamp": "2026-11-22T12:%02d:00Z" % index,
} for index in range(6)]
reserve_view.replace_messages(reserve_rows)
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(25)
reserve_view.scroll_to_bottom()
for _ in range(10):
    app.processEvents()
    QtTest.QTest.qWait(25)
reserve_root = reserve_view.rootObject()
reserve_list = _find_class(reserve_root, "QQuickListView")
reserve_items = [reserve_list.itemAtIndex(i) for i in range(6)] \
    if reserve_list is not None else []
reserve_slots = [_find_object_name(item, "reactionSlot")
                 for item in reserve_items]
check("every QML message keeps a fixed empty reaction slot",
      len(reserve_items) == 6
      and all(item is not None and slot is not None
              for item, slot in zip(reserve_items, reserve_slots))
      and all(abs(float(slot.property("height")) - 20.0) <= 0.5
              and abs(float(slot.property("height"))
                      - float(reserve_root.property("reactionSlotHeight")))
              <= 0.5
              for slot in reserve_slots)
      and all(_find_object_name(item, "reactionsLoader").property("active")
              is False for item in reserve_items))
reserve_before_geom = [
    (float(item.property("y")), float(item.property("height")))
    for item in reserve_items]
reserve_before_scroll = (
    float(reserve_list.property("contentY")),
    float(reserve_root.property("lastItemBottomPx")),
)
reserve_last_body = _find_object_name(reserve_items[-1], "bodyText")
reserve_before_body = _item_map(reserve_last_body, reserve_items[-1])
reserve_last_slot = reserve_slots[-1]
reserve_slot_before = _item_map(reserve_last_slot, reserve_items[-1])
reserve_view.update_reactions_data(
    "reserve-5", [{"emoji": "👍", "count": 1, "mine": False,
                   "title": "Bob"}])
for _ in range(5):
    app.processEvents()
    QtTest.QTest.qWait(20)
reserve_after_geom = [
    (float(item.property("y")), float(item.property("height")))
    for item in reserve_items]
reserve_after_scroll = (
    float(reserve_list.property("contentY")),
    float(reserve_root.property("lastItemBottomPx")),
)
reserve_after_body = _item_map(reserve_last_body, reserve_items[-1])
reserve_after_slot = _item_map(reserve_last_slot, reserve_items[-1])
reserve_loader = _find_object_name(reserve_items[-1], "reactionsLoader")
reserve_chip = _find_object_name(reserve_items[-1], "reactionChip")
reserve_chip_tl = _item_map(reserve_chip, reserve_items[-1])
reserve_chip_br = _item_map(
    reserve_chip, reserve_items[-1],
    float(reserve_chip.property("width")),
    float(reserve_chip.property("height")))
reserve_root_bottom = _item_map(
    reserve_root, reserve_root,
    float(reserve_list.property("width")),
    float(reserve_list.property("height")))[1]
check("adding a QML reaction does not shift rows or the bottom range",
      all(abs(after[0] - before[0]) <= 0.5
          and abs(after[1] - before[1]) <= 0.5
          for after, before in zip(reserve_after_geom, reserve_before_geom))
      and abs(reserve_after_scroll[0] - reserve_before_scroll[0]) <= 0.5
      and abs(reserve_after_scroll[1] - reserve_before_scroll[1]) <= 0.5
      and abs(reserve_after_body[0] - reserve_before_body[0]) <= 0.5
      and abs(reserve_after_body[1] - reserve_before_body[1]) <= 0.5
      and abs(reserve_after_slot[0] - reserve_slot_before[0]) <= 0.5
      and abs(float(reserve_last_slot.property("height")) - 20.0) <= 0.5)
check("a QML reaction draws inside the reserved slot and viewport",
      reserve_loader.property("active") is True
      and reserve_chip is not None
      and reserve_chip_tl[1] >= reserve_after_slot[1] - 0.5
      and reserve_chip_br[1] <= reserve_after_slot[1] + 20.5
      and reserve_chip_br[1] <= reserve_root_bottom + 1.0)
reserve_view.update_reactions_data("reserve-5", [])
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
reserve_after_remove_geom = [
    (float(item.property("y")), float(item.property("height")))
    for item in reserve_items]
check("removing reactions leaves the reserved slot and row geometry intact",
      reserve_loader.property("active") is False
      and all(abs(after[0] - before[0]) <= 0.5
              and abs(after[1] - before[1]) <= 0.5
              for after, before in zip(reserve_after_remove_geom,
                                       reserve_before_geom))
      and abs(float(reserve_last_slot.property("height")) - 20.0) <= 0.5)

many_reactions = [
    {"emoji": emoji, "count": 1, "mine": False, "title": "Bob"}
    for emoji in ("😀", "👍", "🎉", "❤️", "🔥", "😢", "😮", "😂")
]
reserve_view.update_reactions_data("reserve-5", many_reactions)
for _ in range(5):
    app.processEvents()
    QtTest.QTest.qWait(20)
reserve_items_after = [reserve_list.itemAtIndex(i) for i in range(6)]
check("QML caps visible reactions to one reserved row with an overflow chip",
      _count_object_name(reserve_items_after[-1], "reactionChip") == 6
      and _find_object_name(
          reserve_items_after[-1], "reactionMoreChip").property("visible")
      is True
      and str(_find_object_name(
          reserve_items_after[-1], "reactionMoreText").property("text")) == "+2"
      and all(abs(float(item.property("height"))
                  - before[1]) <= 0.5
              for item, before in zip(reserve_items_after,
                                      reserve_before_geom)))
reserve_links = []
reserve_view.link_clicked.connect(reserve_links.append)
more_chip = _find_object_name(reserve_items_after[-1], "reactionMoreChip")
more_x, more_y = _item_map(
    more_chip, reserve_root,
    float(more_chip.property("width")) / 2.0,
    float(more_chip.property("height")) / 2.0)
QtTest.QTest.mouseClick(
    reserve_view, QtCore.Qt.MouseButton.LeftButton,
    QtCore.Qt.KeyboardModifier.NoModifier,
    QtCore.QPoint(round(more_x), round(more_y)))
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(15)
check("the QML overflow chip opens the reaction list",
      reserve_links == ["stanza:reactions:reserve-5"])
reserve_view.shutdown()
reserve_view.deleteLater()
app.processEvents()

# QML rows request previews lazily for visible rows only, and respect the
# per-chat image limit before starting a download.
_lazy_service = MediaPreviewService(cache)
_lazy_requests = []
_lazy_service.request = lambda url, force=False: _lazy_requests.append(url)
_lazy_theme = ChatThemeFactory()
_lazy_theme.set_media_preview(_lazy_service, "images", 200, 1)
_lazy_view = QmlChatView(_lazy_theme)
_lazy_view.add_message(
    sender="Bob", body="small", timestamp="12:10", direction="incoming",
    message_id="lazy-small", raw_timestamp="2026-11-22T12:10:00Z",
    media={"url": "https://example.com/small.jpg", "size": 100000})
_lazy_view.add_message(
    sender="Bob", body="large", timestamp="12:11", direction="incoming",
    message_id="lazy-large", raw_timestamp="2026-11-22T12:11:00Z",
    media={"url": "https://example.com/large.jpg", "size": 2 * 1024 * 1024})
_lazy_view.add_message(
    sender="Bob", body="offscreen", timestamp="12:12", direction="incoming",
    message_id="lazy-offscreen", raw_timestamp="2026-11-22T12:12:00Z",
    media={"url": "https://example.com/offscreen.jpg", "size": 100000})
check("building QML rows does not eagerly download previews",
      _lazy_requests == [])
_lazy_view._on_visible_refs(json.dumps(["lazy-small", "lazy-large"]))
check("only a visible, under-limit row requests its preview",
      _lazy_requests == ["https://example.com/small.jpg"])
_lazy_view._on_visible_refs(json.dumps(["lazy-offscreen"]))
check("a row requests its preview when it scrolls into view",
      _lazy_requests == ["https://example.com/small.jpg",
                         "https://example.com/offscreen.jpg"])
_lazy_view.shutdown()
_lazy_view.deleteLater()
app.processEvents()

# A cached primary thumbnail must not suppress the other gallery items.
_lazy_multi_service = MediaPreviewService(cache)
_lazy_multi_requests = []
_lazy_multi_service.request = (
    lambda url, force=False: _lazy_multi_requests.append(url))
_lazy_multi_theme = ChatThemeFactory()
_lazy_multi_theme.set_media_preview(
    _lazy_multi_service, "images", 200, 1)
_lazy_multi_view = QmlChatView(_lazy_multi_theme)
_lazy_multi_view.add_message(
    sender="Bob", body="https://example.com/m1.png "
    "https://example.com/m2.png https://example.com/m3.png",
    timestamp="12:13", direction="incoming", message_id="lazy-multi",
    raw_timestamp="2026-11-22T12:13:00Z",
    media={"url": "https://example.com/m1.png", "kind": "image",
           "thumbnail": "data:image/png;base64,AAAA"})
_lazy_multi_view._on_visible_refs(json.dumps(["lazy-multi"]))
check("cached primary does not suppress other gallery previews",
      _lazy_multi_requests == ["https://example.com/m2.png",
                               "https://example.com/m3.png"])
_lazy_multi_view.shutdown()
_lazy_multi_view.deleteLater()
app.processEvents()

all_theme = ChatThemeFactory()
all_theme.set_media_preview(MediaPreviewService(cache), "all", 200)
all_view = QmlChatView(all_theme)
all_view.resize(360, 240)
all_view.add_message(
    sender="Bob", body="https://example.com/song.mp3", timestamp="12:04",
    direction="incoming", message_id="aud1",
    raw_timestamp="2026-11-22T12:04:00Z")
audio_row = all_view._model.row(0)
check("QML hides an audio URL behind its player",
      "example.com" not in audio_row["bodyHtml"]
      and audio_row["media"].get("kind") == "audio"
      and audio_row["media"].get("preview") is True)
all_view.add_message(
    sender="Bob", body="https://example.com/clip.mp4", timestamp="12:05",
    direction="incoming", message_id="vid2",
    raw_timestamp="2026-11-22T12:05:00Z")
video_preview_row = all_view._model.row(1)
check("QML hides a video URL behind its player",
      "example.com" not in video_preview_row["bodyHtml"]
      and video_preview_row["media"].get("kind") == "video"
      and video_preview_row["media"].get("preview") is True)
none_theme = ChatThemeFactory()
none_theme.set_media_preview(MediaPreviewService(cache), "none", 200)
none_view = QmlChatView(none_theme)
none_view.add_message(
    sender="Bob", body="https://example.com/off.png", timestamp="12:06",
    direction="incoming", message_id="off1",
    raw_timestamp="2026-11-22T12:06:00Z")
none_row = none_view._model.row(0)
check("QML keeps the URL when media previews are off",
      "example.com" in none_row["bodyHtml"]
      and not none_row["media"].get("preview"))
none_view.deleteLater()
all_view.deleteLater()
app.processEvents()

# Multiple image URLs become inline chips and a gallery; a single URL in text
# becomes an inline image (preview card suppressed).
_gallery_service = MediaPreviewService(cache)
_gallery_service.request = lambda url, force=False: None
_gallery_theme = ChatThemeFactory()
_gallery_theme.set_media_preview(_gallery_service, "images", 200)
_gallery_view = QmlChatView(_gallery_theme)
for _filler in range(3):
    _gallery_view.add_message(
        sender="Bob", body="filler %d" % _filler, timestamp="12:2%d" % _filler,
        direction="incoming", message_id="filler-%d" % _filler,
        raw_timestamp="2026-11-22T12:2%d:00Z" % _filler)
_gallery_view.add_message(
    sender="Bob", body="one https://example.com/a.png two "
    "https://example.com/b.jpg three https://example.com/c.png four",
    timestamp="12:30", direction="incoming", message_id="gallery-1",
    raw_timestamp="2026-11-22T12:30:00Z")
_gallery_view.add_message(
    sender="Bob", body="caption https://example.com/one.png",
    timestamp="12:31", direction="incoming", message_id="inline-1",
    raw_timestamp="2026-11-22T12:31:00Z")
_gallery_row = _gallery_view._model.row(3)
_inline_row = _gallery_view._model.row(4)
check("QML multiple images become inline chips plus a gallery",
      _gallery_row["bodyHtml"].count("stanza:gallery:gallery-1/") == 3
      and "one " in _gallery_row["bodyHtml"]
      and len(_gallery_row["mediaGallery"]) == 3
      and _gallery_row["mediaInlineShown"] is True)
check("QML single image in text is inline without a gallery block",
      _inline_row["mediaInlineShown"] is True
      and not _inline_row["mediaGallery"]
      and "caption" in _inline_row["bodyHtml"]
      and "example.com" not in _inline_row["bodyHtml"])
_gallery_view.resize(520, 320)
_gallery_view.show()
for _ in range(8):
    app.processEvents()
    QtTest.QTest.qWait(25)
_gallery_view.scroll_to_bottom()
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(25)
_gallery_root = _gallery_view.rootObject()
_gallery_list = _find_class(_gallery_root, "QQuickListView")
_gallery_item = (_gallery_list.itemAtIndex(3)
                 if _gallery_list is not None else None)
_gallery_loader = (_find_object_name(_gallery_item, "mediaGalleryLoader")
                   if _gallery_item is not None else None)
_gallery_cells = (_find_object_names(_gallery_item, "mediaGalleryCell")
                  if _gallery_item is not None else [])
check("QML multi-image gallery materializes clickable cells",
      _gallery_loader is not None
      and _gallery_loader.property("active") is True
      and len(_gallery_cells) == 3)
_gallery_badges = [_find_object_name(_cell, "mediaGalleryIndex")
                   for _cell in _gallery_cells]
_gallery_badge_texts = [
    str(_find_object_name(_cell, "mediaGalleryIndexText").property("text"))
    if _find_object_name(_cell, "mediaGalleryIndexText") is not None else ""
    for _cell in _gallery_cells]
_gallery_mice = [_find_object_name(_cell, "mediaGalleryMouse")
                 for _cell in _gallery_cells]
check("QML gallery cells carry hidden 1-based number badges",
      all(_badge is not None for _badge in _gallery_badges)
      and _gallery_badge_texts == ["1", "2", "3"]
      and all(_badge.property("visible") is False
              for _badge in _gallery_badges)
      and all(_mouse is not None
              and _mouse.property("hoverEnabled") is True
              for _mouse in _gallery_mice))
_gallery_links = []
_gallery_view.link_clicked.connect(_gallery_links.append)
for _cell in _gallery_cells:
    _cx, _cy = _item_map(
        _cell, _gallery_root,
        float(_cell.property("width")) / 2.0,
        float(_cell.property("height")) / 2.0)
    QtTest.QTest.mouseClick(
        _gallery_view, QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
        QtCore.QPoint(round(_cx), round(_cy)))
    for _ in range(3):
        app.processEvents()
        QtTest.QTest.qWait(15)
check("QML gallery cells pass their own indexes, not the row index",
      _gallery_links == ["stanza:gallery:gallery-1/0",
                         "stanza:gallery:gallery-1/1",
                         "stanza:gallery:gallery-1/2"])
_gallery_thumb = ("data:image/png;base64,"
                  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
                  "AAAADUlEQVR42mP8z8BQDwAFgwJ/lK3V5QAAAABJRU5ErkJggg==")
_gallery_view.set_media_thumbnail(
    "https://example.com/a.png", _gallery_thumb)
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(15)
_gallery_after = _gallery_view._model.row(3)
check("QML gallery updates a thumbnail in place",
      len(_gallery_after.get("mediaGallery") or []) == 3
      and _gallery_after["mediaGallery"][0].get("thumbnail")
      == _gallery_thumb
      and len(_find_object_names(_gallery_item, "mediaGalleryCell")) == 3)
_inline_item = (_gallery_list.itemAtIndex(4)
                if _gallery_list is not None else None)
_inline_body = (_find_object_name(_inline_item, "bodyText")
                if _inline_item is not None else None)
_inline_before_text = (str(_inline_body.property("text") or "")
                       if _inline_body is not None else "")
_inline_before_height = (float(_inline_body.property("implicitHeight"))
                         if _inline_body is not None else 0.0)
_inline_img = QtGui.QImage(120, 80, QtGui.QImage.Format.Format_RGB32)
_inline_img.fill(QtGui.QColor(140, 90, 40))
_inline_buf = QtCore.QBuffer()
_inline_buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
_inline_img.save(_inline_buf, "PNG")
_inline_raw = bytes(_inline_buf.data())
cache.store("https://example.com/one.png", original_bytes=_inline_raw,
            thumb_bytes=_inline_raw, kind="image")
_gallery_view.set_media_thumbnail(
    "https://example.com/one.png", "data:image/png;base64,AAAA")
for _ in range(8):
    app.processEvents()
    QtTest.QTest.qWait(20)
_inline_row_after = _gallery_view._model.row(4)
_inline_after_text = (str(_inline_body.property("text") or "")
                      if _inline_body is not None else "")
_inline_after_height = (float(_inline_body.property("implicitHeight"))
                        if _inline_body is not None else 0.0)
check("QML inline single-image thumbnail updates displayHtml",
      "🖼" in _inline_before_text
      and "<img" in _inline_row_after["bodyHtml"]
      and "<img" in _inline_row_after["displayHtml"]
      and "🖼" not in _inline_row_after["displayHtml"])
check("QML inline single-image thumbnail repaints in place",
      "<img" in _inline_after_text
      and "🖼" not in _inline_after_text
      and _inline_after_height > _inline_before_height)
_gallery_view.shutdown()
_gallery_view.deleteLater()
app.processEvents()
chat_qml = open(os.path.join(_ROOT, "resources/qml/chat/ChatView.qml"),
                encoding="utf-8").read()
check("QML gallery number badges are bound to mouse hover",
      "visible: galleryMouse.containsMouse" in chat_qml
      and 'objectName: "mediaGalleryMouse"' in chat_qml
      and "hoverEnabled: true" in chat_qml)
check("the QML last visible index never falls back to the model tail",
      "return index >= 0 ? index : list.count - 1" not in chat_qml
      and "if (index < 0 && y > 0)" in chat_qml)
check("QML content growth keeps the bottom-follow flag",
      "if (!realBottom)\n                root._stickBottom = false"
      not in chat_qml
      and "_followPending" in chat_qml)
check("QML polls visible refs while active",
      "id: visiblePoll" in chat_qml
      and "root.visible && root.viewActive" in chat_qml)
check("the QML footer pad is based on contentHeight minus the pad",
      "list.contentHeight - root._bottomPad" in chat_qml
      and "_padChanging" in chat_qml)
check("QML rejects invalid last-delegate geometry before reporting bottom",
      "var invalidGeometry = needed <= 0.5" in chat_qml
      and "root._bottomUserRequested = false" in chat_qml)
check("the QML materializes short histories and virtualizes long ones",
      "cacheBuffer: list.count <= root.materializeLimit" in chat_qml
      and "? root.materializeBuffer" in chat_qml
      and "Math.min(\n                2000" in chat_qml)
_reaction_qml = chat_qml.split("id: reactionsComponent", 1)[1].split(
    "id: quickLoader", 1)[0]
check("QML reaction chips expose a reactor tooltip",
      "ToolTip" in _reaction_qml
      and "modelData.title" in _reaction_qml
      and "hoverEnabled: true" in _reaction_qml)
check("the QML jump button hides as soon as the bottom is reached",
      "visible: (root.unseenCount > 0 || root.scrolledUp)\n"
      "                && !root.atBottom" in chat_qml)
check("QML near-top only fires from user scroll",
      "_triggerNearTop(\"wheel\")" in chat_qml
      and "_triggerNearTop(\"thumb\")" in chat_qml
      and "nearTopReached()" in chat_qml)
check("the QML last visible index uses the effective range",
      "property int lastVisibleIndex" in chat_qml
      and "var bottom = root._rangeBottom()" in chat_qml
      and "list.contentHeight - 1,\n            list.contentY" not in chat_qml)
check("the QML scrollbar size follows a stable effective extent",
      "_scrollExtent" in chat_qml
      and "extentTimer.restart()" in chat_qml
      and "var rangeBottom = root._rangeBottom()" in chat_qml
      and "function _rangeBottom()" in chat_qml)
check("a stale footer pad cannot poison the scroll range",
      "var height = Math.max(0, list.contentHeight)" in chat_qml
      and "actualTail < height - 0.5" in chat_qml
      and "root._bottomPad = 0" in chat_qml
      and "root._scrollExtent = actualBottom" not in chat_qml)
check("QML wheel and scrollbar use the contentHeight range",
      "var contentMaxY" in chat_qml
      and "Math.min(\n                    contentMaxY, oldY - delta)"
      in chat_qml
      and "bottomMaxY" not in chat_qml.split("WheelHandler", 1)[-1])
check("QML wheel follows the effective range cap",
      "root._maxScrollY()" in chat_qml
      and "root.lastItemBottomPx + root.typingHeight" in chat_qml
      and "root.lastItemBottomPx = bottom > 0 ? bottom : 0" in chat_qml)
check("QML preserve clamps without overwriting contentY",
      "function _clampScrollY()" in chat_qml
      and "list.contentY = Math.max(0, list.contentY)" not in chat_qml)
_qml_view_src = open(os.path.join(_ROOT, "stanza_im/ui/chat_view_qml.py"),
                     encoding="utf-8").read()
check("the QML view primes and diagnoses its first frame",
      "QMLPAINT[black]" in _qml_view_src
      and "sceneGraphError" in _qml_view_src
      and "_prime_frame" in _qml_view_src
      and "setClearColor(QtGui.QColor(bg))" in _qml_view_src)
check("the QML view reports a stuck wheel move",
      "QMLWHEEL" in _qml_view_src and "wheelDebug" in _qml_view_src)
check("QML skips a self-triggered settle at the real bottom",
      "var atBottom = root.atRealBottom()" in chat_qml
      and 'root._pinBottom("content-height")' in chat_qml
      and "pin-skip at-bottom" in chat_qml)
check("QML wheel at the real bottom rechecks a stale last delegate",
      "if (!root.lastItemReady || !root.atRealBottom()" in chat_qml
      and "root.lastItemBottomPx < list.contentY" in chat_qml)
check("a delegate above the viewport is not a ready bottom",
      "root.lastItemReady = bottom > 0 && bottom >= list.contentY - 0.5"
      in chat_qml
      and '_scrollToLastItem("stale-bottom")' in chat_qml)
check("the scroll extent uses the last delegate for both ranges",
      "var actual = root._lastItemBottom()" in chat_qml
      and "actualTail < height - 0.5" in chat_qml
      and "actualTail <= height + 0.5" in chat_qml)
check("atBottom requires the last model row",
      "root.lastVisibleIndex >= 0" in chat_qml
      and "root.lastVisibleIndex < list.count - 1" in chat_qml)
_widget_src = open(os.path.join(_ROOT, "stanza_im/ui/chat_widget.py"),
                   encoding="utf-8").read()
_window_src = open(os.path.join(_ROOT, "stanza_im/ui/chat_window.py"),
                   encoding="utf-8").read()
check("the default QML window is smaller than the old 250-row scene",
      "QML_WINDOW_ROWS = 100" in _qml_view_src
      and "set_window_rows(QML_WINDOW_ROWS)" in _widget_src
      and "set_window_rows(QML_WINDOW_ROWS)" in _window_src
      and "set_window_rows(250)" not in _widget_src
      and "set_window_rows(250)" not in _window_src)
check("a boundary re-render resumes scroll reports",
      "RENDER[resume]" in _widget_src
      and "_resume_render_scroll_reports" in _widget_src)
check("selection auto-scroll compares the viewport, not content coordinates",
      "var viewPoint = area.mapToItem(" in chat_qml
      and "list, mouse.x, mouse.y" in chat_qml)
check("QML action buttons use the WebEngine geometry",
      _action_width == 17 and _action_height == 14
      and _action_bar_height == 16)
check("QML floating buttons use the larger size", _fab_size == 48)
check("QML unread marker rows still render their message",
      'visible: model.kind !== "status" && !model.unreadMarker'
      not in chat_qml
      and 'visible: model.kind !== "status"' in chat_qml)
check("QML first unread message keeps hover actions",
      "active: rowHover.hovered\n"
      "                                        && model.kind !== \"status\""
      in chat_qml)
check("QML avatar spans two text lines",
      "property real avatarSize" in chat_qml
      and "Math.max(40" in chat_qml
      and "avatar.width + messageRow.spacing" in chat_qml
      and "fillMode: Image.PreserveAspectFit" in chat_qml)
check("QML action root fills the slot and the background wraps the buttons",
      "id: actionsRoot" in chat_qml
      and 'objectName: "messageActionBackground"' in chat_qml
      and "width: actionsRow.implicitWidth + 4" in chat_qml
      and "visibleActionCount" not in chat_qml
      and "width: root.actionSlotWidth\n"
          "                                        height: root.actionBarHeight"
      in chat_qml)
_body_select_qml = chat_qml.split("id: bodySelect", 1)[1].split(
    "onCanceled", 1)[0]
check("QML Ctrl+wheel zooms the chat instead of scrolling",
      "event.modifiers & Qt.ControlModifier" in chat_qml
      and "chatBridge.zoomStep" in chat_qml)
check("QML body links use the hand cursor",
      "linkAt" in _body_select_qml
      and "property bool overLink" in _body_select_qml
      and "Qt.PointingHandCursor" in _body_select_qml
      and "cursorShape: Qt.IBeamCursor" not in _body_select_qml
      and "updateLinkCursor(mouse.x, mouse.y)" in _body_select_qml)
check("QML selection prevents the ListView from stealing the drag",
      "preventStealing: true" in chat_qml
      and "interactive: false" in chat_qml)
check("QML selection keeps a click below the drag threshold",
      "selectionPressX" in chat_qml
      and "Math.abs(x - root.selectionPressX) > 3" in chat_qml)
check("QML double/triple click selects words and logical lines",
      "function wordRange(text, pos)" in chat_qml
      and "function lineRange(text, pos)" in chat_qml
      and "function registerClick(" in chat_qml
      and "function _queueMultiSelection(" in chat_qml
      and "function _applyMultiSelection()" in chat_qml
      and "if (multiClick >= 2)" in chat_qml
      and "root.lineRange(text, pos)" in chat_qml)
check("QML multi-click applies only to ordinary text, not action targets",
      "function _segmentHasAction(" in chat_qml
      and "if (segment === \"sender\" && root.mentionSenders" in chat_qml
      and "if (segment === \"quote\" && item.replyTarget)" in chat_qml
      and "editor.linkAt(p.x, p.y)" in chat_qml
      and "root._segmentHasAction(index, segment, area," in chat_qml)
check("QML selection only touches selected delegates",
      "_visibleSelectionRange" in chat_qml
      and "var first = Math.max(range[0], bounds.firstIndex)" in chat_qml
      and "for (var i = first; i <= last; i++)" in chat_qml
      and "function clearSelection() {\n        root.selectionActive = false"
      in chat_qml)
check("QML selection editors are lazy per segment",
      chat_qml.count("root._selectionSegmentActive(") >= 4
      and ('_selectionSegmentActive(\n                                        index, "sender")' in chat_qml
           or '_selectionSegmentActive(\n                                            index, "sender")' in chat_qml)
      and '"time")' in chat_qml and '"quote")' in chat_qml
      and '"body")' in chat_qml
      and "_selectionRowActive" not in chat_qml
      and "enabled: root.selectionActive\n" in chat_qml
      and "enabled: root.selectionActive\n            && root.selectionText()"
      not in chat_qml)
check("QML single click never activates selection editors",
      "function startSegmentPress(index, segment, mouse, area)" in chat_qml
      and "root._recordSegmentPress(index, segment, point.x, point.y, action," in chat_qml
      and "prepareSelection(index, segment, mouse.x, mouse.y)" not in chat_qml)
check("QML multi-click keeps a pending editor load alive",
      "root.selectionPendingIndex = index" in chat_qml
      and "root._multiSelectPending = true" in chat_qml
      and "if (root._dragReleasePending)" in chat_qml)
def _action_geometry(extra, message_id):
    action_view = QmlChatView(ChatThemeFactory())
    action_view.resize(520, 260)
    action_view.show()
    action_view.add_message(
        sender="Alice", body="action geometry", timestamp="12:00",
        direction="outgoing" if extra.get("outgoing") else "incoming",
        message_id=message_id, raw_timestamp="2026-11-22T12:00:00Z",
        **extra)
    for _ in range(4):
        app.processEvents()
        QtTest.QTest.qWait(25)
    action_root = action_view.rootObject()
    action_loader = _find_object_name(action_root, "messageActionsLoader")
    if action_loader is not None:
        action_loader.setProperty("active", True)
    for _ in range(3):
        app.processEvents()
        QtTest.QTest.qWait(20)
    bg = _find_object_name(action_root, "messageActionBackground")
    row_item = _find_object_name(action_root, "messageActionsRow")
    root_item = _find_object_name(action_root, "messageActionsRoot")
    result = None
    if bg is not None and row_item is not None and root_item is not None:
        result = {
            "bg_w": float(bg.property("width")),
            "bg_x": float(bg.property("x")),
            "row_w": float(row_item.property("implicitWidth")),
            "row_x": float(row_item.property("x")),
            "root_w": float(root_item.property("width")),
            "action_w": float(action_root.property("actionWidth")),
        }
    action_view.shutdown()
    action_view.deleteLater()
    app.processEvents()
    return result


for _label, _extra, _count in (
        ("incoming", {}, 3),
        ("outgoing", {"outgoing": True}, 5),
        ("moderatable", {"moderatable": True}, 4)):
    geom = _action_geometry(_extra, "action-" + _label)
    expected_row = _count * 17.0 + (_count - 1)
    check("QML action background hugs the %s buttons" % _label,
          geom is not None
          and abs(geom["row_w"] - expected_row) <= 1.0
          and abs(geom["bg_w"] - (geom["row_w"] + 4.0)) <= 1.0
          and abs(geom["row_x"] - geom["bg_x"] - 2.0) <= 1.0
          and abs((geom["bg_x"] + geom["bg_w"])
                  - (geom["row_x"] + geom["row_w"]) - 2.0) <= 1.0
          and geom["bg_w"] < geom["root_w"]
          and geom["root_w"] >= 95.0)
check("QML action background for a normal incoming message is not slot-wide",
      (_action_geometry({}, "action-width-only") or {}).get("bg_w", 999) < 70.0)
check("QML row hover covers the whole message",
      "HoverHandler" in chat_qml and "rowHover.hovered" in chat_qml)
check("QML message actions include the WebEngine menu button",
      "id: menuAction" in chat_qml and "text: \"...\"" in chat_qml)
check("QML actions reserve a stable layout slot",
      _action_slot_width >= 95
      and "id: messageActionsSlot" in chat_qml
      and "active: rowHover.hovered" in chat_qml
      and "sourceComponent: actionsComponent" in chat_qml)
check("QML reserves the full date+time width for the timestamp box",
      'text: "8888-88-88 88:88:88"' in chat_qml
      and "root.timeReserveWidth" in chat_qml
      and "width: root.timeReserveWidth" in chat_qml
      and "width: Math.max(1, timeTextArea.width)" not in chat_qml
      and 'objectName: "messageActionsSlot"' in chat_qml)

slot_view = QmlChatView(ChatThemeFactory())
slot_view.resize(520, 260)
slot_view.show()
slot_view.add_message(
    sender="Alice", body="today message", timestamp="12:00:00",
    direction="incoming", message_id="slot-today",
    raw_timestamp="2026-12-23T12:00:00Z")
slot_view.add_message(
    sender="Alice", body="older message",
    timestamp="2026-12-22 12:00:00", direction="incoming",
    message_id="slot-old", raw_timestamp="2026-12-22T12:00:00Z")
for _ in range(5):
    app.processEvents()
    QtTest.QTest.qWait(25)
slot_root = slot_view.rootObject()
slot_list = _find_class(slot_root, "QQuickListView")
slot_samples = []
if slot_list is not None:
    for _idx in (0, 1):
        _item = slot_list.itemAtIndex(_idx)
        if _item is None:
            break
        _slot = _find_object_name(_item, "messageActionsSlot")
        _box = _find_object_name(_item, "messageTimeBox")
        _time = _find_object_name(_item, "messageTime")
        if _slot is None or _box is None or _time is None:
            break
        _box_w = float(_box.property("width"))
        _time_w = float(_time.property("width"))
        slot_samples.append({
            "slot_x": _item_map(_slot, _item)[0],
            "box_w": _box_w,
            "box_right": _item_map(_box, _item, _box_w, 0)[0],
            "time_right": _item_map(_time, _item, _time_w, 0)[0],
            "time_w": _time_w,
        })
check("messages with and without dates align their action slots",
      len(slot_samples) == 2
      and slot_samples[0]["time_w"] < slot_samples[1]["time_w"]
      and abs(slot_samples[0]["slot_x"]
              - slot_samples[1]["slot_x"]) <= 1.0
      and abs(slot_samples[0]["box_w"]
              - slot_samples[1]["box_w"]) <= 1.0
      and abs(slot_samples[0]["box_right"]
              - slot_samples[1]["box_right"]) <= 1.0
      and abs(slot_samples[0]["time_right"]
              - slot_samples[1]["time_right"]) <= 1.0)
slot_view.shutdown()
slot_view.deleteLater()
app.processEvents()
check("QML rows draw a separator line",
      "root.separatorColor" in chat_qml
      and "root.unreadColor" in chat_qml
      and "height: unreadDivider.marked ? 2 : 1" in chat_qml
      and "font.bold: true" in chat_qml)
check("QML scrollbar is shown only when the content overflows",
      "id: scrollTrack" in chat_qml
      and "visible: root.scrollBarSize < 0.999" in chat_qml)
media_view.add_message(
    sender="Bob", body="https://example.com/video.mp4", timestamp="12:03",
    direction="incoming", message_id="vid1",
    raw_timestamp="2026-11-22T12:03:00Z")
video_row = media_view._model.row(1)
check("a video row is rendered as a lazy card",
      video_row["media"].get("kind") == "video")
inline_src = open(os.path.join(_ROOT, "resources/qml/chat/InlineMedia.qml"),
                  encoding="utf-8").read()
player_src = open(os.path.join(
    _ROOT, "resources/qml/chat/InlineMediaPlayer.qml"), encoding="utf-8").read()
check("the lazy QML card does not import Qt Multimedia",
      "import QtMultimedia" not in inline_src
      and "MediaPlayer {" not in inline_src
      and "InlineMediaPlayer.qml" in inline_src)
engine_src = open(os.path.join(
    _ROOT, "resources/qml/chat/InlineAudioEngine.qml"), encoding="utf-8").read()
check("Qt Multimedia is isolated in the on-demand player",
      "QtMultimedia" in player_src and "MediaPlayer" in player_src
      and "QtMultimedia" in engine_src and "AudioOutput" in engine_src)
check("persistent audio engine is owned by the shared scene",
      "inlineAudioLoader" in chat_qml
      and 'source: "InlineAudioEngine.qml"' in chat_qml
      and 'objectName: "inlineAudioLoader"' in chat_qml)
check("audio delegates bind to the persistent engine without stopping it",
      "audioController" in inline_src
      and "externalAudio" in player_src
      and "if (!root.externalAudio)" in player_src
      and "localPlayer.stop()" in player_src)
check("the QML media card exposes a pause operation",
      "function pause()" in inline_src
      and "function pauseMedia()" in chat_qml)
check("QML media cards are gated on the preview flag",
      "model.media.preview" in chat_qml)
check("QML sizes image previews from their aspect ratio",
      "height: mediaImage.visible" not in chat_qml
      and "root.mediaPreviewHeight" not in chat_qml
      and "function _mediaBox(media)" in chat_qml
      and "function _mediaBoxFor(media, reserveWidth)" in chat_qml
      and "property var previewBox: root._mediaBoxFor(" in chat_qml
      and "width: previewBox[0]" in chat_qml
      and "height: previewBox[1]" in chat_qml)
check("QML coalesces bottom pins into one deferred layout",
      "id: pinTimer" in chat_qml
      and "function _schedulePin(trigger)" in chat_qml
      and "onTriggered: root._flushPendingPin()" in chat_qml
      and "Qt.callLater(function() {\n                        if (root)\n"
          "                            root._pinBottom(\"content-height\")"
      not in chat_qml)
check("the QML media player has seek and volume controls",
      "Slider {" in player_src and "setPosition" in player_src
      and "root.output ? root.output.volume" in player_src
      and "root.playback ? root.playback.position" in player_src)
check("the QML media card carries the file name",
      "mediaName" in inline_src and "mediaName" in player_src)
check("QML failed image previews draw a placeholder card",
      'objectName: "mediaFallback"' in chat_qml
      and "root.mediaPlaceholder" in chat_qml
      and 'model.media.name || "image"' in chat_qml)
check("the QML video card prepares a local file before playing",
      "chatBridge.prepareMedia" in inline_src
      and "playbackFile" in inline_src
      and "root.playbackFile" in inline_src)
check("the QML video card shows a loading indicator while preparing",
      "BusyIndicator" in inline_src and "preparing" in inline_src
      and "onPlaybackErrorChanged" in inline_src)
check("the QML inline loader binds the local playback file",
      'property: "playbackFile"' in chat_qml
      and 'property: "playbackError"' in chat_qml)

_webm_path = os.path.join(_SCRATCH, "clip.webm")
with open(_webm_path, "wb") as _fh:
    _fh.write(b"webm-placeholder")
_webm_url = "https://example.com/clip.webm"
_webm_theme = ChatThemeFactory()
_webm_service = MediaPreviewService(cache)
_webm_theme.set_media_preview(_webm_service, "all", 200)
_webm_view = QmlChatView(_webm_theme)
_webm_view.resize(360, 240)
_webm_view.show()
_webm_view.replace_messages([{
    "sender": "Bob", "body": _webm_url, "timestamp": "12:05",
    "direction": "incoming", "message_id": "webm1",
    "raw_timestamp": "2026-11-22T12:05:00Z",
    "media": {"url": _webm_url, "name": "clip.webm", "kind": "video",
              "media_type": "video/webm"},
}])
_webm_service.ensure_original_async = (
    lambda url, on_ready, on_error=None: on_ready(_webm_path))
_webm_view._prepare_inline_media(_webm_url)
_webm_media = _webm_view._model.row(0)["media"]
check("QML inline video resolves its local cached original",
      _webm_media.get("playbackFile")
      == QtCore.QUrl.fromLocalFile(_webm_path).toString()
      and not _webm_media.get("playbackPending")
      and not _webm_media.get("playbackError"))
_cached_webm_url = "https://example.com/clip-cached.webm"
cache.store(_cached_webm_url, original_bytes=b"cached-webm", kind="video")
_webm_view.replace_messages([{
    "sender": "Bob", "body": _cached_webm_url, "timestamp": "12:06",
    "direction": "incoming", "message_id": "webm2",
    "raw_timestamp": "2026-11-22T12:06:00Z",
    "media": {"url": _cached_webm_url, "name": "clip-cached.webm",
              "kind": "video", "media_type": "video/webm"},
}])
_cached_media = _webm_view._model.row(0)["media"]
check("QML re-render reuses a cached video original",
      _cached_media.get("playbackFile")
      == QtCore.QUrl.fromLocalFile(
          cache.original_path(_cached_webm_url)).toString())
_failed_webm_url = "https://example.com/clip-failed.webm"
_webm_view.replace_messages([{
    "sender": "Bob", "body": _failed_webm_url, "timestamp": "12:07",
    "direction": "incoming", "message_id": "webm3",
    "raw_timestamp": "2026-11-22T12:07:00Z",
    "media": {"url": _failed_webm_url, "name": "clip-failed.webm",
              "kind": "video", "media_type": "video/webm"},
}])
_webm_service.ensure_original_async = (
    lambda url, on_ready, on_error=None: on_error(RuntimeError("404")))
_webm_view._prepare_inline_media(_failed_webm_url)
_failed_media = _webm_view._model.row(0)["media"]
check("a failed QML video preparation reports the error on the card",
      _failed_media.get("playbackError") == "404"
      and not _failed_media.get("playbackPending")
      and not _failed_media.get("playbackFile"))
_media_bridge = ChatQmlBridge()
_media_prepare = []
_media_bridge.mediaPrepareRequested.connect(_media_prepare.append)
_media_bridge.prepareMedia("https://example.com/deferred.webm")
check("QML media preparation is delivered after the click event",
      _media_prepare == [])
app.processEvents()
check("the deferred QML media preparation reaches the view",
      _media_prepare == ["https://example.com/deferred.webm"])
_webm_view.deleteLater()
media_view.deleteLater()
app.processEvents()

sel_view = QmlChatView(ChatThemeFactory())
sel_view.resize(360, 240)
sel_view.show()
for index, body in enumerate(("one two", "three four", "five six")):
    sel_view.add_message(
        sender="Bob", body=body, timestamp="12:04",
        direction="incoming", message_id="sel-%d" % index,
        raw_timestamp="2026-11-22T12:04:%02dZ" % index)
app.processEvents()
root3 = sel_view.rootObject()
sel_view._call("selectRange", 0, 0, 2, 4)
selected = QtCore.QMetaObject.invokeMethod(
    root3, "selectionText", QtCore.Q_RETURN_ARG(QtCore.QVariant))
check("selection spans multiple message rows",
      selected == "one two\n\nBob 12:04\nthree four\n\nBob 12:04\nfive")
check("the model exposes plain text for offscreen selection",
      sel_view._model.displayTextAt(1) == "three four")
sel_view._call("clearSelection")
check("selection can be cleared",
      root3.property("selectionActive") is False)
primary_events = []
sel_view._bridge.primarySelectionRequested.connect(primary_events.append)
sel_view._bridge.primarySelection("selected text")
check("the QML primary selection reaches Python",
      primary_events == ["selected text"])
check("mouse selection publishes the Linux PRIMARY selection",
      "chatBridge.primarySelection(root.selectionText())" in chat_qml)

# Sender, timestamp, quote and body are one selectable block.
seg_view = QmlChatView(ChatThemeFactory())
seg_view.resize(360, 240)
seg_view.show()
seg_view.add_message(
    sender="Bob", body="reply body", timestamp="12:04",
    direction="incoming", message_id="seg-0",
    raw_timestamp="2026-11-22T12:04:00Z",
    reply_quote=("Alice", "quoted", "orig-1"))
app.processEvents()
seg_root = seg_view.rootObject()
seg_view._call("selectSegmentRange", 0, "sender", 0, 0, "body", 10)
seg_selected = QtCore.QMetaObject.invokeMethod(
    seg_root, "selectionText", QtCore.Q_RETURN_ARG(QtCore.QVariant))
check("selection includes sender, time, quote and body",
      seg_selected == "Bob 12:04\n↰ Alice: quoted\nreply body")
check("the model exposes a quote segment for offscreen rows",
      seg_view._model.segmentTextAt(0, "quote") == "↰ Alice: quoted")
seg_view.add_message(
    sender="Alice",
    body="> > Rain, очередной рестарт ТГ-транспорта?\n"
         "> А, там не транспорт, а машина целиком.",
    timestamp="12:05", direction="incoming", message_id="seg-quote",
    raw_timestamp="2026-11-22T12:05:00Z")
app.processEvents()
quote_row = seg_view._model.row(1)
quote_html = quote_row.get("bodyHtml") or ""
check("QML nested blockquotes use one outer table bar",
      quote_html.count("<table") == 1
      and "<blockquote" not in quote_html
      and "Rain, очередной" in quote_html
      and "А, там не транспорт" in quote_html
      and "▍" in quote_html)
seg_view.add_message(
    sender="Alice", body="> first quoted line\n> second quoted line",
    timestamp="12:06", direction="incoming", message_id="seg-quote-flat",
    raw_timestamp="2026-11-22T12:06:00Z")
app.processEvents()
flat_quote = seg_view._model.row(2).get("bodyHtml") or ""
check("QML multiline blockquotes bar and tint every line",
      flat_quote.count("<tr>") == 2
      and flat_quote.count('bgcolor="') == 4
      and flat_quote.count("padding-left:8px") == 2
      and "first quoted line" in flat_quote
      and "second quoted line" in flat_quote)
seg_view.copy_selection()
check("the QML copy action writes the selection to the clipboard",
      QtWidgets.QApplication.clipboard().text()
      == "Bob 12:04\n↰ Alice: quoted\nreply body")
seg_view.setFocus()
seg_view._call("selectSegmentRange", 0, "sender", 0, 0, "body", 10)
QtWidgets.QApplication.clipboard().clear()
QtTest.QTest.keyClick(
    seg_view, QtCore.Qt.Key.Key_C,
    QtCore.Qt.KeyboardModifier.ControlModifier)
app.processEvents()
check("Ctrl+C copies the QML selection",
      QtWidgets.QApplication.clipboard().text()
      == "Bob 12:04\n↰ Alice: quoted\nreply body")
seg_view.shutdown()
seg_view.deleteLater()
app.processEvents()

# Double-click selects the word; triple-click selects the full logical line.
# Both apply through the lazy selection editor and publish PRIMARY selection.
multi_view = QmlChatView(ChatThemeFactory())
multi_view.resize(420, 300)
multi_view.show()
multi_view.add_message(
    sender="Bob", body="Привет, мир!\nВторая строка тут.",
    timestamp="12:07", direction="incoming", message_id="multi-1",
    raw_timestamp="2026-11-22T12:07:00Z")
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(25)
multi_root = multi_view.rootObject()


def _js_call(root_obj, name, *args):
    out = QtCore.QMetaObject.invokeMethod(
        root_obj, name, QtCore.Q_RETURN_ARG(QtCore.QVariant),
        *[QtCore.Q_ARG(QtCore.QVariant, value) for value in args])
    return out.toVariant() if hasattr(out, "toVariant") else out


check("system double-click timing is exposed to QML",
      int(multi_root.property("multiClickInterval")) >= 100)
check("word ranges handle Unicode words and punctuation",
      _js_call(multi_root, "wordRange", "Привет, мир!", 2) == [0, 6]
      and _js_call(multi_root, "wordRange", "Привет, мир!", 10) == [8, 11]
      and _js_call(multi_root, "wordRange", "слово", 5) == [0, 5]
      and _js_call(multi_root, "wordRange", "Привет, мир!", 6) == [6, 7])
check("line ranges use plain and RichText line separators",
      _js_call(multi_root, "lineRange", "one\ntwo", 0) == [0, 3]
      and _js_call(multi_root, "lineRange", "one\ntwo", 4) == [4, 7]
      and _js_call(multi_root, "lineRange", "one\u2028two", 4) == [4, 7])
check("multi-click counter detects double and triple clicks",
      _js_call(multi_root, "registerClick", 0, "body", 10, 10, False,
               1000) == 1
      and _js_call(multi_root, "registerClick", 0, "body", 10, 10, False,
                   1100) == 2
      and _js_call(multi_root, "registerClick", 0, "body", 10, 10, False,
                   1200) == 3
      and _js_call(multi_root, "registerClick", 0, "body", 10, 10, False,
                   2600) == 1)
check("a click on an action target resets multi-click state",
      _js_call(multi_root, "registerClick", 0, "body", 10, 10, True,
               2700) == 0
      and _js_call(multi_root, "registerClick", 0, "body", 10, 10, False,
                   2800) == 1)
multi_primary = []
multi_view._bridge.primarySelectionRequested.connect(multi_primary.append)
multi_view._call("prepareSelection", 0, "body", 0, 0)
multi_view._call("_queueMultiSelection", 0, "body", 0, 0, 2)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("double click selects the word after the lazy editor loads",
      _js_call(multi_root, "selectionText") == "Привет"
      and multi_primary == ["Привет"])
multi_view._call("prepareSelection", 0, "body", 0, 0)
multi_view._call("_queueMultiSelection", 0, "body", 0, 0, 3)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("triple click selects the full logical first line",
      _js_call(multi_root, "selectionText") == "Привет, мир!"
      and multi_primary[-1] == "Привет, мир!")
second_point = _js_call(
    multi_root, "segmentContentPoint", 0, "body", 0, 22)
multi_view._call("prepareSelection", 0, "body",
                 second_point[0], second_point[1])
multi_view._call("_queueMultiSelection", 0, "body",
                 second_point[0], second_point[1], 3)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("triple click selects the full logical second line",
      _js_call(multi_root, "selectionText") == "Вторая строка тут."
      and multi_primary[-1] == "Вторая строка тут.")

# Rapid 1 -> 2 -> 3 press/release with no pauses: the word must be applied
# on the second release and the line on the third, without clearing pending
# state or rebuilding editors for the whole viewport.
rapid_view = QmlChatView(ChatThemeFactory())
rapid_view.resize(420, 300)
rapid_view.show()
rapid_view.add_message(
    sender="Bob", body="Привет, мир!\nВторая строка тут.",
    timestamp="12:08", direction="incoming", message_id="rapid-1",
    raw_timestamp="2026-11-22T12:08:00Z",
    reply_quote=("Alice", "quoted", "orig-1"))
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(25)
rapid_root = rapid_view.rootObject()
rapid_primary = []
rapid_view._bridge.primarySelectionRequested.connect(rapid_primary.append)
# Warm the body editor once to obtain real content coordinates for both
# lines, then clear it so the click sequence starts from no selection.
rapid_view._call("selectSegmentRange", 0, "body", 0, 0, "body", 1)
for _ in range(2):
    app.processEvents()
    QtTest.QTest.qWait(15)
p1 = _js_call(rapid_root, "segmentContentPoint", 0, "body", 2, 2)
p2 = _js_call(rapid_root, "segmentContentPoint", 0, "body", 0, 22)
rapid_view._call("clearSelection")
rapid_view._call("_resetClickState")
rapid_view._call("_recordSegmentPress", 0, "body", p1[0], p1[1],
                 False, 1000)
rapid_view._call("endSelection", 0, "body", False,
                 p1[0], p1[1], False)
check("a rapid single click leaves no selection",
      rapid_root.property("selectionActive") is False)
rapid_view._call("_recordSegmentPress", 0, "body", p1[0], p1[1],
                 False, 1100)
check("the second click press does not activate an editor",
      rapid_root.property("selectionActive") is False)
rapid_view._call("endSelection", 0, "body", False,
                 p1[0], p1[1], False)
check("double click applies the word immediately",
      _js_call(rapid_root, "selectionText") == "Привет")
rapid_view._call("_recordSegmentPress", 0, "body", p1[0], p1[1],
                 False, 1200)
check("the third click press keeps the selected word visible",
      _js_call(rapid_root, "selectionText") == "Привет")
rapid_view._call("endSelection", 0, "body", False,
                 p1[0], p1[1], False)
check("triple click upgrades immediately to the logical line",
      _js_call(rapid_root, "selectionText") == "Привет, мир!")
check("each rapid click publishes its selection once",
      rapid_primary == ["Привет", "Привет, мир!"])

# Queue word then line before the lazy editor has a chance to load: the
# second request must survive and end as the line selection.
rapid_view._call("clearSelection")
rapid_view._call("_resetClickState")
rapid_view._call("_queueMultiSelection", 0, "body",
                 p2[0], p2[1], 2)
rapid_view._call("_queueMultiSelection", 0, "body",
                 p2[0], p2[1], 3)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("a pending word selection does not cancel a rapid triple click",
      _js_call(rapid_root, "selectionText") == "Вторая строка тут."
      and rapid_primary[-1] == "Вторая строка тут.")

# Dragging still selects from the press position to the moving pointer.
p1_end = _js_call(
    rapid_root, "segmentContentPoint", 0, "body", 150, 22)
rapid_view._call("clearSelection")
rapid_view._call("_resetClickState")
rapid_view._call("_recordSegmentPress", 0, "body", p1[0], p1[1],
                 False, 2000)
rapid_view._call("_dragToContent", p1_end[0], p1_end[1])
rapid_view._call("endSelection", 0, "body", False,
                 p1_end[0], p1_end[1], False)
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(15)
dragged = _js_call(rapid_root, "selectionText")
check("a drag selection spans from the press to the release point",
      rapid_root.property("selectionActive") is True
      and "Привет, мир!" in dragged
      and "Вторая" in dragged)

# Double-click word coordinates are mapped from the content item into each
# segment's lazy editor (sender, time, quote and body offsets differ).
rapid_view._call("clearSelection")
rapid_view._call("_resetClickState")
for segment, expected, x, y in (
        ("sender", "Bob", 2, 2),
        ("time", "12", 2, 2),
        ("quote", "Alice", 20, 2),
        ("body", "Привет", 2, 2)):
    if segment == "body":
        seg_point = p1
    else:
        rapid_view._call("prepareSelection", 0, segment, 0, 0)
        for _ in range(2):
            app.processEvents()
            QtTest.QTest.qWait(15)
        seg_point = _js_call(
            rapid_root, "segmentContentPoint", 0, segment, x, y)
        rapid_view._call("clearSelection")
        rapid_view._call("_resetClickState")
    rapid_view._call("_recordSegmentPress", 0, segment,
                     seg_point[0], seg_point[1], False, 3000)
    rapid_view._call("endSelection", 0, segment, False,
                     seg_point[0], seg_point[1], False)
    rapid_view._call("_recordSegmentPress", 0, segment,
                     seg_point[0], seg_point[1], False, 3100)
    rapid_view._call("endSelection", 0, segment, False,
                     seg_point[0], seg_point[1], False)
    check("double click maps the %s segment coordinates" % segment,
          _js_call(rapid_root, "selectionText") == expected)
    rapid_view._call("clearSelection")
    rapid_view._call("_resetClickState")

# Real MouseArea events: single click creates no selection, double click
# selects the word immediately and a third click upgrades it to the line
# without any wait for the next click.
rapid_view._call("selectSegmentRange", 0, "body", 0, 0, "body", 1)
for _ in range(2):
    app.processEvents()
    QtTest.QTest.qWait(15)
view_point = _js_call(rapid_root, "segmentViewPoint", 0, "body", 2, 2)
rapid_view._call("clearSelection")
rapid_view._call("_resetClickState")
for _ in range(2):
    app.processEvents()
    QtTest.QTest.qWait(10)
click_pos = QtCore.QPoint(round(view_point[0]), round(view_point[1]))
QtTest.QTest.mouseClick(
    rapid_view, QtCore.Qt.MouseButton.LeftButton,
    QtCore.Qt.KeyboardModifier.NoModifier, click_pos)
app.processEvents()
check("a real single click leaves no selection or editor active",
      rapid_root.property("selectionActive") is False
      and _js_call(rapid_root, "selectionText") == "")
QtTest.QTest.mouseClick(
    rapid_view, QtCore.Qt.MouseButton.LeftButton,
    QtCore.Qt.KeyboardModifier.NoModifier, click_pos)
app.processEvents()
check("a real double click selects the word immediately",
      _js_call(rapid_root, "selectionText") == "Привет")
QtTest.QTest.mouseClick(
    rapid_view, QtCore.Qt.MouseButton.LeftButton,
    QtCore.Qt.KeyboardModifier.NoModifier, click_pos)
app.processEvents()
check("a real triple click selects the logical line immediately",
      _js_call(rapid_root, "selectionText") == "Привет, мир!")

# A single click on a body link still opens it immediately and leaves no
# selection (action targets keep their instant single-click behaviour).
rapid_view.add_message(
    sender="Bob", body="see https://example.com now", timestamp="12:09",
    direction="incoming", message_id="rapid-link",
    raw_timestamp="2026-11-22T12:09:00Z")
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(15)
rapid_view._call("clearSelection")
rapid_view._call("_resetClickState")
rapid_view._call("selectSegmentRange", 1, "body", 0, 0, "body", 1)
for _ in range(2):
    app.processEvents()
    QtTest.QTest.qWait(12)
link_point = _js_call(rapid_root, "segmentViewPoint", 1, "body", 80, 2)
link_events = []
rapid_view.link_clicked.connect(link_events.append)
rapid_view._call("clearSelection")
rapid_view._call("_resetClickState")
for _ in range(2):
    app.processEvents()
    QtTest.QTest.qWait(10)
QtTest.QTest.mouseClick(
    rapid_view, QtCore.Qt.MouseButton.LeftButton,
    QtCore.Qt.KeyboardModifier.NoModifier,
    QtCore.QPoint(round(link_point[0]), round(link_point[1])))
app.processEvents()
check("a real single click on a link opens it without a selection",
      link_events == ["https://example.com"]
      and rapid_root.property("selectionActive") is False
      and _js_call(rapid_root, "selectionText") == "")

rapid_view.shutdown()
rapid_view.deleteLater()
app.processEvents()
multi_view.shutdown()
multi_view.deleteLater()
app.processEvents()

check("reply quotes are clickable jump blocks",
      "stanza:jump:" in chat_qml
      and "id: quoteLoader" in chat_qml
      and "sourceComponent: quoteComponent" in chat_qml
      and "replyTarget" in chat_qml)
sel_view._unseen_target = "old-target"
sel_view._unseen_anchor = "old-anchor"
sel_view.set_unseen_count(0)
check("a zero unseen count drops the target and anchor",
      sel_view._unseen_target == "" and sel_view._unseen_anchor == "")
sel_view._unseen_target = "old-target"
sel_view._unseen_anchor = "old-anchor"
sel_view._on_bottom_reached()
check("a confirmed bottom drops the target and anchor",
      sel_view._unseen_target == "" and sel_view._unseen_anchor == "")
sel_view.shutdown()
sel_view.deleteLater()
app.processEvents()

scroll_view = QmlChatView(ChatThemeFactory())
scroll_view.resize(500, 320)
scroll_view.show()
for index in range(40):
    body = ("message %d " % index
            + ("long text " * 18 if index % 6 == 0 else "short"))
    scroll_view.add_message(
        sender="Alice", body=body, timestamp="12:05",
        direction="incoming", message_id="scroll-%d" % index,
        raw_timestamp="2026-11-22T12:05:%02dZ" % index)
app.processEvents()
QtTest.QTest.qWait(200)
scroll_root = scroll_view.rootObject()


scroll_list = _find_class(scroll_root, "QQuickListView")
scroll_start = float(scroll_list.property("contentY"))
heights = []
positions = []
bar_sizes = []
for _ in range(8):
    event = QtGui.QWheelEvent(
        QtCore.QPointF(250, 150), QtCore.QPointF(250, 150),
        QtCore.QPoint(0, 0), QtCore.QPoint(0, -120),
        QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.NoModifier,
        QtCore.Qt.ScrollPhase.ScrollUpdate, False)
    QtWidgets.QApplication.sendEvent(scroll_view, event)
    app.processEvents()
    heights.append(float(scroll_list.property("contentHeight")))
    positions.append(float(scroll_list.property("contentY")))
    bar_sizes.append(float(scroll_root.property("scrollBarSize")))
check("the scrollbar thumb does not breathe while scrolling",
      max(bar_sizes) - min(bar_sizes) <= 0.01)
check("wheel scrolling keeps the content height stable",
      max(heights) - min(heights) <= max(160, heights[0] * 0.1))
check("upward wheel scrolling does not jump back",
      all(a <= b for a, b in zip(positions, positions[1:])))
check("one QML wheel notch moves about three message rows",
      abs(float(scroll_root.property("wheelScrollFactor")) - 0.75) < 0.001
      and abs((positions[0] - scroll_start) - 90.0) <= 2.0)
for _ in range(80):
    if bool(scroll_root.property("atBottom")):
        break
    event = QtGui.QWheelEvent(
        QtCore.QPointF(250, 150), QtCore.QPointF(250, 150),
        QtCore.QPoint(0, 0), QtCore.QPoint(0, -120),
        QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.NoModifier,
        QtCore.Qt.ScrollPhase.ScrollUpdate, False)
    QtWidgets.QApplication.sendEvent(scroll_view, event)
    app.processEvents()
check("wheel scrolling reaches the actual last row",
      bool(scroll_root.property("lastItemReady"))
      and bool(scroll_root.property("atBottom"))
      and scroll_root.property("scrolledUp") is False)
check("the QML scrollbar is visible for a long chat",
      0.0 < float(scroll_root.property("scrollBarSize")) < 0.999)
scroll_view.scroll_to_bottom()
QtTest.QTest.qWait(100)
app.processEvents()
last_bottom = float(scroll_root.property("lastItemBottomPx"))
content_y = float(scroll_list.property("contentY"))
view_height = float(scroll_list.property("height"))
check("the QML bottom follows the last delegate, not contentHeight",
      abs(last_bottom - (content_y + view_height)) <= 2)
check("a short chat bottom has no large blank footer",
      float(scroll_list.property("contentHeight")) - last_bottom <= 2)
bottom_hits = []
scroll_view.bottom_reached.connect(lambda: bottom_hits.append(True))
scroll_root.setProperty("_bottomUserRequested", False)
scroll_root.setProperty("_bottomHit", False)
wheel = QtGui.QWheelEvent(
    QtCore.QPointF(250, 150), QtCore.QPointF(250, 150),
    QtCore.QPoint(0, 0), QtCore.QPoint(0, -120),
    QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.NoModifier,
    QtCore.Qt.ScrollPhase.ScrollUpdate, False)
QtWidgets.QApplication.sendEvent(scroll_view, wheel)
QtTest.QTest.qWait(80)
app.processEvents()
check("a wheel at the real last delegate enables the bottom report",
      bottom_hits and scroll_root.property("_bottomUserRequested") is True)
bottom_hits.clear()
scroll_root.setProperty("_bottomHit", False)
scroll_root.setProperty("_bottomUserRequested", False)
for _ in range(10):
    wheel = QtGui.QWheelEvent(
        QtCore.QPointF(250, 150), QtCore.QPointF(250, 150),
        QtCore.QPoint(0, 0), QtCore.QPoint(0, -120),
        QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.NoModifier,
        QtCore.Qt.ScrollPhase.ScrollUpdate, False)
    QtWidgets.QApplication.sendEvent(scroll_view, wheel)
    app.processEvents()
QtTest.QTest.qWait(30)
app.processEvents()
check("holding the wheel at the bottom emits one bottom report",
      len(bottom_hits) == 1)
bottom_hits.clear()
scroll_view._on_bottom_reached()
scroll_view._on_bottom_reached()
QtTest.QTest.qWait(30)
app.processEvents()
check("repeated QML bottom events are coalesced", len(bottom_hits) == 1)
bottom_hits.clear()
scroll_view._call("setAnchorRestorePending", True)
scroll_view._finish_anchor_visible()
QtTest.QTest.qWait(80)
app.processEvents()
check("releasing an anchor restore does not report bottom by itself",
      not bottom_hits)
scroll_view.scroll_to_bottom()
QtTest.QTest.qWait(100)
app.processEvents()
check("an explicit bottom action reports after the anchor is released",
      bottom_hits)

anchor_view = QmlChatView(ChatThemeFactory())
anchor_view.resize(500, 320)
anchor_view.show()
for index in range(60):
    anchor_view.add_message(
        sender="Alice", body="anchor %d " % index + "long text " * 8,
        timestamp="12:06", direction="incoming",
        message_id="anchor-%d" % index,
        raw_timestamp="2026-11-22T12:06:%02dZ" % index)
app.processEvents()
anchor_view.scroll_to_bottom()
QtTest.QTest.qWait(100)
app.processEvents()
anchor_root = anchor_view.rootObject()
anchor_bottom_hits = []
anchor_view.bottom_reached.connect(lambda: anchor_bottom_hits.append(True))
anchor_view._call("setAnchorRestorePending", True)
anchor_view.add_message(
    sender="Alice", body="new message after anchor",
    timestamp="12:07", direction="incoming", message_id="anchor-new",
    raw_timestamp="2026-11-22T12:07:00Z")
QtTest.QTest.qWait(100)
app.processEvents()
anchor_list = _find_class(anchor_root, "QQuickListView")
check("layout changes do not pin an anchor restore to the bottom",
      float(anchor_list.property("contentY"))
      + float(anchor_list.property("height"))
      < float(anchor_root.property("lastItemBottomPx")) - 2
      and not anchor_bottom_hits)
anchor_view._finish_anchor_visible()
QtTest.QTest.qWait(80)
app.processEvents()
check("releasing a non-bottom anchor restore does not report bottom",
      not anchor_bottom_hits)
anchor_view.scroll_to_bottom()
QtTest.QTest.qWait(100)
app.processEvents()
check("an explicit bottom scroll reports after the anchor is released",
      anchor_bottom_hits and anchor_root.property("atBottom") is True)
anchor_view.shutdown()
anchor_view.deleteLater()
app.processEvents()

# A jump/anchor scroll requested immediately after a full model replace must
# wait for the QML layout settle instead of being lost by _modelReplacing.
_replace_view = QmlChatView(ChatThemeFactory())
_replace_view.resize(500, 320)
_replace_view.show()
_replace_rows = [{
    "sender": "Alice", "body": "replace %d " % index + "text " * 8,
    "timestamp": "12:08", "direction": "incoming",
    "message_id": "replace-%d" % index,
    "raw_timestamp": "2026-11-22T12:08:%02dZ" % index,
} for index in range(30)]
_replace_anchors = []
_replace_view.anchor_visible.connect(
    lambda ref: _replace_anchors.append(ref))
_replace_view.replace_messages(_replace_rows)
_replace_view.scroll_to_message("replace-24", anchor_restore=True)
for _ in range(15):
    app.processEvents()
    QtTest.QTest.qWait(25)
check("a jump requested during a model replace applies after settle",
      bool(_replace_anchors)
      and "replace-24" in _replace_view.visible_refs()
      and _replace_view.rootObject().property("atBottom") is False)
_replace_view.shutdown()
_replace_view.deleteLater()
app.processEvents()

body_texts = []
editor_bodies = []


def _collect_body_text(item):
    class_name = item.metaObject().className()
    if class_name == "QQuickPre64TextEdit":
        editor_bodies.append(item.objectName())
    if (class_name == "QQuickPre64TextEdit"
            or (class_name == "QQuickText"
                and item.objectName() == "bodyText")):
        body_texts.append(str(item.property("text") or ""))
    for child in item.childItems():
        _collect_body_text(child)


_collect_body_text(scroll_root)
check("normal message rows do not create TextEdit bodies",
      not editor_bodies)
check("visible message bodies have text during scrolling",
      body_texts and all(body_texts))
check("the QML view exposes its ListView counters",
      int(scroll_root.property("listCount")) > 0
      and int(scroll_root.property("cacheBufferPx")) in (
          1000000, 1200, 1344, 2000)
      and scroll_root.property("reuseItemsEnabled") is False)
from stanza_im.core import memstats  # noqa: E402
snap = memstats.ui_snapshot()
check("the UI snapshot sees QML rows and text bodies",
      snap["qml_views"] >= 1 and snap["qml_rows"] > 0
      and snap["qml_texts"] > 0 and snap["qml_items"] > 0)
scroll_view.shutdown()
scroll_view.deleteLater()
app.processEvents()

view2.shutdown()
view2.deleteLater()
app.processEvents()

deep_view = QmlChatView(ChatThemeFactory())
deep_view.resize(500, 320)
deep_view.show()
for index in range(300):
    body = "deep %d " % index
    body += "long line " * (45 if index % 17 == 0 else 3)
    deep_view.add_message(
        sender="Alice", body=body, timestamp="12:08",
        direction="incoming", message_id="deep-%d" % index,
        raw_timestamp="2026-11-22T12:08:%02dZ" % (index % 60))
deep_view.add_message(
    sender="Alice", body="deep last " + "long line " * 80,
    timestamp="12:09", direction="incoming", message_id="deep-last",
    raw_timestamp="2026-11-22T12:09:00Z")
app.processEvents()
deep_root = deep_view.rootObject()
deep_bottom_states = []
deep_view.bottom_reached.connect(
    lambda: deep_bottom_states.append(
        (bool(deep_root.property("lastItemReady")),
         float(deep_root.property("lastItemBottomPx")))))
deep_view.scroll_to_bottom()
for _ in range(25):
    app.processEvents()
    QtTest.QTest.qWait(20)
deep_list = _find_class(deep_root, "QQuickListView")
check("a deep bottom scroll reaches the actual last row",
      bool(deep_root.property("lastItemReady"))
      and bool(deep_root.property("atBottom"))
      and "deep-last" in deep_view.visible_refs())
check("the deep bottom report waits for the real last delegate",
      bool(deep_bottom_states)
      and all(ready and bottom > 0
              for ready, bottom in deep_bottom_states))
check("the deep bottom uses the last delegate, not contentHeight",
      abs(float(deep_root.property("lastItemBottomPx"))
          - (float(deep_list.property("contentY"))
             + float(deep_list.property("height")))) <= 2)
deep_refs = []
deep_positions = []
deep_pads = []
for _ in range(8):
    app.processEvents()
    QtTest.QTest.qWait(50)
    deep_refs.append(tuple(deep_view.visible_refs()[-2:]))
    deep_positions.append(round(float(deep_list.property("contentY")), 1))
    deep_pads.append(round(float(deep_root.property("lastItemBottomPx")), 1))
deep_settle_token = int(deep_root.property("_bottomSettleToken"))
check("the deep bottom stays stable across polls",
      len(set(deep_refs)) == 1
      and max(deep_positions) - min(deep_positions) <= 2
      and max(deep_pads) - min(deep_pads) <= 2
      and len(deep_bottom_states) <= 1)
check("a deep materialized history keeps its rows available",
      int(deep_list.property("cacheBuffer")) == 1000000
      and deep_list.itemAtIndex(0) is not None)
check("a settled bottom does not start another settle on its own",
      int(deep_root.property("_bottomSettleToken")) == deep_settle_token)
deep_view.clear()
app.processEvents()
check("clearing the QML view resets the footer pad",
      float(deep_root.property("_bottomPad")) == 0
      and float(deep_root.property("lastItemBottomPx")) == 0
      and deep_root.property("lastItemReady") is False)
deep_view.shutdown()
deep_view.deleteLater()
app.processEvents()

slack_view = QmlChatView(ChatThemeFactory())
slack_view.set_window_rows(10)
for index in range(12):
    slack_view.add_message(
        sender="Alice", body="slack %d" % index, timestamp="12:12",
        direction="incoming", ref="slack-%03d" % index,
        raw_timestamp="2026-12-10T12:12:%02dZ" % (index % 60))
check("a live tail can use window slack before trimming",
      slack_view._model.rowCount() == 12
      and slack_view._model.row(0)["ref"] == "slack-000")
for index in range(12, 16):
    slack_view.add_message(
        sender="Alice", body="slack %d" % index, timestamp="12:12",
        direction="incoming", ref="slack-%03d" % index,
        raw_timestamp="2026-12-10T12:12:%02dZ" % (index % 60))
check("a full live tail trims a batch back to the window",
      slack_view._model.rowCount() == 10
      and slack_view._model.row(0)["ref"] == "slack-006"
      and slack_view._model.row(9)["ref"] == "slack-015")
slack_view.shutdown()
slack_view.deleteLater()
app.processEvents()

window_view = QmlChatView(ChatThemeFactory())
window_view.set_window_rows(250)
window_view.resize(500, 320)
window_view.show()
window_rows = [{
    "sender": "Alice", "body": "window %d " % index + "text " * 5,
    "timestamp": "12:12", "direction": "incoming",
    "ref": "window-%03d" % index,
    "raw_timestamp": "2026-12-10T12:12:%02dZ" % (index % 60),
} for index in range(300)]
window_view.replace_messages(window_rows)
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
window_root = window_view.rootObject()
window_near = []
window_bottom = []
window_view.near_top.connect(lambda: window_near.append(True))
window_view.bottom_reached.connect(lambda: window_bottom.append(True))
check("the sliding window materializes only its tail",
      window_view._model.rowCount() == 250
      and window_view._model.row(0)["ref"] == "window-050")
window_view._on_near_top_bridge()
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("near-top first slides within the loaded source",
      window_view._model.rowCount() == 250
      and window_view._model.row(0)["ref"] == "window-000"
      and not window_near)
window_view._on_near_top_bridge()
check("near-top reaches the history loader at the source start",
      window_near)
window_view._on_bottom_reached_bridge()
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("the bottom first slides within the loaded source",
      window_view._model.rowCount() == 250
      and window_view._model.row(249)["ref"] == "window-299"
      and not window_bottom)
window_view.scroll_to_bottom()
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
window_view._on_bottom_reached_bridge()
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("the bottom reaches the real tail", window_bottom)
window_view.update_reactions_data(
    "window-010", [{"by": "Bob", "emojis": ["👍"]}])
window_view._on_near_top_bridge()
app.processEvents()
check("a reaction outside the window survives a slide",
      any(row.get("ref") == "window-010"
          and row.get("reactions") for row in window_view._model.rows()))
window_view.shutdown()
window_view.deleteLater()
app.processEvents()

# A windowed prepend must shift the model's old source coordinates before
# merging the new window.  The old path compared the new tail indexes against
# the old bounds and appended rows already in the model, hiding the oldest
# rows and duplicating the visible tail on every page.
prepend_window = QmlChatView(ChatThemeFactory())
prepend_window.set_window_rows(100)
prepend_window.resize(500, 320)
prepend_window.show()
prepend_tail_rows = [{
    "sender": "Alice", "body": "prepend tail %d" % index,
    "timestamp": "12:12", "direction": "incoming",
    "ref": "prepend-tail-%02d" % index,
    "raw_timestamp": "2026-12-12T12:12:%02dZ" % (index % 60),
} for index in range(30)]
prepend_window.replace_messages(prepend_tail_rows)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
prepend_older = [{
    "sender": "Bob", "body": "prepend older %d" % index,
    "timestamp": "11:00", "direction": "incoming",
    "ref": "prepend-older-%02d" % index,
    "raw_timestamp": "2026-12-12T11:00:%02dZ" % (index % 60),
} for index in range(50)]
prepend_window.prepend_messages(prepend_older, keep_position=True)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
prepend_expected = [
    row.get("ref") for row in prepend_window._source_rows[
        prepend_window._window_start:prepend_window._window_end]]
prepend_actual = [
    prepend_window._model.row(index).get("ref")
    for index in range(prepend_window._model.rowCount())]
check("a windowed prepend materializes every older row exactly once",
      prepend_window._model.rowCount() == 80
      and prepend_window._window_start == 0
      and prepend_window._window_end == 80
      and prepend_actual == prepend_expected
      and prepend_actual[:50] == [
          "prepend-older-%02d" % index for index in range(50)]
      and prepend_actual[50:] == [
          "prepend-tail-%02d" % index for index in range(30)])
prepend_again = [{
    "sender": "Bob", "body": "prepend again %d" % index,
    "timestamp": "10:00", "direction": "incoming",
    "ref": "prepend-again-%02d" % index,
    "raw_timestamp": "2026-12-12T10:00:%02dZ" % (index % 60),
} for index in range(50)]
prepend_window.prepend_messages(prepend_again, keep_position=True)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
again_expected = [
    row.get("ref") for row in prepend_window._source_rows[
        prepend_window._window_start:prepend_window._window_end]]
again_actual = [
    prepend_window._model.row(index).get("ref")
    for index in range(prepend_window._model.rowCount())]
check("repeated windowed prepends stay contiguous and unique",
      prepend_window._model.rowCount() == 100
      and prepend_window._window_start == 0
      and prepend_window._window_end == 100
      and again_actual == again_expected
      and len(set(again_actual)) == len(again_actual)
      and again_actual[:50] == [
          "prepend-again-%02d" % index for index in range(50)]
      and again_actual[50:] == [
          "prepend-older-%02d" % index for index in range(50)])
prepend_window.shutdown()
prepend_window.deleteLater()
app.processEvents()

# Repeated older pages with the sliding window must leave a coherent scroll
# range.  The old path replaced the model without resetting the extent and
# exposed a blank field above the loaded window.
paging_window = QmlChatView(ChatThemeFactory())
paging_window.set_window_rows(250)
paging_window.resize(500, 320)
paging_window.show()
paging_rows = [{
    "sender": "Alice", "body": "paging-window %d " % index + "text " * 4,
    "timestamp": "12:13", "direction": "incoming",
    "ref": "paging-window-%03d" % index,
    "raw_timestamp": "2026-12-12T12:13:%02dZ" % (index % 60),
} for index in range(445)]
paging_window.replace_messages(paging_rows)
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
older_page = [{
    "sender": "Bob", "body": "older %d" % index,
    "timestamp": "11:00", "direction": "incoming",
    "ref": "older-%03d" % index,
    "raw_timestamp": "2026-12-12T11:00:%02dZ" % (index % 60),
} for index in range(60)]
paging_window.prepend_messages(older_page, keep_position=True)
for _ in range(8):
    app.processEvents()
    QtTest.QTest.qWait(25)
paging_expected = [
    row.get("ref") for row in paging_window._source_rows[
        paging_window._window_start:paging_window._window_end]]
paging_actual = [
    paging_window._model.row(index).get("ref")
    for index in range(paging_window._model.rowCount())]
check("a windowed prepend keeps the model on the current source slice",
      paging_window._window_start == 135
      and paging_window._window_end == 385
      and paging_actual == paging_expected
      and len(set(paging_actual)) == len(paging_actual))
paging_root = paging_window.rootObject()
paging_list = _find_class(paging_root, "QQuickListView")
paging_height = float(paging_list.property("contentHeight"))
paging_y = float(paging_list.property("contentY"))
paging_view = float(paging_list.property("height"))
paging_last = float(paging_root.property("lastItemBottomPx"))
check("a windowed prepend keeps a coherent scroll range",
      paging_window._model.rowCount() == 250
      and paging_height >= paging_last - 2
      and paging_y <= max(0.0, paging_height - paging_view) + 2)
# Near the end of the source window, scrolling down must slide to newer rows
# before the real bottom is declared.
paging_window._slide_window(-1)
app.processEvents()
paging_window._call("selectSegmentRange", 0, "body", 0, 0, "body", 4)
app.processEvents()
before_end = paging_window._window_end
paging_window._on_scroll_state(999999.0, 1000.0, 100.0)
app.processEvents()
check("a near-bottom scroll slides the window toward newer rows",
      paging_window._window_end >= before_end
      and paging_window._window_end > 0)
check("a window slide clears the stale QML selection",
      paging_root.property("selectionActive") is False)
paging_window.shutdown()
paging_window.deleteLater()
app.processEvents()

# One floating-button click from deep in the sliding history must jump to the
# real tail in one go (not walk 50-row window pages over many clicks).
deep_jump_view = QmlChatView(ChatThemeFactory())
deep_jump_view.set_window_rows(100)
deep_jump_view.resize(500, 320)
deep_jump_view.show()
deep_jump_rows = [{
    "sender": "Alice", "body": "deepjump %d " % index + "text " * 5,
    "timestamp": "12:13", "direction": "incoming",
    "ref": "deepjump-%03d" % index,
    "raw_timestamp": "2026-12-10T12:13:%02dZ" % (index % 60),
} for index in range(300)]
deep_jump_view.replace_messages(deep_jump_rows)
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
for _page in range(4):
    deep_jump_view._on_near_top_bridge()
    for _ in range(4):
        app.processEvents()
        QtTest.QTest.qWait(20)
check("a deep-history QML window really starts far from the tail",
      deep_jump_view._window_start == 0
      and deep_jump_view._window_end == 100
      and deep_jump_view._model.row(0)["ref"] == "deepjump-000")
deep_jump_root = deep_jump_view.rootObject()
deep_jump_bottoms = []
deep_jump_view.bottom_reached.connect(
    lambda: deep_jump_bottoms.append(True))
deep_jump_view._bridge.jumpClickedRequest()
for _ in range(14):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("one floating jump click snaps the QML window to the tail",
      deep_jump_view._window_start == 200
      and deep_jump_view._window_end == 300
      and deep_jump_view._model.rowCount() == 100
      and deep_jump_view._model.row(99)["ref"] == "deepjump-299"
      and deep_jump_root.property("atBottom") is True)
check("the one-click deep jump reaches the bottom and newest message",
      bool(deep_jump_bottoms)
      and "deepjump-299" in deep_jump_view.visible_refs())
# A direct scroll_to_bottom from another deep window does the same.
deep_jump_bottoms.clear()
for _page in range(2):
    deep_jump_view._slide_window(-1)
    for _ in range(4):
        app.processEvents()
        QtTest.QTest.qWait(20)
check("the window is again away from the source tail",
      deep_jump_view._window_end == 200)
deep_jump_bottoms.clear()
deep_jump_view.scroll_to_bottom()
for _ in range(14):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("scroll_to_bottom snaps a deep QML window to the tail in one call",
      deep_jump_view._window_end == 300
      and deep_jump_view._model.row(99)["ref"] == "deepjump-299"
      and deep_jump_root.property("atBottom") is True
      and bool(deep_jump_bottoms))
deep_jump_view.shutdown()
deep_jump_view.deleteLater()
app.processEvents()

# A large, fully materialized history must keep its exact range after multiple
# older pages are prepended.  The virtualized variant made contentHeight and the
# real last delegate disagree by thousands of pixels; the next wheel then
# yanked the reading position back to 2026-12-06.
paging_view = QmlChatView(ChatThemeFactory())
paging_view.resize(500, 320)
paging_view.show()
for index in range(300):
    paging_view.add_message(
        sender="Alice", body="paging %d " % index + "text " * 6,
        timestamp="12:11", direction="incoming",
        message_id="paging-%03d" % index,
        raw_timestamp="2026-12-10T12:11:%02dZ" % (index % 60))
paging_view.scroll_to_bottom()
for _ in range(12):
    app.processEvents()
    QtTest.QTest.qWait(25)
for page in range(2):
    older = [{
        "sender": "Bob", "body": "older page %d %d" % (page, index),
        "timestamp": "11:00", "direction": "incoming",
        "message_id": "older-%d-%02d" % (page, index),
        "raw_timestamp": "2026-12-09T11:%02d:%02dZ"
                          % (page, index % 60),
    } for index in range(50)]
    paging_view.prepend_messages(older, keep_position=True)
    for _ in range(12):
        app.processEvents()
        QtTest.QTest.qWait(25)
paging_view.scroll_to_bottom()
for _ in range(12):
    app.processEvents()
    QtTest.QTest.qWait(25)
paging_root = paging_view.rootObject()
paging_list = _find_class(paging_root, "QQuickListView")
paging_before = float(paging_list.property("contentY"))
QtWidgets.QApplication.sendEvent(
    paging_view,
    QtGui.QWheelEvent(
        QtCore.QPointF(250, 150), QtCore.QPointF(250, 150),
        QtCore.QPoint(0, 0), QtCore.QPoint(0, 120),
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
        QtCore.Qt.ScrollPhase.ScrollUpdate, False))
for _ in range(5):
    app.processEvents()
    QtTest.QTest.qWait(20)
paging_after = float(paging_list.property("contentY"))
check("large prepends keep the QML range exact",
      int(paging_root.property("cacheBufferPx")) == 1000000
      and abs(float(paging_root.property("_scrollExtent"))
              - float(paging_root.property("lastItemBottomPx"))) <= 2
      and float(paging_root.property("_bottomPad")) <= 2)
check("a wheel can move upward after large prepends",
      paging_after < paging_before - 2)
paging_view.shutdown()
paging_view.deleteLater()
app.processEvents()

follow_view = QmlChatView(ChatThemeFactory())
follow_view.resize(500, 320)
follow_view.show()
for index in range(120):
    follow_view.add_message(
        sender="Alice", body="follow %d " % index + "text " * 8,
        timestamp="12:10", direction="incoming",
        message_id="follow-%d" % index,
        raw_timestamp="2026-11-22T12:10:%02dZ" % (index % 60))
app.processEvents()
follow_view.scroll_to_bottom()
QtTest.QTest.qWait(120)
app.processEvents()
follow_root = follow_view.rootObject()
follow_view.add_message(
    sender="Alice", body="follow last", timestamp="12:11",
    direction="incoming", message_id="follow-last",
    raw_timestamp="2026-11-22T12:11:00Z")
for _ in range(20):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("a live message keeps the focused QML chat at the bottom",
      bool(follow_root.property("atBottom"))
      and not bool(follow_root.property("scrolledUp"))
      and "follow-last" in follow_view.visible_refs())
follow_view.shutdown()
follow_view.deleteLater()
app.processEvents()

miss_view = QmlChatView(ChatThemeFactory())
miss_view.resize(320, 200)
miss_view.show()
miss_failures = []
miss_view.anchor_scroll_failed.connect(lambda: miss_failures.append(True))
miss_view.prepare_anchor_restore()
miss_view.scroll_to_message("missing-anchor", anchor_restore=True)
check("a missing anchor target releases the suspended view",
      miss_failures and not miss_view.anchor_restore_pending()
      and not miss_view._scroll_suspended)
miss_view.shutdown()
miss_view.deleteLater()
app.processEvents()

prep_view = QmlChatView(ChatThemeFactory())
prep_view.resize(500, 320)
prep_view.show()
for index in range(40):
    prep_view.add_message(
        sender="Alice", body="prep %d " % index + "text " * 6,
        timestamp="12:12", direction="incoming",
        message_id="prep-%d" % index,
        raw_timestamp="2026-11-22T12:12:%02dZ" % (index % 60))
app.processEvents()
prep_view.scroll_to_message("prep-20", highlight=False)
for _ in range(4):
    app.processEvents()
prep_root = prep_view.rootObject()
prep_first = int(prep_root.property("firstVisibleIndex"))
prep_anchor = prep_view._model.refAt(prep_first)
prep_view.prepend_messages([{
    "sender": "Bob", "body": "older %d" % index,
    "timestamp": "11:00", "direction": "incoming",
    "message_id": "older-%d" % index,
    "raw_timestamp": "2026-11-22T11:00:%02dZ" % index,
} for index in range(10)])
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
prep_new_first = int(prep_root.property("firstVisibleIndex"))
check("prepending older rows keeps the first visible message",
      prep_anchor and prep_view._model.refAt(prep_new_first) == prep_anchor)
prep_list = _find_class(prep_root, "QQuickListView")
check("prepending does not leave a negative content position",
      float(prep_list.property("contentY")) >= 0)
check("a prepend preserve reports that it settled",
      not prep_view.preserve_pending())
prep_near = []
prep_view.near_top.connect(lambda: prep_near.append(True))
prep_view._call("scrollToIndex", 0, False)
prep_view._call("_triggerNearTop", "test")
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
first_near_count = len(prep_near)
prep_view.prepend_messages([{
    "sender": "Bob", "body": "older again %d" % index,
    "timestamp": "10:00", "direction": "incoming",
    "message_id": "older-again-%d" % index,
    "raw_timestamp": "2026-11-22T10:00:%02dZ" % index,
} for index in range(10)])
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("a programmatic preserve does not trigger near-top",
      len(prep_near) == first_near_count)
prep_view._call("scrollToIndex", 20, False)
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
prep_view._call("scrollToIndex", 0, False)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
prep_view._call("_triggerNearTop", "test")
check("near-top fires again after the user returns to the top",
      first_near_count >= 1 and len(prep_near) > first_near_count)
prep_view._call("rearmNearTop")
check("an empty/terminal page can rearm the near-top gate",
      prep_root.property("_nearTopHit") is False)

prep_view.shutdown()
prep_view.deleteLater()
app.processEvents()

edge_view = QmlChatView(ChatThemeFactory())
edge_view.resize(500, 320)
edge_view.show()
for index in range(40):
    edge_view.add_message(
        sender="Alice", body="edge %d " % index + "text " * 6,
        timestamp="12:12", direction="incoming",
        message_id="edge-%d" % index,
        raw_timestamp="2026-11-22T12:12:%02dZ" % (index % 60))
app.processEvents()
edge_view.scroll_to_message("edge-1", highlight=False)
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
edge_root = edge_view.rootObject()
edge_list = _find_class(edge_root, "QQuickListView")
edge_view.prepend_messages([{
    "sender": "Bob", "body": "top edge %d" % index,
    "timestamp": "09:00", "direction": "incoming",
    "message_id": "top-edge-%d" % index,
    "raw_timestamp": "2026-11-22T09:00:%02dZ" % index,
} for index in range(10)])
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("a prepend near the top leaves a real scroll position",
      float(edge_list.property("contentY")) > 0)
edge_view.shutdown()
edge_view.deleteLater()
app.processEvents()

# A prepended page widens contentHeight before ListView materializes the new
# tail.  Scrolling to the estimated end must revalidate the last delegate
# instead of leaving blank space below the newest message.
prepend_bottom_view = QmlChatView(ChatThemeFactory())
prepend_bottom_view.resize(500, 320)
prepend_bottom_view.show()
for index in range(30):
    prepend_bottom_view.add_message(
        sender="Alice", body="pb tail %d " % index + "text " * 8,
        timestamp="12:14", direction="incoming",
        message_id="pb-tail-%d" % index,
        raw_timestamp="2026-11-22T12:14:%02dZ" % index)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
prepend_bottom_view.scroll_to_bottom()
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
prepend_bottom_view._call("scrollToIndex", 0, False)
prepend_bottom_view.prepend_messages([{
    "sender": "Bob", "body": "pb older %d " % index + "text " * 8,
    "timestamp": "11:00", "direction": "incoming",
    "message_id": "pb-older-%d" % index,
    "raw_timestamp": "2026-11-22T11:00:%02dZ" % index,
} for index in range(50)])
app.processEvents()
pb_root = prepend_bottom_view.rootObject()
pb_list = _find_class(pb_root, "QQuickListView")
pb_height = float(pb_list.property("contentHeight"))
pb_view = float(pb_list.property("height"))
pb_list.setProperty("contentY", max(0.0, pb_height - pb_view))
for _ in range(12):
    app.processEvents()
    QtTest.QTest.qWait(20)
pb_content = float(pb_list.property("contentHeight"))
pb_bottom = float(pb_root.property("lastItemBottomPx"))
check("scrolling after a prepend revalidates the real last delegate",
      pb_bottom > 0 and abs(pb_bottom - pb_content) <= 3.0
      and int(pb_root.property("lastVisibleIndex")) >= 0
      and float(pb_list.property("contentY")) + float(
          pb_list.property("height")) <= pb_bottom + 3.0)
prepend_bottom_view.shutdown()
prepend_bottom_view.deleteLater()
app.processEvents()

mid_after_bottom_view = QmlChatView(ChatThemeFactory())
mid_after_bottom_view.resize(500, 320)
mid_after_bottom_view.show()
for index in range(60):
    mid_after_bottom_view.add_message(
        sender="Alice", body="mid %d " % index + "text " * 8,
        timestamp="12:15", direction="incoming",
        message_id="mid-tail-%d" % index,
        raw_timestamp="2026-11-22T12:15:%02dZ" % index)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
mid_after_bottom_view.scroll_to_bottom()
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
mid_after_bottom_view.scroll_to_message("mid-tail-20", highlight=False)
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
mid_root = mid_after_bottom_view.rootObject()
mid_list = _find_class(mid_root, "QQuickListView")
check("a middle mention jump is not reported at the bottom",
      mid_root.property("atBottom") is False
      and int(mid_root.property("lastVisibleIndex"))
      < int(mid_list.property("count")) - 1)
mid_root.setProperty(
    "_scrollExtent",
    float(mid_list.property("contentY")) + float(mid_list.property("height")))
app.processEvents()
check("a short extent cannot make a middle viewport the bottom",
      mid_root.property("atBottom") is False)
mid_after_bottom_view.shutdown()
mid_after_bottom_view.deleteLater()
app.processEvents()

# An inflated ListView estimate must not make the scrollbar stop in the middle
# or let the wheel bounce at the real last message.
phantom_view = QmlChatView(ChatThemeFactory())
phantom_view.resize(500, 320)
phantom_view.show()
for index in range(30):
    phantom_view.add_message(
        sender="Alice", body="phantom %d " % index + "text " * 8,
        timestamp="12:16", direction="incoming",
        message_id="phantom-%d" % index,
        raw_timestamp="2026-11-22T12:16:%02dZ" % index)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
phantom_view.scroll_to_bottom()
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
phantom_root = phantom_view.rootObject()
phantom_bottom = float(phantom_root.property("lastItemBottomPx"))
phantom_root.setProperty("_scrollExtent", phantom_bottom + 1200.0)
phantom_view.scroll_to_bottom()
for _ in range(10):
    app.processEvents()
    QtTest.QTest.qWait(20)
phantom_list = _find_class(phantom_root, "QQuickListView")
check("a settled bottom trims a phantom scroll extent",
      abs(float(phantom_root.property("_scrollExtent")) - phantom_bottom)
      <= 3.0
      and abs(float(phantom_list.property("contentY"))
              + float(phantom_list.property("height")) - phantom_bottom) <= 3.0
      and float(phantom_root.property("scrollFraction")) == 1.0)
phantom_view.shutdown()
phantom_view.deleteLater()
app.processEvents()

mod_view = QmlChatView(ChatThemeFactory())
mod_view.resize(320, 200)
mod_view.add_message(
    sender="Alice", body="incoming", timestamp="12:13",
    direction="incoming", message_id="mod-in",
    raw_timestamp="2026-11-22T12:13:00Z")
mod_view.add_message(
    sender="Me", body="outgoing", timestamp="12:14",
    direction="outgoing", message_id="mod-out",
    raw_timestamp="2026-11-22T12:14:00Z", outgoing=True)
mod_view.set_moderation_enabled(True)
check("QML moderation updates existing rows in place",
      bool(mod_view._model.row(0)["moderatable"])
      and not bool(mod_view._model.row(1)["moderatable"]))
mod_view.set_moderation_enabled(False)
check("QML moderation disabling clears existing rows",
      not bool(mod_view._model.row(0)["moderatable"])
      and not bool(mod_view._model.row(1)["moderatable"]))
mod_view.shutdown()
mod_view.deleteLater()
app.processEvents()

# Typing indicator lives in the scrollable footer, not over the messages.
typing_view = QmlChatView(ChatThemeFactory())
typing_view.resize(320, 200)
typing_view.show()
for index in range(20):
    typing_view.add_message(
        sender="Alice", body="typing row %d " % index + "text " * 18,
        timestamp="12:30", direction="incoming",
        message_id="ty-%d" % index,
        raw_timestamp="2026-11-22T12:30:%02dZ" % index)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
typing_view.scroll_to_bottom()
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
typing_root = typing_view.rootObject()
typing_list = _find_class(typing_root, "QQuickListView")
typing_view.set_typing_indicator("Alice is typing…")
for _ in range(8):
    app.processEvents()
    QtTest.QTest.qWait(25)
typing_h = float(typing_root.property("typingHeight"))
typing_last = float(typing_root.property("lastItemBottomPx"))
typing_bottom = (float(typing_list.property("contentY"))
                 + float(typing_list.property("height")))
typing_item = typing_root.findChild(QtCore.QObject, "typingIndicator")
check("the typing indicator reserves scrollable footer height",
      typing_h > 0
      and abs(typing_bottom - (typing_last + typing_h)) <= 4.0
      and typing_root.property("atBottom") is True)
check("the typing indicator is a ListView footer child, not an overlay",
      typing_item is not None
      and typing_item.parentItem() is not typing_root)
typing_view.set_typing_indicator("")
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(25)
typing_bottom = (float(typing_list.property("contentY"))
                 + float(typing_list.property("height")))
check("hiding the typing indicator restores the message tail",
      float(typing_root.property("typingHeight")) == 0
      and abs(typing_bottom
              - float(typing_root.property("lastItemBottomPx"))) <= 4.0
      and typing_root.property("atBottom") is True)
typing_view.scroll_to_message("ty-2", highlight=False)
for _ in range(5):
    app.processEvents()
    QtTest.QTest.qWait(20)
before_y = float(typing_list.property("contentY"))
typing_view.set_typing_indicator("Alice is typing…")
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(25)
check("a typing footer does not move a scrolled-up view",
      abs(float(typing_list.property("contentY")) - before_y) <= 1.5
      and float(typing_root.property("typingHeight")) > 0)
typing_view.scroll_to_bottom()
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(25)
typing_bottom = (float(typing_list.property("contentY"))
                 + float(typing_list.property("height")))
check("scrolling to the end reveals the typing footer",
      abs(typing_bottom
          - (float(typing_root.property("lastItemBottomPx"))
             + float(typing_root.property("typingHeight")))) <= 4.0)
typing_view.shutdown()
typing_view.deleteLater()
app.processEvents()

model = MessageListModel()
model.append({"ref": "a", "message_id": "a", "body": "one"})
model.append({"ref": "b", "message_id": "b", "body": "two"})
model.append({"ref": "sid-only", "stanzaId": "sid-only", "body": "three"})
check("the model finds a stable ref",
      model.find_index("b") == 1)
check("the model indexes a stanza-only row",
      model.find_index("sid-only") == 2)
check("the model updates a row by ref",
      model.update_ref("a", {"body": "changed"})
      and model.row(0)["body"] == "changed")
_resets_before = model.replace_resets
model.replace_rows([{"ref": "x", "body": "x"},
                    {"ref": "y", "body": "y"},
                    {"ref": "z", "body": "z"}], force_reset=False)
check("an explicit in-place replacement reuses the rows",
      model.replace_incremental == 1
      and model.replace_resets == _resets_before
      and [model.row(i)["ref"] for i in range(3)] == ["x", "y", "z"])
model.replace_rows([{"ref": "p", "body": "p"},
                    {"ref": "q", "body": "q"}], force_reset=False)
check("shrinking an explicit in-place window trims the tail",
      model.rowCount() == 2
      and [model.row(i)["ref"] for i in range(2)] == ["p", "q"]
      and model.replace_incremental == 2
      and model.replace_resets == _resets_before)
model.replace_rows([{"ref": "u", "body": "u"},
                    {"ref": "v", "body": "v"},
                    {"ref": "w", "body": "w"}], force_reset=False)
check("growing an explicit in-place window appends rows",
      model.rowCount() == 3
      and [model.row(i)["ref"] for i in range(3)] == ["u", "v", "w"]
      and model.replace_incremental == 3
      and model.replace_resets == _resets_before)
model.replace_rows([{"ref": "default-reset", "body": "reset"}])
check("a normal full replacement resets the model by default",
      model.rowCount() == 1
      and model.row(0)["ref"] == "default-reset"
      and model.replace_resets == _resets_before + 1
      and model.replace_incremental == 3)
model.replace_rows([{"ref": "reset", "body": "reset"}], force_reset=True)
check("a forced replacement performs a full reset",
      model.rowCount() == 1 and model.row(0)["ref"] == "reset"
      and model.replace_resets == _resets_before + 2)
_ref_view = QmlChatView(ChatThemeFactory())
_ref_row = _ref_view._row(
    {"sender": "JabRSS", "body": "next", "stanza_id": "sid-only",
     "timestamp": "20:30:21"})
check("a QML row falls back to its server stanza id",
      _ref_row["ref"] == "sid-only")
_ref_view.shutdown()
_ref_view.deleteLater()
app.processEvents()

# Rapid suspend/destroy cycles: the retired QQuickWidget must not take the
# process down or touch a root after shutdown().
for cycle in range(6):
    stress_view = QmlChatView(ChatThemeFactory())
    stress_view.resize(280, 180)
    stress_view.show()
    app.processEvents()
    stress_view.add_message(
        sender="Stress", body="cycle %d" % cycle, timestamp="12:20",
        direction="incoming", message_id="stress-%d" % cycle)
    app.processEvents()
    stress_view.shutdown()
    stress_view.deleteLater()
    app.processEvents()
check("repeated QML shutdown/delete cycles survive", True)

# A minimized top-level window must stop visible polling and seen reports
# immediately, and resume them once restored.
min_view = QmlChatView(ChatThemeFactory())
min_view.resize(360, 240)
min_view.show()
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(30)
check("a shown QML view polls visible refs",
      min_view._poll_active() is True
      and min_view.reports_seen_allowed() is True
      and min_view.rootObject().property("viewActive") is True)
min_view.showMinimized()
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(30)
check("a minimized QML view stops polling and seen reports",
      min_view._poll_active() is False
      and min_view.reports_seen_allowed() is False
      and min_view.rootObject().property("viewActive") is False)
min_view.showNormal()
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(30)
check("a restored QML view resumes polling and seen reports",
      min_view._poll_active() is True
      and min_view.reports_seen_allowed() is True
      and min_view.rootObject().property("viewActive") is True)
min_view.shutdown()
min_view.deleteLater()
app.processEvents()

# Delivery and read receipts in the QML delegate: timestamp row, eye first,
# delivery check second, tooltips, outgoing-only, updated in place.
receipt_view = QmlChatView(ChatThemeFactory())
receipt_view.resize(520, 320)
receipt_view.show()
receipt_view.add_message(
    sender="Me", body="receipt message", timestamp="12:10",
    direction="outgoing", outgoing=True, message_id="m-out",
    raw_timestamp="2026-11-22T12:10:00Z", stanza_id="sid-out")
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(25)
receipt_root = receipt_view.rootObject()
receipt_list = _find_class(receipt_root, "QQuickListView")
receipt_item = receipt_list.itemAtIndex(0) if receipt_list is not None else None
check("the outgoing receipt test row is materialized", receipt_item is not None)
receipt_row = _find_object_name(receipt_root, "receiptRow")
read_item = _find_object_name(receipt_root, "readReceipt")
delivery_item = _find_object_name(receipt_root, "deliveryReceipt")
time_box = _find_object_name(receipt_root, "messageTimeBox")
time_text = _find_object_name(receipt_root, "messageTime")
time_select = _find_object_name(receipt_root, "timeSelect")
body_text = _find_object_name(receipt_root, "bodyText")
body_area = _find_object_name(receipt_root, "messageBodyArea")
check("QML outgoing message starts with hidden receipt row",
      receipt_row is not None and read_item is not None
      and delivery_item is not None
      and body_text is not None and body_area is not None
      and receipt_row.property("visible") is False
      and read_item.property("visible") is False
      and delivery_item.property("visible") is False)
receipt_before_y = _item_map(body_text, receipt_item)[1]
receipt_before_h = float(body_text.property("height"))
receipt_before_w = float(body_text.property("width"))
receipt_before_time = (
    _item_map(time_text, receipt_item)[0],
    _item_map(time_text, receipt_item)[1],
    float(time_text.property("width")),
    float(time_box.property("height")),
)
receipt_view.mark_message_delivered("sid-out")
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
delivery_widget = _find_object_name(receipt_root, "deliveryReceipt")
delivery_glyph = _find_object_name(receipt_root, "deliveryReceiptGlyph")
check("a delivery receipt updates the QML row by stanza id",
      receipt_view._model.row(0)["delivered"] is True
      and delivery_widget is delivery_item
      and delivery_item.property("visible") is True
      and read_item.property("visible") is False
      and delivery_glyph.property("text") == "\u2713"
      and "Delivered" in str(receipt_root.property("deliveredLabel")))
receipt_view.mark_message_read("sid-out", "Seen")
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
read_glyph = _find_object_name(receipt_root, "readReceiptGlyph")
check("a read receipt adds the eye before delivery in the QML row",
      receipt_view._model.row(0)["readTitle"] == "Seen"
      and time_box.property("readTitle") == "Seen"
      and receipt_row.property("visible") is True
      and read_item.property("visible") is True
      and delivery_item.property("visible") is True
      and read_glyph.property("text") == "\U0001F441"
      and float(read_item.property("x"))
          < float(delivery_item.property("x")))
_read_center = (_item_map(read_glyph, receipt_item)[1]
                + float(read_glyph.property("height")) / 2.0)
_delivery_center = (_item_map(delivery_glyph, receipt_item)[1]
                    + float(delivery_glyph.property("height")) / 2.0)
_receipt_cell_h = float(receipt_root.property("receiptGlyphHeight"))
check("the read eye and delivery check share a vertical centre",
      abs(_read_center - _delivery_center) <= 0.5
      and abs(float(read_item.property("height")) - _receipt_cell_h) <= 0.5
      and abs(float(delivery_item.property("height")) - _receipt_cell_h) <= 0.5)
check("the QML receipt tooltips are bound to the title and label",
      "text: timeBox.readTitle" in chat_qml
      and "text: root.deliveredLabel" in chat_qml)
receipt_after_y = _item_map(body_text, receipt_item)[1]
receipt_after_h = float(body_text.property("height"))
receipt_after_w = float(body_text.property("width"))
receipt_after_time = (
    _item_map(time_text, receipt_item)[0],
    _item_map(time_text, receipt_item)[1],
    float(time_text.property("width")),
    float(time_box.property("height")),
)
receipt_top = _item_map(receipt_row, receipt_item)[1]
receipt_right = _item_map(
    receipt_row, receipt_item, float(receipt_row.property("width")), 0)[0]
body_right = _item_map(
    body_text, receipt_item, float(body_text.property("width")), 0)[0]
body_area_right = _item_map(
    body_area, receipt_item, float(body_area.property("width")), 0)[0]
check("QML receipt appearance does not move or resize the message text",
      abs(receipt_after_y - receipt_before_y) <= 0.5
      and abs(receipt_after_h - receipt_before_h) <= 0.5
      and abs(receipt_after_w - receipt_before_w) <= 0.5
      and receipt_before_w < float(body_area.property("width")) - 4.0)
check("QML receipt appearance leaves the timestamp box in place",
      receipt_after_time == receipt_before_time
      and abs(float(time_box.property("height"))
              - float(time_select.property("height"))) <= 1.0)
check("QML receipts sit opposite the first text line at the right edge",
      abs(receipt_top - receipt_after_y) <= 1.5
      and abs(receipt_right - body_area_right) <= 1.0
      and body_right + 6.0 <= _item_map(
          receipt_row, receipt_item)[0] + 0.5)
check("QML receipt marks live outside the timestamp layout",
      "receiptRow.visible ? receiptRow" not in chat_qml
      and "id: bodyArea" in chat_qml
      and "receiptGutterWidth" in chat_qml)
receipt_view.mark_message_read("sid-out", "Seen by: Alice, Bob")
for _ in range(2):
    app.processEvents()
    QtTest.QTest.qWait(15)
check("updating MUC read viewers keeps the same QML eye and tooltip",
      _find_object_name(receipt_root, "readReceipt") is read_item
      and time_box.property("readTitle") == "Seen by: Alice, Bob")

wrap_view = QmlChatView(ChatThemeFactory())
wrap_view.resize(420, 360)
wrap_view.show()
wrap_view.add_message(
    sender="Me", body=" ".join("wrapped" for _ in range(36)),
    timestamp="12:12", direction="outgoing", outgoing=True,
    message_id="m-wrap", raw_timestamp="2026-11-22T12:12:00Z",
    stanza_id="sid-wrap")
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(25)
wrap_root = wrap_view.rootObject()
wrap_list = _find_class(wrap_root, "QQuickListView")
wrap_item = wrap_list.itemAtIndex(0) if wrap_list is not None else None
wrap_body = _find_object_name(wrap_root, "bodyText")
wrap_row = _find_object_name(wrap_root, "receiptRow")
check("the wrapped outgoing row is materialized",
      wrap_item is not None and wrap_body is not None
      and wrap_row is not None
      and float(wrap_body.property("height")) > 50.0)
wrap_before = (
    _item_map(wrap_body, wrap_item)[1],
    float(wrap_body.property("height")),
    float(wrap_body.property("width")),
    int(wrap_body.property("lineCount")),
)
wrap_view.mark_message_delivered("sid-wrap")
wrap_view.mark_message_read("sid-wrap", "Seen")
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
wrap_after = (
    _item_map(wrap_body, wrap_item)[1],
    float(wrap_body.property("height")),
    float(wrap_body.property("width")),
    int(wrap_body.property("lineCount")),
)
check("receipt marks do not reflow or push a wrapped outgoing body",
      wrap_after == wrap_before
      and wrap_row.property("visible") is True
      and abs(_item_map(wrap_row, wrap_item)[1]
              - wrap_after[0]) <= 1.5)
wrap_view.shutdown()
wrap_view.deleteLater()
app.processEvents()

receipt_in_view = QmlChatView(ChatThemeFactory())
receipt_in_view.resize(520, 320)
receipt_in_view.show()
receipt_in_view.add_message(
    sender="Bob", body="incoming with flags", timestamp="12:11",
    direction="incoming", outgoing=False, message_id="m-in",
    raw_timestamp="2026-11-22T12:11:00Z", delivered=True,
    read_title="Seen")
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
in_root = receipt_in_view.rootObject()
in_row = _find_object_name(in_root, "receiptRow")
in_read = _find_object_name(in_root, "readReceipt")
in_delivery = _find_object_name(in_root, "deliveryReceipt")
check("incoming QML messages never show delivery or read receipts",
      in_row is not None and in_read is not None and in_delivery is not None
      and in_row.property("visible") is False
      and in_read.property("visible") is False
      and in_delivery.property("visible") is False)
in_body = _find_object_name(in_root, "bodyText")
in_area = _find_object_name(in_root, "messageBodyArea")
check("an incoming body uses the full width without a receipt gutter",
      in_body is not None and in_area is not None
      and abs(float(in_body.property("width"))
              - float(in_area.property("width"))) <= 1.0)
receipt_view.shutdown()
receipt_view.deleteLater()
receipt_in_view.shutdown()
receipt_in_view.deleteLater()
app.processEvents()

receipt_widget = ChatWidget(
    "receipt@example.com", "Receipt", ChatThemeFactory(), renderer="qml")
receipt_widget.resize(520, 320)
receipt_widget.show()
receipt_widget.add_message(
    sender="Me", body="widget receipt", timestamp="12:12",
    direction="outgoing", message_id="wm-out")
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(25)
receipt_widget.mark_delivered("wm-out")
receipt_widget.mark_message_read("wm-out", "Seen")
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
widget_receipt_row = receipt_widget._view._model.row(0)
check("ChatWidget receipt marks reach the QML model and rendered row",
      widget_receipt_row["delivered"] is True
      and widget_receipt_row["readTitle"] == "Seen"
      and _find_object_name(
          receipt_widget._view.rootObject(), "receiptRow"
      ).property("visible") is True
      and _find_object_name(
          receipt_widget._view.rootObject(), "readReceipt"
      ).property("visible") is True)
receipt_widget.close()
receipt_widget.detach()
receipt_widget.deleteLater()
app.processEvents()

# A media-only screenshot has no text body.  Its receipt row still lives in
# the reserved right gutter beside the first content block (the preview), not
# over the timestamp or the image.
receipt_media_theme = ChatThemeFactory()
receipt_media_theme.set_media_preview(
    MediaPreviewService(cache), "images", 600)
receipt_shot = QmlChatView(receipt_media_theme)
receipt_shot.resize(520, 360)
receipt_shot.show()
shot_url = "https://example.com/shot.png"
receipt_shot.add_message(
    sender="Me", body=shot_url, timestamp="12:13",
    direction="outgoing", outgoing=True, message_id="m-shot",
    raw_timestamp="2026-11-22T12:13:00Z", stanza_id="sid-shot",
    media={"url": shot_url, "kind": "image", "media_type": "image/png",
           "name": "shot.png", "width": 1881, "height": 512,
           "hide_body": [0, len(shot_url)]})
for _ in range(8):
    app.processEvents()
    QtTest.QTest.qWait(25)
shot_root = receipt_shot.rootObject()
shot_list = _find_class(shot_root, "QQuickListView")
shot_item = shot_list.itemAtIndex(0) if shot_list is not None else None
shot_row = _find_object_name(shot_root, "receiptRow")
shot_time = _find_object_name(shot_root, "messageTime")
shot_actions = _find_object_name(shot_root, "messageActionsSlot")
shot_loader = _find_object_name(shot_root, "mediaImageLoader")
shot_fallback = _find_object_name(shot_root, "mediaFallback")
shot_body_area = _find_object_name(shot_root, "messageBodyArea")
check("the media-only screenshot row is materialized",
      shot_item is not None and shot_row is not None
      and shot_time is not None and shot_loader is not None
      and shot_fallback is not None and shot_body_area is not None
      and bool(receipt_shot._model.row(0)["media"].get("preview"))
      and receipt_shot._model.row(0)["bodyHtml"] == "")
shot_preview_w = float(shot_fallback.property("width"))
shot_preview_h = float(shot_fallback.property("height"))
shot_preview_before = (
    _item_map(shot_fallback, shot_item)[0],
    _item_map(shot_fallback, shot_item)[1],
    shot_preview_w, shot_preview_h,
)
receipt_shot.mark_message_delivered("sid-shot")
receipt_shot.mark_message_read("sid-shot", "Seen")
for _ in range(5):
    app.processEvents()
    QtTest.QTest.qWait(20)
shot_preview_after = (
    _item_map(shot_fallback, shot_item)[0],
    _item_map(shot_fallback, shot_item)[1],
    float(shot_fallback.property("width")),
    float(shot_fallback.property("height")),
)
shot_time_pos = (
    _item_map(shot_time, shot_item)[0],
    _item_map(shot_time, shot_item)[1],
    float(shot_time.property("height")),
)
shot_actions_pos = (
    _item_map(shot_actions, shot_item)[0],
    _item_map(shot_actions, shot_item)[1],
    float(shot_actions.property("height")),
)
shot_row_pos = (
    _item_map(shot_row, shot_item)[0],
    _item_map(shot_row, shot_item)[1],
    float(shot_row.property("width")),
    float(shot_row.property("height")),
)
shot_preview_right = shot_preview_after[0] + shot_preview_after[2]
shot_body_right = _item_map(
    shot_body_area, shot_item, float(shot_body_area.property("width")), 0)[0]
check("a screenshot receipt sits beside the preview in the right gutter",
      shot_row.property("visible") is True
      and abs(shot_row_pos[1] - shot_preview_after[1]) <= 1.5
      and shot_preview_right + 6.0 <= shot_row_pos[0] + 0.5
      and abs((shot_row_pos[0] + shot_row_pos[2]) - shot_body_right) <= 1.0
      and shot_preview_after[2]
          <= float(shot_body_area.property("width"))
              - receipt_shot.rootObject().property("receiptGutterWidth") + 1.0)
check("a screenshot receipt never overlaps the timestamp or actions",
      shot_row_pos[1] >= shot_time_pos[1] + shot_time_pos[2] - 0.5
      and shot_row_pos[1] >= shot_actions_pos[1] + shot_actions_pos[2] - 0.5)
check("a screenshot receipt does not move or resize the preview",
      shot_preview_after == shot_preview_before)
receipt_shot.shutdown()
receipt_shot.deleteLater()
app.processEvents()



# Unread marker: an inline separator label, not a separate row and not a
# background tint; removing it keeps every message position intact.
marker_theme = ChatThemeFactory()
marker_theme.set_chat_bg_color("#ffffff")
marker_view = QmlChatView(marker_theme)
marker_view.resize(520, 320)
marker_view.show()
for index in range(24):
    marker_view.add_message(
        sender="Alice", body="marker body %d" % index,
        timestamp="12:%02d" % index, direction="incoming",
        message_id="marker-%d" % index,
        raw_timestamp="2026-11-22T12:%02d:00Z" % index,
        unread_marker=(index == 0))
for _ in range(8):
    app.processEvents()
    QtTest.QTest.qWait(25)
marker_root = marker_view.rootObject()
marker_list = _find_class(marker_root, "QQuickListView")
marker_list.setProperty("contentY", 0)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
marker_item = marker_list.itemAtIndex(0) if marker_list is not None else None
marker_line = _find_object_name(marker_root, "unreadDividerLine")
marker_mask = _find_object_name(marker_root, "unreadDividerMask")
marker_label = _find_object_name(marker_root, "unreadDividerLabel")
marker_body = (_find_object_name(marker_item, "bodyText")
               if marker_item is not None else None)
marker_row2 = marker_list.itemAtIndex(1) if marker_list is not None else None
marker_color = marker_root.property("unreadColor")
separator_color = marker_root.property("separatorColor")
check("QML unread marker has no separate status row",
      marker_item is not None and marker_label is not None
      and marker_line is not None and marker_mask is not None
      and marker_item.property("markerActive") is True
      and _count_object_name(marker_root, "statusRow") == 0)
check("QML unread marker uses unreadColor for line and text",
      marker_color.name() == "#1d4ed8"
      and marker_line.property("color").name() == marker_color.name()
      and marker_label.property("color").name() == marker_color.name()
      and float(marker_line.property("opacity")) == 1.0
      and float(marker_label.property("opacity")) == 1.0
      and marker_line.property("visible") is True
      and marker_label.property("visible") is True
      and marker_mask.property("visible") is True)
check("QML unread marker line and label are bold",
      float(marker_line.property("height")) == 2.0
      and float(_find_object_name(marker_root, "unreadDivider").property(
          "height")) == 2.0
      and marker_label.property("font").bold() is True)
label_x = float(marker_label.property("x"))
label_w = float(marker_label.property("width"))
mask_x = float(marker_mask.property("x"))
mask_w = float(marker_mask.property("width"))
check("QML unread marker text and mask are centered on the divider",
      abs((label_x + label_w / 2.0)
          - float(marker_item.property("width")) / 2.0) <= 1.0
      and abs((mask_x + mask_w / 2.0)
              - float(marker_item.property("width")) / 2.0) <= 1.0
      and marker_mask.property("color").name()
          == marker_root.property("backgroundColor").name()
      and str(marker_label.property("text"))
          == str(marker_root.property("unreadLabel")))
label_top = _item_map(marker_label, marker_list)[1]
check("the first-row unread label is not clipped at the viewport top",
      label_top >= -1.0)
before_geometry = (
    float(marker_item.property("height")),
    float(marker_body.property("y")),
    float(marker_body.property("height")),
    _item_map(marker_row2, marker_item)[1],
    float(marker_list.property("contentHeight")),
)
check("QML unread marker does not tint the message background",
      "model.unreadMarker ? root.unreadColor" not in chat_qml
      and marker_item.property("markerActive") is True)
# A dark chat background switches the saturated marker to its bright variant
# live, through the palette-change event, without rebuilding the model.
marker_view._theme.set_chat_bg_color("#1e1e1e")
QtWidgets.QApplication.sendEvent(
    marker_view, QtCore.QEvent(QtCore.QEvent.Type.PaletteChange))
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
dark_color = marker_root.property("unreadColor")
check("QML unread marker adapts to a dark chat background",
      marker_root.property("backgroundColor").name() == "#1e1e1e"
      and dark_color.name() == "#60a5fa"
      and marker_line.property("color").name() == dark_color.name()
      and marker_label.property("color").name() == dark_color.name()
      and marker_item.property("markerActive") is True
      and "ApplicationPaletteChange" in _qml_view_src)
marker_view._theme.set_chat_bg_color("#ffffff")
QtWidgets.QApplication.sendEvent(
    marker_view, QtCore.QEvent(QtCore.QEvent.Type.ApplicationPaletteChange))
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("QML unread marker returns to the light-background colour",
      marker_root.property("unreadColor").name() == "#1d4ed8"
      and marker_line.property("color").name() == "#1d4ed8"
      and marker_label.property("color").name() == "#1d4ed8")
# Moving the marker to a lower row keeps the bold label centred vertically on
# the two-pixel line (the top row is clamped to stay inside the viewport).
marker_view.move_unread_separator("marker-3")
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
moved_item = marker_list.itemAtIndex(3)
moved_line = _find_object_name(moved_item, "unreadDividerLine")
moved_label = _find_object_name(moved_item, "unreadDividerLabel")
line_mid = _item_map(moved_line, marker_list)[1] + 1.0
label_mid = (_item_map(moved_label, marker_list)[1]
             + float(moved_label.property("height")) / 2.0)
check("the bold QML unread label stays centred on the two-pixel line",
      moved_item is not None and moved_line is not None
      and moved_label is not None
      and abs(line_mid - label_mid) <= 1.0)
marker_view.clear_unread_separator()
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(25)
marker_item_after = marker_list.itemAtIndex(0)
marker_line_after = _find_object_name(marker_root, "unreadDividerLine")
marker_label_after = _find_object_name(marker_root, "unreadDividerLabel")
marker_mask_after = _find_object_name(marker_root, "unreadDividerMask")
marker_body_after = _find_object_name(marker_item_after, "bodyText")
marker_row2_after = marker_list.itemAtIndex(1)
after_geometry = (
    float(marker_item_after.property("height")),
    float(marker_body_after.property("y")),
    float(marker_body_after.property("height")),
    _item_map(marker_row2_after, marker_item_after)[1],
    float(marker_list.property("contentHeight")),
)
check("clearing the QML unread marker removes only the label and line color",
      marker_item_after.property("markerActive") is False
      and marker_label_after.property("visible") is False
      and marker_mask_after.property("visible") is False
      and marker_line_after.property("visible") is True
      and str(marker_line_after.property("color").name())
          == str(separator_color.name())
      and float(marker_line_after.property("opacity")) == 0.5
      and float(marker_line_after.property("height")) == 1.0
      and float(_find_object_name(
          marker_root, "unreadDivider").property("height")) == 1.0)
check("clearing the QML unread marker does not move or resize rows",
      before_geometry == after_geometry)
marker_view.shutdown()
marker_view.deleteLater()
app.processEvents()

# User scrolling past the marker emits divider_passed once; programmatic
# scrolling (including anchor restore) never does.
divider_view = QmlChatView(ChatThemeFactory())
divider_view.resize(520, 320)
divider_view.show()
for index in range(24):
    divider_view.add_message(
        sender="Alice", body="divider body %d" % index,
        timestamp="12:%02d" % index, direction="incoming",
        message_id="divider-%d" % index,
        raw_timestamp="2026-11-22T12:%02d:00Z" % index,
        unread_marker=(index == 0))
for _ in range(8):
    app.processEvents()
    QtTest.QTest.qWait(25)
divider_root = divider_view.rootObject()
divider_list = _find_class(divider_root, "QQuickListView")
divider_passed = []
divider_view.divider_passed.connect(lambda: divider_passed.append(True))
divider_list.setProperty("contentY", 0)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
divider_view.scroll_to_bottom()
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(25)
check("programmatic QML scrolling does not pass the unread marker",
      not divider_passed)
divider_list.setProperty("contentY", 0)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
for _ in range(6):
    wheel = QtGui.QWheelEvent(
        QtCore.QPointF(250, 150), QtCore.QPointF(250, 150),
        QtCore.QPoint(0, 0), QtCore.QPoint(0, -120),
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
        QtCore.Qt.ScrollPhase.ScrollUpdate, False)
    QtWidgets.QApplication.sendEvent(divider_view, wheel)
    app.processEvents()
    QtTest.QTest.qWait(20)
check("user scrolling past the QML unread marker reports divider_passed",
      divider_passed == [True]
      and float(divider_list.property("contentY")) > 0
      and "chatBridge.dividerPassed()" in chat_qml
      and "b.dividerPassedRequested.connect(self.divider_passed)"
      in _qml_view_src)
for _ in range(4):
    wheel = QtGui.QWheelEvent(
        QtCore.QPointF(250, 150), QtCore.QPointF(250, 150),
        QtCore.QPoint(0, 0), QtCore.QPoint(0, -120),
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
        QtCore.Qt.ScrollPhase.ScrollUpdate, False)
    QtWidgets.QApplication.sendEvent(divider_view, wheel)
    app.processEvents()
check("the QML divider-passed report is emitted only once",
      divider_passed == [True])
divider_view.shutdown()
divider_view.deleteLater()
app.processEvents()

# Status/system rows show their timestamp (and leave it off when empty).
_status_view = QmlChatView(ChatThemeFactory())
_status_view.resize(520, 500)
_status_view.show()
_status_iso = "2026-12-22T12:34:56Z"
_status_iso_time = ts_to_time(_status_iso)
_status_view.add_status("Alice entered", "12:01:02")
_status_view.add_status("OMEMO enabled", _status_iso)
_status_view.add_status("history marker", "")
_status_long = " ".join("verbose" for _ in range(48))
_status_view.add_status(_status_long, "12:03:04")
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(25)
_status_root = _status_view.rootObject()
_status_list = _find_class(_status_root, "QQuickListView")
_status_texts = []
_status_times = []
_status_geometry = []
if _status_list is not None:
    for _idx in range(4):
        _it = _status_list.itemAtIndex(_idx)
        if _it is not None:
            _row = _find_object_name(_it, "statusRow")
            _txt = _find_object_name(_it, "statusText")
            _time = _find_object_name(_it, "statusTime")
            _status_texts.append("" if _txt is None else str(
                _txt.property("text") or ""))
            _status_times.append(("" if _time is None
                                  else str(_time.property("text") or ""),
                                  bool(_time.property("visible"))
                                  if _time is not None else False))
            _status_geometry.append((_row, _txt, _time))
check("QML status rows show only the body text on the left",
      _status_texts == ["Alice entered", "OMEMO enabled", "history marker",
                        _status_long])
check("QML status rows show normalized time at the corner",
      _status_times == [("12:01:02", True),
                        (_status_iso_time, True), ("", False),
                        ("12:03:04", True)])
check("QML status timestamps sit at the top right of the status row",
      len(_status_geometry) == 4
      and all(_row is not None and _txt is not None and _time is not None
              for _row, _txt, _time in _status_geometry)
      and all(
          abs(float(_time.property("y"))) <= 1.0
          and float(_time.property("x"))
              + float(_time.property("width"))
              >= float(_row.property("width")) - 1.0
          and float(_txt.property("width"))
              <= float(_time.property("x")) + 0.5
          for _row, _txt, _time in _status_geometry[:2])
      and float(_status_geometry[2][1].property("width"))
          >= float(_status_geometry[2][0].property("width")) - 1.0)
_long_row, _long_txt, _long_time = _status_geometry[3]
check("a wrapped status body stays left of its top-right timestamp",
      float(_long_txt.property("height"))
          > float(_long_time.property("height")) + 4.0
      and float(_long_txt.property("width"))
          <= float(_long_time.property("x")) + 0.5
      and float(_long_row.property("height"))
          >= float(_long_txt.property("height")) - 1.0
      and abs(float(_long_time.property("y"))) <= 1.0)
check("QML status rows keep normalized local time",
      "T" not in _status_iso_time
      and _status_view._model.row(1)["time"] == _status_iso_time)
check("ChatWidget normalizes ISO status timestamps",
      ChatWidget._status_timestamp(_status_iso) == _status_iso_time
      and ChatWidget._status_timestamp("") == ""
      and ChatWidget._status_timestamp("12:01:02") == "12:01:02")
_status_qml = chat_qml.split("id: statusTextComponent", 1)[1].split(
    "id: messageRow", 1)[0]
_status_time_qml = _status_qml.split("id: statusTime", 1)[1]
check("QML status timestamps use ordinary timestamp typography",
      "font.family: root.timeFontFamily" in _status_time_qml
      and "font.pixelSize: Math.max(8, root.timeFontSize)"
      in _status_time_qml
      and "color: root.mutedColor" in _status_time_qml
      and "font.italic" not in _status_time_qml
      and "anchors.top: parent.top" in _status_time_qml
      and "anchors.right: parent.right" in _status_time_qml)
_status_view.shutdown()
_status_view.deleteLater()
app.processEvents()

# Service/status lines must survive a QML re-render or tab resume.
_status_tabs = ChatWindow(ChatThemeFactory())
_status_tabs.set_chat_options({"renderer": "qml"})
_status_chat = _status_tabs.open_chat(
    "status-render@example.com", "Status Render")
_status_chat.set_history([{
    "sender": "Alice", "body": "hello", "timestamp": "12:00:00",
    "direction": "incoming", "sender_jid": "alice@example.com",
    "message_id": "status-render-1",
}], 50, True)
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
_status_chat.add_status("hash warning sha-256", "12:01:02")
_status_chat.add_status("hash warning sha-1", "12:01:03")
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
_status_host = _status_tabs._qml_host


def _qml_status_rows():
    return [row.get("body") for row in _status_host._model.rows()
            if row.get("kind") == "status"]


check("QML live status rows are visible",
      _qml_status_rows() == ["hash warning sha-256", "hash warning sha-1"])
_status_chat._render_all("resume")
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("a QML re-render keeps saved status rows",
      _qml_status_rows() == ["hash warning sha-256", "hash warning sha-1"])
_status_chat._render_all("resume")
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("repeated QML re-renders do not duplicate status rows",
      _qml_status_rows() == ["hash warning sha-256", "hash warning sha-1"])
_status_tabs.close_all()
_status_tabs.close()
app.processEvents()

# Status rows stay between the messages they followed after a re-render and
# after a cached tab switch (not collected at the bottom of the chat).
_status_order_tabs = ChatWindow(ChatThemeFactory())
_status_order_tabs.set_chat_options({"renderer": "qml"})
_status_order_chat = _status_order_tabs.open_chat(
    "status-order@example.com", "Status Order")
_status_order_other = _status_order_tabs.open_chat(
    "status-order-other@example.com", "Status Other")
_status_order_chat.set_history([{
    "sender": "Alice", "body": "hello-early", "timestamp": "2026-12-28T12:00:00Z",
    "direction": "incoming", "sender_jid": "alice@example.com",
    "message_id": "status-order-1",
}, {
    "sender": "Alice", "body": "hello-late", "timestamp": "2026-12-28T12:02:00Z",
    "direction": "incoming", "sender_jid": "alice@example.com",
    "message_id": "status-order-2",
}], 50, True)
_status_order_other.set_history([{
    "sender": "Bob", "body": "other chat", "timestamp": "2026-12-28T12:05:00Z",
    "direction": "incoming", "sender_jid": "bob@example.com",
    "message_id": "status-other-1",
}], 50, True)
_status_order_tabs._focus_tab("status-order@example.com")
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
_status_order_chat.add_status("status-before", "2026-12-28T11:59:00Z")
_status_order_chat.add_status("status-between-1", "2026-12-28T12:01:00Z")
_status_order_chat.add_status("status-between-2", "2026-12-28T12:01:30Z")
_status_order_chat._render_all("resume")
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
_status_order_host = _status_order_tabs._qml_host


def _status_order_bodies():
    return [row.get("body") for row in _status_order_host._model.rows()
            if row.get("body")]


_status_expected = ["status-before", "hello-early", "status-between-1",
                    "status-between-2", "hello-late"]
check("a QML re-render keeps status rows in chronological positions",
      _status_order_bodies() == _status_expected)
_stream = _status_order_chat._render_stream(
    _status_order_chat._ordered_entries())
_stream_bodies = [
    str(item.get("text") if _status_order_chat._is_status_stream_item(item)
        else item.get("body"))
    for item in _stream]
check("the shared WebEngine/fallback render stream is chronological",
      _stream_bodies == _status_expected)
_status_order_chat._render_all("resume-again")
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("repeated QML re-renders keep the status order stable",
      _status_order_bodies() == _status_expected)
_status_order_tabs._focus_tab("status-order-other@example.com")
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
_status_order_tabs._focus_tab("status-order@example.com")
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("a QML cached tab switch preserves interleaved status rows",
      _status_order_bodies() == _status_expected)
_status_order_tabs.close_all()
_status_order_tabs.close()
app.processEvents()

# Control links are clicked from inside a QML delegate.  Their delivery must
# wait for the click event to unwind; mutating the model synchronously inside
# MouseArea.onClicked can destroy the clicked delegate and crash Qt Quick.
_bridge = ChatQmlBridge()
_bridge_links = []
_bridge.linkClicked.connect(_bridge_links.append)
_bridge.openLink("stanza:quick:response/q1/yes/en")
check("the QML bridge defers link delivery until the event loop resumes",
      _bridge_links == [])
for _ in range(2):
    app.processEvents()
    QtTest.QTest.qWait(10)
check("a deferred QML link is delivered in order",
      _bridge_links == ["stanza:quick:response/q1/yes/en"])

_quick_view = QmlChatView(ChatThemeFactory())
_quick_view.resize(520, 420)
_quick_view.show()
_quick_payload = {
    "responses": [{"value": "yes", "label": "Yes", "lang": "en"}],
    "actions": [],
}
_quick_view.add_message(
    sender="Bot", body="Pick one", timestamp="12:00",
    direction="incoming", message_id="quick-q1",
    raw_timestamp="2026-11-22T12:00:00Z",
    quick_response=_quick_payload, quick_response_active=True,
    quick_response_ref="quick-q1")
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
_quick_root = _quick_view.rootObject()
_quick_button = _find_object_name(_quick_root, "quickResponseButton")
check("the QML quick response button is active before the click",
      _quick_button is not None
      and bool(_quick_view._model.row(0).get("quickResponseActive")))
_quick_links = []


def _on_quick_link(url):
    _quick_links.append(url)
    _quick_view.set_quick_responses(set())
    _quick_view.add_message(
        sender="Me", body="yes", timestamp="12:01",
        direction="outgoing", outgoing=True, message_id="quick-out",
        raw_timestamp="2026-11-22T12:01:00Z")


_quick_view.link_clicked.connect(_on_quick_link)
_qx, _qy = _item_map(
    _quick_button, _quick_root,
    float(_quick_button.property("width")) / 2.0,
    float(_quick_button.property("height")) / 2.0)
QtTest.QTest.mouseClick(
    _quick_view, QtCore.Qt.MouseButton.LeftButton,
    QtCore.Qt.KeyboardModifier.NoModifier,
    QtCore.QPoint(round(_qx), round(_qy)))
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("clicking a QML quick response updates the model after the click",
      _quick_links == ["stanza:quick:response/quick-q1/yes/en"]
      and _quick_view._model.rowCount() == 2
      and not bool(_quick_view._model.row(0).get("quickResponseActive"))
      and _quick_view._model.row(1).get("body") == "yes")
_quick_view.shutdown()
_quick_view.deleteLater()
app.processEvents()

# 20. Persistent QML audio across tab switches/model resets ----------------
audio_path = os.path.join(_SCRATCH, "inline-tone.wav")
with wave.open(audio_path, "wb") as _wav_file:
    _wav_file.setnchannels(1)
    _wav_file.setsampwidth(2)
    _wav_file.setframerate(8000)
    _wav_file.writeframes(b"\x00\x00" * 16000)
audio_url = QtCore.QUrl.fromLocalFile(audio_path).toString()

audio_theme = ChatThemeFactory()
audio_theme.set_media_preview(MediaPreviewService(cache), "all", 200)
audio_view = QmlChatView(audio_theme)
audio_view.resize(420, 300)
audio_view.show()
audio_view.set_chat_key("audio-room@conf")
audio_view._media_preview_ready = lambda media: True
audio_payload = {
    "sender": "Bob", "body": audio_url,
    "timestamp": "2026-12-24T17:00:00Z", "direction": "incoming",
    "message_id": "tone-ref", "raw_timestamp": "2026-12-24T17:00:00Z",
    "media": {"url": audio_url, "name": "tone.wav", "kind": "audio",
              "media_type": "audio/wav"},
}
audio_view.replace_messages([audio_payload])
audio_states = []
audio_view.inline_audio_state_changed.connect(
    lambda *args: audio_states.append(args))
for _ in range(8):
    app.processEvents()
    QtTest.QTest.qWait(20)
audio_root = audio_view.rootObject()
audio_view._call("startInlineAudio", audio_url, "tone.wav", "tone-ref")
for _ in range(40):
    app.processEvents()
    QtTest.QTest.qWait(20)
    if audio_root.property("inlineAudioPlaying"):
        break
audio_engine = audio_root.property("inlineAudioEngine")
_audio_loader = _find_object_name(audio_root, "inlineMediaLoader")
_audio_card = _audio_loader.property("item") if _audio_loader else None
_audio_player_loader = (_find_object_name(_audio_card,
                                         "inlineMediaPlayerLoader")
                         if _audio_card else None)
_audio_player = (_audio_player_loader.property("item")
                 if _audio_player_loader else None)
check("QML audio card binds to the persistent engine",
      bool(_audio_card)
      and bool(_audio_card.property("audioActive"))
      and bool(_audio_card.property("playerShown"))
      and bool(_audio_player)
      and bool(_audio_player.property("externalAudio"))
      and bool(_audio_player.property("playing")))
check("persistent audio state reaches the tab hook owner",
      any(owner == "audio-room@conf" and active and playing
          for owner, active, playing, _url in audio_states))

audio_view.set_chat_key("other-room@conf")
audio_view.replace_messages([])
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("leaving a chat keeps the persistent audio engine playing",
      audio_root.property("inlineAudioEngine") is audio_engine
      and bool(audio_root.property("inlineAudioActive"))
      and bool(audio_root.property("inlineAudioPlaying")))
audio_view.set_chat_key("audio-room@conf")
audio_view.replace_messages([audio_payload])
for _ in range(12):
    app.processEvents()
    QtTest.QTest.qWait(20)
_audio_loader = _find_object_name(audio_root, "inlineMediaLoader")
_audio_card = _audio_loader.property("item") if _audio_loader else None
_audio_player_loader = (_find_object_name(_audio_card,
                                         "inlineMediaPlayerLoader")
                         if _audio_card else None)
_audio_player = (_audio_player_loader.property("item")
                 if _audio_player_loader else None)
check("returning to the tab re-binds its audio card to the same engine",
      audio_root.property("inlineAudioEngine") is audio_engine
      and bool(audio_root.property("inlineAudioPlaying"))
      and bool(_audio_card)
      and bool(_audio_card.property("audioActive"))
      and bool(_audio_card.property("playerShown"))
      and bool(_audio_player)
      and bool(_audio_player.property("externalAudio"))
      and bool(_audio_player.property("playing")))
audio_payload2 = dict(audio_payload)
audio_payload2["message_id"] = "tone-ref-2"
audio_view.replace_messages([audio_payload, audio_payload2])
for _ in range(12):
    app.processEvents()
    QtTest.QTest.qWait(20)
audio_view._call("startInlineAudio", audio_url, "tone.wav", "tone-ref-2")
for _ in range(12):
    app.processEvents()
    QtTest.QTest.qWait(20)
_audio_cards = {}
for _loader in _find_object_names(audio_root, "inlineMediaLoader"):
    _item = _loader.property("item")
    if _item is not None:
        _audio_cards[str(_item.property("mediaRef"))] = _item
check("a new audio message moves the controls off the previous card",
      bool(_audio_cards.get("tone-ref-2"))
      and bool(_audio_cards["tone-ref-2"].property("audioActive"))
      and bool(_audio_cards["tone-ref-2"].property("playerShown"))
      and bool(_audio_cards.get("tone-ref"))
      and not bool(_audio_cards["tone-ref"].property("playerShown")))
audio_view._call("stopInlineAudio")
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("stopping audio clears the persistent engine and reports inactive",
      not bool(audio_root.property("inlineAudioActive"))
      and str(audio_states[-1][0] if audio_states else "") == "audio-room@conf"
      and audio_states[-1][1] is False)
audio_view.shutdown()
audio_view.deleteLater()
app.processEvents()

audio_window = ChatWindow(ChatThemeFactory())
audio_window.set_chat_options({"renderer": "qml"})
audio_a = audio_window.open_chat("tone-a@example.com", "Tone A")
audio_b = audio_window.open_chat("tone-b@example.com", "Tone B")
audio_c = audio_window.open_chat("tone-c@example.com", "Tone C")
audio_window._focus_tab("tone-a@example.com")
app.processEvents()
audio_host = audio_window._qml_host
audio_host._call("startInlineAudio", audio_url, "tone.wav", "window-ref")
for _ in range(40):
    app.processEvents()
    QtTest.QTest.qWait(20)
    if audio_window.tab_audio_state("tone-a@example.com") == (True, True):
        break
_window_engine = audio_host.rootObject().property("inlineAudioEngine")
check("shared QML audio stays on the original tab while switching",
      audio_window.tab_audio_state("tone-a@example.com") == (True, True)
      and audio_window.tab_audio_state("tone-b@example.com") == (False, False)
      and audio_window._tab_audio_owner == "tone-a@example.com")


def _audio_tab_button(window, jid):
    index = window._tab_widget.indexOf(window._tabs[jid])
    if index < 0:
        return None
    return window._tab_widget.tabBar().tabButton(
        index, QtWidgets.QTabBar.ButtonPosition.LeftSide)


_audio_owner_button = _audio_tab_button(
    audio_window, "tone-a@example.com")
_audio_other_button = _audio_tab_button(audio_window, "tone-b@example.com")
check("playing QML audio draws a speaker on the owner tab",
      _audio_owner_button is not None
      and _audio_owner_button.has_audio_indicator()
      and (_audio_other_button is None
           or not _audio_other_button.has_audio_indicator()))
audio_host._call("pauseInlineAudio")
for _ in range(12):
    app.processEvents()
    QtTest.QTest.qWait(20)
_paused_button = _audio_tab_button(audio_window, "tone-a@example.com")
check("pausing QML audio hides the tab speaker",
      audio_window.tab_audio_state("tone-a@example.com") == (True, False)
      and (_paused_button is None
           or not _paused_button.has_audio_indicator()))
audio_host._call("startInlineAudio", audio_url, "tone.wav", "window-ref")
for _ in range(20):
    app.processEvents()
    QtTest.QTest.qWait(20)
    if audio_window.tab_audio_state("tone-a@example.com") == (True, True):
        break
_resumed_button = _audio_tab_button(audio_window, "tone-a@example.com")
check("resuming QML audio restores the tab speaker",
      audio_window.tab_audio_state("tone-a@example.com") == (True, True)
      and _resumed_button is not None
      and _resumed_button.has_audio_indicator())
audio_window._focus_tab("tone-b@example.com")
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
audio_window._focus_tab("tone-c@example.com")
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("switching unrelated tabs keeps the audio engine alive",
      audio_host.rootObject().property("inlineAudioEngine") is _window_engine
      and bool(audio_host.rootObject().property("inlineAudioActive"))
      and audio_window.tab_audio_state("tone-a@example.com") == (True, True)
      and audio_window._tab_audio_owner == "tone-a@example.com")
audio_window.close_chat("tone-a@example.com")
for _ in range(8):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("closing the owner tab stops its audio and clears the hook state",
      not bool(audio_host.rootObject().property("inlineAudioActive"))
      and audio_window.tab_audio_state("tone-a@example.com")
      == (False, False)
      and audio_window._tab_audio_owner is None)
audio_window.close_all()
audio_window.close()
app.processEvents()

# 21. Lazy row materialization keeps tab switches bounded by the window ------
lazy_view = QmlChatView(ChatThemeFactory())
lazy_view.resize(420, 300)
lazy_view.set_window_rows(20)
lazy_view.show()
lazy_entries = [{
    "ref": "lazy-%03d" % index,
    "body": "lazy body %03d" % index,
    "raw_timestamp": "2026-12-24T12:%02d:%02dZ" % (index // 60, index % 60),
    "sender": "Alice",
} for index in range(240)]
lazy_built = []


def _lazy_builder(entry):
    lazy_built.append(entry["ref"])
    return {
        "sender": entry["sender"], "body": entry["body"],
        "timestamp": entry["raw_timestamp"], "direction": "incoming",
        "message_id": entry["ref"], "raw_timestamp": entry["raw_timestamp"],
    }


lazy_view.replace_entries(lazy_entries, _lazy_builder, marker_index=235)
for _ in range(5):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("a lazy QML replace materializes only its active window",
      len(lazy_view._source_rows) == 240
      and sum(row is not None for row in lazy_view._source_rows) == 20
      and lazy_built == ["lazy-%03d" % index for index in range(220, 240)]
      and lazy_view._model.rowCount() == 20)
_lazy_rows = lazy_view._model.rows()
check("the lazy window still carries the unread separator",
      any(row.get("ref") == "lazy-235" and row.get("unreadMarker")
          for row in _lazy_rows))
_lazy_before = lazy_view._model.rowCount()
lazy_view.prepare_replace()
check("prepare_replace keeps the current model until the single replace",
      lazy_view._model.rowCount() == _lazy_before)
lazy_view._slide_window(-1)
check("sliding a lazy window materializes only newly exposed rows",
      sum(row is not None for row in lazy_view._source_rows) == 40
      and lazy_built[20:] == ["lazy-%03d" % index
                              for index in range(170, 190)])
lazy_view.shutdown()
lazy_view.deleteLater()
app.processEvents()

lazy_window = ChatWindow(ChatThemeFactory())
lazy_window.set_chat_options({"renderer": "qml"})
lazy_chat = lazy_window.open_chat("lazy-chat@example.com", "Lazy Chat")
lazy_rows = [{
    "sender": "Alice", "body": "lazy chat row %03d" % index,
    "timestamp": "2026-12-24T12:%02d:%02dZ" % (index // 60, index % 60),
    "direction": "incoming", "sender_jid": "alice@example.com",
    "message_id": "lazy-chat-%03d" % index,
} for index in range(300)]
_lazy_calls = []
_lazy_orig = lazy_chat._entry_view_kwargs


def _lazy_kwargs_spy(entry, unread_marker=False):
    _lazy_calls.append(entry.get("message_id"))
    return _lazy_orig(entry, unread_marker)


lazy_chat._entry_view_kwargs = _lazy_kwargs_spy
lazy_chat.set_history(lazy_rows, 300, True)
for _ in range(5):
    app.processEvents()
    QtTest.QTest.qWait(20)
_lazy_view = lazy_window._qml_host
check("a long tab switch builds only the visible QML tail",
      len(_lazy_calls) <= 100
      and "lazy-chat-299" in _lazy_calls
      and "lazy-chat-000" not in _lazy_calls
      and len(_lazy_view._source_values) == 300
      and sum(row is not None for row in _lazy_view._source_rows) == 100
      and _lazy_view._model.rowCount() == 100)
_resolved_icons = []
_lazy_resolve_orig = lazy_chat._resolve_user_icon


def _lazy_resolve_spy(*args):
    _resolved_icons.append(args)
    return _lazy_resolve_orig(*args)


lazy_chat._resolve_user_icon = _lazy_resolve_spy
lazy_chat._clear_icon_cache()
for _ in range(3):
    lazy_chat._user_icon("incoming", "alice@example.com", "Alice")
check("sender avatars are memoized per render",
      len(_resolved_icons) == 1)
lazy_chat._clear_icon_cache()
lazy_chat._user_icon("incoming", "alice@example.com", "Alice")
check("avatar memo is cleared with avatar state",
      len(_resolved_icons) == 2)
lazy_window.close_all()
lazy_window.close()
app.processEvents()

# 21b. Cached QML tab sources survive arbitrary tab switching ---------------
cache_tabs = ChatWindow(ChatThemeFactory())
cache_tabs.set_chat_options({"renderer": "qml"})
cache_a = cache_tabs.open_chat("cache-a@example.com", "Cache A")
cache_b = cache_tabs.open_chat("cache-b@example.com", "Cache B")
cache_a_rows = [{
    "body": "cache a %d http://example.invalid/a/%d" % (i, i),
    "sender": "Alice", "sender_jid": "alice@example.com",
    "timestamp": "2026-01-03T10:%02d:00Z" % (i % 60),
    "direction": "incoming", "message_id": "cache-a-%d" % i,
} for i in range(30)]
cache_b_rows = [{
    "body": "cache b %d " % i + "long text " * (i % 4), "sender": "Bob",
    "sender_jid": "bob@example.com",
    "timestamp": "2026-01-03T11:%02d:00Z" % (i % 60),
    "direction": "incoming", "message_id": "cache-b-%d" % i,
} for i in range(80)]
cache_a.set_history(cache_a_rows, 50, True)
cache_b.set_history(cache_b_rows, 50, True)
cache_tabs._focus_tab("cache-a@example.com")
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
cache_host = cache_tabs._qml_host
_cache_calls = []
_cache_orig = cache_a._entry_view_kwargs


def _cache_spy(entry, unread_marker=False):
    _cache_calls.append(entry.get("message_id"))
    return _cache_orig(entry, unread_marker)


cache_a._entry_view_kwargs = _cache_spy
cache_tabs._focus_tab("cache-a@example.com")
# Re-focusing the active tab is a no-op.
_cache_first = len(_cache_calls)
_cache_b_resets = cache_host._model.replace_resets
_cache_b_incremental = cache_host._model.replace_incremental
cache_tabs._focus_tab("cache-b@example.com")
for _ in range(8):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("switching to a larger uncached chat resets the model and layout",
      cache_host._model.replace_resets == _cache_b_resets + 1
      and cache_host._model.replace_incremental == _cache_b_incremental
      and bool(cache_host.rootObject().property("lastItemReady")))
check("leaving a QML tab stores its prepared source",
      isinstance(cache_a._qml_snapshot, dict)
      and cache_a._qml_snapshot.get("rows")
      and len(cache_a._qml_snapshot["rows"]) == 30)
_cache_mem = memstats.ui_snapshot()
check("the UI snapshot accounts for cached QML rows",
      _cache_mem["qml_cached_tabs"] >= 1
      and _cache_mem["qml_cached_rows"] >= 30)
_cache_restores = cache_host._snapshot_restores
_cache_resets = cache_host._model.replace_resets
_cache_incremental = cache_host._model.replace_incremental
cache_tabs._focus_tab("cache-a@example.com")
for _ in range(10):
    app.processEvents()
    QtTest.QTest.qWait(20)
_cache_root = cache_host.rootObject()
_cache_list = _find_class(_cache_root, "QQuickListView")
_cache_bottom = float(_cache_root.property("lastItemBottomPx"))
_cache_height = float(_cache_list.property("contentHeight"))
_cache_y = float(_cache_list.property("contentY"))
check("returning to a cached QML tab restores rows without rebuilding",
      cache_host._snapshot_restores == _cache_restores + 1
      and len(_cache_calls) == _cache_first
      and cache_a._qml_snapshot is None
      and cache_host._model.rowCount() == 30
      and cache_host._model.row(29)["body"].startswith("cache a 29"))
check("a snapshot restore resets the model instead of patching rows",
      cache_host._model.replace_resets == _cache_resets + 1
      and cache_host._model.replace_incremental == _cache_incremental)
check("returning to a smaller cached chat keeps real delegate geometry",
      bool(_cache_root.property("lastItemReady"))
      and _cache_bottom > 0
      and abs(_cache_bottom - _cache_height) <= 2.0
      and _cache_y > 0
      and int(_cache_root.property("lastVisibleIndex"))
      == cache_host._model.rowCount() - 1
      and "cache-a-29" in cache_host.visible_refs())
# Cached content changes while the tab is inactive: adding a message must
# invalidate that tab's snapshot and render the new tail instead of stale rows.
cache_tabs._focus_tab("cache-b@example.com")
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
cache_a.add_message(
    sender="Alice", body="cache a live", timestamp="2026-01-03T12:00:00Z",
    direction="incoming", sender_jid="alice@example.com",
    message_id="cache-a-live")
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
_cache_restores = cache_host._snapshot_restores
cache_tabs._focus_tab("cache-a@example.com")
for _ in range(8):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("a changed inactive tab invalidates its QML snapshot",
      cache_host._snapshot_restores == _cache_restores
      and cache_host._model.rowCount() == 31
      and cache_host._model.row(30)["body"] == "cache a live")
# Avatar refreshes use a revision (the file path can stay unchanged).
cache_tabs._focus_tab("cache-b@example.com")
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
cache_a.refresh_avatar_for_sender("Alice", "alice@example.com", force=True)
for _ in range(3):
    app.processEvents()
    QtTest.QTest.qWait(20)
_cache_restores = cache_host._snapshot_restores
cache_tabs._focus_tab("cache-a@example.com")
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("an avatar refresh invalidates the cached QML rows",
      cache_host._snapshot_restores == _cache_restores
      and cache_host._model.row(30)["body"] == "cache a live")
cache_tabs.close_all()
cache_tabs.close()
app.processEvents()

# 21c. A chat has at most one visible unread separator ----------------------
marker_view = QmlChatView(ChatThemeFactory())
marker_view.resize(420, 280)
marker_view.show()
marker_entries = [
    {"ref": "um1", "body": "one", "message_id": "um1",
     "raw_timestamp": "2026-01-04T10:00:00Z"},
    {"ref": "um2", "body": "two", "message_id": "um2",
     "raw_timestamp": "2026-01-04T10:01:00Z"},
]


def _marker_builder(entry):
    return {
        "sender": "Alice", "body": entry["body"],
        "timestamp": "10:00", "direction": "incoming",
        "message_id": entry["message_id"],
        "raw_timestamp": entry["raw_timestamp"],
    }


def _model_marked_refs():
    return [str(row.get("ref") or "") for row in marker_view._model.rows()
            if row.get("unreadMarker")]


def _source_marked_refs():
    return [str(row.get("ref") or "") for row in marker_view._source_rows
            if isinstance(row, dict) and row.get("unreadMarker")]


marker_view.replace_entries(marker_entries, _marker_builder, marker_index=0)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("a rendered window has one unread marker",
      _model_marked_refs() == ["um1"]
      and _source_marked_refs() == ["um1"])
marker_view.add_message(
    sender="Alice", body="three", timestamp="10:02", direction="incoming",
    message_id="um3", raw_timestamp="2026-01-04T10:02:00Z",
    unread_marker=True)
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(20)
check("a live unread marker replaces the previous marker",
      _model_marked_refs() == ["um3"]
      and _source_marked_refs() == ["um3"])
marker_view.move_unread_separator("um2")
app.processEvents()
check("moving the unread marker also updates the cached source",
      _model_marked_refs() == ["um2"]
      and _source_marked_refs() == ["um2"])
_marker_snapshot = marker_view.export_render_snapshot()
_stale_row = dict(marker_view._source_rows[0])
_stale_row["unreadMarker"] = True
_marker_snapshot["rows"][0] = _stale_row
_marker_entries_all = marker_entries + [{
    "ref": "um3", "body": "three", "message_id": "um3",
    "raw_timestamp": "2026-01-04T10:02:00Z"}]
check("restoring a snapshot removes stale cached markers",
      marker_view.restore_render_snapshot(
          _marker_snapshot, _marker_entries_all, _marker_builder,
          marker_index=1)
      and _model_marked_refs() == ["um2"]
      and _source_marked_refs() == ["um2"])
check("clearing the unread marker clears model and source cache",
      marker_view.clear_unread_separator()
      and _model_marked_refs() == [] and _source_marked_refs() == [])
marker_view.shutdown()
marker_view.deleteLater()
app.processEvents()

# 22. Multiline selection copy keeps normal newlines ------------------------
multiline_view = QmlChatView(ChatThemeFactory())
multiline_view.resize(420, 280)
multiline_view.show()
multiline_body = "first line\nsecond line\n\nthird line"
multiline_view.add_message(
    sender="Alice", body=multiline_body, timestamp="12:20",
    direction="incoming", message_id="multi-copy-1",
    raw_timestamp="2026-11-22T12:20:00Z")
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(25)
multiline_root = multiline_view.rootObject()
multiline_view._call("selectSegmentRange", 0, "body", 0, 0, "body",
                     len(multiline_body))
for _ in range(6):
    app.processEvents()
    QtTest.QTest.qWait(25)
_normalized_js = _js_call(
    multiline_root, "normalizeSelectionText",
    "a\u2028b\u2029c\r\nd\re")
check("QML selection text normalizes Unicode line separators",
      _normalized_js == "a\nb\nc\nd\ne")
_multiline_selected = _js_call(multiline_root, "selectionText")
check("a multiline QML selection keeps normal newlines",
      _multiline_selected == multiline_body
      and "\u2028" not in _multiline_selected
      and "\u2029" not in _multiline_selected)
_clipboard = QtWidgets.QApplication.clipboard()
_clipboard.clear()
_copied = multiline_view.copy_selection()
check("copying a multiline QML selection preserves its lines",
      _copied == multiline_body
      and _clipboard.text() == multiline_body)
_clipboard.clear()
multiline_view.setFocus()
QtTest.QTest.keyClick(
    multiline_view, QtCore.Qt.Key.Key_C,
    QtCore.Qt.KeyboardModifier.ControlModifier)
app.processEvents()
check("Ctrl+C copies multiline QML text with newlines",
      _clipboard.text() == multiline_body)
check("PRIMARY selection normalizes line separators",
      QmlChatView._normalize_selection_text(
          "one\u2028two\u2029three\r\nfour")
      == "one\ntwo\nthree\nfour")
multiline_view.shutdown()
multiline_view.deleteLater()
app.processEvents()

# 23. Message context requests and selection drags --------------------------
# A QMenu runs a nested event loop; delivering messageContext synchronously
# from MouseArea.onClicked can let a delegate be destroyed while the QML
# signal handler is still running (the fail7 crash).
_ctx_bridge = ChatQmlBridge()
_ctx_events = []
_ctx_bridge.messageContextRequested.connect(lambda *args: _ctx_events.append(args))
_ctx_bridge.messageContext("ref-1", "Bob", "12:00", "body", "media", "link",
                           10, 20)
check("QML message context is deferred until the event loop resumes",
      _ctx_events == [])
for _ in range(2):
    app.processEvents()
    QtTest.QTest.qWait(10)
check("the deferred context request keeps every argument",
      _ctx_events == [("ref-1", "Bob", "12:00", "body", "media", "link",
                       10, 20)])
check("QML mouse context handlers declare the mouse parameter",
      "onClicked: function(mouse) {\n                    var p = mapToGlobal("
      in chat_qml
      and "onClicked: function(mouse) {\n                                                        var p = mapToGlobal("
      in chat_qml)
check("QML selection editors carry explicit highlight colours",
      "selectionColor: root.textSelectionColor" in chat_qml
      and "selectedTextColor: root.textColor" in chat_qml
      and "textSelectionColor:" in chat_qml)

drag_view = QmlChatView(ChatThemeFactory())
drag_view.resize(420, 300)
drag_view.show()
for i in range(20):
    drag_view.add_message(
        sender="Bob", body="message number %d some text to select" % i,
        timestamp="12:04", direction="incoming",
        message_id="drag-%d" % i,
        raw_timestamp="2026-11-22T12:04:%02dZ" % i)
for _ in range(8):
    app.processEvents()
    QtTest.QTest.qWait(25)
drag_view.scroll_to_bottom()
for _ in range(4):
    app.processEvents()
    QtTest.QTest.qWait(25)
drag_root = drag_view.rootObject()


def _walk_quick_items(item):
    yield item
    for child in item.childItems():
        yield from _walk_quick_items(child)


drag_selectors = []
for item in _walk_quick_items(drag_root):
    if item.objectName() == "bodySelect" and item.isVisible():
        point = item.mapToItem(drag_root, QtCore.QPointF(10, 2))
        if 0 <= point.y() < 280:
            drag_selectors.append((point.y(), item))
drag_selectors.sort(key=lambda pair: pair[0])
check("a scrolled QML chat exposes visible body selectors",
      bool(drag_selectors))
drag_primary = []
drag_view._bridge.primarySelectionRequested.connect(drag_primary.append)
if drag_selectors:
    _drag_area = drag_selectors[len(drag_selectors) // 2][1]
    _drag_point = _drag_area.mapToItem(
        drag_root, QtCore.QPointF(10, 2))
    _drag_start = QtCore.QPoint(round(_drag_point.x()),
                                round(_drag_point.y()))
    QtTest.QTest.mousePress(
        drag_view, QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.KeyboardModifier.NoModifier, _drag_start)
    for step in range(1, 6):
        QtTest.QTest.mouseMove(
            drag_view,
            QtCore.QPoint(_drag_start.x() + step * 15,
                          _drag_start.y() + 2), 15)
        for _ in range(2):
            app.processEvents()
            QtTest.QTest.qWait(10)
    QtTest.QTest.mouseRelease(
        drag_view, QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
        QtCore.QPoint(_drag_start.x() + 75, _drag_start.y() + 2))
    for _ in range(3):
        app.processEvents()
        QtTest.QTest.qWait(20)
    _drag_selected = _js_call(drag_root, "selectionText")
    check("real mouse drag selects text in a scrolled QML chat",
          drag_root.property("selectionActive") is True
          and len(_drag_selected) >= 2
          and _drag_selected in "message number some text to select")
    check("real mouse drag publishes the selected PRIMARY text",
          drag_primary and drag_primary[-1] == _drag_selected)
    _visible_body_edit = None
    for item in _walk_quick_items(drag_root):
        if item.objectName() == "bodyEdit" and item.isVisible():
            _visible_body_edit = item
            break
    check("the selected editor uses the explicit highlight colours",
          _visible_body_edit is not None
          and _visible_body_edit.property("selectionColor")
          == drag_root.property("textSelectionColor"))
drag_view.shutdown()
drag_view.deleteLater()
app.processEvents()

print()
if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
print("All QML chat tests passed.")
