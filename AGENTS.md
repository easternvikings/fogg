Fogg is for agentic coding power users.
Keep it simple, stupid (KISS) and MVP: build a barebones, solid foundation that is easy to maintain and build on.
Prod runs from `/usr/lib/fogg` (promoted explicitly from `master` via `./bin/install`); test here with auto-sandboxed `./fogg` and never modify `~/.config/fogg/` or live `fogg-*.service` units.
Never auto-push or prompt for a sudo password at the end of dev/worktree tasks; only run `./bin/install` (via `.agents/skills/push-to-prod/SKILL.md`) when the user explicitly asks to push or promote to prod.
Fogg is listed on `plugins.omarchy.org` as `easternvikings.fogg` (verified by exact `master` commit SHA): batch `preview.png`, `manifest.json`, `README.md`, and code updates before pushing `origin/master`, and follow `.agents/skills/marketplace-release/SKILL.md` for marketplace updates and re-verification.
