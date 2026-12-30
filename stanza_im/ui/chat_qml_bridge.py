"""Signals/slots exposed to the QML chat delegate."""
from __future__ import annotations

import logging

from PyQt6 import QtCore

logger = logging.getLogger(__name__)


class ChatQmlBridge(QtCore.QObject):
    """Translate QML user actions into the existing ChatView signal API."""

    linkClicked = QtCore.pyqtSignal(str)
    replyRequested = QtCore.pyqtSignal(str, str, str, str)
    mediaSaveRequested = QtCore.pyqtSignal(str)
    mediaCopyRequested = QtCore.pyqtSignal(str)
    mediaOpenRequested = QtCore.pyqtSignal(str, str)
    mediaPrepareRequested = QtCore.pyqtSignal(str)
    shareRequested = QtCore.pyqtSignal(str)
    bookmarkRequested = QtCore.pyqtSignal(str)
    addContactRequested = QtCore.pyqtSignal(str)
    noteRequested = QtCore.pyqtSignal(str)
    copyTextRequested = QtCore.pyqtSignal(str)
    primarySelectionRequested = QtCore.pyqtSignal(str)
    mentionClicked = QtCore.pyqtSignal()
    reactionClicked = QtCore.pyqtSignal()
    jumpClicked = QtCore.pyqtSignal()
    reactionAnchor = QtCore.pyqtSignal(int, int, int, int)
    messageContextRequested = QtCore.pyqtSignal(
        str, str, str, str, str, str, int, int)
    nearTop = QtCore.pyqtSignal()
    bottomReached = QtCore.pyqtSignal()
    dividerPassedRequested = QtCore.pyqtSignal()
    scrollPositionChanged = QtCore.pyqtSignal(float, float, float)
    visibleRefsChanged = QtCore.pyqtSignal(str)
    anchorVisible = QtCore.pyqtSignal(str)
    viewportSettled = QtCore.pyqtSignal()
    settleDebug = QtCore.pyqtSignal(str)
    nearDebug = QtCore.pyqtSignal(str)
    wheelDebug = QtCore.pyqtSignal(str)
    preserveSettled = QtCore.pyqtSignal()
    zoomRequested = QtCore.pyqtSignal(int)
    inlineAudioStateChanged = QtCore.pyqtSignal(str, bool, bool, str)

    @QtCore.pyqtSlot(str)
    def openLink(self, url: str) -> None:
        # Control links are clicked from inside a QML delegate's MouseArea.
        # Deliver them after the current QML event unwinds: a handler may
        # mutate the model (hide the clicked quick-response button, append an
        # outgoing row), which would destroy/recreate delegates while Qt Quick
        # is still dispatching the click.  This matches WebEngine's async
        # scroll-poll relay.
        value = str(url or "")

        def deliver() -> None:
            try:
                self.linkClicked.emit(value)
            except RuntimeError:
                pass

        QtCore.QTimer.singleShot(0, deliver)

    @QtCore.pyqtSlot(str)
    def reply(self, ref: str) -> None:
        self.replyRequested.emit(str(ref or ""), "", "", "")

    @QtCore.pyqtSlot(str)
    def saveMedia(self, url: str) -> None:
        self.mediaSaveRequested.emit(str(url or ""))

    @QtCore.pyqtSlot(str)
    def copyMedia(self, url: str) -> None:
        self.mediaCopyRequested.emit(str(url or ""))

    @QtCore.pyqtSlot(str, str)
    def openMedia(self, url: str, kind: str) -> None:
        self.mediaOpenRequested.emit(str(url or ""), str(kind or ""))

    @QtCore.pyqtSlot(str)
    def prepareMedia(self, url: str) -> None:
        """Resolve a QML inline video to a local cache file asynchronously."""
        value = str(url or "")

        def deliver() -> None:
            try:
                self.mediaPrepareRequested.emit(value)
            except RuntimeError:
                pass

        QtCore.QTimer.singleShot(0, deliver)

    @QtCore.pyqtSlot(str)
    def shareText(self, content: str) -> None:
        self.shareRequested.emit(str(content or ""))

    @QtCore.pyqtSlot(str)
    def bookmark(self, jid: str) -> None:
        self.bookmarkRequested.emit(str(jid or ""))

    @QtCore.pyqtSlot(str)
    def addContact(self, jid: str) -> None:
        self.addContactRequested.emit(str(jid or ""))

    @QtCore.pyqtSlot(str)
    def note(self, content: str) -> None:
        self.noteRequested.emit(str(content or ""))

    @QtCore.pyqtSlot(str)
    def copyText(self, text: str) -> None:
        self.copyTextRequested.emit(str(text or ""))

    @QtCore.pyqtSlot(str)
    def primarySelection(self, text: str) -> None:
        """Publish the Linux PRIMARY selection after a mouse drag."""
        self.primarySelectionRequested.emit(str(text or ""))

    @QtCore.pyqtSlot()
    def mention(self) -> None:
        logger.debug("QMLBRIDGE[mention] clicked")
        self.mentionClicked.emit()

    @QtCore.pyqtSlot()
    def reaction(self) -> None:
        self.reactionClicked.emit()

    @QtCore.pyqtSlot()
    def jumpClickedRequest(self) -> None:
        self.jumpClicked.emit()

    @QtCore.pyqtSlot(int, int, int, int)
    def reactionBox(self, x: int, y: int, w: int, h: int) -> None:
        self.reactionAnchor.emit(int(x), int(y), int(w), int(h))

    @QtCore.pyqtSlot(str, str, str, str, str, str, int, int)
    def messageContext(self, ref: str, sender: str, time: str, body: str,
                       media_url: str, link_url: str, x: int,
                       y: int) -> None:
        # Opening a QMenu runs a nested event loop.  Calling menu.exec() from
        # inside the QML onClicked/onPressed handler lets delegates be destroyed
        # while that handler is still on the stack, which Qt treats as fatal.
        # Deliver the request after the QML event has unwound.
        values = (
            str(ref or ""), str(sender or ""), str(time or ""),
            str(body or ""), str(media_url or ""), str(link_url or ""),
            int(x), int(y),
        )

        def deliver() -> None:
            try:
                self.messageContextRequested.emit(*values)
            except RuntimeError:
                pass

        QtCore.QTimer.singleShot(0, deliver)

    @QtCore.pyqtSlot()
    def nearTopReached(self) -> None:
        self.nearTop.emit()

    @QtCore.pyqtSlot()
    def atBottom(self) -> None:
        self.bottomReached.emit()

    @QtCore.pyqtSlot()
    def dividerPassed(self) -> None:
        self.dividerPassedRequested.emit()

    @QtCore.pyqtSlot(float, float, float)
    def scrollState(self, content_y: float, content_height: float,
                    view_height: float) -> None:
        self.scrollPositionChanged.emit(float(content_y),
                                        float(content_height),
                                        float(view_height))

    @QtCore.pyqtSlot(str)
    def visibleRefs(self, refs_json: str) -> None:
        self.visibleRefsChanged.emit(str(refs_json or "[]"))

    @QtCore.pyqtSlot(str)
    def anchorBecameVisible(self, ref: str) -> None:
        self.anchorVisible.emit(str(ref or ""))

    @QtCore.pyqtSlot(str)
    def settleLog(self, text: str) -> None:
        self.settleDebug.emit(str(text or ""))

    @QtCore.pyqtSlot(str)
    def nearLog(self, text: str) -> None:
        self.nearDebug.emit(str(text or ""))

    @QtCore.pyqtSlot(str)
    def wheelLog(self, text: str) -> None:
        self.wheelDebug.emit(str(text or ""))

    @QtCore.pyqtSlot()
    def preserveDone(self) -> None:
        self.preserveSettled.emit()

    @QtCore.pyqtSlot()
    def settled(self) -> None:
        self.viewportSettled.emit()

    @QtCore.pyqtSlot(int)
    def zoomStep(self, direction: int) -> None:
        self.zoomRequested.emit(int(direction))

    @QtCore.pyqtSlot(str, bool, bool, str)
    def inlineAudioState(self, owner: str, active: bool, playing: bool,
                         url: str) -> None:
        self.inlineAudioStateChanged.emit(
            str(owner or ""), bool(active), bool(playing), str(url or ""))


__all__ = ["ChatQmlBridge"]
