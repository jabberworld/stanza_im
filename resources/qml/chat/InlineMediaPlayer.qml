import QtQuick 2.15
import QtQuick.Controls 2.15
import QtMultimedia 6.0

Item {
    id: root
    property string mediaUrl: ""
    property string mediaKind: "video"
    property string mediaName: ""
    property bool debugImages: false
    property int maxWidth: 340
    property int maxHeight: 260
    property string errorText: ""
    signal closeRequested()
    signal failed(string message)

    implicitWidth: Math.min(maxWidth, root.mediaKind === "audio" ? 340 : 480)
    implicitHeight: root.mediaKind === "audio"
        ? 44 : Math.min(maxHeight, 180)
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
        audioOutput: AudioOutput { id: audioOut; volume: 1.0 }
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
        anchors.margins: root.mediaKind === "video" ? 0 : 4
        height: root.mediaKind === "video" ? 32 : 36
        spacing: 4
        visible: true
        z: 1

        Rectangle {
            width: 26
            height: 26
            anchors.verticalCenter: parent.verticalCenter
            radius: 13
            color: root.mediaKind === "video"
                ? "#80000000" : "#e3e6e8"
            Text {
                anchors.centerIn: parent
                text: player.playbackState === MediaPlayer.PlayingState
                    ? "❚❚" : "▶"
                color: root.mediaKind === "video"
                    ? "white" : "#1a73e8"
                font.pixelSize: 12
            }
            MouseArea {
                anchors.fill: parent
                onClicked: root._toggle()
            }
        }

        Slider {
            id: seek
            width: Math.max(40, parent.width - 215)
            anchors.verticalCenter: parent.verticalCenter
            from: 0
            to: Math.max(1, player.duration)
            value: player.position
            enabled: player.duration > 0
            onMoved: player.setPosition(value)
        }

        Text {
            anchors.verticalCenter: parent.verticalCenter
            width: 74
            text: root._formatTime(player.position) + " / "
                + root._formatTime(player.duration)
            color: root.mediaKind === "video" ? "white" : "#666"
            font.pixelSize: 10
        }

        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: "🔊"
            font.pixelSize: 13
        }

        Slider {
            id: volume
            width: 48
            anchors.verticalCenter: parent.verticalCenter
            from: 0
            to: 1
            value: audioOut.volume
            onMoved: audioOut.volume = value
        }

        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: "↗"
            color: root.mediaKind === "video" ? "#9ad1ff" : "#1a73e8"
            font.pixelSize: 15
            MouseArea {
                anchors.fill: parent
                onClicked: root._openViewer()
            }
        }

        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: "✕"
            color: root.mediaKind === "video" ? "white" : "#666"
            font.pixelSize: 15
            MouseArea {
                anchors.fill: parent
                onClicked: root.closeRequested()
            }
        }
    }

    Rectangle {
        anchors.fill: controls
        visible: root.mediaKind === "video"
        color: "#66000000"
        z: 0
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
