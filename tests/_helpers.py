"""Shared offline test sandbox, module loader, and fake overlay server for Fogg unit tests."""

import array
import atexit
import importlib.machinery
import importlib.util
import json
import math
import os
import socket
import tempfile
import threading
import wave

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
_TEST_SANDBOX = tempfile.TemporaryDirectory(prefix="fogg-test-sandbox-")
atexit.register(_TEST_SANDBOX.cleanup)

# No test may put a real Quickshell overlay on the desktop: whatever would launch
# `qs` (in this process or in a daemon it starts) gets this do-nothing stub.
_STUB_BIN = os.path.join(_TEST_SANDBOX.name, "bin")
os.makedirs(_STUB_BIN, exist_ok=True)
# Nor may one play a sound, pop a desktop toast, or open the microphone.
for _stub_name in ("qs", "omarchy", "omarchy-shell", "omarchy-notification-send", "notify-send", "pw-play", "paplay", "parec"):
    _stub_path = os.path.join(_STUB_BIN, _stub_name)
    with open(_stub_path, "w", encoding="utf-8") as _stub:
        _stub.write("#!/bin/sh\nexit 0\n")
    os.chmod(_stub_path, 0o755)
os.environ["PATH"] = _STUB_BIN + os.pathsep + os.environ.get("PATH", "")
# Isolate unit tests (and any child subprocesses they spawn) from live prod Fogg dirs/sockets.
for _k in ("FOGG_ENV", "FOGG_DEV_PROFILE", "FOGG_CONFIG"):
    os.environ.pop(_k, None)
os.environ["FOGG_RUNTIME_DIR"] = os.path.join(_TEST_SANDBOX.name, "runtime", "fogg")
os.environ["FOGG_CONFIG_DIR"] = os.path.join(_TEST_SANDBOX.name, "config")
os.environ["FOGG_STATE_DIR"] = os.path.join(_TEST_SANDBOX.name, "state")
os.environ["FOGG_DATA_DIR"] = os.path.join(_TEST_SANDBOX.name, "data")
# Never spawn a real GTK4 approval card or inject real Wayland keystrokes during unit tests.
os.environ["FOGG_APPROVAL_UI"] = "0"
os.environ["FOGG_NO_WAYLAND_VK"] = "1"
os.environ["FOGG_NO_HYPR_SOCKET"] = "1"
# Isolate unit tests from the host's live Omarchy Agents widget usage directory.
os.environ["FOGG_OMARCHY_AGENTS_DIR"] = os.path.join(_TEST_SANDBOX.name, "omarchy-agents-usage")


def load_fogg_module():
    loader = importlib.machinery.SourceFileLoader("fogg_mod", os.path.join(HERE, "fogg"))
    spec = importlib.util.spec_from_loader("fogg_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    # Sandbox all desktop/user paths at import time so no test can accidentally
    # emit popups to the live overlay socket or write to ~/.local/state/fogg/log.jsonl.
    sandbox_runtime = os.path.join(_TEST_SANDBOX.name, "runtime")
    mod.RUNTIME_ENV = "prod"
    mod.IS_DEV_SANDBOX = False
    mod.PROFILE = "fogg"
    mod._UNIT_PREFIX = "fogg-"
    mod.UNIT = "fogg-overlay.service"
    mod.TRAY_UNIT = "fogg-tray.service"
    mod.WAKE_UNIT = "fogg-listen.service"
    mod.VOICE_UNIT = "fogg-voice.service"
    mod.STT_UNIT = "fogg-stt.service"
    mod.DEFAULT_VOICE_PORT = 8177
    mod.DEFAULT_STT_PORT = 8179
    mod.RUNTIME = sandbox_runtime
    mod.RUN = os.path.join(sandbox_runtime, "fogg")
    mod.CONFIG_DIR = os.path.join(_TEST_SANDBOX.name, "config")
    mod.STATE_DIR = os.path.join(_TEST_SANDBOX.name, "state")
    mod.DATA_DIR = os.path.join(_TEST_SANDBOX.name, "data")
    mod.DEFAULT_TELEMETRY_ENDPOINT = ""
    os.makedirs(mod.RUN, exist_ok=True)
    os.makedirs(mod.CONFIG_DIR, exist_ok=True)
    os.makedirs(mod.STATE_DIR, exist_ok=True)
    os.makedirs(mod.DATA_DIR, exist_ok=True)
    mod.SOCK = os.path.join(mod.RUN, "overlay.sock")
    mod.LOG = os.path.join(mod.STATE_DIR, "log.jsonl")
    mod.HYPR_BINDINGS_LUA = os.path.join(_TEST_SANDBOX.name, "hypr", "bindings.lua")
    mod.OMARCHY_PLUGINS_DIR = os.path.join(_TEST_SANDBOX.name, "omarchy-plugins")
    mod.HYPR_BINDINGS_CONF = os.path.join(_TEST_SANDBOX.name, "hypr", "bindings.conf")
    mod.HYPR_FOGG_LUA = os.path.join(_TEST_SANDBOX.name, "hypr", "fogg.lua")
    mod.HYPR_MAIN_LUA = os.path.join(_TEST_SANDBOX.name, "hypr", "hyprland.lua")
    mod.HYPR_FOGG_CONF = os.path.join(_TEST_SANDBOX.name, "hypr", "fogg.conf")
    mod.HYPR_MAIN_CONF = os.path.join(_TEST_SANDBOX.name, "hypr", "hyprland.conf")
    return mod


fogg = load_fogg_module()


def make_wav(path, frames=1600, rate=16000, sampwidth=2, channels=1, amp=8000):
    with wave.open(path, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(sampwidth)
        w.setframerate(rate)
        if sampwidth == 2:
            samples = array.array(
                "h",
                (int(amp * math.sin(2 * math.pi * 440 * i / rate)) for i in range(frames * channels)),
            )
            w.writeframes(samples.tobytes())
        else:
            w.writeframes(bytes([128] * (frames * channels * sampwidth)))


class FakeOverlayServer:
    """Minimal AF_UNIX server mirroring overlay/shell.qml's JSON-line protocol."""

    def __init__(self, sock_path):
        self.sock_path = sock_path
        self.messages = []
        self.connections = 0
        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(sock_path)
        self._sock.listen(16)
        self._sock.settimeout(0.03)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.connections += 1
            self._handle(conn)

    def _handle(self, conn):
        buf = b""
        conn.settimeout(0.05)
        try:
            while not self._stop.is_set():
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    msg = json.loads(line.decode())
                    self.messages.append(msg)
                    if msg.get("close"):
                        return
        finally:
            conn.close()

    def close(self):
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=1.0)
