import QtQuick
import QtQuick.Controls
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// T3 Inbox: how many T3 Code threads wait on you, as T3's sidebar inbox counts
// them (not settled, not snoozed, not working; delegated threads stay out),
// on this machine and on the remotes listed in `remotes` (label=ssh-target).
//
// Bar: T3 mark + count of waiting threads. The mark turns accent while an active
// thread is newly done and unread, and pulses while one waits on your input or
// approval. Hover: waiting · unread · needs input · snoozed · working.
// Left click: panel listing the threads per machine; a row opens that thread
// in the T3 Code desktop app (t3code:// deep link). Right click, or Enter in
// the panel: focus the T3 Code window (launch it when it is not running).
// Middle click or `r`: refresh now.
//
// Data comes from `t3-inbox-status`, beside this file: read-only SQLite
// queries, never a write. Every string it returns is shown as plain text.
Panel {
    id: root
    moduleName: "prasquier.t3-inbox"
    ipcTarget: "prasquier.t3-inbox"

    Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

    readonly property color foreground: Commons.Color.popups.text
    readonly property color dim: Qt.darker(foreground, 1.55)
    readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family

    // Settings (shell.json). `remotes`: space-separated `label=ssh-target`.
    readonly property var remotes: String(setting("remotes", "")).split(/\s+/).filter(function(s) {
        return /^[A-Za-z0-9_.-]{1,32}=[A-Za-z0-9_][A-Za-z0-9_.@:-]{0,127}$/.test(s)
    })
    // `demo`: made-up threads, to try the widget or take screenshots.
    readonly property bool demo: setting("demo", false) === true
    readonly property string windowClass: String(setting("windowClass", "com.t3tools.T3Code"))
    readonly property string desktopId: String(setting("desktopId", "com.t3tools.T3Code"))
    readonly property int pollIntervalMs: {
        var raw = Number(setting("interval", 30))
        return Math.max(5, isFinite(raw) && raw > 0 ? raw : 30) * 1000
    }
    readonly property string scriptPath: String(Qt.resolvedUrl("t3-inbox-status")).replace(/^file:\/\//, "")

    property bool loaded: false
    property int waiting: 0   // T3's inbox section: neither working nor snoozed
    property int unread: 0    // newly done and unread, not snoozed, working, or settled
    property int needsInput: 0 // waiting on your input or approval, not snoozed or working
    property int snoozed: 0
    property int running: 0
    property var offline: []
    property var machines: []
    property bool showSnoozed: false

    implicitWidth: button.implicitWidth
    implicitHeight: button.implicitHeight

    onOpenedChanged: if (opened) refresh()

    function refresh() {
        if (!poller.running) poller.running = true
    }

    function applyOutput(raw) {
        var obj = null
        try { obj = JSON.parse(String(raw || "").trim()) } catch (e) { }
        if (!obj || !Array.isArray(obj.machines)) {
            loaded = false
            machines = []
            return
        }
        waiting = Number(obj.waiting) || 0
        unread = Number(obj.unread) || 0
        needsInput = Number(obj.needsInput) || 0
        snoozed = Number(obj.snoozed) || 0
        running = Number(obj.running) || 0
        offline = Array.isArray(obj.offline) ? obj.offline : []
        machines = obj.machines
        loaded = true
    }

    function focusApp() {
        root.close()
        Quickshell.execDetached(["omarchy-launch-or-focus", root.windowClass, "--", "gtk-launch", root.desktopId])
    }

    function openThread(url) {
        if (!/^t3code:\/\/threads\/[A-Za-z0-9-]+\/[^\s]+$/.test(url)) { focusApp(); return }
        root.close()
        // The deep link navigates the running app; then bring its window forward.
        Quickshell.execDetached(["gio", "open", url])
        Quickshell.execDetached(["omarchy-launch-or-focus", root.windowClass, "--", "gtk-launch", root.desktopId])
    }

    function wakeLabel(iso) {
        var d = new Date(iso)
        if (isNaN(d.getTime())) return ""
        return d.toLocaleString(Qt.locale(Commons.I18n.formatLocale), "ddd d MMM HH:mm")
    }

    function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)) }

    readonly property string tooltip: !loaded ? strings.t("tooltip.unknown")
        : strings.tn("tooltip.awake", waiting).arg(Commons.I18n.formatNumber(waiting))
          + (unread > 0 ? " · " + strings.tn("tooltip.unread", unread).arg(Commons.I18n.formatNumber(unread)) : "")
          + (needsInput > 0 ? " · " + strings.tn("tooltip.needsInput", needsInput).arg(Commons.I18n.formatNumber(needsInput)) : "")
          + " · " + strings.tn("tooltip.snoozed", snoozed).arg(Commons.I18n.formatNumber(snoozed))
          + (running > 0 ? " · " + strings.tn("tooltip.running", running).arg(Commons.I18n.formatNumber(running)) : "")
          + (offline.length > 0 ? "\n" + strings.t("tooltip.offline").arg(offline.join(", ")) : "")

    // T3 mark, then the count. Drawn over a label-less WidgetButton, which
    // keeps the bar's hover, tooltip and press feedback: BarIconButton would
    // put the label left of the mark.
    WidgetButton {
        id: button
        anchors.fill: parent
        bar: root.bar
        text: ""
        hasVisualContent: true
        fixedWidth: markRow.implicitWidth + 2 * scaledHorizontalMargin
        tooltipText: root.tooltip
        dimmed: !root.loaded || root.offline.length > 0
        useActiveColor: false

        Row {
            id: markRow
            anchors.centerIn: parent
            spacing: Style.space(5)
            scale: button.pressScale

            T3Mark {
                id: t3mark
                anchors.verticalCenter: parent.verticalCenter
                iconSize: Style.bar.iconFont
                markColor: root.loaded && (root.needsInput > 0 || root.unread > 0)
                           ? Commons.Color.accent : button.foreground

                // Input and approval wait on you, so they breathe; unread done stays solid.
                SequentialAnimation on opacity {
                    running: root.loaded && root.needsInput > 0
                    loops: Animation.Infinite
                    alwaysRunToEnd: true
                    NumberAnimation { from: 1.0; to: 0.35; duration: 650; easing.type: Easing.InOutSine }
                    NumberAnimation { from: 0.35; to: 1.0; duration: 650; easing.type: Easing.InOutSine }
                    onStopped: t3mark.opacity = 1
                }
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                visible: text !== ""
                text: root.loaded && root.waiting > 0 ? Commons.I18n.formatNumber(root.waiting) : ""
                textFormat: Text.PlainText
                color: button.foreground
                font.family: button.fontFamily
                font.pixelSize: button.fontSize
            }
        }
        onPressed: function(buttonCode) {
            if (buttonCode === Qt.RightButton) root.focusApp()
            else if (buttonCode === Qt.MiddleButton) root.refresh()
            else root.toggle()
        }
    }

    component Label: Text {
        textFormat: Text.PlainText
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.body
        elide: Text.ElideRight
    }

    // One thread row: running dot, pin, title, wake date when snoozed.
    component ThreadRow: Item {
        id: row
        required property var thread
        width: parent ? parent.width : 0
        implicitHeight: Style.space(26)

        Rectangle {
            anchors.fill: parent
            radius: Style.space(4)
            color: root.foreground
            opacity: hover.hovered ? 0.08 : 0
        }

        Row {
            anchors.fill: parent
            anchors.leftMargin: Style.space(6)
            anchors.rightMargin: Style.space(6)
            spacing: Style.space(8)

            Label {
                id: mark
                anchors.verticalCenter: parent.verticalCenter
                width: Style.space(14)
                text: row.thread.needsInput ? "?" : (row.thread.unread ? "✓"
                      : (row.thread.running ? "●" : (row.thread.pinned ? "󰐃" : "")))
                color: row.thread.needsInput || row.thread.unread || row.thread.running
                       ? Commons.Color.accent : root.dim
            }
            Label {
                id: wake
                anchors.verticalCenter: parent.verticalCenter
                visible: row.thread.snoozed
                text: row.thread.snoozed ? root.wakeLabel(row.thread.snoozedUntil) : ""
                color: root.dim
                font.pixelSize: Style.font.caption
                elide: Text.ElideNone
            }
            Label {
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - mark.width - (wake.visible ? wake.implicitWidth + parent.spacing : 0) - parent.spacing
                text: row.thread.title
                color: row.thread.snoozed ? root.dim : root.foreground
            }
        }

        HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
        TapHandler { onTapped: root.openThread(String(row.thread.url || "")) }
    }

    KeyboardPanel {
        id: panel
        anchorItem: button
        owner: root
        bar: root.bar
        open: root.opened
        focusTarget: keys
        contentWidth: panel.fittedContentWidth(Style.space(460))
        contentHeight: panel.fittedContentHeight(column.implicitHeight, Style.space(640))

        PanelKeyCatcher {
            id: keys
            anchors.fill: parent

            onMoveRequested: function(dx, dy) {
                if (dy !== 0)
                    flick.contentY = root.clamp(flick.contentY + dy * Style.space(52), 0,
                                                Math.max(0, flick.contentHeight - flick.height))
            }
            onActivateRequested: root.focusApp()
            onCloseRequested: root.close()
            onTabRequested: function(direction) { root.switchPanel(direction) }
            onTextKey: function(t) {
                if (t === "r" || t === "R") root.refresh()
                else if (t === "s" || t === "S") root.showSnoozed = !root.showSnoozed
            }

            Flickable {
                id: flick
                anchors.fill: parent
                contentWidth: width
                contentHeight: column.implicitHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                flickableDirection: Flickable.VerticalFlick
                interactive: contentHeight > height
                ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                Column {
                    id: column
                    width: flick.width
                    spacing: Style.space(8)

                    Item {
                        width: parent.width
                        implicitHeight: Math.max(title.implicitHeight, openButton.implicitHeight)

                        Label {
                            id: title
                            anchors.left: parent.left
                            anchors.right: openButton.left
                            anchors.verticalCenter: parent.verticalCenter
                            text: (root.loaded ? strings.tn("panel.title", root.waiting).arg(Commons.I18n.formatNumber(root.waiting))
                                               : strings.t("tooltip.unknown"))
                                  + (poller.running ? "  …" : "")
                            font.bold: true
                        }
                        PanelActionButton {
                            id: openButton
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            iconText: "󰏌"
                            tooltipText: strings.t("panel.open")
                            foreground: root.foreground
                            onClicked: root.focusApp()
                        }
                    }

                    Label {
                        visible: root.loaded
                        width: parent.width
                        text: strings.t("panel.summary")
                              .arg(Commons.I18n.formatNumber(root.needsInput))
                              .arg(Commons.I18n.formatNumber(root.unread))
                              .arg(Commons.I18n.formatNumber(root.running))
                              .arg(Commons.I18n.formatNumber(root.snoozed))
                        color: root.dim
                    }

                    Repeater {
                        model: root.machines

                        delegate: Column {
                            id: machine
                            required property var modelData
                            readonly property var awakeThreads: (modelData.threads || []).filter(function(t) { return !t.snoozed })
                            width: column.width
                            spacing: Style.space(2)

                            PanelSeparator { foreground: root.foreground }

                            PanelSectionHeader {
                                width: parent.width
                                text: machine.modelData.ok
                                      ? strings.t("panel.machine").arg(String(machine.modelData.label))
                                            .arg(Commons.I18n.formatNumber(Number(machine.modelData.waiting) || 0))
                                            .arg(Commons.I18n.formatNumber(Number(machine.modelData.needsInput) || 0))
                                            .arg(Commons.I18n.formatNumber(Number(machine.modelData.unread) || 0))
                                            .arg(Commons.I18n.formatNumber(Number(machine.modelData.running) || 0))
                                            .arg(Commons.I18n.formatNumber(Number(machine.modelData.snoozed) || 0))
                                      : strings.t("panel.offline").arg(String(machine.modelData.label))
                                foreground: root.foreground
                                fontFamily: root.fontFamily
                            }

                            Label {
                                visible: machine.modelData.ok && machine.awakeThreads.length === 0
                                text: strings.t("panel.empty")
                                color: root.dim
                                leftPadding: Style.space(6)
                            }

                            Repeater {
                                model: machine.awakeThreads
                                delegate: ThreadRow { required property var modelData; thread: modelData }
                            }

                            Repeater {
                                model: root.showSnoozed ? (machine.modelData.threads || []).filter(function(t) { return t.snoozed }) : []
                                delegate: ThreadRow { required property var modelData; thread: modelData }
                            }

                            // The list is capped; the counts above stay exact.
                            Label {
                                visible: (Number(machine.modelData.truncated) || 0) > 0
                                width: parent.width
                                leftPadding: Style.space(6)
                                text: strings.tn("panel.more", Number(machine.modelData.truncated) || 0)
                                      .arg(Commons.I18n.formatNumber(Number(machine.modelData.truncated) || 0))
                                color: root.dim
                            }
                        }
                    }

                    PanelSeparator { foreground: root.foreground; visible: root.snoozed > 0 }

                    Label {
                        visible: root.snoozed > 0
                        width: parent.width
                        text: (root.showSnoozed ? "▾ " : "▸ ")
                              + strings.tn("panel.snoozed", root.snoozed).arg(Commons.I18n.formatNumber(root.snoozed))
                        color: root.dim
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: root.showSnoozed = !root.showSnoozed
                        }
                    }
                }
            }
        }
    }

    Process {
        id: poller
        command: [root.scriptPath].concat(root.demo ? ["--demo"] : root.remotes)
        stdout: StdioCollector {
            waitForEnd: true
            onStreamFinished: root.applyOutput(text)
        }
    }

    Timer {
        interval: root.pollIntervalMs
        running: true
        repeat: true
        triggeredOnStart: true
        onTriggered: root.refresh()
    }
}
