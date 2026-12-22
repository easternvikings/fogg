#!/bin/bash
# Install Fogg for Omarchy / Hyprland from a local checkout or installed plugin directory:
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
#   --no-telemetry          skip privacy-respecting telemetry opt-in prompt (keep off)
#   --skip-keys             skip binding Right Alt / Left Alt in Hyprland

set -euo pipefail

REPO_URL="${FOGG_REPO_URL:-https://github.com/easternvikings/fogg}"
STANDALONE=0
NO_INIT=0
INIT_ARGS=()

for arg in "$@"; do
  case "$arg" in
    --standalone) STANDALONE=1 ;;
    --no-init) NO_INIT=1 ;;
    --yes|-y|--no-tutorial|--no-voice|--no-telemetry|--skip-keys)
      INIT_ARGS+=("$arg")
      ;;
    -h|--help)
      sed -n '2,15p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//' || echo "Usage: install.sh [--standalone] [--no-init] [--yes] [--no-tutorial] [--no-voice] [--no-telemetry] [--skip-keys]"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

# Require running from a local Fogg checkout or Omarchy plugin directory.
here=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
  here="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
fi

if [[ -z "$here" || ! -f "$here/fogg" || ! -f "$here/manifest.json" ]]; then
  echo "Run install.sh from a Fogg checkout, or install the Omarchy plugin first:" >&2
  echo "  omarchy plugin add $REPO_URL --enable" >&2
  exit 1
fi

_detect_distro() {
  if [[ -n "${FOGG_DISTRO:-}" ]]; then
    printf '%s\n' "${FOGG_DISTRO,,}"
    return
  fi
  if [[ -f /etc/NIXOS ]]; then
    printf 'nixos\n'
    return
  fi
  local id=""
  if [[ -r /etc/os-release ]]; then
    id="$(. /etc/os-release 2>/dev/null && printf '%s' "${ID:-}")"
    id="${id,,}"
  fi
  if [[ "$id" == "nixos" ]]; then
    printf 'nixos\n'
  elif command -v omarchy >/dev/null 2>&1 || command -v omarchy-shell >/dev/null 2>&1 || [[ -d /usr/share/omarchy ]]; then
    printf 'omarchy\n'
  elif [[ -n "$id" ]]; then
    printf '%s\n' "$id"
  else
    printf 'linux\n'
  fi
}

_pkg_hint() {
  local pkg="$1" aur="${2:-0}" nix_attr="${3:-$1}"
  case "$DISTRO" in
    omarchy)
      if command -v omarchy-pkg-add >/dev/null 2>&1; then
        printf 'omarchy-pkg-add %s\n' "$pkg"
        return
      fi
      ;;
    nixos)
      printf 'add %s to your NixOS / Home Manager packages (or run: nix profile install nixpkgs#%s)\n' "$nix_attr" "$nix_attr"
      return
      ;;
  esac
  if [[ "$aur" == "1" ]]; then
    if command -v paru >/dev/null 2>&1; then
      printf 'paru -S %s\n' "$pkg"
    elif command -v yay >/dev/null 2>&1; then
      printf 'yay -S %s\n' "$pkg"
    else
      printf 'install %s from the AUR (e.g. paru -S %s)\n' "$pkg" "$pkg"
    fi
  elif command -v pacman >/dev/null 2>&1; then
    printf 'sudo pacman -S %s\n' "$pkg"
  else
    printf 'install %s\n' "$pkg"
  fi
}

DISTRO="$(_detect_distro)"

command -v python3 >/dev/null || { echo "Missing required command: python3" >&2; exit 1; }
if ! command -v wtype >/dev/null 2>&1; then
  if [[ "$DISTRO" != "nixos" ]]; then
    echo "==> Installing missing dependency: wtype"
    if command -v omarchy-pkg-add >/dev/null 2>&1; then
      omarchy-pkg-add wtype || true
    elif command -v pacman >/dev/null 2>&1; then
      sudo pacman -S --needed --noconfirm wtype || true
    fi
  fi
  command -v wtype >/dev/null || { echo "Missing required command: wtype ($(_pkg_hint wtype))" >&2; exit 1; }
fi

mkdir -p ~/.local/bin ~/.local/share/applications ~/.local/share/icons/hicolor/scalable/apps ~/.config/fogg/routes.d ~/.config/systemd/user

if [[ -n "${FOGG_BIN:-}" && -x "${FOGG_BIN}" ]]; then
  FOGG_RUN="$FOGG_BIN"
elif [[ -f /usr/bin/fogg ]]; then
  FOGG_RUN="/usr/bin/fogg"
else
  ln -sfn "$here/fogg" ~/.local/bin/fogg
  FOGG_RUN="$here/fogg"
fi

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
Icon=fogg-symbolic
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
Icon=fogg-symbolic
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

# Tighten state/memory archive permissions on fresh install and upgrade.
FOGG_STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/fogg"
if [[ -d "$FOGG_STATE_DIR" && ! -L "$FOGG_STATE_DIR" ]]; then
  chmod 700 "$FOGG_STATE_DIR" 2>/dev/null || true
  for f in memory.db memory.db-wal memory.db-shm memory.db-journal working_tasks.json tasks.json t3_offer.json; do
    if [[ -f "$FOGG_STATE_DIR/$f" && ! -L "$FOGG_STATE_DIR/$f" ]]; then
      chmod 600 "$FOGG_STATE_DIR/$f" 2>/dev/null || true
    fi
  done
fi

if (( ! STANDALONE )) && command -v omarchy >/dev/null 2>&1; then
  plugin_link="$HOME/.config/omarchy/plugins/easternvikings.fogg"
  plugin_src="$here"
  [[ -f /usr/lib/fogg/manifest.json ]] && plugin_src="/usr/lib/fogg"
  if [[ -L "$plugin_link" && ! -e "$plugin_link" ]]; then
    rm -f "$plugin_link"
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
  QS_BIN=""
  if [[ -n "${FOGG_QUICKSHELL_BIN:-}" && -x "${FOGG_QUICKSHELL_BIN}" ]]; then
    QS_BIN="$FOGG_QUICKSHELL_BIN"
  elif command -v qs >/dev/null 2>&1; then
    QS_BIN="$(command -v qs)"
  elif command -v quickshell >/dev/null 2>&1; then
    QS_BIN="$(command -v quickshell)"
  fi
  [[ -n "$QS_BIN" ]] || { echo "Missing required command for standalone overlay: qs / quickshell ($(_pkg_hint quickshell 1 quickshell))" >&2; exit 1; }

  _write_user_unit() {
    local dest="$1"
    if [[ -L "$dest" ]] && [[ "$(readlink -f "$dest" 2>/dev/null || true)" == /nix/store/* ]]; then
      echo "Kept Nix-managed unit: $dest"
      cat >/dev/null
      return 0
    fi
    cat > "$dest"
  }

  _write_user_unit ~/.config/systemd/user/fogg-overlay.service <<EOF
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

  _write_user_unit ~/.config/systemd/user/fogg-tray.service <<EOF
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

  if systemctl --user daemon-reload >/dev/null 2>&1; then
    systemctl --user enable --quiet fogg-overlay.service fogg-tray.service >/dev/null 2>&1 || true
    systemctl --user restart fogg-overlay.service fogg-tray.service >/dev/null 2>&1 || true
    echo "Started standalone overlay (fogg-overlay.service) and tray icon (fogg-tray.service)."
    for _ in $(seq 30); do [[ -S ${XDG_RUNTIME_DIR:-/run/user/$UID}/fogg/overlay.sock ]] && break; sleep 0.1; done
    sleep 0.3
  else
    echo "Installed standalone units (fogg-overlay.service, fogg-tray.service); start them once your user systemd session is active."
  fi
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
