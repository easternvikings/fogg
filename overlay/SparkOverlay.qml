// The fogg overlay: a spark near the bottom of the screen while fogg listens
// and thinks, with a line of text above it for what was heard, what was done,
// or the answer.
//
// It draws only what it is told. `fogg` sends one JSON object per line to
// $XDG_RUNTIME_DIR/fogg/overlay.sock:
//
//   {"state": "listening", "style": {"size": 180, "colors": ["#..", ...]}}
//   {"state": "listening", "text": "an answer", "kind": "answer", "hold": 15000}
//       with "clear": 9000, the text goes after that long and the spark stays
//       (omit "clear" or pass 0 to keep the text visible until fogg hides)
//       with "followup": true, "followup_ms": 60000, "followup_total_ms": 60000,
//       night falls across the spark as the follow-up window runs out
//   {"state": "partial", "text": "live transcript as you speak"}
//       updates the caption while listening, without resetting timers or carried text
//   {"state": "latched", "latched": true}
//       marks the current listening session as tap-latched hands-free
//   {"state": "streaming", "text": "partial reply as model writes it", "heard": "..."}
//       streams reply words live above the spark while thinking/before TTS starts
//   {"state": "thinking", "text": "what was heard"}
//   {"state": "thinking", "text": "Checking disk space", "kind": "command", "heard": "check disk"}
//       with "kind": "command", shows the running command in place of the transcript and cascades Matrix-green rain around the orb
//   {"state": "done", "text": "Searching · weather", "hold": 1300}
//   {"state": "done", "text": "42 kilometres.", "kind": "answer", "hold": 4000}
//       with "quiet": true, without the burst of light: nothing was done
//   {"state": "error", "text": "voxtype is not running", "hold": 2600}
//   {"state": "speaking", "text": "what is being said", "hold": 9000}
//       a voice is playing, or a program has a line to show (`fogg speak`,
//       `fogg show`): the spark is lit and moves with the levels sent with it.
//       With "said": 0, the text is dim and lights up as far as it is said.
//   {"state": "idle"}
//   {"state": "level", "rms": 0.04}     the voice level; changes nothing else
//   {"state": "level", "level": 0.6}    the same, already scaled 0 to 1: the
//                                       level of a recording, not of this room
//   {"state": "level", "level": 0.6, "said": 42}   and how many characters of
//                                       the text have been said
//
// Any of them but "thinking" may carry "heard": what the user said, kept small
// above the text, so that an odd answer is seen to come from a word misheard.
//
// The orb walkthrough sends "tour" with its messages, or by itself as
// {"state": "tour", "tour": {...}}: the step for the dots, and on the soundcheck
// step the gear to test and which is next (drawn by Soundcheck.qml):
//
//   "tour": {"active": true, "index": 1, "total": 6,
//            "soundcheck": {"mic": "ok", "speaker": "idle", "target": "speaker"}}
//
// A click on the microphone or the speaker runs `fogg tutorial cmd test_mic`
// (or test_speaker), and the tour answers with the gear's new state.
//
// Plain dictation (words typed at the cursor, no model) says so with
// "mode": "dictate" on every message that starts or moves its turn:
//
//   {"state": "listening", "mode": "dictate"}
//   {"state": "partial", "mode": "dictate", "text": "words so far"}
//   {"state": "done", "mode": "dictate", "text": "words so far", "hold": 750}
//
// The spark is then fogg's own with the colour taken out of it, so the two keys
// are told apart at a glance. A message without the mode is fogg's.
//
// With the talk key the voice level comes straight from voxtype's recorder
// (voxtype-audio-bridge); after the wake word, and in dictation, fogg sends it.

import QtQuick
import Quickshell
import Quickshell.Hyprland
import Quickshell.Io
import Quickshell.Wayland

Item {
    id: root

    // Executable path injected by Service.qml when hosted inside omarchy-shell,
    // or passed via FOGG_BIN by standalone `fogg overlay`.
    property string foggBin: Quickshell.env("FOGG_BIN") || "fogg"
    signal tasksChanged(int count)
    signal taskProgressChanged(int count, string label, string progress, int elapsedSec, string mode)
    // Ensure runDir exists and clear a stale socket first, and never bind one that a
    // live overlay still answers on: Quickshell's SocketServer deletes whatever is at
    // its path, which would leave that overlay frozen on what it was showing.
    property bool prepareSocket: false
    property bool socketReady: !prepareSocket
    // Running by itself (shell.qml), with nothing else to do when the socket is taken.
    property bool standalone: false

    property string phase: "idle"   // idle | listening | speaking | thinking | done | error
    property string caption: ""
    property string fullCaption: "" // full untruncated text to copy when caption is display-trimmed
    property string kind: ""        // heard | command | action | answer | error
    property double thinkingStartedAt: 0
    property int thinkingElapsedSec: 0
    property bool quietNotice: false // true for quiet status notices (e.g. Cancelled, Heard nothing)
    property string said: ""        // what the user said, kept above the caption
    // Whose turn it is: "fogg", or "dictate" for words typed straight at the cursor.
    // It outlives the turn until the spark is off the screen, so a dictation never
    // goes out in fogg's colours.
    property string mode: "fogg"
    readonly property bool isDictate: mode === "dictate"
    readonly property color ice: "#d6e8ff"   // dictation's one colour, as in spark.frag
    readonly property color core: "#f7f4ff"  // the orb's bright centre, for the loading bar
    readonly property bool isCommand: caption.length > 0 && (phase !== "idle" || fadingOut)
                                      && phase !== "error" && !quietNotice && !isDictate
                                      && (kind === "command" || kind === "action")
    readonly property bool runningCommand: isCommand && kind === "command"
    readonly property bool matrixActive: isCommand && (phase === "thinking" || phase === "done")
    readonly property string commandDisplayText: formatCommand(caption)
    property string matrixCommand: ""
    onMatrixActiveChanged: {
        if (matrixActive && commandDisplayText.length > 0)
            matrixCommand = commandDisplayText;
    }
    onCommandDisplayTextChanged: {
        if (matrixActive && commandDisplayText.length > 0)
            matrixCommand = commandDisplayText;
    }
    property int spoken: -1         // characters of the caption said aloud so far; -1: not kept
    property bool followup: false   // follow-up listening window active (no wake word needed)
    property bool confirm: false    // awaiting spoken "yes" confirmation for a risky action
    property bool latched: false    // tap-latched hands-free recording active
    property bool nativeLevels: false // true when fogg streams mic RMS directly (no voxtype bridge needed)
    property real followupTotalMs: 0
    property real followupRemainingMs: 0
    property double followupEndAt: 0
    property bool followupPaused: false
    readonly property bool followupActive: phase === "listening" && followup && !followupPaused && followupRemainingMs > 0
    // The wait is running: the window is open and nobody is talking.
    readonly property bool followupCounting: phase === "listening" && followup && !followupPaused
    readonly property real followupProgress: followupTotalMs > 0
                                             ? Math.max(0, Math.min(1, followupRemainingMs / followupTotalMs))
                                             : 0
    // The last moments, when the light that is left gathers.
    readonly property real followupEndMs: Math.min(2000, Math.max(1200, followupTotalMs * 0.3))
    readonly property bool followupEnding: followupActive && followupRemainingMs <= followupEndMs
    property real heard: 0          // latest level from the recorder, 0..1
    property real quiet: 0.02       // the microphone's noise floor, learned
    property real loud: 0.12        // and its level for speech
    property real level: 0          // the same, smoothed
    property bool fadingOut: false      // true during quiet timeout fade-out
    property real fadeOut: 0            // 0 solid -> 1 invisible (driven at 60fps in FrameAnimation)
    readonly property real fadeAlpha: {
        const t = Math.max(0, Math.min(1, fadeOut));
        return 1 - (t * t * (3 - 2 * t));
    }
    property real presence: (phase === "idle" && !fadingOut) ? 0 : 1
    Behavior on presence {
        NumberAnimation { duration: 180; easing.type: Easing.OutCubic }
    }

    property bool copiedFeedback: false
    property string bugId: ""       // non-empty when a recent bug/timeout report can be opened in 1 click
    property bool voiceMuted: false // true when Fogg's spoken voice is muted
    property bool voiceStateKnown: false
    property bool hideDeferred: false
    property bool clearDeferred: false

    // Live inline progress bar inside the bubble (e.g. background Kokoro voice install).
    property bool progressVisible: false
    property real progressValue: 0
    property string progressLabel: ""
    property bool progressDone: false

    // Minimal visual step dots inside the bubble during the orb walkthrough.
    property bool tourActive: false
    property int tourIndex: 0
    property int tourTotal: 0

    // The walkthrough's soundcheck: a microphone and a speaker to click and test.
    property bool gearVisible: false
    property string gearMic: "idle"      // idle | testing | ok | fail
    property string gearSpeaker: "idle"
    property string gearTarget: ""       // mic | speaker: where the arrow points

    // Look, sent by fogg from the [overlay] section of its config.
    property real orbSize: 180
    property real bottomGap: 56
    property var palette: ["#2fd5ff", "#7a5cff", "#ff4d9d", "#ffb347"]
    property real sensitivity: 1.0

    // The runtime directory of the install that launched this overlay. `fogg overlay`
    // passes it in FOGG_RUNTIME_DIR, so one run from a checkout binds the dev sandbox's
    // socket and can never take the live one from under the installed overlay.
    readonly property string runDir: Quickshell.env("FOGG_RUNTIME_DIR")
                                     || ((Quickshell.env("XDG_RUNTIME_DIR") || "/tmp") + "/fogg")

    // Dynamically bind Escape (and Alt+Escape while holding Alt push-to-talk)
    // only while Fogg is active on screen, so Escape stays untouched in apps.
    readonly property bool hasHyprland: Quickshell.env("HYPRLAND_INSTANCE_SIGNATURE") !== ""
    readonly property string escapeOwner: Date.now().toString() + "-" + Math.random().toString(36).slice(2)
    readonly property string escapeShortcutName: "close-" + Qt.md5(root.runDir).slice(0, 8)
    readonly property string escapeGlobalTarget: "fogg:" + escapeShortcutName
    readonly property bool escapeArmed: root.socketReady && root.phase !== "idle"
    property bool escapeSyncKnown: false
    property bool escapeSyncApplied: false
    property bool escapeSyncTarget: false
    property bool escapeForcePending: false

    function escapeLua(enable, closing) {
        const owner = JSON.stringify(root.escapeOwner);
        const target = JSON.stringify(root.escapeGlobalTarget);
        if (closing) {
            return "_G.__fogg_esc = _G.__fogg_esc or { kbs = {}, closed = {} }; "
                + "local st = _G.__fogg_esc; "
                + "st.closed[" + owner + "] = true; "
                + "if st.owner == " + owner + " then "
                + "st.armed = false; "
                + "for _, kb in pairs(st.kbs) do "
                + "if kb ~= nil and tostring(kb) ~= 'HL.Keybind(expired)' then kb:set_enabled(false) end "
                + "end end";
        }
        if (!enable) {
            return "local st = _G.__fogg_esc; "
                + "if not st or st.owner ~= " + owner + " then return end; "
                + "st.armed = false; "
                + "for _, kb in pairs(st.kbs) do "
                + "if kb ~= nil and tostring(kb) ~= 'HL.Keybind(expired)' then kb:set_enabled(false) end "
                + "end";
        }
        return "_G.__fogg_esc = _G.__fogg_esc or { kbs = {}, closed = {} }; "
            + "local st = _G.__fogg_esc; "
            + "if st.closed[" + owner + "] then return end; "
            + "local function alive(kb) return kb ~= nil and tostring(kb) ~= 'HL.Keybind(expired)' end; "
            + "local function disable() "
            + "st.armed = false; "
            + "for _, kb in pairs(st.kbs) do if alive(kb) then kb:set_enabled(false) end end "
            + "end; "
            + "st.owner = " + owner + "; "
            + "st.target = " + target + "; "
            + "st.armed = true; "
            + "if not st.hooked then "
            + "st.hooked = true; "
            + "hl.on('layer.closed', function(layer) "
            + "if layer and layer.namespace == 'fogg' then disable() end "
            + "end) end; "
            + "local active = (st.typing or 0) <= 0; "
            + "for _, key in ipairs({'ESCAPE', 'ALT + ESCAPE'}) do "
            + "if not alive(st.kbs[key]) then "
            + "st.kbs[key] = hl.bind(key, function() "
            + "disable(); "
            + "if st.target then hl.dispatch(hl.dsp.global(st.target)) end "
            + "end) end; "
            + "st.kbs[key]:set_enabled(active) end";
    }

    function syncEscapeBind(force) {
        if (!root.hasHyprland)
            return;
        const want = root.escapeArmed;
        if (force)
            escapeSyncKnown = false;
        if (escapeBindProc.running) {
            if (force)
                escapeForcePending = true;
            return;
        }
        if (escapeSyncKnown && escapeSyncApplied === want)
            return;
        if (!escapeSyncKnown && !want) {
            escapeSyncKnown = true;
            escapeSyncApplied = false;
            return;
        }
        escapeSyncTarget = want;
        escapeBindProc.command = ["hyprctl", "eval", escapeLua(want, false)];
        escapeBindProc.running = true;
    }

    function dismissByEscape() {
        // The Hyprland bind already disabled itself synchronously on keypress.
        escapeSyncKnown = true;
        escapeSyncApplied = false;
        if (phase === "idle" && !fadingOut)
            return;
        handle('{"state":"idle","reason":"cancel"}');
        const bin = foggBin && foggBin.length > 0 ? foggBin : "fogg";
        Quickshell.execDetached([bin, "cancel"]);
    }

    onEscapeArmedChanged: syncEscapeBind(false)

    Component.onDestruction: {
        if (root.hasHyprland && (escapeSyncApplied || escapeBindProc.running))
            Quickshell.execDetached(["hyprctl", "eval", escapeLua(false, true)]);
    }

    // Room noise differs from desk to desk and hour to hour, so measure
    // against what this microphone has been giving: the floor drops fast to
    // the quietest level and creeps back up, the ceiling follows the loudest
    // speech.
    function feed(rms) {
        if (typeof rms !== "number" || rms <= 0)
            return;
        quiet += (rms - quiet) * (rms < quiet ? 0.25 : 0.002);
        loud = Math.max(loud * 0.9997, rms, quiet * 3.5);
        const gate = quiet * 1.6;
        const v = (rms - gate) / Math.max(loud - gate, 0.001);
        heard = Math.min(1, Math.pow(Math.max(0, v), 0.75) * sensitivity);
    }

    // The orb's palette as one left-to-right gradient, sampled at t in 0..1.
    function paletteAt(t) {
        const cs = [spark.c1, spark.c2, spark.c3, spark.c4];
        const x = Math.max(0, Math.min(1, t)) * 3;
        const i = Math.min(2, Math.floor(x));
        const a = cs[i], b = cs[i + 1], f = x - i;
        return Qt.rgba(a.r + (b.r - a.r) * f, a.g + (b.g - a.g) * f, a.b + (b.b - a.b) * f, 1);
    }

    function plain(t) {
        return t.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/\n/g, "<br>");
    }

    // The caption with what has been said aloud lit, up to the end of the
    // word being said, and the rest waiting.
    function lit(t, n) {
        let i = Math.max(0, Math.min(t.length, n));
        while (i > 0 && i < t.length && !/\s/.test(t[i]))
            i++;
        return '<font color="#ffffff">' + plain(t.slice(0, i)) + '</font>'
             + '<font color="#878aa0">' + plain(t.slice(i)) + '</font>';
    }

    function formatElapsed(sec) {
        const s = Math.max(0, Math.floor(Number(sec) || 0));
        if (s < 60)
            return s + "s";
        const m = Math.floor(s / 60);
        const r = s % 60;
        return m + "m " + (r < 10 ? "0" : "") + r + "s";
    }

    function formatCommand(t) {
        if (typeof t !== "string")
            return "";
        let s = t.trim();
        if (s.startsWith("Running: "))
            s = s.slice(9).trim();
        else if (s.startsWith("Terminal · "))
            s = s.slice(11).trim();
        s = s.replace(/\s*\(\d+s\)$/, "").trim();
        return s;
    }

    function copyText(text) {
        if (typeof text !== "string" || text.length === 0)
            return;
        Quickshell.execDetached([
            "sh", "-c", 'printf "%s" "$1" | wl-copy >/dev/null 2>&1', "fogg-copy", text
        ]);
        copiedFeedback = true;
        copiedTimer.restart();
        copyPulseAnim.restart();
        copyFlashAnim.restart();
        if (hideTimer.running) {
            hideTimer.interval = Math.max(hideTimer.interval, 1500);
            hideTimer.restart();
        }
        if (clearTimer.running) {
            clearTimer.interval = Math.max(clearTimer.interval, 1500);
            clearTimer.restart();
        }
    }

    function openBugReport() {
        const bin = foggBin && foggBin.length > 0 ? foggBin : "fogg";
        if (bugId.length > 0)
            Quickshell.execDetached([bin, "bug", "open", "--bug", bugId]);
        else
            Quickshell.execDetached([bin, "bug", "open"]);
    }

    function openSettings() {
        const bin = foggBin && foggBin.length > 0 ? foggBin : "fogg";
        Quickshell.execDetached([bin, "settings"]);
    }

    function applyProgress(p) {
        if (!p || p === false || p.visible === false || p.done === true
                || (typeof p.value === "number" && isFinite(p.value) && p.value >= 1)) {
            progressVisible = false;
            progressDone = false;
            progressValue = 0;
            progressLabel = "";
            return;
        }
        if (typeof p === "object") {
            progressVisible = true;
            if (typeof p.value === "number" && isFinite(p.value))
                progressValue = Math.max(0, Math.min(1, p.value));
            if (typeof p.label === "string")
                progressLabel = p.label;
            progressDone = false;
        }
    }

    function applyTour(t) {
        if (!t || t === false || t.active === false) {
            tourActive = false;
            tourIndex = 0;
            tourTotal = 0;
            applyGear(null);
            return;
        }
        if (typeof t === "object") {
            const total = typeof t.total === "number" ? Math.max(0, Math.floor(t.total)) : 0;
            const idx = typeof t.index === "number" ? Math.max(0, Math.floor(t.index)) : 0;
            tourActive = true;
            tourTotal = total;
            tourIndex = idx;
            applyGear(t.soundcheck);
        }
    }

    function applyGear(g) {
        const status = s => (s === "testing" || s === "ok" || s === "fail") ? s : "idle";
        gearVisible = Boolean(g) && typeof g === "object";
        gearMic = gearVisible ? status(g.mic) : "idle";
        gearSpeaker = gearVisible ? status(g.speaker) : "idle";
        gearTarget = gearVisible && (g.target === "mic" || g.target === "speaker") ? g.target : "";
    }

    // A click on the walkthrough, sent to the tour that is running.
    function tourCommand(cmd) {
        const bin = foggBin && foggBin.length > 0 ? foggBin : "fogg";
        Quickshell.execDetached([bin, "tutorial", "cmd", cmd]);
    }

    // Take the mode from a message. One that starts or moves a turn (`turn`)
    // sets the mode; one that only adds to it (partial, latched) leaves it.
    function adopt(m, turn) {
        if (turn)
            mode = m.mode === "dictate" ? "dictate" : "fogg";
    }

    onCaptionChanged: {
        if (!editPointer.active)
            selectableEdit.deselect();
        if (!bubble.holdOpen)
            captionFlick.contentY = 0;
    }

    function beginFadeOut() {
        if (phase === "idle" && !fadingOut)
            return;
        hideTimer.stop();
        stuckTimer.stop();
        clearTimer.stop();
        hideDeferred = false;
        clearDeferred = false;
        followup = false;
        followupPaused = false;
        followupTotalMs = 0;
        followupRemainingMs = 0;
        followupEndAt = 0;
        confirm = false;
        latched = false;
        nativeLevels = false;
        thinkingStartedAt = 0;
        thinkingElapsedSec = 0;
        bugId = "";
        progressVisible = false;
        tourActive = false;
        tourIndex = 0;
        tourTotal = 0;
        gearVisible = false;
        copiedFeedback = false;
        copiedTimer.stop();
        copyPulseAnim.stop();
        copyFlashAnim.stop();
        bubble.scale = 1.0;
        copyFlash.opacity = 0;
        fadeOut = 0;
        fadingOut = true;
        phase = "idle";
    }

    function handle(line) {
        let m;
        try {
            m = JSON.parse(line);
        } catch (e) {
            return false;
        }
        if (!m)
            return false;
        const close = Boolean(m.close);
        if (!m.state || m.state === "ping")
            return close;
        if (m.state === "progress") {
            applyProgress(m.progress !== undefined ? m.progress : m);
            return close;
        }
        if (m.state === "tour") {
            applyTour(m.tour !== undefined ? m.tour : m);
            if (m.progress !== undefined)
                applyProgress(m.progress);
            return close;
        }
        if (m.state === "tasks_changed") {
            const cnt = typeof m.count === "number" ? m.count : 0;
            tasksChanged(cnt);
            taskProgressChanged(
                cnt,
                typeof m.label === "string" ? m.label : "",
                typeof m.progress === "string" ? m.progress : "",
                typeof m.elapsed_s === "number" ? Math.max(0, Math.floor(m.elapsed_s)) : 0,
                typeof m.mode === "string" ? m.mode : ""
            );
            return close;
        }
        if (m.state === "partial") {
            if (phase === "listening" && typeof m.text === "string") {
                if (m.text.length > 0) {
                    clearTimer.stop();
                    if (kind === "answer" && caption.length > 0)
                        said = caption;
                    else if (kind !== "heard")
                        said = "";
                    if (followup)
                        followupPaused = true;
                }
                quietNotice = false;
                caption = m.text;
                fullCaption = (typeof m.full_text === "string" && m.full_text.length > 0) ? m.full_text : "";
                kind = m.text ? "heard" : "";
                adopt(m, false);
            }
            return close;
        }
        if (m.state === "latched") {
            if (phase === "listening") {
                latched = Boolean(m.latched);
                adopt(m, false);
            }
            return close;
        }
        if (m.state === "streaming") {
            if (typeof m.text === "string" && m.text.length > 0 && phase !== "speaking") {
                const wasIdleStream = phase === "idle";
                adopt(m, true);
                hideTimer.stop();
                clearTimer.stop();
                fadingOut = false;
                fadeOut = 0;
                if (wasIdleStream) {
                    spark.wane = 0;
                    spark.dusk = 0;
                    spark.countdownFade = 0;
                }
                followup = false;
                followupPaused = false;
                latched = false;
                quietNotice = false;
                if (typeof m.heard === "string")
                    said = m.heard;
                caption = m.text;
                fullCaption = (typeof m.full_text === "string" && m.full_text.length > 0) ? m.full_text : "";
                kind = "answer";
                if (phase === "idle" || phase === "listening" || phase === "done")
                    phase = "thinking";
                stuckTimer.interval = 3 * 60 * 1000;
                stuckTimer.restart();
            }
            return close;
        }
        if (m.state === "level") {
            if (typeof m.level === "number") {
                heard = Math.max(0, Math.min(1, m.level));
                // Keep the speaking watchdog alive while playback heartbeats arrive.
                if (phase === "speaking" && stuckTimer.running)
                    stuckTimer.restart();
            } else {
                feed(m.rms);
            }
            if (typeof m.text === "string" && phase === "speaking") {
                caption = m.text;
                fullCaption = (typeof m.full_text === "string" && m.full_text.length > 0) ? m.full_text : "";
            }
            if (typeof m.said === "number" && phase === "speaking")
                spoken = m.said;
            return close;
        }
        const s = m.style;
        if (s) {
            if (s.size > 0) orbSize = s.size;
            if (s.bottom >= 0) bottomGap = s.bottom;
            if (s.sensitivity > 0) sensitivity = s.sensitivity;
            if (s.colors && s.colors.length === 4) palette = s.colors;
            if (typeof s.voice_muted === "boolean") {
                voiceMuted = s.voice_muted;
                voiceStateKnown = true;
            }
        }
        if (typeof m.voice_muted === "boolean") {
            voiceMuted = m.voice_muted;
            voiceStateKnown = true;
        }
        const prevCaption = caption;
        const wasIdle = phase === "idle";
        const wasPhase = phase;
        const wasFollowup = followup;
        hideTimer.stop();
        stuckTimer.stop();
        clearTimer.stop();
        hideDeferred = false;
        clearDeferred = false;
        followup = false;
        confirm = Boolean(m.confirm);
        latched = false;
        nativeLevels = false;
        quietNotice = Boolean(m.quiet);
        bugId = (m.state !== "idle" && typeof m.bug_id === "string") ? m.bug_id : "";
        followupPaused = false;
        followupTotalMs = 0;
        followupRemainingMs = 0;
        followupEndAt = 0;
        if (m.state !== "idle") {
            // Before the phase changes, so a spark that is only now appearing
            // comes up in its own look. Going idle keeps the mode for the fade.
            adopt(m, true);
            said = m.state !== "thinking" && typeof m.heard === "string" && m.heard !== (m.text || "") ? m.heard : "";
            fullCaption = (typeof m.full_text === "string" && m.full_text.length > 0) ? m.full_text : "";
            if (m.progress !== undefined)
                applyProgress(m.progress);
            else if (m.state !== "speaking")
                progressVisible = false;
            if (m.tour !== undefined)
                applyTour(m.tour);
            else
                applyTour(false);
        } else {
            progressVisible = false;
            applyTour(false);
        }
        spoken = m.state === "speaking" && typeof m.said === "number" ? m.said : -1;
        switch (m.state) {
        case "listening":
            // With text: fogg has answered and is listening for a reply.
            caption = m.text || "";
            kind = m.text ? (m.kind || "answer") : "";
            latched = Boolean(m.latched);
            nativeLevels = Boolean(m.native_levels || m.followup);
            if (m.followup && m.followup_ms > 0) {
                followup = true;
                followupPaused = false;
                followupTotalMs = m.followup_total_ms > 0 ? m.followup_total_ms : m.followup_ms;
                followupRemainingMs = m.followup_ms;
                followupEndAt = Date.now() + m.followup_ms;
            }
            phase = "listening";
            stuckTimer.interval = m.hold > 0 ? m.hold : 15 * 60 * 1000;
            stuckTimer.restart();
            if (m.text && m.clear > 0) {
                clearTimer.interval = m.clear;
                clearTimer.restart();
            }
            break;
        case "speaking":
            // A voice is playing, or a program is showing a line. The level
            // comes from whoever sent this, not from the microphone.
            caption = m.text || "";
            kind = m.text ? (m.kind || "answer") : "";
            heard = 0;
            phase = "speaking";
            stuckTimer.interval = m.hold > 0 ? m.hold : 60 * 1000;
            stuckTimer.restart();
            break;
        case "thinking":
            caption = m.text || "";
            kind = m.kind || "heard";
            if (wasPhase !== "thinking" || thinkingStartedAt <= 0) {
                thinkingStartedAt = Date.now();
                thinkingElapsedSec = 0;
            }
            phase = "thinking";
            stuckTimer.interval = 10 * 60 * 1000;
            stuckTimer.restart();
            break;
        case "done":
        case "error":
            caption = m.text || "";
            kind = m.kind || (m.state === "error" ? "error" : "action");
            phase = m.state;
            if (m.state === "done" && !m.quiet)
                flashAnim.restart();
            hideTimer.interval = m.hold > 0 ? m.hold : 1300;
            hideTimer.restart();
            break;
        default:
            if (m.reason === "cancel") {
                fadingOut = false;
                fadeOut = 0;
                matrixRain.mix = 0;
            } else if (!wasIdle && wasFollowup && spark.countdownFade >= 0.995
                       && !bubble.hasSpeech && !matrixRain.visible) {
                fadingOut = false;
                fadeOut = 0;
            } else if (!wasIdle && (m.reason === "timeout" || wasFollowup || wasPhase === "done" || wasPhase === "speaking")) {
                fadeOut = 0;
                fadingOut = true;
            } else if (!fadingOut) {
                fadeOut = 0;
            }
            phase = "idle";
        }
        if (phase !== "thinking") {
            thinkingStartedAt = 0;
            thinkingElapsedSec = 0;
        }
        if (phase !== "idle") {
            fadingOut = false;
            fadeOut = 0;
            if (wasIdle) {
                spark.wane = 0;
                spark.dusk = 0;
                spark.countdownFade = 0;
                matrixRain.mix = 0;
            }
        }
        if (phase === "idle" || caption !== prevCaption) {
            copiedFeedback = false;
            copiedTimer.stop();
            copyPulseAnim.stop();
            copyFlashAnim.stop();
            bubble.scale = 1.0;
            copyFlash.opacity = 0;
        }
        return close;
    }

    Process {
        id: socketPrep
        running: root.prepareSocket && !root.socketReady
        command: [
            "python3", "-c",
            "import os, socket, sys\n"
            + "d = sys.argv[1]; p = os.path.join(d, 'overlay.sock')\n"
            + "os.makedirs(d, mode=0o700, exist_ok=True)\n"
            + "if os.path.exists(p):\n"
            + "    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
            + "    s.settimeout(0.2)\n"
            + "    try:\n"
            + "        s.connect(p)\n"
            + "        s.close()\n"
            + "        sys.exit(2)\n"
            + "    except OSError:\n"
            + "        try: s.close()\n"
            + "        except OSError: pass\n"
            + "        try: os.unlink(p)\n"
            + "        except OSError: pass\n",
            root.runDir
        ]
        onExited: function(exitCode) {
            if (exitCode === 0) {
                root.socketReady = true;
            } else {
                console.warn("fogg SparkOverlay: another overlay already owns " + root.runDir + "/overlay.sock");
                if (root.standalone)
                    Qt.quit();
            }
        }
    }

    SocketServer {
        id: socketServer
        active: root.socketReady
        path: root.runDir + "/overlay.sock"
        handler: Socket {
            id: conn
            parser: SplitParser {
                onRead: line => {
                    if (root.handle(line))
                        conn.connected = false;
                }
            }
        }
    }

    Timer {
        id: hideTimer
        onTriggered: {
            if (win.holdingOpen) {
                root.hideDeferred = true;
            } else {
                root.beginFadeOut();
            }
        }
    }

    // fogg is staying: the answer has been read, the spark remains.
    Timer {
        id: clearTimer
        onTriggered: {
            if (root.phase === "listening") {
                if (win.holdingOpen) {
                    root.clearDeferred = true;
                } else {
                    root.caption = "";
                    root.fullCaption = "";
                    root.said = "";
                }
            }
        }
    }

    // If fogg dies mid-sentence, do not sit on the screen for ever.
    Timer {
        id: stuckTimer
        onTriggered: {
            if (win.holdingOpen) {
                stuckTimer.interval = 15000;
                stuckTimer.restart();
            } else {
                root.beginFadeOut();
            }
        }
    }

    Timer {
        id: copiedTimer
        interval: 650
        onTriggered: root.copiedFeedback = false
    }

    Timer {
        id: thinkingTimer
        interval: 1000
        repeat: true
        running: root.phase === "thinking" && root.thinkingStartedAt > 0
        onTriggered: root.thinkingElapsedSec = Math.max(0, Math.floor((Date.now() - root.thinkingStartedAt) / 1000))
    }

    GlobalShortcut {
        id: escapeShortcut
        appid: "fogg"
        name: root.escapeShortcutName
        description: "Close Fogg"
        onPressed: root.dismissByEscape()
    }

    Connections {
        target: Hyprland
        function onRawEvent(event) {
            if (event && event.name === "configreloaded") {
                if (root.escapeArmed) {
                    root.syncEscapeBind(true);
                } else {
                    root.escapeSyncKnown = true;
                    root.escapeSyncApplied = false;
                }
            }
        }
    }

    Process {
        id: escapeBindProc
        onExited: {
            const retryForce = root.escapeForcePending;
            root.escapeForcePending = false;
            root.escapeSyncKnown = true;
            root.escapeSyncApplied = root.escapeSyncTarget;
            if (retryForce || root.escapeSyncApplied !== root.escapeArmed)
                Qt.callLater(() => root.syncEscapeBind(retryForce));
        }
    }

    Process {
        command: ["voxtype-audio-bridge"]
        // Native streaming / dictation records with fogg's own recorder, which sends its level here.
        running: root.phase === "listening" && !root.isDictate && !root.nativeLevels
        stdout: SplitParser {
            onRead: line => {
                try {
                    root.feed(JSON.parse(line).rms);
                } catch (e) {}
            }
        }
    }

    PanelWindow {
        id: win

        readonly property real textWidth: 620
        readonly property real orbCenterY: height - root.bottomGap - root.orbSize * 0.5
        readonly property bool holdingOpen: bubble.holdOpen || orbSettingsHit.hovered

        onHoldingOpenChanged: {
            if (!holdingOpen) {
                if (root.hideDeferred) {
                    root.hideDeferred = false;
                    hideTimer.interval = 1400;
                    hideTimer.restart();
                }
                if (root.clearDeferred) {
                    root.clearDeferred = false;
                    clearTimer.interval = 1400;
                    clearTimer.restart();
                }
            }
        }

        visible: root.fadingOut || root.presence > 0.004 || root.phase !== "idle"
        onVisibleChanged: if (!visible) {
            spark.wane = 0;
            spark.dusk = 0;
            spark.countdownFade = 0;
            matrixRain.mix = 0;
            root.fadingOut = false;
            root.fadeOut = 0;
            root.mode = "fogg";
        }
        screen: {
            const m = Hyprland.focusedMonitor;
            const all = Quickshell.screens;
            for (let i = 0; i < all.length; i++)
                if (m && all[i].name === m.name)
                    return all[i];
            return all[0];
        }
        anchors.bottom: true
        implicitWidth: Math.max(textWidth + 160, root.orbSize * 2)
        implicitHeight: root.bottomGap + root.orbSize + 380
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "fogg"
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
        // The transcription/command bubble and the orb bead accept pointer input; the outer glow stays click-through.
        mask: Region {
            item: bubble.interactive ? bubble : null
            Region {
                item: orbSettingsHit.interactive ? orbSettingsHit : null
                shape: RegionShape.Ellipse
            }
        }

        FrameAnimation {
            running: win.visible
            onTriggered: {
                const dt = Math.min(frameTime, 0.05);
                const goal = root.phase === "listening" || root.phase === "speaking" ? root.heard : 0;
                // Quick to rise, slow to fall, like a level meter.
                root.level += (goal - root.level) * Math.min(1, dt * (goal > root.level ? 18 : 5));
                spark.time += dt * (0.9 + 2.3 * root.level + 0.7 * spark.think);
                // Matrix-style falling green command characters around the orb while a command executes.
                const mGoal = root.matrixActive ? 1 : 0;
                if (mGoal !== matrixRain.mix) {
                    const mRate = mGoal > matrixRain.mix ? 4.5 : 2.6;
                    matrixRain.mix = mGoal > matrixRain.mix
                                     ? Math.min(1, matrixRain.mix + dt * mRate)
                                     : Math.max(0, matrixRain.mix - dt * mRate);
                }
                if (matrixRain.visible) {
                    matrixRain.rainTime += dt;
                    matrixRain.requestPaint();
                }
                // Quiet fade-out after a response display timeout.
                if (root.fadingOut) {
                    root.fadeOut = Math.min(1, root.fadeOut + dt / 0.70);
                    if (root.fadeOut >= 1)
                        root.fadingOut = false;
                    return;
                }
                // The follow-up wait: night falls across the bead as the window runs out.
                if (root.followupCounting)
                    root.followupRemainingMs = Math.max(0, root.followupEndAt - Date.now());
                if (root.phase === "idle")
                    return;   // going out: leave the night where it fell
                // Any voice lifts the shadow at once, before a word has been made out.
                const v = Math.max(0, Math.min(1, (root.level - 0.10) / 0.25));
                const awake = v * v * (3 - 2 * v);
                const want = root.followupCounting ? (1 - root.followupProgress) * (1 - awake) : 0;
                // Eased when it has far to go, exact when it is only keeping time.
                const gap = want - spark.wane;
                const rate = Math.max(Math.abs(gap) * (gap < 0 ? 16 : 6), 1.2);
                spark.wane += Math.sign(gap) * Math.min(Math.abs(gap), rate * dt);
                const last = root.followupCounting
                             ? (1 - Math.min(1, root.followupRemainingMs / root.followupEndMs)) * (1 - awake) : 0;
                spark.dusk += (last - spark.dusk) * Math.min(1, dt * 12);
                // Start fading the orb out smoothly at the 75% mark so it reaches full
                // fade right as the countdown finishes; voice lifts it right back.
                const fadeWant = root.followupCounting
                                 ? Math.max(0, Math.min(1, (1 - root.followupProgress - 0.75) / 0.25)) * (1 - awake)
                                 : 0;
                const fadeGap = fadeWant - spark.countdownFade;
                const fadeRate = Math.max(Math.abs(fadeGap) * (fadeGap < 0 ? 16 : 8), 2.5);
                spark.countdownFade += Math.sign(fadeGap) * Math.min(Math.abs(fadeGap), fadeRate * dt);
            }
        }

        // Matrix-style falling green code letters of the active command around the orb.
        Canvas {
            id: matrixRain

            property real mix: 0
            property real rainTime: 0
            readonly property real mixSmooth: {
                const t = Math.max(0, Math.min(1, mix));
                return t * t * (3 - 2 * t);
            }

            width: Math.min(parent.width, Math.round(root.orbSize * 2.55))
            height: Math.round(root.orbSize * 1.50)
            x: Math.round((parent.width - width) / 2)
            y: Math.min(parent.height - height, Math.max(0, Math.round(win.orbCenterY - height / 2)))
            opacity: mixSmooth * root.presence * root.fadeAlpha * spark.countdownAlpha
            visible: opacity > 0.004 && root.matrixCommand.length > 0
            antialiasing: true

            function colHash(n) {
                const s = Math.sin(n * 127.1 + 311.7) * 43758.5453;
                return s - Math.floor(s);
            }

            onPaint: {
                const ctx = getContext("2d");
                const W = width;
                const H = height;
                ctx.clearRect(0, 0, W, H);

                const raw = root.matrixCommand;
                if (!raw || raw.length === 0)
                    return;
                const stream = (raw.replace(/\s+/g, "·") + "·").split("");
                const ocx = W * 0.5;
                const ocy = win.orbCenterY - y;
                const orbR = root.orbSize * 0.46;
                const rx = W * 0.47;
                const ry = H * 0.46;
                const colSpacing = 14;
                const rowStep = 13;
                const numCols = Math.max(1, Math.floor((W - 20) / colSpacing));
                const startX = (W - (numCols - 1) * colSpacing) * 0.5;
                const t = rainTime;

                ctx.font = "bold 12px monospace";
                ctx.textAlign = "center";
                ctx.textBaseline = "middle";

                for (let i = 0; i < numCols; i++) {
                    const cxPos = startX + i * colSpacing;
                    const dx = (cxPos - ocx) / rx;
                    if (Math.abs(dx) >= 0.98)
                        continue;

                    for (let d = 0; d < 2; d++) {
                        const seed = i * 5.7 + d * 19.3 + 1.0;
                        const h1 = colHash(seed);
                        const h2 = colHash(seed + 7.1);
                        const h3 = colHash(seed + 13.7);

                        const speed = 3.0 + h1 * 3.4;
                        const trailLen = 6 + Math.floor(h2 * 5);
                        const spanRows = Math.ceil(H / rowStep) + trailLen + 4;
                        const phaseOff = (d * 0.5 + h3 * 0.45) * spanRows;
                        const headRowF = (t * speed + phaseOff) % spanRows;
                        const headRow = Math.floor(headRowF);
                        const frac = headRowF - headRow;

                        for (let k = 0; k < trailLen; k++) {
                            const row = headRow - k;
                            const cyPos = (row + frac - 2) * rowStep;
                            if (cyPos < 8 || cyPos > H - 8)
                                continue;

                            const dy = (cyPos - ocy) / ry;
                            const ell = Math.sqrt(dx * dx + dy * dy);
                            if (ell >= 1.0)
                                continue;
                            const outerT = Math.max(0, Math.min(1, (1.0 - ell) / 0.36));
                            const outerFade = outerT * outerT * (3 - 2 * outerT);

                            const dist = Math.hypot(cxPos - ocx, cyPos - ocy);
                            if (dist < orbR * 0.82)
                                continue;
                            const innerT = Math.max(0, Math.min(1, (dist - orbR * 0.82) / (orbR * 0.28)));
                            const innerFade = innerT * innerT * (3 - 2 * innerT);

                            const trailT = 1.0 - k / trailLen;
                            const trailAlpha = k === 0 ? 1.0 : Math.pow(trailT, 1.45) * 0.90;
                            const alpha = outerFade * innerFade * trailAlpha;
                            if (alpha < 0.04)
                                continue;

                            const idx = ((row + Math.floor(h2 * stream.length) + i * 2) % stream.length + stream.length) % stream.length;
                            const ch = stream[idx];
                            const a = ch === "·" ? alpha * 0.42 : alpha;

                            ctx.fillStyle = "rgba(0, 14, 6, " + (a * 0.55).toFixed(3) + ")";
                            ctx.fillText(ch, cxPos + 0.8, cyPos + 0.8);

                            if (k === 0) {
                                ctx.fillStyle = "rgba(218, 255, 232, " + Math.min(1, a * 0.98).toFixed(3) + ")";
                            } else if (k === 1) {
                                ctx.fillStyle = "rgba(68, 255, 136, " + (a * 0.94).toFixed(3) + ")";
                            } else {
                                const cr = Math.round(10 + 36 * trailT);
                                const cg = Math.round(145 + 100 * trailT);
                                const cb = Math.round(42 + 64 * trailT);
                                ctx.fillStyle = "rgba(" + cr + ", " + cg + ", " + cb + ", " + (a * 0.88).toFixed(3) + ")";
                            }
                            ctx.fillText(ch, cxPos, cyPos);
                        }
                    }
                }
            }
        }

        ShaderEffect {
            id: spark

            // The bead takes the middle half of this square; the rest is glow.
            width: root.orbSize * 2
            height: width
            x: (parent.width - width) / 2
            y: parent.height - root.bottomGap - root.orbSize * 1.5
            opacity: root.presence * root.fadeAlpha * countdownAlpha
            scale: 0.7 + 0.3 * root.presence

            property real countdownFade: 0 // 0 solid -> 1 faded (75%..100% of follow-up countdown)
            readonly property real countdownAlpha: {
                const t = Math.max(0, Math.min(1, countdownFade));
                return 1 - (t * t * (3 - 2 * t));
            }

            property real time: 0
            property real level: root.level
            property real think: root.phase === "thinking" ? 1 : 0
            property real flash: 0
            property real alarm: root.phase === "error" ? 1 : 0
            property real voice: root.phase === "speaking" ? 1 : 0
            property real wane: 0    // driven each frame above
            property real dusk: 0
            property real ask: root.confirm ? 1 : 0
            property real dictate: root.isDictate ? 1 : 0
            property color c1: root.palette[0]
            property color c2: root.palette[1]
            property color c3: root.palette[2]
            property color c4: root.palette[3]

            Behavior on think {
                NumberAnimation { duration: 420; easing.type: Easing.InOutQuad }
            }
            Behavior on alarm {
                NumberAnimation { duration: 220 }
            }
            Behavior on voice {
                NumberAnimation { duration: 320; easing.type: Easing.InOutQuad }
            }
            Behavior on ask {
                NumberAnimation { duration: 320; easing.type: Easing.InOutQuad }
            }
            // A spark that is just appearing is in its mode from the first frame;
            // one already on screen turns into the other, briefly.
            Behavior on dictate {
                enabled: root.presence > 0.5
                NumberAnimation { duration: 110; easing.type: Easing.OutCubic }
            }
            NumberAnimation {
                id: flashAnim
                target: spark
                property: "flash"
                from: 1
                to: 0
                duration: 750
                easing.type: Easing.OutCubic
            }

            fragmentShader: Qt.resolvedUrl("spark.frag.qsb")
        }

        // Circular click target over the orb bead to open Fogg settings.
        Item {
            id: orbSettingsHit

            readonly property bool interactive: root.phase !== "idle" && win.visible
            readonly property bool hovered: orbSettingsMouse.containsMouse

            width: root.orbSize
            height: root.orbSize
            x: (parent.width - width) / 2
            y: parent.height - root.bottomGap - root.orbSize
            visible: interactive
            z: 5

            MouseArea {
                id: orbSettingsMouse

                anchors.fill: parent
                enabled: orbSettingsHit.interactive
                hoverEnabled: true
                acceptedButtons: Qt.LeftButton
                cursorShape: Qt.PointingHandCursor
                onClicked: function(mouse) {
                    const dx = mouse.x - width * 0.5;
                    const dy = mouse.y - height * 0.5;
                    if (dx * dx + dy * dy <= (width * 0.5) * (width * 0.5))
                        root.openSettings();
                }
            }
        }

        // Passive icon-only muted indicator beneath the orb whenever Fogg's spoken voice is muted.
        Rectangle {
            id: voiceMuteBadge

            readonly property bool muteToast: root.phase === "done"
                                              && (root.caption === "Voice muted"
                                                  || root.caption === "Fogg muted"
                                                  || root.caption === "Voice off")
            // Dictation never speaks, so there is no voice to show muted.
            readonly property bool wanted: root.voiceMuted && !muteToast && !root.isDictate
                                           && root.phase !== "idle" && win.visible

            x: Math.round((parent.width - width) / 2)
            y: Math.min(parent.height - height - 8, Math.round(win.orbCenterY + root.orbSize * 0.54))
            width: 26
            height: 26
            radius: 13
            color: Qt.rgba(0.05, 0.045, 0.075, 0.84)
            border.width: 1
            border.color: Qt.rgba(1, 0.55, 0.45, 0.40)
            opacity: wanted ? (root.presence * root.fadeAlpha * spark.countdownAlpha) : 0
            visible: opacity > 0.004
            z: 6

            Behavior on opacity {
                enabled: !root.fadingOut
                NumberAnimation { duration: 120; easing.type: Easing.OutCubic }
            }

            Canvas {
                id: muteIconCanvas
                anchors.centerIn: parent
                width: 14
                height: 14
                antialiasing: true
                onVisibleChanged: if (visible) requestPaint()
                Component.onCompleted: requestPaint()
                onPaint: {
                    const ctx = getContext("2d");
                    ctx.clearRect(0, 0, width, height);
                    // Speaker silhouette
                    ctx.fillStyle = "#ffb4a6";
                    ctx.beginPath();
                    ctx.moveTo(2.0, 5.1);
                    ctx.lineTo(4.6, 5.1);
                    ctx.lineTo(8.0, 2.3);
                    ctx.lineTo(8.0, 11.7);
                    ctx.lineTo(4.6, 8.9);
                    ctx.lineTo(2.0, 8.9);
                    ctx.closePath();
                    ctx.fill();
                    // Mute slash
                    ctx.strokeStyle = "#ffb4a6";
                    ctx.lineWidth = 1.65;
                    ctx.lineCap = "round";
                    ctx.beginPath();
                    ctx.moveTo(9.8, 4.9);
                    ctx.lineTo(12.6, 9.1);
                    ctx.moveTo(12.6, 4.9);
                    ctx.lineTo(9.8, 9.1);
                    ctx.stroke();
                }
            }
        }

        Rectangle {
            id: bubble

            // Dictated words on their way to the cursor: upright and bright, with a
            // caret after them, where fogg's own hearing is dim and slanted.
            readonly property bool writing: root.isDictate && root.phase === "listening" && root.kind === "heard"
            readonly property string displayCaption: root.isCommand ? root.commandDisplayText : root.caption
            readonly property bool hasSpeech: root.isCommand
                                              ? root.commandDisplayText.length > 0
                                              : ((root.caption.length > 0 || root.said.length > 0) || root.progressVisible)
            readonly property bool wanted: hasSpeech && root.phase !== "idle"
            readonly property bool fadeShowing: root.fadingOut
                                                && hasSpeech
                                                && root.fadeAlpha > 0.004
            // The reply, command, heard words, or error on screen is what a click copies;
            // otherwise fall back to the user's words shown above it.
            readonly property bool captionCopyable: displayCaption.length > 0
                && (root.kind === "answer" || root.kind === "heard" || root.isCommand || root.phase === "error")
            readonly property string copyTarget: captionCopyable
                ? (root.fullCaption.length > 0 ? root.fullCaption : displayCaption)
                : root.said
            readonly property bool canCopy: root.phase !== "idle" && copyTarget.length > 0
            readonly property bool canCopySaid: root.said.length > 0 && !root.isCommand && root.phase !== "idle"
            readonly property bool canReportBug: root.bugId.length > 0 && root.phase !== "idle"
            readonly property bool interactive: wanted && (canCopy || canCopySaid || canReportBug || gearRow.visible) && visible
            readonly property bool holdOpen: interactive
                                             && (bubbleHover.hovered || bubbleMouse.containsMouse
                                                 || saidMouse.containsMouse || editPointer.active
                                                 || reportMouse.containsMouse || gearRow.hovered)

            x: (parent.width - width) / 2
            y: parent.height - root.bottomGap - root.orbSize - 26 - height
            width: Math.max(tourDots.visible ? tourDots.width : 0,
                            captionRow.visible ? captionRow.width : 0,
                            saidLine.visible ? saidLine.width : 0,
                            gearRow.visible ? gearRow.width : 0,
                            progressBox.visible ? progressBox.width : 0) + 36
            height: lines.height + 20
            radius: Math.min(height / 2, 20)
            color: root.runningCommand
                   ? (bubble.holdOpen ? Qt.rgba(0.022, 0.056, 0.038, 0.94) : Qt.rgba(0.015, 0.042, 0.030, 0.90))
                   : (bubble.canCopy && bubble.holdOpen
                      ? Qt.rgba(0.052, 0.058, 0.095, 0.90)
                      : Qt.rgba(0.035, 0.038, 0.065, 0.86))
            border.width: 1
            border.color: root.copiedFeedback ? (root.runningCommand ? Qt.rgba(0.32, 1.0, 0.58, 0.85) : Qt.rgba(0.18, 0.84, 1.0, 0.78))
                        : root.phase === "error" ? Qt.rgba(1, 0.45, 0.4, 0.45)
                        : root.confirm ? Qt.rgba(spark.c4.r, spark.c4.g, spark.c4.b, 0.55)
                        : root.runningCommand ? (bubble.holdOpen ? Qt.rgba(0.26, 0.92, 0.50, 0.50) : Qt.rgba(0.24, 0.90, 0.48, 0.34))
                        : root.isDictate ? Qt.rgba(root.ice.r, root.ice.g, root.ice.b, bubble.holdOpen ? 0.50 : 0.32)
                        : bubble.holdOpen ? Qt.rgba(1, 1, 1, 0.24)
                        : root.followupEnding ? Qt.rgba(spark.c4.r, spark.c4.g, spark.c4.b, 0.30)
                        : Qt.rgba(1, 1, 1, 0.12)
            opacity: wanted ? 1 : (fadeShowing ? root.fadeAlpha : 0)
            visible: opacity > 0.004
            Behavior on opacity {
                enabled: !root.fadingOut
                NumberAnimation { duration: 100 }
            }
            Behavior on color {
                ColorAnimation { duration: 140 }
            }
            Behavior on border.color {
                ColorAnimation { duration: 180 }
            }

            SequentialAnimation {
                id: copyPulseAnim
                NumberAnimation { target: bubble; property: "scale"; to: 0.972; duration: 65; easing.type: Easing.OutQuad }
                NumberAnimation { target: bubble; property: "scale"; to: 1.016; duration: 115; easing.type: Easing.OutBack }
                NumberAnimation { target: bubble; property: "scale"; to: 1.0; duration: 160; easing.type: Easing.OutCubic }
            }

            HoverHandler {
                id: bubbleHover
                enabled: bubble.interactive
                cursorShape: bubble.canCopy ? Qt.PointingHandCursor : Qt.ArrowCursor
            }

            // Clicking anywhere on the bubble background (or non-editable label) copies the speech text.
            MouseArea {
                id: bubbleMouse

                anchors.fill: parent
                enabled: bubble.canCopy
                hoverEnabled: true
                acceptedButtons: Qt.LeftButton
                cursorShape: Qt.PointingHandCursor
                onClicked: {
                    if (selectableEdit.selectedText.length > 0)
                        selectableEdit.deselect();
                    root.copyText(bubble.copyTarget);
                }
            }

            Column {
                id: lines

                anchors.centerIn: parent
                spacing: 7

                // Visual step dots during the orb walkthrough (zero header text).
                Row {
                    id: tourDots

                    anchors.horizontalCenter: parent.horizontalCenter
                    spacing: 6
                    visible: root.tourActive && root.tourTotal > 1 && root.phase !== "idle" && !root.isDictate

                    Repeater {
                        model: root.tourTotal

                        Rectangle {
                            id: dot

                            required property int index
                            readonly property bool isCurrent: (index + 1) === root.tourIndex
                            readonly property bool isPast: (index + 1) < root.tourIndex
                            // Each dot is its own slice of the orb's palette laid across the row.
                            readonly property bool tinted: isCurrent || isPast
                            readonly property real span: Math.max(1, tourDots.width)

                            width: isCurrent ? 16 : 5
                            height: 5
                            radius: 2.5
                            opacity: isCurrent ? 1 : isPast ? 0.55 : 0.22
                            gradient: Gradient {
                                orientation: Gradient.Horizontal
                                GradientStop {
                                    position: 0
                                    color: dot.tinted ? root.paletteAt(dot.x / dot.span) : "#ffffff"
                                    Behavior on color { ColorAnimation { duration: 180 } }
                                }
                                GradientStop {
                                    position: 1
                                    color: dot.tinted ? root.paletteAt((dot.x + dot.width) / dot.span) : "#ffffff"
                                    Behavior on color { ColorAnimation { duration: 180 } }
                                }
                            }

                            Behavior on width { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
                            Behavior on opacity { NumberAnimation { duration: 180 } }
                        }
                    }
                }

                // What the user said, kept above what came of it (replaced by commands while running).
                Text {
                    id: saidLine

                    anchors.horizontalCenter: parent.horizontalCenter
                    visible: root.said.length > 0 && !root.isCommand
                    width: Math.min(implicitWidth, win.textWidth)
                    text: root.said
                    color: saidMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.78) : Qt.rgba(1, 1, 1, 0.5)
                    font.family: "monospace"
                    font.pixelSize: 12
                    font.italic: true
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                    lineHeight: 1.2

                    Behavior on color {
                        ColorAnimation { duration: 120 }
                    }

                    MouseArea {
                        id: saidMouse

                        anchors.fill: parent
                        enabled: bubble.canCopySaid
                        hoverEnabled: true
                        acceptedButtons: Qt.LeftButton
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.copyText(root.said)
                    }
                }

                Row {
                    id: captionRow

                    anchors.horizontalCenter: parent.horizontalCenter
                    spacing: root.runningCommand ? 8 : 12
                    visible: bubble.displayCaption.length > 0

                    Rectangle {
                        id: commandPulseDot

                        visible: root.runningCommand && root.phase === "thinking"
                        width: 6
                        height: 6
                        radius: 3
                        y: Math.max(0, Math.round((Math.round(label.font.pixelSize * label.lineHeight) - height) / 2))
                        color: "#44ff88"

                        SequentialAnimation on opacity {
                            running: commandPulseDot.visible && win.visible
                            loops: Animation.Infinite
                            alwaysRunToEnd: true
                            NumberAnimation { to: 0.30; duration: 650; easing.type: Easing.InOutSine }
                            NumberAnimation { to: 1.0; duration: 650; easing.type: Easing.InOutSine }
                        }
                    }

                    Text {
                        id: commandPrefix

                        visible: root.runningCommand
                        text: "›"
                        color: Qt.rgba(0.27, 0.91, 0.51, 0.78)
                        font.family: "monospace"
                        font.pixelSize: 15
                        height: Math.round(label.font.pixelSize * label.lineHeight)
                        verticalAlignment: Text.AlignVCenter
                    }

                    Item {
                        id: captionBox

                        readonly property real maxWidth: win.textWidth
                            - (commandPulseDot.visible ? commandPulseDot.width + captionRow.spacing : 0)
                            - (commandPrefix.visible ? Math.ceil(commandPrefix.implicitWidth) + captionRow.spacing : 0)
                            - (commandElapsedLbl.visible ? Math.ceil(commandElapsedLbl.implicitWidth) + captionRow.spacing : 0)
                            - (reportBtn.visible ? reportBtn.width + captionRow.spacing : 0)
                        width: Math.min(Math.ceil(label.implicitWidth) + (label.useEdit ? 6 : 0), maxWidth)
                        height: label.useEdit ? captionFlick.height : label.height
                        readonly property real actionBtnH: reportBtn.visible ? reportBtn.height : 0
                        y: actionBtnH > 0 && height < actionBtnH ? Math.round((actionBtnH - height) / 2) : 0

                        Text {
                            id: label

                            readonly property bool lighting: root.phase === "speaking" && root.spoken >= 0
                            readonly property bool useEdit: bubble.canCopy
                                                            && ((!lighting && root.kind !== "heard" && !root.runningCommand) || bubble.holdOpen)

                            width: Math.min(implicitWidth, captionBox.maxWidth)
                            opacity: useEdit ? 0 : 1
                            textFormat: lighting || bubble.writing ? Text.StyledText : Text.PlainText
                            text: lighting ? root.lit(bubble.displayCaption, root.spoken)
                                : bubble.writing ? root.plain(bubble.displayCaption) + '<font color="#8fa3bd">▏</font>'
                                : bubble.displayCaption
                            color: root.phase === "error" ? "#ffb4ab"
                                 : root.runningCommand ? "#c8ffd8"
                                 : bubble.writing ? "#f4f8ff"
                                 : root.kind === "heard" ? Qt.rgba(1, 1, 1, 0.6) : "#ffffff"
                            font.family: "monospace"
                            font.pixelSize: root.kind === "answer" ? 16 : bubble.writing ? 15 : 14
                            font.italic: root.kind === "heard" && !bubble.writing
                            horizontalAlignment: root.runningCommand ? Text.AlignLeft : Text.AlignHCenter
                            wrapMode: Text.Wrap
                            maximumLineCount: root.kind === "answer" ? 9 : root.kind === "heard" ? 5 : 2
                            elide: Text.ElideRight
                            lineHeight: 1.25
                        }

                        Flickable {
                            id: captionFlick

                            visible: label.useEdit
                            width: captionBox.width
                            height: Math.min(Math.max(selectableEdit.contentHeight, 20), 220)
                            contentWidth: width
                            contentHeight: selectableEdit.contentHeight
                            clip: true
                            interactive: false
                            boundsBehavior: Flickable.StopAtBounds

                            WheelHandler {
                                enabled: captionFlick.contentHeight > captionFlick.height
                                onWheel: event => {
                                    const maxY = Math.max(0, captionFlick.contentHeight - captionFlick.height);
                                    const delta = event.pixelDelta.y !== 0 ? event.pixelDelta.y : event.angleDelta.y * 0.45;
                                    captionFlick.contentY = Math.max(0, Math.min(maxY, captionFlick.contentY - delta));
                                }
                            }

                            TextEdit {
                                id: selectableEdit

                                width: captionFlick.width
                                text: bubble.displayCaption
                                readOnly: true
                                selectByMouse: true
                                persistentSelection: true
                                textFormat: TextEdit.PlainText
                                leftPadding: 0
                                rightPadding: 0
                                topPadding: 0
                                bottomPadding: 0
                                color: root.phase === "error" ? "#ffb4ab"
                                     : root.runningCommand ? "#c8ffd8"
                                     : bubble.writing ? "#f4f8ff"
                                     : root.kind === "heard" ? Qt.rgba(1, 1, 1, 0.6) : "#ffffff"
                                selectionColor: Qt.rgba(0.18, 0.84, 1.0, 0.36)
                                selectedTextColor: "#ffffff"
                                font.family: "monospace"
                                font.pixelSize: root.kind === "answer" ? 16 : bubble.writing ? 15 : 14
                                font.italic: root.kind === "heard" && !bubble.writing
                                horizontalAlignment: root.runningCommand ? TextEdit.AlignLeft : TextEdit.AlignHCenter
                                wrapMode: TextEdit.Wrap

                                HoverHandler {
                                    enabled: bubble.canCopy
                                    cursorShape: Qt.PointingHandCursor
                                }

                                PointHandler {
                                    id: editPointer
                                    target: null
                                    acceptedButtons: Qt.LeftButton

                                    property real pressX: 0
                                    property real pressY: 0
                                    property real lastX: 0
                                    property real lastY: 0

                                    onPointChanged: {
                                        if (active) {
                                            lastX = point.position.x;
                                            lastY = point.position.y;
                                        }
                                    }
                                    onActiveChanged: {
                                        if (active) {
                                            pressX = point.position.x;
                                            pressY = point.position.y;
                                            lastX = pressX;
                                            lastY = pressY;
                                        } else {
                                            const dragThreshold = 10;
                                            const moved = Math.hypot(lastX - pressX, lastY - pressY);
                                            Qt.callLater(() => {
                                                if (moved < dragThreshold) {
                                                    if (selectableEdit.selectedText.length > 0)
                                                        selectableEdit.deselect();
                                                    if (bubble.canCopy)
                                                        root.copyText(bubble.copyTarget);
                                                } else if (selectableEdit.selectedText.length > 0) {
                                                    root.copyText(selectableEdit.selectedText);
                                                } else if (bubble.canCopy) {
                                                    root.copyText(bubble.copyTarget);
                                                }
                                            });
                                        }
                                    }
                                }
                            }
                        }
                    }

                    Text {
                        id: commandElapsedLbl

                        visible: root.runningCommand && root.phase === "thinking" && root.thinkingElapsedSec >= 1
                        text: root.formatElapsed(root.thinkingElapsedSec)
                        color: Qt.rgba(0.55, 1.0, 0.72, 0.65)
                        font.family: "monospace"
                        font.pixelSize: 12
                        height: Math.round(label.font.pixelSize * label.lineHeight)
                        verticalAlignment: Text.AlignVCenter
                    }

                    Rectangle {
                        id: reportBtn

                        visible: bubble.canReportBug
                        y: captionBox.height > 34 ? 0 : Math.max(0, Math.round((captionBox.height - height) / 2))
                        width: 28
                        height: 28
                        radius: 8
                        scale: reportMouse.pressed ? 0.93 : (reportMouse.containsMouse ? 1.07 : 1.0)
                        color: reportMouse.pressed ? Qt.rgba(1.0, 0.42, 0.26, 0.68)
                             : reportMouse.containsMouse ? Qt.rgba(1.0, 0.48, 0.32, 0.52)
                             : Qt.rgba(0.95, 0.42, 0.28, 0.34)
                        border.width: 1
                        border.color: reportMouse.containsMouse ? Qt.rgba(1.0, 0.88, 0.78, 0.96)
                                    : Qt.rgba(1.0, 0.72, 0.56, 0.72)

                        Behavior on scale {
                            NumberAnimation { duration: 110; easing.type: Easing.OutCubic }
                        }
                        Behavior on color {
                            ColorAnimation { duration: 110 }
                        }
                        Behavior on border.color {
                            ColorAnimation { duration: 110 }
                        }

                        // Subtle top inner sheen so the button reads immediately as tactile & clickable.
                        Rectangle {
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.top: parent.top
                            anchors.leftMargin: 4
                            anchors.rightMargin: 4
                            anchors.topMargin: 1
                            height: 1
                            radius: 0.5
                            color: Qt.rgba(1, 1, 1, reportMouse.pressed ? 0.08 : 0.28)
                        }

                        Canvas {
                            id: reportIconCanvas
                            anchors.centerIn: parent
                            width: 15
                            height: 15
                            antialiasing: true
                            property color iconColor: reportMouse.containsMouse ? "#ffffff" : "#fff2eb"
                            onIconColorChanged: requestPaint()
                            onVisibleChanged: if (visible) requestPaint()
                            Component.onCompleted: requestPaint()
                            onPaint: {
                                const ctx = getContext("2d");
                                ctx.clearRect(0, 0, width, height);
                                ctx.strokeStyle = iconColor;
                                ctx.fillStyle = iconColor;
                                ctx.lineWidth = 1.4;
                                ctx.lineCap = "round";
                                // Minimal bug body
                                ctx.save();
                                ctx.translate(7.5, 8.5);
                                ctx.scale(3.0, 3.7);
                                ctx.beginPath();
                                ctx.arc(0, 0, 1.0, 0, Math.PI * 2);
                                ctx.restore();
                                ctx.stroke();
                                ctx.beginPath();
                                ctx.arc(7.5, 4.0, 1.6, Math.PI, 0);
                                ctx.fill();
                                // Antennae & legs
                                ctx.beginPath();
                                ctx.moveTo(6.0, 2.8); ctx.lineTo(4.9, 1.5);
                                ctx.moveTo(9.0, 2.8); ctx.lineTo(10.1, 1.5);
                                ctx.moveTo(4.4, 6.6); ctx.lineTo(2.1, 5.8);
                                ctx.moveTo(4.4, 8.7); ctx.lineTo(1.9, 8.7);
                                ctx.moveTo(4.7, 10.8); ctx.lineTo(2.4, 11.9);
                                ctx.moveTo(10.6, 6.6); ctx.lineTo(12.9, 5.8);
                                ctx.moveTo(10.6, 8.7); ctx.lineTo(13.1, 8.7);
                                ctx.moveTo(10.3, 10.8); ctx.lineTo(12.6, 11.9);
                                ctx.stroke();
                            }
                        }

                        MouseArea {
                            id: reportMouse

                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: root.openBugReport()
                        }
                    }
                }

                // The walkthrough's soundcheck: a microphone and a speaker to click and test,
                // and an arrow at whichever is next.
                Soundcheck {
                    id: gearRow

                    anchors.horizontalCenter: parent.horizontalCenter
                    visible: root.gearVisible && root.phase !== "idle" && !root.isDictate
                    topPadding: captionRow.visible ? 3 : 0
                    c1: spark.c1
                    c2: spark.c2
                    c3: spark.c3
                    c4: spark.c4
                    mic: root.gearMic
                    speaker: root.gearSpeaker
                    target: root.gearTarget
                    level: root.level
                    live: win.visible
                    onTest: what => root.tourCommand("test_" + what)
                }

                // Live inline progress bar (e.g. background Kokoro voice installation).
                Column {
                    id: progressBox

                    anchors.horizontalCenter: parent.horizontalCenter
                    visible: root.progressVisible && root.phase !== "idle" && !root.isDictate
                    width: Math.min(win.textWidth - 16, Math.max(320, captionRow.visible ? captionRow.width : 360))
                    spacing: 5
                    topPadding: captionRow.visible ? 4 : 0

                    Item {
                        width: parent.width
                        height: Math.max(progressLabelTxt.implicitHeight, progressPctTxt.implicitHeight)

                        Text {
                            id: progressLabelTxt
                            anchors.left: parent.left
                            anchors.right: progressPctTxt.left
                            anchors.rightMargin: 10
                            anchors.verticalCenter: parent.verticalCenter
                            text: root.progressLabel.length > 0 ? root.progressLabel : "Installing local Kokoro voice…"
                            color: root.progressDone ? "#9dffbd" : Qt.rgba(0.84, 0.94, 1.0, 0.80)
                            font.family: "monospace"
                            font.pixelSize: 11
                            elide: Text.ElideRight
                        }

                        Text {
                            id: progressPctTxt
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            text: Math.round(root.progressValue * 100) + "%"
                            color: root.progressDone ? "#44ff88" : root.core
                            font.family: "monospace"
                            font.pixelSize: 11
                            font.bold: true
                        }
                    }

                    Rectangle {
                        width: parent.width
                        height: 5
                        radius: 2.5
                        color: Qt.rgba(1, 1, 1, 0.14)
                        clip: true

                        Rectangle {
                            height: parent.height
                            radius: parent.radius
                            width: root.progressValue > 0 ? Math.max(6, parent.width * root.progressValue) : 0
                            color: root.progressDone ? "#44ff88" : root.core

                            Behavior on width {
                                NumberAnimation { duration: 220; easing.type: Easing.OutCubic }
                            }
                            Behavior on color {
                                ColorAnimation { duration: 180 }
                            }
                        }
                    }
                }
            }

            // Brief accent flash overlay inside the bubble on click-to-copy.
            Rectangle {
                id: copyFlash

                anchors.fill: parent
                radius: bubble.radius
                color: root.runningCommand ? "#44ff88" : root.palette[0]
                opacity: 0
                z: 10

                SequentialAnimation {
                    id: copyFlashAnim
                    NumberAnimation { target: copyFlash; property: "opacity"; from: 0; to: 0.24; duration: 75; easing.type: Easing.OutQuad }
                    NumberAnimation { target: copyFlash; property: "opacity"; to: 0; duration: 380; easing.type: Easing.OutCubic }
                }
            }
        }
    }
}
