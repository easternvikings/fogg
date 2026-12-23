# Fogg

Offline voice dictation and screen-aware voice commands for Omarchy and Hyprland (`easternvikings.fogg`).

```bash
omarchy plugin add https://github.com/easternvikings/fogg --enable
```

<p align="center">
  <img src="docs/fast-paths-demo.gif" width="800" alt="Fogg running local voice fast-paths and live Omarchy theme switching">
</p>

- **Offline live dictation:** stream speech directly into any focused window with a ~75 MB local CPU model (no GPU, zero LLM calls, never logged; opt-in Clean Dictation uses in-process offline rules only unless you explicitly opt in to LLM polish via `dictation.clean_allow_cloud = true`).
- **Voice commands & `<1 ms` fast-paths:** open folders/apps, focus Hyprland windows, adjust volume/DND, set timers, switch themes or overlay styles, or run screen- and clipboard-aware AI tasks — risky commands pause on an approval card.
- **No API key required:** uses your signed-in **Claude Code**, **Codex**, **OpenCode**, or **Antigravity** CLI (or Gemini, Anthropic, OpenAI, OpenRouter, local **Ollama**) with automatic quota fallback.
- **Native Omarchy shell UI:** follows `omarchy-theme-set` live, with switchable overlays (**Nestled Cradle**, **Fog Ribbon**, **Silk Ribbon**, **Original Orb**) and an optional click-through HUD (`fogg hud`).

## Usage

| Trigger | Action |
| :--- | :--- |
| **Bar `Dictate` (`D`)** or `Left Alt` | Live local dictation at the cursor (hold: push-to-talk, tap: latch) |
| **Bar `Speak` (`S`)**, right-click icon, or `Right Alt` | Voice commands & AI agent (double-tap `Right Alt`: mute spoken replies) |
| **Click overlay** | Open `fogg settings` (or say *"use silk ribbon"*, *"nestled cradle"*, *"original orb"*) |

### Optional hotkeys, CLI on `PATH` & spoken replies

Standard plugin install needs no setup script. Run `install.sh` anytime to add global `Left Alt` / `Right Alt` Hyprland bindings (asks before editing `~/.config/hypr/bindings.lua`), symlink `~/.local/bin/fogg`, and enable optional local Kokoro-82M spoken replies:

```bash
~/.config/omarchy/plugins/easternvikings.fogg/install.sh
```

### Standalone Hyprland (Arch, CachyOS, EndeavourOS & NixOS)

- **Arch / CachyOS / EndeavourOS:** clone this repo and run `./install.sh --standalone` (user-space install, no `sudo`) or build and install the Arch package directly from source (`cd pkgbuild && makepkg -si && fogg init`). Core runtime deps: `python uv wtype wl-clipboard pipewire wireplumber xdg-utils grim playerctl` (optional: `quickshell` for the floating orb, `gtk4 libadwaita python-gobject` for Settings UI; manage Hyprland `fogg.lua` / `fogg.conf` bindings with `fogg keys install|remove|snippet`).
- **NixOS:** add `inputs.fogg.url = "github:easternvikings/fogg";` and enable `fogg.nixosModules.default` (`programs.fogg.enable = true;`) and/or `fogg.homeManagerModules.default` (`services.fogg = { enable = true; hyprland.enable = true; };`), or run `nix run github:easternvikings/fogg` (bundles native Nix `sherpa-onnx` + `quickshell`, zero `uv` wheels needed for default STT).

## Models

Defaults to your signed-in `claude` CLI with automatic quota/error failover (`model.fallback = "auto"`).

- **Subscription CLIs (no API key):** `claude`, `codex`, `opencode`, `antigravity` (`agy`)
- **API keys (`~/.config/fogg/keys/`, `0600`):** `gemini`, `anthropic`, `openai`, `openrouter`
- **100% offline:** `local` (Ollama, llama.cpp, vLLM, LM Studio)

```bash
fogg model use codex          # switch provider/model (or gemini, local, claude, ...)
fogg model key set gemini     # store an API key locally (0600)
fogg model test               # verify end-to-end connectivity
```

## CLI & Config

Settings live in `~/.config/fogg/config.toml` and reload on every press (or edit via `fogg settings`). Run `fogg --help` for the full command list.

```bash
fogg check                              # verify STT, TTS, services, and model
fogg settings                           # open GTK4/Adwaita settings UI
fogg say [-n] "open videos"             # dry-run (-n) or run a phrase
fogg model list | use PROVIDER [MODEL]  # inspect or switch providers
fogg voice on | off | mute              # local Kokoro spoken replies
fogg wake on | off                      # optional hands-free wake word
fogg hud show | toggle | hide           # click-through overlay HUD
fogg t3 connect | open                  # run agent tasks as live T3 Code threads
fogg gpu-idle [5m | never | unload]     # auto-unload heavy models when idle
fogg updates status | check | off       # release notifications (zero telemetry)
fogg telemetry status | on | off | preview  # explicit opt-in anonymous daily stats (off by default)
```

## Requirements, Privacy & Safety

- **No `sudo` required:** runs in user space on stock Omarchy (`omarchy-shell`/Hyprland, Python 3.11+, `uv`, `wtype`, `wl-clipboard`, `grim`, PipeWire). Optional: `whisper-server` (Whisper STT backend), Kokoro-82M TTS, `playerctl`, `t3code-bin` (T3 Code).
- **Local downloads:** first run provisions pinned `sherpa-onnx` and the SHA-256-verified ~75 MB Kroko Transducer model in `~/.local/share/fogg/` (see [docs/streaming-transducer.md](docs/streaming-transducer.md)). Optional Kokoro-ONNX is SHA-256-verified; optional Whisper/PyTorch models download from Hugging Face.
- **Privacy:** STT and TTS run locally; standard dictation never touches an LLM or logs, and opt-in Clean Dictation runs strictly in-process offline rules unless `dictation.clean_allow_cloud = true` is explicitly enabled (which permits sending the dictated transcript, focused app class, and extracted project vocabulary to your configured LLM server or cloud provider). Cloud/CLI providers only receive your spoken prompt, focused window title, recent memory, and screen/clipboard/log context you request (local folder names stay on-device unless `model.send_folder_names = true`). With `provider = "local"`, nothing leaves your machine. Daily update checks use `git ls-remote --tags` (`fogg updates off` to disable). Optional usage telemetry is **explicit opt-in and off by default** (prompted once on install or update; sends a locally generated, user-resettable random client ID, daily usage/latency/error counts, coarse hardware/environment tiers, and built-in provider/preset/feature flags — custom LLM model names, custom speech-model filenames, and custom route names are always redacted to `"custom"`; never sends audio, transcripts, prompts, replies, window titles, filenames, or hardware/account IDs; inspect exact payloads with `fogg telemetry preview`, rotate ID with `fogg telemetry reset-id`, or override with `DO_NOT_TRACK=1`).
- **Safety:** risky shell/agent actions pause on an approval card; IPC uses private `0600` Unix sockets in `$XDG_RUNTIME_DIR/fogg/`.

## Development

Running `./fogg` from a checkout auto-sandboxes config, state, ports, and `fogg-dev-*` services per worktree so production is untouched.

```bash
./bin/check        # syntax, shaders, QML bundle, manifest, and unit tests
./bin/dev status   # sandbox paths, ports, and prod drift
./bin/install      # build & install Arch package to /usr/lib/fogg (--rollback to revert)
```

## Uninstall

```bash
# Removes user services, CLI symlink, Hyprland binding block, and the Omarchy plugin:
~/.config/omarchy/plugins/easternvikings.fogg/uninstall.sh --remove-plugin

# Add --purge to also delete ~/.config/fogg, API keys, state, and local models.
# Or if you only installed the plugin without install.sh:
omarchy plugin remove easternvikings.fogg
```

## License

[MIT License](LICENSE) © Eastern Vikings OÜ. The **Fogg** name, `easternvikings.fogg` ID, and brand assets (`assets/icons/`, `preview.png`, `docs/`) are reserved — see [TRADEMARK.md](TRADEMARK.md).
