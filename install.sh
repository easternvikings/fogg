#!/bin/bash
# Install Fogg for Omarchy / Hyprland — works both as a one-command remote installer:
#   curl -fsSL https://raw.githubusercontent.com/easternvikings/fogg/master/install.sh | bash
# and from a local checkout:
#   ./install.sh [--standalone] [--no-init] [--yes]
#
# Safe to run again; never overwrites your existing ~/.config/fogg/config.toml
# or ~/.config/omarchy/shell.json.
#
# Options:
#   --standalone            also install & enable fogg-overlay.service and fogg-tray.service
#   --no-init               skip interactive `fogg init` (STT, keys, AI model, tutorial)
#   --yes, -y               accept default-Yes prompts automatically
#   --no-tutorial           do not open the interactive Tutorial at the end
#   --no-voice              skip background Kokoro local voice install
#   --skip-keys             skip binding Right Alt / Left Alt in Hyprland

set -euo pipefail

REPO_URL="${FOGG_REPO_URL:-https://github.com/easternvikings/fogg}"
STANDALONE=0
NO_INIT=0
INIT_ARGS=()
PASSTHRU_ARGS=()

for arg in "$@"; do
  case "$arg" in
    --standalone) STANDALONE=1; PASSTHRU_ARGS+=("$arg") ;;
    --no-init) NO_INIT=1; PASSTHRU_ARGS+=("$arg") ;;
    --yes|-y|--no-tutorial|--no-voice|--skip-keys)
      INIT_ARGS+=("$arg")
      PASSTHRU_ARGS+=("$arg")
      ;;
    -h|--help)
      sed -n '2,16p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//' || echo "Usage: install.sh [--standalone] [--no-init] [--yes] [--no-tutorial] [--no-voice] [--skip-keys]"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

# Detect whether we are running from a local Fogg checkout or piped via curl | bash.
here=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
  here="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
fi

if [[ -z "$here" || ! -f "$here/fogg" || ! -f "$here/manifest.json" ]]; then
  echo "==> Installing Fogg from $REPO_URL"
  if command -v omarchy >/dev/null 2>&1 && (( ! STANDALONE )); then
    plugin_dir="$HOME/.config/omarchy/plugins/easternvikings.fogg"
    legacy_dir="$HOME/.config/omarchy/plugins/suns.fogg"
    if [[ -L "$plugin_dir" && ! -e "$plugin_dir" ]]; then
      rm -f "$plugin_dir"
    fi
    # Migrate legacy suns.fogg plugin directory/symlink if present.
    if [[ -e "$legacy_dir" || -L "$legacy_dir" ]]; then
      echo "==> Migrating legacy Omarchy plugin (suns.fogg -> easternvikings.fogg)"
      if command -v omarchy-shell >/dev/null 2>&1; then
        omarchy-shell shell setPluginEnabled suns.fogg false >/dev/null 2>&1 || true
      fi
      if [[ -L "$legacy_dir" ]]; then
        rm -f "$legacy_dir"
      elif [[ -d "$legacy_dir/.git" ]]; then
        rm -rf "$legacy_dir"
      else
        omarchy plugin remove suns.fogg --yes >/dev/null 2>&1 || true
      fi
      if command -v omarchy-shell >/dev/null 2>&1; then
        omarchy-shell shell rescanPlugins >/dev/null 2>&1 || true
      fi
    fi
    # Free overlay.sock and drop duplicate tray icon before omarchy-shell loads easternvikings.fogg.
    systemctl --user disable --now fogg-overlay.service fogg-tray.service >/dev/null 2>&1 || true
    if [[ -d "$plugin_dir/.git" ]]; then
      echo "==> Updating existing Omarchy plugin (easternvikings.fogg)"
      omarchy plugin update easternvikings.fogg --yes || true
      omarchy plugin enable easternvikings.fogg >/dev/null 2>&1 || true
    elif [[ -e "$plugin_dir" ]]; then
      omarchy plugin enable easternvikings.fogg >/dev/null 2>&1 || true
    else
      omarchy plugin add "$REPO_URL" --enable --yes
    fi
    target_dir="$plugin_dir"
  else
    command -v git >/dev/null 2>&1 || { echo "Missing required command: git" >&2; exit 1; }
    target_dir="$HOME/.local/share/fogg"
    if [[ -d "$target_dir/.git" ]]; then
      git -C "$target_dir" pull --ff-only || true
    else
      mkdir -p "$(dirname "$target_dir")"
      git clone -- "$REPO_URL" "$target_dir"
    fi
    STANDALONE=1
    PASSTHRU_ARGS+=("--standalone")
  fi

  if [[ -x "$target_dir/install.sh" ]]; then
    if [[ ! -t 0 && -r /dev/tty ]]; then
      exec "$target_dir/install.sh" "${PASSTHRU_ARGS[@]}" </dev/tty
    else
      exec "$target_dir/install.sh" "${PASSTHRU_ARGS[@]}"
    fi
  elif [[ -f "$target_dir/install.sh" ]]; then
    if [[ ! -t 0 && -r /dev/tty ]]; then
      exec bash "$target_dir/install.sh" "${PASSTHRU_ARGS[@]}" </dev/tty
    else
      exec bash "$target_dir/install.sh" "${PASSTHRU_ARGS[@]}"
    fi
  elif [[ -f "$target_dir/fogg" && -f "$target_dir/manifest.json" ]]; then
    here="$(readlink -f "$target_dir")"
  else
    echo "Install failed: $target_dir does not contain a valid Fogg checkout." >&2
    exit 1
  fi
fi

command -v python3 >/dev/null || { echo "Missing required command: python3" >&2; exit 1; }
if ! command -v wtype >/dev/null 2>&1; then
  echo "==> Installing missing dependency: wtype"
  if command -v omarchy-pkg-add >/dev/null 2>&1; then
    omarchy-pkg-add wtype || true
  elif command -v pacman >/dev/null 2>&1; then
    sudo pacman -S --needed --noconfirm wtype || true
  fi
  command -v wtype >/dev/null || { echo "Missing required command: wtype (install with: sudo pacman -S wtype)" >&2; exit 1; }
fi

mkdir -p ~/.local/bin ~/.local/share/applications ~/.local/share/icons/hicolor/scalable/apps ~/.config/fogg/routes.d ~/.config/systemd/user

if [[ ! -f /usr/bin/fogg ]]; then
  ln -sfn "$here/fogg" ~/.local/bin/fogg
fi
FOGG_RUN="$here/fogg"
[[ -f /usr/bin/fogg ]] && FOGG_RUN="/usr/bin/fogg"

rm -f ~/.local/share/icons/hicolor/scalable/apps/fogg-muted-symbolic.svg
for icon in "$here"/assets/icons/fogg*-symbolic.svg; do
  [[ -f "$icon" ]] && ln -sfn "$icon" ~/.local/share/icons/hicolor/scalable/apps/"$(basename "$icon")"
done

if [[ ! -f /usr/share/applications/fogg-settings.desktop ]]; then
  cat > ~/.local/share/applications/fogg-settings.desktop <<EOF
[Desktop Entry]
Type=Application
Name=Fogg Settings
GenericName=Voice Layer Settings
Comment=Configure Fogg voice, streaming STT, custom vocabulary, and safety
Exec=$FOGG_RUN settings
Icon=audio-input-microphone
Categories=Settings;AudioVideo;
Terminal=false
StartupWMClass=dev.fogg.Settings
EOF
fi

if [[ ! -f /usr/share/applications/fogg-tutorial.desktop ]]; then
  cat > ~/.local/share/applications/fogg-tutorial.desktop <<EOF
[Desktop Entry]
Type=Application
Name=Fogg Tutorial
GenericName=Voice Layer Quickstart
Comment=Interactive quickstart guide for Fogg
Exec=$FOGG_RUN tutorial
Icon=audio-input-microphone
Categories=Settings;AudioVideo;
Terminal=false
StartupWMClass=dev.fogg.Setup
EOF
fi
rm -f ~/.local/share/applications/fogg-setup.desktop

if [[ -e ~/.config/fogg/config.toml ]]; then
  echo "Kept your config: ~/.config/fogg/config.toml"
else
  cp "$here/config.toml" ~/.config/fogg/config.toml
  rm -f "${XDG_STATE_HOME:-$HOME/.local/state}/fogg/voice"
  echo "Wrote ~/.config/fogg/config.toml"
fi

if (( ! STANDALONE )) && command -v omarchy >/dev/null 2>&1; then
  plugin_link="$HOME/.config/omarchy/plugins/easternvikings.fogg"
  legacy_link="$HOME/.config/omarchy/plugins/suns.fogg"
  plugin_src="$here"
  [[ -f /usr/lib/fogg/manifest.json ]] && plugin_src="/usr/lib/fogg"
  if [[ -L "$plugin_link" && ! -e "$plugin_link" ]]; then
    rm -f "$plugin_link"
  fi
  if [[ -L "$legacy_link" ]] || { [[ -d "$legacy_link/.git" ]] && [[ "$(readlink -f "$legacy_link" 2>/dev/null || true)" != "$here" ]]; }; then
    if command -v omarchy-shell >/dev/null 2>&1; then
      omarchy-shell shell setPluginEnabled suns.fogg false >/dev/null 2>&1 || true
    fi
    if [[ -L "$legacy_link" ]]; then
      rm -f "$legacy_link"
    else
      rm -rf "$legacy_link"
    fi
  fi
  if [[ ! -e "$plugin_link" && ! -L "$plugin_link" ]]; then
    mkdir -p "$(dirname "$plugin_link")"
    ln -sfn "$plugin_src" "$plugin_link"
  fi
  if command -v omarchy-shell >/dev/null 2>&1; then
    omarchy-shell shell rescanPlugins >/dev/null 2>&1 || true
    if command -v omarchy-plugin-list >/dev/null 2>&1 && command -v jq >/dev/null 2>&1; then
      for _ in $(seq 1 40); do
        omarchy-plugin-list --json 2>/dev/null | jq -e 'any(.[]; .id == "easternvikings.fogg")' >/dev/null 2>&1 && break
        sleep 0.05
      done
    fi
  fi
  systemctl --user disable --now fogg-overlay.service fogg-tray.service >/dev/null 2>&1 || true
  omarchy plugin enable easternvikings.fogg >/dev/null 2>&1 || true
fi

OMARCHY_PLUGIN_ACTIVE=0
if [[ "$here" == "$HOME/.config/omarchy/plugins/"* ]]; then
  OMARCHY_PLUGIN_ACTIVE=1
elif command -v omarchy-plugin-list >/dev/null 2>&1 && command -v jq >/dev/null 2>&1; then
  if omarchy-plugin-list --json 2>/dev/null | jq -e 'any(.[]; .id == "easternvikings.fogg" and .enabled == true)' >/dev/null 2>&1; then
    OMARCHY_PLUGIN_ACTIVE=1
  fi
fi

if (( STANDALONE )) || (( ! OMARCHY_PLUGIN_ACTIVE )); then
  command -v qs >/dev/null || { echo "Missing required command for standalone overlay: qs (Quickshell)" >&2; exit 1; }

  cat > ~/.config/systemd/user/fogg-overlay.service <<EOF
[Unit]
Description=Fogg overlay: the spark shown while Fogg listens
PartOf=graphical-session.target
After=graphical-session.target

[Service]
ExecStart=$FOGG_RUN overlay
Restart=on-failure
RestartSec=2

[Install]
WantedBy=graphical-session.target
EOF

  cat > ~/.config/systemd/user/fogg-tray.service <<EOF
[Unit]
Description=Fogg tray: persistent top-bar icon and menu
PartOf=graphical-session.target
After=graphical-session.target

[Service]
ExecStart=$FOGG_RUN tray run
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
  STOPPED_STANDALONE_OV=0
  if systemctl --user is-active --quiet fogg-overlay.service 2>/dev/null; then
    STOPPED_STANDALONE_OV=1
  fi
  systemctl --user disable --now fogg-overlay.service fogg-tray.service >/dev/null 2>&1 || true
  if (( STOPPED_STANDALONE_OV )) && command -v omarchy-restart-shell >/dev/null 2>&1; then
    omarchy-restart-shell >/dev/null 2>&1 || true
  fi
  for _ in $(seq 20); do [[ -S ${XDG_RUNTIME_DIR:-/run/user/$UID}/fogg/overlay.sock ]] && break; sleep 0.15; done
  echo "Omarchy plugin easternvikings.fogg is active — omarchy-shell hosts the spark overlay and bar widget."
fi

if (( ! NO_INIT )); then
  if [[ ! -t 0 && -r /dev/tty ]]; then
    "$FOGG_RUN" init "${INIT_ARGS[@]}" </dev/tty
  else
    "$FOGG_RUN" init "${INIT_ARGS[@]}"
  fi
else
  echo
  "$FOGG_RUN" check || true
  echo
  echo "Tip: run 'fogg init' to finish setup, or 'fogg tutorial' to start the orb voice tour anytime."
fi
