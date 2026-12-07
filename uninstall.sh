#!/bin/bash
# Remove Fogg user services, CLI symlink, and desktop entries.
# Keeps ~/.config/fogg and ~/.local/state/fogg unless --purge is passed.
#
# Options:
#   --purge           also remove ~/.config/fogg and ~/.local/state/fogg
#   --remove-plugin   also run `omarchy plugin remove easternvikings.fogg`

set -euo pipefail

PURGE=0
REMOVE_PLUGIN=0
for arg in "$@"; do
  case "$arg" in
    --purge) PURGE=1 ;;
    --remove-plugin) REMOVE_PLUGIN=1 ;;
    -h|--help)
      sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

UNITS=(
  fogg-overlay.service
  fogg-tray.service
  fogg-listen.service
  fogg-voice.service
  fogg-stt.service
)

for unit in "${UNITS[@]}"; do
  systemctl --user disable --now "$unit" >/dev/null 2>&1 || true
  rm -f "$HOME/.config/systemd/user/$unit"
done
systemctl --user daemon-reload >/dev/null 2>&1 || true

# Stop any Fogg-managed user-space local STT server via authenticated POST /shutdown
# over its private 0600 Unix socket; fail closed without signaling numeric PIDs.
if [[ -n "${XDG_RUNTIME_DIR:-}" && -d "$XDG_RUNTIME_DIR/fogg" ]]; then
  python3 - "$XDG_RUNTIME_DIR/fogg" <<'PY' || true
import http.client, os, socket, stat, sys, time

run_dir = sys.argv[1]
sock_path = os.path.join(run_dir, "stt.sock")
tok_path = os.path.join(run_dir, "stt.token")
uid = os.getuid()

def _private(path, check_fn):
    try:
        st = os.lstat(path)
        return bool(check_fn(st.st_mode) and st.st_uid == uid and (st.st_mode & 0o077) == 0)
    except OSError:
        return False

if _private(sock_path, stat.S_ISSOCK) and _private(tok_path, stat.S_ISREG):
    try:
        with open(tok_path, encoding="utf-8") as fh:
            token = fh.read().strip()
        if token:
            class _UnixConn(http.client.HTTPConnection):
                def connect(self):
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.settimeout(self.timeout)
                    s.connect(sock_path)
                    self.sock = s
            conn = _UnixConn("localhost", timeout=1.5)
            try:
                conn.request("POST", "/shutdown", headers={"Authorization": f"Bearer {token}"})
                conn.getresponse().read()
            finally:
                conn.close()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and os.path.lexists(sock_path):
                time.sleep(0.05)
    except OSError:
        pass

for stale in (sock_path, tok_path):
    try:
        if os.path.lexists(stale):
            os.unlink(stale)
    except OSError:
        pass
PY
fi

if [[ -L "$HOME/.local/bin/fogg" ]]; then
  rm -f "$HOME/.local/bin/fogg"
fi

rm -f "$HOME/.local/share/applications/fogg-settings.desktop"
rm -f "$HOME/.local/share/applications/fogg-setup.desktop"
rm -f "$HOME/.local/share/applications/fogg-tutorial.desktop"

# Cleanly remove Fogg's fenced Hyprland keybinding block if installed by `fogg init`.
python3 - <<'PY' || true
import os, re, shutil, subprocess
removed = False
for path, start, end in (
    (os.path.expanduser("~/.config/hypr/bindings.lua"), "-- >>> fogg", "-- <<< fogg"),
    (os.path.expanduser("~/.config/hypr/bindings.conf"), "# >>> fogg", "# <<< fogg"),
):
    if not os.path.isfile(path):
        continue
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        orig = fh.read()
    pat = re.compile(r"\n?" + re.escape(start) + r".*?" + re.escape(end) + r"\n?", re.DOTALL)
    updated, count = pat.subn("\n", orig)
    if count > 0:
        updated = updated.strip("\n") + ("\n" if updated.strip() else "")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(updated)
        removed = True
        print(f"Removed Fogg keybindings from {path}.")
if removed and shutil.which("hyprctl"):
    subprocess.run(["hyprctl", "reload"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
PY

if (( REMOVE_PLUGIN )) && command -v omarchy >/dev/null 2>&1; then
  for pid in easternvikings.fogg suns.fogg; do
    if [[ -e "$HOME/.config/omarchy/plugins/$pid" || -L "$HOME/.config/omarchy/plugins/$pid" ]]; then
      omarchy plugin remove "$pid" || true
    fi
  done
elif [[ -e "$HOME/.config/omarchy/plugins/easternvikings.fogg" || -L "$HOME/.config/omarchy/plugins/easternvikings.fogg" ]]; then
  echo "To remove the Omarchy shell plugin as well, run:"
  echo "  omarchy plugin remove easternvikings.fogg"
elif [[ -e "$HOME/.config/omarchy/plugins/suns.fogg" || -L "$HOME/.config/omarchy/plugins/suns.fogg" ]]; then
  echo "To remove the Omarchy shell plugin as well, run:"
  echo "  omarchy plugin remove suns.fogg"
fi

if (( PURGE )); then
  rm -rf "$HOME/.config/fogg" "$HOME/.local/state/fogg" "$HOME/.local/share/fogg/stt-venv" "$HOME/.local/share/fogg/voice-venv" "$HOME/.local/share/fogg/models"
  echo "Removed Fogg services, launchers, config (~/.config/fogg), state (~/.local/state/fogg), and local runtimes (~/.local/share/fogg)."
else
  # Clear ephemeral mute toggle so a later reinstall does not inherit a stale silent state.
  rm -f "${XDG_STATE_HOME:-$HOME/.local/state}/fogg/voice"
  echo "Removed Fogg services, CLI symlink, and desktop entries."
  echo "Kept ~/.config/fogg and ~/.local/state/fogg (re-run with --purge to delete them)."
fi
