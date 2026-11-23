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
    property bool atBottom: list.atYEnd
    property bool scrolledUp: !list.atYEnd
    property int firstVisibleIndex: list.indexAt(1, list.contentY)

    property bool _nearTopHit: false
    property bool _bottomHit: false
    property bool _programmatic: false
    property int _preserveToken: 0
    property string _lastVisibleJson: ""

    function scrollToBottom() {
        if (list.count === 0)
            return
        root._preserveToken += 1
        root._programmatic = true
        list.positionViewAtEnd()
        Qt.callLater(function() {
            root._programmatic = false
            if (list.contentHeight > list.height)
                list.contentY = list.contentHeight - list.height
            root.sendVisibleRefsNow()
        })
    }

    function scrollToFraction(fraction) {
        root._preserveToken += 1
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
        var i = Number(index)
        if (isNaN(i) || i < 0 || i >= list.count)
            return
        list.positionViewAtIndex(i, center ? ListView.Center : ListView.Beginning)
        Qt.callLater(root.sendVisibleRefsNow)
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
        cacheBuffer: 180
        model: chatModel
        spacing: 1
        boundsBehavior: Flickable.StopAtBounds

        ScrollBar.vertical: ScrollBar {
            id: verticalScrollBar
            policy: ScrollBar.AsNeeded
            width: 10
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

            Rectangle {
                anchors.fill: parent
                color: model.unreadMarker ? root.unreadColor
                    : (root.highlightRef && model.ref === root.highlightRef
                        ? "#fff3cd" : "transparent")
                opacity: (model.unreadMarker || (root.highlightRef
                    && model.ref === root.highlightRef)) ? 0.55 : 0
            }

            MouseArea {
                id: rowHover
                anchors.fill: parent
                hoverEnabled: true
                acceptedButtons: Qt.NoButton
                z: -1
            }

            MouseArea {
                anchors.fill: parent
                acceptedButtons: Qt.RightButton
                onClicked: {
                    var p = mapToGlobal(mouse.x, mouse.y)
                    var local = bodyEdit.mapFromItem(row, mouse.x, mouse.y)
                    var link = bodyEdit.linkAt(local.x, local.y) || ""
                    chatBridge.messageContext(
                        model.replyAbleId || model.ref || "",
                        model.sender || "", model.time || "",
                        bodyEdit.selectedText || model.body || "",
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
                    }

                    Column {
                        width: Math.max(20, parent.width - (avatar.visible ? 30 : 0))
                        spacing: 1

                        Row {
                            id: headerRow
                            width: Math.max(20, parent.width
                                - (messageActions.visible
                                    ? messageActions.width + 12 : 0))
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
                                    - timeText.width - 6)
                                MouseArea {
                                    anchors.fill: parent
                                    enabled: root.mentionSenders && !model.outgoing
                                    onClicked: chatBridge.openLink(
                                        "stanza:mention:" + encodeURIComponent(
                                            model.sender || ""))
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

                        TextEdit {
                            id: bodyEdit
                            objectName: "bodyEdit"
                            width: parent.width
                            height: contentHeight
                            text: model.displayHtml || model.bodyHtml || ""
                            color: root.textColor
                            font.family: root.bodyFontFamily
                            font.pixelSize: root.bodyFontSize
                            font.italic: model.kind === "action"
                            wrapMode: TextEdit.Wrap
                            textFormat: TextEdit.RichText
                            readOnly: true
                            selectByMouse: true
                            activeFocusOnPress: false
                            cursorVisible: false
                            onLinkActivated: function(link) {
                                chatBridge.openLink(link)
                            }
                            WheelHandler {
                                onWheel: function(event) {
                                    if (!event.angleDelta.y)
                                        return
                                    var maxY = Math.max(0, list.contentHeight
                                        - list.height)
                                    list.contentY = Math.max(0, Math.min(maxY,
                                        list.contentY - event.angleDelta.y))
                                    event.accepted = true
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

            Row {
                id: messageActions
                visible: rowHover.containsMouse && !model.unreadMarker
                    && model.kind !== "status"
                anchors.top: parent.top
                anchors.right: parent.right
                anchors.topMargin: 2
                anchors.rightMargin: 4
                width: implicitWidth
                spacing: 5
                z: 2

                Text { text: "🙂"; font.family: root.emojiFontFamily
                    font.pixelSize: 13; color: "#555"
                    MouseArea { anchors.fill: parent
                        onClicked: chatBridge.openLink(
                            "stanza:react:" + encodeURIComponent(
                                model.replyAbleId || model.ref)) } }
                Text { text: "↰"; font.pixelSize: 13; color: "#555"
                    MouseArea { anchors.fill: parent
                        onClicked: chatBridge.openLink(
                            "stanza:reply:" + encodeURIComponent(
                                model.replyAbleId || model.ref) + "//" +
                            encodeURIComponent(model.sender || "") + "/" +
                            encodeURIComponent(model.body || "")) } }
                Text { visible: model.outgoing; text: "✎"; font.pixelSize: 13
                    color: "#555"
                    MouseArea { anchors.fill: parent
                        onClicked: chatBridge.openLink(
                            "stanza:edit:" + encodeURIComponent(
                                model.replyAbleId || model.ref)) } }
                Text { visible: model.outgoing || model.moderatable
                    text: "✕"; font.pixelSize: 13; color: "#555"
                    MouseArea { anchors.fill: parent
                        onClicked: chatBridge.openLink(
                            model.outgoing
                                ? "stanza:delete:" + encodeURIComponent(
                                    model.replyAbleId || model.ref)
                                : "stanza:moderate:" + encodeURIComponent(
                                    model.replyAbleId || model.ref)) } }
            }
        }

        onContentHeightChanged: root.sendVisibleRefs()
        onCountChanged: root.sendVisibleRefs()

        onContentYChanged: {
            if (root._programmatic)
                return
            var near = contentY <= 24
            if (near && !root._nearTopHit && !root.scrollSuspended) {
                root._nearTopHit = true
                chatBridge.nearTopReached()
            } else if (!near) {
                root._nearTopHit = false
            }
            if (!root.scrollSuspended && !root.anchorRestorePending) {
                var bottom = list.atYEnd
                if (bottom && !root.bottomLocked && !root._bottomHit) {
                    root._bottomHit = true
                    chatBridge.atBottom()
                } else if (!bottom) {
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
            width: Math.max(34, mentionText.implicitWidth + 12)
            height: 34
            radius: 17
            color: "#ececec"
            Text { id: mentionText; anchors.centerIn: parent
                text: "@" + (root.mentionCount > 99 ? " 99+" : " " + root.mentionCount)
                color: "#555"; font.pixelSize: 16 }
            MouseArea { anchors.fill: parent; onClicked: chatBridge.mention() }
        }

        Rectangle {
            visible: root.unseenCount > 0 || root.scrolledUp
            width: Math.max(34, jumpText.implicitWidth + 12)
            height: 34
            radius: 17
            color: "#ececec"
            Text { id: jumpText; anchors.centerIn: parent
                text: root.unseenCount > 0
                    ? ("▼" + (root.unseenCount > 99
                        ? " 99+" : " " + root.unseenCount))
                    : "▼"
                color: "#555"
                font.family: root.emojiFontFamily
                font.pixelSize: 16 }
            MouseArea { anchors.fill: parent; onClicked: chatBridge.jumpClickedRequest() }
        }

        Rectangle {
            visible: root.reactionCount > 0
            width: Math.max(34, reactionText.implicitWidth + 12)
            height: 34
            radius: 17
            color: "#ececec"
            Text { id: reactionText; anchors.centerIn: parent
                text: "♥" + (root.reactionCount > 99 ? " 99+" : " " + root.reactionCount)
                color: "#c0392b"
                font.family: root.emojiFontFamily
                font.pixelSize: 16 }
            MouseArea { anchors.fill: parent; onClicked: chatBridge.reaction() }
        }
    }
}
