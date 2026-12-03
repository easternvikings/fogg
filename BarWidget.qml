import QtQuick
import QtQuick.Effects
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
  readonly property bool voiceEnabled: foggService ? foggService.voiceEnabled : true
  readonly property bool subtitlesEnabled: foggService ? foggService.subtitlesEnabled : true
  readonly property bool duckEnabled: foggService ? foggService.duckEnabled : true
  readonly property bool hasLastReply: foggService ? foggService.hasLastReply : false
  readonly property string lastReply: foggService ? foggService.lastReply : ""
  readonly property string modelLabel: foggService ? foggService.modelLabel : ""
  readonly property string bugId: foggService ? foggService.bugId : ""
  readonly property string activePress: foggService ? foggService.activePress : "deactivate"

  property bool popupOpen: false

  function close() {
    popupOpen = false
  }

  function runFallback(args) {
    Quickshell.execDetached(["fogg"].concat(args))
  }

  readonly property string statusText: {
    if (phase === "listening") return "Listening"
    if (phase === "thinking") return "Thinking"
    if (phase === "speaking") return "Speaking"
    if (phase === "error") return "Error"
    return wakeActive ? "Wake word on" : "Idle"
  }

  readonly property string iconFile: voiceEnabled ? "fogg-symbolic.svg" : "fogg-muted-symbolic.svg"

  readonly property color baseForeground: root.bar ? root.bar.barForeground : Commons.Color.foreground
  readonly property color popupForeground: root.bar ? root.bar.foreground : Commons.Color.foreground
  readonly property color urgentColor: root.bar ? root.bar.urgent : Commons.Color.urgent
  readonly property string widgetFontFamily: root.bar && root.bar.fontFamily ? root.bar.fontFamily : Style.font.family

  readonly property color iconColor: {
    if (isError) return urgentColor
    if (isActivePhase) return Commons.Color.accent
    return baseForeground
  }

  readonly property string tooltipText: {
    var tip = "fogg · " + statusText
    if (!voiceEnabled) tip += " · Voice muted"
    if (modelLabel !== "") tip += " (" + modelLabel + ")"
    return tip
  }

  implicitWidth: root.vertical ? root.barSize : Style.bar.iconSlot
  implicitHeight: root.vertical ? Style.bar.iconSlot : root.barSize

  Item {
    id: iconContainer
    anchors.centerIn: parent
    width: Style.bar.iconSize
    height: Style.bar.iconSize

    Image {
      id: logoSource
      anchors.fill: parent
      fillMode: Image.PreserveAspectFit
      sourceSize.width: Math.round(width * Screen.devicePixelRatio)
      sourceSize.height: Math.round(height * Screen.devicePixelRatio)
      source: Qt.resolvedUrl("assets/icons/" + root.iconFile)
      visible: false
      layer.enabled: true
    }

    Rectangle {
      id: logoTint
      anchors.fill: logoSource
      color: root.iconColor
      layer.enabled: true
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

  MouseArea {
    anchors.fill: parent
    hoverEnabled: true
    cursorShape: Qt.PointingHandCursor
    acceptedButtons: Qt.LeftButton | Qt.RightButton | Qt.MiddleButton

    onClicked: function(mouse) {
      if (mouse.button === Qt.RightButton) {
        if (root.foggService) root.foggService.toggleListen()
        else root.runFallback(["toggle"])
      } else if (mouse.button === Qt.MiddleButton) {
        if (root.foggService) root.foggService.openSettings("")
        else root.runFallback(["settings"])
      } else {
        root.popupOpen = !root.popupOpen
        if (root.popupOpen && root.foggService) root.foggService.refreshStatus()
      }
    }
    onEntered: if (root.bar) root.bar.showTooltip(root, root.tooltipText)
    onExited: if (root.bar) root.bar.hideTooltip(root)
  }

  PopupCard {
    id: popup
    anchorItem: root
    bar: root.bar
    owner: root
    open: root.popupOpen
    contentWidth: popup.fittedContentWidth(Style.space(300))
    contentHeight: popup.fittedContentHeight(column.implicitHeight)

    Column {
      id: column
      anchors.fill: parent
      spacing: Style.space(10)

      Row {
        width: parent.width
        spacing: Style.space(8)

        Column {
          width: parent.width - statusBadge.width - Style.space(8)
          spacing: Style.space(2)

          Text {
            textFormat: Text.PlainText
            text: "fogg"
            color: root.popupForeground
            font.family: root.widgetFontFamily
            font.pixelSize: Style.font.subtitle
            font.bold: true
            elide: Text.ElideRight
            width: parent.width
          }

          Text {
            visible: root.modelLabel !== ""
            textFormat: Text.PlainText
            text: root.modelLabel
            color: Qt.darker(root.popupForeground, 1.35)
            font.family: root.widgetFontFamily
            font.pixelSize: Style.font.caption
            elide: Text.ElideRight
            width: parent.width
          }
        }

        BorderSurface {
          id: statusBadge
          anchors.verticalCenter: parent.verticalCenter
          radius: Style.cornerRadius
          width: badgeText.implicitWidth + Style.space(14)
          height: badgeText.implicitHeight + Style.space(6)
          color: Style.normalFillFor(root.isActivePhase ? Commons.Color.accent : root.popupForeground, Commons.Color.accent)
          borderSpec: Border.controlSpec("normal", root.isActivePhase ? Commons.Color.accent : root.popupForeground, Commons.Color.accent)

          Text {
            id: badgeText
            anchors.centerIn: parent
            textFormat: Text.PlainText
            text: root.statusText
            color: root.isError ? root.urgentColor : (root.isActivePhase ? Commons.Color.accent : root.popupForeground)
            font.family: root.widgetFontFamily
            font.pixelSize: Style.font.caption
            font.bold: true
          }
        }
      }

      Button {
        width: parent.width
        bordered: true
        active: root.isActivePhase
        iconText: root.isActivePhase ? "󰓛" : "󰍬"
        text: root.isActivePhase
              ? (root.activePress === "deactivate" ? "Deactivate fogg" : "Stop listening")
              : "Speak now"
        foreground: root.popupForeground
        fontFamily: root.widgetFontFamily
        onClicked: {
          root.popupOpen = false
          if (root.foggService) root.foggService.toggleListen()
          else root.runFallback(["toggle"])
        }
      }

      PanelSeparator {
        foreground: root.popupForeground
      }

      Column {
        width: parent.width
        spacing: Style.space(6)

        Toggle {
          width: parent.width
          label: "Wake word"
          description: "Hands-free \"fogg\" listener"
          checked: root.wakeActive
          foreground: root.popupForeground
          accent: Commons.Color.accent
          fontFamily: root.widgetFontFamily
          onClicked: {
            if (root.foggService) root.foggService.toggleWake()
            else root.runFallback(["wake", root.wakeActive ? "off" : "on"])
          }
        }

        Toggle {
          width: parent.width
          label: "Voice replies"
          description: "Local Kokoro streaming TTS"
          checked: root.voiceEnabled
          foreground: root.popupForeground
          accent: Commons.Color.accent
          fontFamily: root.widgetFontFamily
          onClicked: {
            if (root.foggService) root.foggService.toggleVoice()
            else root.runFallback(["voice", root.voiceEnabled ? "off" : "on"])
          }
        }

        Toggle {
          width: parent.width
          label: "Live subtitles"
          description: "Streaming whisper-server captions"
          checked: root.subtitlesEnabled
          foreground: root.popupForeground
          accent: Commons.Color.accent
          fontFamily: root.widgetFontFamily
          onClicked: {
            if (root.foggService) root.foggService.toggleSubtitles()
            else root.runFallback(["subtitles", root.subtitlesEnabled ? "off" : "on"])
          }
        }

        Toggle {
          width: parent.width
          label: "Audio ducking"
          description: "Lower other media while talking"
          checked: root.duckEnabled
          foreground: root.popupForeground
          accent: Commons.Color.accent
          fontFamily: root.widgetFontFamily
          onClicked: {
            if (root.foggService) root.foggService.toggleDuck()
            else root.runFallback(["audio", "duck", root.duckEnabled ? "off" : "on"])
          }
        }
      }

      PanelSeparator {
        visible: root.hasLastReply || root.bugId !== ""
        foreground: root.popupForeground
      }

      Button {
        visible: root.hasLastReply
        width: parent.width
        leftAlign: true
        bordered: true
        iconText: "󰆏"
        text: "Copy last reply"
        tooltipText: root.lastReply
        foreground: root.popupForeground
        fontFamily: root.widgetFontFamily
        onClicked: {
          root.popupOpen = false
          if (root.foggService) root.foggService.copyLastReply()
          else root.runFallback(["copy"])
        }
      }

      Button {
        visible: root.bugId !== ""
        width: parent.width
        leftAlign: true
        bordered: true
        iconText: "󰃤"
        text: "Report recent issue"
        foreground: root.urgentColor
        fontFamily: root.widgetFontFamily
        onClicked: {
          root.popupOpen = false
          if (root.foggService) root.foggService.openBugReport()
          else root.runFallback(["bug", "open"])
        }
      }

      PanelSeparator {
        foreground: root.popupForeground
      }

      Row {
        width: parent.width
        spacing: Style.space(6)

        Button {
          width: (parent.width - Style.space(6)) / 2
          bordered: true
          iconText: "󰒓"
          text: "Settings"
          foreground: root.popupForeground
          fontFamily: root.widgetFontFamily
          onClicked: {
            root.popupOpen = false
            if (root.foggService) root.foggService.openSettings("")
            else root.runFallback(["settings"])
          }
        }

        Button {
          width: (parent.width - Style.space(6)) / 2
          bordered: true
          iconText: "󱓞"
          text: "Setup"
          foreground: root.popupForeground
          fontFamily: root.widgetFontFamily
          onClicked: {
            root.popupOpen = false
            if (root.foggService) root.foggService.openSetup()
            else root.runFallback(["setup"])
          }
        }
      }
    }
  }
}
