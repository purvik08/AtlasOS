import QtQuick
import AtlasUI 1.0

// Atlas Music — Original Atlas OS interface for Spotify Connect + Web API + LRCLIB
Rectangle {
    id: root
    anchors.fill: parent
    color: Theme.bgPrimary

    // Tabs: 0 Home, 1 Search, 2 Library, 3 Playlists, 4 Queue, 5 Devices, 6 Now Playing
    property int currentTab: 0
    property int _reqSeq: 0
    property bool authenticated: false
    property string authUrl: ""
    property string oauthState: ""
    property string errorBanner: ""

    property var homeData: ({ recently_played: [], top_tracks: [], playlists: [] })
    property var searchData: ({ tracks: [], albums: [], artists: [], playlists: [] })
    property var libraryData: ({ tracks: [], albums: [] })
    property var playlistsData: []
    property var selectedPlaylistTracks: []
    property string selectedPlaylistName: ""
    property var queueData: ({ currently_playing: {}, queue: [] })
    property var devicesData: ({ spotify_devices: [], raspotify: {}, bluetooth: { devices: [] } })
    property var nowPlayingData: ({ active: false, is_playing: false, progress_ms: 0, track: {}, device: {}, lyrics: null })
    property int liveProgressMs: 0

    function sendRpc(method, path, payloadObj) {
        _reqSeq += 1
        var reqId = "sp_" + _reqSeq + "_" + method + "_" + path
        launcherModel.callRouteAsync(reqId, "spotify", method, path, JSON.stringify(payloadObj || {}))
    }

    function refreshTab(tabIdx) {
        if (tabIdx === 0) sendRpc("GET", "/home", {})
        else if (tabIdx === 2) sendRpc("GET", "/library", {})
        else if (tabIdx === 3) sendRpc("GET", "/playlists", {})
        else if (tabIdx === 4) sendRpc("GET", "/queue", {})
        else if (tabIdx === 5) sendRpc("GET", "/devices", {})
        else if (tabIdx === 6) sendRpc("GET", "/now-playing", {})
    }

    Connections {
        target: launcherModel
        function onRouteResult(reqId, resultJson, errMsg) {
            if (reqId.indexOf("sp_") !== 0)
                return
            if (errMsg && errMsg.length > 0) {
                root.errorBanner = errMsg
                return
            }
            root.errorBanner = ""
            var data = {}
            try { data = JSON.parse(resultJson) } catch (e) { return }

            if (reqId.indexOf("_GET_/status") > 0) {
                root.authenticated = !!data.authenticated
            } else if (reqId.indexOf("_POST_/auth/start") > 0) {
                root.authUrl = data.authorize_url || ""
                root.oauthState = data.state || ""
            } else if (reqId.indexOf("_POST_/auth/complete") > 0) {
                root.authenticated = !!data.authenticated
                root.authUrl = ""
                root.refreshTab(root.currentTab)
                sendRpc("GET", "/now-playing", {})
            } else if (reqId.indexOf("_GET_/home") > 0) {
                root.authenticated = !!data.authenticated
                root.homeData = data
            } else if (reqId.indexOf("_GET_/search") > 0) {
                root.searchData = data
            } else if (reqId.indexOf("_GET_/library") > 0) {
                root.libraryData = data
            } else if (reqId.indexOf("_GET_/playlists") > 0) {
                root.playlistsData = data.playlists || []
            } else if (reqId.indexOf("_POST_/playlist-tracks") > 0) {
                root.selectedPlaylistTracks = data.tracks || []
            } else if (reqId.indexOf("_GET_/queue") > 0) {
                root.queueData = data
            } else if (reqId.indexOf("_GET_/devices") > 0) {
                root.devicesData = data
            } else if (reqId.indexOf("_GET_/now-playing") > 0) {
                root.authenticated = !!data.authenticated
                root.nowPlayingData = data
                root.liveProgressMs = data.progress_ms || 0
            } else if (reqId.indexOf("_POST_/player/") > 0 || reqId.indexOf("_POST_/devices/transfer") > 0) {
                sendRpc("GET", "/now-playing", {})
            } else if (reqId.indexOf("_POST_/bluetooth/connect") > 0) {
                sendRpc("GET", "/devices", {})
            }
        }
    }

    // Smooth 1s progress tick when playing, plus 4s state sync
    Timer {
        interval: 1000; running: root.visible; repeat: true
        onTriggered: {
            if (root.nowPlayingData.is_playing && root.nowPlayingData.track && root.nowPlayingData.track.duration_ms) {
                root.liveProgressMs = Math.min(root.nowPlayingData.track.duration_ms, root.liveProgressMs + 1000)
            }
        }
    }
    Timer {
        interval: 4000; running: root.visible && root.authenticated; repeat: true
        onTriggered: sendRpc("GET", "/now-playing", {})
    }

    Component.onCompleted: {
        sendRpc("GET", "/home", {})
        sendRpc("GET", "/now-playing", {})
    }

    // Top Navigation Bar (reserve right margin for Kiosk Exit Home button)
    Rectangle {
        id: topNav
        anchors { left: parent.left; right: parent.right; top: parent.top }
        height: 62
        color: Theme.bgPanel
        border.color: Theme.borderSubtle; border.width: 1

        Row {
            anchors { left: parent.left; verticalCenter: parent.verticalCenter; leftMargin: 18 }
            spacing: 12

            Text { text: "\u266B  ATLAS MUSIC"; color: Theme.accentCyan; font.pixelSize: 16; font.bold: true; font.family: Theme.fontMono; anchors.verticalCenter: parent.verticalCenter }

            Repeater {
                model: ["Home", "Search", "Library", "Playlists", "Queue", "Devices", "Now Playing"]
                delegate: Rectangle {
                    width: tabLbl.implicitWidth + 22; height: 34; radius: Theme.radiusMd
                    color: root.currentTab === index ? Theme.accentCyan : Theme.bgElevated
                    anchors.verticalCenter: parent.verticalCenter
                    Text {
                        id: tabLbl; anchors.centerIn: parent; text: modelData
                        color: root.currentTab === index ? "#0A0E17" : Theme.textPrimary
                        font.pixelSize: 12; font.bold: root.currentTab === index
                    }
                    MouseArea {
                        anchors.fill: parent
                        onClicked: {
                            root.currentTab = index
                            root.refreshTab(index)
                        }
                    }
                }
            }
        }
    }

    // Error / notice strip
    Rectangle {
        id: noticeBar
        visible: root.errorBanner !== ""
        anchors { left: parent.left; right: parent.right; top: topNav.bottom }
        height: visible ? 30 : 0
        color: "#33FF5555"
        Text { anchors.centerIn: parent; text: root.errorBanner; color: Theme.textPrimary; font.pixelSize: 12 }
    }

    // Main Workspace Content
    Item {
        anchors { left: parent.left; right: parent.right; top: noticeBar.bottom; bottom: miniPlayer.top }

        // 0: HOME (+ OAuth connect setup card if unauthenticated)
        Item {
            anchors { fill: parent; margins: 20 }
            visible: root.currentTab === 0

            // OAuth Setup Card when signed out
            Rectangle {
                visible: !root.authenticated
                anchors.centerIn: parent
                width: Math.min(parent.width - 40, 560); height: authCol.implicitHeight + 40
                radius: Theme.radiusLg; color: Theme.bgPanel; border.color: Theme.accentCyan; border.width: 1

                Column {
                    id: authCol
                    anchors { left: parent.left; right: parent.right; top: parent.top; margins: 20 }
                    spacing: 12

                    Text { text: "Connect Spotify Account (OAuth PKCE · Premium Required for Playback)"; color: Theme.accentCyan; font.pixelSize: 14; font.bold: true }
                    Text { text: "Tokens are stored encrypted inside Atlas OS SecretsManager. Playback runs via raspotify (Spotify Connect)."; color: Theme.textMuted; font.pixelSize: 12; wrapMode: Text.WordWrap; width: parent.width }

                    Rectangle {
                        width: parent.width; height: 38; radius: Theme.radiusSm; color: Theme.bgElevated; border.color: Theme.borderSubtle; border.width: 1
                        TextInput {
                            id: clientIdInput
                            anchors { fill: parent; margins: 8 }
                            color: Theme.textPrimary; font.pixelSize: 13; font.family: Theme.fontMono
                            Text { anchors.verticalCenter: parent.verticalCenter; text: "Spotify App Client ID"; color: Theme.textMuted; visible: !parent.text }
                        }
                    }
                    Row {
                        spacing: 10
                        Rectangle {
                            width: 170; height: 36; radius: Theme.radiusMd; color: Theme.accentCyan
                            Text { anchors.centerIn: parent; text: "1. Generate Login URL"; color: "#0A0E17"; font.pixelSize: 12; font.bold: true }
                            MouseArea { anchors.fill: parent; onClicked: root.sendRpc("POST", "/auth/start", { client_id: clientIdInput.text }) }
                        }
                        Text { visible: root.authUrl !== ""; text: root.authUrl; color: Theme.accentCyan; font.pixelSize: 10; font.family: Theme.fontMono; elide: Text.ElideMiddle; width: 320; anchors.verticalCenter: parent.verticalCenter }
                    }
                    Rectangle {
                        width: parent.width; height: 38; radius: Theme.radiusSm; color: Theme.bgElevated; border.color: Theme.borderSubtle; border.width: 1
                        TextInput {
                            id: codeInput
                            anchors { fill: parent; margins: 8 }
                            color: Theme.textPrimary; font.pixelSize: 13; font.family: Theme.fontMono
                            Text { anchors.verticalCenter: parent.verticalCenter; text: "Paste authorization code from callback URL"; color: Theme.textMuted; visible: !parent.text }
                        }
                    }
                    Rectangle {
                        width: 170; height: 36; radius: Theme.radiusMd; color: Theme.bgElevated; border.color: Theme.accentCyan; border.width: 1
                        Text { anchors.centerIn: parent; text: "2. Complete Sign-In"; color: Theme.accentCyan; font.pixelSize: 12; font.bold: true }
                        MouseArea { anchors.fill: parent; onClicked: root.sendRpc("POST", "/auth/complete", { code: codeInput.text, state: root.oauthState, client_id: clientIdInput.text }) }
                    }
                }
            }

            Column {
                visible: root.authenticated
                anchors.fill: parent; spacing: 14
                Text { text: "RECENTLY PLAYED"; color: Theme.accentCyan; font.pixelSize: 12; font.bold: true; font.family: Theme.fontMono }
                ListView {
                    width: parent.width; height: parent.height - 30; spacing: 8; clip: true
                    model: root.homeData.recently_played || []
                    delegate: Rectangle {
                        width: parent ? parent.width : 400; height: 52; radius: Theme.radiusMd; color: Theme.bgPanel; border.color: Theme.borderSubtle; border.width: 1
                        Row {
                            anchors { fill: parent; margins: 10 }
                            spacing: 12
                            Column {
                                width: parent.width - 170; anchors.verticalCenter: parent.verticalCenter
                                Text { text: modelData.name || ""; color: Theme.textPrimary; font.pixelSize: 14; font.bold: true; elide: Text.ElideRight; width: parent.width }
                                Text { text: (modelData.artist || "") + " · " + (modelData.album || ""); color: Theme.textMuted; font.pixelSize: 11; elide: Text.ElideRight; width: parent.width }
                            }
                            Rectangle {
                                width: 68; height: 30; radius: Theme.radiusSm; color: Theme.accentCyan; anchors.verticalCenter: parent.verticalCenter
                                Text { anchors.centerIn: parent; text: "Play"; color: "#0A0E17"; font.pixelSize: 12; font.bold: true }
                                MouseArea { anchors.fill: parent; onClicked: root.sendRpc("POST", "/player/play", { uris: [modelData.uri] }) }
                            }
                            Rectangle {
                                width: 72; height: 30; radius: Theme.radiusSm; color: Theme.bgElevated; anchors.verticalCenter: parent.verticalCenter
                                Text { anchors.centerIn: parent; text: "+Queue"; color: Theme.textPrimary; font.pixelSize: 11 }
                                MouseArea { anchors.fill: parent; onClicked: root.sendRpc("POST", "/queue/add", { uri: modelData.uri }) }
                            }
                        }
                    }
                }
            }
        }

        // 1: SEARCH
        Item {
            anchors { fill: parent; margins: 20 }
            visible: root.currentTab === 1
            Column {
                anchors.fill: parent; spacing: 14
                Row {
                    width: parent.width; spacing: 10
                    Rectangle {
                        width: parent.width - 120; height: 42; radius: Theme.radiusMd; color: Theme.bgPanel; border.color: Theme.accentCyan; border.width: 1
                        TextInput {
                            id: searchInput
                            anchors { fill: parent; margins: 10 }
                            color: Theme.textPrimary; font.pixelSize: 14
                            onAccepted: root.sendRpc("GET", "/search", { q: text })
                            Text { anchors.verticalCenter: parent.verticalCenter; text: "Search tracks, artists, albums, playlists..."; color: Theme.textMuted; visible: !parent.text }
                        }
                    }
                    Rectangle {
                        width: 110; height: 42; radius: Theme.radiusMd; color: Theme.accentCyan
                        Text { anchors.centerIn: parent; text: "Search"; color: "#0A0E17"; font.bold: true }
                        MouseArea { anchors.fill: parent; onClicked: root.sendRpc("GET", "/search", { q: searchInput.text }) }
                    }
                }
                ListView {
                    width: parent.width; height: parent.height - 56; spacing: 8; clip: true
                    model: root.searchData.tracks || []
                    delegate: Rectangle {
                        width: parent ? parent.width : 400; height: 52; radius: Theme.radiusMd; color: Theme.bgPanel; border.color: Theme.borderSubtle; border.width: 1
                        Row {
                            anchors { fill: parent; margins: 10 }
                            spacing: 10
                            Column {
                                width: parent.width - 170; anchors.verticalCenter: parent.verticalCenter
                                Text { text: modelData.name || ""; color: Theme.textPrimary; font.pixelSize: 14; font.bold: true; elide: Text.ElideRight; width: parent.width }
                                Text { text: modelData.artist || ""; color: Theme.textMuted; font.pixelSize: 11; elide: Text.ElideRight; width: parent.width }
                            }
                            Rectangle {
                                width: 68; height: 30; radius: Theme.radiusSm; color: Theme.accentCyan; anchors.verticalCenter: parent.verticalCenter
                                Text { anchors.centerIn: parent; text: "Play"; color: "#0A0E17"; font.pixelSize: 12; font.bold: true }
                                MouseArea { anchors.fill: parent; onClicked: root.sendRpc("POST", "/player/play", { uris: [modelData.uri] }) }
                            }
                            Rectangle {
                                width: 72; height: 30; radius: Theme.radiusSm; color: Theme.bgElevated; anchors.verticalCenter: parent.verticalCenter
                                Text { anchors.centerIn: parent; text: "+Queue"; color: Theme.textPrimary; font.pixelSize: 11 }
                                MouseArea { anchors.fill: parent; onClicked: root.sendRpc("POST", "/queue/add", { uri: modelData.uri }) }
                            }
                        }
                    }
                }
            }
        }

        // 2: LIBRARY
        Item {
            anchors { fill: parent; margins: 20 }
            visible: root.currentTab === 2
            Column {
                anchors.fill: parent; spacing: 12
                Text { text: "LIKED TRACKS"; color: Theme.accentCyan; font.pixelSize: 12; font.bold: true; font.family: Theme.fontMono }
                ListView {
                    width: parent.width; height: parent.height - 28; spacing: 8; clip: true
                    model: root.libraryData.tracks || []
                    delegate: Rectangle {
                        width: parent ? parent.width : 400; height: 50; radius: Theme.radiusMd; color: Theme.bgPanel; border.color: Theme.borderSubtle; border.width: 1
                        Row {
                            anchors { fill: parent; margins: 10 }
                            Column {
                                width: parent.width - 80; anchors.verticalCenter: parent.verticalCenter
                                Text { text: modelData.name || ""; color: Theme.textPrimary; font.pixelSize: 14; font.bold: true }
                                Text { text: modelData.artist || ""; color: Theme.textMuted; font.pixelSize: 11 }
                            }
                            Rectangle {
                                width: 70; height: 30; radius: Theme.radiusSm; color: Theme.accentCyan; anchors.verticalCenter: parent.verticalCenter
                                Text { anchors.centerIn: parent; text: "Play"; color: "#0A0E17"; font.bold: true; font.pixelSize: 12 }
                                MouseArea { anchors.fill: parent; onClicked: root.sendRpc("POST", "/player/play", { uris: [modelData.uri] }) }
                            }
                        }
                    }
                }
            }
        }

        // 3: PLAYLISTS
        Item {
            anchors { fill: parent; margins: 20 }
            visible: root.currentTab === 3
            Row {
                anchors.fill: parent; spacing: 16
                ListView {
                    width: parent.width * 0.42; height: parent.height; spacing: 8; clip: true
                    model: root.playlistsData
                    delegate: Rectangle {
                        width: parent ? parent.width : 300; height: 54; radius: Theme.radiusMd; color: Theme.bgPanel; border.color: Theme.borderSubtle; border.width: 1
                        Row {
                            anchors { fill: parent; margins: 10 }
                            Column {
                                width: parent.width - 70; anchors.verticalCenter: parent.verticalCenter
                                Text { text: modelData.name || ""; color: Theme.textPrimary; font.pixelSize: 14; font.bold: true; elide: Text.ElideRight; width: parent.width }
                                Text { text: (modelData.tracks_total || 0) + " tracks"; color: Theme.textMuted; font.pixelSize: 11 }
                            }
                            Rectangle {
                                width: 64; height: 28; radius: Theme.radiusSm; color: Theme.accentCyan; anchors.verticalCenter: parent.verticalCenter
                                Text { anchors.centerIn: parent; text: "Play"; color: "#0A0E17"; font.pixelSize: 11; font.bold: true }
                                MouseArea { anchors.fill: parent; onClicked: root.sendRpc("POST", "/player/play", { context_uri: modelData.uri }) }
                            }
                        }
                        MouseArea {
                            anchors { left: parent.left; top: parent.top; bottom: parent.bottom; right: parent.right; rightMargin: 74 }
                            onClicked: {
                                root.selectedPlaylistName = modelData.name || ""
                                root.sendRpc("POST", "/playlist-tracks", { playlist_id: modelData.id })
                            }
                        }
                    }
                }
                ListView {
                    width: parent.width * 0.58 - 16; height: parent.height; spacing: 8; clip: true
                    model: root.selectedPlaylistTracks
                    delegate: Rectangle {
                        width: parent ? parent.width : 400; height: 48; radius: Theme.radiusSm; color: Theme.bgElevated
                        Row {
                            anchors { fill: parent; margins: 10 }
                            Text { text: (modelData.name || "") + " — " + (modelData.artist || ""); color: Theme.textPrimary; font.pixelSize: 13; elide: Text.ElideRight; width: parent.width - 70; anchors.verticalCenter: parent.verticalCenter }
                            Rectangle {
                                width: 62; height: 26; radius: Theme.radiusSm; color: Theme.accentCyan
                                Text { anchors.centerIn: parent; text: "Play"; color: "#0A0E17"; font.pixelSize: 11; font.bold: true }
                                MouseArea { anchors.fill: parent; onClicked: root.sendRpc("POST", "/player/play", { uris: [modelData.uri] }) }
                            }
                        }
                    }
                }
            }
        }

        // 4: QUEUE
        Item {
            anchors { fill: parent; margins: 20 }
            visible: root.currentTab === 4
            Column {
                anchors.fill: parent; spacing: 12
                Text { text: "UP NEXT IN QUEUE"; color: Theme.accentCyan; font.pixelSize: 12; font.bold: true; font.family: Theme.fontMono }
                ListView {
                    width: parent.width; height: parent.height - 28; spacing: 8; clip: true
                    model: root.queueData.queue || []
                    delegate: Rectangle {
                        width: parent ? parent.width : 400; height: 48; radius: Theme.radiusSm; color: Theme.bgPanel; border.color: Theme.borderSubtle; border.width: 1
                        Text { anchors { fill: parent; margins: 12 } text: (index + 1) + ". " + (modelData.name || "") + " — " + (modelData.artist || ""); color: Theme.textPrimary; font.pixelSize: 13; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight }
                    }
                }
            }
        }

        // 5: DEVICES (Spotify Connect + Raspotify + Bluetooth)
        Item {
            anchors { fill: parent; margins: 20 }
            visible: root.currentTab === 5
            Row {
                anchors.fill: parent; spacing: 18
                Column {
                    width: (parent.width - 18) / 2; height: parent.height; spacing: 10
                    Row {
                        width: parent.width
                        Text { text: "SPOTIFY CONNECT & RASPOTIFY"; color: Theme.accentCyan; font.pixelSize: 12; font.bold: true; font.family: Theme.fontMono; width: parent.width - 130; anchors.verticalCenter: parent.verticalCenter }
                        Rectangle {
                            width: 125; height: 28; radius: Theme.radiusSm; color: Theme.bgElevated; border.color: Theme.borderSubtle; border.width: 1
                            Text { anchors.centerIn: parent; text: "Restart raspotify"; color: Theme.textPrimary; font.pixelSize: 11 }
                            MouseArea { anchors.fill: parent; onClicked: root.sendRpc("POST", "/raspotify/restart", {}) }
                        }
                    }
                    ListView {
                        width: parent.width; height: parent.height - 38; spacing: 8; clip: true
                        model: root.devicesData.spotify_devices || []
                        delegate: Rectangle {
                            width: parent ? parent.width : 300; height: 54; radius: Theme.radiusMd; color: Theme.bgPanel; border.color: modelData.is_active ? Theme.success : Theme.borderSubtle; border.width: 1
                            Row {
                                anchors { fill: parent; margins: 10 }
                                Column {
                                    width: parent.width - 96; anchors.verticalCenter: parent.verticalCenter
                                    Text { text: modelData.name || ""; color: Theme.textPrimary; font.pixelSize: 14; font.bold: true }
                                    Text { text: (modelData.type || "") + (modelData.is_active ? " · ACTIVE" : ""); color: modelData.is_active ? Theme.success : Theme.textMuted; font.pixelSize: 11 }
                                }
                                Rectangle {
                                    width: 88; height: 30; radius: Theme.radiusSm; color: modelData.is_active ? Theme.bgElevated : Theme.accentCyan; anchors.verticalCenter: parent.verticalCenter
                                    Text { anchors.centerIn: parent; text: modelData.is_active ? "Active" : "Transfer"; color: modelData.is_active ? Theme.success : "#0A0E17"; font.pixelSize: 11; font.bold: true }
                                    MouseArea { anchors.fill: parent; onClicked: root.sendRpc("POST", "/devices/transfer", { device_id: modelData.id, play: true }) }
                                }
                            }
                        }
                    }
                }
                Column {
                    width: (parent.width - 18) / 2; height: parent.height; spacing: 10
                    Text { text: "BLUETOOTH AUDIO OUTPUTS (PIPEWIRE)"; color: Theme.accentCyan; font.pixelSize: 12; font.bold: true; font.family: Theme.fontMono }
                    ListView {
                        width: parent.width; height: parent.height - 38; spacing: 8; clip: true
                        model: (root.devicesData.bluetooth && root.devicesData.bluetooth.devices) ? root.devicesData.bluetooth.devices : []
                        delegate: Rectangle {
                            width: parent ? parent.width : 300; height: 54; radius: Theme.radiusMd; color: Theme.bgPanel; border.color: modelData.connected ? Theme.success : Theme.borderSubtle; border.width: 1
                            Row {
                                anchors { fill: parent; margins: 10 }
                                Column {
                                    width: parent.width - 96; anchors.verticalCenter: parent.verticalCenter
                                    Text { text: modelData.name || modelData.address; color: Theme.textPrimary; font.pixelSize: 14; font.bold: true }
                                    Text { text: modelData.address + (modelData.connected ? " · Connected" : ""); color: modelData.connected ? Theme.success : Theme.textMuted; font.pixelSize: 11; font.family: Theme.fontMono }
                                }
                                Rectangle {
                                    width: 88; height: 30; radius: Theme.radiusSm; color: modelData.connected ? Theme.bgElevated : Theme.accentCyan; anchors.verticalCenter: parent.verticalCenter
                                    Text { anchors.centerIn: parent; text: modelData.connected ? "Routed" : "Connect"; color: modelData.connected ? Theme.success : "#0A0E17"; font.pixelSize: 11; font.bold: true }
                                    MouseArea { anchors.fill: parent; onClicked: root.sendRpc("POST", "/bluetooth/connect", { address: modelData.address }) }
                                }
                            }
                        }
                    }
                }
            }
        }

        // 6: NOW PLAYING + FULL-SCREEN SYNCED LYRICS
        NowPlayingLyrics {
            anchors.fill: parent
            visible: root.currentTab === 6
            nowPlaying: root.nowPlayingData
            liveProgressMs: root.liveProgressMs
            onPlayPauseClicked: root.sendRpc("POST", root.nowPlayingData.is_playing ? "/player/pause" : "/player/play", {})
            onPrevClicked: root.sendRpc("POST", "/player/previous", {})
            onNextClicked: root.sendRpc("POST", "/player/next", {})
            onShuffleToggled: function(state) { root.sendRpc("POST", "/player/shuffle", { state: state }) }
            onRepeatCycled: function(nextState) { root.sendRpc("POST", "/player/repeat", { state: nextState }) }
            onVolumeChanged: function(level) { root.sendRpc("POST", "/player/volume", { volume_percent: level }) }
            onSeekRequested: function(posMs) { root.sendRpc("POST", "/player/seek", { position_ms: posMs }) }
        }
    }

    // Persistent Bottom Mini-Player Bar (tap track info to jump to Now Playing + Lyrics)
    Rectangle {
        id: miniPlayer
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
        height: 64
        color: Theme.bgPanel
        border.color: Theme.borderSubtle; border.width: 1

        Row {
            anchors { fill: parent; margins: 12 }
            spacing: 14

            Column {
                width: parent.width - 260; anchors.verticalCenter: parent.verticalCenter
                Text {
                    text: (root.nowPlayingData.track && root.nowPlayingData.track.name) ? root.nowPlayingData.track.name : "Not Playing"
                    color: Theme.textPrimary; font.pixelSize: 14; font.bold: true; elide: Text.ElideRight; width: parent.width
                }
                Text {
                    text: (root.nowPlayingData.track && root.nowPlayingData.track.artist) ? root.nowPlayingData.track.artist : "Tap to open Now Playing & Synced Lyrics"
                    color: Theme.textMuted; font.pixelSize: 11; elide: Text.ElideRight; width: parent.width
                }
                MouseArea { anchors.fill: parent; onClicked: { root.currentTab = 6; root.refreshTab(6) } }
            }

            Rectangle {
                width: 44; height: 36; radius: Theme.radiusSm; color: Theme.bgElevated; anchors.verticalCenter: parent.verticalCenter
                Text { anchors.centerIn: parent; text: "\u23EE"; color: Theme.textPrimary }
                MouseArea { anchors.fill: parent; onClicked: root.sendRpc("POST", "/player/previous", {}) }
            }
            Rectangle {
                width: 58; height: 36; radius: Theme.radiusSm; color: Theme.accentCyan; anchors.verticalCenter: parent.verticalCenter
                Text { anchors.centerIn: parent; text: root.nowPlayingData.is_playing ? "\u23F8" : "\u25B6"; color: "#0A0E17"; font.bold: true }
                MouseArea { anchors.fill: parent; onClicked: root.sendRpc("POST", root.nowPlayingData.is_playing ? "/player/pause" : "/player/play", {}) }
            }
            Rectangle {
                width: 44; height: 36; radius: Theme.radiusSm; color: Theme.bgElevated; anchors.verticalCenter: parent.verticalCenter
                Text { anchors.centerIn: parent; text: "\u23ED"; color: Theme.textPrimary }
                MouseArea { anchors.fill: parent; onClicked: root.sendRpc("POST", "/player/next", {}) }
            }
            Rectangle {
                width: 72; height: 36; radius: Theme.radiusSm; color: Theme.bgElevated; border.color: Theme.accentCyan; border.width: 1; anchors.verticalCenter: parent.verticalCenter
                Text { anchors.centerIn: parent; text: "Lyrics"; color: Theme.accentCyan; font.pixelSize: 12; font.bold: true }
                MouseArea { anchors.fill: parent; onClicked: { root.currentTab = 6; root.refreshTab(6) } }
            }
        }
    }
}
