import QtQuick
import QtQuick.Controls
import QtQuick.Effects
import QtQuick.Layouts
import Quickshell
import qs.Ui
import qs.Commons
import qs.Commons as Commons

BarWidget {
  id: root
  moduleName: "suns.fogg"

  readonly property var foggService: bar && bar.shell ? bar.shell.serviceFor("suns.fogg") : null
  readonly property string phase: foggService ? foggService.phase : "idle"
  readonly property bool isActivePhase: phase === "listening" || phase === "thinking" || phase === "speaking"
  readonly property bool isListening: phase === "listening"
  readonly property bool isError: phase === "error"
  readonly property bool wakeActive: foggService ? foggService.wakeActive : false
  readonly property string wakeWord: foggService && foggService.wakeWord ? foggService.wakeWord : "Fogg"
  readonly property bool voiceEnabled: foggService ? foggService.voiceEnabled : true
  readonly property bool voiceActive: foggService ? foggService.voiceActive : false
  readonly property real voiceSpeed: foggService ? foggService.voiceSpeed : 1.25
  readonly property bool subtitlesEnabled: foggService ? foggService.subtitlesEnabled : true
  readonly property bool subtitlesActive: foggService ? foggService.subtitlesActive : false
  readonly property bool pauseOther: foggService ? foggService.pauseOther : true
  readonly property bool overlayLive: foggService ? foggService.overlayLive : true
  readonly property bool hasLastReply: foggService ? foggService.hasLastReply : false
  readonly property string lastReply: foggService ? foggService.lastReply : ""
  readonly property var recentReplies: {
    var list = foggService && foggService.recentReplies ? foggService.recentReplies : []
    if (list.length > 0) return list
    return hasLastReply && lastReply !== "" ? [lastReply] : []
  }
  readonly property string modelLabel: foggService ? foggService.modelLabel : ""
  readonly property string bugId: {
    if (foggService && foggService.bugId) return foggService.bugId
    if (foggService && foggService.openBugId) return foggService.openBugId
    return ""
  }
  readonly property string activePress: foggService ? foggService.activePress : "deactivate"

  readonly property var speedPresets: [0.75, 1.0, 1.25, 1.5, 1.75, 2.0]

  // Panel open/close lifecycle matching Omarchy's native Panel contract so
  // Bar.findPanelWidget, Bar.switchPanelFrom, and KeyboardPanel morphing work
  // seamlessly alongside Bluetooth, Network, Audio, Agents, and Weather.
  property bool opened: false
  property bool popoutSwitchClosing: false

  // Single cursor model shared across keyboard navigation and mouse hover.
  property bool cursorActive: false
  property int keyRow: 0
  property int keyCol: 0

  // Transient inline copy confirmation for recent reply rows.
  property int copiedReplyIndex: -1

  readonly property color baseForeground: root.bar ? root.bar.barForeground : Commons.Color.foreground
  readonly property color popupForeground: root.bar ? root.bar.foreground : Commons.Color.foreground
  readonly property color dimForeground: Qt.darker(popupForeground, 1.45)
  readonly property color urgentColor: root.bar ? root.bar.urgent : Commons.Color.urgent
  readonly property string widgetFontFamily: root.bar && root.bar.fontFamily ? root.bar.fontFamily : Style.font.family

  readonly property string iconFile: "fogg-symbolic.svg"

  readonly property color iconColor: {
    if (isError) return urgentColor
    if (isActivePhase) return Commons.Color.accent
    return baseForeground
  }

  readonly property color stateAccent: {
    if (isError) return urgentColor
    if (isActivePhase || wakeActive) return Commons.Color.accent
    return popupForeground
  }

  readonly property string statusText: {
    if (phase === "listening") return "Listening now"
    if (phase === "thinking") return "Thinking…"
    if (phase === "speaking") return "Speaking"
    if (phase === "error") return "Error"
    if (!voiceEnabled && wakeActive) return "Wake on · Voice muted"
    if (!voiceEnabled) return "Voice muted"
    return wakeActive ? "Hands-free · Ready" : "Ready · Push to talk"
  }

  readonly property int enabledControlsCount:
    (wakeActive ? 1 : 0) + (voiceEnabled ? 1 : 0) + (subtitlesEnabled ? 1 : 0) + (pauseOther ? 1 : 0)

  readonly property string tooltipText: {
    var tip = "Fogg · " + statusText
    if (modelLabel !== "") tip += " (" + modelLabel + ")"
    return tip
  }

  function alpha(c, a) {
    return Qt.rgba(c.r, c.g, c.b, a)
  }

  function formatSpeed(val) {
    var n = Number(val)
    if (!isFinite(n)) return "1.25×"
    var s = String(Math.round(n * 100) / 100)
    return s + "×"
  }

  function speedMatches(preset) {
    return Math.abs(root.voiceSpeed - preset) < 0.04
  }

  function runFallback(args) {
    Quickshell.execDetached(["fogg"].concat(args))
  }

  function open() {
    opened = true
    cursorActive = false
    keyRow = 0
    keyCol = 0
    if (foggService) foggService.refreshStatus()
  }

  function close() {
    opened = false
    cursorActive = false
  }

  function closeForPopoutSwitch() {
    popoutSwitchClosing = true
    close()
    Qt.callLater(function() { popoutSwitchClosing = false })
  }

  function toggle() {
    if (opened) close()
    else open()
  }

  function switchPanel(direction) {
    if (bar && typeof bar.switchPanelFrom === "function")
      return bar.switchPanelFrom(root, direction)
    return false
  }

  function triggerSpeak() {
    root.close()
    if (root.foggService) root.foggService.toggleListen()
    else root.runFallback(["toggle"])
  }

  function triggerToggleWake() {
    if (root.foggService) root.foggService.toggleWake()
    else root.runFallback(["wake", root.wakeActive ? "off" : "on"])
  }

  function triggerToggleVoice() {
    if (root.foggService) root.foggService.toggleVoice()
    else root.runFallback(["voice", root.voiceEnabled ? "off" : "on"])
  }

  function triggerToggleSubtitles() {
    if (root.foggService) root.foggService.toggleSubtitles()
    else root.runFallback(["subtitles", root.subtitlesEnabled ? "off" : "on"])
  }

  function triggerTogglePauseOther() {
    if (root.foggService) root.foggService.togglePauseOther()
    else root.runFallback(["config", "set", "audio.pause_other", root.pauseOther ? "false" : "true"])
  }

  function triggerSetSpeed(preset) {
    if (root.foggService) root.foggService.setVoiceSpeed(preset)
    else root.runFallback(["config", "set", "voice.speed", String(preset)])
  }

  function triggerTestVoice() {
    if (root.foggService) root.foggService.testVoice()
    else root.runFallback(["voice", "test"])
  }

  function triggerCopyReply(index) {
    copiedReplyIndex = index
    copiedResetTimer.restart()
    if (root.foggService) root.foggService.copyReply(index + 1)
    else root.runFallback(["copy", String(index + 1), "--quiet"])
  }

  function triggerOpenSettings(page) {
    root.close()
    if (root.foggService) root.foggService.openSettings(page || "")
    else if (page) root.runFallback(["settings", "--page", page])
    else root.runFallback(["settings"])
  }

  function triggerOpenSetup() {
    root.close()
    if (root.foggService) root.foggService.openSetup()
    else root.runFallback(["setup"])
  }

  function triggerOpenBugReport() {
    root.close()
    if (root.foggService) root.foggService.openBugReport()
    else root.runFallback(["bug", "open"])
  }

  // Ordered interactive rows for unified keyboard + hover navigation.
  readonly property var keyRows: {
    var rows = []
    rows.push([{ kind: "hero", id: "speak" }, { kind: "hero", id: "mute" }])
    if (modelLabel !== "") rows.push([{ kind: "model", id: "model" }])
    rows.push([{ kind: "tile", id: "wake" }, { kind: "tile", id: "voice" }])
    rows.push([{ kind: "tile", id: "subtitles" }, { kind: "tile", id: "pauseMedia" }])
    var speedRow = []
    for (var s = 0; s < speedPresets.length; s++)
      speedRow.push({ kind: "speed", id: String(s), preset: speedPresets[s] })
    speedRow.push({ kind: "testVoice", id: "test" })
    rows.push(speedRow)
    if (bugId !== "") rows.push([{ kind: "bug", id: "bug" }])
    for (var r = 0; r < recentReplies.length; r++)
      rows.push([{ kind: "reply", id: String(r), index: r }])
    rows.push([
      { kind: "footer", id: "settings" },
      { kind: "footer", id: "model" },
      { kind: "footer", id: "setup" }
    ])
    return rows
  }

  readonly property var keyTarget: {
    if (!cursorActive || keyRow < 0 || keyRow >= keyRows.length) return null
    var row = keyRows[keyRow]
    if (!row || row.length === 0) return null
    return row[Math.min(keyCol, row.length - 1)]
  }

  function hasKey(kind, id) {
    return !!keyTarget && keyTarget.kind === kind && keyTarget.id === String(id)
  }

  function pointAt(kind, id) {
    var needle = String(id)
    for (var r = 0; r < keyRows.length; r++) {
      for (var c = 0; c < keyRows[r].length; c++) {
        if (keyRows[r][c].kind === kind && keyRows[r][c].id === needle) {
          keyRow = r
          keyCol = c
          cursorActive = true
          return
        }
      }
    }
  }

  function moveKey(dx, dy) {
    if (keyRows.length === 0) return
    if (!cursorActive) {
      keyRow = Math.max(0, Math.min(keyRow, keyRows.length - 1))
      keyCol = 0
      cursorActive = true
      return
    }
    if (dy !== 0) {
      keyRow = Math.max(0, Math.min(keyRows.length - 1, keyRow + dy))
      keyCol = Math.min(keyCol, keyRows[keyRow].length - 1)
    } else if (dx !== 0) {
      var row = keyRows[keyRow]
      keyCol = Math.max(0, Math.min(row.length - 1, Math.min(keyCol, row.length - 1) + dx))
    }
  }

  function activateKey() {
    var t = keyTarget
    if (!t) return
    if (t.kind === "hero") {
      if (t.id === "speak") triggerSpeak()
      else if (t.id === "mute") triggerToggleVoice()
    } else if (t.kind === "model") {
      triggerOpenSettings("model")
    } else if (t.kind === "tile") {
      if (t.id === "wake") triggerToggleWake()
      else if (t.id === "voice") triggerToggleVoice()
      else if (t.id === "subtitles") triggerToggleSubtitles()
      else if (t.id === "pauseMedia") triggerTogglePauseOther()
    } else if (t.kind === "speed") {
      triggerSetSpeed(t.preset)
    } else if (t.kind === "testVoice") {
      triggerTestVoice()
    } else if (t.kind === "bug") {
      triggerOpenBugReport()
    } else if (t.kind === "reply") {
      triggerCopyReply(t.index)
    } else if (t.kind === "footer") {
      if (t.id === "settings") triggerOpenSettings("")
      else if (t.id === "model") triggerOpenSettings("model")
      else if (t.id === "setup") triggerOpenSetup()
    }
  }

  Timer {
    id: copiedResetTimer
    interval: 1500
    onTriggered: root.copiedReplyIndex = -1
  }

  Timer {
    id: openRefreshPoll
    interval: 4000
    repeat: true
    running: root.opened
    onTriggered: if (root.foggService) root.foggService.refreshStatus()
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  // Native Omarchy bar button so press feedback, click-target forwarding, and
  // popout morphing match Bluetooth, Network, Audio, Agents, and Weather.
  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    tooltipText: root.opened ? "" : root.tooltipText

    iconComponent: Component {
      Item {
        id: iconRoot
        width: button.iconSize
        height: button.iconSize

        readonly property int supersampleSize: Math.max(32, Math.round(Math.min(width, height) * Screen.devicePixelRatio * 4))

        Image {
          id: logoSource
          anchors.fill: parent
          fillMode: Image.PreserveAspectFit
          cache: false
          smooth: true
          mipmap: true
          sourceSize.width: iconRoot.supersampleSize
          sourceSize.height: iconRoot.supersampleSize
          source: Qt.resolvedUrl("assets/icons/" + root.iconFile)
          visible: false
          layer.enabled: true
          layer.smooth: true
          layer.mipmap: true
          layer.textureSize: Qt.size(iconRoot.supersampleSize, iconRoot.supersampleSize)
        }

        Rectangle {
          id: logoTint
          anchors.fill: logoSource
          color: root.iconColor
          layer.enabled: true
          layer.smooth: true
          layer.mipmap: true
          layer.textureSize: Qt.size(iconRoot.supersampleSize, iconRoot.supersampleSize)
          layer.effect: MultiEffect {
            maskEnabled: true
            maskSource: logoSource
            maskThresholdMin: 0.5
            maskSpreadAtMin: 1.0
          }

          Behavior on color {
            enabled: !root.bar || root.bar.foregroundAnimationEnabled
            ColorAnimation { duration: Style.duration(140) }
          }

          SequentialAnimation on opacity {
            running: root.isListening && !Style.reduceMotion
            loops: Animation.Infinite
            onRunningChanged: if (!running) logoTint.opacity = 1.0
            NumberAnimation { from: 1.0; to: 0.45; duration: Style.duration(550); easing.type: Easing.InOutQuad }
            NumberAnimation { from: 0.45; to: 1.0; duration: Style.duration(550); easing.type: Easing.InOutQuad }
          }
        }
      }
    }

    onPressed: function(b) {
      if (b === Qt.RightButton) {
        if (root.foggService) root.foggService.toggleListen()
        else root.runFallback(["toggle"])
      } else if (b === Qt.MiddleButton) {
        root.triggerOpenSettings("")
      } else {
        root.toggle()
      }
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(380))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight)

    content: PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      implicitHeight: column.implicitHeight

      onMoveRequested: function(dx, dy) { root.moveKey(dx, dy) }
      onActivateRequested: if (root.cursorActive) root.activateKey()
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(t) {
        if (t === "s" || t === "S") root.triggerSpeak()
        else if (t === "m" || t === "M") root.triggerToggleVoice()
        else if (t === "w" || t === "W") root.triggerToggleWake()
        else if (t === "c" || t === "C") {
          if (root.recentReplies.length > 0) root.triggerCopyReply(0)
        } else if (t === "r" || t === "R") {
          if (root.foggService) root.foggService.refreshStatus()
        }
      }

      Column {
        id: column
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        spacing: Style.space(14)

        // ---------- Hero: emblem halo · title + live status · quick actions ----------
        Item {
          width: parent.width
          implicitHeight: Math.max(heroBadge.height, heroLabels.implicitHeight, heroActions.implicitHeight)

          Rectangle {
            id: heroBadge
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            width: Style.space(42)
            height: Style.space(42)
            radius: Style.cornerRadius > 0 ? Math.min(height / 2, Style.cornerRadius + Style.space(4)) : 0
            color: root.isError
              ? root.alpha(root.urgentColor, 0.16)
              : (root.isActivePhase
                ? root.alpha(Commons.Color.accent, 0.20)
                : (root.wakeActive ? root.alpha(Commons.Color.accent, 0.12) : root.alpha(root.popupForeground, 0.06)))
            border.width: root.isActivePhase || root.isError ? 1 : 0
            border.color: root.isError ? root.alpha(root.urgentColor, 0.55) : root.alpha(Commons.Color.accent, 0.45)

            Behavior on color { ColorAnimation { duration: Style.duration(160) } }

            Item {
              anchors.centerIn: parent
              width: Style.space(22)
              height: Style.space(22)

              Image {
                id: heroLogoSrc
                anchors.fill: parent
                fillMode: Image.PreserveAspectFit
                cache: false
                sourceSize.width: Math.round(width * Screen.devicePixelRatio)
                sourceSize.height: Math.round(height * Screen.devicePixelRatio)
                source: Qt.resolvedUrl("assets/icons/" + root.iconFile)
                visible: false
                layer.enabled: true
              }

              Rectangle {
                id: heroLogoTint
                anchors.fill: heroLogoSrc
                color: root.isError ? root.urgentColor : (root.isActivePhase ? Commons.Color.accent : root.popupForeground)
                opacity: root.voiceEnabled || root.isActivePhase ? 1.0 : 0.65
                layer.enabled: true
                layer.effect: MultiEffect {
                  maskEnabled: true
                  maskSource: heroLogoSrc
                  maskThresholdMin: 0.5
                  maskSpreadAtMin: 1.0
                }

                SequentialAnimation on opacity {
                  running: root.isListening && root.opened && !Style.reduceMotion
                  loops: Animation.Infinite
                  onRunningChanged: if (!running) heroLogoTint.opacity = (root.voiceEnabled || root.isActivePhase) ? 1.0 : 0.65
                  NumberAnimation { from: 1.0; to: 0.45; duration: Style.duration(550); easing.type: Easing.InOutQuad }
                  NumberAnimation { from: 0.45; to: 1.0; duration: Style.duration(550); easing.type: Easing.InOutQuad }
                }
              }
            }
          }

          Row {
            id: heroActions
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.space(6)

            HeroActionButton {
              glyph: root.isActivePhase ? "󰓛" : "󰍬"
              tooltip: root.isActivePhase
                ? (root.activePress === "deactivate" ? "Deactivate Fogg (S)" : "Stop listening (S)")
                : "Speak now (S)"
              emphasized: true
              active: root.isActivePhase
              hasCursor: root.hasKey("hero", "speak")
              onHovered: root.pointAt("hero", "speak")
              onClicked: root.triggerSpeak()
            }

            HeroActionButton {
              glyph: root.voiceEnabled ? "󰕾" : "󰖁"
              tooltip: root.voiceEnabled ? "Mute voice replies (M)" : "Unmute voice replies (M)"
              emphasized: false
              active: !root.voiceEnabled
              urgentTint: !root.voiceEnabled
              hasCursor: root.hasKey("hero", "mute")
              onHovered: root.pointAt("hero", "mute")
              onClicked: root.triggerToggleVoice()
            }
          }

          Column {
            id: heroLabels
            anchors.left: heroBadge.right
            anchors.leftMargin: Style.space(12)
            anchors.right: heroActions.left
            anchors.rightMargin: Style.space(10)
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.space(3)

            Row {
              width: parent.width
              spacing: Style.space(7)

              Text {
                textFormat: Text.PlainText
                text: "Fogg"
                color: root.popupForeground
                font.family: root.widgetFontFamily
                font.pixelSize: Style.font.title
                font.bold: true
                anchors.verticalCenter: parent.verticalCenter
              }

              Rectangle {
                width: Style.space(7)
                height: Style.space(7)
                radius: height / 2
                anchors.verticalCenter: parent.verticalCenter
                color: root.isError
                  ? root.urgentColor
                  : (root.isActivePhase || root.wakeActive ? Commons.Color.accent : root.alpha(root.popupForeground, 0.3))

                Behavior on color { ColorAnimation { duration: Style.duration(160) } }
              }
            }

            Text {
              textFormat: Text.PlainText
              width: parent.width
              text: root.statusText.toUpperCase()
              color: root.isError ? root.urgentColor : (root.isActivePhase ? Commons.Color.accent : root.dimForeground)
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.caption
              font.bold: true
              font.letterSpacing: 1.1
              elide: Text.ElideRight
            }
          }
        }

        // ---------- Model & live pipeline health strip ----------
        CursorSurface {
          id: modelStrip
          visible: root.modelLabel !== ""
          width: parent.width
          implicitHeight: Style.space(36)
          hasCursor: root.hasKey("model", "model")
          foreground: root.popupForeground
          accent: Commons.Color.accent
          color: hasCursor
            ? Style.hoverFillFor(root.popupForeground, Commons.Color.accent)
            : root.alpha(root.popupForeground, 0.04)

          MouseArea {
            id: modelStripMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onEntered: root.pointAt("model", "model")
            onClicked: root.triggerOpenSettings("model")
          }

          PanelToolTip {
            visible: modelStripMouse.containsMouse
            text: "Active model · Click to switch provider"
            fontFamily: root.widgetFontFamily
          }

          Row {
            anchors.left: parent.left
            anchors.leftMargin: Style.space(10)
            anchors.right: healthDots.left
            anchors.rightMargin: Style.space(8)
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.space(8)

            Text {
              textFormat: Text.PlainText
              text: "󰚩"
              color: modelStrip.hasCursor ? Commons.Color.accent : root.dimForeground
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.icon
              anchors.verticalCenter: parent.verticalCenter
            }

            Text {
              textFormat: Text.PlainText
              text: root.modelLabel
              color: root.popupForeground
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.bodySmall
              font.bold: true
              elide: Text.ElideRight
              width: Math.max(0, parent.width - Style.space(24))
              anchors.verticalCenter: parent.verticalCenter
            }
          }

          Row {
            id: healthDots
            z: 1
            anchors.right: parent.right
            anchors.rightMargin: Style.space(10)
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.space(6)

            HealthPip {
              label: "Overlay"
              active: root.overlayLive
            }
            HealthPip {
              label: "Voice TTS"
              active: root.voiceEnabled && root.voiceActive
              muted: !root.voiceEnabled
            }
            HealthPip {
              label: "Subtitles STT"
              active: root.subtitlesEnabled && root.subtitlesActive
              muted: !root.subtitlesEnabled
            }
            HealthPip {
              label: "Wake listener"
              active: root.wakeActive
              muted: !root.wakeActive
            }
          }
        }

        // ---------- Controls: 2x2 visual toggle grid ----------
        PanelSeparator {
          foreground: root.popupForeground
        }

        Column {
          width: parent.width
          spacing: Style.space(10)

          Item {
            width: parent.width
            implicitHeight: controlsHeader.implicitHeight

            PanelSectionHeader {
              id: controlsHeader
              text: "Controls"
              foreground: root.popupForeground
              fontFamily: root.widgetFontFamily
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
            }

            Text {
              textFormat: Text.PlainText
              text: root.enabledControlsCount + " of 4 active"
              color: root.dimForeground
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.caption
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
            }
          }

          Grid {
            id: controlGrid
            width: parent.width
            columns: 2
            columnSpacing: Style.space(8)
            rowSpacing: Style.space(8)

            readonly property real tileWidth: (width - columnSpacing) / 2

            ControlTile {
              width: controlGrid.tileWidth
              glyph: root.wakeActive ? "󰗋" : "󰍭"
              title: "Wake word"
              subtitle: root.wakeActive ? ("Say \"" + root.wakeWord + "\"") : "Off"
              active: root.wakeActive
              hasCursor: root.hasKey("tile", "wake")
              tooltipText: root.wakeActive ? "Disable hands-free wake word (W)" : "Enable hands-free wake word (W)"
              onHovered: root.pointAt("tile", "wake")
              onClicked: root.triggerToggleWake()
            }

            ControlTile {
              width: controlGrid.tileWidth
              glyph: root.voiceEnabled ? "󰕾" : "󰖁"
              title: "Voice replies"
              subtitle: root.voiceEnabled ? ("On · " + root.formatSpeed(root.voiceSpeed)) : "Muted"
              active: root.voiceEnabled
              hasCursor: root.hasKey("tile", "voice")
              tooltipText: root.voiceEnabled ? "Mute spoken Kokoro TTS replies (M)" : "Unmute spoken Kokoro TTS replies (M)"
              onHovered: root.pointAt("tile", "voice")
              onClicked: root.triggerToggleVoice()
            }

            ControlTile {
              width: controlGrid.tileWidth
              glyph: root.subtitlesEnabled ? "󰨖" : "󰨗"
              title: "Live subtitles"
              subtitle: root.subtitlesEnabled ? (root.subtitlesActive ? "Streaming" : "Enabled") : "Off"
              active: root.subtitlesEnabled
              hasCursor: root.hasKey("tile", "subtitles")
              tooltipText: root.subtitlesEnabled ? "Turn off live streaming captions" : "Turn on live streaming captions"
              onHovered: root.pointAt("tile", "subtitles")
              onClicked: root.triggerToggleSubtitles()
            }

            ControlTile {
              width: controlGrid.tileWidth
              glyph: root.pauseOther ? "󰏤" : "󰐊"
              title: "Pause media"
              subtitle: root.pauseOther ? "While talking" : "Off"
              active: root.pauseOther
              hasCursor: root.hasKey("tile", "pauseMedia")
              tooltipText: root.pauseOther ? "Keep media playing while talking" : "Pause media players while talking"
              onHovered: root.pointAt("tile", "pauseMedia")
              onClicked: root.triggerTogglePauseOther()
            }
          }
        }

        // ---------- Voice speed segmented pills ----------
        PanelSeparator {
          foreground: root.popupForeground
        }

        Column {
          width: parent.width
          spacing: Style.space(10)

          Item {
            width: parent.width
            implicitHeight: Math.max(speedHeader.implicitHeight, speedHeaderRight.implicitHeight)

            PanelSectionHeader {
              id: speedHeader
              text: "Voice speed"
              foreground: root.popupForeground
              fontFamily: root.widgetFontFamily
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
            }

            Row {
              id: speedHeaderRight
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(6)

              Text {
                textFormat: Text.PlainText
                text: root.voiceEnabled ? root.formatSpeed(root.voiceSpeed) : (root.formatSpeed(root.voiceSpeed) + " · muted")
                color: root.voiceEnabled ? Commons.Color.accent : root.dimForeground
                font.family: root.widgetFontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                anchors.verticalCenter: parent.verticalCenter
              }

              PanelActionButton {
                iconText: "󰐊"
                tooltipText: "Test voice sample"
                foreground: root.popupForeground
                hoverColor: Commons.Color.accent
                fontFamily: root.widgetFontFamily
                fontSize: Style.font.body
                hasCursor: root.hasKey("testVoice", "test")
                onHovered: function(on) { if (on) root.pointAt("testVoice", "test") }
                onClicked: root.triggerTestVoice()
              }
            }
          }

          Row {
            id: speedRow
            width: parent.width
            spacing: Style.space(5)
            opacity: root.voiceEnabled ? 1.0 : 0.6

            Behavior on opacity { NumberAnimation { duration: Style.duration(140) } }

            readonly property real cellWidth: (width - spacing * (root.speedPresets.length - 1)) / root.speedPresets.length

            Repeater {
              model: root.speedPresets

              SpeedPill {
                required property var modelData
                required property int index
                width: speedRow.cellWidth
                preset: Number(modelData)
                selected: root.speedMatches(preset)
                hasCursor: root.hasKey("speed", index)
                onHovered: root.pointAt("speed", index)
                onClicked: root.triggerSetSpeed(preset)
              }
            }
          }
        }

        // ---------- Urgent open bug report alert (when present) ----------
        Button {
          visible: root.bugId !== ""
          width: parent.width
          text: "Report recent issue"
          iconText: "󰃤"
          foreground: root.urgentColor
          accent: root.urgentColor
          fontFamily: root.widgetFontFamily
          verticalPadding: Style.space(8)
          bordered: true
          active: true
          hasCursor: root.hasKey("bug", "bug")
          onHovered: function(on) { if (on) root.pointAt("bug", "bug") }
          onClicked: root.triggerOpenBugReport()
        }

        // ---------- Recent replies (quick copy) ----------
        PanelSeparator {
          visible: root.recentReplies.length > 0
          foreground: root.popupForeground
        }

        Column {
          visible: root.recentReplies.length > 0
          width: parent.width
          spacing: Style.space(8)

          Item {
            width: parent.width
            implicitHeight: repliesHeader.implicitHeight

            PanelSectionHeader {
              id: repliesHeader
              text: "Recent replies"
              foreground: root.popupForeground
              fontFamily: root.widgetFontFamily
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
            }

            Text {
              textFormat: Text.PlainText
              text: "Click to copy"
              color: root.dimForeground
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.caption
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
            }
          }

          Column {
            width: parent.width
            spacing: Style.space(4)

            Repeater {
              model: root.recentReplies

              ReplyRow {
                required property var modelData
                required property int index
                width: parent.width
                replyText: String(modelData || "")
                rowIndex: index
                copied: root.copiedReplyIndex === index
                hasCursor: root.hasKey("reply", index)
                onHovered: root.pointAt("reply", index)
                onClicked: root.triggerCopyReply(index)
              }
            }
          }
        }

        // ---------- Footer quick-action tiles ----------
        PanelSeparator {
          foreground: root.popupForeground
        }

        Row {
          id: footerRow
          width: parent.width
          spacing: Style.space(8)

          readonly property real tileWidth: (width - spacing * 2) / 3

          FooterTile {
            width: footerRow.tileWidth
            glyph: "󰒓"
            title: "Settings"
            tooltip: "Open Fogg Settings"
            hasCursor: root.hasKey("footer", "settings")
            onHovered: root.pointAt("footer", "settings")
            onClicked: root.triggerOpenSettings("")
          }

          FooterTile {
            width: footerRow.tileWidth
            glyph: "󰚩"
            title: "Model"
            tooltip: "Choose LLM provider & model"
            hasCursor: root.hasKey("footer", "model")
            onHovered: root.pointAt("footer", "model")
            onClicked: root.triggerOpenSettings("model")
          }

          FooterTile {
            width: footerRow.tileWidth
            glyph: "󱓞"
            title: "Setup"
            tooltip: "Open guided setup wizard"
            hasCursor: root.hasKey("footer", "setup")
            onHovered: root.pointAt("footer", "setup")
            onClicked: root.triggerOpenSetup()
          }
        }
      }
    }
  }

  // ---- Reusable visual subcomponents (matching Omarchy shell kit) ----

  component HeroActionButton: Rectangle {
    id: heroBtn
    signal clicked()
    signal hovered()
    property string glyph: ""
    property string tooltip: ""
    property bool emphasized: false
    property bool active: false
    property bool urgentTint: false
    property bool hasCursor: false

    readonly property color tint: urgentTint ? root.urgentColor : Commons.Color.accent

    implicitWidth: Style.space(34)
    implicitHeight: implicitWidth
    radius: Style.cornerRadius
    color: {
      if (active) return root.alpha(tint, hasCursor ? 0.34 : 0.24)
      if (emphasized) return root.alpha(tint, hasCursor ? 0.28 : 0.14)
      return hasCursor ? Style.hoverFillFor(root.popupForeground, tint) : root.alpha(root.popupForeground, 0.06)
    }
    border.width: hasCursor || active ? Math.max(1, Style.hoverBorderWidth) : 0
    border.color: (emphasized || active) ? tint : root.alpha(root.popupForeground, 0.35)

    Behavior on color { ColorAnimation { duration: Style.duration(100) } }

    Text {
      anchors.centerIn: parent
      textFormat: Text.PlainText
      text: heroBtn.glyph
      color: (heroBtn.emphasized || heroBtn.active) ? heroBtn.tint : root.popupForeground
      font.family: root.widgetFontFamily
      font.pixelSize: Style.font.heading
    }

    MouseArea {
      id: heroBtnMouse
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onEntered: heroBtn.hovered()
      onClicked: heroBtn.clicked()
    }

    PanelToolTip {
      visible: heroBtn.tooltip !== "" && heroBtnMouse.containsMouse
      text: heroBtn.tooltip
      fontFamily: root.widgetFontFamily
    }
  }

  component HealthPip: Item {
    id: pip
    property string label: ""
    property bool active: false
    property bool muted: false

    width: Style.space(12)
    height: Style.space(12)

    Rectangle {
      anchors.centerIn: parent
      width: Style.space(7)
      height: Style.space(7)
      radius: height / 2
      color: pip.active
        ? Commons.Color.accent
        : (pip.muted ? "transparent" : root.alpha(root.urgentColor, 0.80))
      border.width: (!pip.active && pip.muted) ? 1 : 0
      border.color: root.alpha(root.popupForeground, 0.28)

      Behavior on color { ColorAnimation { duration: Style.duration(140) } }
    }

    MouseArea {
      id: pipMouse
      anchors.fill: parent
      hoverEnabled: true
    }

    PanelToolTip {
      visible: pipMouse.containsMouse
      text: pip.label + ": " + (pip.active ? "Running" : (pip.muted ? "Off" : "Offline"))
      fontFamily: root.widgetFontFamily
    }
  }

  component ControlTile: Rectangle {
    id: ctile
    signal clicked()
    signal hovered()
    property string glyph: ""
    property string title: ""
    property string subtitle: ""
    property string tooltipText: ""
    property bool active: false
    property bool hasCursor: false

    implicitHeight: Style.space(62)
    radius: Style.cornerRadius
    color: {
      if (ctile.hasCursor) {
        return ctile.active
          ? root.alpha(Commons.Color.accent, 0.24)
          : Style.hoverFillFor(root.popupForeground, Commons.Color.accent)
      }
      return ctile.active
        ? root.alpha(Commons.Color.accent, 0.16)
        : root.alpha(root.popupForeground, 0.03)
    }
    border.width: ctile.hasCursor || ctile.active ? 1 : 1
    border.color: ctile.hasCursor
      ? root.alpha(Commons.Color.accent, 0.65)
      : (ctile.active
        ? root.alpha(Commons.Color.accent, 0.34)
        : root.alpha(root.popupForeground, 0.08))

    Behavior on color { ColorAnimation { duration: Style.duration(110) } }
    Behavior on border.color { ColorAnimation { duration: Style.duration(110) } }

    Rectangle {
      id: statusDot
      anchors.top: parent.top
      anchors.topMargin: Style.space(10)
      anchors.right: parent.right
      anchors.rightMargin: Style.space(10)
      width: Style.space(7)
      height: Style.space(7)
      radius: height / 2
      color: ctile.active ? Commons.Color.accent : "transparent"
      border.width: ctile.active ? 0 : 1
      border.color: root.alpha(root.popupForeground, 0.28)

      Behavior on color { ColorAnimation { duration: Style.duration(120) } }
    }

    Row {
      anchors.left: parent.left
      anchors.leftMargin: Style.space(11)
      anchors.right: parent.right
      anchors.rightMargin: Style.space(10)
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(10)

      Rectangle {
        id: iconPill
        width: Style.space(32)
        height: Style.space(32)
        radius: Style.cornerRadius
        anchors.verticalCenter: parent.verticalCenter
        color: ctile.active
          ? root.alpha(Commons.Color.accent, 0.22)
          : root.alpha(root.popupForeground, 0.05)

        Behavior on color { ColorAnimation { duration: Style.duration(120) } }

        Text {
          anchors.centerIn: parent
          textFormat: Text.PlainText
          text: ctile.glyph
          color: ctile.active ? root.popupForeground : root.dimForeground
          font.family: root.widgetFontFamily
          font.pixelSize: Style.font.heading
        }
      }

      Column {
        width: Math.max(0, parent.width - iconPill.width - Style.space(10))
        anchors.verticalCenter: parent.verticalCenter
        spacing: Style.space(2)

        Text {
          textFormat: Text.PlainText
          text: ctile.title
          width: parent.width
          color: ctile.active || ctile.hasCursor ? root.popupForeground : root.alpha(root.popupForeground, 0.65)
          font.family: root.widgetFontFamily
          font.pixelSize: Style.font.bodySmall
          font.bold: true
          elide: Text.ElideRight
        }

        Text {
          textFormat: Text.PlainText
          text: ctile.subtitle
          width: parent.width
          color: ctile.active ? Commons.Color.accent : root.dimForeground
          font.family: root.widgetFontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }
      }
    }

    MouseArea {
      id: ctileMouse
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onEntered: ctile.hovered()
      onClicked: ctile.clicked()
    }

    PanelToolTip {
      visible: ctile.tooltipText !== "" && ctileMouse.containsMouse
      text: ctile.tooltipText
      fontFamily: root.widgetFontFamily
    }
  }

  component SpeedPill: Rectangle {
    id: spill
    signal clicked()
    signal hovered()
    property real preset: 1.0
    property bool selected: false
    property bool hasCursor: false

    implicitHeight: Style.space(30)
    radius: Style.cornerRadius
    color: {
      if (spill.hasCursor) return root.alpha(Commons.Color.accent, spill.selected ? 0.30 : 0.14)
      if (spill.selected) return root.alpha(Commons.Color.accent, 0.24)
      return root.alpha(root.popupForeground, 0.03)
    }
    border.width: 1
    border.color: {
      if (spill.hasCursor) return root.alpha(Commons.Color.accent, 0.70)
      if (spill.selected) return root.alpha(Commons.Color.accent, 0.50)
      return root.alpha(root.popupForeground, 0.10)
    }

    Behavior on color { ColorAnimation { duration: Style.duration(90) } }
    Behavior on border.color { ColorAnimation { duration: Style.duration(90) } }

    Text {
      anchors.centerIn: parent
      textFormat: Text.PlainText
      text: root.formatSpeed(spill.preset)
      color: spill.selected ? root.popupForeground : root.dimForeground
      font.family: root.widgetFontFamily
      font.pixelSize: Style.font.bodySmall
      font.bold: spill.selected
    }

    MouseArea {
      id: spillMouse
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onEntered: spill.hovered()
      onClicked: spill.clicked()
    }
  }

  component ReplyRow: CursorSurface {
    id: rrow
    signal clicked()
    signal hovered()
    property string replyText: ""
    property int rowIndex: 0
    property bool copied: false
    foreground: root.popupForeground
    accent: Commons.Color.accent
    implicitHeight: Style.space(32)
    color: hasCursor
      ? Style.hoverFillFor(root.popupForeground, Commons.Color.accent)
      : (copied ? root.alpha(Commons.Color.accent, 0.12) : root.alpha(root.popupForeground, 0.03))

    Row {
      anchors.left: parent.left
      anchors.leftMargin: Style.space(10)
      anchors.right: copiedBadge.left
      anchors.rightMargin: Style.space(8)
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(8)

      Text {
        textFormat: Text.PlainText
        text: rrow.copied ? "󰄬" : "󰆏"
        color: rrow.copied || rrow.hasCursor ? Commons.Color.accent : root.dimForeground
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.body
        anchors.verticalCenter: parent.verticalCenter
      }

      Text {
        textFormat: Text.PlainText
        text: rrow.replyText
        color: root.popupForeground
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.bodySmall
        elide: Text.ElideRight
        width: Math.max(0, parent.width - Style.space(22))
        anchors.verticalCenter: parent.verticalCenter
      }
    }

    Text {
      id: copiedBadge
      anchors.right: parent.right
      anchors.rightMargin: Style.space(10)
      anchors.verticalCenter: parent.verticalCenter
      textFormat: Text.PlainText
      text: rrow.copied ? "Copied" : ("#" + (rrow.rowIndex + 1))
      color: rrow.copied ? Commons.Color.accent : root.dimForeground
      font.family: root.widgetFontFamily
      font.pixelSize: Style.font.caption
      font.bold: rrow.copied
    }

    MouseArea {
      id: rrowMouse
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onEntered: rrow.hovered()
      onClicked: rrow.clicked()
    }

    PanelToolTip {
      visible: rrow.replyText !== "" && rrowMouse.containsMouse
      text: rrow.replyText
      fontFamily: root.widgetFontFamily
    }
  }

  component FooterTile: Rectangle {
    id: ftile
    signal clicked()
    signal hovered()
    property string glyph: ""
    property string title: ""
    property string tooltip: ""
    property bool hasCursor: false

    implicitHeight: ftileBody.implicitHeight + Style.space(18)
    radius: Style.cornerRadius
    color: hasCursor ? root.alpha(Commons.Color.accent, 0.14) : root.alpha(root.popupForeground, 0.05)

    Behavior on color { ColorAnimation { duration: Style.duration(100) } }

    Row {
      id: ftileBody
      anchors.centerIn: parent
      spacing: Style.space(7)

      Text {
        anchors.verticalCenter: parent.verticalCenter
        textFormat: Text.PlainText
        text: ftile.glyph
        color: Commons.Color.accent
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.icon
      }

      Text {
        anchors.verticalCenter: parent.verticalCenter
        textFormat: Text.PlainText
        text: ftile.title
        color: ftile.hasCursor ? Commons.Color.accent : root.popupForeground
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: true
      }
    }

    MouseArea {
      id: ftileMouse
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onEntered: ftile.hovered()
      onClicked: ftile.clicked()
    }

    PanelToolTip {
      visible: ftile.tooltip !== "" && ftileMouse.containsMouse
      text: ftile.tooltip
      fontFamily: root.widgetFontFamily
    }
  }
}
