// The fogg HUD: a small card over a fullscreen game or the desktop, with a map,
// a few lines of text, or a checklist. It is looked at, never touched: every
// click and every key goes straight through it to whatever is underneath.
//
// It draws only what it is told. SparkOverlay passes on each JSON line that
// carries "state": "hud", and "action" says what to do with it:
//
//   {"state": "hud", "action": "set", "title": "Valley of Mines", "subtitle": "Chapter 1",
//    "image": "/abs/path/map.png", "rev": 3, "zoom": 2.2, "focus_x": 0.46, "focus_y": 0.52,
//    "pins": [{"id": "camp", "x": 0.46, "y": 0.52, "label": "Old Camp"},
//             {"id": "goal", "x": 0.7, "y": 0.3, "label": "Focus Stone", "kind": "target"},
//             {"id": "me", "x": 0.5, "y": 0.6, "kind": "player", "yaw": 45}],
//    "paths": [{"id": "route", "dashed": true, "points": [[0.5, 0.6], [0.7, 0.3]]}],
//    "text": "Focus Stones · 2/5", "items": [{"id": "a", "text": "Troll Canyon", "done": true}],
//    "position": "top-right", "margin": 24, "width": 360, "opacity": 0.85}
//       "set" (or no action) replaces everything: a key left out goes back to its default
//   {"state": "hud", "action": "patch", "pins": [...], "focus_x": 0.48}
//       changes only the keys sent. A null counts as not sent. The picture is read
//       again only when "image" or "rev" changes, so this is cheap enough to send
//       with the player's position 30 to 60 times a second
//   {"state": "hud", "action": "hide"}     out of the way, everything kept for
//   {"state": "hud", "action": "show"}     this (which may carry keys, as a patch)
//   {"state": "hud", "action": "clear"}    hidden and forgotten
//
// Everything on the map is placed in the picture's own coordinates, 0..1 from its
// top left corner, so pins and routes stay on their spot through any zoom or pan.
// "yaw" is degrees clockwise from north. "position" is top-right, top-left,
// bottom-right, bottom-left, top-center, bottom-center or center. "height" is
// the map's; left out, it follows the picture's shape. "monitor" names a screen;
// left out, the HUD is on the focused one.
//
// With nothing to show the surface is unmapped, so a fullscreen game goes back
// to direct scanout. Its namespace is "fogg-hud", apart from the spark's "fogg".

import QtQuick
import Quickshell
import Quickshell.Hyprland
import Quickshell.Wayland

Item {
    id: root

    // The card's colours, bound by SparkOverlay to the look it wears.
    property color surfaceColor: Qt.rgba(0.055, 0.062, 0.095, 0.88)
    property color lineColor: Qt.rgba(1, 1, 1, 0.14)
    property color textColor: "#f3f5fa"
    property color mutedTextColor: Qt.rgba(0.92, 0.94, 0.98, 0.64)
    property color accentColor: "#2fd5ff"
    property color accentSecondary: "#ffb347"
    property bool reduceMotion: false
    property bool softwareRender: false

    // What is on a map is read against the map, not the theme: a label's backing
    // is always dark and its text always light, over a dungeon or a bright sky.
    readonly property color pillColor: Qt.rgba(0.03, 0.035, 0.055, 0.84)
    readonly property color pillLine: Qt.rgba(1, 1, 1, 0.13)
    readonly property color pillInk: "#f3f5fa"
    // What is drawn on the accent: dark on a bright one, light on a dark one.
    readonly property color onAccent: 0.299 * accentColor.r + 0.587 * accentColor.g + 0.114 * accentColor.b > 0.55
                                      ? "#0b0c14" : "#ffffff"

    // What was last said to show. hudVisible is whether it is on screen: asked
    // for (wantVisible) and with something to draw.
    property bool hudVisible: false
    property bool wantVisible: false
    property string title: ""
    property string subtitle: ""
    property string hudPosition: "top-right"
    property real hudMargin: 24
    property real hudWidth: 360
    property real hudHeight: 0          // the map's height; 0 follows the picture
    property real hudOpacity: 0.85
    property string image: ""
    property string rev: ""
    property real zoom: 1
    property real focusX: 0.5
    property real focusY: 0.5
    property var pins: []               // as last sent, tidied; pinModel is what is drawn
    property var paths: []
    property string text: ""
    property var items: []
    property string targetMonitor: ""

    readonly property var positions: ["top-right", "top-left", "bottom-right", "bottom-left",
                                      "top-center", "bottom-center", "center"]
    readonly property bool hasHeader: title !== "" || subtitle !== ""
    readonly property bool hasMap: wantedUrl !== ""
    readonly property bool hasBody: text !== "" || itemModel.count > 0
    readonly property bool hasContent: hasHeader || hasMap || hasBody

    // 0 hidden, 1 shown: the fade in and out. The window is mapped while it is above 0.
    property real showPresence: hudVisible ? 1 : 0
    Behavior on showPresence {
        enabled: !root.reduceMotion
        NumberAnimation { duration: 180; easing.type: Easing.OutCubic }
    }
    onShowPresenceChanged: if (pendingClear && showPresence <= 0.004) resetState()

    // The zoom, the focus and the opacity as drawn, easing to what was last sent.
    // They ease out, so a value that changes every frame is still followed closely.
    property real viewZoom: zoom
    Behavior on viewZoom {
        enabled: !root.reduceMotion
        NumberAnimation { duration: 260; easing.type: Easing.OutCubic }
    }
    property real viewFocusX: focusX
    Behavior on viewFocusX {
        enabled: !root.reduceMotion
        NumberAnimation { duration: 260; easing.type: Easing.OutCubic }
    }
    property real viewFocusY: focusY
    Behavior on viewFocusY {
        enabled: !root.reduceMotion
        NumberAnimation { duration: 260; easing.type: Easing.OutCubic }
    }
    property real viewOpacity: hudOpacity
    Behavior on viewOpacity {
        enabled: !root.reduceMotion
        NumberAnimation { duration: 180; easing.type: Easing.OutCubic }
    }

    // A "clear" fades out with its content still in place, and forgets it after.
    property bool pendingClear: false

    // The picture is held twice: the one on screen stays until the next has been
    // read, so a new "rev" or a new file never blinks. wantedUrl is the one to show.
    property string wantedUrl: ""
    property bool frontIsA: true

    ListModel { id: pinModel }
    ListModel { id: itemModel }

    function clamp(v, lo, hi) {
        return Math.max(lo, Math.min(hi, v));
    }

    function num(v, fallback) {
        const n = typeof v === "number" ? v : typeof v === "string" && v !== "" ? Number(v) : NaN;
        return isFinite(n) ? n : fallback;
    }

    function str(v, max) {
        if (v === undefined || v === null)
            return "";
        const s = String(v);
        return s.length > max ? s.slice(0, max) : s;
    }

    function listOf(v) {
        return v && typeof v === "object" && typeof v.length === "number" ? v : [];
    }

    // A colour as sent, or "" for one that is not a colour: the kind's own is used then.
    function colorOr(v) {
        if (typeof v !== "string")
            return "";
        if (/^#([0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/i.test(v))
            return v;
        if (!/^[a-z]{3,24}$/i.test(v))
            return "";
        try {
            return Qt.color(v) ? v : "";
        } catch (e) {
            return "";
        }
    }

    // Only a file on this machine is ever opened. The path is encoded so that a
    // space, a "#" or a "?" in a name is part of the name; a revision is never
    // put in the URL, which Qt will not open with a query on it.
    function imageUrl(path) {
        if (path.indexOf("file:///") === 0)
            return path;
        if (path.charAt(0) !== "/")
            return "";
        return "file://" + encodeURI(path).replace(/#/g, "%23").replace(/\?/g, "%3F");
    }

    function setImage(path, revision) {
        if (path === image && revision === rev)
            return;
        image = path;
        rev = revision;
        wantedUrl = imageUrl(path);
        const front = frontIsA ? imgA : imgB;
        const back = frontIsA ? imgB : imgA;
        // Empty the spare first, so that the same path is read from disk again.
        back.wanted = "";
        back.source = "";
        if (wantedUrl === "") {
            front.wanted = "";
            front.source = "";
            return;
        }
        Qt.callLater(root.loadWanted);
    }

    function loadWanted() {
        if (wantedUrl === "")
            return;
        const back = frontIsA ? imgB : imgA;
        back.wanted = wantedUrl;
        back.source = wantedUrl;
    }

    // One of the two pictures has been read, or could not be.
    function imageSettled(img) {
        const front = frontIsA ? imgA : imgB;
        if (img === front || img.wanted === "" || img.wanted !== wantedUrl)
            return;
        if (img.status === Image.Ready) {
            frontIsA = !frontIsA;
            front.wanted = "";
            front.source = "";
        } else if (img.status === Image.Error && front.wanted !== wantedUrl) {
            // A different file that cannot be read: the old map would be the wrong one.
            front.wanted = "";
            front.source = "";
        }
    }

    // Bring a model's rows in line with a list, by key, touching only what changed:
    // a pin that moves keeps its delegate, its pulse and its place in the fade.
    function syncModel(model, next, key) {
        for (let i = 0; i < next.length; i++) {
            const want = next[i];
            let at = -1;
            for (let j = i; j < model.count; j++) {
                if (model.get(j)[key] === want[key]) {
                    at = j;
                    break;
                }
            }
            if (at < 0) {
                model.insert(i, want);
                continue;
            }
            if (at !== i)
                model.move(at, i, 1);
            const have = model.get(i);
            for (const role in want)
                if (have[role] !== want[role])
                    model.setProperty(i, role, want[role]);
        }
        if (model.count > next.length)
            model.remove(next.length, model.count - next.length);
    }

    function setPins(list) {
        const src = listOf(list);
        const next = [];
        const seen = {};
        for (let i = 0; i < src.length && next.length < 128; i++) {
            const p = src[i];
            if (!p || typeof p !== "object")
                continue;
            const x = num(p.x, NaN), y = num(p.y, NaN);
            if (isNaN(x) || isNaN(y))
                continue;
            let id = p.id !== undefined && p.id !== null ? String(p.id) : "#" + i;
            if (seen["k" + id])
                id += "#" + i;
            seen["k" + id] = true;
            const kind = p.kind === "target" || p.kind === "player" ? p.kind : "pin";
            next.push({
                pid: id,
                px: clamp(x, 0, 1),
                py: clamp(y, 0, 1),
                label: str(p.label, 48),
                tint: colorOr(p.color),
                kind: kind,
                yaw: num(p.yaw, 0),
                pulse: typeof p.pulse === "boolean" ? p.pulse : kind === "player"
            });
        }
        syncModel(pinModel, next, "pid");
        pins = next;
    }

    function setItems(list) {
        const src = listOf(list);
        const next = [];
        const seen = {};
        for (let i = 0; i < src.length && next.length < 16; i++) {
            const it = src[i];
            const label = it && typeof it === "object" ? str(it.text, 140) : str(it, 140);
            if (label === "")
                continue;
            let id = it && typeof it === "object" && it.id !== undefined && it.id !== null ? String(it.id) : "#" + i;
            if (seen["k" + id])
                id += "#" + i;
            seen["k" + id] = true;
            next.push({ iid: id, label: label, done: !!(it && typeof it === "object" && it.done === true) });
        }
        syncModel(itemModel, next, "iid");
        items = next;
    }

    // Each route as a flat run of numbers, x then y, ready to be drawn.
    function setPaths(list) {
        const src = listOf(list);
        const next = [];
        for (let i = 0; i < src.length && next.length < 32; i++) {
            const p = src[i];
            if (!p || typeof p !== "object")
                continue;
            const points = listOf(p.points);
            const flat = [];
            for (let j = 0; j < points.length && flat.length < 4096; j++) {
                const q = points[j];
                if (!q || typeof q !== "object")
                    continue;
                const x = num(q.length === undefined ? q.x : q[0], NaN);
                const y = num(q.length === undefined ? q.y : q[1], NaN);
                if (!isNaN(x) && !isNaN(y))
                    flat.push(x, y);
            }
            if (flat.length < 4)
                continue;
            next.push({
                id: str(p.id, 64),
                color: colorOr(p.color),
                dashed: p.dashed === true,
                width: clamp(num(p.width, 2), 1, 8),
                points: flat
            });
        }
        paths = next;
    }

    function resetState() {
        pendingClear = false;
        title = "";
        subtitle = "";
        text = "";
        setPins([]);
        setPaths([]);
        setItems([]);
        zoom = 1;
        focusX = 0.5;
        focusY = 0.5;
        setImage("", "");
    }

    // Take the keys of a message. With replace, a key left out goes back to its
    // default; without, it is left as it is.
    function applyFields(msg, replace) {
        function sent(k) {
            return msg[k] !== undefined && msg[k] !== null;
        }
        function takes(k) {
            return replace || sent(k);
        }

        if (takes("title"))
            title = str(msg.title, 120);
        if (takes("subtitle"))
            subtitle = str(msg.subtitle, 160);
        if (takes("position"))
            hudPosition = positions.indexOf(msg.position) >= 0 ? msg.position : replace ? "top-right" : hudPosition;
        if (takes("margin"))
            hudMargin = clamp(num(msg.margin, replace ? 24 : hudMargin), 0, 200);
        if (takes("width")) {
            const w = num(msg.width, replace ? 0 : hudWidth);
            hudWidth = w > 0 ? clamp(w, 160, 1600) : 360;
        }
        if (takes("height"))
            hudHeight = clamp(num(msg.height, replace ? 0 : hudHeight), 0, 2000);
        if (takes("opacity"))
            hudOpacity = clamp(num(msg.opacity, replace ? 0.85 : hudOpacity), 0.05, 1);
        if (takes("zoom"))
            zoom = clamp(num(msg.zoom, replace ? 1 : zoom), 1, 6);
        if (takes("focus_x"))
            focusX = clamp(num(msg.focus_x, replace ? 0.5 : focusX), 0, 1);
        if (takes("focus_y"))
            focusY = clamp(num(msg.focus_y, replace ? 0.5 : focusY), 0, 1);
        if (takes("monitor"))
            targetMonitor = str(msg.monitor, 64);
        if (takes("text"))
            text = str(msg.text, 600);
        if (takes("pins"))
            setPins(msg.pins);
        if (takes("paths"))
            setPaths(msg.paths);
        if (takes("items"))
            setItems(msg.items);
        if (replace || sent("image") || sent("rev"))
            setImage(sent("image") ? str(msg.image, 4096) : replace ? "" : image,
                     sent("rev") ? String(msg.rev) : replace ? "" : rev);
    }

    // A JSON line with "state": "hud", as an object.
    function applyMessage(msg) {
        if (!msg || typeof msg !== "object")
            return;
        const action = typeof msg.action === "string" && msg.action !== "" ? msg.action : "set";

        if (action === "clear") {
            wantVisible = false;
            hudVisible = false;
            if (showPresence > 0.004)
                pendingClear = true;
            else
                resetState();
            return;
        }
        if (action === "hide") {
            wantVisible = false;
            hudVisible = false;
            return;
        }
        if (action !== "set" && action !== "patch" && action !== "show")
            return;

        // Something new while a clear is still fading: forget the old first.
        if (pendingClear)
            resetState();
        applyFields(msg, action === "set");
        if (action === "show")
            wantVisible = true;
        else if (msg.visible !== undefined && msg.visible !== null)
            wantVisible = !!msg.visible;
        else if (action === "set")
            wantVisible = true;
        // Nothing to draw is nothing to map: an empty surface would only keep a
        // game off direct scanout.
        hudVisible = wantVisible && hasContent;
    }

    PanelWindow {
        id: win

        readonly property real availW: screen && screen.width > 0 ? screen.width : 1920
        readonly property real availH: screen && screen.height > 0 ? screen.height : 1080
        readonly property real edge: root.clamp(root.hudMargin, 0, 200)
        readonly property bool atTop: root.hudPosition.indexOf("top") === 0
        readonly property bool atBottom: root.hudPosition.indexOf("bottom") === 0
        readonly property bool atLeft: root.hudPosition.indexOf("-left") > 0
        readonly property bool atRight: root.hudPosition.indexOf("-right") > 0

        // The card's corner, and the rim of it left around the map. The map's own
        // corner is the one inside the other.
        readonly property real cardRadius: 14
        readonly property real bezel: 6
        readonly property real mapRadius: cardRadius - bezel

        readonly property real cardWidth: Math.round(Math.min(availW, Math.max(160, Math.min(root.hudWidth, availW - 2 * edge))))
        readonly property real mapWidth: cardWidth - 2 * bezel
        // Height over width of the picture on screen; 16:10 until one has been read.
        readonly property real mapAspect: map.ready ? map.shown.sourceSize.height / map.shown.sourceSize.width : 0.625
        // What the screen has left for the map once the rest of the card is counted.
        readonly property real maxMapHeight: Math.max(64, availH - 2 * edge - header.height - body.height
                                                          - bezel - (root.hasHeader ? 0 : bezel))
        readonly property real mapHeight: Math.round(Math.min(maxMapHeight,
                                              root.hudHeight > 0 ? root.hudHeight
                                                                 : Math.min(mapWidth * mapAspect, availH * 0.62)))

        visible: root.hudVisible || root.showPresence > 0.004
        screen: {
            const all = Quickshell.screens;
            if (root.targetMonitor !== "")
                for (let i = 0; i < all.length; i++)
                    if (all[i].name === root.targetMonitor)
                        return all[i];
            const m = Hyprland.focusedMonitor;
            for (let i = 0; i < all.length; i++)
                if (m && all[i].name === m.name)
                    return all[i];
            return all[0];
        }
        // "center" has no edge to hold on to, and the compositor centres it.
        anchors.top: atTop
        anchors.bottom: atBottom
        anchors.left: atLeft
        anchors.right: atRight
        margins.top: atTop ? edge : 0
        margins.bottom: atBottom ? edge : 0
        margins.left: atLeft ? edge : 0
        margins.right: atRight ? edge : 0
        // No larger than the card, so nothing else on the screen is covered.
        implicitWidth: Math.max(1, Math.min(availW, cardWidth))
        implicitHeight: Math.max(1, Math.min(availH, card.implicitHeight))
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "fogg-hud"
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
        // An empty region: no part of the HUD ever takes the pointer, so aiming
        // and clicking in the game go on underneath it.
        mask: Region {}

        // One of the two pictures. Its place on the map is given where it is used.
        component MapImage: Image {
            property string wanted: ""

            asynchronous: true
            cache: false
            smooth: true
            mipmap: true
            fillMode: Image.Stretch
        }

        Item {
            id: card

            width: win.cardWidth
            implicitHeight: sections.height
            height: Math.min(implicitHeight, win.availH)
            clip: implicitHeight > height
            opacity: root.showPresence * root.viewOpacity
            // It comes out of the corner it is held to.
            scale: 0.965 + 0.035 * root.showPresence
            transformOrigin: win.atTop ? (win.atLeft ? Item.TopLeft : win.atRight ? Item.TopRight : Item.Top)
                           : win.atBottom ? (win.atLeft ? Item.BottomLeft : win.atRight ? Item.BottomRight : Item.Bottom)
                           : Item.Center
            // Faded as one sheet, so a label does not show the map through itself.
            layer.enabled: !root.softwareRender && opacity < 0.999
            layer.smooth: true

            // The surface, a dark rim outside for a bright sky, a light hairline inside.
            Rectangle {
                anchors.fill: parent
                radius: win.cardRadius
                color: root.surfaceColor
                border.width: 1
                border.color: Qt.rgba(0, 0, 0, 0.4)
            }

            Rectangle {
                anchors.fill: parent
                anchors.margins: 1
                radius: win.cardRadius - 1
                color: "transparent"
                border.width: 1
                border.color: root.lineColor
            }

            Column {
                id: sections

                width: parent.width

                // The title and what goes with it. Without either there is no bar at
                // all, and a map floats in its rim.
                Item {
                    id: header

                    // What the two share once the mark and the edges are taken off. The
                    // subtitle has up to half of it beside a title, and the title the rest.
                    readonly property real room: width - 43
                    readonly property real subtitleWidth: root.subtitle === "" ? 0
                        : Math.min(Math.ceil(subtitleMetrics.advanceWidth), root.title === "" ? room : Math.floor(room * 0.5))

                    // A text that is cut short is measured apart from itself: one that
                    // has been given no width yet reports none of its own.
                    TextMetrics {
                        id: titleMetrics

                        font: titleText.font
                        text: root.title
                    }

                    TextMetrics {
                        id: subtitleMetrics

                        font: subtitleText.font
                        text: root.subtitle
                    }

                    width: parent.width
                    height: root.hasHeader ? 32 : 0
                    visible: root.hasHeader

                    Rectangle {
                        x: 14
                        y: 13
                        width: 6
                        height: 6
                        rotation: 45
                        color: root.accentColor
                        antialiasing: true
                    }

                    Text {
                        id: titleText

                        x: 29
                        y: Math.round((header.height - height) / 2)
                        width: Math.min(Math.ceil(titleMetrics.advanceWidth),
                                        header.room - (header.subtitleWidth > 0 ? header.subtitleWidth + 12 : 0))
                        visible: root.title !== ""
                        text: root.title
                        textFormat: Text.PlainText
                        color: root.textColor
                        elide: Text.ElideRight
                        font.family: "monospace"
                        font.pixelSize: 11
                        font.bold: true
                        font.letterSpacing: 1.2
                        font.capitalization: Font.AllUppercase
                    }

                    Text {
                        id: subtitleText

                        x: header.width - 14 - width
                        y: Math.round((header.height - height) / 2)
                        width: header.subtitleWidth
                        visible: root.subtitle !== ""
                        text: root.subtitle
                        textFormat: Text.PlainText
                        color: root.mutedTextColor
                        elide: Text.ElideRight
                        horizontalAlignment: Text.AlignRight
                        font.family: "monospace"
                        font.pixelSize: 11
                    }
                }

                Item {
                    id: mapWrap

                    width: parent.width
                    height: root.hasMap ? map.y + map.height + win.bezel : 0
                    visible: root.hasMap

                    // The window on the map. The picture always covers it: at zoom 1
                    // it fills it, and further in, the focus is brought to the middle
                    // for as far as the picture's edges allow.
                    Item {
                        id: map

                        readonly property Image shown: root.frontIsA ? imgA : imgB
                        readonly property bool ready: shown.status === Image.Ready
                                                      && shown.sourceSize.width > 0 && shown.sourceSize.height > 0
                        readonly property bool failed: !ready && (root.frontIsA ? imgB : imgA).status === Image.Error
                        readonly property real pictureW: ready ? shown.sourceSize.width : Math.max(1, width)
                        readonly property real pictureH: ready ? shown.sourceSize.height : Math.max(1, height)
                        readonly property real cover: Math.max(width / pictureW, height / pictureH)
                        // Where the whole picture lies, in the window's own pixels.
                        readonly property real cw: pictureW * cover * root.viewZoom
                        readonly property real ch: pictureH * cover * root.viewZoom
                        readonly property real cx: Math.min(0, Math.max(width - cw, width / 2 - root.viewFocusX * cw))
                        readonly property real cy: Math.min(0, Math.max(height - ch, height / 2 - root.viewFocusY * ch))

                        x: win.bezel
                        y: root.hasHeader ? 0 : win.bezel
                        width: win.mapWidth
                        height: win.mapHeight
                        clip: true

                        Rectangle {
                            anchors.fill: parent
                            color: Qt.rgba(0, 0, 0, 0.3)
                        }

                        MapImage {
                            id: imgA

                            x: map.cx
                            y: map.cy
                            width: map.cw
                            height: map.ch
                            visible: root.frontIsA && map.ready
                            onStatusChanged: root.imageSettled(imgA)
                        }

                        MapImage {
                            id: imgB

                            x: map.cx
                            y: map.cy
                            width: map.cw
                            height: map.ch
                            visible: !root.frontIsA && map.ready
                            onStatusChanged: root.imageSettled(imgB)
                        }

                        Text {
                            anchors.centerIn: parent
                            visible: map.failed
                            text: "map unavailable"
                            color: root.mutedTextColor
                            font.family: "monospace"
                            font.pixelSize: 11
                        }

                        // The routes, drawn in the window's pixels from where the
                        // picture now lies: a line is as thin and sharp at 6× as at 1×.
                        Canvas {
                            id: routes

                            readonly property var drawnFrom: [root.paths, map.cx, map.cy, map.cw, map.ch,
                                                              root.viewZoom, root.accentColor, width, height]

                            anchors.fill: parent
                            antialiasing: true
                            visible: map.ready && root.paths.length > 0
                            onDrawnFromChanged: requestPaint()
                            onVisibleChanged: if (visible) requestPaint()

                            // A dashed route is cut into its dashes here, not by the pen
                            // (whose dashes grow with its width, so the dark line under a
                            // route would not match it). The dashes belong to the map: they
                            // stay on their spots through a pan, and lengthen with the zoom
                            // until, at each doubling, every one is split in two.
                            function trace(ctx, pts, dashed, lineWidth) {
                                const n = pts.length >> 1;
                                const x = j => map.cx + pts[2 * j] * map.cw;
                                const y = j => map.cy + pts[2 * j + 1] * map.ch;
                                ctx.beginPath();
                                if (!dashed) {
                                    ctx.moveTo(x(0), y(0));
                                    for (let j = 1; j < n; j++)
                                        ctx.lineTo(x(j), y(j));
                                    return;
                                }
                                const z = Math.max(1, root.viewZoom);
                                const grow = z / Math.pow(2, Math.round(Math.log(z) / Math.LN2));
                                const on = lineWidth * 2.2 * grow, period = lineWidth * 5.4 * grow;
                                let phase = 0;      // how far into the current period this stretch starts
                                for (let j = 1; j < n; j++) {
                                    const x0 = x(j - 1), y0 = y(j - 1);
                                    const dx = x(j) - x0, dy = y(j) - y0;
                                    const len = Math.sqrt(dx * dx + dy * dy);
                                    if (len < 0.001)
                                        continue;
                                    // Off the window altogether: its dashes are counted, not drawn.
                                    const seen = Math.max(x0, x0 + dx) > -8 && Math.min(x0, x0 + dx) < width + 8
                                              && Math.max(y0, y0 + dy) > -8 && Math.min(y0, y0 + dy) < height + 8;
                                    for (let at = -phase; seen && at < len; at += period) {
                                        const a = Math.max(0, at), b = Math.min(len, at + on);
                                        if (b <= a)
                                            continue;
                                        ctx.moveTo(x0 + dx * a / len, y0 + dy * a / len);
                                        ctx.lineTo(x0 + dx * b / len, y0 + dy * b / len);
                                    }
                                    phase = (phase + len) % period;
                                }
                            }

                            onPaint: {
                                const ctx = getContext("2d");
                                ctx.clearRect(0, 0, width, height);
                                ctx.lineJoin = "round";
                                ctx.lineCap = "round";
                                const list = root.paths;
                                for (let i = 0; i < list.length; i++) {
                                    const p = list[i];
                                    trace(ctx, p.points, p.dashed, p.width);
                                    // A dark line under the coloured one keeps it on any map.
                                    ctx.lineWidth = p.width + 2.5;
                                    ctx.strokeStyle = "rgba(0, 0, 0, 0.5)";
                                    ctx.stroke();
                                    ctx.lineWidth = p.width;
                                    ctx.strokeStyle = p.color !== "" ? p.color : "" + root.accentColor;
                                    ctx.stroke();
                                }
                            }
                        }

                        // The pins sit on the same spot of the picture, and are drawn
                        // at their own size whatever the zoom.
                        Repeater {
                            model: pinModel

                            delegate: Item {
                                id: pin

                                required property string pid
                                required property real px
                                required property real py
                                required property string label
                                required property string tint
                                required property string kind
                                required property real yaw
                                required property bool pulse

                                // A landmark is plain, the target is the second accent, the player the first.
                                readonly property color ink: tint !== "" ? tint
                                                           : kind === "target" ? root.accentSecondary
                                                           : kind === "player" ? root.accentColor
                                                           : root.pillInk
                                // How far the marker reaches from its spot: the label starts past it.
                                readonly property real reach: kind === "target" ? 13 : kind === "player" ? 12 : 8
                                // The label goes to the left of a pin that is near the right edge.
                                readonly property bool flip: x + reach + 5 + pill.width > map.width - 3
                                // A pin whose spot has gone out of the window goes with it, label
                                // and all: a label is never left behind at the edge.
                                readonly property bool inView: x > -reach && x < map.width + reach
                                                               && y > -reach && y < map.height + reach

                                // A position sent many times a second is followed, not jumped to.
                                property real spotX: px
                                Behavior on spotX {
                                    enabled: !root.reduceMotion
                                    NumberAnimation { duration: 120; easing.type: Easing.OutCubic }
                                }
                                property real spotY: py
                                Behavior on spotY {
                                    enabled: !root.reduceMotion
                                    NumberAnimation { duration: 120; easing.type: Easing.OutCubic }
                                }
                                property real heading: yaw
                                Behavior on heading {
                                    enabled: !root.reduceMotion
                                    RotationAnimation { duration: 140; direction: RotationAnimation.Shortest }
                                }

                                x: Math.round(map.cx + spotX * map.cw)
                                y: Math.round(map.cy + spotY * map.ch)
                                z: kind === "player" ? 3 : kind === "target" ? 2 : 1
                                visible: map.ready && inView

                                // The radar pulse: a ring that runs out and fades. Still,
                                // where motion is reduced or every frame is drawn on the CPU.
                                Rectangle {
                                    id: ring

                                    property real beat: 0
                                    readonly property bool running: pin.pulse && pin.inView && win.visible
                                                                    && !root.reduceMotion && !root.softwareRender

                                    visible: pin.pulse
                                    width: running ? 10 + 36 * (1 - Math.pow(1 - beat, 2.2)) : 30
                                    height: width
                                    x: -width / 2
                                    y: -height / 2
                                    radius: width / 2
                                    color: "transparent"
                                    border.width: 1.5
                                    border.color: pin.ink
                                    opacity: running ? 0.85 * Math.pow(1 - beat, 1.6) : 0.4
                                    antialiasing: true

                                    SequentialAnimation on beat {
                                        running: ring.running
                                        loops: Animation.Infinite
                                        NumberAnimation { from: 0; to: 1; duration: 1500 }
                                        PauseAnimation { duration: 500 }
                                    }
                                }

                                Loader {
                                    x: -width / 2
                                    y: -height / 2
                                    sourceComponent: pin.kind === "player" ? playerMark
                                                   : pin.kind === "target" ? targetMark
                                                   : landmark
                                }

                                // A landmark: a small diamond with a dark halo.
                                Component {
                                    id: landmark

                                    Item {
                                        width: 16
                                        height: 16

                                        Rectangle {
                                            anchors.centerIn: parent
                                            width: 12
                                            height: 12
                                            radius: 2
                                            rotation: 45
                                            color: Qt.rgba(0, 0, 0, 0.62)
                                            antialiasing: true
                                        }

                                        Rectangle {
                                            anchors.centerIn: parent
                                            width: 8
                                            height: 8
                                            radius: 1
                                            rotation: 45
                                            color: pin.ink
                                            antialiasing: true
                                        }
                                    }
                                }

                                // The target: a reticle, a ring with four ticks and a dot.
                                Component {
                                    id: targetMark

                                    Item {
                                        width: 28
                                        height: 28

                                        Rectangle {
                                            anchors.centerIn: parent
                                            width: 21
                                            height: 21
                                            radius: 10.5
                                            color: "transparent"
                                            border.width: 4.5
                                            border.color: Qt.rgba(0, 0, 0, 0.46)
                                            antialiasing: true
                                        }

                                        Repeater {
                                            model: 4

                                            Item {
                                                required property int index

                                                width: 28
                                                height: 28
                                                rotation: index * 90

                                                Rectangle {
                                                    x: 12.25
                                                    y: 0.5
                                                    width: 3.5
                                                    height: 8
                                                    radius: 1.5
                                                    color: Qt.rgba(0, 0, 0, 0.46)
                                                    antialiasing: true
                                                }

                                                Rectangle {
                                                    x: 13.25
                                                    y: 1.5
                                                    width: 1.5
                                                    height: 6
                                                    color: pin.ink
                                                    antialiasing: true
                                                }
                                            }
                                        }

                                        Rectangle {
                                            anchors.centerIn: parent
                                            width: 18
                                            height: 18
                                            radius: 9
                                            color: "transparent"
                                            border.width: 1.5
                                            border.color: pin.ink
                                            antialiasing: true
                                        }

                                        Rectangle {
                                            anchors.centerIn: parent
                                            width: 4
                                            height: 4
                                            radius: 2
                                            color: pin.ink
                                            antialiasing: true
                                        }
                                    }
                                }

                                // The player: an arrowhead that points where they face.
                                Component {
                                    id: playerMark

                                    Canvas {
                                        property color ink: pin.ink

                                        width: 26
                                        height: 26
                                        rotation: pin.heading
                                        antialiasing: true
                                        smooth: true
                                        onInkChanged: requestPaint()
                                        onVisibleChanged: if (visible) requestPaint()
                                        Component.onCompleted: requestPaint()

                                        onPaint: {
                                            const ctx = getContext("2d");
                                            ctx.clearRect(0, 0, width, height);
                                            ctx.beginPath();
                                            ctx.moveTo(13, 3);
                                            ctx.lineTo(20.4, 21.6);
                                            ctx.lineTo(13, 17.4);
                                            ctx.lineTo(5.6, 21.6);
                                            ctx.closePath();
                                            ctx.lineJoin = "round";
                                            ctx.lineWidth = 3.4;
                                            ctx.strokeStyle = "rgba(0, 0, 0, 0.72)";
                                            ctx.stroke();
                                            ctx.fillStyle = "" + ink;
                                            ctx.fill();
                                        }
                                    }
                                }

                                Rectangle {
                                    id: pill

                                    visible: pin.label !== ""
                                    x: pin.flip ? -pin.reach - 5 - width : pin.reach + 5
                                    y: -9
                                    width: Math.ceil(Math.min(pillMetrics.advanceWidth, 150)) + 12
                                    height: 17
                                    radius: 5
                                    color: root.pillColor
                                    border.width: 1
                                    border.color: pin.kind === "pin" ? root.pillLine
                                                                     : Qt.rgba(pin.ink.r, pin.ink.g, pin.ink.b, 0.6)

                                    TextMetrics {
                                        id: pillMetrics

                                        font: pillText.font
                                        text: pin.label
                                    }

                                    Text {
                                        id: pillText

                                        x: 6
                                        y: Math.round((pill.height - height) / 2)
                                        width: pill.width - 12
                                        text: pin.label
                                        textFormat: Text.PlainText
                                        color: root.pillInk
                                        elide: Text.ElideRight
                                        font.family: "monospace"
                                        font.pixelSize: 10
                                        font.bold: true
                                    }
                                }
                            }
                        }

                        // How far in the map is, once it is in at all.
                        Rectangle {
                            id: zoomPill

                            x: map.width - width - 7
                            y: map.height - height - 7
                            z: 4
                            width: Math.ceil(zoomText.implicitWidth) + 12
                            height: 17
                            radius: 5
                            color: root.pillColor
                            border.width: 1
                            border.color: root.pillLine
                            opacity: root.zoom > 1.05 ? 1 : 0
                            visible: opacity > 0.01

                            Behavior on opacity {
                                enabled: !root.reduceMotion
                                NumberAnimation { duration: 180 }
                            }

                            Text {
                                id: zoomText

                                x: 6
                                y: Math.round((zoomPill.height - height) / 2)
                                text: root.viewZoom.toFixed(1) + "×"
                                color: root.pillInk
                                opacity: 0.86
                                font.family: "monospace"
                                font.pixelSize: 10
                                font.bold: true
                            }
                        }

                        // The window's corners, rounded: the card's surface laid back
                        // over the four tips of the picture, and a hairline around it.
                        Canvas {
                            id: corners

                            property color ink: root.surfaceColor
                            readonly property var drawnFrom: [ink, width, height]

                            anchors.fill: parent
                            z: 5
                            antialiasing: true
                            onDrawnFromChanged: requestPaint()
                            onVisibleChanged: if (visible) requestPaint()

                            onPaint: {
                                const ctx = getContext("2d");
                                const w = width, h = height, r = win.mapRadius, q = Math.PI / 2;
                                ctx.clearRect(0, 0, w, h);
                                ctx.fillStyle = Qt.rgba(ink.r, ink.g, ink.b, ink.a);
                                ctx.beginPath();
                                ctx.moveTo(0, 0);
                                ctx.lineTo(r, 0);
                                ctx.arc(r, r, r, 3 * q, 2 * q, true);
                                ctx.closePath();
                                ctx.moveTo(w, 0);
                                ctx.lineTo(w, r);
                                ctx.arc(w - r, r, r, 0, 3 * q, true);
                                ctx.closePath();
                                ctx.moveTo(w, h);
                                ctx.lineTo(w - r, h);
                                ctx.arc(w - r, h - r, r, q, 0, true);
                                ctx.closePath();
                                ctx.moveTo(0, h);
                                ctx.lineTo(0, h - r);
                                ctx.arc(r, h - r, r, 2 * q, q, true);
                                ctx.closePath();
                                ctx.fill();
                            }
                        }

                        Rectangle {
                            anchors.fill: parent
                            z: 6
                            radius: win.mapRadius
                            color: "transparent"
                            border.width: 1
                            border.color: root.lineColor
                        }
                    }
                }

                // A few lines of text, a checklist, or both: under the map, or by
                // themselves when there is none.
                Item {
                    id: body

                    readonly property real topPad: root.hasMap ? 5 : root.hasHeader ? 10 : 13

                    width: parent.width
                    height: root.hasBody ? topPad + bodyColumn.height + 13 : 0
                    visible: root.hasBody

                    Rectangle {
                        x: 14
                        width: parent.width - 28
                        height: 1
                        color: root.lineColor
                        visible: root.hasHeader && !root.hasMap
                    }

                    Column {
                        id: bodyColumn

                        x: 14
                        y: body.topPad
                        width: parent.width - 28
                        spacing: 8

                        Text {
                            width: parent.width
                            visible: root.text !== ""
                            text: root.text
                            textFormat: Text.PlainText
                            color: root.textColor
                            wrapMode: Text.Wrap
                            maximumLineCount: 8
                            elide: Text.ElideRight
                            lineHeight: 1.25
                            font.family: "monospace"
                            font.pixelSize: 12
                        }

                        Column {
                            width: parent.width
                            visible: itemModel.count > 0
                            spacing: 5

                            Repeater {
                                model: itemModel

                                delegate: Item {
                                    id: row

                                    required property string iid
                                    required property string label
                                    required property bool done

                                    width: bodyColumn.width
                                    height: Math.max(16, rowText.height)

                                    Rectangle {
                                        id: box

                                        y: 2
                                        width: 12
                                        height: 12
                                        radius: 3.5
                                        color: Qt.rgba(root.accentColor.r, root.accentColor.g, root.accentColor.b, row.done ? 1 : 0)
                                        border.width: 1
                                        border.color: row.done ? root.accentColor
                                                               : Qt.rgba(root.textColor.r, root.textColor.g, root.textColor.b, 0.5)

                                        Behavior on color {
                                            enabled: !root.reduceMotion
                                            ColorAnimation { duration: 180 }
                                        }

                                        Canvas {
                                            property color ink: root.onAccent

                                            anchors.centerIn: parent
                                            width: 9
                                            height: 9
                                            antialiasing: true
                                            scale: row.done ? 1 : 0
                                            visible: scale > 0.01
                                            onInkChanged: requestPaint()
                                            onVisibleChanged: if (visible) requestPaint()
                                            Component.onCompleted: requestPaint()

                                            Behavior on scale {
                                                enabled: !root.reduceMotion
                                                NumberAnimation { duration: 220; easing.type: Easing.OutBack }
                                            }

                                            onPaint: {
                                                const ctx = getContext("2d");
                                                ctx.clearRect(0, 0, width, height);
                                                ctx.strokeStyle = "" + ink;
                                                ctx.lineWidth = 1.7;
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

                                    Text {
                                        id: rowText

                                        x: 21
                                        width: row.width - 21
                                        text: row.label
                                        textFormat: Text.PlainText
                                        color: row.done ? root.mutedTextColor : root.textColor
                                        opacity: row.done ? 0.8 : 1
                                        wrapMode: Text.Wrap
                                        maximumLineCount: 2
                                        elide: Text.ElideRight
                                        font.family: "monospace"
                                        font.pixelSize: 12
                                        font.strikeout: row.done

                                        Behavior on color {
                                            enabled: !root.reduceMotion
                                            ColorAnimation { duration: 180 }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
