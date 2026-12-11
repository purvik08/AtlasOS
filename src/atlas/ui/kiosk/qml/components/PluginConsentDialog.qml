import QtQuick
import AtlasUI 1.0

// Modal overlay for explicit plugin permission consent on the kiosk screen.
Rectangle {
    id: root
    anchors.fill: parent
    color: "#CC06090F"
    visible: launcherModel.pendingConsents.length > 0
    z: 95

    property var currentRequest: launcherModel.pendingConsents.length > 0 ? launcherModel.pendingConsents[0] : null
    property bool dangerousChecked: false

    onCurrentRequestChanged: dangerousChecked = false

    MouseArea { anchors.fill: parent } // Catch background clicks

    Rectangle {
        width: Math.min(parent.width - 80, 620)
        height: contentCol.implicitHeight + 48
        anchors.centerIn: parent
        radius: Theme.radiusLg
        color: Theme.bgPanel
        border.color: (currentRequest && currentRequest.dangerous_permissions && currentRequest.dangerous_permissions.length > 0) ? Theme.danger : Theme.accentCyan
        border.width: 2

        Column {
            id: contentCol
            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 24 }
            spacing: 14

            Text {
                text: "Plugin Permission Request"
                color: Theme.accentCyan
                font.pixelSize: 13
                font.family: Theme.fontMono
                font.bold: true
            }

            Text {
                text: currentRequest ? (currentRequest.plugin + " (v" + currentRequest.version + ")") : ""
                color: Theme.textPrimary
                font.pixelSize: 22
                font.bold: true
            }

            Text {
                text: (currentRequest && currentRequest.description) ? currentRequest.description : "This plugin requests the permissions below to run in an isolated sandbox."
                color: Theme.textMuted
                font.pixelSize: 13
                wrapMode: Text.WordWrap
                width: parent.width
            }

            Column {
                width: parent.width
                spacing: 6

                Repeater {
                    model: currentRequest ? currentRequest.permission_details : []
                    delegate: Rectangle {
                        width: parent.width
                        height: 44
                        radius: Theme.radiusSm
                        color: Theme.bgElevated
                        border.color: modelData.dangerous ? Theme.danger : Theme.borderSubtle
                        border.width: 1

                        Row {
                            anchors { fill: parent; margins: 10 }
                            spacing: 10
                            Rectangle {
                                width: 78; height: 22; radius: 4
                                color: modelData.dangerous ? Theme.danger : Theme.accentCyan
                                anchors.verticalCenter: parent.verticalCenter
                                Text {
                                    anchors.centerIn: parent
                                    text: (modelData.risk || "perm").toUpperCase()
                                    color: "#0A0E17"
                                    font.pixelSize: 10
                                    font.bold: true
                                    font.family: Theme.fontMono
                                }
                            }
                            Column {
                                anchors.verticalCenter: parent.verticalCenter
                                Text { text: modelData.name; color: Theme.textPrimary; font.pixelSize: 13; font.bold: true }
                                Text { text: modelData.description; color: Theme.textMuted; font.pixelSize: 11 }
                            }
                        }
                    }
                }
            }

            // Explicit confirmation checkbox for dangerous permissions (e.g. shell / reboot)
            Rectangle {
                visible: currentRequest && currentRequest.dangerous_permissions && currentRequest.dangerous_permissions.length > 0
                width: parent.width
                height: 42
                radius: Theme.radiusSm
                color: "#22FF4444"
                border.color: Theme.danger
                border.width: 1

                Row {
                    anchors { fill: parent; margins: 10 }
                    spacing: 10
                    Rectangle {
                        width: 20; height: 20; radius: 4
                        color: root.dangerousChecked ? Theme.danger : "transparent"
                        border.color: Theme.danger; border.width: 2
                        anchors.verticalCenter: parent.verticalCenter
                        Text { anchors.centerIn: parent; text: root.dangerousChecked ? "\u2713" : ""; color: "#FFFFFF"; font.bold: true }
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Confirm dangerous host permissions (" + (currentRequest ? currentRequest.dangerous_permissions.join(", ") : "") + ")"
                        color: Theme.textPrimary
                        font.pixelSize: 12
                        font.bold: true
                    }
                }
                MouseArea {
                    anchors.fill: parent
                    onClicked: root.dangerousChecked = !root.dangerousChecked
                }
            }

            Row {
                width: parent.width
                spacing: 12
                layoutDirection: Qt.RightToLeft

                Rectangle {
                    property bool hasDanger: currentRequest && currentRequest.dangerous_permissions && currentRequest.dangerous_permissions.length > 0
                    property bool canAllow: !hasDanger || root.dangerousChecked
                    width: 150; height: 42; radius: Theme.radiusMd
                    color: canAllow ? Theme.accentCyan : Theme.bgElevated
                    opacity: canAllow ? 1.0 : 0.45
                    Text { anchors.centerIn: parent; text: "Allow"; color: parent.canAllow ? "#0A0E17" : Theme.textMuted; font.pixelSize: 14; font.bold: true }
                    MouseArea {
                        anchors.fill: parent
                        enabled: parent.canAllow
                        onClicked: launcherModel.approveConsent(currentRequest.plugin, root.dangerousChecked)
                    }
                }

                Rectangle {
                    width: 150; height: 42; radius: Theme.radiusMd
                    color: Theme.bgElevated
                    border.color: Theme.borderSubtle; border.width: 1
                    Text { anchors.centerIn: parent; text: "Deny"; color: Theme.textPrimary; font.pixelSize: 14 }
                    MouseArea {
                        anchors.fill: parent
                        onClicked: launcherModel.denyConsent(currentRequest.plugin)
                    }
                }
            }
        }
    }
}
