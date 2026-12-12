import QtQuick
import qs.Commons
import qs.Commons as Commons
import "VoiceUnlockModel.js" as VoiceUnlockModel

// Fixed 21px-wide indicator slot for the native Omarchy lock screen pill.
// Swaps cleanly across idle, listening (4x3px bars + 3px gaps), checking
// (4 pulsing dots), unlocked (checkmark), mismatch, soft_error, and paused
// with zero horizontal reflow.
Item {
  id: root

  property string voiceState: "idle"
  property real level: 0
  property string errorColor: VoiceUnlockModel.DEFAULT_ERROR_COLOR
  property int glyphPixelSize: Math.round(Style.font.heading * 1.125 * 1.1)

  readonly property string normalizedState: VoiceUnlockModel.normalizeState(voiceState)
  readonly property string slotMode: VoiceUnlockModel.slotModeForState(normalizedState)
  readonly property real clampedLevel: VoiceUnlockModel.clampLevel(level)
  readonly property color resolvedErrorColor: VoiceUnlockModel.resolveErrorColor(errorColor)
  readonly property color glyphColor: {
    if (normalizedState === "mismatch" || normalizedState === "paused") return resolvedErrorColor
    if (normalizedState === "unlocked") return Commons.Color.lock.text
    return Commons.Color.lock.placeholder
  }

  property real wavePhase: 0
  property real checkPhase: 0

  implicitWidth: VoiceUnlockModel.SLOT_WIDTH
  implicitHeight: Math.max(24, glyphPixelSize + 4)
  width: implicitWidth
  height: implicitHeight

  NumberAnimation on wavePhase {
    from: 0
    to: Math.PI * 2
    duration: 1400
    loops: Animation.Infinite
    running: root.visible && root.slotMode === "bars" && !Style.reduceMotion
  }

  NumberAnimation on checkPhase {
    from: 0
    to: VoiceUnlockModel.DOT_COUNT
    duration: 900
    loops: Animation.Infinite
    running: root.visible && root.slotMode === "dots" && !Style.reduceMotion
  }

  Text {
    id: glyphLabel
    objectName: "voiceGlyph"
    anchors.centerIn: parent
    visible: root.slotMode === "glyph"
    textFormat: Text.PlainText
    text: VoiceUnlockModel.glyphForState(root.normalizedState)
    color: root.glyphColor
    font.family: Style.font.family
    font.pixelSize: root.normalizedState === "unlocked" ? Math.round(root.glyphPixelSize * 1.05) : root.glyphPixelSize
    font.bold: root.normalizedState === "unlocked"
    horizontalAlignment: Text.AlignHCenter
    verticalAlignment: Text.AlignVCenter
    scale: 1.0

    Behavior on color {
      ColorAnimation { duration: Style.duration(110); easing.type: Easing.OutQuad }
    }
  }

  SequentialAnimation {
    id: unlockPopAnimation
    running: false
    NumberAnimation {
      target: glyphLabel
      property: "scale"
      from: 0.82
      to: 1.0
      duration: Style.duration(110)
      easing.type: Easing.OutQuad
    }
  }

  onNormalizedStateChanged: {
    if (normalizedState === "unlocked" && !Style.reduceMotion) {
      unlockPopAnimation.restart()
    } else {
      unlockPopAnimation.stop()
      glyphLabel.scale = 1.0
    }
  }

  Row {
    id: waveformBars
    objectName: "voiceWaveformBars"
    anchors.centerIn: parent
    spacing: VoiceUnlockModel.BAR_GAP
    visible: root.slotMode === "bars"

    Repeater {
      model: VoiceUnlockModel.BAR_COUNT

      Rectangle {
        required property int index
        width: VoiceUnlockModel.BAR_WIDTH
        height: VoiceUnlockModel.barHeight(index, root.clampedLevel, root.wavePhase)
        radius: width / 2
        anchors.verticalCenter: parent.verticalCenter
        color: Commons.Color.lock.text

        Behavior on height {
          NumberAnimation {
            duration: Style.duration(75)
            easing.type: Easing.OutQuad
          }
        }
      }
    }
  }

  Row {
    id: checkingDots
    objectName: "voiceCheckingDots"
    anchors.centerIn: parent
    spacing: VoiceUnlockModel.DOT_GAP
    visible: root.slotMode === "dots"

    Repeater {
      model: VoiceUnlockModel.DOT_COUNT

      Rectangle {
        required property int index
        width: VoiceUnlockModel.DOT_SIZE
        height: VoiceUnlockModel.DOT_SIZE
        radius: width / 2
        anchors.verticalCenter: parent.verticalCenter
        color: Commons.Color.lock.text
        opacity: VoiceUnlockModel.checkDotOpacity(index, root.checkPhase, Style.reduceMotion)
      }
    }
  }
}
