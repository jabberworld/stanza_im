import QtQuick 2.15
import QtMultimedia 6.0

Item {
    id: root
    visible: false
    width: 0
    height: 0

    property alias mediaPlayer: player
    property alias audioOutput: audioOut
    property string ownerKey: ""
    property string ownerRef: ""
    property string title: ""
    readonly property bool playing: player.playbackState === MediaPlayer.PlayingState
    readonly property real position: player.position
    readonly property real duration: player.duration
    readonly property real volume: audioOut.volume
    property string errorText: ""
    property bool debugImages: false

    signal failed(string message)

    function play(url, title, ownerKey, ownerRef) {
        var value = String(url || "")
        if (!value)
            return
        root.errorText = ""
        root.title = String(title || "")
        root.ownerKey = String(ownerKey || "")
        root.ownerRef = String(ownerRef || "")
        if (player.source.toString() !== value) {
            player.stop()
            player.source = value
            player.setPosition(0)
        }
        if (player.playbackState !== MediaPlayer.PlayingState) {
            if (player.playbackState === MediaPlayer.StoppedState
                    && player.duration > 0 && player.position >= player.duration)
                player.setPosition(0)
            player.play()
        }
    }

    function toggle() {
        if (player.playbackState === MediaPlayer.PlayingState) {
            player.pause()
            return
        }
        if (player.playbackState === MediaPlayer.StoppedState
                && player.duration > 0 && player.position >= player.duration)
            player.setPosition(0)
        player.play()
    }

    function pause() {
        if (player.playbackState === MediaPlayer.PlayingState)
            player.pause()
    }

    function stop() {
        player.stop()
    }

    function seek(ms) {
        player.setPosition(Math.max(0, Number(ms) || 0))
    }

    function setVolume(value) {
        audioOut.volume = Math.max(0, Math.min(1, Number(value) || 0))
    }

    MediaPlayer {
        id: player
        source: ""
        autoPlay: false
        audioOutput: AudioOutput {
            id: audioOut
            volume: 1.0
        }
        onErrorOccurred: function(error, errorString) {
            root.errorText = String(errorString || "media error")
            if (root.debugImages)
                console.log("QMLIMG[persistent-player] error", error,
                            root.errorText)
            root.failed(root.errorText)
        }
    }
}
