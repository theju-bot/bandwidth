import QtQuick
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui as Ui
import "Model.js" as Model

// Bandwidth Usage: Bar widget and host for the panel
Ui.BarWidget {
  id: root
  moduleName: "theju-bot.bandwidth"

  readonly property string pluginDir: {
    var s = String(Qt.resolvedUrl(".")).replace(/^file:\/\//, "").replace(/\/$/, "");
    try { return decodeURIComponent(s); } catch (e) { return s; }
  }

  // Only one live bar widget instance across all monitors owns the background
  // collector daemon, status polling, and canonical ShellIpc registration.
  readonly property bool isPrimary: root.bar && typeof root.bar.moduleWidgets === "function"
    ? ((root.bar.moduleWidgets(root.moduleName)[0] || root) === root)
    : true
  property bool _ready: false

  readonly property var panel: panelLoader.item
  readonly property string markGlyph: "󱘖"

  // Live bandwidth state (populated by primary instance and broadcast to peers)
  property double todayDown: 0
  property double todayUp: 0
  property double todayTotal: 0
  property double currentDownBps: 0
  property double currentUpBps: 0
  property double currentTotalBps: 0

  property string status: "ok"
  property string errorMessage: ""
  property string errorType: ""
  property string warningMessage: ""
  property string binaryPath: ""
  property bool broadCapabilityGrant: false
  property var overviewApps: []
  property var currentApps: []
  property var daysHistory: []
  property var upHistory: []
  property var downHistory: []
  property var _upTimedHistory: []
  property var _downTimedHistory: []
  readonly property int historyWindowMs: 30000
  readonly property int maxHistorySamples: 20
  property var lastSnapshot: null

  property bool panelRequested: false
  property bool pendingOpen: false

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
          : Model.formatBytes(root.todayTotal, 1))
    var parts = String(raw || "").split(" ")
    var num = parts[0] || "0"
    var unit = parts[1] || ""
    if (root.displayMode === 1) return [root.markGlyph, "↓" + num, unit]
    if (root.displayMode === 2) return [root.markGlyph, "↑" + num, unit]
    return unit ? [root.markGlyph, num, unit] : [root.markGlyph, num]
  }

  readonly property real openPanelIndicatorWidth: button.labelWidth
  readonly property real openPanelIndicatorHeight: Math.max(Style.space(10), Math.round(Style.bar.iconSlot * 0.55))

  // Panel routing contract
  readonly property bool opened: root.panel ? root.panel.opened === true : false
  readonly property bool popoutSwitchClosing: root.panel ? root.panel.popoutSwitchClosing === true : false

  function open() {
    root.pendingOpen = true
    if (!root.panelRequested) {
      root.panelRequested = true
    }
    if (panelLoader.item && root.pendingOpen) {
      root.pendingOpen = false
      root.injectPanel()
      panelLoader.item.open()
    }
  }

  function close() {
    root.pendingOpen = false
    if (root.panel) root.panel.close()
  }

  function togglePanel() {
    if (root.opened) root.close()
    else root.open()
  }

  function closeForPopoutSwitch() {
    root.pendingOpen = false
    if (root.panel) root.panel.closeForPopoutSwitch()
  }

  function applySnapshot(d) {
    if (!d) return
    var isNewSnapshot = (d !== root.lastSnapshot)
    root.lastSnapshot = d
    if (d.today_down !== undefined) root.todayDown = Number(d.today_down) || 0
    if (d.today_up !== undefined) root.todayUp = Number(d.today_up) || 0
    if (d.total !== undefined || d.today_down !== undefined || d.today_up !== undefined) {
      root.todayTotal = Number(d.total) || (root.todayDown + root.todayUp)
    }
    root.currentDownBps = Number(d.current_down_bps) || 0
    root.currentUpBps = Number(d.current_up_bps) || 0
    root.currentTotalBps = Number(d.current_total_bps) || (root.currentDownBps + root.currentUpBps)
    root.status = d.status || "ok"
    root.errorMessage = d.error || ""
    root.warningMessage = d.warning || ""
    root.binaryPath = d.binary_path || ""
    root.broadCapabilityGrant = Boolean(d.broad_capability_grant)
    if (root.status === "error") {
      root.errorType = d.error_type || (root.errorMessage.indexOf("not installed") !== -1 ? "not_installed" : "error")
    } else {
      root.errorType = ""
    }
    if (d.overview_apps !== undefined) root.overviewApps = d.overview_apps || []
    if (d.current_apps !== undefined) root.currentApps = d.current_apps || []
    if (d.days !== undefined) root.daysHistory = d.days || []
    if (isNewSnapshot && root.status !== "error") {
      var nowMs = Date.now()
      root._upTimedHistory = Model.pushHistoryWindow(root._upTimedHistory, root.currentUpBps, nowMs, root.historyWindowMs, root.maxHistorySamples)
      root._downTimedHistory = Model.pushHistoryWindow(root._downTimedHistory, root.currentDownBps, nowMs, root.historyWindowMs, root.maxHistorySamples)
      root.upHistory = Model.historyValues(root._upTimedHistory)
      root.downHistory = Model.historyValues(root._downTimedHistory)
    }
  }

  function broadcastSnapshot(d) {
    var items = root.bar && typeof root.bar.moduleWidgets === "function"
      ? root.bar.moduleWidgets(root.moduleName) : [root]
    if (!items || items.length === 0) items = [root]
    for (var i = 0; i < items.length; i++) {
      if (items[i] && typeof items[i].applySnapshot === "function") {
        items[i].applySnapshot(d)
      }
    }
  }

  function syncFromPrimary() {
    if (root.isPrimary || !root.bar || typeof root.bar.moduleWidgets !== "function") return
    var items = root.bar.moduleWidgets(root.moduleName)
    if (items && items.length > 0 && items[0] && items[0] !== root) {
      if (items[0].lastSnapshot) {
        root.applySnapshot(items[0].lastSnapshot)
      }
      if (items[0]._upTimedHistory) root._upTimedHistory = items[0]._upTimedHistory.slice()
      if (items[0]._downTimedHistory) root._downTimedHistory = items[0]._downTimedHistory.slice()
      if (items[0].upHistory) root.upHistory = items[0].upHistory.slice()
      if (items[0].downHistory) root.downHistory = items[0].downHistory.slice()
    }
  }

  function refresh() {
    if (!root._ready || !root.isPrimary) return
    if (!daemonProc.running) daemonProc.running = true
    if (!statusProc.running) {
      statusProc.resetStreams()
      statusProc.running = true
    }
  }

  function requestRefresh() {
    if (root.isPrimary) {
      root.refresh()
      return
    }
    var items = root.bar && typeof root.bar.moduleWidgets === "function"
      ? root.bar.moduleWidgets(root.moduleName) : []
    if (items && items.length > 0 && items[0] && items[0] !== root && typeof items[0].refresh === "function") {
      items[0].refresh()
    }
  }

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

  Component.onCompleted: {
    Qt.callLater(function() {
      root._ready = true
      if (root.isPrimary) {
        root.refresh()
      } else {
        root.syncFromPrimary()
      }
    })
  }

  onIsPrimaryChanged: {
    if (root._ready && root.isPrimary) {
      root.refresh()
    }
  }

  onBarChanged: {
    injectPanel()
    if (root._ready && !root.isPrimary) syncFromPrimary()
  }
  onSettingsChanged: injectPanel()

  // Background collector daemon (primary instance only)
  Process {
    id: daemonProc
    running: root._ready && root.isPrimary
    command: ["python3", root.pluginDir + "/bin/collector.py", "daemon"]
  }

  // Status poller (primary instance only)
  Process {
    id: statusProc
    running: false
    command: ["python3", root.pluginDir + "/bin/collector.py", "status"]

    property string _stdout: ""
    property string _stderr: ""
    property bool _stdoutDone: false
    property bool _stderrDone: false
    property bool _exited: false
    property int _exitCode: 0
    property int _exitStatus: 0

    function resetStreams() {
      _stdout = ""
      _stderr = ""
      _stdoutDone = false
      _stderrDone = false
      _exited = false
      _exitCode = 0
      _exitStatus = 0
    }

    function tryFinish() {
      if (!_exited || !_stdoutDone || !_stderrDone) return
      if (_exitCode !== 0 || _exitStatus !== 0) {
        var errMsg = _stderr.trim() || ("Collector status exited with code " + _exitCode)
        root.broadcastSnapshot({
          status: "error",
          error_type: "error",
          error: errMsg
        })
        return
      }
      var out = _stdout.trim()
      if (!out) {
        root.broadcastSnapshot({
          status: "error",
          error_type: "error",
          error: "Collector returned empty output."
        })
        return
      }
      try {
        var d = JSON.parse(out)
        root.broadcastSnapshot(d)
      } catch (e) {
        root.broadcastSnapshot({
          status: "error",
          error_type: "error",
          error: "Invalid collector JSON output: " + String(e)
        })
      }
    }

    onStarted: resetStreams()

    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        statusProc._stdout = String(this.text || "")
        statusProc._stdoutDone = true
        statusProc.tryFinish()
      }
    }

    stderr: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        statusProc._stderr = String(this.text || "")
        statusProc._stderrDone = true
        statusProc.tryFinish()
      }
    }

    onExited: function(exitCode, exitStatus) {
      statusProc._exited = true
      statusProc._exitCode = exitCode
      statusProc._exitStatus = exitStatus
      statusProc.tryFinish()
    }
  }

  Timer {
    id: pollTimer
    interval: 1500
    repeat: true
    running: root._ready && root.isPrimary
    onTriggered: root.refresh()
  }

  Loader {
    id: panelLoader
    active: root.panelRequested
    source: Qt.resolvedUrl("Panel.qml")
    visible: false
    onLoaded: {
      root.injectPanel()
      Qt.callLater(root.injectPanel)
      if (root.pendingOpen) {
        root.pendingOpen = false
        if (panelLoader.item) panelLoader.item.open()
      }
    }
  }

  Commons.ShellIpc {
    enabled: root.isPrimary
    target: "theju-bot.bandwidth"

    function refresh(): void { root.broadcast("refresh") }
    function open(): void {
      if (root.bar && root.bar.shell && typeof root.bar.shell.summon === "function") {
        root.bar.shell.summon(root.moduleName)
      } else {
        root.open()
      }
    }
    function close(): void {
      if (root.bar && root.bar.shell && typeof root.bar.shell.hide === "function") {
        root.bar.shell.hide(root.moduleName)
      } else {
        root.close()
      }
    }
    function show(): void { open() }
    function hide(): void { close() }
    function toggle(): void {
      if (root.bar && root.bar.shell && typeof root.bar.shell.toggle === "function") {
        root.bar.shell.toggle(root.moduleName)
      } else {
        root.togglePanel()
      }
    }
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
    hasVisualContent: root.vertical ? root.verticalLines.length > 0 : button.text !== ""
    tooltipText: root.status === "error"
      ? (root.errorMessage || (root.errorType === "not_installed"
          ? "bandwhich is not installed (sudo pacman -S bandwhich)"
          : (root.errorType === "permission" ? "bandwhich permission required" : "Bandwidth collector error")))
      : (root.displayMode === 0 ? "Total Today: " + Model.formatBytes(root.todayTotal, 2)
          : (root.displayMode === 1 ? "Download Speed: " + Model.formatSpeed(root.currentDownBps)
             : "Upload Speed: " + Model.formatSpeed(root.currentUpBps)))
        + " (Right-click to cycle)\n"
        + "Today: ↓ " + Model.formatBytes(root.todayDown, 2) + "  ↑ " + Model.formatBytes(root.todayUp, 2) + "\n"
        + "Live: ↓ " + Model.formatSpeed(root.currentDownBps) + "  ↑ " + Model.formatSpeed(root.currentUpBps)
        + (root.warningMessage !== "" ? "\nWarning: " + root.warningMessage : "")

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
      clip: true

      Repeater {
        model: root.verticalLines

        Ui.OpticalGlyph {
          id: glyphDelegate
          required property string modelData
          width: button.width
          height: Style.bar.iconSlot
          clip: true
          text: glyphDelegate.modelData
          fontFamily: button.fontFamily
          fontSize: glyphDelegate.modelData.length >= 6
            ? button.fontSize * 0.55
            : (glyphDelegate.modelData.length === 5
                ? button.fontSize * 0.62
                : (glyphDelegate.modelData.length === 4
                    ? button.fontSize * 0.72
                    : (glyphDelegate.modelData.length === 3 ? button.fontSize * 0.84 : button.fontSize)))
          paintedSize: glyphDelegate.modelData === root.markGlyph ? Style.bar.iconSize : 0
          color: button.foreground
        }
      }
    }
  }
}
