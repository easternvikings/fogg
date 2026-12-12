// Pure state model and geometry helpers for Fogg native Omarchy lock screen
// voice unlock UI. Compatible with both Qt Quick (QML JS) and Node.js tests.

var DEFAULT_ERROR_COLOR = "#de6145"
var DEFAULT_MAX_FAILS = 5
var UNLOCK_CONFIRM_MS = 150
var SOFT_ERROR_CLEAR_MS = 2200
var TEXT_DIP_MS = 70
var TEXT_DIP_HALF_MS = 35
var WARMUP_COOLDOWN_MS = 10000

// Fixed right/left edge slot geometry: 4 * 3px bars + 3 * 3px gaps = 21px.
var SLOT_WIDTH = 21
var BAR_COUNT = 4
var BAR_WIDTH = 3
var BAR_GAP = 3
var BAR_MIN_HEIGHT = 4
var BAR_MAX_HEIGHT = 18
var BAR_WEIGHTS = [0.62, 1.0, 0.86, 0.56]

var DOT_COUNT = 4
var DOT_SIZE = 3
var DOT_GAP = 3

var GLYPH_MIC = "󰍬"
var GLYPH_MIC_OFF = "󰍭"
var GLYPH_CHECK = "✓"

var MSG_LISTENING = "Listening\u2026"
var MSG_CHECKING = "Checking\u2026"
var MSG_UNLOCKED = "Unlocked"
var MSG_MISMATCH = "Voice didn't match"
var MSG_SOFT_DEFAULT = "Didn't catch that"
var MSG_PAUSED = "Voice unlock paused \u00b7 enter password"

var VALID_STATES = [
  "idle",
  "listening",
  "checking",
  "unlocked",
  "mismatch",
  "soft_error",
  "paused"
]

// Qt.Key_* numeric constants so keyboard cancellation logic is unit-testable
// without requiring a live Qt runtime.
var QT_KEY_ESCAPE = 0x01000000
var QT_KEY_SHIFT = 0x01000020
var QT_KEY_CONTROL = 0x01000021
var QT_KEY_META = 0x01000022
var QT_KEY_ALT = 0x01000023
var QT_KEY_CAPSLOCK = 0x01000024
var QT_KEY_NUMLOCK = 0x01000025
var QT_KEY_SCROLLLOCK = 0x01000026
var QT_KEY_SUPER_L = 0x01000053
var QT_KEY_SUPER_R = 0x01000054
var QT_KEY_HYPER_L = 0x01000056
var QT_KEY_HYPER_R = 0x01000057
var QT_KEY_ALTGR = 0x01001103

var MODIFIER_KEYS = {}
MODIFIER_KEYS[QT_KEY_SHIFT] = true
MODIFIER_KEYS[QT_KEY_CONTROL] = true
MODIFIER_KEYS[QT_KEY_META] = true
MODIFIER_KEYS[QT_KEY_ALT] = true
MODIFIER_KEYS[QT_KEY_CAPSLOCK] = true
MODIFIER_KEYS[QT_KEY_NUMLOCK] = true
MODIFIER_KEYS[QT_KEY_SCROLLLOCK] = true
MODIFIER_KEYS[QT_KEY_SUPER_L] = true
MODIFIER_KEYS[QT_KEY_SUPER_R] = true
MODIFIER_KEYS[QT_KEY_HYPER_L] = true
MODIFIER_KEYS[QT_KEY_HYPER_R] = true
MODIFIER_KEYS[QT_KEY_ALTGR] = true

function clampLevel(value) {
  var n = Number(value)
  if (!isFinite(n) || n <= 0) return 0
  if (n >= 1) return 1
  return n
}

function isValidHexColor(value) {
  if (typeof value !== "string") return false
  var s = value.replace(/^\s+|\s+$/g, "")
  return /^#([0-9A-Fa-f]{3}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$/.test(s)
}

// On dark themes such as solitude, Commons.Color.lock.borderError / textError
// maps to dim grey (#565d60). Voice errors use an explicit readable accent
// (default #de6145) unless the caller overrides voiceErrorColor.
function resolveErrorColor(voiceErrorColor) {
  if (isValidHexColor(voiceErrorColor)) {
    return voiceErrorColor.replace(/^\s+|\s+$/g, "")
  }
  return DEFAULT_ERROR_COLOR
}

function isKnownState(raw) {
  for (var i = 0; i < VALID_STATES.length; i++) {
    if (VALID_STATES[i] === raw) return true
  }
  return false
}

function normalizeState(raw) {
  var s = String(raw || "").replace(/^\s+|\s+$/g, "").toLowerCase()
  return isKnownState(s) ? s : "idle"
}

function isVoiceActive(state) {
  return state === "listening" || state === "checking" || state === "unlocked"
}

// Keyboard input/Escape may cancel listening or checking, but NEVER an already-
// succeeded unlock during its 150ms confirm pulse (after PAM consumed the nonce).
function isVoiceCancellable(state) {
  return state === "listening" || state === "checking"
}

function isHardError(state) {
  return state === "mismatch"
}

function isSoftError(state) {
  return state === "soft_error"
}

function isPaused(state) {
  return state === "paused"
}

function confirmPulseMs(reduceMotion) {
  return reduceMotion ? 0 : UNLOCK_CONFIRM_MS
}

function textDipHalfMs(reduceMotion) {
  return reduceMotion ? 0 : TEXT_DIP_HALF_MS
}

function shouldWarmup(nowMs, lastWarmupMs, cooldownMs) {
  var cd = Number(cooldownMs)
  if (!isFinite(cd) || cd <= 0) cd = WARMUP_COOLDOWN_MS
  if (!isFinite(lastWarmupMs) || lastWarmupMs <= 0) return true
  var elapsed = nowMs - lastWarmupMs
  // A backward clock step should not suppress warmup indefinitely.
  if (elapsed < 0) return true
  return elapsed >= cd
}

function sanitizeSoftMessage(raw) {
  var s = String(raw || "").replace(/[\r\n\t]+/g, " ").replace(/\s+/g, " ").replace(/^\s+|\s+$/g, "")
  if (!s) return MSG_SOFT_DEFAULT
  if (s.length > 48) s = s.substr(0, 48).replace(/\s+$/, "")
  return s || MSG_SOFT_DEFAULT
}

function sanitizePausedMessage(raw) {
  var s = String(raw || "").replace(/[\r\n\t]+/g, " ").replace(/\s+/g, " ").replace(/^\s+|\s+$/g, "")
  if (!s) return MSG_PAUSED
  if (s.length > 64) s = s.substr(0, 64).replace(/\s+$/, "")
  return s || MSG_PAUSED
}

function nonNegInt(value, fallback) {
  var n = Number(value)
  if (!isFinite(n) || n < 0) return fallback
  return Math.floor(n)
}

function posInt(value, fallback) {
  var n = Number(value)
  if (!isFinite(n) || n <= 0) return fallback
  return Math.floor(n)
}

// Parse an IPC payload from `omarchy-shell lock voiceState '<json>'`.
// Supports streaming level updates `{"state":"level","level":0.42}` as well as
// full state transitions. Never surfaces spoken transcript fields.
function parseStatePayload(rawPayload, current) {
  var cur = current || {}
  var curState = normalizeState(cur.state)
  var curLevel = clampLevel(cur.level)
  var curMessage = String(cur.message || "")
  var curFails = nonNegInt(cur.fails, 0)
  var curMaxFails = posInt(cur.maxFails, DEFAULT_MAX_FAILS)

  var data = null
  if (typeof rawPayload === "string") {
    var trimmed = rawPayload.replace(/^\s+|\s+$/g, "")
    if (!trimmed) return { ok: false, error: "empty" }
    try {
      data = JSON.parse(trimmed)
    } catch (e) {
      return { ok: false, error: "invalid-json" }
    }
  } else if (rawPayload && typeof rawPayload === "object") {
    data = rawPayload
  } else {
    return { ok: false, error: "invalid-type" }
  }

  if (!data || typeof data !== "object" || Array.isArray(data)) {
    return { ok: false, error: "invalid-object" }
  }

  var rawState = String(data.state || "").replace(/^\s+|\s+$/g, "").toLowerCase()
  if (rawState === "level") {
    var lvl = clampLevel(data.level)
    return {
      ok: true,
      kind: "level",
      state: curState,
      level: curState === "listening" ? lvl : curLevel,
      message: curMessage,
      fails: curFails,
      maxFails: curMaxFails,
      shouldWake: false,
      shouldShake: false,
      shouldAutoClearSoftError: false
    }
  }

  if (!isKnownState(rawState)) {
    return { ok: false, error: "unknown-state" }
  }

  var nextMaxFails = data.maxFails !== undefined ? posInt(data.maxFails, curMaxFails) : curMaxFails
  var nextFails = data.fails !== undefined ? nonNegInt(data.fails, curFails) : curFails
  var nextState = rawState
  var nextLevel = 0
  var nextMessage = ""
  var shouldWake = false
  var shouldShake = false
  var shouldAutoClearSoftError = false

  if (nextState === "listening") {
    nextLevel = data.level !== undefined ? clampLevel(data.level) : 0
    nextMessage = ""
    shouldWake = true
  } else if (nextState === "checking") {
    nextLevel = 0
    nextMessage = ""
  } else if (nextState === "unlocked") {
    nextLevel = 0
    nextMessage = ""
    nextFails = 0
  } else if (nextState === "mismatch") {
    if (data.fails === undefined) nextFails = curFails + 1
    if (nextFails >= nextMaxFails) {
      nextState = "paused"
      nextMessage = sanitizePausedMessage(MSG_PAUSED)
      shouldShake = curState !== "paused"
      shouldWake = true
    } else {
      // Unified error message — never reveal which authentication factor failed.
      nextMessage = MSG_MISMATCH
      shouldShake = true
      shouldWake = true
    }
  } else if (nextState === "soft_error") {
    // Soft errors never count as a fail strike, never shake, and auto-clear.
    nextFails = curFails
    nextMessage = sanitizeSoftMessage(data.message)
    shouldShake = false
    shouldAutoClearSoftError = true
    shouldWake = true
  } else if (nextState === "paused") {
    if (nextFails < nextMaxFails && data.fails === undefined) nextFails = nextMaxFails
    nextMessage = sanitizePausedMessage(data.message)
    // Shake once if transitioning straight from a failed checking attempt into paused;
    // do not shake when already paused.
    shouldShake = curState === "checking"
    shouldWake = true
  } else if (nextState === "idle") {
    nextLevel = 0
    nextMessage = ""
  }

  return {
    ok: true,
    kind: "state",
    state: nextState,
    level: nextLevel,
    message: nextMessage,
    fails: nextFails,
    maxFails: nextMaxFails,
    shouldWake: shouldWake,
    shouldShake: shouldShake,
    shouldAutoClearSoftError: shouldAutoClearSoftError
  }
}

// Per-bar height for the 4-bar 21px waveform slot.
function barHeight(index, level, phase) {
  var idx = Math.max(0, Math.min(BAR_COUNT - 1, Math.floor(Number(index) || 0)))
  var lvl = clampLevel(level)
  var ph = Number(phase)
  if (!isFinite(ph)) ph = 0
  var weight = BAR_WEIGHTS[idx]
  // Gentle ambient ripple when armed at silence; lively voice-driven bars when speaking.
  var wave = 0.5 + 0.5 * Math.sin(ph + idx * 1.15)
  var idleSpan = 2.0 * weight * wave
  var activeSpan = (BAR_MAX_HEIGHT - BAR_MIN_HEIGHT) * lvl * (0.48 + 0.52 * weight * (0.65 + 0.35 * wave))
  var h = BAR_MIN_HEIGHT + Math.max(idleSpan, activeSpan)
  if (h < BAR_MIN_HEIGHT) h = BAR_MIN_HEIGHT
  if (h > BAR_MAX_HEIGHT) h = BAR_MAX_HEIGHT
  return Math.round(h)
}

function barHeights(level, phase) {
  var out = []
  for (var i = 0; i < BAR_COUNT; i++) {
    out.push(barHeight(i, level, phase))
  }
  return out
}

// Subtle traveling pulse opacity for the 4 checking dots.
function checkDotOpacity(index, phase, reduceMotion) {
  if (reduceMotion) return 0.72
  var idx = Math.max(0, Math.min(DOT_COUNT - 1, Math.floor(Number(index) || 0)))
  var ph = Number(phase)
  if (!isFinite(ph)) ph = 0
  var dist = Math.abs(((ph - idx) % DOT_COUNT + DOT_COUNT) % DOT_COUNT)
  if (dist > DOT_COUNT / 2) dist = DOT_COUNT - dist
  var intensity = Math.max(0, 1 - dist * 0.65)
  return 0.28 + 0.72 * intensity
}

function slotModeForState(state) {
  if (state === "listening") return "bars"
  if (state === "checking") return "dots"
  return "glyph"
}

function glyphForState(state) {
  if (state === "unlocked") return GLYPH_CHECK
  if (state === "paused") return GLYPH_MIC_OFF
  if (state === "listening" || state === "checking") return ""
  return GLYPH_MIC
}

// Symmetric reserve applied to BOTH sides of passwordInput so centered dots and
// labels never drift off-center or overlap either edge indicator.
function computeIndicatorReserve(fingerprintConfigured, fingerprintWidth, voiceConfigured, voiceSlotWidth) {
  var fpW = fingerprintConfigured ? Math.max(0, Number(fingerprintWidth) || 0) : 0
  var vW = voiceConfigured ? Math.max(SLOT_WIDTH, Number(voiceSlotWidth) || SLOT_WIDTH) : 0
  var maxW = Math.max(fpW, vW)
  return maxW > 0 ? Math.round(maxW + 12) : 0
}

// Single-indicator mode pins the active indicator on the right edge; when both
// fingerprint and voice are enrolled, fingerprint stays right and voice sits
// symmetrically on the left edge.
function voiceIndicatorSide(fingerprintConfigured, voiceConfigured) {
  if (!voiceConfigured) return "none"
  return fingerprintConfigured ? "left" : "right"
}

// Crisp 70ms dip applies when transitioning between "Listening…" and "Checking…"
// (both non-italic Commons.Color.lock.text) to avoid cross-fading monospace text,
// while error/unlock transitions stay instant on frame 0.
function shouldDipText(prevText, nextText) {
  var a = String(prevText || "")
  var b = String(nextText || "")
  if (!a || !b || a === b) return false
  return (a === MSG_LISTENING && b === MSG_CHECKING) || (a === MSG_CHECKING && b === MSG_LISTENING)
}

// Pressing Escape or typing any printable character cancels active voice auth.
// Bare modifier keys (including Left Alt, Fogg's hold-to-talk key!) must NOT cancel.
function shouldCancelVoiceOnKey(key, text) {
  var k = Number(key)
  if (k === QT_KEY_ESCAPE) return true
  if (MODIFIER_KEYS[k]) return false
  var s = String(text || "")
  if (s.length === 0) return false
  return s.charCodeAt(0) >= 32
}

// Pure LockView pill view-model. Keeps all visual state decisions testable and
// guarantees privacy (spoken text can never enter the prompt).
function resolvePillState(opts) {
  var o = opts || {}
  var authPwd = !!o.authenticatingPassword
  var hasPwd = !!o.hasPasswordText
  var pwdFailure = String(o.failureMessage || "")
  var placeholder = String(o.placeholderText || "Enter password")
  var checkingLabel = String(o.checkingText || MSG_CHECKING)
  var voiceCfg = !!o.voiceConfigured
  var vState = voiceCfg ? normalizeState(o.voiceState) : "idle"
  var vMsg = String(o.voiceMessage || "")

  var showPausedNotice = voiceCfg && vState === "paused"
  var pausedNoticeText = showPausedNotice ? sanitizePausedMessage(vMsg) : ""

  if (authPwd) {
    return {
      promptText: checkingLabel,
      promptTone: "text",
      promptItalic: false,
      borderTone: "active",
      listeningBorderActive: false,
      showCursor: false,
      showPausedNotice: showPausedNotice,
      pausedNoticeText: pausedNoticeText
    }
  }

  if (hasPwd) {
    return {
      promptText: "",
      promptTone: "placeholder",
      promptItalic: false,
      borderTone: pwdFailure.length > 0 ? "error" : "active",
      listeningBorderActive: false,
      showCursor: pwdFailure.length === 0,
      showPausedNotice: showPausedNotice,
      pausedNoticeText: pausedNoticeText
    }
  }

  if (pwdFailure.length > 0) {
    return {
      promptText: pwdFailure,
      promptTone: "error",
      promptItalic: true,
      borderTone: "error",
      listeningBorderActive: false,
      showCursor: false,
      showPausedNotice: showPausedNotice,
      pausedNoticeText: pausedNoticeText
    }
  }

  if (vState === "listening") {
    return {
      promptText: MSG_LISTENING,
      promptTone: "text",
      promptItalic: false,
      borderTone: "active",
      listeningBorderActive: true,
      showCursor: false,
      showPausedNotice: false,
      pausedNoticeText: ""
    }
  }

  if (vState === "checking") {
    return {
      promptText: MSG_CHECKING,
      promptTone: "text",
      promptItalic: false,
      borderTone: "active",
      listeningBorderActive: false,
      showCursor: false,
      showPausedNotice: false,
      pausedNoticeText: ""
    }
  }

  if (vState === "unlocked") {
    return {
      promptText: MSG_UNLOCKED,
      promptTone: "text",
      promptItalic: false,
      borderTone: "active",
      listeningBorderActive: false,
      showCursor: false,
      showPausedNotice: false,
      pausedNoticeText: ""
    }
  }

  if (vState === "mismatch") {
    return {
      promptText: MSG_MISMATCH,
      promptTone: "voiceError",
      promptItalic: true,
      borderTone: "voiceError",
      listeningBorderActive: false,
      showCursor: false,
      showPausedNotice: false,
      pausedNoticeText: ""
    }
  }

  if (vState === "soft_error") {
    return {
      promptText: sanitizeSoftMessage(vMsg),
      promptTone: "placeholder",
      promptItalic: false,
      borderTone: "active",
      listeningBorderActive: false,
      showCursor: true,
      showPausedNotice: false,
      pausedNoticeText: ""
    }
  }

  // Idle or paused: pill border and placeholder stay normal so keyboard entry feels invited.
  return {
    promptText: placeholder,
    promptTone: "placeholder",
    promptItalic: false,
    borderTone: "active",
    listeningBorderActive: false,
    showCursor: true,
    showPausedNotice: showPausedNotice,
    pausedNoticeText: pausedNoticeText
  }
}

if (typeof module !== "undefined") {
  module.exports = {
    DEFAULT_ERROR_COLOR: DEFAULT_ERROR_COLOR,
    DEFAULT_MAX_FAILS: DEFAULT_MAX_FAILS,
    UNLOCK_CONFIRM_MS: UNLOCK_CONFIRM_MS,
    SOFT_ERROR_CLEAR_MS: SOFT_ERROR_CLEAR_MS,
    TEXT_DIP_MS: TEXT_DIP_MS,
    TEXT_DIP_HALF_MS: TEXT_DIP_HALF_MS,
    WARMUP_COOLDOWN_MS: WARMUP_COOLDOWN_MS,
    SLOT_WIDTH: SLOT_WIDTH,
    BAR_COUNT: BAR_COUNT,
    BAR_WIDTH: BAR_WIDTH,
    BAR_GAP: BAR_GAP,
    BAR_MIN_HEIGHT: BAR_MIN_HEIGHT,
    BAR_MAX_HEIGHT: BAR_MAX_HEIGHT,
    BAR_WEIGHTS: BAR_WEIGHTS,
    DOT_COUNT: DOT_COUNT,
    DOT_SIZE: DOT_SIZE,
    DOT_GAP: DOT_GAP,
    GLYPH_MIC: GLYPH_MIC,
    GLYPH_MIC_OFF: GLYPH_MIC_OFF,
    GLYPH_CHECK: GLYPH_CHECK,
    MSG_LISTENING: MSG_LISTENING,
    MSG_CHECKING: MSG_CHECKING,
    MSG_UNLOCKED: MSG_UNLOCKED,
    MSG_MISMATCH: MSG_MISMATCH,
    MSG_SOFT_DEFAULT: MSG_SOFT_DEFAULT,
    MSG_PAUSED: MSG_PAUSED,
    VALID_STATES: VALID_STATES,
    QT_KEY_ESCAPE: QT_KEY_ESCAPE,
    QT_KEY_ALT: QT_KEY_ALT,
    QT_KEY_SHIFT: QT_KEY_SHIFT,
    QT_KEY_CONTROL: QT_KEY_CONTROL,
    QT_KEY_META: QT_KEY_META,
    QT_KEY_SUPER_L: QT_KEY_SUPER_L,
    clampLevel: clampLevel,
    isValidHexColor: isValidHexColor,
    resolveErrorColor: resolveErrorColor,
    isKnownState: isKnownState,
    normalizeState: normalizeState,
    isVoiceActive: isVoiceActive,
    isVoiceCancellable: isVoiceCancellable,
    isHardError: isHardError,
    isSoftError: isSoftError,
    isPaused: isPaused,
    confirmPulseMs: confirmPulseMs,
    textDipHalfMs: textDipHalfMs,
    shouldWarmup: shouldWarmup,
    sanitizeSoftMessage: sanitizeSoftMessage,
    sanitizePausedMessage: sanitizePausedMessage,
    parseStatePayload: parseStatePayload,
    barHeight: barHeight,
    barHeights: barHeights,
    checkDotOpacity: checkDotOpacity,
    slotModeForState: slotModeForState,
    glyphForState: glyphForState,
    computeIndicatorReserve: computeIndicatorReserve,
    voiceIndicatorSide: voiceIndicatorSide,
    shouldDipText: shouldDipText,
    shouldCancelVoiceOnKey: shouldCancelVoiceOnKey,
    resolvePillState: resolvePillState
  }
}
