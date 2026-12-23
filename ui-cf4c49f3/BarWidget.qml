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
  moduleName: "easternvikings.fogg"

  readonly property var foggService: bar && bar.shell ? bar.shell.serviceFor("easternvikings.fogg") : null
  // When loaded from a content-hashed ui-<hash>/ bundle dir, resolve plugin assets from parent root.
  readonly property string pluginAssetPrefix: /\/ui-[0-9a-f]{6,}\/?$/.test(String(Qt.resolvedUrl(".") || "")) ? "../" : ""
  readonly property string phase: foggService ? foggService.phase : "idle"
  readonly property string overlayMode: foggService && foggService.mode ? String(foggService.mode) : "fogg"
  readonly property bool isDictate: foggService ? Boolean(foggService.isDictate) : false
  readonly property bool isLatched: foggService ? Boolean(foggService.latched) : false
  readonly property bool isPolishing: foggService ? Boolean(foggService.polishing) : false
  readonly property string overlayCaption: foggService && foggService.caption ? String(foggService.caption) : ""
  readonly property string overlayKind: foggService && foggService.kind ? String(foggService.kind) : ""
  readonly property int thinkingElapsedSec: foggService ? Number(foggService.thinkingElapsedSec) || 0 : 0
  readonly property bool isActivePhase: phase === "listening" || phase === "thinking" || phase === "speaking"
  readonly property bool isDictatingActive: isDictate && (phase === "listening" || phase === "thinking")
  readonly property bool isAgentActive: isActivePhase && !isDictate
  readonly property bool isListening: phase === "listening"
  readonly property bool isWorking: (phase === "thinking" && !isPolishing) || runningTaskCount > 0
  readonly property bool isError: phase === "error"
  readonly property bool wakeActive: foggService ? foggService.wakeActive : false
  readonly property string wakeWord: foggService && foggService.wakeWord ? foggService.wakeWord : "Fogg"
  readonly property bool voiceEnabled: foggService ? foggService.voiceEnabled : true
  readonly property bool voiceActive: foggService ? foggService.voiceActive : false
  readonly property bool voiceInstalling: foggService ? foggService.voiceInstalling : false
  readonly property int voiceInstallPercent: foggService ? Number(foggService.voiceInstallPercent) || 0 : 0
  readonly property string voiceInstallLabel: foggService && foggService.voiceInstallLabel ? String(foggService.voiceInstallLabel) : ""
  readonly property string voiceInstallDetail: foggService && foggService.voiceInstallDetail ? String(foggService.voiceInstallDetail) : ""
  readonly property real voiceSpeed: foggService ? foggService.voiceSpeed : 1.1
  readonly property real voiceVolume: foggService ? foggService.voiceVolume : 1.0
  readonly property bool subtitlesEnabled: foggService ? foggService.subtitlesEnabled : true
  readonly property bool subtitlesActive: foggService ? foggService.subtitlesActive : false
  readonly property bool talkbackEnabled: foggService ? foggService.talkbackEnabled : false
  readonly property int talkbackWindowSec: foggService ? Number(foggService.talkbackWindowSec) || 6 : 6
  readonly property string bargeInMode: foggService && foggService.bargeInMode ? String(foggService.bargeInMode) : "auto"
  readonly property bool bargeInActive: foggService ? Boolean(foggService.bargeInActive) : false
  readonly property string bargeInReason: foggService && foggService.bargeInReason ? String(foggService.bargeInReason) : ""
  readonly property bool sttReady: foggService ? foggService.sttReady : true
  readonly property bool sttInstalling: foggService ? foggService.sttInstalling : false
  readonly property int sttInstallPercent: foggService ? Number(foggService.sttInstallPercent) || 0 : 0
  readonly property string sttInstallLabel: foggService && foggService.sttInstallLabel ? String(foggService.sttInstallLabel) : ""
  readonly property string sttInstallDetail: foggService && foggService.sttInstallDetail ? String(foggService.sttInstallDetail) : ""
  readonly property bool setupNeeded: foggService ? foggService.setupNeeded : false
  readonly property var setupMissing: foggService && foggService.setupMissing ? foggService.setupMissing : []
  readonly property bool telemetryPromptNeeded: foggService ? Boolean(foggService.telemetryPromptNeeded) : false
  readonly property bool telemetryCardVisible: telemetryPromptNeeded && !setupNeeded
  readonly property bool pauseOther: foggService ? foggService.pauseOther : true
  readonly property bool overlayLive: foggService ? foggService.overlayLive : true
  readonly property bool hasLastReply: foggService ? foggService.hasLastReply : false
  readonly property string lastReply: foggService ? foggService.lastReply : ""
  readonly property var historyTurns: foggService && foggService.historyTurns ? foggService.historyTurns : []
  readonly property bool historyLoaded: foggService ? Boolean(foggService.historyLoaded) : false
  readonly property var recentReplies: {
    var list = foggService && foggService.recentReplies ? foggService.recentReplies : []
    if (list.length > 0) return list
    return hasLastReply && lastReply !== "" ? [lastReply] : []
  }
  readonly property string modelLabel: foggService ? foggService.modelLabel : ""
  readonly property string modelProvider: foggService && foggService.modelProvider ? foggService.modelProvider : "claude"
  readonly property string modelId: foggService && foggService.modelId ? foggService.modelId : ""
  readonly property string modelFallbackMode: foggService && foggService.modelFallbackMode ? foggService.modelFallbackMode : "auto"
  readonly property var modelFallbackOrder: foggService && foggService.modelFallbackOrder ? foggService.modelFallbackOrder : []
  readonly property var providers: foggService && foggService.providers ? foggService.providers : []
  readonly property string bugId: {
    if (foggService && foggService.bugId) return foggService.bugId
    if (foggService && foggService.openBugId) return foggService.openBugId
    return ""
  }
  readonly property var activationKeys: foggService && foggService.activationKeys ? foggService.activationKeys : []
  readonly property string activationKey: foggService && foggService.activationKey
    ? foggService.activationKey
    : (activationKeys.length > 0 ? String(activationKeys[0]) : "")
  readonly property var dictationKeys: foggService && foggService.dictationKeys ? foggService.dictationKeys : []
  readonly property string dictationKey: foggService && foggService.dictationKey
    ? foggService.dictationKey
    : (dictationKeys.length > 0 ? String(dictationKeys[0]) : "")
  readonly property bool dictationEnabled: foggService ? foggService.dictationEnabled !== false : true
  readonly property string dictationOutput: foggService && foggService.dictationOutput ? String(foggService.dictationOutput) : "type"
  readonly property string activePress: foggService ? foggService.activePress : "deactivate"
  readonly property string doubleTapAction: foggService ? foggService.doubleTapAction : "mute_voice"
  readonly property int tapMs: foggService ? foggService.tapMs : 250
  readonly property int doubleMs: foggService ? foggService.doubleMs : 400
  readonly property var runningTasks: foggService && foggService.runningTasks ? foggService.runningTasks : []
  readonly property int runningTaskCount: foggService ? foggService.runningTaskCount : 0
  // The task the orb is on, and that the next spoken follow-up goes to.
  readonly property string focusedTaskId: foggService && foggService.focusedTaskId ? String(foggService.focusedTaskId) : ""
  readonly property string activeTaskLabel: foggService && foggService.activeTaskLabel ? String(foggService.activeTaskLabel) : ""
  readonly property string activeTaskProgress: foggService && foggService.activeTaskProgress ? String(foggService.activeTaskProgress) : ""
  readonly property int activeTaskElapsedSec: foggService ? Number(foggService.activeTaskElapsedSec) || 0 : 0
  readonly property bool harnessPermissionless: foggService ? Boolean(foggService.harnessPermissionless) : false
  // A newer release with a reason to update (never a quiet or dismissed one).
  readonly property bool updateAvailable: foggService ? Boolean(foggService.updateAvailable) : false
  readonly property string updateLatest: foggService && foggService.updateLatest ? String(foggService.updateLatest) : ""
  readonly property string updateHook: foggService && foggService.updateHook ? String(foggService.updateHook) : ""
  readonly property string updateCmd: foggService && foggService.updateCmd ? String(foggService.updateCmd) : ""
  // Setup comes first: the update card waits until Fogg works.
  readonly property bool updateCardVisible: updateAvailable && updateLatest !== "" && !setupNeeded
  // The bar dot yields to anything live on the icon: a turn, an error, running tasks.
  readonly property bool updateDotVisible: updateCardVisible && !isActivePhase && !isError && runningTaskCount === 0
  // Only a marketplace install updates in one click; a repo install is told what to run.
  readonly property bool updateOneClick: updateCmd === "omarchy plugin update easternvikings.fogg"

  readonly property var speedPresets: [0.75, 1.0, 1.1, 1.25, 1.5, 2.0]
  readonly property var commandPermissionOptions: [
    { id: "ask", label: "Ask" },
    { id: "permissionless", label: "Auto-run" }
  ]
  readonly property var activePressOptions: [
    { id: "deactivate", label: "Deactivate Fogg", detail: "" },
    { id: "interrupt", label: "Interrupt & listen", detail: "" }
  ]
  readonly property var doubleTapOptions: [
    { id: "mute_voice", label: "Mute / unmute voice", detail: "" },
    { id: "command", label: "Custom command", detail: "" },
    { id: "off", label: "Disabled", detail: "" }
  ]

  // Panel open/close lifecycle matching Omarchy's native Panel contract so
  // Bar.findPanelWidget, Bar.switchPanelFrom, and KeyboardPanel morphing work
  // seamlessly alongside Bluetooth, Network, Audio, Agents, and Weather.
  property bool opened: false
  property bool popoutSwitchClosing: false

  // Inline sub-view navigation ("main" | "model" | "keys").
  property string viewMode: "main"
  property string browsedProviderId: ""

  // Single cursor model shared across keyboard navigation and mouse hover.
  property bool cursorActive: false
  property int keyRow: 0
  property int keyCol: 0

  // Transient inline copy confirmation for recent reply rows.
  property int copiedReplyIndex: -1
  // Transient copy confirmation for chat history turns.
  property int copiedHistoryIndex: -1

  readonly property color baseForeground: root.bar ? root.bar.barForeground : Commons.Color.foreground
  readonly property color popupForeground: root.bar ? root.bar.foreground : Commons.Color.foreground
  readonly property color dimForeground: Qt.rgba(popupForeground.r, popupForeground.g, popupForeground.b, 0.65)
  readonly property color urgentColor: root.bar ? root.bar.urgent : Commons.Color.urgent
  // Loud colour for states the user must not miss. Themes with a quiet urgent
  // colour fall back to the foreground so the state still stands out.
  readonly property color alertColor: contrast(urgentColor, Commons.Color.background) >= 3 ? urgentColor : popupForeground
  readonly property string widgetFontFamily: root.bar && root.bar.fontFamily ? root.bar.fontFamily : Style.font.family

  readonly property string iconFile: "fogg-symbolic.svg"

  readonly property color iconColor: {
    if (isError) return urgentColor
    if (isActivePhase || runningTaskCount > 0) return Commons.Color.accent
    return baseForeground
  }

  readonly property color stateAccent: {
    if (isError) return urgentColor
    if (isActivePhase || runningTaskCount > 0 || wakeActive) return Commons.Color.accent
    return popupForeground
  }

  readonly property string liveWorkStep: {
    if (phase === "thinking" && overlayKind === "command" && overlayCaption !== "")
      return overlayCaption.replace(/^Running:\s*/, "").replace(/\s*\(\d+s\)$/, "")
    if (activeTaskProgress !== "")
      return activeTaskProgress.replace(/^Running:\s*/, "").replace(/\s*\(\d+s\)$/, "")
    return ""
  }

  readonly property string statusText: {
    if (isDictate && phase === "listening") return isLatched ? "Dictating · hands-free" : "Dictating"
    if (isPolishing || (isDictate && phase === "thinking")) return "Finalizing…"
    if (phase === "listening") return "Listening"
    if (phase === "thinking") {
      if (liveWorkStep !== "") return liveWorkStep.length > 44 ? liveWorkStep.slice(0, 43) + "…" : liveWorkStep
      return "Thinking…"
    }
    if (phase === "speaking") return "Speaking"
    if (phase === "error") return "Error"
    if (runningTaskCount > 0) {
      if (liveWorkStep !== "") return liveWorkStep.length > 44 ? liveWorkStep.slice(0, 43) + "…" : liveWorkStep
      return runningTaskCount === 1 ? "1 task" : (runningTaskCount + " tasks")
    }
    if (setupNeeded) return "Setup needed"
    if (sttInstalling) return sttInstallPercent > 0 ? ("STT · " + sttInstallPercent + "%") : "Preparing STT…"
    if (voiceInstalling) return voiceInstallPercent > 0 ? ("Voice · " + voiceInstallPercent + "%") : "Voice…"
    if (!voiceEnabled) return "Muted"
    return wakeActive ? "Hands-free" : "Ready"
  }

  readonly property string tooltipText: {
    var tip = "Fogg · " + statusText
    var el = phase === "thinking" ? thinkingElapsedSec : activeTaskElapsedSec
    if (((phase === "thinking" && !isDictate) || runningTaskCount > 0) && el > 0)
      tip += " (" + el + "s)"
    else if (!isDictatingActive && modelLabel !== "")
      tip += " (" + modelLabel + ")"
    if (runningTaskCount > 0 && activeTaskLabel !== "")
      tip += "\n" + activeTaskLabel
    if (updateDotVisible) {
      tip += " · Update v" + updateLatest
      if (updateHook !== "")
        tip += "\n" + (updateHook.length > 96 ? updateHook.slice(0, 95).trim() + "…" : updateHook)
    }
    return tip
  }

  readonly property var browsedProvider: {
    var list = providers || []
    var target = browsedProviderId !== "" ? browsedProviderId : modelProvider
    for (var i = 0; i < list.length; i++) {
      if (list[i].id === target) return list[i]
    }
    return list.length > 0 ? list[0] : null
  }

  readonly property var browsedPresets: browsedProvider && browsedProvider.presets ? browsedProvider.presets : []

  // Dictate and Agent are twin modes: every summary names both, Dictate first.
  readonly property string shortcutsSummaryLabel: {
    var dict = dictationKeys && dictationKeys.length > 0 ? String(dictationKeys[0]) : "Not bound"
    var agent = activationKeys && activationKeys.length > 0 ? String(activationKeys[0]) : "Not bound"
    return "Dictate " + dict + " · Agent " + agent
  }

  readonly property string activationTooltipText: {
    var dictStr = dictationKeys && dictationKeys.length > 0 ? dictationKeys.join(" / ") : "not bound"
    var agentStr = activationKeys && activationKeys.length > 0 ? activationKeys.join(" / ") : "not bound"
    var apStr = activePress === "interrupt" ? "Interrupt & listen" : "Deactivate Fogg"
    var dtStr = doubleTapAction === "mute_voice"
      ? "Mute / unmute voice"
      : (doubleTapAction === "command" ? "Custom command" : "Disabled")
    return "Dictate: " + dictStr + " · Agent: " + agentStr + " · Active press: " + apStr + " · Double-tap: " + dtStr + " · Click to configure (K)"
  }

  // Voice barge-in tile: one short line for mode + why it is (not) live.
  readonly property string bargeInSubtitle: {
    if (bargeInMode === "off") return "Off"
    if (bargeInMode === "on") return "Always on"
    if (bargeInReason === "aec" || bargeInReason === "aec_headphones") return "Auto · AEC"
    if (bargeInReason === "headphones") return "Auto · Headphones"
    if (bargeInReason === "no_aec") return "Auto · No AEC"
    return "Auto"
  }

  readonly property string bargeInTooltipText: {
    if (bargeInMode === "off")
      return "Let your voice interrupt Fogg while it speaks · Click for Auto (I)"
    if (bargeInMode === "on")
      return "Your voice always interrupts Fogg while it speaks · Click to turn off (I)"
    if (bargeInActive)
      return "Your voice interrupts Fogg while it speaks · Click to turn off (I)"
    return "Auto is waiting for headphones or an echo-cancelled mic · Click for Always on (I)"
  }

  function alpha(c, a) {
    return Qt.rgba(c.r, c.g, c.b, a)
  }

  function contrast(a, b) {
    function lum(c) { return 0.2126 * Math.pow(c.r, 2.2) + 0.7152 * Math.pow(c.g, 2.2) + 0.0722 * Math.pow(c.b, 2.2) }
    var la = lum(a), lb = lum(b)
    return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
  }

  // Text colour that stays readable on a solid fill in any theme.
  function inkOn(fill) {
    return contrast(fill, root.popupForeground) >= contrast(fill, Commons.Color.background)
      ? root.popupForeground
      : Commons.Color.background
  }

  function formatSpeed(val) {
    var n = Number(val)
    if (!isFinite(n)) return "1.1×"
    var s = String(Math.round(n * 100) / 100)
    return s + "×"
  }

  function formatLatencyMs(ms) {
    var n = Math.round(Number(ms))
    if (!isFinite(n) || n <= 0) return ""
    if (n < 1000) return n + "ms"
    if (n < 9950) return (n / 1000).toFixed(1) + "s"
    return Math.round(n / 1000) + "s"
  }

  function speedMatches(preset) {
    return Math.abs(root.voiceSpeed - preset) < 0.04
  }

  function runFallback(args) {
    Quickshell.execDetached(["fogg"].concat(args))
  }

  function enterMainView() {
    viewMode = "main"
    cursorActive = false
    keyRow = 0
    keyCol = 0
  }

  function enterModelView() {
    browsedProviderId = modelProvider || "claude"
    viewMode = "model"
    cursorActive = false
    keyRow = 0
    keyCol = 0
    if (foggService) foggService.refreshStatus()
  }

  function enterKeysView() {
    viewMode = "keys"
    cursorActive = false
    keyRow = 0
    keyCol = 0
    if (foggService) foggService.refreshStatus()
  }

  function enterHistoryView() {
    viewMode = "history"
    cursorActive = false
    keyRow = 0
    keyCol = 0
    if (foggService) foggService.refreshHistory()
    Qt.callLater(function() { historyList.positionViewAtEnd() })
  }

  function open() {
    var requested = foggService && typeof foggService.takeRequestedView === "function"
      ? foggService.takeRequestedView() : ""
    viewMode = "main"
    browsedProviderId = modelProvider || "claude"
    opened = true
    cursorActive = false
    keyRow = 0
    keyCol = 0
    if (foggService) foggService.refreshStatus()
    if (requested === "history") enterHistoryView()
  }

  function close() {
    opened = false
    cursorActive = false
    viewMode = "main"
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

  function triggerDictate() {
    root.close()
    if (root.foggService) root.foggService.toggleDictate()
    else root.runFallback(["dictate", "toggle"])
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

  function triggerToggleTalkback() {
    if (root.foggService) root.foggService.toggleTalkback()
    else root.runFallback(["talkback", root.talkbackEnabled ? "off" : "on"])
  }

  // Mirrors Service.toggleBargeIn: active -> off, off -> auto, idle auto -> always on.
  function triggerToggleBargeIn() {
    if (root.foggService) root.foggService.toggleBargeIn()
    else root.runFallback(["wake", "barge-in", root.bargeInActive ? "off" : (root.bargeInMode === "off" ? "auto" : "on")])
  }

  function triggerSetTalkbackWindow(seconds) {
    var secs = Math.max(1, Math.min(60, Math.round(Number(seconds))))
    if (!isFinite(secs)) return
    if (root.foggService) root.foggService.setTalkbackWindow(secs)
    else root.runFallback(["config", "set", "speech.reply_window_s", String(secs)])
  }

  function stepTalkbackWindow(delta) {
    var cur = Math.max(1, Math.min(60, Math.round(Number(root.talkbackWindowSec) || 6)))
    var next = cur
    if (delta > 0) {
      next = cur < 10 ? cur + 1 : Math.min(60, Math.floor(cur / 5) * 5 + 5)
    } else if (delta < 0) {
      next = cur <= 10 ? Math.max(1, cur - 1) : Math.max(10, Math.ceil(cur / 5) * 5 - 5)
    }
    if (next !== cur) root.triggerSetTalkbackWindow(next)
  }

  function triggerSetVolume(volume) {
    var next = Math.max(0, Math.min(1, Math.round(Number(volume) * 20) / 20))
    if (root.foggService) root.foggService.setVoiceVolume(next)
    else root.runFallback(["config", "set", "voice.volume", String(next)])
  }

  function triggerSetSpeed(preset) {
    if (root.foggService) root.foggService.setVoiceSpeed(preset)
    else root.runFallback(["config", "set", "voice.speed", String(preset)])
  }

  function triggerSelectProvider(provId) {
    browsedProviderId = String(provId || "")
  }

  function triggerUseModel(provId, modId) {
    if (root.foggService) root.foggService.setModel(provId, modId)
    else root.runFallback(modId ? ["model", "use", provId, modId] : ["model", "use", provId])
  }

  function providerMeta(provId) {
    var list = root.providers || []
    for (var i = 0; i < list.length; i++) {
      if (list[i].id === provId) return list[i]
    }
    return null
  }

  function providerShortLabel(provId) {
    var meta = root.providerMeta(provId)
    return meta ? String(meta.short_label || meta.label || provId) : String(provId || "")
  }

  function providerModelName(provId) {
    var meta = root.providerMeta(provId)
    return meta && meta.model ? String(meta.model) : ""
  }

  readonly property bool canAddBrowsedToFallback: {
    if (!browsedProvider || !browsedProvider.id) return false
    var pid = String(browsedProvider.id)
    if (pid === modelProvider) return false
    var list = modelFallbackOrder || []
    return list.indexOf(pid) === -1
  }

  function triggerSetFallback(modeOrList) {
    if (root.foggService) {
      root.foggService.setModelFallback(modeOrList)
    } else if (Array.isArray(modeOrList)) {
      root.runFallback(modeOrList.length > 0 ? ["model", "fallback"].concat(modeOrList) : ["model", "fallback", "off"])
    } else {
      root.runFallback(["model", "fallback", String(modeOrList || "auto")])
    }
  }

  function triggerMoveFallback(index, delta) {
    var list = (root.modelFallbackOrder || []).slice()
    var target = index + delta
    if (index < 0 || index >= list.length || target < 0 || target >= list.length) return
    var tmp = list[index]
    list[index] = list[target]
    list[target] = tmp
    root.triggerSetFallback(list)
  }

  function triggerRemoveFallback(provId) {
    var list = (root.modelFallbackOrder || []).filter(function(p) { return p !== provId })
    root.triggerSetFallback(list)
  }

  function triggerAddFallback(provId) {
    var pid = String(provId || "").trim()
    if (!pid || pid === root.modelProvider) return
    var list = (root.modelFallbackOrder || []).slice()
    if (list.indexOf(pid) === -1) list.push(pid)
    root.triggerSetFallback(list)
  }

  function triggerSetCommandPermissions(mode) {
    var ask = String(mode || "ask") !== "permissionless"
    if (!root.foggService) root.runFallback(["harness", "permissions", ask ? "ask" : "permissionless"])
    else if (ask === root.harnessPermissionless) root.foggService.setCommandPermissions(ask)
  }

  function triggerToggleCommandPermissions() {
    root.triggerSetCommandPermissions(root.harnessPermissionless ? "ask" : "permissionless")
  }

  function triggerSetTelemetryChoice(enabled) {
    if (root.foggService) root.foggService.setTelemetryChoice(Boolean(enabled))
    else root.runFallback(["telemetry", enabled ? "on" : "off"])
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

  function triggerCopyHistory(index) {
    var t = historyTurns[index]
    if (!t || !t.reply) return
    copiedHistoryIndex = index
    copiedResetTimer.restart()
    Quickshell.execDetached(["wl-copy", "--", String(t.reply)])
  }

  function triggerSetActivePress(mode) {
    if (root.foggService) root.foggService.setActivePress(mode)
    else root.runFallback(["keys", "active-press", String(mode)])
  }

  function triggerSetDoubleTapAction(action) {
    if (root.foggService) root.foggService.setDoubleTapAction(action)
    else root.runFallback(["keys", "double-tap", String(action)])
  }

  function triggerOpenSettings(page) {
    root.close()
    if (root.foggService) root.foggService.openSettings(page || "")
    else if (page) root.runFallback(["settings", "--page", page])
    else root.runFallback(["settings"])
  }

  function triggerOpenTutorial() {
    root.close()
    if (root.foggService) root.foggService.openTutorial()
    else root.runFallback(["tutorial"])
  }

  function triggerRunInit() {
    root.close()
    if (root.foggService) root.foggService.runInit()
    else Quickshell.execDetached([
      "bash", "-c",
      'if command -v omarchy-launch-floating-terminal-with-presentation >/dev/null 2>&1; then exec omarchy-launch-floating-terminal-with-presentation "fogg init"; else exec xdg-terminal-exec -e fogg init; fi'
    ])
  }

  function triggerPluginUpdate() {
    if (!root.updateOneClick || !root.foggService) return
    root.close()
    root.foggService.runPluginUpdate()
  }

  function triggerDismissUpdate() {
    if (root.foggService) root.foggService.dismissPluginUpdate()
    else root.runFallback(["updates", "dismiss"])
  }

  function triggerOpenBugReport() {
    root.close()
    if (root.foggService) root.foggService.openBugReport()
    else root.runFallback(["bug", "open"])
  }

  function triggerFocusTask(taskId) {
    var id = String(taskId || "")
    if (id === "") return
    if (root.foggService) root.foggService.focusTask(id)
    else root.runFallback(["task", "focus", id])
  }

  // Ordered interactive rows for unified keyboard + hover navigation in every view.
  readonly property var keyRows: {
    var rows = []
    if (viewMode === "model") {
      rows.push([{ kind: "sub", id: "back" }, { kind: "sub", id: "modelSettings" }])
      var plist = providers || []
      for (var p = 0; p < plist.length; p += 2) {
        var prow = [{ kind: "provider", id: plist[p].id }]
        if (p + 1 < plist.length) prow.push({ kind: "provider", id: plist[p + 1].id })
        rows.push(prow)
      }
      var mlist = browsedPresets || []
      for (var m = 0; m < mlist.length; m++) {
        rows.push([{ kind: "modelPreset", id: mlist[m].id, providerId: browsedProvider ? browsedProvider.id : modelProvider }])
      }
      if (browsedProvider && !browsedProvider.ready) {
        rows.push([{ kind: "sub", id: "apiKey" }])
      }
      return rows
    }

    if (viewMode === "history") {
      rows.push([{ kind: "sub", id: "back" }, { kind: "sub", id: "historyRefresh" }])
      return rows
    }

    if (viewMode === "keys") {
      rows.push([{ kind: "sub", id: "back" }, { kind: "sub", id: "keysSettings" }])
      for (var ap = 0; ap < activePressOptions.length; ap++)
        rows.push([{ kind: "activePress", id: activePressOptions[ap].id }])
      for (var dt = 0; dt < doubleTapOptions.length; dt++)
        rows.push([{ kind: "doubleTap", id: doubleTapOptions[dt].id }])
      return rows
    }

    // Main view
    rows.push([{ kind: "hero", id: "dictate" }, { kind: "hero", id: "speak" }, { kind: "hero", id: "mute" }])
    if (setupNeeded) rows.push([{ kind: "setup", id: "init" }])
    if (updateCardVisible) {
      rows.push(updateOneClick
        ? [{ kind: "update", id: "install" }, { kind: "update", id: "dismiss" }]
        : [{ kind: "update", id: "dismiss" }])
    }
    if (modelLabel !== "") rows.push([{ kind: "model", id: "model" }])
    rows.push([{ kind: "keys", id: "keys" }])
    rows.push([{ kind: "tile", id: "wake" }, { kind: "tile", id: "voice" }])
    rows.push([{ kind: "tile", id: "subtitles" }, { kind: "tile", id: "pauseMedia" }])
    rows.push([{ kind: "tile", id: "bargeIn" }, { kind: "tile", id: "talkback" }])
    rows.push([{ kind: "tile", id: "permissions" }])
    var speedRow = []
    for (var sp = 0; sp < speedPresets.length; sp++)
      speedRow.push({ kind: "speed", id: String(sp), preset: speedPresets[sp] })
    speedRow.push({ kind: "testVoice", id: "test" })
    rows.push(speedRow)
    rows.push([{ kind: "volume", id: "voice" }])
    if (bugId !== "") rows.push([{ kind: "bug", id: "bug" }])
    for (var tk = 0; tk < runningTasks.length; tk++)
      rows.push([{ kind: "task", id: String(runningTasks[tk].id || "") }])
    for (var r = 0; r < recentReplies.length; r++)
      rows.push([{ kind: "reply", id: String(r), index: r }])
    if (telemetryCardVisible)
      rows.push([{ kind: "telemetry", id: "allow" }, { kind: "telemetry", id: "decline" }])
    rows.push([{ kind: "footer", id: "tutorial" }, { kind: "footer", id: "history" }, { kind: "footer", id: "settings" }])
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
    if (dy !== 0 && viewMode === "history") {
      historyList.contentY = Math.max(historyList.originY,
        Math.min(historyList.originY + historyList.contentHeight - historyList.height,
          historyList.contentY + dy * Style.space(60)))
    } else if (dy !== 0) {
      keyRow = Math.max(0, Math.min(keyRows.length - 1, keyRow + dy))
      keyCol = Math.min(keyCol, keyRows[keyRow].length - 1)
    } else if (dx !== 0 && keyTarget && keyTarget.kind === "volume") {
      triggerSetVolume(voiceVolume + dx * 0.05)
    } else if (dx !== 0 && keyTarget && keyTarget.kind === "tile" && keyTarget.id === "permissions") {
      triggerSetCommandPermissions(dx > 0 ? "permissionless" : "ask")
    } else if (dx !== 0) {
      var row = keyRows[keyRow]
      keyCol = Math.max(0, Math.min(row.length - 1, Math.min(keyCol, row.length - 1) + dx))
    }
  }

  function activateKey() {
    var t = keyTarget
    if (!t) return
    if (t.kind === "sub") {
      if (t.id === "back") enterMainView()
      else if (t.id === "modelSettings" || t.id === "apiKey") triggerOpenSettings("model")
      else if (t.id === "keysSettings") triggerOpenSettings("activation")
      else if (t.id === "historyRefresh") { if (foggService) foggService.refreshHistory() }
    } else if (t.kind === "provider") {
      triggerSelectProvider(t.id)
    } else if (t.kind === "modelPreset") {
      triggerUseModel(t.providerId, t.id)
    } else if (t.kind === "activePress") {
      triggerSetActivePress(t.id)
    } else if (t.kind === "doubleTap") {
      triggerSetDoubleTapAction(t.id)
    } else if (t.kind === "hero") {
      if (t.id === "dictate") triggerDictate()
      else if (t.id === "speak") triggerSpeak()
      else if (t.id === "mute") triggerToggleVoice()
    } else if (t.kind === "setup") {
      triggerRunInit()
    } else if (t.kind === "update") {
      if (t.id === "dismiss") triggerDismissUpdate()
      else triggerPluginUpdate()
    } else if (t.kind === "model") {
      enterModelView()
    } else if (t.kind === "keys") {
      enterKeysView()
    } else if (t.kind === "tile") {
      if (t.id === "wake") triggerToggleWake()
      else if (t.id === "voice") triggerToggleVoice()
      else if (t.id === "subtitles") triggerToggleSubtitles()
      else if (t.id === "pauseMedia") triggerTogglePauseOther()
      else if (t.id === "bargeIn") triggerToggleBargeIn()
      else if (t.id === "talkback") triggerToggleTalkback()
      else if (t.id === "permissions") triggerToggleCommandPermissions()
    } else if (t.kind === "speed") {
      triggerSetSpeed(t.preset)
    } else if (t.kind === "testVoice") {
      triggerTestVoice()
    } else if (t.kind === "bug") {
      triggerOpenBugReport()
    } else if (t.kind === "task") {
      triggerFocusTask(t.id)
    } else if (t.kind === "reply") {
      triggerCopyReply(t.index)
    } else if (t.kind === "telemetry") {
      triggerSetTelemetryChoice(t.id === "allow")
    } else if (t.kind === "footer") {
      if (t.id === "tutorial") triggerOpenTutorial()
      else if (t.id === "history") enterHistoryView()
      else if (t.id === "settings") triggerOpenSettings("")
    }
  }

  Timer {
    id: copiedResetTimer
    interval: 1500
    onTriggered: { root.copiedReplyIndex = -1; root.copiedHistoryIndex = -1 }
  }

  Timer {
    id: openRefreshPoll
    interval: 4000
    repeat: true
    running: root.opened
    onTriggered: if (root.foggService) root.foggService.refreshStatus(true)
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
          source: Qt.resolvedUrl(root.pluginAssetPrefix + "assets/icons/" + root.iconFile)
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
            running: (root.isListening || root.isWorking || root.isPolishing) && !Style.reduceMotion
            loops: Animation.Infinite
            onRunningChanged: if (!running) logoTint.opacity = 1.0
            NumberAnimation { from: 1.0; to: 0.45; duration: Style.duration(root.isListening ? 550 : 900); easing.type: Easing.InOutQuad }
            NumberAnimation { from: 0.45; to: 1.0; duration: Style.duration(root.isListening ? 550 : 900); easing.type: Easing.InOutQuad }
          }
        }

        Rectangle {
          visible: root.runningTaskCount > 0
          anchors.right: parent.right
          anchors.bottom: parent.bottom
          anchors.rightMargin: -Style.space(3)
          anchors.bottomMargin: -Style.space(2)
          width: Math.max(Style.space(12), taskBadgeText.implicitWidth + Style.space(5))
          height: Style.space(12)
          radius: height / 2
          color: Commons.Color.accent

          Text {
            id: taskBadgeText
            anchors.centerIn: parent
            textFormat: Text.PlainText
            text: String(root.runningTaskCount)
            color: Commons.Color.background
            font.family: root.widgetFontFamily
            font.pixelSize: Math.max(8, Style.font.caption - 2)
            font.bold: true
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

  // Quiet "update available" dot at the icon's top-right corner. It lives outside
  // the icon component, so the bar's ink-bounds centering of the logo never shifts.
  Rectangle {
    id: updateDot
    readonly property real iconExtent: button.visualIconSize
    width: Math.max(4, Math.round(iconExtent / 3))
    height: width
    radius: width / 2
    x: Math.round(button.x + (button.width + iconExtent) / 2 - width / 2)
    y: Math.round(button.y + (button.height - iconExtent) / 2 - height / 2)
    color: root.contrast(Commons.Color.accent, Commons.Color.background) >= 3 ? Commons.Color.accent : root.baseForeground
    visible: opacity > 0
    opacity: root.updateDotVisible ? 1 : 0

    Behavior on opacity {
      enabled: !Style.reduceMotion
      NumberAnimation { duration: Style.duration(220); easing.type: Easing.OutCubic }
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
      implicitHeight: root.viewMode === "model"
        ? modelView.implicitHeight
        : (root.viewMode === "keys" ? keysView.implicitHeight
          : (root.viewMode === "history" ? historyView.implicitHeight : mainView.implicitHeight))

      onMoveRequested: function(dx, dy) { root.moveKey(dx, dy) }
      onActivateRequested: if (root.cursorActive) root.activateKey()
      onCloseRequested: {
        if (root.viewMode !== "main") root.enterMainView()
        else root.close()
      }
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onDeleteRequested: if (root.keyTarget && root.keyTarget.kind === "update") root.triggerDismissUpdate()
      onTextKey: function(t) {
        if (root.viewMode !== "main") {
          if (t === "r" || t === "R") {
            if (root.foggService) root.foggService.refreshStatus()
            if (root.viewMode === "history" && root.foggService) root.foggService.refreshHistory()
          } else if (root.viewMode === "history" && (t === "c" || t === "C")) {
            if (root.historyTurns.length > 0) root.triggerCopyHistory(root.historyTurns.length - 1)
          }
          return
        }
        if (t === "s" || t === "S") root.triggerSpeak()
        else if (t === "d" || t === "D") root.triggerDictate()
        else if (t === "m" || t === "M") root.triggerToggleVoice()
        else if (t === "w" || t === "W") root.triggerToggleWake()
        else if (t === "t" || t === "T") root.triggerToggleTalkback()
        else if (t === "i" || t === "I") root.triggerToggleBargeIn()
        else if (t === "p" || t === "P") root.triggerToggleCommandPermissions()
        else if (t === "-" || t === "_") root.stepTalkbackWindow(-1)
        else if (t === "+" || t === "=") root.stepTalkbackWindow(1)
        else if (t === "k" || t === "K") root.enterKeysView()
        else if (t === "h" || t === "H") root.enterHistoryView()
        else if (t === "c" || t === "C") {
          if (root.recentReplies.length > 0) root.triggerCopyReply(0)
        } else if (t === "r" || t === "R") {
          if (root.foggService) root.foggService.refreshStatus()
        }
      }

      // ================================================================
      // MAIN VIEW
      // ================================================================
      Column {
        id: mainView
        visible: root.viewMode === "main"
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
                source: Qt.resolvedUrl(root.pluginAssetPrefix + "assets/icons/" + root.iconFile)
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
              glyph: root.isDictatingActive ? "󰓛" : "󰌌"
              tooltip: {
                var dictSuffix = root.dictationKey !== "" ? (" · " + root.dictationKey) : ""
                if (root.isDictatingActive)
                  return "Finish dictation (D" + dictSuffix + ")"
                return "Dictate at cursor (D" + dictSuffix + ")"
              }
              emphasized: root.isDictatingActive
              active: root.isDictatingActive
              hasCursor: root.hasKey("hero", "dictate")
              onHovered: root.pointAt("hero", "dictate")
              onClicked: root.triggerDictate()
            }

            HeroActionButton {
              glyph: root.isAgentActive ? "󰓛" : "󰍬"
              tooltip: {
                var keySuffix = root.activationKey !== "" ? (" · " + root.activationKey) : ""
                if (root.isAgentActive && root.isListening) {
                  return "Send / stop listening (S" + keySuffix + ")"
                }
                if (root.isAgentActive) {
                  return (root.activePress === "deactivate" ? "Deactivate Fogg" : "Stop listening") + " (S" + keySuffix + ")"
                }
                return "Speak now (S" + keySuffix + ")"
              }
              emphasized: !root.isDictatingActive
              active: root.isAgentActive
              hasCursor: root.hasKey("hero", "speak")
              onHovered: root.pointAt("hero", "speak")
              onClicked: root.triggerSpeak()
            }

            HeroActionButton {
              glyph: root.voiceEnabled ? "󰕾" : "󰖁"
              tooltip: {
                var dtSuffix = (root.doubleTapAction === "mute_voice" && root.activationKey !== "")
                  ? (" · 2× " + root.activationKey)
                  : ""
                return (root.voiceEnabled ? "Mute voice replies" : "Unmute voice replies") + " (M" + dtSuffix + ")"
              }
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
                color: (root.isError || root.setupNeeded)
                  ? root.urgentColor
                  : (root.isActivePhase || root.wakeActive ? Commons.Color.accent : root.alpha(root.popupForeground, 0.3))

                Behavior on color { ColorAnimation { duration: Style.duration(160) } }
              }
            }

            Text {
              textFormat: Text.PlainText
              width: parent.width
              text: root.statusText.toUpperCase()
              color: (root.isError || root.setupNeeded) ? root.urgentColor : (root.isActivePhase ? Commons.Color.accent : root.dimForeground)
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.caption
              font.bold: true
              font.letterSpacing: 1.1
              elide: Text.ElideRight
            }
          }
        }

        // ---------- 1-click Finish Setup banner (shown only when STT or Talk key is missing) ----------
        CursorSurface {
          id: setupBanner
          visible: root.setupNeeded
          width: parent.width
          implicitHeight: setupBannerRow.implicitHeight + Style.space(18)
          hasCursor: root.hasKey("setup", "init")
          foreground: root.popupForeground
          accent: Commons.Color.accent
          color: hasCursor
            ? root.alpha(Commons.Color.accent, 0.24)
            : root.alpha(Commons.Color.accent, 0.14)
          border.width: 1
          border.color: root.alpha(Commons.Color.accent, hasCursor ? 0.85 : 0.45)

          MouseArea {
            id: setupBannerMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onEntered: root.pointAt("setup", "init")
            onClicked: root.triggerRunInit()
          }

          PanelToolTip {
            visible: setupBannerMouse.containsMouse
            text: "Install speech recognition, bind keys, and launch the Fogg Tutorial"
            fontFamily: root.widgetFontFamily
          }

          Item {
            id: setupBannerRow
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: Style.space(11)
            anchors.rightMargin: Style.space(11)
            implicitHeight: Math.max(setupBannerMeta.implicitHeight, setupBannerPill.height)

            Column {
              id: setupBannerMeta
              anchors.left: parent.left
              anchors.right: setupBannerPill.left
              anchors.rightMargin: Style.space(8)
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(2)

              Text {
                width: parent.width
                textFormat: Text.PlainText
                text: "Finish setup"
                color: root.popupForeground
                font.family: root.widgetFontFamily
                font.pixelSize: Style.font.bodySmall
                font.bold: true
                elide: Text.ElideRight
              }

              Text {
                visible: root.setupMissing.length > 0
                width: parent.width
                textFormat: Text.PlainText
                text: root.setupMissing.join(" · ")
                color: root.dimForeground
                font.family: root.widgetFontFamily
                font.pixelSize: Math.max(10, Style.font.caption)
                elide: Text.ElideRight
              }
            }

            Rectangle {
              id: setupBannerPill
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              width: setupBannerPillLbl.implicitWidth + Style.space(16)
              height: Style.space(26)
              radius: Style.cornerRadius > 0 ? Math.min(height / 2, Style.cornerRadius) : 0
              color: Commons.Color.accent

              Text {
                id: setupBannerPillLbl
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: "Set up"
                color: Commons.Color.background
                font.family: root.widgetFontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }
            }
          }
        }

        // ---------- Update card: why the new release is worth it · 1-click update · dismiss ----------
        // Quieter than the setup banner: a neutral surface, and the accent only on the
        // dot (the same one the bar icon carries) and the Update pill.
        CursorSurface {
          id: updateCard
          visible: root.updateCardVisible
          width: parent.width
          implicitHeight: updateCardCol.implicitHeight + Style.space(20)
          hasCursor: root.hasKey("update", "install")
          foreground: root.popupForeground
          accent: Commons.Color.accent
          color: hasCursor
            ? Style.hoverFillFor(root.popupForeground, Commons.Color.accent)
            : root.alpha(root.popupForeground, 0.04)

          MouseArea {
            id: updateCardMouse
            anchors.fill: parent
            hoverEnabled: true
            enabled: root.updateOneClick
            cursorShape: Qt.PointingHandCursor
            onEntered: root.pointAt("update", "install")
            onClicked: root.triggerPluginUpdate()
          }

          PanelToolTip {
            visible: updateCardMouse.containsMouse && !updateDismissMouse.containsMouse
            text: "Update Fogg to v" + root.updateLatest + " in a terminal (Enter)"
            fontFamily: root.widgetFontFamily
          }

          Column {
            id: updateCardCol
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: Style.space(11)
            anchors.rightMargin: Style.space(8)
            spacing: Style.space(5)

            Item {
              width: parent.width
              implicitHeight: updateDismiss.height

              Rectangle {
                id: updateCardDot
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                width: Style.space(6)
                height: Style.space(6)
                radius: height / 2
                color: Commons.Color.accent
              }

              Text {
                anchors.left: updateCardDot.right
                anchors.leftMargin: Style.space(7)
                anchors.right: updateCardActions.left
                anchors.rightMargin: Style.space(8)
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: "UPDATE · v" + root.updateLatest
                color: root.dimForeground
                font.family: root.widgetFontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                font.letterSpacing: 1.1
                elide: Text.ElideRight
              }

              Row {
                id: updateCardActions
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(4)

                Rectangle {
                  id: updateCardPill
                  visible: root.updateOneClick
                  anchors.verticalCenter: parent.verticalCenter
                  width: updateCardPillLbl.implicitWidth + Style.space(18)
                  height: Style.space(22)
                  radius: Style.cornerRadius > 0 ? Math.min(height / 2, Style.cornerRadius) : 0
                  color: Commons.Color.accent

                  Text {
                    id: updateCardPillLbl
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: "Update"
                    color: root.inkOn(Commons.Color.accent)
                    font.family: root.widgetFontFamily
                    font.pixelSize: Style.font.caption
                    font.bold: true
                  }
                }

                // Quiet dismiss: hides this version, never updates.
                CursorSurface {
                  id: updateDismiss
                  anchors.verticalCenter: parent.verticalCenter
                  width: Style.space(22)
                  height: Style.space(22)
                  radius: Style.cornerRadius > 0 ? Math.min(height / 2, Style.cornerRadius) : 0
                  hasCursor: root.hasKey("update", "dismiss")
                  foreground: root.popupForeground
                  accent: Commons.Color.accent

                  Text {
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: "󰅖"
                    color: updateDismiss.hasCursor ? root.popupForeground : root.dimForeground
                    font.family: root.widgetFontFamily
                    font.pixelSize: Style.font.bodySmall
                  }

                  MouseArea {
                    id: updateDismissMouse
                    anchors.fill: parent
                    anchors.margins: -Style.space(3)
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onEntered: root.pointAt("update", "dismiss")
                    onExited: if (updateCardMouse.containsMouse) root.pointAt("update", "install")
                    onClicked: root.triggerDismissUpdate()
                  }

                  PanelToolTip {
                    visible: updateDismissMouse.containsMouse
                    text: "Hide until the next release (X)"
                    fontFamily: root.widgetFontFamily
                  }
                }
              }
            }

            // The reason to update is the message: up to two lines, then an ellipsis.
            Text {
              width: parent.width - Style.space(3)
              textFormat: Text.PlainText
              text: root.updateHook !== "" ? root.updateHook : ("Fogg v" + root.updateLatest + " is available.")
              color: root.popupForeground
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.bodySmall
              wrapMode: Text.WordWrap
              maximumLineCount: 2
              elide: Text.ElideRight
            }

            Text {
              visible: !root.updateOneClick && root.updateCmd !== ""
              width: parent.width - Style.space(3)
              textFormat: Text.PlainText
              text: "Run " + root.updateCmd
              color: root.dimForeground
              font.family: root.widgetFontFamily
              font.pixelSize: Math.max(10, Style.font.caption)
              elide: Text.ElideRight
            }
          }
        }

        // ---------- Live local Whisper STT auto-provisioning progress bar ----------
        Rectangle {
          id: sttInstallCard
          visible: root.sttInstalling
          width: parent.width
          implicitHeight: sttInstallCol.implicitHeight + Style.space(16)
          radius: Style.cornerRadius > 0 ? Math.min(Style.space(10), Style.cornerRadius) : 0
          color: root.alpha(Commons.Color.accent, 0.10)
          border.width: 1
          border.color: root.alpha(Commons.Color.accent, 0.30)

          Column {
            id: sttInstallCol
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: Style.space(11)
            anchors.rightMargin: Style.space(11)
            spacing: Style.space(6)

            Item {
              width: parent.width
              implicitHeight: Math.max(sttInstallTitle.implicitHeight, sttInstallPct.implicitHeight)

              Text {
                id: sttInstallTitle
                anchors.left: parent.left
                anchors.right: sttInstallPct.left
                anchors.rightMargin: Style.space(8)
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: root.sttInstallLabel !== "" ? root.sttInstallLabel : "Preparing local Whisper…"
                color: root.popupForeground
                font.family: root.widgetFontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                elide: Text.ElideRight
              }

              Text {
                id: sttInstallPct
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: Math.max(0, Math.min(100, root.sttInstallPercent)) + "%"
                color: Commons.Color.accent
                font.family: root.widgetFontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }
            }

            Rectangle {
              width: parent.width
              height: Style.space(5)
              radius: height / 2
              color: root.alpha(root.popupForeground, 0.14)
              clip: true

              Rectangle {
                height: parent.height
                radius: parent.radius
                width: root.sttInstallPercent > 0
                  ? Math.max(Style.space(6), parent.width * Math.max(0, Math.min(100, root.sttInstallPercent)) / 100.0)
                  : 0
                color: Commons.Color.accent

                Behavior on width {
                  NumberAnimation { duration: Style.duration(220); easing.type: Easing.OutCubic }
                }
              }
            }
          }
        }

        // ---------- Live Kokoro voice installation progress bar ----------
        Rectangle {
          id: voiceInstallCard
          visible: root.voiceInstalling
          width: parent.width
          implicitHeight: voiceInstallCol.implicitHeight + Style.space(16)
          radius: Style.cornerRadius > 0 ? Math.min(Style.space(10), Style.cornerRadius) : 0
          color: root.alpha(Commons.Color.accent, 0.10)
          border.width: 1
          border.color: root.alpha(Commons.Color.accent, 0.30)

          Column {
            id: voiceInstallCol
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: Style.space(11)
            anchors.rightMargin: Style.space(11)
            spacing: Style.space(6)

            Item {
              width: parent.width
              implicitHeight: Math.max(voiceInstallTitle.implicitHeight, voiceInstallPct.implicitHeight)

              Text {
                id: voiceInstallTitle
                anchors.left: parent.left
                anchors.right: voiceInstallPct.left
                anchors.rightMargin: Style.space(8)
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: root.voiceInstallLabel !== "" ? root.voiceInstallLabel : "Installing local Kokoro voice…"
                color: root.popupForeground
                font.family: root.widgetFontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                elide: Text.ElideRight
              }

              Text {
                id: voiceInstallPct
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: Math.max(0, Math.min(100, root.voiceInstallPercent)) + "%"
                color: Commons.Color.accent
                font.family: root.widgetFontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }
            }

            Rectangle {
              width: parent.width
              height: Style.space(5)
              radius: height / 2
              color: root.alpha(root.popupForeground, 0.14)
              clip: true

              Rectangle {
                height: parent.height
                radius: parent.radius
                width: root.voiceInstallPercent > 0
                  ? Math.max(Style.space(6), parent.width * Math.max(0, Math.min(100, root.voiceInstallPercent)) / 100.0)
                  : 0
                color: Commons.Color.accent

                Behavior on width {
                  NumberAnimation { duration: Style.duration(220); easing.type: Easing.OutCubic }
                }
              }
            }
          }
        }

        // ---------- Model switcher & twin Dictate / Agent shortcut strip ----------
        Column {
          width: parent.width
          spacing: Style.space(6)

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
              onClicked: root.enterModelView()
            }

            PanelToolTip {
              visible: modelStripMouse.containsMouse
              text: "Active model · Click to switch inline"
              fontFamily: root.widgetFontFamily
            }

            Row {
              anchors.left: parent.left
              anchors.leftMargin: Style.space(10)
              anchors.right: healthDots.left
              anchors.rightMargin: Style.space(8)
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(7)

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
                width: Math.min(implicitWidth, Math.max(0, parent.width - Style.space(40)))
                anchors.verticalCenter: parent.verticalCenter
              }

              Text {
                textFormat: Text.PlainText
                text: "󰅂"
                color: modelStrip.hasCursor ? Commons.Color.accent : root.dimForeground
                font.family: root.widgetFontFamily
                font.pixelSize: Style.font.body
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

          CursorSurface {
            id: activationStrip
            width: parent.width
            implicitHeight: Style.space(36)
            hasCursor: root.hasKey("keys", "keys")
            foreground: root.popupForeground
            accent: Commons.Color.accent
            color: hasCursor
              ? Style.hoverFillFor(root.popupForeground, Commons.Color.accent)
              : root.alpha(root.popupForeground, 0.04)

            MouseArea {
              id: activationStripMouse
              anchors.fill: parent
              hoverEnabled: true
              cursorShape: Qt.PointingHandCursor
              onEntered: root.pointAt("keys", "keys")
              onClicked: root.enterKeysView()
            }

            PanelToolTip {
              visible: activationStripMouse.containsMouse
              text: root.activationTooltipText
              fontFamily: root.widgetFontFamily
            }

            // Twin halves, Dictate left and Agent right, at equal weight.
            ShortcutCell {
              id: dictateCell
              anchors.left: parent.left
              anchors.leftMargin: Style.space(10)
              anchors.right: stripDivider.left
              anchors.rightMargin: Style.space(9)
              anchors.verticalCenter: parent.verticalCenter
              glyph: "󰌌"
              label: "Dictate"
              keys: root.dictationKeys
              essential: root.dictationEnabled
              highlighted: activationStrip.hasCursor
            }

            Rectangle {
              id: stripDivider
              anchors.centerIn: parent
              width: 1
              height: Style.space(16)
              color: root.alpha(root.popupForeground, 0.12)
            }

            ShortcutCell {
              id: agentCell
              anchors.left: stripDivider.right
              anchors.leftMargin: Style.space(9)
              anchors.right: parent.right
              anchors.rightMargin: Style.space(10)
              anchors.verticalCenter: parent.verticalCenter
              glyph: "󰍬"
              label: "Agent"
              keys: root.activationKeys
              highlighted: activationStrip.hasCursor
            }
          }
        }

        // ---------- Controls: 3x2 visual toggle grid + command permissions switch ----------
        PanelSeparator {
          foreground: root.popupForeground
        }

        Column {
          width: parent.width
          spacing: Style.space(10)

          PanelSectionHeader {
            id: controlsHeader
            text: "Controls"
            foreground: root.popupForeground
            fontFamily: root.widgetFontFamily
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
              subtitle: root.wakeActive ? root.wakeWord : ""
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
              subtitle: root.voiceInstalling
                ? (root.voiceInstallPercent > 0 ? (root.voiceInstallPercent + "%") : "…")
                : (root.voiceEnabled ? root.formatSpeed(root.voiceSpeed) : "")
              active: root.voiceEnabled
              hasCursor: root.hasKey("tile", "voice")
              tooltipText: root.voiceInstalling
                ? ("Installing local Kokoro voice (" + root.voiceInstallPercent + "%) — live captions work now")
                : (root.voiceEnabled ? "Mute spoken Kokoro TTS replies (M)" : "Unmute spoken Kokoro TTS replies (M)")
              onHovered: root.pointAt("tile", "voice")
              onClicked: root.triggerToggleVoice()
            }

            ControlTile {
              width: controlGrid.tileWidth
              glyph: root.subtitlesEnabled ? "󰨖" : "󰨗"
              title: "Live subtitles"
              subtitle: root.subtitlesEnabled && root.subtitlesActive ? "Live" : ""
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
              subtitle: ""
              active: root.pauseOther
              hasCursor: root.hasKey("tile", "pauseMedia")
              tooltipText: root.pauseOther ? "Keep media playing while talking" : "Pause media players while talking"
              onHovered: root.pointAt("tile", "pauseMedia")
              onClicked: root.triggerTogglePauseOther()
            }

            ControlTile {
              width: controlGrid.tileWidth
              glyph: root.bargeInActive ? "󰹇" : "󱠱"
              title: "Interrupt"
              subtitle: root.bargeInSubtitle
              active: root.bargeInActive
              hasCursor: root.hasKey("tile", "bargeIn")
              tooltipText: root.bargeInTooltipText
              onHovered: root.pointAt("tile", "bargeIn")
              onClicked: root.triggerToggleBargeIn()
            }

            ControlTile {
              width: controlGrid.tileWidth
              glyph: root.talkbackEnabled ? "󰊌" : "󰠢"
              title: "Talkback"
              active: root.talkbackEnabled
              hasCursor: root.hasKey("tile", "talkback")
              showStepper: true
              stepText: root.talkbackWindowSec + "s"
              canStepDown: root.talkbackWindowSec > 1
              canStepUp: root.talkbackWindowSec < 60
              tooltipText: root.talkbackEnabled
                ? ("Listening " + root.talkbackWindowSec + "s after Fogg replies · Click to turn off (T · −/+ adjusts)")
                : ("Listen " + root.talkbackWindowSec + "s after Fogg replies so you can talk back hands-free (T · −/+ adjusts)")
              onHovered: root.pointAt("tile", "talkback")
              onClicked: root.triggerToggleTalkback()
              onStepDown: root.stepTalkbackWindow(-1)
              onStepUp: root.stepTalkbackWindow(1)
            }
          }

          // Full-width so the one safety control never reads as a seventh tile.
          PermissionSwitch {
            width: parent.width
            permissionless: root.harnessPermissionless
            hasCursor: root.hasKey("tile", "permissions")
            tooltipText: root.harnessPermissionless
              ? "Fogg runs commands without asking · Click to ask first (P)"
              : "Fogg asks before running commands · Click to run without asking (P)"
            onHovered: root.pointAt("tile", "permissions")
            onClicked: root.triggerToggleCommandPermissions()
            onPicked: function(mode) { root.triggerSetCommandPermissions(mode) }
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
                text: root.formatSpeed(root.voiceSpeed)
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

        // ---------- Fogg's voice volume ----------
        CursorSurface {
          id: volumeRow
          width: parent.width
          implicitHeight: Style.space(36)
          opacity: root.voiceEnabled ? 1.0 : 0.6
          hasCursor: root.hasKey("volume", "voice")
          foreground: root.popupForeground
          accent: Commons.Color.accent
          color: hasCursor
            ? Style.hoverFillFor(root.popupForeground, Commons.Color.accent)
            : root.alpha(root.popupForeground, 0.04)

          HoverHandler {
            id: volumeHover
            onHoveredChanged: if (hovered) root.pointAt("volume", "voice")
          }

          Text {
            id: volumeGlyph
            anchors.left: parent.left
            anchors.leftMargin: Style.space(10)
            anchors.verticalCenter: parent.verticalCenter
            textFormat: Text.PlainText
            text: volumeSlider.liveValue <= 0 ? "󰖁" : (volumeSlider.liveValue < 0.5 ? "󰖀" : "󰕾")
            color: volumeRow.hasCursor ? Commons.Color.accent : root.dimForeground
            font.family: root.widgetFontFamily
            font.pixelSize: Style.font.icon
          }

          PanelSlider {
            id: volumeSlider
            anchors.left: volumeGlyph.right
            anchors.leftMargin: Style.space(10)
            anchors.right: volumePercent.left
            anchors.rightMargin: Style.space(10)
            anchors.verticalCenter: parent.verticalCenter
            bar: root.bar
            value: root.voiceVolume
            onReleased: function(v) { root.triggerSetVolume(v) }
          }

          Text {
            id: volumePercent
            anchors.right: parent.right
            anchors.rightMargin: Style.space(10)
            anchors.verticalCenter: parent.verticalCenter
            width: Style.space(34)
            horizontalAlignment: Text.AlignRight
            textFormat: Text.PlainText
            text: Math.round(volumeSlider.liveValue * 100) + "%"
            color: root.popupForeground
            font.family: root.widgetFontFamily
            font.pixelSize: Style.font.caption
            font.bold: true
          }

          PanelToolTip {
            visible: volumeHover.hovered && !volumeSlider.dragging
            text: "Fogg's voice volume, relative to system volume"
            fontFamily: root.widgetFontFamily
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

        // ---------- Active background tasks ----------
        PanelSeparator {
          visible: root.runningTasks.length > 0
          foreground: root.popupForeground
        }

        Column {
          visible: root.runningTasks.length > 0
          width: parent.width
          spacing: Style.space(8)

          Item {
            width: parent.width
            implicitHeight: tasksHeader.implicitHeight

            PanelSectionHeader {
              id: tasksHeader
              text: "Active tasks"
              foreground: root.popupForeground
              fontFamily: root.widgetFontFamily
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
            }

            Text {
              visible: root.runningTasks.length > 1
              textFormat: Text.PlainText
              text: "Stop all"
              color: stopAllMouse.containsMouse ? root.urgentColor : root.dimForeground
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.caption
              font.bold: true
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter

              MouseArea {
                id: stopAllMouse
                anchors.fill: parent
                anchors.margins: -Style.space(4)
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: {
                  if (root.foggService) root.foggService.cancelAllTasks()
                  else root.runFallback(["task", "cancel", "all"])
                }
              }
            }
          }

          Column {
            width: parent.width
            spacing: Style.space(6)

            Repeater {
              model: root.runningTasks

              // One running task. Click the row, or Enter on it, to bring the task
              // into focus: onto the orb, and under the next spoken follow-up.
              Rectangle {
                id: taskRow
                required property var modelData
                readonly property string taskId: String(modelData.id || "")
                readonly property string taskState: String(modelData.state || "running")
                readonly property bool isFocused: taskId !== "" && taskId === root.focusedTaskId
                readonly property bool waiting: taskState === "waiting_user"
                readonly property int queuedCount: Math.max(0, Math.min(3, Number(modelData.queued) || 0))
                readonly property bool hasCursor: root.hasKey("task", taskId)
                // 0..1, one slow breath: the running dot, and the border of a task waiting on you.
                property real breath: 0
                width: parent.width
                implicitHeight: taskRowContent.implicitHeight + Style.space(12)
                radius: Style.cornerRadius > 0 ? Math.min(Style.space(8), Style.cornerRadius) : 0
                color: hasCursor
                  ? Style.hoverFillFor(root.popupForeground, Commons.Color.accent)
                  : root.alpha(Commons.Color.accent, isFocused ? 0.16 : 0.05)
                border.width: 1
                border.color: root.alpha(Commons.Color.accent,
                  (isFocused ? 0.55 : 0.18) + (waiting ? 0.30 * breath : 0))

                SequentialAnimation on breath {
                  running: root.opened && !Style.reduceMotion
                    && (taskRow.taskState === "running" || taskRow.waiting)
                  loops: Animation.Infinite
                  NumberAnimation { to: 1; duration: 900; easing.type: Easing.InOutSine }
                  NumberAnimation { to: 0; duration: 900; easing.type: Easing.InOutSine }
                }

                // Under the buttons, so T3 and Stop keep their own clicks.
                MouseArea {
                  anchors.fill: parent
                  hoverEnabled: true
                  cursorShape: Qt.PointingHandCursor
                  onContainsMouseChanged: if (containsMouse) root.pointAt("task", taskRow.taskId)
                  onClicked: root.triggerFocusTask(taskRow.taskId)
                }

                // The focused task's mark.
                Rectangle {
                  visible: taskRow.isFocused
                  anchors.left: parent.left
                  anchors.top: parent.top
                  anchors.bottom: parent.bottom
                  anchors.topMargin: taskRow.radius
                  anchors.bottomMargin: taskRow.radius
                  width: 2
                  color: Commons.Color.accent
                }

                Item {
                  id: taskRowContent
                  anchors.left: parent.left
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  anchors.leftMargin: Style.space(10)
                  anchors.rightMargin: Style.space(8)
                  implicitHeight: Math.max(taskMetaCol.implicitHeight, taskActionsRow.height)

                  // State, in one monochrome glyph: a pulsing dot while it runs, a dot
                  // in a ring while it waits on you, a hollow ring before it starts.
                  Item {
                    id: taskGlyph
                    anchors.left: parent.left
                    anchors.verticalCenter: parent.verticalCenter
                    width: Style.space(10)
                    height: width

                    Rectangle {
                      anchors.fill: parent
                      visible: taskRow.taskState !== "running"
                      radius: width / 2
                      color: "transparent"
                      border.width: 1
                      border.color: root.alpha(root.popupForeground, taskRow.waiting ? 0.85 : 0.55)
                    }

                    Rectangle {
                      anchors.centerIn: parent
                      visible: taskRow.taskState === "running" || taskRow.waiting
                      width: taskRow.waiting ? Style.space(4) : Style.space(6)
                      height: width
                      radius: width / 2
                      color: root.popupForeground
                      opacity: taskRow.waiting ? 1 : 0.45 + 0.55 * taskRow.breath
                    }
                  }

                  Column {
                    id: taskMetaCol
                    anchors.left: taskGlyph.right
                    anchors.leftMargin: Style.space(8)
                    anchors.right: taskActionsRow.left
                    anchors.rightMargin: Style.space(8)
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: Style.space(2)

                    Item {
                      width: parent.width
                      implicitHeight: Math.max(taskLabel.implicitHeight, taskQueuedPill.height)

                      Text {
                        id: taskLabel
                        textFormat: Text.PlainText
                        anchors.left: parent.left
                        anchors.verticalCenter: parent.verticalCenter
                        width: Math.min(implicitWidth,
                          parent.width - (taskQueuedPill.visible ? taskQueuedPill.width + Style.space(6) : 0))
                        text: String(modelData.label || "Task")
                        elide: Text.ElideRight
                        color: root.popupForeground
                        font.family: root.widgetFontFamily
                        font.pixelSize: Style.font.caption
                        font.bold: true
                      }

                      // Follow-ups queued behind this task's current step.
                      Rectangle {
                        id: taskQueuedPill
                        visible: taskRow.queuedCount > 0
                        anchors.left: taskLabel.right
                        anchors.leftMargin: Style.space(6)
                        anchors.verticalCenter: parent.verticalCenter
                        width: taskQueuedLbl.implicitWidth + Style.space(8)
                        height: taskQueuedLbl.implicitHeight + Style.space(2)
                        radius: Style.cornerRadius > 0 ? Math.min(height / 2, Style.cornerRadius) : 0
                        color: root.alpha(root.popupForeground, 0.08)
                        border.width: 1
                        border.color: root.alpha(root.popupForeground, 0.28)

                        Text {
                          id: taskQueuedLbl
                          anchors.centerIn: parent
                          textFormat: Text.PlainText
                          text: "+" + taskRow.queuedCount
                          color: root.popupForeground
                          font.family: root.widgetFontFamily
                          font.pixelSize: Math.max(9, Style.font.caption - 2)
                          font.bold: true
                        }
                      }
                    }

                    Text {
                      width: parent.width
                      textFormat: Text.PlainText
                      text: String(modelData.progress || "Working…") + " · " + String(modelData.elapsed_s || 0) + "s"
                      elide: Text.ElideRight
                      color: root.dimForeground
                      font.family: root.widgetFontFamily
                      font.pixelSize: Math.max(10, Style.font.caption - 1)
                    }
                  }

                  Row {
                    id: taskActionsRow
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: Style.space(5)
                    height: Style.space(24)

                    Rectangle {
                      id: taskT3Btn
                      visible: Boolean(modelData.t3_thread_id || modelData.backend === "t3")
                      width: taskT3Lbl.implicitWidth + Style.space(12)
                      height: Style.space(24)
                      radius: Style.cornerRadius > 0 ? Math.min(height / 2, Style.cornerRadius) : 0
                      color: taskT3Mouse.containsMouse ? root.alpha(Commons.Color.accent, 0.24) : root.alpha(Commons.Color.accent, 0.10)
                      border.width: 1
                      border.color: taskT3Mouse.containsMouse ? root.alpha(Commons.Color.accent, 0.72) : root.alpha(Commons.Color.accent, 0.36)

                      Text {
                        id: taskT3Lbl
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: "T3"
                        color: Commons.Color.accent
                        font.family: root.widgetFontFamily
                        font.pixelSize: Math.max(10, Style.font.caption - 1)
                        font.bold: true
                      }

                      MouseArea {
                        id: taskT3Mouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: {
                          var tid = String(modelData.id || "")
                          if (root.foggService) root.foggService.openTask(tid)
                          else root.runFallback(["task", "open", tid])
                        }
                      }
                    }

                    Rectangle {
                      id: taskStopBtn
                      width: taskStopLbl.implicitWidth + Style.space(14)
                      height: Style.space(24)
                      radius: Style.cornerRadius > 0 ? Math.min(height / 2, Style.cornerRadius) : 0
                      color: taskStopMouse.containsMouse ? root.alpha(root.urgentColor, 0.22) : root.alpha(root.popupForeground, 0.06)
                      border.width: 1
                      border.color: taskStopMouse.containsMouse ? root.alpha(root.urgentColor, 0.65) : root.alpha(root.popupForeground, 0.22)

                      Text {
                        id: taskStopLbl
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: "Stop"
                        color: taskStopMouse.containsMouse ? root.urgentColor : root.popupForeground
                        font.family: root.widgetFontFamily
                        font.pixelSize: Math.max(10, Style.font.caption - 1)
                        font.bold: true
                      }

                      MouseArea {
                        id: taskStopMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: {
                          var tid = String(modelData.id || "")
                          if (root.foggService) root.foggService.cancelTask(tid)
                          else root.runFallback(["task", "cancel", tid])
                        }
                      }
                    }
                  }
                }
              }
            }
          }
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
            implicitHeight: Math.max(repliesHeader.implicitHeight, repliesCopyHint.implicitHeight)

            PanelSectionHeader {
              id: repliesHeader
              text: "Recent replies"
              foreground: root.popupForeground
              fontFamily: root.widgetFontFamily
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
            }

            Item {
              id: repliesCopyHint
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              width: Style.space(20)
              height: Style.space(20)
              implicitHeight: Style.space(20)

              Text {
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: root.copiedReplyIndex === 0 ? "󰄬" : "󰆏"
                color: (root.copiedReplyIndex === 0 || repliesCopyHintMouse.containsMouse)
                  ? Commons.Color.accent
                  : root.dimForeground
                font.family: root.widgetFontFamily
                font.pixelSize: Style.font.body
              }

              MouseArea {
                id: repliesCopyHintMouse
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: root.triggerCopyReply(0)
              }

              PanelToolTip {
                visible: repliesCopyHintMouse.containsMouse
                text: "Copy latest reply (C)"
                fontFamily: root.widgetFontFamily
              }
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

        // ---------- 1-time explicit opt-in telemetry card (for plugin installs without install.sh) ----------
        Rectangle {
          id: telemetryCard
          visible: root.telemetryCardVisible
          width: parent.width
          implicitHeight: telemetryCol.implicitHeight + Style.space(18)
          radius: Style.cornerRadius
          color: root.alpha(root.popupForeground, 0.04)
          border.width: 1
          border.color: root.alpha(root.popupForeground, 0.11)

          Column {
            id: telemetryCol
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: Style.space(11)
            anchors.rightMargin: Style.space(11)
            spacing: Style.space(7)

            Text {
              width: parent.width
              textFormat: Text.PlainText
              wrapMode: Text.WordWrap
              text: "do you want fogg to become real fine? then big please do allow privacy-respecting telemetry"
              color: root.popupForeground
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.bodySmall
            }

            Text {
              width: parent.width
              textFormat: Text.PlainText
              wrapMode: Text.WordWrap
              text: "Sends a resettable random ID, daily counts, hardware tiers, and built-in provider/preset flags (custom model/file names redacted) — never audio, transcripts, or titles. Inspect: fogg telemetry preview"
              color: root.dimForeground
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.caption
            }

            Row {
              width: parent.width
              spacing: Style.space(6)
              readonly property real btnW: (width - spacing) / 2

              CursorSurface {
                id: telAllowBtn
                width: parent.btnW
                height: Style.space(26)
                hasCursor: root.hasKey("telemetry", "allow")
                foreground: root.popupForeground
                accent: Commons.Color.accent
                color: hasCursor
                  ? root.alpha(Commons.Color.accent, 0.28)
                  : root.alpha(Commons.Color.accent, 0.16)

                Text {
                  anchors.centerIn: parent
                  textFormat: Text.PlainText
                  text: "Allow"
                  color: Commons.Color.accent
                  font.family: root.widgetFontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                }

                MouseArea {
                  id: telAllowMouse
                  anchors.fill: parent
                  hoverEnabled: true
                  cursorShape: Qt.PointingHandCursor
                  onEntered: root.pointAt("telemetry", "allow")
                  onClicked: root.triggerSetTelemetryChoice(true)
                }

                PanelToolTip {
                  visible: telAllowMouse.containsMouse
                  text: "Opt in to anonymous daily stats (inspect via fogg telemetry preview)"
                  fontFamily: root.widgetFontFamily
                }
              }

              CursorSurface {
                id: telDeclineBtn
                width: parent.btnW
                height: Style.space(26)
                hasCursor: root.hasKey("telemetry", "decline")
                foreground: root.popupForeground
                accent: Commons.Color.accent
                color: hasCursor
                  ? Style.hoverFillFor(root.popupForeground, Commons.Color.accent)
                  : root.alpha(root.popupForeground, 0.06)

                Text {
                  anchors.centerIn: parent
                  textFormat: Text.PlainText
                  text: "No thanks"
                  color: telDeclineBtn.hasCursor ? root.popupForeground : root.dimForeground
                  font.family: root.widgetFontFamily
                  font.pixelSize: Style.font.caption
                }

                MouseArea {
                  id: telDeclineMouse
                  anchors.fill: parent
                  hoverEnabled: true
                  cursorShape: Qt.PointingHandCursor
                  onEntered: root.pointAt("telemetry", "decline")
                  onClicked: root.triggerSetTelemetryChoice(false)
                }

                PanelToolTip {
                  visible: telDeclineMouse.containsMouse
                  text: "Keep telemetry off (change anytime in Settings)"
                  fontFamily: root.widgetFontFamily
                }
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
          readonly property real thirdWidth: (width - spacing * 2) / 3

          FooterTile {
            width: footerRow.thirdWidth
            glyph: "󰋖"
            title: "Tutorial"
            tooltip: "Start interactive voice setup tour on the Fogg orb"
            hasCursor: root.hasKey("footer", "tutorial")
            onHovered: root.pointAt("footer", "tutorial")
            onClicked: root.triggerOpenTutorial()
          }

          FooterTile {
            width: footerRow.thirdWidth
            glyph: "󰋚"
            title: "History"
            tooltip: "Chat history of what you said and Fogg replied (H)"
            hasCursor: root.hasKey("footer", "history")
            onHovered: root.pointAt("footer", "history")
            onClicked: root.enterHistoryView()
          }

          FooterTile {
            width: footerRow.thirdWidth
            glyph: "󰒓"
            title: "Settings"
            tooltip: "Open full Fogg Settings"
            hasCursor: root.hasKey("footer", "settings")
            onHovered: root.pointAt("footer", "settings")
            onClicked: root.triggerOpenSettings("")
          }
        }
      }

      // ================================================================
      // INLINE SUB-VIEW: CHAT HISTORY
      // ================================================================
      Column {
        id: historyView
        visible: root.viewMode === "history"
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        spacing: Style.space(12)

        SubViewHeader {
          width: parent.width
          title: "Chat history"
          subtitle: root.historyTurns.length === 1 ? "1 exchange · click to copy a reply"
            : (root.historyTurns.length + " exchanges · click to copy a reply")
          trailingGlyph: "󰑐"
          trailingTooltip: "Refresh (R)"
          backHasCursor: root.hasKey("sub", "back")
          trailingHasCursor: root.hasKey("sub", "historyRefresh")
          onBackHovered: root.pointAt("sub", "back")
          onBackClicked: root.enterMainView()
          onTrailingHovered: root.pointAt("sub", "historyRefresh")
          onTrailingClicked: if (root.foggService) root.foggService.refreshHistory()
        }

        PanelSeparator {
          foreground: root.popupForeground
        }

        Text {
          visible: root.historyTurns.length === 0
          width: parent.width
          textFormat: Text.PlainText
          text: root.historyLoaded ? "No conversation yet." : "Loading…"
          color: root.dimForeground
          font.family: root.widgetFontFamily
          font.pixelSize: Style.font.bodySmall
          horizontalAlignment: Text.AlignHCenter
        }

        ListView {
          id: historyList
          visible: root.historyTurns.length > 0
          width: parent.width
          height: Style.space(480)
          clip: true
          spacing: Style.space(10)
          boundsBehavior: Flickable.StopAtBounds
          model: root.historyTurns
          onCountChanged: Qt.callLater(function() { historyList.positionViewAtEnd() })
          ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

          delegate: Column {
            id: turn
            required property var modelData
            required property int index
            readonly property string routeVia: turn.modelData && turn.modelData.route_via ? String(turn.modelData.route_via) : ""
            readonly property string aliasName: turn.modelData && turn.modelData.alias_name ? String(turn.modelData.alias_name) : ""
            readonly property int semanticMs: {
              var n = turn.modelData ? Number(turn.modelData.semantic_ms) : 0
              return isFinite(n) && n >= 0 ? Math.round(n) : 0
            }
            readonly property real semanticScore: {
              var n = turn.modelData ? Number(turn.modelData.semantic_score) : 0
              return isFinite(n) && n > 0 ? n : 0
            }
            readonly property bool isFastPath: Boolean(turn.modelData && (turn.modelData.fast_path || turn.modelData.fast
              || turn.routeVia === "fast_path" || turn.routeVia === "semantic" || turn.routeVia === "alias"))
            readonly property int modelMs: {
              var n = turn.modelData ? Number(turn.modelData.model_ms) : 0
              return isFinite(n) && n > 0 ? Math.round(n) : 0
            }
            readonly property string metaTooltipText: {
              if (turn.routeVia === "alias") {
                return turn.aliasName !== ""
                  ? ("Alias · " + turn.aliasName + " (0ms)")
                  : "Alias (0ms)"
              }
              if (turn.routeVia === "semantic") {
                return turn.semanticScore > 0
                  ? ("Semantic fast-path · " + Math.round(turn.semanticScore * 100) + "% (" + turn.semanticMs + "ms)")
                  : ("Semantic fast-path (" + turn.semanticMs + "ms)")
              }
              if (turn.isFastPath) {
                return "Deterministic fast-path (0ms, 0 tokens)"
              }
              if (turn.modelMs > 0) {
                return "LLM router · " + root.formatLatencyMs(turn.modelMs)
              }
              return ""
            }
            width: historyList.width - Style.space(10)
            spacing: Style.space(4)

            Text {
              width: parent.width
              textFormat: Text.PlainText
              text: "You · " + String(turn.modelData.time || "").slice(5, 16)
              color: root.dimForeground
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.caption
            }

            Text {
              width: parent.width
              textFormat: Text.PlainText
              text: String(turn.modelData.heard || "")
              wrapMode: Text.Wrap
              color: root.popupForeground
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.bodySmall
            }

            Rectangle {
              width: parent.width
              implicitHeight: replyCol.implicitHeight + Style.space(14)
              radius: Style.cornerRadius
              color: root.copiedHistoryIndex === turn.index
                ? root.alpha(Commons.Color.accent, 0.16)
                : (turnMouse.containsMouse ? root.alpha(Commons.Color.accent, 0.10) : root.alpha(root.popupForeground, 0.05))

              Column {
                id: replyCol
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.margins: Style.space(7)
                spacing: Style.space(3)

                Item {
                  width: parent.width
                  implicitHeight: Math.max(foggLabel.implicitHeight, turnMeta.visible ? turnMeta.implicitHeight : 0)

                  Text {
                    id: foggLabel
                    anchors.left: parent.left
                    anchors.right: turnMeta.visible ? turnMeta.left : parent.right
                    anchors.rightMargin: turnMeta.visible ? Style.space(6) : 0
                    anchors.verticalCenter: parent.verticalCenter
                    textFormat: Text.PlainText
                    text: root.copiedHistoryIndex === turn.index ? "Fogg · Copied" : "Fogg"
                    color: Commons.Color.accent
                    font.family: root.widgetFontFamily
                    font.pixelSize: Style.font.caption
                    font.bold: true
                    elide: Text.ElideRight
                  }

                  Item {
                    id: turnMeta
                    visible: turn.isFastPath || turn.modelMs > 0
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    implicitWidth: turn.isFastPath ? instantPill.implicitWidth : latencyLabel.implicitWidth
                    implicitHeight: turn.isFastPath ? instantPill.implicitHeight : latencyLabel.implicitHeight
                    width: implicitWidth
                    height: implicitHeight

                    Rectangle {
                      id: instantPill
                      visible: turn.isFastPath
                      anchors.centerIn: parent
                      implicitWidth: instantRow.implicitWidth + Style.space(10)
                      implicitHeight: Math.max(Style.space(16), instantRow.implicitHeight + Style.space(4))
                      width: implicitWidth
                      height: implicitHeight
                      radius: Style.cornerRadius > 0 ? Math.min(height / 2, Style.cornerRadius) : 0
                      color: root.alpha(Commons.Color.accent, 0.12)
                      border.width: 1
                      border.color: root.alpha(Commons.Color.accent, 0.28)

                      Row {
                        id: instantRow
                        anchors.centerIn: parent
                        spacing: Style.space(3)

                        Text {
                          textFormat: Text.PlainText
                          text: "󱐋"
                          color: Commons.Color.accent
                          font.family: root.widgetFontFamily
                          font.pixelSize: Math.max(9, Style.font.caption - 1)
                          anchors.verticalCenter: parent.verticalCenter
                        }

                        Text {
                          textFormat: Text.PlainText
                          text: "Instant"
                          color: Commons.Color.accent
                          font.family: root.widgetFontFamily
                          font.pixelSize: Math.max(9, Style.font.caption - 1)
                          font.bold: true
                          anchors.verticalCenter: parent.verticalCenter
                        }
                      }
                    }

                    Text {
                      id: latencyLabel
                      visible: !turn.isFastPath && turn.modelMs > 0
                      anchors.centerIn: parent
                      textFormat: Text.PlainText
                      text: root.formatLatencyMs(turn.modelMs)
                      color: root.dimForeground
                      font.family: root.widgetFontFamily
                      font.pixelSize: Math.max(9, Style.font.caption - 1)
                    }

                    HoverHandler {
                      id: turnMetaHover
                    }

                    PanelToolTip {
                      visible: turnMetaHover.hovered && turn.metaTooltipText !== ""
                      text: turn.metaTooltipText
                      fontFamily: root.widgetFontFamily
                    }
                  }
                }

                Text {
                  width: parent.width
                  textFormat: Text.PlainText
                  text: String(turn.modelData.reply || "")
                  wrapMode: Text.Wrap
                  color: root.popupForeground
                  font.family: root.widgetFontFamily
                  font.pixelSize: Style.font.bodySmall
                }
              }

              MouseArea {
                id: turnMouse
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: root.triggerCopyHistory(turn.index)
              }
            }
          }
        }
      }

      // ================================================================
      // INLINE SUB-VIEW: MODEL & PROVIDER PICKER
      // ================================================================
      Column {
        id: modelView
        visible: root.viewMode === "model"
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        spacing: Style.space(12)

        SubViewHeader {
          width: parent.width
          title: "Model & provider"
          subtitle: root.modelLabel
          trailingGlyph: "󰒓"
          trailingTooltip: "API keys & advanced model settings"
          backHasCursor: root.hasKey("sub", "back")
          trailingHasCursor: root.hasKey("sub", "modelSettings")
          onBackHovered: root.pointAt("sub", "back")
          onBackClicked: root.enterMainView()
          onTrailingHovered: root.pointAt("sub", "modelSettings")
          onTrailingClicked: root.triggerOpenSettings("model")
        }

        PanelSeparator {
          foreground: root.popupForeground
        }

        Column {
          width: parent.width
          spacing: Style.space(8)

          Item {
            width: parent.width
            implicitHeight: providerHeader.implicitHeight

            PanelSectionHeader {
              id: providerHeader
              text: "Provider"
              foreground: root.popupForeground
              fontFamily: root.widgetFontFamily
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
            }

            Text {
              visible: root.browsedProvider && !root.browsedProvider.ready
              textFormat: Text.PlainText
              text: "Needs API key"
              color: root.urgentColor
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.caption
              font.bold: true
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
            }
          }

          Grid {
            id: providerGrid
            width: parent.width
            columns: 2
            columnSpacing: Style.space(6)
            rowSpacing: Style.space(6)

            readonly property real cellWidth: (width - columnSpacing) / 2

            Repeater {
              model: root.providers

              ProviderPill {
                required property var modelData
                width: providerGrid.cellWidth
                label: String(modelData.short_label || modelData.label || modelData.id)
                activeProvider: modelData.id === root.modelProvider
                browsed: root.browsedProvider && modelData.id === root.browsedProvider.id
                ready: Boolean(modelData.ready)
                hasCursor: root.hasKey("provider", modelData.id)
                onHovered: root.pointAt("provider", modelData.id)
                onClicked: root.triggerSelectProvider(modelData.id)
              }
            }
          }
        }

        PanelSeparator {
          foreground: root.popupForeground
        }

        Column {
          width: parent.width
          spacing: Style.space(8)

          Item {
            width: parent.width
            implicitHeight: modelsHeader.implicitHeight

            PanelSectionHeader {
              id: modelsHeader
              text: "Models"
              foreground: root.popupForeground
              fontFamily: root.widgetFontFamily
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
            }

            Text {
              textFormat: Text.PlainText
              text: root.browsedProvider ? String(root.browsedProvider.label || "") : ""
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
              model: root.browsedPresets

              ModelPresetRow {
                required property var modelData
                width: parent.width
                presetLabel: String(modelData.label || modelData.id)
                presetId: String(modelData.id || "")
                isCurrent: root.browsedProvider
                  && root.browsedProvider.id === root.modelProvider
                  && presetId === root.modelId
                hasCursor: root.hasKey("modelPreset", presetId)
                onHovered: root.pointAt("modelPreset", presetId)
                onClicked: root.triggerUseModel(root.browsedProvider ? root.browsedProvider.id : root.modelProvider, presetId)
              }
            }
          }

          Button {
            visible: root.browsedProvider && !root.browsedProvider.ready
            width: parent.width
            iconText: "󰌋"
            text: "Set API key in Settings"
            foreground: root.popupForeground
            accent: Commons.Color.accent
            fontFamily: root.widgetFontFamily
            verticalPadding: Style.space(7)
            bordered: true
            hasCursor: root.hasKey("sub", "apiKey")
            onHovered: function(on) { if (on) root.pointAt("sub", "apiKey") }
            onClicked: root.triggerOpenSettings("model")
          }
        }

        PanelSeparator {
          foreground: root.popupForeground
        }

        Column {
          width: parent.width
          spacing: Style.space(6)

          Item {
            width: parent.width
            implicitHeight: Math.max(fallbackHeader.implicitHeight, fallbackHeaderActions.implicitHeight)

            PanelSectionHeader {
              id: fallbackHeader
              text: "Fallback priority"
              foreground: root.popupForeground
              fontFamily: root.widgetFontFamily
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
            }

            Row {
              id: fallbackHeaderActions
              spacing: Style.space(4)
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter

              Rectangle {
                visible: root.modelFallbackMode === "custom"
                height: Style.space(20)
                width: resetFbLbl.implicitWidth + Style.space(12)
                radius: height / 2
                color: resetFbMa.containsMouse ? Qt.rgba(root.popupForeground.r, root.popupForeground.g, root.popupForeground.b, 0.14) : "transparent"
                border.width: 1
                border.color: Qt.rgba(root.popupForeground.r, root.popupForeground.g, root.popupForeground.b, 0.18)

                Text {
                  id: resetFbLbl
                  anchors.centerIn: parent
                  textFormat: Text.PlainText
                  text: "Auto"
                  color: root.dimForeground
                  font.family: root.widgetFontFamily
                  font.pixelSize: Style.font.caption
                }

                MouseArea {
                  id: resetFbMa
                  anchors.fill: parent
                  hoverEnabled: true
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.triggerSetFallback("auto")
                }
              }

              Rectangle {
                height: Style.space(20)
                width: toggleFbLbl.implicitWidth + Style.space(12)
                radius: height / 2
                color: root.modelFallbackMode !== "off"
                  ? Qt.rgba(Commons.Color.accent.r, Commons.Color.accent.g, Commons.Color.accent.b, toggleFbMa.containsMouse ? 0.28 : 0.18)
                  : (toggleFbMa.containsMouse ? Qt.rgba(root.popupForeground.r, root.popupForeground.g, root.popupForeground.b, 0.14) : "transparent")
                border.width: 1
                border.color: root.modelFallbackMode !== "off"
                  ? Qt.rgba(Commons.Color.accent.r, Commons.Color.accent.g, Commons.Color.accent.b, 0.45)
                  : Qt.rgba(root.popupForeground.r, root.popupForeground.g, root.popupForeground.b, 0.18)

                Text {
                  id: toggleFbLbl
                  anchors.centerIn: parent
                  textFormat: Text.PlainText
                  text: root.modelFallbackMode === "off" ? "Off" : (root.modelFallbackMode === "custom" ? "Custom" : "Auto")
                  color: root.modelFallbackMode !== "off" ? root.popupForeground : root.dimForeground
                  font.family: root.widgetFontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: root.modelFallbackMode !== "off"
                }

                MouseArea {
                  id: toggleFbMa
                  anchors.fill: parent
                  hoverEnabled: true
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.triggerSetFallback(root.modelFallbackMode === "off" ? "auto" : "off")
                }
              }
            }
          }

          Column {
            visible: root.modelFallbackMode !== "off" && (root.modelFallbackOrder || []).length > 0
            width: parent.width
            spacing: Style.space(4)

            Repeater {
              model: root.modelFallbackOrder

              Rectangle {
                required property var modelData
                required property int index
                readonly property string provId: String(modelData || "")
                readonly property string modName: root.providerModelName(provId)
                width: parent.width
                height: Style.space(28)
                radius: Style.space(6)
                color: Qt.rgba(root.popupForeground.r, root.popupForeground.g, root.popupForeground.b, 0.05)
                border.width: 1
                border.color: Qt.rgba(root.popupForeground.r, root.popupForeground.g, root.popupForeground.b, 0.10)

                Text {
                  id: fbRankText
                  textFormat: Text.PlainText
                  anchors.left: parent.left
                  anchors.leftMargin: Style.space(8)
                  anchors.verticalCenter: parent.verticalCenter
                  text: String(index + 1) + "."
                  color: root.dimForeground
                  font.family: root.widgetFontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                }

                Text {
                  textFormat: Text.PlainText
                  anchors.left: fbRankText.right
                  anchors.leftMargin: Style.space(6)
                  anchors.right: fbRowBtns.left
                  anchors.rightMargin: Style.space(6)
                  anchors.verticalCenter: parent.verticalCenter
                  elide: Text.ElideRight
                  text: root.providerShortLabel(provId) + (modName !== "" ? (" · " + modName) : "")
                  color: root.popupForeground
                  font.family: root.widgetFontFamily
                  font.pixelSize: Style.font.caption
                }

                Row {
                  id: fbRowBtns
                  anchors.right: parent.right
                  anchors.rightMargin: Style.space(4)
                  anchors.verticalCenter: parent.verticalCenter
                  spacing: Style.space(2)

                  Rectangle {
                    width: Style.space(20)
                    height: Style.space(20)
                    radius: Style.space(4)
                    opacity: index > 0 ? 1.0 : 0.3
                    color: fbUpMa.containsMouse && index > 0 ? Qt.rgba(root.popupForeground.r, root.popupForeground.g, root.popupForeground.b, 0.14) : "transparent"

                    Text {
                      anchors.centerIn: parent
                      textFormat: Text.PlainText
                      text: "↑"
                      color: root.popupForeground
                      font.family: root.widgetFontFamily
                      font.pixelSize: Style.font.caption
                    }

                    MouseArea {
                      id: fbUpMa
                      anchors.fill: parent
                      enabled: index > 0
                      hoverEnabled: true
                      cursorShape: index > 0 ? Qt.PointingHandCursor : Qt.ArrowCursor
                      onClicked: root.triggerMoveFallback(index, -1)
                    }
                  }

                  Rectangle {
                    width: Style.space(20)
                    height: Style.space(20)
                    radius: Style.space(4)
                    opacity: index < (root.modelFallbackOrder || []).length - 1 ? 1.0 : 0.3
                    color: fbDnMa.containsMouse && index < (root.modelFallbackOrder || []).length - 1 ? Qt.rgba(root.popupForeground.r, root.popupForeground.g, root.popupForeground.b, 0.14) : "transparent"

                    Text {
                      anchors.centerIn: parent
                      textFormat: Text.PlainText
                      text: "↓"
                      color: root.popupForeground
                      font.family: root.widgetFontFamily
                      font.pixelSize: Style.font.caption
                    }

                    MouseArea {
                      id: fbDnMa
                      anchors.fill: parent
                      enabled: index < (root.modelFallbackOrder || []).length - 1
                      hoverEnabled: true
                      cursorShape: index < (root.modelFallbackOrder || []).length - 1 ? Qt.PointingHandCursor : Qt.ArrowCursor
                      onClicked: root.triggerMoveFallback(index, 1)
                    }
                  }

                  Rectangle {
                    width: Style.space(20)
                    height: Style.space(20)
                    radius: Style.space(4)
                    color: fbRmMa.containsMouse ? Qt.rgba(root.popupForeground.r, root.popupForeground.g, root.popupForeground.b, 0.14) : "transparent"

                    Text {
                      anchors.centerIn: parent
                      textFormat: Text.PlainText
                      text: "×"
                      color: root.dimForeground
                      font.family: root.widgetFontFamily
                      font.pixelSize: Style.font.caption
                    }

                    MouseArea {
                      id: fbRmMa
                      anchors.fill: parent
                      hoverEnabled: true
                      cursorShape: Qt.PointingHandCursor
                      onClicked: root.triggerRemoveFallback(provId)
                    }
                  }
                }
              }
            }
          }

          Text {
            visible: root.modelFallbackMode === "off" || (root.modelFallbackOrder || []).length === 0
            width: parent.width
            wrapMode: Text.WordWrap
            textFormat: Text.PlainText
            text: root.modelFallbackMode === "off"
              ? "Fallback disabled · click Off to re-enable"
              : "No ready fallback · select a provider above to add one"
            color: root.dimForeground
            font.family: root.widgetFontFamily
            font.pixelSize: Style.font.caption
          }

          Button {
            visible: root.canAddBrowsedToFallback
            width: parent.width
            iconText: "+"
            text: "Add " + (root.browsedProvider ? String(root.browsedProvider.short_label || root.browsedProvider.label || "") : "") + " to fallback"
            foreground: root.popupForeground
            accent: Commons.Color.accent
            fontFamily: root.widgetFontFamily
            verticalPadding: Style.space(6)
            bordered: true
            onClicked: root.triggerAddFallback(root.browsedProvider ? root.browsedProvider.id : "")
          }
        }

      }

      // ================================================================
      // INLINE SUB-VIEW: SHORTCUTS (DICTATE + AGENT KEYS)
      // ================================================================
      Column {
        id: keysView
        visible: root.viewMode === "keys"
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        spacing: Style.space(12)

        SubViewHeader {
          width: parent.width
          title: "Shortcuts"
          subtitle: root.shortcutsSummaryLabel
          trailingGlyph: "󰒓"
          trailingTooltip: "Timing & custom command in Settings"
          backHasCursor: root.hasKey("sub", "back")
          trailingHasCursor: root.hasKey("sub", "keysSettings")
          onBackHovered: root.pointAt("sub", "back")
          onBackClicked: root.enterMainView()
          onTrailingHovered: root.pointAt("sub", "keysSettings")
          onTrailingClicked: root.triggerOpenSettings("activation")
        }

        PanelSeparator {
          foreground: root.popupForeground
        }

        Column {
          width: parent.width
          spacing: Style.space(8)

          Item {
            width: parent.width
            implicitHeight: boundKeysHeader.implicitHeight

            PanelSectionHeader {
              id: boundKeysHeader
              text: "Bound keys"
              foreground: root.popupForeground
              fontFamily: root.widgetFontFamily
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
            }

            Text {
              textFormat: Text.PlainText
              text: "Hyprland"
              color: root.dimForeground
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.caption
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
            }
          }

          // Equal cards, Dictate first, each listing every binding in full.
          Column {
            width: parent.width
            spacing: Style.space(6)

            ShortcutCard {
              id: dictateBindLabel
              width: parent.width
              glyph: "󰌌"
              label: "Dictate"
              keys: root.dictationKeys
              essential: root.dictationEnabled
            }

            ShortcutCard {
              id: talkBindLabel
              width: parent.width
              glyph: "󰍬"
              label: "Agent"
              keys: root.activationKeys
            }
          }
        }

        PanelSeparator {
          foreground: root.popupForeground
        }

        Column {
          width: parent.width
          spacing: Style.space(8)

          PanelSectionHeader {
            text: "Press while active"
            foreground: root.popupForeground
            fontFamily: root.widgetFontFamily
          }

          Column {
            width: parent.width
            spacing: Style.space(4)

            Repeater {
              model: root.activePressOptions

              ChoiceRow {
                required property var modelData
                width: parent.width
                label: String(modelData.label)
                detail: String(modelData.detail)
                isCurrent: root.activePress === String(modelData.id)
                hasCursor: root.hasKey("activePress", modelData.id)
                onHovered: root.pointAt("activePress", modelData.id)
                onClicked: root.triggerSetActivePress(modelData.id)
              }
            }
          }
        }

        PanelSeparator {
          foreground: root.popupForeground
        }

        Column {
          width: parent.width
          spacing: Style.space(8)

          PanelSectionHeader {
            id: doubleTapHeader
            text: "Double-tap"
            foreground: root.popupForeground
            fontFamily: root.widgetFontFamily
          }

          Column {
            width: parent.width
            spacing: Style.space(4)

            Repeater {
              model: root.doubleTapOptions

              ChoiceRow {
                required property var modelData
                width: parent.width
                label: String(modelData.label)
                detail: String(modelData.detail)
                isCurrent: root.doubleTapAction === String(modelData.id)
                hasCursor: root.hasKey("doubleTap", modelData.id)
                onHovered: root.pointAt("doubleTap", modelData.id)
                onClicked: root.triggerSetDoubleTapAction(modelData.id)
              }
            }
          }
        }
      }
    }
  }

  // ---- Reusable visual subcomponents (matching Omarchy shell kit) ----

  component KeycapPill: Rectangle {
    id: kpill
    property string text: ""
    property real maxTextWidth: Style.space(180)
    property bool highlighted: false
    property bool muted: false
    property bool urgent: false

    // Width the pill needs to show its text unelided.
    readonly property real naturalWidth: kpillText.implicitWidth + Style.space(12)

    implicitWidth: Math.min(kpillText.implicitWidth, maxTextWidth) + Style.space(12)
    implicitHeight: Style.space(22)
    radius: Style.cornerRadius > 0 ? Math.min(Style.space(5), Style.cornerRadius) : 0
    color: {
      if (kpill.urgent) return root.alpha(root.urgentColor, 0.14)
      if (kpill.highlighted) return root.alpha(Commons.Color.accent, 0.18)
      if (kpill.muted) return root.alpha(root.popupForeground, 0.05)
      return root.alpha(root.popupForeground, 0.09)
    }
    border.width: 1
    border.color: {
      if (kpill.urgent) return root.alpha(root.urgentColor, 0.50)
      if (kpill.highlighted) return root.alpha(Commons.Color.accent, 0.45)
      return root.alpha(root.popupForeground, kpill.muted ? 0.14 : 0.22)
    }

    Behavior on color { ColorAnimation { duration: Style.duration(90) } }
    Behavior on border.color { ColorAnimation { duration: Style.duration(90) } }

    Text {
      id: kpillText
      anchors.centerIn: parent
      textFormat: Text.PlainText
      text: kpill.text
      width: Math.min(implicitWidth, kpill.maxTextWidth)
      horizontalAlignment: Text.AlignHCenter
      elide: Text.ElideRight
      color: kpill.urgent
        ? root.urgentColor
        : (kpill.highlighted ? Commons.Color.accent : (kpill.muted ? root.dimForeground : root.popupForeground))
      font.family: root.widgetFontFamily
      font.pixelSize: Style.font.caption
      font.bold: !kpill.muted
    }
  }

  // One half of the twin shortcuts strip: mode glyph + name on the inside
  // edge, its primary keycap on the outside edge, "+N" for further bindings.
  component ShortcutCell: Item {
    id: scell
    property string glyph: ""
    property string label: ""
    property var keys: []
    property bool highlighted: false
    // An essential mode paints a missing binding as urgent; an optional one stays quiet.
    property bool essential: true

    readonly property int keyCount: keys ? keys.length : 0
    readonly property bool bound: keyCount > 0
    readonly property bool alarmed: !bound && essential
    // Room for keycaps beside the label. The primary keycap comes first: the
    // "+N" count shows only when both fit, and the keycap elides only alone.
    readonly property real keysRoom: Math.max(0, width - scellLabel.implicitWidth - Style.space(8))
    readonly property real moreRoom: scellMore.implicitWidth + scellKeys.spacing

    implicitHeight: Style.space(22)

    Row {
      id: scellLabel
      anchors.left: parent.left
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(7)

      Text {
        textFormat: Text.PlainText
        text: scell.glyph
        color: scell.alarmed
          ? root.urgentColor
          : (scell.highlighted ? Commons.Color.accent : root.dimForeground)
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.icon
        anchors.verticalCenter: parent.verticalCenter
      }

      Text {
        textFormat: Text.PlainText
        text: scell.label
        color: root.popupForeground
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: true
        anchors.verticalCenter: parent.verticalCenter
      }
    }

    Row {
      id: scellKeys
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(5)

      KeycapPill {
        id: scellPrimary
        text: scell.bound ? String(scell.keys[0]) : (scell.essential ? "Not bound" : "Off")
        maxTextWidth: Math.max(
          Style.space(30),
          scell.keysRoom - Style.space(12) - (scellMore.visible ? scell.moreRoom : 0)
        )
        highlighted: scell.bound && scell.highlighted
        urgent: scell.alarmed
        muted: !scell.bound && !scell.essential
        anchors.verticalCenter: parent.verticalCenter
      }

      Text {
        id: scellMore
        textFormat: Text.PlainText
        visible: scell.keyCount > 1 && scellPrimary.naturalWidth + scell.moreRoom <= scell.keysRoom
        text: "+" + (scell.keyCount - 1)
        color: scell.highlighted ? Commons.Color.accent : root.dimForeground
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
        anchors.verticalCenter: parent.verticalCenter
      }
    }
  }

  // Bound-keys card for one mode in the Shortcuts sub-view. Dictate and Agent
  // stack as equals: mode on the near edge, every binding on the far edge,
  // primary first, wrapping rather than eliding when a chord is long.
  component ShortcutCard: Rectangle {
    id: scard
    property string glyph: ""
    property string label: ""
    property var keys: []
    property bool essential: true

    readonly property int keyCount: keys ? keys.length : 0
    readonly property bool bound: keyCount > 0
    readonly property bool alarmed: !bound && essential
    // The keycaps flow in from the far edge, so they are fed last-first.
    readonly property var keysFarFirst: {
      var out = []
      for (var i = keyCount - 1; i >= 0; i--) out.push(String(keys[i]))
      return out
    }

    implicitHeight: Math.max(scardLabel.implicitHeight, scardKeys.implicitHeight) + Style.space(18)
    radius: Style.cornerRadius
    color: scard.alarmed
      ? root.alpha(root.urgentColor, 0.08)
      : (scard.bound ? root.alpha(Commons.Color.accent, 0.08) : root.alpha(root.popupForeground, 0.03))
    border.width: 1
    border.color: scard.alarmed
      ? root.alpha(root.urgentColor, 0.35)
      : (scard.bound ? root.alpha(Commons.Color.accent, 0.26) : root.alpha(root.popupForeground, 0.09))

    Row {
      id: scardLabel
      anchors.left: parent.left
      anchors.leftMargin: Style.space(10)
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(7)

      Text {
        textFormat: Text.PlainText
        text: scard.glyph
        color: scard.alarmed
          ? root.urgentColor
          : (scard.bound ? Commons.Color.accent : root.dimForeground)
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.icon
        anchors.verticalCenter: parent.verticalCenter
      }

      Text {
        textFormat: Text.PlainText
        text: scard.label
        color: root.popupForeground
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: true
        anchors.verticalCenter: parent.verticalCenter
      }
    }

    Flow {
      id: scardKeys
      anchors.right: parent.right
      anchors.rightMargin: Style.space(10)
      anchors.verticalCenter: parent.verticalCenter
      width: Math.max(Style.space(60), scard.width - scardLabel.implicitWidth - Style.space(32))
      layoutDirection: Qt.RightToLeft
      spacing: Style.space(5)

      KeycapPill {
        visible: !scard.bound
        text: scard.essential ? "Not bound" : "Off"
        urgent: scard.alarmed
        muted: !scard.alarmed
      }

      Repeater {
        model: scard.keysFarFirst

        KeycapPill {
          required property string modelData
          text: modelData
          maxTextWidth: Math.max(Style.space(48), scardKeys.width - Style.space(12))
        }
      }
    }
  }

  component ChoiceRow: CursorSurface {
    id: crow
    signal clicked()
    signal hovered()
    property string label: ""
    property string detail: ""
    property bool isCurrent: false
    foreground: root.popupForeground
    accent: Commons.Color.accent
    current: isCurrent
    implicitHeight: Style.space(36)
    color: hasCursor
      ? Style.hoverFillFor(root.popupForeground, Commons.Color.accent)
      : (isCurrent ? root.alpha(Commons.Color.accent, 0.16) : root.alpha(root.popupForeground, 0.03))

    Row {
      anchors.left: parent.left
      anchors.leftMargin: Style.space(10)
      anchors.right: crowDetail.visible ? crowDetail.left : parent.right
      anchors.rightMargin: Style.space(crowDetail.visible ? 8 : 10)
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(8)

      Text {
        textFormat: Text.PlainText
        text: crow.isCurrent ? "󰄬" : "·"
        color: crow.isCurrent || crow.hasCursor ? Commons.Color.accent : root.dimForeground
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.body
        font.bold: true
        width: Style.space(14)
        horizontalAlignment: Text.AlignHCenter
        anchors.verticalCenter: parent.verticalCenter
      }

      Text {
        textFormat: Text.PlainText
        text: crow.label
        color: crow.isCurrent || crow.hasCursor ? root.popupForeground : root.alpha(root.popupForeground, 0.85)
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: crow.isCurrent
        elide: Text.ElideRight
        width: Math.max(0, parent.width - Style.space(22))
        anchors.verticalCenter: parent.verticalCenter
      }
    }

    Text {
      id: crowDetail
      visible: crow.detail !== ""
      anchors.right: parent.right
      anchors.rightMargin: Style.space(10)
      anchors.verticalCenter: parent.verticalCenter
      textFormat: Text.PlainText
      text: crow.detail
      color: crow.isCurrent ? Commons.Color.accent : root.dimForeground
      font.family: root.widgetFontFamily
      font.pixelSize: Style.font.caption
    }

    MouseArea {
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onEntered: crow.hovered()
      onClicked: crow.clicked()
    }
  }

  component SubViewHeader: Item {
    id: svh
    property string title: ""
    property string subtitle: ""
    property string trailingGlyph: ""
    property string trailingTooltip: ""
    property bool trailingEmphasized: false
    property bool backHasCursor: false
    property bool trailingHasCursor: false
    signal backHovered()
    signal backClicked()
    signal trailingHovered()
    signal trailingClicked()

    implicitHeight: Math.max(backBtn.height, svhLabels.implicitHeight, trailingBtn.height)

    HeroActionButton {
      id: backBtn
      anchors.left: parent.left
      anchors.verticalCenter: parent.verticalCenter
      glyph: "󰁍"
      tooltip: "Back (Esc)"
      hasCursor: svh.backHasCursor
      onHovered: svh.backHovered()
      onClicked: svh.backClicked()
    }

    HeroActionButton {
      id: trailingBtn
      visible: svh.trailingGlyph !== ""
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      glyph: svh.trailingGlyph
      tooltip: svh.trailingTooltip
      emphasized: svh.trailingEmphasized
      hasCursor: svh.trailingHasCursor
      onHovered: svh.trailingHovered()
      onClicked: svh.trailingClicked()
    }

    Column {
      id: svhLabels
      anchors.left: backBtn.right
      anchors.leftMargin: Style.space(10)
      anchors.right: trailingBtn.visible ? trailingBtn.left : parent.right
      anchors.rightMargin: trailingBtn.visible ? Style.space(10) : 0
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(2)

      Text {
        textFormat: Text.PlainText
        text: svh.title
        width: parent.width
        color: root.popupForeground
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.title
        font.bold: true
        elide: Text.ElideRight
      }

      Text {
        visible: svh.subtitle !== ""
        textFormat: Text.PlainText
        text: svh.subtitle.toUpperCase()
        width: parent.width
        color: root.dimForeground
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
        font.letterSpacing: 1.0
        elide: Text.ElideRight
      }
    }
  }

  component ProviderPill: Rectangle {
    id: ppill
    signal clicked()
    signal hovered()
    property string label: ""
    property bool activeProvider: false
    property bool browsed: false
    property bool ready: true
    property bool hasCursor: false

    implicitHeight: Style.space(34)
    radius: Style.cornerRadius
    color: {
      if (ppill.hasCursor) return root.alpha(Commons.Color.accent, ppill.browsed ? 0.28 : 0.16)
      if (ppill.browsed) return root.alpha(Commons.Color.accent, 0.20)
      if (ppill.activeProvider) return root.alpha(Commons.Color.accent, 0.12)
      return root.alpha(root.popupForeground, 0.03)
    }
    border.width: 1
    border.color: {
      if (ppill.hasCursor) return root.alpha(Commons.Color.accent, 0.70)
      if (ppill.browsed) return root.alpha(Commons.Color.accent, 0.48)
      if (ppill.activeProvider) return root.alpha(Commons.Color.accent, 0.28)
      return root.alpha(root.popupForeground, 0.09)
    }

    Behavior on color { ColorAnimation { duration: Style.duration(90) } }
    Behavior on border.color { ColorAnimation { duration: Style.duration(90) } }

    Row {
      anchors.left: parent.left
      anchors.leftMargin: Style.space(10)
      anchors.right: trailingBadge.left
      anchors.rightMargin: Style.space(6)
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(7)

      Rectangle {
        width: Style.space(6)
        height: Style.space(6)
        radius: height / 2
        anchors.verticalCenter: parent.verticalCenter
        color: ppill.activeProvider ? Commons.Color.accent : "transparent"
        border.width: ppill.activeProvider ? 0 : 1
        border.color: root.alpha(root.popupForeground, ppill.ready ? 0.35 : 0.18)
      }

      Text {
        textFormat: Text.PlainText
        text: ppill.label
        color: ppill.browsed || ppill.activeProvider || ppill.hasCursor ? root.popupForeground : root.alpha(root.popupForeground, 0.72)
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: ppill.browsed || ppill.activeProvider
        elide: Text.ElideRight
        width: Math.max(0, parent.width - Style.space(14))
        anchors.verticalCenter: parent.verticalCenter
      }
    }

    Text {
      id: trailingBadge
      anchors.right: parent.right
      anchors.rightMargin: Style.space(8)
      anchors.verticalCenter: parent.verticalCenter
      textFormat: Text.PlainText
      text: !ppill.ready ? "󰌋" : ""
      color: root.dimForeground
      font.family: root.widgetFontFamily
      font.pixelSize: Style.font.caption
    }

    MouseArea {
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onEntered: ppill.hovered()
      onClicked: ppill.clicked()
    }
  }

  component ModelPresetRow: CursorSurface {
    id: mrow
    signal clicked()
    signal hovered()
    property string presetLabel: ""
    property string presetId: ""
    property bool isCurrent: false
    foreground: root.popupForeground
    accent: Commons.Color.accent
    current: isCurrent
    implicitHeight: Style.space(36)
    color: hasCursor
      ? Style.hoverFillFor(root.popupForeground, Commons.Color.accent)
      : (isCurrent ? root.alpha(Commons.Color.accent, 0.16) : root.alpha(root.popupForeground, 0.03))

    Row {
      anchors.left: parent.left
      anchors.leftMargin: Style.space(10)
      anchors.right: idBadge.left
      anchors.rightMargin: Style.space(8)
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(8)

      Text {
        textFormat: Text.PlainText
        text: mrow.isCurrent ? "󰄬" : "·"
        color: mrow.isCurrent || mrow.hasCursor ? Commons.Color.accent : root.dimForeground
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.body
        font.bold: true
        width: Style.space(14)
        horizontalAlignment: Text.AlignHCenter
        anchors.verticalCenter: parent.verticalCenter
      }

      Text {
        textFormat: Text.PlainText
        text: mrow.presetLabel
        color: mrow.isCurrent || mrow.hasCursor ? root.popupForeground : root.alpha(root.popupForeground, 0.85)
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: mrow.isCurrent
        elide: Text.ElideRight
        width: Math.max(0, parent.width - Style.space(22))
        anchors.verticalCenter: parent.verticalCenter
      }
    }

    Text {
      id: idBadge
      anchors.right: parent.right
      anchors.rightMargin: Style.space(10)
      anchors.verticalCenter: parent.verticalCenter
      textFormat: Text.PlainText
      text: mrow.presetId !== mrow.presetLabel ? mrow.presetId : ""
      color: mrow.isCurrent ? Commons.Color.accent : root.dimForeground
      font.family: root.widgetFontFamily
      font.pixelSize: Style.font.caption
      elide: Text.ElideRight
      width: Math.min(implicitWidth, Style.space(115))
    }

    MouseArea {
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onEntered: mrow.hovered()
      onClicked: mrow.clicked()
    }
  }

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
    signal stepDown()
    signal stepUp()
    property string glyph: ""
    property string title: ""
    property string subtitle: ""
    property string tooltipText: ""
    property bool active: false
    property bool hasCursor: false
    property bool showStepper: false
    property string stepText: ""
    property bool canStepDown: true
    property bool canStepUp: true

    readonly property int stepperGap: Style.space(showStepper ? 4 : 2)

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
    border.width: 1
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
        spacing: ctile.stepperGap

        Text {
          id: ctileTitle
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
          visible: ctile.subtitle !== "" && !ctile.showStepper
          textFormat: Text.PlainText
          text: ctile.subtitle
          width: parent.width
          color: ctile.active ? Commons.Color.accent : root.dimForeground
          font.family: root.widgetFontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }

        // Holds the second line open for the inline stepper, which is drawn
        // above the tile's click area so its buttons take their own clicks.
        Item {
          visible: ctile.showStepper
          width: 1
          height: stepperPill.height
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

    Rectangle {
      id: stepperPill
      visible: ctile.showStepper
      z: 2
      anchors.left: parent.left
      anchors.leftMargin: Style.space(11) + iconPill.width + Style.space(10)
      anchors.verticalCenter: parent.verticalCenter
      anchors.verticalCenterOffset: Math.round((ctileTitle.implicitHeight + ctile.stepperGap) / 2)
      width: stepperRow.implicitWidth + Style.space(6)
      height: Style.space(20)
      radius: Style.cornerRadius > 0 ? Math.min(height / 2, Style.cornerRadius) : 0
      color: root.alpha(root.popupForeground, 0.06)
      border.width: 1
      border.color: root.alpha(ctile.active ? Commons.Color.accent : root.popupForeground, ctile.active ? 0.35 : 0.14)

      MouseArea {
        anchors.fill: parent
        hoverEnabled: true
        onEntered: ctile.hovered()
      }

      Row {
        id: stepperRow
        anchors.centerIn: parent
        spacing: Style.space(2)

        Rectangle {
          width: Style.space(20)
          height: Style.space(16)
          radius: Style.cornerRadius > 0 ? Math.min(height / 2, Style.cornerRadius) : 0
          color: stepDownMouse.containsMouse && ctile.canStepDown
            ? root.alpha(Commons.Color.accent, 0.24)
            : "transparent"

          Text {
            anchors.centerIn: parent
            textFormat: Text.PlainText
            text: "−"
            color: !ctile.canStepDown
              ? root.alpha(root.popupForeground, 0.25)
              : (stepDownMouse.containsMouse ? Commons.Color.accent : root.popupForeground)
            font.family: root.widgetFontFamily
            font.pixelSize: Style.font.bodySmall
            font.bold: true
          }

          MouseArea {
            id: stepDownMouse
            anchors.fill: parent
            hoverEnabled: true
            enabled: ctile.canStepDown
            cursorShape: ctile.canStepDown ? Qt.PointingHandCursor : Qt.ArrowCursor
            onEntered: ctile.hovered()
            onClicked: ctile.stepDown()
          }
        }

        Text {
          textFormat: Text.PlainText
          text: ctile.stepText
          width: Style.space(26)
          horizontalAlignment: Text.AlignHCenter
          anchors.verticalCenter: parent.verticalCenter
          color: ctile.active ? Commons.Color.accent : root.alpha(root.popupForeground, 0.65)
          font.family: root.widgetFontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
        }

        Rectangle {
          width: Style.space(20)
          height: Style.space(16)
          radius: Style.cornerRadius > 0 ? Math.min(height / 2, Style.cornerRadius) : 0
          color: stepUpMouse.containsMouse && ctile.canStepUp
            ? root.alpha(Commons.Color.accent, 0.24)
            : "transparent"

          Text {
            anchors.centerIn: parent
            textFormat: Text.PlainText
            text: "+"
            color: !ctile.canStepUp
              ? root.alpha(root.popupForeground, 0.25)
              : (stepUpMouse.containsMouse ? Commons.Color.accent : root.popupForeground)
            font.family: root.widgetFontFamily
            font.pixelSize: Style.font.bodySmall
            font.bold: true
          }

          MouseArea {
            id: stepUpMouse
            anchors.fill: parent
            hoverEnabled: true
            enabled: ctile.canStepUp
            cursorShape: ctile.canStepUp ? Qt.PointingHandCursor : Qt.ArrowCursor
            onEntered: ctile.hovered()
            onClicked: ctile.stepUp()
          }
        }
      }
    }

    PanelToolTip {
      visible: ctile.tooltipText !== "" && ctileMouse.containsMouse
      text: ctile.tooltipText
      fontFamily: root.widgetFontFamily
    }
  }

  // Full-width Ask / Auto-run switch. The whole row toggles; a segment picks
  // its own state. Glyph, wording, and thumb position carry the state too,
  // so it never rests on colour alone.
  component PermissionSwitch: Rectangle {
    id: pswitch
    signal clicked()
    signal hovered()
    signal picked(string mode)
    property bool permissionless: false
    property bool hasCursor: false
    property string tooltipText: ""

    readonly property color tone: permissionless ? root.alertColor : Commons.Color.accent

    implicitHeight: Style.space(52)
    radius: Style.cornerRadius
    color: {
      if (pswitch.permissionless) return root.alpha(root.alertColor, pswitch.hasCursor ? 0.24 : 0.16)
      return pswitch.hasCursor
        ? Style.hoverFillFor(root.popupForeground, Commons.Color.accent)
        : root.alpha(root.popupForeground, 0.03)
    }
    border.width: 1
    border.color: pswitch.hasCursor
      ? root.alpha(pswitch.tone, 0.65)
      : (pswitch.permissionless
        ? root.alpha(root.alertColor, 0.45)
        : root.alpha(root.popupForeground, 0.08))

    Behavior on color { ColorAnimation { duration: Style.duration(110) } }
    Behavior on border.color { ColorAnimation { duration: Style.duration(110) } }

    HoverHandler {
      id: pswitchHover
      onHoveredChanged: if (hovered) pswitch.hovered()
    }

    Rectangle {
      id: pswitchIcon
      anchors.left: parent.left
      anchors.leftMargin: Style.space(11)
      anchors.verticalCenter: parent.verticalCenter
      width: Style.space(32)
      height: Style.space(32)
      radius: Style.cornerRadius
      color: pswitch.permissionless
        ? root.alpha(root.alertColor, 0.26)
        : root.alpha(root.popupForeground, 0.05)

      Behavior on color { ColorAnimation { duration: Style.duration(120) } }

      Text {
        anchors.centerIn: parent
        textFormat: Text.PlainText
        text: pswitch.permissionless ? "󰦞" : "󰕥"
        color: pswitch.permissionless || pswitch.hasCursor ? root.popupForeground : root.dimForeground
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.heading
      }
    }

    Column {
      anchors.left: pswitchIcon.right
      anchors.leftMargin: Style.space(10)
      anchors.right: pswitchTrack.left
      anchors.rightMargin: Style.space(8)
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(2)

      Text {
        textFormat: Text.PlainText
        text: "Command permissions"
        width: parent.width
        color: root.popupForeground
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: true
        elide: Text.ElideRight
      }

      Text {
        textFormat: Text.PlainText
        text: pswitch.permissionless ? "Runs without asking" : "Asks before running"
        width: parent.width
        color: pswitch.permissionless ? root.popupForeground : root.dimForeground
        font.family: root.widgetFontFamily
        font.pixelSize: Style.font.caption
        elide: Text.ElideRight
      }
    }

    MouseArea {
      anchors.fill: parent
      cursorShape: Qt.PointingHandCursor
      onClicked: pswitch.clicked()
    }

    Rectangle {
      id: pswitchTrack
      anchors.right: parent.right
      anchors.rightMargin: Style.space(10)
      anchors.verticalCenter: parent.verticalCenter
      width: pswitchSegments.implicitWidth + Style.space(4)
      height: Style.space(28)
      radius: Style.cornerRadius
      color: root.alpha(root.popupForeground, 0.05)
      border.width: 1
      border.color: root.alpha(root.popupForeground, 0.10)

      Rectangle {
        id: pswitchThumb
        readonly property Item target: psegRepeater.count > 1 ? psegRepeater.itemAt(pswitch.permissionless ? 1 : 0) : null
        x: pswitchSegments.x + (target ? target.x : 0)
        y: pswitchSegments.y
        width: target ? target.width : 0
        height: pswitchSegments.height
        radius: Math.max(0, pswitchTrack.radius - Style.space(2))
        color: pswitch.permissionless ? root.alertColor : root.alpha(Commons.Color.accent, 0.28)
        border.width: pswitch.permissionless ? 0 : 1
        border.color: root.alpha(Commons.Color.accent, 0.50)

        Behavior on x { NumberAnimation { duration: Style.duration(140); easing.type: Easing.OutCubic } }
        Behavior on width { NumberAnimation { duration: Style.duration(140); easing.type: Easing.OutCubic } }
        Behavior on color { ColorAnimation { duration: Style.duration(140) } }
      }

      Row {
        id: pswitchSegments
        anchors.centerIn: parent
        height: parent.height - Style.space(4)

        Repeater {
          id: psegRepeater
          model: root.commandPermissionOptions

          Item {
            id: pseg
            required property var modelData
            readonly property bool selected: (String(modelData.id) === "permissionless") === pswitch.permissionless
            width: psegLabel.implicitWidth + Style.space(18)
            height: parent.height

            Text {
              id: psegLabel
              anchors.centerIn: parent
              textFormat: Text.PlainText
              text: String(pseg.modelData.label)
              color: !pseg.selected
                ? root.dimForeground
                : (pswitch.permissionless ? root.inkOn(root.alertColor) : root.popupForeground)
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.caption
              font.bold: pseg.selected
            }

            MouseArea {
              anchors.fill: parent
              cursorShape: Qt.PointingHandCursor
              onClicked: pswitch.picked(String(pseg.modelData.id))
            }
          }
        }
      }
    }

    PanelToolTip {
      visible: pswitch.tooltipText !== "" && pswitchHover.hovered
      text: pswitch.tooltipText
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
