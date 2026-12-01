# fogg

A voice layer for Omarchy / Hyprland. Press your talk key or say **fogg**, speak, and it responds with a spoken answer, launches apps, controls windows/hardware, inspects your screen or clipboard, looks up live web/weather info, runs background watchers or timers, inspects logs, or delegates multi-step tasks to a voice agent. While listening and speaking, a reactive Quickshell spark glows at the bottom of the screen with live subtitles and word-by-word captions.

fogg is its own voice layer: what you say is never typed into the focused window unless you ask it to type or draft text.

## Features

- **Streaming speech & replies**: warm local `whisper-server` (`fogg-stt.service`) for real-time live subtitles and low-latency push-to-talk finalization (with automatic `voxtype` fallback), plus live token streaming into captions and TTS.
- **Local streaming voice**: Kokoro-82M TTS (`voice/server.py`, `fogg-voice.service`) with native neural speed, graceful text-only subtitle fallback on failure, PipeWire playback, orb animation, and voice/key barge-in.
- **Hands-free wake word**: always-on listener (`fogg-listen.service`) with PipeWire echo cancellation (`pipewire/99-fogg-echo-cancel.conf`), follow-up listening window (`converse_s`), and `"fogg, stay with me"` mode.
- **Custom vocabulary**: configure names, projects, technical terms, and deterministic replacements (`fogg vocab` or Settings) that bias Whisper hints, post-STT cleanup, and model routing.
- **Spoken safety confirmations**: requires an explicit spoken `"yes"` before destructive or risky routes, terminal commands, or agent tasks (saying `"no"` or anything unrelated cancels safely).
- **Desktop skills**:
  - **Screen vision** (`vision`): on-demand Hyprland window/monitor capture via `grim` to answer visual questions or draft/copy/type text from what is on screen.
  - **Clipboard & selection** (`clipboard`): read, explain, translate, rewrite, copy, or type Wayland clipboard or highlighted selection (`wl-paste` / `wl-copy`).
  - **Live web & weather** (`web_answer`): spoken weather (Open-Meteo / Omarchy) and live factual lookup.
  - **Window & hardware controls** (`windows`, `device`): focus/list/move/close Hyprland windows; switch audio outputs, mute mic, adjust brightness, toggle Do Not Disturb, or connect Bluetooth devices.
  - **Notes, timers & watchers** (`notes`, `timer`, `watch`): personal scratchpad notes, spoken countdown timers, and background process/port/file watchers that announce via `fogg announce`.
  - **Log inspection & voice harness** (`logs`, `harness`): inspect Steam/Proton, systemd journal, and fogg logs, or run full multi-step computer tasks with live progress above the spark.
- **Guided setup & native UI**: GTK4/Libadwaita onboarding wizard (`fogg setup`, with `--cli` fallback), Settings window (`fogg settings`), and persistent top-bar tray icon (`fogg-tray.service`), all styled live from the active Omarchy theme.
- **Auto-pausing media**: automatically pauses MPRIS players and mutes other PipeWire streams while you speak and while fogg replies, resuming afterward.

## Install

```bash
./install.sh
fogg setup
```

`install.sh` links `~/.local/bin/fogg`, copies default `config.toml` to `~/.config/fogg/config.toml` if missing, installs `.desktop` entries, enables `fogg-overlay.service` and `fogg-tray.service`, and pins `fogg` in Omarchy's top bar.

### Recommended Companion: T3 Code

fogg pairs seamlessly with [T3 Code](https://t3.codes) for live voice self-upgrades (`fogg evolve on`): speak a feature request or bug fix and fogg dispatches it to a background T3 Code thread with persistent context, clean diffs, multi-model choice, and a spoken announcement once live.

- **Install on Omarchy**: `omarchy-pkg-add t3code-bin` (or download from [t3.codes](https://t3.codes))
- **Built-in terminal fallback**: if T3 Code is not installed, not running, or unreachable, fogg automatically opens a coding agent CLI (`claude`, `codex`, `opencode`, etc.) in a new Foot/default terminal with the full upgrade request.

### Keybinding

Bind `fogg down` and `fogg up` to your preferred hold shortcut in `~/.config/hypr/bindings.lua` (or bind `fogg toggle` to a single-press key):

```lua
local fogg = os.getenv("HOME") .. "/.local/bin/fogg"
o.bind_hold("SUPER + CTRL + ALT + SHIFT + SPACE", "fogg: speak",
            fogg .. " down", "fogg: release", fogg .. " up")
```

- **Hold, speak, release**: push-to-talk.
- **Tap, speak, tap**: latched recording.
- **Press again while thinking/speaking**: interrupt (barge-in) or continue your sentence.

## Configuration

User settings live in `~/.config/fogg/config.toml` and reload fresh on every press. Edit via `fogg settings`, `fogg config set SECTION.KEY VALUE`, or directly in the file.

- **Model provider (`[model]`)**: provider-agnostic model layer supporting `"claude"` (Claude Code CLI — no API key), `"anthropic"` (Anthropic Messages API), `"gemini"` (Google Gemini API), `"openai"` (OpenAI API or compatible endpoint), `"openrouter"` (200+ models), and `"local"` (Ollama, llama.cpp, vLLM, LM Studio). Configure provider, model, and per-provider API keys (stored locally in `~/.config/fogg/keys/`, mode `0600`) in `fogg settings --page model` or `fogg model`.
- **Custom routes (`[[route]]`)**: add routes in `config.toml` or drop standalone `.toml` files into `~/.config/fogg/routes.d/`.
- **Optional echo cancellation**: copy `pipewire/99-fogg-echo-cancel.conf` into `~/.config/pipewire/pipewire.conf.d/` and restart PipeWire to enable hands-free barge-in over speakers.

## CLI Reference

```bash
fogg setup [--cli|--reset|--status]        # first-run setup wizard
fogg settings [--page NAME]                # GTK4/Adwaita settings window
fogg check                                 # verify services, STT, TTS, and model
fogg wake on | off | status | heard        # hands-free wake word service
fogg voice on | off | start | stop | restart | status | test
fogg subtitles on | off | start | stop | restart | status
fogg tray start | stop | restart | status
fogg vocab list | add | remove | replace | unreplace | test
fogg config path | get SECTION.KEY | set SECTION.KEY VALUE
fogg model status | list | use PROVIDER [MODEL] | key set|clear|status | test
fogg say [-n] TEXT...                      # dry-run or execute a phrase
fogg do [-n] ROUTE [KEY=VAL ...]           # run a route directly
fogg vision status | capture | ask ...
fogg clipboard get | set | ask ...
fogg web [--weather [PLACE]] QUERY...
fogg windows list | focus | move | close ...
fogg device audio | mic | brightness | dnd | bluetooth ...
fogg notes list | add | delete | clear
fogg timer set | status | cancel
fogg watch list | cancel | process | port | file ...
fogg logs [auto|steam|journal|system|fogg|all] [--query Q] [--ask Q]
fogg harness status | reset | run | log
fogg show [--heard|--done|--error] TEXT    # display on the spark
fogg speak FILE.wav [TEXT]                 # play WAV through the spark
fogg announce TEXT...                      # speak/show an async update when idle
fogg routes | log [N]                      # inspect routes or recent turns
```

## Layout

```text
fogg                 main CLI, router, wake listener, and desktop skills (stdlib Python)
providers.py         provider-agnostic ModelClient and per-provider LLM adapters
config.toml          default configuration and routes
voice/server.py      local streaming TTS HTTP server (Kokoro-82M)
ui/                  GTK4/Libadwaita onboarding, settings, and top-bar tray
overlay/             Quickshell spark overlay (shell.qml, spark.frag)
pipewire/            optional PipeWire WebRTC echo-cancellation drop-in
install.sh           user installer (symlink, desktop files, systemd services)
tests/               offline unit tests (test_fogg.py) and model eval scripts
```

## Privacy

Speech recognition (`whisper-server` / `voxtype`) and TTS (`voice/server.py`) run locally. With a cloud provider (`claude`, `anthropic`, `gemini`, `openai`, `openrouter`), only the transcribed text, focused window title, recent memory, and explicitly requested screen/clipboard/log context are sent to your chosen provider. With `provider = "local"` (Ollama, llama.cpp, vLLM, LM Studio), nothing leaves the machine.

## Testing

```bash
python3 -m unittest discover -s tests      # offline unit tests (no network/model)
tests/eval [--provider P] [--model MODEL]  # live routing evaluation on tests/phrases.tsv
```
