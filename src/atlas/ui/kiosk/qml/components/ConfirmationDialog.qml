import QtQuick
import AtlasUI 1.0

// On-screen confirmation dialog for AI-triggered high-risk actions.
Rectangle {
    id: root
    anchors.fill: parent
    color: "#D606090F"
    visible: launcherModel.pendingConfirmations.length > 0
    z: 98

    property var currentItem: launcherModel.pendingConfirmations.length > 0 ? launcherModel.pendingConfirmations[0] : null

    MouseArea { anchors.fill: parent }

    Rectangle {
        width: Math.min(parent.width - 80, 600)
        height: bodyCol.implicitHeight + 48
        anchors.centerIn: parent
        radius: Theme.radiusLg
        color: Theme.bgPanel
        border.color: Theme.danger
        border.width: 2

        Column {
            id: bodyCol
            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 24 }
            spacing: 14

            Row {
                spacing: 10
                Rectangle {
                    width: 90; height: 24; radius: 4
                    color: Theme.danger
                    Text {
                        anchors.centerIn: parent
                        text: currentItem ? (currentItem.risk_level || "HIGH").toUpperCase() : "HIGH"
                        color: "#FFFFFF"
                        font.pixelSize: 11
                        font.bold: true
                        font.family: Theme.fontMono
                    }
                }
                Text {
                    text: "AI Action Requires On-Screen Confirmation"
                    color: Theme.textPrimary
                    font.pixelSize: 18
                    font.bold: true
                    anchors.verticalCenter: parent.verticalCenter
                }
            }

            Text {
                text: currentItem ? ("Tool: " + currentItem.tool_name + "  ·  Source: " + currentItem.plugin_name) : ""
                color: Theme.accentCyan
                font.pixelSize: 14
                font.family: Theme.fontMono
            }

            Text {
                text: currentItem ? currentItem.description : ""
                color: Theme.textPrimary
                font.pixelSize: 14
                wrapMode: Text.WordWrap
                width: parent.width
            }

            Rectangle {
                width: parent.width
                height: Math.min(130, Math.max(48, argsText.implicitHeight + 16))
                radius: Theme.radiusSm
                color: Theme.bgElevated
                border.color: Theme.borderSubtle; border.width: 1

                Text {
                    id: argsText
                    anchors { fill: parent; margins: 10 }
                    text: currentItem ? (currentItem.argumentsJson || "{}") : "{}"
                    color: Theme.textMuted
                    font.pixelSize: 12
                    font.family: Theme.fontMono
                    wrapMode: Text.WrapAnywhere
                }
            }

            Row {
                width: parent.width
                spacing: 12
                layoutDirection: Qt.RightToLeft

                Rectangle {
                    width: 170; height: 44; radius: Theme.radiusMd
                    color: Theme.danger
                    Text { anchors.centerIn: parent; text: "Confirm Action"; color: "#FFFFFF"; font.pixelSize: 14; font.bold: true }
                    MouseArea {
                        anchors.fill: parent
                        onClicked: launcherModel.approveConfirmation(currentItem.confirmation_id)
                    }
                }

                Rectangle {
                    width: 150; height: 44; radius: Theme.radiusMd
                    color: Theme.bgElevated
                    border.color: Theme.borderSubtle; border.width: 1
                    Text { anchors.centerIn: parent; text: "Cancel"; color: Theme.textPrimary; font.pixelSize: 14 }
                    MouseArea {
                        anchors.fill: parent
                        onClicked: launcherModel.denyConfirmation(currentItem.confirmation_id)
                    }
                }
            }
        }
    }
}
