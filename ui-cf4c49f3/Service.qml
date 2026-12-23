import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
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
      if (slash > 0) {
        p = p.slice(0, slash)
        // When loaded from a content-hashed ui-<hash>/ bundle dir, step up to plugin root.
        return p.replace(/\/ui-[0-9a-f]{6,}$/, "")
      }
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
  readonly property alias mode: sparkOverlay.mode
  readonly property alias isDictate: sparkOverlay.isDictate
  readonly property alias latched: sparkOverlay.latched
  readonly property alias polishing: sparkOverlay.polishing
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
  // Voice barge-in (wake.barge_in): Fogg listens only while it is speaking.
  property string bargeInMode: "auto"
  property bool bargeInActive: false
  property string bargeInReason: "off"
  // Last reason seen while in auto, so an optimistic switch to auto predicts right.
  property string bargeInAutoReason: ""
  property bool sttReady: true
  property bool sttInstalling: false
  property int sttInstallPercent: 0
  property string sttInstallLabel: ""
  property string sttInstallDetail: ""
  property string sttInstallError: ""
  property bool setupNeeded: false
  property var setupMissing: []
  property bool telemetryEnabled: false
  property bool telemetryPromptNeeded: false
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
  property string modelFallbackMode: "auto"
  property var modelFallbackOrder: []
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
  // Running tasks, oldest first: [{id, label, progress, elapsed_s, mode, backend,
  // t3_thread_id, t3_link, seat, state, vibe, queued, focused}]. `state` is running,
  // waiting_user or pending; `vibe` the look of its work on the orb: code, scan, ask or "".
  property var runningTasks: []
  property int runningTaskCount: 0
  // The task the orb and the next spoken follow-up are on.
  property string focusedTaskId: ""
  // The overlay has sent a task list of its own, which is fresher than a status poll.
  property bool taskListSeen: false
  property string activeTaskLabel: ""
  property string activeTaskProgress: ""
  property int activeTaskElapsedSec: 0
  property string harnessPermissionMode: "manual"
  property bool harnessPermissionless: false
  // Chat history shown in the widget's History view:
  // [{time, heard, reply, fast_path, model_ms, route_via, semantic_ms, semantic_score, alias_name}], oldest first.
  property var historyTurns: []
  property bool historyLoaded: false
  // A view the next widget open() should land on (set by `fogg history`).
  property string requestedView: ""
  // A newer release worth updating for, from the cached daily check. All four are
  // empty for quiet maintenance releases and once the user dismisses the version.
  property bool updateAvailable: false
  property string updateLatest: ""
  property string updateHook: ""
  property string updateCmd: ""
  // The version dismissed in this session. A status poll already running when the
  // user dismisses still reports it, and must not bring the card back.
  property string updateDismissed: ""

  function refreshHistory() {
    if (historyProcess.running) return
    historyProcess.command = [root.foggBin, "history", "--json", "100"]
    historyProcess.running = true
  }

  function takeRequestedView() {
    var v = root.requestedView
    root.requestedView = ""
    return v
  }

  function refreshStatus(light) {
    if (statusProcess.running) return
    var args = [root.foggBin, "status", "--json"]
    if (light) args.push("--light")
    statusProcess.command = args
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

  function openTask(taskId) {
    var id = String(taskId || "").trim().slice(0, 32)
    Quickshell.execDetached(id ? [root.foggBin, "task", "open", id] : [root.foggBin, "task", "open"])
  }

  function cancelAllTasks() {
    runAction(["task", "cancel", "all"])
  }

  // One task as the widget lists it. `known` is what was already held for it:
  // the overlay's list does not say where a task runs, a status poll does.
  function taskEntry(t, known, focusedId) {
    var k = known || {}
    var id = String(t.id).slice(0, 32)
    var state = String(t.state || "running").slice(0, 16)
    var vibe = String(t.vibe || "")
    if (vibe !== "code" && vibe !== "scan" && vibe !== "ask") vibe = ""
    var seat = parseInt(String(t.seat), 10)
    var queued = parseInt(String(t.queued), 10)
    return {
      id: id,
      label: String(t.label || k.label || "Task").slice(0, 80),
      progress: String(t.progress || k.progress || "Working on it…").slice(0, 80),
      elapsed_s: Math.max(0, Number(t.elapsed_s) || 0),
      mode: String(t.mode || k.mode || "background").slice(0, 16),
      backend: String(t.backend || k.backend || "local").slice(0, 16),
      t3_thread_id: String(t.t3_thread_id || k.t3_thread_id || "").slice(0, 96),
      t3_link: String(t.t3_link || k.t3_link || "").slice(0, 240),
      seat: isFinite(seat) ? Math.max(0, Math.min(4, seat)) : 0,
      state: state,
      vibe: state === "waiting_user" ? "ask" : vibe,
      queued: isFinite(queued) ? Math.max(0, Math.min(3, queued)) : 0,
      focused: id === focusedId
    }
  }

  function applyTasks(list, focusedId) {
    var focused = null
    for (var i = 0; i < list.length; i++)
      if (list[i].id === focusedId) focused = list[i]
    if (!focused && list.length > 0) focused = list[list.length - 1]
    root.runningTasks = list
    root.runningTaskCount = list.length
    root.focusedTaskId = focused ? focused.id : ""
    root.activeTaskLabel = focused ? focused.label : ""
    root.activeTaskProgress = focused ? focused.progress : ""
    root.activeTaskElapsedSec = focused ? focused.elapsed_s : 0
  }

  // Bring a running task into focus: onto the orb, and under the next follow-up.
  function focusTask(taskId) {
    var id = String(taskId || "").trim().slice(0, 32)
    if (!id) return
    var list = root.runningTasks || []
    var next = []
    var found = false
    for (var i = 0; i < list.length; i++) {
      if (list[i].id === id) found = true
      next.push(taskEntry(list[i], list[i], id))
    }
    if (found) applyTasks(next, id)
    runAction(["task", "focus", id])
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

  function setBargeInMode(mode) {
    var val = String(mode || "").trim().toLowerCase().slice(0, 8)
    if (val !== "auto" && val !== "on" && val !== "off") return
    root.bargeInMode = val
    if (val === "off") {
      root.bargeInActive = false
      root.bargeInReason = "off"
    } else if (val === "on") {
      root.bargeInActive = true
      root.bargeInReason = "always"
    } else {
      root.bargeInActive = root.bargeInAutoReason !== "no_aec"
      root.bargeInReason = root.bargeInAutoReason
    }
    runAction(["wake", "barge-in", val])
  }

  // One click always changes what happens: active -> off, off -> auto, and an
  // auto that cannot engage (no echo-cancelled mic or headphones) -> always on.
  function toggleBargeIn() {
    setBargeInMode(root.bargeInActive ? "off" : (root.bargeInMode === "off" ? "auto" : "on"))
  }

  function togglePauseOther() {
    var next = !root.pauseOther
    root.pauseOther = next
    runAction(["config", "set", "audio.pause_other", next ? "true" : "false"])
  }

  function setTelemetryChoice(enabled) {
    root.telemetryEnabled = Boolean(enabled)
    root.telemetryPromptNeeded = false
    runAction(["telemetry", enabled ? "on" : "off"])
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

  function setModelFallback(modeOrList) {
    if (Array.isArray(modeOrList)) {
      var clean = []
      for (var i = 0; i < modeOrList.length && clean.length < 12; i++) {
        var pid = String(modeOrList[i] || "").trim().slice(0, 32)
        if (pid && clean.indexOf(pid) === -1) clean.push(pid)
      }
      if (clean.length === 0) {
        root.modelFallbackMode = "off"
        root.modelFallbackOrder = []
        runAction(["model", "fallback", "off"])
        return
      }
      root.modelFallbackMode = "custom"
      root.modelFallbackOrder = clean
      runAction(["model", "fallback"].concat(clean))
      return
    }
    var m = String(modeOrList || "").trim().toLowerCase()
    if (m === "off") {
      root.modelFallbackMode = "off"
      root.modelFallbackOrder = []
      runAction(["model", "fallback", "off"])
    } else {
      root.modelFallbackMode = "auto"
      runAction(["model", "fallback", "auto"])
    }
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

  function setCommandPermissions(ask) {
    var wantAsk = Boolean(ask)
    root.harnessPermissionless = !wantAsk
    root.harnessPermissionMode = wantAsk ? "manual" : "bypassPermissions"
    runAction(["harness", "permissions", wantAsk ? "ask" : "permissionless"])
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

  // One-click plugin update in Omarchy's floating terminal. The command is a fixed
  // literal: nothing from the release feed (version, hook, update_cmd) reaches a shell.
  function runPluginUpdate() {
    Quickshell.execDetached([
      "bash", "-c",
      'if command -v omarchy-launch-floating-terminal-with-presentation >/dev/null 2>&1; then ' +
      '  exec omarchy-launch-floating-terminal-with-presentation "omarchy plugin update easternvikings.fogg"; ' +
      'elif command -v xdg-terminal-exec >/dev/null 2>&1; then ' +
      '  exec xdg-terminal-exec --app-id=org.omarchy.terminal --title="Fogg Update" -e omarchy plugin update easternvikings.fogg; ' +
      'else ' +
      '  exec foot -e omarchy plugin update easternvikings.fogg; ' +
      'fi',
      "fogg-update"
    ])
  }

  // Hide the update card now; `fogg updates dismiss` keeps this version hidden
  // until a newer release with a reason to update arrives.
  function dismissPluginUpdate() {
    if (root.updateLatest !== "") root.updateDismissed = root.updateLatest
    root.updateAvailable = false
    root.updateLatest = ""
    root.updateHook = ""
    root.updateCmd = ""
    runAction(["updates", "dismiss"])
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

  // omarchy-shell is handed a new theme's colours the moment it is applied.
  // The orb reads the theme for itself, so tell it to read again right then.
  Connections {
    target: Commons.Color
    function onBackgroundChanged() { sparkOverlay.reloadOmarchyTheme() }
    function onForegroundChanged() { sparkOverlay.reloadOmarchyTheme() }
    function onAccentChanged() { sparkOverlay.reloadOmarchyTheme() }
    function onUrgentChanged() { sparkOverlay.reloadOmarchyTheme() }
  }

  Overlay.SparkOverlay {
    id: sparkOverlay
    foggBin: root.foggBin
    prepareSocket: true
    reduceMotion: Style.reduceMotion
    onPhaseChanged: {
      if (phase === "done" || phase === "idle" || phase === "error") {
        // Dictation never changes service toggles or chat history; avoid spawning
        // `fogg status --json` / `fogg history --json` on every dictation turn.
        if (sparkOverlay.isDictate && phase !== "error")
          return
        if (phase === "error" || sparkOverlay.lastTurnStateChanged !== false || root.needsFastPoll)
          delayedRefresh.restart()
        if (root.historyLoaded) root.refreshHistory()
      }
    }
    onStatusChanged: delayedRefresh.restart()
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
      if (nextCount === 0)
        root.focusedTaskId = ""
      if (countChanged)
        delayedRefresh.restart()
    }
    // The overlay's own list: every running task with its state, the look of its
    // work and what is queued behind it, and which one is in focus. It arrives
    // the moment anything changes, ahead of the next status poll.
    onTaskListChanged: function(tasks, focusedId) {
      var known = {}
      var had = root.runningTasks || []
      for (var k = 0; k < had.length; k++)
        known[had[k].id] = had[k]
      var raw = Array.isArray(tasks) ? tasks : []
      var next = []
      var unknown = false
      var focused = String(focusedId || "").slice(0, 32)
      for (var i = 0; i < raw.length && next.length < 5; i++) {
        var t = raw[i]
        if (!t || !t.id || t.state === "done" || t.state === "failed") continue
        if (!known[String(t.id).slice(0, 32)]) unknown = true
        next.push(root.taskEntry(t, known[String(t.id).slice(0, 32)], focused))
      }
      root.taskListSeen = true
      root.applyTasks(next, focused)
      // A task not seen before: a status poll says where it runs (T3 thread, link).
      if (unknown)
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
      if (!root.taskListSeen && root.runningTasks && root.runningTasks.length > 0 && progress !== "") {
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
        const parsedBargeMode = String(data.barge_in_mode || "auto").slice(0, 8)
        root.bargeInMode = (parsedBargeMode === "on" || parsedBargeMode === "off") ? parsedBargeMode : "auto"
        root.bargeInActive = Boolean(data.barge_in_active)
        root.bargeInReason = String(data.barge_in_reason || "off").slice(0, 24)
        if (root.bargeInMode === "auto")
          root.bargeInAutoReason = root.bargeInReason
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
        root.telemetryEnabled = Boolean(data.telemetry_enabled)
        root.telemetryPromptNeeded = Boolean(data.telemetry_prompt_needed)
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
        const rawFb = data.model_fallback
        const rawFbReady = Array.isArray(data.model_fallback_ready) ? data.model_fallback_ready : []
        const cleanFb = function(arr) {
          var out = []
          for (var fi = 0; fi < arr.length && out.length < 12; fi++) {
            var s = String(arr[fi] || "").trim().slice(0, 32)
            if (s && s !== root.modelProvider && out.indexOf(s) === -1) out.push(s)
          }
          return out
        }
        if (rawFb === "off") {
          root.modelFallbackMode = "off"
          root.modelFallbackOrder = []
        } else if (Array.isArray(rawFb)) {
          root.modelFallbackMode = "custom"
          root.modelFallbackOrder = cleanFb(rawFb)
        } else if (typeof rawFb === "string" && rawFb !== "" && rawFb !== "auto") {
          root.modelFallbackMode = "custom"
          root.modelFallbackOrder = cleanFb([rawFb])
        } else {
          root.modelFallbackMode = "auto"
          root.modelFallbackOrder = cleanFb(rawFbReady)
        }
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
        var statusFocused = String(data.focused_task_id || "").slice(0, 32)
        if (statusFocused === "") {
          for (var fi = 0; fi < rawTasks.length; fi++)
            if (rawTasks[fi] && rawTasks[fi].id && rawTasks[fi].focused)
              statusFocused = String(rawTasks[fi].id).slice(0, 32)
        }
        const boundedTasks = []
        for (var ti = 0; ti < rawTasks.length && boundedTasks.length < 5; ti++) {
          const t = rawTasks[ti]
          if (!t || !t.id) continue
          boundedTasks.push(root.taskEntry(t, null, statusFocused))
        }
        root.applyTasks(boundedTasks, statusFocused)
        root.harnessPermissionMode = String(data.harness_permission_mode || "manual").slice(0, 24)
        root.harnessPermissionless = Boolean(data.harness_permissionless)
        const parsedUpdateLatest = String(data.update_latest || "").trim().slice(0, 24)
        root.updateAvailable = Boolean(data.update_available) && parsedUpdateLatest !== ""
          && parsedUpdateLatest !== root.updateDismissed
        root.updateLatest = root.updateAvailable ? parsedUpdateLatest : ""
        root.updateHook = root.updateAvailable ? String(data.update_hook || "").trim().slice(0, 180) : ""
        root.updateCmd = root.updateAvailable ? String(data.update_cmd || "").trim().slice(0, 120) : ""
        root.statusLoaded = true
      } catch (e) {
        console.warn("easternvikings.fogg: failed to parse status json:", e)
      }
    }
  }

  Process {
    id: historyProcess
    stdout: StdioCollector {
      id: historyStdout
      waitForEnd: true
    }
    onExited: function(exitCode) {
      if (exitCode !== 0) return
      try {
        const data = JSON.parse(String(historyStdout.text || "").trim() || "{}")
        const raw = Array.isArray(data.turns) ? data.turns : []
        const out = []
        for (var i = Math.max(0, raw.length - 100); i < raw.length; i++) {
          const t = raw[i] || {}
          const parsedModelMs = Number(t.model_ms)
          const parsedSemanticMs = Number(t.semantic_ms)
          const parsedSemanticScore = Number(t.semantic_score)
          const routeVia = String(t.route_via || "").trim().slice(0, 24)
          const aliasName = String(t.alias_name || "").trim().slice(0, 64)
          out.push({
            time: String(t.time || "").slice(0, 19),
            heard: String(t.heard || "").slice(0, 2000),
            reply: String(t.reply || "").slice(0, 4000),
            fast_path: Boolean(t.fast_path || t.fast || routeVia === "fast_path" || routeVia === "semantic" || routeVia === "alias"),
            model_ms: isFinite(parsedModelMs) && parsedModelMs > 0 ? Math.round(parsedModelMs) : 0,
            route_via: routeVia,
            semantic_ms: isFinite(parsedSemanticMs) && parsedSemanticMs >= 0 ? Math.round(parsedSemanticMs) : 0,
            semantic_score: isFinite(parsedSemanticScore) && parsedSemanticScore > 0 ? parsedSemanticScore : 0,
            alias_name: aliasName
          })
        }
        root.historyTurns = out
        root.historyLoaded = true
      } catch (e) {
        console.warn("easternvikings.fogg: failed to parse history json:", e)
      }
    }
  }

  // Voice/CLI entry point: `omarchy-shell easternvikings.fogg openView history`.
  IpcHandler {
    target: "easternvikings.fogg"
    function openView(view: string): string {
      var v = String(view || "").trim().toLowerCase()
      if (v !== "history" && v !== "main") return "unknown view"
      root.requestedView = v
      if (v === "history") root.refreshHistory()
      var ok = root.shell && typeof root.shell.summon === "function"
        ? root.shell.summon("easternvikings.fogg", "") : false
      return ok ? "ok" : "no widget"
    }
  }

  Process {
    id: actionProcess
    onExited: {
      root.busy = false
      root.refreshStatus()
    }
  }

  // Opt-out daily release check (`fogg updates off` disables; zero telemetry, git ls-remote --tags only).
  Process {
    id: updateCheckProcess
    stdout: SplitParser {
      onRead: function(_line) {}
    }
    // A release found just now shows in the bar widget straight away.
    onExited: root.refreshStatus(false)
  }

  function maybeCheckUpdates() {
    if (updateCheckProcess.running || root.foggBin === "") return
    updateCheckProcess.command = [root.foggBin, "updates", "check", "--quiet", "--if-due"]
    updateCheckProcess.running = true
  }

  Timer {
    id: updateStartupTimer
    interval: 20000
    running: true
    onTriggered: root.maybeCheckUpdates()
  }

  Timer {
    id: updateDailyTimer
    interval: 86400000
    repeat: true
    running: true
    onTriggered: root.maybeCheckUpdates()
  }

  // Explicit opt-in telemetry daily rollup flush (never runs when telemetry is off).
  Process {
    id: telemetryFlushProcess
    stdout: SplitParser {
      onRead: function(_line) {}
    }
  }

  function maybeFlushTelemetry() {
    if (!root.telemetryEnabled || telemetryFlushProcess.running || root.foggBin === "") return
    telemetryFlushProcess.command = [root.foggBin, "telemetry", "send", "--if-due", "--quiet"]
    telemetryFlushProcess.running = true
  }

  Timer {
    id: telemetryStartupTimer
    interval: 45000
    running: true
    onTriggered: root.maybeFlushTelemetry()
  }

  Timer {
    id: telemetryFlushTimer
    interval: 21600000
    repeat: true
    running: root.telemetryEnabled
    onTriggered: root.maybeFlushTelemetry()
  }

  readonly property bool needsFastPoll: root.runningTaskCount > 0 || root.voiceInstalling || root.sttInstalling

  Timer {
    id: delayedRefresh
    interval: 450
    onTriggered: root.refreshStatus(false)
  }

  // Active polling runs ONLY while background tasks or voice/STT installs are in progress.
  // When completely idle and the bar popup is closed, updates are event-driven (phase changes,
  // action exits, status_changed signals, popup open) with a 5-minute lightweight safety fallback.
  Timer {
    id: pollTimer
    interval: 2000
    repeat: true
    running: root.needsFastPoll
    onTriggered: root.refreshStatus(true)
  }

  Timer {
    id: idleFallbackTimer
    interval: 300000
    repeat: true
    running: !root.needsFastPoll && root.statusLoaded
    onTriggered: root.refreshStatus(true)
  }

  Component.onCompleted: Qt.callLater(function() { root.refreshStatus(false) })
}
