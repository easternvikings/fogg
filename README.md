# Fogg

**Voice for Omarchy: live streaming dictation + a screen-aware agent that asks before it acts** (`easternvikings.fogg`).

```bash
omarchy plugin add https://github.com/easternvikings/fogg --enable
```

<p align="center">
  <img src="docs/themes-preview.gif" width="800" alt="The Fogg orb recoloring itself live as the Omarchy theme changes: tokyo-night, gruvbox, matte-black, rose-pine, hackerman, solitude">
</p>
<p align="center"><sub>The real orb, following <code>omarchy-theme-set</code> live — dark, monochrome, and light themes, with Matrix rain while a command runs.</sub></p>

- **Dictate — `Left Alt`:** click **Dictate** (or hold/tap `Left Alt`) and your words stream live at the cursor via 100% local speech recognition (`sherpa-onnx` streaming Transducer, zero GPU required; `live_type = true` over `zwp_virtual_keyboard_v1`, `Instant Snap` on release). Zero LLM calls, never logged.
- **Agent — `Right Alt`:** click **Speak** (or hold/tap `Right Alt`) for a multi-task agent that sees your active Hyprland window, screen, and clipboard — and asks via a **per-action approval card** before running risky commands.
- **Native on every Omarchy theme:** `[overlay] theme = "omarchy"` (the default) recolors the orb and its captions live from your active theme — dark, monochrome (`solitude`), or a light pearl (`rose-pine`) — with falling Matrix rain while commands run.
- **Zero friction:** one command, zero `sudo` on stock Omarchy, **no API key** — uses your signed-in **Claude Code**, **Codex**, **OpenCode**, or **Antigravity** CLI (or Gemini, Anthropic, OpenAI, OpenRouter, 100% local Ollama) with **automatic quota fallback**. Local streaming STT runs on **any CPU or GPU** (~212 MB peak RAM) and unloads models when idle.

[Quick Start](#quick-start) · [Models & Fallback](#models-subscriptions-fallback-gemini--local) · [Two Modes](#two-modes-two-jobs) · [Hotkeys](#optional-setup-hotkeys-spoken-voice--cli) · [Real Workflows](#what-people-actually-use-it-for-on-omarchy) · [Architecture & Safety](#core-architecture--safety) · [CLI Reference](#cli-reference)

---

## Quick Start

Install and enable the native Omarchy shell plugin:

```bash
omarchy plugin add https://github.com/easternvikings/fogg --enable
```

That's it for standard installation:
- Mounts the reactive, self-molding multi-task orb directly inside `omarchy-shell` (no second Quickshell process) and adds the **Fogg** widget to your bar.
- **Automatic user-space local STT (zero `sudo`, zero `pacman`, zero system services):** On first load, Fogg automatically provisions pinned `sherpa-onnx==2.0.4` + `numpy==2.2.6` into `~/.local/share/fogg/stt-transducer-venv` using stock Omarchy's `uv` (Python 3.12), downloads SHA-256-verified **Kroko Zipformer-EN INT8 (68 MB)** + **OnlinePunctuation INT8 (7 MB)** models, and starts the streaming Transducer server (`voice/stt_server.py --backend transducer`) on a private `0600` owner-only authenticated Unix socket (`$XDG_RUNTIME_DIR/fogg/stt-transducer.sock`). Optional 2-pass **Parakeet-TDT-0.6B-v2 INT8** (`subtitles.transducer_final_model = "auto"`) and Whisper fallback backends (`whisper-server` or `faster-whisper` on `stt.sock`) remain supported.
- **CPU-light & laptop friendly:** Default streaming Transducer runs 31× faster than real time on 4 CPU cores (~212 MB peak RAM, zero GPU required), while optional Whisper (`ggml-cuda` / `ggml-vulkan` / CPU) and Kokoro TTS (`kokoro-onnx` on CPU or PyTorch on GPU) support NVIDIA, AMD, and Intel hardware — the ~75 MB CPU Kroko recognizer stays resident across `idle_unload_s` by default for instant response (manually unloadable via `fogg gpu-idle unload` / `fogg subtitles unload`), while the optional 2-pass `Parakeet-TDT` finalizer, GPU Whisper models, and Kokoro TTS auto-unload after 5 minutes idle (`fogg gpu-idle`).
- **Both modes work straight from the Fogg bar widget** once local speech recognition finishes warming up: click **Dictate** (`D`) or **Speak** (`S`) — or right-click the Fogg bar icon to speak.

---

## Models: Subscriptions, Fallback, Gemini & Local

Fogg uses your signed-in **Claude Code CLI (`claude`) by default** — zero API keys needed — and auto-detects signed-in **Codex**, **OpenCode**, **Antigravity (`agy`)**, configured API keys, or local servers. Switch anytime from the **Fogg bar widget**, the CLI, by voice (*"use Codex"*, *"use Gemini"*, *"use Antigravity"*), or in `fogg settings --page model` (config reloads fresh on every press, no restart):

| Provider | Auth | Highlights |
| :--- | :--- | :--- |
| **`claude` (default)** | Signed-in `claude` CLI — **no API key** | Claude Code subscription (`opus`, `sonnet`, `haiku`) |
| **`codex`** | Signed-in `codex` CLI — **no API key** | ChatGPT / Codex subscription (`default`, `gpt-5.4`, `gpt-5.3-codex`, `o4-mini`) |
| **`opencode`** | Local `opencode` CLI — **no API key** | Uses your configured OpenCode providers/models (`default` or `provider/model`) |
| **`antigravity`** | Signed-in `agy` CLI — **no API key** | Google Antigravity subscription with prewarmed standby & live streaming (`gemini-4-neon`, `claude-opus-5-5`, `claude-sonnet-5-5`, `gemini-4-carbon`, `default`) |
| **`gemini`** | `GEMINI_API_KEY` / `GOOGLE_API_KEY` or saved key | Native **Gemini 2.5 Flash / Pro / Flash-Lite** with JSON routing, screen **vision**, and **Google Search grounding** |
| **`anthropic`** | `ANTHROPIC_API_KEY` or saved key | Direct Anthropic Messages API (`claude-opus-4-5`, `claude-sonnet-4-5`, `claude-haiku-4-5`) |
| **`openai`** | `OPENAI_API_KEY` or saved key | GPT-4.1 / GPT-4o / o4-mini or custom OpenAI-compatible endpoints |
| **`openrouter`** | `OPENROUTER_API_KEY` or saved key | 200+ models (Claude, Gemini, GPT, DeepSeek, Llama) via one key |
| **`local`** | None required | 100% offline with Ollama, llama.cpp, vLLM, or LM Studio (`http://127.0.0.1:11434/v1`) |

### Automatic Fallback & Quota Bypass

Hit a Claude/Codex rate limit mid-flow? `model.fallback = "auto"` is **enabled by default**:
- **Automatic failover:** when your primary provider hits quota, rate limits, or an error, Fogg transparently fails over to your next ready subscription CLI, API key, or local server and applies a temporary cooldown so you don't wait on repeated failures.
- **Omarchy widget quota awareness:** reads Omarchy's native agent quota status to proactively bypass exhausted providers before a failed call.
- **Priority editor:** reorder your exact fallback chain visually in the **Fogg bar widget** or `fogg settings --page model`, or set it via CLI:

```bash
fogg config set model.fallback auto                       # default: try any ready provider
fogg config set model.fallback "codex,antigravity,gemini" # explicit priority order
fogg config set model.fallback off                        # disable automatic fallback
```

### Use Codex, OpenCode, or Antigravity (no API key)

```bash
fogg model use codex                         # signed-in `codex` CLI (sign in with `fogg model login codex`)
fogg model use opencode                      # local `opencode` CLI (or `fogg model use opencode provider/model`)
fogg model use antigravity                   # signed-in `agy` CLI (sign in with `fogg model login antigravity`)
fogg model test                              # verify end-to-end connectivity
```

### Use Google Gemini

```bash
fogg model key set gemini                    # prompts securely; saves to ~/.config/fogg/keys/gemini.key (0600)
fogg model use gemini gemini-2.5-flash       # or gemini-2.5-pro / gemini-2.5-flash-lite
fogg model test                              # verify end-to-end connectivity
```

*(If `GEMINI_API_KEY` or `GOOGLE_API_KEY` is already exported in your environment, `fogg init` detects it automatically and you only need `fogg model use gemini` — or pick **Google Gemini** in `fogg settings --page model`.)*

### Switch back to Claude Code or Local anytime

```bash
fogg model use claude sonnet                 # back to your Claude Code subscription (no API key)
fogg model use local llama3.2                # 100% local Ollama / OpenAI-compatible server
fogg model list                              # inspect all providers, keys, and presets
```

---

## Two Modes, Two Jobs

![Fogg on Omarchy: Left Alt dictates with live streaming STT, Right Alt runs a screen-aware agent that asks before risky actions, and the orb adapts to every Omarchy theme](preview.png)

| Trigger | Mode | What it does |
| :--- | :--- | :--- |
| **Bar widget `Dictate` (`D`) / optional `Left Alt`** | **Instant local dictation** | 100% local streaming Transducer speech-to-text streamed live into your focused text box via `zwp_virtual_keyboard_v1` (0 LLM calls, never logged) |
| **Bar widget `Speak` (`S`) / optional `Right Alt`** | **Omarchy OS & cross-app agent** | Screen-, window-, and clipboard-aware multi-task voice agent with per-action approval cards |
| **Hold or tap `Left Alt` / `Right Alt`** *(when bound)* | **Hybrid push-to-talk & auto-latch** | Hold for push-to-talk, or quick-tap to latch hands-free (the orb auto-gathers and sends after you pause, or tap again to send/dismiss) |
| **Double-tap `Right Alt`** *(when bound)* | **Mute voice** | Toggle spoken Kokoro TTS replies on/off (captions stay live); interrupt spoken replies naturally with `barge_in = "auto"` |
| **Click the orb** | **Settings** | Open Fogg Settings (`fogg settings`) |

Fogg's assistant layer never injects words into your focused window unless you explicitly ask it to type or draft text, and unambiguous local commands execute on an **instant fast-path (`<20ms`, 0 LLM tokens)**.

---

## What People Actually Use It For on Omarchy

### 1. Voice Sysadmin for OS & Omarchy Tweaks
Fix system and desktop annoyances while keeping your hands on what you're doing:
- *"Bluetooth dropped out — restart it and reconnect my headphones."*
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
- Click **Dictate** in the bar widget (or bind **Left Alt**) in any editor, terminal, browser, or chat box for low-latency live streaming dictation (`live_type` types completed words at the cursor as you speak, with `Instant Snap` on release and automatic clipboard fallback).

---

## Optional Setup (Hotkeys, Spoken Voice & CLI)

Standard installation works without running any setup script. Run the optional setup anytime if you also want global Hyprland push-to-talk keys (`Left Alt` / `Right Alt`), `~/.local/bin/fogg` on your `PATH`, optional local Kokoro-82M spoken replies, or the interactive orb voice tour:

```bash
~/.config/omarchy/plugins/easternvikings.fogg/install.sh
```

Fogg never modifies `~/.config/hypr/bindings.lua` without your explicit confirmation. You can also add the bindings manually:

```lua
local fogg = "~/.config/omarchy/plugins/easternvikings.fogg/fogg"
hl.unbind("ALT + Alt_R")
o.bind_hold("ALT + Alt_R", "Fogg: Right Alt talk key",
            fogg .. " down", "Fogg: Right Alt released", fogg .. " up", { ignore_mods = true })
o.bind_hold("ALT + Alt_L", "Fogg: Left Alt dictation (hold: PTT, tap: latch)",
            fogg .. " dictate down", "Fogg: Left Alt released", fogg .. " dictate up",
            { ignore_mods = true, non_consuming = true })
```

---

## Core Architecture & Safety

- **Native Omarchy shell integration & live Wayland typing**: theme-aware `BarWidget.qml` (horizontal & vertical bars, live provider/fallback switcher, task controls) + `Service.qml` hosting the reactive, self-molding multi-task orb (`SparkOverlay.qml`, `Soundcheck.qml`, content-hashed `ui-a8e80181/` live-reload QML bundle for zero-restart `omarchy plugin update`). `live_type` streams words over a persistent `zwp_virtual_keyboard_v1` session (rotating virtual keyboards cleanly on new characters so `fcitx5` IMEs stay in sync) with `Instant Snap` on release.
- **Zero-sudo local STT + SHA-256-verified models**: auto-provisions pinned `sherpa-onnx==2.0.4` + `numpy==2.2.6` into `~/.local/share/fogg/stt-transducer-venv` via `uv`, downloads SHA-256-pinned **Kroko Zipformer-EN INT8 (68 MB)** + **OnlinePunctuation INT8 (7 MB)** (hardened tar extraction; opt-in 2-pass **Parakeet-TDT-0.6B-v2 INT8**), and runs `voice/stt_server.py --backend transducer` over `0600` `stt-transducer.sock`. Optional/fallback Whisper (`whisper-server` CUDA/`ggml-vulkan`/CPU, or user-space `faster-whisper==1.2.1` in `stt-venv`) and SHA-256-verified **Kokoro-ONNX** / PyTorch TTS remain supported.
- **Zero idle VRAM / heavy-model drain**: the ~75 MB CPU Kroko recognizer stays resident across `idle_unload_s` by default (`_keep_primary_resident = True`; manually unloadable via `fogg gpu-idle unload` / `fogg subtitles unload`), while the optional 2-pass `Parakeet-TDT` finalizer, GPU Whisper models, and Kokoro TTS automatically unload models from RAM/VRAM after 5 minutes of inactivity (`idle_unload_s = 300`, configurable via `fogg gpu-idle`) so desktop GPUs drop to P8 idle power and laptops stay cool, reloading automatically on your next press.
- **Subscription CLIs, automatic fallback & local fast-path**: uses your signed-in `claude` CLI by default (no API key required), plus first-class `codex`, `opencode`, and `agy` (Antigravity) CLI subscriptions, native Google Gemini (JSON routing, vision, Google Search grounding), Anthropic, OpenAI, OpenRouter, or a 100% local server — with automatic quota/error failover (`model.fallback = "auto"`) and a `<20ms` zero-token local fast-path.
- **Multi-task agent, 3-tier memory & live T3 Code threads**: run concurrent background agent tasks you can queue follow-ups onto, steer mid-flight, or switch focus between; retain context automatically across active working task slots, permanent learned rules, and a searchable SQLite FTS5 archive (`fogg memory`); optionally connect [T3 Code](https://t3.codes) (`fogg t3 connect`) so voice tasks run as live threads you can watch and steer (`fogg task open`), falling back locally when T3 Code is offline.
- **Active desktop context**: on-demand Hyprland window/monitor capture (`grim`), Wayland clipboard/selection (`wl-clipboard`), focused window metadata, and systemd/app log inspection.
- **Explicit safety by default**: interactive GTK4 tool-approval cards and spoken confirmations guard risky shell/agent actions (never silent bypass flags); API keys live in `~/.config/fogg/keys/` (`0600`); `~/.config/hypr/bindings.lua` is never edited without confirmation; custom vocabulary (`fogg vocab`) handles technical terms deterministically.

<details>
<summary>Additional built-in skills & optional features (T3 Connect, 3-tier memory, multi-task steering, wake word, timers, weather, media, self-evolve)</summary>

| Feature / Skill | What it does |
| :--- | :--- |
| `t3` / `task` | Run concurrent background tasks, queue follow-ups, steer mid-flight, or connect [T3 Code](https://t3.codes) (`fogg t3 connect`) to watch & steer live threads (`fogg task open`) |
| `memory` | 3-tier task memory: active working slots (Tier 1), permanent learned rules (Tier 2), and searchable SQLite FTS5 archive (`fogg memory search`, Tier 3) |
| `vision` | On-demand Hyprland window/monitor capture (`grim`) to inspect your screen or draft/copy/type from it |
| `clipboard` / `fogg copy` | Read, explain, translate, rewrite, copy, or type Wayland clipboard/selection; click any bubble or say *"copy that"* |
| `history` / `talkback` | Searchable voice conversation history (`fogg history`) and optional post-reply listening window (`fogg talkback`) with speaker-safe barge-in |
| `windows` / `device` | Focus/list/move/close Hyprland windows; audio outputs, mic mute, brightness, DND, Bluetooth |
| `logs` / `harness` | Inspect systemd journal, Steam/Proton, and Fogg logs; run multi-step agent tasks with live progress above the orb |
| `evolve` | Voice self-upgrades dispatched to [T3 Code](https://t3.codes) (`omarchy-pkg-add t3code-bin`) or your terminal coding agent (`claude`, `codex`, `opencode`) |
| `web_answer` | Live spoken weather (Open-Meteo / Omarchy) and factual web lookup |
| `notes` / `timer` / `watch` | Scratchpad notes, spoken countdown timers, and background process/port/file watchers (`fogg announce`) |
| `open_folder` / `desktop` | Instant `<20 ms` OS controls: open your live XDG/home/bookmarked folders (`folio`/`xdg-open`), switch/cycle/undo Omarchy themes, cycle wallpapers, set system fonts, move/toggle the bar, animations, stay-awake, screensaver, and touchpad |
| `updates` | Zero-telemetry daily release tag check via `git ls-remote --tags --refs` (`fogg updates [status\|check\|on\|off]`, `[updates] check = true`) |
| **Hands-free wake word** | Optional `fogg-listen.service` (off by default, `fogg wake on`) with PipeWire echo cancellation (`pipewire/99-fogg-echo-cancel.conf`) and follow-up listening window (`converse_s`) |

</details>

---

## Standalone / Local Checkout Install

From a local git checkout (outside `omarchy-shell`), run:

```bash
./install.sh --standalone
```

Links `~/.local/bin/fogg`, seeds `~/.config/fogg/config.toml` only if missing, installs `.desktop` entries, enables standalone `fogg-overlay.service` and `fogg-tray.service`, and runs `fogg init` (pass `--no-init` to skip).

---

## External Dependencies

No root privileges are required to install, enable, or use Fogg. Standard installation runs entirely in user space using stock Omarchy packages (`omarchy-base.packages`).

**Permissions & Capabilities:**
- **Package manager / `sudo` (optional & fallback only):** `./install.sh` invokes `omarchy-pkg-add` / `sudo pacman -S` only if `wtype` is missing (included on stock Omarchy); `fogg subtitles install` (when explicitly switched to `backend = "whisper"`) and `fogg evolve` can install optional Arch packages (`whisper-cpp`, `ggml-vulkan`, `t3code-bin`); `./bin/install` promotes `/usr/lib/fogg` via `makepkg` + `sudo pacman -U`.
- **User services & IPC:** Manages optional `systemctl --user` units (`fogg-{overlay,tray,listen,voice,stt}.service`, `fogg-voice-install.service`) and private `0600` Unix sockets + bearer tokens under `$XDG_RUNTIME_DIR/fogg/` (plus optional `127.0.0.1:8177`/`8179`).
- **Network downloads:** First-run STT/TTS setup uses `uv` and downloads into `~/.local/share/fogg/`; GitHub Transducer (`sherpa-onnx`) and `kokoro-onnx` model downloads are SHA-256-verified, while optional Hugging Face downloads (Whisper GGML, Silero VAD, and PyTorch `Kokoro-82M`) do not use pinned SHA-256 verification. `[updates] check = true` runs `git ls-remote --tags --refs` once daily (zero telemetry; disable with `fogg updates off`).

### Required (all included on stock Omarchy)

| Dependency | Purpose |
| :--- | :--- |
| **Omarchy** (`omarchy-shell` / Quickshell) & **Hyprland** | Shell plugin host, overlay, and window control |
| **Python 3.11+** | Core CLI & router (standard library only) |
| **`uv`** | Auto-provisions pinned user-space `sherpa-onnx==2.0.4` into `~/.local/share/fogg/stt-transducer-venv` (plus optional `faster-whisper` / `kokoro-onnx`) |
| **`wtype`** | Fallback Wayland typing (primary live dictation uses native `zwp_virtual_keyboard_v1`) |
| **`wl-clipboard`** | `wl-copy` / `wl-paste` for clipboard skills & click-to-copy |
| **PipeWire** (`wpctl`, `parec`, `pw-play`) | Audio capture, playback, and device control |

### Optional (Per Feature)

| Dependency | Feature |
| :--- | :--- |
| **`whisper-server`** (`whisper.cpp`) | Optional native C++ Whisper backend (`fogg-stt.service`, `ggml-vulkan` / `ggml-cuda` GPU or CPU) used when `subtitles.backend = "whisper"` (or under `"auto"` when installed), reusing existing GGML models in `~/.local/share/voxtype/models` if present |
| **Kokoro-82M TTS** (`voice/server.py`) | Local neural spoken replies (`fogg-voice.service`, auto-selecting lightweight `kokoro-onnx` on CPU or PyTorch on GPU, with idle VRAM unload); falls back to live captions when unavailable |
| **`grim`** | On-demand Hyprland screen/window capture for `vision` (included in stock Omarchy) |
| **GTK4 + Libadwaita + `python-gobject`** | Graphical `fogg settings`, approval cards, and `fogg tutorial` (`fogg config` and `fogg setup --cli` work without GTK) |
| **`playerctl`** | MPRIS media control and auto-pause while speaking |
| **LLM provider** | `claude`, `codex`, `opencode`, or `agy` CLI (no API key), API key for Gemini / Anthropic / OpenAI / OpenRouter, or local OpenAI-compatible server (Ollama, llama.cpp, vLLM, LM Studio) |
| **T3 Code** (`t3code-bin`) | Optional companion for live `fogg t3 connect` agent threads and background `fogg evolve` self-upgrade threads |

---

## Configuration

Settings live in `~/.config/fogg/config.toml` and reload fresh on every press. Edit via `fogg settings`, `fogg config set SECTION.KEY VALUE`, or directly in the file.

- **Streaming STT & live typing (`[subtitles]`, `[dictation]`)**: `backend = "transducer"` (default single-pass Kroko Zipformer-EN INT8 + OnlinePunctuation; `transducer_final_model = "off"`, set `"auto"` for 2-pass Parakeet-TDT-0.6B-v2 INT8, or `"whisper"`/`"auto"` — see [docs/streaming-transducer.md](docs/streaming-transducer.md)); `live_type = true` streams words live at the cursor.
- **Providers & fallback (`[model]`)**: `"claude"`, `"codex"`, `"opencode"`, `"antigravity"`, `"gemini"`, `"anthropic"`, `"openai"`, `"openrouter"`, or `"local"`, with `fallback = "auto"` (or an explicit priority list / `"off"`). API keys are stored locally in `~/.config/fogg/keys/` (`0600`). Local folder/bookmark names stay on-device by default (`send_folder_names = false`; set `true` only if you want them included in model routing prompts). Switch anytime with `fogg model use PROVIDER [MODEL]` or `fogg settings --page model`.
- **T3 Code (`[t3]`) & 3-tier memory (`[memory]`)**: connect live T3 Code threads via `fogg t3 connect` (with `fallback_to_local = true`); configure working-task slot caps, TTL, learned rules, and SQLite FTS5 archive retention under `[memory]`.
- **Updates (`[updates]`)**: `[updates] check = true` (`fogg updates off` to disable daily release tag checks).
- **Orb theme (`[overlay]`)**: `theme = "omarchy"` (default) follows your active Omarchy theme live; `"classic"` keeps the original prism, and `"custom"` uses your own four `colors`.
- **Power & responsiveness**: tune GPU/RAM idle unload (`idle_unload_s = 300` or `fogg gpu-idle`), local fast-path (`fast_path = true`), hybrid latch timing (`latch_grace_s`, `latch_gather_s`), and speaker-safe barge-in (`barge_in = "auto"`).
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
fogg model status | list | use PROVIDER [MODEL] | login [PROVIDER] | test
fogg t3 connect | status | open | disconnect   # run agent tasks as live T3 Code threads
fogg memory status | search QUERY... | drop    # inspect/search 3-tier task memory
fogg gpu-idle [5m | never | unload | status]   # idle-unload for local STT & Kokoro TTS
fogg wake on | off | status                # hands-free wake word service
fogg voice on | off | mute | unmute | test # local Kokoro TTS controls
fogg copy [N | --list]                     # copy recent reply to clipboard
```

<details>
<summary>Full CLI reference</summary>

```bash
# Push-to-talk, dictation & setup
fogg down | up | toggle | cancel
fogg dictate down|up|toggle|cancel|output [type|clipboard]|live [on|off]|status
fogg keys [status|active-press|double-tap|double-ms|tap-ms ...]
fogg init [--yes] [--no-tutorial] [--no-voice] [--skip-keys] [--model-only]
fogg tutorial [--window | --cli | --reset | --status]
fogg settings [--page NAME]
fogg check
fogg status [--json]
fogg updates [status | check [--quiet] [--if-due] | on | off]

# Voice, subtitles, wake word, power & audio
fogg wake on | off | status | heard
fogg listen [-v] [-n]
fogg voice on | off | mute | unmute | toggle | install | start | stop | restart | unload | idle | status | test
fogg gpu-idle [status | never | unload | DURATION]
fogg mute [on|off|toggle|status] | unmute
fogg talkback [on | off | toggle | status | SECONDS]
fogg subtitles on | off | ensure | install [transducer] | start | stop | restart | unload | status
fogg audio music | aec | pause | resume | restore | status | verify [ARGS...]
fogg overlay
fogg tray [run|start|stop|restart|status]

# Config, vocabulary, models & routing
fogg vocab list | add | remove | replace | unreplace | test
fogg config path | get SECTION.KEY | set SECTION.KEY VALUE | sync | reset
fogg model status | list | use PROVIDER [MODEL] | login [PROVIDER] | key status|set|clear | test
fogg say [-n] TEXT...
fogg do [-n] ROUTE [KEY=VAL ...]
fogg routes | log [N]

# Desktop skills, tasks, memory, T3 Code & overlay helpers
fogg vision status | capture | ask ...
fogg clipboard get | set | last | ask ...
fogg copy [N | --list] [--print] [--quiet]
fogg history [open | list [N] | --json [N]]
fogg web [-n] [--weather [PLACE]] QUERY...
fogg windows list | focus | move | close ...
fogg device audio | mic | brightness | dnd | bluetooth ...
fogg notes list | add | delete | clear
fogg timer set | status | cancel
fogg watch list | cancel | process | port | file ...
fogg logs [auto|steam|journal|system|fogg|all] [--query Q] [--since T] [--ask Q]
fogg harness status | reset | run | log | permissions [ask|permissionless|status]
fogg task list | open [ID|NAME] | cancel [ID|NAME|all] | mode [background|abort|toggle|status]
fogg t3 status | connect [--project PATH|ID] [--title T] [--provider P] [--model M] | disconnect | open [ID|THREAD_ID]
fogg memory status | list | search [--limit N] QUERY... | drop [ID|all] | clear [--working|--archive|--all]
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

### Auto-Sandboxed Per-Worktree Dev Mode

Running `./fogg` directly from a git checkout automatically enables a **dev sandbox** with isolated runtime, config, state, data/venv dirs, non-prod STT/TTS ports, and `fogg-dev-*.service` units—so hacking and testing never touch production `/usr/lib/fogg`, `~/.config/fogg/`, `~/.config/hypr/`, or live `fogg-*.service` units. Linked git worktrees automatically receive distinct `fogg-dev-<hash>` sandboxes so parallel worktrees never collide.

### Verify, Iterate & Preview

```bash
./bin/check                                # syntax, shader freshness, QML bundle, manifest, plugin validate, QML lint, parallel tests
./bin/check --fix-qml                      # rebuild content-hashed ui-<hash>/ QML bundle if stale, then run checks
./bin/check tests/test_core.py             # <1s targeted test run
./bin/dev status                           # show sandbox paths/ports, prod drift, shader status, worktree count
./bin/dev shader                           # compile overlay/spark.frag -> overlay/spark.frag.qsb via Qt6 qsb
./bin/dev qml                              # rebuild content-hashed ui-<hash>/ live-reload QML bundle & manifest.json
./bin/dev overlay [listening|thinking|done|error|hide]  # rebuild stale shader, run sandboxed orb, and send demo states
./bin/dev look [out.png]                   # headless BarWidget.qml preview via `omarchy agent look plugin`
./bin/dev worktrees [--prune-clean]        # audit git worktrees (only prunes clean + merged worktrees & branches)
./bin/dev clean [--dry-run]                # prune clean+merged worktrees, orphan dev sandboxes, and dead caches
./bin/dev hooks                            # install opt-in pre-commit & origin/master pre-push hooks
tests/eval [--provider P] [--model MODEL]  # live routing evaluation on tests/phrases.tsv
```

### Promote to Immutable Arch Package & Release

Build and install Fogg as an immutable system package in `/usr/lib/fogg` + `/usr/bin/fogg` (runs `./bin/check`, guards branch/dirty state, builds via `makepkg`, caches the last 3 packages for instant rollback, installs with `pacman -U`, syncs config, and restarts units):

```bash
./bin/install [--build-only] [--rollback] [--allow-branch] [--allow-dirty] [--no-init]
./bin/release                              # dry-run marketplace release preflight & verification commands
```

### Project Layout

```text
manifest.json        Omarchy shell plugin manifest (id: easternvikings.fogg)
Service.qml          Omarchy shell service hosting SparkOverlay & live status
BarWidget.qml        Native Omarchy bar widget and quick-control popup
ui-a8e80181/         Content-hashed live-reload QML/shader bundle referenced by manifest.json
preview.png          Marketplace preview (1600x900): two modes, approval card, and the orb across Omarchy themes
docs/themes-preview.gif       Animated README hero: the real orb following Omarchy themes live (800x450)
docs/streaming-transducer.md  Streaming Transducer STT architecture, benchmarks, and mobile portability
fogg                 Main CLI entry point (bytecode-cached loader for fogg_core/)
fogg_core/           Modular Python implementation (core, router, wake, voice, audio, dictation, memory, t3_connect, tasks, evolve_logs, skills, harness_cli)
providers.py         Provider-agnostic ModelClient and per-provider LLM adapters
config.toml          Default configuration and routes
voice/server.py      Local streaming TTS HTTP server (Kokoro-82M)
voice/stt_server.py  Local STT server (sherpa-onnx streaming Transducer default, faster-whisper, and --proxy-whisper)
ui/                  GTK4/Libadwaita onboarding, settings, approval cards, and standalone tray
overlay/             Quickshell spark overlay (SparkOverlay.qml, Soundcheck.qml, shell.qml, spark.frag, spark.frag.qsb)
pipewire/            Optional PipeWire WebRTC echo-cancellation drop-in
bin/check            Unified offline verifier (syntax, shader freshness, manifest, plugin, QML, parallel tests)
bin/dev              Local dev toolkit (status, shader, qml, overlay, look, worktrees, hooks)
bin/install          Guarded Arch package promoter to /usr/lib/fogg with package cache & --rollback
bin/release          Dry-run marketplace release preflight & verification helper
pkgbuild/PKGBUILD    Arch Linux package recipe installing immutable /usr/lib/fogg + /usr/bin/fogg
install.sh           User installer for CLI symlink, desktop entries, and optional standalone services
uninstall.sh         User uninstaller for services, CLI symlink, and desktop entries
tests/               Modular offline unit tests (test_*.py) and model eval scripts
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
systemctl --user stop fogg-voice-install.service 2>/dev/null || true
rm -f ~/.config/systemd/user/fogg-{overlay,tray,listen,voice,stt}.service
systemctl --user daemon-reload
rm -f ~/.local/bin/fogg ~/.local/share/applications/fogg-{settings,setup,tutorial}.desktop
# Also clean runtime sockets ($XDG_RUNTIME_DIR/fogg/stt{,-transducer}.{sock,token}) if stopped manually
rm -rf "${XDG_RUNTIME_DIR:-/tmp}/fogg"
# Optional: remove user config, API keys, interaction logs, and local runtimes
rm -rf ~/.config/fogg ~/.local/state/fogg ~/.local/share/fogg/stt-transducer-venv ~/.local/share/fogg/stt-venv ~/.local/share/fogg/voice-venv ~/.local/share/fogg/models && rmdir ~/.local/share/fogg 2>/dev/null || true
```

`./uninstall.sh` automatically strips Fogg's fenced Hyprland keybinding block (`-- >>> fogg` / `# >>> fogg`) from `~/.config/hypr/bindings.lua`; for manual cleanup, remove those lines and any `pipewire/99-fogg-echo-cancel.conf` drop-in in `~/.config/pipewire/pipewire.conf.d/` if you added them.

---

## Privacy

Speech recognition (`voice/stt_server.py` or `whisper-server`) and TTS (`voice/server.py`) run locally. Local folder and GTK bookmark discovery (`open_folder`) resolves folder names on-device and does **not** send local folder or bookmark names to model providers by default (`[model] send_folder_names = false`). With a cloud or CLI subscription provider (`claude`, `codex`, `opencode`, `antigravity`, `gemini`, `anthropic`, `openai`, `openrouter`), only the transcribed text, focused window title, recent memory, and explicitly requested screen/clipboard/log context are sent to your chosen provider — plus up to 20 top-level XDG/home/bookmarked folder names **only** if you explicitly enable the opt-in `[model] send_folder_names = true` setting (in `fogg settings --page model` or `fogg config set model.send_folder_names true`). With `provider = "local"` (Ollama, llama.cpp, vLLM, LM Studio), nothing leaves the machine. Daily release tag checks (`[updates] check = true`) run `git ls-remote --tags --refs` against GitHub with zero telemetry (`fogg updates off` to disable).

## License

Code and UI implementation are licensed under the [MIT License](LICENSE) © Eastern Vikings OÜ.  
The **Fogg** name, `easternvikings.fogg` identifier, and brand assets (`assets/icons/`, `preview.png`, `docs/`) are reserved — see [TRADEMARK.md](TRADEMARK.md).
