# Fogg — Agent Instructions

## Paths & runtime
- **Isolated live worktree:** Live Fogg (`~/.local/bin/fogg` and all systemd user services) runs from a dedicated git worktree at `~/.local/share/fogg/live` on branch `live`. **Never edit files inside `~/.local/share/fogg/live` directly** — always develop and test in this dev repo (`~/Work/fogg` or your T3 worktree).
- Active user config: `~/.config/fogg/config.toml`; learned preferences: `~/.config/fogg/learned.md`. Do not edit `~/.config/fogg/config.toml` directly mid-task — edit the repo's `config.toml` and let `fogg deploy` safely sync new defaults on promotion.
- Recent interaction logs: `~/.local/state/fogg/log.jsonl` — inspect on demand only when debugging a failure or misroute.
- To smoke-test dev changes locally without affecting live sockets/logs, set `FOGG_RUNTIME_DIR`, `FOGG_STATE_DIR`, and `FOGG_CONFIG_DIR` to a temp directory.

## Core product rules
- **Product naming:** Always capitalize the product name as **Fogg** (capital F) in all user-facing text (UI labels, window titles, settings, tray, subtitles, spoken replies, notifications, system prompts, and route descriptions). Keep lowercase `fogg` only where technically required (binary names, file paths, config keys, systemd units, and identifiers).
- **Voice-controllable:** Everything in Fogg must be controllable by voice — every new Fogg feature must include a voice command, and Fogg must never tell the user to edit files or settings manually.
- **User-visible UI & controls:** Any feature or change that alters system, app, or Fogg state must reflect in real user-visible UI or controls (desktop OSD/panels, PipeWire mixer, player UI, and live-synced controls in `ui/settings.py` plus a voice command) so the user can always inspect and adjust it — never hidden internal adjustments.
- **Built-in assistant behavior (all models/providers):** Keep answers maximally efficient, short, neutral, and to the point with no filler or pauses; do not repeat visible focused-window info; stay silent after tasks with a visible result (brief `Done` or caveat for non-visible tasks); say briefly if an app/window is already open/focused.

## Development workflow
- Keep `[self_improve] enabled = false` in the repo `config.toml`.
- Add or update offline unit tests in `tests/test_fogg.py` and run `python3 -m unittest discover -s tests` to verify.
- Do not revert or overwrite unrelated uncommitted changes in the repo.
- **Auto-promote to live:** Once your changes pass tests, check `fogg deploy status` (or if `auto_promote` is enabled) and promote to the live worktree with:
  `./fogg deploy --source . --message "<short summary>"`
  This verifies syntax + full tests, updates `~/.local/share/fogg/live` atomically, syncs new `config.toml` defaults safely, and restarts only the affected active systemd units (`fogg-voice`, `fogg-listen`, `fogg-tray`, `fogg-overlay`). If anything goes wrong, `fogg deploy rollback` reverts live immediately.
- When a voice-dispatched upgrade is verified and live, notify the user:
  `fogg announce "<short 1-2 sentence spoken summary of what you upgraded and that it is live>"`
