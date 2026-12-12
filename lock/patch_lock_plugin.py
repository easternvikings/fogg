#!/usr/bin/env python3
"""Safe, idempotent, reversible patcher for the Omarchy lock screen plugin.

Clones (when needed) or patches a user-owned Omarchy lock plugin directory
(e.g. ~/.config/omarchy/plugins/<user>.lock) with Fogg Tier 2 native voice
unlock UI components (`VoiceUnlockModel.js`, `VoiceIndicator.qml`, and strict
anchored patches to `LockView.qml` and `Service.qml`).

Usage:
    patch_lock_plugin.py [--source-dir DIR] [--target-dir DIR] (--apply | --check | --dry-run | --revert)
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import difflib
import getpass
import json
import os
import re
import shutil
import sys
from typing import Sequence

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
DEFAULT_SOURCE_DIR = "/usr/share/omarchy/shell/plugins/lock"
ASSET_FILES = ("VoiceUnlockModel.js", "VoiceIndicator.qml")
MARKER_PREFIX = "// FOGG-VOICE-UNLOCK:"


class PatchError(RuntimeError):
    """Raised when an upstream anchor is missing, ambiguous, or corrupted."""


@dataclass(frozen=True)
class PatchHunk:
    hunk_id: str
    description: str
    kind: str  # "insert_after" or "replace"
    anchor: str
    body: str


def _begin_marker(hunk_id: str) -> str:
    return f"{MARKER_PREFIX}BEGIN {hunk_id}"


def _end_marker(hunk_id: str) -> str:
    return f"{MARKER_PREFIX}END {hunk_id}"


def _detect_indent(block: str) -> str:
    for line in block.splitlines():
        if line.strip():
            return line[: len(line) - len(line.lstrip(" \t"))]
    return ""


def _wrap_block(hunk: PatchHunk) -> str:
    indent = _detect_indent(hunk.body) or _detect_indent(hunk.anchor)
    return f"{indent}{_begin_marker(hunk.hunk_id)}\n{hunk.body}\n{indent}{_end_marker(hunk.hunk_id)}"


LOCKVIEW_HUNKS: tuple[PatchHunk, ...] = (
    PatchHunk(
        hunk_id="lockview_import",
        description="Import VoiceUnlockModel.js in LockView.qml",
        kind="insert_after",
        anchor="import qs.Ui",
        body='import "VoiceUnlockModel.js" as VoiceUnlockModel',
    ),
    PatchHunk(
        hunk_id="lockview_properties",
        description="Add voice unlock state properties to LockView.qml",
        kind="insert_after",
        anchor=(
            "  property bool fingerprintConfigured: false\n"
            "  property bool fingerprintUnavailable: false"
        ),
        body=(
            "  property bool voiceConfigured: false\n"
            '  property string voiceState: "idle"\n'
            "  property real voiceLevel: 0\n"
            '  property string voiceMessage: ""\n'
            "  property int voiceFails: 0\n"
            "  property int voiceMaxFails: VoiceUnlockModel.DEFAULT_MAX_FAILS\n"
            "  property int voiceShakeCount: 0\n"
            "  property string voiceErrorColor: VoiceUnlockModel.DEFAULT_ERROR_COLOR\n"
            "  readonly property bool voiceActive: VoiceUnlockModel.isVoiceActive(voiceState)\n"
            "  readonly property bool voiceCancellable: VoiceUnlockModel.isVoiceCancellable(voiceState)\n"
            "  readonly property color resolvedVoiceErrorColor: VoiceUnlockModel.resolveErrorColor(voiceErrorColor)\n"
            "  readonly property string voiceSide: VoiceUnlockModel.voiceIndicatorSide(fingerprintConfigured, voiceConfigured)"
        ),
    ),
    PatchHunk(
        hunk_id="lockview_reserve_and_border",
        description="Generalize indicatorReserve and resolve voice pill/border state in LockView.qml",
        kind="replace",
        anchor=(
            "  // Space to keep clear on each side of the field for the fingerprint icon\n"
            "  // (icon width plus a gap) so the centered dots never run under it.\n"
            "  readonly property real fingerprintReserve: fingerprintConfigured ? Math.round(fingerprintIcon.implicitWidth + 12) : 0\n"
            "  // Shrink the dots to fit once the password outgrows the field, so every\n"
            "  // keystroke stays visible — otherwise long passwords clip with no feedback.\n"
            "  readonly property real passwordDotScale: dotMetrics.advanceWidth > 0\n"
            "    ? Math.min(1, (passwordInput.width - 4) / dotMetrics.advanceWidth)\n"
            "    : 1\n"
            "  readonly property bool showPasswordCursor: inputEnabled && !authenticatingPassword && failureMessage.length === 0\n"
            "  readonly property bool errorState: failureMessage.length > 0\n"
            "  readonly property var inputBorderSpec: errorState\n"
            '    ? Border.surfaceSpec("lock", "border-error", Commons.Color.lock.borderError, root.outlineThickness, "border-alpha")\n'
            '    : Border.surfaceSpec("lock", "border-active", Commons.Color.lock.borderActive, root.outlineThickness, "border-alpha")'
        ),
        body=(
            "  // Symmetric space reserved on both sides of the field for right/left\n"
            "  // edge indicators (fingerprint and/or voice) so centered dots never clip.\n"
            "  readonly property real indicatorReserve: VoiceUnlockModel.computeIndicatorReserve(\n"
            "    fingerprintConfigured,\n"
            "    fingerprintIcon.implicitWidth,\n"
            "    voiceConfigured,\n"
            "    voiceIndicator.implicitWidth\n"
            "  )\n"
            "  // Shrink the dots to fit once the password outgrows the field, so every\n"
            "  // keystroke stays visible — otherwise long passwords clip with no feedback.\n"
            "  readonly property real passwordDotScale: dotMetrics.advanceWidth > 0\n"
            "    ? Math.min(1, (passwordInput.width - 4) / dotMetrics.advanceWidth)\n"
            "    : 1\n"
            "  readonly property var pillState: VoiceUnlockModel.resolvePillState({\n"
            "    authenticatingPassword: root.authenticatingPassword,\n"
            "    hasPasswordText: passwordInput.text.length > 0,\n"
            "    failureMessage: root.failureMessage,\n"
            "    placeholderText: root.placeholderText,\n"
            '    checkingText: Commons.I18n.t("lock.checking"),\n'
            "    voiceConfigured: root.voiceConfigured,\n"
            "    voiceState: root.voiceState,\n"
            "    voiceMessage: root.voiceMessage\n"
            "  })\n"
            "  readonly property bool showPasswordCursor: inputEnabled && !authenticatingPassword && !voiceActive && pillState.showCursor\n"
            "  readonly property bool errorState: failureMessage.length > 0\n"
            '  readonly property bool voiceMismatchBorder: !errorState && pillState.borderTone === "voiceError"\n'
            "  readonly property var inputBorderSpec: errorState\n"
            '    ? Border.surfaceSpec("lock", "border-error", Commons.Color.lock.borderError, root.outlineThickness, "border-alpha")\n'
            "    : (voiceMismatchBorder\n"
            "        ? Border.flat(root.resolvedVoiceErrorColor, root.outlineThickness)\n"
            '        : Border.surfaceSpec("lock", "border-active", Commons.Color.lock.borderActive, root.outlineThickness, "border-alpha"))'
        ),
    ),
    PatchHunk(
        hunk_id="lockview_signals_and_handlers",
        description="Add voice cancel signals, 70ms prompt dip handler, and voice shake handler",
        kind="insert_after",
        anchor=(
            "  signal submitPassword(string password)\n"
            "  signal passwordTextEdited(string password)\n"
            "  signal clearFailureRequested()\n"
            "  signal wakeRequested()"
        ),
        body=(
            "  signal cancelVoiceRequested()\n"
            "  signal clearVoiceSoftErrorRequested()\n"
            "\n"
            '  property string displayedPromptText: ""\n'
            '  property string displayedPromptTone: "placeholder"\n'
            "  property bool displayedPromptItalic: false\n"
            "\n"
            "  function applyPromptDisplay() {\n"
            "    displayedPromptText = pillState.promptText\n"
            "    displayedPromptTone = pillState.promptTone\n"
            "    displayedPromptItalic = pillState.promptItalic\n"
            "  }\n"
            "\n"
            "  function promptColorForTone(tone) {\n"
            '    if (tone === "text") return Commons.Color.lock.text\n'
            '    if (tone === "voiceError") return root.resolvedVoiceErrorColor\n'
            '    if (tone === "error") return Commons.Color.lock.textError\n'
            "    return Commons.Color.lock.placeholder\n"
            "  }\n"
            "\n"
            "  onPillStateChanged: {\n"
            "    if (!viewReady) {\n"
            "      applyPromptDisplay()\n"
            "      return\n"
            "    }\n"
            "    if (displayedPromptText === pillState.promptText) {\n"
            "      displayedPromptTone = pillState.promptTone\n"
            "      displayedPromptItalic = pillState.promptItalic\n"
            "      return\n"
            "    }\n"
            "    if (VoiceUnlockModel.shouldDipText(displayedPromptText, pillState.promptText) && !Style.reduceMotion) {\n"
            "      promptDipAnimation.restart()\n"
            "    } else {\n"
            "      promptDipAnimation.stop()\n"
            "      promptLabel.opacity = 1\n"
            "      applyPromptDisplay()\n"
            "    }\n"
            "  }\n"
            "\n"
            "  onVoiceShakeCountChanged: {\n"
            "    if (!viewReady) return\n"
            "    if (voiceShakeCount > 0 && !Style.reduceMotion) {\n"
            "      shakeAnimation.restart()\n"
            "    } else {\n"
            "      shakeAnimation.stop()\n"
            "      shakeTransform.x = 0\n"
            "    }\n"
            "  }"
        ),
    ),
    PatchHunk(
        hunk_id="lockview_init_prompt",
        description="Initialize displayed prompt on Component.onCompleted",
        kind="insert_after",
        anchor="  Component.onCompleted: {\n    viewReady = true",
        body="    applyPromptDisplay()",
    ),
    PatchHunk(
        hunk_id="lockview_input_margins",
        description="Use symmetric indicatorReserve on passwordInput left/right margins",
        kind="replace",
        anchor=(
            "        // Reserve the fingerprint icon's width on both sides so the centered\n"
            "        // dots stay symmetric and never slide under the icon as they grow.\n"
            "        anchors.rightMargin: inputField.borderRight + 18 + root.fingerprintReserve\n"
            "        anchors.bottomMargin: inputField.borderBottom\n"
            "        anchors.leftMargin: inputField.borderLeft + 18 + root.fingerprintReserve"
        ),
        body=(
            "        // Reserve the indicator slot width symmetrically on both sides so centered\n"
            "        // dots and prompt text never shift or slide under edge indicators.\n"
            "        anchors.rightMargin: inputField.borderRight + 18 + root.indicatorReserve\n"
            "        anchors.bottomMargin: inputField.borderBottom\n"
            "        anchors.leftMargin: inputField.borderLeft + 18 + root.indicatorReserve"
        ),
    ),
    PatchHunk(
        hunk_id="lockview_input_readonly",
        description="Make passwordInput readOnly during the 150ms voice unlock confirm pulse",
        kind="replace",
        anchor="        readOnly: root.authenticatingPassword",
        body='        readOnly: root.authenticatingPassword || root.voiceState === "unlocked"',
    ),
    PatchHunk(
        hunk_id="lockview_input_cancel_hooks",
        description="Cancel active (listening/checking) voice auth on Escape or keyboard input",
        kind="replace",
        anchor=(
            "        onTextChanged: {\n"
            "          if (!root.syncingPasswordText) root.passwordTextEdited(text)\n"
            "          if (text.length > 0) {\n"
            "            root.wakeRequested()\n"
            "          }\n"
            "          if (text.length > 0 && root.failureMessage.length > 0) root.clearFailureRequested()\n"
            "        }\n"
            "\n"
            "        onAccepted: {\n"
            "          var submitted = root.passwordText\n"
            '          root.passwordTextEdited("")\n'
            "          if (submitted.length > 0) root.submitPassword(submitted)\n"
            "        }\n"
            "\n"
            "        Keys.onPressed: function(event) {\n"
            "          root.wakeRequested()\n"
            "          if (event.isAutoRepeat && root.dropsAutoRepeat(event.key)) {\n"
            "            event.accepted = true\n"
            "            return\n"
            "          }\n"
            "          if (event.key === Qt.Key_Escape || (event.modifiers & Qt.ControlModifier && event.key === Qt.Key_U)) {\n"
            '            root.passwordTextEdited("")\n'
            "            event.accepted = true\n"
            "          }\n"
            "        }"
        ),
        body=(
            "        onTextChanged: {\n"
            "          if (!root.syncingPasswordText) root.passwordTextEdited(text)\n"
            "          if (text.length > 0) {\n"
            "            root.wakeRequested()\n"
            "            if (root.voiceCancellable) root.cancelVoiceRequested()\n"
            '            if (root.voiceState === "soft_error" || root.voiceState === "mismatch") root.clearVoiceSoftErrorRequested()\n'
            "          }\n"
            "          if (text.length > 0 && root.failureMessage.length > 0) root.clearFailureRequested()\n"
            "        }\n"
            "\n"
            "        onAccepted: {\n"
            "          if (root.voiceCancellable) root.cancelVoiceRequested()\n"
            "          var submitted = root.passwordText\n"
            '          root.passwordTextEdited("")\n'
            "          if (submitted.length > 0) root.submitPassword(submitted)\n"
            "        }\n"
            "\n"
            "        Keys.onPressed: function(event) {\n"
            "          root.wakeRequested()\n"
            "          if (event.isAutoRepeat && root.dropsAutoRepeat(event.key)) {\n"
            "            event.accepted = true\n"
            "            return\n"
            "          }\n"
            "          if (VoiceUnlockModel.shouldCancelVoiceOnKey(event.key, event.text)) {\n"
            "            if (root.voiceCancellable) root.cancelVoiceRequested()\n"
            '            else if (root.voiceState === "soft_error" || root.voiceState === "mismatch") root.clearVoiceSoftErrorRequested()\n'
            "          }\n"
            "          if (event.key === Qt.Key_Escape || (event.modifiers & Qt.ControlModifier && event.key === Qt.Key_U)) {\n"
            '            root.passwordTextEdited("")\n'
            "            event.accepted = true\n"
            "          }\n"
            "        }"
        ),
    ),
    PatchHunk(
        hunk_id="lockview_prompt_and_indicators",
        description="Add listening border highlight, 70ms prompt dip, and 21px VoiceIndicator slot",
        kind="replace",
        anchor=(
            "      Text {\n"
            "        textFormat: Text.PlainText\n"
            "        anchors.fill: passwordInput\n"
            '        text: root.authenticatingPassword ? Commons.I18n.t("lock.checking") : (root.failureMessage.length > 0 ? root.failureMessage : root.placeholderText)\n'
            "        visible: passwordInput.text.length === 0\n"
            "        color: root.authenticatingPassword ? Commons.Color.lock.text : (root.failureMessage.length > 0 ? Commons.Color.lock.textError : Commons.Color.lock.placeholder)\n"
            "        font.family: Style.font.family\n"
            "        font.pixelSize: root.fieldFontSize\n"
            "        font.italic: !root.authenticatingPassword && root.failureMessage.length > 0\n"
            "        horizontalAlignment: Text.AlignHCenter\n"
            "        verticalAlignment: Text.AlignVCenter\n"
            "        elide: Text.ElideRight\n"
            "      }\n"
            "\n"
            "      // Fingerprint hint pinned inside the field's right edge when a sensor is\n"
            "      // enrolled, so the user knows they can touch to unlock instead of typing.\n"
            "      // Matches hyprlock, which draws its fingerprint icon in the same spot.\n"
            "      // A reader the shell cannot reach crosses out rather than disappears, so\n"
            "      // it stops inviting touches that can never unlock.\n"
            "      Text {\n"
            "        id: fingerprintIcon\n"
            '        objectName: "fingerprintIndicator"\n'
            "        textFormat: Text.PlainText\n"
            "        anchors.right: parent.right\n"
            "        anchors.rightMargin: inputField.borderRight + 18\n"
            "        anchors.verticalCenter: parent.verticalCenter\n"
            "        visible: root.fingerprintConfigured\n"
            '        text: root.fingerprintUnavailable ? "󰺱" : "󰈷"\n'
            "        color: root.fingerprintUnavailable ? Commons.Color.lock.textError : Commons.Color.lock.placeholder\n"
            "        font.family: Style.font.family\n"
            "        font.pixelSize: Math.round(root.fieldFontSize * 1.1)\n"
            "        horizontalAlignment: Text.AlignHCenter\n"
            "        verticalAlignment: Text.AlignVCenter\n"
            "      }"
        ),
        body=(
            "      // Subtle breathing border highlight while voice unlock is actively listening.\n"
            "      Rectangle {\n"
            "        id: listeningBorderRing\n"
            '        objectName: "voiceListeningBorderRing"\n'
            "        anchors.fill: parent\n"
            "        radius: inputField.radius\n"
            '        color: "transparent"\n'
            "        border.width: root.outlineThickness\n"
            "        border.color: Commons.Color.lock.text\n"
            "        visible: root.pillState.listeningBorderActive\n"
            "        opacity: Style.reduceMotion ? 0.38 : 0.22\n"
            "\n"
            "        SequentialAnimation on opacity {\n"
            "          running: listeningBorderRing.visible && !Style.reduceMotion\n"
            "          loops: Animation.Infinite\n"
            "          NumberAnimation { to: 0.54; duration: Style.duration(900); easing.type: Easing.InOutSine }\n"
            "          NumberAnimation { to: 0.18; duration: Style.duration(900); easing.type: Easing.InOutSine }\n"
            "        }\n"
            "      }\n"
            "\n"
            "      Text {\n"
            "        id: promptLabel\n"
            '        objectName: "lockPromptLabel"\n'
            "        textFormat: Text.PlainText\n"
            "        anchors.fill: passwordInput\n"
            "        text: root.displayedPromptText.length > 0 ? root.displayedPromptText : root.pillState.promptText\n"
            "        visible: passwordInput.text.length === 0\n"
            "        color: root.promptColorForTone(root.displayedPromptText.length > 0 ? root.displayedPromptTone : root.pillState.promptTone)\n"
            "        font.family: Style.font.family\n"
            "        font.pixelSize: root.fieldFontSize\n"
            "        font.italic: root.displayedPromptText.length > 0 ? root.displayedPromptItalic : root.pillState.promptItalic\n"
            "        horizontalAlignment: Text.AlignHCenter\n"
            "        verticalAlignment: Text.AlignVCenter\n"
            "        elide: Text.ElideRight\n"
            "      }\n"
            "\n"
            '      // Crisp 70ms (35ms out + 35ms in) dip when swapping active voice labels\n'
            '      // such as "Listening…" -> "Checking…", avoiding monospace cross-fade.\n'
            "      SequentialAnimation {\n"
            "        id: promptDipAnimation\n"
            "        running: false\n"
            "        NumberAnimation {\n"
            "          target: promptLabel\n"
            '          property: "opacity"\n'
            "          to: 0\n"
            "          duration: VoiceUnlockModel.textDipHalfMs(Style.reduceMotion)\n"
            "          easing.type: Easing.OutQuad\n"
            "        }\n"
            "        ScriptAction {\n"
            "          script: root.applyPromptDisplay()\n"
            "        }\n"
            "        NumberAnimation {\n"
            "          target: promptLabel\n"
            '          property: "opacity"\n'
            "          to: 1\n"
            "          duration: VoiceUnlockModel.textDipHalfMs(Style.reduceMotion)\n"
            "          easing.type: Easing.InQuad\n"
            "        }\n"
            "      }\n"
            "\n"
            "      // Fingerprint hint pinned inside the field's right edge when a sensor is\n"
            "      // enrolled, so the user knows they can touch to unlock instead of typing.\n"
            "      // Matches hyprlock, which draws its fingerprint icon in the same spot.\n"
            "      // A reader the shell cannot reach crosses out rather than disappears, so\n"
            "      // it stops inviting touches that can never unlock.\n"
            "      Text {\n"
            "        id: fingerprintIcon\n"
            '        objectName: "fingerprintIndicator"\n'
            "        textFormat: Text.PlainText\n"
            "        anchors.right: parent.right\n"
            "        anchors.rightMargin: inputField.borderRight + 18\n"
            "        anchors.verticalCenter: parent.verticalCenter\n"
            "        visible: root.fingerprintConfigured\n"
            '        text: root.fingerprintUnavailable ? "󰺱" : "󰈷"\n'
            "        color: root.fingerprintUnavailable ? Commons.Color.lock.textError : Commons.Color.lock.placeholder\n"
            "        font.family: Style.font.family\n"
            "        font.pixelSize: Math.round(root.fieldFontSize * 1.1)\n"
            "        horizontalAlignment: Text.AlignHCenter\n"
            "        verticalAlignment: Text.AlignVCenter\n"
            "      }\n"
            "\n"
            "      // Fixed 21px voice unlock slot. Sits on the right edge when voice is the\n"
            "      // sole edge indicator, or symmetrically on the left edge when fingerprint\n"
            "      // is also enrolled so centered dots stay dead-center.\n"
            "      VoiceIndicator {\n"
            "        id: voiceIndicator\n"
            '        objectName: "voiceIndicator"\n'
            "        anchors.verticalCenter: parent.verticalCenter\n"
            '        anchors.right: root.voiceSide === "right" ? parent.right : undefined\n'
            "        anchors.rightMargin: inputField.borderRight + 18\n"
            '        anchors.left: root.voiceSide === "left" ? parent.left : undefined\n'
            "        anchors.leftMargin: inputField.borderLeft + 18\n"
            "        visible: root.voiceConfigured\n"
            "        voiceState: root.voiceState\n"
            "        level: root.voiceLevel\n"
            "        errorColor: root.voiceErrorColor\n"
            "        glyphPixelSize: Math.round(root.fieldFontSize * 1.1)\n"
            "      }"
        ),
    ),
    PatchHunk(
        hunk_id="lockview_paused_notice",
        description="Add voicePausedNotice below pill matching fingerprintUnavailableNotice",
        kind="replace",
        anchor=(
            "    Text {\n"
            '      objectName: "fingerprintUnavailableNotice"\n'
            "      textFormat: Text.PlainText\n"
            "      anchors.top: inputField.bottom\n"
            "      anchors.topMargin: 18\n"
            "      anchors.horizontalCenter: inputField.horizontalCenter\n"
            "      visible: root.fingerprintConfigured && root.fingerprintUnavailable\n"
            '      text: Commons.I18n.t("lock.fingerprintUnavailable")\n'
            "      color: Commons.Color.lock.textError\n"
            "      font.family: Style.font.family\n"
            "      font.pixelSize: Style.font.heading\n"
            "      font.italic: true\n"
            "      horizontalAlignment: Text.AlignHCenter\n"
            "    }"
        ),
        body=(
            "    Text {\n"
            "      id: fingerprintUnavailableNotice\n"
            '      objectName: "fingerprintUnavailableNotice"\n'
            "      textFormat: Text.PlainText\n"
            "      anchors.top: inputField.bottom\n"
            "      anchors.topMargin: 18\n"
            "      anchors.horizontalCenter: inputField.horizontalCenter\n"
            "      visible: root.fingerprintConfigured && root.fingerprintUnavailable\n"
            '      text: Commons.I18n.t("lock.fingerprintUnavailable")\n'
            "      color: Commons.Color.lock.textError\n"
            "      font.family: Style.font.family\n"
            "      font.pixelSize: Style.font.heading\n"
            "      font.italic: true\n"
            "      horizontalAlignment: Text.AlignHCenter\n"
            "    }\n"
            "\n"
            "    Text {\n"
            "      id: voicePausedNotice\n"
            '      objectName: "voicePausedNotice"\n'
            "      textFormat: Text.PlainText\n"
            "      anchors.top: fingerprintUnavailableNotice.visible ? fingerprintUnavailableNotice.bottom : inputField.bottom\n"
            "      anchors.topMargin: fingerprintUnavailableNotice.visible ? 6 : 18\n"
            "      anchors.horizontalCenter: inputField.horizontalCenter\n"
            "      visible: root.pillState.showPausedNotice\n"
            "      text: root.pillState.pausedNoticeText\n"
            "      color: root.resolvedVoiceErrorColor\n"
            "      font.family: Style.font.family\n"
            "      font.pixelSize: Style.font.heading\n"
            "      font.italic: true\n"
            "      horizontalAlignment: Text.AlignHCenter\n"
            "    }"
        ),
    ),
)

SERVICE_HUNKS: tuple[PatchHunk, ...] = (
    PatchHunk(
        hunk_id="service_import",
        description="Import VoiceUnlockModel.js in Service.qml",
        kind="insert_after",
        anchor='import "FingerprintModel.js" as FingerprintModel',
        body='import "VoiceUnlockModel.js" as VoiceUnlockModel',
    ),
    PatchHunk(
        hunk_id="service_properties",
        description="Add voice unlock state properties to Service.qml",
        kind="insert_after",
        anchor=(
            "  property bool passwordPamConfigured: false\n"
            "  property bool fingerprintConfigured: false"
        ),
        body=(
            "  property bool voiceConfigured: false\n"
            '  property string voiceState: "idle"\n'
            "  property real voiceLevel: 0\n"
            '  property string voiceMessage: ""\n'
            "  property int voiceFails: 0\n"
            "  property int voiceMaxFails: VoiceUnlockModel.DEFAULT_MAX_FAILS\n"
            "  property int voiceShakeCount: 0\n"
            "  property string voiceErrorColor: VoiceUnlockModel.DEFAULT_ERROR_COLOR\n"
            "  property bool voicePamAuthenticating: false\n"
            "  property bool voiceUnlockedThisAttempt: false\n"
            "  property double voiceLastWarmupMs: 0\n"
            "  readonly property bool voiceActive: VoiceUnlockModel.isVoiceActive(voiceState)"
        ),
    ),
    PatchHunk(
        hunk_id="service_authenticating",
        description="Include voiceActive in root.authenticating",
        kind="replace",
        anchor="  readonly property bool authenticating: authenticatingPassword || fingerprintAuthenticating",
        body="  readonly property bool authenticating: authenticatingPassword || fingerprintAuthenticating || voiceActive",
    ),
    PatchHunk(
        hunk_id="service_reset_auth",
        description="Reset voice authentication state in resetAuthenticationState()",
        kind="replace",
        anchor=(
            "    if (passwordPam.active) passwordPam.abort()\n"
            "    if (fingerprintPam.active) fingerprintPam.abort()\n"
            "  }"
        ),
        body=(
            "    if (passwordPam.active) passwordPam.abort()\n"
            "    if (fingerprintPam.active) fingerprintPam.abort()\n"
            '    voiceState = "idle"\n'
            "    voiceLevel = 0\n"
            '    voiceMessage = ""\n'
            "    voiceFails = 0\n"
            "    voiceShakeCount = 0\n"
            "    voicePamAuthenticating = false\n"
            "    voiceUnlockedThisAttempt = false\n"
            "    voiceUnlockConfirmTimer.stop()\n"
            "    voiceSoftErrorTimer.stop()\n"
            "    if (voicePam.active) voicePam.abort()\n"
            "  }"
        ),
    ),
    PatchHunk(
        hunk_id="service_finish_unlock",
        description="Reset voice fails on disk when unlocking via password/fingerprint",
        kind="replace",
        anchor=(
            "  function finishUnlock() {\n"
            "    if (!root.currentlyLocked()) return\n"
            "\n"
            "    lockRequested = false\n"
            "    pendingSessionLock = false\n"
            "    sessionLockStabilizeTimer.stop()\n"
            "    pendingSessionLockTimer.stop()\n"
            "    resetAuthenticationState()\n"
            "    idleBlankTimer.stop()\n"
            "    sessionLock.locked = false\n"
            "    syncSessionLocked()\n"
            '    logEvent("unlocked")\n'
            "    runWake()\n"
            "  }"
        ),
        body=(
            "  function finishUnlock() {\n"
            "    if (!root.currentlyLocked()) return\n"
            "\n"
            "    var resetVoiceFailsOnDisk = !root.voiceUnlockedThisAttempt && root.voiceConfigured\n"
            "    lockRequested = false\n"
            "    pendingSessionLock = false\n"
            "    sessionLockStabilizeTimer.stop()\n"
            "    pendingSessionLockTimer.stop()\n"
            "    resetAuthenticationState()\n"
            "    idleBlankTimer.stop()\n"
            "    sessionLock.locked = false\n"
            "    syncSessionLocked()\n"
            '    logEvent("unlocked")\n'
            "    if (resetVoiceFailsOnDisk && !voiceResetFailsProc.running) {\n"
            "      voiceResetFailsProc.running = true\n"
            "    }\n"
            "    runWake()\n"
            "  }"
        ),
    ),
    PatchHunk(
        hunk_id="service_run_wake",
        description="Guard idleBlankTimer re-arm while authenticating/voiceActive and fire rate-limited warmup",
        kind="replace",
        anchor=(
            "    if (!wakeProcess.running) wakeProcess.running = true\n"
            "    if (lockRequested) armBlankTimer(delayMs)\n"
            "    resumeFingerprint()\n"
            "    nudgeFingerprint()\n"
            "  }"
        ),
        body=(
            "    if (!wakeProcess.running) wakeProcess.running = true\n"
            "    if (lockRequested && !authenticatingPassword && !voiceActive) armBlankTimer(delayMs)\n"
            "    resumeFingerprint()\n"
            "    nudgeFingerprint()\n"
            "    triggerVoiceWarmup()\n"
            "  }"
        ),
    ),
    PatchHunk(
        hunk_id="service_voice_methods",
        description="Add voice state, submitVoice, cancel, warmup, and 150ms confirm pulse handlers",
        kind="insert_after",
        anchor=(
            "  function handleFingerprintFinished(result) {\n"
            "    if (result === PamResult.Success && lockRequested) {\n"
            "      // A match after a run of misses is the recovery too; the unlock resets\n"
            "      // the streak without settling, so log it here or it leaves no trace.\n"
            '      if (fingerprintUnreachedStreak > 0) logEvent("fingerprint-recovered: streak=" + fingerprintUnreachedStreak)\n'
            "      finishUnlock()\n"
            "    } else {\n"
            "      settleFingerprintAttempt(result === PamResult.Error)\n"
            "    }\n"
            "  }"
        ),
        body=(
            "  function triggerVoiceWarmup() {\n"
            "    if (!lockRequested || !voiceConfigured) return\n"
            "    var now = Date.now()\n"
            "    if (!VoiceUnlockModel.shouldWarmup(now, voiceLastWarmupMs, VoiceUnlockModel.WARMUP_COOLDOWN_MS)) return\n"
            "    if (voiceWarmupProc.running) return\n"
            "    voiceLastWarmupMs = now\n"
            "    voiceWarmupProc.running = true\n"
            "  }\n"
            "\n"
            "  function applyVoiceState(payload) {\n"
            "    var res = VoiceUnlockModel.parseStatePayload(payload, {\n"
            "      state: voiceState,\n"
            "      level: voiceLevel,\n"
            "      message: voiceMessage,\n"
            "      fails: voiceFails,\n"
            "      maxFails: voiceMaxFails\n"
            "    })\n"
            '    if (!res.ok) return "invalid"\n'
            '    if (!root.currentlyLocked()) return "unlocked"\n'
            "\n"
            '    if (res.kind === "level") {\n'
            '      if (voiceState === "listening") voiceLevel = res.level\n'
            '      return "ok"\n'
            "    }\n"
            "\n"
            "    voiceSoftErrorTimer.stop()\n"
            '    if (res.state !== "unlocked") voiceUnlockConfirmTimer.stop()\n'
            "\n"
            '    if (res.state === "listening") {\n'
            '      failureMessage = ""\n'
            "      runWake()\n"
            "    }\n"
            "\n"
            "    voiceFails = res.fails\n"
            "    voiceMaxFails = res.maxFails\n"
            "    voiceState = res.state\n"
            "    voiceLevel = res.level\n"
            "    voiceMessage = res.message\n"
            "\n"
            '    if (res.state !== "listening" && res.shouldWake) {\n'
            "      runWake()\n"
            "    }\n"
            "\n"
            "    if (res.shouldShake) voiceShakeCount += 1\n"
            "    if (res.shouldAutoClearSoftError) voiceSoftErrorTimer.restart()\n"
            '    return "ok"\n'
            "  }\n"
            "\n"
            "  function submitVoiceAuth() {\n"
            '    if (!root.currentlyLocked() || !root.lockRequested) return "unlocked"\n'
            '    if (!root.voiceConfigured) return "unconfigured"\n'
            '    if (voicePam.active || voicePamAuthenticating) return "busy"\n'
            '    if (root.voiceState === "paused") return "paused"\n'
            "\n"
            "    voiceSoftErrorTimer.stop()\n"
            "    voiceUnlockConfirmTimer.stop()\n"
            "    voiceLevel = 0\n"
            '    voiceMessage = ""\n'
            '    voiceState = "checking"\n'
            "    voicePamAuthenticating = true\n"
            "\n"
            "    if (!voicePam.start()) {\n"
            '      handleVoicePamError("start-failed")\n'
            '      return "failed"\n'
            "    }\n"
            '    return "ok"\n'
            "  }\n"
            "\n"
            "  function cancelVoiceAuth() {\n"
            '    if (voiceState === "unlocked") return\n'
            "    voiceUnlockConfirmTimer.stop()\n"
            "    voiceSoftErrorTimer.stop()\n"
            "    voicePamAuthenticating = false\n"
            "    if (voicePam.active) voicePam.abort()\n"
            "    var wasCancellable = VoiceUnlockModel.isVoiceCancellable(voiceState)\n"
            '    if (voiceState !== "paused") {\n'
            '      voiceState = "idle"\n'
            '      voiceMessage = ""\n'
            "    }\n"
            "    voiceLevel = 0\n"
            "    if (wasCancellable && !voiceCancelProc.running) {\n"
            "      voiceCancelProc.running = true\n"
            "    }\n"
            "  }\n"
            "\n"
            "  function clearVoiceSoftError() {\n"
            '    if (voiceState === "soft_error" || voiceState === "mismatch") {\n'
            "      voiceSoftErrorTimer.stop()\n"
            '      voiceState = "idle"\n'
            '      voiceMessage = ""\n'
            "    }\n"
            "  }\n"
            "\n"
            "  // onError and onCompleted can both fire; settle each voice PAM attempt once.\n"
            "  function handleVoicePamFinished(result) {\n"
            "    var pulseMs = 0\n"
            "    var nextFails = 0\n"
            "    if (!voicePamAuthenticating) return\n"
            "    voicePamAuthenticating = false\n"
            "    if (!lockRequested) return\n"
            "    if (result === PamResult.Success) {\n"
            "      voiceSoftErrorTimer.stop()\n"
            "      voiceUnlockedThisAttempt = true\n"
            "      voiceFails = 0\n"
            "      voiceLevel = 0\n"
            '      voiceMessage = ""\n'
            '      voiceState = "unlocked"\n'
            '      logEvent("voice-unlocked")\n'
            "      pulseMs = VoiceUnlockModel.confirmPulseMs(Style.reduceMotion)\n"
            "      if (pulseMs > 0) {\n"
            "        voiceUnlockConfirmTimer.interval = pulseMs\n"
            "        voiceUnlockConfirmTimer.restart()\n"
            "      } else {\n"
            "        finishUnlock()\n"
            "      }\n"
            "      return\n"
            "    }\n"
            '    if (voiceState === "idle" || voiceState === "paused") return\n'
            "    nextFails = voiceFails + 1\n"
            "    if (nextFails >= voiceMaxFails) {\n"
            "      voiceFails = nextFails\n"
            '      voiceState = "paused"\n'
            "      voiceMessage = VoiceUnlockModel.MSG_PAUSED\n"
            "      voiceShakeCount += 1\n"
            "    } else {\n"
            "      voiceFails = nextFails\n"
            '      voiceState = "mismatch"\n'
            "      voiceMessage = VoiceUnlockModel.MSG_MISMATCH\n"
            "      voiceShakeCount += 1\n"
            "    }\n"
            "    voiceLevel = 0\n"
            "    runWake()\n"
            "  }\n"
            "\n"
            "  function handleVoicePamError(error) {\n"
            "    if (!voicePamAuthenticating || !lockRequested) return\n"
            '    if (voiceState === "idle" || voiceState === "paused") return\n'
            '    logEvent("voice-pam-error: " + String(error || ""))\n'
            "    handleVoicePamFinished(PamResult.Error)\n"
            "  }"
        ),
    ),
    PatchHunk(
        hunk_id="service_lockview_bindings",
        description="Bind voice unlock properties and cancel handlers onto session LockView",
        kind="replace",
        anchor=(
            "        passwordText: root.enteredPassword\n"
            "        onPasswordTextEdited: function(password) { root.enteredPassword = password }\n"
            "        onSubmitPassword: function(password) { root.submitPassword(password) }\n"
            '        onClearFailureRequested: root.failureMessage = ""\n'
            "        onWakeRequested: root.runWake()\n"
            "      }"
        ),
        body=(
            "        passwordText: root.enteredPassword\n"
            "        voiceConfigured: root.voiceConfigured\n"
            "        voiceState: root.voiceState\n"
            "        voiceLevel: root.voiceLevel\n"
            "        voiceMessage: root.voiceMessage\n"
            "        voiceFails: root.voiceFails\n"
            "        voiceMaxFails: root.voiceMaxFails\n"
            "        voiceShakeCount: root.voiceShakeCount\n"
            "        voiceErrorColor: root.voiceErrorColor\n"
            "        onPasswordTextEdited: function(password) { root.enteredPassword = password }\n"
            "        onSubmitPassword: function(password) { root.submitPassword(password) }\n"
            '        onClearFailureRequested: root.failureMessage = ""\n'
            "        onWakeRequested: root.runWake()\n"
            "        onCancelVoiceRequested: root.cancelVoiceAuth()\n"
            "        onClearVoiceSoftErrorRequested: root.clearVoiceSoftError()\n"
            "      }"
        ),
    ),
    PatchHunk(
        hunk_id="service_preview_bindings",
        description="Bind voice unlock properties onto preview LockView",
        kind="replace",
        anchor=(
            "      inputEnabled: false\n"
            "      loadBackground: root.previewVisible\n"
            '      passwordText: ""\n'
            "    }"
        ),
        body=(
            "      inputEnabled: false\n"
            "      loadBackground: root.previewVisible\n"
            '      passwordText: ""\n'
            "      voiceConfigured: root.voiceConfigured\n"
            '      voiceState: "idle"\n'
            "      voiceLevel: 0\n"
            '      voiceMessage: ""\n'
            "      voiceFails: 0\n"
            "      voiceMaxFails: root.voiceMaxFails\n"
            "      voiceShakeCount: 0\n"
            "      voiceErrorColor: root.voiceErrorColor\n"
            "    }"
        ),
    ),
    PatchHunk(
        hunk_id="service_voice_pam_and_helpers",
        description="Add voicePam PamContext, confirm/soft-error timers, and warmup/cancel/reset processes",
        kind="insert_after",
        anchor=(
            "    onError: function(error) {\n"
            "      root.settleFingerprintAttempt(true)\n"
            "    }\n"
            "  }"
        ),
        body=(
            "  PamContext {\n"
            "    id: voicePam\n"
            '    config: "omarchy-lock-voice"\n'
            "    user: root.userName\n"
            "\n"
            "    onCompleted: function(result) {\n"
            "      root.handleVoicePamFinished(result)\n"
            "    }\n"
            "\n"
            "    onError: function(error) {\n"
            "      root.handleVoicePamError(error)\n"
            "    }\n"
            "  }\n"
            "\n"
            "  Timer {\n"
            "    id: voiceUnlockConfirmTimer\n"
            "    interval: VoiceUnlockModel.UNLOCK_CONFIRM_MS\n"
            "    repeat: false\n"
            "    onTriggered: {\n"
            '      if (root.lockRequested && root.voiceState === "unlocked") root.finishUnlock()\n'
            "    }\n"
            "  }\n"
            "\n"
            "  Timer {\n"
            "    id: voiceSoftErrorTimer\n"
            "    interval: VoiceUnlockModel.SOFT_ERROR_CLEAR_MS\n"
            "    repeat: false\n"
            "    onTriggered: {\n"
            '      if (root.voiceState === "soft_error") {\n'
            '        root.voiceState = "idle"\n'
            '        root.voiceMessage = ""\n'
            "      }\n"
            "    }\n"
            "  }\n"
            "\n"
            "  Process {\n"
            "    id: voiceWarmupProc\n"
            "    command: [\n"
            '      "bash", "-c",\n'
            '      "run=\\"${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/fogg\\"; " +\n'
            '      "if [[ -S \\"$run/stt-transducer.sock\\" && -r \\"$run/stt-transducer.token\\" ]]; then " +\n'
            '      "  tok=$(tr -d \'\\\\r\\\\n\' < \\"$run/stt-transducer.token\\"); " +\n'
            '      "  printf \'header = \\"Authorization: Bearer %s\\"\\\\n\' \\"$tok\\" | curl -sS --max-time 0.5 -X POST --unix-socket \\"$run/stt-transducer.sock\\" -K - http://localhost/warmup >/dev/null 2>&1 || true; " +\n'
            '      "elif [[ -S \\"$run/stt.sock\\" && -r \\"$run/stt.token\\" ]]; then " +\n'
            '      "  tok=$(tr -d \'\\\\r\\\\n\' < \\"$run/stt.token\\"); " +\n'
            '      "  printf \'header = \\"Authorization: Bearer %s\\"\\\\n\' \\"$tok\\" | curl -sS --max-time 0.5 -X POST --unix-socket \\"$run/stt.sock\\" -K - http://localhost/warmup >/dev/null 2>&1 || true; " +\n'
            '      "elif [[ -r \\"$run/stt.token\\" ]]; then " +\n'
            '      "  tok=$(tr -d \'\\\\r\\\\n\' < \\"$run/stt.token\\"); " +\n'
            '      "  printf \'header = \\"Authorization: Bearer %s\\"\\\\n\' \\"$tok\\" | curl -sS --max-time 0.5 -X POST -K - http://127.0.0.1:8179/warmup >/dev/null 2>&1 || true; " +\n'
            '      "else " +\n'
            '      "  curl -sS --max-time 0.5 -X POST http://127.0.0.1:8179/warmup >/dev/null 2>&1 || true; " +\n'
            '      "fi"\n'
            "    ]\n"
            "  }\n"
            "\n"
            "  Process {\n"
            "    id: voiceCancelProc\n"
            '    command: ["bash", "-c", "command -v fogg >/dev/null 2>&1 && fogg unlock cancel >/dev/null 2>&1 || true"]\n'
            "  }\n"
            "\n"
            "  Process {\n"
            "    id: voiceResetFailsProc\n"
            '    command: ["bash", "-c", "command -v fogg >/dev/null 2>&1 && fogg unlock reset-fails >/dev/null 2>&1 || true"]\n'
            "  }"
        ),
    ),
    PatchHunk(
        hunk_id="service_dpms_idle_blank",
        description="Hold display awake in idleBlankTimer while voiceActive",
        kind="replace",
        anchor="      if (root.lockRequested && !root.authenticatingPassword) root.runBlank()",
        body="      if (root.lockRequested && !root.authenticatingPassword && !root.voiceActive) root.runBlank()",
    ),
    PatchHunk(
        hunk_id="service_dpms_idle_monitor",
        description="Hold display awake in lockIdleMonitor while voiceActive",
        kind="replace",
        anchor="      if (isIdle && root.lockRequested && !root.authenticatingPassword && !idleBlankTimer.running) root.runBlank()",
        body="      if (isIdle && root.lockRequested && !root.authenticatingPassword && !root.voiceActive && !idleBlankTimer.running) root.runBlank()",
    ),
    PatchHunk(
        hunk_id="service_auth_blank_handlers",
        description="Stop/re-arm idleBlankTimer on voiceActive changes and watch /etc/pam.d/omarchy-lock-voice",
        kind="replace",
        anchor=(
            "  onAuthenticatingPasswordChanged: {\n"
            "    if (!lockRequested) return\n"
            "    if (authenticatingPassword) idleBlankTimer.stop()\n"
            "    else armBlankTimer()\n"
            "  }\n"
            "\n"
            "  FileView {\n"
            '    path: "/etc/pam.d/omarchy-lock-password"\n'
            "    watchChanges: true\n"
            "    printErrors: false\n"
            "    onLoaded: root.passwordPamConfigured = true\n"
            "    onLoadFailed: root.passwordPamConfigured = false\n"
            "    onFileChanged: reload()\n"
            "  }"
        ),
        body=(
            "  onAuthenticatingPasswordChanged: {\n"
            "    if (!lockRequested) return\n"
            "    if (authenticatingPassword || voiceActive) idleBlankTimer.stop()\n"
            "    else armBlankTimer()\n"
            "  }\n"
            "\n"
            "  onVoiceActiveChanged: {\n"
            "    if (!lockRequested) return\n"
            "    if (authenticatingPassword || voiceActive) idleBlankTimer.stop()\n"
            "    else armBlankTimer()\n"
            "  }\n"
            "\n"
            "  FileView {\n"
            '    path: "/etc/pam.d/omarchy-lock-password"\n'
            "    watchChanges: true\n"
            "    printErrors: false\n"
            "    onLoaded: root.passwordPamConfigured = true\n"
            "    onLoadFailed: root.passwordPamConfigured = false\n"
            "    onFileChanged: reload()\n"
            "  }\n"
            "\n"
            "  FileView {\n"
            '    path: "/etc/pam.d/omarchy-lock-voice"\n'
            "    watchChanges: true\n"
            "    printErrors: false\n"
            "    onLoaded: root.voiceConfigured = true\n"
            "    onLoadFailed: root.voiceConfigured = false\n"
            "    onFileChanged: reload()\n"
            "  }"
        ),
    ),
    PatchHunk(
        hunk_id="service_shell_ipc",
        description="Expose voiceState, submitVoice, and voiceStatus on ShellIpc target lock",
        kind="replace",
        anchor=(
            "    function hidePreview(): string {\n"
            "      root.previewVisible = false\n"
            '      return "ok"\n'
            "    }\n"
            "  }"
        ),
        body=(
            "    function hidePreview(): string {\n"
            "      root.previewVisible = false\n"
            '      return "ok"\n'
            "    }\n"
            "\n"
            "    function voiceState(payload: string): string {\n"
            "      return root.applyVoiceState(payload)\n"
            "    }\n"
            "\n"
            "    function submitVoice(): string {\n"
            "      return root.submitVoiceAuth()\n"
            "    }\n"
            "\n"
            "    function voiceStatus(): string {\n"
            "      return JSON.stringify({\n"
            "        configured: root.voiceConfigured,\n"
            "        state: root.voiceState,\n"
            "        fails: root.voiceFails,\n"
            "        maxFails: root.voiceMaxFails,\n"
            "        active: root.voiceActive\n"
            "      })\n"
            "    }\n"
            "  }"
        ),
    ),
)

FILE_PATCHES: dict[str, tuple[PatchHunk, ...]] = {
    "LockView.qml": LOCKVIEW_HUNKS,
    "Service.qml": SERVICE_HUNKS,
}


def default_target_dir() -> str:
    user = os.environ.get("USER") or getpass.getuser()
    return os.path.expanduser(f"~/.config/omarchy/plugins/{user}.lock")


def _marker_span(content: str, hunk_id: str, filename: str) -> tuple[int, int] | None:
    begin = _begin_marker(hunk_id)
    end = _end_marker(hunk_id)
    b_matches = list(re.finditer(rf"^[ \t]*{re.escape(begin)}[ \t]*$", content, re.M))
    e_matches = list(re.finditer(rf"^[ \t]*{re.escape(end)}[ \t]*$", content, re.M))
    if not b_matches and not e_matches:
        return None
    if len(b_matches) != 1 or len(e_matches) != 1 or b_matches[0].start() >= e_matches[0].start():
        raise PatchError(
            f"Corrupted Fogg patch marker '{hunk_id}' in {filename} "
            f"(begin={len(b_matches)}, end={len(e_matches)}); refusing to modify lock screen."
        )
    return b_matches[0].start(), e_matches[0].end()


def apply_hunks(content: str, hunks: Sequence[PatchHunk], filename: str) -> str:
    """Apply all hunks deterministically and idempotently."""
    out = content
    for hunk in hunks:
        wrapped = _wrap_block(hunk)
        span = _marker_span(out, hunk.hunk_id, filename)
        if span is not None:
            start, end = span
            out = out[:start] + wrapped + out[end:]
            continue

        occurrences = out.count(hunk.anchor)
        if occurrences == 0:
            raise PatchError(
                f"Anchor '{hunk.hunk_id}' ({hunk.description}) not found in {filename}. "
                "Upstream Omarchy lock plugin may have changed; refusing to corrupt lock screen."
            )
        if occurrences > 1:
            raise PatchError(
                f"Anchor '{hunk.hunk_id}' ({hunk.description}) matched {occurrences} times in {filename}; "
                "expected a unique match."
            )

        if hunk.kind == "insert_after":
            idx = out.index(hunk.anchor) + len(hunk.anchor)
            out = out[:idx] + "\n" + wrapped + out[idx:]
        elif hunk.kind == "replace":
            idx = out.index(hunk.anchor)
            out = out[:idx] + wrapped + out[idx + len(hunk.anchor) :]
        else:
            raise PatchError(f"Unknown hunk kind {hunk.kind!r} for '{hunk.hunk_id}'")
    return out


def revert_hunks(content: str, hunks: Sequence[PatchHunk], filename: str) -> str:
    """Deterministically strip marked hunks back to their original upstream anchors."""
    out = content
    for hunk in reversed(hunks):
        span = _marker_span(out, hunk.hunk_id, filename)
        if span is None:
            continue
        start, end = span
        if hunk.kind == "insert_after":
            # Strip the preceding newline introduced when inserting after anchor.
            cut_start = start - 1 if start > 0 and out[start - 1] == "\n" else start
            out = out[:cut_start] + out[end:]
        elif hunk.kind == "replace":
            out = out[:start] + hunk.anchor + out[end:]
        else:
            raise PatchError(f"Unknown hunk kind {hunk.kind!r} for '{hunk.hunk_id}'")
    return out


def _atomic_write(path: str, content: str) -> None:
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    os.replace(tmp, path)


def _atomic_copy(src: str, dst: str) -> None:
    parent = os.path.dirname(dst)
    os.makedirs(parent, exist_ok=True)
    tmp = f"{dst}.tmp.{os.getpid()}"
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def _create_backup(path: str, stamp: str) -> str:
    base = f"{path}.bak.{stamp}"
    cand = base
    n = 1
    while os.path.exists(cand):
        cand = f"{base}.{n}"
        n += 1
    shutil.copy2(path, cand)
    return cand


def _find_pristine_backup(path: str) -> str | None:
    parent = os.path.dirname(path)
    prefix = os.path.basename(path) + ".bak."
    if not os.path.isdir(parent):
        return None
    backups = sorted(
        os.path.join(parent, name)
        for name in os.listdir(parent)
        if name.startswith(prefix) and os.path.isfile(os.path.join(parent, name))
    )
    for bak in reversed(backups):
        try:
            with open(bak, encoding="utf-8") as fh:
                if MARKER_PREFIX not in fh.read():
                    return bak
        except OSError:
            continue
    return None


def _rewrite_cloned_manifest(target_dir: str) -> bool:
    manifest_path = os.path.join(target_dir, "manifest.json")
    if not os.path.isfile(manifest_path):
        return False
    base = os.path.basename(os.path.normpath(target_dir))
    if "." not in base or base == "omarchy.lock":
        return False
    with open(manifest_path, encoding="utf-8") as fh:
        data = json.load(fh)
    if data.get("id") != "omarchy.lock":
        return False
    orig_name = str(data.get("name") or "Lock Screen")
    data["id"] = base
    if not orig_name.startswith("My "):
        data["name"] = f"My {orig_name}"
    omarchy = data.get("omarchy")
    if not isinstance(omarchy, dict):
        omarchy = {}
    omarchy["clonedFrom"] = "omarchy.lock"
    omarchy.pop("clonePaths", None)
    data["omarchy"] = omarchy
    _atomic_write(manifest_path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return True


def _ensure_assets_exist(assets_dir: str) -> None:
    for name in ASSET_FILES:
        src = os.path.join(assets_dir, name)
        if not os.path.isfile(src):
            raise PatchError(f"Missing required Fogg lock UI asset: {src}")


def _bootstrap_target_from_source(source_dir: str, target_dir: str, dry_run: bool) -> list[str]:
    actions: list[str] = []
    if not os.path.isdir(source_dir):
        raise PatchError(f"Source lock plugin directory not found: {source_dir}")
    needed = [f for f in FILE_PATCHES if not os.path.isfile(os.path.join(target_dir, f))]
    if not needed:
        return actions
    if dry_run:
        actions.append(f"would clone {source_dir} -> {target_dir}")
        return actions
    os.makedirs(target_dir, exist_ok=True)
    for entry in sorted(os.listdir(source_dir)):
        src = os.path.join(source_dir, entry)
        dst = os.path.join(target_dir, entry)
        if os.path.exists(dst):
            continue
        if os.path.isdir(src):
            shutil.copytree(src, dst)
        else:
            _atomic_copy(src, dst)
    if _rewrite_cloned_manifest(target_dir):
        actions.append(f"updated cloned manifest.json in {target_dir}")
    actions.append(f"cloned {source_dir} -> {target_dir}")
    return actions


def run_apply(
    source_dir: str,
    target_dir: str,
    *,
    assets_dir: str = SCRIPT_DIR,
    dry_run: bool = False,
) -> tuple[bool, list[str]]:
    _ensure_assets_exist(assets_dir)
    messages: list[str] = []

    target_has_qml = all(os.path.isfile(os.path.join(target_dir, f)) for f in FILE_PATCHES)
    if not target_has_qml and not os.path.isdir(source_dir):
        raise PatchError(f"Source lock plugin directory not found: {source_dir}")

    # Validate & prepare all QML patches BEFORE creating target_dir or writing
    # any file on disk, so a drifted upstream anchor leaves zero side effects.
    planned: dict[str, tuple[str, str]] = {}
    for filename, hunks in FILE_PATCHES.items():
        target_path = os.path.join(target_dir, filename)
        read_path = target_path if os.path.isfile(target_path) else os.path.join(source_dir, filename)
        if not os.path.isfile(read_path):
            raise PatchError(f"Missing lock plugin file: {read_path}")
        with open(read_path, encoding="utf-8") as fh:
            original = fh.read()
        patched = apply_hunks(original, hunks, filename)
        planned[filename] = (original, patched)

    asset_changes: list[str] = []
    for name in ASSET_FILES:
        src = os.path.join(assets_dir, name)
        dst = os.path.join(target_dir, name)
        with open(src, "rb") as sf:
            src_bytes = sf.read()
        dst_bytes = None
        if os.path.isfile(dst):
            with open(dst, "rb") as df:
                dst_bytes = df.read()
        if src_bytes != dst_bytes:
            asset_changes.append(name)

    changed_qml = [f for f, (orig, new) in planned.items() if orig != new]

    if dry_run:
        if not target_has_qml:
            messages.extend(_bootstrap_target_from_source(source_dir, target_dir, dry_run=True))
        if not asset_changes and not changed_qml:
            messages.append(f"up-to-date: {target_dir} (no changes needed)")
            return True, messages
        for name in asset_changes:
            messages.append(f"would copy {name} -> {os.path.join(target_dir, name)}")
        for filename in changed_qml:
            orig, new = planned[filename]
            diff = list(
                difflib.unified_diff(
                    orig.splitlines(),
                    new.splitlines(),
                    fromfile=f"a/{filename}",
                    tofile=f"b/{filename}",
                    n=1,
                    lineterm="",
                )
            )
            messages.append(f"would patch {filename} ({len(FILE_PATCHES[filename])} hunks, {len(diff)} diff lines)")
        return True, messages

    if not target_has_qml:
        messages.extend(_bootstrap_target_from_source(source_dir, target_dir, dry_run=False))

    os.makedirs(target_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    for name in asset_changes:
        src = os.path.join(assets_dir, name)
        dst = os.path.join(target_dir, name)
        _atomic_copy(src, dst)
        messages.append(f"copied {name}")

    for filename in changed_qml:
        target_path = os.path.join(target_dir, filename)
        _orig, new = planned[filename]
        bak = _create_backup(target_path, stamp)
        _atomic_write(target_path, new)
        messages.append(f"patched {filename} (backup: {os.path.basename(bak)})")

    if not asset_changes and not changed_qml:
        messages.append(f"already up-to-date: {target_dir}")
    return True, messages


def run_check(target_dir: str, *, assets_dir: str = SCRIPT_DIR) -> tuple[bool, list[str]]:
    _ensure_assets_exist(assets_dir)
    issues: list[str] = []
    if not os.path.isdir(target_dir):
        return False, [f"target directory does not exist: {target_dir}"]

    for name in ASSET_FILES:
        src = os.path.join(assets_dir, name)
        dst = os.path.join(target_dir, name)
        if not os.path.isfile(dst):
            issues.append(f"missing asset: {name}")
            continue
        with open(src, "rb") as sf, open(dst, "rb") as df:
            if sf.read() != df.read():
                issues.append(f"out-of-sync asset: {name}")

    for filename, hunks in FILE_PATCHES.items():
        path = os.path.join(target_dir, filename)
        if not os.path.isfile(path):
            issues.append(f"missing file: {filename}")
            continue
        with open(path, encoding="utf-8") as fh:
            content = fh.read()
        for hunk in hunks:
            try:
                span = _marker_span(content, hunk.hunk_id, filename)
            except PatchError as exc:
                issues.append(str(exc))
                continue
            if span is None:
                issues.append(f"missing patch hunk '{hunk.hunk_id}' in {filename}")
        if not any(filename in issue for issue in issues):
            try:
                expected = apply_hunks(content, hunks, filename)
                if expected != content:
                    issues.append(f"outdated patch hunks in {filename}")
            except PatchError as exc:
                issues.append(str(exc))

    if issues:
        return False, issues
    return True, [f"ok: {target_dir} is cleanly patched and up-to-date"]


def run_revert(target_dir: str) -> tuple[bool, list[str]]:
    if not os.path.isdir(target_dir):
        raise PatchError(f"Target lock plugin directory not found: {target_dir}")
    messages: list[str] = []
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    for filename, hunks in FILE_PATCHES.items():
        path = os.path.join(target_dir, filename)
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as fh:
            current = fh.read()
        if MARKER_PREFIX not in current:
            messages.append(f"{filename}: already clean")
            continue

        pristine_bak = _find_pristine_backup(path)
        if pristine_bak:
            with open(pristine_bak, encoding="utf-8") as bf:
                restored = bf.read()
            _create_backup(path, f"pre-revert-{stamp}")
            _atomic_write(path, restored)
            messages.append(f"reverted {filename} from {os.path.basename(pristine_bak)}")
        else:
            reverted = revert_hunks(current, hunks, filename)
            _create_backup(path, f"pre-revert-{stamp}")
            _atomic_write(path, reverted)
            messages.append(f"reverted {filename} via anchored markers")

    for name in ASSET_FILES:
        dst = os.path.join(target_dir, name)
        if os.path.isfile(dst):
            os.unlink(dst)
            messages.append(f"removed {name}")

    return True, messages


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Safe, idempotent, reversible patcher for the Omarchy native lock screen plugin."
    )
    p.add_argument(
        "--source-dir",
        default=DEFAULT_SOURCE_DIR,
        help=f"Upstream Omarchy lock plugin directory (default: {DEFAULT_SOURCE_DIR})",
    )
    p.add_argument(
        "--target-dir",
        default=default_target_dir(),
        help="User lock plugin directory to patch (default: ~/.config/omarchy/plugins/<user>.lock)",
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--apply", action="store_true", help="Copy assets and apply anchored voice unlock patches")
    mode.add_argument("--check", action="store_true", help="Verify target directory is cleanly patched and fresh")
    mode.add_argument("--dry-run", action="store_true", help="Validate anchors and preview changes without writing")
    mode.add_argument("--revert", action="store_true", help="Restore unpatched lock plugin files and remove voice assets")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    source_dir = os.path.expanduser(args.source_dir)
    target_dir = os.path.expanduser(args.target_dir)

    try:
        if args.apply:
            ok, msgs = run_apply(source_dir, target_dir, dry_run=False)
        elif args.dry_run:
            ok, msgs = run_apply(source_dir, target_dir, dry_run=True)
        elif args.check:
            ok, msgs = run_check(target_dir)
        elif args.revert:
            ok, msgs = run_revert(target_dir)
        else:
            parser.error("One of --apply, --check, --dry-run, or --revert is required")
            return 2
    except PatchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    stream = sys.stdout if ok else sys.stderr
    for msg in msgs:
        print(msg, file=stream)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
