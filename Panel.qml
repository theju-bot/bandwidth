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
  readonly property var overviewApps: root.hostWidget ? root.hostWidget.overviewApps : []
  readonly property var currentApps: root.hostWidget ? root.hostWidget.currentApps : []
  readonly property var daysHistory: root.hostWidget ? root.hostWidget.daysHistory : []

  // Active tab: 0 = Overview, 1 = Live Activity, 2 = Usage History
  property int currentTab: 0

  readonly property string fontFamily: Style.font.family
  readonly property color themeAccent: Commons.Color.accent
  readonly property color fg: Commons.Color.popups.text || Commons.Color.foreground
  readonly property color dimFg: Qt.rgba(fg.r, fg.g, fg.b, 0.72)
  readonly property color cardBg: Util.alpha(fg, 0.04)
  readonly property color cardBorder: Util.alpha(Commons.Color.popups.border || themeAccent, 0.12)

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

  KeyboardPanel {
    id: panel
    anchorItem: root.anchorItem
    owner: root.barIdentity
    bar: root.bar
    open: root.opened
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(410))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight, Style.space(520))

    content: PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      implicitHeight: column.implicitHeight
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }

      Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height

        ScrollBar.vertical: ScrollBar {
          policy: ScrollBar.AsNeeded
        }

        Column {
          id: column
          width: flick.width
          spacing: Style.space(8)

          // ---------- Header Row ----------
          Item {
            id: titleArea
            width: parent.width
            implicitHeight: leftHeader.implicitHeight + Style.space(4)

            Row {
              id: leftHeader
              anchors.left: parent.left
              anchors.leftMargin: Style.space(6)
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(10)

              Text {
                textFormat: Text.PlainText
                text: "󱘖"
                font.family: root.fontFamily
                font.pixelSize: Style.space(26)
                color: root.themeAccent
                anchors.verticalCenter: parent.verticalCenter
              }

              Column {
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

                Text {
                  textFormat: Text.PlainText
                  text: "TODAY'S BANDWIDTH (BANDWHICH)"
                  color: root.dimFg
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                }
              }
            }
          }

          // ---------- Bandwidth Metric Cards (Upload on left, Download on right, Live speeds beneath) ----------
          Row {
            width: parent.width
            spacing: Style.space(8)

            // Upload Metric Card
            BorderSurface {
              id: upMetricCard
              width: Math.floor((parent.width - Style.space(8)) / 2)
              implicitHeight: Style.space(60)
              color: root.cardBg
              radius: Style.cornerRadius
              borderSpec: Border.flat(root.cardBorder, Math.max(1, Style.space(1)))

              Column {
                anchors.centerIn: parent
                spacing: Style.space(2)

                Text {
                  anchors.horizontalCenter: parent.horizontalCenter
                  textFormat: Text.PlainText
                  text: "↑ Upload"
                  color: root.upAccent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                }

                Text {
                  anchors.horizontalCenter: parent.horizontalCenter
                  textFormat: Text.PlainText
                  text: Model.formatBytes(root.todayUp, 2)
                  color: root.fg
                  font.family: root.fontFamily
                  font.pixelSize: Style.space(18)
                  font.bold: true
                }

                Row {
                  anchors.horizontalCenter: parent.horizontalCenter
                  spacing: Style.space(3)

                  Text {
                    textFormat: Text.PlainText
                    text: "Live:"
                    color: root.dimFg
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                  }

                  Text {
                    textFormat: Text.PlainText
                    text: Model.formatSpeed(root.currentUpBps)
                    color: root.upAccent
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    font.bold: true
                  }
                }
              }
            }

            // Download Metric Card
            BorderSurface {
              id: downMetricCard
              width: parent.width - Style.space(8) - upMetricCard.width
              implicitHeight: Style.space(60)
              color: root.cardBg
              radius: Style.cornerRadius
              borderSpec: Border.flat(root.cardBorder, Math.max(1, Style.space(1)))

              Column {
                anchors.centerIn: parent
                spacing: Style.space(2)

                Text {
                  anchors.horizontalCenter: parent.horizontalCenter
                  textFormat: Text.PlainText
                  text: "↓ Download"
                  color: root.downAccent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                }

                Text {
                  anchors.horizontalCenter: parent.horizontalCenter
                  textFormat: Text.PlainText
                  text: Model.formatBytes(root.todayDown, 2)
                  color: root.fg
                  font.family: root.fontFamily
                  font.pixelSize: Style.space(18)
                  font.bold: true
                }

                Row {
                  anchors.horizontalCenter: parent.horizontalCenter
                  spacing: Style.space(3)

                  Text {
                    textFormat: Text.PlainText
                    text: "Live:"
                    color: root.dimFg
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                  }

                  Text {
                    textFormat: Text.PlainText
                    text: Model.formatSpeed(root.currentDownBps)
                    color: root.downAccent
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    font.bold: true
                  }
                }
              }
            }
          }

          // Total Transferred (Subtle secondary metric)
          Item {
            width: parent.width
            implicitHeight: totalRow.implicitHeight

            Row {
              id: totalRow
              anchors.centerIn: parent
              spacing: Style.space(6)

              Text {
                textFormat: Text.PlainText
                text: "Total data today:"
                color: root.dimFg
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }

              Text {
                textFormat: Text.PlainText
                text: Model.formatBytes(root.todayTotal, 2)
                color: root.themeAccent
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }
            }
          }

          // Error banner
          BorderSurface {
            visible: root.status === "error"
            width: parent.width
            implicitHeight: errCol.implicitHeight + Style.space(16)
            color: Qt.rgba(0.9, 0.2, 0.2, 0.12)
            borderSpec: Border.flat(Qt.rgba(0.9, 0.2, 0.2, 0.4), Math.max(1, Style.space(1)))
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
                        : "Bandwidth collector error")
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
                  ? "Install bandwhich using your package manager to enable tracking:"
                  : (root.errorType === "permission"
                      ? "bandwhich needs network packet inspection capabilities. Run in terminal:"
                      : (root.errorMessage || "An unexpected error occurred while collecting bandwidth data."))
                color: root.fg
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }

              Rectangle {
                visible: root.errorType === "not_installed" || root.errorType === "permission"
                width: parent.width
                implicitHeight: cmdText.implicitHeight + Style.space(12)
                color: Qt.rgba(0, 0, 0, 0.4)
                radius: Style.cornerRadius

                Text {
                  id: cmdText
                  textFormat: Text.PlainText
                  anchors.fill: parent
                  anchors.margins: Style.space(6)
                  wrapMode: Text.WrapAnywhere
                  font.family: "monospace"
                  font.pixelSize: Style.font.caption
                  color: root.themePalette.green || root.themeAccent
                  text: root.errorType === "not_installed"
                    ? "sudo pacman -S bandwhich"
                    : "sudo setcap 'cap_sys_ptrace,cap_dac_read_search,cap_net_raw,cap_net_admin+ep' $(which bandwhich)"
                }
              }

              Text {
                textFormat: Text.PlainText
                width: parent.width
                wrapMode: Text.Wrap
                visible: root.errorType === "permission"
                text: "Multi-user note: On shared machines, restrict execution to a dedicated group: sudo groupadd -f bandwhich && sudo usermod -aG bandwhich $USER && sudo chown root:bandwhich $(which bandwhich) && sudo chmod 750 $(which bandwhich)"
                color: root.dimFg
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }
            }
          }

          // ==========================================
          // TEXT TABS: Overview | Live Activity | Usage History
          // (3 equal sections: 33.33% each, centered labels and indicators)
          // ==========================================
          Row {
            id: tabsRow
            width: parent.width
            spacing: 0

            // Tab 0: Overview
            Item {
              id: tab0
              width: Math.floor(parent.width / 3)
              height: Style.space(28)

              Text {
                id: tab0Txt
                textFormat: Text.PlainText
                text: "Overview"
                color: root.currentTab === 0 ? root.themeAccent : (tab0Area.containsMouse ? root.fg : root.dimFg)
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
                font.bold: root.currentTab === 0
                anchors.top: parent.top
                anchors.horizontalCenter: parent.horizontalCenter
              }

              Rectangle {
                visible: root.currentTab === 0
                anchors.bottom: parent.bottom
                anchors.left: parent.left
                anchors.right: parent.right
                height: 2
                color: root.themeAccent
              }

              MouseArea {
                id: tab0Area
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: root.currentTab = 0
              }
            }

            // Tab 1: Live Activity
            Item {
              id: tab1
              width: Math.floor(parent.width / 3)
              height: Style.space(28)

              Text {
                id: tab1Txt
                textFormat: Text.PlainText
                text: "Live Activity"
                color: root.currentTab === 1 ? root.themeAccent : (tab1Area.containsMouse ? root.fg : root.dimFg)
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
                font.bold: root.currentTab === 1
                anchors.top: parent.top
                anchors.horizontalCenter: parent.horizontalCenter
              }

              Rectangle {
                visible: root.currentTab === 1
                anchors.bottom: parent.bottom
                anchors.left: parent.left
                anchors.right: parent.right
                height: 2
                color: root.themeAccent
              }

              MouseArea {
                id: tab1Area
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: root.currentTab = 1
              }
            }

            // Tab 2: Usage History
            Item {
              id: tab2
              width: parent.width - tab0.width - tab1.width
              height: Style.space(28)

              Text {
                id: tab2Txt
                textFormat: Text.PlainText
                text: "Usage History"
                color: root.currentTab === 2 ? root.themeAccent : (tab2Area.containsMouse ? root.fg : root.dimFg)
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
                font.bold: root.currentTab === 2
                anchors.top: parent.top
                anchors.horizontalCenter: parent.horizontalCenter
              }

              Rectangle {
                visible: root.currentTab === 2
                anchors.bottom: parent.bottom
                anchors.left: parent.left
                anchors.right: parent.right
                height: 2
                color: root.themeAccent
              }

              MouseArea {
                id: tab2Area
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: root.currentTab = 2
              }
            }
          }

          PanelSeparator { width: parent.width }

          // ==========================================
          // TAB 0: OVERVIEW CONTENT
          // (Unified Apps List: Upload on left, Download on far right)
          // ==========================================
          Column {
            visible: root.currentTab === 0
            width: parent.width
            spacing: Style.space(8)

            // Column Headers
            Item {
              width: parent.width
              implicitHeight: Style.space(18)

              Text {
                anchors.left: parent.left
                anchors.leftMargin: Style.space(10)
                anchors.verticalCenter: parent.verticalCenter
                text: "Application"
                color: root.dimFg
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }

              Text {
                anchors.right: ovDownHeader.left
                anchors.rightMargin: Style.space(16)
                anchors.verticalCenter: parent.verticalCenter
                width: Style.space(85)
                horizontalAlignment: Text.AlignRight
                text: "↑ Upload"
                color: root.upAccent
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }

              Text {
                id: ovDownHeader
                anchors.right: parent.right
                anchors.rightMargin: Style.space(10)
                anchors.verticalCenter: parent.verticalCenter
                width: Style.space(85)
                horizontalAlignment: Text.AlignRight
                text: "↓ Download"
                color: root.downAccent
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }
            }

            Text {
              visible: !root.overviewApps || root.overviewApps.length === 0
              textFormat: Text.PlainText
              width: parent.width
              text: "No network activity recorded yet today."
              color: root.dimFg
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }

            Repeater {
              model: root.overviewApps

              delegate: BorderSurface {
                id: ovDelegate
                required property var modelData
                width: column.width
                implicitHeight: Style.space(34)
                color: root.cardBg
                radius: Style.cornerRadius
                borderSpec: Border.flat(root.cardBorder, Math.max(1, Style.space(1)))

                Item {
                  anchors.left: parent.left
                  anchors.right: parent.right
                  anchors.leftMargin: Style.space(10)
                  anchors.rightMargin: Style.space(10)
                  anchors.verticalCenter: parent.verticalCenter
                  height: ovName.implicitHeight

                  Text {
                    id: ovName
                    textFormat: Text.PlainText
                    anchors.left: parent.left
                    anchors.right: ovUpCol.left
                    anchors.rightMargin: Style.space(12)
                    anchors.verticalCenter: parent.verticalCenter
                    text: ovDelegate.modelData.name
                    color: root.fg
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.body
                    font.bold: true
                    elide: Text.ElideRight
                  }

                  // Upload column (left/middle)
                  Item {
                    id: ovUpCol
                    anchors.right: ovDownCol.left
                    anchors.rightMargin: Style.space(16)
                    anchors.verticalCenter: parent.verticalCenter
                    width: Style.space(85)
                    height: parent.height

                    Text {
                      textFormat: Text.PlainText
                      anchors.right: parent.right
                      anchors.verticalCenter: parent.verticalCenter
                      text: "↑ " + Model.formatBytes(ovDelegate.modelData.up)
                      color: root.upAccent
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.body
                    }
                  }

                  // Download column (far right)
                  Item {
                    id: ovDownCol
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    width: Style.space(85)
                    height: parent.height

                    Text {
                      textFormat: Text.PlainText
                      anchors.right: parent.right
                      anchors.verticalCenter: parent.verticalCenter
                      text: "↓ " + Model.formatBytes(ovDelegate.modelData.down)
                      color: root.downAccent
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.body
                      font.bold: true
                    }
                  }
                }
              }
            }
          }

          // ==========================================
          // TAB 1: LIVE ACTIVITY CONTENT
          // (Real-time speed: Upload on left, Download on far right, NO Total)
          // ==========================================
          Column {
            visible: root.currentTab === 1
            width: parent.width
            spacing: Style.space(8)

            // Column Headers
            Item {
              width: parent.width
              implicitHeight: Style.space(18)

              Text {
                anchors.left: parent.left
                anchors.leftMargin: Style.space(10)
                anchors.verticalCenter: parent.verticalCenter
                text: "Application"
                color: root.dimFg
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }

              Text {
                anchors.right: liveDownHeader.left
                anchors.rightMargin: Style.space(16)
                anchors.verticalCenter: parent.verticalCenter
                width: Style.space(85)
                horizontalAlignment: Text.AlignRight
                text: "↑ Upload"
                color: root.upAccent
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }

              Text {
                id: liveDownHeader
                anchors.right: parent.right
                anchors.rightMargin: Style.space(10)
                anchors.verticalCenter: parent.verticalCenter
                width: Style.space(85)
                horizontalAlignment: Text.AlignRight
                text: "↓ Download"
                color: root.downAccent
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }
            }

            Text {
              visible: !root.currentApps || root.currentApps.length === 0
              textFormat: Text.PlainText
              width: parent.width
              text: "No active network transfers at the moment."
              color: root.dimFg
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }

            Repeater {
              model: root.currentApps

              delegate: BorderSurface {
                id: liveDelegate
                required property var modelData
                width: column.width
                implicitHeight: Style.space(34)
                color: root.cardBg
                radius: Style.cornerRadius
                borderSpec: Border.flat(root.cardBorder, Math.max(1, Style.space(1)))

                Item {
                  anchors.left: parent.left
                  anchors.right: parent.right
                  anchors.leftMargin: Style.space(10)
                  anchors.rightMargin: Style.space(10)
                  anchors.verticalCenter: parent.verticalCenter
                  height: curName.implicitHeight

                  Text {
                    id: curName
                    textFormat: Text.PlainText
                    anchors.left: parent.left
                    anchors.right: liveUpCol.left
                    anchors.rightMargin: Style.space(12)
                    anchors.verticalCenter: parent.verticalCenter
                    text: liveDelegate.modelData.name
                    color: root.fg
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.body
                    font.bold: true
                    elide: Text.ElideRight
                  }

                  // Upload Speed column (left/middle)
                  Item {
                    id: liveUpCol
                    anchors.right: liveDownCol.left
                    anchors.rightMargin: Style.space(16)
                    anchors.verticalCenter: parent.verticalCenter
                    width: Style.space(85)
                    height: parent.height

                    Text {
                      textFormat: Text.PlainText
                      anchors.right: parent.right
                      anchors.verticalCenter: parent.verticalCenter
                      text: "↑ " + Model.formatSpeed(liveDelegate.modelData.up_bps)
                      color: root.upAccent
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.body
                    }
                  }

                  // Download Speed column (far right)
                  Item {
                    id: liveDownCol
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    width: Style.space(85)
                    height: parent.height

                    Text {
                      textFormat: Text.PlainText
                      anchors.right: parent.right
                      anchors.verticalCenter: parent.verticalCenter
                      text: "↓ " + Model.formatSpeed(liveDelegate.modelData.down_bps)
                      color: root.downAccent
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.body
                      font.bold: true
                    }
                  }
                }
              }
            }
          }

          // ==========================================
          // TAB 2: USAGE HISTORY CONTENT
          // (Upload on left, Download on far right)
          // ==========================================
          Column {
            visible: root.currentTab === 2
            width: parent.width
            spacing: Style.space(8)

            // Column Headers
            Item {
              width: parent.width
              implicitHeight: Style.space(18)

              Text {
                anchors.left: parent.left
                anchors.leftMargin: Style.space(10)
                anchors.verticalCenter: parent.verticalCenter
                text: "Date"
                color: root.dimFg
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }

              Text {
                anchors.right: histDownHeader.left
                anchors.rightMargin: Style.space(16)
                anchors.verticalCenter: parent.verticalCenter
                width: Style.space(85)
                horizontalAlignment: Text.AlignRight
                text: "↑ Upload"
                color: root.upAccent
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }

              Text {
                id: histDownHeader
                anchors.right: parent.right
                anchors.rightMargin: Style.space(10)
                anchors.verticalCenter: parent.verticalCenter
                width: Style.space(85)
                horizontalAlignment: Text.AlignRight
                text: "↓ Download"
                color: root.downAccent
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }
            }

            Text {
              visible: !root.daysHistory || root.daysHistory.length === 0
              textFormat: Text.PlainText
              width: parent.width
              text: "No historical usage data recorded yet."
              color: root.dimFg
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }

            Repeater {
              model: root.daysHistory

              delegate: BorderSurface {
                id: histDelegate
                required property var modelData
                width: column.width
                implicitHeight: Style.space(34)
                color: root.cardBg
                radius: Style.cornerRadius
                borderSpec: Border.flat(root.cardBorder, Math.max(1, Style.space(1)))

                Item {
                  anchors.left: parent.left
                  anchors.right: parent.right
                  anchors.leftMargin: Style.space(10)
                  anchors.rightMargin: Style.space(10)
                  anchors.verticalCenter: parent.verticalCenter
                  height: dayDateText.implicitHeight

                  Text {
                    id: dayDateText
                    textFormat: Text.PlainText
                    anchors.left: parent.left
                    anchors.right: histUpCol.left
                    anchors.rightMargin: Style.space(12)
                    anchors.verticalCenter: parent.verticalCenter
                    text: Model.formatDate(histDelegate.modelData.date, histDelegate.modelData.is_today)
                    color: root.fg
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.body
                    font.bold: histDelegate.modelData.is_today === true
                    elide: Text.ElideRight
                  }

                  // Upload column (left/middle)
                  Item {
                    id: histUpCol
                    anchors.right: histDownCol.left
                    anchors.rightMargin: Style.space(16)
                    anchors.verticalCenter: parent.verticalCenter
                    width: Style.space(85)
                    height: parent.height

                    Text {
                      textFormat: Text.PlainText
                      anchors.right: parent.right
                      anchors.verticalCenter: parent.verticalCenter
                      text: "↑ " + Model.formatBytes(histDelegate.modelData.up)
                      color: root.upAccent
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.body
                    }
                  }

                  // Download column (far right)
                  Item {
                    id: histDownCol
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    width: Style.space(85)
                    height: parent.height

                    Text {
                      textFormat: Text.PlainText
                      anchors.right: parent.right
                      anchors.verticalCenter: parent.verticalCenter
                      text: "↓ " + Model.formatBytes(histDelegate.modelData.down)
                      color: root.downAccent
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.body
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
