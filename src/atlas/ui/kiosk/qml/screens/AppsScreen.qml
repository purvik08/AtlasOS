import QtQuick
import AtlasUI 1.0
import "../components"

Item {
    id: root

    Column {
        anchors.fill: parent
        anchors.margins: 18
        spacing: 16

        Row {
            width: parent.width
            SectionHeader {
                title: "Apps & Plugins"
                subtitle: launcherModel.apps.length + " installed  ·  tap an icon to open full-screen"
                width: parent.width - 130
            }

            Rectangle {
                width: 118; height: 38; radius: Theme.radiusMd
                color: Theme.bgElevated
                border.color: Theme.accentCyan; border.width: 1
                anchors.verticalCenter: parent.verticalCenter
                Text { anchors.centerIn: parent; text: "Refresh"; color: Theme.accentCyan; font.pixelSize: 13; font.bold: true }
                MouseArea { anchors.fill: parent; onClicked: launcherModel.refresh() }
            }
        }

        GridView {
            id: appGrid
            width: parent.width
            height: parent.height - 70
            cellWidth: 224
            cellHeight: 164
            clip: true
            model: launcherModel.apps

            delegate: Item {
                width: appGrid.cellWidth
                height: appGrid.cellHeight

                Rectangle {
                    anchors.fill: parent
                    anchors.margins: 8
                    radius: Theme.radiusLg
                    color: Theme.bgPanel
                    border.color: modelData.running ? Theme.success : (modelData.needs_consent ? Theme.warning : Theme.borderSubtle)
                    border.width: modelData.running ? 2 : 1

                    Column {
                        anchors.centerIn: parent
                        spacing: 10
                        width: parent.width - 24

                        Text {
                            visible: !(modelData.icon && modelData.icon.indexOf("file:") === 0)
                            text: modelData.icon || "\u25A3"
                            font.pixelSize: 38
                            color: modelData.running ? Theme.success : Theme.accentCyan
                            anchors.horizontalCenter: parent.horizontalCenter
                        }

                        Image {
                            visible: modelData.icon && modelData.icon.indexOf("file:") === 0
                            source: (modelData.icon && modelData.icon.indexOf("file:") === 0) ? modelData.icon : ""
                            width: 44; height: 44
                            fillMode: Image.PreserveAspectFit
                            anchors.horizontalCenter: parent.horizontalCenter
                        }

                        Text {
                            text: modelData.name || modelData.id
                            color: Theme.textPrimary
                            font.pixelSize: 15
                            font.bold: true
                            elide: Text.ElideRight
                            horizontalAlignment: Text.AlignHCenter
                            width: parent.width
                        }

                        Text {
                            text: modelData.running ? "Running" : (modelData.needs_consent ? "Needs Consent" : ("v" + modelData.version))
                            color: modelData.running ? Theme.success : (modelData.needs_consent ? Theme.warning : Theme.textMuted)
                            font.pixelSize: 11
                            font.family: Theme.fontMono
                            horizontalAlignment: Text.AlignHCenter
                            width: parent.width
                        }
                    }

                    MouseArea {
                        anchors.fill: parent
                        onClicked: launcherModel.launchApp(modelData.id)
                    }
                }
            }
        }
    }
}
