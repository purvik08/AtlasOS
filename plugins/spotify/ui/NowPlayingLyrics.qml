import QtQuick
import AtlasUI 1.0

// Now Playing + Full-Screen Synced Lyrics View (Atlas OS original look)
Rectangle {
    id: root
    color: Theme.bgPrimary

    property var nowPlaying: ({})
    property int liveProgressMs: 0
    property bool fullLyricsMode: false

    signal playPauseClicked()
    signal prevClicked()
    signal nextClicked()
    signal shuffleToggled(bool state)
    signal repeatCycled(string nextState)
    signal volumeChanged(int level)
    signal seekRequested(int positionMs)

    readonly property var track: nowPlaying.track || ({})
    readonly property var lyrics: nowPlaying.lyrics || null
    readonly property var lyricLines: (lyrics && lyrics.lines) ? lyrics.lines : []

    function computeActiveIndex() {
        if (!lyrics || !lyrics.synced || lyricLines.length === 0)
            return -1
        var idx = -1
        for (var i = 0; i < lyricLines.length; i++) {
            if (lyricLines[i].time_ms <= liveProgressMs)
                idx = i
            else
                break
        }
        return idx
    }

    readonly property int activeLineIdx: computeActiveIndex()

    onActiveLineIdxChanged: {
        if (activeLineIdx >= 0 && lyricsList.count > activeLineIdx)
            lyricsList.positionViewAtIndex(activeLineIdx, ListView.Center)
    }

    function formatTime(ms) {
        var totalSec = Math.max(0, Math.floor((ms || 0) / 1000))
        var m = Math.floor(totalSec / 60)
        var s = totalSec % 60
        return m + ":" + (s < 10 ? "0" : "") + s
    }

    Row {
        anchors { fill: parent; margins: 22; topMargin: 16; bottomMargin: 16 }
        spacing: 24

        // Left column: Album Art & Transport Controls (hidden when fullLyricsMode is active)
        Item {
            visible: !root.fullLyricsMode
            width: parent.width * 0.44
            height: parent.height

            Column {
                anchors.centerIn: parent
                width: parent.width
                spacing: 14

                Rectangle {
                    width: 240; height: 240
                    radius: Theme.radiusLg
                    color: Theme.bgElevated
                    border.color: Theme.accentCyan; border.width: 1
                    anchors.horizontalCenter: parent.horizontalCenter
                    clip: true

                    Image {
                        anchors.fill: parent
                        source: root.track.album_art || ""
                        fillMode: Image.PreserveAspectCrop
                        visible: (root.track.album_art || "") !== ""
                    }
                    Text {
                        visible: (root.track.album_art || "") === ""
                        anchors.centerIn: parent
                        text: "\u266B"
                        color: Theme.accentCyan
                        font.pixelSize: 64
                    }
                }

                Text {
                    text: root.track.name || "Nothing Playing"
                    color: Theme.textPrimary
                    font.pixelSize: 22; font.bold: true
                    elide: Text.ElideRight
                    horizontalAlignment: Text.AlignHCenter
                    width: parent.width
                }

                Text {
                    text: (root.track.artist || "Connect a Spotify Connect speaker") + ((root.track.album) ? ("  ·  " + root.track.album) : "")
                    color: Theme.textMuted
                    font.pixelSize: 13
                    elide: Text.ElideRight
                    horizontalAlignment: Text.AlignHCenter
                    width: parent.width
                }

                // Progress bar + timestamps
                Column {
                    width: parent.width - 24
                    anchors.horizontalCenter: parent.horizontalCenter
                    spacing: 6

                    Rectangle {
                        id: seekTrack
                        width: parent.width; height: 8; radius: 4
                        color: Theme.bgElevated
                        property int dur: root.track.duration_ms || 1
                        Rectangle {
                            height: parent.height; radius: 4
                            color: Theme.accentCyan
                            width: Math.min(parent.width, parent.width * (root.liveProgressMs / Math.max(1, seekTrack.dur)))
                        }
                        MouseArea {
                            anchors.fill: parent
                            onClicked: function(mouse) {
                                var ratio = Math.max(0, Math.min(1, mouse.x / width))
                                root.seekRequested(Math.round(ratio * (root.track.duration_ms || 0)))
                            }
                        }
                    }

                    Row {
                        width: parent.width
                        Text { text: root.formatTime(root.liveProgressMs); color: Theme.textMuted; font.pixelSize: 11; font.family: Theme.fontMono; width: parent.width / 2 }
                        Text { text: root.formatTime(root.track.duration_ms || 0); color: Theme.textMuted; font.pixelSize: 11; font.family: Theme.fontMono; horizontalAlignment: Text.AlignRight; width: parent.width / 2 }
                    }
                }

                // Transport buttons
                Row {
                    anchors.horizontalCenter: parent.horizontalCenter
                    spacing: 12

                    Rectangle {
                        width: 44; height: 40; radius: Theme.radiusMd
                        color: root.nowPlaying.shuffle_state ? Theme.accentCyan : Theme.bgElevated
                        Text { anchors.centerIn: parent; text: "SHF"; color: root.nowPlaying.shuffle_state ? "#0A0E17" : Theme.textMuted; font.pixelSize: 11; font.bold: true; font.family: Theme.fontMono }
                        MouseArea { anchors.fill: parent; onClicked: root.shuffleToggled(!root.nowPlaying.shuffle_state) }
                    }
                    Rectangle {
                        width: 48; height: 44; radius: Theme.radiusMd
                        color: Theme.bgElevated; border.color: Theme.borderSubtle; border.width: 1
                        Text { anchors.centerIn: parent; text: "\u23EE"; color: Theme.textPrimary; font.pixelSize: 18 }
                        MouseArea { anchors.fill: parent; onClicked: root.prevClicked() }
                    }
                    Rectangle {
                        width: 68; height: 44; radius: Theme.radiusMd
                        color: Theme.accentCyan
                        Text { anchors.centerIn: parent; text: root.nowPlaying.is_playing ? "\u23F8" : "\u25B6"; color: "#0A0E17"; font.pixelSize: 20; font.bold: true }
                        MouseArea { anchors.fill: parent; onClicked: root.playPauseClicked() }
                    }
                    Rectangle {
                        width: 48; height: 44; radius: Theme.radiusMd
                        color: Theme.bgElevated; border.color: Theme.borderSubtle; border.width: 1
                        Text { anchors.centerIn: parent; text: "\u23ED"; color: Theme.textPrimary; font.pixelSize: 18 }
                        MouseArea { anchors.fill: parent; onClicked: root.nextClicked() }
                    }
                    Rectangle {
                        width: 44; height: 40; radius: Theme.radiusMd
                        color: (root.nowPlaying.repeat_state && root.nowPlaying.repeat_state !== "off") ? Theme.accentCyan : Theme.bgElevated
                        Text {
                            anchors.centerIn: parent
                            text: root.nowPlaying.repeat_state === "track" ? "RPT1" : "RPT"
                            color: (root.nowPlaying.repeat_state && root.nowPlaying.repeat_state !== "off") ? "#0A0E17" : Theme.textMuted
                            font.pixelSize: 10; font.bold: true; font.family: Theme.fontMono
                        }
                        MouseArea {
                            anchors.fill: parent
                            onClicked: {
                                var cur = root.nowPlaying.repeat_state || "off"
                                var next = cur === "off" ? "context" : (cur === "context" ? "track" : "off")
                                root.repeatCycled(next)
                            }
                        }
                    }
                }

                // Volume row
                Row {
                    anchors.horizontalCenter: parent.horizontalCenter
                    spacing: 10
                    property int vol: (root.nowPlaying.device && root.nowPlaying.device.volume_percent !== undefined) ? root.nowPlaying.device.volume_percent : 50
                    Rectangle {
                        width: 34; height: 30; radius: Theme.radiusSm; color: Theme.bgElevated
                        Text { anchors.centerIn: parent; text: "-"; color: Theme.textPrimary; font.bold: true }
                        MouseArea { anchors.fill: parent; onClicked: root.volumeChanged(Math.max(0, parent.parent.vol - 10)) }
                    }
                    Text {
                        text: "VOL " + parent.vol + "%  ·  " + ((root.nowPlaying.device && root.nowPlaying.device.name) ? root.nowPlaying.device.name : "No Active Device")
                        color: Theme.textMuted; font.pixelSize: 12; font.family: Theme.fontMono
                        anchors.verticalCenter: parent.verticalCenter
                    }
                    Rectangle {
                        width: 34; height: 30; radius: Theme.radiusSm; color: Theme.bgElevated
                        Text { anchors.centerIn: parent; text: "+"; color: Theme.textPrimary; font.bold: true }
                        MouseArea { anchors.fill: parent; onClicked: root.volumeChanged(Math.min(100, parent.parent.vol + 10)) }
                    }
                }
            }
        }

        // Right column (or full screen): Synced LRCLIB Lyrics
        Rectangle {
            width: root.fullLyricsMode ? parent.width : (parent.width * 0.56 - 24)
            height: parent.height
            radius: Theme.radiusLg
            color: Theme.bgPanel
            border.color: Theme.borderSubtle; border.width: 1

            Row {
                id: lyrHeader
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: 16 }
                height: 34

                Text {
                    text: (root.lyrics && root.lyrics.synced) ? "SYNCED LYRICS · LRCLIB" : "LYRICS · LRCLIB"
                    color: Theme.accentCyan
                    font.pixelSize: 12; font.bold: true; font.family: Theme.fontMono
                    anchors.verticalCenter: parent.verticalCenter
                    width: parent.width - 150
                }

                Rectangle {
                    width: 146; height: 30; radius: Theme.radiusSm
                    color: Theme.bgElevated; border.color: Theme.accentCyan; border.width: 1
                    Text {
                        anchors.centerIn: parent
                        text: root.fullLyricsMode ? "Split View" : "Full-Screen Lyrics"
                        color: Theme.accentCyan; font.pixelSize: 11; font.bold: true
                    }
                    MouseArea {
                        anchors.fill: parent
                        onClicked: root.fullLyricsMode = !root.fullLyricsMode
                    }
                }
            }

            ListView {
                id: lyricsList
                anchors { left: parent.left; right: parent.right; top: lyrHeader.bottom; bottom: parent.bottom; margins: 16 }
                clip: true
                spacing: 12
                model: root.lyricLines

                delegate: Rectangle {
                    width: lyricsList.width
                    height: Math.max(36, lyricText.implicitHeight + 10)
                    radius: Theme.radiusSm
                    property bool isActive: index === root.activeLineIdx
                    color: isActive ? Theme.bgElevated : "transparent"
                    border.color: isActive ? Theme.accentCyan : "transparent"
                    border.width: isActive ? 1 : 0

                    Text {
                        id: lyricText
                        anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter; margins: 10 }
                        text: modelData.text || ""
                        color: parent.isActive ? Theme.accentCyan : (index < root.activeLineIdx ? Theme.textMuted : Theme.textPrimary)
                        font.pixelSize: root.fullLyricsMode ? (parent.isActive ? 24 : 18) : (parent.isActive ? 18 : 14)
                        font.bold: parent.isActive
                        wrapMode: Text.WordWrap
                        horizontalAlignment: root.fullLyricsMode ? Text.AlignHCenter : Text.AlignLeft
                    }
                }
            }

            Text {
                visible: root.lyricLines.length === 0
                anchors.centerIn: parent
                text: root.track.name ? "No lyrics found on LRCLIB for this track." : "Start playback to view synced lyrics."
                color: Theme.textMuted
                font.pixelSize: 14
            }
        }
    }
}
