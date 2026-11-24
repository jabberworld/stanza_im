import QtQuick 2.15
import QtMultimedia 6.0

Item {
    id: root
    property string mediaUrl: ""
    property string mediaKind: "video"
    property string poster: ""
    property bool debugImages: false
    property int maxWidth: 260
    property int maxHeight: 260
    implicitWidth: Math.min(maxWidth, content.implicitWidth)
    implicitHeight: Math.min(maxHeight, content.implicitHeight)
    clip: true

    Column {
        id: content
        spacing: 4

        Item {
            id: videoBox
            width: Math.min(root.maxWidth, 260)
            height: root.mediaKind === "audio" ? 34
                : Math.min(root.maxHeight, 180)
            visible: root.mediaKind === "video"

            Image {
                id: posterImage
                anchors.fill: parent
                source: root.poster || ""
                visible: !player.hasVideo && !!root.poster
                fillMode: Image.PreserveAspectFit
                asynchronous: true
                onStatusChanged: if (status === Image.Error) {
                    var value = String(source || "")
                    if (root.debugImages)
                        console.log("QMLIMG[poster] error len=" + value.length
                                    + " src=" + value.slice(0, 120))
                }
            }

            VideoOutput {
                id: videoOut
                anchors.fill: parent
                visible: root.mediaKind === "video"
                fillMode: VideoOutput.PreserveAspectFit
            }

            Rectangle {
                anchors.centerIn: parent
                width: 42; height: 42; radius: 21
                color: "#aa000000"
                visible: !player.hasVideo
                Text {
                    anchors.centerIn: parent
                    text: player.playbackState === MediaPlayer.PlayingState
                        ? "❚❚" : "▶"
                    color: "white"
                    font.pixelSize: 18
                }
            }

            MouseArea {
                anchors.fill: parent
                onClicked: {
                    if (player.playbackState === MediaPlayer.PlayingState)
                        player.pause()
                    else
                        player.play()
                }
            }
        }

        MediaPlayer {
            id: player
            source: root.mediaUrl
            videoOutput: videoOut
            audioOutput: AudioOutput { volume: 1.0 }
            onErrorOccurred: function(error, errorString) {
                console.log("QML media error", error, errorString)
            }
        }

        Row {
            spacing: 6
            visible: root.mediaKind !== "video" || !player.hasVideo
            Text {
                text: root.mediaKind === "audio" ? "🎵" : "🎬"
                font.pixelSize: 16
            }
            Text {
                text: player.playbackState === MediaPlayer.PlayingState
                    ? "❚❚" : "▶"
                font.pixelSize: 14
                color: "#1a73e8"
                MouseArea {
                    anchors.fill: parent
                    onClicked: player.playbackState === MediaPlayer.PlayingState
                        ? player.pause() : player.play()
                }
            }
            Text {
                text: root.mediaKind === "audio" ? "Audio" : "Video"
                color: "#666"
                font.pixelSize: 11
            }
        }
    }
}
