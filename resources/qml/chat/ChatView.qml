import QtQuick 2.15
import QtQuick.Controls 2.15

Rectangle {
    id: root
    color: backgroundColor

    property color backgroundColor: "#ffffff"
    property color textColor: "#333333"
    property color mutedColor: "#888888"
    property color incomingColor: "#333333"
    property color outgoingColor: "#0066cc"
    property color statusColor: "#888888"
    property color highlightColor: "#e53935"
    property color unreadColor: "#dbeafe"
    property string fontFamily: ""
    property int fontSize: 16
    property string bodyFontFamily: fontFamily
    property int bodyFontSize: fontSize
    property string senderFontFamily: "Helvetica"
    property int senderFontSize: 11
    property string timeFontFamily: "Helvetica"
    property int timeFontSize: 9
    property string emojiFontFamily: ""
    property int avatarRadius: 20
    property bool notesEnabled: false
    property bool debugImages: false
    property bool mentionSenders: false
    property int unseenCount: 0
    property int mentionCount: 0
    property int reactionCount: 0
    property string unreadLabel: "Unread messages"
    property string highlightRef: ""
    property string typingText: ""
    property bool scrollSuspended: false
    property bool anchorRestorePending: false
    property bool bottomLocked: false
    property real scrollFraction: list.contentHeight > list.height
        ? Math.max(0, Math.min(1, list.contentY /
            Math.max(1, list.contentHeight - list.height))) : 1
    property bool _stickBottom: false
    property bool atBottom: _stickBottom || list.atYEnd
        || list.contentHeight <= list.height
        || (list.contentY + list.height >= list.contentHeight - 2)
    property bool scrolledUp: !atBottom
    property int firstVisibleIndex: list.indexAt(1, list.contentY)

    property bool _nearTopHit: false
    property bool _bottomHit: false
    property bool _programmatic: false
    property bool _pinning: false
    property real _lastContentY: 0
    property int _preserveToken: 0
    property int _jumpToken: 0
    property string _lastVisibleJson: ""
    property bool selectionActive: false
    property int selectionAnchorIndex: -1
    property int selectionAnchorPos: 0
    property int selectionFocusIndex: -1
    property int selectionFocusPos: 0
    property bool selectionMoved: false
    property int selectionPendingIndex: -1
    property real selectionPendingX: 0
    property real selectionPendingY: 0
    property int listCount: list ? list.count : 0
    property real listContentHeight: list ? list.contentHeight : 0
    property int cacheBufferPx: list ? list.cacheBuffer : 0
    property bool reuseItemsEnabled: list ? list.reuseItems : false
    property color actionBgColor: "#ececec"
    property color actionHoverColor: "#d5d5d5"
    property color actionFgColor: "#555555"
    property int actionFontSize: 10
    property int actionWidth: 17
    property int actionHeight: 14
    property int actionBarHeight: 16
    property int actionSlotWidth: 95
    property color separatorColor: "#cccccc"
    property bool selectionDragging: false
    property int fabSize: 48
    property string actionReactLabel: "React"
    property string actionReplyLabel: "Reply"
    property string actionEditLabel: "Edit"
    property string actionDeleteLabel: "Delete"
    property string actionModerateLabel: "Moderation"
    property string actionMenuLabel: "Menu"

    function _pinBottom() {
        if (!root._stickBottom || list.count === 0)
            return
        root._pinning = true
        list.positionViewAtEnd()
        if (list.contentHeight > list.height)
            list.contentY = list.contentHeight - list.height
        Qt.callLater(function() { root._pinning = false })
    }

    function scrollToBottom() {
        if (list.count === 0)
            return
        root._preserveToken += 1
        root._jumpToken += 1
        root._stickBottom = true
        root._programmatic = true
        list.forceLayout()
        root._pinBottom()
        Qt.callLater(function() {
            list.forceLayout()
            root._pinBottom()
            root._programmatic = false
            root.sendVisibleRefsNow()
        })
    }

    function scrollToFraction(fraction) {
        root._preserveToken += 1
        root._stickBottom = false
        var f = Math.max(0, Math.min(1, Number(fraction) || 0))
        list.contentY = f * Math.max(0, list.contentHeight - list.height)
    }

    function preserveAfterPrepend(count, firstIndex) {
        var target = Math.max(0, Number(firstIndex) + Number(count))
        var token = ++root._preserveToken
        Qt.callLater(function() {
            if (token !== root._preserveToken)
                return
            list.positionViewAtIndex(target, ListView.Beginning)
        })
    }

    function scrollToIndex(index, center) {
        root._preserveToken += 1
        root._jumpToken += 1
        root._stickBottom = false
        var i = Number(index)
        if (isNaN(i) || i < 0)
            return
        if (i >= list.count) {
            root.scrollToBottom()
            return
        }
        var token = root._jumpToken
        list.forceLayout()
        list.positionViewAtIndex(i, center ? ListView.Center : ListView.Beginning)
        Qt.callLater(function() {
            if (token !== root._jumpToken)
                return
            list.forceLayout()
            list.positionViewAtIndex(
                i, center ? ListView.Center : ListView.Beginning)
            root.sendVisibleRefsNow()
        })
    }

    function _collectVisibleRefs() {
        var refs = []
        var first = list.indexAt(1, list.contentY)
        if (first < 0)
            first = 0
        for (var i = first; i < list.count; i++) {
            var item = list.itemAtIndex(i)
            if (!item)
                continue
            var top = item.y
            if (top >= list.contentY + list.height)
                break
            if (top + item.height > list.contentY)
                refs.push(chatModel.refAt(i))
        }
        return refs
    }

    function sendVisibleRefs() {
        visibleTimer.restart()
    }

    function sendVisibleRefsNow() {
        visibleTimer.stop()
        var refs = _collectVisibleRefs()
        var encoded = JSON.stringify(refs)
        if (encoded !== root._lastVisibleJson || root.anchorRestorePending) {
            root._lastVisibleJson = encoded
            chatBridge.visibleRefs(encoded)
        }
    }

    function _mediaThumb(media) {
        if (!media)
            return ""
        return media.thumbnailFile || media.thumbnail || ""
    }

    function _logImageError(tag, src) {
        if (!root.debugImages)
            return
        var value = String(src || "")
        console.log("QMLIMG[" + tag + "] error len=" + value.length
                    + " src=" + value.slice(0, 120))
    }

    function _textLength(index) {
        var item = list.itemAtIndex(index)
        if (item && item.bodyEditor)
            return item.bodyEditor.length
        return String(chatModel.displayTextAt(index)).length
    }

    function _selectionBounds() {
        var firstIndex = root.selectionAnchorIndex
        var firstPos = root.selectionAnchorPos
        var lastIndex = root.selectionFocusIndex
        var lastPos = root.selectionFocusPos
        if (lastIndex < firstIndex
                || (lastIndex === firstIndex && lastPos < firstPos)) {
            var swapIndex = firstIndex
            var swapPos = firstPos
            firstIndex = lastIndex
            firstPos = lastPos
            lastIndex = swapIndex
            lastPos = swapPos
        }
        return { firstIndex: firstIndex, firstPos: firstPos,
                 lastIndex: lastIndex, lastPos: lastPos }
    }

    function _rangeForRow(index) {
        if (!root.selectionActive)
            return null
        var bounds = root._selectionBounds()
        if (index < bounds.firstIndex || index > bounds.lastIndex)
            return null
        var length = root._textLength(index)
        var start = index === bounds.firstIndex ? bounds.firstPos : 0
        var end = index === bounds.lastIndex ? bounds.lastPos : length
        if (start > end) {
            var swap = start
            start = end
            end = swap
        }
        return [Math.max(0, start), Math.min(length, end)]
    }

    function applySelectionToRow(item, index) {
        if (!item || !item.bodyEditor)
            return
        var range = root._rangeForRow(index)
        if (!range || range[1] <= range[0]) {
            item.bodyEditor.deselect()
            return
        }
        item.bodyEditor.select(range[0], range[1])
    }

    function applyVisibleSelection() {
        if (!root.selectionActive)
            return
        for (var i = 0; i < list.count; i++) {
            var item = list.itemAtIndex(i)
            if (item)
                root.applySelectionToRow(item, i)
        }
    }

    function clearSelection() {
        for (var i = 0; i < list.count; i++) {
            var item = list.itemAtIndex(i)
            if (item && item.bodyEditor)
                item.bodyEditor.deselect()
        }
        root.selectionActive = false
        root.selectionMoved = false
        root.selectionAnchorIndex = -1
        root.selectionFocusIndex = -1
        root.selectionAnchorPos = 0
        root.selectionFocusPos = 0
        root.selectionPendingIndex = -1
    }

    function prepareSelection(index, x, y) {
        root.clearSelection()
        root.selectionPendingIndex = index
        root.selectionPendingX = x
        root.selectionPendingY = y
        root.selectionActive = true
    }

    function beginSelection(index, editor, x, y) {
        root.clearSelection()
        root.selectionActive = true
        root.selectionAnchorIndex = index
        root.selectionFocusIndex = index
        var pos = Math.max(0, Math.min(editor.length, editor.positionAt(x, y)))
        root.selectionAnchorPos = pos
        root.selectionFocusPos = pos
        root.selectionMoved = false
        root.selectionPendingIndex = -1
    }

    function updateSelectionAt(x, y) {
        if (!root.selectionActive)
            return
        var index = list.indexAt(x, y)
        if (index < 0) {
            if (y < 0)
                index = 0
            else if (y > list.contentHeight)
                index = list.count - 1
            else
                return
        }
        if (index < 0 || index >= list.count)
            return
        var item = list.itemAtIndex(index)
        var pos = 0
        if (item && item.bodyEditor) {
            var local = item.bodyEditor.mapFromItem(list.contentItem, x, y)
            pos = Math.max(0, Math.min(item.bodyEditor.length,
                item.bodyEditor.positionAt(local.x, local.y)))
        } else {
            pos = y < 0 ? 0 : root._textLength(index)
        }
        root.selectionFocusIndex = index
        root.selectionFocusPos = pos
        root.selectionMoved = root.selectionMoved
            || index !== root.selectionAnchorIndex
            || pos !== root.selectionAnchorPos
        root.applyVisibleSelection()
    }

    function selectRange(firstIndex, firstPos, lastIndex, lastPos) {
        root.clearSelection()
        root.selectionActive = true
        root.selectionAnchorIndex = firstIndex
        root.selectionAnchorPos = firstPos
        root.selectionFocusIndex = lastIndex
        root.selectionFocusPos = lastPos
        root.selectionMoved = firstIndex !== lastIndex
            || firstPos !== lastPos
        root.applyVisibleSelection()
    }

    function endSelection(editor, x, y) {
        if (!root.selectionActive)
            return
        if (!root.selectionMoved) {
            var link = editor.linkAt(x, y) || ""
            root.clearSelection()
            if (link)
                chatBridge.openLink(link)
            return
        }
        root.applyVisibleSelection()
    }

    function selectionText() {
        if (!root.selectionActive)
            return ""
        var bounds = root._selectionBounds()
        var parts = []
        for (var i = bounds.firstIndex; i <= bounds.lastIndex; i++) {
            var range = root._rangeForRow(i)
            if (!range || range[1] <= range[0])
                continue
            var item = list.itemAtIndex(i)
            var value = ""
            if (item && item.bodyEditor)
                value = item.bodyEditor.getText(range[0], range[1])
            else
                value = String(chatModel.displayTextAt(i))
                    .substring(range[0], range[1])
            if (value)
                parts.push(value)
        }
        return parts.join("\n")
    }

    function pauseMedia() {
        for (var i = 0; i < list.count; i++) {
            var item = list.itemAtIndex(i)
            if (item && item.pauseMedia)
                item.pauseMedia()
        }
    }

    function setScrollSuspended(value) {
        root.scrollSuspended = !!value
        if (root.scrollSuspended)
            root._bottomHit = false
    }

    function setAnchorRestorePending(value) {
        root.anchorRestorePending = !!value
        if (root.anchorRestorePending) {
            root.bottomLocked = true
            root._bottomHit = false
        }
    }

    function releaseBottomLock() {
        root.bottomLocked = false
    }

    Timer {
        id: visibleTimer
        interval: 80
        repeat: false
        onTriggered: root.sendVisibleRefsNow()
    }

    ListView {
        id: list
        anchors.fill: parent
        anchors.margins: 2
        anchors.rightMargin: 14
        clip: true
        cacheBuffer: 10000
        reuseItems: false
        interactive: false
        model: chatModel
        spacing: 1
        boundsBehavior: Flickable.StopAtBounds

        ScrollBar.vertical: ScrollBar {
            id: verticalScrollBar
            orientation: Qt.Vertical
            active: true
            policy: list.contentHeight > list.height
                ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff
            width: 10
            z: 5
        }

        WheelHandler {
            acceptedDevices: PointerDevice.Mouse
            onWheel: function(event) {
                if (!event.angleDelta.y)
                    return
                var maxY = Math.max(0, list.contentHeight - list.height)
                list.contentY = Math.max(0, Math.min(
                    maxY, list.contentY - event.angleDelta.y * 2.0))
                event.accepted = true
            }
        }

        delegate: Item {
            id: row
            width: list.width
            height: content.implicitHeight + 8
            property var quickData: model.quickResponse
            property bool quickActive: model.quickResponseActive
            property string quickRef: model.quickResponseRef || ""
            property string stableRef: model.replyAbleId || model.ref || ""
            property var reactionsData: model.reactions || []
            property var bodyEditor: bodyEditLoader.item
            property alias bodyMouse: bodySelect

            function pauseMedia() {
                if (inlineMedia.item && inlineMedia.item.pause)
                    inlineMedia.item.pause()
            }

            Component.onCompleted: root.applySelectionToRow(row, index)

            Rectangle {
                anchors.fill: parent
                color: model.unreadMarker ? root.unreadColor
                    : (root.highlightRef && model.ref === root.highlightRef
                        ? "#fff3cd" : "transparent")
                opacity: (model.unreadMarker || (root.highlightRef
                    && model.ref === root.highlightRef)) ? 0.55 : 0
            }

            Rectangle {
                anchors.top: parent.top
                width: parent.width
                height: 1
                color: root.separatorColor
                opacity: 0.5
                visible: model.kind !== "status"
                    && !model.unreadMarker
            }

            HoverHandler {
                id: rowHover
                acceptedDevices: PointerDevice.Mouse
            }

            MouseArea {
                anchors.fill: parent
                acceptedButtons: Qt.RightButton
                onClicked: {
                    var p = mapToGlobal(mouse.x, mouse.y)
                    var editor = row.bodyEditor || bodyText
                    var local = editor.mapFromItem(row, mouse.x, mouse.y)
                    var link = editor.linkAt(local.x, local.y) || ""
                    chatBridge.messageContext(
                        model.replyAbleId || model.ref || "",
                        model.sender || "", model.time || "",
                        root.selectionText() || model.body || "",
                        model.media && model.media.url
                            ? model.media.url : "",
                        link, p.x, p.y)
                }
            }

            Column {
                id: content
                x: 6
                y: 4
                width: Math.max(20, parent.width - 12)
                spacing: 2

                Text {
                    visible: model.kind === "status" || model.unreadMarker
                    width: parent.width
                    text: model.unreadMarker
                        ? root.unreadLabel
                        : (model.kind === "status" ? model.bodyHtml : "")
                    color: root.mutedColor
                    font.family: root.bodyFontFamily
                    font.pixelSize: Math.max(9, root.senderFontSize)
                    font.italic: true
                    wrapMode: Text.Wrap
                    textFormat: Text.RichText
                    onLinkActivated: function(link) {
                        chatBridge.openLink(link)
                    }
                }

                Row {
                    visible: model.kind !== "status" && !model.unreadMarker
                    width: parent.width
                    spacing: 6

                    Image {
                        id: avatar
                        width: 24
                        height: 24
                        visible: !!model.avatar
                        source: model.avatar || ""
                        asynchronous: true
                        fillMode: Image.PreserveAspectFit
                        onStatusChanged: if (status === Image.Error)
                            root._logImageError("avatar", source)
                    }

                    Column {
                        width: Math.max(20, parent.width - (avatar.visible ? 30 : 0))
                        spacing: 1

                        Row {
                            id: headerRow
                            width: parent.width
                            spacing: 5
                            Text {
                                id: senderText
                                text: model.sender || ""
                                color: model.outgoing
                                    ? root.outgoingColor
                                    : (model.senderColor || root.incomingColor)
                                font.family: root.senderFontFamily
                                font.pixelSize: Math.max(9, root.senderFontSize)
                                font.bold: true
                                elide: Text.ElideRight
                                width: Math.max(20, headerRow.width
                                    - timeText.width - 6
                                    - messageActions.width - 8)
                                MouseArea {
                                    width: Math.min(senderText.contentWidth,
                                        senderText.width)
                                    height: senderText.height
                                    enabled: root.mentionSenders && !model.outgoing
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: chatBridge.openLink(
                                        "stanza:mention:" + encodeURIComponent(
                                            model.sender || ""))
                                }
                            }
                            Rectangle {
                                id: messageActions
                                opacity: (rowHover.hovered
                                    && !model.unreadMarker
                                    && model.kind !== "status") ? 1 : 0
                                enabled: opacity > 0
                                width: root.actionSlotWidth
                                height: root.actionBarHeight
                                radius: 4
                                color: root.actionBgColor
                                z: 2

                                Row {
                                    id: actionsRow
                                    anchors.centerIn: parent
                                    spacing: 1

                                    Item {
                                        id: reactAction
                                        width: root.actionWidth
                                        height: root.actionHeight
                                        Rectangle {
                                            anchors.fill: parent
                                            radius: 3
                                            color: reactMouse.containsMouse
                                                ? root.actionHoverColor
                                                : "transparent"
                                        }
                                        Text {
                                            anchors.centerIn: parent
                                            text: "🙂"
                                            font.family: root.emojiFontFamily
                                            font.pixelSize: root.actionFontSize
                                            color: root.actionFgColor
                                        }
                                        MouseArea {
                                            id: reactMouse
                                            anchors.fill: parent
                                            hoverEnabled: true
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: chatBridge.openLink(
                                                "stanza:react:"
                                                + encodeURIComponent(
                                                    model.replyAbleId
                                                    || model.ref))
                                        }
                                        ToolTip {
                                            visible: reactMouse.containsMouse
                                            text: root.actionReactLabel
                                        }
                                    }

                                    Item {
                                        id: replyAction
                                        width: root.actionWidth
                                        height: root.actionHeight
                                        Rectangle {
                                            anchors.fill: parent
                                            radius: 3
                                            color: replyMouse.containsMouse
                                                ? root.actionHoverColor
                                                : "transparent"
                                        }
                                        Text {
                                            anchors.centerIn: parent
                                            text: "↰"
                                            font.family: root.bodyFontFamily
                                            font.pixelSize: root.actionFontSize
                                            color: root.actionFgColor
                                        }
                                        MouseArea {
                                            id: replyMouse
                                            anchors.fill: parent
                                            hoverEnabled: true
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: chatBridge.openLink(
                                                "stanza:reply:"
                                                + encodeURIComponent(
                                                    model.replyAbleId
                                                    || model.ref) + "//"
                                                + encodeURIComponent(
                                                    model.sender || "") + "/"
                                                + encodeURIComponent(
                                                    model.body || ""))
                                        }
                                        ToolTip {
                                            visible: replyMouse.containsMouse
                                            text: root.actionReplyLabel
                                        }
                                    }

                                    Item {
                                        id: editAction
                                        visible: model.outgoing
                                        width: root.actionWidth
                                        height: root.actionHeight
                                        Rectangle {
                                            anchors.fill: parent
                                            radius: 3
                                            color: editMouse.containsMouse
                                                ? root.actionHoverColor
                                                : "transparent"
                                        }
                                        Text {
                                            anchors.centerIn: parent
                                            text: "✎"
                                            font.family: root.bodyFontFamily
                                            font.pixelSize: root.actionFontSize
                                            color: root.actionFgColor
                                        }
                                        MouseArea {
                                            id: editMouse
                                            anchors.fill: parent
                                            hoverEnabled: true
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: chatBridge.openLink(
                                                "stanza:edit:"
                                                + encodeURIComponent(
                                                    model.replyAbleId
                                                    || model.ref))
                                        }
                                        ToolTip {
                                            visible: editMouse.containsMouse
                                            text: root.actionEditLabel
                                        }
                                    }

                                    Item {
                                        id: deleteAction
                                        visible: model.outgoing
                                            || model.moderatable
                                        width: root.actionWidth
                                        height: root.actionHeight
                                        Rectangle {
                                            anchors.fill: parent
                                            radius: 3
                                            color: deleteMouse.containsMouse
                                                ? root.actionHoverColor
                                                : "transparent"
                                        }
                                        Text {
                                            anchors.centerIn: parent
                                            text: "✕"
                                            font.family: root.bodyFontFamily
                                            font.pixelSize: root.actionFontSize
                                            color: root.actionFgColor
                                        }
                                        MouseArea {
                                            id: deleteMouse
                                            anchors.fill: parent
                                            hoverEnabled: true
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: chatBridge.openLink(
                                                model.outgoing
                                                    ? "stanza:delete:"
                                                        + encodeURIComponent(
                                                            model.replyAbleId
                                                            || model.ref)
                                                    : "stanza:moderate:"
                                                        + encodeURIComponent(
                                                            model.replyAbleId
                                                            || model.ref))
                                        }
                                        ToolTip {
                                            visible: deleteMouse.containsMouse
                                            text: model.outgoing
                                                ? root.actionDeleteLabel
                                                : root.actionModerateLabel
                                        }
                                    }

                                    Item {
                                        id: menuAction
                                        width: root.actionWidth
                                        height: root.actionHeight
                                        Rectangle {
                                            anchors.fill: parent
                                            radius: 3
                                            color: menuMouse.containsMouse
                                                ? root.actionHoverColor
                                                : "transparent"
                                        }
                                        Text {
                                            anchors.centerIn: parent
                                            text: "..."
                                            font.family: root.bodyFontFamily
                                            font.pixelSize: root.actionFontSize
                                            color: root.actionFgColor
                                        }
                                        MouseArea {
                                            id: menuMouse
                                            anchors.fill: parent
                                            hoverEnabled: true
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: {
                                                var p = mapToGlobal(
                                                    mouse.x, mouse.y)
                                                chatBridge.messageContext(
                                                    model.replyAbleId
                                                        || model.ref || "",
                                                    model.sender || "",
                                                    model.time || "",
                                                    root.selectionText()
                                                        || model.body || "",
                                                    model.media
                                                        && model.media.url
                                                        ? model.media.url : "",
                                                    "", p.x, p.y)
                                            }
                                        }
                                        ToolTip {
                                            visible: menuMouse.containsMouse
                                            text: root.actionMenuLabel
                                        }
                                    }
                                }
                            }
                            Text {
                                id: timeText
                                text: model.time || ""
                                color: root.mutedColor
                                font.family: root.timeFontFamily
                                font.pixelSize: Math.max(8, root.timeFontSize)
                            }
                        }

                        Text {
                            width: parent.width
                            visible: !!(model.replyQuote
                                && (model.replyQuote.snippet || model.replyQuote.sender))
                            text: model.replyQuote
                                ? ("↰ " + (model.replyQuote.sender || "") +
                                   (model.replyQuote.snippet
                                    ? ": " + model.replyQuote.snippet : ""))
                                : ""
                            color: root.mutedColor
                            font.family: root.timeFontFamily
                            font.pixelSize: Math.max(8, root.timeFontSize)
                            wrapMode: Text.Wrap
                            elide: Text.ElideRight
                            maximumLineCount: 2
                        }

                        Item {
                            id: bodyBox
                            width: parent.width
                            height: Math.max(1, bodyText.implicitHeight)

                            Text {
                                id: bodyText
                                objectName: "bodyText"
                                width: parent.width
                                visible: !bodyEditLoader.visible
                                text: model.displayHtml || model.bodyHtml || ""
                                color: root.textColor
                                font.family: root.bodyFontFamily
                                font.pixelSize: root.bodyFontSize
                                font.italic: model.kind === "action"
                                wrapMode: Text.Wrap
                                textFormat: Text.RichText
                                onLinkActivated: function(link) {
                                    chatBridge.openLink(link)
                                }
                            }

                            Component {
                                id: bodyEditComponent
                                TextEdit {
                                    id: bodyEdit
                                    objectName: "bodyEdit"
                                    readOnly: true
                                    selectByMouse: false
                                    persistentSelection: true
                                    activeFocusOnPress: false
                                    cursorVisible: false
                                    wrapMode: TextEdit.Wrap
                                    textFormat: TextEdit.RichText
                                    onLinkActivated: function(link) {
                                        chatBridge.openLink(link)
                                    }
                                }
                            }

                            Loader {
                                id: bodyEditLoader
                                width: parent.width
                                height: bodyBox.height
                                active: root.selectionActive
                                    && (root._rangeForRow(index) !== null
                                        || root.selectionPendingIndex === index)
                                sourceComponent: bodyEditComponent
                                visible: status === Loader.Ready
                                onLoaded: {
                                    item.width = bodyBox.width
                                    item.height = bodyBox.height
                                    item.text = model.displayHtml
                                        || model.bodyHtml || ""
                                    item.color = root.textColor
                                    item.font.family = root.bodyFontFamily
                                    item.font.pixelSize = root.bodyFontSize
                                    item.font.italic = model.kind === "action"
                                    if (root.selectionPendingIndex === index) {
                                        root.beginSelection(index, item,
                                            root.selectionPendingX,
                                            root.selectionPendingY)
                                    } else {
                                        root.applySelectionToRow(item, index)
                                    }
                                }
                            }

                            MouseArea {
                                id: bodySelect
                                objectName: "bodySelect"
                                anchors.fill: parent
                                acceptedButtons: Qt.LeftButton
                                    | Qt.RightButton
                                hoverEnabled: true
                                preventStealing: true
                                cursorShape: Qt.IBeamCursor
                                onPressed: function(mouse) {
                                    mouse.accepted = true
                                    if (mouse.button === Qt.LeftButton)
                                        root.selectionDragging = true
                                    if (mouse.button === Qt.RightButton) {
                                        var p = mapToGlobal(mouse.x, mouse.y)
                                        var editor = row.bodyEditor || bodyText
                                        var local = editor.mapFromItem(row,
                                            mouse.x, mouse.y)
                                        var link = editor.linkAt(local.x,
                                            local.y) || ""
                                        chatBridge.messageContext(
                                            model.replyAbleId
                                                || model.ref || "",
                                            model.sender || "",
                                            model.time || "",
                                            root.selectionText()
                                                || model.body || "",
                                            model.media
                                                && model.media.url
                                                ? model.media.url : "",
                                            link, p.x, p.y)
                                        return
                                    }
                                    root.prepareSelection(index,
                                        mouse.x, mouse.y)
                                }
                                onPositionChanged: function(mouse) {
                                    if (!pressed || !(mouse.buttons
                                            & Qt.LeftButton))
                                        return
                                    var contentPoint = mapToItem(
                                        list.contentItem,
                                        mouse.x, mouse.y)
                                    var viewPoint = mapToItem(
                                        list, mouse.x, mouse.y)
                                    if (viewPoint.y < -1) {
                                        list.contentY = Math.max(
                                            0, list.contentY - 18)
                                    } else if (viewPoint.y > list.height + 1) {
                                        list.contentY = Math.min(
                                            Math.max(0, list.contentHeight
                                                - list.height),
                                            list.contentY + 18)
                                    }
                                    root.updateSelectionAt(
                                        contentPoint.x, contentPoint.y)
                                }
                                onReleased: function(mouse) {
                                    root.selectionDragging = false
                                    if (mouse.button === Qt.LeftButton)
                                        root.endSelection(row.bodyEditor
                                            || bodyText, mouse.x, mouse.y)
                                }
                                onCanceled: {
                                    root.selectionDragging = false
                                }
                            }
                        }

                        Flow {
                            width: parent.width
                            spacing: 4
                            visible: row.reactionsData.length > 0
                            Repeater {
                                model: row.reactionsData
                                delegate: Rectangle {
                                    height: 20
                                    radius: 10
                                    width: chipText.implicitWidth + 10
                                    color: modelData.mine
                                        ? "#dbeafe" : "#f0f0f0"
                                    Text {
                                        id: chipText
                                        anchors.centerIn: parent
                                        text: modelData.emoji +
                                            (modelData.count > 1
                                                ? " " + modelData.count : "")
                                        font.family: root.emojiFontFamily
                                        font.pixelSize: Math.max(9,
                                            root.senderFontSize)
                                    }
                                    MouseArea {
                                        anchors.fill: parent
                                        onClicked: {
                                            var ref = encodeURIComponent(
                                                row.stableRef || "")
                                            var emoji = encodeURIComponent(
                                                modelData.emoji || "")
                                            chatBridge.openLink(
                                                modelData.mine
                                                    ? "stanza:unreact:" + ref +
                                                      "/" + emoji
                                                    : "stanza:react-like:" + ref +
                                                      "/" + emoji)
                                        }
                                    }
                                }
                            }
                        }

                        Flow {
                            width: parent.width
                            spacing: 6
                            visible: !!(row.quickData
                                && (row.quickData.responses
                                    || row.quickData.actions))

                            Repeater {
                                model: (row.quickActive
                                    && row.quickData
                                    && row.quickData.responses)
                                    ? row.quickData.responses : []
                                delegate: Rectangle {
                                    height: 24; radius: 4
                                    width: quickText.implicitWidth + 12
                                    color: "#e8f0fe"
                                    Text { id: quickText; anchors.centerIn: parent
                                        text: modelData.label || modelData.value
                                        color: "#1a73e8"; font.pixelSize: 11 }
                                    MouseArea { anchors.fill: parent
                                        onClicked: chatBridge.openLink(
                                            "stanza:quick:response/" +
                                            encodeURIComponent(
                                                row.quickRef || "") +
                                            "/" + encodeURIComponent(
                                                modelData.value || "") + "/" +
                                            encodeURIComponent(
                                                modelData.lang || "")) }
                                }
                            }

                            Repeater {
                                model: row.quickData
                                    ? (row.quickData.actions || []) : []
                                delegate: Rectangle {
                                    height: 24; radius: 4
                                    width: quickActionText.implicitWidth + 12
                                    color: "#f1f3f4"
                                    Text { id: quickActionText
                                        anchors.centerIn: parent
                                        text: modelData.label || modelData.id
                                        color: "#3c4043"; font.pixelSize: 11 }
                                    MouseArea { anchors.fill: parent
                                        onClicked: chatBridge.openLink(
                                            "stanza:quick:action/" +
                                            encodeURIComponent(
                                                row.quickRef || "") +
                                            "/" + encodeURIComponent(
                                                modelData.id || "")) }
                                }
                            }
                        }

                        Loader {
                            id: inlineMedia
                            active: !!(model.media && model.media.url
                                && (model.media.kind === "video"
                                    || model.media.kind === "audio"))
                            source: "InlineMedia.qml"
                            visible: status === Loader.Ready
                            onLoaded: {
                                item.mediaUrl = model.media.url
                                item.mediaKind = model.media.kind
                                item.poster = root._mediaThumb(model.media)
                                item.debugImages = root.debugImages
                                item.maxWidth = Math.min(root.width - 50, 260)
                                item.maxHeight = Math.min(root.height - 80, 260)
                            }
                        }
                        Binding {
                            target: inlineMedia.item
                            property: "poster"
                            value: root._mediaThumb(model.media)
                            when: inlineMedia.status === Loader.Ready
                        }

                        Image {
                            visible: !!(model.media
                                && root._mediaThumb(model.media)
                                && model.media.kind !== "video"
                                && model.media.kind !== "audio")
                            width: Math.min(root.width - 50, 260)
                            height: Math.min(root.height - 80, 260)
                            source: root._mediaThumb(model.media)
                            fillMode: Image.PreserveAspectFit
                            asynchronous: true
                            onStatusChanged: if (status === Image.Error)
                                root._logImageError("media", source)
                            MouseArea {
                                anchors.fill: parent
                                onClicked: chatBridge.openMedia(
                                    model.media.url || "", "image")
                            }
                        }

                        Text {
                            visible: !!(model.media && model.media.url
                                && (!root._mediaThumb(model.media)
                                    || ((model.media.kind === "video"
                                         || model.media.kind === "audio")
                                        && inlineMedia.status !== Loader.Ready)))
                            width: parent.width
                            text: model.media
                                ? ("📎 " + (model.media.name
                                    || model.media.url || "")) : ""
                            color: root.mutedColor
                            font.family: root.timeFontFamily
                            font.pixelSize: Math.max(8, root.timeFontSize)
                            elide: Text.ElideRight
                            MouseArea {
                                anchors.fill: parent
                                onClicked: chatBridge.openMedia(
                                    model.media.url || "",
                                    model.media.kind || "file")
                            }
                        }
                    }
                }
            }

        }

        onMovementStarted: {
            if (!root._programmatic && !root._pinning)
                root._stickBottom = false
        }
        onFlickStarted: {
            if (!root._programmatic && !root._pinning)
                root._stickBottom = false
        }

        onContentHeightChanged: {
            if (root._stickBottom)
                Qt.callLater(root._pinBottom)
            if (root.selectionActive)
                root.applyVisibleSelection()
            root.sendVisibleRefs()
        }
        onCountChanged: {
            if (root.selectionActive)
                root.applyVisibleSelection()
            root.sendVisibleRefs()
        }

        onContentYChanged: {
            if (root._programmatic || root._pinning)
                return
            var realBottom = list.atYEnd
                || list.contentHeight <= list.height
                || (contentY + list.height >= list.contentHeight - 2)
            if (contentY < root._lastContentY)
                root._stickBottom = false
            if (!realBottom)
                root._stickBottom = false
            root._lastContentY = contentY
            if (root.selectionActive)
                root.applyVisibleSelection()
            var near = contentY <= 24
            if (near && !root._nearTopHit && !root.scrollSuspended) {
                root._nearTopHit = true
                chatBridge.nearTopReached()
            } else if (!near) {
                root._nearTopHit = false
            }
            if (!root.scrollSuspended && !root.anchorRestorePending) {
                if (realBottom) {
                    root._stickBottom = true
                    if (!root.bottomLocked && !root._bottomHit) {
                        root._bottomHit = true
                        chatBridge.atBottom()
                    }
                } else {
                    root._bottomHit = false
                }
            }
            chatBridge.scrollState(contentY, contentHeight, height)
            root.sendVisibleRefs()
        }

        Component.onCompleted: {
            root.sendVisibleRefsNow()
            chatBridge.settled()
        }
    }

    Text {
        anchors.left: parent.left
        anchors.bottom: parent.bottom
        anchors.leftMargin: 10
        anchors.bottomMargin: 16
        text: root.typingText
        visible: !!root.typingText
        color: root.mutedColor
        font.family: root.bodyFontFamily
        font.pixelSize: Math.max(9, root.senderFontSize)
        z: 9
    }

    Row {
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 16
        spacing: 8
        z: 10

        Rectangle {
            visible: root.mentionCount > 0
            width: Math.max(root.fabSize, mentionText.implicitWidth + 12)
            height: root.fabSize
            radius: root.fabSize / 2
            color: "#ececec"
            Text { id: mentionText; anchors.centerIn: parent
                text: "@" + (root.mentionCount > 99 ? " 99+" : " " + root.mentionCount)
                color: "#555"; font.pixelSize: 20 }
            MouseArea { anchors.fill: parent; onClicked: chatBridge.mention() }
        }

        Rectangle {
            visible: root.unseenCount > 0 || root.scrolledUp
            width: Math.max(root.fabSize, jumpText.implicitWidth + 12)
            height: root.fabSize
            radius: root.fabSize / 2
            color: "#ececec"
            Text { id: jumpText; anchors.centerIn: parent
                text: root.unseenCount > 0
                    ? ("▼" + (root.unseenCount > 99
                        ? " 99+" : " " + root.unseenCount))
                    : "▼"
                color: "#555"
                font.family: root.emojiFontFamily
                font.pixelSize: 20 }
            MouseArea { anchors.fill: parent; onClicked: chatBridge.jumpClickedRequest() }
        }

        Rectangle {
            visible: root.reactionCount > 0
            width: Math.max(root.fabSize, reactionText.implicitWidth + 12)
            height: root.fabSize
            radius: root.fabSize / 2
            color: "#ececec"
            Text { id: reactionText; anchors.centerIn: parent
                text: "♥" + (root.reactionCount > 99 ? " 99+" : " " + root.reactionCount)
                color: "#c0392b"
                font.family: root.emojiFontFamily
                font.pixelSize: 20 }
            MouseArea { anchors.fill: parent; onClicked: chatBridge.reaction() }
        }
    }
}
