// Standalone Quickshell entry point used by `fogg overlay` / fogg-overlay.service.
// When installed as an Omarchy plugin (`suns.fogg`), Service.qml mounts SparkOverlay directly inside omarchy-shell.
import QtQuick
import Quickshell

ShellRoot {
    SparkOverlay {
        prepareSocket: false
    }
}
