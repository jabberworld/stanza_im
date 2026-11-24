import QtQuick 2.15
import QtMultimedia 6.0

Item {
    id: root
    property string mediaUrl: ""
    property string mediaKind: "video"
    property bool debugImages: false
    property int maxWidth: 260
    property int maxHeight: 260
    property string errorText: ""
    signal closeRequested()
    signal failed(string message)

    implicitWidth: Math.min(maxWidth, 260)
    implicitHeight: root.mediaKind === "audio" ? 34 : Math.min(maxHeight, 180)
    clip: true

    function _toggle() {
        if (player.playbackState === MediaPlayer.PlayingState)
            player.pause()
        else
            player.play()
    }

    function _openViewer() {
        if (typeof chatBridge !== "undefined" && chatBridge)
            chatBridge.openMedia(root.mediaUrl || "",
                                 root.mediaKind || "file")
    }

    function _formatTime(ms) {
        var total = Math.max(0, Math.floor((ms || 0) / 1000))
        var minutes = Math.floor(total / 60)
        var seconds = total % 60
        return minutes + ":" + (seconds < 10 ? "0" : "") + seconds
    }

    MediaPlayer {
        id: player
        source: root.mediaUrl
        autoPlay: true
        audioOutput: AudioOutput { volume: 1.0 }
        videoOutput: videoOut
        onErrorOccurred: function(error, errorString) {
            root.errorText = errorString || "media error"
            if (root.debugImages)
                console.log("QMLIMG[player] error", error, errorString)
            root.failed(root.errorText)
        }
    }

    VideoOutput {
        id: videoOut
        anchors.fill: parent
        visible: root.mediaKind === "video"
        fillMode: VideoOutput.PreserveAspectFit
    }

    Rectangle {
        anchors.fill: parent
        visible: root.mediaKind === "audio"
        color: "#f1f3f4"
    }

    MouseArea {
        anchors.fill: parent
        visible: root.mediaKind === "video"
        onClicked: root._toggle()
    }

    Row {
        id: controls
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: 28
        spacing: 6
        visible: true

        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: root.mediaKind === "audio" ? "🎵" : "🎬"
            font.pixelSize: 16
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: player.playbackState === MediaPlayer.PlayingState
                ? "❚❚" : "▶"
            font.pixelSize: 14
            color: "#1a73e8"
            MouseArea {
                anchors.fill: parent
                onClicked: root._toggle()
            }
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: root._formatTime(player.position) + " / "
                + root._formatTime(player.duration)
            color: "#666"
            font.pixelSize: 10
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: root.mediaKind === "audio" ? "Audio" : "Video"
            color: "#666"
            font.pixelSize: 11
        }
        Item { width: 8; height: 1 }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: "↗"
            color: "#1a73e8"
            font.pixelSize: 15
            MouseArea {
                anchors.fill: parent
                onClicked: root._openViewer()
            }
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: "✕"
            color: "#666"
            font.pixelSize: 15
            MouseArea {
                anchors.fill: parent
                onClicked: root.closeRequested()
            }
        }
    }

    Text {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: controls.top
        anchors.margins: 4
        visible: root.errorText.length > 0
        text: root.errorText
        color: "#b00020"
        font.pixelSize: 10
        wrapMode: Text.Wrap
    }

    Component.onDestruction: {
        player.stop()
    }
}
