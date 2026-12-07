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

# Stop any user-space local STT child server (owner-only XDG_RUNTIME_DIR).
if [[ -n "${XDG_RUNTIME_DIR:-}" && -f "$XDG_RUNTIME_DIR/fogg/stt_server.pid" ]]; then
  stt_pid="$(cat "$XDG_RUNTIME_DIR/fogg/stt_server.pid" 2>/dev/null || true)"
  if [[ "$stt_pid" =~ ^[0-9]+$ ]] && kill -0 "$stt_pid" 2>/dev/null; then
    kill "$stt_pid" 2>/dev/null || true
  fi
  rm -f "$XDG_RUNTIME_DIR/fogg/stt_server.pid"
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
