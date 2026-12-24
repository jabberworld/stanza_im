import QtQuick 2.15

Item {
    id: root
    objectName: "inlineMediaCard"
    property string mediaUrl: ""
    property string mediaKind: "video"
    property string mediaName: ""
    property string poster: ""
    property string mediaRef: ""
    property var playbackController: null
    property bool debugImages: false
    property int maxWidth: 340
    property int maxHeight: 260
    property bool playerRequested: false
    property bool playerFailed: false
    property string errorText: ""
    readonly property bool audioActive: root.mediaKind === "audio"
        && !!root.playbackController
        && !!root.playbackController.inlineAudioActive
        && String(root.playbackController.inlineAudioUrl || "")
            === root.mediaUrl
        && (String(root.playbackController.inlineAudioRef || "") === ""
            || root.mediaRef.length === 0
            || String(root.playbackController.inlineAudioRef || "")
                === root.mediaRef)
        && String(root.playbackController.inlineAudioOwner || "")
            === String(root.playbackController.chatKey || "")
    readonly property bool playerShown: root.mediaKind === "audio"
        && root.playbackController ? root.audioActive : root.playerRequested

    implicitWidth: Math.min(maxWidth, root.mediaKind === "audio" ? 340 : 480)
    implicitHeight: root.mediaKind === "audio"
        ? 44 : Math.min(maxHeight, 180)
    clip: true

    onMediaUrlChanged: {
        playerRequested = false
        playerFailed = false
        errorText = ""
    }
    onMediaKindChanged: {
        playerRequested = false
        playerFailed = false
        errorText = ""
    }

    function _requestPlayer() {
        if (root.mediaKind === "audio" && root.playbackController) {
            root.playbackController.startInlineAudio(
                root.mediaUrl, root.mediaName, root.mediaRef)
            return
        }
        root.playerRequested = true
    }

    function pause() {
        if (root.audioActive && root.playbackController) {
            root.playbackController.pauseInlineAudio()
            return
        }
        playerRequested = false
        playerFailed = false
    }

    function _openViewer() {
        if (typeof chatBridge !== "undefined" && chatBridge)
            chatBridge.openMedia(root.mediaUrl || "",
                                 root.mediaKind || "file")
    }

    Rectangle {
        anchors.fill: parent
        visible: root.mediaKind === "audio"
        color: "#f1f3f4"
        radius: 4
    }

    Row {
        anchors.fill: parent
        anchors.leftMargin: 4
        anchors.rightMargin: 4
        visible: root.mediaKind === "audio" && !root.playerShown
        spacing: 6

        Rectangle {
            width: 28
            height: 28
            anchors.verticalCenter: parent.verticalCenter
            radius: 14
            color: "#e3e6e8"
            Text {
                anchors.centerIn: parent
                text: "▶"
                color: "#1a73e8"
                font.pixelSize: 14
            }
            MouseArea {
                anchors.fill: parent
                onClicked: root._requestPlayer()
            }
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            width: Math.max(40, parent.width - 115)
            text: root.mediaName || "Audio"
            color: "#3c4043"
            font.pixelSize: 12
            elide: Text.ElideMiddle
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: "↗"
            color: "#1a73e8"
            font.pixelSize: 16
            MouseArea {
                anchors.fill: parent
                onClicked: root._openViewer()
            }
        }
    }

    Rectangle {
        anchors.fill: parent
        visible: root.mediaKind === "video" && !root.playerShown
        color: "#000000"
        radius: 4
    }

    Image {
        id: posterImage
        anchors.fill: parent
        source: root.poster || ""
        visible: root.mediaKind === "video" && !root.playerShown
            && !!root.poster
        fillMode: Image.PreserveAspectFit
        asynchronous: true
        onStatusChanged: if (status === Image.Error) {
            var value = String(source || "")
            if (root.debugImages)
                console.log("QMLIMG[poster] error len=" + value.length
                            + " src=" + value.slice(0, 120))
        }
    }

    Rectangle {
        anchors.centerIn: parent
        width: 42
        height: 42
        radius: 21
        color: "#aa000000"
        visible: root.mediaKind === "video" && !root.playerShown
        Text {
            anchors.centerIn: parent
            text: "▶"
            color: "white"
            font.pixelSize: 18
        }
        MouseArea {
            anchors.fill: parent
            onClicked: root._requestPlayer()
        }
    }

    Row {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.margins: 4
        visible: root.mediaKind === "video" && !root.playerShown
        spacing: 6

        Text {
            width: Math.max(40, parent.width - 24)
            text: root.mediaName || "Video"
            color: "white"
            font.pixelSize: 11
            elide: Text.ElideMiddle
        }
        Text {
            text: "↗"
            color: "#9ad1ff"
            font.pixelSize: 16
            MouseArea {
                anchors.fill: parent
                onClicked: root._openViewer()
            }
        }
    }

    Loader {
        id: playerLoader
        objectName: "inlineMediaPlayerLoader"
        anchors.fill: parent
        active: root.playerShown
            && (root.mediaKind !== "audio" || !root.playbackController
                || !!root.playbackController.inlineAudioEngine)
        source: "InlineMediaPlayer.qml"
        visible: status === Loader.Ready
        onLoaded: {
            item.mediaUrl = root.mediaUrl
            item.mediaKind = root.mediaKind
            item.mediaName = root.mediaName
            item.debugImages = root.debugImages
            item.maxWidth = Math.min(root.maxWidth, 480)
            item.maxHeight = Math.min(root.maxHeight, 180)
            item.audioController = (root.mediaKind === "audio")
                ? root.playbackController : null
            item.closeRequested.connect(function() {
                if (root.audioActive && root.playbackController)
                    root.playbackController.stopInlineAudio()
                root.playerRequested = false
            })
            item.failed.connect(function(message) {
                root.playerFailed = true
                root.errorText = String(message || "")
                root.playerRequested = false
            })
        }
    }

    Text {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.margins: 4
        visible: root.playerFailed
        text: root.errorText.length > 0
            ? root.errorText : "Media playback failed"
        color: "#b00020"
        font.pixelSize: 10
        wrapMode: Text.Wrap
    }
}
