import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Ui as Ui
import "Model.js" as Model

// Bandwidth Usage: Bar widget and host for the panel
Ui.BarWidget {
  id: root
  moduleName: "theju-bot.bandwidth"

  readonly property var panel: panelLoader.item
  readonly property string markGlyph: "󱘖"

  readonly property double todayTotal: panel ? panel.todayTotal : 0
  readonly property double currentDownBps: panel ? panel.currentDownBps : 0
  readonly property double currentUpBps: panel ? panel.currentUpBps : 0
  readonly property string status: panel ? panel.status : "ok"

  // 0: Total data for the day
  // 1: Current data download speed
  // 2: Current data upload speed
  property int displayMode: 0

  readonly property string pillText: {
    if (root.status === "error") return root.markGlyph + " !"
    if (root.displayMode === 1) {
      return root.markGlyph + " ↓ " + Model.formatSpeed(root.currentDownBps)
    } else if (root.displayMode === 2) {
      return root.markGlyph + " ↑ " + Model.formatSpeed(root.currentUpBps)
    } else {
      return root.markGlyph + " " + Model.formatBytes(root.todayTotal, 2)
    }
  }

  readonly property var verticalLines: {
    if (root.status === "error") return [root.markGlyph, "!"]
    var raw = root.displayMode === 1
      ? Model.formatSpeed(root.currentDownBps)
      : (root.displayMode === 2
          ? Model.formatSpeed(root.currentUpBps)
          : Model.formatBytes(root.todayTotal, 2))
    var parts = String(raw || "").split(" ")
    var num = parts[0] || "0"
    var unit = parts[1] || ""
    if (root.displayMode === 1) return [root.markGlyph, "↓" + num, unit]
    if (root.displayMode === 2) return [root.markGlyph, "↑" + num, unit]
    return unit ? [root.markGlyph, num, unit] : [root.markGlyph, num]
  }

  // Panel routing contract
  readonly property bool opened: panel ? panel.opened === true : false
  readonly property bool popoutSwitchClosing: panel ? panel.popoutSwitchClosing === true : false

  function open() { if (panel) panel.open() }
  function close() { if (panel) panel.close() }
  function togglePanel() { if (panel) panel.toggle() }
  function closeForPopoutSwitch() { if (panel) panel.closeForPopoutSwitch() }
  function refresh() { if (panel) panel.refresh() }

  function injectPanel() {
    var target = panelLoader.item
    if (!target) return
    if ("bar" in target) target.bar = root.bar
    if ("settings" in target) target.settings = root.settings
    if ("anchorItem" in target) target.anchorItem = button
    if ("hostWidget" in target) target.hostWidget = root
  }

  implicitWidth: root.vertical ? root.barSize : button.implicitWidth
  implicitHeight: button.implicitHeight

  onBarChanged: injectPanel()
  onSettingsChanged: injectPanel()

  Loader {
    id: panelLoader
    active: true
    source: Qt.resolvedUrl("Panel.qml")
    visible: false
    onLoaded: {
      root.injectPanel()
      Qt.callLater(root.injectPanel)
    }
  }

  IpcHandler {
    target: "theju-bot.bandwidth"
    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.togglePanel() }
    function refresh(): void { root.refresh() }
  }

  IpcHandler {
    target: "bandwhich-usage"
    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.togglePanel() }
    function refresh(): void { root.refresh() }
  }

  Ui.WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.vertical ? "" : root.pillText
    labelVisible: !root.vertical
    fixedWidth: root.vertical ? root.barSize : -1
    fixedHeight: root.vertical ? root.verticalLines.length * Style.bar.iconSlot : -1
    horizontalMargin: 6
    hasVisualContent: root.vertical ? root.verticalLines.length > 0 : text !== ""
    tooltipText: panel && panel.status === "error"
      ? (panel.errorMessage || (panel.errorType === "not_installed" ? "bandwhich is not installed (sudo pacman -S bandwhich)" : "bandwhich permission required"))
      : (root.displayMode === 0 ? "Total Today: " + Model.formatBytes(root.todayTotal, 2)
          : (root.displayMode === 1 ? "Download Speed: " + Model.formatSpeed(root.currentDownBps)
             : "Upload Speed: " + Model.formatSpeed(root.currentUpBps)))
        + " (Right-click to cycle)\n"
        + "Today: ↓ " + Model.formatBytes(panel ? panel.todayDown : 0, 2) + "  ↑ " + Model.formatBytes(panel ? panel.todayUp : 0, 2) + "\n"
        + "Live: ↓ " + Model.formatSpeed(root.currentDownBps) + "  ↑ " + Model.formatSpeed(root.currentUpBps)

    onPressed: function(b) {
      if (b === Qt.RightButton) {
        root.displayMode = (root.displayMode + 1) % 3
      } else {
        root.togglePanel()
      }
    }

    Column {
      visible: root.vertical
      anchors.fill: parent

      Repeater {
        model: root.verticalLines

        Ui.OpticalGlyph {
          required property string modelData
          width: button.width
          height: Style.bar.iconSlot
          text: modelData
          fontFamily: button.fontFamily
          fontSize: modelData.length > 4
            ? button.fontSize * 0.68
            : (modelData.length > 3 ? button.fontSize * 0.78 : button.fontSize)
          paintedSize: modelData === root.markGlyph ? Style.bar.iconSize : 0
          color: button.foreground
        }
      }
    }
  }
}
