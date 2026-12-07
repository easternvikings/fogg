# Fogg

**Push-to-talk local dictation + a screen-aware Omarchy agent** (`easternvikings.fogg`).

Hold **Left Alt** to dictate cleanly at your cursor with 100% local Whisper (zero LLM calls). Hold **Right Alt** to talk to an agent that sees your active Hyprland window, screen, and clipboard—so you can fix OS/Omarchy annoyances and glue apps together without opening a terminal or losing flow.

![Fogg preview](preview.png)

---

## Two Keys, Two Jobs

| Key | Mode | What it does |
| :--- | :--- | :--- |
| **Hold / tap `Left Alt`** | **Instant local dictation** | Fast local `whisper-cpp` speech-to-text typed straight at your cursor (0 LLM calls, never logged) |
| **Hold `Right Alt`** | **Omarchy OS & cross-app agent** | Push-to-talk (or barge-in while speaking) into a screen-, window-, and clipboard-aware voice agent |
| **Tap `Right Alt`** | **Latch / dismiss** | Latch listening from idle, or dismiss an active reply |
| **Double-tap `Right Alt`** | **Mute voice** | Toggle spoken Kokoro TTS replies on/off (captions stay live) |
| **Click the orb** | **Settings** | Open Fogg Settings (`fogg settings`) |

Fogg's assistant layer (`Right Alt`) never injects words into your focused window unless you explicitly ask it to type or draft text.

---

## What People Actually Use It For on Omarchy

### 1. Voice Sysadmin for OS & Omarchy Tweaks
Fix system and desktop annoyances while keeping your hands on what you're doing:
- *"Waybar is frozen at 100% CPU — check what's wrong and restart it."*
- *"My external monitor looks blurry, check the Hyprland scaling."*
- *"Check why the last Omarchy update failed and clear the stale pacman lock."*
- *"Switch Fogg from DuckDuckGo to Google"* / *"Bind push-to-talk to Right Alt."*
- *"Check what's eating RAM right now"* / *"Inspect the last systemd journal errors."*

### 2. Cross-App Desktop Glue (Without Leaving Your Window)
Bridge apps that don't talk to each other—no dragging screenshot boxes, switching windows, or hunting through `~/Pictures`:
- *"Take a screenshot of just the terminal, drop it into my T3 Code thread, then delete the file."*
- *"Save the selected text into an Obsidian note about Fogg launching, keeping the formatting."*
- *"Look at the traceback on my screen and explain what broke."*
- *"Commit and push these changes."*

### 3. Fast Everyday Local Dictation
- Hold or tap **Left Alt** in any editor, terminal, browser, or chat box for low-latency local Whisper dictation.

---

## Quick Start

Install and enable the native Omarchy shell plugin:

```bash
omarchy plugin add https://github.com/easternvikings/fogg --enable
```

Enabling `easternvikings.fogg` mounts the reactive spark overlay directly inside `omarchy-shell` (no second Quickshell process) and adds the **Fogg** widget to your bar.

Finish setup by clicking **Set up** in the Fogg bar widget, or running the bundled setup script:

```bash
~/.config/omarchy/plugins/easternvikings.fogg/install.sh
```

Setup links `~/.local/bin/fogg`, configures local `whisper-cpp` STT with a hardware-matched model (`fogg-stt.service`), offers to bind **Right Alt** (agent) and **Left Alt** (plain dictation) with confirmation, auto-detects your LLM provider (`claude`, Anthropic, Gemini, OpenAI, OpenRouter, or local), optionally installs local Kokoro voice replies in the background, and launches the interactive **Fogg Tutorial** (`fogg tutorial`).

---

## Core Architecture & Safety

- **Native Omarchy shell integration**: theme-aware `BarWidget.qml` (horizontal & vertical bars) + `Service.qml` hosting the reactive spark overlay with live subtitles, word-by-word captions, and click-to-copy bubbles.
- **Local streaming STT & TTS**: warm `whisper-server` (`fogg-stt.service`, with `voxtype` fallback) + local Kokoro-82M neural TTS (`fogg-voice.service`) with graceful caption-only fallback and PipeWire barge-in.
- **Active desktop context**: on-demand Hyprland window/monitor capture (`grim`), Wayland clipboard/selection (`wl-clipboard`), focused window metadata, and systemd/app log inspection.
- **Explicit safety by default**: interactive GTK4 tool-approval cards and spoken confirmations guard risky shell/agent actions; custom vocabulary (`fogg vocab`) handles technical terms deterministically.

<details>
<summary>Additional built-in skills & optional features (wake word, timers, weather, media, self-evolve)</summary>

| Feature / Skill | What it does |
| :--- | :--- |
| `vision` | On-demand Hyprland window/monitor capture (`grim`) to inspect your screen or draft/copy/type from it |
| `clipboard` / `fogg copy` | Read, explain, translate, rewrite, copy, or type Wayland clipboard/selection; click any bubble or say *"copy that"* |
| `windows` / `device` | Focus/list/move/close Hyprland windows; audio outputs, mic mute, brightness, DND, Bluetooth |
| `logs` / `harness` | Inspect systemd journal, Steam/Proton, and Fogg logs; run multi-step agent tasks with live progress above the orb |
| `evolve` | Voice self-upgrades dispatched to [T3 Code](https://t3.codes) (`omarchy-pkg-add t3code-bin`) or your terminal coding agent (`claude`, `codex`, `opencode`) |
| `web_answer` | Live spoken weather (Open-Meteo / Omarchy) and factual web lookup |
| `notes` / `timer` / `watch` | Scratchpad notes, spoken countdown timers, and background process/port/file watchers (`fogg announce`) |
| **Hands-free wake word** | Optional `fogg-listen.service` (off by default, `fogg wake on`) with PipeWire echo cancellation (`pipewire/99-fogg-echo-cancel.conf`) and follow-up listening window (`converse_s`) |

</details>

---

## Installation Options

### 1. Omarchy Plugin (Recommended)

```bash
omarchy plugin add https://github.com/easternvikings/fogg --enable
~/.config/omarchy/plugins/easternvikings.fogg/install.sh
```

### 2. Local Checkout / Standalone

From a local checkout of this repository, run:

```bash
./install.sh --standalone
```

Links `~/.local/bin/fogg`, seeds `~/.config/fogg/config.toml` only if missing, installs `.desktop` entries, enables standalone `fogg-overlay.service` and `fogg-tray.service`, and runs `fogg init` (pass `--no-init` to skip).

### 3. Hyprland Keybindings

Fogg never modifies `~/.config/hypr/bindings.lua` without your explicit confirmation. To bind keys manually:

```lua
local fogg = "fogg"
hl.unbind("ALT + Alt_R")
o.bind_hold("ALT + Alt_R", "Fogg: Right Alt talk key",
            fogg .. " down", "Fogg: Right Alt released", fogg .. " up", { ignore_mods = true })
o.bind_hold("ALT + Alt_L", "Fogg: Left Alt dictation (hold: PTT, tap: latch)",
            fogg .. " dictate down", "Fogg: Left Alt released", fogg .. " dictate up",
            { ignore_mods = true, non_consuming = true })
```

---

## External Dependencies

No root privileges are required to install, enable, or use the Fogg shell plugin. All background helpers run as optional user-level `systemd --user` services.

### Required

| Dependency | Purpose |
| :--- | :--- |
| **Omarchy** (`omarchy-shell` / Quickshell) & **Hyprland** | Shell plugin host, overlay, and window control |
| **Python 3.11+** | Core CLI & router (standard library only) |
| **`voxtype`** | Local speech-to-text daemon fallback for push-to-talk |
| **`wtype`** | Wayland typing when asked to type/dictate text |
| **`wl-clipboard`** | `wl-copy` / `wl-paste` for clipboard skills & click-to-copy |
| **PipeWire** (`wpctl`, `pw-record`, `pw-play`) | Audio capture, playback, and device control |

### Optional (Per Feature)

| Dependency | Feature |
| :--- | :--- |
| **`whisper-server`** (`whisper.cpp`) | Local streaming STT for dictation (`Left Alt`), live subtitles (`fogg-stt.service`), and wake word (`fogg-listen.service`). `subtitles.model = "auto"` picks a hardware-matched model from `~/.local/share/fogg/models/` or `~/.local/share/voxtype/models/`. |
| **Kokoro-82M TTS** (`voice/server.py`) | Local neural spoken replies (`fogg-voice.service`); falls back to captions when unavailable |
| **`grim`** | On-demand Hyprland screen/window capture for `vision` |
| **GTK4 + Libadwaita + `python-gobject`** | Graphical `fogg settings` & `fogg tutorial` windows (`fogg config` and `fogg setup --cli` work without GTK) |
| **`playerctl`** | MPRIS media control and auto-pause while speaking |
| **LLM provider** | `claude` CLI (no API key), API key for Anthropic / Gemini / OpenAI / OpenRouter, or local OpenAI-compatible server (Ollama, llama.cpp, vLLM, LM Studio) |
| **T3 Code** (`t3code-bin`) | Optional companion for background `fogg evolve` self-upgrade threads |

---

## Configuration

Settings live in `~/.config/fogg/config.toml` and reload fresh on every press. Edit via `fogg settings`, `fogg config set SECTION.KEY VALUE`, or directly in the file.

- **Providers (`[model]`)**: `"claude"`, `"anthropic"`, `"gemini"`, `"openai"`, `"openrouter"`, or `"local"`. API keys are stored locally in `~/.config/fogg/keys/` (`0600`). Switch anytime with `fogg model use PROVIDER [MODEL]` or `fogg settings --page model`.
- **Custom routes (`[[route]]`)**: define in `config.toml` or drop `.toml` files into `~/.config/fogg/routes.d/`.
- **Echo cancellation (hands-free over speakers)**: copy `pipewire/99-fogg-echo-cancel.conf` to `~/.config/pipewire/pipewire.conf.d/` and restart PipeWire.

---

## CLI Reference

Common commands:

```bash
fogg check                                 # verify services, STT, TTS, and model
fogg status [--json]                       # live status snapshot
fogg settings [--page NAME]                # GTK4/Adwaita settings window
fogg tutorial [--window|--reset|--status]  # interactive orb voice tour
fogg say [-n] TEXT...                      # dry-run (-n) or run a spoken phrase
fogg model status | list | use PROVIDER [MODEL] | test
fogg wake on | off | status                # hands-free wake word service
fogg voice on | off | mute | unmute | test # local Kokoro TTS controls
fogg copy [N | --list]                     # copy recent reply to clipboard
```

<details>
<summary>Full CLI reference</summary>

```bash
# Push-to-talk, dictation & setup
fogg down | up | toggle | cancel
fogg dictate down|up|toggle|cancel|output|status
fogg keys [status|active-press|double-tap|double-ms|tap-ms ...]
fogg init [--yes] [--no-tutorial] [--no-voice] [--skip-keys]
fogg tutorial [--window|--reset|--status]
fogg settings [--page NAME]
fogg check
fogg status [--json]

# Voice, subtitles, wake word & audio
fogg wake on | off | status | heard
fogg listen [-v] [-n]
fogg voice on | off | mute | unmute | toggle | start | stop | restart | status | test
fogg mute [on|off|toggle|status] | unmute
fogg subtitles on | off | start | stop | restart | status
fogg audio music | aec | pause | resume | restore | status | verify [ARGS...]
fogg overlay
fogg tray [run|start|stop|restart|status]

# Config, vocabulary, models & routing
fogg vocab list | add | remove | replace | unreplace | test
fogg config path | get SECTION.KEY | set SECTION.KEY VALUE | sync | reset
fogg model status | list | use PROVIDER [MODEL] | key status|set|clear | test
fogg say [-n] TEXT...
fogg do [-n] ROUTE [KEY=VAL ...]
fogg routes | log [N]

# Desktop skills, tasks & overlay helpers
fogg vision status | capture | ask ...
fogg clipboard get | set | last | ask ...
fogg copy [N | --list] [--print] [--quiet]
fogg web [-n] [--weather [PLACE]] QUERY...
fogg windows list | focus | move | close ...
fogg device audio | mic | brightness | dnd | bluetooth ...
fogg notes list | add | delete | clear
fogg timer set | status | cancel
fogg watch list | cancel | process | port | file ...
fogg logs [auto|steam|journal|system|fogg|all] [--query Q] [--since T] [--ask Q]
fogg harness status | reset | run | log
fogg task list | cancel [ID|NAME|all] | mode [background|abort|toggle|status]
fogg evolve on | off | status | now | cancel | rules | forget | clear | thread | reset | log
fogg bug [open [--bug ID] | list [N] | show [ID] | copy [ID] | t3 [ID] | github [ID] | clear]
fogg show [--heard|--done|--error] [--for SECONDS] TEXT...
fogg hide
fogg speak [-n] FILE.wav [TEXT...]
fogg note [TEXT...] [--for SECONDS]
fogg announce [--quiet] TEXT...
```

</details>

---

## Development

### Auto-Sandboxed Dev Mode

Running `./fogg` directly from a git checkout automatically enables a **dev sandbox** with isolated runtime, config, state, and `fogg-dev-*.service` units—so hacking and testing never touch production `/usr/lib/fogg`, `~/.config/fogg/`, or live `fogg-*.service` units.

### Verify & Test

```bash
python3 -m unittest discover -s tests      # offline unit tests (no network/model)
omarchy plugin validate .                  # validate Omarchy plugin manifest & structure
tests/eval [--provider P] [--model MODEL]  # live routing evaluation on tests/phrases.tsv
```

### Promote to Immutable Arch Package

Build and install Fogg as an immutable system package in `/usr/lib/fogg` + `/usr/bin/fogg` (runs syntax checks, `omarchy plugin validate`, offline tests, `makepkg`, `pacman -U`, config sync, and service restarts):

```bash
./bin/install [--build-only] [--no-init]
```

### Project Layout

```text
manifest.json        Omarchy shell plugin manifest (id: easternvikings.fogg)
Service.qml          Omarchy shell service hosting SparkOverlay & live status
BarWidget.qml        Native Omarchy bar widget and quick-control popup
preview.png          Marketplace preview screenshot
fogg                 Main CLI entry point (bytecode-cached loader for fogg_core/)
fogg_core/           Modular Python implementation (core, wake, voice, audio, evolve_logs, skills, harness_cli)
providers.py         Provider-agnostic ModelClient and per-provider LLM adapters
config.toml          Default configuration and routes
voice/server.py      Local streaming TTS HTTP server (Kokoro-82M)
ui/                  GTK4/Libadwaita onboarding, settings, and standalone tray
overlay/             Quickshell spark overlay (SparkOverlay.qml, shell.qml, spark.frag)
pipewire/            Optional PipeWire WebRTC echo-cancellation drop-in
bin/install          Verify, build Arch package, promote to /usr/lib/fogg, and restart units
pkgbuild/PKGBUILD    Arch Linux package recipe installing immutable /usr/lib/fogg + /usr/bin/fogg
install.sh           User installer for CLI symlink, desktop entries, and optional standalone services
uninstall.sh         User uninstaller for services, CLI symlink, and desktop entries
tests/               Offline unit tests (test_fogg.py) and model eval scripts
LICENSE              MIT License (code and UI implementation)
TRADEMARK.md         Brand, name, and icon usage policy
```

---

## Removal / Uninstall

1. Remove the Omarchy shell plugin:

```bash
omarchy plugin remove easternvikings.fogg
```

2. Stop and remove optional user services, the `~/.local/bin/fogg` symlink, and desktop entries:

```bash
# From a local checkout (keeps ~/.config/fogg and ~/.local/state/fogg):
./uninstall.sh

# Or also delete your config, API keys, and logs:
./uninstall.sh --purge
```

Manual cleanup (if you already removed the checkout):

```bash
systemctl --user disable --now fogg-overlay.service fogg-tray.service fogg-listen.service fogg-voice.service fogg-stt.service 2>/dev/null || true
rm -f ~/.config/systemd/user/fogg-{overlay,tray,listen,voice,stt}.service
systemctl --user daemon-reload
rm -f ~/.local/bin/fogg ~/.local/share/applications/fogg-{settings,setup,tutorial}.desktop
# Optional: remove user config, API keys, and interaction logs
rm -rf ~/.config/fogg ~/.local/state/fogg
```

If you added keybindings in `~/.config/hypr/bindings.lua` or copied `pipewire/99-fogg-echo-cancel.conf` into `~/.config/pipewire/pipewire.conf.d/`, remove those entries as well.

---

## Privacy

Speech recognition (`whisper-server` / `voxtype`) and TTS (`voice/server.py`) run locally. With a cloud provider (`claude`, `anthropic`, `gemini`, `openai`, `openrouter`), only the transcribed text, focused window title, recent memory, and explicitly requested screen/clipboard/log context are sent to your chosen provider. With `provider = "local"` (Ollama, llama.cpp, vLLM, LM Studio), nothing leaves the machine.

## License

Code and UI implementation are licensed under the [MIT License](LICENSE) © Eastern Vikings OÜ.  
The **Fogg** name, `easternvikings.fogg` identifier, and brand assets (`assets/icons/`, `preview.png`, `docs/`) are reserved — see [TRADEMARK.md](TRADEMARK.md).
