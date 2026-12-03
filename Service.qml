import QtQuick
import Quickshell
import Quickshell.Io
import "overlay" as Overlay

// Omarchy shell service entry point for suns.fogg.
// Hosts the reactive spark overlay directly inside omarchy-shell (no second
// Quickshell instance) and shares live voice/service state with BarWidget.qml.
Item {
  id: root

  property var shell: null
  property var manifest: null
  property string omarchyPath: ""

  readonly property string sourceDir: manifest && manifest.__sourceDir ? String(manifest.__sourceDir) : ""
  readonly property string foggBin: sourceDir !== "" ? (sourceDir + "/fogg") : "fogg"

  readonly property alias phase: sparkOverlay.phase
  readonly property alias caption: sparkOverlay.caption
  readonly property alias said: sparkOverlay.said
  readonly property alias followup: sparkOverlay.followup
  readonly property alias confirm: sparkOverlay.confirm
  readonly property alias bugId: sparkOverlay.bugId

  property bool statusLoaded: false
  property bool busy: false
  property bool wakeActive: false
  property string wakeWord: "fogg"
  property bool voiceEnabled: true
  property bool voiceActive: false
  property real voiceSpeed: 1.25
  property string voiceName: ""
  property bool subtitlesEnabled: true
  property bool subtitlesActive: false
  property bool duckEnabled: true
  property bool overlayLive: true
  property bool onboardingCompleted: true
  property bool hasLastReply: false
  property string lastReply: ""
  property var recentReplies: []
  property string openBugId: ""
  property string modelLabel: ""
  property string activePress: "deactivate"
  property string doubleTapAction: "mute_voice"

  function refreshStatus() {
    if (statusProcess.running) return
    statusProcess.command = [root.foggBin, "status", "--json"]
    statusProcess.running = true
  }

  function runAction(args) {
    if (actionProcess.running) {
      Quickshell.execDetached([root.foggBin].concat(args))
      delayedRefresh.restart()
      return
    }
    root.busy = true
    actionProcess.command = [root.foggBin].concat(args)
    actionProcess.running = true
  }

  function toggleListen() {
    Quickshell.execDetached([root.foggBin, "toggle"])
  }

  function cancelListen() {
    Quickshell.execDetached([root.foggBin, "cancel"])
  }

  function toggleWake() {
    var next = !root.wakeActive
    root.wakeActive = next
    runAction(["wake", next ? "on" : "off"])
  }

  function toggleVoice() {
    var next = !root.voiceEnabled
    root.voiceEnabled = next
    runAction(["voice", next ? "on" : "off"])
  }

  function toggleSubtitles() {
    var next = !root.subtitlesEnabled
    root.subtitlesEnabled = next
    runAction(["subtitles", next ? "on" : "off"])
  }

  function toggleDuck() {
    var next = !root.duckEnabled
    root.duckEnabled = next
    runAction(["audio", "duck", next ? "on" : "off"])
  }

  function setVoiceSpeed(speed) {
    var num = Number(speed)
    if (!isFinite(num) || num < 0.5 || num > 2.5) return
    root.voiceSpeed = num
    runAction(["config", "set", "voice.speed", String(num)])
  }

  function testVoice() {
    Quickshell.execDetached([root.foggBin, "voice", "test"])
  }

  function copyLastReply() {
    Quickshell.execDetached([root.foggBin, "copy"])
  }

  function copyReply(oneBasedIndex) {
    var idx = Math.max(1, Math.min(10, parseInt(String(oneBasedIndex || 1), 10) || 1))
    Quickshell.execDetached([root.foggBin, "copy", String(idx), "--quiet"])
  }

  function openSettings(page) {
    if (page && String(page).length > 0)
      Quickshell.execDetached([root.foggBin, "settings", "--page", String(page)])
    else
      Quickshell.execDetached([root.foggBin, "settings"])
  }

  function openSetup() {
    Quickshell.execDetached([root.foggBin, "setup"])
  }

  function openBugReport() {
    if (root.bugId !== "") {
      sparkOverlay.openBugReport()
    } else if (root.openBugId !== "") {
      Quickshell.execDetached([root.foggBin, "bug", "open", "--bug", root.openBugId])
    } else {
      Quickshell.execDetached([root.foggBin, "bug", "open"])
    }
  }

  Overlay.SparkOverlay {
    id: sparkOverlay
    foggBin: root.foggBin
    prepareSocket: true
    onPhaseChanged: {
      if (phase === "done" || phase === "idle" || phase === "error")
        delayedRefresh.restart()
    }
    onVoiceMutedChanged: {
      if (voiceStateKnown)
        root.voiceEnabled = !voiceMuted
    }
  }

  Process {
    id: statusProcess
    stdout: StdioCollector {
      id: statusStdout
      waitForEnd: true
    }
    onExited: function(exitCode) {
      if (exitCode !== 0) return
      const raw = String(statusStdout.text || "").trim()
      if (!raw) return
      try {
        const data = JSON.parse(raw)
        root.wakeActive = Boolean(data.wake_active)
        root.wakeWord = String(data.wake_word || "fogg").slice(0, 32)
        root.voiceEnabled = Boolean(data.voice_enabled)
        root.voiceActive = Boolean(data.voice_active)
        const parsedSpeed = Number(data.voice_speed)
        if (isFinite(parsedSpeed) && parsedSpeed >= 0.5 && parsedSpeed <= 2.5)
          root.voiceSpeed = parsedSpeed
        root.voiceName = String(data.voice_name || "").slice(0, 64)
        root.subtitlesEnabled = Boolean(data.subtitles_enabled)
        root.subtitlesActive = Boolean(data.subtitles_active)
        root.duckEnabled = Boolean(data.duck_enabled)
        root.overlayLive = Boolean(data.overlay_live)
        root.onboardingCompleted = Boolean(data.onboarding_completed)
        root.hasLastReply = Boolean(data.has_last_reply)
        root.lastReply = String(data.last_reply || "").slice(0, 160)
        const rawReplies = Array.isArray(data.recent_replies) ? data.recent_replies : []
        const bounded = []
        for (var i = 0; i < rawReplies.length && bounded.length < 3; i++) {
          const item = String(rawReplies[i] || "").trim().slice(0, 160)
          if (item.length > 0) bounded.push(item)
        }
        if (bounded.length === 0 && root.lastReply !== "")
          bounded.push(root.lastReply)
        root.recentReplies = bounded
        root.openBugId = String(data.open_bug_id || "").slice(0, 64)
        root.modelLabel = String(data.model_label || "").slice(0, 80)
        root.activePress = String(data.active_press || "deactivate")
        root.doubleTapAction = String(data.double_tap_action || "mute_voice")
        root.statusLoaded = true
      } catch (e) {
        console.warn("suns.fogg: failed to parse status json:", e)
      }
    }
  }

  Process {
    id: actionProcess
    onExited: {
      root.busy = false
      root.refreshStatus()
    }
  }

  Timer {
    id: delayedRefresh
    interval: 450
    onTriggered: root.refreshStatus()
  }

  Timer {
    id: pollTimer
    interval: 15000
    repeat: true
    running: true
    onTriggered: root.refreshStatus()
  }

  Component.onCompleted: root.refreshStatus()
}
