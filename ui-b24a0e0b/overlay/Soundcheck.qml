// The soundcheck row of the orb walkthrough: a microphone on the left, a speaker on
// the right, and between them "click 2 test" with an arrow at whichever is next.
//
// Each is tested by a click. One that is known to work is lit, and the arrow turns
// to the other. The row is laid across the orb's four colours, from the first at
// the microphone to the last at the speaker.
//
// It draws only what it is told (SparkOverlay passes on the tour's "soundcheck"),
// and says which was clicked with test("mic") or test("speaker").

import QtQuick

Row {
    id: check

    // The orb's palette.
    property color c1: "#2fd5ff"
    property color c2: "#7a5cff"
    property color c3: "#ff4d9d"
    property color c4: "#ffb347"
    // The bubble's own colours, so the row sits in it on a dark desktop or a
    // light one: its text, the label, a gear's backing, what is drawn on a lit
    // gear, and a failed one.
    property color ink: "#ffffff"
    property color label: Qt.rgba(1, 1, 1, 0.84)
    property color surface: Qt.rgba(0.045, 0.05, 0.085, 1)
    property color onLit: "#0b0c14"
    property color warn: "#ff9d8a"

    property string mic: "idle"       // idle | testing | ok | fail
    property string speaker: "idle"
    property string target: ""        // mic | speaker, or "" once both work
    property real level: 0            // the voice being heard or played, 0..1
    property bool live: true          // on screen: nothing animates otherwise
    readonly property bool hovered: micGear.hovered || speakerGear.hovered

    signal test(string what)

    spacing: 10

    // The palette as one left-to-right gradient, sampled at t in 0..1.
    function tint(t) {
        const cs = [c1, c2, c3, c4];
        const x = Math.max(0, Math.min(1, t)) * 3;
        const i = Math.min(2, Math.floor(x));
        const a = cs[i], b = cs[i + 1], f = x - i;
        return Qt.rgba(a.r + (b.r - a.r) * f, a.g + (b.g - a.g) * f, a.b + (b.b - a.b) * f, 1);
    }

    // One piece of gear: a round button with its picture, tested by a click.
    component Gear: Item {
        id: gear

        property string what: "mic"
        property string status: "idle"
        property bool next: false         // the arrow points here
        property color from: "#ffffff"    // its slice of the palette
        property color to: "#ffffff"
        property real level: 0
        property bool live: true
        readonly property bool hovered: gearMouse.containsMouse
        readonly property bool testing: status === "testing"
        readonly property bool lit: status === "ok"
        readonly property bool failed: status === "fail"
        property color warn: "#ff9d8a"
        property color dark: "#0b0c14"
        property color surface: Qt.rgba(0.045, 0.05, 0.085, 1)
        property color ink: "#ffffff"
        property real shake: 0

        signal clicked()

        width: 40
        height: 40
        opacity: lit || next || testing || hovered ? 1 : 0.5
        scale: gearMouse.pressed ? 0.93 : hovered ? 1.07 : 1
        transform: Translate { x: gear.shake }

        Behavior on opacity { NumberAnimation { duration: 180 } }
        Behavior on scale { NumberAnimation { duration: 110; easing.type: Easing.OutCubic } }

        // A test that found nothing shakes its head.
        onStatusChanged: if (failed) shakeAnim.restart()
        SequentialAnimation {
            id: shakeAnim
            NumberAnimation { target: gear; property: "shake"; to: -4; duration: 45 }
            NumberAnimation { target: gear; property: "shake"; to: 4; duration: 70 }
            NumberAnimation { target: gear; property: "shake"; to: -3; duration: 70 }
            NumberAnimation { target: gear; property: "shake"; to: 2; duration: 60 }
            NumberAnimation { target: gear; property: "shake"; to: 0; duration: 50 }
        }

        // A halo: it breathes while this one is next, and moves with the voice while it is tested.
        Rectangle {
            id: halo

            property real breath: 0

            anchors.centerIn: parent
            width: parent.width + (gear.testing ? 6 + 12 * gear.level : 4 + 6 * breath)
            height: width
            radius: width / 2
            color: "transparent"
            border.width: 2
            border.color: gear.failed ? gear.warn : gear.to
            opacity: gear.testing ? 0.35 + 0.5 * gear.level
                   : gear.next && !gear.lit ? 0.12 + 0.42 * breath
                   : 0

            SequentialAnimation on breath {
                running: gear.live && gear.next && !gear.testing && !gear.lit
                loops: Animation.Infinite
                NumberAnimation { to: 1; duration: 800; easing.type: Easing.InOutSine }
                NumberAnimation { to: 0; duration: 800; easing.type: Easing.InOutSine }
            }
        }

        // The ring is this gear's slice of the orb's colours. Lit, the colour fills it.
        Rectangle {
            anchors.fill: parent
            radius: width / 2
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop {
                    position: 0
                    color: gear.failed ? gear.warn : gear.from
                    Behavior on color { ColorAnimation { duration: 180 } }
                }
                GradientStop {
                    position: 1
                    color: gear.failed ? gear.warn : gear.to
                    Behavior on color { ColorAnimation { duration: 180 } }
                }
            }
        }

        Rectangle {
            anchors.fill: parent
            anchors.margins: 1.5
            radius: width / 2
            color: gear.surface
            opacity: gear.lit ? 0 : 1

            Behavior on opacity { NumberAnimation { duration: 260; easing.type: Easing.OutCubic } }
        }

        Canvas {
            id: icon

            // The speaker's waves, going out while it plays.
            property real wave: 0
            // Whatever the picture is drawn from: any of it changing paints it again.
            readonly property var drawnFrom: [gear.what, gear.status, gear.from, gear.to, gear.dark, gear.warn, wave]

            anchors.centerIn: parent
            width: 20
            height: 20
            antialiasing: true
            onDrawnFromChanged: requestPaint()
            onVisibleChanged: if (visible) requestPaint()
            Component.onCompleted: requestPaint()

            SequentialAnimation on wave {
                running: gear.live && gear.testing && gear.what === "speaker"
                loops: Animation.Infinite
                NumberAnimation { to: 1; duration: 420; easing.type: Easing.InOutSine }
                NumberAnimation { to: 0; duration: 420; easing.type: Easing.InOutSine }
            }

            onPaint: {
                const ctx = getContext("2d");
                ctx.clearRect(0, 0, width, height);
                let ink;
                if (gear.lit) {
                    ink = "" + gear.dark;
                } else if (gear.failed) {
                    ink = "" + gear.warn;
                } else {
                    ink = ctx.createLinearGradient(0, 0, width, 0);
                    ink.addColorStop(0, "" + gear.from);
                    ink.addColorStop(1, "" + gear.to);
                }
                ctx.strokeStyle = ink;
                ctx.fillStyle = ink;
                ctx.lineWidth = 1.7;
                ctx.lineCap = "round";
                ctx.lineJoin = "round";
                ctx.globalAlpha = 1;

                if (gear.what === "mic") {
                    // The capsule,
                    ctx.beginPath();
                    ctx.arc(10, 5, 2.8, Math.PI, 0);
                    ctx.lineTo(12.8, 8.6);
                    ctx.arc(10, 8.6, 2.8, 0, Math.PI);
                    ctx.closePath();
                    if (gear.lit)
                        ctx.fill();
                    ctx.stroke();
                    // its cradle,
                    ctx.beginPath();
                    ctx.arc(10, 8.6, 5.5, 0, Math.PI);
                    ctx.stroke();
                    // and its stand.
                    ctx.beginPath();
                    ctx.moveTo(10, 14.1);
                    ctx.lineTo(10, 17.4);
                    ctx.moveTo(7.2, 17.4);
                    ctx.lineTo(12.8, 17.4);
                    ctx.stroke();
                    return;
                }

                // The speaker's cone,
                ctx.beginPath();
                ctx.moveTo(2.4, 7.7);
                ctx.lineTo(5.4, 7.7);
                ctx.lineTo(9.4, 4.3);
                ctx.lineTo(9.4, 15.7);
                ctx.lineTo(5.4, 12.3);
                ctx.lineTo(2.4, 12.3);
                ctx.closePath();
                ctx.fill();
                ctx.stroke();
                // and its two waves, one after the other while it plays.
                const spread = Math.PI * 0.3;
                ctx.globalAlpha = gear.testing ? 0.35 + 0.65 * (1 - wave) : 1;
                ctx.beginPath();
                ctx.arc(10.4, 10, 3.3, -spread, spread);
                ctx.stroke();
                ctx.globalAlpha = gear.testing ? 0.35 + 0.65 * wave : 1;
                ctx.beginPath();
                ctx.arc(10.4, 10, 6.6, -spread, spread);
                ctx.stroke();
                ctx.globalAlpha = 1;
            }
        }

        // Confirmed to work.
        Rectangle {
            id: tick

            x: parent.width - width + 2
            y: parent.height - height + 2
            width: 15
            height: 15
            radius: 7.5
            color: gear.dark
            border.width: 1
            border.color: gear.to
            scale: gear.lit ? 1 : 0
            visible: scale > 0.01

            Behavior on scale { NumberAnimation { duration: 260; easing.type: Easing.OutBack } }

            Canvas {
                anchors.centerIn: parent
                width: 9
                height: 9
                antialiasing: true
                property color ink: gear.ink
                onInkChanged: requestPaint()
                onVisibleChanged: if (visible) requestPaint()
                Component.onCompleted: requestPaint()
                onPaint: {
                    const ctx = getContext("2d");
                    ctx.clearRect(0, 0, width, height);
                    ctx.strokeStyle = "" + ink;
                    ctx.lineWidth = 1.6;
                    ctx.lineCap = "round";
                    ctx.lineJoin = "round";
                    ctx.beginPath();
                    ctx.moveTo(1.6, 4.8);
                    ctx.lineTo(3.7, 6.9);
                    ctx.lineTo(7.5, 2.3);
                    ctx.stroke();
                }
            }
        }

        MouseArea {
            id: gearMouse

            anchors.fill: parent
            anchors.margins: -3
            hoverEnabled: true
            acceptedButtons: Qt.LeftButton
            cursorShape: Qt.PointingHandCursor
            onClicked: gear.clicked()
        }
    }

    // The arrow from "click 2 test" to the gear that is next, nudging towards it.
    component Arrow: Canvas {
        id: arrow

        property bool pointsLeft: false
        property bool shown: false
        property color ink: "#ffffff"
        property bool live: true
        property real nudge: 0

        width: 22
        height: 12
        antialiasing: true
        opacity: shown ? 1 : 0
        transform: Translate { x: (arrow.pointsLeft ? -1 : 1) * arrow.nudge }

        Behavior on opacity { NumberAnimation { duration: 200 } }

        SequentialAnimation on nudge {
            running: arrow.live && arrow.shown
            loops: Animation.Infinite
            NumberAnimation { to: 4; duration: 520; easing.type: Easing.InOutSine }
            NumberAnimation { to: 0; duration: 520; easing.type: Easing.InOutSine }
        }

        onInkChanged: requestPaint()
        onVisibleChanged: if (visible) requestPaint()
        Component.onCompleted: requestPaint()
        onPaint: {
            const ctx = getContext("2d");
            ctx.clearRect(0, 0, width, height);
            const tip = pointsLeft ? 2 : width - 2;
            const tail = pointsLeft ? width - 2 : 2;
            const back = pointsLeft ? 4.6 : -4.6;
            ctx.strokeStyle = "" + ink;
            ctx.lineWidth = 1.8;
            ctx.lineCap = "round";
            ctx.lineJoin = "round";
            ctx.beginPath();
            ctx.moveTo(tail, 6);
            ctx.lineTo(tip, 6);
            ctx.moveTo(tip + back, 1.8);
            ctx.lineTo(tip, 6);
            ctx.lineTo(tip + back, 10.2);
            ctx.stroke();
        }
    }

    Gear {
        id: micGear

        anchors.verticalCenter: parent.verticalCenter
        what: "mic"
        status: check.mic
        next: check.target === "mic"
        from: check.tint(0)
        to: check.tint(0.3)
        level: check.level
        live: check.live
        warn: check.warn
        dark: check.onLit
        surface: check.surface
        ink: check.ink
        onClicked: check.test("mic")
    }

    Arrow {
        anchors.verticalCenter: parent.verticalCenter
        pointsLeft: true
        shown: check.target === "mic"
        ink: check.tint(0.38)
        live: check.live
    }

    Text {
        anchors.verticalCenter: parent.verticalCenter
        text: "click 2 test"
        color: check.label
        font.family: "monospace"
        font.pixelSize: 11
        font.bold: true
        opacity: check.target.length > 0 ? 1 : 0

        Behavior on opacity { NumberAnimation { duration: 200 } }
    }

    Arrow {
        anchors.verticalCenter: parent.verticalCenter
        shown: check.target === "speaker"
        ink: check.tint(0.62)
        live: check.live
    }

    Gear {
        id: speakerGear

        anchors.verticalCenter: parent.verticalCenter
        what: "speaker"
        status: check.speaker
        next: check.target === "speaker"
        from: check.tint(0.7)
        to: check.tint(1)
        level: check.level
        live: check.live
        warn: check.warn
        dark: check.onLit
        surface: check.surface
        ink: check.ink
        onClicked: check.test("speaker")
    }
}
