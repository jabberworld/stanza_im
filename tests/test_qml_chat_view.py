"""Offscreen tests for the QML chat renderer foundation.

Run with:
    QT_QUICK_BACKEND=software QSG_RHI_BACKEND=software \
    QT_QPA_PLATFORM=offscreen python3 tests/test_qml_chat_view.py
"""
import os
import sys
import tempfile

_SCRATCH = tempfile.mkdtemp(prefix="stanza_qml_chat_")
os.environ["XDG_DATA_HOME"] = os.path.join(_SCRATCH, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QSG_RHI_BACKEND", "software")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6 import QtWidgets

from stanza_im.core.storage import Config
from stanza_im.i18n import load as i18n_load
from stanza_im.ui.chat_themes import ChatThemeFactory
from stanza_im.ui.chat_view_qml import QmlChatView
from stanza_im.ui.chat_widget import ChatWidget
from stanza_im.ui.chat_message_model import MessageListModel

i18n_load("en")
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

FAILURES = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + ": " + name)
    if not cond:
        FAILURES.append(name)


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

view.clear()
check("clear resets the model", view._model.rowCount() == 0)
view.shutdown()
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
check("ChatWidget retractions update the QML row",
      widget.retract_message_by_ref("m1")
      and widget._view._model.row(0)["retracted"] is True)
widget.detach()
widget.close()

model = MessageListModel()
model.append({"ref": "a", "message_id": "a", "body": "one"})
model.append({"ref": "b", "message_id": "b", "body": "two"})
check("the model finds a stable ref",
      model.find_index("b") == 1)
check("the model updates a row by ref",
      model.update_ref("a", {"body": "changed"})
      and model.row(0)["body"] == "changed")

print()
if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
print("All QML chat tests passed.")
