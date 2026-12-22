// The fogg overlay: a spark near the bottom of the screen while fogg listens
// and thinks, with a line of text above it for what was heard, what was done,
// or the answer.
//
// It draws only what it is told. `fogg` sends one JSON object per line to
// $XDG_RUNTIME_DIR/fogg/overlay.sock:
//
//   {"state": "listening", "style": {"size": 180, "theme": "omarchy", "style": "cradle", "colors": ["#..", ...]}}
//       "theme" is whose colours the spark wears: "omarchy", the desktop theme's,
//       followed live (the default); "classic", fogg's own; or "custom", the
//       four "colors". "style" chooses the visual form: "cradle" (Nestled Cradle:
//       full-colour fog ribbon for dictation + seated orb, the default), "silk"
//       (full-colour Silk Ribbon for all states), or "orb" (Original Orb).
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
//   {"state": "error", "text": "Could not open microphone", "hold": 2600}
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
// When the words go straight into the focused text box as they are spoken,
// there is nothing to read here, and the bead alone says where the turn is:
//
//   {"state": "listening", "mode": "dictate", "warming": true}
//       cold STT model reloading: ice gently shimmers; surfaces "Warming up…" after 700ms
//   {"state": "latched", "mode": "dictate", "latched": true}
//       tapped, hands-free: the ice opens into the calm bloom of a latched turn
//   {"state": "typed", "mode": "dictate"}  (or {"state": "listening", "mode": "dictate", "typed": true})
//       words have just landed at the cursor: the bead ticks, a ring runs out
//   {"state": "thinking", "mode": "dictate", "kind": "polish"}
//       the key is up: Instant Snap immediately contracts & extinguishes the bead (140 ms, zero spin)
//       or melts back into a focused running task
//   {"state": "done", "mode": "dictate", "kind": "lock", "hold": 280}
//       the words are set in the textbox: suppressed if already snapped on key-up, otherwise Instant Snap
//   {"state": "done", "mode": "dictate", "kind": "clipboard", "text": "Copied · Ctrl+V", "full_text": "...", "hold": 1400}
//       text was placed on the clipboard instead of the textbox: tactile copy pop
//
// Voice levels are streamed straight from fogg's native recorder over the socket.
//
// Running tasks are lobes of the one spark: the task in focus is the bead in
// the middle, the next two sit smaller to its left and right, and the three
// are one surface. fogg says what is running, and what just happened to it:
//
//   {"state": "tasks_changed", "count": 2, "focused_task_id": "b7",
//    "tasks": [{"id": "a3", "seat": 0, "label": "Fix the tests", "state": "running",
//               "vibe": "code", "queued": 1, "progress": "Editing core.py", "elapsed_s": 74},
//              {"id": "b7", "seat": 1, "label": "Bluetooth", "state": "waiting_user", ...},
//              {"id": "c1", "state": "done", "linger_ms": 2400, ...}],
//    "route_fx": {"kind": "queue", "task_id": "a3", "seq": 12}}
//
// "state" is running, waiting_user, or done / failed for a task that has just
// ended and lingers long enough to bloom and melt back in. "vibe" is the look
// of its work: code, scan, ask, or none. "route_fx" is what the last thing
// said did: queue (a follow-up taken in), steer, spawn (the spark divides) or
// focus (it pours from one lobe into another); each "seq" plays once.
//
// A "thinking" that is a task's own carries its "task_id", and "vibe". One
// without is a quick side command. When a toast or a dictation ends and a task
// is still running, the spark goes back to the one in focus instead of hiding.
//
// A click on a side lobe runs `fogg task focus <id>`; the wheel over the middle
// one, `fogg task focus prev` or `next`.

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
    // Every task fogg listed (running ones first, then any just ended), and the one in focus.
    signal taskListChanged(var tasks, string focusedId)
    signal statusChanged()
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
    property bool lastTurnStateChanged: true // false when a completed turn signaled state_changed: false
    property string said: ""        // what the user said, kept above the caption
    // Whose turn it is: "fogg", or "dictate" for words typed straight at the cursor.
    // It outlives the turn until the spark is off the screen, so a dictation never
    // goes out in fogg's colours.
    property string mode: "fogg"
    readonly property bool isDictate: mode === "dictate"
    readonly property color ice: ui.ice      // dictation's one colour, as in spark.frag
    readonly property color core: ui.core    // the orb's bright centre, for the loading bar
    readonly property bool isCommand: caption.length > 0 && (phase !== "idle" || fadingOut)
                                      && phase !== "error" && !quietNotice && !isDictate
                                      && (kind === "command" || kind === "action")
    readonly property bool runningCommand: isCommand && kind === "command"
    // The rain is code's, and a plain command's. A search, a question, or a
    // dictation goes without it.
    readonly property bool matrixActive: isCommand && (phase === "thinking" || phase === "done")
                                         && (turnVibe === "" || turnVibe === "code")
    // A search in progress takes the colour of its current instead of terminal green.
    readonly property bool scanCommand: runningCommand && turnVibe === "scan"

    // fogg's running tasks, oldest first, as of its last "tasks_changed":
    // [{id, seat, label, state, vibe, queued, progress, elapsed_s, mode}], and
    // the one in focus.
    property var liveTasks: []
    property string focusedTaskId: ""
    readonly property var focusedTask: taskById(focusedTaskId)
    // The task the turn on screen belongs to, and the look of its work.
    // Dictation and quick side commands belong to none.
    property string turnTaskId: ""
    property string turnVibe: ""        // code | scan | ask | ""
    property bool turnRestored: false   // the overlay put this turn up itself, when a toast ended
    property int routeSeq: -1           // the last "route_fx" played
    property double wheelFocusAt: 0
    // The live task in each side seat, for clicks. A lobe that is melting away has none.
    property string lobeBTask: ""
    property string lobeCTask: ""
    // The three lobes of the spark and the two bonds between them: plain
    // objects, stepped every frame and written to the shader. See newLobe().
    property var lobes: null
    property var bonds: null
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
    property bool warming: false    // cold STT model warming up during dictation
    property bool warmingCaptionShown: false
    readonly property bool dictateWarming: isDictate && phase === "listening" && warming
    // Dictation's release state (kept for Service/BarWidget compatibility).
    property bool polish: false
    readonly property bool polishing: polish && isDictate && phase === "thinking"
    // Instant Snap dictation exit: 140 ms zero-spin contraction & extinguish (80 ms linear under reduceMotion).
    // Fast-path micro-snap reuses the same contraction path at 120 ms (80 ms under reduceMotion).
    property bool snapOut: false
    property real snapT: 0
    property bool dictateReleased: false
    property bool fastSnap: false
    readonly property real snapDur: reduceMotion ? 0.08 : 0.14
    readonly property real fastSnapDur: reduceMotion ? 0.08 : 0.12
    readonly property real activeSnapDur: fastSnap ? fastSnapDur : snapDur
    readonly property bool snapActive: snapOut || snapT > 0
    readonly property real snapProgress: snapActive ? Math.max(0, Math.min(1, snapT / activeSnapDur)) : 0
    readonly property real snapAlpha: {
        const e = snapProgress;
        return reduceMotion ? (1 - e) : (1 - (e * e * (3 - 2 * e)));
    }
    readonly property real snapScale: (snapActive && !reduceMotion) ? (1 - 0.14 * snapProgress * snapProgress) : 1
    readonly property real snapBubbleProgress: snapActive ? Math.max(0, Math.min(1, snapT / (reduceMotion ? 0.08 : 0.10))) : 0
    readonly property real snapBubbleAlpha: {
        const b = snapBubbleProgress;
        return reduceMotion ? (1 - b) : (1 - (b * b * (3 - 2 * b)));
    }
    readonly property real snapBubbleSink: (snapActive && !reduceMotion)
                                           ? (5 * (snapBubbleProgress * snapBubbleProgress * (3 - 2 * snapBubbleProgress)))
                                           : 0
    readonly property real snapBubbleScale: (snapActive && !reduceMotion)
                                            ? (1 - 0.03 * snapBubbleProgress * snapBubbleProgress)
                                            : 1
    property bool gatherActive: false
    property real gatherTotalMs: 0
    property real gatherRemainingMs: 0
    property double gatherEndAt: 0
    readonly property bool gatherCounting: phase === "listening" && latched && !isDictate && gatherActive && gatherTotalMs > 0
    readonly property real gatherProgress: gatherTotalMs > 0
                                           ? Math.max(0, Math.min(1, 1 - gatherRemainingMs / gatherTotalMs))
                                           : 0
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
    // Motion / rendering portability: Service.qml binds reduceMotion to Omarchy's
    // Style.reduceMotion, and softwareRender activates automatically on CPU/VM GL.
    property bool reduceMotion: false
    property bool softwareRender: Quickshell.env("LIBGL_ALWAYS_SOFTWARE") === "1"
                                  || Quickshell.env("FOGG_SOFTWARE_RENDER") === "1"

    property real presence: (phase === "idle" && !fadingOut && !snapOut) ? 0 : 1
    Behavior on presence {
        enabled: !(root.phase === "idle" && root.snapT > 0)
        NumberAnimation { duration: root.reduceMotion ? 0 : (root.isDictate ? 110 : 180); easing.type: Easing.OutCubic }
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
    property real sensitivity: 1.0
    // Visual form: "cradle" (Nestled Cradle: orb seated in mist + Silk-in-Fog),
    // "fog" (Fog Ribbon: the mist alone, grounded and lit from within; never an
    // orb, never silk), "silk"
    // (full-colour Silk Ribbon), or "orb" (Original Orb).
    // agentStyle drives Fogg's own turns; dictationStyle ("" = same) overrides
    // it while dictating (defaults to pure Fog Ribbon).
    property string agentStyle: "cradle"
    property string dictationStyle: "fog"
    readonly property string overlayStyle: (isDictate && dictationStyle !== "") ? dictationStyle : agentStyle
    readonly property bool isCradleStyle: overlayStyle === "cradle"
    readonly property bool isFogStyle: overlayStyle === "fog"
    readonly property bool usesFogShader: isCradleStyle || isFogStyle
    readonly property bool isSilkStyle: overlayStyle === "silk"
    readonly property bool isOrbStyle: overlayStyle === "orb"
    readonly property bool hasLiveTask: {
        if (liveTasks && liveTasks.length > 0)
            return true;
        if (!lobes || lobes.length === 0)
            return false;
        return lobes[0].id !== "" && lobes[0].lingerT < 0;
    }
    // Speech-gated flow envelope for ribbon shaders (380 ms attack, 1.6 s hang, 580 ms release).
    property real voiceFlow: 0
    property real voiceFlowHang: 0
    property real ribbonTime: 0
    // Nestled Cradle blend state (glides smoothly between dictation, seated agent, and combined).
    property real cradleOrbVis: 1
    property real cradleWake: 0
    property real cradleOrbScale: 1
    property real cradleOrbLift: 0
    property real cradleHorizonY: 0.42
    // Whose colours the spark wears: "omarchy", the desktop theme's, followed as
    // it changes; "classic", fogg's own prism; "custom", the four in
    // customPalette. With no theme to read, "omarchy" is the classic look.
    property string orbTheme: "omarchy"
    property var customPalette: ["#2fd5ff", "#7a5cff", "#ff4d9d", "#ffb347"]
    readonly property var classicPalette: ["#2fd5ff", "#7a5cff", "#ff4d9d", "#ffb347"]
    // The Omarchy theme in force, as parseOmarchyColors() read it; null when there is none.
    property var omarchyColors: null
    property string omarchyColorsKey: ""
    property int themeTries: 0
    // Goes up each time the theme in force turns out to have changed.
    property int themeRevision: 0
    readonly property string orbThemeInUse: orbTheme === "omarchy" ? (omarchyColors ? "omarchy" : "classic") : orbTheme
    // Every colour drawn here, for the theme in use: see classicLook().
    readonly property var look: lookFor(orbThemeInUse, omarchyColors, customPalette)
    // The four ribbons in use.
    property var palette: look.palette
    // How long a colour takes to turn when the theme does.
    readonly property int themeFade: reduceMotion ? 0 : 320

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
        return '<font color="' + ui.litOn + '">' + plain(t.slice(0, i)) + '</font>'
             + '<font color="' + ui.litOff + '">' + plain(t.slice(i)) + '</font>';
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

    // The dictation bead ticks: a ring of light runs out through it (`tick` in
    // spark.frag). With motion reduced the bead keeps still.
    function dictateTick() {
        if (!reduceMotion)
            spark.tick = 1;
    }

    function clearWarming() {
        warming = false;
        warmingCaptionTimer.stop();
        if (warmingCaptionShown) {
            warmingCaptionShown = false;
            if (kind === "notice" && caption === "Warming up…") {
                caption = "";
                kind = "";
            }
        }
    }

    function caretHex(a) {
        const t = Math.max(0, Math.min(1, a));
        const c = ui.caret, bg = ui.surface;
        return rgbHex([
            bg.r + (c.r - bg.r) * t,
            bg.g + (c.g - bg.g) * t,
            bg.b + (c.b - bg.b) * t
        ]);
    }

    // Round click target over a side lobe. It says where the cursor is, in
    // pixels from its centre, and nothing else: no label, no chip.
    component LobeHit: Item {
        id: hit

        property string taskId: ""
        property bool interactive: false
        readonly property bool hovered: hitMouse.containsMouse
        signal moved(real dx, real dy)
        signal away()
        signal dipped()
        signal chosen()

        visible: interactive
        z: 6

        MouseArea {
            id: hitMouse

            function inside(mouse) {
                const dx = mouse.x - width * 0.5;
                const dy = mouse.y - height * 0.5;
                return dx * dx + dy * dy <= (width * 0.5) * (width * 0.5);
            }

            anchors.fill: parent
            enabled: hit.interactive
            hoverEnabled: true
            acceptedButtons: Qt.LeftButton
            cursorShape: Qt.PointingHandCursor
            onPositionChanged: mouse => hit.moved(mouse.x - width * 0.5, mouse.y - height * 0.5)
            onContainsMouseChanged: if (!containsMouse) hit.away()
            onPressed: mouse => { if (inside(mouse)) hit.dipped(); }
            onClicked: mouse => { if (inside(mouse)) hit.chosen(); }
        }
    }

    // ---- The theme ----
    //
    // The orb wears the desktop's colours. Omarchy keeps the theme in force in
    // ~/.local/state/omarchy/current/theme/colors.toml, and omarchyLook() turns
    // that file into everything drawn here: four ribbons, the glass, the rain,
    // the alarm, the ice, and the colours of the bubble.
    //
    // A theme's hexes are made for text on its background. As light in dark
    // glass most of them are too dim, too grey or too close together, so they
    // are not used as they are. The work is done in OKLCH, where a colour can
    // be made lighter or fuller without its hue drifting: each is brought into
    // the range a ribbon needs, the four furthest apart are kept, and a theme
    // with fewer than four colours of its own is given tones of the ones it has.

    function hexRgb(s) {
        const m = /^\s*#?([0-9a-fA-F]{6})\s*$/.exec(typeof s === "string" ? s : "");
        if (!m)
            return null;
        const n = parseInt(m[1], 16);
        return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
    }

    function rgbHex(c) {
        let s = "#";
        for (let i = 0; i < 3; i++) {
            const v = Math.round(Math.max(0, Math.min(1, c[i])) * 255).toString(16);
            s += v.length < 2 ? "0" + v : v;
        }
        return s;
    }

    // sRGB to OKLCH: lightness 0..1, chroma, hue in degrees.
    function lchOf(c) {
        const f = v => v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
        const r = f(c[0]), g = f(c[1]), b = f(c[2]);
        const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
        const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
        const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
        const A = 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s;
        const B = 0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s;
        return [0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
                Math.hypot(A, B), (Math.atan2(B, A) * 180 / Math.PI + 360) % 360];
    }

    // And back. A colour no screen can show gives up chroma until one can.
    function lchRgb(L, C, h) {
        const f = v => v <= 0.0031308 ? 12.92 * v : 1.055 * Math.pow(v, 1 / 2.4) - 0.055;
        const hr = h * Math.PI / 180;
        const at = c => {
            const A = c * Math.cos(hr), B = c * Math.sin(hr);
            const l = Math.pow(L + 0.3963377774 * A + 0.2158037573 * B, 3);
            const m = Math.pow(L - 0.1055613458 * A - 0.0638541728 * B, 3);
            const s = Math.pow(L - 0.0894841775 * A - 1.2914855480 * B, 3);
            return [4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
                    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
                    -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s];
        };
        const fits = v => v[0] >= -0.0005 && v[0] <= 1.0005 && v[1] >= -0.0005 && v[1] <= 1.0005
                          && v[2] >= -0.0005 && v[2] <= 1.0005;
        L = Math.max(0, Math.min(1, L));
        let v = at(Math.max(0, C));
        if (!fits(v)) {
            let lo = 0, hi = Math.max(0, C);
            for (let i = 0; i < 16; i++) {
                const mid = (lo + hi) / 2;
                if (fits(at(mid)))
                    lo = mid;
                else
                    hi = mid;
            }
            v = at(lo);
        }
        return [f(Math.max(0, Math.min(1, v[0]))), f(Math.max(0, Math.min(1, v[1]))), f(Math.max(0, Math.min(1, v[2])))];
    }

    // colors.toml as {name: "#rrggbb", mode: "dark" | "light"}, or null when it
    // is not a theme: no file, or one without a background and a foreground.
    function parseOmarchyColors(raw) {
        const named = {};
        const lines = String(raw || "").split("\n");
        for (let i = 0; i < lines.length; i++) {
            const mode = lines[i].match(/^\s*mode\s*=\s*["']?(light|dark)["']?\s*(?:#.*)?$/);
            if (mode) {
                named.mode = mode[1];
                continue;
            }
            const m = lines[i].match(/^\s*([A-Za-z0-9_-]+)\s*=\s*["']?(#[0-9A-Fa-f]{6})["']?\s*(?:#.*)?$/);
            if (m)
                named[m[1]] = m[2];
        }
        // A Base16 theme names the same colours by number.
        const alias = {
            background: "color0", red: "color1", green: "color2", yellow: "color3", blue: "color4",
            magenta: "color5", cyan: "color6", foreground: "color7", bright_red: "color9",
            bright_green: "color10", bright_yellow: "color11", bright_blue: "color12",
            bright_magenta: "color13", bright_cyan: "color14"
        };
        for (const k in alias)
            if (!named[k] && named[alias[k]])
                named[k] = named[alias[k]];
        return named.background && named.foreground ? named : null;
    }

    // fogg's own look, as it has always been, around any four colours.
    function classicLook(four) {
        return {
            light: 0, palette: four,
            body: Qt.rgba(0.020, 0.022, 0.050, 1), rain: Qt.rgba(0.267, 1.0, 0.533, 1),
            alarm: Qt.rgba(1.0, 0.26, 0.22, 1), frost: Qt.rgba(0.84, 0.91, 1.00, 1),
            ice: "#d6e8ff", core: "#f7f4ff",
            surface: Qt.rgba(0.035, 0.038, 0.065, 0.86), surfaceHover: Qt.rgba(0.052, 0.058, 0.095, 0.90),
            cmdSurface: Qt.rgba(0.015, 0.042, 0.030, 0.90), cmdSurfaceHover: Qt.rgba(0.022, 0.056, 0.038, 0.94),
            scanSurface: Qt.rgba(0.016, 0.035, 0.055, 0.90), scanSurfaceHover: Qt.rgba(0.022, 0.048, 0.072, 0.94),
            line: Qt.rgba(1, 1, 1, 0.12), lineHover: Qt.rgba(1, 1, 1, 0.24),
            cmdLine: Qt.rgba(0.24, 0.90, 0.48, 0.34), cmdLineHover: Qt.rgba(0.26, 0.92, 0.50, 0.50),
            scanLine: Qt.rgba(0.28, 0.78, 1.0, 0.36), scanLineHover: Qt.rgba(0.28, 0.78, 1.0, 0.52),
            copiedLine: Qt.rgba(0.18, 0.84, 1.0, 0.78), cmdCopiedLine: Qt.rgba(0.32, 1.0, 0.58, 0.85),
            scanCopiedLine: Qt.rgba(0.37, 0.86, 1.0, 0.85), errorLine: Qt.rgba(1, 0.45, 0.4, 0.45),
            text: "#ffffff", heardText: Qt.rgba(1, 1, 1, 0.6), writingText: "#f4f8ff", caret: "#8fa3bd",
            saidText: Qt.rgba(1, 1, 1, 0.5), saidTextHover: Qt.rgba(1, 1, 1, 0.78),
            litOn: "#ffffff", litOff: "#878aa0", errorText: "#ffb4ab",
            cmdText: "#c8ffd8", scanText: "#d4f1ff", cmdDot: "#44ff88", scanDot: "#5fdcff",
            cmdPrefix: Qt.rgba(0.27, 0.91, 0.51, 0.78), scanPrefix: Qt.rgba(0.38, 0.84, 1.0, 0.80),
            cmdElapsed: Qt.rgba(0.55, 1.0, 0.72, 0.65), scanElapsed: Qt.rgba(0.59, 0.84, 1.0, 0.66),
            selection: Qt.rgba(0.18, 0.84, 1.0, 0.36), selectedText: "#ffffff",
            badgeSurface: Qt.rgba(0.05, 0.045, 0.075, 0.84), badgeLine: Qt.rgba(1, 0.55, 0.45, 0.40), badgeIcon: "#ffb4a6",
            progressLabel: Qt.rgba(0.84, 0.94, 1.0, 0.80), progressDoneLabel: "#9dffbd", progressDone: "#44ff88",
            track: Qt.rgba(1, 1, 1, 0.14),
            reportFill: Qt.rgba(0.95, 0.42, 0.28, 0.34), reportFillHover: Qt.rgba(1.0, 0.48, 0.32, 0.52),
            reportFillPressed: Qt.rgba(1.0, 0.42, 0.26, 0.68),
            reportLine: Qt.rgba(1.0, 0.72, 0.56, 0.72), reportLineHover: Qt.rgba(1.0, 0.88, 0.78, 0.96),
            reportIcon: "#fff2eb", reportIconHover: "#ffffff",
            gearSurface: Qt.rgba(0.045, 0.05, 0.085, 1), gearOnLit: "#0b0c14", gearWarn: "#ff9d8a",
            gearLabel: Qt.rgba(1, 1, 1, 0.84),
            rainHead: Qt.rgba(218 / 255, 1, 232 / 255, 1), rainBody: Qt.rgba(68 / 255, 1, 136 / 255, 1),
            rainTrail: Qt.rgba(46 / 255, 245 / 255, 106 / 255, 1), rainTail: Qt.rgba(10 / 255, 145 / 255, 42 / 255, 1),
            rainShade: Qt.rgba(0, 14 / 255, 6 / 255, 1)
        };
    }

    // The same, in the colours of an Omarchy theme. `t` is from parseOmarchyColors().
    function omarchyLook(t) {
        const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
        const lch = k => {
            const c = hexRgb(t[k]);
            return c ? lchOf(c) : null;
        };
        const rgb = c => lchRgb(c[0], c[1], c[2]);
        const mix = (a, b, f) => [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f];
        const Q = (c, a) => Qt.rgba(c[0], c[1], c[2], a === undefined ? 1 : a);
        // Degrees between two hues, and the distance between two colours.
        const turn = (a, b) => {
            const d = Math.abs(a - b) % 360;
            return d > 180 ? 360 - d : d;
        };
        const apart = (a, b) => {
            const ra = a[2] * Math.PI / 180, rb = b[2] * Math.PI / 180;
            return Math.hypot(a[0] - b[0], a[1] * Math.cos(ra) - b[1] * Math.cos(rb),
                              a[1] * Math.sin(ra) - b[1] * Math.sin(rb));
        };

        const bg = lch("background"), fg = lch("foreground");
        const light = t.mode === "light" || (t.mode !== "dark" && bg[0] > 0.6);
        const accent = lch("accent") || lch("blue") || fg;

        // The ribbons. In dark glass they are light: bright, and no fuller than
        // glows without going neon. In a pearl they are pigment: deeper, richer.
        const lo = light ? 0.46 : 0.62, hi = light ? 0.70 : 0.88;
        const lift = c => [clamp(c[0], lo, hi),
                           Math.min(Math.max(c[1] * (light ? 1.3 : 1.2), Math.min(c[1] * 1.7, 0.065)), light ? 0.24 : 0.21), c[2]];
        // What a theme has to offer, and how gladly each is taken: its green
        // is the rain's and its red the alarm's, so those come last.
        const slots = [["blue", 1], ["cyan", 1], ["magenta", 1], ["yellow", 1], ["orange", 1],
                       ["bright_blue", 0.9], ["bright_cyan", 0.9], ["bright_magenta", 0.9], ["bright_yellow", 0.9],
                       ["green", 0.45], ["bright_green", 0.4], ["red", 0.3], ["bright_red", 0.28]];
        const pool = [];
        let vivid = 0;
        for (let i = 0; i < slots.length; i++) {
            const c = lch(slots[i][0]);
            if (!c)
                continue;
            if (c[1] >= 0.035 && slots[i][0].indexOf("red") < 0)
                vivid++;
            if (c[1] >= 0.02)
                pool.push({ c: lift(c), w: slots[i][1] });
        }
        // A theme of greys, with at most a signal colour or two.
        const mono = accent[1] < 0.035 && vivid <= 1;
        const tintHue = accent[1] > 0.004 ? accent[2] : bg[1] > 0.004 ? bg[2] : 250;

        let four;
        if (mono) {
            // Nothing to pick from, so cut the four from the theme's own grey:
            // silver, a deeper slate, a pale mist, and the one warm tone it
            // has, if it has one. Never plain grey, and never a rainbow.
            const s = accent[1] > 0.004 || bg[1] > 0.004 ? 1 : 0.6;
            let sand = null;
            const warm = ["bright_yellow", "yellow", "orange", "light_foreground", "foreground"];
            for (let i = 0; i < warm.length; i++) {
                const c = lch(warm[i]);
                if (c && c[1] >= 0.008 && turn(c[2], 80) <= 45 && (!sand || c[1] > sand[1]))
                    sand = c;
            }
            four = light
                ? [[0.44, 0.045 * s, tintHue], [0.32, 0.065 * s, tintHue + 10], [0.62, 0.030 * s, tintHue - 22],
                   sand ? [0.52, 0.055, sand[2]] : [0.52, 0.020, 75]]
                : [[0.80, 0.040 * s, tintHue], [0.63, 0.072 * s, tintHue + 10], [0.91, 0.022 * s, tintHue - 22],
                   sand ? [0.85, clamp(sand[1] * 2.4, 0.04, 0.06), sand[2]] : [0.88, 0.018, 80]];
        } else {
            // The accent leads. Then, three times, whichever is furthest from
            // all those already taken; a second warm colour has to be further
            // still, so one amber does not crowd out a theme's violet.
            const warmth = c => c[1] >= 0.04 && turn(c[2], 70) <= 50 ? c[1] * (1 - turn(c[2], 70) / 100) : 0;
            const picks = [];
            if (accent[1] >= 0.035) {
                picks.push(lift(accent));
            } else {
                let lead = pool[0];
                for (let i = 1; i < pool.length; i++)
                    if (pool[i].w * pool[i].c[1] > lead.w * lead.c[1])
                        lead = pool[i];
                picks.push(lead.c);
            }
            while (picks.length < 4) {
                let best = null, bestScore = 0;
                for (let i = 0; i < pool.length; i++) {
                    let d = 9;
                    for (let j = 0; j < picks.length; j++)
                        d = Math.min(d, apart(pool[i].c, picks[j]));
                    let score = pool[i].w * d * (0.55 + 0.45 * Math.min(1, pool[i].c[1] / 0.12));
                    if (warmth(pool[i].c) > 0)
                        for (let j = 0; j < picks.length; j++)
                            if (warmth(picks[j]) > 0) {
                                score *= 0.7;
                                break;
                            }
                    if (d >= 0.05 && score > bestScore) {
                        best = pool[i].c;
                        bestScore = score;
                    }
                }
                if (!best)
                    break;
                picks.push(best);
            }
            // A theme of one or two hues: the rest are paler and deeper tones of them.
            const own = picks.length;
            const tones = [[0.14, 0.5, 0], [-0.13, 1.05, 22], [0.08, 0.75, -26], [-0.08, 0.6, 40]];
            for (let k = 0; picks.length < 4 && k < tones.length * own; k++) {
                const base = picks[k % own], tone = tones[Math.floor(k / own)];
                const made = [clamp(base[0] + tone[0], lo, hi), base[1] * tone[1], base[2] + tone[2]];
                let d = 9;
                for (let j = 0; j < picks.length; j++)
                    d = Math.min(d, apart(made, picks[j]));
                if (d >= 0.04)
                    picks.push(made);
            }
            while (picks.length < 4)
                picks.push(picks[picks.length - 1]);
            // The fourth is what the bead turns to when it asks or is running
            // out of time: the warmest there is, or failing a warm one, the
            // one least like the first. The middle two go whichever way round
            // makes the four a smoother run of colour.
            const rest = picks.slice(1);
            let last = 0, most = 0;
            for (let i = 0; i < 3; i++)
                if (warmth(rest[i]) > most) {
                    most = warmth(rest[i]);
                    last = i;
                }
            if (most <= 0)
                for (let i = 0; i < 3; i++)
                    if (apart(rest[i], picks[0]) > most) {
                        most = apart(rest[i], picks[0]);
                        last = i;
                    }
            const c4 = rest.splice(last, 1)[0];
            if (apart(picks[0], rest[0]) + apart(rest[1], c4) > apart(picks[0], rest[1]) + apart(rest[0], c4))
                rest.reverse();
            four = [picks[0], rest[0], rest[1], c4];
        }

        // The rain is the theme's terminal green, whatever colour that is; in a
        // theme of greys, a pale phosphor leaning to its tint.
        let green = null;
        const greens = ["bright_green", "green"];
        for (let i = 0; i < greens.length; i++) {
            const c = lch(greens[i]);
            if (c && c[1] >= 0.02 && (!green || c[1] > green[1]))
                green = c;
        }
        const rain = green && !mono
            ? [clamp(green[0], light ? 0.42 : 0.80, light ? 0.55 : 0.90),
               clamp(green[1] * 1.25, 0.09, light ? 0.19 : 0.23), green[2]]
            : [light ? 0.40 : 0.90, 0.055, tintHue + (200 - tintHue) * 0.5];

        // An error is red. Take the theme's own if it is one; in a theme whose
        // "red" is green or blue or grey, a clean crimson, or a coral for a warm theme.
        let red = null, redScore = 0;
        const reds = [["bright_red", 1], ["red", 1], ["orange", 0.6], ["magenta", 0.6], ["bright_magenta", 0.6],
                      ["yellow", 0.6], ["bright_yellow", 0.6], ["accent", 0.5]];
        for (let i = 0; i < reds.length; i++) {
            const c = lch(reds[i][0]);
            if (!c || c[1] < 0.05 || turn(c[2], 22) > 26)
                continue;
            const score = reds[i][1] * c[1] * (1 - turn(c[2], 22) / 60);
            if (score > redScore) {
                red = c;
                redScore = score;
            }
        }
        const warmTheme = accent[1] > 0.04 && turn(accent[2], 60) < 70;
        const alarm = [light ? 0.56 : 0.67,
                       red ? clamp(red[1] * 1.25, 0.17, 0.23) : mono ? 0.17 : 0.20,
                       red ? red[2] : warmTheme ? 30 : 20];

        // Dictation is fogg's light with the colour taken out. Where fogg has
        // no colour to take, it is the other way about: the ice is the bluer.
        const frost = light ? [0.60, mono ? 0.10 : 0.05, mono ? 235 : 248]
                            : [mono ? 0.90 : 0.93, mono ? 0.105 : 0.04, mono ? 228 : 248];

        // The glass: the theme's darkest ground, darker still, so the light in
        // it carries. On a light desktop, a pearl the colour of its paper.
        const under = lch("darker_background");
        const ground = under && under[0] < bg[0] ? under : bg;
        const body = light ? [clamp(bg[0], 0.94, 0.965), Math.min(bg[1], 0.02), bg[2]]
                           : [clamp(ground[0] * 0.8, 0.04, 0.16), Math.min(ground[1], 0.03), ground[2]];

        // The bubble: the theme's ground and its ink, the ink pushed to where
        // it reads over anything.
        const ink = rgb(light ? [Math.min(fg[0], 0.27), Math.min(fg[1], 0.045), fg[2]]
                              : [Math.max(fg[0], 0.955), Math.min(fg[1], 0.025), fg[2]]);
        const paper = light ? [clamp(bg[0], 0.955, 0.985), Math.min(bg[1], 0.02), bg[2]]
                            : [clamp(bg[0] * 0.9, 0.11, 0.19), Math.min(bg[1], 0.035), bg[2]];
        const face = rgb(paper);
        const faceUp = rgb([paper[0] + (light ? -0.02 : 0.03), paper[1], paper[2]]);
        const c1 = four[0];
        const first = rgb(c1), rainC = rgb(rain), alarmC = rgb(alarm);
        // Type in a colour: pale on dark, deep on light.
        const type = (c, chroma) => rgb(light ? [0.40, Math.min(c[1], 0.16), c[2]]
                                              : [0.93, Math.min(c[1] * 0.5, chroma), c[2]]);
        const scanDot = rgb(light ? c1 : [Math.max(c1[0], 0.82), c1[1] * 0.9, c1[2]]);
        const fill = light ? 0.94 : 0.88;

        return {
            light: light ? 1 : 0,
            palette: [rgbHex(rgb(four[0])), rgbHex(rgb(four[1])), rgbHex(rgb(four[2])), rgbHex(rgb(four[3]))],
            body: Q(rgb(body)), rain: Q(rainC), alarm: Q(alarmC), frost: Q(rgb(frost)),
            ice: Q(rgb(frost)), core: Q(ink),
            surface: Q(face, fill), surfaceHover: Q(faceUp, fill + 0.04),
            cmdSurface: Q(mix(face, rainC, light ? 0.07 : 0.05), fill + 0.03),
            cmdSurfaceHover: Q(mix(faceUp, rainC, light ? 0.09 : 0.07), fill + 0.05),
            scanSurface: Q(mix(face, first, light ? 0.07 : 0.05), fill + 0.03),
            scanSurfaceHover: Q(mix(faceUp, first, light ? 0.09 : 0.07), fill + 0.05),
            line: Q(ink, light ? 0.18 : 0.13), lineHover: Q(ink, light ? 0.34 : 0.26),
            cmdLine: Q(rainC, light ? 0.50 : 0.36), cmdLineHover: Q(rainC, light ? 0.70 : 0.52),
            scanLine: Q(scanDot, light ? 0.50 : 0.36), scanLineHover: Q(scanDot, light ? 0.70 : 0.52),
            copiedLine: Q(first, 0.80), cmdCopiedLine: Q(rainC, 0.85), scanCopiedLine: Q(scanDot, 0.85),
            errorLine: Q(alarmC, light ? 0.60 : 0.48),
            text: Q(ink), heardText: Q(ink, light ? 0.66 : 0.6), writingText: Q(ink),
            caret: Q(mix(ink, face, 0.45)),
            saidText: Q(ink, light ? 0.58 : 0.5), saidTextHover: Q(ink, light ? 0.85 : 0.78),
            litOn: Q(ink), litOff: Q(mix(ink, face, light ? 0.55 : 0.5)),
            errorText: Q(rgb(light ? [0.45, 0.17, alarm[2]] : [0.86, 0.09, alarm[2]])),
            cmdText: Q(type(rain, 0.07)), scanText: Q(type(c1, 0.045)),
            cmdDot: Q(rainC), scanDot: Q(scanDot),
            cmdPrefix: Q(rainC, light ? 0.90 : 0.80), scanPrefix: Q(scanDot, light ? 0.90 : 0.80),
            cmdElapsed: Q(mix(rainC, ink, 0.35), light ? 0.75 : 0.66), scanElapsed: Q(mix(scanDot, ink, 0.35), light ? 0.75 : 0.66),
            selection: Q(first, light ? 0.30 : 0.36), selectedText: Q(ink),
            badgeSurface: Q(face, light ? 0.92 : 0.84), badgeLine: Q(alarmC, light ? 0.55 : 0.42),
            badgeIcon: Q(rgb(light ? [0.48, 0.17, alarm[2]] : [0.83, 0.10, alarm[2]])),
            progressLabel: Q(ink, 0.80), progressDoneLabel: Q(type(rain, 0.10)), progressDone: Q(rainC),
            track: Q(ink, light ? 0.16 : 0.14),
            reportFill: Q(alarmC, light ? 0.20 : 0.34), reportFillHover: Q(alarmC, light ? 0.32 : 0.52),
            reportFillPressed: Q(alarmC, light ? 0.46 : 0.68),
            reportLine: Q(mix(alarmC, ink, light ? 0.10 : 0.40), 0.72), reportLineHover: Q(mix(alarmC, ink, light ? 0.25 : 0.70), 0.96),
            reportIcon: Q(rgb(light ? [0.42, 0.16, alarm[2]] : [0.96, 0.02, alarm[2]])), reportIconHover: Q(ink),
            gearSurface: Q(face), gearOnLit: Q(light ? face : rgb([0.16, paper[1], paper[2]])),
            gearWarn: Q(rgb(light ? alarm : [0.80, 0.12, alarm[2]])), gearLabel: Q(ink, 0.84),
            // The rain's letters: a bright head, the colour itself, and a tail
            // going out; on a light desktop a dark head, and paper behind each.
            rainHead: Q(light ? mix(rainC, [0, 0, 0], 0.45) : mix(rainC, [1, 1, 1], 0.8)),
            rainBody: Q(rainC),
            rainTrail: Q(rgb(light ? rain : [rain[0] * 0.96, rain[1], rain[2]])),
            rainTail: Q(rgb(light ? [rain[0] + 0.14, rain[1] * 0.8, rain[2]] : [rain[0] * 0.62, rain[1] * 0.75, rain[2]])),
            rainShade: Q(light ? face : rgb([0.12, 0.02, rain[2]]))
        };
    }

    // ---- Reading the theme ----

    function lookFor(which, theme, four) {
        if (which === "omarchy" && theme) {
            try {
                return omarchyLook(theme);
            } catch (e) {
                console.warn("fogg SparkOverlay: could not take the theme's colours: " + e);
            }
        }
        return classicLook(which === "custom" && four && four.length === 4 ? four : classicPalette);
    }

    // Read the theme again: Service.qml calls this when omarchy-shell is handed
    // a new one, and the watch on theme.generation below does when run alone.
    function reloadOmarchyTheme() {
        themeTries = 0;
        themeRetry.interval = 40;
        themeRetry.restart();
    }

    function applyOmarchyColors(raw) {
        const parsed = parseOmarchyColors(raw);
        if (!parsed) {
            themeMissing();
            return;
        }
        themeTries = 0;
        themeRetry.stop();
        const key = JSON.stringify(parsed);
        if (key === omarchyColorsKey)
            return;
        omarchyColorsKey = key;
        omarchyColors = parsed;
        themeRevision++;
    }

    // No colors.toml. While Omarchy swaps one theme for the next there is a
    // moment with none, so look again a few times before going classic.
    function themeMissing() {
        if (themeTries < 4) {
            themeTries++;
            themeRetry.interval = 250;
            themeRetry.restart();
        } else if (omarchyColors) {
            omarchyColorsKey = "";
            omarchyColors = null;
            themeRevision++;
        }
    }

    // ---- Tasks ----

    function taskById(id) {
        if (!id)
            return null;
        const list = liveTasks;
        for (let i = 0; i < list.length; i++)
            if (list[i].id === id)
                return list[i];
        return null;
    }

    function taskLive(t) {
        return Boolean(t) && (t.state === "running" || t.state === "waiting_user");
    }

    function vibeName(v) {
        return v === "code" || v === "scan" || v === "ask" ? v : "";
    }

    // A task waiting on the user is asking, whatever it was doing.
    function taskVibe(t) {
        return !t ? "" : t.state === "waiting_user" ? "ask" : t.vibe;
    }

    // `target` is a task id, or "prev" / "next".
    function focusTask(target) {
        const bin = foggBin && foggBin.length > 0 ? foggBin : "fogg";
        Quickshell.execDetached([bin, "task", "focus", String(target)]);
    }

    // Put a running task's turn on screen: its step in the bubble, its lobe thinking.
    function showTaskTurn(t) {
        hideTimer.stop();
        clearTimer.stop();
        orphanTimer.stop();
        openTickTimer.stop();
        warmingCaptionTimer.stop();
        hideDeferred = false;
        clearDeferred = false;
        followup = false;
        followupPaused = false;
        followupTotalMs = 0;
        followupRemainingMs = 0;
        followupEndAt = 0;
        latched = false;
        warming = false;
        warmingCaptionShown = false;
        gatherActive = false;
        gatherTotalMs = 0;
        gatherRemainingMs = 0;
        gatherEndAt = 0;
        quietNotice = false;
        bugId = "";
        progressVisible = false;
        spoken = -1;
        mode = "fogg";
        turnTaskId = t.id;
        turnVibe = taskVibe(t);
        turnRestored = true;
        said = t.label;
        fullCaption = "";
        caption = t.progress.length > 0 ? t.progress : "Working on it…";
        kind = "command";
        // The warmth changes hands with the turn, not a moment after it.
        spark.swapping = true;
        confirm = t.state === "waiting_user";
        spark.swapping = false;
        thinkingStartedAt = Date.now() - t.elapsed_s * 1000;
        thinkingElapsedSec = t.elapsed_s;
        lastTurnStateChanged = true;
        phase = "thinking";
        polish = false;
        fadingOut = false;
        fadeOut = 0;
        snapOut = false;
        snapT = 0;
        fastSnap = false;
        stuckTimer.interval = 10 * 60 * 1000;
        stuckTimer.restart();
    }

    // A toast or a dictation has ended. With a task still running, go back to
    // the one in focus rather than off the screen.
    function restoreFocusedTask() {
        const t = focusedTask;
        if (!taskLive(t))
            return false;
        showTaskTurn(t);
        return true;
    }

    function applyTasks(raw, focusedId, fx) {
        const all = [];
        const live = [];
        for (let i = 0; i < raw.length && all.length < 8; i++) {
            const t = raw[i];
            if (!t || typeof t.id !== "string" || t.id.length === 0)
                continue;
            const state = typeof t.state === "string" && t.state.length > 0 ? t.state : "running";
            const item = {
                id: t.id.slice(0, 32),
                seat: typeof t.seat === "number" ? Math.max(0, Math.floor(t.seat)) : all.length,
                label: (typeof t.label === "string" && t.label.length > 0 ? t.label : "Task").slice(0, 80),
                state: state,
                vibe: vibeName(t.vibe),
                queued: typeof t.queued === "number" ? Math.max(0, Math.min(3, Math.floor(t.queued))) : 0,
                progress: typeof t.progress === "string" ? t.progress.slice(0, 100) : "",
                elapsed_s: typeof t.elapsed_s === "number" ? Math.max(0, Math.floor(t.elapsed_s)) : 0,
                mode: (typeof t.mode === "string" && t.mode.length > 0 ? t.mode : "background").slice(0, 16),
                linger_ms: typeof t.linger_ms === "number" ? Math.max(0, t.linger_ms) : 0
            };
            all.push(item);
            if (state !== "done" && state !== "failed")
                live.push(item);
        }
        let focused = typeof focusedId === "string" ? focusedId.slice(0, 32) : "";
        if (!live.some(t => t.id === focused))
            focused = live.length > 0 ? live[live.length - 1].id : "";
        liveTasks = live;
        focusedTaskId = focused;
        lobesSync(all, fx);

        // A task's turn on screen follows the focus, and keeps up with its task.
        if (phase === "thinking" && turnTaskId !== "") {
            const ft = focusedTask;
            const mine = taskById(turnTaskId);
            if (taskLive(ft) && ft.id !== turnTaskId) {
                showTaskTurn(ft);
            } else if (mine) {
                turnVibe = taskVibe(mine);
                if (turnRestored) {
                    confirm = mine.state === "waiting_user";
                    if (mine.progress.length > 0 && kind === "command")
                        caption = mine.progress;
                }
            } else if (turnRestored) {
                // Its task is gone. fogg will say what came of it; if it does not, go.
                orphanTimer.restart();
            }
        }
        taskListChanged(all, focused);
    }

    // ---- The lobes ----
    //
    // Three lobes, one body: lobes[0] is A, the task in focus, in the middle;
    // lobes[1] and lobes[2] are B and C, to its left and right. Each is a
    // small spring system, stepped every frame, and what the shader draws is
    // read off it. When the focus moves the two lobes change places in this
    // list and each goes on from where the other was, so a pour, a division
    // and a melting back are all the same springs settling.

    function newLobe() {
        return {
            id: "", state: "", vibe: "", queued: 0,
            // Where it is and how big, and where it is going.
            x: 0, r: 0, vx: 0, vr: 0, tx: 0, tr: 0,
            // What it is doing, 0..1 each, and what it is turning into.
            code: 0, scan: 0, ask: 0, think: 0, under: 0, fail: 0, rich: 0,
            aCode: 0, aScan: 0, aAsk: 0, aThink: 0, aUnder: 0, aFail: 0, aRich: 0, aLens: 0,
            lens: 0, lensV: 0,
            swell: 0, swellV: 0, swellTo: 0,
            // Its current: a phase, and the wind that drives it, +1 or -1.
            phase: 0, wind: 1, windV: 0, windTo: 1,
            // Things happening to it, in seconds since they began; -1: not.
            bloomT: -1, bloomAmp: 0, queueT: -1, steerT: -1, steerFlip: false, inhaleT: -1, bornT: -1,
            // Its task is over: "done", "failed", or "" for one that was cancelled.
            lingerT: -1, lingerKind: "", home: false,
            hover: false, hoverAmt: 0, hx: 0, hy: 0, leanX: 0, leanY: 0
        };
    }

    function lobesInit() {
        const a = newLobe();
        a.r = 0.5;
        a.tr = 0.5;
        lobes = [a, newLobe(), newLobe()];
        bonds = [null, { spawnT: -1, pourT: -1 }, { spawnT: -1, pourT: -1 }];
    }

    function seatX(s) {
        return s === 1 ? -0.74 : 0.74;
    }

    function unit(x) {
        return Math.max(0, Math.min(1, x));
    }

    function ease(a, b, x) {
        const t = unit((x - a) / (b - a));
        return t * t * (3 - 2 * t);
    }

    function bump(x, c, w) {
        const d = (x - c) / w;
        return Math.exp(-d * d);
    }

    function fade(x, tau) {
        return x < 0 ? 0 : ease(0, 0.05, x) * Math.exp(-x / tau);
    }

    function glide(v, to, k) {
        const n = v + (to - v) * k;
        return Math.abs(to - n) < 0.001 ? to : n;
    }

    // The shader's heartbeat, so that a lean keeps time with it.
    function heartAt(t) {
        const x = (t * 0.70) % 1;
        const a = (x - 0.10) / 0.06, b = (x - 0.30) / 0.07;
        return Math.exp(-a * a) + 0.6 * Math.exp(-b * b);
    }

    // The lobe a live task is drawn as, or -1.
    function lobeSlot(id) {
        if (!id || !lobes)
            return -1;
        for (let i = 0; i < 3; i++)
            if (lobes[i].id === id && lobes[i].lingerT < 0)
                return i;
        return -1;
    }

    // A side seat for a new lobe: an empty one, or one whose lobe is melting away.
    function lobeFreeSeat() {
        for (let s = 1; s <= 2; s++)
            if (lobes[s].id === "" && lobes[s].lingerT < 0)
                return s;
        for (let s = 1; s <= 2; s++)
            if (lobes[s].lingerT >= 0)
                return s;
        return -1;
    }

    function lobeSet(b, t) {
        b.id = t.id;
        b.state = t.state;
        b.vibe = taskVibe(t);
        b.queued = t.queued;
    }

    // Its task is over: a bloom if it finished, red if it failed, and then it
    // melts back into the body. One that was cancelled only melts.
    function lobeRelease(b, how) {
        b.lingerKind = how;
        b.lingerT = how === "" ? 0.40 : 0;
        b.hover = false;
        if (how !== "") {
            b.bloomT = 0;
            b.bloomAmp = how === "failed" ? 0.45 : 1.0;
        }
    }

    // A and the lobe in seat `s` change places. Each carries on from what the
    // other was showing, so nothing jumps.
    function lobeSwap(s) {
        const a = lobes[0], c = lobes[s];
        a.think = spark.think;
        a.ask = Math.max(a.ask, spark.ask);
        spark.thinkBias = c.think - spark.thinkPhase;
        spark.askGate = 0;
        lobes[0] = c;
        lobes[s] = a;
    }

    function lobeSeats() {
        lobeBTask = lobes[1].lingerT < 0 ? lobes[1].id : "";
        lobeCTask = lobes[2].lingerT < 0 ? lobes[2].id : "";
    }

    // Bring the lobes in line with fogg's tasks. `all` also lists the ones
    // that have just ended; `fx` is what the last thing said did.
    function lobesSync(all, fx) {
        if (!lobes)
            lobesInit();
        const L = lobes;
        const live = {};
        const ended = {};
        for (let i = 0; i < liveTasks.length; i++)
            live[liveTasks[i].id] = liveTasks[i];
        for (let i = 0; i < all.length; i++) {
            const t = all[i];
            if ((t.state === "done" || t.state === "failed") && t.linger_ms > 0)
                ended[t.id] = t.state;
        }
        const want = focusedTaskId;

        // A side lobe whose task is over melts back in.
        for (let s = 1; s <= 2; s++) {
            const b = L[s];
            if (b.id !== "" && b.lingerT < 0 && !live[b.id])
                lobeRelease(b, ended[b.id] || "");
        }

        // The middle lobe is the task in focus.
        if (L[0].id !== want) {
            const was = L[0];
            const s = lobeSlot(want);
            if (want === "") {
                was.id = "";
                was.state = "";
                was.vibe = "";
                was.queued = 0;
            } else if (s > 0) {
                // Focus pours across: the two change places, and volumes. If
                // the one that had it is over, it melts where it stands and
                // the other flows into its place.
                lobeSwap(s);
                bonds[s].pourT = 0;
                bonds[s].spawnT = -1;
                if (was.id === "" || !live[was.id]) {
                    lobeRelease(was, ended[was.id] || "");
                    was.home = true;
                }
            } else if (was.id !== "" && live[was.id] && lobeFreeSeat() > 0) {
                // A new task: the body divides. The one it had takes in the
                // words, moves aside and gives up the middle; the new one
                // swells where it was.
                const f = lobeFreeSeat();
                const born = newLobe();
                born.x = was.x - seatX(f) * 0.16;
                born.bornT = 0;
                was.think = spark.think;
                was.ask = Math.max(was.ask, spark.ask);
                was.inhaleT = 0;
                spark.thinkBias = 0;
                spark.askGate = 0;
                L[f] = was;
                L[0] = born;
                bonds[f].spawnT = 0;
                bonds[f].pourT = -1;
            } else if (was.id !== "" && ended[was.id]) {
                // Nowhere to melt to: it blooms, and is the next task.
                was.bloomT = 0;
                was.bloomAmp = ended[was.id] === "failed" ? 0.45 : 1.0;
            }
            if (want !== "")
                lobeSet(L[0], live[want]);
        } else if (want !== "") {
            lobeSet(L[0], live[want]);
        }

        // Tasks with no lobe yet bud from the side of the body.
        for (let i = 0; i < liveTasks.length; i++) {
            const t = liveTasks[i];
            if (t.id === want || lobeSlot(t.id) >= 0)
                continue;
            const f = lobeFreeSeat();
            if (f < 0)
                break;
            const nb = newLobe();
            lobeSet(nb, t);
            nb.x = seatX(f) * 0.55;
            nb.think = t.state === "running" ? 1 : 0;
            L[f] = nb;
            bonds[f].spawnT = 0;
            bonds[f].pourT = -1;
        }
        for (let s = 1; s <= 2; s++) {
            const b = L[s];
            if (b.id !== "" && b.lingerT < 0 && live[b.id])
                lobeSet(b, live[b.id]);
        }

        // What was just said, as it lands on its lobe.
        if (fx && typeof fx === "object" && typeof fx.seq === "number" && fx.seq !== routeSeq) {
            routeSeq = fx.seq;
            const k = lobeSlot(typeof fx.task_id === "string" ? fx.task_id.slice(0, 32) : "");
            if (k >= 0 && win.visible) {
                if (fx.kind === "queue") {
                    L[k].queueT = 0;
                } else if (fx.kind === "steer") {
                    L[k].steerT = 0;
                    L[k].steerFlip = true;
                }
            }
        }
        lobeSeats();
        if (!win.visible)
            lobesSettle();
    }

    // A task's own "thinking" names the look of its work before the list does.
    function lobeNote(id, vibe, waiting) {
        const k = lobeSlot(id);
        if (k < 0)
            return;
        lobes[k].vibe = vibe;
        lobes[k].state = waiting ? "waiting_user" : "running";
    }

    // Where a lobe is going and what it is turning into.
    function lobeAim(i, b) {
        const has = b.id !== "";
        const going = b.lingerT >= 0;
        if (i === 0) {
            b.tx = 0;
            b.tr = 0.5;
        } else if (going && b.home) {
            b.tx = lobes[0].x;
            b.tr = 0.5;
        } else if (has) {
            b.tx = seatX(i);
            b.tr = 0.30;
        } else {
            b.tx = seatX(i) * 0.6;
            b.tr = 0;
        }
        const v = has ? b.vibe : "";
        b.aCode = v === "code" ? 1 : 0;
        b.aScan = v === "scan" ? 1 : 0;
        b.aAsk = v === "ask" ? 1 : 0;
        b.aThink = has && !going && b.state === "running" ? 1 : 0;
        b.aFail = going && b.lingerKind === "failed" ? 1 : 0;
        b.aRich = has && !going ? [0, 0.6, 0.85, 1][Math.max(0, Math.min(3, b.queued))] : 0;
        // Dictation is the turn's, so the lens is the middle lobe's; a plain
        // task running beneath it keeps its ring going under the ice. In
        // Nestled Cradle / Fog Ribbon the ribbon owns dictation in full colour,
        // so the seated orb keeps its full palette too.
        b.aLens = i === 0 && isDictate && !usesFogShader ? 1 : 0;
        b.aUnder = i === 0 && isDictate && has && b.state === "running" && v !== "scan" ? 1 : 0;
    }

    function syncCradleState(vdt, instant) {
        const dictating = isDictate && (phase !== "idle" || snapOut || fadingOut);
        // Fog Ribbon stands alone: the mist is always awake and no bead rides it,
        // whatever is running behind it. Only Nestled Cradle seats an orb.
        const standalone = isFogStyle;
        const live = hasLiveTask && !standalone;
        const wantOrb = !standalone && (!dictating || live);
        const tOrbVis = wantOrb ? 1 : 0;
        const tWake = (dictating || standalone) ? 1 : 0;
        const tScale = (dictating && live) ? 0.62 : 1.0;
        const tLift = (dictating && live) ? -0.14 : 0.0;
        const tHorizon = standalone ? 0.24 : (dictating ? (live ? 0.24 : 0.14) : 0.42);
        if (instant || reduceMotion || vdt <= 0) {
            cradleOrbVis = tOrbVis;
            cradleWake = tWake;
            cradleOrbScale = tScale;
            cradleOrbLift = tLift;
            cradleHorizonY = tHorizon;
            return;
        }
        const k = 1 - Math.exp(-vdt * 9.0);
        cradleOrbVis += (tOrbVis - cradleOrbVis) * k;
        cradleWake += (tWake - cradleWake) * k;
        cradleOrbScale += (tScale - cradleOrbScale) * k;
        cradleOrbLift += (tLift - cradleOrbLift) * k;
        cradleHorizonY += (tHorizon - cradleHorizonY) * k;
    }

    // Everything at rest where it belongs: for a spark that is off the screen,
    // or only now coming onto it.
    function lobesSettle() {
        if (!lobes)
            lobesInit();
        for (let i = 0; i < 3; i++) {
            let b = lobes[i];
            if (i > 0 && (b.lingerT >= 0 || b.id === ""))
                lobes[i] = b = newLobe();
            lobeAim(i, b);
            b.x = b.tx;
            b.r = b.tr;
            b.vx = 0;
            b.vr = 0;
            b.code = b.aCode;
            b.scan = b.aScan;
            b.ask = b.aAsk;
            b.think = b.aThink;
            b.under = b.aUnder;
            b.fail = b.aFail;
            b.rich = b.aRich;
            b.lens = b.aLens;
            b.lensV = 0;
            b.swellTo = 0.05 * b.aRich;
            b.swell = b.swellTo;
            b.swellV = 0;
            b.wind = b.windTo;
            b.windV = 0;
            b.bloomT = -1;
            b.queueT = -1;
            b.steerT = -1;
            b.steerFlip = false;
            b.inhaleT = -1;
            b.bornT = -1;
            b.hover = false;
            b.hoverAmt = 0;
            b.leanX = 0;
            b.leanY = 0;
        }
        for (let s = 1; s <= 2; s++) {
            bonds[s].spawnT = -1;
            bonds[s].pourT = -1;
        }
        spark.thinkBias = 0;
        spark.askGate = 1;
        lobeSeats();
        lobesPush();
    }

    function lobesStep(dt) {
        if (!lobes)
            lobesInit();
        const steps = Math.max(1, Math.ceil(dt / 0.012));
        const h = dt / steps;
        for (let k = 0; k < steps; k++)
            lobesAdvance(h);
        spark.thinkBias = Math.abs(spark.thinkBias) < 0.002 ? 0 : spark.thinkBias * Math.exp(-dt * 7);
        if (spark.askGate < 1)
            spark.askGate = Math.min(1, spark.askGate + dt / 0.4);
        lobesPush();
    }

    function lobesAdvance(h) {
        const fresh = presence <= 0.5;   // a spark only now appearing is in its mode from the first frame
        const P = Math.PI * 20;
        for (let i = 0; i < 3; i++) {
            const b = lobes[i];
            lobeAim(i, b);

            // Place and size. The size is sprung a little loose, so a lobe
            // that fills overshoots and settles like something liquid.
            b.vx += ((b.tx - b.x) * 26 - b.vx * 9.2) * h;
            b.x += b.vx * h;
            b.vr += ((b.tr - b.r) * 29.2 - b.vr * 8.2) * h;
            b.r += b.vr * h;
            if (b.r <= 0) {
                b.r = 0;
                b.vr = Math.max(0, b.vr);
            }
            if (Math.abs(b.tx - b.x) < 0.0002 && Math.abs(b.vx) < 0.002) {
                b.x = b.tx;
                b.vx = 0;
            }
            if (Math.abs(b.tr - b.r) < 0.0002 && Math.abs(b.vr) < 0.002) {
                b.r = b.tr;
                b.vr = 0;
            }

            const k = Math.min(1, h * 4.5);
            b.code = glide(b.code, b.aCode, k);
            b.scan = glide(b.scan, b.aScan, k);
            b.ask = glide(b.ask, b.aAsk, k);
            b.think = glide(b.think, b.aThink, Math.min(1, h * 6));
            b.under = glide(b.under, b.aUnder, Math.min(1, h * 6));
            b.fail = glide(b.fail, b.aFail, Math.min(1, h * 14));

            // The lens springs out, and melts back a little slower.
            if (fresh) {
                b.lens = b.aLens;
                b.lensV = 0;
            } else if (b.lens !== b.aLens || b.lensV !== 0) {
                const out = b.aLens > 0.5;
                b.lensV += ((b.aLens - b.lens) * (out ? 225 : 166.5) - b.lensV * (out ? 18 : 15)) * h;
                b.lens += b.lensV * h;
                if (Math.abs(b.aLens - b.lens) < 0.0005 && Math.abs(b.lensV) < 0.005) {
                    b.lens = b.aLens;
                    b.lensV = 0;
                }
            }

            // Fullness arrives with what was swallowed, not before it.
            if (!(b.queueT >= 0 && b.queueT < 0.54))
                b.rich = glide(b.rich, b.aRich, Math.min(1, h * 3.5));
            if (!(b.queueT >= 0 && b.queueT < 0.44))
                b.swellTo = 0.05 * b.aRich;
            if (b.swell !== b.swellTo || b.swellV !== 0) {
                b.swellV += ((b.swellTo - b.swell) * 91.2 - b.swellV * 6.4) * h;
                b.swell += b.swellV * h;
                if (Math.abs(b.swellTo - b.swell) < 0.00005 && Math.abs(b.swellV) < 0.0005) {
                    b.swell = b.swellTo;
                    b.swellV = 0;
                }
            }

            // Steered, the wind turns right round, past it, and back.
            b.phase = (((b.phase + h * 2.3 * b.wind) % P) + P) % P;
            if (b.wind !== b.windTo || b.windV !== 0) {
                b.windV += ((b.windTo - b.wind) * 205 - b.windV * 12) * h;
                b.wind += b.windV * h;
                if (Math.abs(b.windTo - b.wind) < 0.0005 && Math.abs(b.windV) < 0.005) {
                    b.wind = b.windTo;
                    b.windV = 0;
                }
            }

            if (b.bloomT >= 0 && (b.bloomT += h) > 2.4)
                b.bloomT = -1;
            if (b.queueT >= 0 && (b.queueT += h) > 1.9)
                b.queueT = -1;
            if (b.steerT >= 0) {
                b.steerT += h;
                if (b.steerFlip && b.steerT >= 0.30) {
                    b.windTo = -b.windTo;
                    b.steerFlip = false;
                }
                if (b.steerT > 1.2)
                    b.steerT = -1;
            }
            if (b.inhaleT >= 0 && (b.inhaleT += h) > 1.0)
                b.inhaleT = -1;
            if (b.bornT >= 0 && (b.bornT += h) > 1.8)
                b.bornT = -1;

            // Under the cursor a side lobe swells a little and leans to it.
            b.hoverAmt = glide(b.hoverAmt, b.hover ? 1 : 0, Math.min(1, h * 10));
            let lx = 0, ly = 0;
            if (b.hover) {
                const dist = Math.hypot(b.hx, b.hy);
                if (dist > 0.0001) {
                    const pull = 0.17 * ease(0.03, 0.24, dist);
                    lx = pull * b.hx / dist;
                    ly = pull * b.hy / dist;
                }
            }
            const lk = Math.min(1, h * 12);
            b.leanX += (lx - b.leanX) * lk;
            b.leanY += (ly - b.leanY) * lk;
            if (!b.hover && Math.abs(b.leanX) < 0.0005 && Math.abs(b.leanY) < 0.0005) {
                b.leanX = 0;
                b.leanY = 0;
            }

            // Melted back in: the seat is free, and the body takes the volume.
            if (i > 0 && b.lingerT >= 0 && (b.lingerT += h) >= 1.55) {
                const gone = newLobe();
                gone.x = seatX(i) * 0.6;
                lobes[i] = gone;
                lobes[0].vr += 0.22;
            }
        }
        for (let s = 1; s <= 2; s++) {
            const bd = bonds[s];
            if (bd.spawnT >= 0 && (bd.spawnT += h) > 2.2)
                bd.spawnT = -1;
            if (bd.pourT >= 0 && (bd.pourT += h) > 1.7)
                bd.pourT = -1;
        }
    }

    // Read the lobes off into the shader.
    function lobesPush() {
        const names = ["A", "B", "C"];
        const hb = heartAt(spark.time);
        for (let i = 0; i < 3; i++) {
            const b = lobes[i];
            const inward = i === 0 ? 0 : (i === 1 ? 1 : -1);   // the way to the middle from here
            const tq = unit(1 - b.wind * b.wind) - unit(b.wind * b.wind - 1);
            let x = b.x - inward * 0.045 * tq;
            let size = (1 + b.swell) * (1 + 0.045 * b.hoverAmt);
            let reachX = b.leanX, reachY = b.leanY, bloom = 0, gulp = 0;
            if (b.bloomT >= 0)
                bloom += b.bloomAmp * fade(b.bloomT, 0.30);
            if (b.queueT >= 0) {
                // A follow-up taken in: it reaches up for the words, draws in,
                // swallows, and is the fuller for it.
                const t = b.queueT;
                reachY -= 0.15 * bump(t, 0.26, 0.12);
                size *= 1 - 0.032 * bump(t, 0.32, 0.09) + 0.08 * bump(t, 0.64, 0.16);
                const g = (t - 0.36) / 0.6;
                if (g > 0 && g < 1)
                    gulp = Math.max(gulp, g);
                bloom += 0.07 * fade(t - 0.62, 0.25);
            }
            if (b.steerT >= 0) {
                const t = b.steerT;
                reachY -= 0.12 * bump(t, 0.24, 0.10);
                const g = (t - 0.22) / 0.45;
                if (g > 0 && g < 1)
                    gulp = Math.max(gulp, g);
            }
            if (b.inhaleT >= 0) {
                const t = b.inhaleT;
                reachY -= 0.12 * bump(t, 0.24, 0.10);
                const g = (t - 0.20) / 0.5;
                if (g > 0 && g < 1)
                    gulp = Math.max(gulp, g);
            }
            if (b.bornT >= 0)
                bloom += 0.22 * bump(b.bornT, 0.95, 0.18);
            if (i > 0 && b.ask > 0.001) {
                // Waiting on the user, a side lobe leans in toward the middle, on its heartbeat.
                reachX += inward * b.ask * (0.15 + 0.07 * hb);
                x += inward * 0.022 * b.ask * hb;
            }
            if (i > 0 && b.lingerT >= 0) {
                const tc = unit((b.lingerT - 0.45) / 1.1);
                const to = b.home ? 0 : inward;
                size *= 1 - ease(0.12, 1, tc);
                x += to * 0.46 * tc * tc;
                reachX += to * 0.26 * ease(0, 0.7, tc);
            }
            const cScale = usesFogShader ? cradleOrbScale : 1.0;
            const cLift = usesFogShader ? cradleOrbLift : 0.0;
            spark["lobe" + names[i]] = Qt.vector4d(x * cScale, -0.02 * tq + cLift, Math.max(0, b.r * size * cScale), b.rich);
            spark["vibe" + names[i]] = Qt.vector4d(b.code, b.scan, b.ask, b.lens);
            spark["flow" + names[i]] = Qt.vector4d(b.phase, b.wind, bloom, gulp);
            spark["pose" + names[i]] = Qt.vector4d(reachX, reachY, i === 0 ? b.under : b.think, b.fail);
        }
        // How far each side lobe and the middle reach for each other, and the
        // light in the meniscus between them: wide and bright while they
        // divide, pour or join, a faint seam once they have settled.
        const v = [0, 0, 0, 0];
        for (let s = 1; s <= 2; s++) {
            const c = lobes[s], bd = bonds[s];
            let meld = 0.12;
            let seam = 0.18 * ease(0.05, 0.25, c.r);
            if (bd.spawnT >= 0) {
                const tm = bd.spawnT / 1.7;
                meld += 0.20 * (1 - ease(0.3, 0.95, tm));
                seam = ease(0.12, 0.42, tm) * (1 - 0.82 * ease(0.8, 1.25, tm));
            }
            if (bd.pourT >= 0) {
                meld += 0.10 * bump(bd.pourT, 0.55, 0.35);
                seam += 0.7 * bump(bd.pourT, 0.55, 0.30);
            }
            if (c.lingerT >= 0) {
                meld += 0.20 * ease(0, 0.6, unit((c.lingerT - 0.45) / 1.1));
                seam += 0.8 * bump(c.lingerT, 1.05, 0.30);
            }
            v[(s - 1) * 2] = meld;
            v[(s - 1) * 2 + 1] = seam;
        }
        spark.bond = Qt.vector4d(v[0], v[1], v[2], v[3]);
    }

    // The cursor over a side lobe, in bead diameters from its centre.
    function lobeHover(s, on, dx, dy) {
        if (!lobes)
            return;
        const b = lobes[s];
        b.hover = on && b.lingerT < 0 && b.id !== "";
        if (on) {
            b.hx = dx;
            b.hy = dy;
        }
    }

    // Pressed: it gives a little under the finger.
    function lobeDip(s) {
        if (lobes)
            lobes[s].vr -= 0.45;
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
        orphanTimer.stop();
        openTickTimer.stop();
        warmingCaptionTimer.stop();
        hideDeferred = false;
        clearDeferred = false;
        followup = false;
        followupPaused = false;
        followupTotalMs = 0;
        followupRemainingMs = 0;
        followupEndAt = 0;
        confirm = false;
        latched = false;
        warming = false;
        warmingCaptionShown = false;
        gatherActive = false;
        gatherTotalMs = 0;
        gatherRemainingMs = 0;
        gatherEndAt = 0;
        thinkingStartedAt = 0;
        thinkingElapsedSec = 0;
        turnTaskId = "";
        turnRestored = false;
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
        polish = false;
        snapOut = false;
        snapT = 0;
        fastSnap = false;
        fadeOut = 0;
        fadingOut = true;
        phase = "idle";
    }

    function triggerTapFlash(peak, ms) {
        flashAnim.stop();
        if (reduceMotion) {
            tapFlashAnim.stop();
            spark.flash = 0;
            return;
        }
        tapFlashAnim.stop();
        tapFlashAnim.from = peak;
        tapFlashAnim.duration = ms;
        tapFlashAnim.restart();
    }

    function beginDictateSnap() {
        if (phase === "idle" && !fadingOut && !snapOut)
            return;
        hideTimer.stop();
        stuckTimer.stop();
        clearTimer.stop();
        orphanTimer.stop();
        openTickTimer.stop();
        warmingCaptionTimer.stop();
        hideDeferred = false;
        clearDeferred = false;
        followup = false;
        followupPaused = false;
        followupTotalMs = 0;
        followupRemainingMs = 0;
        followupEndAt = 0;
        confirm = false;
        latched = false;
        warming = false;
        warmingCaptionShown = false;
        polish = false;
        gatherActive = false;
        gatherTotalMs = 0;
        gatherRemainingMs = 0;
        gatherEndAt = 0;
        thinkingStartedAt = 0;
        thinkingElapsedSec = 0;
        turnTaskId = "";
        turnRestored = false;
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
        fadingOut = false;
        fadeOut = 0;
        spark.gather = 0;
        fastSnap = false;
        snapT = 0;
        snapOut = true;
        phase = "idle";
    }

    function beginFastSnap() {
        if (phase === "idle" && !fadingOut && !snapOut)
            return;
        beginDictateSnap();
        fastSnap = true;
        triggerTapFlash(0.28, 120);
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
        if (m.state === "hud") {
            hudOverlay.applyMessage(m);
            return close;
        }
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
        if (m.state === "status_changed") {
            statusChanged();
            return close;
        }
        if (m.state === "tasks_changed") {
            const cnt = typeof m.count === "number" ? m.count : 0;
            tasksChanged(cnt);
            if (Array.isArray(m.tasks))
                applyTasks(m.tasks, m.focused_task_id, m.route_fx);
            else if (cnt <= 0)
                applyTasks([], "", null);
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
                    if (warming)
                        clearWarming();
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
        if (m.state === "typed") {
            if (isDictate && phase === "listening") {
                if (warming)
                    clearWarming();
                dictateTick();
            }
            return close;
        }
        if (m.state === "latched") {
            if (phase === "listening") {
                const wasLatched = latched;
                latched = Boolean(m.latched);
                // Locked on: one tick as the ice opens, so the hand can let go.
                if (isDictate && latched && !wasLatched)
                    dictateTick();
                if (typeof m.gather_ms === "number") {
                    if (m.gather_ms > 0 && latched && !isDictate) {
                        gatherTotalMs = (typeof m.gather_total_ms === "number" && m.gather_total_ms > 0)
                                        ? m.gather_total_ms : m.gather_ms;
                        gatherRemainingMs = m.gather_ms;
                        gatherEndAt = Date.now() + m.gather_ms;
                        gatherActive = true;
                    } else {
                        gatherActive = false;
                        gatherTotalMs = 0;
                        gatherRemainingMs = 0;
                        gatherEndAt = 0;
                    }
                } else if (!latched) {
                    gatherActive = false;
                    gatherTotalMs = 0;
                    gatherRemainingMs = 0;
                    gatherEndAt = 0;
                }
                adopt(m, false);
            }
            return close;
        }
        // Incremental dictation updates (typed pulse, latch toggle, warming shimmer) while already listening
        // must never wipe active captions, latch state, or restart opening animations.
        if (m.state === "listening" && m.mode === "dictate" && phase === "listening" && isDictate
                && !m.style && m.text === undefined && m.followup === undefined
                && m.tour === undefined && m.progress === undefined) {
            if (m.typed === true) {
                if (warming)
                    clearWarming();
                dictateTick();
            }
            if (typeof m.latched === "boolean") {
                const wasLatched = latched;
                latched = m.latched;
                if (latched && !wasLatched)
                    dictateTick();
            }
            if (typeof m.warming === "boolean") {
                if (m.warming) {
                    warming = true;
                    if (!warmingCaptionShown && caption.length === 0)
                        warmingCaptionTimer.restart();
                } else {
                    clearWarming();
                }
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
                snapOut = false;
                snapT = 0;
                dictateReleased = false;
                if (wasIdleStream) {
                    spark.wane = 0;
                    spark.dusk = 0;
                    spark.countdownFade = 0;
                }
                followup = false;
                followupPaused = false;
                latched = false;
                gatherActive = false;
                gatherTotalMs = 0;
                gatherRemainingMs = 0;
                gatherEndAt = 0;
                quietNotice = false;
                if (typeof m.heard === "string")
                    said = m.heard;
                caption = m.text;
                fullCaption = (typeof m.full_text === "string" && m.full_text.length > 0) ? m.full_text : "";
                kind = "answer";
                if (phase === "idle" || phase === "listening" || phase === "done") {
                    lastTurnStateChanged = true;
                    phase = "thinking";
                }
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
        // Instant Snap already started (or restored a live task) at key release:
        // consume the trailing text-free lock-in `done` so the orb never flickers back.
        if (m.state === "done" && m.mode === "dictate" && dictateReleased
                && (m.kind === "lock" || (!m.quiet && !(m.text && m.text.length > 0)))) {
            dictateReleased = false;
            return close;
        }
        const ownTask = m.state === "thinking" && typeof m.task_id === "string" ? m.task_id.slice(0, 32) : "";
        if (ownTask !== "") {
            lobeNote(ownTask, m.confirm ? "ask" : vibeName(m.vibe), Boolean(m.confirm));
            // A step from a task that is not the one in focus shows in its
            // own lobe; the bubble stays with the one that is.
            if (taskById(ownTask) && ownTask !== focusedTaskId && taskLive(focusedTask))
                return close;
        }
        const s = m.style;
        if (s) {
            if (s.size > 0) orbSize = s.size;
            if (s.bottom >= 0) bottomGap = s.bottom;
            if (s.sensitivity > 0) sensitivity = s.sensitivity;
            if (s.theme === "omarchy" || s.theme === "classic" || s.theme === "custom") orbTheme = s.theme;
            if (s.style === "cradle" || s.style === "fog" || s.style === "silk" || s.style === "orb") agentStyle = s.style;
            if (s.dictation_style === "" || s.dictation_style === "cradle" || s.dictation_style === "fog" || s.dictation_style === "silk" || s.dictation_style === "orb") dictationStyle = s.dictation_style;
            if (s.colors && s.colors.length === 4) customPalette = s.colors;
            if (typeof s.software === "boolean" && s.software) softwareRender = true;
            if (typeof s.reduce_motion === "boolean") reduceMotion = s.reduce_motion;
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
        const prevKind = kind;
        const prevWarmingCaption = warmingCaptionShown;
        const wasIdle = phase === "idle";
        const wasHidden = !win.visible;
        const wasPhase = phase;
        const wasFollowup = followup;
        hideTimer.stop();
        stuckTimer.stop();
        clearTimer.stop();
        openTickTimer.stop();
        warmingCaptionTimer.stop();
        hideDeferred = false;
        clearDeferred = false;
        followup = false;
        confirm = Boolean(m.confirm);
        latched = false;
        warming = false;
        warmingCaptionShown = false;
        const isDictatePolish = m.state === "thinking" && m.mode === "dictate" && m.kind === "polish";
        dictateReleased = isDictatePolish;
        polish = false;
        gatherActive = false;
        gatherTotalMs = 0;
        gatherRemainingMs = 0;
        gatherEndAt = 0;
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
        // Whose turn this is. A toast keeps the turn it ends, so its rain and
        // its colour last through it; anything else starts a turn of its own.
        orphanTimer.stop();
        turnRestored = false;
        if (m.state === "thinking") {
            turnTaskId = ownTask;
            turnVibe = ownTask === "" ? "" : (m.confirm ? "ask" : vibeName(m.vibe));
        } else if (m.state !== "done" && m.state !== "error") {
            turnTaskId = "";
            turnVibe = "";
        }
        switch (m.state) {
        case "listening":
            // With text: fogg has answered and is listening for a reply.
            caption = m.text || "";
            kind = m.text ? (m.kind || "answer") : "";
            latched = Boolean(m.latched);
            if (m.followup && m.followup_ms > 0) {
                followup = true;
                followupPaused = false;
                followupTotalMs = m.followup_total_ms > 0 ? m.followup_total_ms : m.followup_ms;
                followupRemainingMs = m.followup_ms;
                followupEndAt = Date.now() + m.followup_ms;
            }
            lastTurnStateChanged = true;
            phase = "listening";
            if (isDictate) {
                if (m.warming === true) {
                    warming = true;
                    if (caption.length === 0)
                        warmingCaptionTimer.restart();
                }
                // Fire the opening tick once presence has faded in (~45 ms) so the ring is visible.
                if (m.typed === true) {
                    dictateTick();
                } else if (wasIdle) {
                    if (reduceMotion)
                        dictateTick();
                    else
                        openTickTimer.restart();
                }
            }
            stuckTimer.interval = m.hold > 0 ? m.hold : (m.ms > 0 ? m.ms : 15 * 60 * 1000);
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
            lastTurnStateChanged = true;
            phase = "speaking";
            stuckTimer.interval = m.hold > 0 ? m.hold : (m.ms > 0 ? m.ms : 60 * 1000);
            stuckTimer.restart();
            break;
        case "thinking":
            if (isDictatePolish) {
                // Instant Snap on key release: restore any live task or contract & extinguish
                // in 140 ms with zero spin (80 ms linear under reduceMotion).
                if (prevWarmingCaption) {
                    caption = "";
                    kind = "";
                }
                if (!restoreFocusedTask())
                    beginDictateSnap();
                break;
            }
            caption = m.text || "";
            kind = m.kind || "heard";
            if (wasPhase !== "thinking" || thinkingStartedAt <= 0) {
                thinkingStartedAt = Date.now();
                thinkingElapsedSec = 0;
            }
            if (m.tap_send && wasPhase === "listening")
                triggerTapFlash(0.30, 550);
            lastTurnStateChanged = true;
            phase = "thinking";
            stuckTimer.interval = 10 * 60 * 1000;
            stuckTimer.restart();
            break;
        case "done":
        case "error": {
            const isFastDone = m.state === "done" && Boolean(m.fast);
            const explicitHold = m.hold > 0 ? m.hold : (m.ms > 0 ? m.ms : 0);
            const resolvedKind = m.kind || (m.state === "error" ? "error" : "action");
            const defaultHoldMs = (isFastDone && resolvedKind !== "answer" && String(m.text || "").length <= 48)
                                  ? 950 : 1300;
            const holdMs = explicitHold > 0 ? explicitHold : defaultHoldMs;
            const isLock = m.state === "done" && isDictate
                           && (m.kind === "lock" || (!m.quiet && !(m.text && m.text.length > 0)));
            const isClipboard = m.state === "done" && m.kind === "clipboard";
            const isDictateQuiet = m.state === "done" && isDictate && !isLock && !isClipboard
                                   && (Boolean(m.quiet) || m.text === "Heard nothing"
                                       || (typeof m.text === "string"
                                           && (m.text.startsWith("Focus a window")
                                               || m.text.startsWith("Mic is muted")
                                               || m.text.startsWith("No microphone"))));
            if (isLock && !(m.text && m.text.length > 0) && prevCaption.length > 0 && !prevWarmingCaption
                    && wasPhase !== "idle" && prevKind === "heard") {
                // Bubble-mode delivery: keep upright writing style through the 100 ms bubble snap.
                caption = prevCaption;
                kind = "heard";
            } else {
                caption = m.text || "";
                kind = resolvedKind;
            }
            if (isDictateQuiet)
                quietNotice = true;
            lastTurnStateChanged = (m.state === "done" && m.state_changed !== undefined)
                ? Boolean(m.state_changed)
                : true;
            phase = m.state;
            if (m.state === "done" && !quietNotice) {
                if (isLock) {
                    flashAnim.stop();
                } else if (isClipboard) {
                    triggerTapFlash(0.30, 550);
                } else if (isFastDone) {
                    triggerTapFlash(0.32, 220);
                } else {
                    flashAnim.restart();
                }
            }
            if (isLock && caption.length === 0) {
                // Live cursor typing: Instant Snap (no spin, no twinkle flash).
                if (!restoreFocusedTask())
                    beginDictateSnap();
            } else if (isLock) {
                // Bubble-mode lock-in: Instant Snap (100 ms bubble, 140 ms orb, zero spin).
                if (!restoreFocusedTask())
                    beginDictateSnap();
            } else {
                hideTimer.interval = holdMs;
                hideTimer.restart();
            }
            break;
        }
        default:
            lastTurnStateChanged = (m.state === "idle" && m.state_changed !== undefined)
                ? Boolean(m.state_changed)
                : true;
            if (m.reason === "cancel") {
                fadingOut = false;
                fadeOut = 0;
                snapOut = false;
                snapT = 0;
                fastSnap = false;
                flashAnim.stop();
                tapFlashAnim.stop();
                spark.flash = 0;
                matrixRain.mix = 0;
                if (m.state_changed !== false || !restoreFocusedTask())
                    phase = "idle";
            } else if (Boolean(m.fast) && !wasIdle) {
                if (!restoreFocusedTask())
                    beginFastSnap();
            } else if (m.reason === "timeout" && restoreFocusedTask()) {
                // Keep the focused running task visible instead of fading out on a reply timeout.
            } else {
                if (!wasIdle && wasFollowup && spark.countdownFade >= 0.995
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
        }
        if (phase !== "thinking") {
            thinkingStartedAt = 0;
            thinkingElapsedSec = 0;
        }
        if (phase !== "idle") {
            fadingOut = false;
            fadeOut = 0;
            snapOut = false;
            snapT = 0;
            fastSnap = false;
            if (wasHidden) {
                syncCradleState(0, true);
                lobesSettle();
            }
            if (wasIdle) {
                spark.wane = 0;
                spark.dusk = 0;
                spark.countdownFade = 0;
                spark.gather = 0;
                matrixRain.mix = 0;
            }
            // Coming onto the screen, the lobes are already where they belong.
            if (wasHidden)
                lobesSettle();
        }
        if (phase === "idle" || caption !== prevCaption) {
            copiedFeedback = false;
            copiedTimer.stop();
            copyPulseAnim.stop();
            copyFlashAnim.stop();
            bubble.scale = 1.0;
            copyFlash.opacity = 0;
        }
        if (phase === "done" && kind === "clipboard") {
            copiedFeedback = true;
            copiedTimer.restart();
            copyPulseAnim.restart();
            copyFlashAnim.restart();
        } else if (phase === "done" && kind === "lock" && caption.length > 0) {
            copyFlashAnim.restart();
        }
        return close;
    }

    // The theme's colours. Omarchy swaps the whole theme/ directory for the next
    // one, so a watch on this file alone would be left holding the old one: it
    // is read again when the stamp below changes, or Service.qml says so.
    FileView {
        id: themeColorsFile
        path: (Quickshell.env("HOME") || "") + "/.local/state/omarchy/current/theme/colors.toml"
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: root.applyOmarchyColors(text())
        onLoadFailed: root.themeMissing()
    }

    // omarchy-theme-set writes this in place once the new theme is where the old one was.
    FileView {
        id: themeGenerationFile
        path: (Quickshell.env("HOME") || "") + "/.local/state/omarchy/current/theme.generation"
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: themeColorsFile.reload()
    }

    Timer {
        id: themeRetry
        interval: 250
        onTriggered: themeColorsFile.reload()
    }

    // The look's colours as they stand on screen: each turns smoothly to its
    // new value when the theme changes.
    QtObject {
        id: ui

        property color ice: root.look.ice
        Behavior on ice { ColorAnimation { duration: root.themeFade } }
        property color core: root.look.core
        Behavior on core { ColorAnimation { duration: root.themeFade } }
        property color surface: root.look.surface
        Behavior on surface { ColorAnimation { duration: root.themeFade } }
        property color surfaceHover: root.look.surfaceHover
        Behavior on surfaceHover { ColorAnimation { duration: root.themeFade } }
        property color cmdSurface: root.look.cmdSurface
        Behavior on cmdSurface { ColorAnimation { duration: root.themeFade } }
        property color cmdSurfaceHover: root.look.cmdSurfaceHover
        Behavior on cmdSurfaceHover { ColorAnimation { duration: root.themeFade } }
        property color scanSurface: root.look.scanSurface
        Behavior on scanSurface { ColorAnimation { duration: root.themeFade } }
        property color scanSurfaceHover: root.look.scanSurfaceHover
        Behavior on scanSurfaceHover { ColorAnimation { duration: root.themeFade } }
        property color line: root.look.line
        Behavior on line { ColorAnimation { duration: root.themeFade } }
        property color lineHover: root.look.lineHover
        Behavior on lineHover { ColorAnimation { duration: root.themeFade } }
        property color cmdLine: root.look.cmdLine
        Behavior on cmdLine { ColorAnimation { duration: root.themeFade } }
        property color cmdLineHover: root.look.cmdLineHover
        Behavior on cmdLineHover { ColorAnimation { duration: root.themeFade } }
        property color scanLine: root.look.scanLine
        Behavior on scanLine { ColorAnimation { duration: root.themeFade } }
        property color scanLineHover: root.look.scanLineHover
        Behavior on scanLineHover { ColorAnimation { duration: root.themeFade } }
        property color copiedLine: root.look.copiedLine
        Behavior on copiedLine { ColorAnimation { duration: root.themeFade } }
        property color cmdCopiedLine: root.look.cmdCopiedLine
        Behavior on cmdCopiedLine { ColorAnimation { duration: root.themeFade } }
        property color scanCopiedLine: root.look.scanCopiedLine
        Behavior on scanCopiedLine { ColorAnimation { duration: root.themeFade } }
        property color errorLine: root.look.errorLine
        Behavior on errorLine { ColorAnimation { duration: root.themeFade } }
        property color text: root.look.text
        Behavior on text { ColorAnimation { duration: root.themeFade } }
        property color heardText: root.look.heardText
        Behavior on heardText { ColorAnimation { duration: root.themeFade } }
        property color writingText: root.look.writingText
        Behavior on writingText { ColorAnimation { duration: root.themeFade } }
        property color caret: root.look.caret
        Behavior on caret { ColorAnimation { duration: root.themeFade } }
        property color saidText: root.look.saidText
        Behavior on saidText { ColorAnimation { duration: root.themeFade } }
        property color saidTextHover: root.look.saidTextHover
        Behavior on saidTextHover { ColorAnimation { duration: root.themeFade } }
        property color litOn: root.look.litOn
        Behavior on litOn { ColorAnimation { duration: root.themeFade } }
        property color litOff: root.look.litOff
        Behavior on litOff { ColorAnimation { duration: root.themeFade } }
        property color errorText: root.look.errorText
        Behavior on errorText { ColorAnimation { duration: root.themeFade } }
        property color cmdText: root.look.cmdText
        Behavior on cmdText { ColorAnimation { duration: root.themeFade } }
        property color scanText: root.look.scanText
        Behavior on scanText { ColorAnimation { duration: root.themeFade } }
        property color cmdDot: root.look.cmdDot
        Behavior on cmdDot { ColorAnimation { duration: root.themeFade } }
        property color scanDot: root.look.scanDot
        Behavior on scanDot { ColorAnimation { duration: root.themeFade } }
        property color cmdPrefix: root.look.cmdPrefix
        Behavior on cmdPrefix { ColorAnimation { duration: root.themeFade } }
        property color scanPrefix: root.look.scanPrefix
        Behavior on scanPrefix { ColorAnimation { duration: root.themeFade } }
        property color cmdElapsed: root.look.cmdElapsed
        Behavior on cmdElapsed { ColorAnimation { duration: root.themeFade } }
        property color scanElapsed: root.look.scanElapsed
        Behavior on scanElapsed { ColorAnimation { duration: root.themeFade } }
        property color selection: root.look.selection
        Behavior on selection { ColorAnimation { duration: root.themeFade } }
        property color selectedText: root.look.selectedText
        Behavior on selectedText { ColorAnimation { duration: root.themeFade } }
        property color badgeSurface: root.look.badgeSurface
        Behavior on badgeSurface { ColorAnimation { duration: root.themeFade } }
        property color badgeLine: root.look.badgeLine
        Behavior on badgeLine { ColorAnimation { duration: root.themeFade } }
        property color badgeIcon: root.look.badgeIcon
        Behavior on badgeIcon { ColorAnimation { duration: root.themeFade } }
        property color progressLabel: root.look.progressLabel
        Behavior on progressLabel { ColorAnimation { duration: root.themeFade } }
        property color progressDoneLabel: root.look.progressDoneLabel
        Behavior on progressDoneLabel { ColorAnimation { duration: root.themeFade } }
        property color progressDone: root.look.progressDone
        Behavior on progressDone { ColorAnimation { duration: root.themeFade } }
        property color track: root.look.track
        Behavior on track { ColorAnimation { duration: root.themeFade } }
        property color reportFill: root.look.reportFill
        Behavior on reportFill { ColorAnimation { duration: root.themeFade } }
        property color reportFillHover: root.look.reportFillHover
        Behavior on reportFillHover { ColorAnimation { duration: root.themeFade } }
        property color reportFillPressed: root.look.reportFillPressed
        Behavior on reportFillPressed { ColorAnimation { duration: root.themeFade } }
        property color reportLine: root.look.reportLine
        Behavior on reportLine { ColorAnimation { duration: root.themeFade } }
        property color reportLineHover: root.look.reportLineHover
        Behavior on reportLineHover { ColorAnimation { duration: root.themeFade } }
        property color reportIcon: root.look.reportIcon
        Behavior on reportIcon { ColorAnimation { duration: root.themeFade } }
        property color reportIconHover: root.look.reportIconHover
        Behavior on reportIconHover { ColorAnimation { duration: root.themeFade } }
        property color gearSurface: root.look.gearSurface
        Behavior on gearSurface { ColorAnimation { duration: root.themeFade } }
        property color gearOnLit: root.look.gearOnLit
        Behavior on gearOnLit { ColorAnimation { duration: root.themeFade } }
        property color gearWarn: root.look.gearWarn
        Behavior on gearWarn { ColorAnimation { duration: root.themeFade } }
        property color gearLabel: root.look.gearLabel
        Behavior on gearLabel { ColorAnimation { duration: root.themeFade } }
        property color rainHead: root.look.rainHead
        Behavior on rainHead { ColorAnimation { duration: root.themeFade } }
        property color rainBody: root.look.rainBody
        Behavior on rainBody { ColorAnimation { duration: root.themeFade } }
        property color rainTrail: root.look.rainTrail
        Behavior on rainTrail { ColorAnimation { duration: root.themeFade } }
        property color rainTail: root.look.rainTail
        Behavior on rainTail { ColorAnimation { duration: root.themeFade } }
        property color rainShade: root.look.rainShade
        Behavior on rainShade { ColorAnimation { duration: root.themeFade } }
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
            } else if (!root.restoreFocusedTask()) {
                root.beginFadeOut();
            }
        }
    }

    // A turn the overlay put back up by itself has lost its task. fogg says
    // what came of a task within a moment of it ending; failing that, move on.
    Timer {
        id: orphanTimer
        interval: 1500
        onTriggered: {
            if (root.phase === "thinking" && root.turnRestored && !root.taskLive(root.taskById(root.turnTaskId))
                    && !root.restoreFocusedTask())
                root.beginFadeOut();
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

    // Fire the dictation opening tick once presence has faded in so the ring is clearly perceived.
    Timer {
        id: openTickTimer
        interval: 45
        onTriggered: {
            if (root.isDictate && root.phase === "listening")
                root.dictateTick();
        }
    }

    // Surface a quiet caption only when a cold STT reload takes longer than ~700 ms.
    Timer {
        id: warmingCaptionTimer
        interval: 700
        onTriggered: {
            if (root.dictateWarming && root.caption.length === 0) {
                root.warmingCaptionShown = true;
                root.caption = "Warming up…";
                root.kind = "notice";
            }
        }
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

    PanelWindow {
        id: win

        readonly property real availW: screen && screen.width > 0 ? screen.width : 1920
        readonly property real availH: screen && screen.height > 0 ? screen.height : 1080
        readonly property real effectiveOrbSize: Math.max(72, Math.min(root.orbSize, Math.floor(Math.min(availW * 0.25, availH * 0.34))))
        readonly property real effectiveBottomGap: Math.min(root.bottomGap, Math.max(12, Math.floor(availH * 0.10)))
        readonly property real textWidth: Math.max(240, Math.min(620, availW - 48))
        readonly property real orbCenterY: height - effectiveBottomGap - effectiveOrbSize * 0.5
        readonly property bool holdingOpen: bubble.holdOpen || orbSettingsHit.hovered
                                            || lobeBHit.hovered || lobeCHit.hovered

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

        visible: root.fadingOut || root.snapOut || root.presence > 0.004 || root.phase !== "idle"
        onVisibleChanged: if (!visible) {
            openTickTimer.stop();
            warmingCaptionTimer.stop();
            spark.wane = 0;
            spark.dusk = 0;
            spark.countdownFade = 0;
            spark.gather = 0;
            spark.spin = 0;
            spark.tick = 0;
            matrixRain.mix = 0;
            root.warming = false;
            root.warmingCaptionShown = false;
            root.gatherActive = false;
            root.gatherTotalMs = 0;
            root.gatherRemainingMs = 0;
            root.gatherEndAt = 0;
            root.fadingOut = false;
            root.fadeOut = 0;
            root.snapOut = false;
            root.snapT = 0;
            root.fastSnap = false;
            root.voiceFlow = 0;
            root.voiceFlowHang = 0;
            root.mode = "fogg";
            root.syncCradleState(0, true);
            root.lobesSettle();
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
        // Wide enough for the text and three lobes, clamped to the active display so
        // 1080p@2x laptops, portrait monitors, and compact screens never clip.
        implicitWidth: Math.min(availW, Math.max(textWidth + 160, Math.round(effectiveOrbSize * 4)))
        implicitHeight: Math.min(availH, Math.round(effectiveBottomGap + effectiveOrbSize + 380))
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "fogg"
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
        // The transcription/command bubble, the orb bead and its side lobes accept pointer input;
        // the outer glow, and the bridge between the lobes, stay click-through.
        mask: Region {
            item: bubble.interactive ? bubble : null
            Region {
                item: orbSettingsHit.interactive ? orbSettingsHit : null
                shape: RegionShape.Ellipse
            }
            Region {
                item: lobeBHit.interactive ? lobeBHit : null
                shape: RegionShape.Ellipse
            }
            Region {
                item: lobeCHit.interactive ? lobeCHit : null
                shape: RegionShape.Ellipse
            }
        }

        FrameAnimation {
            id: animLoop
            property real visualAccum: 0
            property real rainAccum: 0
            property real caretAccum: 0
            property real caretPhase: 0
            running: win.visible
            onTriggered: {
                const dt = Math.min(frameTime, 0.05);
                const reduced = root.reduceMotion;
                const sw = root.softwareRender;
                const minVisualStep = reduced ? 0.10 : (sw ? 0.05 : 0.0);
                visualAccum += dt;
                const doVisual = minVisualStep <= 0 || visualAccum >= minVisualStep;
                const vdt = doVisual ? Math.min(visualAccum, 0.12) : 0;
                if (doVisual)
                    visualAccum = 0;

                if (doVisual) {
                    const goal = root.phase === "listening" || root.phase === "speaking" ? root.heard : 0;
                    // Quick to rise, slow to fall, like a level meter; during Instant Snap damp rapidly.
                    const fallRate = root.snapOut ? 20 : 5;
                    root.level += (goal - root.level) * Math.min(1, vdt * (goal > root.level ? 18 : fallRate));
                    if (!reduced && !root.snapOut) {
                        spark.time += vdt * (0.9 + 2.3 * root.level * (1.0 - 0.6 * spark.poise) + 0.7 * spark.think + 0.5 * spark.gather);
                        root.ribbonTime += vdt * (0.85 + 0.85 * root.voiceFlow + 0.35 * spark.think);
                        const gSpin = 1.0 * spark.gather + 4.2 * spark.gather * spark.gather;
                        spark.spin += vdt * (0.22 * spark.poise * (1.0 - spark.gather) + gSpin);
                    }
                    // Speech-gated flow envelope for ribbon shaders (380 ms attack, 1.6 s hang, 580 ms release).
                    if ((root.phase === "listening" || root.phase === "speaking") && !root.snapOut && !root.fadingOut) {
                        const voiceOn = root.phase === "speaking" ? (root.level >= 0.05) : (root.level >= 0.11);
                        if (voiceOn)
                            root.voiceFlowHang = 1.6;
                        else
                            root.voiceFlowHang = Math.max(0, root.voiceFlowHang - vdt);
                        const flowGoal = root.voiceFlowHang > 0 ? 1 : 0;
                        const flowTau = flowGoal > root.voiceFlow ? 0.38 : 0.58;
                        root.voiceFlow += (flowGoal - root.voiceFlow) * (1 - Math.exp(-vdt / flowTau));
                    } else {
                        root.voiceFlowHang = 0;
                        root.voiceFlow += (0 - root.voiceFlow) * (1 - Math.exp(-vdt / 0.30));
                    }
                    if (root.usesFogShader)
                        root.syncCradleState(vdt, root.presence <= 0.05 && !root.snapOut && !root.fadingOut);
                    if (spark.tick > 0)
                        spark.tick = reduced ? 0 : Math.max(0, spark.tick - vdt / 0.26);
                    // The lobes: dividing, pouring, melting back, and whatever each one's work looks like.
                    root.lobesStep(vdt);
                }

                // Breathing live-dictation caret (0.35..0.95 over 900 ms; throttled to ~16 Hz to avoid relayout churn).
                if (!reduced && bubble.writing && !root.polishing && !root.snapActive && win.visible) {
                    caretAccum += dt;
                    if (caretAccum >= 0.06) {
                        caretPhase = (caretPhase + caretAccum * (Math.PI * 2 / 0.90)) % (Math.PI * 2);
                        caretAccum = 0;
                        bubble.caretAlpha = 0.65 + 0.30 * Math.sin(caretPhase);
                    }
                } else {
                    caretAccum = 0;
                    caretPhase = 0;
                    if (bubble.caretAlpha !== 0.85)
                        bubble.caretAlpha = 0.85;
                }

                // Matrix-style falling green command characters around the orb while a command executes.
                // Disabled under reduced motion; throttled to ~12 fps under software rendering.
                if (reduced) {
                    if (matrixRain.mix !== 0)
                        matrixRain.mix = 0;
                } else {
                    const mGoal = root.matrixActive ? 1 : 0;
                    if (mGoal !== matrixRain.mix) {
                        const mRate = mGoal > matrixRain.mix ? 4.5 : 2.6;
                        matrixRain.mix = mGoal > matrixRain.mix
                                         ? Math.min(1, matrixRain.mix + dt * mRate)
                                         : Math.max(0, matrixRain.mix - dt * mRate);
                    }
                    if (matrixRain.visible) {
                        rainAccum += dt;
                        if (!sw || rainAccum >= 0.08) {
                            matrixRain.rainTime += rainAccum;
                            rainAccum = 0;
                            matrixRain.requestPaint();
                        }
                    } else {
                        rainAccum = 0;
                    }
                }
                // Instant Snap exit: 140 ms dictation / 120 ms fast-path zero-spin contraction (80 ms linear under reduceMotion).
                if (root.snapOut) {
                    root.snapT = Math.min(root.activeSnapDur, root.snapT + dt);
                    if (spark.gather > 0)
                        spark.gather = Math.max(0, spark.gather - Math.max(spark.gather * 16, 2.5) * dt);
                    if (root.snapT >= root.activeSnapDur) {
                        root.snapT = root.activeSnapDur;
                        root.snapOut = false;
                        spark.gather = 0;
                    }
                    return;
                }
                // Quiet fade-out after a response display timeout.
                if (root.fadingOut) {
                    const fadeDur = reduced ? 0.20 : (root.isDictate ? 0.26 : 0.70);
                    root.fadeOut = Math.min(1, root.fadeOut + dt / fadeDur);
                    if (root.fadeOut >= 1) {
                        root.fadingOut = false;
                        spark.gather = 0;
                    }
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
                // Latched pause-to-send: light winds inward into a pinwheel; any voice snaps it back open.
                if (root.gatherCounting) {
                    root.gatherRemainingMs = Math.max(0, root.gatherEndAt - Date.now());
                    const gWant = (1.0 - Math.pow(1.0 - root.gatherProgress, 1.6)) * (1.0 - awake);
                    const gGap = gWant - spark.gather;
                    const gRate = Math.max(Math.abs(gGap) * (gGap < 0 ? 16 : 6), 1.2);
                    spark.gather += Math.sign(gGap) * Math.min(Math.abs(gGap), gRate * dt);
                } else if (root.polishing) {
                    if (spark.gather > 0)
                        spark.gather = Math.max(0, spark.gather - Math.max(spark.gather * 16, 2.5) * dt);
                } else if (root.dictateWarming) {
                    // Cold STT warmup: subtle gentle inward shimmer until streaming is ready.
                    const wGoal = reduced ? 0.25 : (0.24 + 0.10 * (0.5 + 0.5 * Math.sin(spark.time * 2.2)));
                    spark.gather += (wGoal - spark.gather) * Math.min(1, dt * 6);
                } else if (root.phase === "thinking") {
                    if (spark.gather > 0)
                        spark.gather = Math.max(0, spark.gather - dt / 0.42);
                } else if (spark.gather > 0) {
                    spark.gather = Math.max(0, spark.gather - Math.max(spark.gather * 16, 2.5) * dt);
                }
            }
        }

        // Matrix-style falling code letters of the active command around the orb, in the theme's terminal green.
        Canvas {
            id: matrixRain

            property real mix: 0
            property real rainTime: 0
            readonly property real mixSmooth: {
                const t = Math.max(0, Math.min(1, mix));
                return t * t * (3 - 2 * t);
            }

            width: Math.min(parent.width, Math.round(win.effectiveOrbSize * 2.55))
            height: Math.round(win.effectiveOrbSize * 1.50)
            x: Math.round((parent.width - width) / 2)
            y: Math.min(parent.height - height, Math.max(0, Math.round(win.orbCenterY - height / 2)))
            opacity: mixSmooth * root.presence * root.fadeAlpha * spark.countdownAlpha
            visible: !root.reduceMotion && opacity > 0.004 && root.matrixCommand.length > 0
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
                const orbR = win.effectiveOrbSize * 0.46;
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

                // The rain's colours: behind each letter, its head, the one
                // after it, and a tail going from one colour out to another.
                const rgb = c => "rgba(" + Math.round(c.r * 255) + ", " + Math.round(c.g * 255) + ", " + Math.round(c.b * 255) + ", ";
                const shade = rgb(ui.rainShade), head = rgb(ui.rainHead), next = rgb(ui.rainBody);
                const near = ui.rainTrail, far = ui.rainTail;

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

                            const dist = root.isSilkStyle
                                         ? Math.hypot((cxPos - ocx) / 1.45, (cyPos - ocy) / 0.34)
                                         : Math.hypot(cxPos - ocx, cyPos - ocy);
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

                            ctx.fillStyle = shade + (a * 0.55).toFixed(3) + ")";
                            ctx.fillText(ch, cxPos + 0.8, cyPos + 0.8);

                            if (k === 0) {
                                ctx.fillStyle = head + Math.min(1, a * 0.98).toFixed(3) + ")";
                            } else if (k === 1) {
                                ctx.fillStyle = next + (a * 0.94).toFixed(3) + ")";
                            } else {
                                const cr = Math.round((far.r + (near.r - far.r) * trailT) * 255);
                                const cg = Math.round((far.g + (near.g - far.g) * trailT) * 255);
                                const cb = Math.round((far.b + (near.b - far.b) * trailT) * 255);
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

            // The bead takes the middle of this item, one orbSize across; the
            // lobes of its other tasks sit either side of it, and the rest is glow.
            width: win.effectiveOrbSize * 4
            height: win.effectiveOrbSize * 2.2
            x: (parent.width - width) / 2
            y: win.orbCenterY - height / 2
            // Only Original Orb and Nestled Cradle have a bead. Fog Ribbon never
            // draws one, not even over a live task: its light is the mist's own.
            readonly property real styleAlpha: root.isOrbStyle ? 1 : (root.isCradleStyle ? root.cradleOrbVis : 0)
            opacity: root.presence * root.fadeAlpha * root.snapAlpha * countdownAlpha * styleAlpha
            visible: opacity > 0.004 && (root.isOrbStyle || root.isCradleStyle)
            scale: (root.isDictate ? (0.84 + 0.16 * root.presence) : (0.7 + 0.3 * root.presence)) * (root.isOrbStyle ? root.snapScale : 1)

            property real countdownFade: 0 // 0 solid -> 1 faded (75%..100% of follow-up countdown)
            readonly property real countdownAlpha: {
                const t = Math.max(0, Math.min(1, countdownFade));
                return 1 - (t * t * (3 - 2 * t));
            }

            property real time: 0
            property real level: root.level * (1.0 - 0.45 * poise)
            // Thinking and waiting for a yes belong to the turn, and so to the
            // lobe in the middle. When another lobe takes the middle it goes on
            // from what it was showing (`thinkBias`, `askGate`: see lobeSwap()).
            // Dictation's polish is the pinwheel alone (`gather`), not the thinking ring.
            property real thinkPhase: root.phase === "thinking" && !root.polishing ? 1 : 0
            property real thinkBias: 0
            readonly property real cradleTaskThink: (root.isCradleStyle && root.isDictate && root.hasLiveTask) ? 1 : 0
            property real think: Math.max(0, Math.min(1, thinkPhase + thinkBias + cradleTaskThink))
            property real flash: 0
            property real alarm: root.phase === "error" ? 1 : 0
            property real voice: root.phase === "speaking" ? 1 : 0
            property real wane: 0    // driven each frame above
            property real dusk: 0
            property real askPhase: root.confirm ? 1 : 0
            property real askGate: 1
            property real ask: askPhase * askGate
            property bool swapping: false
            // The item's size in bead diameters, and the lobes: written every
            // frame by root.lobesPush(). At rest, one round bead in the middle.
            property vector4d frame: Qt.vector4d(width / Math.max(1, win.effectiveOrbSize), height / Math.max(1, win.effectiveOrbSize), 0, 0)
            property vector4d bond: Qt.vector4d(0.12, 0, 0.12, 0)
            property vector4d lobeA: Qt.vector4d(0, 0, 0.5, 0)
            property vector4d vibeA: Qt.vector4d(0, 0, 0, 0)
            property vector4d flowA: Qt.vector4d(0, 1, 0, 0)
            property vector4d poseA: Qt.vector4d(0, 0, 0, 0)
            property vector4d lobeB: Qt.vector4d(0, 0, 0, 0)
            property vector4d vibeB: Qt.vector4d(0, 0, 0, 0)
            property vector4d flowB: Qt.vector4d(0, 1, 0, 0)
            property vector4d poseB: Qt.vector4d(0, 0, 0, 0)
            property vector4d lobeC: Qt.vector4d(0, 0, 0, 0)
            property vector4d vibeC: Qt.vector4d(0, 0, 0, 0)
            property vector4d flowC: Qt.vector4d(0, 1, 0, 0)
            property vector4d poseC: Qt.vector4d(0, 0, 0, 0)
            property real poise: (root.phase === "listening" && root.latched) ? 1 : 0
            property real gather: 0  // driven each frame above
            property real spin: 0    // driven each frame above
            property real tick: 0    // set to 1 by root.dictateTick(), run down each frame above
            property color c1: root.palette[0]
            property color c2: root.palette[1]
            property color c3: root.palette[2]
            property color c4: root.palette[3]
            // The glass, code's colour, an error's and dictation's; and whether
            // the bead is dark glass (0) or, on a light desktop, a pearl (1).
            property color bodyCol: root.look.body
            property color rainCol: root.look.rain
            property color alarmCol: root.look.alarm
            property color iceCol: root.look.frost
            property real lightMode: root.look.light

            Behavior on c1 { ColorAnimation { duration: root.themeFade } }
            Behavior on c2 { ColorAnimation { duration: root.themeFade } }
            Behavior on c3 { ColorAnimation { duration: root.themeFade } }
            Behavior on c4 { ColorAnimation { duration: root.themeFade } }
            Behavior on bodyCol { ColorAnimation { duration: root.themeFade } }
            Behavior on rainCol { ColorAnimation { duration: root.themeFade } }
            Behavior on alarmCol { ColorAnimation { duration: root.themeFade } }
            Behavior on iceCol { ColorAnimation { duration: root.themeFade } }
            Behavior on lightMode { NumberAnimation { duration: root.themeFade } }

            Behavior on thinkPhase {
                NumberAnimation { duration: 420; easing.type: Easing.InOutQuad }
            }
            Behavior on poise {
                NumberAnimation { duration: 400; easing.type: Easing.InOutQuad }
            }
            Behavior on alarm {
                NumberAnimation { duration: 220 }
            }
            Behavior on voice {
                NumberAnimation { duration: 320; easing.type: Easing.InOutQuad }
            }
            Behavior on askPhase {
                enabled: !spark.swapping
                NumberAnimation { duration: 320; easing.type: Easing.InOutQuad }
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
            NumberAnimation {
                id: tapFlashAnim
                target: spark
                property: "flash"
                from: 0.30
                to: 0
                duration: 550
                easing.type: Easing.OutCubic
            }

            fragmentShader: Qt.resolvedUrl("spark.frag.qsb")
        }

        // Nestled Cradle & Fog Ribbon. "cradle": a silk-laced mist ribbon, and a
        // reactive bed under the seated orb. "fog": the mist alone (`hearth` 1), a
        // grounded bank with a light of its own inside it, no orb and no silk.
        // Both clear inward to a warm wisp on follow-up dissipation.
        ShaderEffect {
            id: fogRibbon

            width: win.effectiveOrbSize * 4
            height: win.effectiveOrbSize * 2.2
            x: (parent.width - width) / 2
            y: win.orbCenterY - height / 2
            opacity: root.usesFogShader
                     ? (root.presence * root.fadeAlpha * spark.countdownAlpha * (1 - 0.85 * root.snapProgress * root.snapProgress))
                     : 0
            visible: root.usesFogShader && opacity > 0.004

            property real time: root.ribbonTime
            property real level: root.level
            property real flow: root.voiceFlow
            property real poise: spark.poise
            property real tick: spark.tick
            property real snap: root.snapProgress
            property real wane: spark.wane
            property real dusk: spark.dusk
            property real lightMode: spark.lightMode
            property real silkMix: root.isFogStyle ? 0.0 : 0.55
            property real density: root.isFogStyle ? 0.12 : 0.0
            property real wake: root.cradleWake
            property real condense: 0.0
            property real veil: 0.0
            property real code: matrixRain.mixSmooth
            property real hearth: root.isFogStyle ? 1.0 : 0.0
            property vector4d frame: Qt.vector4d(width / Math.max(1, win.effectiveOrbSize),
                                                 height / Math.max(1, win.effectiveOrbSize),
                                                 root.cradleHorizonY,
                                                 (root.isCradleStyle && root.cradleOrbVis > 0.004) ? 1.0 : 0.0)
            property vector4d orbGlow: Qt.vector4d(spark.lobeA.x, spark.lobeA.y, spark.lobeA.z, root.cradleOrbVis)
            property vector4d orbB: Qt.vector4d(spark.lobeB.x, spark.lobeB.y, spark.lobeB.z, root.cradleOrbVis)
            property vector4d orbC: Qt.vector4d(spark.lobeC.x, spark.lobeC.y, spark.lobeC.z, root.cradleOrbVis)
            property color c1: spark.c1
            property color c2: spark.c2
            property color c3: spark.c3
            property color c4: spark.c4
            property color bodyCol: spark.bodyCol
            property color rainCol: spark.rainCol

            Behavior on silkMix {
                NumberAnimation { duration: root.reduceMotion ? 0 : 220; easing.type: Easing.InOutQuad }
            }
            Behavior on density {
                NumberAnimation { duration: root.reduceMotion ? 0 : 220; easing.type: Easing.InOutQuad }
            }
            Behavior on hearth {
                NumberAnimation { duration: root.reduceMotion ? 0 : 220; easing.type: Easing.InOutQuad }
            }

            fragmentShader: Qt.resolvedUrl("fogg_ribbon.frag.qsb")
        }

        // Full-colour Silk Ribbon: all dictation and agent states rendered along a
        // calligraphic four-filament horizon (no monochrome desaturation).
        ShaderEffect {
            id: silkRibbon

            width: win.effectiveOrbSize * 4
            height: win.effectiveOrbSize * 2.2
            x: (parent.width - width) / 2
            y: win.orbCenterY - height / 2
            opacity: root.isSilkStyle
                     ? (root.presence * root.fadeAlpha * spark.countdownAlpha * (1 - 0.70 * root.snapProgress * root.snapProgress))
                     : 0
            visible: root.isSilkStyle && opacity > 0.004

            property real time: root.ribbonTime
            property real level: root.level
            property real flow: root.voiceFlow
            property real think: spark.think
            property real flash: spark.flash
            property real alarm: spark.alarm
            property real voice: spark.voice
            property real wane: spark.wane
            property real dusk: spark.dusk
            property real ask: spark.ask
            property real poise: spark.poise
            property real lightMode: spark.lightMode
            property real tick: spark.tick
            property real snap: root.snapProgress
            property vector4d frame: spark.frame
            property vector4d lobeA: spark.lobeA
            property vector4d vibeA: spark.vibeA
            property vector4d poseA: spark.poseA
            property vector4d lobeB: spark.lobeB
            property vector4d poseB: spark.poseB
            property vector4d lobeC: spark.lobeC
            property vector4d poseC: spark.poseC
            property color c1: spark.c1
            property color c2: spark.c2
            property color c3: spark.c3
            property color c4: spark.c4
            property color bodyCol: spark.bodyCol
            property color alarmCol: spark.alarmCol

            fragmentShader: Qt.resolvedUrl("silk_ribbon.frag.qsb")
        }

        // Circular click target over the orb bead to open Fogg settings.
        Item {
            id: orbSettingsHit

            readonly property bool interactive: root.phase !== "idle" && win.visible
            readonly property bool hovered: orbSettingsMouse.containsMouse

            width: win.effectiveOrbSize
            height: win.effectiveOrbSize
            x: (parent.width - width) / 2
            y: parent.height - win.effectiveBottomGap - win.effectiveOrbSize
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
                    if (root.isSilkStyle || (root.usesFogShader && root.cradleOrbVis < 0.2)) {
                        root.openSettings();
                        return;
                    }
                    const dx = mouse.x - width * 0.5;
                    const dy = mouse.y - height * 0.5;
                    if (dx * dx + dy * dy <= (width * 0.5) * (width * 0.5))
                        root.openSettings();
                }
                // With more than one task running, the wheel turns the focus through them.
                onWheel: function(wheel) {
                    if (root.liveTasks.length < 2) {
                        wheel.accepted = false;
                        return;
                    }
                    const delta = wheel.angleDelta.y !== 0 ? wheel.angleDelta.y : wheel.pixelDelta.y;
                    const now = Date.now();
                    if (delta === 0 || now - root.wheelFocusAt < 150)
                        return;
                    root.wheelFocusAt = now;
                    root.focusTask(delta > 0 ? "prev" : "next");
                }
            }
        }

        // The side lobes: a click brings that task into focus, and under the
        // cursor the lobe swells a little and leans toward it.
        LobeHit {
            id: lobeBHit

            taskId: root.lobeBTask
            interactive: taskId !== "" && root.phase !== "idle" && win.visible
            width: win.effectiveOrbSize * 0.62
            height: width
            x: (parent.width - width) / 2 + root.seatX(1) * win.effectiveOrbSize
            y: win.orbCenterY - height / 2
            onMoved: (dx, dy) => root.lobeHover(1, true, dx / win.effectiveOrbSize, dy / win.effectiveOrbSize)
            onAway: root.lobeHover(1, false, 0, 0)
            onDipped: root.lobeDip(1)
            onChosen: root.focusTask(taskId)
        }

        LobeHit {
            id: lobeCHit

            taskId: root.lobeCTask
            interactive: taskId !== "" && root.phase !== "idle" && win.visible
            width: win.effectiveOrbSize * 0.62
            height: width
            x: (parent.width - width) / 2 + root.seatX(2) * win.effectiveOrbSize
            y: win.orbCenterY - height / 2
            onMoved: (dx, dy) => root.lobeHover(2, true, dx / win.effectiveOrbSize, dy / win.effectiveOrbSize)
            onAway: root.lobeHover(2, false, 0, 0)
            onDipped: root.lobeDip(2)
            onChosen: root.focusTask(taskId)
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
            y: Math.min(parent.height - height - 8, Math.round(win.orbCenterY + win.effectiveOrbSize * 0.54))
            width: 26
            height: 26
            radius: 13
            color: ui.badgeSurface
            border.width: 1
            border.color: ui.badgeLine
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
                property color ink: ui.badgeIcon
                onInkChanged: requestPaint()
                onVisibleChanged: if (visible) requestPaint()
                Component.onCompleted: requestPaint()
                onPaint: {
                    const ctx = getContext("2d");
                    ctx.clearRect(0, 0, width, height);
                    // Speaker silhouette
                    ctx.fillStyle = "" + ink;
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
                    ctx.strokeStyle = "" + ink;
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
            // breathing caret after them, where fogg's own hearing is dim and slanted.
            property real caretAlpha: 0.85
            readonly property bool writing: root.isDictate && (root.phase === "listening" || root.polishing || root.snapActive)
                                            && root.kind === "heard"
            readonly property string displayCaption: root.isCommand ? root.commandDisplayText : root.caption
            readonly property bool hasSpeech: root.isCommand
                                              ? root.commandDisplayText.length > 0
                                              : ((root.caption.length > 0 || root.said.length > 0) || root.progressVisible)
            readonly property bool wanted: hasSpeech && root.phase !== "idle"
            readonly property bool fadeShowing: root.fadingOut
                                                && hasSpeech
                                                && root.fadeAlpha > 0.004
            readonly property bool snapShowing: root.snapActive
                                                && hasSpeech
                                                && root.snapBubbleAlpha > 0.004
            // The reply, command, heard words, clipboard fallback, or error on screen is what a click copies;
            // otherwise fall back to the user's words shown above it.
            readonly property bool captionCopyable: displayCaption.length > 0
                && (root.kind === "answer" || root.kind === "heard" || root.kind === "clipboard"
                    || root.isCommand || root.phase === "error")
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
            y: Math.max(8, parent.height - win.effectiveBottomGap - win.effectiveOrbSize - 26 - height) + root.snapBubbleSink
            transform: Scale {
                origin.x: bubble.width * 0.5
                origin.y: bubble.height * 0.5
                xScale: root.snapBubbleScale
                yScale: root.snapBubbleScale
            }
            width: Math.min(parent.width - 16, Math.max(tourDots.visible ? tourDots.width : 0,
                            captionRow.visible ? captionRow.width : 0,
                            saidLine.visible ? saidLine.width : 0,
                            gearRow.visible ? gearRow.width : 0,
                            progressBox.visible ? progressBox.width : 0) + 36)
            height: lines.height + 20
            radius: Math.min(height / 2, 20)
            color: root.scanCommand
                   ? (bubble.holdOpen ? ui.scanSurfaceHover : ui.scanSurface)
                   : root.runningCommand
                   ? (bubble.holdOpen ? ui.cmdSurfaceHover : ui.cmdSurface)
                   : (bubble.canCopy && bubble.holdOpen ? ui.surfaceHover : ui.surface)
            border.width: 1
            border.color: root.copiedFeedback ? (root.isDictate ? (root.isOrbStyle ? Qt.rgba(root.ice.r, root.ice.g, root.ice.b, 0.85)
                                                                                   : Qt.rgba(spark.c1.r, spark.c1.g, spark.c1.b, 0.85))
                                                 : root.scanCommand ? ui.scanCopiedLine
                                                 : root.runningCommand ? ui.cmdCopiedLine : ui.copiedLine)
                        : root.phase === "error" ? ui.errorLine
                        : root.confirm ? Qt.rgba(spark.c4.r, spark.c4.g, spark.c4.b, 0.55)
                        : root.scanCommand ? (bubble.holdOpen ? ui.scanLineHover : ui.scanLine)
                        : root.runningCommand ? (bubble.holdOpen ? ui.cmdLineHover : ui.cmdLine)
                        : root.kind === "clipboard" ? (root.isOrbStyle ? Qt.rgba(root.ice.r, root.ice.g, root.ice.b, 0.78)
                                                                       : Qt.rgba(spark.c1.r, spark.c1.g, spark.c1.b, 0.78))
                        : root.isDictate ? (root.isOrbStyle ? Qt.rgba(root.ice.r, root.ice.g, root.ice.b, bubble.holdOpen ? 0.50 : 0.32)
                                                            : Qt.rgba(spark.c1.r, spark.c1.g, spark.c1.b, bubble.holdOpen ? 0.50 : 0.32))
                        : bubble.holdOpen ? ui.lineHover
                        : root.followupEnding ? Qt.rgba(spark.c4.r, spark.c4.g, spark.c4.b, 0.30)
                        : ui.line
            opacity: wanted ? 1 : (snapShowing ? root.snapBubbleAlpha : (fadeShowing ? root.fadeAlpha : 0))
            visible: opacity > 0.004
            Behavior on width {
                enabled: !root.reduceMotion && bubble.writing && !root.snapActive && bubble.opacity > 0.5 && win.visible
                NumberAnimation { duration: 90; easing.type: Easing.OutCubic }
            }
            Behavior on opacity {
                enabled: !root.fadingOut && !root.snapActive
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
                                    color: dot.tinted ? root.paletteAt(dot.x / dot.span) : ui.text
                                    Behavior on color { ColorAnimation { duration: 180 } }
                                }
                                GradientStop {
                                    position: 1
                                    color: dot.tinted ? root.paletteAt((dot.x + dot.width) / dot.span) : ui.text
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
                    color: saidMouse.containsMouse ? ui.saidTextHover : ui.saidText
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
                        color: root.scanCommand ? ui.scanDot : ui.cmdDot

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
                        color: root.scanCommand ? ui.scanPrefix : ui.cmdPrefix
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
                        readonly property real maxWritingHeight: 120
                        width: Math.min(Math.ceil(label.implicitWidth) + (label.useEdit ? 6 : 0), maxWidth)
                        height: label.useEdit ? captionFlick.height
                              : (bubble.writing ? Math.min(label.height, maxWritingHeight) : label.height)
                        clip: bubble.writing && !label.useEdit
                        readonly property real actionBtnH: reportBtn.visible ? reportBtn.height : 0
                        y: actionBtnH > 0 && height < actionBtnH ? Math.round((actionBtnH - height) / 2) : 0

                        Text {
                            id: label

                            readonly property bool lighting: root.phase === "speaking" && root.spoken >= 0
                            readonly property bool useEdit: bubble.canCopy
                                                            && ((!lighting && root.kind !== "heard" && !root.runningCommand) || bubble.holdOpen)
                            readonly property bool multiLineWriting: bubble.writing
                                && (lineCount > 1 || bubble.displayCaption.length > 48 || bubble.displayCaption.indexOf("\n") >= 0)

                            width: Math.min(implicitWidth, captionBox.maxWidth)
                            y: (!useEdit && bubble.writing && height > captionBox.height) ? (captionBox.height - height) : 0
                            opacity: useEdit ? 0 : 1
                            textFormat: lighting || (bubble.writing && !root.polishing && !root.snapActive) ? Text.StyledText : Text.PlainText
                            text: lighting ? root.lit(bubble.displayCaption, root.spoken)
                                : (bubble.writing && !root.polishing && !root.snapActive)
                                    ? root.plain(bubble.displayCaption) + '<font color="' + root.caretHex(root.reduceMotion ? 0.85 : bubble.caretAlpha) + '">▏</font>'
                                : bubble.displayCaption
                            color: root.phase === "error" ? ui.errorText
                                 : root.scanCommand ? ui.scanText
                                 : root.runningCommand ? ui.cmdText
                                 : (root.kind === "clipboard" || root.kind === "lock" || bubble.writing) ? ui.writingText
                                 : root.kind === "heard" ? ui.heardText : ui.text
                            font.family: "monospace"
                            font.pixelSize: root.kind === "answer" ? 16
                                          : (bubble.writing || root.kind === "clipboard" || root.kind === "lock") ? 15 : 14
                            font.italic: root.kind === "heard" && !bubble.writing
                            horizontalAlignment: (root.runningCommand || multiLineWriting) ? Text.AlignLeft : Text.AlignHCenter
                            wrapMode: Text.Wrap
                            maximumLineCount: root.kind === "answer" ? 9 : bubble.writing ? 100 : root.kind === "heard" ? 5 : 2
                            elide: bubble.writing ? Text.ElideNone : Text.ElideRight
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
                                color: root.phase === "error" ? ui.errorText
                                     : root.scanCommand ? ui.scanText
                                     : root.runningCommand ? ui.cmdText
                                     : (root.kind === "clipboard" || root.kind === "lock" || bubble.writing) ? ui.writingText
                                     : root.kind === "heard" ? ui.heardText : ui.text
                                selectionColor: ui.selection
                                selectedTextColor: ui.selectedText
                                font.family: "monospace"
                                font.pixelSize: root.kind === "answer" ? 16
                                              : (bubble.writing || root.kind === "clipboard" || root.kind === "lock") ? 15 : 14
                                font.italic: root.kind === "heard" && !bubble.writing
                                horizontalAlignment: (root.runningCommand || label.multiLineWriting) ? TextEdit.AlignLeft : TextEdit.AlignHCenter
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
                        color: root.scanCommand ? ui.scanElapsed : ui.cmdElapsed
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
                        color: reportMouse.pressed ? ui.reportFillPressed
                             : reportMouse.containsMouse ? ui.reportFillHover
                             : ui.reportFill
                        border.width: 1
                        border.color: reportMouse.containsMouse ? ui.reportLineHover : ui.reportLine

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
                            property color iconColor: reportMouse.containsMouse ? ui.reportIconHover : ui.reportIcon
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
                    ink: ui.text
                    label: ui.gearLabel
                    surface: ui.gearSurface
                    onLit: ui.gearOnLit
                    warn: ui.gearWarn
                    mic: root.gearMic
                    speaker: root.gearSpeaker
                    target: root.gearTarget
                    level: root.level
                    live: win.visible
                    onTest: what => root.tourCommand("test_" + what)
                }

                // Live inline progress bar (e.g. background Kokoro voice or STT installation).
                Column {
                    id: progressBox

                    anchors.horizontalCenter: parent.horizontalCenter
                    visible: root.progressVisible && root.phase !== "idle"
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
                            color: root.progressDone ? ui.progressDoneLabel : ui.progressLabel
                            font.family: "monospace"
                            font.pixelSize: 11
                            elide: Text.ElideRight
                        }

                        Text {
                            id: progressPctTxt
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            text: Math.round(root.progressValue * 100) + "%"
                            color: root.progressDone ? ui.progressDone : root.core
                            font.family: "monospace"
                            font.pixelSize: 11
                            font.bold: true
                        }
                    }

                    Rectangle {
                        width: parent.width
                        height: 5
                        radius: 2.5
                        color: ui.track
                        clip: true

                        Rectangle {
                            height: parent.height
                            radius: parent.radius
                            width: root.progressValue > 0 ? Math.max(6, parent.width * root.progressValue) : 0
                            color: root.progressDone ? ui.progressDone : root.core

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

            // Brief accent flash overlay inside the bubble on click-to-copy or dictation transfer.
            Rectangle {
                id: copyFlash

                anchors.fill: parent
                radius: bubble.radius
                color: root.isDictate ? root.ice : root.scanCommand ? ui.scanDot : root.runningCommand ? ui.cmdDot : spark.c1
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

    HudOverlay {
        id: hudOverlay

        surfaceColor: ui.surface
        lineColor: ui.line
        textColor: ui.text
        mutedTextColor: ui.saidText
        accentColor: spark.c1
        accentSecondary: spark.c4
        reduceMotion: root.reduceMotion
        softwareRender: root.softwareRender
    }
}
