#!/bin/bash
# Put fogg CLI, desktop entries, and optional standalone services in place for this user.
# Safe to run again; never overwrites your existing config or ~/.config/omarchy/shell.json.
#
#   ~/.local/bin/fogg                             -> this folder's fogg
#   ~/.config/fogg/config.toml                    your copy of config.toml (kept if it exists)
#   ~/.local/share/applications/fogg-*.desktop    launcher entries for Settings & Setup Wizard
#
# When installed as an Omarchy shell plugin (`omarchy plugin add ... --enable`),
# omarchy-shell hosts the spark overlay and bar widget directly, so separate
# fogg-overlay.service / fogg-tray.service units are not enabled unless you pass --standalone.
#
# Options:
#   --live                  isolate live fogg in a ~/.local/share/fogg/live git worktree
#   --standalone            also install & enable fogg-overlay.service and fogg-tray.service
#   --with-browser-bridge   also install the optional Chromium audio-ducking bridge
#
# It does not touch your Hyprland keybindings or Omarchy shell config. See README.md.

set -euo pipefail
here=$(dirname "$(readlink -f "$0")")

LIVE=0
STANDALONE=0
WITH_BRIDGE=0
for arg in "$@"; do
  case "$arg" in
    --live) LIVE=1 ;;
    --standalone) STANDALONE=1 ;;
    --with-browser-bridge) WITH_BRIDGE=1 ;;
    -h|--help)
      sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

for cmd in voxtype wtype python3; do
  command -v "$cmd" >/dev/null || { echo "Missing required command: $cmd" >&2; exit 1; }
done

mkdir -p ~/.local/bin ~/.local/share/applications ~/.local/share/icons/hicolor/scalable/apps ~/.config/fogg/routes.d ~/.config/systemd/user
ln -sfn "$here/fogg" ~/.local/bin/fogg
for icon in "$here"/assets/icons/fogg*-symbolic.svg; do
  [[ -f "$icon" ]] && ln -sfn "$icon" ~/.local/share/icons/hicolor/scalable/apps/"$(basename "$icon")"
done

cat > ~/.local/share/applications/fogg-settings.desktop <<EOF
[Desktop Entry]
Type=Application
Name=fogg Settings
GenericName=Voice Layer Settings
Comment=Configure fogg voice, streaming STT, custom vocabulary, and safety
Exec=$here/fogg settings
Icon=audio-input-microphone
Categories=Settings;AudioVideo;
Terminal=false
EOF

cat > ~/.local/share/applications/fogg-setup.desktop <<EOF
[Desktop Entry]
Type=Application
Name=fogg Setup Wizard
GenericName=Voice Layer Onboarding
Comment=First-run setup wizard for fogg
Exec=$here/fogg setup
Icon=preferences-system
Categories=Settings;AudioVideo;
Terminal=false
EOF

if [[ -e ~/.config/fogg/config.toml ]]; then
  echo "Kept your config: ~/.config/fogg/config.toml"
else
  cp "$here/config.toml" ~/.config/fogg/config.toml
  echo "Wrote ~/.config/fogg/config.toml"
fi

OMARCHY_PLUGIN_ACTIVE=0
if [[ "$here" == "$HOME/.config/omarchy/plugins/"* ]]; then
  OMARCHY_PLUGIN_ACTIVE=1
elif command -v omarchy-plugin-list >/dev/null 2>&1 && command -v jq >/dev/null 2>&1; then
  if omarchy-plugin-list --json 2>/dev/null | jq -e 'any(.[]; .id == "suns.fogg" and .enabled == true)' >/dev/null 2>&1; then
    OMARCHY_PLUGIN_ACTIVE=1
  fi
fi

if (( STANDALONE )) || (( ! OMARCHY_PLUGIN_ACTIVE )); then
  command -v qs >/dev/null || { echo "Missing required command for standalone overlay: qs (Quickshell)" >&2; exit 1; }

  cat > ~/.config/systemd/user/fogg-overlay.service <<EOF
[Unit]
Description=fogg overlay: the spark shown while fogg listens
PartOf=graphical-session.target
After=graphical-session.target

[Service]
ExecStart=$here/fogg overlay
Restart=on-failure
RestartSec=2

[Install]
WantedBy=graphical-session.target
EOF

  cat > ~/.config/systemd/user/fogg-tray.service <<EOF
[Unit]
Description=fogg tray: persistent top-bar icon and menu
PartOf=graphical-session.target
After=graphical-session.target

[Service]
ExecStart=$here/fogg tray run
Restart=on-failure
RestartSec=2

[Install]
WantedBy=graphical-session.target
EOF

  systemctl --user daemon-reload
  systemctl --user enable --quiet fogg-overlay.service fogg-tray.service
  systemctl --user restart fogg-overlay.service fogg-tray.service
  echo "Started standalone overlay (fogg-overlay.service) and tray icon (fogg-tray.service)."
  for _ in $(seq 30); do [[ -S ${XDG_RUNTIME_DIR:-/run/user/$UID}/fogg/overlay.sock ]] && break; sleep 0.1; done
  sleep 0.3
else
  echo "Omarchy plugin suns.fogg is active — omarchy-shell hosts the spark overlay and bar widget."
fi

if (( LIVE )); then
  "$here/fogg" deploy init --source "$here" --skip-tests
  here=$(dirname "$(readlink -f ~/.local/bin/fogg)")
fi

echo
~/.local/bin/fogg check || true

if (( WITH_BRIDGE )); then
  ~/.local/bin/fogg audio bridge install || true
elif [[ -d ~/.config/chromium || -f ~/.config/chromium-flags.conf ]]; then
  echo
  echo "Optional: for visible browser-slider audio ducking in Chromium, run:"
  echo "  fogg audio bridge install"
fi

echo
if ! command -v t3 >/dev/null 2>&1 && ! command -v t3code >/dev/null 2>&1; then
  echo "Recommended companion: T3 Code (https://t3.codes)"
  echo "  Pairs with fogg for background voice self-upgrades in organized threads"
  echo "  (without it, upgrades fall back to opening a coding agent in your terminal)."
  if command -v omarchy-pkg-add >/dev/null 2>&1; then
    echo "  Install on Omarchy: omarchy-pkg-add t3code-bin"
  fi
  echo
fi
echo "Tip: run 'fogg setup' for the guided first-run wizard, or 'fogg settings' anytime."
