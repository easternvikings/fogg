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
    property bool gatherActive: false
    property real gatherTotalMs: 0
    property real gatherRemainingMs: 0
    property double gatherEndAt: 0
    readonly property bool gatherCounting: phase === "listening" && latched && !isDictate && gatherActive && gatherTotalMs > 0
    readonly property real gatherProgress: gatherTotalMs > 0
                                           ? Math.max(0, Math.min(1, 1 - gatherRemainingMs / gatherTotalMs))
                                           : 0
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
    // Motion / rendering portability: Service.qml binds reduceMotion to Omarchy's
    // Style.reduceMotion, and softwareRender activates automatically on CPU/VM GL.
    property bool reduceMotion: false
    property bool softwareRender: Quickshell.env("LIBGL_ALWAYS_SOFTWARE") === "1"
                                  || Quickshell.env("FOGG_SOFTWARE_RENDER") === "1"
    property bool voxtypeBridgeChecked: false
    property bool voxtypeBridgeAvailable: false

    property real presence: (phase === "idle" && !fadingOut) ? 0 : 1
    Behavior on presence {
        NumberAnimation { duration: root.reduceMotion ? 0 : 180; easing.type: Easing.OutCubic }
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
        hideDeferred = false;
        clearDeferred = false;
        followup = false;
        followupPaused = false;
        followupTotalMs = 0;
        followupRemainingMs = 0;
        followupEndAt = 0;
        latched = false;
        gatherActive = false;
        gatherTotalMs = 0;
        gatherRemainingMs = 0;
        gatherEndAt = 0;
        nativeLevels = false;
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
        phase = "thinking";
        fadingOut = false;
        fadeOut = 0;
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
        // task running beneath it keeps its ring going under the ice.
        b.aLens = i === 0 && isDictate ? 1 : 0;
        b.aUnder = i === 0 && isDictate && has && b.state === "running" && v !== "code" && v !== "scan" ? 1 : 0;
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
            spark["lobe" + names[i]] = Qt.vector4d(x, -0.02 * tq, Math.max(0, b.r * size), b.rich);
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
        hideDeferred = false;
        clearDeferred = false;
        followup = false;
        followupPaused = false;
        followupTotalMs = 0;
        followupRemainingMs = 0;
        followupEndAt = 0;
        confirm = false;
        latched = false;
        gatherActive = false;
        gatherTotalMs = 0;
        gatherRemainingMs = 0;
        gatherEndAt = 0;
        nativeLevels = false;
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
            if (s.colors && s.colors.length === 4) palette = s.colors;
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
        const wasIdle = phase === "idle";
        const wasHidden = !win.visible;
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
        gatherActive = false;
        gatherTotalMs = 0;
        gatherRemainingMs = 0;
        gatherEndAt = 0;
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
            if (m.tap_send && wasPhase === "listening")
                tapFlashAnim.restart();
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

    // Only probe once (lazily, if a legacy voxtype turn actually asks for audio levels)
    // so we never spam failed `voxtype-audio-bridge` spawns on modern native-STT installs.
    Process {
        id: voxtypeBridgeProbe
        command: ["sh", "-c", "command -v voxtype-audio-bridge >/dev/null 2>&1"]
        running: root.phase === "listening" && !root.isDictate && !root.nativeLevels && !root.voxtypeBridgeChecked
        onExited: function(exitCode) {
            root.voxtypeBridgeChecked = true;
            root.voxtypeBridgeAvailable = (exitCode === 0);
        }
    }

    Process {
        command: ["voxtype-audio-bridge"]
        // Native streaming / dictation records with fogg's own recorder, which sends its level here.
        running: root.phase === "listening" && !root.isDictate && !root.nativeLevels && root.voxtypeBridgeAvailable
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

        visible: root.fadingOut || root.presence > 0.004 || root.phase !== "idle"
        onVisibleChanged: if (!visible) {
            spark.wane = 0;
            spark.dusk = 0;
            spark.countdownFade = 0;
            spark.gather = 0;
            spark.spin = 0;
            matrixRain.mix = 0;
            root.gatherActive = false;
            root.gatherTotalMs = 0;
            root.gatherRemainingMs = 0;
            root.gatherEndAt = 0;
            root.fadingOut = false;
            root.fadeOut = 0;
            root.mode = "fogg";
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
                    // Quick to rise, slow to fall, like a level meter.
                    root.level += (goal - root.level) * Math.min(1, vdt * (goal > root.level ? 18 : 5));
                    if (!reduced) {
                        spark.time += vdt * (0.9 + 2.3 * root.level * (1.0 - 0.6 * spark.poise) + 0.7 * spark.think + 0.5 * spark.gather);
                        const gSpin = 1.0 * spark.gather + 4.2 * spark.gather * spark.gather;
                        spark.spin += vdt * (0.22 * spark.poise * (1.0 - spark.gather) + gSpin);
                    }
                    // The lobes: dividing, pouring, melting back, and whatever each one's work looks like.
                    root.lobesStep(vdt);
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
                // Quiet fade-out after a response display timeout.
                if (root.fadingOut) {
                    root.fadeOut = Math.min(1, root.fadeOut + dt / (reduced ? 0.25 : 0.70));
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
                // Latched pause-to-send: light winds inward into a pinwheel; any voice snaps it back open.
                if (root.gatherCounting) {
                    root.gatherRemainingMs = Math.max(0, root.gatherEndAt - Date.now());
                    const gWant = (1.0 - Math.pow(1.0 - root.gatherProgress, 1.6)) * (1.0 - awake);
                    const gGap = gWant - spark.gather;
                    const gRate = Math.max(Math.abs(gGap) * (gGap < 0 ? 16 : 6), 1.2);
                    spark.gather += Math.sign(gGap) * Math.min(Math.abs(gGap), gRate * dt);
                } else if (root.phase === "thinking") {
                    if (spark.gather > 0)
                        spark.gather = Math.max(0, spark.gather - dt / 0.42);
                } else if (spark.gather > 0) {
                    spark.gather = Math.max(0, spark.gather - Math.max(spark.gather * 16, 2.5) * dt);
                }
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

            // The bead takes the middle of this item, one orbSize across; the
            // lobes of its other tasks sit either side of it, and the rest is glow.
            width: win.effectiveOrbSize * 4
            height: win.effectiveOrbSize * 2.2
            x: (parent.width - width) / 2
            y: win.orbCenterY - height / 2
            opacity: root.presence * root.fadeAlpha * countdownAlpha
            scale: 0.7 + 0.3 * root.presence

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
            property real thinkPhase: root.phase === "thinking" ? 1 : 0
            property real thinkBias: 0
            property real think: Math.max(0, Math.min(1, thinkPhase + thinkBias))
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
            property real poise: (root.phase === "listening" && root.latched && !root.isDictate) ? 1 : 0
            property real gather: 0  // driven each frame above
            property real spin: 0    // driven each frame above
            property color c1: root.palette[0]
            property color c2: root.palette[1]
            property color c3: root.palette[2]
            property color c4: root.palette[3]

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
            y: Math.max(8, parent.height - win.effectiveBottomGap - win.effectiveOrbSize - 26 - height)
            width: Math.min(parent.width - 16, Math.max(tourDots.visible ? tourDots.width : 0,
                            captionRow.visible ? captionRow.width : 0,
                            saidLine.visible ? saidLine.width : 0,
                            gearRow.visible ? gearRow.width : 0,
                            progressBox.visible ? progressBox.width : 0) + 36)
            height: lines.height + 20
            radius: Math.min(height / 2, 20)
            color: root.scanCommand
                   ? (bubble.holdOpen ? Qt.rgba(0.022, 0.048, 0.072, 0.94) : Qt.rgba(0.016, 0.035, 0.055, 0.90))
                   : root.runningCommand
                   ? (bubble.holdOpen ? Qt.rgba(0.022, 0.056, 0.038, 0.94) : Qt.rgba(0.015, 0.042, 0.030, 0.90))
                   : (bubble.canCopy && bubble.holdOpen
                      ? Qt.rgba(0.052, 0.058, 0.095, 0.90)
                      : Qt.rgba(0.035, 0.038, 0.065, 0.86))
            border.width: 1
            border.color: root.copiedFeedback ? (root.scanCommand ? Qt.rgba(0.37, 0.86, 1.0, 0.85)
                                                 : root.runningCommand ? Qt.rgba(0.32, 1.0, 0.58, 0.85) : Qt.rgba(0.18, 0.84, 1.0, 0.78))
                        : root.phase === "error" ? Qt.rgba(1, 0.45, 0.4, 0.45)
                        : root.confirm ? Qt.rgba(spark.c4.r, spark.c4.g, spark.c4.b, 0.55)
                        : root.scanCommand ? (bubble.holdOpen ? Qt.rgba(0.28, 0.78, 1.0, 0.52) : Qt.rgba(0.28, 0.78, 1.0, 0.36))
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
                        color: root.scanCommand ? "#5fdcff" : "#44ff88"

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
                        color: root.scanCommand ? Qt.rgba(0.38, 0.84, 1.0, 0.80) : Qt.rgba(0.27, 0.91, 0.51, 0.78)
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
                                 : root.scanCommand ? "#d4f1ff"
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
                                     : root.scanCommand ? "#d4f1ff"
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
                        color: root.scanCommand ? Qt.rgba(0.59, 0.84, 1.0, 0.66) : Qt.rgba(0.55, 1.0, 0.72, 0.65)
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
                color: root.scanCommand ? "#5fdcff" : root.runningCommand ? "#44ff88" : root.palette[0]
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
