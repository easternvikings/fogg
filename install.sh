#!/bin/bash
# Put fogg in place for this user. Safe to run again; it never overwrites your config.
#
#   ~/.local/bin/fogg                         -> this folder's fogg
#   ~/.config/fogg/config.toml                your copy of config.toml (kept if it exists)
#   ~/.config/systemd/user/fogg-overlay.service   the spark, started with the desktop
#   ~/.config/systemd/user/fogg-tray.service      top-bar tray icon & settings launcher
#
# It does not touch your key bindings. See README.md for the two lines to add.

set -euo pipefail
here=$(dirname "$(readlink -f "$0")")

for cmd in voxtype wtype qs python3; do
  command -v "$cmd" >/dev/null || { echo "Missing: $cmd" >&2; exit 1; }
done

mkdir -p ~/.local/bin ~/.local/share/applications ~/.config/fogg/routes.d ~/.config/systemd/user
ln -sfn "$here/fogg" ~/.local/bin/fogg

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
echo "Started the overlay (fogg-overlay.service) and tray icon (fogg-tray.service)."

# Pin fogg's tray icon in Omarchy's top bar so it stays visible while idle.
if [[ -f ~/.config/omarchy/shell.json ]]; then
  python3 -c '
import json, os
p = os.path.expanduser("~/.config/omarchy/shell.json")
with open(p, encoding="utf-8") as f:
    data = json.load(f)
changed = False
layout = data.get("bar", {}).get("layout", {})
for section in layout.values():
    if not isinstance(section, list):
        continue
    for idx, entry in enumerate(section):
        if entry == "omarchy.tray":
            section[idx] = {"id": "omarchy.tray", "pinned": ["fogg"]}
            changed = True
        elif isinstance(entry, dict) and entry.get("id") == "omarchy.tray":
            pinned = list(entry.get("pinned", []))
            if "fogg" not in pinned:
                pinned.append("fogg")
                entry["pinned"] = pinned
                changed = True
if changed:
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, p)
' || true
fi
echo
for _ in $(seq 30); do [[ -S ${XDG_RUNTIME_DIR:-/run/user/$UID}/fogg/overlay.sock ]] && break; sleep 0.1; done
sleep 0.3
~/.local/bin/fogg check || true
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
