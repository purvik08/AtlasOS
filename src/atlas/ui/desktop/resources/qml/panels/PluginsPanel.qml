import QtQuick 2.15
import QtQuick.Controls 2.15
import QtQuick.Layouts 1.15

Item {
    id: root
    property var apiService
    property var plugins: []

    Connections {
        target: apiService
        function onPluginsChanged() {
            root.plugins = apiService ? apiService.plugins : []
        }
    }

    Component.onCompleted: {
        if (apiService) apiService.fetch_plugins()
    }

    ScrollView {
        anchors.fill: parent
        clip: true

        ColumnLayout {
            width: root.width - 48
            x: 24
            y: 24
            spacing: 16

            RowLayout {
                Layout.fillWidth: true
                Text {
                    text: "Plugins"
                    font.pixelSize: 28
                    font.bold: true
                    color: "#f8f8f2"
                }
                Item { Layout.fillWidth: true }
                Button {
                    text: "Refresh"
                    onClicked: if (apiService) apiService.fetch_plugins()
                }
            }

            Text {
                visible: root.plugins.length === 0
                text: "No plugins installed."
                color: "#6272a4"
                font.pixelSize: 14
            }

            Repeater {
                model: root.plugins
                Rectangle {
                    Layout.fillWidth: true
                    height: 80
                    radius: 8
                    color: "#282a36"
                    border.color: "#44475a"
                    border.width: 1

                    RowLayout {
                        anchors.fill: parent
                        anchors.margins: 16
                        spacing: 12
                        ColumnLayout {
                            Layout.fillWidth: true
                            Text {
                                text: (modelData.name || "") + " v" + (modelData.version || "")
                                color: "#f8f8f2"
                                font.bold: true
                                font.pixelSize: 15
                            }
                            Text {
                                text: modelData.description || ""
                                color: "#bd93f9"
                                font.pixelSize: 12
                            }
                        }
                        Button {
                            text: modelData.enabled ? "Disable" : "Enable"
                            onClicked: {
                                if (!apiService) return
                                if (modelData.enabled) apiService.disable_plugin(modelData.name)
                                else apiService.enable_plugin(modelData.name)
                            }
                        }
                    }
                }
            }
        }
    }
}
