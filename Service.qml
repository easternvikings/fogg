import QtQuick
import Quickshell
import Quickshell.Io
import "overlay" as Overlay

// Omarchy shell service entry point for easternvikings.fogg.
// Hosts the reactive spark overlay directly inside omarchy-shell (no second
// Quickshell instance) and shares live voice/service state with BarWidget.qml.
Item {
  id: root

  property var shell: null
  property var manifest: null
  property string omarchyPath: ""

  readonly property string resolvedDir: {
    var u = String(Qt.resolvedUrl("fogg") || "")
    if (u.indexOf("file://") === 0) {
      var p = u.slice(7)
      try { p = decodeURIComponent(p) } catch (e) {}
      var slash = p.lastIndexOf("/")
      if (slash > 0) return p.slice(0, slash)
    }
    return ""
  }
  readonly property string sourceDir: manifest && manifest.__sourceDir ? String(manifest.__sourceDir) : resolvedDir
  readonly property string foggBin: sourceDir !== "" ? (sourceDir + "/fogg") : "fogg"

  onFoggBinChanged: {
    if (!root.statusLoaded && root.foggBin !== "")
      Qt.callLater(root.refreshStatus)
  }

  readonly property alias phase: sparkOverlay.phase
  readonly property alias caption: sparkOverlay.caption
  readonly property alias kind: sparkOverlay.kind
  readonly property alias thinkingElapsedSec: sparkOverlay.thinkingElapsedSec
  readonly property alias said: sparkOverlay.said
  readonly property alias followup: sparkOverlay.followup
  readonly property alias confirm: sparkOverlay.confirm
  readonly property alias bugId: sparkOverlay.bugId

  property bool statusLoaded: false
  property bool busy: false
  property bool wakeActive: false
  property string wakeWord: "Fogg"
  property bool voiceEnabled: true
  property bool voiceActive: false
  property bool voiceInstalling: false
  property int voiceInstallPercent: 0
  property string voiceInstallLabel: ""
  property string voiceInstallDetail: ""
  property real voiceSpeed: 1.1
  property real voiceVolume: 1.0
  property string voiceName: "af_bella"
  property bool subtitlesEnabled: true
  property bool subtitlesActive: false
  property bool talkbackEnabled: false
  property int talkbackWindowSec: 6
  property bool sttReady: true
  property bool sttInstalling: false
  property int sttInstallPercent: 0
  property string sttInstallLabel: ""
  property string sttInstallDetail: ""
  property string sttInstallError: ""
  property bool setupNeeded: false
  property var setupMissing: []
  property bool pauseOther: true
  property bool overlayLive: true
  property bool onboardingCompleted: true
  property bool hasLastReply: false
  property string lastReply: ""
  property var recentReplies: []
  property string openBugId: ""
  property string modelLabel: ""
  property string modelProvider: "claude"
  property string modelId: ""
  property var providers: []
  property var activationKeys: []
  property string activationKey: ""
  property var dictationKeys: []
  property string dictationKey: ""
  property bool dictationEnabled: true
  property string dictationOutput: "type"
  property string activePress: "deactivate"
  property string doubleTapAction: "mute_voice"
  property int tapMs: 250
  property int doubleMs: 400
  property var runningTasks: []
  property int runningTaskCount: 0
  property string activeTaskLabel: ""
  property string activeTaskProgress: ""
  property int activeTaskElapsedSec: 0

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

  function toggleDictate() {
    Quickshell.execDetached([root.foggBin, "dictate", "toggle"])
  }

  function cancelTask(taskId) {
    var id = String(taskId || "").trim().slice(0, 32)
    if (!id) return
    runAction(["task", "cancel", id])
  }

  function cancelAllTasks() {
    runAction(["task", "cancel", "all"])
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

  function toggleTalkback() {
    var next = !root.talkbackEnabled
    root.talkbackEnabled = next
    runAction(["talkback", next ? "on" : "off"])
  }

  function setTalkbackWindow(seconds) {
    var secs = Math.max(1, Math.min(60, Math.round(Number(seconds))))
    if (!isFinite(secs)) return
    root.talkbackWindowSec = secs
    runAction(["config", "set", "speech.reply_window_s", String(secs)])
  }

  function togglePauseOther() {
    var next = !root.pauseOther
    root.pauseOther = next
    runAction(["config", "set", "audio.pause_other", next ? "true" : "false"])
  }

  function setVoiceSpeed(speed) {
    var num = Number(speed)
    if (!isFinite(num) || num < 0.5 || num > 2.5) return
    root.voiceSpeed = num
    runAction(["config", "set", "voice.speed", String(num)])
  }

  // Fogg's own voice level (voice.volume), applied from the next spoken reply.
  function setVoiceVolume(volume) {
    var num = Math.round(Number(volume) * 100) / 100
    if (!isFinite(num) || num < 0 || num > 1) return
    root.voiceVolume = num
    runAction(["config", "set", "voice.volume", String(num)])
  }

  function setModel(providerId, modelId) {
    var prov = String(providerId || "").trim().slice(0, 32)
    var mod = String(modelId || "").trim().slice(0, 96)
    if (!prov) return
    root.modelProvider = prov
    if (mod) root.modelId = mod
    var list = root.providers || []
    for (var i = 0; i < list.length; i++) {
      if (list[i].id === prov) {
        root.modelLabel = list[i].label + (mod ? (" (" + mod + ")") : (list[i].model ? (" (" + list[i].model + ")") : ""))
        break
      }
    }
    var args = ["model", "use", prov]
    if (mod) args.push(mod)
    runAction(args)
  }

  function setActivePress(mode) {
    var val = String(mode || "").trim().slice(0, 24)
    if (val !== "deactivate" && val !== "interrupt") return
    root.activePress = val
    runAction(["keys", "active-press", val])
  }

  function setDoubleTapAction(action) {
    var val = String(action || "").trim().slice(0, 24)
    if (val !== "mute_voice" && val !== "command" && val !== "off") return
    root.doubleTapAction = val
    runAction(["keys", "double-tap", val])
  }

  function testVoice() {
    Quickshell.execDetached([root.foggBin, "voice", "test"])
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

  function openTutorial() {
    Quickshell.execDetached([root.foggBin, "tutorial"])
  }

  function runInit() {
    Quickshell.execDetached([
      "bash", "-c",
      'bin="$1"; ' +
      'if command -v omarchy-launch-floating-terminal-with-presentation >/dev/null 2>&1; then ' +
      '  exec omarchy-launch-floating-terminal-with-presentation "$(printf %q "$bin") init"; ' +
      'elif command -v xdg-terminal-exec >/dev/null 2>&1; then ' +
      '  exec xdg-terminal-exec --app-id=org.omarchy.terminal --title="Fogg Setup" -e "$bin" init; ' +
      'else ' +
      '  exec foot -e "$bin" init; ' +
      'fi',
      "fogg-init",
      root.foggBin
    ])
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
    onTasksChanged: function(count) {
      var nextCount = Math.max(0, Number(count) || 0)
      var countChanged = nextCount !== root.runningTaskCount || nextCount !== (root.runningTasks ? root.runningTasks.length : 0)
      root.runningTaskCount = nextCount
      if (nextCount === 0) {
        root.runningTasks = []
        root.activeTaskLabel = ""
        root.activeTaskProgress = ""
        root.activeTaskElapsedSec = 0
      }
      if (countChanged)
        delayedRefresh.restart()
    }
    onTaskProgressChanged: function(count, label, progress, elapsedSec, mode) {
      var nextCount = Math.max(0, Number(count) || 0)
      if (nextCount <= 0) {
        root.activeTaskLabel = ""
        root.activeTaskProgress = ""
        root.activeTaskElapsedSec = 0
        return
      }
      if (label !== "") root.activeTaskLabel = label.slice(0, 80)
      if (progress !== "") root.activeTaskProgress = progress.slice(0, 100)
      root.activeTaskElapsedSec = Math.max(0, Number(elapsedSec) || 0)
      if (root.runningTasks && root.runningTasks.length > 0 && progress !== "") {
        var updated = []
        for (var i = 0; i < root.runningTasks.length; i++) {
          var item = root.runningTasks[i]
          if (i === root.runningTasks.length - 1) {
            updated.push({
              id: item.id,
              label: label !== "" ? label.slice(0, 80) : item.label,
              progress: progress.slice(0, 100),
              elapsed_s: Math.max(Number(elapsedSec) || 0, Number(item.elapsed_s) || 0),
              mode: mode !== "" ? mode.slice(0, 16) : item.mode
            })
          } else {
            updated.push(item)
          }
        }
        root.runningTasks = updated
      }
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
        root.wakeWord = String(data.wake_word || "Fogg").slice(0, 32)
        root.voiceEnabled = Boolean(data.voice_enabled)
        root.voiceActive = Boolean(data.voice_active)
        root.voiceInstalling = Boolean(data.voice_installing)
        const parsedVoicePct = parseInt(String(data.voice_install_percent), 10)
        root.voiceInstallPercent = isFinite(parsedVoicePct) ? Math.max(0, Math.min(100, parsedVoicePct)) : 0
        root.voiceInstallLabel = String(data.voice_install_label || "").slice(0, 80)
        root.voiceInstallDetail = String(data.voice_install_detail || "").slice(0, 80)
        const parsedSpeed = Number(data.voice_speed)
        if (isFinite(parsedSpeed) && parsedSpeed >= 0.5 && parsedSpeed <= 2.5)
          root.voiceSpeed = parsedSpeed
        const parsedVolume = Number(data.voice_volume)
        if (isFinite(parsedVolume) && parsedVolume >= 0 && parsedVolume <= 1)
          root.voiceVolume = parsedVolume
        root.voiceName = String(data.voice_name || "af_bella").slice(0, 64)
        root.subtitlesEnabled = Boolean(data.subtitles_enabled)
        root.subtitlesActive = Boolean(data.subtitles_active)
        root.talkbackEnabled = Boolean(data.talkback_enabled)
        const parsedTalkbackS = parseInt(String(data.talkback_window_s), 10)
        if (isFinite(parsedTalkbackS) && parsedTalkbackS >= 1 && parsedTalkbackS <= 60)
          root.talkbackWindowSec = parsedTalkbackS
        root.sttReady = data.stt_ready !== undefined ? Boolean(data.stt_ready) : true
        root.sttInstalling = Boolean(data.stt_installing)
        const parsedSttPct = parseInt(String(data.stt_install_percent), 10)
        root.sttInstallPercent = isFinite(parsedSttPct) ? Math.max(0, Math.min(100, parsedSttPct)) : 0
        root.sttInstallLabel = String(data.stt_install_label || "").slice(0, 80)
        root.sttInstallDetail = String(data.stt_install_detail || "").slice(0, 80)
        root.sttInstallError = String(data.stt_install_error || "").slice(0, 160)
        root.setupNeeded = Boolean(data.setup_needed)
        const rawMissing = Array.isArray(data.setup_missing) ? data.setup_missing : []
        const boundedMissing = []
        for (var mi = 0; mi < rawMissing.length && boundedMissing.length < 6; mi++) {
          const mitem = String(rawMissing[mi] || "").trim().slice(0, 48)
          if (mitem.length > 0) boundedMissing.push(mitem)
        }
        root.setupMissing = boundedMissing
        root.pauseOther = data.pause_other !== undefined ? Boolean(data.pause_other) : true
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
        root.modelProvider = String(data.model_provider || "claude").slice(0, 32)
        root.modelId = String(data.model_id || "").slice(0, 96)
        const rawProviders = Array.isArray(data.providers) ? data.providers : []
        const boundedProviders = []
        for (var pr = 0; pr < rawProviders.length && boundedProviders.length < 12; pr++) {
          const prov = rawProviders[pr]
          if (!prov || !prov.id) continue
          const rawPresets = Array.isArray(prov.presets) ? prov.presets : []
          const presets = []
          for (var pm = 0; pm < rawPresets.length && presets.length < 8; pm++) {
            const preset = rawPresets[pm]
            if (!preset || !preset.id) continue
            presets.push({
              id: String(preset.id).slice(0, 96),
              label: String(preset.label || preset.id).slice(0, 80)
            })
          }
          boundedProviders.push({
            id: String(prov.id).slice(0, 32),
            label: String(prov.label || prov.id).slice(0, 64),
            short_label: String(prov.short_label || prov.label || prov.id).slice(0, 32),
            model: String(prov.model || "").slice(0, 96),
            active: Boolean(prov.active),
            ready: Boolean(prov.ready),
            needs_key: Boolean(prov.needs_key),
            key_configured: Boolean(prov.key_configured),
            presets: presets
          })
        }
        if (boundedProviders.length > 0) root.providers = boundedProviders
        const rawKeys = Array.isArray(data.activation_keys) ? data.activation_keys : []
        const boundedKeys = []
        for (var ki = 0; ki < rawKeys.length && boundedKeys.length < 6; ki++) {
          const kitem = String(rawKeys[ki] || "").trim().slice(0, 48)
          if (kitem.length > 0) boundedKeys.push(kitem)
        }
        root.activationKeys = boundedKeys
        root.activationKey = boundedKeys.length > 0 ? boundedKeys[0] : String(data.activation_key || "").slice(0, 48)
        const rawDictKeys = Array.isArray(data.dictation_keys) ? data.dictation_keys : []
        const boundedDictKeys = []
        for (var di = 0; di < rawDictKeys.length && boundedDictKeys.length < 6; di++) {
          const ditem = String(rawDictKeys[di] || "").trim().slice(0, 48)
          if (ditem.length > 0) boundedDictKeys.push(ditem)
        }
        root.dictationKeys = boundedDictKeys
        root.dictationKey = boundedDictKeys.length > 0 ? boundedDictKeys[0] : String(data.dictation_key || "").slice(0, 48)
        root.dictationEnabled = data.dictation_enabled !== undefined ? Boolean(data.dictation_enabled) : true
        root.dictationOutput = String(data.dictation_output || "type").slice(0, 16)
        root.activePress = String(data.active_press || "deactivate")
        root.doubleTapAction = String(data.double_tap_action || "mute_voice")
        const parsedTapMs = parseInt(String(data.tap_ms), 10)
        if (isFinite(parsedTapMs) && parsedTapMs >= 50 && parsedTapMs <= 2000)
          root.tapMs = parsedTapMs
        const parsedDoubleMs = parseInt(String(data.double_ms), 10)
        if (isFinite(parsedDoubleMs) && parsedDoubleMs >= 100 && parsedDoubleMs <= 3000)
          root.doubleMs = parsedDoubleMs
        const rawTasks = Array.isArray(data.running_tasks) ? data.running_tasks : []
        const boundedTasks = []
        for (var ti = 0; ti < rawTasks.length && boundedTasks.length < 5; ti++) {
          const t = rawTasks[ti]
          if (!t || !t.id) continue
          boundedTasks.push({
            id: String(t.id).slice(0, 32),
            label: String(t.label || "Task").slice(0, 80),
            progress: String(t.progress || "Working on it…").slice(0, 80),
            elapsed_s: Math.max(0, Number(t.elapsed_s) || 0),
            mode: String(t.mode || "background").slice(0, 16)
          })
        }
        root.runningTasks = boundedTasks
        root.runningTaskCount = boundedTasks.length
        if (boundedTasks.length > 0) {
          var topTask = boundedTasks[boundedTasks.length - 1]
          root.activeTaskLabel = topTask.label
          root.activeTaskProgress = topTask.progress
          root.activeTaskElapsedSec = topTask.elapsed_s
        } else {
          root.activeTaskLabel = ""
          root.activeTaskProgress = ""
          root.activeTaskElapsedSec = 0
        }
        root.statusLoaded = true
      } catch (e) {
        console.warn("easternvikings.fogg: failed to parse status json:", e)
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
    interval: (root.runningTaskCount > 0 || root.voiceInstalling || root.sttInstalling) ? 2000 : 15000
    repeat: true
    running: true
    onTriggered: root.refreshStatus()
  }

  Component.onCompleted: Qt.callLater(root.refreshStatus)
}
