// Standalone Quickshell entry point used by `fogg overlay` / fogg-overlay.service.
// When installed as an Omarchy plugin (`easternvikings.fogg`), Service.qml mounts SparkOverlay directly inside omarchy-shell.
import QtQuick
import Quickshell

ShellRoot {
    SparkOverlay {
        // Check the socket before binding it, and leave if a live overlay has it.
        prepareSocket: true
        standalone: true
    }
}
