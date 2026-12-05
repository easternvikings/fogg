Fogg is for agentic coding power users.
Keep it simple, stupid (KISS) and MVP: build a barebones, solid foundation that is easy to maintain and build on.
Prod runs from `/usr/lib/fogg` (promoted explicitly via `./bin/install`); test here with auto-sandboxed `./fogg` and never modify `~/.config/fogg/` or live `fogg-*.service` units.
Whenever a task finishes with changes to Fogg's code, config, UI, or packaging, follow the `push-to-prod` skill (`.agents/skills/push-to-prod/SKILL.md`) to prompt for the sudo password in one step to push to prod via `./bin/install` (canceling keeps changes in dev only).
