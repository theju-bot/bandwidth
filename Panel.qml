pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model

Panel {
  id: root
  moduleName: "theju-bot.bandwidth"
  ipcTarget: "theju-bot.bandwidth"
  manageIpc: false

  property var anchorItem: null
  property var hostWidget: null
  readonly property var barIdentity: root.hostWidget || root

  // Live state (sourced from hostWidget)
  readonly property double todayDown: root.hostWidget ? root.hostWidget.todayDown : 0
  readonly property double todayUp: root.hostWidget ? root.hostWidget.todayUp : 0
  readonly property double todayTotal: root.hostWidget ? root.hostWidget.todayTotal : 0
  readonly property double currentDownBps: root.hostWidget ? root.hostWidget.currentDownBps : 0
  readonly property double currentUpBps: root.hostWidget ? root.hostWidget.currentUpBps : 0
  readonly property double currentTotalBps: root.hostWidget ? root.hostWidget.currentTotalBps : 0

  readonly property string status: root.hostWidget ? root.hostWidget.status : "ok"
  readonly property string errorMessage: root.hostWidget ? root.hostWidget.errorMessage : ""
  readonly property string errorType: root.hostWidget ? root.hostWidget.errorType : ""
  readonly property string warningMessage: root.hostWidget ? root.hostWidget.warningMessage : ""
  readonly property string binaryPath: (root.hostWidget && root.hostWidget.binaryPath) ? root.hostWidget.binaryPath : "/usr/bin/bandwhich"
  readonly property bool broadCapabilityGrant: root.hostWidget ? Boolean(root.hostWidget.broadCapabilityGrant) : false
  readonly property string restrictGrantCommand: "(sudo setfacl -b " + root.binaryPath
    + " 2>/dev/null || true) && sudo groupadd -f bandwhich && sudo usermod -aG bandwhich $USER && sudo chown root:bandwhich "
    + root.binaryPath + " && sudo chmod 750 " + root.binaryPath
    + " && sudo setcap 'cap_sys_ptrace,cap_dac_read_search,cap_net_raw,cap_net_admin+ep' "
    + root.binaryPath
  readonly property string displayWarningText: {
    const raw = root.warningMessage
      ? root.warningMessage
      : (root.binaryPath + " retains broad capture permissions beyond root and the bandwhich group. Restrict execution and restore capabilities:");
    if (!root.broadCapabilityGrant) return raw;
    return raw.split(root.restrictGrantCommand).join("").replace(/\s+$/, "");
  }
  readonly property var overviewApps: root.hostWidget ? root.hostWidget.overviewApps : []
  readonly property var currentApps: root.hostWidget ? root.hostWidget.currentApps : []
  readonly property var daysHistory: root.hostWidget ? root.hostWidget.daysHistory : []
  readonly property var upHistory: root.hostWidget ? root.hostWidget.upHistory : []
  readonly property var downHistory: root.hostWidget ? root.hostWidget.downHistory : []

  // Active tab: 0 = Overview, 1 = Live Activity, 2 = Usage History
  property int currentTab: 0

  readonly property string fontFamily: Style.font.family
  readonly property color themeAccent: Commons.Color.accent
  readonly property color fg: Commons.Color.popups.text || Commons.Color.foreground
  readonly property color dimFg: Util.alpha(fg, 0.72)
  readonly property color cardBg: Util.alpha(fg, 0.04)
  readonly property color cardBorder: Util.alpha(Commons.Color.popups.border || themeAccent, 0.14)

  readonly property var tabItems: [
    { tabIndex: 0, icon: "󰕰", label: "Overview" },
    { tabIndex: 1, icon: "", label: "Live Activity" },
    { tabIndex: 2, icon: "󰥔", label: "Usage History" }
  ]

  readonly property var activeRows: root.currentTab === 0
    ? (root.overviewApps || [])
    : (root.currentTab === 1 ? (root.currentApps || []) : (root.daysHistory || []))

  property var themePalette: ({})

  FileView {
    id: themeColorsFile
    path: Commons.Color.currentThemePath + "/colors.toml"
    watchChanges: true
    printErrors: false
    onLoaded: root.parseThemeColors(text())
    onLoadFailed: root.themePalette = ({})
    onFileChanged: reload()
  }

  Connections {
    target: Commons.Color
    function onAccentChanged() { themeColorsFile.reload() }
    function onShellValuesChanged() { themeColorsFile.reload() }
  }

  function parseThemeColors(raw) {
    const lines = String(raw || "").split("\n");
    const pal = {};
    for (let i = 0; i < lines.length; i++) {
      const match = lines[i].match(/^\s*([A-Za-z0-9_-]+)\s*=\s*["']?(#[0-9A-Fa-f]{6})/);
      if (match) {
        pal[match[1]] = match[2];
      }
    }
    root.themePalette = pal;
  }

  Component.onCompleted: {
    if (themeColorsFile.text()) root.parseThemeColors(themeColorsFile.text());
  }

  readonly property color downAccent: {
    var p = root.themePalette;
    var fgStr = root.fg.toString().toLowerCase();
    if (p.cyan && p.cyan.toLowerCase() !== fgStr) return p.cyan;
    if (p.blue && p.blue.toLowerCase() !== fgStr) return p.blue;
    if (p.bright_blue) return p.bright_blue;
    if (p.bright_cyan && p.bright_cyan.toLowerCase() !== fgStr) return p.bright_cyan;
    return root.themeAccent;
  }

  readonly property color upAccent: {
    var p = root.themePalette;
    var fgStr = root.fg.toString().toLowerCase();
    if (p.orange && p.orange.toLowerCase() !== fgStr) return p.orange;
    if (p.yellow && p.yellow.toLowerCase() !== fgStr) return p.yellow;
    if (p.bright_yellow) return p.bright_yellow;
    if (p.magenta && p.magenta.toLowerCase() !== fgStr) return p.magenta;
    if (Commons.Color.urgent) return Commons.Color.urgent;
    return root.themeAccent;
  }

  function refresh() {
    if (root.hostWidget && typeof root.hostWidget.requestRefresh === "function") {
      root.hostWidget.requestRefresh();
    }
  }

  function switchPanel(direction) {
    if (root.bar && typeof root.bar.switchPanelFrom === "function") {
      return root.bar.switchPanelFrom(root.barIdentity, direction);
    }
    return false;
  }

  onOpenedChanged: {
    if (root.opened) root.refresh();
  }

  property string _clipboardQueue: ""
  property bool _clipboardQueued: false
  Process {
    id: clipboardWriter
    // Redirect stdout/stderr to /dev/null so wl-copy's forked clipboard daemon does not hold Process pipes open.
    command: ["/usr/bin/bash", "-c", "exec /usr/bin/wl-copy >/dev/null 2>&1"]
    stdinEnabled: true
    property string text: ""
    onStarted: {
      clipboardWriter.write(clipboardWriter.text);
      clipboardWriter.text = "";
      clipboardWriter.stdinEnabled = false;
    }
    onExited: {
      clipboardWriter.stdinEnabled = true;
      if (root._clipboardQueued) {
        root._clipboardQueued = false;
        const next = root._clipboardQueue;
        root._clipboardQueue = "";
        root.copyToClipboard(next);
      }
    }
  }

  function copyToClipboard(text) {
    const value = String(text || "").slice(0, 65536);
    if (!value) return false;
    if (clipboardWriter.running) {
      root._clipboardQueue = value;
      root._clipboardQueued = true;
      return true;
    }
    clipboardWriter.text = value;
    clipboardWriter.stdinEnabled = true;
    clipboardWriter.running = true;
    return true;
  }

  component CopyButton: Rectangle {
    id: copyBtnRoot
    required property TextEdit copySource
    required property color fgColor
    required property color copiedColor
    required property string fontFamily
    property var copyFn: null
    property bool copied: false

    function triggerCopy() {
      const value = String(copySource.text || "");
      let ok = false;
      if (typeof copyFn === "function") {
        ok = copyFn(value);
      }
      if (!ok) {
        copySource.selectAll();
        copySource.copy();
        copySource.deselect();
      }
      copied = true;
      copyResetTimer.restart();
    }

    activeFocusOnTab: true
    width: copyLabel.implicitWidth + Style.space(10)
    height: Math.max(24, copyLabel.implicitHeight + Style.space(4))
    radius: Style.cornerRadius
    color: copyMouse.containsMouse ? Util.alpha(fgColor, 0.14) : Util.alpha(fgColor, 0.08)
    border.width: 1
    border.color: activeFocus ? copiedColor : Util.alpha(fgColor, 0.16)

    Keys.onReturnPressed: triggerCopy()
    Keys.onSpacePressed: triggerCopy()

    Timer {
      id: copyResetTimer
      interval: 1500
      onTriggered: copyBtnRoot.copied = false
    }

    Text {
      id: copyLabel
      anchors.centerIn: parent
      textFormat: Text.PlainText
      text: copyBtnRoot.copied ? "Copied" : "Copy"
      color: copyBtnRoot.copied ? copyBtnRoot.copiedColor : copyBtnRoot.fgColor
      font.family: copyBtnRoot.fontFamily
      font.pixelSize: Style.font.caption
    }

    MouseArea {
      id: copyMouse
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onClicked: copyBtnRoot.triggerCopy()
    }
  }

  component CopyableCommandBox: Rectangle {
    id: cmdBoxRoot
    required property string commandText
    required property color textColor
    required property color fgColor
    required property color bgColor
    required property string fontFamily
    property var copyFn: null

    implicitHeight: cmdRow.implicitHeight + Style.space(10)
    color: bgColor
    border.width: 1
    border.color: Util.alpha(fgColor, 0.12)
    radius: Style.cornerRadius

    Row {
      id: cmdRow
      anchors.fill: parent
      anchors.margins: Style.space(5)
      spacing: Style.space(6)

      TextEdit {
        id: cmdEdit
        textFormat: TextEdit.PlainText
        readOnly: true
        selectByMouse: true
        width: Math.max(80, cmdRow.width - cmdCopyBtn.width - cmdRow.spacing)
        wrapMode: TextEdit.WrapAnywhere
        font.family: cmdBoxRoot.fontFamily
        font.pixelSize: Style.font.caption
        color: cmdBoxRoot.textColor
        text: cmdBoxRoot.commandText
      }

      CopyButton {
        id: cmdCopyBtn
        copySource: cmdEdit
        fgColor: cmdBoxRoot.fgColor
        copiedColor: cmdBoxRoot.textColor
        fontFamily: cmdBoxRoot.fontFamily
        copyFn: cmdBoxRoot.copyFn
      }
    }
  }

  component SparklineCanvas: Canvas {
    id: spark
    property var samples: []
    property color accentColor: "transparent"

    function rgbaStr(c, a) {
      var r = Math.round(c.r * 255)
      var g = Math.round(c.g * 255)
      var b = Math.round(c.b * 255)
      return "rgba(" + r + "," + g + "," + b + "," + a + ")"
    }

    function traceCurve(ctx, pts) {
      ctx.moveTo(pts[0].x, pts[0].y)
      if (pts.length === 2) {
        ctx.lineTo(pts[1].x, pts[1].y)
        return
      }
      for (var i = 1; i < pts.length - 1; i++) {
        var mx = (pts[i].x + pts[i + 1].x) * 0.5
        var my = (pts[i].y + pts[i + 1].y) * 0.5
        ctx.quadraticCurveTo(pts[i].x, pts[i].y, mx, my)
      }
      var last = pts[pts.length - 1]
      ctx.lineTo(last.x, last.y)
    }

    onSamplesChanged: requestPaint()
    onAccentColorChanged: requestPaint()
    onWidthChanged: requestPaint()
    onHeightChanged: requestPaint()
    onVisibleChanged: if (visible) requestPaint()

    onPaint: {
      if (!available || width <= 0 || height <= 0) return
      var ctx = getContext("2d")
      ctx.clearRect(0, 0, width, height)

      var raw = Array.isArray(samples) ? samples : []
      if (raw.length === 0) return

      var vals = []
      for (var i = 0; i < raw.length; i++) {
        var n = Number(raw[i])
        vals.push(isFinite(n) && n > 0 ? n : 0)
      }
      if (vals.length === 1) vals.push(vals[0])

      var maxVal = 0
      for (var j = 0; j < vals.length; j++) {
        if (vals[j] > maxVal) maxVal = vals[j]
      }
      if (maxVal <= 0) maxVal = 1

      var padTop = Math.max(4, Math.round(height * 0.16))
      var padBottom = Math.max(2, Math.round(height * 0.08))
      var padLeft = 2
      var padRight = 1
      var drawW = Math.max(1, width - padLeft - padRight)
      var drawH = Math.max(1, height - padTop - padBottom)

      var pts = []
      for (var k = 0; k < vals.length; k++) {
        var x = padLeft + (k / (vals.length - 1)) * drawW
        var y = (height - padBottom) - (vals[k] / maxVal) * drawH
        pts.push({ x: x, y: y })
      }

      ctx.beginPath()
      traceCurve(ctx, pts)
      ctx.lineTo(pts[pts.length - 1].x, height)
      ctx.lineTo(pts[0].x, height)
      ctx.closePath()
      var grad = ctx.createLinearGradient(0, padTop, 0, height)
      grad.addColorStop(0.0, rgbaStr(accentColor, 0.34))
      grad.addColorStop(1.0, rgbaStr(accentColor, 0.0))
      ctx.fillStyle = grad
      ctx.fill()

      ctx.beginPath()
      traceCurve(ctx, pts)
      ctx.strokeStyle = rgbaStr(accentColor, 0.95)
      ctx.lineWidth = Math.max(1.5, Style.space(1.6))
      ctx.lineCap = "round"
      ctx.lineJoin = "round"
      ctx.stroke()
    }
  }

  component HeroMetricCard: BorderSurface {
    id: heroCard
    required property string title
    required property string arrowGlyph
    required property string totalText
    required property string liveText
    required property color accentColor
    required property var historySamples
    required property string fontFamily
    required property color fgColor
    required property color dimFgColor

    implicitHeight: Math.max(Style.space(92), heroCol.implicitHeight + Style.space(20))
    radius: Style.cornerRadius
    clip: true
    borderSpec: Border.flat(Util.alpha(heroCard.accentColor, 0.4), Math.max(1, Style.space(1)))
    gradient: Gradient {
      orientation: Gradient.Vertical
      GradientStop { position: 0.0; color: Util.alpha(heroCard.accentColor, 0.05) }
      GradientStop { position: 1.0; color: Util.alpha(heroCard.accentColor, 0.16) }
    }

    SparklineCanvas {
      z: 0
      anchors.right: parent.right
      anchors.bottom: parent.bottom
      width: Math.round(parent.width * 0.46)
      height: Math.round(parent.height * 0.56)
      samples: heroCard.historySamples
      accentColor: heroCard.accentColor
    }

    Column {
      id: heroCol
      z: 1
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.top: parent.top
      anchors.margins: Style.space(10)
      spacing: Style.space(4)

      Row {
        spacing: Style.space(7)

        BorderSurface {
          width: Style.space(24)
          height: Style.space(24)
          radius: Math.min(Style.cornerRadius, Style.space(6))
          color: Util.alpha(heroCard.accentColor, 0.18)
          borderSpec: Border.flat(Util.alpha(heroCard.accentColor, 0.35), Math.max(1, Style.space(1)))

          Text {
            anchors.centerIn: parent
            textFormat: Text.PlainText
            text: heroCard.arrowGlyph
            color: heroCard.accentColor
            font.family: heroCard.fontFamily
            font.pixelSize: Style.font.bodySmall
            font.bold: true
          }
        }

        Text {
          anchors.verticalCenter: parent.verticalCenter
          textFormat: Text.PlainText
          text: heroCard.title
          color: heroCard.dimFgColor
          font.family: heroCard.fontFamily
          font.pixelSize: Style.font.body
          font.bold: true
        }
      }

      Text {
        width: parent.width
        elide: Text.ElideRight
        textFormat: Text.PlainText
        text: heroCard.totalText
        color: heroCard.fgColor
        font.family: heroCard.fontFamily
        font.pixelSize: Style.space(19)
        font.bold: true
      }

      Row {
        spacing: Style.space(4)

        Text {
          textFormat: Text.PlainText
          text: "Live:"
          color: heroCard.dimFgColor
          font.family: heroCard.fontFamily
          font.pixelSize: Style.font.caption
        }

        Text {
          textFormat: Text.PlainText
          text: heroCard.liveText
          color: heroCard.accentColor
          font.family: heroCard.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
        }
      }
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: root.anchorItem
    owner: root.barIdentity
    bar: root.bar
    open: root.opened
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(430))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight, Style.space(605))

    content: PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      implicitHeight: topSection.implicitHeight + Style.space(10) + tableHeaderBox.implicitHeight + tableDivider.height + tableRowsCol.implicitHeight + Style.space(28)
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onMoveRequested: function(dx, _dy) {
        if (dx !== 0) root.currentTab = (root.currentTab + (dx > 0 ? 1 : 2)) % 3
      }
      onTextKey: function(t, _modifiers) {
        if (t === "1") root.currentTab = 0
        else if (t === "2") root.currentTab = 1
        else if (t === "3") root.currentTab = 2
      }

      Connections {
        target: root
        function onCurrentTabChanged() {
          tableFlick.contentY = 0
        }
      }

      Column {
        id: topSection
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        spacing: Style.space(10)

          // ---------- Header Row ----------
          Item {
            id: titleArea
            width: parent.width
            implicitHeight: Math.max(headerBadge.height, headerTextCol.implicitHeight) + Style.space(2)

            Row {
              id: leftHeader
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(10)

              BorderSurface {
                id: headerBadge
                width: Style.space(38)
                height: Style.space(38)
                radius: Style.cornerRadius
                color: Util.alpha(root.themeAccent, 0.16)
                borderSpec: Border.flat(Util.alpha(root.themeAccent, 0.35), Math.max(1, Style.space(1)))
                anchors.verticalCenter: parent.verticalCenter

                Text {
                  anchors.centerIn: parent
                  textFormat: Text.PlainText
                  text: "󰤨"
                  font.family: root.fontFamily
                  font.pixelSize: Style.space(20)
                  color: root.themeAccent
                }
              }

              Column {
                id: headerTextCol
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(2)

                Text {
                  textFormat: Text.PlainText
                  text: "Internet Usage"
                  color: root.fg
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.heading
                  font.bold: true
                }

                Row {
                  spacing: Style.space(5)

                  Text {
                    anchors.verticalCenter: parent.verticalCenter
                    textFormat: Text.PlainText
                    text: "󰃭"
                    color: root.dimFg
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.bodySmall
                  }

                  Text {
                    anchors.verticalCenter: parent.verticalCenter
                    textFormat: Text.PlainText
                    text: "Today's Bandwidth (bandwhich)"
                    color: root.dimFg
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.bodySmall
                  }
                }
              }
            }
          }

          // ---------- Upload & Download Hero Cards ----------
          Row {
            width: parent.width
            spacing: Style.space(8)

            HeroMetricCard {
              id: upMetricCard
              width: Math.floor((topSection.width - Style.space(8)) / 2)
              title: "Upload"
              arrowGlyph: "↑"
              totalText: Model.formatBytes(root.todayUp, 2)
              liveText: Model.formatSpeed(root.currentUpBps)
              accentColor: root.upAccent
              historySamples: root.upHistory
              fontFamily: root.fontFamily
              fgColor: root.fg
              dimFgColor: root.dimFg
            }

            HeroMetricCard {
              id: downMetricCard
              width: topSection.width - Style.space(8) - upMetricCard.width
              title: "Download"
              arrowGlyph: "↓"
              totalText: Model.formatBytes(root.todayDown, 2)
              liveText: Model.formatSpeed(root.currentDownBps)
              accentColor: root.downAccent
              historySamples: root.downHistory
              fontFamily: root.fontFamily
              fgColor: root.fg
              dimFgColor: root.dimFg
            }
          }

          // ---------- Total Data Today Pill Bar ----------
          BorderSurface {
            width: parent.width
            implicitHeight: Math.max(Style.space(36), totalPillLeft.implicitHeight + Style.space(14))
            color: root.cardBg
            radius: Style.cornerRadius
            borderSpec: Border.flat(root.cardBorder, Math.max(1, Style.space(1)))

            Row {
              id: totalPillLeft
              anchors.left: parent.left
              anchors.leftMargin: Style.space(12)
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(8)

              Text {
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: "󰌨"
                color: root.dimFg
                font.family: root.fontFamily
                font.pixelSize: Style.font.subtitle
              }

              Text {
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: "Total data today"
                color: root.fg
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
              }
            }

            Text {
              anchors.right: parent.right
              anchors.rightMargin: Style.space(12)
              anchors.verticalCenter: parent.verticalCenter
              textFormat: Text.PlainText
              text: Model.formatBytes(root.todayTotal, 2)
              color: root.downAccent
              font.family: root.fontFamily
              font.pixelSize: Style.font.subtitle
              font.bold: true
            }
          }

          // ---------- Error Banner ----------
          BorderSurface {
            visible: root.status === "error"
            width: parent.width
            implicitHeight: errCol.implicitHeight + Style.space(16)
            color: Util.alpha(Commons.Color.urgent, 0.12)
            borderSpec: Border.flat(Util.alpha(Commons.Color.urgent, 0.4), Math.max(1, Style.space(1)))
            radius: Style.cornerRadius

            Column {
              id: errCol
              anchors.fill: parent
              anchors.margins: Style.space(8)
              spacing: Style.space(6)

              Row {
                spacing: Style.space(6)
                Text {
                  textFormat: Text.PlainText
                  text: "!"
                  color: Commons.Color.urgent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                  font.bold: true
                }
                Text {
                  textFormat: Text.PlainText
                  text: root.errorType === "not_installed"
                    ? "bandwhich is not installed"
                    : (root.errorType === "permission"
                        ? "Packet capture permission needed"
                        : (root.errorType === "group_reload"
                            ? "Reboot needed to apply bandwhich group"
                            : "Bandwidth collector error"))
                  color: Commons.Color.urgent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                  font.bold: true
                }
              }

              Text {
                textFormat: Text.PlainText
                width: parent.width
                wrapMode: Text.Wrap
                text: root.errorType === "not_installed"
                  ? "Install the system bandwhich package into a root-owned path (/usr/bin/bandwhich; user-owned Cargo installs in ~/.cargo/bin are not supported):"
                  : (root.errorType === "permission"
                      ? ("Restrict execution of " + root.binaryPath + " to the bandwhich group and grant packet capture capabilities:")
                      : (root.errorMessage || "An unexpected error occurred while collecting bandwidth data."))
                color: root.fg
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }

              CopyableCommandBox {
                visible: root.errorType === "not_installed" || root.errorType === "permission"
                width: parent.width
                commandText: root.errorType === "not_installed"
                  ? "sudo pacman -S bandwhich"
                  : root.restrictGrantCommand
                textColor: root.themePalette.green || root.themeAccent
                fgColor: root.fg
                bgColor: Util.alpha(Commons.Color.background, 0.55)
                fontFamily: root.fontFamily
                copyFn: root.copyToClipboard
              }

              Text {
                textFormat: Text.PlainText
                width: parent.width
                wrapMode: Text.Wrap
                visible: root.errorType === "permission"
                text: "Granting capabilities is limited to members of the bandwhich group on " + root.binaryPath + ". Reboot (or restart systemd --user after logging out) after adding $USER so group membership takes effect."
                color: root.dimFg
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }
            }
          }

          // ---------- Recovery / Security Warning Banner ----------
          BorderSurface {
            visible: root.status !== "error" && (root.warningMessage !== "" || root.broadCapabilityGrant)
            width: parent.width
            implicitHeight: warnBoxCol.implicitHeight + Style.space(12)
            color: Util.alpha(root.upAccent, 0.10)
            borderSpec: Border.flat(Util.alpha(root.upAccent, 0.35), Math.max(1, Style.space(1)))
            radius: Style.cornerRadius

            Column {
              id: warnBoxCol
              anchors.fill: parent
              anchors.margins: Style.space(6)
              spacing: Style.space(6)

              Row {
                id: warnCol
                width: parent.width
                spacing: Style.space(6)
                Text {
                  id: warnIcon
                  textFormat: Text.PlainText
                  text: "!"
                  color: root.upAccent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                }
                TextEdit {
                  id: warnText
                  textFormat: TextEdit.PlainText
                  readOnly: true
                  selectByMouse: true
                  width: Math.max(80, warnCol.width - warnIcon.implicitWidth - warnCol.spacing - (warnCopyBtn.visible ? warnCopyBtn.width + warnCol.spacing : 0))
                  wrapMode: TextEdit.Wrap
                  text: root.displayWarningText
                  color: root.fg
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }
                CopyButton {
                  id: warnCopyBtn
                  visible: !root.broadCapabilityGrant
                  copySource: warnText
                  fgColor: root.fg
                  copiedColor: root.themePalette.green || root.themeAccent
                  fontFamily: root.fontFamily
                  copyFn: root.copyToClipboard
                }
              }

              CopyableCommandBox {
                visible: root.broadCapabilityGrant
                width: parent.width
                commandText: root.restrictGrantCommand
                textColor: root.themePalette.green || root.themeAccent
                fgColor: root.fg
                bgColor: Util.alpha(Commons.Color.background, 0.55)
                fontFamily: root.fontFamily
                copyFn: root.copyToClipboard
              }
            }
          }

          // ---------- Segmented Tab Pill Bar ----------
          BorderSurface {
            id: tabsContainer
            width: parent.width
            implicitHeight: Style.space(36)
            color: root.cardBg
            radius: Style.cornerRadius
            borderSpec: Border.flat(root.cardBorder, Math.max(1, Style.space(1)))

            Row {
              id: tabsRow
              anchors.fill: parent
              anchors.margins: Style.space(3)
              spacing: Style.space(3)

              Repeater {
                model: root.tabItems

                delegate: BorderSurface {
                  id: tabDelegate
                  required property var modelData
                  required property int index

                  readonly property bool isActive: root.currentTab === tabDelegate.modelData.tabIndex
                  readonly property int baseWidth: Math.floor((tabsRow.width - Style.space(6)) / 3)

                  width: tabDelegate.index < 2
                    ? tabDelegate.baseWidth
                    : (tabsRow.width - Style.space(6) - 2 * tabDelegate.baseWidth)
                  height: tabsRow.height
                  radius: Math.max(0, Style.cornerRadius - Style.space(2))
                  clip: true
                  color: tabDelegate.isActive
                    ? Util.alpha(root.themeAccent, 0.22)
                    : (tabArea.containsMouse ? Util.alpha(root.fg, 0.05) : "transparent")
                  borderSpec: tabDelegate.isActive
                    ? Border.flat(Util.alpha(root.themeAccent, 0.6), Math.max(1, Style.space(1)))
                    : Border.none()

                  Rectangle {
                    visible: tabDelegate.isActive
                    anchors.bottom: parent.bottom
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: Math.round(parent.width * 0.56)
                    height: Math.max(2, Style.space(2))
                    gradient: Gradient {
                      orientation: Gradient.Horizontal
                      GradientStop { position: 0.0; color: "transparent" }
                      GradientStop { position: 0.5; color: root.themeAccent }
                      GradientStop { position: 1.0; color: "transparent" }
                    }
                  }

                  Row {
                    anchors.centerIn: parent
                    spacing: Style.space(5)

                    Text {
                      anchors.verticalCenter: parent.verticalCenter
                      textFormat: Text.PlainText
                      text: tabDelegate.modelData.icon
                      color: tabDelegate.isActive ? root.fg : (tabArea.containsMouse ? root.fg : root.dimFg)
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.bodySmall
                    }

                    Text {
                      anchors.verticalCenter: parent.verticalCenter
                      textFormat: Text.PlainText
                      text: tabDelegate.modelData.label
                      color: tabDelegate.isActive ? root.fg : (tabArea.containsMouse ? root.fg : root.dimFg)
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.bodySmall
                      font.bold: tabDelegate.isActive
                    }
                  }

                  MouseArea {
                    id: tabArea
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: root.currentTab = tabDelegate.modelData.tabIndex
                  }
                }
              }
            }
          }
        }

        // ---------- Outer List Container (Fixed Column Headers + Scrollable Rows) ----------
        BorderSurface {
        id: tableContainer
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: topSection.bottom
        anchors.topMargin: Style.space(10)
        anchors.bottom: parent.bottom
        color: root.cardBg
        radius: Style.cornerRadius
        borderSpec: Border.flat(root.cardBorder, Math.max(1, Style.space(1)))

        // Column Headers
        Item {
          id: tableHeaderBox
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.top: parent.top
          anchors.margins: Style.space(8)
          implicitHeight: Style.space(22)

          Text {
            anchors.left: parent.left
            anchors.leftMargin: Style.space(8)
            anchors.verticalCenter: parent.verticalCenter
            textFormat: Text.PlainText
            text: root.currentTab === 2 ? "Date" : "Application"
            color: root.dimFg
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            font.bold: true
          }

          Text {
            anchors.right: tableDownHeader.left
            anchors.rightMargin: Style.space(10)
            anchors.verticalCenter: parent.verticalCenter
            width: Style.space(82)
            horizontalAlignment: Text.AlignRight
            textFormat: Text.PlainText
            text: "↑ Upload"
            color: root.upAccent
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            font.bold: true
          }

          Text {
            id: tableDownHeader
            anchors.right: parent.right
            anchors.rightMargin: Style.space(8)
            anchors.verticalCenter: parent.verticalCenter
            width: Style.space(82)
            horizontalAlignment: Text.AlignRight
            textFormat: Text.PlainText
            text: "↓ Download"
            color: root.downAccent
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            font.bold: true
          }
        }

        Rectangle {
          id: tableDivider
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.top: tableHeaderBox.bottom
          anchors.topMargin: Style.space(6)
          anchors.leftMargin: Style.space(8)
          anchors.rightMargin: Style.space(8)
          height: 1
          color: Util.alpha(root.fg, 0.08)
        }

        Flickable {
          id: tableFlick
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.top: tableDivider.bottom
          anchors.bottom: parent.bottom
          anchors.topMargin: Style.space(6)
          anchors.leftMargin: Style.space(8)
          anchors.rightMargin: Style.space(8)
          anchors.bottomMargin: Style.space(8)
          contentWidth: width
          contentHeight: tableRowsCol.implicitHeight
          clip: true
          boundsBehavior: Flickable.StopAtBounds
          flickableDirection: Flickable.VerticalFlick
          interactive: contentHeight > height

          ScrollBar.vertical: ScrollBar {
            policy: ScrollBar.AsNeeded
          }

          Column {
            id: tableRowsCol
            width: tableFlick.width
            spacing: Style.space(6)

            Text {
              visible: !root.activeRows || root.activeRows.length === 0
              textFormat: Text.PlainText
              width: parent.width
              leftPadding: Style.space(8)
              topPadding: Style.space(6)
              bottomPadding: Style.space(6)
              text: root.currentTab === 0
                ? "No network activity recorded yet today."
                : (root.currentTab === 1
                    ? "No active network transfers at the moment."
                    : "No historical usage data recorded yet.")
              color: root.dimFg
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }

            Repeater {
              model: root.activeRows

              delegate: BorderSurface {
                id: rowDelegate
                required property var modelData
                readonly property bool isHistoryTab: root.currentTab === 2
                readonly property bool isLiveTab: root.currentTab === 1
                readonly property bool isTodayRow: rowDelegate.isHistoryTab && rowDelegate.modelData.is_today === true

                width: tableRowsCol.width
                  implicitHeight: Style.space(36)
                  color: Util.alpha(root.fg, 0.03)
                  radius: Math.max(0, Style.cornerRadius - Style.space(2))
                  borderSpec: Border.flat(Util.alpha(root.fg, 0.07), Math.max(1, Style.space(1)))

                  Item {
                    anchors.fill: parent
                    anchors.leftMargin: Style.space(8)
                    anchors.rightMargin: Style.space(8)

                    BorderSurface {
                      id: rowIconBadge
                      anchors.left: parent.left
                      anchors.verticalCenter: parent.verticalCenter
                      width: Style.space(24)
                      height: Style.space(24)
                      radius: Math.min(Style.cornerRadius, Style.space(6))
                      color: rowDelegate.isTodayRow
                        ? Util.alpha(root.themeAccent, 0.16)
                        : Util.alpha(root.fg, 0.06)
                      borderSpec: Border.flat(
                        rowDelegate.isTodayRow
                          ? Util.alpha(root.themeAccent, 0.35)
                          : Util.alpha(root.fg, 0.10),
                        Math.max(1, Style.space(1))
                      )

                      Text {
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: rowDelegate.isHistoryTab
                          ? Model.dateIconGlyph()
                          : Model.appIconGlyph(rowDelegate.modelData.name)
                        color: rowDelegate.isTodayRow ? root.themeAccent : root.fg
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.bodySmall
                      }
                    }

                    Text {
                      id: rowName
                      textFormat: Text.PlainText
                      anchors.left: rowIconBadge.right
                      anchors.leftMargin: Style.space(8)
                      anchors.right: rowUpCol.left
                      anchors.rightMargin: Style.space(8)
                      anchors.verticalCenter: parent.verticalCenter
                      text: rowDelegate.isHistoryTab
                        ? Model.formatDate(rowDelegate.modelData.date, rowDelegate.modelData.is_today)
                        : String(rowDelegate.modelData.name || "")
                      color: root.fg
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.body
                      font.bold: rowDelegate.isTodayRow
                      elide: Text.ElideRight
                    }

                    Item {
                      id: rowUpCol
                      anchors.right: rowDownCol.left
                      anchors.rightMargin: Style.space(10)
                      anchors.verticalCenter: parent.verticalCenter
                      width: Style.space(82)
                      height: parent.height

                      Text {
                        textFormat: Text.PlainText
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        text: "↑ " + (rowDelegate.isLiveTab
                          ? Model.formatSpeed(rowDelegate.modelData.up_bps)
                          : Model.formatBytes(rowDelegate.modelData.up))
                        color: root.upAccent
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.bodySmall
                      }
                    }

                    Item {
                      id: rowDownCol
                      anchors.right: parent.right
                      anchors.verticalCenter: parent.verticalCenter
                      width: Style.space(82)
                      height: parent.height

                      Text {
                        textFormat: Text.PlainText
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        text: "↓ " + (rowDelegate.isLiveTab
                          ? Model.formatSpeed(rowDelegate.modelData.down_bps)
                          : Model.formatBytes(rowDelegate.modelData.down))
                        color: root.downAccent
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.bodySmall
                        font.bold: true
                      }
                    }
                  }
                }
              }
            }
          }
        }
      }
    }
  }
