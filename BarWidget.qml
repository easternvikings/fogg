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
  readonly property string phase: foggService ? foggService.phase : "idle"
  readonly property string overlayCaption: foggService && foggService.caption ? String(foggService.caption) : ""
  readonly property string overlayKind: foggService && foggService.kind ? String(foggService.kind) : ""
  readonly property int thinkingElapsedSec: foggService ? Number(foggService.thinkingElapsedSec) || 0 : 0
  readonly property bool isActivePhase: phase === "listening" || phase === "thinking" || phase === "speaking"
  readonly property bool isListening: phase === "listening"
  readonly property bool isWorking: phase === "thinking" || runningTaskCount > 0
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
  readonly property bool sttReady: foggService ? foggService.sttReady : true
  readonly property bool sttInstalling: foggService ? foggService.sttInstalling : false
  readonly property int sttInstallPercent: foggService ? Number(foggService.sttInstallPercent) || 0 : 0
  readonly property string sttInstallLabel: foggService && foggService.sttInstallLabel ? String(foggService.sttInstallLabel) : ""
  readonly property string sttInstallDetail: foggService && foggService.sttInstallDetail ? String(foggService.sttInstallDetail) : ""
  readonly property bool setupNeeded: foggService ? foggService.setupNeeded : false
  readonly property var setupMissing: foggService && foggService.setupMissing ? foggService.setupMissing : []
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
  readonly property string modelProvider: foggService && foggService.modelProvider ? foggService.modelProvider : "claude"
  readonly property string modelId: foggService && foggService.modelId ? foggService.modelId : ""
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
  readonly property string dictationOutput: foggService && foggService.dictationOutput ? String(foggService.dictationOutput) : "type"
  readonly property string activePress: foggService ? foggService.activePress : "deactivate"
  readonly property string doubleTapAction: foggService ? foggService.doubleTapAction : "mute_voice"
  readonly property int tapMs: foggService ? foggService.tapMs : 250
  readonly property int doubleMs: foggService ? foggService.doubleMs : 400
  readonly property var runningTasks: foggService && foggService.runningTasks ? foggService.runningTasks : []
  readonly property int runningTaskCount: foggService ? foggService.runningTaskCount : 0
  readonly property string activeTaskLabel: foggService && foggService.activeTaskLabel ? String(foggService.activeTaskLabel) : ""
  readonly property string activeTaskProgress: foggService && foggService.activeTaskProgress ? String(foggService.activeTaskProgress) : ""
  readonly property int activeTaskElapsedSec: foggService ? Number(foggService.activeTaskElapsedSec) || 0 : 0

  readonly property var speedPresets: [0.75, 1.0, 1.1, 1.25, 1.5, 2.0]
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

  readonly property color baseForeground: root.bar ? root.bar.barForeground : Commons.Color.foreground
  readonly property color popupForeground: root.bar ? root.bar.foreground : Commons.Color.foreground
  readonly property color dimForeground: Qt.darker(popupForeground, 1.45)
  readonly property color urgentColor: root.bar ? root.bar.urgent : Commons.Color.urgent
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
    if ((phase === "thinking" || runningTaskCount > 0) && el > 0)
      tip += " (" + el + "s)"
    else if (modelLabel !== "")
      tip += " (" + modelLabel + ")"
    if (runningTaskCount > 0 && activeTaskLabel !== "")
      tip += "\n" + activeTaskLabel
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

  readonly property var stripActivationKeys: {
    var list = activationKeys || []
    if (list.length === 0) return []
    if (list.length === 1) return [String(list[0])]
    var first = String(list[0])
    var second = String(list[1])
    if (first.length + second.length <= 22) return [first, second]
    return [first]
  }

  readonly property int extraActivationKeyCount: Math.max(0, (activationKeys ? activationKeys.length : 0) - stripActivationKeys.length)

  readonly property string activationSummaryLabel: {
    var list = activationKeys || []
    if (list.length === 0) return "Not bound"
    if (list.length === 1) return String(list[0])
    if (list.length === 2) return String(list[0]) + " · " + String(list[1])
    return String(list[0]) + " · " + String(list[1]) + " +" + (list.length - 2)
  }

  readonly property string activationTooltipText: {
    var keysStr = activationKeys && activationKeys.length > 0 ? activationKeys.join(" · ") : "Not bound in Hyprland"
    var dictStr = dictationKeys && dictationKeys.length > 0
      ? (" · Dictate: " + dictationKeys.join(" · "))
      : ""
    var apStr = activePress === "interrupt" ? "Interrupt & listen" : "Deactivate Fogg"
    var dtStr = doubleTapAction === "mute_voice"
      ? "Mute / unmute voice"
      : (doubleTapAction === "command" ? "Custom command" : "Disabled")
    return "Fogg key: " + keysStr + dictStr + " · Active press: " + apStr + " · Double-tap: " + dtStr + " · Click to configure (K)"
  }

  function alpha(c, a) {
    return Qt.rgba(c.r, c.g, c.b, a)
  }

  function formatSpeed(val) {
    var n = Number(val)
    if (!isFinite(n)) return "1.1×"
    var s = String(Math.round(n * 100) / 100)
    return s + "×"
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

  function open() {
    viewMode = "main"
    browsedProviderId = modelProvider || "claude"
    opened = true
    cursorActive = false
    keyRow = 0
    keyCol = 0
    if (foggService) foggService.refreshStatus()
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

  function triggerOpenBugReport() {
    root.close()
    if (root.foggService) root.foggService.openBugReport()
    else root.runFallback(["bug", "open"])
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
    if (modelLabel !== "") rows.push([{ kind: "model", id: "model" }])
    rows.push([{ kind: "keys", id: "keys" }])
    rows.push([{ kind: "tile", id: "wake" }, { kind: "tile", id: "voice" }])
    rows.push([{ kind: "tile", id: "subtitles" }, { kind: "tile", id: "pauseMedia" }])
    rows.push([{ kind: "tile", id: "talkback" }])
    var speedRow = []
    for (var sp = 0; sp < speedPresets.length; sp++)
      speedRow.push({ kind: "speed", id: String(sp), preset: speedPresets[sp] })
    speedRow.push({ kind: "testVoice", id: "test" })
    rows.push(speedRow)
    rows.push([{ kind: "volume", id: "voice" }])
    if (bugId !== "") rows.push([{ kind: "bug", id: "bug" }])
    for (var r = 0; r < recentReplies.length; r++)
      rows.push([{ kind: "reply", id: String(r), index: r }])
    rows.push([{ kind: "footer", id: "tutorial" }, { kind: "footer", id: "settings" }])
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
    } else if (dx !== 0 && keyTarget && keyTarget.kind === "volume") {
      triggerSetVolume(voiceVolume + dx * 0.05)
    } else if (dx !== 0 && keyTarget && keyTarget.kind === "tile" && keyTarget.id === "talkback") {
      stepTalkbackWindow(dx)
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
    } else if (t.kind === "model") {
      enterModelView()
    } else if (t.kind === "keys") {
      enterKeysView()
    } else if (t.kind === "tile") {
      if (t.id === "wake") triggerToggleWake()
      else if (t.id === "voice") triggerToggleVoice()
      else if (t.id === "subtitles") triggerToggleSubtitles()
      else if (t.id === "pauseMedia") triggerTogglePauseOther()
      else if (t.id === "talkback") triggerToggleTalkback()
    } else if (t.kind === "speed") {
      triggerSetSpeed(t.preset)
    } else if (t.kind === "testVoice") {
      triggerTestVoice()
    } else if (t.kind === "bug") {
      triggerOpenBugReport()
    } else if (t.kind === "reply") {
      triggerCopyReply(t.index)
    } else if (t.kind === "footer") {
      if (t.id === "tutorial") triggerOpenTutorial()
      else if (t.id === "settings") triggerOpenSettings("")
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
            running: (root.isListening || root.isWorking) && !Style.reduceMotion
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
        : (root.viewMode === "keys" ? keysView.implicitHeight : mainView.implicitHeight)

      onMoveRequested: function(dx, dy) { root.moveKey(dx, dy) }
      onActivateRequested: if (root.cursorActive) root.activateKey()
      onCloseRequested: {
        if (root.viewMode !== "main") root.enterMainView()
        else root.close()
      }
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(t) {
        if (root.viewMode !== "main") {
          if (t === "r" || t === "R") {
            if (root.foggService) root.foggService.refreshStatus()
          }
          return
        }
        if (t === "s" || t === "S") root.triggerSpeak()
        else if (t === "d" || t === "D") root.triggerDictate()
        else if (t === "m" || t === "M") root.triggerToggleVoice()
        else if (t === "w" || t === "W") root.triggerToggleWake()
        else if (t === "t" || t === "T") root.triggerToggleTalkback()
        else if (t === "k" || t === "K") root.enterKeysView()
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
              glyph: "󰌌"
              tooltip: {
                var dictSuffix = root.dictationKey !== "" ? (" · " + root.dictationKey) : ""
                return "Dictate at cursor (D" + dictSuffix + ")"
              }
              emphasized: false
              active: false
              hasCursor: root.hasKey("hero", "dictate")
              onHovered: root.pointAt("hero", "dictate")
              onClicked: root.triggerDictate()
            }

            HeroActionButton {
              glyph: root.isActivePhase ? "󰓛" : "󰍬"
              tooltip: {
                var keySuffix = root.activationKey !== "" ? (" · " + root.activationKey) : ""
                if (root.isListening) {
                  return "Send / stop listening (S" + keySuffix + ")"
                }
                if (root.isActivePhase) {
                  return (root.activePress === "deactivate" ? "Deactivate Fogg" : "Stop listening") + " (S" + keySuffix + ")"
                }
                return "Speak now (S" + keySuffix + ")"
              }
              emphasized: true
              active: root.isActivePhase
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

        // ---------- Model switcher & activation key strips ----------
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

            Row {
              id: activationLeft
              anchors.left: parent.left
              anchors.leftMargin: Style.space(10)
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(7)

              Text {
                textFormat: Text.PlainText
                text: "󰌌"
                color: activationStrip.hasCursor
                  ? Commons.Color.accent
                  : (root.activationKeys.length === 0 ? root.urgentColor : root.dimForeground)
                font.family: root.widgetFontFamily
                font.pixelSize: Style.font.icon
                anchors.verticalCenter: parent.verticalCenter
              }

              Text {
                textFormat: Text.PlainText
                text: "Activation key"
                color: root.popupForeground
                font.family: root.widgetFontFamily
                font.pixelSize: Style.font.bodySmall
                font.bold: true
                anchors.verticalCenter: parent.verticalCenter
              }
            }

            Row {
              id: activationRight
              anchors.right: parent.right
              anchors.rightMargin: Style.space(10)
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(5)

              Repeater {
                model: root.stripActivationKeys

                KeycapPill {
                  required property string modelData
                  text: modelData
                  maxTextWidth: root.stripActivationKeys.length > 1
                    ? Style.space(96)
                    : Math.max(
                        Style.space(70),
                        activationStrip.width - activationLeft.implicitWidth
                          - Style.space(root.extraActivationKeyCount > 0 ? 110 : 76)
                      )
                  highlighted: activationStrip.hasCursor
                  anchors.verticalCenter: parent.verticalCenter
                }
              }

              KeycapPill {
                visible: root.extraActivationKeyCount > 0
                text: "+" + root.extraActivationKeyCount
                muted: true
                anchors.verticalCenter: parent.verticalCenter
              }

              KeycapPill {
                visible: root.activationKeys.length === 0
                text: "Not bound"
                urgent: true
                anchors.verticalCenter: parent.verticalCenter
              }

              Text {
                textFormat: Text.PlainText
                text: "󰅂"
                color: activationStrip.hasCursor ? Commons.Color.accent : root.dimForeground
                font.family: root.widgetFontFamily
                font.pixelSize: Style.font.body
                anchors.verticalCenter: parent.verticalCenter
              }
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

          PanelSectionHeader {
            id: controlsHeader
            text: "Controls"
            foreground: root.popupForeground
            fontFamily: root.widgetFontFamily
          }

          Column {
            width: parent.width
            spacing: Style.space(8)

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
            }

            ControlTile {
              width: parent.width
              glyph: root.talkbackEnabled ? "󰊌" : "󰠢"
              title: "Talkback"
              subtitle: root.talkbackEnabled
                ? ("Listen " + root.talkbackWindowSec + "s after replies")
                : ("Off · Listen " + root.talkbackWindowSec + "s after replies")
              active: root.talkbackEnabled
              hasCursor: root.hasKey("tile", "talkback")
              showStepper: true
              stepText: root.talkbackWindowSec + "s"
              canStepDown: root.talkbackWindowSec > 1
              canStepUp: root.talkbackWindowSec < 60
              tooltipText: root.talkbackEnabled
                ? ("Disable " + root.talkbackWindowSec + "s listening window after Fogg replies (T · ←/→ adjusts)")
                : ("Listen " + root.talkbackWindowSec + "s after Fogg replies so you can talk back hands-free (T · ←/→ adjusts)")
              onHovered: root.pointAt("tile", "talkback")
              onClicked: root.triggerToggleTalkback()
              onStepDown: root.stepTalkbackWindow(-1)
              onStepUp: root.stepTalkbackWindow(1)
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

              Rectangle {
                required property var modelData
                width: parent.width
                implicitHeight: taskRowContent.implicitHeight + Style.space(12)
                radius: Style.cornerRadius > 0 ? Math.min(Style.space(8), Style.cornerRadius) : 0
                color: root.alpha(Commons.Color.accent, 0.08)
                border.width: 1
                border.color: root.alpha(Commons.Color.accent, 0.25)

                Item {
                  id: taskRowContent
                  anchors.left: parent.left
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  anchors.leftMargin: Style.space(10)
                  anchors.rightMargin: Style.space(8)
                  implicitHeight: Math.max(taskMetaCol.implicitHeight, taskStopBtn.height)

                  Column {
                    id: taskMetaCol
                    anchors.left: parent.left
                    anchors.right: taskStopBtn.left
                    anchors.rightMargin: Style.space(8)
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: Style.space(2)

                    Text {
                      width: parent.width
                      textFormat: Text.PlainText
                      text: String(modelData.label || "Task")
                      elide: Text.ElideRight
                      color: root.popupForeground
                      font.family: root.widgetFontFamily
                      font.pixelSize: Style.font.caption
                      font.bold: true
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

                  Rectangle {
                    id: taskStopBtn
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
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

        // ---------- Footer quick-action tiles ----------
        PanelSeparator {
          foreground: root.popupForeground
        }

        Row {
          id: footerRow
          width: parent.width
          spacing: Style.space(8)
          readonly property real halfWidth: (width - spacing) / 2

          FooterTile {
            width: footerRow.halfWidth
            glyph: "󰋖"
            title: "Tutorial"
            tooltip: "Start interactive voice setup tour on the Fogg orb"
            hasCursor: root.hasKey("footer", "tutorial")
            onHovered: root.pointAt("footer", "tutorial")
            onClicked: root.triggerOpenTutorial()
          }

          FooterTile {
            width: footerRow.halfWidth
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
      }

      // ================================================================
      // INLINE SUB-VIEW: ACTIVATION KEY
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
          title: "Activation key"
          subtitle: root.activationSummaryLabel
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
              text: root.activationKeys.length > 0 ? "Hyprland" : "Not bound"
              color: root.activationKeys.length > 0 ? root.dimForeground : root.urgentColor
              font.family: root.widgetFontFamily
              font.pixelSize: Style.font.caption
              font.bold: root.activationKeys.length === 0
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
            }
          }

          Rectangle {
            width: parent.width
            implicitHeight: boundKeysBody.implicitHeight + Style.space(16)
            radius: Style.cornerRadius
            color: root.activationKeys.length > 0
              ? root.alpha(root.popupForeground, 0.04)
              : root.alpha(root.urgentColor, 0.08)
            border.width: 1
            border.color: root.activationKeys.length > 0
              ? root.alpha(root.popupForeground, 0.09)
              : root.alpha(root.urgentColor, 0.35)

            Column {
              id: boundKeysBody
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.leftMargin: Style.space(10)
              anchors.rightMargin: Style.space(10)
              spacing: Style.space(8)

              // Row 1: Talk key (Fogg voice assistant)
              Item {
                width: parent.width
                implicitHeight: Math.max(talkBindLabel.implicitHeight, talkBindKeys.implicitHeight, Style.space(22))

                Row {
                  id: talkBindLabel
                  anchors.left: parent.left
                  anchors.verticalCenter: parent.verticalCenter
                  spacing: Style.space(7)

                  Text {
                    textFormat: Text.PlainText
                    text: "󰍬"
                    color: root.activationKeys.length > 0 ? Commons.Color.accent : root.urgentColor
                    font.family: root.widgetFontFamily
                    font.pixelSize: Style.font.body
                    anchors.verticalCenter: parent.verticalCenter
                  }

                  Text {
                    textFormat: Text.PlainText
                    text: "Talk"
                    color: root.popupForeground
                    font.family: root.widgetFontFamily
                    font.pixelSize: Style.font.bodySmall
                    font.bold: true
                    anchors.verticalCenter: parent.verticalCenter
                  }
                }

                Row {
                  id: talkBindKeys
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  spacing: Style.space(5)

                  KeycapPill {
                    visible: root.activationKeys.length === 0
                    text: "Not bound"
                    urgent: true
                    anchors.verticalCenter: parent.verticalCenter
                  }

                  Repeater {
                    model: root.activationKeys

                    KeycapPill {
                      required property string modelData
                      text: modelData
                      maxTextWidth: Math.max(Style.space(80), boundKeysBody.width - talkBindLabel.implicitWidth - Style.space(20))
                      anchors.verticalCenter: parent.verticalCenter
                    }
                  }
                }
              }

              Rectangle {
                width: parent.width
                height: 1
                color: root.alpha(root.popupForeground, 0.08)
              }

              // Row 2: Dictate key (plain local STT typing)
              Item {
                width: parent.width
                implicitHeight: Math.max(dictateBindLabel.implicitHeight, dictateBindKeys.implicitHeight, Style.space(22))

                Row {
                  id: dictateBindLabel
                  anchors.left: parent.left
                  anchors.verticalCenter: parent.verticalCenter
                  spacing: Style.space(7)

                  Text {
                    textFormat: Text.PlainText
                    text: "󰌌"
                    color: root.dictationKeys.length > 0 ? root.dimForeground : root.alpha(root.popupForeground, 0.35)
                    font.family: root.widgetFontFamily
                    font.pixelSize: Style.font.body
                    anchors.verticalCenter: parent.verticalCenter
                  }

                  Text {
                    textFormat: Text.PlainText
                    text: "Dictate"
                    color: root.popupForeground
                    font.family: root.widgetFontFamily
                    font.pixelSize: Style.font.bodySmall
                    font.bold: true
                    anchors.verticalCenter: parent.verticalCenter
                  }
                }

                Row {
                  id: dictateBindKeys
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  spacing: Style.space(5)

                  KeycapPill {
                    visible: root.dictationKeys.length === 0
                    text: "Not bound"
                    muted: true
                    anchors.verticalCenter: parent.verticalCenter
                  }

                  Repeater {
                    model: root.dictationKeys

                    KeycapPill {
                      required property string modelData
                      text: modelData
                      maxTextWidth: Math.max(Style.space(80), boundKeysBody.width - dictateBindLabel.implicitWidth - Style.space(20))
                      anchors.verticalCenter: parent.verticalCenter
                    }
                  }
                }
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
        width: Math.max(0, parent.width - iconPill.width - Style.space(10) - (ctile.showStepper ? stepperPill.width + Style.space(22) : 0))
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
          visible: ctile.subtitle !== ""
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

    Rectangle {
      id: stepperPill
      visible: ctile.showStepper
      z: 2
      anchors.right: parent.right
      anchors.rightMargin: Style.space(22)
      anchors.verticalCenter: parent.verticalCenter
      width: stepperRow.implicitWidth + Style.space(6)
      height: Style.space(24)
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
          height: Style.space(18)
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
          color: ctile.active ? Commons.Color.accent : root.popupForeground
          font.family: root.widgetFontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
        }

        Rectangle {
          width: Style.space(20)
          height: Style.space(18)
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
