import QtQuick 2.15

Item {
    id: root
    property string mediaUrl: ""
    property string mediaKind: "video"
    property string poster: ""
    property bool debugImages: false
    property int maxWidth: 260
    property int maxHeight: 260
    property bool playerRequested: false
    property bool playerFailed: false
    property string errorText: ""

    implicitWidth: Math.min(maxWidth, 260)
    implicitHeight: Math.min(maxHeight, 260)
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
        playerRequested = true
    }

    function pause() {
        playerRequested = false
        playerFailed = false
    }

    function _openViewer() {
        if (typeof chatBridge !== "undefined" && chatBridge)
            chatBridge.openMedia(root.mediaUrl || "",
                                 root.mediaKind || "file")
    }

    Column {
        id: content
        spacing: 4

        Item {
            id: mediaBox
            width: Math.min(root.maxWidth, 260)
            height: root.mediaKind === "audio" ? 34
                : Math.min(root.maxHeight, 180)

            Image {
                id: posterImage
                anchors.fill: parent
                source: root.poster || ""
                visible: !root.playerRequested && root.mediaKind === "video"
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
                anchors.fill: parent
                visible: root.playerRequested
                color: "transparent"
            }

            Loader {
                id: playerLoader
                anchors.fill: parent
                active: root.playerRequested
                source: "InlineMediaPlayer.qml"
                visible: status === Loader.Ready
                onLoaded: {
                    item.mediaUrl = root.mediaUrl
                    item.mediaKind = root.mediaKind
                    item.debugImages = root.debugImages
                    item.maxWidth = Math.min(root.maxWidth, 260)
                    item.maxHeight = Math.min(root.maxHeight, 180)
                    item.closeRequested.connect(function() {
                        root.playerRequested = false
                    })
                    item.failed.connect(function(message) {
                        root.playerFailed = true
                        root.errorText = String(message || "")
                        root.playerRequested = false
                    })
                }
            }

            Rectangle {
                anchors.centerIn: parent
                width: 42
                height: 42
                radius: 21
                color: "#aa000000"
                visible: !root.playerRequested
                Text {
                    anchors.centerIn: parent
                    text: "▶"
                    color: "white"
                    font.pixelSize: 18
                }
            }

            MouseArea {
                anchors.fill: parent
                enabled: !root.playerRequested
                onClicked: root._requestPlayer()
            }
        }

        Row {
            spacing: 6
            visible: !root.playerRequested || root.playerFailed
            Text {
                text: root.mediaKind === "audio" ? "🎵" : "🎬"
                font.pixelSize: 16
            }
            Text {
                text: "▶"
                font.pixelSize: 14
                color: "#1a73e8"
                MouseArea {
                    anchors.fill: parent
                    onClicked: root._requestPlayer()
                }
            }
            Text {
                text: root.mediaKind === "audio" ? "Audio" : "Video"
                color: "#666"
                font.pixelSize: 11
            }
        }

        Text {
            width: mediaBox.width
            visible: root.playerFailed
            text: root.errorText.length > 0
                ? root.errorText : "Media playback failed"
            color: "#b00020"
            font.pixelSize: 10
            wrapMode: Text.Wrap
        }
    }
}
