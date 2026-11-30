import QtQuick
import QtQuick.Controls

ApplicationWindow {
    id: root
    readonly property bool isWindowed: (typeof windowedMode !== "undefined") ? Boolean(windowedMode) : false
    width: (typeof simulatedWidth !== "undefined" && simulatedWidth > 0) ? simulatedWidth : 800
    height: (typeof simulatedHeight !== "undefined" && simulatedHeight > 0) ? simulatedHeight : 480
    minimumWidth: isWindowed ? 400 : 0
    minimumHeight: isWindowed ? 240 : 0
    visible: true
    visibility: isWindowed ? Window.Windowed : Window.FullScreen
    flags: isWindowed ? Qt.Window : (Qt.Window | Qt.FramelessWindowHint)
    color: "#020617"
    title: isWindowed
           ? "Edge Access Control (Raspberry Pi Screen Simulation - " + width + "x" + height + ")"
           : "Edge Access Control"
    readonly property bool showAccessGlow: !accessController.chatExpanded
                                           && (accessController.mode === "access-granted"
                                               || accessController.mode === "access-denied")

    CameraView {
        id: cameraView
        minimized: accessController.chatCameraMinimized
        sourceUrl: cameraController.sourceUrl
        videoWidth: cameraController.videoWidth
        videoHeight: cameraController.videoHeight
        boxes: accessController.faceBoxes
        mode: accessController.mode
        preserveAspectFit: cameraController.preserveAspectFit
    }

    ChatbotView {
        id: chatbotView
        anchors.fill: parent
        z: 20
        visible: accessController.chatExpanded
        messages: accessController.committedMessages
        partialText: chatbotController.partialText
        transcribedText: chatbotController.transcribedText
        sessionName: accessController.sessionName
        roleLabel: accessController.roleLabel
        confidenceText: accessController.confidenceText
        presenceState: accessController.presenceState
        listening: chatbotController.listening
        busy: chatbotController.busy
        speaking: chatbotController.speaking
        assistantSpeaking: chatbotController.assistantSpeaking
        ragStatus: chatbotController.ragStatus
        currentNavigation: chatbotController.currentNavigation
        citations: chatbotController.citations
        muted: chatbotController.muted
        errorText: accessController.chatError
        verifying: accessController.chatVerificationActive
        userAudioLevel: chatbotController.userAudioLevel
        assistantAudioLevel: chatbotController.assistantAudioLevel
        onCloseRequested: accessController.exitChat()
        onStopAnsweringRequested: chatbotController.stopAudioPlayback()
        onToggleMuteRequested: accessController.toggleMute()
        onDismissNavigationRequested: chatbotController.clearNavigation()
        onOptionSelected: function(option) { accessController.sendMessage(option) }
        onReconnectRequested: chatbotController.reconnectVoiceLoop()
    }

    ChatbotButton {
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.rightMargin: Math.max(18, parent.width * 0.025)
        anchors.bottomMargin: Math.max(18, parent.width * 0.025)
        z: 62
        visible: !accessController.chatExpanded
        enabled: cameraController.ready && !accessController.offline
        mode: accessController.mode
        dwellProgress: accessController.dwellProgress
        onClicked: accessController.openChat()
    }

    Shortcut {
        sequence: "Esc"
        onActivated: Qt.quit()
    }

    Shortcut {
        sequence: "Ctrl+Q"
        onActivated: Qt.quit()
    }

    Shortcut {
        sequence: "F11"
        onActivated: {
            root.visibility = (root.visibility === Window.FullScreen) ? Window.Windowed : Window.FullScreen
        }
    }

    Button {
        id: exitAppButton
        text: "✕ Exit"
        z: 120
        visible: !accessController.chatExpanded
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.margins: 14
        height: 36
        font.pixelSize: 13
        font.bold: true
        contentItem: Text {
            text: exitAppButton.text
            font: exitAppButton.font
            color: "#f87171"
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
        }
        background: Rectangle {
            color: exitAppButton.down ? "#450a0a" : (exitAppButton.hovered ? "#7f1d1d" : "#1e293b")
            border.color: "#ef4444"
            border.width: 1
            radius: 8
            opacity: 0.85
        }
        onClicked: Qt.quit()
    }

    Button {
        id: repairButton
        anchors.verticalCenter: exitAppButton.verticalCenter
        anchors.left: exitAppButton.right
        anchors.leftMargin: 8
        height: 36
        z: 120
        visible: !deviceController.setupRequired && !accessController.chatExpanded
        text: "Re-Pair"
        padding: 8
        contentItem: Text {
            text: repairButton.text
            color: "#e2e8f0"
            font.pixelSize: 12
            font.bold: true
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
        }
        background: Rectangle {
            color: repairButton.down ? "#1e3a8a" : (repairButton.hovered ? "#334155" : "#1e293b")
            border.color: "#64748b"
            border.width: 1
            radius: 8
            opacity: 0.85
        }
        onClicked: repairDialog.open()
    }

    Dialog {
        id: repairDialog
        anchors.centerIn: parent
        title: "Re-Pair Device"
        modal: true
        standardButtons: Dialog.Ok | Dialog.Cancel
        Column {
            spacing: 8
            width: 320
            Text {
                width: parent.width
                text: "Clear local credentials and return to the pairing screen?"
                wrapMode: Text.WordWrap
            }
            TextField {
                id: repairPinField
                width: parent.width
                placeholderText: "Admin PIN (if configured)"
                echoMode: TextInput.Password
            }
        }
        onAccepted: {
            deviceController.resetSetup(repairPinField.text)
            repairPinField.text = ""
        }
    }

    SessionLockedOverlay {
        anchors.fill: parent
        z: 95
        visible: accessController.mode === "chat-locked"
        presenceState: accessController.presenceState
        onEndRequested: accessController.exitChat()
    }

    SetupView {
        anchors.fill: parent
        z: 98
        visible: deviceController.setupRequired && !accessController.offline
        databaseOk: deviceController.databaseOk
        modelsOk: deviceController.modelsOk
        errorText: deviceController.error
        firstTimeSetup: deviceController.firstTimeSetup
        setupDeviceId: deviceController.setupDeviceId
        setupSecret: deviceController.setupSecret
        setupLocalAddress: deviceController.setupLocalAddress
        setupDetectedLanAddress: deviceController.setupDetectedLanAddress
        setupCloudUrl: deviceController.setupCloudUrl
        cameraSourceUrl: cameraController.sourceUrl
        qrStatusText: deviceController.qrStatus
        onRefreshRequested: deviceController.refresh()
        onSetupCompleted: deviceController.completeSetup()
        onScanQrRequested: deviceController.scanQrFromCamera()
        onClaimRequested: function(cloudUrl, pairingCode, remotePush) {
            deviceController.claimSetup(cloudUrl, pairingCode, remotePush)
        }
        onProvisionRequested: function(cloudUrl, deviceId, deviceSecret, remotePush) {
            deviceController.applySetup(cloudUrl, deviceId, deviceSecret, remotePush)
        }
    }

    OfflineView {
        anchors.fill: parent
        z: 100
        visible: accessController.offline
        apiBaseUrl: apiBaseUrl
        cameraError: cameraController.error
        onRetryRequested: {
            deviceController.refresh()
            accessController.refreshState()
        }
    }

    Rectangle {
        anchors.fill: parent
        z: 110
        color: "transparent"
        border.width: root.showAccessGlow ? 12 : 0
        border.color: accessController.mode === "access-granted" ? "#22c55e" : "#ef4444"

        Behavior on border.width { NumberAnimation { duration: 140 } }
    }

    Repeater {
        model: 3
        Rectangle {
            anchors.fill: parent
            z: 109 - index
            color: "transparent"
            border.width: root.showAccessGlow ? 18 + index * 18 : 0
            border.color: accessController.mode === "access-granted" ? "#22c55e" : "#ef4444"
            opacity: root.showAccessGlow ? 0.18 / (index + 1) : 0

            SequentialAnimation on opacity {
                running: root.showAccessGlow
                loops: Animation.Infinite
                NumberAnimation { to: 0.06; duration: 520 }
                NumberAnimation { to: 0.18 / (index + 1); duration: 520 }
            }
        }
    }
}
