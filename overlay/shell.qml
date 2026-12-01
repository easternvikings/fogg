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
//       with "followup": true, "followup_ms": 60000, "followup_total_ms": 60000,
//       shows the circular follow-up progress ring around the spark
//   {"state": "partial", "text": "live transcript as you speak"}
//       updates the caption while listening, without resetting timers or carried text
//   {"state": "streaming", "text": "partial reply as model writes it", "heard": "..."}
//       streams reply words live above the spark while thinking/before TTS starts
//   {"state": "thinking", "text": "what was heard"}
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
// With the talk key the voice level comes straight from voxtype's recorder
// (voxtype-audio-bridge); after the wake word, fogg's listener sends it.

import QtQuick
import Quickshell
import Quickshell.Hyprland
import Quickshell.Io
import Quickshell.Wayland

ShellRoot {
    id: root

    property string phase: "idle"   // idle | listening | speaking | thinking | done | error
    property string caption: ""
    property string kind: ""        // heard | action | answer
    property string said: ""        // what the user said, kept above the caption
    property int spoken: -1         // characters of the caption said aloud so far; -1: not kept
    property bool followup: false   // follow-up listening window active (no wake word needed)
    property bool confirm: false    // awaiting spoken "yes" confirmation for a risky action
    property real followupTotalMs: 0
    property real followupRemainingMs: 0
    property double followupEndAt: 0
    property bool followupPaused: false
    readonly property bool followupActive: phase === "listening" && followup && !followupPaused && followupRemainingMs > 0
    readonly property real followupProgress: followupTotalMs > 0
                                             ? Math.max(0, Math.min(1, followupRemainingMs / followupTotalMs))
                                             : 0
    readonly property bool followupEnding: followupActive
                                           && (confirm || followupRemainingMs <= Math.min(10000, Math.max(3000, followupTotalMs * 0.25)))
    property real heard: 0          // latest level from the recorder, 0..1
    property real quiet: 0.02       // the microphone's noise floor, learned
    property real loud: 0.12        // and its level for speech
    property real level: 0          // the same, smoothed
    property real presence: phase === "idle" ? 0 : 1
    Behavior on presence {
        NumberAnimation { duration: 180; easing.type: Easing.OutCubic }
    }

    // Look, sent by fogg from the [overlay] section of its config.
    property real orbSize: 180
    property real bottomGap: 56
    property var palette: ["#2fd5ff", "#7a5cff", "#ff4d9d", "#ffb347"]
    property real sensitivity: 1.0

    readonly property string runDir: (Quickshell.env("XDG_RUNTIME_DIR") || "/tmp") + "/fogg"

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
        if (m.state === "partial") {
            if (phase === "listening" && typeof m.text === "string") {
                if (m.text.length > 0) {
                    clearTimer.stop();
                    said = "";
                    if (followup) {
                        followupPaused = true;
                        followupRing.requestPaint();
                    }
                }
                caption = m.text;
                kind = m.text ? "heard" : "";
            }
            return close;
        }
        if (m.state === "streaming") {
            if (typeof m.text === "string" && m.text.length > 0 && phase !== "speaking") {
                hideTimer.stop();
                clearTimer.stop();
                followup = false;
                followupPaused = false;
                if (typeof m.heard === "string")
                    said = m.heard;
                caption = m.text;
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
            if (typeof m.text === "string" && phase === "speaking")
                caption = m.text;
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
        }
        hideTimer.stop();
        stuckTimer.stop();
        clearTimer.stop();
        followup = false;
        confirm = Boolean(m.confirm);
        followupPaused = false;
        followupTotalMs = 0;
        followupRemainingMs = 0;
        followupEndAt = 0;
        said = m.state !== "thinking" && typeof m.heard === "string" ? m.heard : "";
        spoken = m.state === "speaking" && typeof m.said === "number" ? m.said : -1;
        switch (m.state) {
        case "listening":
            // With text: fogg has answered and is listening for a reply.
            caption = m.text || "";
            kind = m.text ? (m.kind || "answer") : "";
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
            kind = "heard";
            phase = "thinking";
            stuckTimer.interval = 3 * 60 * 1000;
            stuckTimer.restart();
            break;
        case "done":
        case "error":
            caption = m.text || "";
            kind = m.kind || "action";
            phase = m.state;
            if (m.state === "done" && !m.quiet)
                flashAnim.restart();
            hideTimer.interval = m.hold > 0 ? m.hold : 1300;
            hideTimer.restart();
            break;
        default:
            phase = "idle";
        }
        followupRing.requestPaint();
        return close;
    }

    SocketServer {
        active: true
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
        onTriggered: root.phase = "idle"
    }

    // fogg is staying: the answer has been read, the spark remains.
    Timer {
        id: clearTimer
        onTriggered: {
            if (root.phase === "listening") {
                root.caption = "";
                root.said = "";
            }
        }
    }

    // If fogg dies mid-sentence, do not sit on the screen for ever.
    Timer {
        id: stuckTimer
        onTriggered: root.phase = "idle"
    }

    // Smoothly ticks down the follow-up listening window circular ring.
    Timer {
        id: followupTimer
        interval: 100
        repeat: true
        running: root.followupActive && win.visible
        onTriggered: {
            root.followupRemainingMs = Math.max(0, root.followupEndAt - Date.now());
            followupRing.requestPaint();
        }
    }

    Process {
        command: ["voxtype-audio-bridge"]
        running: root.phase === "listening"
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

        visible: root.presence > 0.004 || root.phase !== "idle"
        screen: {
            const m = Hyprland.focusedMonitor;
            const all = Quickshell.screens;
            for (let i = 0; i < all.length; i++)
                if (m && all[i].name === m.name)
                    return all[i];
            return all[0];
        }
        anchors.bottom: true
        implicitWidth: Math.max(textWidth + 80, root.orbSize * 2)
        implicitHeight: root.bottomGap + root.orbSize + 300
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "fogg"
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
        // Never takes a click: everything under it stays usable.
        mask: Region {}

        FrameAnimation {
            running: win.visible
            onTriggered: {
                const dt = Math.min(frameTime, 0.05);
                const goal = root.phase === "listening" || root.phase === "speaking" ? root.heard : 0;
                // Quick to rise, slow to fall, like a level meter.
                root.level += (goal - root.level) * Math.min(1, dt * (goal > root.level ? 18 : 5));
                spark.time += dt * (0.9 + 2.3 * root.level + 0.7 * spark.think);
            }
        }

        ShaderEffect {
            id: spark

            property real followupScale: root.followupActive ? 0.90 : 1.0
            property real followupAlpha: root.followupActive ? 0.88 : 1.0
            Behavior on followupScale {
                NumberAnimation { duration: 260; easing.type: Easing.OutCubic }
            }
            Behavior on followupAlpha {
                NumberAnimation { duration: 260; easing.type: Easing.OutCubic }
            }

            // The bead takes the middle half of this square; the rest is glow.
            width: root.orbSize * 2
            height: width
            x: (parent.width - width) / 2
            y: parent.height - root.bottomGap - root.orbSize * 1.5
            opacity: root.presence * followupAlpha
            scale: (0.7 + 0.3 * root.presence) * followupScale

            property real time: 0
            property real level: root.level
            property real think: root.phase === "thinking" ? 1 : 0
            property real flash: 0
            property real alarm: root.phase === "error" ? 1 : 0
            property real voice: root.phase === "speaking" ? 1 : 0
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

        // Thin circular countdown arc around the orb while the follow-up window is active.
        Canvas {
            id: followupRing

            width: root.orbSize + 36
            height: width
            x: (parent.width - width) / 2
            y: spark.y + (spark.height - height) / 2
            opacity: root.followupActive ? root.presence : 0
            visible: opacity > 0.01
            Behavior on opacity {
                NumberAnimation { duration: 220; easing.type: Easing.OutCubic }
            }

            onPaint: {
                const ctx = getContext("2d");
                ctx.reset();
                if (!root.followupActive || root.followupProgress <= 0)
                    return;
                const cx = width / 2;
                const cy = height / 2;
                const r = root.orbSize * 0.5 + 6;
                const start = -Math.PI / 2;
                const end = start + Math.PI * 2 * root.followupProgress;
                const accent = root.followupEnding ? root.palette[3] : root.palette[0];

                // Subtle background track
                ctx.beginPath();
                ctx.arc(cx, cy, r, 0, Math.PI * 2, false);
                ctx.strokeStyle = "rgba(255, 255, 255, 0.12)";
                ctx.lineWidth = 2;
                ctx.stroke();

                // Soft outer glow
                ctx.beginPath();
                ctx.arc(cx, cy, r, start, end, false);
                ctx.strokeStyle = accent;
                ctx.globalAlpha = 0.22;
                ctx.lineWidth = 6;
                ctx.lineCap = "round";
                ctx.stroke();

                // Crisp progress arc
                ctx.beginPath();
                ctx.arc(cx, cy, r, start, end, false);
                ctx.strokeStyle = accent;
                ctx.globalAlpha = 0.90;
                ctx.lineWidth = 2.4;
                ctx.lineCap = "round";
                ctx.stroke();
            }
        }

        Rectangle {
            id: bubble

            readonly property bool wanted: (root.caption.length > 0 || root.said.length > 0)
                                           && root.phase !== "idle"

            x: (parent.width - width) / 2
            y: parent.height - root.bottomGap - root.orbSize - 26 - height
            width: Math.max(label.visible ? label.width : 0,
                            saidLine.visible ? saidLine.width : 0) + 36
            height: lines.height + 20
            radius: Math.min(height / 2, 20)
            color: Qt.rgba(0.035, 0.038, 0.065, 0.86)
            border.width: 1
            border.color: root.phase === "error" ? Qt.rgba(1, 0.45, 0.4, 0.45)
                        : root.confirm ? Qt.rgba(1, 0.70, 0.28, 0.55)
                        : root.followupActive
                          ? (root.followupEnding ? Qt.rgba(1, 0.70, 0.28, 0.36) : Qt.rgba(0.18, 0.84, 1.0, 0.32))
                        : Qt.rgba(1, 1, 1, 0.12)
            opacity: wanted ? 1 : 0
            visible: opacity > 0.01
            Behavior on opacity {
                NumberAnimation { duration: 100 }
            }

            Column {
                id: lines

                anchors.centerIn: parent
                spacing: 7

                // What the user said, kept above what came of it.
                Text {
                    id: saidLine

                    anchors.horizontalCenter: parent.horizontalCenter
                    visible: root.said.length > 0
                    width: Math.min(implicitWidth, win.textWidth)
                    text: root.said
                    color: Qt.rgba(1, 1, 1, 0.5)
                    font.family: "monospace"
                    font.pixelSize: 12
                    font.italic: true
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                    lineHeight: 1.2
                }

                Text {
                    id: label

                    readonly property bool lighting: root.phase === "speaking" && root.spoken >= 0

                    anchors.horizontalCenter: parent.horizontalCenter
                    visible: root.caption.length > 0
                    width: Math.min(implicitWidth, win.textWidth)
                    textFormat: lighting ? Text.StyledText : Text.PlainText
                    text: lighting ? root.lit(root.caption, root.spoken) : root.caption
                    color: root.phase === "error" ? "#ffb4ab"
                         : root.kind === "heard" ? Qt.rgba(1, 1, 1, 0.6) : "#ffffff"
                    font.family: "monospace"
                    font.pixelSize: root.kind === "answer" ? 16 : 14
                    font.italic: root.kind === "heard"
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    maximumLineCount: root.kind === "answer" ? 9 : root.kind === "heard" ? 5 : 2
                    elide: Text.ElideRight
                    lineHeight: 1.25
                }
            }
        }
    }
}
