# Fogg

*by Eastern Vikings*

A voice layer plugin for Omarchy / Hyprland (`easternvikings.fogg`). Press your talk key or say **Fogg**, speak, and it responds with a spoken answer, launches apps, controls windows/hardware, inspects your screen or clipboard, looks up live web/weather info, runs background watchers or timers, inspects logs, or delegates multi-step tasks to a voice agent. While listening and speaking, a reactive Quickshell spark glows at the bottom of the screen with live subtitles and word-by-word captions, paired with a native Omarchy bar widget for live status and quick toggles.

Fogg is its own voice layer: what you say is never typed into the focused window unless you ask it to type or draft text.

## Features

- **Native Omarchy shell plugin (`easternvikings.fogg`)**: hosts the reactive spark overlay directly inside `omarchy-shell` (no second Quickshell instance) plus a theme-aware `bar-widget` (horizontal & vertical bars) with live state indicators, model & activation key controls, quick toggles for wake word, voice replies, live subtitles, pause media, and Settings.
- **Streaming speech & replies**: warm local `whisper-server` (`fogg-stt.service`) for real-time live subtitles and low-latency push-to-talk finalization (with automatic `voxtype` fallback), plus live token streaming into captions and TTS.
- **Local streaming voice**: Kokoro-82M TTS (`voice/server.py`, `fogg-voice.service`) with native neural speed, graceful text-only subtitle fallback on failure, PipeWire playback, orb animation, and voice/key barge-in.
- **Hands-free wake word**: optional always-on listener (`fogg-listen.service`, off by default — enable with `fogg wake on` or the bar widget) with PipeWire echo cancellation (`pipewire/99-fogg-echo-cancel.conf`), follow-up listening window (`converse_s`), and `"Fogg, stay with me"` mode.
- **Custom vocabulary**: configure names, projects, technical terms, and deterministic replacements (`fogg vocab` or Settings) that bias Whisper hints, post-STT cleanup, and model routing.
- **Spoken safety confirmations**: requires an explicit spoken `"yes"` before destructive or risky routes, terminal commands, or agent tasks (saying `"no"` or anything unrelated cancels safely).
- **Desktop skills**:
  - **Screen vision** (`vision`): on-demand Hyprland window/monitor capture via `grim` to answer visual questions or draft/copy/type text from what is on screen.
  - **Clipboard, selection & reply copy** (`clipboard`, `fogg copy`): read, explain, translate, rewrite, copy, or type Wayland clipboard or highlighted selection (`wl-paste` / `wl-copy`), and copy transcriptions or replies directly from the overlay bubble (click to copy with feedback animation, or drag-to-select), by voice (`"copy the transcription"`, `"copy that"`, `"copy what you just said"`, `"copy what I just said"`), from the bar widget menu, or via `fogg copy`.
  - **Live web & weather** (`web_answer`): spoken weather (Open-Meteo / Omarchy) and live factual lookup.
  - **Window & hardware controls** (`windows`, `device`): focus/list/move/close Hyprland windows; switch audio outputs, mute mic, adjust brightness, toggle Do Not Disturb, or connect Bluetooth devices.
  - **Notes, timers & watchers** (`notes`, `timer`, `watch`): personal scratchpad notes, spoken countdown timers, and background process/port/file watchers that announce via `fogg announce`.
  - **Log inspection & voice harness** (`logs`, `harness`): inspect Steam/Proton, systemd journal, and Fogg logs, or run full multi-step computer tasks with live progress above the spark.
- **Zero-wizard setup & interactive orb voice tour**: one-command installer (`install.sh` / `fogg init`) sets up local Whisper STT, suggests Right/Left Alt bindings with default-Yes confirmation, auto-detects your AI model, kicks off Kokoro local voice in the background with a live progress bar, and rises the Fogg orb to walk you through Fogg interactively via voice & live transcriptions (`fogg tutorial`), opening with a click-to-test mic & speaker soundcheck while the voice downloads, alongside a full Settings window (`fogg settings`), all styled live from the active Omarchy theme.

## Installation

### Option 1: One-Command Omarchy Install (Recommended)

```bash
curl -fsSL https://raw.githubusercontent.com/easternvikings/fogg/master/install.sh | bash
```

This adds and enables the `easternvikings.fogg` Omarchy plugin, installs `whisper-cpp` + a hardware-matched Whisper model, starts `fogg-stt.service`, suggests binding **Right Alt** (Fogg) and **Left Alt** (plain dictation) with a default-Yes confirmation, auto-detects any signed-in Claude CLI / API key / local Ollama, optionally installs Kokoro voice replies in the background (captions work immediately), and opens the interactive **Fogg Tutorial**.

### Option 2: Omarchy Plugin (Manual)

```bash
omarchy plugin add https://github.com/easternvikings/fogg --enable
```

Enabling `easternvikings.fogg` mounts the spark overlay directly inside `omarchy-shell` and adds the **Fogg** widget to your bar. Click **Set up** in the Fogg bar widget (or run `fogg init` in your terminal) to finish the 1-step STT + keybinding setup and open the Tutorial.

### Option 3: Immutable Arch Package (Recommended for Developers)

Build and install Fogg as an immutable system package in `/usr/lib/fogg` (with `/usr/bin/fogg` on `PATH`, precompiled bytecode, desktop entries, and default user systemd units):

```bash
./bin/install
```

`bin/install` runs syntax checks, `omarchy plugin validate`, and offline unit tests, builds `pkgbuild/PKGBUILD` via `makepkg`, installs it with `pacman -U`, syncs config defaults, links & enables the `easternvikings.fogg` Omarchy plugin on fresh installs, starts/restarts local services, and runs `fogg init` automatically on fresh interactive installs (pass `--no-init` to skip).

Running `./fogg` directly from a git checkout automatically enables a **dev sandbox** (isolated runtime, config, state, and `fogg-dev-*.service` units) so testing never touches production `/usr/lib/fogg`, `~/.config/fogg/`, or live `fogg-*.service` units.

### Option 4: User / Standalone Checkout

From a local checkout of this repository, run:

```bash
./install.sh --standalone
```

`install.sh` links `~/.local/bin/fogg`, copies default `config.toml` to `~/.config/fogg/config.toml` only if missing, installs `.desktop` launcher entries, enables standalone `fogg-overlay.service` and `fogg-tray.service`, and runs `fogg init` (pass `--no-init` to skip).

### Keybinding

Fogg does not modify your Hyprland configuration automatically. Bind **Right Alt** to Fogg (`fogg down`/`up`) and **Left Alt** to plain dictation (`fogg dictate down`/`up`) in `~/.config/hypr/bindings.lua` (using `fogg` on `PATH`, whether `/usr/bin/fogg` or `~/.local/bin/fogg`):

```lua
local fogg = "fogg"
hl.unbind("ALT + Alt_R")
o.bind_hold("ALT + Alt_R", "Fogg: Right Alt talk key",
            fogg .. " down", "Fogg: Right Alt released", fogg .. " up", { ignore_mods = true })
o.bind_hold("ALT + Alt_L", "Fogg: Left Alt dictation (hold: PTT, tap: latch)",
            fogg .. " dictate down", "Fogg: Left Alt released", fogg .. " dictate up",
            { ignore_mods = true, non_consuming = true })
```

- **Right Alt (Fogg voice router)**: hold for push-to-talk (or barge-in while speaking), tap from idle to latch, tap while active to dismiss, double-tap to mute/unmute spoken voice.
- **Left Alt (plain STT dictation)**: hold or tap-to-latch to stream live captions on the distinct monochrome dictation spark and type the finalized transcript directly at the cursor (0 LLM calls, no raw dictated text logged).

### Recommended Companion: T3 Code

Fogg pairs seamlessly with [T3 Code](https://t3.codes) for live voice self-upgrades (`fogg evolve on`): speak a feature request or bug fix and Fogg dispatches it to a background T3 Code thread with persistent context, clean diffs, multi-model choice, and a spoken announcement once live.

- **Install on Omarchy**: `omarchy-pkg-add t3code-bin` (or download from [t3.codes](https://t3.codes))
- **Built-in terminal fallback**: if T3 Code is not installed, not running, or unreachable, Fogg automatically opens a coding agent CLI (`claude`, `codex`, `opencode`, etc.) in a new Foot/default terminal with the full upgrade request.

## External Dependencies

No root privileges are required to install, enable, or use Fogg. All background helpers run as optional user-level `systemd --user` services.

### Required

- **Omarchy** (`omarchy-shell` / Quickshell) and **Hyprland**
- **Python 3.11+** (standard library only for the core CLI and router)
- **`voxtype`** (local speech-to-text daemon for push-to-talk)
- **`wtype`** (Wayland typing when you ask Fogg to type or draft text)
- **`wl-clipboard`** (`wl-copy` / `wl-paste` for clipboard skills and click-to-copy)
- **PipeWire** (`wpctl`, `pw-record`, `pw-play`)

### Optional (Per Feature)

- **`whisper-server`** (`whisper.cpp`): local streaming STT for dictation (`Left Alt`), live subtitles (`fogg-stt.service`), and wake word (`fogg-listen.service`). With `subtitles.model = "auto"` (default), Fogg detects your GPU VRAM / CPU and picks the best installed model in `~/.local/share/fogg/models/` or `~/.local/share/voxtype/models/` (`ggml-large-v3-turbo.bin` on ≥6 GB GPUs, `ggml-large-v3-turbo-q5_0.bin` / `ggml-small.en.bin` on 2–6 GB GPUs, `ggml-base.en.bin` / `ggml-tiny.en.bin` on CPU-only machines) and tunes refresh cadence automatically.
- **Kokoro-82M TTS** (`voice/server.py`, `fogg-voice.service`): local spoken replies (Fogg gracefully falls back to on-screen captions when disabled or unavailable)
- **`grim`**: Hyprland window/screen capture for `vision`
- **GTK4 + Libadwaita + `python-gobject`**: graphical `fogg setup` and `fogg settings` windows (`fogg setup --cli` and `fogg config` work without GTK)
- **`playerctl`**: MPRIS media control and pause/resume while talking
- **LLM provider**: Claude Code CLI (`claude`), an API key for Anthropic / Gemini / OpenAI / OpenRouter, or a local OpenAI-compatible server (Ollama, llama.cpp, vLLM, LM Studio)
- **T3 Code** (`t3code-bin`): optional companion for background self-upgrade threads

## Removal / Uninstall

1. Remove the Omarchy shell plugin:

```bash
omarchy plugin remove easternvikings.fogg
```

2. Stop and remove any optional Fogg user services, the `~/.local/bin/fogg` symlink, and desktop launcher entries:

```bash
# If you still have a local checkout (keeps ~/.config/fogg and ~/.local/state/fogg):
./uninstall.sh

# Or also delete your Fogg config and logs:
./uninstall.sh --purge
```

If you already removed the plugin directory, you can clean up manually with:

```bash
systemctl --user disable --now fogg-overlay.service fogg-tray.service fogg-listen.service fogg-voice.service fogg-stt.service 2>/dev/null || true
rm -f ~/.config/systemd/user/fogg-{overlay,tray,listen,voice,stt}.service
systemctl --user daemon-reload
rm -f ~/.local/bin/fogg ~/.local/share/applications/fogg-{settings,setup}.desktop
# Optional: remove user config, API keys, and interaction logs
rm -rf ~/.config/fogg ~/.local/state/fogg
```

If you added a push-to-talk keybinding in `~/.config/hypr/bindings.lua` or installed the optional PipeWire echo-cancellation drop-in (`~/.config/pipewire/pipewire.conf.d/99-fogg-echo-cancel.conf`), remove those entries as well.

## Configuration

User settings live in `~/.config/fogg/config.toml` and reload fresh on every press. Edit via `fogg settings`, `fogg config set SECTION.KEY VALUE`, or directly in the file.

- **Model provider (`[model]`)**: provider-agnostic model layer supporting `"claude"` (Claude Code CLI — no API key), `"anthropic"` (Anthropic Messages API), `"gemini"` (Google Gemini API), `"openai"` (OpenAI API or compatible endpoint), `"openrouter"` (200+ models), and `"local"` (Ollama, llama.cpp, vLLM, LM Studio). Configure provider, model, and per-provider API keys (stored locally in `~/.config/fogg/keys/`, mode `0600`) in `fogg settings --page model` or `fogg model`.
- **Custom routes (`[[route]]`)**: add routes in `config.toml` or drop standalone `.toml` files into `~/.config/fogg/routes.d/`.
- **Optional echo cancellation**: copy `pipewire/99-fogg-echo-cancel.conf` into `~/.config/pipewire/pipewire.conf.d/` and restart PipeWire to enable hands-free barge-in over speakers.

## CLI Reference

```bash
fogg down | up | toggle | cancel           # push-to-talk, tap-to-latch, or cancel turn
fogg dictate down|up|toggle|cancel|output|status  # plain STT dictation at cursor
fogg keys [status|active-press|double-tap|double-ms|tap-ms ...]
fogg init [--yes] [--no-tutorial] [--no-voice] [--skip-keys]  # one-step terminal setup
fogg tutorial [--window|--reset|--status]  # interactive orb voice tour (alias: fogg setup)
fogg settings [--page NAME]                # GTK4/Adwaita settings window
fogg check                                 # verify services, STT, TTS, and model
fogg status [--json]                       # compact live status snapshot
fogg wake on | off | status | heard        # hands-free wake word service
fogg listen [-v] [-n]                      # run the wake-word listener directly
fogg voice on | off | mute | unmute | toggle | start | stop | restart | status | test
fogg mute [on|off|toggle|status] | unmute  # mute or unmute Fogg's spoken voice
fogg subtitles on | off | start | stop | restart | status
fogg overlay                               # run standalone Quickshell spark overlay
fogg tray [run|start|stop|restart|status]  # optional standalone StatusNotifier tray
fogg vocab list | add | remove | replace | unreplace | test
fogg config path | get SECTION.KEY | set SECTION.KEY VALUE | sync | reset
fogg model status | list | use PROVIDER [MODEL] | key status|set|clear | test
fogg say [-n] TEXT...                      # dry-run or execute a phrase
fogg do [-n] ROUTE [KEY=VAL ...]           # run a route directly
fogg vision status | capture | ask ...
fogg clipboard get | set | last | ask ...
fogg copy [N | --list] [--print] [--quiet] # copy Fogg's last (or Nth) reply to clipboard
fogg web [-n] [--weather [PLACE]] QUERY...
fogg windows list | focus | move | close ...
fogg device audio | mic | brightness | dnd | bluetooth ...
fogg notes list | add | delete | clear
fogg timer set | status | cancel
fogg watch list | cancel | process | port | file ...
fogg logs [auto|steam|journal|system|fogg|all] [--query Q] [--since T] [--ask Q]
fogg harness status | reset | run | log
fogg task list | cancel [ID|NAME|all] | mode [background|abort|toggle|status]
fogg audio music | aec | pause | resume | restore | status | verify [ARGS...]
fogg evolve on | off | status | now | cancel | rules | forget | clear | thread | reset | log
fogg bug [open [--bug ID] | list [N] | show [ID] | copy [ID] | t3 [ID] | github [ID] | clear]
fogg show [--heard|--done|--error] [--for SECONDS] TEXT...  # display on the spark
fogg hide                                  # dismiss the spark
fogg speak [-n] FILE.wav [TEXT...]         # play WAV through the spark
fogg note [TEXT...] [--for SECONDS]        # set/clear short-lived conversational context
fogg announce [--quiet] TEXT...            # speak/show an async update when idle
fogg routes | log [N]                      # inspect routes or recent turns
```

## Layout

```text
manifest.json        Omarchy shell plugin manifest (id: easternvikings.fogg)
Service.qml          Omarchy shell service hosting SparkOverlay & live status
BarWidget.qml        Native Omarchy bar widget and quick-control popup
preview.png          Marketplace preview screenshot
fogg                 Main CLI entry point (bytecode-cached loader for fogg_core/ slices)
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

## Privacy

Speech recognition (`whisper-server` / `voxtype`) and TTS (`voice/server.py`) run locally. With a cloud provider (`claude`, `anthropic`, `gemini`, `openai`, `openrouter`), only the transcribed text, focused window title, recent memory, and explicitly requested screen/clipboard/log context are sent to your chosen provider. With `provider = "local"` (Ollama, llama.cpp, vLLM, LM Studio), nothing leaves the machine.

## Testing

```bash
python3 -m unittest discover -s tests      # offline unit tests (no network/model)
omarchy plugin validate .                  # verify Omarchy plugin manifest & structure
tests/eval [--provider P] [--model MODEL]  # live routing evaluation on tests/phrases.tsv
```

## License

Code and UI implementation are licensed under the [MIT License](LICENSE) © Eastern Vikings OÜ.  
The **Fogg** name, `easternvikings.fogg` identifier, and brand assets (`assets/icons/`, `preview.png`, `docs/`) are reserved — see [TRADEMARK.md](TRADEMARK.md).
